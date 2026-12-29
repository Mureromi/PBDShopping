from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import dispose_engine, get_engine, init_db_engine
from app.main import create_app


@pytest.fixture
async def mysql_client():
    settings = get_settings()
    if settings.is_sqlite:
        pytest.skip("MySQL integration tests require mysql+asyncmy DATABASE_URL")

    init_db_engine(settings.database_url, settings.db_echo)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    await dispose_engine()


async def test_mysql_ready_and_schema(mysql_client: AsyncClient) -> None:
    ready = await mysql_client.get("/ready", headers={"X-Trace-Id": "mysql-ready-1"})
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["dialect"] == "mysql"
    assert body["trace_id"] == "mysql-ready-1"

    engine = get_engine()
    async with engine.connect() as conn:
        tables = {row[0] for row in (await conn.execute(text("SHOW TABLES"))).fetchall()}
        assert all(t == t.lower() for t in tables)
        assert {"product", "productcategory", "productimage", "inventory", "product_spec"}.issubset(tables)

        col_type = (
            await conn.execute(
                text(
                    "SELECT COLUMN_TYPE FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'product' AND COLUMN_NAME = 'Price'"
                )
            )
        ).scalar_one()
        assert col_type.lower() == "decimal(12,2)"


async def test_mysql_10_categories_and_200_seeded_products(mysql_client: AsyncClient) -> None:
    res = await mysql_client.get("/api/v1/catalog/categories")
    assert res.status_code == 200
    cats = res.json()
    assert len(cats) == 10
    total = sum(c["product_count"] for c in cats)
    assert total == 200

    cat_map = {c["category_id"]: c["category_name"] for c in cats}
    assert cat_map[1005000] == "居家"
    assert cat_map[10990001] == "保健品"


async def test_mysql_compat_and_v1_contracts(mysql_client: AsyncClient) -> None:
    # Compat category array
    cat_res = await mysql_client.get("/api/merchant/product/category/10990001")
    assert cat_res.status_code == 200
    items = cat_res.json()
    assert isinstance(items, list) and len(items) == 22

    # Missing image item 102
    d102 = await mysql_client.get("/api/merchant/product/detail/102")
    assert d102.status_code == 200
    assert d102.json()["images"] == []

    # Exact decimal prices on boundary items 104 (200.00) and 105 (200.01)
    v104 = (await mysql_client.get("/api/v1/catalog/products/104")).json()
    v105 = (await mysql_client.get("/api/v1/catalog/products/105")).json()
    assert v104["price"] == "200.00"
    assert v105["price"] == "200.01"

    # Zero stock item 103
    v103 = (await mysql_client.get("/api/v1/catalog/products/103")).json()
    assert v103["available"] == 0
    assert v103["in_stock"] is False

    # Missing product returns 404 unified error body
    miss = await mysql_client.get("/api/v1/catalog/products/999999")
    assert miss.status_code == 404
    assert miss.json()["code"] == "NOT_FOUND"
    assert "trace_id" in miss.json()


async def test_mysql_description_only_search_diff_and_filter_rejection(mysql_client: AsyncClient) -> None:
    # Legacy server name-only LIKE returns [] for description-only keyword
    legacy = await mysql_client.get("/api/merchant/product/search", params={"keyword": "防漏硅胶圈"})
    assert legacy.status_code == 200
    assert legacy.json() == []

    # New v1 keyword search finds product 103 by description
    v1 = await mysql_client.post("/api/v1/search", json={"query": "防漏硅胶圈"})
    assert v1.status_code == 200
    body = v1.json()
    assert body["mode"] == "keyword"
    assert any(item["product_id"] == 103 for item in body["items"])

    # Search for 保健品 finds items from category 10990001
    health = (await mysql_client.post("/api/v1/search", json={"query": "保健品"})).json()
    assert health["total"] >= 22

    # Unimplemented filter strictly rejected
    bad = await mysql_client.post("/api/v1/search", json={"query": "茶", "filters": {"max_price": "200.00"}})
    assert bad.status_code == 400
    assert bad.json()["code"] == "UNSUPPORTED_FILTER"
