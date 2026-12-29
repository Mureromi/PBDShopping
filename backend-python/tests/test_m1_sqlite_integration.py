from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.config import BACKEND_ROOT, get_settings
from app.core.database import (
    dispose_engine,
    get_engine,
    get_session_factory,
    init_db_engine,
    run_alembic_upgrade,
)
from app.core.money import yuan_to_cents
from app.main import create_app, lifespan
from app.models.entities import Inventory, Product
from scripts.seed_data import seed_all, seed_if_empty


@pytest.fixture
async def isolated_sqlite_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run against a fresh isolated file-based SQLite DB via Alembic + auto-seed."""
    db_file = tmp_path / "nested_dir" / "pbd_integration.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    get_settings.cache_clear()
    await dispose_engine()

    app = create_app()
    async with lifespan(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, db_file, db_url

    await dispose_engine()
    get_settings.cache_clear()


async def test_cold_boot_auto_migrate_auto_seed_and_double_seed_idempotency(isolated_sqlite_env) -> None:
    client, db_file, _db_url = isolated_sqlite_env
    assert db_file.exists()

    # /ready must report ready with sqlite dialect, migration version, and FK pragma ON
    ready = await client.get("/ready", headers={"X-Trace-Id": "sq-ready-1"})
    assert ready.status_code == 200
    rbody = ready.json()
    assert rbody["status"] == "ready"
    assert rbody["dialect"] == "sqlite"
    assert rbody["foreign_keys_enabled"] is True
    assert rbody["migration_version"] != "unmigrated"
    assert rbody["trace_id"] == "sq-ready-1"

    # Auto-seeded counts: 10 categories / 200 products
    cats = (await client.get("/api/v1/catalog/categories")).json()
    assert len(cats) == 10
    assert sum(c["product_count"] for c in cats) == 200
    cat_map = {c["category_id"]: c["category_name"] for c in cats}
    assert cat_map[10990001] == "保健品"

    # Snapshot IDs & category associations before re-seeding
    engine = get_engine()
    async with engine.connect() as conn:
        before_rows = (
            await conn.execute(text("SELECT ProductID, CategoryID, MerchantID, Price FROM product ORDER BY ProductID"))
        ).fetchall()
        before_inv = int((await conn.execute(text("SELECT COUNT(*) FROM inventory"))).scalar_one())

    # Double-run seed_all() explicitly -> exact same counts, IDs, and relations
    counts_1 = await seed_all()
    counts_2 = await seed_all()
    assert counts_1 == counts_2
    assert counts_1["categories"] == 10
    assert counts_1["products"] == 200
    assert counts_1["inventory"] == 200
    assert before_inv == 200

    init_db_engine(get_settings().database_url)
    async with get_engine().connect() as conn:
        after_rows = (
            await conn.execute(text("SELECT ProductID, CategoryID, MerchantID, Price FROM product ORDER BY ProductID"))
        ).fetchall()
    assert before_rows == after_rows


async def test_all_six_money_columns_are_integer_cents_and_rounding_verified(isolated_sqlite_env) -> None:
    client, db_file, _db_url = isolated_sqlite_env

    expected_money_cols = [
        ("product", "Price"),
        ("orders", "TotalPrice"),
        ("orderitem", "Price"),
        ("customer", "Money"),
        ("payment", "amount"),
        ("payment_event", "amount"),
        ("cart_confirmation", "quoted_price"),
    ]
    conn = sqlite3.connect(str(db_file))
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert all(t == t.lower() for t in tables)

        for table, col in expected_money_cols:
            cols = {row[1]: row[2].upper() for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            assert col in cols, f"Missing column {table}.{col}"
            assert cols[col] == "INTEGER", f"Expected {table}.{col} to be INTEGER cents, got {cols[col]}"
    finally:
        conn.close()

    # Insert 19.995 yuan via yuan_to_cents -> raw DB must store integer 2000, API must return "20.00" / 20.0
    cents_val = yuan_to_cents("19.995")
    assert cents_val == 2000
    session_factory = get_session_factory()
    async with session_factory() as db, db.begin():
        db.add(
            Product(
                product_id=9901,
                category_id=1005000,
                merchant_id=1,
                product_name="分币舍入验收杯",
                description="19.995元舍入验收",
                price=cents_val,
                is_active=True,
                version=1,
            )
        )
        await db.flush()
        db.add(Inventory(product_id=9901, available=3, reserved=0))

    conn = sqlite3.connect(str(db_file))
    try:
        raw_price = conn.execute("SELECT Price, typeof(Price) FROM product WHERE ProductID = 9901").fetchone()
        assert raw_price == (2000, "integer")
    finally:
        conn.close()

    v1_detail = (await client.get("/api/v1/catalog/products/9901")).json()
    assert v1_detail["price"] == "20.00"
    compat_detail = (await client.get("/api/merchant/product/detail/9901")).json()
    assert compat_detail["price"] == 20.0
    v1_list = (await client.get("/api/v1/catalog/categories/1005000/products")).json()
    matched = [p for p in v1_list if p["product_id"] == 9901]
    assert len(matched) == 1 and matched[0]["price"] == "20.00"


async def test_foreign_key_and_check_constraints_enforced(isolated_sqlite_env) -> None:
    _client, _db_file, _db_url = isolated_sqlite_env
    session_factory = get_session_factory()

    # Invalid CategoryID FK must fail
    with pytest.raises(IntegrityError):
        async with session_factory() as db, db.begin():
            await db.execute(
                text(
                    "INSERT INTO product (ProductID, CategoryID, MerchantID, ProductName, Description, Price, IsActive, Version) "
                    "VALUES (99991, 99999999, 1, '非法分类', '', 100, 1, 1)"
                )
            )

    # Invalid inventory.product_id FK must fail
    with pytest.raises(IntegrityError):
        async with session_factory() as db, db.begin():
            await db.execute(text("INSERT INTO inventory (product_id, available, reserved) VALUES (99999999, 5, 0)"))

    # Negative available stock CHECK constraint must fail
    with pytest.raises(IntegrityError):
        async with session_factory() as db, db.begin():
            await db.execute(text("UPDATE inventory SET available = -1 WHERE product_id = 101"))


async def test_restart_persistence_across_different_working_directory(tmp_path: Path) -> None:
    db_file = (tmp_path / "persist_test.db").resolve()
    db_url = f"sqlite+aiosqlite:///{db_file}"

    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["AUTO_MIGRATE"] = "true"
    env["AUTO_SEED_DEMO"] = "true"
    env["PYTHONPATH"] = str(BACKEND_ROOT)

    # Boot #1 from /tmp -> migrate + seed + edit product #101
    script_1 = """
