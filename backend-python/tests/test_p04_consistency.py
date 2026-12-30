from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select, update

from alembic import command
from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_engine,
    get_session_factory,
    run_alembic_upgrade,
)
from app.core.exceptions import AppError
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import CartItem, Inventory, Order, Product
from app.modules.trade.service import (
    close_expired_orders,
    create_order_from_cart,
    reset_sweep_backoff,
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
async def p04_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "p04_test.db"
    idx_dir = tmp_path / "p04_idx"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    monkeypatch.setenv("ORDER_TTL_SECONDS", "900")
    monkeypatch.setenv("JWT_SECRET", "p04-isolated-test-secret-key-at-least-32-chars")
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


async def test_p04_stale_checkout_blocked_when_cart_row_id_reused(p04_env) -> None:
    client, _, _ = p04_env
    h = await _login(client, "demo_buyer", "DemoBuyer#2026")
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=0, sold=0))

    # 1. Add item -> preview -> capture token #1
    await _add_cart(client, h, 101, 1, "默认规格")
    cart1 = (await client.get("/api/v1/cart/items", headers=h)).json()["items"]
    assert len(cart1) == 1
    cid1 = int(cart1[0]["cart_item_id"])
    tok1 = cart1[0]["item_token"]
    assert isinstance(tok1, str) and len(tok1) >= 16

    pv1 = (await client.post("/api/v1/orders/preview", headers=h, json={"cart_item_ids": [cid1]})).json()
    pv_item1 = pv1["items"][0]
    assert pv_item1["item_token"] == tok1

    exp_item_1 = {
        "cart_item_id": cid1,
        "item_token": tok1,
        "product_id": pv_item1["product_id"],
        "merchant_id": pv_item1["merchant_id"],
        "quantity": pv_item1["quantity"],
        "unit_price_cents": pv_item1["unit_price_cents"],
        "selected_options": pv_item1["selected_options"],
    }

    # 2. First checkout consumes row cid1
    r1 = await client.post(
        "/api/v1/orders",
        headers={**h, "Idempotency-Key": "p04_stale_first_001"},
        json={
            "cart_item_ids": [cid1],
            "expected_total_cents": pv1["total_cents"],
            "expected_items": [exp_item_1],
        },
    )
    assert r1.status_code == 200, r1.text
    order1_id = r1.json()["order"]["order_id"]

    # 3. User re-adds exact same product/qty/options -> SQLite reuses cid1, but item_token MUST be new!
    await _add_cart(client, h, 101, 1, "默认规格")
    cart2 = (await client.get("/api/v1/cart/items", headers=h)).json()["items"]
    assert len(cart2) == 1
    cid2 = int(cart2[0]["cart_item_id"])
    tok2 = cart2[0]["item_token"]
    assert cid2 == cid1, "Expected SQLite rowid reuse to simulate real browser reproduction"
    assert tok2 != tok1

    # 4. Stale checkout tab submits NEW idem key with old tok1 -> MUST be blocked 409 CHECKOUT_ITEM_MISMATCH!
    r_stale = await client.post(
        "/api/v1/orders",
        headers={**h, "Idempotency-Key": "p04_stale_second_002"},
        json={
            "cart_item_ids": [cid1],
            "expected_total_cents": pv1["total_cents"],
            "expected_items": [exp_item_1],
        },
    )
    assert r_stale.status_code == 409, r_stale.text
    assert r_stale.json()["code"] == "CHECKOUT_ITEM_MISMATCH"
    assert r_stale.json()["details"]["expected_item_token"] == tok1
    assert r_stale.json()["details"]["actual_item_token"] == tok2

    # 5. Re-submitting order #1's SAME idem key with tok1 still cleanly replays order #1 without touching tok2
    r_replay = await client.post(
        "/api/v1/orders",
        headers={**h, "Idempotency-Key": "p04_stale_first_001"},
        json={
            "cart_item_ids": [cid1],
            "expected_total_cents": pv1["total_cents"],
            "expected_items": [exp_item_1],
        },
    )
    assert r_replay.status_code == 200, r_replay.text
    assert r_replay.json()["idempotent_replay"] is True
    assert r_replay.json()["order"]["order_id"] == order1_id

    async with sf() as db:
        orders = list((await db.execute(select(Order))).scalars().all())
        inv = await db.get(Inventory, 101)
        remaining_cart = list((await db.execute(select(CartItem))).scalars().all())
    assert len(orders) == 1
    assert (inv.available, inv.reserved, inv.sold) == (9, 1, 0)
    assert len(remaining_cart) == 1 and remaining_cart[0].item_token == tok2


