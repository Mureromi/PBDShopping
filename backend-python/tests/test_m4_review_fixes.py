from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import Inventory, Order, OrderItem, PaymentEvent
from app.modules.search.service import search_engine
from app.modules.trade.service import close_expired_orders


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_cart(client: AsyncClient, headers: dict[str, str], product_id: int, qty: int) -> int:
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


@pytest.fixture
async def m4_sweep_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "m4_review.db"
    idx_dir = tmp_path / "m4_review_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_SECONDS", "0.25")
    monkeypatch.setenv("JWT_SECRET", "m4-review-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    await dispose_engine()

    search_engine.force_bm25_unavailable = False
    search_engine.force_vector_unavailable = False
    search_engine.bm25.ready = False
    search_engine.vector.ready = False

    app = create_app()
    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client, db_file

    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()


async def test_cross_merchant_rejected_both_orders_and_same_merchant_ok(m4_sweep_env) -> None:
    client, _ = m4_sweep_env
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    sf = get_session_factory()

    # Store A (merchant 1): #101 (¥129.00) & #1027 (¥46.90); Store B (merchant 2): #201 (¥158.00)
    c_101 = await _add_cart(client, h_a, 101, 1)
    c_1027 = await _add_cart(client, h_a, 1027, 1)
    c_201 = await _add_cart(client, h_a, 201, 1)

    async with sf() as db:
        inv101_pre = int((await db.get(Inventory, 101)).available)
        inv201_pre = int((await db.get(Inventory, 201)).available)

    # Preview rejects cross-merchant in BOTH orders
    for pair in ([c_101, c_201], [c_201, c_101]):
        prev = (await client.post("/api/v1/orders/preview", headers=h_a, json={"cart_item_ids": pair})).json()
        assert prev["can_submit"] is False
        assert prev["merchant_conflict"] is True
        assert sorted(prev["merchant_ids"]) == [1, 2]
        assert any("请按商家分别结算" in msg for msg in prev["issues"])

    # Submit rejects cross-merchant in BOTH orders -> zero orders, items, reservations; cart preserved!
    for idx, pair in enumerate(([c_101, c_201], [c_201, c_101])):
        r = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": f"cross_merch_rej_{idx}_001"},
            json={"cart_item_ids": pair},
        )
        assert r.status_code == 409
        assert r.json()["code"] == "CROSS_MERCHANT_CHECKOUT"
        assert "请按商家分别结算" in r.json()["message"]

    async with sf() as db:
        assert int((await db.execute(select(func.count(Order.order_id)))).scalar_one()) == 0
        assert int((await db.execute(select(func.count(OrderItem.order_item_id)))).scalar_one()) == 0
        assert int((await db.get(Inventory, 101)).available) == inv101_pre
        assert int((await db.get(Inventory, 101)).reserved) == 0
        assert int((await db.get(Inventory, 201)).available) == inv201_pre
        assert int((await db.get(Inventory, 201)).reserved) == 0

    # Same-merchant checkout ([c_101, c_1027], both merchant 1) SUCCEEDS and leaves #201 in cart!
    ok = await client.post(
        "/api/v1/orders",
        headers={**h_a, "Idempotency-Key": "same_merch_ok_001"},
        json={"cart_item_ids": [c_101, c_1027], "expected_total_cents": 12900 + 4690},
    )
    assert ok.status_code == 200
    assert ok.json()["order"]["merchant_id"] == 1
    assert ok.json()["order"]["total_cents"] == 17590

    rem_cart = (await client.get("/api/v1/cart/items", headers=h_a)).json()
    assert [i["product_id"] for i in rem_cart["items"]] == [201]

    # Same-merchant multi-item rollback (#104 + #301 both merchant 1): last item out of stock -> full rollback!
    c_104 = await _add_cart(client, h_a, 104, 1)
    c_301 = await _add_cart(client, h_a, 301, 2)
    async with sf() as db, db.begin():
        inv104_pre = int((await db.get(Inventory, 104)).available)
        await db.execute(update(Inventory).where(Inventory.product_id == 301).values(available=1))
        orders_pre = int((await db.execute(select(func.count(Order.order_id)))).scalar_one())
        items_pre = int((await db.execute(select(func.count(OrderItem.order_item_id)))).scalar_one())

    rb = await client.post(
        "/api/v1/orders",
        headers={**h_a, "Idempotency-Key": "same_merch_rb_001"},
        json={"cart_item_ids": [c_104, c_301]},
    )
    assert rb.status_code == 409 and rb.json()["code"] == "OUT_OF_STOCK"
    async with sf() as db:
        assert int((await db.execute(select(func.count(Order.order_id)))).scalar_one()) == orders_pre
        assert int((await db.execute(select(func.count(OrderItem.order_item_id)))).scalar_one()) == items_pre
        inv104_post = await db.get(Inventory, 104)
        assert inv104_post.available == inv104_pre and inv104_post.reserved == 0


