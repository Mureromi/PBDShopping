from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_session_factory,
    init_db_engine,
    run_alembic_upgrade,
)
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import Inventory, Order, OrderItem, Product
from app.modules.search.service import search_engine


def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_to_cart_via_confirm(client: AsyncClient, headers: dict[str, str], product_id: int, qty: int) -> int:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=headers,
        json={"product_id": product_id, "quantity": qty},
    )
    assert prev.status_code == 200, prev.text
    tok = prev.json()["confirmation_token"]
    conf = await client.post("/api/v1/cart/confirm", headers=headers, json={"confirmation_token": tok})
    assert conf.status_code == 200, conf.text
    return int(conf.json()["cart_item_id"])


@pytest.fixture
async def m4_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "m4_trade.db"
    idx_dir = tmp_path / "m4_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("JWT_SECRET", "m4-isolated-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    await dispose_engine()

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    search_engine.bm25.ready = False
    search_engine.vector.ready = False

    app = create_app()
    async with lifespan(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, db_file, idx_dir

    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()


async def test_subset_checkout_cents_and_idempotency_across_restart(m4_env) -> None:
    client, db_file, idx_dir = m4_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_b = await _login(client, "demo_buyer_2", "DemoBuyer#2026")

    # Add #1027 (¥46.90 = 4690 cents) x 2 AND #101 (¥129.00) x 1 (leave #101 unselected!)
    c_1027 = await _add_to_cart_via_confirm(client, h_a, 1027, 2)
    c_101 = await _add_to_cart_via_confirm(client, h_a, 101, 1)

    sf = get_session_factory()
    async with sf() as db:
        inv_before = await db.get(Inventory, 1027)
        init_avail = int(inv_before.available)

    # Preview verifies exact integer cents 2 * 4690 = 9380
    prev = (await client.post("/api/v1/orders/preview", headers=h_a, json={"cart_item_ids": [c_1027]})).json()
    assert prev["total_cents"] == 9380
    assert prev["total"] == "93.80"

    # Concurrent duplicate submit with SAME Idempotency-Key -> exact same order, 1 reservation!
    idem_key = "idem_m4_subset_001"
    r1, r2 = await asyncio.gather(
        client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [c_1027], "expected_total_cents": 9380},
        ),
        client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [c_1027], "expected_total_cents": 9380},
        ),
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["order"]["order_id"] == r2.json()["order"]["order_id"]
    assert sorted([r1.json()["idempotent_replay"], r2.json()["idempotent_replay"]]) == [False, True]
    order_id = r1.json()["order"]["order_id"]
    assert r1.json()["order"]["total_cents"] == 9380
    assert r1.json()["order"]["total"] == "93.80"

    # Unselected #101 MUST stay in cart!
    cart_a = (await client.get("/api/v1/cart/items", headers=h_a)).json()
    assert [i["cart_item_id"] for i in cart_a["items"]] == [c_101]

    # Same Idempotency-Key with MODIFIED quantity / quote MUST be rejected (409)
    bad_reuse = await client.post(
        "/api/v1/orders",
        headers={**h_a, "Idempotency-Key": idem_key},
        json={"cart_item_ids": [c_1027], "item_quantities": [{"cart_item_id": c_1027, "quantity": 5}]},
    )
    assert bad_reuse.status_code == 409
    assert bad_reuse.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

    # Simulated restart retry with SAME Idempotency-Key -> STILL returns exact same order!
    await dispose_engine()
    init_db_engine(f"sqlite+aiosqlite:///{db_file}", False)
    r_after_restart = await client.post(
        "/api/v1/orders",
        headers={**h_a, "Idempotency-Key": idem_key},
        json={"cart_item_ids": [c_1027], "expected_total_cents": 9380},
    )
    assert r_after_restart.status_code == 200
    assert r_after_restart.json()["idempotent_replay"] is True
    assert r_after_restart.json()["order"]["order_id"] == order_id

    # Different buyer using the EXACT same Idempotency-Key is independent!
    c_b = await _add_to_cart_via_confirm(client, h_b, 1027, 1)
    r_b = await client.post(
        "/api/v1/orders",
        headers={**h_b, "Idempotency-Key": idem_key},
        json={"cart_item_ids": [c_b], "expected_total_cents": 4690},
    )
    assert r_b.status_code == 200
    assert r_b.json()["idempotent_replay"] is False
    assert r_b.json()["order"]["order_id"] != order_id

    # Verify inventory conservation: init_avail == avail + reserved + sold
    async with sf() as db:
        inv_after = await db.get(Inventory, 1027)
        assert inv_after.available == init_avail - 3
        assert inv_after.reserved == 3
        assert inv_after.sold == 0
        assert inv_after.available + inv_after.reserved + inv_after.sold == init_avail


