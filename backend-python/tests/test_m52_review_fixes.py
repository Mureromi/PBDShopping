from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory
from app.main import app, lifespan
from app.models.entities import CartItem, Inventory, Product


async def _login(client: AsyncClient, username: str, password: str, role: str = "customer") -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password, "role": role})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_cart_item(client: AsyncClient, headers: dict[str, str], product_id: int, qty: int) -> int:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=headers,
        json={"product_id": product_id, "quantity": qty},
    )
    assert prev.status_code == 200, prev.text
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=headers,
        json={"confirmation_token": prev.json()["confirmation_token"]},
    )
    assert conf.status_code == 200, conf.text
    return int(conf.json()["cart_item_id"])


async def test_m52_scenario_a1_and_a2_product_bound_retry(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "m52_a1_a2.db"
    idx_dir = tmp_path / "m52_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()
    await dispose_engine()

    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
        h_adm = await _login(client, "demo_admin", "DemoAdmin#2026", role="admin")

        sf = get_session_factory()
        async with sf() as db:
            p_a = await db.get(Product, 1075)  # 无硅油控油洗发水, ¥78.99
            p_b = await db.get(Product, 1129)  # 机械键盘, ¥78.99
            assert p_a is not None and p_b is not None
            assert int(p_a.price) == 7899 and int(p_b.price) == 7899
            assert int(p_a.merchant_id) != int(p_b.merchant_id)
            m_a, m_b = int(p_a.merchant_id), int(p_b.merchant_id)
            inv_a0 = await db.get(Inventory, 1075)
            inv_b0 = await db.get(Inventory, 1129)
            init_a, init_b = int(inv_a0.available), int(inv_b0.available)

        # --- Scenario A1: A never reached server; row ID reused for same-price B (#1129) ---
        cid_a = await _add_cart_item(client, h_a, 1075, 1)
        assert (await client.delete(f"/api/v1/cart/items/{cid_a}", headers=h_a)).status_code == 200
        # Simulate SQLite reusing the exact same CartItemID for product B (#1129)
        async with sf() as db, db.begin():
            db.add(CartItem(cart_item_id=cid_a, customer_id=1, product_id=1129, quantity=1))

        expected_a = [
            {
                "cart_item_id": cid_a,
                "product_id": 1075,
                "merchant_id": m_a,
                "quantity": 1,
                "unit_price_cents": 7899,
            }
        ]
        r_a1 = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "m52_key_a1_lost_before"},
            json={"cart_item_ids": [cid_a], "expected_total_cents": 7899, "expected_items": expected_a},
        )
        assert r_a1.status_code == 409, r_a1.text
        assert r_a1.json()["code"] == "CHECKOUT_ITEM_MISMATCH"
        assert len((await client.get("/api/v1/orders", headers=h_a)).json()) == 0
        cart_now = (await client.get("/api/v1/cart/items", headers=h_a)).json()
        assert [(i["cart_item_id"], i["product_id"], i["quantity"]) for i in cart_now["items"]] == [(cid_a, 1129, 1)]
        async with sf() as db:
            ia = await db.get(Inventory, 1075)
            ib = await db.get(Inventory, 1129)
            assert (ia.available, ia.reserved, ia.sold) == (init_a, 0, 0)
            assert (ib.available, ib.reserved, ib.sold) == (init_b, 0, 0)

        # Clean B from cart for Scenario A2
        assert (await client.delete(f"/api/v1/cart/items/{cid_a}", headers=h_a)).status_code == 200

        # --- Scenario A2: A committed on server (response lost); row ID reused for B (#1129) ---
        cid_a2 = await _add_cart_item(client, h_a, 1075, 1)
        expected_a2 = [
            {
                "cart_item_id": cid_a2,
                "product_id": 1075,
                "merchant_id": m_a,
                "quantity": 1,
                "unit_price_cents": 7899,
            }
        ]
        key_a = "m52_key_a2_orig_1075"
        r_a2 = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": key_a},
            json={"cart_item_ids": [cid_a2], "expected_total_cents": 7899, "expected_items": expected_a2},
        )
        assert r_a2.status_code == 200, r_a2.text
        order_a_no = r_a2.json()["order"]["order_no"]
        order_a_id = r_a2.json()["order"]["order_id"]

        # Simulate SQLite reusing cid_a2 for B (#1129)
        async with sf() as db, db.begin():
            db.add(CartItem(cart_item_id=cid_a2, customer_id=1, product_id=1129, quantity=1))

        # Explicit retry of A with A's expected_items MUST replay A's original order without touching B!
        r_a2_retry = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": key_a},
            json={"cart_item_ids": [cid_a2], "expected_total_cents": 7899, "expected_items": expected_a2},
        )
        assert r_a2_retry.status_code == 200, r_a2_retry.text
        assert r_a2_retry.json()["idempotent_replay"] is True
        assert r_a2_retry.json()["order"]["order_no"] == order_a_no
        cart_b_still = (await client.get("/api/v1/cart/items", headers=h_a)).json()
        assert [(i["cart_item_id"], i["product_id"]) for i in cart_b_still["items"]] == [(cid_a2, 1129)]

        # Reusing A's key with B's expected_items MUST be rejected 409 IDEMPOTENCY_KEY_REUSED
        expected_b = [
            {
                "cart_item_id": cid_a2,
                "product_id": 1129,
                "merchant_id": m_b,
                "quantity": 1,
                "unit_price_cents": 7899,
            }
        ]
        r_conflict = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": key_a},
            json={"cart_item_ids": [cid_a2], "expected_total_cents": 7899, "expected_items": expected_b},
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # Submitting B with its own fresh independent key MUST create B's order cleanly!
        r_b = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "m52_key_a2_new_1129"},
            json={"cart_item_ids": [cid_a2], "expected_total_cents": 7899, "expected_items": expected_b},
        )
        assert r_b.status_code == 200, r_b.text
        assert r_b.json()["idempotent_replay"] is False
        order_b_id = r_b.json()["order"]["order_id"]
        assert r_b.json()["order"]["order_no"] != order_a_no
        assert [i["product_id"] for i in r_b.json()["order"]["items"]] == [1129]

        # Cancel both orders and verify reconcile balanced
        assert (await client.post(f"/api/v1/orders/{order_a_id}/cancel", headers=h_a, json={})).status_code == 200
        assert (await client.post(f"/api/v1/orders/{order_b_id}/cancel", headers=h_a, json={})).status_code == 200
        rec = (await client.get("/api/v1/trade/reconcile", headers=h_adm)).json()
        assert rec["all_inventory_balanced"] is True

    await dispose_engine()
    get_settings.cache_clear()


