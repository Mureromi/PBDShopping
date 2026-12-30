from __future__ import annotations

import asyncio
import json
import secrets
import time
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import String, and_, cast, delete, func, literal, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload, selectinload

from app.core.config import get_settings
from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.logging import get_logger, trace_id_var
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
    ProductSku,
    User,
    UserAddress,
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
    ReconcileSkuRow,
    TimeoutSweepOut,
)
from app.modules.users.service import address_to_snapshot

DEFAULT_ORDER_TTL_SECONDS = 900  # 15 minutes
PROVIDER_MOCK = "mock_pay"
_logger = get_logger(__name__)

# Serialize SQLite write sections within a single event loop so concurrent orders/payments/cancels
# never raise spurious SQLITE_BUSY 500s while STILL using atomic conditional SQL updates.
_trade_locks_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()

# Process-local backoff for repeatedly failing expired orders so poison rows never starve healthy ones.
# Key: (bind_url_str, order_id) -> (fail_count, next_retry_monotonic_ts)
_SWEEP_FAIL_BACKOFF: dict[tuple[str, int], tuple[int, float]] = {}
_SWEEP_BACKOFF_BASE_SECONDS = 5.0
_SWEEP_BACKOFF_MAX_SECONDS = 300.0


def reset_sweep_backoff() -> None:
    """Clear in-process timeout-sweep backoff state (used for test isolation)."""
    _SWEEP_FAIL_BACKOFF.clear()


@dataclass(frozen=True)
class _CartSnap:
    cart_item_id: int
    product_id: int
    db_quantity: int
    eff_quantity: int
    selected_options_norm: str
    item_token: str
    sku_id: int | None = None


@dataclass(frozen=True)
class _ProdSnap:
    product_id: int
    merchant_id: int
    product_name: str
    price_cents: int
    is_active: bool
    available: int


@dataclass(frozen=True)
class _SkuSnap:
    sku_id: int
    product_id: int
    price_cents: int
    available: int
    is_active: bool
    spec_combination: dict[str, str]


def _is_sqlite_busy_error(exc: Exception) -> bool:
    if not isinstance(exc, OperationalError):
        return False
    raw = str(getattr(exc, "orig", exc)).lower()
    return ("database is locked" in raw) or ("database table is locked" in raw) or ("sqlite_busy" in raw)


def _get_trade_write_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _trade_locks_by_loop.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _trade_locks_by_loop[loop] = lock
    return lock


@asynccontextmanager
async def _maybe_sqlite_write_lock(db: AsyncSession):
    """Acquire per-loop asyncio.Lock ONLY on SQLite; PostgreSQL runs truly concurrently via MVCC/row locks."""
    if db.get_bind().dialect.name == "sqlite":
        async with _get_trade_write_lock():
            yield
    else:
        yield


def _utc_now_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC).isoformat()


def _norm_selected_options(value: str | None) -> str:
    return (value or "").strip()


def _is_unique_violation_for(exc: IntegrityError, *, tokens: tuple[str, ...]) -> bool:
    """Inspect DBAPI error details strictly so unrelated IntegrityErrors are never misclassified."""
    raw = str(getattr(exc, "orig", exc)).lower()
    is_unique = any(k in raw for k in ("unique constraint", "duplicate key", "duplicate entry"))
    if not is_unique:
        return False
    return any(tok.lower() in raw for tok in tokens)


async def _next_payment_attempt_no(db: AsyncSession, order_id: int) -> int:
    max_attempt = (
        await db.execute(select(func.max(Payment.attempt_no)).where(Payment.order_id == order_id))
    ).scalar_one_or_none()
    return int(max_attempt or 0) + 1


async def _close_pending_payments(db: AsyncSession, order_id: int, reason: str) -> None:
    await db.execute(
        update(Payment)
        .where(and_(Payment.order_id == order_id, Payment.status.in_(("PENDING", "PROCESSING"))))
        .values(status="CLOSED", last_error=reason[:255])
    )


def _normalize_expected_items(expected_items: list[ExpectedOrderItem] | None) -> list[list]:
    if not expected_items:
        return []
    rows: list[list] = []
    for it in expected_items:
        base = [
            int(it.cart_item_id),
            int(it.product_id),
            int(it.merchant_id) if it.merchant_id is not None else None,
            int(it.quantity),
            int(it.unit_price_cents),
            _norm_selected_options(it.selected_options) or None,
        ]
        # Append item_token whenever explicitly supplied so legacy envelopes stay hash-compatible.
        if it.item_token is not None:
            base.append(str(it.item_token).strip())
        # Append tagged sku marker only when explicitly supplied to avoid colliding with item_token.
        if it.sku_id is not None:
            base.append(["sku", int(it.sku_id)])
        rows.append(base)
    return sorted(rows, key=lambda r: (r[0], json.dumps(r, separators=(",", ":"))))


def _canonical_order_envelope(
    *,
    customer_id: int,
    cart_item_ids: list[int],
    override_map: dict[int, int],
    expected_total_cents: int | None,
    expected_items: list[ExpectedOrderItem] | None = None,
    shipping_address_id: int | None = None,
) -> dict:
    """Canonical request envelope identifying a distinct order-creation intent."""
    env: dict = {
        "customer_id": int(customer_id),
        "cart_item_ids": sorted(int(cid) for cid in set(cart_item_ids)),
        "item_overrides": sorted([int(cid), int(qty)] for cid, qty in override_map.items()),
        "expected_total_cents": int(expected_total_cents) if expected_total_cents is not None else None,
    }
    if expected_items is not None:
        env["expected_items"] = _normalize_expected_items(expected_items)
    if shipping_address_id is not None:
        env["shipping_address_id"] = int(shipping_address_id)
    return env


def _canonical_order_hash(envelope: dict) -> str:
    """Canonical SHA-256 of the normalized order request envelope."""
    return sha256_hex(json.dumps(envelope, separators=(",", ":"), sort_keys=True))


