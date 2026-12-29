from __future__ import annotations

import asyncio
import json
import secrets
import weakref
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.logging import trace_id_var
from app.core.money import cents_to_yuan_str
from app.core.security import sha256_hex
from app.models.entities import (
    CartItem,
    IdempotencyKey,
    Inventory,
    Order,
    OrderItem,
    Payment,
    PaymentEvent,
    Product,
)
from app.modules.trade.schemas import (
    ExpectedOrderItem,
    MockPayResultOut,
    OrderCreateItemOverride,
    OrderCreateResultOut,
    OrderItemOut,
    OrderOut,
    OrderPreviewItemOut,
    OrderPreviewOut,
    PaymentEventOut,
    PaymentOut,
    ReconcileProductRow,
    ReconcileReportOut,
    TimeoutSweepOut,
)

DEFAULT_ORDER_TTL_SECONDS = 900  # 15 minutes
PROVIDER_MOCK = "mock_pay"

# Serialize SQLite write sections within a single event loop so concurrent orders/payments/cancels
# never raise spurious SQLITE_BUSY 500s while STILL using atomic conditional SQL updates.
_trade_locks_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _get_trade_write_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _trade_locks_by_loop.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _trade_locks_by_loop[loop] = lock
    return lock


def _utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC).isoformat()


def _normalize_expected_items(expected_items: list[ExpectedOrderItem] | None) -> list[list]:
    if not expected_items:
        return []
    return sorted(
        [
            int(it.cart_item_id),
            int(it.product_id),
            int(it.merchant_id) if it.merchant_id is not None else None,
            int(it.quantity),
            int(it.unit_price_cents),
            it.selected_options or None,
        ]
        for it in expected_items
    )


def _canonical_order_envelope(
    *,
    customer_id: int,
    cart_item_ids: list[int],
    override_map: dict[int, int],
    expected_total_cents: int | None,
    ttl_seconds: int | None,
    expected_items: list[ExpectedOrderItem] | None = None,
) -> dict:
    """Canonical request envelope identifying a distinct order-creation intent."""
    env: dict = {
        "customer_id": int(customer_id),
        "cart_item_ids": sorted(int(cid) for cid in set(cart_item_ids)),
        "item_overrides": sorted([int(cid), int(qty)] for cid, qty in override_map.items()),
        "expected_total_cents": int(expected_total_cents) if expected_total_cents is not None else None,
        "ttl_seconds": int(ttl_seconds) if ttl_seconds is not None else None,
    }
    if expected_items is not None:
        env["expected_items"] = _normalize_expected_items(expected_items)
    return env


def _canonical_order_hash(envelope: dict) -> str:
    """Canonical SHA-256 of the normalized order request envelope."""
    return sha256_hex(json.dumps(envelope, separators=(",", ":"), sort_keys=True))


async def _serialize_order(db: AsyncSession, order: Order) -> OrderOut:
    # Ensure items loaded
    i_rows = list(
        (
            await db.execute(
                select(OrderItem)
                .where(OrderItem.order_id == order.order_id)
                .order_by(OrderItem.product_id.asc(), OrderItem.order_item_id.asc())
            )
        )
        .scalars()
        .all()
    )
    p_rows = list(
        (
            await db.execute(
                select(Payment)
                .where(Payment.order_id == order.order_id)
                .order_by(Payment.payment_id.desc())
            )
        )
        .scalars()
        .all()
    )
    e_rows = list(
        (
            await db.execute(
                select(PaymentEvent)
                .where(PaymentEvent.order_id == order.order_id)
                .order_by(PaymentEvent.id.desc())
            )
        )
        .scalars()
        .all()
    )

    items_out = [
        OrderItemOut(
            order_item_id=it.order_item_id,
            product_id=it.product_id,
            product_name=it.product_name_snapshot or f"商品 #{it.product_id}",
            quantity=int(it.quantity),
            unit_price=cents_to_yuan_str(it.price),
            unit_price_cents=int(it.price),
            line_total=cents_to_yuan_str(int(it.price) * int(it.quantity)),
            line_total_cents=int(it.price) * int(it.quantity),
        )
        for it in i_rows
    ]
    payments_out = [
        PaymentOut(
            payment_no=p.payment_no,
            provider=p.provider,
            amount=cents_to_yuan_str(p.amount),
            amount_cents=int(p.amount),
            status=p.status,
            simulated_outcome=p.simulated_outcome,
            needs_manual_review=bool(p.needs_manual_review),
            last_error=p.last_error,
            created_at=_iso_utc(p.created_at) or "",
        )
        for p in p_rows
    ]
    events_out = [
        PaymentEventOut(
            event_id=e.event_id,
            provider=e.provider,
            event_type=e.event_type,
            amount=cents_to_yuan_str(e.amount),
            amount_cents=int(e.amount),
            anomaly_flag=e.anomaly_flag,
            processed_at=_iso_utc(e.processed_at) or "",
        )
        for e in e_rows
    ]

    return OrderOut(
        order_id=order.order_id,
        order_no=order.order_no or f"ORD-{order.order_id}",
        customer_id=order.customer_id,
        merchant_id=order.merchant_id,
        status=order.status,
        total=cents_to_yuan_str(order.total_price),
        total_cents=int(order.total_price),
        expires_at=_iso_utc(order.expires_at),
        paid_at=_iso_utc(order.paid_at),
        closing_at=_iso_utc(order.closing_at),
        closed_reason=order.closed_reason,
        created_at=_iso_utc(order.added_at) or "",
        is_mock_payment=True,
        items=items_out,
        payments=payments_out,
        payment_events=events_out,
    )


