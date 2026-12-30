from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select, update

from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_engine,
    get_session_factory,
    run_alembic_upgrade,
)
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import (
    CartConfirmation,
    Inventory,
    Order,
    OrderItem,
    Payment,
)
from app.modules.cart.service import list_pending_confirmations
from app.modules.trade.service import (
    _is_unique_violation_for,
    build_reconcile_report,
    close_expired_orders,
    list_customer_orders,
)


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_cart(
    client: AsyncClient,
    headers: dict[str, str],
    product_id: int,
    qty: int,
    selected_options: str | None = None,
) -> int:
    payload: dict = {"product_id": product_id, "quantity": qty}
    if selected_options is not None:
        payload["selected_options"] = selected_options
    prev = await client.post("/api/v1/cart/confirmations/preview", headers=headers, json=payload)
    assert prev.status_code == 200, prev.text
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=headers,
        json={"confirmation_token": prev.json()["confirmation_token"]},
    )
    assert conf.status_code == 200, conf.text
    return int(conf.json()["cart_item_id"])


@pytest.fixture
async def p0_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "p0_test.db"
    idx_dir = tmp_path / "p0_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    monkeypatch.setenv("ORDER_TTL_SECONDS", "900")
    monkeypatch.setenv("JWT_SECRET", "p0-isolated-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    await dispose_engine()

    app = create_app()
    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client, db_file

    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()


async def test_p0_selected_options_validation_and_preview_roundtrip(p0_env) -> None:
    client, _ = p0_env
    h_buyer = await _login(client, "demo_buyer", "DemoBuyer#2026")

    # Add item with explicit non-empty selected_options (default is "默认规格")
    cid = await _add_cart(client, h_buyer, 101, 1, selected_options="默认规格")
    pv = await client.post("/api/v1/orders/preview", headers=h_buyer, json={"cart_item_ids": [cid]})
    assert pv.status_code == 200, pv.text
    pv_item = pv.json()["items"][0]
    assert pv_item["selected_options"] == "默认规格"

    # Mismatched selected_options MUST be rejected with 409 CHECKOUT_ITEM_MISMATCH
    bad = await client.post(
        "/api/v1/orders",
        headers={**h_buyer, "Idempotency-Key": "p0_opt_mismatch_001"},
        json={
            "cart_item_ids": [cid],
            "expected_total_cents": pv.json()["total_cents"],
            "expected_items": [
                {
                    "cart_item_id": cid,
                    "product_id": 101,
                    "merchant_id": pv_item["merchant_id"],
                    "quantity": 1,
                    "unit_price_cents": pv_item["unit_price_cents"],
                    "selected_options": "升级礼盒装",
                }
            ],
        },
    )
    assert bad.status_code == 409, bad.text
    assert bad.json()["code"] == "CHECKOUT_ITEM_MISMATCH"
    assert bad.json()["details"]["expected_selected_options"] == "升级礼盒装"
    assert bad.json()["details"]["actual_selected_options"] == "默认规格"

    # Exact matching selected_options="默认规格" MUST succeed (previously always failed!)
    ok = await client.post(
        "/api/v1/orders",
        headers={**h_buyer, "Idempotency-Key": "p0_opt_match_001"},
        json={
            "cart_item_ids": [cid],
            "expected_total_cents": pv.json()["total_cents"],
            "expected_items": [
                {
                    "cart_item_id": cid,
                    "product_id": 101,
                    "merchant_id": pv_item["merchant_id"],
                    "quantity": 1,
                    "unit_price_cents": pv_item["unit_price_cents"],
                    "selected_options": "默认规格",
                }
            ],
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["order"]["status"] == "PENDING"


async def test_p0_client_ttl_rejected_and_server_ttl_applied(p0_env, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = p0_env
    h_buyer = await _login(client, "demo_buyer", "DemoBuyer#2026")
    cid = await _add_cart(client, h_buyer, 101, 1)

    # Client supplying ttl_seconds MUST be rejected with 422 VALIDATION_ERROR (extra="forbid")
    r_bad = await client.post(
        "/api/v1/orders",
        headers={**h_buyer, "Idempotency-Key": "p0_ttl_reject_001"},
        json={"cart_item_ids": [cid], "ttl_seconds": 86400},
    )
    assert r_bad.status_code == 422, r_bad.text
    assert r_bad.json()["code"] == "VALIDATION_ERROR"

    # Server config controls order TTL in preview & created order
    monkeypatch.setenv("ORDER_TTL_SECONDS", "300")
    get_settings.cache_clear()
    pv = await client.post("/api/v1/orders/preview", headers=h_buyer, json={"cart_item_ids": [cid]})
    assert pv.status_code == 200
    assert pv.json()["ttl_seconds"] == 300

    r_ok = await client.post(
        "/api/v1/orders",
        headers={**h_buyer, "Idempotency-Key": "p0_ttl_server_001"},
        json={"cart_item_ids": [cid]},
    )
    assert r_ok.status_code == 200, r_ok.text
    order = r_ok.json()["order"]
    created = datetime.fromisoformat(order["created_at"])
    expires = datetime.fromisoformat(order["expires_at"])
    delta = (expires - created).total_seconds()
    assert 295 <= delta <= 305


async def test_p0_expired_order_failed_payment_closes_order_and_tracks_attempts(p0_env) -> None:
    client, _ = p0_env
    h_buyer = await _login(client, "demo_buyer", "DemoBuyer#2026")
    sf = get_session_factory()

    async with sf() as db:
        init_101 = int((await db.get(Inventory, 101)).available)

    # Order 1: valid PENDING order -> failed payment then succeeded payment increments attempt_no
    c1 = await _add_cart(client, h_buyer, 101, 1)
    o1 = (
        await client.post(
            "/api/v1/orders",
            headers={**h_buyer, "Idempotency-Key": "p0_attempt_001"},
            json={"cart_item_ids": [c1]},
        )
    ).json()["order"]
    p1 = await client.post(
        f"/api/v1/orders/{o1['order_id']}/pay/mock",
        headers=h_buyer,
        json={"event_id": "p0_ev_fail_1", "simulated_outcome": "failed"},
    )
    assert p1.status_code == 200
    p2 = await client.post(
        f"/api/v1/orders/{o1['order_id']}/pay/mock",
        headers=h_buyer,
        json={"event_id": "p0_ev_ok_2", "simulated_outcome": "succeeded"},
    )
    assert p2.status_code == 200
    async with sf() as db:
        pays = list(
            (await db.execute(select(Payment).where(Payment.order_id == o1["order_id"]).order_by(Payment.payment_id)))
            .scalars()
            .all()
        )
    assert [(p.attempt_no, p.retry_count, p.status) for p in pays] == [(1, 0, "FAILED"), (2, 1, "SUCCEEDED")]

    # Reusing same event_id on a DIFFERENT order MUST fail 409 PAYMENT_EVENT_CONFLICT
    c2 = await _add_cart(client, h_buyer, 101, 1)
    o2 = (
        await client.post(
            "/api/v1/orders",
            headers={**h_buyer, "Idempotency-Key": "p0_exp_fail_002"},
            json={"cart_item_ids": [c2]},
        )
    ).json()["order"]
    conflict_ev = await client.post(
        f"/api/v1/orders/{o2['order_id']}/pay/mock",
        headers=h_buyer,
        json={"event_id": "p0_ev_ok_2", "simulated_outcome": "succeeded"},
    )
    assert conflict_ev.status_code == 409
    assert conflict_ev.json()["code"] == "PAYMENT_EVENT_CONFLICT"

    # Expired order receiving simulated_outcome="failed" MUST close as CLOSED_TIMEOUT and release stock ONCE
    async with sf() as db, db.begin():
        await db.execute(
            update(Order)
            .where(Order.order_id == o2["order_id"])
            .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=10))
        )
    p_exp_fail = await client.post(
        f"/api/v1/orders/{o2['order_id']}/pay/mock",
        headers=h_buyer,
        json={"event_id": "p0_ev_exp_fail", "simulated_outcome": "failed"},
    )
    assert p_exp_fail.status_code == 200
    body = p_exp_fail.json()
    assert body["order"]["status"] == "CLOSED_TIMEOUT"
    assert body["anomaly_flag"] == "LATE_PAYMENT_AFTER_CLOSE"
    async with sf() as db:
        inv101 = await db.get(Inventory, 101)
        assert inv101.available == init_101 - 1
        assert inv101.reserved == 0
        assert inv101.sold == 1


async def test_p0_sql_query_counts_orders_and_pending_confirmations(p0_env) -> None:
    _, _ = p0_env
    sf = get_session_factory()
    engine = get_engine()
    sync_engine = engine.sync_engine

    # Seed 100 orders (1 item each) and 10 pending confirmations for customer 1 directly
    now = datetime.now(UTC).replace(tzinfo=None)
    async with sf() as db, db.begin():
        for i in range(100):
            ord_obj = Order(
                order_no=f"ORDP0BENCH{i:04d}",
                customer_id=1,
                merchant_id=1,
                total_price=12900,
                status="PENDING",
                expires_at=now + timedelta(minutes=15),
            )
            db.add(ord_obj)
            await db.flush()
            db.add(
                OrderItem(
                    order_id=ord_obj.order_id,
                    product_id=101,
                    product_name_snapshot="便携茶水分离杯 350mL",
                    quantity=1,
                    price=12900,
                )
            )
        for i in range(10):
            db.add(
                CartConfirmation(
                    token=f"ccf_p0_bench_{i:02d}",
                    customer_id=1,
                    session_id="sess_p0",
                    product_id=101 + (i % 2),
                    product_name_snapshot="测试商品",
                    selected_options="默认规格",
                    quantity=1,
                    quoted_price=12900,
                    status="PENDING",
                    expires_at=now + timedelta(minutes=10),
                )
            )

    def _attach_counter() -> tuple[list[str], object]:
        statements: list[str] = []

        def _before_exec(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(sync_engine, "before_cursor_execute", _before_exec)
        return statements, _before_exec

    for n in (1, 30, 100):
        stmts, listener = _attach_counter()
        try:
            async with sf() as db:
                orders = await list_customer_orders(db, 1, limit=n)
        finally:
            event.remove(sync_engine, "before_cursor_execute", listener)
        assert len(orders) == n
        assert all(len(o.items) == 1 for o in orders)
        assert len(stmts) <= 4, f"Expected <=4 SQL queries for {n} orders, got {len(stmts)}"

    stmts, listener = _attach_counter()
    try:
        async with sf() as db:
            confs = await list_pending_confirmations(db, customer_id=1, session_id="sess_p0")
    finally:
        event.remove(sync_engine, "before_cursor_execute", listener)
    assert len(confs) == 10
    assert len(stmts) <= 3, f"Expected <=3 SQL queries for 10 pending confirmations, got {len(stmts)}"


async def test_p0_reconcile_sql_aggregation_and_isolated_batch_sweep(p0_env) -> None:
    _, _ = p0_env
    sf = get_session_factory()
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)

    # Create 3 expired orders; corrupt reserved inventory on order #2 so only order #2 fails release.
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=2, sold=0))
        await db.execute(update(Inventory).where(Inventory.product_id == 102).values(available=10, reserved=0, sold=0))
        o_ok1 = Order(order_no="ORDP0SWP1", customer_id=1, merchant_id=1, total_price=12900, status="PENDING", expires_at=past)
        o_bad = Order(order_no="ORDP0SWP2", customer_id=1, merchant_id=1, total_price=1000, status="PENDING", expires_at=past)
        o_ok2 = Order(order_no="ORDP0SWP3", customer_id=1, merchant_id=1, total_price=12900, status="PENDING", expires_at=past)
        db.add_all([o_ok1, o_bad, o_ok2])
        await db.flush()
        db.add_all(
            [
                OrderItem(order_id=o_ok1.order_id, product_id=101, product_name_snapshot="A", quantity=1, price=12900),
                OrderItem(order_id=o_bad.order_id, product_id=102, product_name_snapshot="B", quantity=5, price=200),
                OrderItem(order_id=o_ok2.order_id, product_id=101, product_name_snapshot="A", quantity=1, price=12900),
            ]
        )
        db.add(
            Payment(
                payment_no="MPAYP0PEND1",
                order_id=o_ok1.order_id,
                customer_id=1,
                provider="mock_pay",
                amount=12900,
                status="PENDING",
            )
        )
        bad_id = o_bad.order_id
        ok1_id = o_ok1.order_id
        ok2_id = o_ok2.order_id

    async with sf() as db:
        sweep = await close_expired_orders(db, batch_size=2, max_batches=5)
    assert sorted(sweep.closed_order_ids) == sorted([ok1_id, ok2_id])

    async with sf() as db:
        assert (await db.get(Order, ok1_id)).status == "CLOSED_TIMEOUT"
        assert (await db.get(Order, ok2_id)).status == "CLOSED_TIMEOUT"
        assert (await db.get(Order, bad_id)).status == "PENDING"
        pay1 = (await db.execute(select(Payment).where(Payment.payment_no == "MPAYP0PEND1"))).scalar_one()
        assert pay1.status == "CLOSED"
        report = await build_reconcile_report(db)
    assert report.all_inventory_balanced is False
    assert [m.product_id for m in report.mismatched_products] == [102]
    assert report.pending_orders_count == 1
    assert report.cancelled_or_timeout_orders_count == 2


