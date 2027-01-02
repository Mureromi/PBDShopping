from __future__ import annotations

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.core.logging import trace_id_var
from app.models.entities import OrderStatusEvent

ORDER_STATUSES: frozenset[str] = frozenset(
    {
        "PENDING",
        "PAID",
        "SHIPPED",
        "COMPLETED",
        "REFUNDING",
        "REFUNDED",
        "CANCELLED",
        "CLOSED_TIMEOUT",
    }
)

TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(
    {
        "REFUNDED",
        "CANCELLED",
        "CLOSED_TIMEOUT",
    }
)

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "PENDING": frozenset({"PAID", "CANCELLED", "CLOSED_TIMEOUT"}),
    "PAID": frozenset({"SHIPPED", "REFUNDING", "REFUNDED"}),
    "SHIPPED": frozenset({"COMPLETED", "REFUNDING", "REFUNDED"}),
    "COMPLETED": frozenset({"REFUNDING", "REFUNDED"}),
    "REFUNDING": frozenset({"REFUNDED", "PAID", "SHIPPED", "COMPLETED"}),
    "REFUNDED": frozenset(),
    "CANCELLED": frozenset(),
    "CLOSED_TIMEOUT": frozenset(),
}


def assert_valid_transition(from_status: str | None, to_status: str) -> None:
    """Validate order finite state machine transition strictly."""
    if to_status not in ORDER_STATUSES:
        raise AppError(
            code="INVALID_ORDER_STATE_TRANSITION",
            message=f"非法的目标订单状态：{to_status}",
            status_code=status.HTTP_409_CONFLICT,
            details={"from_status": from_status, "to_status": to_status},
        )
    if from_status is None:
        if to_status != "PENDING":
            raise AppError(
                code="INVALID_ORDER_STATE_TRANSITION",
                message=f"新订单必须以 PENDING 创建，不能直接进入 {to_status}",
                status_code=status.HTTP_409_CONFLICT,
                details={"from_status": from_status, "to_status": to_status},
            )
        return
    allowed = ALLOWED_TRANSITIONS.get(from_status, frozenset())
    if to_status not in allowed:
        raise AppError(
            code="INVALID_ORDER_STATE_TRANSITION",
            message=f"订单不允许从状态 {from_status} 变更为 {to_status}",
            status_code=status.HTTP_409_CONFLICT,
            details={"from_status": from_status, "to_status": to_status},
        )


def record_order_status_event(
    db: AsyncSession,
    *,
    order_id: int,
    from_status: str | None,
    to_status: str,
    event_type: str,
    actor_type: str,
    actor_id: int | None = None,
    reason: str = "",
    metadata: dict[str, object] | None = None,
) -> OrderStatusEvent:
    """Validate and stage an append-only OrderStatusEvent row inside the caller's transaction."""
    assert_valid_transition(from_status, to_status)
    ev = OrderStatusEvent(
        order_id=int(order_id),
        from_status=from_status,
        to_status=to_status,
        event_type=event_type[:40],
        actor_type=actor_type[:24],
        actor_id=int(actor_id) if actor_id is not None else None,
        reason=(reason or "")[:255],
        metadata_json=metadata,
        trace_id=trace_id_var.get() or None,
    )
    db.add(ev)
    return ev
