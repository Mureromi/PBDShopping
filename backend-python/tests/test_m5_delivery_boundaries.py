from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.database import dispose_engine
from app.main import app, lifespan
from scripts.verify_schema import verify_sqlite_db


async def _login(client: AsyncClient, username: str, password: str, role: str | None = None) -> dict[str, str]:
    payload = {"username": username, "password": password}
    if role:
        payload["role"] = role
    r = await client.post("/api/v1/auth/login", json=payload)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_backend_mock_pay_and_admin_reconcile_rbac_boundaries(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "m5_rbac.db"
    idx_dir = tmp_path / "m5_rbac_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()
    await dispose_engine()

    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Unauthenticated calls must all fail 401
        assert (await client.get("/api/v1/orders")).status_code == 401
        assert (await client.post("/api/v1/orders/1/pay/mock", json={})).status_code == 401
        assert (await client.get("/api/v1/trade/reconcile")).status_code == 401
        assert (await client.post("/api/v1/trade/reconcile/close-expired")).status_code == 401

        h_buyer = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
        h_merchant = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
        h_admin = await _login(client, "demo_admin", "DemoAdmin#2026", "admin")

        # Customer forbidden from admin reconcile endpoints
        assert (await client.get("/api/v1/trade/reconcile", headers=h_buyer)).status_code == 403
        assert (await client.post("/api/v1/trade/reconcile/close-expired", headers=h_buyer)).status_code == 403

        # Merchant forbidden from customer mock pay and admin reconcile endpoints
        assert (await client.post("/api/v1/orders/1/pay/mock", headers=h_merchant, json={})).status_code == 403
        assert (await client.get("/api/v1/trade/reconcile", headers=h_merchant)).status_code == 403
        assert (await client.post("/api/v1/trade/reconcile/close-expired", headers=h_merchant)).status_code == 403

        # Admin allowed on reconcile endpoints
        r_rec = await client.get("/api/v1/trade/reconcile", headers=h_admin)
        assert r_rec.status_code == 200
        assert r_rec.json()["all_inventory_balanced"] is True

    await dispose_engine()
    get_settings.cache_clear()


async def test_verify_schema_passes_and_fails_loudly_on_missing_index_or_column(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "m5_schema.db"
    idx_dir = tmp_path / "m5_schema_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()
    await dispose_engine()

    async with lifespan(app):
        pass
    await dispose_engine()
    get_settings.cache_clear()

    ok_res = verify_sqlite_db(db_path)
    assert ok_res["ok"] is True, ok_res["errors"]
    from scripts.verify_schema import EXPECTED_REVISION

    assert ok_res["revision"] == EXPECTED_REVISION
    assert ok_res["cartitem_has_item_token"] is True
    assert ok_res["idempotency_has_payload"] is True
    assert ok_res["counts"]["productcategory"] == 10
    assert ok_res["counts"]["product"] == 200
    assert ok_res["counts"]["inventory"] == 200
    assert ok_res["inventory_has_sold"] is True
    assert ok_res["orders_has_OrderNo"] is True
    assert len(ok_res["orders_order_no_unique_indexes"]) >= 1

    # Negative check 1: recreate orders table without UNIQUE index/constraint on OrderNo
    bad_idx_db = tmp_path / "bad_idx.db"
    shutil.copy2(db_path, bad_idx_db)
    con = sqlite3.connect(str(bad_idx_db))
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("CREATE TABLE orders_no_uq AS SELECT * FROM orders")
    con.execute("DROP TABLE orders")
    con.execute("ALTER TABLE orders_no_uq RENAME TO orders")
    con.commit()
    con.close()
    res_bad_idx = verify_sqlite_db(bad_idx_db)
    assert res_bad_idx["ok"] is False
    assert any("UNIQUE index on orders(OrderNo)" in e for e in res_bad_idx["errors"])

    # Negative check 2: wrong product count fails loudly
    bad_col_db = tmp_path / "bad_col.db"
    shutil.copy2(db_path, bad_col_db)
    con = sqlite3.connect(str(bad_col_db))
    con.execute("DELETE FROM product WHERE ProductID = 101")
    con.commit()
    con.close()
    res_bad_cnt = verify_sqlite_db(bad_col_db)
    assert res_bad_cnt["ok"] is False
    assert any("product count=199" in e for e in res_bad_cnt["errors"])

    # Negative check 2: missing database file fails loudly
    res_missing = verify_sqlite_db(tmp_path / "does_not_exist.db")
    assert res_missing["ok"] is False
    assert res_missing["exists"] is False