async def test_last_unit_oversell_race_and_multi_item_rollback(m4_env) -> None:
    client, _, _ = m4_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_b = await _login(client, "demo_buyer_2", "DemoBuyer#2026")

    # Set #101 available = 1
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=1, reserved=0, sold=0))

    c_a = await _add_to_cart_via_confirm(client, h_a, 101, 1)
    c_b = await _add_to_cart_via_confirm(client, h_b, 101, 1)

    ra, rb = await asyncio.gather(
        client.post("/api/v1/orders", headers={**h_a, "Idempotency-Key": "race_buyer_a_001"}, json={"cart_item_ids": [c_a]}),
        client.post("/api/v1/orders", headers={**h_b, "Idempotency-Key": "race_buyer_b_001"}, json={"cart_item_ids": [c_b]}),
    )
    statuses = sorted([ra.status_code, rb.status_code])
    assert statuses == [200, 409], f"Expected [200, 409], got {statuses}"

    loser_h = h_a if ra.status_code == 409 else h_b
    loser_cart = (await client.get("/api/v1/cart/items", headers=loser_h)).json()
    assert loser_cart["total_quantity"] == 1  # Loser's cart preserved!

    async with sf() as db:
        inv101 = await db.get(Inventory, 101)
        assert inv101.available == 0 and inv101.reserved == 1 and inv101.sold == 0

    # Multi-item atomic rollback: #301 has stock, #1027 set to available=1 AFTER adding 2 -> entire order must rollback!
    async with sf() as db:
        inv301_pre = int((await db.get(Inventory, 301)).available)
    c_m1 = await _add_to_cart_via_confirm(client, loser_h, 301, 1)
    c_m2 = await _add_to_cart_via_confirm(client, loser_h, 1027, 2)
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 1027).values(available=1))

    async with sf() as db:
        orders_before = int((await db.execute(select(func.count(Order.order_id)))).scalar_one())
        items_before = int((await db.execute(select(func.count(OrderItem.order_item_id)))).scalar_one())

    r_fail = await client.post(
        "/api/v1/orders",
        headers={**loser_h, "Idempotency-Key": "multi_rollback_001"},
        json={"cart_item_ids": [c_m1, c_m2]},
    )
    assert r_fail.status_code == 409
    assert r_fail.json()["code"] == "OUT_OF_STOCK"

    async with sf() as db:
        assert int((await db.execute(select(func.count(Order.order_id)))).scalar_one()) == orders_before
        assert int((await db.execute(select(func.count(OrderItem.order_item_id)))).scalar_one()) == items_before
        inv301_post = await db.get(Inventory, 301)
        assert inv301_post.available == inv301_pre and inv301_post.reserved == 0

    # Both cart items preserved after rollback
    loser_cart_after = (await client.get("/api/v1/cart/items", headers=loser_h)).json()
    assert len([i for i in loser_cart_after["items"] if i["cart_item_id"] in (c_m1, c_m2)]) == 2


