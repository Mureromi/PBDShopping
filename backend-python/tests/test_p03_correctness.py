from __future__ import annotations

import asyncio
import multiprocessing
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, select, update

from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_engine,
    get_session_factory,
    init_db_engine,
    run_alembic_upgrade,
)
from app.core.exceptions import AppError
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import CartItem, Inventory, Order, OrderItem, Product
from app.modules.trade import service as trade_service
from app.modules.trade.schemas import ExpectedOrderItem
from app.modules.trade.service import (
    build_reconcile_report,
    close_expired_orders,
    create_order_from_cart,
    reset_sweep_backoff,
)


def _mp_worker_create_order(
    db_url: str,
    cart_item_id: int,
    idem_key: str,
    use_expected_items: bool,
    merchant_id: int,
    price_cents: int,
    barrier,
    out_queue,
) -> None:
    """Spawned OS process that pauses right before first write statement via Barrier(2)."""

    async def _run() -> dict:
        await dispose_engine()
        engine = init_db_engine(db_url, False)
        sf = get_session_factory()
        hit = {"once": False}

        def _pause_before_first_write(_conn, _cursor, statement, _params, _ctx, _em):
            sql_u = statement.lstrip().upper()
            if not hit["once"] and (sql_u.startswith("DELETE FROM CARTITEM") or sql_u.startswith("UPDATE INVENTORY")):
                hit["once"] = True
                barrier.wait(timeout=15)

        event.listen(engine.sync_engine, "before_cursor_execute", _pause_before_first_write)
        try:
            exp_items = (
                [
                    ExpectedOrderItem(
                        cart_item_id=cart_item_id,
                        product_id=101,
                        merchant_id=merchant_id,
                        quantity=1,
                        unit_price_cents=price_cents,
                        selected_options="默认规格",
                    )
                ]
                if use_expected_items
                else None
            )
            async with sf() as db:
                res = await create_order_from_cart(
                    db,
                    customer_id=1,
                    idem_key=idem_key,
                    cart_item_ids=[cart_item_id],
                    expected_total_cents=price_cents,
                    expected_items=exp_items,
                )
            return {
                "ok": True,
                "status": 200,
                "order_id": res.order.order_id,
                "replay": res.idempotent_replay,
            }
        except AppError as exc:
            return {"ok": False, "status": exc.status_code, "code": exc.code, "message": exc.message}
        except Exception as exc:
            return {"ok": False, "status": 500, "code": type(exc).__name__, "message": str(exc)}
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _pause_before_first_write)
            await dispose_engine()

    out_queue.put(asyncio.run(_run()))