async def test_m52_reset_isolated_rechecks_after_confirmation(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    proj = tmp_path / "sandbox_proj_m52"
    bp = proj / "backend-python"
    iso_dir = bp / "data" / "isolated"
    iso_dir.mkdir(parents=True)
    (bp / "scripts").mkdir(parents=True)
    (proj / ".local_run").mkdir(parents=True)
    shutil.copy2(repo_root / "start.sh", proj / "start.sh")
    os.chmod(proj / "start.sh", 0o755)
    shutil.copy2(repo_root / "backend-python" / "scripts" / "verify_schema.py", bp / "scripts" / "verify_schema.py")

    # Create a real migrated empty-orders project DB
    sample_db = iso_dir / "race_demo.db"
    idx_dir = tmp_path / "idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{sample_db}")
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

    reg_path = iso_dir / ".registry.json"
    reg_path.write_text(
        json.dumps({str(sample_db.resolve()): {"project_tag": "pbd_shopping_isolated_demo"}}),
        encoding="utf-8",
    )
    start_sh = str(proj / "start.sh")
    orig_bytes = sample_db.read_bytes()

    # 1) Interactive prompt -> open read-only SQLite connection DURING confirmation -> send YES -> MUST REFUSE!
    proc = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # Wait until preliminary validation finishes and prompt is emitted
    time.sleep(0.8)
    con = sqlite3.connect(sample_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        cnt = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        assert cnt == 0
        out, err = proc.communicate("YES\n", timeout=10)
    finally:
        con.close()
    assert proc.returncode != 0, f"Expected refusal when DB opened during confirm! stdout={out} stderr={err}"
    assert "REJECT:" in err
    assert sample_db.exists()
    assert sample_db.read_bytes() == orig_bytes
    assert str(sample_db.resolve()) in json.loads(reg_path.read_text(encoding="utf-8"))

    # 2) Interactive prompt -> replace file inode (swap) DURING confirmation -> send YES -> MUST REFUSE!
    proc2 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    time.sleep(0.8)
    swapped_tmp = iso_dir / "swapped_tmp.db"
    shutil.copy2(sample_db, swapped_tmp)
    os.replace(swapped_tmp, sample_db)
    out2, err2 = proc2.communicate("YES\n", timeout=10)
    assert proc2.returncode != 0, f"Expected refusal when inode changed during confirm! stdout={out2} stderr={err2}"
    assert "变化" in err2
    assert sample_db.exists()
    assert str(sample_db.resolve()) in json.loads(reg_path.read_text(encoding="utf-8"))

    # 3) Normal cancel ("NO") preserves file & registry
    proc3 = subprocess.run(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/race_demo.db"],
        cwd=proj,
        input="NO\n",
        capture_output=True,
        text=True,
    )
    assert proc3.returncode == 0
    assert sample_db.exists()
    assert str(sample_db.resolve()) in json.loads(reg_path.read_text(encoding="utf-8"))

    # 4) Stopped untouched DB confirmed with YES -> succeeds and removes file + registry entry
    proc4 = subprocess.run(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/race_demo.db"],
        cwd=proj,
        input="YES\n",
        capture_output=True,
        text=True,
    )
    assert proc4.returncode == 0, proc4.stderr
    assert not sample_db.exists()
    assert str(sample_db.resolve()) not in json.loads(reg_path.read_text(encoding="utf-8"))