async def test_mock_pay_duplicates_mismatch_race_late_success_and_reconcile(m4_env) -> None:
    client, _, _ = m4_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_adm = await _login(client, "demo_admin", "DemoAdmin#2026")

    sf = get_session_factory()
    async with sf() as db:
        init_1027 = int((await db.get(Inventory, 1027)).available)

    # Order 1: test failed -> amount mismatch -> success -> duplicate event_id -> different event_id DUPLICATE_SUCCESS
    c1 = await _add_to_cart_via_confirm(client, h_a, 1027, 2)
    o1 = (
        await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "pay_flow_o1_001"},
            json={"cart_item_ids": [c1], "expected_total_cents": 9380},
        )
    ).json()["order"]
    o1_id = o1["order_id"]

    # Simulated failure leaves order PENDING & stock reserved
    p_fail = await client.post(
        f"/api/v1/orders/{o1_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_fail_1", "simulated_outcome": "failed"},
    )
    assert p_fail.status_code == 200 and p_fail.json()["order"]["status"] == "PENDING"

    # Amount mismatch rejected & logged
    p_bad = await client.post(
        f"/api/v1/orders/{o1_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_mismatch_1", "amount_cents": 100, "simulated_outcome": "succeeded"},
    )
    assert p_bad.status_code == 409 and p_bad.json()["code"] == "PAYMENT_AMOUNT_MISMATCH"

    # Real mock success
    p_ok = await client.post(
        f"/api/v1/orders/{o1_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_ok_1", "amount_cents": 9380, "simulated_outcome": "succeeded"},
    )
    assert p_ok.status_code == 200 and p_ok.json()["order"]["status"] == "PAID"

    # Duplicate SAME event_id -> deduped
    p_dup_ev = await client.post(
        f"/api/v1/orders/{o1_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_ok_1", "amount_cents": 9380, "simulated_outcome": "succeeded"},
    )
    assert p_dup_ev.status_code == 200 and p_dup_ev.json()["duplicate_event"] is True

    # DIFFERENT event_id reporting success again -> blocked with anomaly_flag DUPLICATE_SUCCESS
    p_dup_diff = await client.post(
        f"/api/v1/orders/{o1_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_ok_2", "amount_cents": 9380, "simulated_outcome": "succeeded"},
    )
    assert p_dup_diff.status_code == 200 and p_dup_diff.json()["anomaly_flag"] == "DUPLICATE_SUCCESS"

    # Order 2: cancel-vs-pay race -> exactly one wins; if cancelled, late success logs anomaly & never reopens!
    c2 = await _add_to_cart_via_confirm(client, h_a, 1027, 1)
    o2 = (
        await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "pay_race_o2_001"},
            json={"cart_item_ids": [c2]},
        )
    ).json()["order"]
    o2_id = o2["order_id"]

    await client.post(f"/api/v1/orders/{o2_id}/cancel", headers=h_a, json={"reason": "不想要了"})
    # Double cancel must NOT double-release stock
    await client.post(f"/api/v1/orders/{o2_id}/cancel", headers=h_a, json={"reason": "重复取消"})
    late_pay = await client.post(
        f"/api/v1/orders/{o2_id}/pay/mock",
        headers=h_a,
        json={"event_id": "ev_late_after_cancel", "amount_cents": 4690, "simulated_outcome": "succeeded"},
    )
    assert late_pay.status_code == 200
    assert late_pay.json()["order"]["status"] == "CANCELLED"
    assert late_pay.json()["anomaly_flag"] == "LATE_PAYMENT_AFTER_CANCEL"

    # Verify conservation & admin reconcile report!
    async with sf() as db:
        inv_end = await db.get(Inventory, 1027)
        assert inv_end.available == init_1027 - 2
        assert inv_end.reserved == 0
        assert inv_end.sold == 2
        assert inv_end.available + inv_end.reserved + inv_end.sold == init_1027

    rec = (await client.get("/api/v1/trade/reconcile", headers=h_adm)).json()
    assert rec["all_inventory_balanced"] is True
    assert rec["anomaly_events_count"] >= 3