@pytest.fixture
async def p03_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "p03_test.db"
    idx_dir = tmp_path / "p03_idx"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    monkeypatch.setenv("ORDER_TTL_SECONDS", "900")
    monkeypatch.setenv("JWT_SECRET", "p03-isolated-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    reset_sweep_backoff()
    await dispose_engine()

    app = create_app()
    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client, db_file, db_url

    reset_sweep_backoff()
    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("same_key", "use_expected_items"),
    [
        (False, True),
        (False, False),
        (True, True),
        (True, False),
    ],
)
async def test_p03_multiprocess_cart_consumption_and_idempotency(
    p03_env, same_key: bool, use_expected_items: bool
) -> None:
    _, db_file, db_url = p03_env
    sf = get_session_factory()
    async with sf() as db, db.begin():
        prod = await db.get(Product, 101)
        assert prod is not None
        merchant_id = int(prod.merchant_id)
        price_cents = int(prod.price)
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=0, sold=0))
        ci = CartItem(customer_id=1, product_id=101, quantity=1, selected_options="默认规格")
        db.add(ci)
        await db.flush()
        cart_item_id = int(ci.cart_item_id)

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    out_q = ctx.Queue()

    k1 = "mp_p03_shared_key_001" if same_key else "mp_p03_key_worker_1"
    k2 = "mp_p03_shared_key_001" if same_key else "mp_p03_key_worker_2"

    p1 = ctx.Process(
        target=_mp_worker_create_order,
        args=(db_url, cart_item_id, k1, use_expected_items, merchant_id, price_cents, barrier, out_q),
    )
    p2 = ctx.Process(
        target=_mp_worker_create_order,
        args=(db_url, cart_item_id, k2, use_expected_items, merchant_id, price_cents, barrier, out_q),
    )
    p1.start()
    p2.start()
    await asyncio.to_thread(p1.join, 30)
    await asyncio.to_thread(p2.join, 30)
    assert p1.exitcode == 0 and p2.exitcode == 0

    results = [out_q.get(timeout=5), out_q.get(timeout=5)]
    if same_key:
        assert all(r["ok"] and r["status"] == 200 for r in results), results
        assert results[0]["order_id"] == results[1]["order_id"], results
        assert sorted(r["replay"] for r in results) == [False, True], results
    else:
        statuses = sorted(r["status"] for r in results)
        assert statuses == [200, 409], results
        loser = next(r for r in results if r["status"] == 409)
        assert loser["code"] == "CHECKOUT_ITEM_MISMATCH", results

    con = sqlite3.connect(db_file)
    try:
        orders_cnt = con.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        inv_row = con.execute("SELECT available, reserved, sold FROM inventory WHERE product_id = 101").fetchone()
        cart_cnt = con.execute("SELECT COUNT(*) FROM cartitem WHERE CartItemID = ?", (cart_item_id,)).fetchone()[0]
    finally:
        con.close()
    assert orders_cnt == 1, f"Duplicate orders created: {orders_cnt} (results={results})"
    assert inv_row == (9, 1, 0), f"Inventory conservation broken: {inv_row}"
    assert cart_cnt == 0


async def test_p03_order_no_collision_savepoint_retry_and_exhaustion(p03_env, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, _ = p03_env
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=5, reserved=0, sold=0))
        ci = CartItem(customer_id=1, product_id=101, quantity=1, selected_options="默认规格")
        db.add(ci)
        await db.flush()
        cid = int(ci.cart_item_id)
        existing = Order(
            order_no=f"ORD{datetime.now(UTC).replace(tzinfo=None).strftime('%Y%m%d%H%M%S')}DEADBEEF",
            customer_id=1,
            merchant_id=1,
            total_price=12900,
            status="PENDING",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=15),
        )
        db.add(existing)

    # Force first call to collide with existing.order_no, second call succeeds.
    tokens = iter(["deadbeef", "cafebabe"])
    real_token_hex = secrets.token_hex

    def _fake_token_hex(n: int = 16) -> str:
        if n == 4:
            return next(tokens, real_token_hex(n))
        return real_token_hex(n)

    monkeypatch.setattr(trade_service.secrets, "token_hex", _fake_token_hex)

    # Ensure same-second timestamp collision by freezing _utc_now_naive
    fixed_now = datetime.now(UTC).replace(tzinfo=None)
    monkeypatch.setattr(trade_service, "_utc_now_naive", lambda: fixed_now)
    async with sf() as db, db.begin():
        await db.execute(
            update(Order)
            .where(Order.order_no.like("%DEADBEEF"))
            .values(order_no=f"ORD{fixed_now.strftime('%Y%m%d%H%M%S')}DEADBEEF")
        )

    async with sf() as db:
        res = await create_order_from_cart(
            db,
            customer_id=1,
            idem_key="p03_orderno_retry_01",
            cart_item_ids=[cid],
            expected_total_cents=12900,
        )
    assert res.order.order_no.endswith("CAFEBABE")
    async with sf() as db:
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved) == (4, 1)

    # Now exhaust all 3 retries with constant colliding OrderNo -> full rollback!
    async with sf() as db, db.begin():
        ci2 = CartItem(customer_id=1, product_id=101, quantity=1, selected_options="默认规格")
        db.add(ci2)
        await db.flush()
        cid2 = int(ci2.cart_item_id)

    monkeypatch.setattr(trade_service.secrets, "token_hex", lambda n=16: "deadbeef" if n == 4 else real_token_hex(n))
    with pytest.raises(AppError) as exc_info:
        async with sf() as db:
            await create_order_from_cart(
                db,
                customer_id=1,
                idem_key="p03_orderno_exhaust_02",
                cart_item_ids=[cid2],
                expected_total_cents=12900,
            )
    assert exc_info.value.status_code == 500
    assert exc_info.value.code == "ORDER_CREATE_FAILED"
    async with sf() as db:
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved) == (4, 1)
        assert await db.get(CartItem, cid2) is not None


