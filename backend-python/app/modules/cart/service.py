from __future__ import annotations

import asyncio
import secrets
import weakref
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.logging import trace_id_var
from app.core.money import cents_to_yuan_str
from app.core.security import sha256_hex
from app.models.entities import CartConfirmation, CartItem, Merchant, Product, ProductSku
from app.modules.cart.schemas import (
    CartConfirmPreviewOut,
    CartConfirmResultOut,
    CartItemOut,
    CartSummaryOut,
)
from app.modules.catalog.spec_utils import format_spec_combination

CONFIRM_TTL_SECONDS = 600  # 10 minutes
# Serialize confirmation writes within each event loop to avoid spurious SQLITE_BUSY errors
# while STILL performing atomic conditional UPDATE ... WHERE status = 'PENDING'.
_confirm_locks_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _get_confirm_write_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _confirm_locks_by_loop.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _confirm_locks_by_loop[loop] = lock
    return lock


@asynccontextmanager
async def _maybe_sqlite_confirm_lock(db: AsyncSession):
    """Acquire per-loop asyncio.Lock ONLY on SQLite; PostgreSQL uses atomic CAS and row locks."""
    if db.get_bind().dialect.name == "sqlite":
        async with _get_confirm_write_lock():
            yield
    else:
        yield


def _utc_now_naive() -> datetime:
    """SQLite stores naive timestamps; standardize strictly on UTC naive datetimes."""
    return datetime.now(UTC).replace(tzinfo=None)


def _iso_utc(dt: datetime) -> str:
    return dt.replace(tzinfo=UTC).isoformat()


def _compute_fingerprint(
    *,
    customer_id: int,
    session_id: str | None,
    product_id: int,
    quantity: int,
    quoted_price_cents: int,
    selected_options: str | None,
    sku_id: int | None = None,
) -> str:
    raw = f"{customer_id}|{session_id or ''}|{product_id}|{quantity}|{quoted_price_cents}|{selected_options or ''}"
    if sku_id is not None:
        raw = f"{raw}|sku:{int(sku_id)}"
    return sha256_hex(raw)


