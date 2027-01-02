from __future__ import annotations

import asyncio
import os
from pathlib import Path

import numpy as np
import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import Inventory, Product, ProductEmbedding
from app.modules.search.bge_onnx import BgeOnnxEncoder, format_pgvector
from app.modules.search.pgvector_store import _HNSW_SEARCH_SQL
from app.modules.search.service import search_engine
from scripts.run_eval import mrr_at_k, ndcg_at_k, recall_at_k
from scripts.seed_data import seed_if_empty, seed_policies_if_empty, sync_p12_v2_data_if_needed
from scripts.verify_schema import EXPECTED_REVISION, EXPECTED_TABLES, verify_postgres_db

DEFAULT_TEST_PG_URL = "postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping_test"
TEST_PG_URL = os.getenv("TEST_POSTGRES_URL", DEFAULT_TEST_PG_URL)


def _alembic_cfg(url: str) -> Config:
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


async def _ensure_pg_available(url: str) -> None:
    if os.getenv("SKIP_POSTGRES_TESTS", "").lower() in ("1", "true", "yes"):
        pytest.skip("SKIP_POSTGRES_TESTS enabled")
    eng = create_async_engine(url, pool_pre_ping=True)
    try:
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL test database unreachable ({type(exc).__name__})")
    finally:
        await eng.dispose()


async def _reset_pg_schema(url: str) -> None:
    eng = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with eng.connect() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.execute(text("GRANT ALL ON SCHEMA public TO CURRENT_USER"))
    finally:
        await eng.dispose()


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _model_dir() -> Path:
    return Path(get_settings().embedding_model_dir)


