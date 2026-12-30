"""p04_cart_token_and_drop_redundant_index

Revision ID: a25e7f1c4d36
Revises: f14d6e9b3c25
Create Date: 2026-12-30 05:35:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a25e7f1c4d36"
down_revision: str | None = "f14d6e9b3c25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Drop redundant idx_orders_customer_order_id safely if present (handles both
    #    databases migrated at c4b5a1fc and databases migrated at 8d5bad1c).
    order_indexes = {idx["name"] for idx in inspector.get_indexes("orders")}
    if "idx_orders_customer_order_id" in order_indexes:
        op.drop_index("idx_orders_customer_order_id", table_name="orders")

    # 2. Add immutable/rotatable per-row item_token on cartitem to prevent reused
    #    CartItemID values from letting stale checkout tabs consume newly re-added rows.
    cart_cols = {col["name"] for col in inspector.get_columns("cartitem")}
    if "item_token" not in cart_cols:
        default_expr = (
            sa.text("(lower(hex(randomblob(16))))")
            if bind.dialect.name == "sqlite"
            else sa.text("replace(gen_random_uuid()::text, '-', '')")
        )
        with op.batch_alter_table("cartitem", schema=None) as batch_op:
            batch_op.add_column(sa.Column("item_token", sa.String(length=64), nullable=True, server_default=default_expr))
        # Backfill any pre-existing rows before enforcing NOT NULL + UNIQUE.
        if bind.dialect.name == "sqlite":
            bind.execute(sa.text("UPDATE cartitem SET item_token = lower(hex(randomblob(16))) WHERE item_token IS NULL OR item_token = ''"))
        else:
            bind.execute(sa.text("UPDATE cartitem SET item_token = replace(gen_random_uuid()::text, '-', '') WHERE item_token IS NULL OR item_token = ''"))
        with op.batch_alter_table("cartitem", schema=None) as batch_op:
            batch_op.alter_column("item_token", existing_type=sa.String(length=64), nullable=False, server_default=default_expr)
            batch_op.create_index("ix_cartitem_item_token", ["item_token"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cart_cols = {col["name"] for col in inspector.get_columns("cartitem")}
    if "item_token" in cart_cols:
        with op.batch_alter_table("cartitem", schema=None) as batch_op:
            batch_op.drop_index("ix_cartitem_item_token")
            batch_op.drop_column("item_token")

    order_indexes = {idx["name"] for idx in inspector.get_indexes("orders")}
    if "idx_orders_customer_order_id" not in order_indexes:
        op.create_index("idx_orders_customer_order_id", "orders", ["CustomerID", "OrderID"], unique=False)
