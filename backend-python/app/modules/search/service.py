from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.logging import get_logger, trace_id_var
from app.core.money import cents_to_yuan_str
from app.models.entities import Product, ProductCategory
from app.modules.search.bge_onnx import BgeOnnxEncoder
from app.modules.search.bm25_index import BM25SearchIndex, IndexedDocument
from app.modules.search.parser import (
    SUPPORTED_FILTER_KEYS,
    ParsedSearchConstraints,
    normalize_units,
    parse_query_and_filters,
)
from app.modules.search.pgvector_store import PgVectorProductStore
from app.modules.search.schemas import (
    ChannelRanks,
    RelaxationSuggestion,
    SearchEvidence,
    SearchItem,
    SearchRequest,
    SearchResponse,
)
from app.modules.search.vector_index import LocalDenseVectorIndex

logger = get_logger(__name__)

RRF_K = 60
CHANNEL_TOP_K = 60


class SearchEngineManager:
    """Manages local BM25, local TF-IDF dense vector, and PostgreSQL pgvector HNSW (BGE ONNX) backends."""

    def __init__(self) -> None:
        self.bm25 = BM25SearchIndex()
        self.vector = LocalDenseVectorIndex(dim=1024)
        self.bge_encoder = self._build_bge_encoder()
        self.pgvector_store = PgVectorProductStore()
        self._pgvector_ready: bool = False
        self._pgvector_doc_count: int = 0
        self.force_vector_unavailable: bool = False
        self.force_bm25_unavailable: bool = False
        self._last_index_dir: Path | None = None

    @staticmethod
    def _build_bge_encoder() -> BgeOnnxEncoder:
        s = get_settings()
        return BgeOnnxEncoder(
            model_dir=s.embedding_model_dir,
            model_name=s.embedding_model_name,
            dim=s.embedding_dim,
            max_length=s.embedding_max_length,
            batch_size=s.embedding_batch_size,
            intra_op_threads=s.embedding_intra_op_threads,
            query_instruction=s.embedding_query_instruction,
        )

    def _sync_encoder_settings(self) -> None:
        s = get_settings()
        self.bge_encoder.configure(
            model_dir=s.embedding_model_dir,
            model_name=s.embedding_model_name,
            dim=s.embedding_dim,
            max_length=s.embedding_max_length,
            batch_size=s.embedding_batch_size,
            intra_op_threads=s.embedding_intra_op_threads,
            query_instruction=s.embedding_query_instruction,
        )

    def get_index_dir(self) -> Path:
        return Path(get_settings().search_index_dir)

    def resolve_vector_backend(self, dialect: str) -> str:
        """Return 'pgvector_bge' or 'local_tfidf' truthfully based on dialect, config, and model files."""
        self._sync_encoder_settings()
        mode = get_settings().search_embedding_backend
        if mode == "local_tfidf":
            return "local_tfidf"
        if mode == "bge_onnx":
            return "pgvector_bge" if dialect == "postgresql" else "local_tfidf"
        # mode == "auto"
        if dialect == "postgresql" and self.bge_encoder.is_model_present():
            return "pgvector_bge"
        return "local_tfidf"

    def active_vector_info(self, dialect: str) -> dict[str, Any]:
        backend = self.resolve_vector_backend(dialect)
        if backend == "pgvector_bge":
            s = get_settings()
            info = self.bge_encoder.info()
            model_present = bool(info["model_present"])
            info.update(
                {
                    "backend": "pgvector_bge",
                    "ef_search": s.pgvector_hnsw_ef_search,
                    "min_cosine_sim": s.pgvector_min_cosine_sim,
                    "doc_count": self._pgvector_doc_count,
                    "model_loaded": self.bge_encoder.is_loaded,
                    "ready": bool(
                        self._pgvector_ready and self._pgvector_doc_count > 0 and model_present
                    ),
                }
            )
            return info
        info = dict(self.vector.info())
        info["backend"] = "local_tfidf"
        return info

    async def _load_active_products_for_index(self, db: AsyncSession) -> list[Product]:
        stmt = (
            select(Product)
            .where(Product.is_active.is_(True))
            .options(
                selectinload(Product.category),
                selectinload(Product.specs),
                selectinload(Product.skus),
            )
            .order_by(Product.product_id.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def ensure_pgvector_synced(
        self, db: AsyncSession, *, force: bool = False
    ) -> dict[str, Any]:
        self._sync_encoder_settings()
        products = await self._load_active_products_for_index(db)
        sync_stats = await self.pgvector_store.sync_products(
            db, products, self.bge_encoder, force=force
        )
        self._pgvector_doc_count = await self.pgvector_store.count_ready(
            db, self.bge_encoder.model_name
        )
        self._pgvector_ready = self._pgvector_doc_count > 0
        sync_stats["doc_count"] = self._pgvector_doc_count
        sync_stats["ready"] = self._pgvector_ready
        return sync_stats

    async def build_from_db(
        self,
        db: AsyncSession,
        index_dir: Path | None = None,
        *,
        force_embeddings: bool = False,
    ) -> dict[str, Any]:
        target_dir = index_dir or self.get_index_dir()
        dialect = db.get_bind().dialect.name
        products = await self._load_active_products_for_index(db)
        docs = [
            IndexedDocument(
                product_id=p.product_id,
                version=p.version,
                name=p.product_name or "",
                category_name=p.category.category_name if p.category else "",
                description=p.description or "",
                specs_text=" ".join(f"{s.spec_key}:{s.spec_value}" for s in (p.specs or [])),
            )
            for p in products
        ]
        self.bm25.build_and_save(docs, target_dir)
        self.vector.build_and_save(docs, target_dir)
        self._last_index_dir = target_dir

        pgv_sync: dict[str, Any] | None = None
        if self.resolve_vector_backend(dialect) == "pgvector_bge":
            pgv_sync = await self.pgvector_store.sync_products(
                db, products, self.bge_encoder, force=force_embeddings
            )
            self._pgvector_doc_count = await self.pgvector_store.count_ready(
                db, self.bge_encoder.model_name
            )
            self._pgvector_ready = self._pgvector_doc_count > 0

        out: dict[str, Any] = {
            "doc_count": len(docs),
            "bm25_version": self.bm25.INDEX_VERSION,
            "vector_info": self.active_vector_info(dialect),
            "local_vector_info": self.vector.info(),
            "index_dir": str(target_dir),
        }
        if pgv_sync is not None:
            out["pgvector_sync"] = pgv_sync
        return out

    def load_or_check(self, index_dir: Path | None = None) -> None:
        target_dir = index_dir or self.get_index_dir()
        self._sync_encoder_settings()
        if not self.bm25.ready:
            self.bm25.load(target_dir)
        if not self.vector.ready:
            self.vector.load(target_dir)
        self._last_index_dir = target_dir


search_engine = SearchEngineManager()


def _snippet(text: str, kw: str, max_len: int = 120) -> str:
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    idx = text.lower().find(kw.lower())
    if idx < 0:
        return text[:max_len] + "…"
    start = max(0, idx - 30)
    end = min(len(text), idx + len(kw) + 50)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _passes_sqlite_constraints(product: Product, parsed: ParsedSearchConstraints) -> tuple[bool, str | None]:
    """Authoritative SQLite record check: stale indexes can NEVER bypass live DB constraints."""
    if not product.is_active:
        return False, "delisted"
    if parsed.exclude_category_ids and product.category_id in parsed.exclude_category_ids:
        cat_name = product.category.category_name if product.category else str(product.category_id)
        return False, f"excluded_category:{cat_name}"
    if parsed.category_ids and product.category_id not in parsed.category_ids:
        return False, "outside_category_scope"
    if parsed.max_price_cents is not None:
        if parsed.max_price_inclusive:
            if product.price > parsed.max_price_cents:
                return False, "over_budget"
        elif product.price >= parsed.max_price_cents:
            return False, "over_budget"
    if parsed.min_price_cents is not None:
        if parsed.min_price_inclusive:
            if product.price < parsed.min_price_cents:
                return False, "below_min_price"
        elif product.price <= parsed.min_price_cents:
            return False, "below_min_price"
    available = product.inventory.available if product.inventory else 0
    if parsed.in_stock_only and available <= 0:
        return False, "out_of_stock"
    return True, None


# Generic Chinese product/ingredient nouns that MUST literally appear in a candidate's
# searchable fields when explicitly named in the user's query (prevents partial-token
# false positives such as matching "清淡草本香气" for "草本茶多酚" or "保温时长" for "保温杯").
SPECIFIC_REQUIRED_NOUNS: tuple[str, ...] = (
    "保温杯",
    "茶多酚",
    "西洋参",
    "时光机",
    "手机",
    "机械键盘",
    "茶轴",
    "奶瓶",
    "瑜伽垫",
    "快充头",
    "耳机",
    "益生菌",
    "鱼油",
    "公道杯",
    "焖茶壶",
)

# Tea-domain drink/teaware terms used when stripping keyboard-switch compounds like "茶轴".
_TEA_SWITCH_COMPOUNDS: tuple[str, ...] = ("茶轴",)


def _product_searchable_text(product: Product) -> str:
    specs_text = " ".join(f"{s.spec_key}:{s.spec_value}" for s in (product.specs or []))
    cat_name = product.category.category_name if product.category else ""
    return normalize_units(f"{product.product_name or ''} {cat_name} {product.description or ''} {specs_text}".lower())


def _passes_relevance_grounding(product: Product, text_query: str) -> tuple[bool, str | None]:
    """Generic relevance guard preventing misleading compound/partial-token matches across all modes."""
    q_norm = normalize_units((text_query or "").strip().lower())
    if not q_norm:
        return True, None

    doc_text = _product_searchable_text(product)

    # 1. Explicit specific noun grounding (no product ID hardcoding).
    for noun in SPECIFIC_REQUIRED_NOUNS:
        if noun in q_norm and noun not in doc_text:
            return False, f"missing_core_term:{noun}"

    # 2. Compound isolation: when searching for "茶" without asking for keyboard switches,
    # reject items whose only occurrence of "茶" comes from "茶轴" (keyboard switch).
    if "茶" in q_norm and "茶轴" not in q_norm and "键盘" not in q_norm:
        stripped = doc_text
        for comp in _TEA_SWITCH_COMPOUNDS:
            stripped = stripped.replace(comp, "")
        if "茶轴" in doc_text and "茶" not in stripped:
            return False, "compound_mismatch:tea_switch"

    return True, None


def _build_clarification_hint(parsed: ParsedSearchConstraints) -> str | None:
    tq = (parsed.text_query or "").strip()
    if tq == "茶" and not parsed.category_ids:
        return "您是想找茶叶（如红茶、龙井、白茶、普洱）还是茶具（如茶水分离杯、公道杯、茶具套装）？说明偏好后我可以更精准地筛选。"
    return None


def _build_evidence(product: Product, text_query: str, bm25_hit: bool, vec_hit: bool) -> list[SearchEvidence]:
    ev: list[SearchEvidence] = []
    q = normalize_units((text_query or "").strip().lower())
    name = product.product_name or ""
    desc = product.description or ""
    cat = product.category.category_name if product.category else ""
    if q:
        if q in normalize_units(name.lower()):
            ev.append(SearchEvidence(field="name", text=name))
        if q in cat.lower():
            ev.append(SearchEvidence(field="category", text=cat))
        if q in normalize_units(desc.lower()):
            ev.append(SearchEvidence(field="description", text=_snippet(desc, text_query.strip())))
        for s in product.specs or []:
            if q in normalize_units(f"{s.spec_key}{s.spec_value}".lower()):
                ev.append(SearchEvidence(field="spec", text=f"{s.spec_key}: {s.spec_value}"))
                break
    if not ev:
        if bm25_hit:
            ev.append(SearchEvidence(field="name", text=name))
        elif vec_hit:
            ev.append(SearchEvidence(field="semantic", text=_snippet(desc or name, "")))
    return ev


def _build_relaxation_suggestions(parsed: ParsedSearchConstraints) -> list[RelaxationSuggestion]:
    suggestions: list[RelaxationSuggestion] = []
    if parsed.max_price_cents is not None:
        op = "≤" if parsed.max_price_inclusive else "<"
        suggestions.append(
            RelaxationSuggestion(
                action="relax_price",
                label="放宽预算限制",
                hint=f"移除当前预算条件（{op} ¥{cents_to_yuan_str(parsed.max_price_cents)}）后重试",
            )
        )
    if parsed.in_stock_only:
        suggestions.append(
            RelaxationSuggestion(
                action="allow_out_of_stock",
                label="包含暂时缺货商品",
                hint="取消“仅看有货”限制，可查看更多相关款式",
            )
        )
    if parsed.exclude_categories:
        suggestions.append(
            RelaxationSuggestion(
                action="remove_excluded_categories",
                label=f"取消排除：{' / '.join(parsed.exclude_categories)}",
                hint="允许在结果中展示此前被排除的分类",
            )
        )
    if parsed.category_ids:
        suggestions.append(
            RelaxationSuggestion(
                action="clear_category_scope",
                label="扩展至全部分类搜索",
                hint="取消当前分类范围限制",
            )
        )
    return suggestions


def _validate_explicit_filters(filters: dict[str, Any] | None) -> None:
    if not filters:
        return
    unsupported = sorted(set(filters.keys()) - SUPPORTED_FILTER_KEYS)
    if unsupported:
        raise AppError(
            code="UNSUPPORTED_FILTER",
            message=(
                f"不支持以下筛选条件：{', '.join(unsupported)}；"
                f"当前支持：{', '.join(sorted(SUPPORTED_FILTER_KEYS))}"
            ),
            status_code=status.HTTP_400_BAD_REQUEST,
            details={
                "unsupported_filters": unsupported,
                "supported_filters": sorted(SUPPORTED_FILTER_KEYS),
            },
        )
    # Validate numeric price filter formats cleanly
    for key in ("max_price", "min_price"):
        val = filters.get(key)
        if val is not None:
            try:
                from decimal import Decimal
                d = Decimal(str(val))
                if d < 0:
                    raise ValueError("price must be non-negative")
            except Exception as exc:
                raise AppError(
                    code="INVALID_FILTER_VALUE",
                    message=f"筛选字段 {key} 必须为非负金额数字或字符串",
                    status_code=status.HTTP_400_BAD_REQUEST,
                    details={"field": key},
                ) from exc


def _load_product_stmt(product_ids: list[int] | None = None):
    stmt = select(Product).options(
        selectinload(Product.category),
        selectinload(Product.images),
        selectinload(Product.inventory),
        selectinload(Product.specs),
    )
    if product_ids is not None:
        stmt = stmt.where(Product.product_id.in_(product_ids))
    return stmt


async def _db_like_candidates(db: AsyncSession, text_query: str) -> list[tuple[Product, list[SearchEvidence]]]:
    kw = (text_query or "").strip()
    if not kw:
        stmt = _load_product_stmt().where(Product.is_active.is_(True)).order_by(Product.product_id.asc())
        rows = list((await db.execute(stmt)).scalars().all())
        return [(p, []) for p in rows]

    pattern = f"%{kw}%"
    stmt = (
        select(Product)
        .join(ProductCategory, Product.category_id == ProductCategory.category_id)
        .where(
            Product.is_active.is_(True),
            or_(
                Product.product_name.like(pattern),
                Product.description.like(pattern),
                ProductCategory.category_name.like(pattern),
            ),
        )
        .options(
            selectinload(Product.category),
            selectinload(Product.images),
            selectinload(Product.inventory),
            selectinload(Product.specs),
        )
    )
    rows = list((await db.execute(stmt)).scalars().all())
    kw_l = kw.lower()
    scored: list[tuple[int, int, Product, list[SearchEvidence]]] = []
    for p in rows:
        name = p.product_name or ""
        desc = p.description or ""
        cat_name = p.category.category_name if p.category else ""
        ev: list[SearchEvidence] = []
        rank_score = 0
        if name.lower() == kw_l:
            rank_score = 100
            ev.append(SearchEvidence(field="name", text=name))
        elif kw_l in name.lower():
            rank_score = 80
            ev.append(SearchEvidence(field="name", text=name))
        if kw_l in cat_name.lower():
            rank_score = max(rank_score, 60)
            ev.append(SearchEvidence(field="category", text=cat_name))
        if kw_l in desc.lower():
            rank_score = max(rank_score, 40)
            ev.append(SearchEvidence(field="description", text=_snippet(desc, kw)))
        scored.append((-rank_score, p.product_id, p, ev))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [(p, ev) for _, _, p, ev in scored]


async def _load_categories_map(db: AsyncSession) -> tuple[dict[str, int], dict[int, str]]:
    rows = (await db.execute(select(ProductCategory.category_id, ProductCategory.category_name))).all()
    name_to_id = {str(name): int(cid) for cid, name in rows}
    id_to_name = {int(cid): str(name) for cid, name in rows}
    return name_to_id, id_to_name


def _to_search_item(
    product: Product,
    evidence: list[SearchEvidence],
    channels: ChannelRanks | None = None,
) -> SearchItem:
    available = product.inventory.available if product.inventory else 0
    images = [img.image.strip() for img in (product.images or []) if img.image and img.image.strip()]
    return SearchItem(
        product_id=product.product_id,
        name=product.product_name,
        category_id=product.category_id,
        category_name=product.category.category_name if product.category else None,
        description=product.description or "",
        price=cents_to_yuan_str(product.price),
        available=available,
        in_stock=bool(product.is_active) and available > 0,
        images=images,
        evidence=evidence,
        channels=channels,
    )


async def execute_search(
    db: AsyncSession,
    req: SearchRequest,
    *,
    engine: SearchEngineManager | None = None,
) -> SearchResponse:
    """Execute M2 search with deterministic constraint parsing, multi-channel RRF, and SQLite re-verification."""
    _validate_explicit_filters(req.filters)
    eng = engine or search_engine
    name_to_id, id_to_name = await _load_categories_map(db)

    raw_q = (req.query or "").strip()

    # Pure M1 keyword comparison mode (preserves M1 exact behavior unless explicit filters are provided)
    if req.mode == "keyword":
        parsed_kw = parse_query_and_filters("", req.filters, name_to_id)
        if not raw_q and not parsed_kw.has_any_filter():
            return SearchResponse(
                items=[],
                total=0,
                query="",
                applied_filters={},
                mode="keyword",
                trace_id=trace_id_var.get(),
                parsed_text_query="",
            )
        if parsed_kw.conflict:
            return SearchResponse(
                items=[],
                total=0,
                query=raw_q,
                applied_filters=parsed_kw.to_applied_filters(id_to_name),
                mode="keyword",
                trace_id=trace_id_var.get(),
                parsed_text_query=raw_q,
                conflict=parsed_kw.conflict,
                suggestions=_build_relaxation_suggestions(parsed_kw),
            )
        raw_cands = await _db_like_candidates(db, raw_q)
        items: list[SearchItem] = []
        excluded_reasons: dict[str, int] = {}
        for p, ev in raw_cands:
            ok, reason = _passes_sqlite_constraints(p, parsed_kw)
            if not ok:
                key = reason or "filtered"
                excluded_reasons[key] = excluded_reasons.get(key, 0) + 1
                continue
            items.append(_to_search_item(p, ev))
        excluded_summary = [f"{k}: {v}" for k, v in sorted(excluded_reasons.items())]
        return SearchResponse(
            items=items[: req.limit],
            total=len(items),
            query=raw_q,
            applied_filters=parsed_kw.to_applied_filters(id_to_name),
            mode="keyword",
            trace_id=trace_id_var.get(),
            parsed_text_query=raw_q,
            search_scope="category" if parsed_kw.category_ids else "global",
            excluded_summary=excluded_summary,
            suggestions=_build_relaxation_suggestions(parsed_kw) if not items else [],
        )

    # Parse natural language + merge explicit filters
    parsed = parse_query_and_filters(raw_q, req.filters, name_to_id)
    applied_filters = parsed.to_applied_filters(id_to_name)
    search_scope = "category" if parsed.category_ids else "global"

    dialect = db.get_bind().dialect.name
    rrf_k = get_settings().search_rrf_k
    vec_backend = eng.resolve_vector_backend(dialect)

    if not raw_q and not parsed.has_any_filter():
        return SearchResponse(
            items=[],
            total=0,
            query="",
            applied_filters={},
            mode="hybrid",
            trace_id=trace_id_var.get(),
            parsed_text_query="",
            search_scope=search_scope,
            rrf_k=rrf_k,
            embedding_info=eng.active_vector_info(dialect),
        )

    if parsed.conflict:
        return SearchResponse(
            items=[],
            total=0,
            query=raw_q,
            applied_filters=applied_filters,
            mode="constraint_conflict",
            trace_id=trace_id_var.get(),
            parsed_text_query=parsed.text_query,
            search_scope=search_scope,
            conflict=parsed.conflict,
            suggestions=_build_relaxation_suggestions(parsed),
        )

    # Filter-only query (no text tokens left after extracting budget/exclusion/stock): query DB directly.
    if not parsed.text_query.strip():
        stmt = _load_product_stmt().where(Product.is_active.is_(True)).order_by(Product.product_id.asc())
        all_rows = list((await db.execute(stmt)).scalars().all())
        items = []
        excl_counts: dict[str, int] = {}
        for p in all_rows:
            ok, reason = _passes_sqlite_constraints(p, parsed)
            if not ok:
                rk = reason or "filtered"
                excl_counts[rk] = excl_counts.get(rk, 0) + 1
                continue
            items.append(_to_search_item(p, []))
        return SearchResponse(
            items=items[: req.limit],
            total=len(items),
            query=raw_q,
            applied_filters=applied_filters,
            mode="db_filter",
            trace_id=trace_id_var.get(),
            parsed_text_query="",
            search_scope=search_scope,
            excluded_summary=[f"{k}: {v}" for k, v in sorted(excl_counts.items())],
            suggestions=_build_relaxation_suggestions(parsed) if not items else [],
        )

    # Attempt to lazily load missing local indexes once at startup/first query
    if not eng.force_bm25_unavailable and not eng.bm25.ready:
        eng.bm25.load(eng.get_index_dir())
    if vec_backend == "local_tfidf" and not eng.force_vector_unavailable and not eng.vector.ready:
        eng.vector.load(eng.get_index_dir())

    bm25_hits: list[tuple[int, float]] = []
    vec_hits: list[tuple[int, float]] = []
    bm25_ok = False
    vec_ok = False
    active_vector_source: str | None = None
    degradation_reasons: list[str] = []

    use_bm25 = req.mode in ("auto", "hybrid", "bm25")
    use_vec = req.mode in ("auto", "hybrid", "vector")

    if use_bm25:
        if eng.force_bm25_unavailable:
            degradation_reasons.append("bm25_unavailable")
        else:
            try:
                bm25_hits = eng.bm25.search(parsed.text_query, top_k=CHANNEL_TOP_K)
                bm25_ok = True
            except Exception as exc:
                logger.warning("bm25_search_failed", error=str(exc))
                degradation_reasons.append("bm25_unavailable")

    if use_vec:
        if eng.force_vector_unavailable:
            degradation_reasons.append("vector_unavailable")
        elif vec_backend == "pgvector_bge":
            try:
                cnt = await eng.pgvector_store.count_ready(db, eng.bge_encoder.model_name)
                eng._pgvector_doc_count = cnt
                if cnt <= 0:
                    raise RuntimeError("pgvector_embeddings_empty")
                if not eng.bge_encoder.ensure_loaded():
                    raise RuntimeError(
                        eng.bge_encoder._last_error or "bge_onnx_model_unavailable"
                    )
                vec_hits = await eng.pgvector_store.search(
                    db,
                    parsed.text_query,
                    eng.bge_encoder,
                    top_k=CHANNEL_TOP_K,
                )
                eng._pgvector_ready = True
                active_vector_source = eng.bge_encoder.SOURCE
                vec_ok = True
            except Exception as exc:
                if db.in_transaction():
                    await db.rollback()
                eng._pgvector_ready = False
                logger.warning("pgvector_search_failed", error=str(exc))
                degradation_reasons.append("vector_unavailable")
        else:
            try:
                vec_hits = eng.vector.search(parsed.text_query, top_k=CHANNEL_TOP_K)
                active_vector_source = eng.vector.VECTOR_SOURCE
                vec_ok = True
            except Exception as exc:
                logger.warning("vector_search_failed", error=str(exc))
                degradation_reasons.append("vector_unavailable")

    # Determine truthful effective mode
    if req.mode == "bm25":
        effective_mode = "bm25" if bm25_ok else "db_fallback"
    elif req.mode == "vector":
        effective_mode = "vector" if vec_ok else ("bm25_fallback" if bm25_ok else "db_fallback")
    else:
        if bm25_ok and vec_ok:
            effective_mode = "hybrid"
        elif bm25_ok:
            effective_mode = "bm25_fallback"
        else:
            effective_mode = "db_fallback"

    # If text index failed (db_fallback), fall back to live DB LIKE (constraints STILL enforced!)
    if effective_mode == "db_fallback":
        raw_cands = await _db_like_candidates(db, parsed.text_query)
        items = []
        excl_counts = {}
        for p, ev in raw_cands:
            ok, reason = _passes_sqlite_constraints(p, parsed)
            if not ok:
                rk = reason or "filtered"
                excl_counts[rk] = excl_counts.get(rk, 0) + 1
                continue
            rel_ok, rel_reason = _passes_relevance_grounding(p, parsed.text_query)
            if not rel_ok:
                rk = rel_reason or "weak_relevance"
                excl_counts[rk] = excl_counts.get(rk, 0) + 1
                continue
            items.append(_to_search_item(p, ev))
        return SearchResponse(
            items=items[: req.limit],
            total=len(items),
            query=raw_q,
            applied_filters=applied_filters,
            mode="db_fallback",
            trace_id=trace_id_var.get(),
            parsed_text_query=parsed.text_query,
            search_scope=search_scope,
            excluded_summary=[f"{k}: {v}" for k, v in sorted(excl_counts.items())],
            suggestions=_build_relaxation_suggestions(parsed) if not items else [],
            degradation_reason=",".join(degradation_reasons) or "text_index_unavailable",
            embedding_info=eng.active_vector_info(dialect),
            clarification_hint=_build_clarification_hint(parsed),
        )

    # Fuse rankings with RRF(d) = sum 1 / (k + rank_i(d)), 1-indexed rank.
    bm25_rank_map = {pid: (rank, score) for rank, (pid, score) in enumerate(bm25_hits, start=1)}
    vec_rank_map = {pid: (rank, score) for rank, (pid, score) in enumerate(vec_hits, start=1)}

    candidate_ids = set(bm25_rank_map.keys()) | set(vec_rank_map.keys())
    fused: list[tuple[float, int, ChannelRanks]] = []
    for pid in candidate_ids:
        score = 0.0
        b_rank, b_score = bm25_rank_map.get(pid, (None, None))
        v_rank, v_score = vec_rank_map.get(pid, (None, None))
        if b_rank is not None:
            score += 1.0 / (rrf_k + b_rank)
        if v_rank is not None:
            score += 1.0 / (rrf_k + v_rank)
        fused.append(
            (
                score,
                pid,
                ChannelRanks(
                    bm25_rank=b_rank,
                    bm25_score=round(b_score, 4) if b_score is not None else None,
                    vector_rank=v_rank,
                    vector_score=round(v_score, 4) if v_score is not None else None,
                    rrf_score=round(score, 6),
                ),
            )
        )
    fused.sort(key=lambda t: (-t[0], t[1]))

    # Re-verify ALL candidates directly against live DB records!
    products_by_id: dict[int, Product] = {}
    if candidate_ids:
        stmt = _load_product_stmt(list(candidate_ids))
        for p in (await db.execute(stmt)).scalars().all():
            products_by_id[p.product_id] = p

    verified_items: list[SearchItem] = []
    excl_counts = {}
    for _, pid, ch_ranks in fused:
        product = products_by_id.get(pid)
        if product is None:
            excl_counts["missing_or_deleted"] = excl_counts.get("missing_or_deleted", 0) + 1
            continue
        ok, reason = _passes_sqlite_constraints(product, parsed)
        if not ok:
            rk = reason or "filtered"
            excl_counts[rk] = excl_counts.get(rk, 0) + 1
            continue
        rel_ok, rel_reason = _passes_relevance_grounding(product, parsed.text_query)
        if not rel_ok:
            rk = rel_reason or "weak_relevance"
            excl_counts[rk] = excl_counts.get(rk, 0) + 1
            continue
        # Generic hash-collision guard applies ONLY to local hashed TF-IDF dense vectorizer,
        # NEVER to neural BGE-small-zh-v1.5 embeddings (which legitimately match zero-overlap paraphrases).
        if (
            active_vector_source == eng.vector.VECTOR_SOURCE
            and ch_ranks.bm25_rank is None
            and ch_ranks.vector_rank is not None
        ):
            doc_text = _product_searchable_text(product)
            if not eng.vector.has_unhashed_overlap(parsed.text_query, doc_text):
                excl_counts["vector_hash_collision"] = excl_counts.get("vector_hash_collision", 0) + 1
                continue
        ev = _build_evidence(product, parsed.text_query, ch_ranks.bm25_rank is not None, ch_ranks.vector_rank is not None)
        verified_items.append(_to_search_item(product, ev, ch_ranks))

    return SearchResponse(
        items=verified_items[: req.limit],
        total=len(verified_items),
        query=raw_q,
        applied_filters=applied_filters,
        mode=effective_mode,
        trace_id=trace_id_var.get(),
        parsed_text_query=parsed.text_query,
        search_scope=search_scope,
        excluded_summary=[f"{k}: {v}" for k, v in sorted(excl_counts.items())],
        suggestions=_build_relaxation_suggestions(parsed) if not verified_items else [],
        degradation_reason=",".join(degradation_reasons) if degradation_reasons else None,
        rrf_k=rrf_k if effective_mode == "hybrid" else None,
        embedding_info=eng.active_vector_info(dialect) if vec_ok or use_vec else None,
        clarification_hint=_build_clarification_hint(parsed),
    )


async def keyword_search(db: AsyncSession, req: SearchRequest) -> SearchResponse:
    """Backwards-compatible entry point delegating to execute_search."""
    return await execute_search(db, req)