async def test_p04_item_token_rotates_on_quantity_update_and_confirm_merge(p04_env) -> None:
    client, _, _ = p04_env
    h = await _login(client, "demo_buyer", "DemoBuyer#2026")
    await _add_cart(client, h, 101, 1, "默认规格")

    def _get_item_sync(resp) -> dict:
        assert resp.status_code == 200, resp.text
        return resp.json()["items"][0]

    it1 = _get_item_sync(await client.get("/api/v1/cart/items", headers=h))
    cid = int(it1["cart_item_id"])
    tok1 = it1["item_token"]

    # Update qty 1 -> 2 -> 1 (ABA sequence)
    u1 = await client.put(f"/api/v1/cart/items/{cid}", headers=h, json={"quantity": 2})
    assert u1.status_code == 200, u1.text
    tok2 = _get_item_sync(await client.get("/api/v1/cart/items", headers=h))["item_token"]
    assert tok2 != tok1

    u2 = await client.put(f"/api/v1/cart/items/{cid}", headers=h, json={"quantity": 1})
    assert u2.status_code == 200, u2.text
    tok3 = _get_item_sync(await client.get("/api/v1/cart/items", headers=h))["item_token"]
    assert tok3 not in (tok1, tok2)

    # Confirm-add merge rotates token again
    await _add_cart(client, h, 101, 1, "默认规格")
    it4 = _get_item_sync(await client.get("/api/v1/cart/items", headers=h))
    assert it4["quantity"] == 2
    tok4 = it4["item_token"]
    assert tok4 not in (tok1, tok2, tok3)

    # Explicitly passing empty item_token="" MUST also be rejected
    pv = (await client.post("/api/v1/orders/preview", headers=h, json={"cart_item_ids": [cid]})).json()["items"][0]
    r_empty = await client.post(
        "/api/v1/orders",
        headers={**h, "Idempotency-Key": "p04_empty_token_001"},
        json={
            "cart_item_ids": [cid],
            "expected_items": [
                {
                    "cart_item_id": cid,
                    "item_token": "",
                    "product_id": pv["product_id"],
                    "merchant_id": pv["merchant_id"],
                    "quantity": pv["quantity"],
                    "unit_price_cents": pv["unit_price_cents"],
                    "selected_options": pv["selected_options"],
                }
            ],
        },
    )
    assert r_empty.status_code == 409, r_empty.text
    assert r_empty.json()["code"] == "CHECKOUT_ITEM_MISMATCH"