@pytest.fixture
async def p21_pg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    await _ensure_pg_available(TEST_PG_URL)
    if not (_model_dir() / "model.onnx").is_file():
        pytest.skip("Local BGE ONNX model missing; run scripts/download_embedding_model.py")

    await dispose_engine()
    await _reset_pg_schema(TEST_PG_URL)
    clear_revoked_tokens()

    idx_dir = tmp_path / "p21_search_idx"
    monkeypatch.setenv("DATABASE_URL", TEST_PG_URL)
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("SEARCH_EMBEDDING_BACKEND", "auto")
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    search_engine.bm25.ready = False
    search_engine.vector.ready = False
    search_engine._pgvector_ready = False
    search_engine._pgvector_doc_count = 0

    app = create_app()
    async with lifespan(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    await dispose_engine()
    clear_revoked_tokens()
    get_settings.cache_clear()


async def test_p21_alembic_roundtrip_and_hnsw_index_on_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await dispose_engine()
    await _reset_pg_schema(TEST_PG_URL)

    monkeypatch.setenv("DATABASE_URL", TEST_PG_URL)
    get_settings.cache_clear()
    cfg = _alembic_cfg(TEST_PG_URL)

    # Upgrade to P1.3 and seed before testing P2.1 upgrade/downgrade/re-upgrade.
    await asyncio.to_thread(command.upgrade, cfg, "d8f1b3c5e219")
    init_db_engine(TEST_PG_URL, False)
    await seed_if_empty()
    await seed_policies_if_empty()
    await sync_p12_v2_data_if_needed()
    await dispose_engine()

    await asyncio.to_thread(command.upgrade, cfg, EXPECTED_REVISION)

    eng = create_async_engine(TEST_PG_URL)
    try:
        async with eng.connect() as conn:
            col_type = (
                await conn.execute(
                    text(
                        """
                        SELECT format_type(a.atttypid, a.atttypmod)
                        FROM pg_attribute a
                        JOIN pg_class c ON c.oid = a.attrelid
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                          AND c.relname = 'product_embeddings'
                          AND a.attname = 'embedding'
                          AND NOT a.attisdropped
                        """
                    )
                )
            ).scalar_one()
            assert col_type == "vector(512)"

            idx_def = (
                await conn.execute(
                    text(
                        """
                        SELECT indexdef FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND tablename = 'product_embeddings'
                          AND indexname = 'idx_product_embeddings_hnsw_cosine'
                        """
                    )
                )
            ).scalar_one()
            assert "USING hnsw" in idx_def
            assert "vector_cosine_ops" in idx_def
    finally:
        await eng.dispose()

    await asyncio.to_thread(command.downgrade, cfg, "d8f1b3c5e219")
    eng = create_async_engine(TEST_PG_URL)
    try:
        async with eng.connect() as conn:
            exists = (
                await conn.execute(text("SELECT to_regclass('public.product_embeddings')"))
            ).scalar_one()
            assert exists is None
    finally:
        await eng.dispose()

    await asyncio.to_thread(command.upgrade, cfg, EXPECTED_REVISION)
    report = await verify_postgres_db(TEST_PG_URL)
    assert report["ok"] is True, report["errors"]
    assert report["revision"] == EXPECTED_REVISION
    assert report["idx_product_embeddings_hnsw_cosine_present"] is True
    assert report["tables_count"] == len(EXPECTED_TABLES)
    get_settings.cache_clear()


def test_p21_bge_onnx_encoder_sanity() -> None:
    s = get_settings()
    model_dir = Path(s.embedding_model_dir)
    if not (model_dir / "model.onnx").is_file():
        pytest.skip("Local BGE ONNX model missing; run scripts/download_embedding_model.py")

    enc = BgeOnnxEncoder(
        model_dir=model_dir,
        model_name=s.embedding_model_name,
        dim=s.embedding_dim,
        max_length=s.embedding_max_length,
        batch_size=s.embedding_batch_size,
        intra_op_threads=s.embedding_intra_op_threads,
        query_instruction=s.embedding_query_instruction,
    )
    assert enc.ensure_loaded() is True
    passages = [
        "便携茶水分离杯 350mL，防漏硅胶杯盖，适合高铁办公泡茶",
        "旗舰降噪耳机 X900，主动降噪48dB，双设备切换，续航36小时",
        "TPE加厚防滑瑜伽垫，室内居家拉伸锻炼防摔防滑",
    ]
    mat1 = enc.encode_passages(passages)
    mat2 = enc.encode_passages(passages)
    assert mat1.shape == (3, 512)
    assert mat1.dtype == np.float32
    norms = np.linalg.norm(mat1, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-4)
    assert float(np.max(np.abs(mat1 - mat2))) < 1e-5

    q_vec = enc.encode_query("坐高铁带包里不滴水的喝茶杯")
    assert q_vec.shape == (512,)
    assert abs(float(np.linalg.norm(q_vec)) - 1.0) < 1e-4
    sim_cup = float(np.dot(q_vec, mat1[0]))
    sim_hp = float(np.dot(q_vec, mat1[1]))
    sim_yoga = float(np.dot(q_vec, mat1[2]))
    assert sim_cup > sim_hp
    assert sim_cup > sim_yoga


async def test_p21_pgvector_incremental_sync_and_hnsw_explain(p21_pg_env: AsyncClient) -> None:
    _ = p21_pg_env
    sf = get_session_factory()

    # 1. Second sync on unchanged catalog skips all 200.
    async with sf() as db:
        st0 = await search_engine.ensure_pgvector_synced(db)
        assert st0["total_active"] == 200
        assert st0["encoded"] == 0
        assert st0["skipped_unchanged"] == 200
        assert st0["deleted_stale"] == 0
        assert st0["doc_count"] == 200

    # 2. Mutate product 101 description & version -> exactly 1 re-encoded.
    async with sf() as db, db.begin():
        orig_101 = (
            await db.execute(select(Product).where(Product.product_id == 101))
        ).scalar_one()
        orig_desc_101 = orig_101.description
        orig_ver_101 = orig_101.version
        await db.execute(
            update(Product)
            .where(Product.product_id == 101)
            .values(description=f"{orig_desc_101} 便携防漏测试修订", version=orig_ver_101 + 1)
        )
    async with sf() as db:
        st1 = await search_engine.ensure_pgvector_synced(db)
        assert st1["encoded"] == 1
        assert st1["skipped_unchanged"] == 199
        assert st1["deleted_stale"] == 0

    # 3. Delist product 102 -> exactly 1 stale embedding deleted.
    async with sf() as db, db.begin():
        await db.execute(update(Product).where(Product.product_id == 102).values(is_active=False))
    async with sf() as db:
        st2 = await search_engine.ensure_pgvector_synced(db)
        assert st2["total_active"] == 199
        assert st2["encoded"] == 0
        assert st2["skipped_unchanged"] == 199
        assert st2["deleted_stale"] == 1
        row_102 = (
            await db.execute(select(ProductEmbedding).where(ProductEmbedding.product_id == 102))
        ).scalar_one_or_none()
        assert row_102 is None

    # 4. Restore 101 & 102 -> back to 200.
    async with sf() as db, db.begin():
        await db.execute(
            update(Product)
            .where(Product.product_id == 101)
            .values(description=orig_desc_101, version=orig_ver_101)
        )
        await db.execute(update(Product).where(Product.product_id == 102).values(is_active=True))
    async with sf() as db:
        st3 = await search_engine.ensure_pgvector_synced(db)
        assert st3["doc_count"] == 200
        assert st3["encoded"] == 2

    # 5. Verify PostgreSQL EXPLAIN (ANALYZE, BUFFERS) uses idx_product_embeddings_hnsw_cosine.
    q_vec = await asyncio.to_thread(search_engine.bge_encoder.encode_query, "便携茶水分离杯")
    q_lit = format_pgvector(q_vec)
    async with sf() as db, db.begin():
        await db.execute(text("SET LOCAL hnsw.ef_search = 64"))
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        explain_rows = (
            await db.execute(
                text(f"EXPLAIN (ANALYZE, BUFFERS) {_HNSW_SEARCH_SQL.text}"),
                {
                    "qvec": q_lit,
                    "model_name": search_engine.bge_encoder.model_name,
                    "top_k": 20,
                },
            )
        ).scalars().all()
    plan_text = "\n".join(str(line) for line in explain_rows)
    assert "idx_product_embeddings_hnsw_cosine" in plan_text, plan_text
    assert "Index Scan" in plan_text, plan_text

    # 6. Empty query short-circuit & mixed-model starvation fallback regression checks
    async with sf() as db, db.begin():
        assert (
            await search_engine.pgvector_store.search(
                db, "", search_engine.bge_encoder, top_k=10
            )
            == []
        )
        assert (
            await search_engine.pgvector_store.search(
                db, "   ", search_engine.bge_encoder, top_k=10
            )
            == []
        )

    async with sf() as db, db.begin():
        top10_ids = [
            int(r[0])
            for r in (
                await db.execute(
                    _HNSW_SEARCH_SQL,
                    {
                        "qvec": q_lit,
                        "model_name": search_engine.bge_encoder.model_name,
                        "top_k": 10,
                    },
                )
            ).all()
        ]
        assert len(top10_ids) == 10
        await db.execute(
            update(ProductEmbedding)
            .where(ProductEmbedding.product_id.in_(top10_ids))
            .values(model_name="legacy-model-v0")
        )
    try:
        async with sf() as db, db.begin():
            mixed_hits = await search_engine.pgvector_store.search(
                db,
                "便携茶水分离杯",
                search_engine.bge_encoder,
                top_k=10,
                min_cosine_sim=-1.0,
            )
            assert len(mixed_hits) == 10
            assert not ({pid for pid, _ in mixed_hits} & set(top10_ids))
    finally:
        async with sf() as db, db.begin():
            await db.execute(
                update(ProductEmbedding)
                .where(ProductEmbedding.product_id.in_(top10_ids))
                .values(model_name=search_engine.bge_encoder.model_name)
            )


async def test_p21_api_hybrid_semantic_live_reverify_and_degradation(
    p21_pg_env: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = p21_pg_env

    # 1. /api/v1/search/status truthful metadata
    st_res = await client.get("/api/v1/search/status")
    assert st_res.status_code == 200, st_res.text
    st = st_res.json()
    assert st["active_vector_backend"] == "pgvector_bge"
    assert st["vector_info"]["source"] == "pgvector_bge_small_zh_onnx"
    assert st["pgvector_info"]["doc_count"] == 200
    assert st["pgvector_info"]["model_present"] is True
    assert st["pgvector_info"]["ready"] is True

    # 2. auto / hybrid / vector / bm25 modes
    for req_mode, exp_mode in [
        ("auto", "hybrid"),
        ("hybrid", "hybrid"),
        ("vector", "vector"),
        ("bm25", "bm25"),
    ]:
        r = await client.post("/api/v1/search", json={"query": "茶水分离杯", "mode": req_mode})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["mode"] == exp_mode
        assert any(it["product_id"] == 101 for it in body["items"])
        if req_mode in ("auto", "hybrid"):
            assert body["rrf_k"] == 60
            assert body["embedding_info"]["source"] == "pgvector_bge_small_zh_onnx"

    # 3. Low/zero-overlap semantic paraphrase must hit WITHOUT has_unhashed_overlap blocking
    sem_q = "一个人做热汤煮面用的日式小锅"
    expected_pot_ids = {1094, 1102}
    r_bm25_sem = (await client.post("/api/v1/search", json={"query": sem_q, "mode": "bm25"})).json()
    assert not ({it["product_id"] for it in r_bm25_sem["items"][:5]} & expected_pot_ids)
    for req_mode in ("hybrid", "vector"):
        r_sem = await client.post("/api/v1/search", json={"query": sem_q, "mode": req_mode})
        assert r_sem.status_code == 200, r_sem.text
        body = r_sem.json()
        top5 = {it["product_id"] for it in body["items"][:5]}
        assert top5 & expected_pot_ids, f"{req_mode} missed snow-pan pots: {body['items'][:5]}"
        assert all("vector_hash_collision" not in s for s in body["excluded_summary"])

    # 4. Live DB mutation enforcement WITHOUT rebuilding index
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Product).where(Product.product_id == 101).values(price=25000))
        await db.execute(update(Inventory).where(Inventory.product_id == 301).values(available=0))
        await db.execute(update(Product).where(Product.product_id == 302).values(is_active=False))
    try:
        r_price = (
            await client.post(
                "/api/v1/search",
                json={"query": "便携茶水分离杯", "mode": "hybrid", "filters": {"max_price": "200.00"}},
            )
        ).json()
        assert all(it["product_id"] != 101 for it in r_price["items"])

        r_stk = (
            await client.post(
                "/api/v1/search",
                json={"query": "武夷山正山小种红茶礼盒", "mode": "hybrid", "filters": {"in_stock_only": True}},
            )
        ).json()
        assert all(it["product_id"] != 301 for it in r_stk["items"])

        r_delist = (
            await client.post(
                "/api/v1/search",
                json={"query": "苏州碧螺春明前新茶", "mode": "hybrid"},
            )
        ).json()
        assert all(it["product_id"] != 302 for it in r_delist["items"])
    finally:
        async with sf() as db, db.begin():
            await db.execute(update(Product).where(Product.product_id == 101).values(price=12900))
            await db.execute(update(Inventory).where(Inventory.product_id == 301).values(available=40))
            await db.execute(update(Product).where(Product.product_id == 302).values(is_active=True))

    # 5. Degradation matrix: force vector -> bm25_fallback; force both -> db_fallback
    search_engine.force_vector_unavailable = True
    r_fb1 = (await client.post("/api/v1/search", json={"query": "茶水分离杯", "mode": "auto"})).json()
    assert r_fb1["mode"] == "bm25_fallback"
    assert "vector_unavailable" in (r_fb1["degradation_reason"] or "")

    search_engine.force_bm25_unavailable = True
    r_fb2 = (
        await client.post(
            "/api/v1/search",
            json={"query": "茶水分离杯", "mode": "auto", "filters": {"max_price": "200.00"}},
        )
    ).json()
    assert r_fb2["mode"] == "db_fallback"
    assert all(float(it["price"]) <= 200.0 for it in r_fb2["items"])

    # 6. Missing model files under bge_onnx -> clean bm25_fallback without 500 or poisoned session
    search_engine.force_vector_unavailable = False
    search_engine.force_bm25_unavailable = False
    missing_model_dir = tmp_path / "no_such_model"
    orig_model_dir = get_settings().embedding_model_dir
    orig_backend = get_settings().search_embedding_backend
    monkeypatch.setenv("SEARCH_EMBEDDING_BACKEND", "bge_onnx")
    monkeypatch.setenv("EMBEDDING_MODEL_DIR", str(missing_model_dir))
    get_settings.cache_clear()

    r_miss = await client.post("/api/v1/search", json={"query": "茶水分离杯", "mode": "auto"})
    assert r_miss.status_code == 200, r_miss.text
    assert r_miss.json()["mode"] == "bm25_fallback"
    st_miss = await client.get("/api/v1/search/status")
    assert st_miss.status_code == 200, st_miss.text
    assert st_miss.json()["pgvector_info"]["model_present"] is False
    assert st_miss.json()["pgvector_info"]["ready"] is False

    # 7. Missing model files under auto -> falls back cleanly to local_tfidf
    monkeypatch.setenv("SEARCH_EMBEDDING_BACKEND", "auto")
    get_settings.cache_clear()
    r_auto_fb = await client.post("/api/v1/search", json={"query": "茶水分离杯", "mode": "auto"})
    assert r_auto_fb.status_code == 200, r_auto_fb.text
    assert r_auto_fb.json()["mode"] == "hybrid"
    assert r_auto_fb.json()["embedding_info"]["source"] == "local_hashed_tfidf_dense"

    # Restore model settings and verify /index/rebuild RBAC
    monkeypatch.setenv("SEARCH_EMBEDDING_BACKEND", orig_backend)
    monkeypatch.setenv("EMBEDDING_MODEL_DIR", orig_model_dir)
    get_settings.cache_clear()
    search_engine._sync_encoder_settings()

    r_unauth = await client.post("/api/v1/search/index/rebuild?force_embeddings=true")
    assert r_unauth.status_code == 401
    buyer_h = await _login(client, "demo_buyer", "DemoBuyer#2026")
    r_buyer = await client.post(
        "/api/v1/search/index/rebuild?force_embeddings=true", headers=buyer_h
    )
    assert r_buyer.status_code == 403
    admin_h = await _login(client, "demo_admin", "DemoAdmin#2026")
    r_admin = await client.post(
        "/api/v1/search/index/rebuild?force_embeddings=true", headers=admin_h
    )
    assert r_admin.status_code == 200, r_admin.text
    body_adm = r_admin.json()
    assert body_adm["pgvector_sync"]["encoded"] == 200
    assert body_adm["pgvector_sync"]["total_active"] == 200
    assert body_adm["vector_info"]["doc_count"] == 200

    async with sf() as db:
        cnt = (
            await db.execute(select(func.count(ProductEmbedding.product_id)))
        ).scalar_one()
        assert cnt == 200


