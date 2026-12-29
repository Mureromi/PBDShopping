"""p0_constraints_and_index_cleanup

Revision ID: f14d6e9b3c25
Revises: e03c5d8a2b14
Create Date: 2026-12-29 15:45:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f14d6e9b3c25"
down_revision: str | None = "e03c5d8a2b14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("customer", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_customer_money_non_neg", '"Money" >= 0')

    with op.batch_alter_table("product", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_product_price_non_neg", '"Price" >= 0')
        batch_op.create_check_constraint("ck_product_version_pos", '"Version" >= 1')

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_orders_total_non_neg", '"TotalPrice" >= 0')
        batch_op.create_check_constraint(
            "ck_orders_status_valid",
            "\"Status\" IN ('PENDING', 'PAID', 'CANCELLED', 'CLOSED_TIMEOUT')",
        )
        # Drop the verified duplicate UNIQUE index (keep uq_orders_order_no unique constraint).
        batch_op.drop_index("ix_orders_OrderNo")
        batch_op.create_index("idx_orders_customer_order_id", ["CustomerID", "OrderID"], unique=False)

    with op.batch_alter_table("orderitem", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_orderitem_qty_pos", '"Quantity" > 0')
        batch_op.create_check_constraint("ck_orderitem_price_non_neg", '"Price" >= 0')

    with op.batch_alter_table("payment", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_payment_amount_pos", "amount > 0")
        batch_op.create_check_constraint("ck_payment_attempt_pos", "attempt_no >= 1")
        batch_op.create_check_constraint("ck_payment_retry_non_neg", "retry_count >= 0")
        batch_op.create_check_constraint(
            "ck_payment_status_valid",
            "status IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'CLOSED', 'UNCERTAIN')",
        )

    with op.batch_alter_table("payment_event", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_payment_event_amount_non_neg", "amount >= 0")

    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_cart_confirm_qty_pos", "quantity > 0")
        batch_op.create_check_constraint("ck_cart_confirm_price_non_neg", "quoted_price >= 0")
        batch_op.create_check_constraint(
            "ck_cart_confirm_status_valid",
            "status IN ('PENDING', 'CONSUMED', 'CANCELLED', 'EXPIRED', 'REJECTED')",
        )
        batch_op.create_index(
            "idx_cart_confirm_customer_status",
            ["customer_id", "status", "expires_at"],
            unique=False,
        )

    with op.batch_alter_table("review", schema=None) as batch_op:
        batch_op.create_check_constraint("ck_review_rating_range", '"Rating" >= 0 AND "Rating" <= 5')


def downgrade() -> None:
    with op.batch_alter_table("review", schema=None) as batch_op:
        batch_op.drop_constraint("ck_review_rating_range", type_="check")

    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.drop_index("idx_cart_confirm_customer_status")
        batch_op.drop_constraint("ck_cart_confirm_status_valid", type_="check")
        batch_op.drop_constraint("ck_cart_confirm_price_non_neg", type_="check")
        batch_op.drop_constraint("ck_cart_confirm_qty_pos", type_="check")

    with op.batch_alter_table("payment_event", schema=None) as batch_op:
        batch_op.drop_constraint("ck_payment_event_amount_non_neg", type_="check")

    with op.batch_alter_table("payment", schema=None) as batch_op:
        batch_op.drop_constraint("ck_payment_status_valid", type_="check")
        batch_op.drop_constraint("ck_payment_retry_non_neg", type_="check")
        batch_op.drop_constraint("ck_payment_attempt_pos", type_="check")
        batch_op.drop_constraint("ck_payment_amount_pos", type_="check")

    with op.batch_alter_table("orderitem", schema=None) as batch_op:
        batch_op.drop_constraint("ck_orderitem_price_non_neg", type_="check")
        batch_op.drop_constraint("ck_orderitem_qty_pos", type_="check")

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_index("idx_orders_customer_order_id")
        batch_op.create_index("ix_orders_OrderNo", ["OrderNo"], unique=True)
        batch_op.drop_constraint("ck_orders_status_valid", type_="check")
        batch_op.drop_constraint("ck_orders_total_non_neg", type_="check")

    with op.batch_alter_table("product", schema=None) as batch_op:
        batch_op.drop_constraint("ck_product_version_pos", type_="check")
        batch_op.drop_constraint("ck_product_price_non_neg", type_="check")

    with op.batch_alter_table("customer", schema=None) as batch_op:
        batch_op.drop_constraint("ck_customer_money_non_neg", type_="check")