@pytest.mark.parametrize("use_expected_items", [False, True])
async def test_p04_same_idempotency_key_commit_between_idem_and_cart_reads_replays_200(
    p04_env, use_expected_items: bool
) -> None:
    client, db_file, _ = p04_env
    h = await _login(client, "demo_buyer", "DemoBuyer#2026")
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=0, sold=0))

    await _add_cart(client, h, 101, 1, "默认规格")
    cart_item = (await client.get("/api/v1/cart/items", headers=h)).json()["items"][0]
    cid = int(cart_item["cart_item_id"])
    tok = cart_item["item_token"]
    pv = (await client.post("/api/v1/orders/preview", headers=h, json={"cart_item_ids": [cid]})).json()
    pv_it = pv["items"][0]
    shared_key = f"p04_race_404_{'exp' if use_expected_items else 'raw'}"

    exp_payload = (
        [
            {
                "cart_item_id": cid,
                "item_token": tok,
                "product_id": pv_it["product_id"],
                "merchant_id": pv_it["merchant_id"],
                "quantity": pv_it["quantity"],
                "unit_price_cents": pv_it["unit_price_cents"],
                "selected_options": pv_it["selected_options"],
            }
        ]
        if use_expected_items
        else None
    )

    # Simulate Process A winning and committing right AFTER Process B reads IdempotencyKey (None)
    # and BEFORE Process B reads CartItem (so Process B sees cart_snaps == []).
    engine = get_engine()
    injected = {"done": False}
    winner_order_id: dict[str, int] = {}

    def _commit_winner_between_reads(_conn, _cursor, statement, _params, _ctx, _em):
        sql_u = statement.upper()
        if not injected["done"] and "FROM IDEMPOTENCY_KEY" in sql_u:
            injected["done"] = True
            # Run a real synchronous commit on a second SQLite connection to mirror Process A!
            import json

            from app.core.security import sha256_hex

            env = {
                "customer_id": 1,
                "cart_item_ids": [cid],
                "item_overrides": [],
                "expected_total_cents": int(pv["total_cents"]),
            }
            if use_expected_items:
                env["expected_items"] = [
                    [
                        cid,
                        int(pv_it["product_id"]),
                        int(pv_it["merchant_id"]),
                        int(pv_it["quantity"]),
                        int(pv_it["unit_price_cents"]),
                        pv_it["selected_options"],
                        tok,
                    ]
                ]
            req_hash = sha256_hex(json.dumps(env, separators=(",", ":"), sort_keys=True))
            payload_json = json.dumps(
                {"envelope": env, "resolved_items": [[cid, int(pv_it["product_id"]), int(pv_it["quantity"])]]},
                separators=(",", ":"),
                sort_keys=True,
            )
            wcon = sqlite3.connect(db_file)
            try:
                wcon.execute("PRAGMA foreign_keys=ON")
                wcon.execute("DELETE FROM cartitem WHERE CartItemID = ?", (cid,))
                wcon.execute("UPDATE inventory SET available = available - 1, reserved = reserved + 1 WHERE product_id = 101")
                cur = wcon.execute(
                    "INSERT INTO orders (OrderNo, CustomerID, MerchantID, TotalPrice, Status, ExpiresAt) "
                    "VALUES (?, 1, ?, ?, 'PENDING', '2099-01-01 00:00:00.000000')",
                    (f"ORDP04RACE{1 if use_expected_items else 2}", int(pv_it["merchant_id"]), int(pv["total_cents"])),
                )
                oid = int(cur.lastrowid)
                winner_order_id["id"] = oid
                wcon.execute(
                    "INSERT INTO orderitem (OrderID, ProductID, ProductNameSnapshot, Quantity, Price) "
                    "VALUES (?, ?, 'race_cup', 1, ?)",
                    (oid, int(pv_it["product_id"]), int(pv_it["unit_price_cents"])),
                )
                wcon.execute(
                    "INSERT INTO idempotency_key (customer_id, idem_key, request_hash, request_payload_json, order_id) "
                    "VALUES (1, ?, ?, ?, ?)",
                    (shared_key, req_hash, payload_json, oid),
                )
                wcon.commit()
            finally:
                wcon.close()

    event.listen(engine.sync_engine, "after_cursor_execute", _commit_winner_between_reads)
    try:
        body: dict = {"cart_item_ids": [cid], "expected_total_cents": pv["total_cents"]}
        if exp_payload is not None:
            body["expected_items"] = exp_payload
        resp = await client.post(
            "/api/v1/orders",
            headers={**h, "Idempotency-Key": shared_key},
            json=body,
        )
    finally:
        event.remove(engine.sync_engine, "after_cursor_execute", _commit_winner_between_reads)

    assert injected["done"] is True
    assert resp.status_code == 200, resp.text
    assert resp.json()["idempotent_replay"] is True
    assert resp.json()["order"]["order_id"] == winner_order_id["id"]

    async with sf() as db:
        assert len((await db.execute(select(Order))).scalars().all()) == 1
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved, inv.sold) == (9, 1, 0)


