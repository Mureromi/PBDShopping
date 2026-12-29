"""m4_inventory_sold_and_order_no

Revision ID: d92b4c7f1a03
Revises: c81a9f2d4e11
Create Date: 2026-12-23 12:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d92b4c7f1a03"
down_revision: str | None = "c81a9f2d4e11"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("inventory", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("sold", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.create_check_constraint("ck_inventory_sold_non_neg", "sold >= 0")

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(sa.Column("OrderNo", sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint("uq_orders_order_no", ["OrderNo"])
        batch_op.create_index("ix_orders_OrderNo", ["OrderNo"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_index("ix_orders_OrderNo")
        batch_op.drop_constraint("uq_orders_order_no", type_="unique")
        batch_op.drop_column("OrderNo")

    with op.batch_alter_table("inventory", schema=None) as batch_op:
        batch_op.drop_constraint("ck_inventory_sold_non_neg", type_="check")
        batch_op.drop_column("sold")
