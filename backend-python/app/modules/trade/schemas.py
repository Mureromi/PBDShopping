from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OrderPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cart_item_ids: list[int] = Field(min_length=1, max_length=50)


class OrderPreviewItemOut(BaseModel):
    cart_item_id: int
    product_id: int
    sku_id: int | None = None
    merchant_id: int | None = None
    product_name: str
    selected_options: str | None = None
    item_token: str | None = None
    quantity: int
    unit_price: str
    unit_price_cents: int
    line_total: str
    line_total_cents: int
    available: int
    is_active: bool
    ok: bool
    issue: str | None = None


class OrderPreviewOut(BaseModel):
    items: list[OrderPreviewItemOut]
    total_quantity: int
    total_cents: int
    total: str
    merchant_id: int | None = None
    merchant_ids: list[int] = Field(default_factory=list)
    merchant_conflict: bool = False
    can_submit: bool
    issues: list[str] = Field(default_factory=list)
    ttl_seconds: int
    trace_id: str


class OrderCreateItemOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cart_item_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=99)


class ExpectedOrderItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cart_item_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    sku_id: int | None = Field(default=None, gt=0)
    merchant_id: int | None = Field(default=None, gt=0)
    quantity: int = Field(ge=1, le=99)
    unit_price_cents: int = Field(ge=0)
    selected_options: str | None = None
    item_token: str | None = Field(default=None, max_length=64)


class OrderCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cart_item_ids: list[int] = Field(min_length=1, max_length=50)
    expected_total_cents: int | None = Field(default=None, ge=0)
    expected_items: list[ExpectedOrderItem] | None = Field(default=None, max_length=50)
    item_quantities: list[OrderCreateItemOverride] | None = None
    shipping_address_id: int | None = Field(default=None, gt=0)


class OrderItemOut(BaseModel):
    order_item_id: int
    product_id: int
    sku_id: int | None = None
    sku_spec_snapshot: dict[str, str] | None = None
    product_name: str
    quantity: int
    unit_price: str
    unit_price_cents: int
    line_total: str
    line_total_cents: int


class PaymentEventOut(BaseModel):
    event_id: str
    provider: str
    event_type: str
    amount: str
    amount_cents: int
    anomaly_flag: str | None = None
    processed_at: str


class PaymentOut(BaseModel):
    payment_no: str
    provider: str
    amount: str
    amount_cents: int
    status: str
    simulated_outcome: str | None = None
    needs_manual_review: bool = False
    last_error: str | None = None
    created_at: str


class OrderOut(BaseModel):
    order_id: int
    order_no: str
    customer_id: int
    merchant_id: int
    status: str  # PENDING | PAID | SHIPPED | COMPLETED | REFUNDING | REFUNDED | CANCELLED | CLOSED_TIMEOUT
    total: str
    total_cents: int
    shipping_address_id: int | None = None
    shipping_address_snapshot: dict[str, object] | None = None
    expires_at: str | None = None
    paid_at: str | None = None
    closing_at: str | None = None
    closed_reason: str | None = None
    created_at: str
    is_mock_payment: bool = True
    items: list[OrderItemOut] = Field(default_factory=list)
    payments: list[PaymentOut] = Field(default_factory=list)
    payment_events: list[PaymentEventOut] = Field(default_factory=list)


class OrderCreateResultOut(BaseModel):
    order: OrderOut
    idempotent_replay: bool = False
    remaining_cart_count: int
    message: str
    trace_id: str


class MockPayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str | None = Field(default=None, min_length=4, max_length=128)
    amount_cents: int | None = Field(default=None, ge=0)
    simulated_outcome: Literal["succeeded", "failed"] = Field(default="succeeded")


class MockPayResultOut(BaseModel):
    order: OrderOut
    payment_no: str | None = None
    event_id: str
    provider: str = "mock_pay"
    is_simulation: bool = True
    duplicate_event: bool = False
    duplicate_payment_blocked: bool = False
    anomaly_flag: str | None = None
    message: str
    trace_id: str


class OrderCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="用户主动取消", max_length=120)


class TimeoutSweepOut(BaseModel):
    closed_count: int
    closed_order_ids: list[int]
    trace_id: str


class ReconcileProductRow(BaseModel):
    product_id: int
    product_name: str
    available: int
    reserved: int
    sold: int
    total_tracked: int
    expected_reserved: int
    expected_sold: int
    balanced: bool


class ReconcileSkuRow(BaseModel):
    sku_id: int
    product_id: int
    sku_code: str
    available: int
    reserved: int
    sold: int
    expected_reserved: int
    expected_sold: int
    balanced: bool


class ReconcileReportOut(BaseModel):
    checked_at: str
    all_inventory_balanced: bool
    mismatched_products: list[ReconcileProductRow]
    tracked_products_count: int
    tracked_skus_count: int = 0
    sku_mismatches: list[ReconcileSkuRow] = Field(default_factory=list)
    pending_orders_count: int
    paid_orders_count: int
    cancelled_or_timeout_orders_count: int
    anomaly_events_count: int
    anomaly_events: list[PaymentEventOut]
    trace_id: str


class OrderStatusEventOut(BaseModel):
    event_id: int
    order_id: int
    from_status: str | None = None
    to_status: str
    event_type: str
    actor_type: str
    actor_id: int | None = None
    reason: str
    metadata_json: dict[str, object] | None = None
    trace_id: str | None = None
    created_at: str


class InventoryLedgerOut(BaseModel):
    ledger_id: int
    product_id: int
    sku_id: int | None = None
    order_id: int | None = None
    refund_id: int | None = None
    event_type: str
    delta_available: int
    delta_reserved: int
    delta_sold: int
    after_available: int | None = None
    after_reserved: int | None = None
    after_sold: int | None = None
    actor_type: str
    actor_id: int | None = None
    idempotency_ref: str | None = None
    note: str
    created_at: str


class OrderShipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    logistics_company: str | None = Field(default=None, min_length=1, max_length=100)
    tracking_number: str | None = Field(default=None, min_length=1, max_length=50)
    note: str = Field(default="", max_length=255)


class OrderConfirmReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note: str = Field(default="", max_length=255)


class RefundCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    amount_cents: int | None = Field(default=None, gt=0)
    reason: str = Field(default="用户申请退款", min_length=1, max_length=255)
    restock_inventory: bool | None = None


class RefundReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note: str = Field(default="", max_length=255)
    restock_inventory: bool | None = None


class RefundOut(BaseModel):
    refund_id: int
    refund_no: str
    order_id: int
    payment_id: int | None = None
    customer_id: int
    idempotency_key: str
    amount: str
    amount_cents: int
    currency: str
    status: str
    refund_type: str
    restock_inventory: bool
    order_status_before_refund: str
    reason: str
    reviewer_type: str | None = None
    reviewer_id: int | None = None
    review_note: str | None = None
    processed_at: str | None = None
    created_at: str
    updated_at: str


class RefundActionResultOut(BaseModel):
    refund: RefundOut
    order: OrderOut
    idempotent_replay: bool = False
    message: str
    trace_id: str
