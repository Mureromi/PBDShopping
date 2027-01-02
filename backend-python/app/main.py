from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import get_settings
from app.core.database import (
    check_db_ready,
    dispose_engine,
    init_db_engine,
    run_alembic_upgrade,
)
from app.core.exceptions import error_payload, register_exception_handlers
from app.core.logging import get_logger, setup_logging, trace_id_var
from app.modules.assistant.router import router as assistant_v1_router
from app.modules.auth.router import router as auth_v1_router
from app.modules.cart.router import router as cart_v1_router
from app.modules.catalog.router import compat_router as catalog_compat_router
from app.modules.catalog.router import merchant_catalog_router
from app.modules.catalog.router import v1_router as catalog_v1_router
from app.modules.search.bm25_index import warmup_tokenizer
from app.modules.search.router import router as search_v1_router
from app.modules.search.service import search_engine
from app.modules.trade.router import router as trade_v1_router
from app.modules.trade.service import close_expired_orders
from app.modules.users.router import router as users_v1_router
from scripts.seed_data import seed_if_empty, seed_policies_if_empty, sync_p12_v2_data_if_needed

logger = get_logger(__name__)


async def _timeout_sweep_loop(interval_seconds: float) -> None:
    """Continuously close expired PENDING orders while the server process runs."""
    from app.core.database import get_session_factory

    safe_interval = max(0.05, float(interval_seconds))
    while True:
        await asyncio.sleep(safe_interval)
        try:
            async with get_session_factory()() as db:
                sweep = await close_expired_orders(db)
            if sweep.closed_count > 0:
                logger.info(
                    "auto_timeout_sweep_done",
                    closed_count=sweep.closed_count,
                    order_ids=sweep.closed_order_ids,
                    interval_seconds=safe_interval,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("auto_timeout_sweep_failed", error=str(exc))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    dialect = settings.db_dialect

    # Fail loudly if DB path is invalid/unwritable or Alembic migration fails.
    # Never silently switch to another database.
    if settings.auto_migrate:
        logger.info(
            "auto_migrate_start",
            dialect=dialect,
            db_path=str(settings.sqlite_path) if settings.sqlite_path else None,
        )
        await asyncio.to_thread(run_alembic_upgrade, settings.database_url, "head")
        logger.info("auto_migrate_done", dialect=dialect)

    init_db_engine(settings.database_url, settings.db_echo)

    if settings.auto_seed_demo:
        seeded = await seed_if_empty()
        if seeded is not None:
            logger.info("auto_seed_demo_done", counts=seeded)
        else:
            logger.info("auto_seed_demo_skipped_existing_data")
        pol_inserted = await seed_policies_if_empty()
        if pol_inserted:
            logger.info("auto_seed_policies_done", count=pol_inserted)
        p12_stats = await sync_p12_v2_data_if_needed()
        if any(v > 0 for v in p12_stats.values()):
            logger.info("auto_sync_p12_done", stats=p12_stats)

    # Close any orders left PENDING past their persisted expires_at while service was down.
    try:
        from app.core.database import get_session_factory

        async with get_session_factory()() as db:
            sweep = await close_expired_orders(db)
        if sweep.closed_count > 0:
            logger.info("startup_timeout_sweep_done", closed_count=sweep.closed_count, order_ids=sweep.closed_order_ids)
    except Exception as exc:
        logger.warning("startup_timeout_sweep_failed", error=str(exc))

    # Warm up Chinese tokenizer once at startup to eliminate cold first-query latency spike.
    try:
        await asyncio.to_thread(warmup_tokenizer)
    except Exception as exc:
        logger.warning("tokenizer_warmup_failed", error=str(exc))

    # Build/load local BM25 + dense vector search indexes on startup.
    try:
        from app.core.database import get_session_factory

        search_engine.load_or_check()
        if not search_engine.bm25.ready or not search_engine.vector.ready:
            async with get_session_factory()() as db:
                idx_info = await search_engine.build_from_db(db)
            logger.info("search_index_built", **idx_info)
        else:
            logger.info(
                "search_index_loaded",
                bm25_docs=search_engine.bm25.doc_count,
                vector_info=search_engine.vector.info(),
            )
            if dialect == "postgresql" and search_engine.resolve_vector_backend("postgresql") == "pgvector_bge":
                async with get_session_factory()() as db:
                    pgv_info = await search_engine.ensure_pgvector_synced(db)
                logger.info("pgvector_embeddings_checked", **pgv_info)
    except Exception as exc:
        # Index build issues degrade search truthfully; DB readiness remains separate.
        logger.warning("search_index_init_failed", error=str(exc))

    sweep_task: asyncio.Task[None] | None = None
    if settings.order_timeout_sweep_enabled:
        sweep_task = asyncio.create_task(_timeout_sweep_loop(settings.order_timeout_sweep_seconds))
        logger.info("auto_timeout_sweep_started", interval_seconds=settings.order_timeout_sweep_seconds)

    logger.info(
        "app_startup",
        env=settings.app_env,
        dialect=dialect,
        db_path=str(settings.sqlite_path) if settings.sqlite_path else None,
    )
    try:
        yield
    finally:
        if sweep_task is not None:
            sweep_task.cancel()
            with suppress(asyncio.CancelledError):
                await sweep_task
        await dispose_engine()
        logger.info("app_shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="2.0.0-p2.1",
        description="拼宝东智能商城 FastAPI 后端 v2（P2.1：pgvector HNSW + BGE-small-zh ONNX + BM25 RRF 混合检索）",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Trace-Id"],
    )

    @app.middleware("http")
    async def trace_and_log_middleware(request: Request, call_next):
        trace_id = request.headers.get("x-trace-id") or uuid.uuid4().hex
        token = trace_id_var.set(trace_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            response.headers["X-Trace-Id"] = trace_id
            logger.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
            return response
        finally:
            trace_id_var.reset(token)

    register_exception_handlers(app)

    static_dir = Path(settings.static_dir)
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": settings.app_name,
            "version": f"2.0.0-p2.1-{settings.db_dialect}",
            "trace_id": trace_id_var.get(),
        }

    @app.get("/ready", tags=["system"])
    async def ready():
        db_ok, db_info = await check_db_ready()
        if not db_ok:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=error_payload(
                    "DATABASE_UNAVAILABLE",
                    "数据库不可用、未完成迁移或必要扩展/外键未就绪",
                    db_info,
                ),
            )
        return {
            "status": "ready",
            **db_info,
            "trace_id": trace_id_var.get(),
        }

    app.include_router(catalog_compat_router)
    app.include_router(catalog_v1_router)
    app.include_router(merchant_catalog_router)
    app.include_router(search_v1_router)
    app.include_router(auth_v1_router)
    app.include_router(users_v1_router)
    app.include_router(cart_v1_router)
    app.include_router(assistant_v1_router)
    app.include_router(trade_v1_router)

    return app


app = create_app()
