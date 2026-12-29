from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.database import (
    create_all_tables,
    dispose_engine,
    get_session_factory,
    init_db_engine,
)
from app.core.money import (
    cents_to_yuan_decimal,
    cents_to_yuan_float,
    cents_to_yuan_str,
    format_money,
    to_decimal,
    yuan_to_cents,
)
from app.main import create_app
from app.models.entities import (
    Inventory,
    Merchant,
    Product,
    ProductCategory,
    ProductImage,
    ProductSpec,
)


def test_decimal_rounding_and_integer_cents_round_half_up() -> None:
    assert to_decimal("0.1") + to_decimal("0.2") == Decimal("0.30")
    assert format_money("200.005") == "200.01"
    assert format_money("200.004") == "200.00"
    assert format_money("129.1") == "129.10"
    # Key PM recheck requirement: 19.995 yuan -> 2000 cents -> 20.00 yuan
    assert yuan_to_cents("19.995") == 2000
    assert yuan_to_cents(Decimal("19.995")) == 2000
    assert yuan_to_cents("19.994") == 1999
    assert cents_to_yuan_decimal(2000) == Decimal("20.00")
    assert cents_to_yuan_str(2000) == "20.00"
    assert cents_to_yuan_float(2000) == 20.0


@pytest.fixture
async def sqlite_client(tmp_path):
    """Explicit isolated SQLite unit-test DB with integer cents."""
    db_file = tmp_path / "unit_test.db"
    init_db_engine(f"sqlite+aiosqlite:///{db_file}")
    await create_all_tables()

    session_factory = get_session_factory()
    async with session_factory() as db, db.begin():
        # Stamp alembic_version so /ready reports ready
        await db.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"))
        await db.execute(text("DELETE FROM alembic_version"))
        await db.execute(text("INSERT INTO alembic_version (version_num) VALUES ('unit_test_head')"))
        db.add(Merchant(merchant_id=1, merchant_name="测试茶馆", password="hashed_dummy_value"))
        db.add(ProductCategory(category_id=1005000, category_name="居家", description="居家茶具"))
        db.add(ProductCategory(category_id=10990001, category_name="保健品", description="保健品演示"))
        db.add(ProductCategory(category_id=19999999, category_name="杂项", description="空分类"))
        await db.flush()

        db.add(
            Product(
                product_id=101,
                category_id=1005000,
                merchant_id=1,
                product_name="便携茶水分离杯 350mL",
                description="316不锈钢内胆，防漏杯盖，可放通勤背包。",
                price=yuan_to_cents("129.00"),
                is_active=True,
                version=1,
            )
        )
        db.add(
            Product(
                product_id=102,
                category_id=1005000,
                merchant_id=1,
                product_name="竹木公道杯 300mL",
                description="无图演示商品。",
                price=yuan_to_cents("68.50"),
                is_active=True,
                version=1,
            )
        )
        db.add(
            Product(
                product_id=103,
                category_id=1005000,
                merchant_id=1,
                product_name="轻量焖茶壶 500mL",
                description="双层真空结构搭配高硼硅防漏硅胶圈，外出滴水不漏。",
                price=yuan_to_cents("189.00"),
                is_active=True,
                version=1,
            )
        )
        db.add(
            Product(
                product_id=201,
                category_id=10990001,
                merchant_id=1,
                product_name="草本茶多酚营养胶囊礼盒",
                description="长辈日常养护。",
                price=yuan_to_cents("158.00"),
                is_active=True,
                version=1,
            )
        )
        db.add(
            Product(
                product_id=901,
                category_id=1005000,
                merchant_id=1,
                product_name="舍入边界测试商品",
                description="验证 19.995 元入库为 2000 分，返回 20.00 元。",
                price=yuan_to_cents("19.995"),
                is_active=True,
                version=1,
            )
        )
        await db.flush()

        db.add(Inventory(product_id=101, available=25, reserved=0))
        db.add(Inventory(product_id=102, available=15, reserved=0))
        db.add(Inventory(product_id=103, available=0, reserved=0))
        db.add(Inventory(product_id=201, available=10, reserved=0))
        db.add(Inventory(product_id=901, available=5, reserved=0))
        db.add(ProductImage(product_id=101, image="/static/images/product_101.svg"))
        db.add(
            ProductSpec(
                product_id=101, spec_key="容量", spec_value="350 mL", verified=True, source_note="铭牌"
            )
        )

    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client

    await dispose_engine()


async def test_health_ready_and_trace_id_propagation(sqlite_client: AsyncClient) -> None:
    res = await sqlite_client.get("/health", headers={"X-Trace-Id": "trace-m1-001"})
    assert res.status_code == 200
    assert res.headers["x-trace-id"] == "trace-m1-001"
    body = res.json()
    assert body["status"] == "ok"
    assert body["trace_id"] == "trace-m1-001"

    ready = await sqlite_client.get("/ready", headers={"X-Trace-Id": "trace-ready-1"})
    assert ready.status_code == 200
    rbody = ready.json()
    assert rbody["status"] == "ready"
    assert rbody["dialect"] == "sqlite"
    assert rbody["foreign_keys_enabled"] is True


