from __future__ import annotations

import secrets
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

# Store all monetary amounts as integer cents (1 yuan = 100 cents),
# converted strictly with Decimal ROUND_HALF_UP at application boundaries.
MoneyCol = Integer


class Admin(Base):
    __tablename__ = "admin"

    admin_id: Mapped[int] = mapped_column("AdminID", Integer, primary_key=True, autoincrement=True)
    admin_name: Mapped[str] = mapped_column("AdminName", String(50), nullable=False, unique=True)
    password: Mapped[str] = mapped_column("Password", String(255), nullable=False)


class Customer(Base):
    __tablename__ = "customer"
    __table_args__ = (
        CheckConstraint('"Money" >= 0', name="ck_customer_money_non_neg"),
    )

    customer_id: Mapped[int] = mapped_column("CustomerID", Integer, primary_key=True, autoincrement=True)
    customer_name: Mapped[str] = mapped_column("CustomerName", String(255), nullable=False, unique=True)
    password: Mapped[str] = mapped_column("Password", String(255), nullable=False)
    money: Mapped[int] = mapped_column("Money", MoneyCol, nullable=False, default=0)
    phone_number: Mapped[str | None] = mapped_column("PhoneNumber", String(30), nullable=True)
    address: Mapped[str | None] = mapped_column("Address", String(255), nullable=True)
    head_picture: Mapped[str | None] = mapped_column("HeadPicture", String(255), nullable=True)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class Merchant(Base):
    __tablename__ = "merchant"

    merchant_id: Mapped[int] = mapped_column("MerchantID", Integer, primary_key=True, autoincrement=True)
    merchant_name: Mapped[str] = mapped_column("MerchantName", String(255), nullable=False, unique=True)
    merchant_address: Mapped[str | None] = mapped_column("MerchantAddress", String(255), nullable=True)
    password: Mapped[str] = mapped_column("Password", String(255), nullable=False)
    phone_number: Mapped[str | None] = mapped_column("PhoneNumber", String(30), nullable=True)
    head_picture: Mapped[str | None] = mapped_column("HeadPicture", String(255), nullable=True)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class ProductCategory(Base):
    __tablename__ = "productcategory"

    category_id: Mapped[int] = mapped_column("CategoryID", Integer, primary_key=True, autoincrement=True)
    category_name: Mapped[str] = mapped_column("CategoryName", String(100), nullable=False)
    description: Mapped[str | None] = mapped_column("Description", String(255), nullable=True)
    image: Mapped[str | None] = mapped_column("Image", String(255), nullable=True)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class Product(Base):
    __tablename__ = "product"
    __table_args__ = (
        CheckConstraint('"Price" >= 0', name="ck_product_price_non_neg"),
        CheckConstraint('"Version" >= 1', name="ck_product_version_pos"),
        Index("idx_product_active_cat_price", "IsActive", "CategoryID", "Price"),
    )

    product_id: Mapped[int] = mapped_column("ProductID", Integer, primary_key=True, autoincrement=True)
    category_id: Mapped[int] = mapped_column(
        "CategoryID", ForeignKey("productcategory.CategoryID"), nullable=False, index=True
    )
    merchant_id: Mapped[int] = mapped_column(
        "MerchantID", ForeignKey("merchant.MerchantID"), nullable=False, index=True
    )
    product_name: Mapped[str] = mapped_column("ProductName", String(255), nullable=False)
    description: Mapped[str] = mapped_column("Description", String(1000), nullable=False, default="")
    price: Mapped[int] = mapped_column("Price", MoneyCol, nullable=False)
    is_active: Mapped[bool] = mapped_column("IsActive", Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column("Version", Integer, nullable=False, default=1)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )

    category: Mapped[ProductCategory] = relationship(lazy="selectin")
    images: Mapped[list[ProductImage]] = relationship(
        back_populates="product", lazy="selectin", cascade="all, delete-orphan"
    )
    inventory: Mapped[Inventory | None] = relationship(
        back_populates="product", lazy="selectin", uselist=False, cascade="all, delete-orphan"
    )
    specs: Mapped[list[ProductSpec]] = relationship(
        back_populates="product", lazy="selectin", cascade="all, delete-orphan"
    )


class ProductImage(Base):
    __tablename__ = "productimage"

    product_image_id: Mapped[int] = mapped_column(
        "ProductImageID", Integer, primary_key=True, autoincrement=True
    )
    product_id: Mapped[int] = mapped_column(
        "ProductID", ForeignKey("product.ProductID"), nullable=False, index=True
    )
    image: Mapped[str] = mapped_column("Image", String(500), nullable=False)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )

    product: Mapped[Product] = relationship(back_populates="images")