async def preview_checkout_from_cart(
    db: AsyncSession,
    *,
    customer_id: int,
    cart_item_ids: list[int],
) -> OrderPreviewOut:
    """Build live checkout quote from selected cart items WITHOUT reserving stock or mutating cart."""
    unique_ids = sorted(set(cart_item_ids))
    rows = list(
        (
            await db.execute(
                select(CartItem).where(
                    and_(CartItem.customer_id == customer_id, CartItem.cart_item_id.in_(unique_ids))
                )
            )
        )
        .scalars()
        .all()
    )
    if len(rows) != len(unique_ids):
        raise NotFoundError("部分选中购物车条目不存在或不属于当前账号")

    pids = sorted({r.product_id for r in rows})
    prods = {
        p.product_id: p
        for p in (
            await db.execute(
                select(Product)
                .where(Product.product_id.in_(pids))
                .options(selectinload(Product.inventory))
            )
        )
        .scalars()
        .all()
    }

    items: list[OrderPreviewItemOut] = []
    issues: list[str] = []
    total_cents = 0
    total_qty = 0

    for row in sorted(rows, key=lambda r: (r.product_id, r.cart_item_id)):
        prod = prods.get(row.product_id)
        if prod is None:
            issues.append(f"商品 #{row.product_id} 不存在")
            items.append(
                OrderPreviewItemOut(
                    cart_item_id=row.cart_item_id,
                    product_id=row.product_id,
                    product_name=f"商品 #{row.product_id}",
                    quantity=row.quantity,
                    unit_price="0.00",
                    unit_price_cents=0,
                    line_total="0.00",
                    line_total_cents=0,
                    available=0,
                    is_active=False,
                    ok=False,
                    issue="商品不存在",
                )
            )
            continue

        available = prod.inventory.available if prod.inventory else 0
        line_cents = int(prod.price) * int(row.quantity)
        total_cents += line_cents
        total_qty += int(row.quantity)
        issue: str | None = None
        if not prod.is_active:
            issue = "商品已下架"
        elif available < row.quantity:
            issue = f"库存不足（当前可售 {available} 件，需 {row.quantity} 件）"
        if issue:
            issues.append(f"「{prod.product_name}」：{issue}")

        items.append(
            OrderPreviewItemOut(
                cart_item_id=row.cart_item_id,
                product_id=prod.product_id,
                merchant_id=int(prod.merchant_id),
                product_name=prod.product_name,
                quantity=int(row.quantity),
                unit_price=cents_to_yuan_str(prod.price),
                unit_price_cents=int(prod.price),
                line_total=cents_to_yuan_str(line_cents),
                line_total_cents=line_cents,
                available=available,
                is_active=bool(prod.is_active),
                ok=issue is None,
                issue=issue,
            )
        )

    merchant_ids = sorted({int(p.merchant_id) for p in prods.values() if p is not None})
    merchant_conflict = len(merchant_ids) > 1
    if merchant_conflict:
        issues.append("请按商家分别结算（当前选中商品分属多个商家）")

    return OrderPreviewOut(
        items=items,
        total_quantity=total_qty,
        total_cents=total_cents,
        total=cents_to_yuan_str(total_cents),
        merchant_id=merchant_ids[0] if len(merchant_ids) == 1 else None,
        merchant_ids=merchant_ids,
        merchant_conflict=merchant_conflict,
        can_submit=(len(issues) == 0) and (not merchant_conflict),
        issues=issues,
        ttl_seconds=DEFAULT_ORDER_TTL_SECONDS,
        trace_id=trace_id_var.get(),
    )