async def test_continuous_runtime_auto_close_without_admin_endpoint(m4_sweep_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = m4_sweep_env
    monkeypatch.setenv("ORDER_TTL_SECONDS", "1")
    get_settings.cache_clear()
    h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
    h_adm = await _login(client, "demo_admin", "DemoAdmin#2026")
    sf = get_session_factory()

    async with sf() as db:
        init_avail = int((await db.get(Inventory, 1027)).available)

    c1 = await _add_cart(client, h_a, 1027, 2)
    ord_res = (
        await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": "auto_close_live_001"},
            json={"cart_item_ids": [c1]},
        )
    ).json()["order"]
    oid = ord_res["order_id"]

    # Do NOT call any admin sweep endpoint! Wait for background loop (interval=0.25s) to auto-close.
    closed_order = None
    for _ in range(16):
        await asyncio.sleep(0.25)
        async with sf() as db:
            row = await db.get(Order, oid)
            if row and row.status == "CLOSED_TIMEOUT":
                closed_order = row
                break
    assert closed_order is not None, "Background sweeper did not auto-close expired order during continuous runtime"
    assert closed_order.closing_at is not None and closed_order.expires_at is not None
    assert closed_order.closing_at >= closed_order.expires_at

    # Verify inventory restored exactly once & reconcile reports balanced (reserved == 0, sold == 0)
    async with sf() as db:
        inv = await db.get(Inventory, 1027)
        assert inv.available == init_avail and inv.reserved == 0 and inv.sold == 0

    # Extra manual sweep does NOT double-release stock
    sw = (await client.post("/api/v1/trade/reconcile/close-expired", headers=h_adm)).json()
    assert sw["closed_count"] == 0
    rec = (await client.get("/api/v1/trade/reconcile", headers=h_adm)).json()
    assert rec["all_inventory_balanced"] is True


