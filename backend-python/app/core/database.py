from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from pathlib import Path

from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from alembic import command
from app.core.config import BACKEND_ROOT, get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def ensure_sqlite_parent_dir(database_url: str) -> Path | None:
    if database_url.startswith("sqlite+aiosqlite:///"):
        raw_path = database_url.removeprefix("sqlite+aiosqlite:///")
        if raw_path != ":memory:":
            db_path = Path(raw_path).resolve()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            return db_path
    return None


def run_alembic_upgrade(database_url: str | None = None, revision: str = "head") -> None:
    """Run Alembic migrations synchronously against the configured database URL.

    Raises explicitly if the path is invalid/unwritable or migration fails.
    """
    settings = get_settings()
    target_url = database_url or settings.database_url
    ensure_sqlite_parent_dir(target_url)

    alembic_ini = BACKEND_ROOT / "alembic.ini"
    alembic_cfg = Config(str(alembic_ini))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", target_url)
    alembic_cfg.attributes["database_url"] = target_url
    alembic_cfg.attributes["configure_logger"] = False
    command.upgrade(alembic_cfg, revision)


def build_engine(database_url: str | None = None, echo: bool | None = None) -> AsyncEngine:
    settings = get_settings()
    url = database_url or settings.database_url
    sql_echo = settings.db_echo if echo is None else echo
    ensure_sqlite_parent_dir(url)

    kwargs: dict = {"echo": sql_echo, "pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"timeout": 30}
    elif url.startswith("postgresql"):
        kwargs["pool_size"] = settings.db_pool_size
        kwargs["max_overflow"] = settings.db_max_overflow
        kwargs["pool_timeout"] = settings.db_pool_timeout
        kwargs["pool_recycle"] = settings.db_pool_recycle
        kwargs["connect_args"] = {
            "server_settings": {
                "application_name": "pbd-shopping-api",
                "statement_timeout": str(settings.db_statement_timeout_ms),
            }
        }
    else:
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20

    engine = create_async_engine(url, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

    # Note: Do NOT call pgvector.asyncpg.register_vector on SQLAlchemy asyncpg connections.
    # pgvector.sqlalchemy.Vector binds/parses text representations ("[...]") which clash with
    # asyncpg's custom binary codec (which expects raw list/ndarray). Raw asyncpg callers may
    # call register_vector directly on their own connection.

    return engine


def init_db_engine(database_url: str | None = None, echo: bool | None = None) -> AsyncEngine:
    global _engine, _session_factory
    _engine = build_engine(database_url, echo)
    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    return _engine


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        return init_db_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        init_db_engine()
    assert _session_factory is not None
    return _session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    session_factory = get_session_factory()
    async with session_factory() as session:
        yield session


async def create_all_tables() -> None:
    import app.models  # noqa: F401

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def check_db_ready() -> tuple[bool, dict[str, str | int | bool]]:
    """Verify database connectivity, migration table, and dialect-specific requirements."""
    settings = get_settings()
    dialect = settings.db_dialect
    try:
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            version_row = (await conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))).fetchone()
            migration_version = str(version_row[0]) if version_row else "unmigrated"
            info: dict[str, str | int | bool] = {
                "database": "ok",
                "dialect": dialect,
                "migration_version": migration_version,
            }
            if settings.is_sqlite:
                fk_val = (await conn.execute(text("PRAGMA foreign_keys"))).scalar()
                sqlite_ver = (await conn.execute(text("SELECT sqlite_version()"))).scalar()
                info["foreign_keys_enabled"] = bool(fk_val == 1)
                info["sqlite_version"] = str(sqlite_ver)
                if fk_val != 1:
                    return False, info
            elif settings.is_postgres:
                pg_ver = (await conn.execute(text("SELECT version()"))).scalar()
                ext_ver = (
                    await conn.execute(
                        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                    )
                ).scalar()
                info["postgres_version"] = str(pg_ver)
                info["pgvector_enabled"] = ext_ver is not None
                if ext_ver is not None:
                    info["pgvector_version"] = str(ext_ver)
                if ext_ver is None:
                    return False, info
            if not version_row:
                return False, info
            return True, info
    except Exception as exc:
        return False, {"database": "unreachable", "dialect": dialect, "error": type(exc).__name__}


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
