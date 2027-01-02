from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Stable backend-python root, independent of process current working directory.
BACKEND_ROOT: Path = Path(__file__).resolve().parent.parent.parent
DEFAULT_SQLITE_PATH: Path = BACKEND_ROOT / "data" / "pbd_shopping.db"
DEFAULT_DATABASE_URL: str = f"sqlite+aiosqlite:///{DEFAULT_SQLITE_PATH}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "PinBaoDong Smart Mall API"
    app_env: str = "dev"
    debug: bool = False
    log_level: str = "INFO"
    cors_origins: list[str] = [
        "http://localhost:8080",
        "http://localhost:8081",
        "http://localhost:8082",
        "http://localhost:3000",
        "http://127.0.0.1:8080",
        "http://127.0.0.1:8081",
        "http://127.0.0.1:8082",
    ]

    # Default: file-based SQLite at a stable path under backend-python/data/pbd_shopping.db.
    # For v2 PostgreSQL 16 + pgvector, set DATABASE_URL=postgresql+asyncpg://...
    database_url: str = DEFAULT_DATABASE_URL
    db_echo: bool = False
    db_pool_size: int = 20
    db_max_overflow: int = 30
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800
    db_statement_timeout_ms: int = 15000
    auto_migrate: bool = True
    auto_seed_demo: bool = True

    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "pbd-shopping-api"
    jwt_audience: str = "pbd-shopping-client"
    jwt_expire_minutes: int = 120

    search_index_dir: str = str(BACKEND_ROOT / "data" / "search_index")
    static_dir: str = str(BACKEND_ROOT / "static")

    # P2.1 BGE-small-zh-v1.5 (ONNX Runtime) + pgvector HNSW retrieval settings
    search_embedding_backend: str = "auto"  # auto | bge_onnx | local_tfidf
    embedding_model_name: str = "BAAI/bge-small-zh-v1.5"
    embedding_hf_repo: str = "Xenova/bge-small-zh-v1.5"
    embedding_hf_endpoint: str = "https://huggingface.co"
    embedding_onnx_file: str = "onnx/model.onnx"
    embedding_model_dir: str = str(BACKEND_ROOT / "data" / "models" / "bge-small-zh-v1.5")
    embedding_dim: int = 512
    embedding_max_length: int = 256
    embedding_batch_size: int = 32
    embedding_intra_op_threads: int = 2
    embedding_query_instruction: str = "为这个句子生成表示以用于检索相关文章："
    embedding_auto_download: bool = False
    pgvector_hnsw_m: int = 16
    pgvector_hnsw_ef_construction: int = 64
    pgvector_hnsw_ef_search: int = 64
    pgvector_min_cosine_sim: float = 0.35
    search_rrf_k: int = 60

    # Rate limit settings (requests per window seconds)
    rate_limit_login: int = 20
    rate_limit_search: int = 120
    rate_limit_assistant: int = 30
    rate_limit_order: int = 60
    rate_limit_window_seconds: int = 60

    # Continuous-runtime automatic expired-order closing interval (seconds) & server-managed TTL
    order_ttl_seconds: int = 900
    order_timeout_sweep_enabled: bool = True
    order_timeout_sweep_seconds: float = 10.0
    order_timeout_sweep_batch_size: int = 100

    @field_validator("search_embedding_backend")
    @classmethod
    def validate_embedding_backend(cls, v: str) -> str:
        norm = str(v or "auto").strip().lower()
        if norm not in ("auto", "bge_onnx", "local_tfidf"):
            raise ValueError("search_embedding_backend must be one of: auto, bge_onnx, local_tfidf")
        return norm

    @field_validator("embedding_max_length")
    @classmethod
    def validate_embedding_max_length(cls, v: int) -> int:
        if v < 16 or v > 512:
            raise ValueError("embedding_max_length must be between 16 and 512")
        return v

    @field_validator("embedding_batch_size")
    @classmethod
    def validate_embedding_batch_size(cls, v: int) -> int:
        if v < 1 or v > 256:
            raise ValueError("embedding_batch_size must be between 1 and 256")
        return v

    @field_validator("embedding_intra_op_threads")
    @classmethod
    def validate_embedding_intra_op_threads(cls, v: int) -> int:
        if v < 1 or v > 32:
            raise ValueError("embedding_intra_op_threads must be between 1 and 32")
        return v

    @field_validator("pgvector_hnsw_ef_search")
    @classmethod
    def validate_hnsw_ef_search(cls, v: int) -> int:
        if v < 1 or v > 1000:
            raise ValueError("pgvector_hnsw_ef_search must be between 1 and 1000")
        return v

    @field_validator("pgvector_min_cosine_sim")
    @classmethod
    def validate_min_cosine_sim(cls, v: float) -> float:
        if v < -1.0 or v > 1.0:
            raise ValueError("pgvector_min_cosine_sim must be between -1.0 and 1.0")
        return float(v)

    @field_validator("search_rrf_k")
    @classmethod
    def validate_search_rrf_k(cls, v: int) -> int:
        if v < 1 or v > 1000:
            raise ValueError("search_rrf_k must be between 1 and 1000")
        return v

    @field_validator("order_ttl_seconds")
    @classmethod
    def validate_order_ttl(cls, v: int) -> int:
        if v < 1 or v > 86400:
            raise ValueError("order_ttl_seconds must be between 1 and 86400")
        return v

    @field_validator("order_timeout_sweep_batch_size")
    @classmethod
    def validate_sweep_batch_size(cls, v: int) -> int:
        if v < 1 or v > 1000:
            raise ValueError("order_timeout_sweep_batch_size must be between 1 and 1000")
        return v

    @field_validator("database_url", mode="before")
    @classmethod
    def resolve_relative_sqlite_url(cls, v: str | None) -> str:
        if not v or not str(v).strip():
            return DEFAULT_DATABASE_URL
        raw = str(v).strip()
        if raw.startswith("sqlite+aiosqlite:///") and raw != "sqlite+aiosqlite:///:memory:":
            path_part = raw.removeprefix("sqlite+aiosqlite:///")
            p = Path(path_part)
            if not p.is_absolute():
                p = (BACKEND_ROOT / p).resolve()
            return f"sqlite+aiosqlite:///{p}"
        return raw

    @field_validator("jwt_secret", mode="before")
    @classmethod
    def ensure_jwt_secret(cls, v: str | None, info) -> str:
        if v and len(str(v).strip()) >= 16:
            return str(v).strip()
        app_env = str((info.data or {}).get("app_env", "dev")).lower()
        if app_env != "dev":
            raise ValueError("JWT_SECRET (>=16 chars) must be explicitly configured outside dev")
        # Ephemeral dev secret if not provided; production should always inject JWT_SECRET.
        return secrets.token_urlsafe(48)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def db_dialect(self) -> str:
        if self.is_sqlite:
            return "sqlite"
        if self.is_postgres:
            return "postgresql"
        return "mysql"

    @property
    def sqlite_path(self) -> Path | None:
        if not self.database_url.startswith("sqlite+aiosqlite:///"):
            return None
        raw = self.database_url.removeprefix("sqlite+aiosqlite:///")
        if raw == ":memory:":
            return None
        return Path(raw).resolve()

    @property
    def sync_database_url(self) -> str:
        if self.database_url.startswith("sqlite+aiosqlite://"):
            return self.database_url.replace("sqlite+aiosqlite://", "sqlite://", 1)
        if self.database_url.startswith("postgresql+asyncpg://"):
            return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        if self.database_url.startswith("mysql+asyncmy://"):
            return self.database_url.replace("mysql+asyncmy://", "mysql+pymysql://", 1)
        return self.database_url

    @property
    def search_index_path(self) -> Path:
        return Path(self.search_index_dir)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