async def test_compat_catalog_contracts_and_rounding_boundary(sqlite_client: AsyncClient) -> None:
    # Category normal list -> top-level array
    res = await sqlite_client.get("/api/merchant/product/category/1005000")
    assert res.status_code == 200
    items = res.json()
    assert isinstance(items, list) and len(items) == 4
    first = items[0]
    assert first["productId"] == 101
    assert first["categoryId"] == 1005000
    assert first["categoryName"] == "居家"
    assert first["productName"] == "便携茶水分离杯 350mL"
    assert first["price"] == 129.0
    assert first["images"] == ["/static/images/product_101.svg"]

    # Missing image returns []
    assert items[1]["productId"] == 102
    assert items[1]["images"] == []

    # 19.995 rounded to 2000 cents -> 20.0 in legacy numeric field and "20.00" in v1 string field
    assert items[3]["productId"] == 901
    assert items[3]["price"] == 20.0
    v901 = (await sqlite_client.get("/api/v1/catalog/products/901")).json()
    assert v901["price"] == "20.00"

    # Empty category -> []
    empty_res = await sqlite_client.get("/api/merchant/product/category/19999999")
    assert empty_res.status_code == 200
    assert empty_res.json() == []

    # Detail missing -> 404 unified error body (diff vs legacy RuntimeException)
    missing_res = await sqlite_client.get("/api/merchant/product/detail/999999", headers={"X-Trace-Id": "t-404"})
    assert missing_res.status_code == 404
    err = missing_res.json()
    assert err["code"] == "NOT_FOUND"
    assert err["message"]
    assert err["trace_id"] == "t-404"


async def test_v1_catalog_and_zero_stock(sqlite_client: AsyncClient) -> None:
    cats = (await sqlite_client.get("/api/v1/catalog/categories")).json()
    assert any(c["category_id"] == 10990001 and c["category_name"] == "保健品" for c in cats)

    d103 = await sqlite_client.get("/api/v1/catalog/products/103")
    assert d103.status_code == 200
    body = d103.json()
    assert body["price"] == "189.00"
    assert body["available"] == 0
    assert body["in_stock"] is False

    d101 = (await sqlite_client.get("/api/v1/catalog/products/101")).json()
    assert d101["price"] == "129.00"
    assert d101["in_stock"] is True
    assert d101["specs"][0]["key"] == "容量"

    miss = await sqlite_client.get("/api/v1/catalog/products/888888")
    assert miss.status_code == 404
    assert {"code", "message", "trace_id"}.issubset(miss.json().keys())


async def test_search_description_only_diff_and_filter_rejection(sqlite_client: AsyncClient) -> None:
    legacy_res = await sqlite_client.get("/api/merchant/product/search", params={"keyword": "防漏硅胶圈"})
    assert legacy_res.status_code == 200
    assert legacy_res.json() == []

    v1_res = await sqlite_client.post(
        "/api/v1/search",
        json={"query": "防漏硅胶圈", "mode": "keyword"},
        headers={"X-Trace-Id": "t-search-desc"},
    )
    assert v1_res.status_code == 200
    body = v1_res.json()
    assert body["mode"] == "keyword"
    assert body["trace_id"] == "t-search-desc"
    assert body["total"] == 1
    assert body["items"][0]["product_id"] == 103
    assert body["items"][0]["price"] == "189.00"
    assert body["items"][0]["in_stock"] is False
    assert body["items"][0]["evidence"][0]["field"] == "description"

    bad_filter = await sqlite_client.post(
        "/api/v1/search",
        json={"query": "茶", "filters": {"unknown_filter_xyz": "abc"}},
    )
    assert bad_filter.status_code == 400
    assert bad_filter.json()["code"] == "UNSUPPORTED_FILTER"

    extra = await sqlite_client.post("/api/v1/search", json={"query": "茶", "unknown_field": 1})
    assert extra.status_code == 422
    assert extra.json()["code"] == "VALIDATION_ERROR"


async def test_ready_fails_503_when_db_unmigrated(tmp_path) -> None:
    await dispose_engine()
    empty_db = tmp_path / "unmigrated.db"
    init_db_engine(f"sqlite+aiosqlite:///{empty_db}")
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        res = await client.get("/ready", headers={"X-Trace-Id": "t-ready-unmigrated"})
        assert res.status_code == 503
        body = res.json()
        assert body["code"] == "DATABASE_UNAVAILABLE"
        assert body["trace_id"] == "t-ready-unmigrated"
        assert body["details"]["dialect"] == "sqlite"
    await dispose_engine()