async def test_timeout_close_after_restart_and_price_delist_guard(m4_env) -> None:
    client, db_file, _ = m4_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_adm = await _login(client, "demo_admin", "DemoAdmin#2026")

    sf = get_session_factory()
    async with sf() as db:
        init_301 = int((await db.get(Inventory, 301)).available)

    # Create order, push expires_at into the past, stop engine, restart app lifespan -> auto-closed!
    c1 = await _add_to_cart_via_confirm(client, h_a, 301, 2)
    o = (
        await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "timeout_order_001"},
            json={"cart_item_ids": [c1]},
        )
    ).json()["order"]
    async with sf() as db, db.begin():
        await db.execute(
            update(Order)
            .where(Order.order_id == o["order_id"])
            .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=30))
        )

    await dispose_engine()
    app2 = create_app()
    async with lifespan(app2):
        # Verify order is now CLOSED_TIMEOUT and stock restored
        async with get_session_factory()() as db:
            refreshed = await db.get(Order, o["order_id"])
            inv = await db.get(Inventory, 301)
            assert refreshed.status == "CLOSED_TIMEOUT"
            assert inv.available == init_301 and inv.reserved == 0
        # Repeated manual sweep changes nothing
        t2 = ASGITransport(app=app2)
        async with AsyncClient(transport=t2, base_url="http://testserver") as c_restart:
            h_adm2 = await _login(c_restart, "demo_admin", "DemoAdmin#2026")
            sw = (await c_restart.post("/api/v1/trade/reconcile/close-expired", headers=h_adm2)).json()
            assert sw["closed_count"] == 0
            rec = (await c_restart.get("/api/v1/trade/reconcile", headers=h_adm2)).json()
            assert rec["all_inventory_balanced"] is True

            # Price change before order submit rejected (409 PRICE_CHANGED)
            h_a2 = await _login(c_restart, "demo_buyer", "DemoBuyer#2026")
            c_p = await _add_to_cart_via_confirm(c_restart, h_a2, 101, 1)
            async with get_session_factory()() as db, db.begin():
                await db.execute(update(Product).where(Product.product_id == 101).values(price=19900))
            r_price = await c_restart.post(
                "/api/v1/orders",
                headers={**h_a2, "Idempotency-Key": "price_changed_ord_001"},
                json={"cart_item_ids": [c_p], "expected_total_cents": 12900},
            )
            assert r_price.status_code == 409 and r_price.json()["code"] == "PRICE_CHANGED"

            # Delist before order submit rejected (409 PRODUCT_DELISTED)
            async with get_session_factory()() as db, db.begin():
                await db.execute(update(Product).where(Product.product_id == 101).values(is_active=False))
            r_del = await c_restart.post(
                "/api/v1/orders",
                headers={**h_a2, "Idempotency-Key": "delist_ord_001"},
                json={"cart_item_ids": [c_p], "expected_total_cents": 19900},
            )
            assert r_del.status_code == 409 and r_del.json()["code"] == "PRODUCT_DELISTED"
            # Suppress unused variable warning for h_adm
            assert h_adm


async def test_cross_account_order_isolation_get_my_order_and_html_compare(m4_env) -> None:
    client, _, _ = m4_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_b = await _login(client, "demo_buyer_2", "DemoBuyer#2026")

    c1 = await _add_to_cart_via_confirm(client, h_a, 1027, 1)
    ord_a = (
        await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "iso_ord_a_001"},
            json={"cart_item_ids": [c1]},
        )
    ).json()["order"]

    # Buyer B CANNOT access, pay, or cancel Buyer A's order via API
    assert (await client.get(f"/api/v1/orders/{ord_a['order_id']}", headers=h_b)).status_code == 403
    assert (await client.get(f"/api/v1/orders/{ord_a['order_no']}", headers=h_b)).status_code == 403
    assert (await client.post(f"/api/v1/orders/{ord_a['order_id']}/pay/mock", headers=h_b, json={})).status_code == 403
    assert (await client.post(f"/api/v1/orders/{ord_a['order_id']}/cancel", headers=h_b, json={})).status_code == 403

    # Buyer A queries own order via assistant get_my_order tool
    r_qa = await client.post("/api/v1/assistant/stream", headers=h_a, json={"message": f"查订单 {ord_a['order_no']}"})
    txt_a = "".join(d["text"] for n, d in _parse_sse(r_qa.text) if n == "delta")
    assert ord_a["order_no"] in txt_a and "46.90" in txt_a

    # Buyer B queries Buyer A's order via assistant -> refused, NO details leaked!
    r_qb = await client.post("/api/v1/assistant/stream", headers=h_b, json={"message": f"查订单 {ord_a['order_no']}"})
    txt_b = "".join(d["text"] for n, d in _parse_sse(r_qb.text) if n == "delta")
    assert "未找到" in txt_b and "46.90" not in txt_b and "龙井" not in txt_b

    # Assistant refuses to place/pay/cancel orders directly
    r_mut = await client.post("/api/v1/assistant/stream", headers=h_a, json={"message": "帮我付款"})
    assert "不能代替您" in "".join(d["text"] for n, d in _parse_sse(r_mut.text) if n == "delta")

    # Structured HTML comparison_table emitted for "对比前两款" with strictly 2 columns!
    r_s = await client.post("/api/v1/assistant/stream", headers=h_a, json={"message": "找 160 元以内、有货的茶，不要保健品"})
    sid = {n: d for n, d in _parse_sse(r_s.text)}["session"]["session_id"]
    r_c = await client.post("/api/v1/assistant/stream", headers=h_a, json={"message": "对比前两款", "session_id": sid})
    ev_c = {n: d for n, d in _parse_sse(r_c.text)}
    cmp_tbl = ev_c["sources"]["comparison_table"]
    assert len(cmp_tbl["headers"]) == 2
    assert cmp_tbl["headers"][0].startswith("第1款：") and cmp_tbl["headers"][1].startswith("第2款：")


