from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory
from app.main import create_app, lifespan
from app.models.entities import Inventory, Product
from app.modules.search.service import search_engine


@pytest.fixture
async def iso_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "m2_closeout.db"
    idx_dir = tmp_path / "m2_closeout_idx"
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
            yield client, db_file

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    await dispose_engine()
    get_settings.cache_clear()


async def test_paired_tea_vs_keyboard_switch_and_clarification(iso_client) -> None:
    client, _ = iso_client

    for mode in ("hybrid", "bm25", "vector"):
        r_tea = (
            await client.post(
                "/api/v1/search",
                json={"query": "找 160 元以内、有货的茶，不要保健品", "mode": mode},
            )
        ).json()
        # No mechanical keyboard switch items returned for tea queries
        assert all("茶轴" not in it["name"] and it["category_id"] != 1043000 for it in r_tea["items"]), (
            f"{mode} leaked tea-switch keyboard for tea query: {[i['name'] for i in r_tea['items']]}"
        )
        assert r_tea["clarification_hint"] is not None

        # Searching explicitly for 茶轴键盘 MUST still find the keyboard
        r_kb = (await client.post("/api/v1/search", json={"query": "茶轴键盘", "mode": mode})).json()
        assert any("茶轴" in it["name"] for it in r_kb["items"]), f"{mode} missed 茶轴键盘"


async def test_exclude_health_no_personal_care_herbal_false_positive(iso_client) -> None:
    client, _ = iso_client

    for mode in ("hybrid", "bm25", "vector"):
        # Unanswerable once 保健品 is excluded: personal care with "清淡草本香气" must NOT be returned as 茶多酚
        r_excl = (
            await client.post(
                "/api/v1/search",
                json={"query": "排除保健品 草本茶多酚", "mode": mode},
            )
        ).json()
        assert r_excl["items"] == [], f"{mode} leaked false positives: {[i['product_id'] for i in r_excl['items']]}"

        # Unanswerable under 157.99 budget
        r_15799 = (
            await client.post(
                "/api/v1/search",
                json={"query": "157.99元以内的草本茶多酚", "mode": mode},
            )
        ).json()
        assert r_15799["items"] == [], f"{mode} leaked under 157.99: {[i['product_id'] for i in r_15799['items']]}"

        # Below 200 thermos cup must NOT leak non-thermos teapots/cups
        r_thermos = (
            await client.post(
                "/api/v1/search",
                json={"query": "低于200元的保温杯", "mode": mode},
            )
        ).json()
        assert r_thermos["items"] == [], f"{mode} leaked for <200 保温杯: {[i['product_id'] for i in r_thermos['items']]}"

        # Inclusive <= 200 thermos cup MUST return #104
        r_thermos_incl = (
            await client.post(
                "/api/v1/search",
                json={"query": "不超过200元的保温杯", "mode": mode},
            )
        ).json()
        assert any(i["product_id"] == 104 for i in r_thermos_incl["items"]), f"{mode} missed #104"

        # In-stock 西洋参枸杞元气礼盒 (real #203 is zero stock) must NOT leak unrelated gift boxes
        r_ginseng = (
            await client.post(
                "/api/v1/search",
                json={"query": "有货的西洋参枸杞元气礼盒", "mode": mode},
            )
        ).json()
        assert r_ginseng["items"] == [], f"{mode} leaked for 西洋参: {[i['product_id'] for i in r_ginseng['items']]}"


async def test_degradation_matrix_and_stale_index_across_modes(iso_client) -> None:
    client, db_file = iso_client
    sf = get_session_factory()

    # Mutate live SQLite AFTER index build (price up, zero stock, delist)
    async with sf() as db, db.begin():
        await db.execute(update(Product).where(Product.product_id == 101).values(price=25000))
        await db.execute(update(Inventory).where(Inventory.product_id == 301).values(available=0))
        await db.execute(update(Product).where(Product.product_id == 302).values(is_active=False))

    queries = [
        ("找 160 元以内、有货的茶，不要保健品", {"max_price": "160.00", "in_stock_only": True, "exclude_categories": ["保健品"]}),
        ("便携茶水分离杯", {"max_price": "200.00"}),
        ("武夷山正山小种红茶礼盒", {"in_stock_only": True}),
        ("苏州碧螺春明前新茶", {}),
    ]

    # Scenario A: vector index unavailable -> bm25_fallback
    search_engine.force_vector_unavailable = True
    search_engine.force_bm25_unavailable = False
    for q, flt in queries:
        res = (await client.post("/api/v1/search", json={"query": q, "mode": "auto", "filters": flt})).json()
        assert res["mode"] == "bm25_fallback"
        for it in res["items"]:
            assert it["product_id"] != 302
            if flt.get("in_stock_only"):
                assert it["in_stock"] and it["available"] > 0 and it["product_id"] != 301
            if flt.get("max_price") == "200.00":
                assert it["product_id"] != 101 and float(it["price"]) <= 200.00
            if flt.get("max_price") == "160.00":
                assert float(it["price"]) <= 160.00 and it["category_id"] != 10990001
                assert "茶轴" not in it["name"]

    # Scenario B: both BM25 & vector unavailable -> db_fallback
    search_engine.force_bm25_unavailable = True
    for q, flt in queries:
        res = (await client.post("/api/v1/search", json={"query": q, "mode": "auto", "filters": flt})).json()
        assert res["mode"] == "db_fallback"
        for it in res["items"]:
            assert it["product_id"] != 302
            if flt.get("in_stock_only"):
                assert it["in_stock"] and it["available"] > 0 and it["product_id"] != 301
            if flt.get("max_price") == "200.00":
                assert it["product_id"] != 101 and float(it["price"]) <= 200.00
            if flt.get("max_price") == "160.00":
                assert float(it["price"]) <= 160.00 and it["category_id"] != 10990001
                assert "茶轴" not in it["name"]

    # Scenario C: database unavailable (unmigrated/empty DB) -> /ready returns 503 with DATABASE_UNAVAILABLE
    from app.core.database import init_db_engine
    await dispose_engine()
    missing_db = db_file.parent / "unmigrated_outage.db"
    init_db_engine(f"sqlite+aiosqlite:///{missing_db}")
    r_ready = await client.get("/ready")
    assert r_ready.status_code == 503
    assert r_ready.json()["code"] == "DATABASE_UNAVAILABLE"