async def test_p0_migration_upgrade_constraints_and_single_order_no_index(tmp_path: Path) -> None:
    up_db = tmp_path / "m53_to_p0.db"
    db_url = f"sqlite+aiosqlite:///{up_db}"
    await asyncio.to_thread(run_alembic_upgrade, db_url, "e03c5d8a2b14")

    con = sqlite3.connect(up_db)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("INSERT INTO customer (CustomerID, CustomerName, Password, Money) VALUES (1, 'c1', 'h', 5000)")
    con.execute("INSERT INTO merchant (MerchantID, MerchantName, Password) VALUES (1, 'm1', 'h')")
    con.execute("INSERT INTO productcategory (CategoryID, CategoryName) VALUES (10, 'cat')")
    con.execute(
        "INSERT INTO product (ProductID, CategoryID, MerchantID, ProductName, Description, Price, IsActive, Version) "
        "VALUES (100, 10, 1, 'cup', 'd', 9900, 1, 1)"
    )
    con.execute(
        "INSERT INTO orders (OrderID, OrderNo, CustomerID, MerchantID, TotalPrice, Status) "
        "VALUES (1, 'ORDKEEP1', 1, 1, 9900, 'PENDING')"
    )
    con.commit()
    con.close()

    await asyncio.to_thread(run_alembic_upgrade, db_url, "head")
    con2 = sqlite3.connect(up_db)
    con2.execute("PRAGMA foreign_keys=ON")
    rev = con2.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    from scripts.verify_schema import EXPECTED_REVISION

    assert rev == EXPECTED_REVISION
    # Legacy row preserved
    assert con2.execute("SELECT OrderNo, TotalPrice FROM orders WHERE OrderID=1").fetchone() == ("ORDKEEP1", 9900)
    # Exactly ONE UNIQUE index on orders(OrderNo) (duplicate ix_orders_OrderNo removed!)
    uq_idxs = []
    for idx_row in con2.execute("PRAGMA index_list(orders)").fetchall():
        if int(idx_row[2]) == 1:
            cols = [c[2] for c in con2.execute(f"PRAGMA index_info('{idx_row[1]}')").fetchall()]
            if cols == ["OrderNo"]:
                uq_idxs.append(idx_row[1])
    assert len(uq_idxs) == 1, f"Expected single UNIQUE index on orders(OrderNo), got {uq_idxs}"

    # Verify DB-level CHECK constraints reject invalid values
    bad_sqls = [
        "INSERT INTO orders (OrderNo, CustomerID, MerchantID, TotalPrice, Status) VALUES ('OBAD1', 1, 1, -1, 'PENDING')",
        "INSERT INTO orders (OrderNo, CustomerID, MerchantID, TotalPrice, Status) VALUES ('OBAD2', 1, 1, 100, 'INVALID')",
        "INSERT INTO orderitem (OrderID, ProductID, Quantity, Price) VALUES (1, 100, 0, 100)",
        "INSERT INTO product (CategoryID, MerchantID, ProductName, Description, Price, IsActive, Version) VALUES (10, 1, 'bad', 'd', -5, 1, 1)",
        "INSERT INTO payment (payment_no, order_id, customer_id, provider, amount, currency, status, attempt_no, retry_count, needs_manual_review) VALUES ('PBAD', 1, 1, 'mock_pay', 0, 'CNY', 'PENDING', 1, 0, 0)",
        "INSERT INTO review (CustomerID, OrderItemID, ProductID, Rating, Comment) VALUES (1, 1, 100, 9.5, 'bad')",
    ]
    for sql in bad_sqls:
        with pytest.raises(sqlite3.IntegrityError):
            con2.execute(sql)
    con2.close()

    # Also verify non-dev Config rejects missing JWT_SECRET
    with pytest.raises(ValueError, match="JWT_SECRET"):
        from app.core.config import Settings

        Settings(app_env="prod", jwt_secret="")

    # Targeted IntegrityError classification must not swallow unrelated errors
    from sqlalchemy.exc import IntegrityError

    idem_err = IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: idempotency_key.customer_id, idempotency_key.idem_key"))
    check_err = IntegrityError("INSERT", {}, Exception("CHECK constraint failed: ck_orders_total_non_neg"))
    other_uq = IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed: customer.CustomerName"))
    assert _is_unique_violation_for(idem_err, tokens=("idempotency_key", "idem_key")) is True
    assert _is_unique_violation_for(check_err, tokens=("idempotency_key", "idem_key")) is False
    assert _is_unique_violation_for(other_uq, tokens=("idempotency_key", "idem_key")) is False
