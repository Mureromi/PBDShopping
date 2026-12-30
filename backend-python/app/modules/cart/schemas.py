from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CartItemOut(BaseModel):
    cart_item_id: int
    product_id: int
    sku_id: int | None = None
    sku_code: str | None = None
    spec_combination: dict[str, str] | None = None
    name: str
    category_id: int | None = None
    category_name: str | None = None
    merchant_id: int | None = None
    merchant_name: str | None = None
    unit_price: str  # 2-decimal CNY string from live DB cents
    unit_price_cents: int
    quantity: int
    line_total: str  # 2-decimal CNY string from integer-cents multiplication
    line_total_cents: int
    available: int
    in_stock: bool
    is_active: bool
    images: list[str] = Field(default_factory=list)
    selected_options: str | None = None
    item_token: str | None = None
    warning: str | None = None


class CartSummaryOut(BaseModel):
    customer_id: int
    items: list[CartItemOut]
    total_items: int
    total_quantity: int
    subtotal: str
    subtotal_cents: int
    trace_id: str


class CartQtyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(ge=1, le=99)


class CartPreviewCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: int = Field(gt=0)
    sku_id: int | None = Field(default=None, gt=0)
    quantity: int = Field(default=1, ge=1, le=99)
    selected_options: str | None = Field(default=None, max_length=255)
    session_id: str | None = Field(default=None, max_length=128)


class CartConfirmPreviewOut(BaseModel):
    confirmation_token: str
    status: str  # PENDING | CONSUMED | CANCELLED | EXPIRED | REJECTED
    product_id: int
    sku_id: int | None = None
    product_name: str
    selected_options: str | None = None
    quantity: int
    unit_price: str
    unit_price_cents: int
    line_total: str
    line_total_cents: int
    available: int
    current_cart_quantity: int = 0
    projected_cart_quantity: int = 0
    session_id: str | None = None
    expires_at: str
    reason_code: str | None = None
    message: str


class CartConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_token: str = Field(min_length=8, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)


class CartConfirmResultOut(BaseModel):
    status: str  # CONSUMED | CANCELLED | EXPIRED | REJECTED
    confirmation_token: str
    idempotent_replay: bool = False
    fresh_preview_required: bool = False
    reason_code: str | None = None
    message: str
    product_id: int
    sku_id: int | None = None
    quantity_requested: int
    quantity_added: int = 0
    final_quantity: int = 0
    unit_price: str
    quoted_price: str
    cart_item_id: int | None = None
    cart: CartSummaryOut | None = None
    trace_id: str
