from __future__ import annotations

import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    Table,
    and_,
    delete,
    event,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_engine,
    get_session_factory,
    run_alembic_upgrade,
)
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import CartItem, Customer, IdempotencyKey, Inventory, Order, OrderItem
from app.modules.trade.service import (
    build_reconcile_report,
    close_expired_orders,
    reset_sweep_backoff,
)
from scripts.seed_data import seed_if_empty, seed_policies_if_empty
from scripts.verify_schema import EXPECTED_REVISION, verify_postgres_db

DEFAULT_TEST_PG_URL = "postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping_test"
TEST_PG_URL = os.getenv("TEST_POSTGRES_URL", DEFAULT_TEST_PG_URL)


def _alembic_cfg(url: str) -> Config:
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["database_url"] = url
    cfg.attributes["configure_logger"] = False
    return cfg


async def _ensure_pg_available(url: str) -> None:
    if os.getenv("SKIP_POSTGRES_TESTS", "").lower() in ("1", "true", "yes"):
        pytest.skip("SKIP_POSTGRES_TESTS enabled")
    eng = create_async_engine(url, pool_pre_ping=True)
    try:
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL test database unreachable ({type(exc).__name__})")
    finally:
        await eng.dispose()


async def _reset_pg_schema(url: str) -> None:
    eng = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with eng.connect() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.execute(text("GRANT ALL ON SCHEMA public TO CURRENT_USER"))
    finally:
        await eng.dispose()


async def _login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_cart(
    client: AsyncClient,
    headers: dict[str, str],
    product_id: int,
    qty: int,
    selected_options: str = "默认规格",
) -> dict:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=headers,
        json={"product_id": product_id, "quantity": qty, "selected_options": selected_options},
    )
    assert prev.status_code == 200, prev.text
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=headers,
        json={"confirmation_token": prev.json()["confirmation_token"]},
    )
    assert conf.status_code == 200, conf.text
    return conf.json()


@pytest.fixture
async def pg_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)

    idx_dir = tmp_path / "pg_search_idx"
    monkeypatch.setenv("DATABASE_URL", TEST_PG_URL)
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    monkeypatch.setenv("ORDER_TTL_SECONDS", "900")
    monkeypatch.setenv("JWT_SECRET", "p11-postgres-test-secret-key-at-least-32-chars")
    get_settings.cache_clear()
    clear_revoked_tokens()
    reset_sweep_backoff()
    await dispose_engine()

    app = create_app()
    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        yield client

    reset_sweep_backoff()
    clear_revoked_tokens()
    await dispose_engine()
    get_settings.cache_clear()