@pytest.mark.parametrize("mutation", ["price_increase", "delist"])
async def test_p04_live_product_recheck_rolls_back_on_price_increase_or_delist(p04_env, mutation: str) -> None:
    _, db_file, _ = p04_env
    sf = get_session_factory()
    async with sf() as db, db.begin():
        await db.execute(update(Inventory).where(Inventory.product_id == 101).values(available=10, reserved=0, sold=0))
        prod = await db.get(Product, 101)
        orig_price = int(prod.price)
        ci = CartItem(customer_id=1, product_id=101, quantity=1, selected_options="默认规格")
        db.add(ci)
        await db.flush()
        cid = int(ci.cart_item_id)

    engine = get_engine()
    injected = {"done": False}

    def _mutate_product_before_write(_conn, _cursor, statement, _params, _ctx, _em):
        if not injected["done"] and statement.lstrip().upper().startswith("DELETE FROM CARTITEM"):
            injected["done"] = True
            wcon = sqlite3.connect(db_file)
            try:
                if mutation == "price_increase":
                    wcon.execute("UPDATE product SET Price = Price + 5000 WHERE ProductID = 101")
                else:
                    wcon.execute("UPDATE product SET IsActive = 0 WHERE ProductID = 101")
                wcon.commit()
            finally:
                wcon.close()

    event.listen(engine.sync_engine, "before_cursor_execute", _mutate_product_before_write)
    try:
        with pytest.raises(AppError) as exc_info:
            async with sf() as db:
                await create_order_from_cart(
                    db,
                    customer_id=1,
                    idem_key=f"p04_live_recheck_{mutation}",
                    cart_item_ids=[cid],
                    expected_total_cents=orig_price,
                )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _mutate_product_before_write)

    assert injected["done"] is True
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == ("PRICE_CHANGED" if mutation == "price_increase" else "PRODUCT_DELISTED")

    async with sf() as db:
        # Cart row MUST be restored by rollback, 0 orders created, 0 inventory reserved!
        assert await db.get(CartItem, cid) is not None
        assert len((await db.execute(select(Order))).scalars().all()) == 0
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved, inv.sold) == (10, 0, 0)


async def test_p04_close_expired_orders_mixed_timestamp_precision_single_sweep(p04_env) -> None:
    _, db_file, _ = p04_env
    sf = get_session_factory()
    now = datetime(2026, 12, 30, 5, 0, 1, 200)  # .000200 (sub-millisecond)

    # Seed 5 expired orders with mixed raw SQLite formats + 2 non-expired orders (including sub-ms future)
    con = sqlite3.connect(db_file)
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("UPDATE inventory SET available = 10, reserved = 7, sold = 0 WHERE product_id = 101")
        rows = [
            ("ORDP04TS1", "2026-12-30 05:00:00"),
            ("ORDP04TS2", "2026-12-30 05:00:00.000000"),
            ("ORDP04TS3", "2026-12-30 05:00:00"),
            ("ORDP04TS4", "2026-12-30 05:00:00.000500"),
            ("ORDP04TS5", "2026-12-30T05:00:00"),
            ("ORDP04FUT_SUBMS", "2026-12-30 05:00:01.000700"),
            ("ORDP04FUT_LATER", "2026-12-30 05:00:01.900000"),
        ]
        expired_ids = []
        future_ids = []
        for ono, exp_str in rows:
            cur = con.execute(
                "INSERT INTO orders (OrderNo, CustomerID, MerchantID, TotalPrice, Status, ExpiresAt) "
                "VALUES (?, 1, 1, 12900, 'PENDING', ?)",
                (ono, exp_str),
            )
            oid = int(cur.lastrowid)
            con.execute(
                "INSERT INTO orderitem (OrderID, ProductID, ProductNameSnapshot, Quantity, Price) "
                "VALUES (?, 101, 'cup', 1, 12900)",
                (oid,),
            )
            if ono.startswith("ORDP04FUT"):
                future_ids.append(oid)
            else:
                expired_ids.append(oid)
        con.commit()
    finally:
        con.close()

    # ONE single sweep call with batch_size=2 MUST close all 5 expired orders and leave both future orders PENDING!
    async with sf() as db:
        sweep = await close_expired_orders(db, now_override=now, batch_size=2, max_batches=10)
    assert sorted(sweep.closed_order_ids) == sorted(expired_ids)

    async with sf() as db:
        for oid in expired_ids:
            assert (await db.get(Order, oid)).status == "CLOSED_TIMEOUT"
        for oid in future_ids:
            assert (await db.get(Order, oid)).status == "PENDING"
        inv = await db.get(Inventory, 101)
        assert (inv.available, inv.reserved, inv.sold) == (15, 2, 0)