class Inventory(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        CheckConstraint("available >= 0", name="ck_inventory_available_non_neg"),
        CheckConstraint("reserved >= 0", name="ck_inventory_reserved_non_neg"),
        CheckConstraint("sold >= 0", name="ck_inventory_sold_non_neg"),
    )

    product_id: Mapped[int] = mapped_column(
        ForeignKey("product.ProductID"), primary_key=True
    )
    available: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sold: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    product: Mapped[Product] = relationship(back_populates="inventory")


class ProductSpec(Base):
    __tablename__ = "product_spec"
    __table_args__ = (
        UniqueConstraint("product_id", "spec_key", name="uq_product_spec_key"),
    )

    spec_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("product.ProductID"), nullable=False, index=True
    )
    spec_key: Mapped[str] = mapped_column(String(64), nullable=False)
    spec_value: Mapped[str] = mapped_column(String(255), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source_note: Mapped[str] = mapped_column(String(255), nullable=False, default="商品资料卡")

    product: Mapped[Product] = relationship(back_populates="specs")


class PolicyChunk(Base):
    __tablename__ = "policy_chunk"

    chunk_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    scope: Mapped[str] = mapped_column(String(64), nullable=False, default="after_sales")
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="2026.1")
    content: Mapped[str] = mapped_column(Text, nullable=False)


class CartItem(Base):
    __tablename__ = "cartitem"
    __table_args__ = (
        UniqueConstraint("CustomerID", "ProductID", name="idx_cart_product"),
        CheckConstraint('"Quantity" > 0', name="cartitem_chk_1"),
    )

    cart_item_id: Mapped[int] = mapped_column("CartItemID", Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        "CustomerID", ForeignKey("customer.CustomerID"), nullable=False, index=True
    )
    product_id: Mapped[int] = mapped_column(
        "ProductID", ForeignKey("product.ProductID"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column("Quantity", Integer, nullable=False, default=1)
    selected_options: Mapped[str | None] = mapped_column("SelectedOptions", String(255), nullable=True)
    item_token: Mapped[str] = mapped_column(
        "item_token",
        String(64),
        nullable=False,
        unique=True,
        index=True,
        default=lambda: secrets.token_hex(16),
    )
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint('"TotalPrice" >= 0', name="ck_orders_total_non_neg"),
        CheckConstraint(
            "\"Status\" IN ('PENDING', 'PAID', 'CANCELLED', 'CLOSED_TIMEOUT')",
            name="ck_orders_status_valid",
        ),
        Index("idx_orders_status_expires", "Status", "ExpiresAt"),
    )

    order_id: Mapped[int] = mapped_column("OrderID", Integer, primary_key=True, autoincrement=True)
    order_no: Mapped[str | None] = mapped_column("OrderNo", String(64), nullable=True, unique=True)
    customer_id: Mapped[int] = mapped_column(
        "CustomerID", ForeignKey("customer.CustomerID"), nullable=False, index=True
    )
    merchant_id: Mapped[int] = mapped_column(
        "MerchantID", ForeignKey("merchant.MerchantID"), nullable=False, index=True
    )
    total_price: Mapped[int] = mapped_column("TotalPrice", MoneyCol, nullable=False)
    status: Mapped[str] = mapped_column("Status", String(32), nullable=False, default="PENDING")
    expires_at: Mapped[datetime | None] = mapped_column("ExpiresAt", DateTime, nullable=True)
    closing_at: Mapped[datetime | None] = mapped_column("ClosingAt", DateTime, nullable=True)
    closed_reason: Mapped[str | None] = mapped_column("ClosedReason", String(128), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column("PaidAt", DateTime, nullable=True)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )

    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", lazy="selectin", cascade="all, delete-orphan"
    )


class OrderItem(Base):
    __tablename__ = "orderitem"
    __table_args__ = (
        CheckConstraint('"Quantity" > 0', name="ck_orderitem_qty_pos"),
        CheckConstraint('"Price" >= 0', name="ck_orderitem_price_non_neg"),
    )

    order_item_id: Mapped[int] = mapped_column(
        "OrderItemID", Integer, primary_key=True, autoincrement=True
    )
    order_id: Mapped[int] = mapped_column(
        "OrderID", ForeignKey("orders.OrderID"), nullable=False, index=True
    )
    product_id: Mapped[int] = mapped_column(
        "ProductID", ForeignKey("product.ProductID"), nullable=False, index=True
    )
    product_name_snapshot: Mapped[str | None] = mapped_column(
        "ProductNameSnapshot", String(255), nullable=True
    )
    quantity: Mapped[int] = mapped_column("Quantity", Integer, nullable=False)
    price: Mapped[int] = mapped_column("Price", MoneyCol, nullable=False)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )

    order: Mapped[Order] = relationship(back_populates="items")