async def create_order_from_cart(
    db: AsyncSession,
    *,
    customer_id: int,
    idem_key: str,
    cart_item_ids: list[int],
    expected_total_cents: int | None = None,
    expected_items: list[ExpectedOrderItem] | None = None,
    item_quantities: list[OrderCreateItemOverride] | None = None,
    ttl_seconds: int | None = None,
) -> OrderCreateResultOut:
    """Create a PENDING order atomically with persistent Idempotency-Key & sorted product_id reservation."""
    clean_key = (idem_key or "").strip()
    if len(clean_key) < 8 or len(clean_key) > 128:
        raise AppError(
            code="INVALID_IDEMPOTENCY_KEY",
            message="提交标识 Idempotency-Key 长度须在 8–128 字符之间",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    unique_ids = sorted(set(cart_item_ids))
    override_map = {ov.cart_item_id: int(ov.quantity) for ov in (item_quantities or [])}
    expected_by_cid: dict[int, ExpectedOrderItem] | None = None
    if expected_items is not None:
        expected_ids = [int(it.cart_item_id) for it in expected_items]
        if len(set(expected_ids)) != len(expected_ids) or sorted(expected_ids) != unique_ids:
            raise AppError(
                code="INVALID_EXPECTED_ITEMS",
                message="确认明细与选中购物车条目不一致，请重新核价后提交",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        expected_by_cid = {int(it.cart_item_id): it for it in expected_items}

    async with _get_trade_write_lock():
        # 1. Check idempotency key FIRST (before touching cart — works even after restart or cart removal!).
        existing_idem = (
            await db.execute(
                select(IdempotencyKey).where(
                    and_(
                        IdempotencyKey.customer_id == customer_id,
                        IdempotencyKey.idem_key == clean_key,
                    )
                )
            )
        ).scalar_one_or_none()

        # Fetch requested cart rows to compute canonical hash when key not yet recorded
        cart_rows = list(
            (
                await db.execute(
                    select(CartItem).where(
                        and_(
                            CartItem.customer_id == customer_id,
                            CartItem.cart_item_id.in_(unique_ids),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )

        incoming_envelope = _canonical_order_envelope(
            customer_id=customer_id,
            cart_item_ids=unique_ids,
            override_map=override_map,
            expected_total_cents=expected_total_cents,
            ttl_seconds=ttl_seconds,
            expected_items=expected_items,
        )
        req_hash = _canonical_order_hash(incoming_envelope)

        if existing_idem is not None:
            stored_payload: dict | None = None
            if existing_idem.request_payload_json:
                try:
                    parsed = json.loads(existing_idem.request_payload_json)
                    if isinstance(parsed, dict):
                        stored_payload = parsed
                except ValueError:
                    stored_payload = None

            matched = False
            if stored_payload is not None and isinstance(stored_payload.get("envelope"), dict):
                # 1. Exact envelope equality (includes expected_items when supplied!)
                if stored_payload["envelope"] == incoming_envelope and existing_idem.request_hash == req_hash:
                    matched = True
                    # 2. If caller did NOT bind explicit expected_items (legacy callers), still reject
                    # when SQLite reused the cart_item_id for a different product or quantity!
                    # When expected_items IS supplied and matches the stored envelope verbatim,
                    # an explicit retry of A unambiguously replays A's original order even if row 1
                    # was later reused by B in the cart (never touching B!).
                    if expected_by_cid is None:
                        resolved_map = {
                            int(row[0]): (int(row[1]), int(row[2]))
                            for row in (stored_payload.get("resolved_items") or [])
                            if isinstance(row, list) and len(row) == 3
                        }
                        for r in cart_rows:
                            eff_qty = override_map.get(r.cart_item_id, int(r.quantity))
                            expected_pair = resolved_map.get(int(r.cart_item_id))
                            if expected_pair is None or expected_pair != (int(r.product_id), eff_qty):
                                matched = False
                                break
            else:
                # Legacy rows without request_payload_json: strict hash equality only (no loose fallback!)
                matched = existing_idem.request_hash == req_hash

            if not matched:
                raise AppError(
                    code="IDEMPOTENCY_KEY_REUSED",
                    message="同一提交标识（Idempotency-Key）已被用于不同请求内容，请重新生成新的提交标识",
                    status_code=status.HTTP_409_CONFLICT,
                )
            if existing_idem.order_id is not None:
                orig_order = await db.get(Order, existing_idem.order_id)
                if orig_order is not None:
                    out_order = await _serialize_order(db, orig_order)
                    rem = len(
                        (
                            await db.execute(
                                select(CartItem.cart_item_id).where(CartItem.customer_id == customer_id)
                            )
                        ).all()
                    )
                    return OrderCreateResultOut(
                        order=out_order,
                        idempotent_replay=True,
                        remaining_cart_count=rem,
                        message="检测到重复提交（幂等恢复）：已返回原订单，未重复下单或重复预留库存。",
                        trace_id=trace_id_var.get(),
                    )

        # 2. Validate selected cart rows belong to caller
        if len(cart_rows) != len(unique_ids):
            raise NotFoundError("部分选中购物车条目不存在或不属于当前账号")

        # Resolve effective quantities & sort deterministically by product_id ASC (deadlock-free!)
        qty_by_cart_id = {r.cart_item_id: override_map.get(r.cart_item_id, int(r.quantity)) for r in cart_rows}
        # Merge duplicate product_ids if any, preserving sorted ascending order
        ordered_rows = sorted(cart_rows, key=lambda r: (r.product_id, r.cart_item_id))
        qty_by_pid: dict[int, int] = {}
        for r in ordered_rows:
            q = qty_by_cart_id[r.cart_item_id]
            if q < 1 or q > 99:
                raise AppError(
                    code="INVALID_QUANTITY",
                    message="下单数量须在 1–99 件之间",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            qty_by_pid[r.product_id] = qty_by_pid.get(r.product_id, 0) + q

        sorted_pids = sorted(qty_by_pid.keys())
        prods = {
            p.product_id: p
            for p in (
                await db.execute(
                    select(Product)
                    .where(Product.product_id.in_(sorted_pids))
                    .options(selectinload(Product.inventory))
                )
            )
            .scalars()
            .all()
        }

        # 3. Validate live product status, expected item bindings, single-merchant ownership, price, and stock BEFORE writing anything
        if expected_by_cid is not None:
            for r in ordered_rows:
                exp = expected_by_cid[int(r.cart_item_id)]
                prod = prods.get(r.product_id)
                eff_qty = qty_by_cart_id[r.cart_item_id]
                if (
                    int(r.product_id) != int(exp.product_id)
                    or eff_qty != int(exp.quantity)
                    or (exp.selected_options is not None and exp.selected_options != "")
                    or prod is None
                    or not prod.is_active
                    or (exp.merchant_id is not None and int(prod.merchant_id) != int(exp.merchant_id))
                    or int(prod.price) != int(exp.unit_price_cents)
                ):
                    raise AppError(
                        code="CHECKOUT_ITEM_MISMATCH",
                        message="购物车中的商品、规格、数量或单价已发生变化，原请求已拦截，请重新勾选并核价确认",
                        status_code=status.HTTP_409_CONFLICT,
                        details={
                            "cart_item_id": int(r.cart_item_id),
                            "expected_product_id": int(exp.product_id),
                            "actual_product_id": int(r.product_id),
                            "expected_quantity": int(exp.quantity),
                            "actual_quantity": eff_qty,
                            "expected_unit_price_cents": int(exp.unit_price_cents),
                            "actual_unit_price_cents": int(prod.price) if prod is not None else None,
                        },
                    )

        total_cents = 0
        distinct_merchant_ids: set[int] = set()
        for pid in sorted_pids:
            prod = prods.get(pid)
            if prod is None or not prod.is_active:
                raise AppError(
                    code="PRODUCT_DELISTED",
                    message=f"商品 #{pid} 已下架或不可购买，订单未创建，购物车已保留",
                    status_code=status.HTTP_409_CONFLICT,
                    details={"product_id": pid},
                )
            distinct_merchant_ids.add(int(prod.merchant_id))
            total_cents += int(prod.price) * qty_by_pid[pid]

        if len(distinct_merchant_ids) > 1:
            raise AppError(
                code="CROSS_MERCHANT_CHECKOUT",
                message="请按商家分别结算（当前选中商品分属多个商家，订单未创建且购物车已保留）",
                status_code=status.HTTP_409_CONFLICT,
                details={"merchant_ids": sorted(distinct_merchant_ids)},
            )

        if expected_total_cents is not None and total_cents != expected_total_cents:
            raise AppError(
                code="PRICE_CHANGED",
                message=(
                    f"商品价格已变动（原确认总价 ¥{cents_to_yuan_str(expected_total_cents)} "
                    f"→ 最新实时总价 ¥{cents_to_yuan_str(total_cents)}），请重新核对并确认下单"
                ),
                status_code=status.HTTP_409_CONFLICT,
                details={
                    "expected_total_cents": expected_total_cents,
                    "current_total_cents": total_cents,
                    "current_total": cents_to_yuan_str(total_cents),
                },
            )

        # 4. Atomic transaction: reserve inventory in sorted product_id ASC order -> insert order -> items -> delete ONLY selected cart items -> insert idempotency key!
        try:
            for pid in sorted_pids:
                q = qty_by_pid[pid]
                upd = await db.execute(
                    update(Inventory)
                    .where(and_(Inventory.product_id == pid, Inventory.available >= q))
                    .values(
                        available=Inventory.available - q,
                        reserved=Inventory.reserved + q,
                    )
                )
                if upd.rowcount != 1:
                    prod_name = prods[pid].product_name
                    avail = int(prods[pid].inventory.available) if prods[pid].inventory else 0
                    await db.rollback()
                    raise AppError(
                        code="OUT_OF_STOCK",
                        message=f"「{prod_name}」库存不足（当前可售 {avail} 件，需 {q} 件），已整单回滚并保留购物车",
                        status_code=status.HTTP_409_CONFLICT,
                        details={"product_id": pid, "available": avail, "requested": q},
                    )

            now = _utc_now_naive()
            expires_at = now + timedelta(seconds=ttl_seconds or DEFAULT_ORDER_TTL_SECONDS)
            first_merchant_id = prods[sorted_pids[0]].merchant_id
            order_no = f"ORD{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

            order = Order(
                order_no=order_no,
                customer_id=customer_id,
                merchant_id=first_merchant_id,
                total_price=total_cents,
                status="PENDING",
                expires_at=expires_at,
            )
            db.add(order)
            await db.flush()

            for pid in sorted_pids:
                prod = prods[pid]
                db.add(
                    OrderItem(
                        order_id=order.order_id,
                        product_id=pid,
                        product_name_snapshot=prod.product_name,
                        quantity=qty_by_pid[pid],
                        price=int(prod.price),
                    )
                )

            # Delete ONLY the selected cart items (leave unselected items untouched!)
            await db.execute(
                delete(CartItem).where(
                    and_(
                        CartItem.customer_id == customer_id,
                        CartItem.cart_item_id.in_(unique_ids),
                    )
                )
            )

            resolved_snapshot = sorted(
                [int(r.cart_item_id), int(r.product_id), int(qty_by_cart_id[r.cart_item_id])]
                for r in ordered_rows
            )
            payload_json = json.dumps(
                {
                    "envelope": incoming_envelope,
                    "resolved_items": resolved_snapshot,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
            db.add(
                IdempotencyKey(
                    customer_id=customer_id,
                    idem_key=clean_key,
                    request_hash=req_hash,
                    request_payload_json=payload_json,
                    order_id=order.order_id,
                )
            )
            await db.commit()
        except AppError:
            raise
        except Exception as exc:
            await db.rollback()
            raise AppError(
                code="ORDER_CREATE_FAILED",
                message="下单失败，事务已完整回滚，购物车未被修改",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            ) from exc

        await db.refresh(order)
        out_order = await _serialize_order(db, order)
        remaining = len(
            (
                await db.execute(
                    select(CartItem.cart_item_id).where(CartItem.customer_id == customer_id)
                )
            ).all()
        )
        return OrderCreateResultOut(
            order=out_order,
            idempotent_replay=False,
            remaining_cart_count=remaining,
            message=f"下单成功（待支付）：订单号 {out_order.order_no}，已预留库存，金额 ¥{out_order.total}。",
            trace_id=trace_id_var.get(),
        )


async def list_customer_orders(db: AsyncSession, customer_id: int, limit: int = 30) -> list[OrderOut]:
    rows = list(
        (
            await db.execute(
                select(Order)
                .where(Order.customer_id == customer_id)
                .order_by(Order.order_id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [await _serialize_order(db, o) for o in rows]


async def get_customer_order(db: AsyncSession, *, customer_id: int, order_ref: int | str) -> OrderOut:
    order: Order | None = None
    if isinstance(order_ref, int) or str(order_ref).isdigit():
        order = await db.get(Order, int(order_ref))
    else:
        order = (
            await db.execute(select(Order).where(Order.order_no == str(order_ref).strip()))
        ).scalar_one_or_none()
    if order is None:
        raise NotFoundError("订单不存在")
    if order.customer_id != customer_id:
        raise ForbiddenError("无权查看其他账号的订单")
    return await _serialize_order(db, order)


async def _release_order_inventory(db: AsyncSession, order_id: int) -> None:
    items = list(
        (
            await db.execute(
                select(OrderItem)
                .where(OrderItem.order_id == order_id)
                .order_by(OrderItem.product_id.asc())
            )
        )
        .scalars()
        .all()
    )
    for it in items:
        upd = await db.execute(
            update(Inventory)
            .where(and_(Inventory.product_id == it.product_id, Inventory.reserved >= it.quantity))
            .values(
                reserved=Inventory.reserved - it.quantity,
                available=Inventory.available + it.quantity,
            )
        )
        if upd.rowcount != 1:
            raise RuntimeError(f"Inventory release invariant violated for product {it.product_id}")


async def _commit_order_inventory_sold(db: AsyncSession, order_id: int) -> None:
    items = list(
        (
            await db.execute(
                select(OrderItem)
                .where(OrderItem.order_id == order_id)
                .order_by(OrderItem.product_id.asc())
            )
        )
        .scalars()
        .all()
    )
    for it in items:
        upd = await db.execute(
            update(Inventory)
            .where(and_(Inventory.product_id == it.product_id, Inventory.reserved >= it.quantity))
            .values(
                reserved=Inventory.reserved - it.quantity,
                sold=Inventory.sold + it.quantity,
            )
        )
        if upd.rowcount != 1:
            raise RuntimeError(f"Inventory sold invariant violated for product {it.product_id}")


async def mock_pay_order(
    db: AsyncSession,
    *,
    customer_id: int,
    order_id: int,
    event_id: str | None = None,
    amount_cents: int | None = None,
    simulated_outcome: str = "succeeded",
) -> MockPayResultOut:
    """Process a local MOCK payment event atomically with event dedupe and anomaly audit trail."""
    ev_id = (event_id or "").strip() or f"mev_{secrets.token_hex(10)}"

    async with _get_trade_write_lock():
        order = await db.get(Order, order_id)
        if order is None:
            raise NotFoundError("订单不存在")
        if order.customer_id != customer_id:
            raise ForbiddenError("无权支付其他账号的订单")

        # 1. Event deduplication check (UNIQUE provider + event_id)
        existing_ev = (
            await db.execute(
                select(PaymentEvent).where(
                    and_(PaymentEvent.provider == PROVIDER_MOCK, PaymentEvent.event_id == ev_id)
                )
            )
        ).scalar_one_or_none()
        if existing_ev is not None:
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=existing_ev.payment_no,
                event_id=ev_id,
                duplicate_event=True,
                duplicate_payment_blocked=True,
                anomaly_flag=existing_ev.anomaly_flag,
                message="该模拟支付事件已处理过（事件去重），未重复成交或变更库存。",
                trace_id=trace_id_var.get(),
            )

        now = _utc_now_naive()
        pay_amount = int(order.total_price) if amount_cents is None else int(amount_cents)
        payment_no = f"MPAY{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"

        # 2. Amount mismatch check -> NEVER mark paid, log anomaly event
        if pay_amount != int(order.total_price):
            db.add(
                PaymentEvent(
                    provider=PROVIDER_MOCK,
                    event_id=ev_id,
                    payment_no=payment_no,
                    order_id=order.order_id,
                    event_type="PAYMENT_AMOUNT_MISMATCH",
                    amount=pay_amount,
                    currency="CNY",
                    payload_json=json.dumps({"expected": int(order.total_price), "received": pay_amount}),
                    anomaly_flag="AMOUNT_MISMATCH",
                )
            )
            await db.commit()
            raise AppError(
                code="PAYMENT_AMOUNT_MISMATCH",
                message=(
                    f"模拟支付金额不符（订单应付 ¥{cents_to_yuan_str(order.total_price)}，"
                    f"传入 ¥{cents_to_yuan_str(pay_amount)}），已记录异常事件，未修改订单状态"
                ),
                status_code=status.HTTP_409_CONFLICT,
                details={
                    "expected_cents": int(order.total_price),
                    "received_cents": pay_amount,
                    "event_id": ev_id,
                    "anomaly_flag": "AMOUNT_MISMATCH",
                },
            )

        # 3. Simulated failure leaves order PENDING & inventory reserved
        if simulated_outcome == "failed":
            db.add(
                Payment(
                    payment_no=payment_no,
                    order_id=order.order_id,
                    customer_id=customer_id,
                    provider=PROVIDER_MOCK,
                    amount=pay_amount,
                    status="FAILED",
                    simulated_outcome="failed",
                    last_error="模拟支付失败（演示场景）",
                )
            )
            db.add(
                PaymentEvent(
                    provider=PROVIDER_MOCK,
                    event_id=ev_id,
                    payment_no=payment_no,
                    order_id=order.order_id,
                    event_type="PAYMENT_FAILED",
                    amount=pay_amount,
                    currency="CNY",
                    payload_json=json.dumps({"simulated_outcome": "failed"}),
                )
            )
            await db.commit()
            await db.refresh(order)
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=payment_no,
                event_id=ev_id,
                message="模拟支付失败：订单保持待支付，库存预留未释放，可重新尝试模拟支付或取消订单。",
                trace_id=trace_id_var.get(),
            )

        # 4. Atomic conditional transition: PENDING -> PAID
        # If order is already expired past expires_at, close it instead of accepting late pay!
        if order.status == "PENDING" and order.expires_at is not None and order.expires_at <= now:
            close_claim = await db.execute(
                update(Order)
                .where(and_(Order.order_id == order.order_id, Order.status == "PENDING"))
                .values(status="CLOSED_TIMEOUT", closing_at=now, closed_reason="支付时已超过有效期")
            )
            if close_claim.rowcount == 1:
                await _release_order_inventory(db, order.order_id)
            db.add(
                PaymentEvent(
                    provider=PROVIDER_MOCK,
                    event_id=ev_id,
                    payment_no=payment_no,
                    order_id=order.order_id,
                    event_type="PAYMENT_LATE_AFTER_TIMEOUT",
                    amount=pay_amount,
                    currency="CNY",
                    payload_json=json.dumps({"reason": "expired_at_payment"}),
                    anomaly_flag="LATE_PAYMENT_AFTER_CLOSE",
                )
            )
            await db.commit()
            await db.refresh(order)
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=payment_no,
                event_id=ev_id,
                duplicate_payment_blocked=True,
                anomaly_flag="LATE_PAYMENT_AFTER_CLOSE",
                message="订单已超时关闭，预留库存已释放；迟到的模拟支付已记录异常事件，订单不会重新打开。",
                trace_id=trace_id_var.get(),
            )

        claim = await db.execute(
            update(Order)
            .where(and_(Order.order_id == order.order_id, Order.status == "PENDING"))
            .values(status="PAID", paid_at=now)
        )
        if claim.rowcount == 1:
            await _commit_order_inventory_sold(db, order.order_id)
            db.add(
                Payment(
                    payment_no=payment_no,
                    order_id=order.order_id,
                    customer_id=customer_id,
                    provider=PROVIDER_MOCK,
                    amount=pay_amount,
                    status="SUCCEEDED",
                    simulated_outcome="succeeded",
                )
            )
            db.add(
                PaymentEvent(
                    provider=PROVIDER_MOCK,
                    event_id=ev_id,
                    payment_no=payment_no,
                    order_id=order.order_id,
                    event_type="PAYMENT_SUCCEEDED",
                    amount=pay_amount,
                    currency="CNY",
                    payload_json=json.dumps({"simulated_outcome": "succeeded"}),
                )
            )
            await db.commit()
            await db.refresh(order)
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=payment_no,
                event_id=ev_id,
                message=f"模拟支付成功（mock_pay）：订单 {out_order.order_no} 已支付，预留库存已转为成交。",
                trace_id=trace_id_var.get(),
            )

        # Lost race or order already terminal (PAID / CANCELLED / CLOSED_TIMEOUT): record anomaly, NO mutation!
        await db.refresh(order)
        if order.status == "PAID":
            flag = "DUPLICATE_SUCCESS"
            msg = "订单已支付（拦截重复成功事件），已记录异常事件，未重复扣减或成交库存。"
        elif order.status == "CANCELLED":
            flag = "LATE_PAYMENT_AFTER_CANCEL"
            msg = "订单已取消，迟到的模拟支付成功通知已记录异常事件，不会重新打开订单。"
        else:
            flag = "LATE_PAYMENT_AFTER_CLOSE"
            msg = "订单已超时关闭，迟到的模拟支付成功通知已记录异常事件，不会重新打开订单。"

        db.add(
            Payment(
                payment_no=payment_no,
                order_id=order.order_id,
                customer_id=customer_id,
                provider=PROVIDER_MOCK,
                amount=pay_amount,
                status="CLOSED",
                needs_manual_review=True,
                simulated_outcome="succeeded",
                last_error=flag,
            )
        )
        db.add(
            PaymentEvent(
                provider=PROVIDER_MOCK,
                event_id=ev_id,
                payment_no=payment_no,
                order_id=order.order_id,
                event_type="PAYMENT_ANOMALY",
                amount=pay_amount,
                currency="CNY",
                payload_json=json.dumps({"order_status": order.status}),
                anomaly_flag=flag,
            )
        )
        await db.commit()
        out_order = await _serialize_order(db, order)
        return MockPayResultOut(
            order=out_order,
            payment_no=payment_no,
            event_id=ev_id,
            duplicate_payment_blocked=True,
            anomaly_flag=flag,
            message=msg,
            trace_id=trace_id_var.get(),
        )


async def cancel_customer_order(
    db: AsyncSession,
    *,
    customer_id: int,
    order_id: int,
    reason: str = "用户主动取消",
) -> OrderOut:
    async with _get_trade_write_lock():
        order = await db.get(Order, order_id)
        if order is None:
            raise NotFoundError("订单不存在")
        if order.customer_id != customer_id:
            raise ForbiddenError("无权取消其他账号的订单")

        now = _utc_now_naive()
        claim = await db.execute(
            update(Order)
            .where(and_(Order.order_id == order.order_id, Order.status == "PENDING"))
            .values(status="CANCELLED", closing_at=now, closed_reason=reason[:120])
        )
        if claim.rowcount == 1:
            await _release_order_inventory(db, order.order_id)
            await db.commit()
            await db.refresh(order)
            return await _serialize_order(db, order)

        await db.refresh(order)
        if order.status == "CANCELLED":
            # Idempotent cancel: already cancelled, NEVER double-releases stock!
            return await _serialize_order(db, order)
        raise AppError(
            code="ORDER_NOT_CANCELLABLE",
            message=f"订单当前状态为 {order.status}，无法取消（仅待支付订单可取消）",
            status_code=status.HTTP_409_CONFLICT,
        )


async def close_expired_orders(db: AsyncSession, *, now_override: datetime | None = None) -> TimeoutSweepOut:
    """Close all expired PENDING orders atomically and restore their reserved stock exactly once."""
    now = now_override or _utc_now_naive()
    closed_ids: list[int] = []
    async with _get_trade_write_lock():
        expired_ids = list(
            (
                await db.execute(
                    select(Order.order_id)
                    .where(
                        and_(
                            Order.status == "PENDING",
                            Order.expires_at.is_not(None),
                            Order.expires_at <= now,
                        )
                    )
                    .order_by(Order.order_id.asc())
                )
            )
            .scalars()
            .all()
        )
        for oid in expired_ids:
            claim = await db.execute(
                update(Order)
                .where(and_(Order.order_id == oid, Order.status == "PENDING"))
                .values(status="CLOSED_TIMEOUT", closing_at=now, closed_reason="超时未支付自动关闭")
            )
            if claim.rowcount == 1:
                await _release_order_inventory(db, oid)
                closed_ids.append(int(oid))
        if closed_ids:
            await db.commit()
    return TimeoutSweepOut(
        closed_count=len(closed_ids),
        closed_order_ids=closed_ids,
        trace_id=trace_id_var.get(),
    )


async def build_reconcile_report(db: AsyncSession) -> ReconcileReportOut:
    """Verify inventory conservation (reserved matches PENDING orders, sold matches PAID orders) & list anomaly events."""
    orders = list((await db.execute(select(Order))).scalars().all())
    order_status_by_id = {o.order_id: o.status for o in orders}
    items = list((await db.execute(select(OrderItem))).scalars().all())

    exp_reserved: dict[int, int] = {}
    exp_sold: dict[int, int] = {}
    for it in items:
        st = order_status_by_id.get(it.order_id)
        if st == "PENDING":
            exp_reserved[it.product_id] = exp_reserved.get(it.product_id, 0) + int(it.quantity)
        elif st == "PAID":
            exp_sold[it.product_id] = exp_sold.get(it.product_id, 0) + int(it.quantity)

    inv_rows = list(
        (
            await db.execute(
                select(Inventory, Product.product_name)
                .join(Product, Inventory.product_id == Product.product_id)
                .order_by(Inventory.product_id.asc())
            )
        ).all()
    )

    mismatches: list[ReconcileProductRow] = []
    for inv, pname in inv_rows:
        er = exp_reserved.get(inv.product_id, 0)
        es = exp_sold.get(inv.product_id, 0)
        balanced = (int(inv.reserved) == er) and (int(inv.sold) == es) and int(inv.available) >= 0
        if not balanced:
            mismatches.append(
                ReconcileProductRow(
                    product_id=inv.product_id,
                    product_name=pname,
                    available=int(inv.available),
                    reserved=int(inv.reserved),
                    sold=int(inv.sold),
                    total_tracked=int(inv.available) + int(inv.reserved) + int(inv.sold),
                    expected_reserved=er,
                    expected_sold=es,
                    balanced=False,
                )
            )

    anomalies = list(
        (
            await db.execute(
                select(PaymentEvent)
                .where(PaymentEvent.anomaly_flag.is_not(None))
                .order_by(PaymentEvent.id.desc())
            )
        )
        .scalars()
        .all()
    )

    pending_cnt = sum(1 for o in orders if o.status == "PENDING")
    paid_cnt = sum(1 for o in orders if o.status == "PAID")
    closed_cnt = sum(1 for o in orders if o.status in ("CANCELLED", "CLOSED_TIMEOUT"))

    return ReconcileReportOut(
        checked_at=_iso_utc(_utc_now_naive()) or "",
        all_inventory_balanced=len(mismatches) == 0,
        mismatched_products=mismatches,
        tracked_products_count=len(inv_rows),
        pending_orders_count=pending_cnt,
        paid_orders_count=paid_cnt,
        cancelled_or_timeout_orders_count=closed_cnt,
        anomaly_events_count=len(anomalies),
        anomaly_events=[
            PaymentEventOut(
                event_id=e.event_id,
                provider=e.provider,
                event_type=e.event_type,
                amount=cents_to_yuan_str(e.amount),
                amount_cents=int(e.amount),
                anomaly_flag=e.anomaly_flag,
                processed_at=_iso_utc(e.processed_at) or "",
            )
            for e in anomalies
        ],
        trace_id=trace_id_var.get(),
    )
