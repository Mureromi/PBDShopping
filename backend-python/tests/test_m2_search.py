from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine
from app.main import create_app, lifespan
from app.models.entities import Inventory, Product
from app.modules.search.parser import normalize_units, parse_query_and_filters
from app.modules.search.service import search_engine

CAT_MAP = {
    "居家": 1005000,
    "美食": 1005002,
    "服饰": 1010000,
    "母婴": 1011000,
    "个护": 1013001,
    "严选": 1019000,
    "数码": 1043000,
    "运动": 109243029,
    "杂项": 19999999,
    "保健品": 10990001,
}


def test_parser_budgets_negation_stock_units_and_conflicts() -> None:
    p = parse_query_and_filters("找 160 元以内、有货的茶，不要保健品", None, CAT_MAP)
    assert p.text_query == "茶"
    assert p.max_price_cents == 16000
    assert p.max_price_inclusive is True
    assert p.in_stock_only is True
    assert p.exclude_categories == ["保健品"]
    assert p.exclude_category_ids == [10990001]
    assert p.conflict is None

    p_excl = parse_query_and_filters("低于 158 元的草本茶多酚", None, CAT_MAP)
    assert p_excl.max_price_cents == 15800
    assert p_excl.max_price_inclusive is False

    p_cent = parse_query_and_filters("157.99元以内的草本茶多酚", None, CAT_MAP)
    assert p_cent.max_price_cents == 15799
    assert p_cent.max_price_inclusive is True

    p_conf_price = parse_query_and_filters("高于500元且低于100元的茶", None, CAT_MAP)
    assert p_conf_price.conflict is not None

    p_conf_cat = parse_query_and_filters("只要保健品但不要保健品", None, CAT_MAP)
    assert p_conf_cat.conflict is not None

    assert normalize_units("350 mL 茶杯 250 g") == "350ml 茶杯 250g"