async def _load_product_live(db: AsyncSession, product_id: int) -> Product | None:
    stmt = (
        select(Product)
        .where(Product.product_id == product_id)
        .options(
            selectinload(Product.category),
            selectinload(Product.images),
            selectinload(Product.inventory),
        )
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_enriched_cart(db: AsyncSession, customer_id: int) -> CartSummaryOut:
    """Return customer's isolated cart enriched with live SQLite price, merchant, and inventory."""
    stmt = (
        select(CartItem)
        .where(CartItem.customer_id == customer_id)
        .order_by(CartItem.updated_at.desc(), CartItem.cart_item_id.desc())
    )
    rows = list((await db.execute(stmt)).scalars().all())
    if not rows:
        return CartSummaryOut(
            customer_id=customer_id,
            items=[],
            total_items=0,
            total_quantity=0,
            subtotal="0.00",
            subtotal_cents=0,
            trace_id=trace_id_var.get(),
        )

    pids = list({r.product_id for r in rows})
    p_stmt = (
        select(Product)
        .where(Product.product_id.in_(pids))
        .options(
            selectinload(Product.category),
            selectinload(Product.images),
            selectinload(Product.inventory),
        )
    )
    products = {p.product_id: p for p in (await db.execute(p_stmt)).scalars().all()}

    mids = list({p.merchant_id for p in products.values()})
    merchants: dict[int, str] = {}
    if mids:
        m_rows = (
            await db.execute(
                select(Merchant.merchant_id, Merchant.merchant_name).where(Merchant.merchant_id.in_(mids))
            )
        ).all()
        merchants = {int(mid): str(mname) for mid, mname in m_rows}

    sku_ids = list({int(r.sku_id) for r in rows if r.sku_id is not None})
    skus: dict[int, ProductSku] = {}
    if sku_ids:
        s_rows = (
            await db.execute(select(ProductSku).where(ProductSku.sku_id.in_(sku_ids)))
        ).scalars().all()
        skus = {int(s.sku_id): s for s in s_rows}

    items: list[CartItemOut] = []
    subtotal_cents = 0
    total_qty = 0

    for row in rows:
        prod = products.get(row.product_id)
        if prod is None:
            items.append(
                CartItemOut(
                    cart_item_id=row.cart_item_id,
                    product_id=row.product_id,
                    sku_id=row.sku_id,
                    name=f"商品 #{row.product_id}（已移除）",
                    unit_price="0.00",
                    unit_price_cents=0,
                    quantity=row.quantity,
                    line_total="0.00",
                    line_total_cents=0,
                    available=0,
                    in_stock=False,
                    is_active=False,
                    selected_options=row.selected_options,
                    item_token=row.item_token,
                    warning="商品已下架或不存在",
                )
            )
            continue

        sku = skus.get(int(row.sku_id)) if row.sku_id is not None else None
        if row.sku_id is not None and sku is not None:
            unit_price_cents = int(sku.price_cents)
            available = int(sku.available)
            eff_active = bool(prod.is_active) and bool(sku.is_active)
            sku_code = sku.sku_code
            sku_specs = dict(sku.spec_combination or {})
        else:
            unit_price_cents = int(prod.price)
            available = prod.inventory.available if prod.inventory else 0
            eff_active = bool(prod.is_active) and (row.sku_id is None)
            sku_code = None
            sku_specs = None

        line_cents = unit_price_cents * int(row.quantity)
        subtotal_cents += line_cents
        total_qty += int(row.quantity)

        warning: str | None = None
        if not eff_active:
            warning = "商品或规格已下架"
        elif available <= 0:
            warning = "暂时缺货"
        elif row.quantity > available:
            warning = f"库存不足（当前仅剩 {available} 件）"

        images = [img.image.strip() for img in (prod.images or []) if img.image and img.image.strip()]
        items.append(
            CartItemOut(
                cart_item_id=row.cart_item_id,
                product_id=prod.product_id,
                sku_id=int(row.sku_id) if row.sku_id is not None else None,
                sku_code=sku_code,
                spec_combination=sku_specs,
                name=prod.product_name,
                category_id=prod.category_id,
                category_name=prod.category.category_name if prod.category else None,
                merchant_id=prod.merchant_id,
                merchant_name=merchants.get(prod.merchant_id),
                unit_price=cents_to_yuan_str(unit_price_cents),
                unit_price_cents=unit_price_cents,
                quantity=int(row.quantity),
                line_total=cents_to_yuan_str(line_cents),
                line_total_cents=line_cents,
                available=available,
                in_stock=eff_active and available > 0,
                is_active=eff_active,
                images=images,
                selected_options=row.selected_options,
                item_token=row.item_token,
                warning=warning,
            )
        )

    return CartSummaryOut(
        customer_id=customer_id,
        items=items,
        total_items=len(items),
        total_quantity=total_qty,
        subtotal=cents_to_yuan_str(subtotal_cents),
        subtotal_cents=subtotal_cents,
        trace_id=trace_id_var.get(),
    )


async def update_cart_item_quantity(
    db: AsyncSession, *, customer_id: int, cart_item_id: int, quantity: int
) -> CartSummaryOut:
    item = await db.get(CartItem, cart_item_id)
    if item is None or item.customer_id != customer_id:
        raise NotFoundError("购物车条目不存在")
    prod = await _load_product_live(db, item.product_id)
    if prod is None or not prod.is_active:
        raise AppError(
            code="PRODUCT_DELISTED",
            message="该商品已下架，无法修改数量",
            status_code=status.HTTP_409_CONFLICT,
        )
    if item.sku_id is not None:
        sku = await db.get(ProductSku, int(item.sku_id))
        if sku is None or not sku.is_active or int(sku.product_id) != int(prod.product_id):
            raise AppError(
                code="PRODUCT_DELISTED",
                message="该规格已下架，无法修改数量",
                status_code=status.HTTP_409_CONFLICT,
            )
        available = int(sku.available)
    else:
        available = prod.inventory.available if prod.inventory else 0
    if available < quantity:
        raise AppError(
            code="OUT_OF_STOCK",
            message=f"库存不足：当前可售 {available} 件，无法设为 {quantity} 件",
            status_code=status.HTTP_409_CONFLICT,
            details={"available": available, "requested": quantity},
        )
    item.quantity = quantity
    item.item_token = secrets.token_hex(16)
    await db.commit()
    return await get_enriched_cart(db, customer_id)


async def remove_cart_item(
    db: AsyncSession, *, customer_id: int, cart_item_id: int
) -> CartSummaryOut:
    item = await db.get(CartItem, cart_item_id)
    if item is None or item.customer_id != customer_id:
        raise NotFoundError("购物车条目不存在")
    await db.delete(item)
    await db.commit()
    return await get_enriched_cart(db, customer_id)


async def create_cart_confirmation_preview(
    db: AsyncSession,
    *,
    customer_id: int,
    product_id: int,
    quantity: int,
    sku_id: int | None = None,
    session_id: str | None = None,
    selected_options: str | None = None,
    ttl_seconds: int = CONFIRM_TTL_SECONDS,
) -> CartConfirmPreviewOut:
    """Create a pending single-use add-to-cart preview. NEVER writes to cartitem!"""
    if quantity < 1 or quantity > 99:
        raise AppError(
            code="INVALID_QUANTITY",
            message="加购数量须在 1 到 99 件之间",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    prod = await _load_product_live(db, product_id)
    if prod is None or not prod.is_active:
        raise AppError(
            code="PRODUCT_DELISTED",
            message="商品不存在或已下架，无法生成加购预览",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    sku: ProductSku | None = None
    if sku_id is not None:
        sku = await db.get(ProductSku, int(sku_id))
        if sku is None or int(sku.product_id) != int(prod.product_id) or not sku.is_active:
            raise AppError(
                code="SKU_UNAVAILABLE",
                message="所选规格不存在、不属于该商品或已下架",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        available = int(sku.available)
        price_cents = int(sku.price_cents)
        default_opt = format_spec_combination(sku.spec_combination)
        cart_sku_key = int(sku.sku_id)
    else:
        available = prod.inventory.available if prod.inventory else 0
        price_cents = int(prod.price)
        default_opt = "默认规格"
        cart_sku_key = 0

    existing = (
        await db.execute(
            select(CartItem).where(
                and_(
                    CartItem.customer_id == customer_id,
                    CartItem.product_id == product_id,
                    CartItem.cart_sku_key == cart_sku_key,
                )
            )
        )
    ).scalar_one_or_none()
    current_qty = int(existing.quantity) if existing else 0
    projected_qty = current_qty + quantity

    if available <= 0:
        raise AppError(
            code="OUT_OF_STOCK",
            message=f"「{prod.product_name}」当前暂时缺货（可售库存 0），无法生成加购预览",
            status_code=status.HTTP_409_CONFLICT,
            details={"available": 0, "product_id": product_id, "sku_id": sku_id},
        )
    if projected_qty > available:
        raise AppError(
            code="INSUFFICIENT_STOCK",
            message=(
                f"「{prod.product_name}」库存不足：购物车已有 {current_qty} 件，"
                f"再加 {quantity} 件共需 {projected_qty} 件，当前可售仅 {available} 件"
            ),
            status_code=status.HTTP_409_CONFLICT,
            details={
                "available": available,
                "current_cart_quantity": current_qty,
                "requested": quantity,
            },
        )

    token = f"ccf_{secrets.token_urlsafe(24)}"
    now = _utc_now_naive()
    expires_at = now + timedelta(seconds=ttl_seconds)
    opts = (selected_options or default_opt).strip() or default_opt
    fp = _compute_fingerprint(
        customer_id=customer_id,
        session_id=session_id,
        product_id=prod.product_id,
        quantity=quantity,
        quoted_price_cents=price_cents,
        selected_options=opts,
        sku_id=sku_id,
    )

    conf = CartConfirmation(
        token=token,
        customer_id=customer_id,
        session_id=session_id,
        product_id=prod.product_id,
        sku_id=int(sku.sku_id) if sku is not None else None,
        product_name_snapshot=prod.product_name,
        selected_options=opts,
        quantity=quantity,
        quoted_price=price_cents,
        request_fingerprint=fp,
        status="PENDING",
        expires_at=expires_at,
    )
    db.add(conf)
    await db.commit()

    line_cents = price_cents * quantity
    return CartConfirmPreviewOut(
        confirmation_token=token,
        status="PENDING",
        product_id=prod.product_id,
        sku_id=int(sku.sku_id) if sku is not None else None,
        product_name=prod.product_name,
        selected_options=opts,
        quantity=quantity,
        unit_price=cents_to_yuan_str(price_cents),
        unit_price_cents=price_cents,
        line_total=cents_to_yuan_str(line_cents),
        line_total_cents=line_cents,
        available=available,
        current_cart_quantity=current_qty,
        projected_cart_quantity=projected_qty,
        session_id=session_id,
        expires_at=_iso_utc(expires_at),
        message="已生成待确认加购预览（购物车尚未变更），请点击“确认加入购物车”后生效。",
    )


async def list_pending_confirmations(
    db: AsyncSession, *, customer_id: int, session_id: str | None = None
) -> list[CartConfirmPreviewOut]:
    """List caller's own recent pending confirmation previews in fixed <=3 SQL queries."""
    from app.models.entities import Inventory

    stmt = (
        select(CartConfirmation)
        .where(
            CartConfirmation.customer_id == customer_id,
            CartConfirmation.status == "PENDING",
        )
        .order_by(CartConfirmation.confirmation_id.desc())
        .limit(10)
    )
    if session_id:
        stmt = stmt.where(CartConfirmation.session_id == session_id)
    rows = list((await db.execute(stmt)).scalars().all())
    if not rows:
        return []

    pids = sorted({int(conf.product_id) for conf in rows})
    prod_rows = (
        await db.execute(
            select(Product.product_id, Product.product_name, Inventory.available)
            .outerjoin(Inventory, Product.product_id == Inventory.product_id)
            .where(Product.product_id.in_(pids))
        )
    ).all()
    prod_map: dict[int, tuple[str, int]] = {
        int(pid): (str(pname), int(avail or 0)) for pid, pname, avail in prod_rows
    }

    sku_ids = sorted({int(conf.sku_id) for conf in rows if conf.sku_id is not None})
    sku_avail_map: dict[int, int] = {}
    if sku_ids:
        sku_rows = (
            await db.execute(
                select(ProductSku.sku_id, ProductSku.available).where(ProductSku.sku_id.in_(sku_ids))
            )
        ).all()
        sku_avail_map = {int(sid): int(savail or 0) for sid, savail in sku_rows}

    cart_rows = (
        await db.execute(
            select(CartItem.product_id, CartItem.cart_sku_key, CartItem.quantity).where(
                and_(CartItem.customer_id == customer_id, CartItem.product_id.in_(pids))
            )
        )
    ).all()
    cart_qty_map: dict[tuple[int, int], int] = {
        (int(pid), int(skey)): int(qty) for pid, skey, qty in cart_rows
    }

    out: list[CartConfirmPreviewOut] = []
    for conf in rows:
        pname, prod_avail = prod_map.get(int(conf.product_id), (f"#{conf.product_id}", 0))
        conf_sku_id = int(conf.sku_id) if conf.sku_id is not None else None
        avail = sku_avail_map.get(conf_sku_id, 0) if conf_sku_id is not None else prod_avail
        curr_qty = cart_qty_map.get((int(conf.product_id), conf_sku_id or 0), 0)
        line_cents = int(conf.quoted_price) * int(conf.quantity)
        out.append(
            CartConfirmPreviewOut(
                confirmation_token=conf.token,
                status=conf.status,
                product_id=conf.product_id,
                sku_id=conf_sku_id,
                product_name=conf.product_name_snapshot or pname,
                selected_options=conf.selected_options or "默认规格",
                quantity=conf.quantity,
                unit_price=cents_to_yuan_str(conf.quoted_price),
                unit_price_cents=int(conf.quoted_price),
                line_total=cents_to_yuan_str(line_cents),
                line_total_cents=line_cents,
                available=avail,
                current_cart_quantity=curr_qty,
                projected_cart_quantity=curr_qty + conf.quantity,
                session_id=conf.session_id,
                expires_at=_iso_utc(conf.expires_at),
                reason_code=conf.reason_code,
                message="待确认预览（购物车尚未变更）",
            )
        )
    return out


async def confirm_cart_addition(
    db: AsyncSession,
    *,
    customer_id: int,
    token: str,
    session_id: str | None = None,
) -> CartConfirmResultOut:
    """Atomically and idempotently confirm a pending add-to-cart preview.

    - Same token clicked twice or sent concurrently -> ONLY adds once (e.g. 0 + 2 -> 2).
    - Expired, cancelled, tampered, mismatched user/session, price change, delist, or insufficient stock
      -> NEVER writes to cartitem; returns explicit reason and fresh_preview_required=True.
    """
    async with _maybe_sqlite_confirm_lock(db):
        conf = (
            await db.execute(select(CartConfirmation).where(CartConfirmation.token == token))
        ).scalar_one_or_none()
        if conf is None:
            raise NotFoundError("加购确认预览不存在")
        if conf.customer_id != customer_id:
            raise ForbiddenError("无权操作其他账号的加购预览（账号已切换或无权限）")
        if conf.session_id is not None and session_id is not None and conf.session_id != session_id:
            raise ForbiddenError("当前会话与加购预览不一致，请重新生成预览")

        now = _utc_now_naive()
        conf_sku_id = int(conf.sku_id) if conf.sku_id is not None else None
        conf_sku_key = conf_sku_id if conf_sku_id is not None else 0

        # Verify request fingerprint integrity if present
        if conf.request_fingerprint:
            expected_fp = _compute_fingerprint(
                customer_id=conf.customer_id,
                session_id=conf.session_id,
                product_id=conf.product_id,
                quantity=conf.quantity,
                quoted_price_cents=int(conf.quoted_price),
                selected_options=conf.selected_options,
                sku_id=conf_sku_id,
            )
            if conf.request_fingerprint != expected_fp:
                raise AppError(
                    code="PREVIEW_TAMPERED",
                    message="加购预览校验未通过，请重新生成预览",
                    status_code=status.HTTP_409_CONFLICT,
                )

        # Already consumed -> strict idempotent replay!
        if conf.status == "CONSUMED":
            existing = (
                await db.execute(
                    select(CartItem).where(
                        and_(
                            CartItem.customer_id == customer_id,
                            CartItem.product_id == conf.product_id,
                            CartItem.cart_sku_key == conf_sku_key,
                        )
                    )
                )
            ).scalar_one_or_none()
            prod = await _load_product_live(db, conf.product_id)
            sku = await db.get(ProductSku, conf_sku_id) if conf_sku_id is not None else None
            live_price_cents = (
                int(sku.price_cents)
                if sku is not None
                else (int(prod.price) if prod else int(conf.quoted_price))
            )
            cart = await get_enriched_cart(db, customer_id)
            return CartConfirmResultOut(
                status="CONSUMED",
                confirmation_token=conf.token,
                idempotent_replay=True,
                fresh_preview_required=False,
                reason_code="ALREADY_CONFIRMED",
                message="该加购预览已确认过，未重复加入购物车",
                product_id=conf.product_id,
                sku_id=conf_sku_id,
                quantity_requested=conf.quantity,
                quantity_added=0,
                final_quantity=int(existing.quantity) if existing else 0,
                unit_price=cents_to_yuan_str(live_price_cents),
                quoted_price=cents_to_yuan_str(conf.quoted_price),
                cart_item_id=existing.cart_item_id if existing else conf.cart_item_id,
                cart=cart,
                trace_id=trace_id_var.get(),
            )

        if conf.status == "CANCELLED":
            raise AppError(
                code="PREVIEW_CANCELLED",
                message="该加购预览已取消，不会写入购物车；如需购买请重新生成预览",
                status_code=status.HTTP_409_CONFLICT,
                details={"fresh_preview_required": True, "reason_code": "USER_CANCELLED"},
            )

        if conf.status == "EXPIRED" or conf.expires_at <= now:
            if conf.status == "PENDING":
                conf.status = "EXPIRED"
                conf.reason_code = "EXPIRED"
                await db.commit()
            raise AppError(
                code="PREVIEW_EXPIRED",
                message="该加购预览已过期，请重新生成预览并再次确认",
                status_code=status.HTTP_409_CONFLICT,
                details={"fresh_preview_required": True, "reason_code": "EXPIRED"},
            )

        if conf.status == "REJECTED":
            raise AppError(
                code=conf.reason_code or "PREVIEW_REJECTED",
                message="该加购预览已失效（商品状态或价格曾变更），请重新生成预览",
                status_code=status.HTTP_409_CONFLICT,
                details={"fresh_preview_required": True, "reason_code": conf.reason_code},
            )

        # Atomic conditional claim on PENDING row
        claim = await db.execute(
            update(CartConfirmation)
            .where(
                and_(
                    CartConfirmation.confirmation_id == conf.confirmation_id,
                    CartConfirmation.customer_id == customer_id,
                    CartConfirmation.status == "PENDING",
                )
            )
            .values(status="CONSUMED", consumed_at=now)
        )
        if claim.rowcount != 1:
            # Lost a race to another worker/request -> re-read and return idempotent replay if CONSUMED
            await db.rollback()
            fresh_conf = (
                await db.execute(select(CartConfirmation).where(CartConfirmation.token == token))
            ).scalar_one_or_none()
            if fresh_conf and fresh_conf.status == "CONSUMED":
                f_sku_id = int(fresh_conf.sku_id) if fresh_conf.sku_id is not None else None
                f_sku_key = f_sku_id if f_sku_id is not None else 0
                existing = (
                    await db.execute(
                        select(CartItem).where(
                            and_(
                                CartItem.customer_id == customer_id,
                                CartItem.product_id == fresh_conf.product_id,
                                CartItem.cart_sku_key == f_sku_key,
                            )
                        )
                    )
                ).scalar_one_or_none()
                prod = await _load_product_live(db, fresh_conf.product_id)
                sku = await db.get(ProductSku, f_sku_id) if f_sku_id is not None else None
                live_price_cents = (
                    int(sku.price_cents)
                    if sku is not None
                    else (int(prod.price) if prod else int(fresh_conf.quoted_price))
                )
                cart = await get_enriched_cart(db, customer_id)
                return CartConfirmResultOut(
                    status="CONSUMED",
                    confirmation_token=fresh_conf.token,
                    idempotent_replay=True,
                    fresh_preview_required=False,
                    reason_code="ALREADY_CONFIRMED",
                    message="该加购预览已确认过，未重复加入购物车",
                    product_id=fresh_conf.product_id,
                    sku_id=f_sku_id,
                    quantity_requested=fresh_conf.quantity,
                    quantity_added=0,
                    final_quantity=int(existing.quantity) if existing else 0,
                    unit_price=cents_to_yuan_str(live_price_cents),
                    quoted_price=cents_to_yuan_str(fresh_conf.quoted_price),
                    cart_item_id=existing.cart_item_id if existing else fresh_conf.cart_item_id,
                    cart=cart,
                    trace_id=trace_id_var.get(),
                )
            raise AppError(
                code="PREVIEW_NOT_PENDING",
                message="该加购预览状态已变更，请重新生成预览",
                status_code=status.HTTP_409_CONFLICT,
                details={"fresh_preview_required": True},
            )

        # Re-verify live product/SKU state, integer-cents price, and stock inside the same transaction!
        prod = await _load_product_live(db, conf.product_id)
        if prod is None or not prod.is_active:
            await db.execute(
                update(CartConfirmation)
                .where(CartConfirmation.confirmation_id == conf.confirmation_id)
                .values(status="REJECTED", reason_code="DELISTED", consumed_at=None)
            )
            await db.commit()
            raise AppError(
                code="PRODUCT_DELISTED",
                message="商品已下架或不存在，旧预览不能写入购物车，请重新选购",
                status_code=status.HTTP_409_CONFLICT,
                details={"fresh_preview_required": True, "reason_code": "DELISTED"},
            )

        sku: ProductSku | None = None
        if conf_sku_id is not None:
            sku = await db.get(ProductSku, conf_sku_id)
            if sku is None or not sku.is_active or int(sku.product_id) != int(prod.product_id):
                await db.execute(
                    update(CartConfirmation)
                    .where(CartConfirmation.confirmation_id == conf.confirmation_id)
                    .values(status="REJECTED", reason_code="DELISTED", consumed_at=None)
                )
                await db.commit()
                raise AppError(
                    code="PRODUCT_DELISTED",
                    message="所选规格已下架或不存在，请重新选购",
                    status_code=status.HTTP_409_CONFLICT,
                    details={"fresh_preview_required": True, "reason_code": "DELISTED"},
                )
            live_price_cents = int(sku.price_cents)
            available = int(sku.available)
        else:
            live_price_cents = int(prod.price)
            available = prod.inventory.available if prod.inventory else 0

        if live_price_cents != int(conf.quoted_price):
            old_p = cents_to_yuan_str(conf.quoted_price)
            new_p = cents_to_yuan_str(live_price_cents)
            await db.execute(
                update(CartConfirmation)
                .where(CartConfirmation.confirmation_id == conf.confirmation_id)
                .values(status="REJECTED", reason_code="PRICE_CHANGED", consumed_at=None)
            )
            await db.commit()
            raise AppError(
                code="PRICE_CHANGED",
                message=f"商品价格已变动（预览 ¥{old_p} → 当前 ¥{new_p}），请重新生成预览并再次确认",
                status_code=status.HTTP_409_CONFLICT,
                details={
                    "fresh_preview_required": True,
                    "reason_code": "PRICE_CHANGED",
                    "quoted_price": old_p,
                    "current_price": new_p,
                },
            )

        cart_item_stmt = select(CartItem).where(
            and_(
                CartItem.customer_id == customer_id,
                CartItem.product_id == conf.product_id,
                CartItem.cart_sku_key == conf_sku_key,
            )
        )
        if db.get_bind().dialect.name != "sqlite":
            cart_item_stmt = cart_item_stmt.with_for_update()
        existing = (await db.execute(cart_item_stmt)).scalar_one_or_none()
        curr_qty = int(existing.quantity) if existing else 0
        final_qty = curr_qty + int(conf.quantity)

        if available < final_qty:
            await db.execute(
                update(CartConfirmation)
                .where(CartConfirmation.confirmation_id == conf.confirmation_id)
                .values(status="REJECTED", reason_code="OUT_OF_STOCK", consumed_at=None)
            )
            await db.commit()
            raise AppError(
                code="OUT_OF_STOCK",
                message=(
                    f"商品库存不足（当前可售 {available} 件，购物车已有 {curr_qty} 件，"
                    f"无法再加 {conf.quantity} 件），请重新生成预览"
                ),
                status_code=status.HTTP_409_CONFLICT,
                details={
                    "fresh_preview_required": True,
                    "reason_code": "OUT_OF_STOCK",
                    "available": available,
                    "current_cart_quantity": curr_qty,
                    "requested": conf.quantity,
                },
            )

        # Write cart item atomically (savepoint guards concurrent first-time insert on PostgreSQL)
        if existing is None:
            try:
                async with db.begin_nested():
                    cart_item = CartItem(
                        customer_id=customer_id,
                        product_id=conf.product_id,
                        sku_id=conf_sku_id,
                        cart_sku_key=conf_sku_key,
                        quantity=final_qty,
                        selected_options=conf.selected_options,
                    )
                    db.add(cart_item)
                    await db.flush()
                    cart_item_id = cart_item.cart_item_id
            except IntegrityError as exc:
                raw_err = str(getattr(exc, "orig", exc)).lower()
                is_cart_dup = any(
                    k in raw_err for k in ("unique constraint", "duplicate key", "duplicate entry")
                ) and any(
                    tok in raw_err
                    for tok in ("idx_cart_product", "uq_cart_customer_product_sku", "cartitem.customerid")
                )
                if not is_cart_dup:
                    raise
                raced_stmt = select(CartItem).where(
                    and_(
                        CartItem.customer_id == customer_id,
                        CartItem.product_id == conf.product_id,
                        CartItem.cart_sku_key == conf_sku_key,
                    )
                )
                if db.get_bind().dialect.name != "sqlite":
                    raced_stmt = raced_stmt.with_for_update()
                existing = (await db.execute(raced_stmt)).scalar_one()
                curr_qty = int(existing.quantity)
                final_qty = curr_qty + int(conf.quantity)
                if available < final_qty:
                    await db.execute(
                        update(CartConfirmation)
                        .where(CartConfirmation.confirmation_id == conf.confirmation_id)
                        .values(status="REJECTED", reason_code="OUT_OF_STOCK", consumed_at=None)
                    )
                    await db.commit()
                    raise AppError(
                        code="OUT_OF_STOCK",
                        message=(
                            f"商品库存不足（当前可售 {available} 件，购物车已有 {curr_qty} 件，"
                            f"无法再加 {conf.quantity} 件），请重新生成预览"
                        ),
                        status_code=status.HTTP_409_CONFLICT,
                        details={
                            "fresh_preview_required": True,
                            "reason_code": "OUT_OF_STOCK",
                            "available": available,
                            "current_cart_quantity": curr_qty,
                            "requested": conf.quantity,
                        },
                    ) from None
                existing.quantity = final_qty
                existing.item_token = secrets.token_hex(16)
                if conf.selected_options:
                    existing.selected_options = conf.selected_options
                await db.flush()
                cart_item_id = existing.cart_item_id
        else:
            existing.quantity = final_qty
            existing.item_token = secrets.token_hex(16)
            if conf.selected_options:
                existing.selected_options = conf.selected_options
            await db.flush()
            cart_item_id = existing.cart_item_id

        await db.execute(
            update(CartConfirmation)
            .where(CartConfirmation.confirmation_id == conf.confirmation_id)
            .values(cart_item_id=cart_item_id)
        )
        await db.commit()

        cart = await get_enriched_cart(db, customer_id)
        return CartConfirmResultOut(
            status="CONSUMED",
            confirmation_token=conf.token,
            idempotent_replay=False,
            fresh_preview_required=False,
            message=f"已将「{prod.product_name}」×{conf.quantity} 加入购物车（当前共 {final_qty} 件）",
            product_id=conf.product_id,
            sku_id=conf_sku_id,
            quantity_requested=conf.quantity,
            quantity_added=conf.quantity,
            final_quantity=final_qty,
            unit_price=cents_to_yuan_str(live_price_cents),
            quoted_price=cents_to_yuan_str(conf.quoted_price),
            cart_item_id=cart_item_id,
            cart=cart,
            trace_id=trace_id_var.get(),
        )


async def cancel_cart_confirmation(
    db: AsyncSession,
    *,
    customer_id: int,
    token: str,
    session_id: str | None = None,
) -> CartConfirmPreviewOut:
    async with _maybe_sqlite_confirm_lock(db):
        conf = (
            await db.execute(select(CartConfirmation).where(CartConfirmation.token == token))
        ).scalar_one_or_none()
        if conf is None:
            raise NotFoundError("加购确认预览不存在")
        if conf.customer_id != customer_id:
            raise ForbiddenError("无权取消其他账号的加购预览")
        if conf.session_id is not None and session_id is not None and conf.session_id != session_id:
            raise ForbiddenError("当前会话与加购预览不一致")
        if conf.status == "CONSUMED":
            raise AppError(
                code="ALREADY_CONFIRMED",
                message="该预览已确认加购，无法取消预览（可在购物车中修改或移除）",
                status_code=status.HTTP_409_CONFLICT,
            )
        if conf.status == "PENDING":
            conf.status = "CANCELLED"
            conf.reason_code = "USER_CANCELLED"
            await db.commit()

        prod = await _load_product_live(db, conf.product_id)
        conf_sku_id = int(conf.sku_id) if conf.sku_id is not None else None
        if conf_sku_id is not None:
            sku = await db.get(ProductSku, conf_sku_id)
            avail = int(sku.available) if sku is not None else 0
        else:
            avail = prod.inventory.available if (prod and prod.inventory) else 0
        line_cents = int(conf.quoted_price) * int(conf.quantity)
        return CartConfirmPreviewOut(
            confirmation_token=conf.token,
            status=conf.status,
            product_id=conf.product_id,
            sku_id=conf_sku_id,
            product_name=conf.product_name_snapshot or (prod.product_name if prod else f"#{conf.product_id}"),
            selected_options=conf.selected_options or "默认规格",
            quantity=conf.quantity,
            unit_price=cents_to_yuan_str(conf.quoted_price),
            unit_price_cents=int(conf.quoted_price),
            line_total=cents_to_yuan_str(line_cents),
            line_total_cents=line_cents,
            available=avail,
            session_id=conf.session_id,
            expires_at=_iso_utc(conf.expires_at),
            reason_code=conf.reason_code,
            message="已取消该加购预览，购物车未发生变化。",
        )