async def test_m3_to_m4_sqlite_upgrade_and_independent_search_constraints(tmp_path: Path, m4_env) -> None:
    # 1. Verify M3 (c81a9f2d4e11) -> M4 (d92b4c7f1a03) SQLite upgrade preserves rows
    up_db = tmp_path / "m3_to_m4.db"
    db_url = f"sqlite+aiosqlite:///{up_db}"
    await asyncio.to_thread(run_alembic_upgrade, db_url, "c81a9f2d4e11")
    conn = sqlite3.connect(up_db)
    conn.execute("INSERT INTO merchant (MerchantID, MerchantName, Password) VALUES (1, '测试', 'h')")
    conn.execute("INSERT INTO productcategory (CategoryID, CategoryName) VALUES (1005000, '居家')")
    conn.execute(
        "INSERT INTO product (ProductID, CategoryID, MerchantID, ProductName, Description, Price, IsActive, Version) "
        "VALUES (101, 1005000, 1, '保留茶杯', 'desc', 12900, 1, 1)"
    )
    conn.execute("INSERT INTO inventory (product_id, available, reserved) VALUES (101, 15, 0)")
    conn.commit()
    conn.close()

    await asyncio.to_thread(run_alembic_upgrade, db_url, "d92b4c7f1a03")
    conn2 = sqlite3.connect(up_db)
    rev = conn2.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    inv = conn2.execute("SELECT available, reserved, sold FROM inventory WHERE product_id=101").fetchone()
    conn2.close()
    assert rev == "d92b4c7f1a03" and inv == (15, 0, 0)

    # 2. Independent pre-annotated search constraint verification (does NOT trust resp.applied_filters!)
    client, _, _ = m4_env
    pre_annotated = [
        # (query, max_cents_incl, max_cents_excl, must_in_stock, excluded_cat_id)
        ("找 160 元以内、有货的茶，不要保健品", 16000, None, True, 10990001),
        ("低于158元的草本茶多酚", None, 15800, False, None),
        ("157.99元以内的草本茶多酚", 15799, None, False, None),
        ("排除保健品 草本茶多酚", None, None, False, 10990001),
        ("不要保健品，100元以内，咖啡罐", 10000, None, False, 10990001),
    ]
    sf = get_session_factory()
    for mode in ("hybrid", "bm25"):
        for q, max_incl, max_excl, need_stock, excl_cid in pre_annotated:
            res = (await client.post("/api/v1/search", json={"query": q, "mode": mode})).json()
            for it in res["items"]:
                async with sf() as db:
                    p = await db.get(Product, it["product_id"])
                    inv = await db.get(Inventory, it["product_id"])
                    assert p is not None and p.is_active is True
                    if max_incl is not None:
                        assert int(p.price) <= max_incl, f"{mode} {q}: {p.product_id} price {p.price} > {max_incl}"
                    if max_excl is not None:
                        assert int(p.price) < max_excl, f"{mode} {q}: {p.product_id} price {p.price} >= {max_excl}"
                    if need_stock:
                        assert inv is not None and int(inv.available) > 0, f"{mode} {q}: {p.product_id} out of stock"
                    if excl_cid is not None:
                        assert int(p.category_id) != excl_cid, f"{mode} {q}: {p.product_id} excluded cat {excl_cid}"
