"""m51_idempotency_payload

Revision ID: e03c5d8a2b14
Revises: d92b4c7f1a03
Create Date: 2026-12-23 13:35:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e03c5d8a2b14"
down_revision: str | None = "d92b4c7f1a03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("idempotency_key", schema=None) as batch_op:
        batch_op.add_column(sa.Column("request_payload_json", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("idempotency_key", schema=None) as batch_op:
        batch_op.drop_column("request_payload_json")
