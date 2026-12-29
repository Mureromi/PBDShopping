"""m3_cart_confirm_fields

Revision ID: c81a9f2d4e11
Revises: b638d11520a6
Create Date: 2026-12-23 11:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c81a9f2d4e11"
down_revision: str | None = "b638d11520a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.add_column(sa.Column("session_id", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("product_name_snapshot", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("selected_options", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("request_fingerprint", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("reason_code", sa.String(length=64), nullable=True))
        batch_op.create_index("ix_cart_confirmation_session_id", ["session_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.drop_index("ix_cart_confirmation_session_id")
        batch_op.drop_column("reason_code")
        batch_op.drop_column("request_fingerprint")
        batch_op.drop_column("selected_options")
        batch_op.drop_column("product_name_snapshot")
        batch_op.drop_column("session_id")