async def test_p03_poison_orders_do_not_block_healthy_order(p03_env) -> None:
    _, _, _ = p03_env
    sf = get_session_factory()
    base_past = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)

    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=1, sold=0))
        await db.execute(update(Inventory).where(Inventory.product_id == 102).values(available=10, reserved=0, sold=0))
        bad1 = Order(order_no="ORDPOISON1", customer_id=1, merchant_id=1, total_price=100, status="PENDING", expires_at=base_past)
        bad2 = Order(order_no="ORDPOISON2", customer_id=1, merchant_id=1, total_price=100, status="PENDING", expires_at=base_past + timedelta(seconds=1))
        good = Order(order_no="ORDHEALTHY3", customer_id=1, merchant_id=1, total_price=12900, status="PENDING", expires_at=base_past + timedelta(seconds=2))
        db.add_all([bad1, bad2, good])
        await db.flush()
        db.add_all(
            [
                OrderItem(order_id=bad1.order_id, product_id=102, product_name_snapshot="B1", quantity=5, price=20),
                OrderItem(order_id=bad2.order_id, product_id=102, product_name_snapshot="B2", quantity=5, price=20),
                OrderItem(order_id=good.order_id, product_id=101, product_name_snapshot="G3", quantity=1, price=12900),
            ]
        )
        bad1_id, bad2_id, good_id = int(bad1.order_id), int(bad2.order_id), int(good.order_id)

    # First sweep with batch_size=2 MUST advance past both failing orders and close `good`!
    async with sf() as db:
        sw1 = await close_expired_orders(db, batch_size=2, max_batches=5)
    assert sw1.closed_order_ids == [good_id]

    async with sf() as db:
        assert (await db.get(Order, bad1_id)).status == "PENDING"
        assert (await db.get(Order, bad2_id)).status == "PENDING"
        assert (await db.get(Order, good_id)).status == "CLOSED_TIMEOUT"
        inv101 = await db.get(Inventory, 101)
        assert (inv101.available, inv101.reserved, inv101.sold) == (11, 0, 0)

    # Second sweep MUST skip backed-off poison rows and NOT double-release `good`!
    async with sf() as db:
        sw2 = await close_expired_orders(db, batch_size=2, max_batches=5)
    assert sw2.closed_order_ids == []


async def test_p03_reconcile_snapshot_consistency_and_missing_inventory(p03_env) -> None:
    _, db_file, _ = p03_env
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=9, reserved=1, sold=0))
        o = Order(
            order_no="ORDRECSNAP1",
            customer_id=1,
            merchant_id=1,
            total_price=12900,
            status="PENDING",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=15),
        )
        db.add(o)
        await db.flush()
        db.add(OrderItem(order_id=o.order_id, product_id=101, product_name_snapshot="A", quantity=1, price=12900))
        oid = int(o.order_id)

    # Commit a valid payment from another connection right after the first SELECT inside reconcile!
    engine = get_engine()
    injected = {"done": False}

    def _inject_concurrent_payment(_conn, _cursor, statement, _params, _ctx, _em):
        if not injected["done"] and "FROM all_pids" in statement:
            injected["done"] = True
            wcon = sqlite3.connect(db_file)
            try:
                wcon.execute("PRAGMA foreign_keys=ON")
                wcon.execute("UPDATE orders SET Status='PAID' WHERE OrderID=?", (oid,))
                wcon.execute("UPDATE inventory SET reserved=0, sold=1 WHERE product_id=101")
                wcon.commit()
            finally:
                wcon.close()

    event.listen(engine.sync_engine, "after_cursor_execute", _inject_concurrent_payment)
    try:
        async with sf() as db:
            rep_mid = await build_reconcile_report(db)
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", _inject_concurrent_payment)

    assert injected["done"] is True
    assert rep_mid.all_inventory_balanced is True, rep_mid.mismatched_products
    assert rep_mid.mismatched_products == []

    # Delete inventory row for product 101 (which has a PAID order item) -> MUST report mismatch!
    async with sf() as db, db.begin():
        await db.execute(delete(Inventory).where(Inventory.product_id == 101))
    async with sf() as db:
        rep_missing = await build_reconcile_report(db)
    assert rep_missing.all_inventory_balanced is False
    assert [m.product_id for m in rep_missing.mismatched_products] == [101]
    assert "缺失库存记录" in rep_missing.mismatched_products[0].product_name