async def test_p11_alembic_full_upgrade_downgrade_roundtrip_on_postgres() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)

    # Upgrade on a bare public schema (no pre-existing extensions -> verifies migration self-installs vector/pgcrypto)
    await asyncio.to_thread(run_alembic_upgrade, TEST_PG_URL, "head")

    eng = create_async_engine(TEST_PG_URL)
    try:
        async with eng.connect() as conn:
            rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev == EXPECTED_REVISION
            exts = {
                str(r[0])
                for r in (
                    await conn.execute(
                        text("SELECT extname FROM pg_extension WHERE extname IN ('vector', 'pgcrypto')")
                    )
                ).all()
            }
            assert exts == {"vector", "pgcrypto"}
            tables = {
                str(r[0])
                for r in (
                    await conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            }
            assert "orders" in tables and "cartitem" in tables and "product" in tables
    finally:
        await eng.dispose()

    # Downgrade all the way to base and re-upgrade cleanly to head
    await asyncio.to_thread(lambda: command.downgrade(_alembic_cfg(TEST_PG_URL), "base"))

    eng2 = create_async_engine(TEST_PG_URL)
    try:
        async with eng2.connect() as conn:
            remaining = [
                str(r[0])
                for r in (
                    await conn.execute(
                        text(
                            "SELECT tablename FROM pg_tables "
                            "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
                        )
                    )
                ).all()
            ]
            assert remaining == []
    finally:
        await eng2.dispose()

    await asyncio.to_thread(run_alembic_upgrade, TEST_PG_URL, "head")
    eng3 = create_async_engine(TEST_PG_URL)
    try:
        async with eng3.connect() as conn:
            rev_final = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev_final == EXPECTED_REVISION
    finally:
        await eng3.dispose()


async def test_p11_pgvector_extension_and_asyncpg_codec(pg_app_env) -> None:
    _ = pg_app_env
    eng = get_engine()
    meta = MetaData()
    vec_tbl = Table(
        "p11_tmp_vec_probe",
        meta,
        Column("id", Integer, primary_key=True),
        Column("embedding", Vector(3)),
    )
    async with eng.begin() as conn:
        ext_ver = (
            await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
        ).scalar_one()
        major, minor = (int(p) for p in str(ext_ver).split(".")[:2])
        assert (major, minor) >= (0, 5), f"pgvector version too old: {ext_ver}"

        await conn.run_sync(lambda sc: vec_tbl.create(sc, checkfirst=True))
        await conn.execute(
            insert(vec_tbl),
            [
                {"id": 1, "embedding": [1.0, 0.0, 0.0]},
                {"id": 2, "embedding": [0.0, 1.0, 0.0]},
                {"id": 3, "embedding": [0.9, 0.1, 0.0]},
            ],
        )
        rows = (
            await conn.execute(
                select(
                    vec_tbl.c.id,
                    vec_tbl.c.embedding.cosine_distance([1.0, 0.0, 0.0]).label("dist"),
                ).order_by("dist")
            )
        ).all()
        assert [int(r.id) for r in rows] == [1, 3, 2]
        assert float(rows[0].dist) == pytest.approx(0.0, abs=1e-6)
        assert float(rows[1].dist) < float(rows[2].dist)
        await conn.run_sync(lambda sc: vec_tbl.drop(sc, checkfirst=True))

    # Also verify raw asyncpg + pgvector.asyncpg.register_vector binary codec with Python lists
    import asyncpg
    from pgvector.asyncpg import register_vector

    raw_dsn = TEST_PG_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    raw_conn = await asyncpg.connect(raw_dsn)
    try:
        await register_vector(raw_conn)
        await raw_conn.execute("CREATE TEMP TABLE p11_raw_vec (id int, v vector(3))")
        await raw_conn.execute("INSERT INTO p11_raw_vec VALUES ($1, $2)", 1, [1.0, 0.0, 0.0])
        await raw_conn.execute("INSERT INTO p11_raw_vec VALUES ($1, $2)", 2, [0.0, 1.0, 0.0])
        nearest = await raw_conn.fetchval(
            "SELECT id FROM p11_raw_vec ORDER BY v <=> $1 LIMIT 1",
            [0.95, 0.05, 0.0],
        )
        assert nearest == 1
    finally:
        await raw_conn.close()


async def test_p11_seed_idempotent_and_sequence_sync(pg_app_env) -> None:
    _ = pg_app_env
    # Second seed call must be a clean no-op
    second_seed = await seed_if_empty()
    assert second_seed is None
    second_pol = await seed_policies_if_empty()
    assert second_pol == 0

    sf = get_session_factory()
    async with sf() as db, db.begin():
        new_cust = Customer(
            customer_name=f"pg_seq_buyer_{secrets.token_hex(4)}",
            password="hashed_placeholder_password",
            money=10000,
        )
        db.add(new_cust)
        await db.flush()
        assert new_cust.customer_id is not None and int(new_cust.customer_id) > 2
        # Clean up test customer row so counts stay clean
        await db.execute(delete(Customer).where(Customer.customer_id == new_cust.customer_id))


async def test_p11_health_ready_and_verify_schema_on_postgres(pg_app_env) -> None:
    client = pg_app_env

    h = await client.get("/health")
    assert h.status_code == 200, h.text
    assert h.json()["version"].endswith("-postgresql")

    r = await client.get("/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dialect"] == "postgresql"
    assert body["pgvector_enabled"] is True
    assert body["migration_version"] == EXPECTED_REVISION

    report = await verify_postgres_db(TEST_PG_URL)
    assert report["ok"] is True, report["errors"]
    assert report["server_major_version"] >= 16
    assert report["pgvector_enabled"] is True
    assert report["pgvector_cast_ok"] is True
    assert report["revision"] == EXPECTED_REVISION
    assert report["idx_orders_customer_order_id_present"] is False
    assert report["idx_orders_pending_expires_pg_present"] is True
    assert report["idx_product_active_cat_price_present"] is True
    assert report["cartitem_item_token_unique_indexes"] == ["ix_cartitem_item_token"]


async def test_p11_end_to_end_trade_concurrent_idempotency_and_reconcile_on_postgres(pg_app_env) -> None:
    client = pg_app_env
    h = await _login(client, "demo_buyer", "DemoBuyer#2026")
    sf = get_session_factory()

    # Reset inventory on product 101 deterministically
    async with sf() as db, db.begin():
        await db.execute(
            update(Inventory).where(Inventory.product_id == 101).values(available=20, reserved=0, sold=0)
        )

    # 1. Verify catalog & search work on PostgreSQL
    cat_r = await client.get("/api/v1/catalog/products/101")
    assert cat_r.status_code == 200, cat_r.text
    sr = await client.post("/api/v1/search", json={"query": "茶水分离杯", "limit": 5})
    assert sr.status_code == 200, sr.text
    assert len(sr.json()["items"]) >= 1

    # 2. Add to cart via confirmation flow & check concurrent checkout idempotency WITHOUT Python lock
    await _add_cart(client, h, 101, 2, "默认规格")
    cart_items = (await client.get("/api/v1/cart/items", headers=h)).json()["items"]
    assert len(cart_items) == 1
    cid = int(cart_items[0]["cart_item_id"])
    tok = cart_items[0]["item_token"]
    assert isinstance(tok, str) and len(tok) == 32

    pv = (await client.post("/api/v1/orders/preview", headers=h, json={"cart_item_ids": [cid]})).json()
    pv_it = pv["items"][0]
    assert pv_it["item_token"] == tok

    shared_key = "p11_pg_burst_idem_001"
    payload = {
        "cart_item_ids": [cid],
        "expected_total_cents": pv["total_cents"],
        "expected_items": [
            {
                "cart_item_id": cid,
                "item_token": tok,
                "product_id": pv_it["product_id"],
                "merchant_id": pv_it["merchant_id"],
                "quantity": pv_it["quantity"],
                "unit_price_cents": pv_it["unit_price_cents"],
                "selected_options": pv_it["selected_options"],
            }
        ],
    }

    async def _submit_once():
        return await client.post(
            "/api/v1/orders",
            headers={**h, "Idempotency-Key": shared_key},
            json=payload,
        )

    responses = await asyncio.gather(*[_submit_once() for _ in range(10)])
    statuses = [resp.status_code for resp in responses]
    assert statuses == [200] * 10, f"Unexpected statuses: {statuses}, bodies: {[x.text for x in responses]}"
    replays = [resp.json()["idempotent_replay"] for resp in responses]
    assert replays.count(False) == 1, f"Expected 1 creator + 9 replays, got {replays}"
    assert replays.count(True) == 9
    order_ids = {int(resp.json()["order"]["order_id"]) for resp in responses}
    assert len(order_ids) == 1
    created_order_id = next(iter(order_ids))

    async with sf() as db:
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved, inv.sold) == (18, 2, 0)

    # 3. Verify P0.4 Medium Edge Case #1 fix on PG: winner committed AND user re-added reusing CartItemID
    #    with a new item_token between loser's SELECT idempotency_key and SELECT cartitem -> replays 200!
    await _add_cart(client, h, 101, 1, "默认规格")
    readded_item = (await client.get("/api/v1/cart/items", headers=h)).json()["items"][0]
    readded_cid = int(readded_item["cart_item_id"])
    readded_tok = readded_item["item_token"]

    # Force CartItemID reuse to match original cid deterministically for testing the race branch
    async with sf() as db, db.begin():
        await db.execute(
            update(CartItem)
            .where(CartItem.cart_item_id == readded_cid)
            .values(cart_item_id=cid, item_token=secrets.token_hex(16))
        )
    assert readded_tok != tok

    engine = get_engine()
    injected = {"done": False}

    def _intercept_first_idem_select(_conn, _cursor, statement, parameters, _ctx, _em):
        if (
            not injected["done"]
            and "FROM idempotency_key" in statement
            and "idem_key =" in statement
        ):
            injected["done"] = True
            # Return non-matching key on ONLY the first SELECT so Step 1 sees None while row exists for Step 3 rollback replay
            return statement.replace("idempotency_key.idem_key =", "idempotency_key.idem_key = 'NO_MATCH_SENTINEL' AND idempotency_key.idem_key ="), parameters
        return statement, parameters

    event.listen(engine.sync_engine, "before_cursor_execute", _intercept_first_idem_select, retval=True)
    try:
        edge_resp = await client.post(
            "/api/v1/orders",
            headers={**h, "Idempotency-Key": shared_key},
            json=payload,
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _intercept_first_idem_select)

    assert injected["done"] is True
    assert edge_resp.status_code == 200, edge_resp.text
    assert edge_resp.json()["idempotent_replay"] is True
    assert int(edge_resp.json()["order"]["order_id"]) == created_order_id

    # Clean up the re-added cart item via cancel/delete after checking it was preserved
    async with sf() as db:
        preserved = await db.get(CartItem, cid)
        assert preserved is not None
    await client.delete(f"/api/v1/cart/items/{cid}", headers=h)

    # 4. Mock Pay -> PAID
    pay_r = await client.post(
        f"/api/v1/orders/{created_order_id}/pay/mock",
        headers=h,
        json={"simulated_outcome": "succeeded", "event_id": "p11_pg_ev_001"},
    )
    assert pay_r.status_code == 200, pay_r.text
    assert pay_r.json()["order"]["status"] == "PAID"

    async with sf() as db:
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved, inv.sold) == (18, 0, 2)

    # 5. Cancel flow -> CANCELLED + inventory released
    await _add_cart(client, h, 101, 1, "默认规格")
    c2_items = (await client.get("/api/v1/cart/items", headers=h)).json()["items"]
    c2_id = int(c2_items[0]["cart_item_id"])
    r_ord2 = await client.post(
        "/api/v1/orders",
        headers={**h, "Idempotency-Key": "p11_pg_cancel_001"},
        json={"cart_item_ids": [c2_id]},
    )
    assert r_ord2.status_code == 200, r_ord2.text
    oid2 = int(r_ord2.json()["order"]["order_id"])
    cancel_r = await client.post(
        f"/api/v1/orders/{oid2}/cancel",
        headers=h,
        json={"reason": "P1.1 cancel test"},
    )
    assert cancel_r.status_code == 200, cancel_r.text
    assert cancel_r.json()["status"] == "CANCELLED"

    # 6. Expired order timeout sweep + EXPLAIN check for partial index idx_orders_pending_expires_pg
    past = datetime.now(UTC).replace(tzinfo=None, microsecond=0) - timedelta(seconds=120)
    async with sf() as db, db.begin():
        await db.execute(
            update(Inventory).where(Inventory.product_id == 101).values(available=17, reserved=1, sold=2)
        )
        exp_ord = Order(
            order_no="ORDP11EXPIRED01",
            customer_id=1,
            merchant_id=1,
            total_price=12900,
            status="PENDING",
            expires_at=past,
        )
        db.add(exp_ord)
        await db.flush()
        exp_oid = int(exp_ord.order_id)
        db.add(
            OrderItem(
                order_id=exp_oid,
                product_id=101,
                product_name_snapshot="便携茶水分离杯 350mL",
                quantity=1,
                price=12900,
            )
        )

    async with sf() as db:
        sweep = await close_expired_orders(db, batch_size=10)
        assert exp_oid in sweep.closed_order_ids

    async with sf() as db, db.begin():
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        explain_rows = [
            str(r[0])
            for r in (
                await db.execute(
                    text(
                        'EXPLAIN SELECT "OrderID" FROM orders '
                        'WHERE "Status" = \'PENDING\' AND "ExpiresAt" <= NOW() '
                        'ORDER BY "ExpiresAt" ASC, "OrderID" ASC LIMIT 100'
                    )
                )
            ).all()
        ]
        assert any("idx_orders_pending_expires_pg" in line for line in explain_rows), explain_rows

    # 7. Verify REPEATABLE READ READ ONLY reconcile snapshot on PG 16
    async with sf() as db:
        bind = db.get_bind()
        assert isinstance(bind, Engine)
        async_eng = AsyncEngine(bind)
        async with async_eng.connect() as raw_conn:
            rr_conn = await raw_conn.execution_options(
                isolation_level="REPEATABLE READ",
                postgresql_readonly=True,
            )
            try:
                iso = (await rr_conn.execute(text("SHOW transaction_isolation"))).scalar_one()
                ro = (await rr_conn.execute(text("SHOW transaction_read_only"))).scalar_one()
                assert iso == "repeatable read"
                assert ro == "on"
            finally:
                await rr_conn.rollback()

        rep = await build_reconcile_report(db)
        assert rep.all_inventory_balanced is True, rep.mismatched_products
        assert rep.paid_orders_count == 1
        assert rep.cancelled_or_timeout_orders_count == 2
        assert rep.pending_orders_count == 0
        assert rep.anomaly_events_count == 0
        # Sanity check idempotency key row exists
        assert (
            await db.execute(
                select(IdempotencyKey).where(
                    and_(IdempotencyKey.customer_id == 1, IdempotencyKey.idem_key == shared_key)
                )
            )
        ).scalar_one_or_none() is not None