@pytest.fixture
async def m2_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "m2_test.db"
    idx_dir = tmp_path / "m2_index"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    get_settings.cache_clear()
    await dispose_engine()

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    search_engine.bm25.ready = False
    search_engine.vector.ready = False

    app = create_app()
    async with lifespan(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, idx_dir

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    await dispose_engine()
    get_settings.cache_clear()


async def test_hybrid_mode_metadata_and_rrf(m2_client) -> None:
    client, _ = m2_client
    res = await client.post(
        "/api/v1/search",
        json={"query": "找 160 元以内、有货的茶，不要保健品", "mode": "auto"},
        headers={"X-Trace-Id": "m2-core-01"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "hybrid"
    assert body["rrf_k"] == 60
    assert body["trace_id"] == "m2-core-01"
    assert body["embedding_info"]["source"] == "local_hashed_tfidf_dense"
    assert body["applied_filters"]["max_price"] == "160.00"
    assert body["applied_filters"]["max_price_inclusive"] is True
    assert body["applied_filters"]["in_stock_only"] is True
    assert "保健品" in body["applied_filters"]["exclude_categories"]
    assert body["total"] > 0

    for item in body["items"]:
        assert float(item["price"]) <= 160.00
        assert item["in_stock"] is True
        assert item["available"] > 0
        assert item["category_id"] != 10990001
        assert item["category_name"] != "保健品"


async def test_budget_inclusive_vs_exclusive_on_201(m2_client) -> None:
    client, _ = m2_client
    for mode in ("hybrid", "bm25", "vector", "keyword"):
        # 158.00 inclusive MUST include #201
        r_incl = (
            await client.post(
                "/api/v1/search",
                json={"query": "草本茶多酚", "mode": mode, "filters": {"max_price": "158.00", "max_price_inclusive": True}},
            )
        ).json()
        assert any(i["product_id"] == 201 for i in r_incl["items"]), f"{mode} missed #201 at 158.00 inclusive"

        # 157.99 inclusive MUST exclude #201
        r_15799 = (
            await client.post(
                "/api/v1/search",
                json={"query": "草本茶多酚", "mode": mode, "filters": {"max_price": "157.99", "max_price_inclusive": True}},
            )
        ).json()
        assert all(i["product_id"] != 201 for i in r_15799["items"]), f"{mode} leaked #201 at 157.99"

        # 158.00 exclusive MUST exclude #201
        r_excl = (
            await client.post(
                "/api/v1/search",
                json={"query": "草本茶多酚", "mode": mode, "filters": {"max_price": "158.00", "max_price_inclusive": False}},
            )
        ).json()
        assert all(i["product_id"] != 201 for i in r_excl["items"]), f"{mode} leaked #201 at <158.00"


async def test_exclude_health_category_across_all_modes(m2_client) -> None:
    client, _ = m2_client
    for mode in ("hybrid", "bm25", "vector", "keyword"):
        res = (
            await client.post(
                "/api/v1/search",
                json={"query": "草本茶多酚", "mode": mode, "filters": {"exclude_categories": ["保健品"]}},
            )
        ).json()
        assert all(i["category_id"] != 10990001 and i["product_id"] != 201 for i in res["items"])


async def test_in_stock_excludes_103_while_m1_keyword_preserves_contrast(m2_client) -> None:
    client, _ = m2_client
    # M1 baseline without stock filter still hits #103
    m1 = (await client.post("/api/v1/search", json={"query": "防漏硅胶圈", "mode": "keyword"})).json()
    assert any(i["product_id"] == 103 and i["in_stock"] is False for i in m1["items"])

    # With in_stock_only=True, ALL new modes exclude #103
    for mode in ("hybrid", "bm25", "vector", "keyword"):
        res = (
            await client.post(
                "/api/v1/search",
                json={"query": "防漏硅胶圈", "mode": mode, "filters": {"in_stock_only": True}},
            )
        ).json()
        assert all(i["product_id"] != 103 and i["available"] > 0 for i in res["items"])


async def test_stale_index_cannot_bypass_live_sqlite_mutations(m2_client) -> None:
    client, _ = m2_client
    sf = get_session_factory()

    # Mutate SQLite directly WITHOUT rebuilding search index:
    # 1. Raise #101 price from 129.00 -> 250.00 (25000 cents)
    # 2. Zero out #301 stock (available = 0)
    # 3. Delist #302 (is_active = False)
    async with sf() as db, db.begin():
        await db.execute(update(Product).where(Product.product_id == 101).values(price=25000))
        await db.execute(update(Inventory).where(Inventory.product_id == 301).values(available=0))
        await db.execute(update(Product).where(Product.product_id == 302).values(is_active=False))

    # Budget <= 200.00 must now exclude #101 despite stale index
    r_price = (
        await client.post(
            "/api/v1/search",
            json={"query": "便携茶水分离杯", "mode": "hybrid", "filters": {"max_price": "200.00"}},
        )
    ).json()
    assert all(i["product_id"] != 101 for i in r_price["items"])

    # in_stock_only must now exclude #301 despite stale index
    r_stock = (
        await client.post(
            "/api/v1/search",
            json={"query": "武夷山正山小种红茶礼盒", "mode": "hybrid", "filters": {"in_stock_only": True}},
        )
    ).json()
    assert all(i["product_id"] != 301 for i in r_stock["items"])

    # Delisted #302 must NEVER appear even with NO filters
    r_delist = (
        await client.post("/api/v1/search", json={"query": "苏州碧螺春明前新茶", "mode": "hybrid"})
    ).json()
    assert all(i["product_id"] != 302 for i in r_delist["items"])


async def test_two_level_degradation_keeps_constraints_enforced(m2_client) -> None:
    client, _ = m2_client

    # Level 1: vector unavailable -> bm25_fallback
    search_engine.force_vector_unavailable = True
    r1 = (
        await client.post(
            "/api/v1/search",
            json={"query": "找 160 元以内、有货的茶，不要保健品", "mode": "auto"},
        )
    ).json()
    assert r1["mode"] == "bm25_fallback"
    assert "vector_unavailable" in (r1["degradation_reason"] or "")
    assert r1["total"] > 0
    for it in r1["items"]:
        assert float(it["price"]) <= 160.00 and it["in_stock"] and it["category_id"] != 10990001

    # Level 2: both BM25 & vector unavailable -> db_fallback
    search_engine.force_bm25_unavailable = True
    r2 = (
        await client.post(
            "/api/v1/search",
            json={"query": "找 160 元以内、有货的茶，不要保健品", "mode": "auto"},
        )
    ).json()
    assert r2["mode"] == "db_fallback"
    assert "bm25_unavailable" in (r2["degradation_reason"] or "")
    assert r2["total"] > 0
    for it in r2["items"]:
        assert float(it["price"]) <= 160.00 and it["in_stock"] and it["category_id"] != 10990001


async def test_conflict_empty_suggestions_and_bad_filters(m2_client) -> None:
    client, _ = m2_client

    r_conf = (await client.post("/api/v1/search", json={"query": "高于500元且低于100元的茶"})).json()
    assert r_conf["mode"] == "constraint_conflict"
    assert r_conf["items"] == []
    assert r_conf["conflict"]
    assert len(r_conf["suggestions"]) >= 1

    r_empty = (
        await client.post(
            "/api/v1/search",
            json={"query": "量子纠缠时光机", "filters": {"max_price": "157.99", "exclude_categories": ["保健品"]}},
        )
    ).json()
    assert r_empty["items"] == []
    assert len(r_empty["suggestions"]) >= 2

    r_bad = await client.post("/api/v1/search", json={"query": "茶", "filters": {"unsupported_key": 1}})
    assert r_bad.status_code == 400
    assert r_bad.json()["code"] == "UNSUPPORTED_FILTER"

    r_neg = await client.post("/api/v1/search", json={"query": "茶", "filters": {"max_price": "-5.00"}})
    assert r_neg.status_code == 400
    assert r_neg.json()["code"] == "INVALID_FILTER_VALUE"

    # Re-ensure init works cleanly after DB unavailable test
    init_db_engine(get_settings().database_url)