async def test_payment_timeout_boundary_and_both_race_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "m4_boundary.db"
    idx_dir = tmp_path / "m4_boundary_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")  # Deterministic boundary control
    monkeypatch.setenv("JWT_SECRET", "m4-boundary-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    await dispose_engine()

    app = create_app()
    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
        h_adm = await _login(client, "demo_admin", "DemoAdmin#2026")
        sf = get_session_factory()

        async with sf() as db:
            init_101 = int((await db.get(Inventory, 101)).available)

        # Case A: Expired, NOT yet scanned -> receives succeeded event -> CLOSED_TIMEOUT, anomaly logged, released ONCE
        c_a = await _add_cart(client, h_a, 101, 2)
        o_a = (
            await client.post(
                "/api/v1/orders",
                headers={**h_a, "Idempotency-Key": "boundary_exp_pay_001"},
                json={"cart_item_ids": [c_a]},
            )
        ).json()["order"]
        async with sf() as db, db.begin():
            await db.execute(
                update(Order)
                .where(Order.order_id == o_a["order_id"])
                .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=5))
            )
        p_late = (
            await client.post(
                f"/api/v1/orders/{o_a['order_id']}/pay/mock",
                headers=h_a,
                json={"event_id": "ev_boundary_late_1", "amount_cents": o_a["total_cents"]},
            )
        ).json()
        assert p_late["order"]["status"] == "CLOSED_TIMEOUT"
        assert p_late["anomaly_flag"] == "LATE_PAYMENT_AFTER_CLOSE"
        # Duplicate event + manual sweep leave stock unchanged
        await client.post(
            f"/api/v1/orders/{o_a['order_id']}/pay/mock",
            headers=h_a,
            json={"event_id": "ev_boundary_late_1", "amount_cents": o_a["total_cents"]},
        )
        await client.post("/api/v1/trade/reconcile/close-expired", headers=h_adm)
        async with sf() as db:
            inv = await db.get(Inventory, 101)
            assert inv.available == init_101 and inv.reserved == 0 and inv.sold == 0

        # Case B: Paid within validity -> sweep triggers later -> stays PAID, sold=2, available NOT restored
        c_b = await _add_cart(client, h_a, 101, 2)
        o_b = (
            await client.post(
                "/api/v1/orders",
                headers={**h_a, "Idempotency-Key": "boundary_paid_first_001"},
                json={"cart_item_ids": [c_b]},
            )
        ).json()["order"]
        p_ok = (
            await client.post(
                f"/api/v1/orders/{o_b['order_id']}/pay/mock",
                headers=h_a,
                json={"event_id": "ev_boundary_ok_1", "amount_cents": o_b["total_cents"]},
            )
        ).json()
        assert p_ok["order"]["status"] == "PAID"
        async with sf() as db, db.begin():
            await db.execute(
                update(Order)
                .where(Order.order_id == o_b["order_id"])
                .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=5))
            )
        await client.post("/api/v1/trade/reconcile/close-expired", headers=h_adm)
        async with sf() as db:
            inv = await db.get(Inventory, 101)
            ob_row = await db.get(Order, o_b["order_id"])
            assert ob_row.status == "PAID"
            assert inv.available == init_101 - 2 and inv.reserved == 0 and inv.sold == 2

        # Case C: Concurrent payment-vs-timeout race right at expiry boundary -> single winner, balanced!
        c_c = await _add_cart(client, h_a, 101, 1)
        o_c = (
            await client.post(
                "/api/v1/orders",
                headers={**h_a, "Idempotency-Key": "boundary_race_001"},
                json={"cart_item_ids": [c_c]},
            )
        ).json()["order"]
        async with sf() as db, db.begin():
            await db.execute(
                update(Order)
                .where(Order.order_id == o_c["order_id"])
                .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1))
            )

        async def _sweep():
            async with sf() as sdb:
                return await close_expired_orders(sdb)

        await asyncio.gather(
            client.post(
                f"/api/v1/orders/{o_c['order_id']}/pay/mock",
                headers=h_a,
                json={"event_id": "ev_race_pay_1", "amount_cents": o_c["total_cents"]},
            ),
            _sweep(),
        )
        async with sf() as db:
            oc_row = await db.get(Order, o_c["order_id"])
            inv = await db.get(Inventory, 101)
            evs = list(
                (await db.execute(select(PaymentEvent).where(PaymentEvent.order_id == o_c["order_id"])))
                .scalars()
                .all()
            )
            assert oc_row.status == "CLOSED_TIMEOUT"
            assert inv.available == init_101 - 2 and inv.reserved == 0 and inv.sold == 2
            assert any(e.anomaly_flag == "LATE_PAYMENT_AFTER_CLOSE" for e in evs)

        rec = (await client.get("/api/v1/trade/reconcile", headers=h_adm)).json()
        assert rec["all_inventory_balanced"] is True
        assert json.dumps(rec["all_inventory_balanced"]) == "true"

    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()