import asyncio
from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine, run_alembic_upgrade
from scripts.seed_data import seed_if_empty
from app.models.entities import Product

async def main():
    s = get_settings()
    await asyncio.to_thread(run_alembic_upgrade, s.database_url, 'head')
    init_db_engine(s.database_url)
    await seed_if_empty()
    async with get_session_factory()() as db, db.begin():
        p = await db.get(Product, 101)
        p.product_name = '跨目录重启持久化验证杯'
        p.price = 13599
    print(str(s.sqlite_path))
    await dispose_engine()

asyncio.run(main())
"""
    out_1 = subprocess.check_output([sys.executable, "-c", script_1], cwd="/tmp", env=env, text=True).strip()
    assert Path(out_1.splitlines()[-1]) == db_file

    # Boot #2 from / -> seed_if_empty must skip overwrite, modification must persist!
    script_2 = """
import asyncio, json
from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine, run_alembic_upgrade
from scripts.seed_data import seed_if_empty
from app.models.entities import Product

async def main():
    s = get_settings()
    await asyncio.to_thread(run_alembic_upgrade, s.database_url, 'head')
    init_db_engine(s.database_url)
    skipped = await seed_if_empty()
    async with get_session_factory()() as db:
        p = await db.get(Product, 101)
        print(json.dumps({'path': str(s.sqlite_path), 'skipped': skipped is None, 'name': p.product_name, 'price': p.price}, ensure_ascii=False))
    await dispose_engine()

asyncio.run(main())
"""
    out_2 = subprocess.check_output([sys.executable, "-c", script_2], cwd="/", env=env, text=True).strip()
    # Grab last JSON line (in case Alembic prints info lines)
    import json

    payload = json.loads(out_2.splitlines()[-1])
    assert Path(payload["path"]) == db_file
    assert payload["skipped"] is True
    assert payload["name"] == "跨目录重启持久化验证杯"
    assert payload["price"] == 13599


def test_invalid_sqlite_path_fails_loudly_without_switching_db(tmp_path: Path) -> None:
    # Create a regular file where parent directory is expected -> mkdir/SQLite must fail loudly!
    blocker_file = tmp_path / "not_a_dir"
    blocker_file.write_text("blocker", encoding="utf-8")
    bad_url = f"sqlite+aiosqlite:///{blocker_file}/cannot_create.db"
    with pytest.raises((OSError, FileExistsError, NotADirectoryError)):
        run_alembic_upgrade(bad_url, "head")


async def test_sqlite_search_diff_and_health_category_lookup(isolated_sqlite_env) -> None:
    client, _db_file, _db_url = isolated_sqlite_env

    # Description-only query "防漏硅胶圈": v1 hits #103, legacy LIKE returns []
    legacy = await client.get("/api/merchant/product/search", params={"keyword": "防漏硅胶圈"})
    assert legacy.status_code == 200 and legacy.json() == []

    v1 = (await client.post("/api/v1/search", json={"query": "防漏硅胶圈", "mode": "keyword"})).json()
    assert v1["mode"] == "keyword"
    assert v1["total"] == 1
    assert v1["items"][0]["product_id"] == 103
    assert v1["items"][0]["in_stock"] is False

    # Search a real 保健品 product and confirm category consistency
    hit = (await client.post("/api/v1/search", json={"query": "草本茶多酚", "mode": "keyword"})).json()
    assert hit["total"] >= 1
    first = hit["items"][0]
    assert first["product_id"] == 201
    assert first["category_id"] == 10990001
    detail = (await client.get(f"/api/v1/catalog/products/{first['product_id']}")).json()
    assert detail["product_id"] == 201
    assert detail["category_id"] == 10990001
    assert detail["price"] == "158.00"
    assert detail["price"] == first["price"]

    # Confirm seed_if_empty skips when DB already has products
    assert await seed_if_empty() is None
