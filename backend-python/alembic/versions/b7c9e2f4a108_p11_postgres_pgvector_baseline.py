"""p11_postgres_pgvector_baseline

Revision ID: b7c9e2f4a108
Revises: a25e7f1c4d36
Create Date: 2026-12-30 09:00:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c9e2f4a108"
down_revision: str | None = "a25e7f1c4d36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
        op.execute(
            'CREATE INDEX IF NOT EXISTS idx_orders_pending_expires_pg '
            'ON orders ("ExpiresAt", "OrderID") WHERE "Status" = \'PENDING\''
        )

    product_indexes = {idx["name"] for idx in inspector.get_indexes("product")}
    if "idx_product_active_cat_price" not in product_indexes:
        op.create_index(
            "idx_product_active_cat_price",
            "product",
            ["IsActive", "CategoryID", "Price"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    product_indexes = {idx["name"] for idx in inspector.get_indexes("product")}
    if "idx_product_active_cat_price" in product_indexes:
        op.drop_index("idx_product_active_cat_price", table_name="product")

    if bind.dialect.name == "postgresql":
        # Preserve vector/pgcrypto extensions on downgrade so other schemas/objects are unaffected.
        op.execute("DROP INDEX IF EXISTS idx_orders_pending_expires_pg")