async def test_p03_zero_yuan_order_blocked_in_preview_and_create(p03_env) -> None:
    client, _, _ = p03_env
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Product).where(Product.product_id == 101).values(price=0))
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=5, reserved=0, sold=0))

    r_login = await client.post("/api/v1/auth/login", json={"username": "demo_buyer", "password": "DemoBuyer#2026"})
    headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}
    prev_c = await client.post("/api/v1/cart/confirmations/preview", headers=headers, json={"product_id": 101, "quantity": 1})
    assert prev_c.status_code == 200
    conf_c = await client.post("/api/v1/cart/confirm", headers=headers, json={"confirmation_token": prev_c.json()["confirmation_token"]})
    assert conf_c.status_code == 200
    cid = int(conf_c.json()["cart_item_id"])

    pv = await client.post("/api/v1/orders/preview", headers=headers, json={"cart_item_ids": [cid]})
    assert pv.status_code == 200
    assert pv.json()["can_submit"] is False
    assert any("零元订单" in msg for msg in pv.json()["issues"])

    cr = await client.post(
        "/api/v1/orders",
        headers={**headers, "Idempotency-Key": "p03_zero_yuan_block_01"},
        json={"cart_item_ids": [cid], "expected_total_cents": 0},
    )
    assert cr.status_code == 400
    assert cr.json()["code"] == "ZERO_AMOUNT_ORDER_NOT_ALLOWED"
    async with sf() as db:
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved) == (5, 0)
        assert await db.get(CartItem, cid) is not None
        assert len((await db.execute(select(Order))).scalars().all()) == 0


async def test_p03_migration_preflight_blocks_bad_data_without_tmp_tables(tmp_path: Path) -> None:
    bad_db = tmp_path / "bad_legacy.db"
    db_url = f"sqlite+aiosqlite:///{bad_db}"
    await asyncio.to_thread(run_alembic_upgrade, db_url, "e03c5d8a2b14")

    con = sqlite3.connect(bad_db)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("INSERT INTO customer (CustomerID, CustomerName, Password, Money) VALUES (7, 'neg_user', 'h', -100)")
    con.commit()
    con.close()

    with pytest.raises(RuntimeError, match="customer.ck_customer_money_non_neg"):
        await asyncio.to_thread(run_alembic_upgrade, db_url, "head")

    # Verify NO _alembic_tmp_* tables left behind, revision unchanged, and row untouched!
    con = sqlite3.connect(bad_db)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    rev = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    money = con.execute("SELECT Money FROM customer WHERE CustomerID=7").fetchone()[0]
    con.close()
    assert not any(t.startswith("_alembic_tmp_") for t in tables), tables
    assert rev == "e03c5d8a2b14"
    assert money == -100

    # Fix invalid row and retry upgrade -> must succeed cleanly!
    con = sqlite3.connect(bad_db)
    con.execute("UPDATE customer SET Money = 0 WHERE CustomerID = 7")
    con.commit()
    con.close()

    await asyncio.to_thread(run_alembic_upgrade, db_url, "head")
    con = sqlite3.connect(bad_db)
    rev_after = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    tables_after = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    orders_idxs = [r[1] for r in con.execute("PRAGMA index_list(orders)").fetchall()]
    con.close()
    from scripts.verify_schema import EXPECTED_REVISION

    assert rev_after == EXPECTED_REVISION
    assert not any(t.startswith("_alembic_tmp_") for t in tables_after)
    assert "idx_orders_customer_order_id" not in orders_idxs
