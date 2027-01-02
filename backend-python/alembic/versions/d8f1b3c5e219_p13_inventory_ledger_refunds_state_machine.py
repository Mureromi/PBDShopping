"""p13_inventory_ledger_refunds_state_machine

Revision ID: d8f1b3c5e219
Revises: c4e8a91d2f07
Create Date: 2027-01-02 09:30:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8f1b3c5e219"
down_revision: str | None = "c4e8a91d2f07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ORDER_STATUS_P13_CHECK = (
    "\"Status\" IN ('PENDING', 'PAID', 'SHIPPED', 'COMPLETED', 'REFUNDING', "
    "'REFUNDED', 'CANCELLED', 'CLOSED_TIMEOUT')"
)
_ORDER_STATUS_P12_CHECK = "\"Status\" IN ('PENDING', 'PAID', 'CANCELLED', 'CLOSED_TIMEOUT')"
_EVENT_TO_STATUS_P13_CHECK = (
    "to_status IN ('PENDING', 'PAID', 'SHIPPED', 'COMPLETED', 'REFUNDING', "
    "'REFUNDED', 'CANCELLED', 'CLOSED_TIMEOUT')"
)


def _sqlite_orders_has_check(bind: sa.engine.Connection, name: str) -> bool:
    row = bind.execute(
        sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name='orders'")
    ).fetchone()
    return bool(row and row[0] and name in str(row[0]))


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type = postgresql.JSONB(astext_type=sa.Text()) if is_pg else sa.JSON()
    now_default = sa.text("CURRENT_TIMESTAMP")

    # 1. Expand orders."Status" CHECK constraint to 8 lifecycle states
    if is_pg:
        op.execute("ALTER TABLE orders DROP CONSTRAINT IF EXISTS ck_orders_status_valid")
        op.create_check_constraint("ck_orders_status_valid", "orders", _ORDER_STATUS_P13_CHECK)
    else:
        with op.batch_alter_table("orders", schema=None) as batch_op:
            if _sqlite_orders_has_check(bind, "ck_orders_status_valid"):
                batch_op.drop_constraint("ck_orders_status_valid", type_="check")
            batch_op.create_check_constraint("ck_orders_status_valid", _ORDER_STATUS_P13_CHECK)

    # 2. refunds table (idempotent partial/full refunds with restock flag)
    op.create_table(
        "refunds",
        sa.Column("refund_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("refund_no", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("payment_id", sa.Integer(), nullable=True),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="CNY"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("refund_type", sa.String(length=16), nullable=False, server_default="FULL"),
        sa.Column("restock_inventory", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("order_status_before_refund", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("reviewer_type", sa.String(length=24), nullable=True),
        sa.Column("reviewer_id", sa.Integer(), nullable=True),
        sa.Column("review_note", sa.String(length=255), nullable=True),
        sa.Column("processed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("amount_cents > 0", name="ck_refunds_amount_pos"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'SUCCEEDED', 'REJECTED', 'FAILED')",
            name="ck_refunds_status_valid",
        ),
        sa.CheckConstraint(
            "refund_type IN ('FULL', 'PARTIAL')",
            name="ck_refunds_type_valid",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.OrderID"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["payment_id"], ["payment.payment_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["customer_id"], ["customer.CustomerID"]),
        sa.PrimaryKeyConstraint("refund_id"),
        sa.UniqueConstraint("refund_no"),
        sa.UniqueConstraint("order_id", "idempotency_key", name="uq_refunds_order_idem_key"),
    )
    op.create_index("ix_refunds_order_id", "refunds", ["order_id"], unique=False)
    op.create_index("ix_refunds_payment_id", "refunds", ["payment_id"], unique=False)
    op.create_index("ix_refunds_customer_id", "refunds", ["customer_id"], unique=False)
    op.create_index("idx_refunds_order_status", "refunds", ["order_id", "status"], unique=False)

    # 3. order_status_events table (append-only state transition audit trail)
    op.create_table(
        "order_status_events",
        sa.Column("event_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("actor_type", sa.String(length=24), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("metadata_json", json_type, nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint(_EVENT_TO_STATUS_P13_CHECK, name="ck_order_status_events_to_valid"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.OrderID"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index("ix_order_status_events_order_id", "order_status_events", ["order_id"], unique=False)
    op.create_index(
        "idx_order_status_events_order_created",
        "order_status_events",
        ["order_id", "created_at", "event_id"],
        unique=False,
    )

    # 4. inventory_ledger table (append-only double-entry inventory journal)
    op.create_table(
        "inventory_ledger",
        sa.Column("ledger_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("sku_id", sa.Integer(), nullable=True),
        sa.Column("order_id", sa.Integer(), nullable=True),
        sa.Column("refund_id", sa.Integer(), nullable=True),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("delta_available", sa.Integer(), nullable=False),
        sa.Column("delta_reserved", sa.Integer(), nullable=False),
        sa.Column("delta_sold", sa.Integer(), nullable=False),
        sa.Column("after_available", sa.Integer(), nullable=True),
        sa.Column("after_reserved", sa.Integer(), nullable=True),
        sa.Column("after_sold", sa.Integer(), nullable=True),
        sa.Column("actor_type", sa.String(length=24), nullable=False, server_default="system"),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("idempotency_ref", sa.String(length=128), nullable=True),
        sa.Column("note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint(
            "event_type IN ('RESERVE', 'RELEASE_CANCEL', 'RELEASE_TIMEOUT', 'COMMIT_SOLD', "
            "'REFUND_RESTOCK', 'MERCHANT_ADJUST', 'INIT_SEED')",
            name="ck_inventory_ledger_event_type",
        ),
        sa.ForeignKeyConstraint(["product_id"], ["product.ProductID"]),
        sa.ForeignKeyConstraint(["sku_id"], ["product_skus.sku_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.OrderID"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["refund_id"], ["refunds.refund_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("ledger_id"),
        sa.UniqueConstraint("idempotency_ref", name="uq_inv_ledger_idempotency_ref"),
    )
    op.create_index("ix_inventory_ledger_product_id", "inventory_ledger", ["product_id"], unique=False)
    op.create_index("ix_inventory_ledger_sku_id", "inventory_ledger", ["sku_id"], unique=False)
    op.create_index("ix_inventory_ledger_order_id", "inventory_ledger", ["order_id"], unique=False)
    op.create_index("ix_inventory_ledger_refund_id", "inventory_ledger", ["refund_id"], unique=False)
    op.create_index(
        "idx_inv_ledger_product_created",
        "inventory_ledger",
        ["product_id", "created_at", "ledger_id"],
        unique=False,
    )
    op.create_index(
        "idx_inv_ledger_sku_created",
        "inventory_ledger",
        ["sku_id", "created_at", "ledger_id"],
        unique=False,
    )

    # 5. PostgreSQL partial unique index: at most one PENDING refund per order
    if is_pg:
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_refunds_one_pending_per_order_pg "
            "ON refunds (order_id) WHERE status = 'PENDING'"
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute("DROP INDEX IF EXISTS uq_refunds_one_pending_per_order_pg")

    op.drop_index("idx_inv_ledger_sku_created", table_name="inventory_ledger")
    op.drop_index("idx_inv_ledger_product_created", table_name="inventory_ledger")
    op.drop_index("ix_inventory_ledger_refund_id", table_name="inventory_ledger")
    op.drop_index("ix_inventory_ledger_order_id", table_name="inventory_ledger")
    op.drop_index("ix_inventory_ledger_sku_id", table_name="inventory_ledger")
    op.drop_index("ix_inventory_ledger_product_id", table_name="inventory_ledger")
    op.drop_table("inventory_ledger")

    op.drop_index("idx_order_status_events_order_created", table_name="order_status_events")
    op.drop_index("ix_order_status_events_order_id", table_name="order_status_events")
    op.drop_table("order_status_events")

    op.drop_index("idx_refunds_order_status", table_name="refunds")
    op.drop_index("ix_refunds_customer_id", table_name="refunds")
    op.drop_index("ix_refunds_payment_id", table_name="refunds")
    op.drop_index("ix_refunds_order_id", table_name="refunds")
    op.drop_table("refunds")

    # Normalize post-PAID P1.3 statuses before restoring P1.2 4-state CHECK constraint
    bind.execute(
        sa.text(
            "UPDATE orders SET \"Status\" = 'PAID' "
            "WHERE \"Status\" IN ('SHIPPED', 'COMPLETED', 'REFUNDING', 'REFUNDED')"
        )
    )
    if is_pg:
        op.execute("ALTER TABLE orders DROP CONSTRAINT IF EXISTS ck_orders_status_valid")
        op.create_check_constraint("ck_orders_status_valid", "orders", _ORDER_STATUS_P12_CHECK)
    else:
        with op.batch_alter_table("orders", schema=None) as batch_op:
            if _sqlite_orders_has_check(bind, "ck_orders_status_valid"):
                batch_op.drop_constraint("ck_orders_status_valid", type_="check")
            batch_op.create_check_constraint("ck_orders_status_valid", _ORDER_STATUS_P12_CHECK)