@pytest.mark.parametrize("start_mode", ["e03c5d8a2b14", "f14d6e9b3c25_with_idx", "f14d6e9b3c25_without_idx"])
async def test_p04_alembic_upgrade_from_all_three_starting_states(tmp_path: Path, start_mode: str) -> None:
    db_file = tmp_path / f"mig_{start_mode}.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"

    if start_mode == "e03c5d8a2b14":
        await asyncio.to_thread(run_alembic_upgrade, db_url, "e03c5d8a2b14")
    else:
        await asyncio.to_thread(run_alembic_upgrade, db_url, "f14d6e9b3c25")

    con = sqlite3.connect(db_file)
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("INSERT INTO customer (CustomerID, CustomerName, Password, Money) VALUES (1, 'c1', 'h', 5000)")
    con.execute("INSERT INTO merchant (MerchantID, MerchantName, Password) VALUES (1, 'm1', 'h')")
    con.execute("INSERT INTO productcategory (CategoryID, CategoryName) VALUES (10, 'cat')")
    con.execute(
        "INSERT INTO product (ProductID, CategoryID, MerchantID, ProductName, Description, Price, IsActive, Version) "
        "VALUES (100, 10, 1, 'cup', 'd', 9900, 1, 1)"
    )
    con.execute("INSERT INTO cartitem (CustomerID, ProductID, Quantity, SelectedOptions) VALUES (1, 100, 2, '默认规格')")
    if start_mode == "f14d6e9b3c25_without_idx":
        # Simulate a DB migrated by 8d5bad1c where idx_orders_customer_order_id was already omitted.
        con.execute("DROP INDEX IF EXISTS idx_orders_customer_order_id")
    elif start_mode == "f14d6e9b3c25_with_idx":
        idxs = [r[1] for r in con.execute("PRAGMA index_list(orders)").fetchall()]
        assert "idx_orders_customer_order_id" in idxs
    con.commit()
    con.close()

    await asyncio.to_thread(run_alembic_upgrade, db_url, "head")

    con2 = sqlite3.connect(db_file)
    rev = con2.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    order_idxs = [r[1] for r in con2.execute("PRAGMA index_list(orders)").fetchall()]
    cart_cols = {r[1]: r for r in con2.execute("PRAGMA table_info(cartitem)").fetchall()}
    tok_val = con2.execute("SELECT item_token FROM cartitem WHERE CustomerID=1").fetchone()[0]
    cart_uq_idxs = []
    for idx_row in con2.execute("PRAGMA index_list(cartitem)").fetchall():
        if int(idx_row[2]) == 1:
            cols = [c[2] for c in con2.execute(f"PRAGMA index_info('{idx_row[1]}')").fetchall()]
            if cols == ["item_token"]:
                cart_uq_idxs.append(idx_row[1])
    con2.close()

    from scripts.verify_schema import EXPECTED_REVISION

    assert rev == EXPECTED_REVISION
    assert "idx_orders_customer_order_id" not in order_idxs
    assert "item_token" in cart_cols and int(cart_cols["item_token"][3]) == 1  # NOT NULL
    assert isinstance(tok_val, str) and len(tok_val) >= 16
    assert cart_uq_idxs == ["ix_cartitem_item_token"]

    # Round-trip downgrade -> upgrade head works cleanly
    def _downgrade() -> None:
        backend_root = Path(__file__).resolve().parents[1]
        cfg = Config(str(backend_root / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_root / "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)
        cfg.attributes["database_url"] = db_url
        cfg.attributes["configure_logger"] = False
        command.downgrade(cfg, "f14d6e9b3c25")

    await asyncio.to_thread(_downgrade)
    await asyncio.to_thread(run_alembic_upgrade, db_url, "head")
    con3 = sqlite3.connect(db_file)
    rev3 = con3.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    con3.close()
    assert rev3 == EXPECTED_REVISION
