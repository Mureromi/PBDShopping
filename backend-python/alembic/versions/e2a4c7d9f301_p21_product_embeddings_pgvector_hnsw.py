"""p21_product_embeddings_pgvector_hnsw

Revision ID: e2a4c7d9f301
Revises: d8f1b3c5e219
Create Date: 2027-01-02 10:20:00.000000

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2a4c7d9f301"
down_revision: str | None = "d8f1b3c5e219"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    emb_type = Vector(512) if is_pg else sa.Text()
    now_default = sa.text("CURRENT_TIMESTAMP")

    op.create_table(
        "product_embeddings",
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), nullable=False, server_default="512"),
        sa.Column("product_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("embedding", emb_type, nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("embedding_dim > 0", name="ck_product_embeddings_dim_pos"),
        sa.CheckConstraint("product_version >= 1", name="ck_product_embeddings_version_pos"),
        sa.ForeignKeyConstraint(["product_id"], ["product.ProductID"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("product_id"),
    )
    op.create_index(
        "idx_product_embeddings_model_ver",
        "product_embeddings",
        ["model_name", "product_version"],
        unique=False,
    )
    if is_pg:
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_product_embeddings_hnsw_cosine "
            "ON product_embeddings USING hnsw (embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    if is_pg:
        op.execute("DROP INDEX IF EXISTS idx_product_embeddings_hnsw_cosine")
    op.drop_index("idx_product_embeddings_model_ver", table_name="product_embeddings")
    op.drop_table("product_embeddings")
