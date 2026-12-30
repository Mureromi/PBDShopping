from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.ratelimit import rate_limit_dep
from app.core.security import AuthenticatedUser, require_admin, require_customer
from app.modules.trade.schemas import (
    MockPayRequest,
    MockPayResultOut,
    OrderCancelRequest,
    OrderCreateRequest,
    OrderCreateResultOut,
    OrderOut,
    OrderPreviewOut,
    OrderPreviewRequest,
    ReconcileReportOut,
    TimeoutSweepOut,
)
from app.modules.trade.service import (
    build_reconcile_report,
    cancel_customer_order,
    close_expired_orders,
    create_order_from_cart,
    get_customer_order,
    list_customer_orders,
    mock_pay_order,
    preview_checkout_from_cart,
)

router = APIRouter(prefix="/api/v1", tags=["trade-v1"])


@router.post("/orders/preview", response_model=OrderPreviewOut)
async def preview_order(
    req: OrderPreviewRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> OrderPreviewOut:
    return await preview_checkout_from_cart(
        db,
        customer_id=user.user_id,
        cart_item_ids=req.cart_item_ids,
    )


@router.post(
    "/orders",
    response_model=OrderCreateResultOut,
    dependencies=[Depends(rate_limit_dep("order", "rate_limit_order"))],
)
async def create_order(
    req: OrderCreateRequest,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> OrderCreateResultOut:
    return await create_order_from_cart(
        db,
        customer_id=user.user_id,
        idem_key=idempotency_key,
        cart_item_ids=req.cart_item_ids,
        expected_total_cents=req.expected_total_cents,
        expected_items=req.expected_items,
        item_quantities=req.item_quantities,
        shipping_address_id=req.shipping_address_id,
    )


@router.get("/orders", response_model=list[OrderOut])
async def get_my_orders(
    limit: int = Query(default=30, ge=1, le=100),
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> list[OrderOut]:
    return await list_customer_orders(db, user.user_id, limit=limit)


@router.get("/orders/{order_ref}", response_model=OrderOut)
async def get_my_order_detail(
    order_ref: str,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> OrderOut:
    return await get_customer_order(db, customer_id=user.user_id, order_ref=order_ref)


@router.post("/orders/{order_id}/pay/mock", response_model=MockPayResultOut)
async def pay_order_mock(
    order_id: int,
    req: MockPayRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> MockPayResultOut:
    return await mock_pay_order(
        db,
        customer_id=user.user_id,
        order_id=order_id,
        event_id=req.event_id,
        amount_cents=req.amount_cents,
        simulated_outcome=req.simulated_outcome,
    )


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
async def cancel_order(
    order_id: int,
    req: OrderCancelRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> OrderOut:
    return await cancel_customer_order(
        db,
        customer_id=user.user_id,
        order_id=order_id,
        reason=req.reason,
    )


@router.post("/trade/reconcile/close-expired", response_model=TimeoutSweepOut)
async def sweep_expired_orders(
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> TimeoutSweepOut:
    return await close_expired_orders(db)


@router.get("/trade/reconcile", response_model=ReconcileReportOut)
async def get_reconcile_report(
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> ReconcileReportOut:
    return await build_reconcile_report(db)
