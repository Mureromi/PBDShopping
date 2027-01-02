from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.ratelimit import rate_limit_dep
from app.core.security import AuthenticatedUser, require_admin
from app.modules.search.schemas import SearchRequest, SearchResponse
from app.modules.search.service import execute_search, search_engine

router = APIRouter(prefix="/api/v1", tags=["search-v1"])


@router.post(
    "/search",
    response_model=SearchResponse,
    dependencies=[Depends(rate_limit_dep("search", "rate_limit_search"))],
)
async def v1_search_products(
    req: SearchRequest,
    db: AsyncSession = Depends(get_db),
) -> SearchResponse:
    return await execute_search(db, req)


@router.get("/search/status", tags=["search-v1"])
async def v1_search_status(
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    dialect = db.get_bind().dialect.name
    active_backend = search_engine.resolve_vector_backend(dialect)
    pgv_info: dict[str, Any] | None = None
    if dialect == "postgresql":
        try:
            cnt = await search_engine.pgvector_store.count_ready(
                db, search_engine.bge_encoder.model_name
            )
            search_engine._pgvector_doc_count = cnt
            search_engine._pgvector_ready = cnt > 0 and search_engine.bge_encoder.is_model_present()
        except Exception:
            if db.in_transaction():
                await db.rollback()
            search_engine._pgvector_doc_count = 0
            search_engine._pgvector_ready = False
        pgv_info = search_engine.active_vector_info(dialect) if active_backend == "pgvector_bge" else {
            **search_engine.bge_encoder.info(),
            "doc_count": search_engine._pgvector_doc_count,
            "ready": search_engine._pgvector_ready,
        }
    return {
        "bm25_ready": search_engine.bm25.ready,
        "bm25_doc_count": search_engine.bm25.doc_count,
        "bm25_version": search_engine.bm25.INDEX_VERSION,
        "active_vector_backend": active_backend,
        "vector_info": search_engine.active_vector_info(dialect),
        "local_vector_info": search_engine.vector.info(),
        "pgvector_info": pgv_info,
        "force_bm25_unavailable": search_engine.force_bm25_unavailable,
        "force_vector_unavailable": search_engine.force_vector_unavailable,
    }


@router.post("/search/index/rebuild", tags=["search-v1"])
async def v1_rebuild_search_index(
    force_embeddings: bool = Query(default=False),
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await search_engine.build_from_db(db, force_embeddings=force_embeddings)