def test_p21_ir_metrics_math() -> None:
    rel = {"10": 2, "20": 1}
    # Ideal ranking: [10, 20, 99]
    assert recall_at_k([10, 20, 99], rel, k=5) == pytest.approx(1.0)
    assert recall_at_k([10, 20, 99], rel, k=1) == pytest.approx(0.5)
    assert mrr_at_k([10, 20, 99], rel, k=10) == pytest.approx(1.0)
    assert ndcg_at_k([10, 20, 99], rel, k=5) == pytest.approx(1.0)

    # Swapped ranking with irrelevant docs first: [99, 20, 88, 10]
    # MRR@10 = 1/2 (first relevant #20 at rank 2)
    assert mrr_at_k([99, 20, 88, 10], rel, k=10) == pytest.approx(0.5)
    # Recall@5 = 2/2 = 1.0, Recall@2 = 1/2 = 0.5
    assert recall_at_k([99, 20, 88, 10], rel, k=5) == pytest.approx(1.0)
    assert recall_at_k([99, 20, 88, 10], rel, k=2) == pytest.approx(0.5)
    # DCG@5 = (2^1-1)/log2(3) + (2^2-1)/log2(5)
    # IDCG@5 = (2^2-1)/log2(2) + (2^1-1)/log2(3)
    dcg = 1.0 / np.log2(3) + 3.0 / np.log2(5)
    idcg = 3.0 / np.log2(2) + 1.0 / np.log2(3)
    assert ndcg_at_k([99, 20, 88, 10], rel, k=5) == pytest.approx(dcg / idcg, rel=1e-6)
    assert ndcg_at_k([99, 20, 88, 10], rel, k=10) == pytest.approx(dcg / idcg, rel=1e-6)

    # First hit past cutoff k
    assert mrr_at_k([1, 2, 3, 4, 5, 10], rel, k=5) == 0.0
    assert mrr_at_k([1, 2, 3, 4, 5, 10], rel, k=10) == pytest.approx(1.0 / 6.0)
    assert recall_at_k([1, 2, 3, 4, 5, 10], rel, k=5) == 0.0
    assert recall_at_k([1, 2, 3, 4, 5, 10], rel, k=10) == pytest.approx(0.5)

    # Edge cases
    assert recall_at_k([10], {}, k=5) == 0.0
    assert mrr_at_k([10], {}, k=10) == 0.0
    assert ndcg_at_k([10], {}, k=5) == 0.0
    assert recall_at_k([10], rel, k=0) == 0.0
    assert mrr_at_k([], rel, k=10) == 0.0
    assert ndcg_at_k([99, 88], rel, k=5) == 0.0
