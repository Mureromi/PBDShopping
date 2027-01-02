from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import Product, ProductEmbedding
from app.modules.search.bge_onnx import BgeOnnxEncoder, format_pgvector


def build_product_embedding_text(product: Product) -> str:
    """Build deterministic rich text representation from product SPU, category, specs, and active SKUs."""
    parts: list[str] = []
    name = (product.product_name or "").strip()
    if name:
        parts.append(name)
    cat_name = (product.category.category_name if product.category else "").strip()
    if cat_name:
        parts.append(f"分类：{cat_name}")
    brand = (product.brand or "").strip()
    if brand:
        parts.append(f"品牌：{brand}")
    desc = (product.description or "").strip()
    if desc:
        parts.append(desc)
    specs = sorted(
        (f"{(s.spec_key or '').strip()}:{(s.spec_value or '').strip()}" for s in (product.specs or []) if s.spec_key),
    )
    if specs:
        parts.append("参数：" + "；".join(specs))
    active_skus = [sk for sk in (product.skus or []) if bool(sk.is_active)]
    sku_labels: list[str] = []
    for sk in sorted(active_skus, key=lambda x: int(x.sku_id)):
        comb = sk.spec_combination or {}
        if isinstance(comb, dict) and comb:
            lbl = "/".join(f"{k}:{comb[k]}" for k in sorted(comb.keys()))
            if lbl:
                sku_labels.append(lbl)
        elif sk.sku_name:
            sku_labels.append(sk.sku_name.strip())
    if sku_labels:
        # Cap SKU text to keep passage representation focused on product semantics.
        parts.append("规格：" + "，".join(sku_labels[:8]))
    return "\n".join(parts)


def compute_content_hash(source_text: str) -> str:
    return hashlib.sha256((source_text or "").encode("utf-8")).hexdigest()


_UPSERT_PG_SQL = text(
    """
    INSERT INTO product_embeddings (
        product_id, model_name, embedding_dim, product_version,
        content_hash, source_text, embedding, created_at, updated_at
    )
    VALUES (
        :product_id, :model_name, :embedding_dim, :product_version,
        :content_hash, :source_text, CAST(:embedding AS vector), CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
    )
    ON CONFLICT (product_id) DO UPDATE SET
        model_name = EXCLUDED.model_name,
        embedding_dim = EXCLUDED.embedding_dim,
        product_version = EXCLUDED.product_version,
        content_hash = EXCLUDED.content_hash,
        source_text = EXCLUDED.source_text,
        embedding = EXCLUDED.embedding,
        updated_at = CURRENT_TIMESTAMP
    """
)

_HNSW_SEARCH_SQL = text(
    """
    SELECT sub.product_id, (1.0 - sub.cosine_dist) AS cosine_sim
    FROM (
        SELECT pe.product_id, pe.model_name,
               (pe.embedding <=> CAST(:qvec AS vector(512))) AS cosine_dist
        FROM product_embeddings pe
        ORDER BY pe.embedding <=> CAST(:qvec AS vector(512)) ASC
        LIMIT :top_k
    ) sub
    WHERE sub.model_name = :model_name
    ORDER BY sub.cosine_dist ASC
    """
)


_FILTERED_MODEL_SEARCH_SQL = text(
    """
    SELECT pe.product_id, (1.0 - (pe.embedding <=> CAST(:qvec AS vector(512)))) AS cosine_sim
    FROM product_embeddings pe
    WHERE pe.model_name = :model_name
    ORDER BY pe.embedding <=> CAST(:qvec AS vector(512)) ASC
    LIMIT :top_k
    """
)