class LogisticsInfo(Base):
    __tablename__ = "logisticsinfo"

    logistics_id: Mapped[int] = mapped_column("LogisticsID", Integer, primary_key=True, autoincrement=True)
    order_item_id: Mapped[int] = mapped_column(
        "OrderItemID", ForeignKey("orderitem.OrderItemID"), nullable=False, unique=True
    )
    logistics_company: Mapped[str | None] = mapped_column("LogisticsCompany", String(100), nullable=True)
    tracking_number: Mapped[str | None] = mapped_column("TrackingNumber", String(50), nullable=True)
    status: Mapped[str | None] = mapped_column("Status", String(50), nullable=True)
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class Review(Base):
    __tablename__ = "review"
    __table_args__ = (
        CheckConstraint('"Rating" >= 0 AND "Rating" <= 5', name="ck_review_rating_range"),
    )

    review_id: Mapped[int] = mapped_column("ReviewID", Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        "CustomerID", ForeignKey("customer.CustomerID"), nullable=False, index=True
    )
    order_item_id: Mapped[int] = mapped_column(
        "OrderItemID", ForeignKey("orderitem.OrderItemID"), nullable=False, index=True
    )
    product_id: Mapped[int | None] = mapped_column(
        "ProductID", ForeignKey("product.ProductID"), nullable=True, index=True
    )
    rating: Mapped[Decimal] = mapped_column("Rating", Numeric(5, 2, asdecimal=True), nullable=False)
    comment: Mapped[str] = mapped_column("Comment", String(500), nullable=False, default="")
    added_at: Mapped[datetime] = mapped_column("AddedAt", DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        "UpdatedAt", DateTime, server_default=func.now(), onupdate=func.now()
    )


class ReturnExchange(Base):
    __tablename__ = "returnexchange"
    __table_args__ = (
        UniqueConstraint("OrderItemID", "CustomerID", name="uq_return_orderitem_customer"),
    )

    request_id: Mapped[int] = mapped_column("RequestID", Integer, primary_key=True, autoincrement=True)
    order_item_id: Mapped[int] = mapped_column(
        "OrderItemID", ForeignKey("orderitem.OrderItemID"), nullable=False
    )
    customer_id: Mapped[int] = mapped_column(
        "CustomerID", ForeignKey("customer.CustomerID"), nullable=False
    )
    request_type: Mapped[str | None] = mapped_column("RequestType", String(50), nullable=True)
    reason: Mapped[str | None] = mapped_column("Reason", String(255), nullable=True)
    status: Mapped[int | None] = mapped_column("Status", Integer, nullable=True)
    logistics_company: Mapped[str | None] = mapped_column("LogisticsCompany", String(255), nullable=True)
    tracking_number: Mapped[str | None] = mapped_column("TrackingNumber", String(255), nullable=True)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_key"
    __table_args__ = (
        UniqueConstraint("customer_id", "idem_key", name="uq_idempotency_customer_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.CustomerID"), nullable=False, index=True)
    idem_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_payload_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.OrderID"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Payment(Base):
    __tablename__ = "payment"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_payment_amount_pos"),
        CheckConstraint("attempt_no >= 1", name="ck_payment_attempt_pos"),
        CheckConstraint("retry_count >= 0", name="ck_payment_retry_non_neg"),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'CLOSED', 'UNCERTAIN')",
            name="ck_payment_status_valid",
        ),
        Index("idx_payment_order_status", "order_id", "status"),
    )

    payment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    payment_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.OrderID"), nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.CustomerID"), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="mock_pay")
    amount: Mapped[int] = mapped_column(MoneyCol, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="CNY")
    # PENDING | PROCESSING | SUCCEEDED | FAILED | CLOSED | UNCERTAIN
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    needs_manual_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    simulated_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class PaymentEvent(Base):
    __tablename__ = "payment_event"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_payment_event_amount_non_neg"),
        UniqueConstraint("provider", "event_id", name="uq_payment_event_provider_event"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payment_no: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    order_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount: Mapped[int] = mapped_column(MoneyCol, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="CNY")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    anomaly_flag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CartConfirmation(Base):
    __tablename__ = "cart_confirmation"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_cart_confirm_qty_pos"),
        CheckConstraint("quoted_price >= 0", name="ck_cart_confirm_price_non_neg"),
        CheckConstraint(
            "status IN ('PENDING', 'CONSUMED', 'CANCELLED', 'EXPIRED', 'REJECTED')",
            name="ck_cart_confirm_status_valid",
        ),
        Index("idx_cart_confirm_customer_status", "customer_id", "status", "expires_at"),
    )

    confirmation_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customer.CustomerID"), nullable=False, index=True)
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.ProductID"), nullable=False)
    product_name_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_options: Mapped[str | None] = mapped_column(String(255), nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    quoted_price: Mapped[int] = mapped_column(MoneyCol, nullable=False)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # PENDING | CONSUMED | CANCELLED | EXPIRED | REJECTED
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cart_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class AssistantSessionState(Base):
    __tablename__ = "assistant_session"

    session_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    owner_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    filters_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    last_product_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    history_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