async def _serialize_orders(db: AsyncSession, orders: list[Order]) -> list[OrderOut]:
    """Batch-serialize orders with exactly 3 child queries regardless of order count."""
    if not orders:
        return []

    order_ids = [int(o.order_id) for o in orders]
    items_by_order: dict[int, list[OrderItem]] = {oid: [] for oid in order_ids}
    payments_by_order: dict[int, list[Payment]] = {oid: [] for oid in order_ids}
    events_by_order: dict[int, list[PaymentEvent]] = {oid: [] for oid in order_ids}

    i_rows = (
        (
            await db.execute(
                select(OrderItem)
                .where(OrderItem.order_id.in_(order_ids))
                .order_by(OrderItem.order_id.asc(), OrderItem.product_id.asc(), OrderItem.order_item_id.asc())
            )
        )
        .scalars()
        .all()
    )
    for it in i_rows:
        items_by_order[int(it.order_id)].append(it)

    p_rows = (
        (
            await db.execute(
                select(Payment)
                .where(Payment.order_id.in_(order_ids))
                .order_by(Payment.order_id.asc(), Payment.payment_id.desc())
            )
        )
        .scalars()
        .all()
    )
    for p in p_rows:
        payments_by_order[int(p.order_id)].append(p)

    e_rows = (
        (
            await db.execute(
                select(PaymentEvent)
                .where(PaymentEvent.order_id.in_(order_ids))
                .order_by(PaymentEvent.order_id.asc(), PaymentEvent.id.desc())
            )
        )
        .scalars()
        .all()
    )
    for e in e_rows:
        events_by_order[int(e.order_id)].append(e)

    results: list[OrderOut] = []
    for order in orders:
        oid = int(order.order_id)
        items_out = [
            OrderItemOut(
                order_item_id=it.order_item_id,
                product_id=it.product_id,
                sku_id=int(it.sku_id) if it.sku_id is not None else None,
                sku_spec_snapshot=dict(it.sku_spec_snapshot)
                if it.sku_spec_snapshot is not None
                else None,
                product_name=it.product_name_snapshot or f"商品 #{it.product_id}",
                quantity=int(it.quantity),
                unit_price=cents_to_yuan_str(it.price),
                unit_price_cents=int(it.price),
                line_total=cents_to_yuan_str(int(it.price) * int(it.quantity)),
                line_total_cents=int(it.price) * int(it.quantity),
            )
            for it in items_by_order[oid]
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
            for p in payments_by_order[oid]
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
            for e in events_by_order[oid]
        ]
        results.append(
            OrderOut(
                order_id=order.order_id,
                order_no=order.order_no or f"ORD-{order.order_id}",
                customer_id=order.customer_id,
                merchant_id=order.merchant_id,
                status=order.status,
                total=cents_to_yuan_str(order.total_price),
                total_cents=int(order.total_price),
                shipping_address_id=int(order.shipping_address_id)
                if order.shipping_address_id is not None
                else None,
                shipping_address_snapshot=dict(order.shipping_address_snapshot)
                if order.shipping_address_snapshot is not None
                else None,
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
        )
    return results


async def _serialize_order(db: AsyncSession, order: Order) -> OrderOut:
    return (await _serialize_orders(db, [order]))[0]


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

    sku_ids = sorted({int(r.sku_id) for r in rows if r.sku_id is not None})
    skus: dict[int, ProductSku] = {}
    if sku_ids:
        skus = {
            int(s.sku_id): s
            for s in (
                await db.execute(select(ProductSku).where(ProductSku.sku_id.in_(sku_ids)))
            )
            .scalars()
            .all()
        }

    qty_by_pid: dict[int, int] = {}
    for row in rows:
        qty_by_pid[int(row.product_id)] = qty_by_pid.get(int(row.product_id), 0) + int(row.quantity)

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
                    item_token=row.item_token,
                    product_id=row.product_id,
                    sku_id=int(row.sku_id) if row.sku_id is not None else None,
                    product_name=f"商品 #{row.product_id}",
                    selected_options=_norm_selected_options(row.selected_options) or None,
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

        prod_available = prod.inventory.available if prod.inventory else 0
        sku = skus.get(int(row.sku_id)) if row.sku_id is not None else None
        issue: str | None = None
        if row.sku_id is not None:
            if sku is None or int(sku.product_id) != int(prod.product_id):
                unit_price_cents = 0
                available = 0
                eff_active = False
                issue = "商品规格不存在"
            else:
                unit_price_cents = int(sku.price_cents)
                available = int(sku.available)
                eff_active = bool(prod.is_active) and bool(sku.is_active)
                if not prod.is_active:
                    issue = "商品已下架"
                elif not sku.is_active:
                    issue = "该规格已下架"
                elif available < row.quantity:
                    issue = f"该规格库存不足（当前可售 {available} 件，需 {row.quantity} 件）"
                elif prod_available < qty_by_pid[int(prod.product_id)]:
                    issue = f"商品总库存不足（当前可售 {prod_available} 件，合计需 {qty_by_pid[int(prod.product_id)]} 件）"
        else:
            unit_price_cents = int(prod.price)
            available = prod_available
            eff_active = bool(prod.is_active)
            if not prod.is_active:
                issue = "商品已下架"
            elif available < qty_by_pid[int(prod.product_id)]:
                issue = f"库存不足（当前可售 {available} 件，需 {qty_by_pid[int(prod.product_id)]} 件）"

        line_cents = unit_price_cents * int(row.quantity)
        total_cents += line_cents
        total_qty += int(row.quantity)
        if issue:
            issues.append(f"「{prod.product_name}」：{issue}")

        items.append(
            OrderPreviewItemOut(
                cart_item_id=row.cart_item_id,
                item_token=row.item_token,
                product_id=prod.product_id,
                sku_id=int(row.sku_id) if row.sku_id is not None else None,
                merchant_id=int(prod.merchant_id),
                product_name=prod.product_name,
                selected_options=_norm_selected_options(row.selected_options) or None,
                quantity=int(row.quantity),
                unit_price=cents_to_yuan_str(unit_price_cents),
                unit_price_cents=unit_price_cents,
                line_total=cents_to_yuan_str(line_cents),
                line_total_cents=line_cents,
                available=available,
                is_active=eff_active,
                ok=issue is None,
                issue=issue,
            )
        )

    merchant_ids = sorted({int(p.merchant_id) for p in prods.values() if p is not None})
    merchant_conflict = len(merchant_ids) > 1
    if merchant_conflict:
        issues.append("请按商家分别结算（当前选中商品分属多个商家）")
    if items and total_cents <= 0 and not any(it.issue == "商品不存在" for it in items):
        issues.append("当前暂不支持零元订单结算（订单总金额须大于 ¥0.00）")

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
        ttl_seconds=get_settings().order_ttl_seconds,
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
    shipping_address_id: int | None = None,
    ttl_seconds: int | None = None,
) -> OrderCreateResultOut:
    """Create a PENDING order atomically with persistent Idempotency-Key & sorted SKU/product reservation."""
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

    async with _maybe_sqlite_write_lock(db):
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

        # Fetch requested cart rows and convert immediately to immutable scalar snapshots
        # so rollbacks never expire attributes we need for replay verification or retries.
        cart_rows_raw = list(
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
        cart_snaps: list[_CartSnap] = [
            _CartSnap(
                cart_item_id=int(r.cart_item_id),
                product_id=int(r.product_id),
                db_quantity=int(r.quantity),
                eff_quantity=override_map.get(int(r.cart_item_id), int(r.quantity)),
                selected_options_norm=_norm_selected_options(r.selected_options),
                item_token=str(r.item_token or ""),
                sku_id=int(r.sku_id) if r.sku_id is not None else None,
            )
            for r in cart_rows_raw
        ]

        incoming_envelope = _canonical_order_envelope(
            customer_id=customer_id,
            cart_item_ids=unique_ids,
            override_map=override_map,
            expected_total_cents=expected_total_cents,
            expected_items=expected_items,
            shipping_address_id=shipping_address_id,
        )
        req_hash = _canonical_order_hash(incoming_envelope)

        async def _resolve_existing_idem(idem_row: IdempotencyKey) -> OrderCreateResultOut | None:
            stored_payload_raw = idem_row.request_payload_json
            stored_hash = idem_row.request_hash
            stored_order_id = int(idem_row.order_id) if idem_row.order_id is not None else None

            stored_payload: dict | None = None
            if stored_payload_raw:
                try:
                    parsed = json.loads(stored_payload_raw)
                    if isinstance(parsed, dict):
                        stored_payload = parsed
                except ValueError:
                    stored_payload = None

            matched = False
            if stored_payload is not None and isinstance(stored_payload.get("envelope"), dict):
                stored_env = dict(stored_payload["envelope"])
                # Ignore legacy persisted ttl_seconds key from pre-P0 idempotency records.
                stored_env.pop("ttl_seconds", None)
                # 1. Exact envelope equality (includes expected_items when supplied!)
                if stored_env == incoming_envelope and (
                    stored_hash == req_hash or "ttl_seconds" in stored_payload["envelope"]
                ):
                    matched = True
                    # 2. If caller did NOT bind explicit expected_items (legacy callers), still reject
                    # when SQLite reused the cart_item_id for a different product, SKU, or quantity!
                    # Compare against immutable cart_snaps (safe even after rollback!).
                    if expected_by_cid is None:
                        resolved_map = {
                            int(row[0]): (int(row[1]), int(row[2]))
                            for row in (stored_payload.get("resolved_items") or [])
                            if isinstance(row, list) and len(row) == 3
                        }
                        resolved_sku_map = None
                        if isinstance(stored_payload.get("resolved_sku_ids"), list):
                            resolved_sku_map = {
                                int(row[0]): (int(row[1]) if row[1] is not None else None)
                                for row in stored_payload["resolved_sku_ids"]
                                if isinstance(row, list) and len(row) == 2
                            }
                        for cs in cart_snaps:
                            expected_pair = resolved_map.get(cs.cart_item_id)
                            if expected_pair is None or expected_pair != (cs.product_id, cs.eff_quantity):
                                matched = False
                                break
                            if resolved_sku_map is not None and resolved_sku_map.get(cs.cart_item_id) != cs.sku_id:
                                matched = False
                                break
            else:
                # Legacy rows without request_payload_json: strict hash equality only (no loose fallback!)
                matched = stored_hash == req_hash

            if not matched:
                raise AppError(
                    code="IDEMPOTENCY_KEY_REUSED",
                    message="同一提交标识（Idempotency-Key）已被用于不同请求内容，请重新生成新的提交标识",
                    status_code=status.HTTP_409_CONFLICT,
                )
            if stored_order_id is not None:
                orig_order = await db.get(Order, stored_order_id, options=[raiseload(Order.items)])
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
            return None

        async def _try_replay_idem_after_rollback() -> OrderCreateResultOut | None:
            raced_idem = (
                await db.execute(
                    select(IdempotencyKey).where(
                        and_(
                            IdempotencyKey.customer_id == customer_id,
                            IdempotencyKey.idem_key == clean_key,
                        )
                    )
                )
            ).scalar_one_or_none()
            if raced_idem is not None:
                return await _resolve_existing_idem(raced_idem)
            return None

        if existing_idem is not None:
            replay_res = await _resolve_existing_idem(existing_idem)
            if replay_res is not None:
                return replay_res

        # 2. Validate selected cart rows belong to caller (rollback & re-check idempotency first
        #    so a concurrent same-key winner committing between SELECT idem and SELECT cart
        #    replays 200 instead of returning a spurious 404).
        if len(cart_snaps) != len(unique_ids):
            await db.rollback()
            replay_res = await _try_replay_idem_after_rollback()
            if replay_res is not None:
                return replay_res
            raise NotFoundError("部分选中购物车条目不存在或不属于当前账号")

        # Resolve optional shipping address (after idempotency replay so deleted addresses don't break replays).
        address_snapshot: dict[str, object] | None = None
        if shipping_address_id is not None:
            user_row = (
                await db.execute(select(User).where(User.legacy_customer_id == customer_id))
            ).scalar_one_or_none()
            addr = await db.get(UserAddress, int(shipping_address_id))
            if addr is None:
                raise NotFoundError("收货地址不存在")
            if user_row is None or int(addr.user_id) != int(user_row.user_id):
                raise ForbiddenError("无权使用其他账号的收货地址")
            address_snapshot = address_to_snapshot(addr)

        # Sort deterministically by (product_id, cart_item_id) and (cart_item_id) for deadlock-free updates.
        ordered_snaps = sorted(cart_snaps, key=lambda s: (s.product_id, s.cart_item_id))
        snaps_by_cid = sorted(cart_snaps, key=lambda s: s.cart_item_id)
        qty_by_pid: dict[int, int] = {}
        qty_by_sku: dict[int, int] = {}
        for cs in ordered_snaps:
            if cs.eff_quantity < 1 or cs.eff_quantity > 99:
                raise AppError(
                    code="INVALID_QUANTITY",
                    message="下单数量须在 1–99 件之间",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            qty_by_pid[cs.product_id] = qty_by_pid.get(cs.product_id, 0) + cs.eff_quantity
            if cs.sku_id is not None:
                qty_by_sku[cs.sku_id] = qty_by_sku.get(cs.sku_id, 0) + cs.eff_quantity

        sorted_pids = sorted(qty_by_pid.keys())
        sorted_sku_ids = sorted(qty_by_sku.keys())
        prods_raw = (
            await db.execute(
                select(Product)
                .where(Product.product_id.in_(sorted_pids))
                .options(selectinload(Product.inventory))
            )
        ).scalars().all()
        prod_snaps: dict[int, _ProdSnap] = {
            int(p.product_id): _ProdSnap(
                product_id=int(p.product_id),
                merchant_id=int(p.merchant_id),
                product_name=str(p.product_name),
                price_cents=int(p.price),
                is_active=bool(p.is_active),
                available=int(p.inventory.available) if p.inventory is not None else 0,
            )
            for p in prods_raw
        }

        sku_snaps: dict[int, _SkuSnap] = {}
        if sorted_sku_ids:
            skus_raw = (
                await db.execute(select(ProductSku).where(ProductSku.sku_id.in_(sorted_sku_ids)))
            ).scalars().all()
            sku_snaps = {
                int(s.sku_id): _SkuSnap(
                    sku_id=int(s.sku_id),
                    product_id=int(s.product_id),
                    price_cents=int(s.price_cents),
                    available=int(s.available),
                    is_active=bool(s.is_active),
                    spec_combination=dict(s.spec_combination or {}),
                )
                for s in skus_raw
            }

        def _snap_unit_price(cs: _CartSnap) -> int | None:
            if cs.sku_id is not None:
                ss = sku_snaps.get(cs.sku_id)
                return ss.price_cents if ss is not None else None
            ps = prod_snaps.get(cs.product_id)
            return ps.price_cents if ps is not None else None

        # 3. Validate live product/SKU status, expected item bindings, single-merchant ownership, price, and zero-yuan rule
        if expected_by_cid is not None:
            for cs in ordered_snaps:
                exp = expected_by_cid[cs.cart_item_id]
                ps = prod_snaps.get(cs.product_id)
                ss = sku_snaps.get(cs.sku_id) if cs.sku_id is not None else None
                actual_unit_price = _snap_unit_price(cs)
                opt_mismatch = (
                    exp.selected_options is not None
                    and _norm_selected_options(exp.selected_options) != cs.selected_options_norm
                )
                token_mismatch = (
                    exp.item_token is not None
                    and str(exp.item_token).strip() != cs.item_token
                )
                sku_mismatch = exp.sku_id is not None and cs.sku_id != int(exp.sku_id)
                sku_invalid = cs.sku_id is not None and (
                    ss is None or not ss.is_active or ss.product_id != cs.product_id
                )
                if (
                    cs.product_id != int(exp.product_id)
                    or cs.eff_quantity != int(exp.quantity)
                    or opt_mismatch
                    or token_mismatch
                    or sku_mismatch
                    or sku_invalid
                    or ps is None
                    or not ps.is_active
                    or (exp.merchant_id is not None and ps.merchant_id != int(exp.merchant_id))
                    or actual_unit_price != int(exp.unit_price_cents)
                ):
                    mismatch_details = {
                        "cart_item_id": cs.cart_item_id,
                        "expected_item_token": str(exp.item_token).strip()
                        if exp.item_token is not None
                        else None,
                        "actual_item_token": cs.item_token,
                        "expected_product_id": int(exp.product_id),
                        "actual_product_id": cs.product_id,
                        "expected_sku_id": int(exp.sku_id) if exp.sku_id is not None else None,
                        "actual_sku_id": cs.sku_id,
                        "expected_quantity": int(exp.quantity),
                        "actual_quantity": cs.eff_quantity,
                        "expected_selected_options": _norm_selected_options(exp.selected_options)
                        if exp.selected_options is not None
                        else None,
                        "actual_selected_options": cs.selected_options_norm or None,
                        "expected_unit_price_cents": int(exp.unit_price_cents),
                        "actual_unit_price_cents": actual_unit_price,
                    }
                    # Handle cross-worker race where winner committed AND user re-added reusing the same
                    # CartItemID (with a new item_token) between our SELECT idem and SELECT cart reads.
                    await db.rollback()
                    replay_res = await _try_replay_idem_after_rollback()
                    if replay_res is not None:
                        return replay_res
                    raise AppError(
                        code="CHECKOUT_ITEM_MISMATCH",
                        message="购物车中的商品、规格、数量或单价已发生变化，原请求已拦截，请重新勾选并核价确认",
                        status_code=status.HTTP_409_CONFLICT,
                        details=mismatch_details,
                    )

        total_cents = 0
        distinct_merchant_ids: set[int] = set()
        for pid in sorted_pids:
            ps = prod_snaps.get(pid)
            if ps is None or not ps.is_active:
                raise AppError(
                    code="PRODUCT_DELISTED",
                    message=f"商品 #{pid} 已下架或不可购买，订单未创建，购物车已保留",
                    status_code=status.HTTP_409_CONFLICT,
                    details={"product_id": pid},
                )
            distinct_merchant_ids.add(ps.merchant_id)

        for cs in ordered_snaps:
            if cs.sku_id is not None:
                ss = sku_snaps.get(cs.sku_id)
                if ss is None or not ss.is_active or ss.product_id != cs.product_id:
                    raise AppError(
                        code="PRODUCT_DELISTED",
                        message=f"商品 #{cs.product_id} 所选规格已下架或不存在，订单未创建，购物车已保留",
                        status_code=status.HTTP_409_CONFLICT,
                        details={"product_id": cs.product_id, "sku_id": cs.sku_id},
                    )
                unit_price = ss.price_cents
            else:
                unit_price = prod_snaps[cs.product_id].price_cents
            total_cents += unit_price * cs.eff_quantity

        if len(distinct_merchant_ids) > 1:
            raise AppError(
                code="CROSS_MERCHANT_CHECKOUT",
                message="请按商家分别结算（当前选中商品分属多个商家，订单未创建且购物车已保留）",
                status_code=status.HTTP_409_CONFLICT,
                details={"merchant_ids": sorted(distinct_merchant_ids)},
            )

        if total_cents <= 0:
            raise AppError(
                code="ZERO_AMOUNT_ORDER_NOT_ALLOWED",
                message="当前暂不支持零元订单结算（订单总金额须大于 ¥0.00）",
                status_code=status.HTTP_400_BAD_REQUEST,
                details={"total_cents": total_cents},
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

        first_merchant_id = prod_snaps[sorted_pids[0]].merchant_id
        resolved_snapshot = sorted(
            [cs.cart_item_id, cs.product_id, cs.eff_quantity] for cs in ordered_snaps
        )
        idem_payload_dict: dict[str, object] = {
            "envelope": incoming_envelope,
            "resolved_items": resolved_snapshot,
            "resolved_sku_ids": sorted([cs.cart_item_id, cs.sku_id] for cs in ordered_snaps),
        }
        payload_json = json.dumps(idem_payload_dict, separators=(",", ":"), sort_keys=True)
        effective_ttl = max(
            1,
            int(ttl_seconds if ttl_seconds is not None else get_settings().order_ttl_seconds),
        )

        # 4. Atomic transaction:
        #    (a) CAS-DELETE each selected cart row first (prevents multi-process double checkout!)
        #    (b) Reserve inventory in sorted product_id ASC order (prevents oversell & deadlocks)
        #    (c) Insert order inside SAVEPOINT (retries cleanly on OrderNo collision without losing state)
        #    (d) Insert order items + IdempotencyKey and commit
        #    (e) Retry cleanly on SQLite read->write upgrade OperationalError (database is locked)
        max_order_no_attempts = 3
        max_busy_retries = 6
        created_order_id: int | None = None

        for busy_attempt in range(max_busy_retries):
            try:
                # Re-check idempotency key on retry after SQLITE_BUSY rollback
                if busy_attempt > 0:
                    replay_res = await _try_replay_idem_after_rollback()
                    if replay_res is not None:
                        return replay_res

                # (a) Atomic CAS consumption of selected cart rows (exact match on id/token/product/sku/qty/options)
                for cs in snaps_by_cid:
                    del_res = await db.execute(
                        delete(CartItem).where(
                            and_(
                                CartItem.customer_id == customer_id,
                                CartItem.cart_item_id == cs.cart_item_id,
                                CartItem.item_token == cs.item_token,
                                CartItem.product_id == cs.product_id,
                                CartItem.cart_sku_key == (cs.sku_id if cs.sku_id is not None else 0),
                                CartItem.quantity == cs.db_quantity,
                                func.coalesce(CartItem.selected_options, "") == cs.selected_options_norm,
                            )
                        )
                    )
                    if del_res.rowcount != 1:
                        await db.rollback()
                        replay_res = await _try_replay_idem_after_rollback()
                        if replay_res is not None:
                            return replay_res
                        raise AppError(
                            code="CHECKOUT_ITEM_MISMATCH",
                            message="购物车中的商品已提交、被移除或规格/数量已变化，请刷新购物车后重试",
                            status_code=status.HTTP_409_CONFLICT,
                            details={"cart_item_id": cs.cart_item_id},
                        )

                # (a2) Re-validate live Product, ProductSku, and optional UserAddress state inside the write
                #      transaction so concurrent price increases, merchant changes, delists, or address deletions
                #      roll back cleanly.
                is_pg = db.get_bind().dialect.name != "sqlite"
                live_prod_stmt = (
                    select(
                        Product.product_id,
                        Product.merchant_id,
                        Product.product_name,
                        Product.price,
                        Product.is_active,
                    )
                    .where(Product.product_id.in_(sorted_pids))
                    .order_by(Product.product_id.asc())
                )
                if is_pg:
                    live_prod_stmt = live_prod_stmt.with_for_update(read=True)
                live_prods = {
                    int(row.product_id): row
                    for row in (await db.execute(live_prod_stmt)).all()
                }

                live_skus: dict[int, object] = {}
                if sorted_sku_ids:
                    live_sku_stmt = (
                        select(
                            ProductSku.sku_id,
                            ProductSku.product_id,
                            ProductSku.price_cents,
                            ProductSku.available,
                            ProductSku.is_active,
                            ProductSku.spec_combination,
                        )
                        .where(ProductSku.sku_id.in_(sorted_sku_ids))
                        .order_by(ProductSku.sku_id.asc())
                    )
                    if is_pg:
                        # Exclusive FOR UPDATE in sku_id ASC order prevents SHARE->UPDATE lock-upgrade deadlocks.
                        live_sku_stmt = live_sku_stmt.with_for_update()
                    live_skus = {
                        int(row.sku_id): row
                        for row in (await db.execute(live_sku_stmt)).all()
                    }

                live_address_snapshot = address_snapshot
                if shipping_address_id is not None:
                    addr_stmt = select(UserAddress).where(
                        UserAddress.address_id == int(shipping_address_id)
                    )
                    if is_pg:
                        addr_stmt = addr_stmt.with_for_update(read=True)
                    live_addr = (await db.execute(addr_stmt)).scalar_one_or_none()
                    if live_addr is None:
                        await db.rollback()
                        raise NotFoundError("收货地址不存在或已被删除，请重新选择")
                    live_address_snapshot = address_to_snapshot(live_addr)

                pids_with_legacy_line = {cs.product_id for cs in ordered_snaps if cs.sku_id is None}
                live_names: dict[int, str] = {}
                for pid in sorted_pids:
                    ps = prod_snaps[pid]
                    lp = live_prods.get(pid)
                    if lp is None or not bool(lp.is_active):
                        await db.rollback()
                        raise AppError(
                            code="PRODUCT_DELISTED",
                            message=f"商品 #{pid} 已下架或不可购买，订单未创建，购物车已保留",
                            status_code=status.HTTP_409_CONFLICT,
                            details={"product_id": pid},
                        )
                    if int(lp.merchant_id) != ps.merchant_id:
                        await db.rollback()
                        raise AppError(
                            code="CHECKOUT_ITEM_MISMATCH",
                            message="商品归属商家已变化，订单未创建，请重新核价后提交",
                            status_code=status.HTTP_409_CONFLICT,
                            details={"product_id": pid},
                        )
                    if pid in pids_with_legacy_line and int(lp.price) != ps.price_cents:
                        new_total = sum(
                            (
                                int(live_skus[cs.sku_id].price_cents)
                                if cs.sku_id is not None and cs.sku_id in live_skus
                                else (
                                    int(live_prods[cs.product_id].price)
                                    if cs.product_id in live_prods
                                    else 0
                                )
                            )
                            * cs.eff_quantity
                            for cs in ordered_snaps
                        )
                        await db.rollback()
                        raise AppError(
                            code="PRICE_CHANGED",
                            message=(
                                f"商品价格已变动（原确认总价 ¥{cents_to_yuan_str(total_cents)} "
                                f"→ 最新实时总价 ¥{cents_to_yuan_str(new_total)}），请重新核对并确认下单"
                            ),
                            status_code=status.HTTP_409_CONFLICT,
                            details={
                                "expected_total_cents": total_cents,
                                "current_total_cents": new_total,
                                "current_total": cents_to_yuan_str(new_total),
                                "product_id": pid,
                            },
                        )
                    live_names[pid] = str(lp.product_name)

                for sid in sorted_sku_ids:
                    ss = sku_snaps[sid]
                    ls = live_skus.get(sid)
                    if ls is None or not bool(ls.is_active) or int(ls.product_id) != ss.product_id:
                        await db.rollback()
                        raise AppError(
                            code="PRODUCT_DELISTED",
                            message=f"商品 #{ss.product_id} 所选规格已下架或不可购买，订单未创建，购物车已保留",
                            status_code=status.HTTP_409_CONFLICT,
                            details={"product_id": ss.product_id, "sku_id": sid},
                        )
                    if int(ls.price_cents) != ss.price_cents:
                        new_total = sum(
                            (
                                int(live_skus[cs.sku_id].price_cents)
                                if cs.sku_id is not None and cs.sku_id in live_skus
                                else (
                                    int(live_prods[cs.product_id].price)
                                    if cs.product_id in live_prods
                                    else 0
                                )
                            )
                            * cs.eff_quantity
                            for cs in ordered_snaps
                        )
                        await db.rollback()
                        raise AppError(
                            code="PRICE_CHANGED",
                            message=(
                                f"规格价格已变动（原确认总价 ¥{cents_to_yuan_str(total_cents)} "
                                f"→ 最新实时总价 ¥{cents_to_yuan_str(new_total)}），请重新核对并确认下单"
                            ),
                            status_code=status.HTTP_409_CONFLICT,
                            details={
                                "expected_total_cents": total_cents,
                                "current_total_cents": new_total,
                                "current_total": cents_to_yuan_str(new_total),
                                "product_id": ss.product_id,
                                "sku_id": sid,
                            },
                        )

                live_total_cents = 0
                for cs in ordered_snaps:
                    unit_p = (
                        int(live_skus[cs.sku_id].price_cents)
                        if cs.sku_id is not None
                        else int(live_prods[cs.product_id].price)
                    )
                    live_total_cents += unit_p * cs.eff_quantity
                if live_total_cents <= 0:
                    await db.rollback()
                    raise AppError(
                        code="ZERO_AMOUNT_ORDER_NOT_ALLOWED",
                        message="当前暂不支持零元订单结算（订单总金额须大于 ¥0.00）",
                        status_code=status.HTTP_400_BAD_REQUEST,
                        details={"total_cents": live_total_cents},
                    )

                # (b) Reserve ProductSku (ascending sku_id) FIRST, then aggregate Inventory (ascending product_id)
                #     so all trade paths share one deadlock-free lock ordering.
                for sid in sorted_sku_ids:
                    q = qty_by_sku[sid]
                    sku_upd = await db.execute(
                        update(ProductSku)
                        .where(and_(ProductSku.sku_id == sid, ProductSku.available >= q))
                        .values(
                            available=ProductSku.available - q,
                            reserved=ProductSku.reserved + q,
                        )
                    )
                    if sku_upd.rowcount != 1:
                        ss = sku_snaps[sid]
                        live_avail = int(live_skus[sid].available) if sid in live_skus else ss.available
                        pname = live_names.get(ss.product_id, prod_snaps[ss.product_id].product_name)
                        await db.rollback()
                        raise AppError(
                            code="OUT_OF_STOCK",
                            message=f"「{pname}」所选规格库存不足（当前可售 {live_avail} 件，需 {q} 件），已整单回滚并保留购物车",
                            status_code=status.HTTP_409_CONFLICT,
                            details={
                                "product_id": ss.product_id,
                                "sku_id": sid,
                                "available": live_avail,
                                "requested": q,
                            },
                        )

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
                        ps = prod_snaps[pid]
                        await db.rollback()
                        fresh_inv_avail = (
                            await db.execute(select(Inventory.available).where(Inventory.product_id == pid))
                        ).scalar_one_or_none()
                        live_avail = int(fresh_inv_avail) if fresh_inv_avail is not None else ps.available
                        raise AppError(
                            code="OUT_OF_STOCK",
                            message=f"「{ps.product_name}」库存不足（当前可售 {live_avail} 件，需 {q} 件），已整单回滚并保留购物车",
                            status_code=status.HTTP_409_CONFLICT,
                            details={"product_id": pid, "available": live_avail, "requested": q},
                        )

                # (c) Insert Order inside SAVEPOINT so OrderNo collisions retry cleanly without expiring state
                order_id_val: int | None = None
                for order_no_attempt in range(max_order_no_attempts):
                    now = _utc_now_naive()
                    expires_at = now + timedelta(seconds=effective_ttl)
                    order_no = f"ORD{now.strftime('%Y%m%d%H%M%S')}{secrets.token_hex(4).upper()}"
                    try:
                        async with db.begin_nested():
                            order_row = Order(
                                order_no=order_no,
                                customer_id=customer_id,
                                merchant_id=first_merchant_id,
                                total_price=live_total_cents,
                                status="PENDING",
                                shipping_address_id=int(shipping_address_id)
                                if shipping_address_id is not None
                                else None,
                                shipping_address_snapshot=live_address_snapshot,
                                expires_at=expires_at,
                            )
                            db.add(order_row)
                            await db.flush()
                            order_id_val = int(order_row.order_id)
                        break
                    except IntegrityError as exc:
                        if (
                            _is_unique_violation_for(
                                exc,
                                tokens=(
                                    "orders.orderno",
                                    "uq_orders_order_no",
                                    "orders_orderno_key",
                                    "orderno",
                                ),
                            )
                            and order_no_attempt < max_order_no_attempts - 1
                        ):
                            continue
                        raise

                assert order_id_val is not None
                # (d) Insert one OrderItem per selected cart row (preserving distinct SKUs of same SPU)
                for cs in ordered_snaps:
                    ps = prod_snaps[cs.product_id]
                    if cs.sku_id is not None:
                        ls = live_skus[cs.sku_id]
                        unit_price = int(ls.price_cents)
                        spec_snap = dict(ls.spec_combination or {})
                    else:
                        unit_price = int(live_prods[cs.product_id].price)
                        spec_snap = None
                    db.add(
                        OrderItem(
                            order_id=order_id_val,
                            product_id=cs.product_id,
                            sku_id=cs.sku_id,
                            sku_spec_snapshot=spec_snap,
                            product_name_snapshot=live_names.get(cs.product_id, ps.product_name),
                            quantity=cs.eff_quantity,
                            price=unit_price,
                        )
                    )
                db.add(
                    IdempotencyKey(
                        customer_id=customer_id,
                        idem_key=clean_key,
                        request_hash=req_hash,
                        request_payload_json=payload_json,
                        order_id=order_id_val,
                    )
                )
                await db.commit()
                created_order_id = order_id_val
                break
            except AppError:
                raise
            except OperationalError as exc:
                await db.rollback()
                if _is_sqlite_busy_error(exc) and busy_attempt < max_busy_retries - 1:
                    await asyncio.sleep(0.015 * (busy_attempt + 1))
                    continue
                raise AppError(
                    code="ORDER_CREATE_FAILED",
                    message="下单繁忙，事务已完整回滚，请使用原提交标识重试",
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                ) from exc
            except IntegrityError as exc:
                await db.rollback()
                if _is_unique_violation_for(
                    exc,
                    tokens=("idempotency_key", "idem_key", "uq_idempotency_customer_key"),
                ):
                    replay_res = await _try_replay_idem_after_rollback()
                    if replay_res is not None:
                        return replay_res
                    raise AppError(
                        code="IDEMPOTENCY_CONFLICT",
                        message="并发提交冲突，请稍后使用原提交标识重试核实",
                        status_code=status.HTTP_409_CONFLICT,
                    ) from exc
                raise AppError(
                    code="ORDER_CREATE_FAILED",
                    message="下单失败，事务已完整回滚，购物车未被修改",
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                ) from exc
            except Exception as exc:
                await db.rollback()
                raise AppError(
                    code="ORDER_CREATE_FAILED",
                    message="下单失败，事务已完整回滚，购物车未被修改",
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                ) from exc

        assert created_order_id is not None
        fresh_order = await db.get(Order, created_order_id, options=[raiseload(Order.items)])
        assert fresh_order is not None
        out_order = await _serialize_order(db, fresh_order)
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
                .options(raiseload(Order.items))
                .order_by(Order.order_id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return await _serialize_orders(db, rows)


async def get_customer_order(db: AsyncSession, *, customer_id: int, order_ref: int | str) -> OrderOut:
    order: Order | None = None
    if isinstance(order_ref, int) or str(order_ref).isdigit():
        order = await db.get(Order, int(order_ref), options=[raiseload(Order.items)])
    else:
        order = (
            await db.execute(
                select(Order)
                .where(Order.order_no == str(order_ref).strip())
                .options(raiseload(Order.items))
            )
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
                .order_by(OrderItem.product_id.asc(), OrderItem.order_item_id.asc())
            )
        )
        .scalars()
        .all()
    )
    qty_by_sku: dict[int, int] = {}
    qty_by_pid: dict[int, int] = {}
    for it in items:
        q = int(it.quantity)
        qty_by_pid[int(it.product_id)] = qty_by_pid.get(int(it.product_id), 0) + q
        if it.sku_id is not None:
            sid = int(it.sku_id)
            qty_by_sku[sid] = qty_by_sku.get(sid, 0) + q

    for sid in sorted(qty_by_sku.keys()):
        q = qty_by_sku[sid]
        sku_upd = await db.execute(
            update(ProductSku)
            .where(and_(ProductSku.sku_id == sid, ProductSku.reserved >= q))
            .values(
                reserved=ProductSku.reserved - q,
                available=ProductSku.available + q,
            )
        )
        if sku_upd.rowcount != 1:
            raise RuntimeError(f"SKU inventory release invariant violated for sku {sid}")

    for pid in sorted(qty_by_pid.keys()):
        q = qty_by_pid[pid]
        upd = await db.execute(
            update(Inventory)
            .where(and_(Inventory.product_id == pid, Inventory.reserved >= q))
            .values(
                reserved=Inventory.reserved - q,
                available=Inventory.available + q,
            )
        )
        if upd.rowcount != 1:
            raise RuntimeError(f"Inventory release invariant violated for product {pid}")


async def _commit_order_inventory_sold(db: AsyncSession, order_id: int) -> None:
    items = list(
        (
            await db.execute(
                select(OrderItem)
                .where(OrderItem.order_id == order_id)
                .order_by(OrderItem.product_id.asc(), OrderItem.order_item_id.asc())
            )
        )
        .scalars()
        .all()
    )
    qty_by_sku: dict[int, int] = {}
    qty_by_pid: dict[int, int] = {}
    for it in items:
        q = int(it.quantity)
        qty_by_pid[int(it.product_id)] = qty_by_pid.get(int(it.product_id), 0) + q
        if it.sku_id is not None:
            sid = int(it.sku_id)
            qty_by_sku[sid] = qty_by_sku.get(sid, 0) + q

    for sid in sorted(qty_by_sku.keys()):
        q = qty_by_sku[sid]
        sku_upd = await db.execute(
            update(ProductSku)
            .where(and_(ProductSku.sku_id == sid, ProductSku.reserved >= q))
            .values(
                reserved=ProductSku.reserved - q,
                sold=ProductSku.sold + q,
            )
        )
        if sku_upd.rowcount != 1:
            raise RuntimeError(f"SKU inventory sold invariant violated for sku {sid}")

    for pid in sorted(qty_by_pid.keys()):
        q = qty_by_pid[pid]
        upd = await db.execute(
            update(Inventory)
            .where(and_(Inventory.product_id == pid, Inventory.reserved >= q))
            .values(
                reserved=Inventory.reserved - q,
                sold=Inventory.sold + q,
            )
        )
        if upd.rowcount != 1:
            raise RuntimeError(f"Inventory sold invariant violated for product {pid}")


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

    async def _resolve_existing_event(ev: PaymentEvent, order: Order, expected_amount: int | None) -> MockPayResultOut:
        if int(ev.order_id) != int(order.order_id) or (
            expected_amount is not None and int(ev.amount) != int(expected_amount)
        ):
            raise AppError(
                code="PAYMENT_EVENT_CONFLICT",
                message="同一支付事件标识（event_id）已绑定不同订单或金额，拒绝重复处理",
                status_code=status.HTTP_409_CONFLICT,
                details={
                    "event_id": ev_id,
                    "existing_order_id": int(ev.order_id),
                    "incoming_order_id": int(order.order_id),
                },
            )
        out_order = await _serialize_order(db, order)
        return MockPayResultOut(
            order=out_order,
            payment_no=ev.payment_no,
            event_id=ev_id,
            duplicate_event=True,
            duplicate_payment_blocked=True,
            anomaly_flag=ev.anomaly_flag,
            message="该模拟支付事件已处理过（事件去重），未重复成交或变更库存。",
            trace_id=trace_id_var.get(),
        )

    async def _commit_or_dedupe(order_ref_id: int, expected_amount: int | None) -> MockPayResultOut | None:
        try:
            await db.commit()
            return None
        except IntegrityError as exc:
            await db.rollback()
            if _is_unique_violation_for(
                exc,
                tokens=("payment_event", "uq_payment_event_provider_event", "event_id"),
            ):
                raced_ev = (
                    await db.execute(
                        select(PaymentEvent).where(
                            and_(PaymentEvent.provider == PROVIDER_MOCK, PaymentEvent.event_id == ev_id)
                        )
                    )
                ).scalar_one_or_none()
                if raced_ev is not None:
                    fresh_order = await db.get(Order, order_ref_id, options=[raiseload(Order.items)])
                    if fresh_order is not None:
                        return await _resolve_existing_event(raced_ev, fresh_order, expected_amount)
                raise AppError(
                    code="PAYMENT_EVENT_CONFLICT",
                    message="并发支付事件冲突，请稍后查询订单状态",
                    status_code=status.HTTP_409_CONFLICT,
                ) from exc
            raise AppError(
                code="PAYMENT_INTERNAL_ERROR",
                message="支付处理失败，事务已回滚",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            ) from exc

    async with _maybe_sqlite_write_lock(db):
        order = await db.get(Order, order_id, options=[raiseload(Order.items)])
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
            return await _resolve_existing_event(existing_ev, order, amount_cents)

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
            raced = await _commit_or_dedupe(order.order_id, amount_cents)
            if raced is not None:
                return raced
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

        # 3. Expiry guard BEFORE simulated_outcome branches: expired orders MUST close even on failed attempts!
        if order.status == "PENDING" and order.expires_at is not None and order.expires_at <= now:
            close_claim = await db.execute(
                update(Order)
                .where(and_(Order.order_id == order.order_id, Order.status == "PENDING"))
                .values(status="CLOSED_TIMEOUT", closing_at=now, closed_reason="支付时已超过有效期")
            )
            if close_claim.rowcount == 1:
                await _release_order_inventory(db, order.order_id)
                await _close_pending_payments(db, order.order_id, "订单支付时已超时关闭")
            db.add(
                PaymentEvent(
                    provider=PROVIDER_MOCK,
                    event_id=ev_id,
                    payment_no=payment_no,
                    order_id=order.order_id,
                    event_type="PAYMENT_LATE_AFTER_TIMEOUT",
                    amount=pay_amount,
                    currency="CNY",
                    payload_json=json.dumps(
                        {"reason": "expired_at_payment", "simulated_outcome": simulated_outcome}
                    ),
                    anomaly_flag="LATE_PAYMENT_AFTER_CLOSE",
                )
            )
            raced = await _commit_or_dedupe(order.order_id, amount_cents)
            if raced is not None:
                return raced
            await db.refresh(order, attribute_names=["status", "closing_at", "closed_reason", "updated_at"])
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

        attempt_no = await _next_payment_attempt_no(db, order.order_id)

        # 4. Simulated failure on a valid PENDING order leaves order PENDING & inventory reserved
        if simulated_outcome == "failed":
            db.add(
                Payment(
                    payment_no=payment_no,
                    order_id=order.order_id,
                    customer_id=customer_id,
                    provider=PROVIDER_MOCK,
                    amount=pay_amount,
                    status="FAILED",
                    attempt_no=attempt_no,
                    retry_count=max(0, attempt_no - 1),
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
            raced = await _commit_or_dedupe(order.order_id, amount_cents)
            if raced is not None:
                return raced
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=payment_no,
                event_id=ev_id,
                message="模拟支付失败：订单保持待支付，库存预留未释放，可重新尝试模拟支付或取消订单。",
                trace_id=trace_id_var.get(),
            )

        # 5. Atomic conditional transition: PENDING -> PAID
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
                    attempt_no=attempt_no,
                    retry_count=max(0, attempt_no - 1),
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
            raced = await _commit_or_dedupe(order.order_id, amount_cents)
            if raced is not None:
                return raced
            await db.refresh(order, attribute_names=["status", "paid_at", "updated_at"])
            out_order = await _serialize_order(db, order)
            return MockPayResultOut(
                order=out_order,
                payment_no=payment_no,
                event_id=ev_id,
                message=f"模拟支付成功（mock_pay）：订单 {out_order.order_no} 已支付，预留库存已转为成交。",
                trace_id=trace_id_var.get(),
            )

        # Lost race or order already terminal (PAID / CANCELLED / CLOSED_TIMEOUT): record anomaly, NO mutation!
        await db.refresh(order, attribute_names=["status", "paid_at", "closing_at", "closed_reason", "updated_at"])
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
                attempt_no=attempt_no,
                retry_count=max(0, attempt_no - 1),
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
        raced = await _commit_or_dedupe(order.order_id, amount_cents)
        if raced is not None:
            return raced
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
    async with _maybe_sqlite_write_lock(db):
        order = await db.get(Order, order_id, options=[raiseload(Order.items)])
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
            await _close_pending_payments(db, order.order_id, reason)
            await db.commit()
            await db.refresh(order, attribute_names=["status", "closing_at", "closed_reason", "updated_at"])
            return await _serialize_order(db, order)

        await db.refresh(order, attribute_names=["status", "closing_at", "closed_reason", "updated_at"])
        if order.status == "CANCELLED":
            # Idempotent cancel: already cancelled, NEVER double-releases stock!
            return await _serialize_order(db, order)
        raise AppError(
            code="ORDER_NOT_CANCELLABLE",
            message=f"订单当前状态为 {order.status}，无法取消（仅待支付订单可取消）",
            status_code=status.HTTP_409_CONFLICT,
        )


async def close_expired_orders(
    db: AsyncSession,
    *,
    now_override: datetime | None = None,
    batch_size: int | None = None,
    max_batches: int = 10,
) -> TimeoutSweepOut:
    """Close expired PENDING orders using keyset cursor pagination, failure backoff, and per-order txns."""
    now = now_override or _utc_now_naive()
    eff_batch_size = max(1, int(batch_size or get_settings().order_timeout_sweep_batch_size))
    closed_ids: list[int] = []
    bind_key = str(getattr(db.get_bind(), "url", "default"))
    mono_now = time.monotonic()

    # Prune expired backoff entries and compute currently backed-off order IDs for this DB
    skip_ids: set[int] = set()
    for (bk, oid), (_cnt, next_ts) in list(_SWEEP_FAIL_BACKOFF.items()):
        if bk != bind_key:
            continue
        if next_ts > mono_now:
            skip_ids.add(oid)

    is_sqlite = db.get_bind().dialect.name == "sqlite"
    norm_exp_expr = (
        func.coalesce(
            func.strftime("%Y-%m-%d %H:%M:%f", Order.expires_at),
            cast(Order.expires_at, String),
            type_=String(),
        )
        if is_sqlite
        else Order.expires_at
    )
    now_ms = now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}"
    cursor_exp: object = None
    cursor_oid: int | None = None

    async with _maybe_sqlite_write_lock(db):
        for _ in range(max(1, max_batches)):
            if is_sqlite:
                stmt = (
                    select(Order.order_id, Order.expires_at, norm_exp_expr)
                    .where(
                        and_(
                            Order.status == "PENDING",
                            Order.expires_at.is_not(None),
                            norm_exp_expr <= literal(now_ms, type_=String()),
                        )
                    )
                    .order_by(norm_exp_expr.asc(), Order.order_id.asc())
                    .limit(eff_batch_size)
                )
            else:
                stmt = (
                    select(Order.order_id, Order.expires_at, Order.expires_at)
                    .where(
                        and_(
                            Order.status == "PENDING",
                            Order.expires_at.is_not(None),
                            Order.expires_at <= now,
                        )
                    )
                    .order_by(Order.expires_at.asc(), Order.order_id.asc())
                    .limit(eff_batch_size)
                )
            if cursor_exp is not None and cursor_oid is not None:
                c_expr = literal(str(cursor_exp), type_=String()) if is_sqlite else cursor_exp
                stmt = stmt.where(
                    or_(
                        norm_exp_expr > c_expr,
                        and_(norm_exp_expr == c_expr, Order.order_id > cursor_oid),
                    )
                )
            if skip_ids:
                stmt = stmt.where(Order.order_id.not_in(skip_ids))

            batch_rows = list((await db.execute(stmt)).all())
            if not batch_rows:
                break

            # Advance keyset cursor strictly past this scanned batch even if EVERY order fails!
            cursor_oid = int(batch_rows[-1][0])
            cursor_exp = batch_rows[-1][2]

            for raw_oid, raw_exp, _norm_exp in batch_rows:
                oid = int(raw_oid)
                # Guard against millisecond truncation matching a sub-millisecond future row.
                if raw_exp is not None and raw_exp > now:
                    continue
                try:
                    claim = await db.execute(
                        update(Order)
                        .where(and_(Order.order_id == oid, Order.status == "PENDING"))
                        .values(
                            status="CLOSED_TIMEOUT",
                            closing_at=now,
                            closed_reason="超时未支付自动关闭",
                        )
                    )
                    if claim.rowcount == 1:
                        await _release_order_inventory(db, oid)
                        await _close_pending_payments(db, oid, "超时未支付自动关闭")
                        await db.commit()
                        closed_ids.append(oid)
                        _SWEEP_FAIL_BACKOFF.pop((bind_key, oid), None)
                    else:
                        await db.rollback()
                        _SWEEP_FAIL_BACKOFF.pop((bind_key, oid), None)
                except Exception as exc:
                    await db.rollback()
                    skip_ids.add(oid)
                    prev_cnt, _ = _SWEEP_FAIL_BACKOFF.get((bind_key, oid), (0, 0.0))
                    new_cnt = prev_cnt + 1
                    delay = min(
                        _SWEEP_BACKOFF_MAX_SECONDS,
                        _SWEEP_BACKOFF_BASE_SECONDS * (2 ** min(new_cnt - 1, 6)),
                    )
                    _SWEEP_FAIL_BACKOFF[(bind_key, oid)] = (new_cnt, time.monotonic() + delay)
                    _logger.warning(
                        "timeout_close_order_failed",
                        order_id=oid,
                        fail_count=new_cnt,
                        backoff_seconds=delay,
                        error=str(exc),
                    )

            if len(batch_rows) < eff_batch_size:
                break

    return TimeoutSweepOut(
        closed_count=len(closed_ids),
        closed_order_ids=closed_ids,
        trace_id=trace_id_var.get(),
    )


_RECONCILE_SNAPSHOT_SQL = text(
    """
    WITH order_agg AS (
        SELECT
            oi."ProductID" AS product_id,
            COALESCE(SUM(CASE WHEN o."Status" = 'PENDING' THEN oi."Quantity" ELSE 0 END), 0) AS expected_reserved,
            COALESCE(SUM(CASE WHEN o."Status" = 'PAID' THEN oi."Quantity" ELSE 0 END), 0) AS expected_sold
        FROM orderitem oi
        JOIN orders o ON o."OrderID" = oi."OrderID"
        WHERE o."Status" IN ('PENDING', 'PAID')
        GROUP BY oi."ProductID"
    ),
    all_pids AS (
        SELECT product_id FROM inventory
        UNION
        SELECT product_id FROM order_agg
    )
    SELECT
        a.product_id,
        COALESCE(p."ProductName", '商品 #' || CAST(a.product_id AS TEXT)) AS product_name,
        CASE WHEN i.product_id IS NULL THEN 0 ELSE 1 END AS has_inventory,
        COALESCE(i.available, 0) AS available,
        COALESCE(i.reserved, 0) AS reserved,
        COALESCE(i.sold, 0) AS sold,
        COALESCE(oa.expected_reserved, 0) AS expected_reserved,
        COALESCE(oa.expected_sold, 0) AS expected_sold,
        (SELECT COUNT("OrderID") FROM orders WHERE "Status" = 'PENDING') AS pending_cnt,
        (SELECT COUNT("OrderID") FROM orders WHERE "Status" = 'PAID') AS paid_cnt,
        (SELECT COUNT("OrderID") FROM orders WHERE "Status" IN ('CANCELLED', 'CLOSED_TIMEOUT')) AS closed_cnt
    FROM all_pids a
    LEFT JOIN inventory i ON i.product_id = a.product_id
    LEFT JOIN order_agg oa ON oa.product_id = a.product_id
    LEFT JOIN product p ON p."ProductID" = a.product_id
    ORDER BY a.product_id ASC
    """
)


_RECONCILE_SKU_SQL = text(
    """
    WITH sku_order_agg AS (
        SELECT
            oi.sku_id AS sku_id,
            COALESCE(SUM(CASE WHEN o."Status" = 'PENDING' THEN oi."Quantity" ELSE 0 END), 0) AS expected_reserved,
            COALESCE(SUM(CASE WHEN o."Status" = 'PAID' THEN oi."Quantity" ELSE 0 END), 0) AS expected_sold
        FROM orderitem oi
        JOIN orders o ON o."OrderID" = oi."OrderID"
        WHERE o."Status" IN ('PENDING', 'PAID') AND oi.sku_id IS NOT NULL
        GROUP BY oi.sku_id
    )
    SELECT
        s.sku_id,
        s.product_id,
        s.sku_code,
        s.available,
        s.reserved,
        s.sold,
        COALESCE(soa.expected_reserved, 0) AS expected_reserved,
        COALESCE(soa.expected_sold, 0) AS expected_sold
    FROM product_skus s
    LEFT JOIN sku_order_agg soa ON soa.sku_id = s.sku_id
    ORDER BY s.sku_id ASC
    """
)


async def build_reconcile_report(db: AsyncSession) -> ReconcileReportOut:
    """Verify inventory and SKU conservation on a single consistent snapshot, including missing inventory rows."""
    bind = db.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "")

    async def _run_reads(exec_target) -> tuple[list, list, list, list]:
        snap_rows = list((await exec_target.execute(_RECONCILE_SNAPSHOT_SQL)).all())
        sku_rows = list((await exec_target.execute(_RECONCILE_SKU_SQL)).all())
        if snap_rows:
            pending_cnt = int(snap_rows[0][8] or 0)
            paid_cnt = int(snap_rows[0][9] or 0)
            closed_cnt = int(snap_rows[0][10] or 0)
        else:
            status_rows = (
                await exec_target.execute(
                    text('SELECT "Status", COUNT("OrderID") FROM orders GROUP BY "Status"')
                )
            ).all()
            status_counts = {str(st): int(cnt) for st, cnt in status_rows}
            pending_cnt = status_counts.get("PENDING", 0)
            paid_cnt = status_counts.get("PAID", 0)
            closed_cnt = status_counts.get("CANCELLED", 0) + status_counts.get("CLOSED_TIMEOUT", 0)

        anomaly_rows = list(
            (
                await exec_target.execute(
                    select(
                        PaymentEvent.event_id,
                        PaymentEvent.provider,
                        PaymentEvent.event_type,
                        PaymentEvent.amount,
                        PaymentEvent.anomaly_flag,
                        PaymentEvent.processed_at,
                    )
                    .where(PaymentEvent.anomaly_flag.is_not(None))
                    .order_by(PaymentEvent.id.desc())
                )
            ).all()
        )
        return snap_rows, sku_rows, [pending_cnt, paid_cnt, closed_cnt], anomaly_rows

    # SQLite's legacy sqlite3 isolation_level="" does NOT emit BEGIN for SELECT statements,
    # so multiple SELECTs run in autocommit unless we open an explicit DEFERRED read transaction.
    # PostgreSQL uses a dedicated REPEATABLE READ READ ONLY snapshot transaction so inventory CTE,
    # SKU CTE, order status counts, and anomaly payment events share one consistent MVCC view.
    from sqlalchemy.engine import Engine
    from sqlalchemy.ext.asyncio import AsyncEngine

    has_unflushed = bool(db.new or db.dirty or db.deleted)
    if dialect_name == "sqlite" and not has_unflushed and isinstance(bind, Engine):
        async_eng = AsyncEngine(bind)
        async with async_eng.connect() as raw_conn:
            ac_conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
            await ac_conn.exec_driver_sql("BEGIN DEFERRED")
            try:
                snap_rows, sku_rows, counts, anomaly_rows = await _run_reads(ac_conn)
            finally:
                await ac_conn.exec_driver_sql("ROLLBACK")
    elif dialect_name == "postgresql" and not has_unflushed and isinstance(bind, Engine):
        async_eng = AsyncEngine(bind)
        async with async_eng.connect() as raw_conn:
            rr_conn = await raw_conn.execution_options(
                isolation_level="REPEATABLE READ",
                postgresql_readonly=True,
            )
            try:
                snap_rows, sku_rows, counts, anomaly_rows = await _run_reads(rr_conn)
            finally:
                await rr_conn.rollback()
    else:
        snap_rows, sku_rows, counts, anomaly_rows = await _run_reads(db)

    pending_cnt, paid_cnt, closed_cnt = counts
    tracked_count = 0
    mismatches: list[ReconcileProductRow] = []

    for row in snap_rows:
        pid = int(row[0])
        pname = str(row[1])
        has_inv = bool(row[2])
        avail = int(row[3] or 0)
        resv = int(row[4] or 0)
        sold = int(row[5] or 0)
        er = int(row[6] or 0)
        es = int(row[7] or 0)
        if has_inv:
            tracked_count += 1
        balanced = has_inv and (resv == er) and (sold == es) and avail >= 0
        if not balanced:
            mismatches.append(
                ReconcileProductRow(
                    product_id=pid,
                    product_name=pname if has_inv else f"{pname}（缺失库存记录）",
                    available=avail,
                    reserved=resv,
                    sold=sold,
                    total_tracked=avail + resv + sold,
                    expected_reserved=er,
                    expected_sold=es,
                    balanced=False,
                )
            )

    sku_mismatches: list[ReconcileSkuRow] = []
    for srow in sku_rows:
        sid = int(srow[0])
        pid = int(srow[1])
        scode = str(srow[2])
        savail = int(srow[3] or 0)
        sresv = int(srow[4] or 0)
        ssold = int(srow[5] or 0)
        ser = int(srow[6] or 0)
        ses = int(srow[7] or 0)
        if not ((sresv == ser) and (ssold == ses) and savail >= 0):
            sku_mismatches.append(
                ReconcileSkuRow(
                    sku_id=sid,
                    product_id=pid,
                    sku_code=scode,
                    available=savail,
                    reserved=sresv,
                    sold=ssold,
                    expected_reserved=ser,
                    expected_sold=ses,
                    balanced=False,
                )
            )

    return ReconcileReportOut(
        checked_at=_iso_utc(_utc_now_naive()) or "",
        all_inventory_balanced=(len(mismatches) == 0 and len(sku_mismatches) == 0),
        mismatched_products=mismatches,
        tracked_products_count=tracked_count,
        tracked_skus_count=len(sku_rows),
        sku_mismatches=sku_mismatches,
        pending_orders_count=pending_cnt,
        paid_orders_count=paid_cnt,
        cancelled_or_timeout_orders_count=closed_cnt,
        anomaly_events_count=len(anomaly_rows),
        anomaly_events=[
            PaymentEventOut(
                event_id=str(e[0]),
                provider=str(e[1]),
                event_type=str(e[2]),
                amount=cents_to_yuan_str(int(e[3])),
                amount_cents=int(e[3]),
                anomaly_flag=e[4],
                processed_at=_iso_utc(e[5]) or "",
            )
            for e in anomaly_rows
        ],
        trace_id=trace_id_var.get(),
    )
