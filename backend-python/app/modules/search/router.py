from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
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
async def v1_search_status() -> dict[str, Any]:
    return {
        "bm25_ready": search_engine.bm25.ready,
        "bm25_doc_count": search_engine.bm25.doc_count,
        "bm25_version": search_engine.bm25.INDEX_VERSION,
        "vector_info": search_engine.vector.info(),
        "force_bm25_unavailable": search_engine.force_bm25_unavailable,
        "force_vector_unavailable": search_engine.force_vector_unavailable,
    }


@router.post("/search/index/rebuild", tags=["search-v1"])
async def v1_rebuild_search_index(
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await search_engine.build_from_db(db)