class PgVectorProductStore:
    """PostgreSQL 16 + pgvector HNSW product embedding store using text-cast vector binds.

    Never registers pgvector's binary asyncpg codec on SQLAlchemy's engine connections
    (avoids DataError clashes with SQLAlchemy's Vector bind processor).
    """

    async def count_ready(self, db: AsyncSession, model_name: str) -> int:
        cnt = (
            await db.execute(
                select(func.count(ProductEmbedding.product_id)).where(
                    ProductEmbedding.model_name == model_name
                )
            )
        ).scalar_one()
        return int(cnt or 0)

    async def sync_products(
        self,
        db: AsyncSession,
        products: list[Product],
        encoder: BgeOnnxEncoder,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        if db.get_bind().dialect.name != "postgresql":
            raise RuntimeError("PgVectorProductStore requires PostgreSQL")

        model_name = encoder.model_name
        existing_rows = (
            await db.execute(
                select(
                    ProductEmbedding.product_id,
                    ProductEmbedding.model_name,
                    ProductEmbedding.product_version,
                    ProductEmbedding.content_hash,
                )
            )
        ).all()
        existing_map: dict[int, tuple[str, int, str]] = {
            int(r[0]): (str(r[1]), int(r[2]), str(r[3])) for r in existing_rows
        }

        active_ids = {int(p.product_id) for p in products}
        stale_ids = sorted(set(existing_map.keys()) - active_ids)

        to_encode: list[tuple[int, int, str, str]] = []
        skipped = 0
        for p in products:
            pid = int(p.product_id)
            ver = int(p.version)
            src = build_product_embedding_text(p)
            chash = compute_content_hash(src)
            prev = existing_map.get(pid)
            if (
                not force
                and prev is not None
                and prev[0] == model_name
                and prev[1] == ver
                and prev[2] == chash
            ):
                skipped += 1
                continue
            to_encode.append((pid, ver, chash, src))

        encode_ms = 0.0
        upsert_ms = 0.0
        if to_encode:
            t_enc = time.perf_counter()
            matrix = await asyncio.to_thread(
                encoder.encode_passages, [item[3] for item in to_encode]
            )
            encode_ms = (time.perf_counter() - t_enc) * 1000.0

            t_up = time.perf_counter()
            params = [
                {
                    "product_id": pid,
                    "model_name": model_name,
                    "embedding_dim": int(encoder.dim),
                    "product_version": ver,
                    "content_hash": chash,
                    "source_text": src,
                    "embedding": format_pgvector(matrix[idx]),
                }
                for idx, (pid, ver, chash, src) in enumerate(to_encode)
            ]
            await db.execute(_UPSERT_PG_SQL, params)
            upsert_ms = (time.perf_counter() - t_up) * 1000.0

        if stale_ids:
            await db.execute(
                delete(ProductEmbedding).where(ProductEmbedding.product_id.in_(stale_ids))
            )

        if to_encode or stale_ids:
            await db.commit()

        return {
            "total_active": len(products),
            "encoded": len(to_encode),
            "skipped_unchanged": skipped,
            "deleted_stale": len(stale_ids),
            "encode_ms": round(encode_ms, 2),
            "upsert_ms": round(upsert_ms, 2),
            "model_name": model_name,
            "dim": int(encoder.dim),
        }

    async def search(
        self,
        db: AsyncSession,
        query: str,
        encoder: BgeOnnxEncoder,
        *,
        top_k: int = 60,
        ef_search: int | None = None,
        min_cosine_sim: float | None = None,
    ) -> list[tuple[int, float]]:
        if db.get_bind().dialect.name != "postgresql":
            raise RuntimeError("PgVectorProductStore requires PostgreSQL")

        if not str(query or "").strip():
            return []

        settings = get_settings()
        eff_ef = max(1, min(1000, int(ef_search if ef_search is not None else settings.pgvector_hnsw_ef_search)))
        eff_min_sim = float(
            min_cosine_sim if min_cosine_sim is not None else settings.pgvector_min_cosine_sim
        )
        eff_top_k = max(1, min(500, int(top_k)))

        q_vec = await asyncio.to_thread(encoder.encode_query, query)
        q_lit = format_pgvector(q_vec)

        # SET LOCAL requires an active transaction; f-string strictly formats a validated int.
        await db.execute(text(f"SET LOCAL hnsw.ef_search = {eff_ef:d}"))
        params = {
            "qvec": q_lit,
            "model_name": encoder.model_name,
            "top_k": eff_top_k,
        }
        rows = (await db.execute(_HNSW_SEARCH_SQL, params)).all()

        # Prevent mixed-model starvation during rolling model migrations: only pay for
        # a filtered re-query when the HNSW subquery came back short AND other models exist.
        if len(rows) < eff_top_k:
            has_other_model = (
                await db.execute(
                    select(ProductEmbedding.product_id)
                    .where(ProductEmbedding.model_name != encoder.model_name)
                    .limit(1)
                )
            ).scalar_one_or_none() is not None
            if has_other_model:
                rows = (await db.execute(_FILTERED_MODEL_SEARCH_SQL, params)).all()

        results: list[tuple[int, float]] = [
            (int(pid), float(sim))
            for pid, sim in rows
            if sim is not None and float(sim) >= eff_min_sim
        ]
        results.sort(key=lambda pair: (-pair[1], pair[0]))
        return results
