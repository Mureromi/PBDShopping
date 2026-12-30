from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.config import get_settings
from app.core.database import (
    dispose_engine,
    get_session_factory,
    run_alembic_upgrade,
)
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import (
    Customer,
    Inventory,
    Merchant,
    MerchantProfile,
    Product,
    ProductSku,
    User,
    UserAddress,
    UserRole,
)
from app.modules.trade.service import build_reconcile_report, reset_sweep_backoff
from scripts.verify_schema import EXPECTED_REVISION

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


async def _login(
    client: AsyncClient,
    username: str,
    password: str,
    role: str | None = None,
) -> tuple[dict[str, str], dict]:
    payload: dict[str, object] = {"username": username, "password": password}
    if role is not None:
        payload["role"] = role
    r = await client.post("/api/v1/auth/login", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    return {"Authorization": f"Bearer {body['access_token']}"}, body


async def _add_sku_to_cart(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    product_id: int,
    sku_id: int,
    quantity: int = 1,
) -> dict:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=headers,
        json={"product_id": product_id, "sku_id": sku_id, "quantity": quantity},
    )
    assert prev.status_code == 200, prev.text
    assert prev.json()["sku_id"] == sku_id
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=headers,
        json={"confirmation_token": prev.json()["confirmation_token"]},
    )
    assert conf.status_code == 200, conf.text
    data = conf.json()
    assert data["sku_id"] == sku_id
    return data


async def _assert_sku_inventory_conserved() -> None:
    sf = get_session_factory()
    async with sf() as db:
        invs = {
            int(inv.product_id): (int(inv.available), int(inv.reserved), int(inv.sold))
            for inv in (await db.execute(select(Inventory))).scalars().all()
        }
        sku_sums = (
            await db.execute(
                select(
                    ProductSku.product_id,
                    func.coalesce(func.sum(ProductSku.available), 0),
                    func.coalesce(func.sum(ProductSku.reserved), 0),
                    func.coalesce(func.sum(ProductSku.sold), 0),
                ).group_by(ProductSku.product_id)
            )
        ).all()
        assert len(sku_sums) == len(invs)
        for pid, sa, sr, ss in sku_sums:
            assert (int(sa), int(sr), int(ss)) == invs[int(pid)], (
                f"Conservation mismatch for product {pid}: sku={(sa, sr, ss)} vs inv={invs[int(pid)]}"
            )


@pytest.fixture
async def pg_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)

    idx_dir = tmp_path / "pg_p12_search_idx"
    monkeypatch.setenv("DATABASE_URL", TEST_PG_URL)
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    monkeypatch.setenv("ORDER_TTL_SECONDS", "900")
    monkeypatch.setenv("JWT_SECRET", "p12-postgres-test-secret-key-at-least-32-chars")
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


async def test_p12_auth_register_multirole_rbac_and_disable(pg_app_env: AsyncClient) -> None:
    client = pg_app_env

    # 1. Register new unified user
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "username": "p12_alice",
            "password": "AlicePassword#2026",
            "display_name": "Alice Test",
            "email": "alice_p12@example.com",
            "phone": "13900139001",
        },
    )
    assert reg.status_code == 201, reg.text
    reg_body = reg.json()
    alice_user = reg_body["user"]
    alice_uid = int(alice_user["account_user_id"])
    assert alice_user["role"] == "customer"
    assert alice_user["roles"] == ["customer"]
    assert alice_user["legacy_customer_id"] if "legacy_customer_id" in alice_user else alice_user["user_id"] > 0

    # Verify DB rows created across users, user_roles, customer
    sf = get_session_factory()
    async with sf() as db:
        u = await db.get(User, alice_uid)
        assert u is not None and u.legacy_customer_id == alice_user["user_id"]
        assert await db.get(Customer, u.legacy_customer_id) is not None
        roles = [
            r.role_code
            for r in (await db.execute(select(UserRole).where(UserRole.user_id == alice_uid))).scalars().all()
        ]
        assert roles == ["customer"]

    # Duplicate username & duplicate email return 409
    dup_u = await client.post(
        "/api/v1/auth/register",
        json={"username": "p12_alice", "password": "AnotherPassword#1"},
    )
    assert dup_u.status_code == 409
    dup_e = await client.post(
        "/api/v1/auth/register",
        json={
            "username": "p12_alice_2",
            "password": "AnotherPassword#1",
            "email": "alice_p12@example.com",
        },
    )
    assert dup_e.status_code == 409

    # Non-admin cannot access /admin/users
    alice_headers = {"Authorization": f"Bearer {reg_body['access_token']}"}
    assert (await client.get("/api/v1/admin/users", headers=alice_headers)).status_code == 403

    # 2. Admin lists users and grants merchant role -> creates merchant + merchant_profiles
    admin_headers, _ = await _login(client, "demo_admin", "DemoAdmin#2026", role="admin")
    users_resp = await client.get("/api/v1/admin/users", headers=admin_headers)
    assert users_resp.status_code == 200
    assert any(u["username"] == "p12_alice" for u in users_resp.json())

    grant = await client.post(
        f"/api/v1/admin/users/{alice_uid}/roles",
        headers=admin_headers,
        json={"role_code": "merchant", "action": "grant"},
    )
    assert grant.status_code == 200, grant.text
    grant_body = grant.json()
    assert sorted(grant_body["roles"]) == ["customer", "merchant"]
    assert grant_body["legacy_merchant_id"] is not None

    async with sf() as db:
        assert await db.get(Merchant, int(grant_body["legacy_merchant_id"])) is not None
        mp = await db.get(MerchantProfile, int(grant_body["legacy_merchant_id"]))
        assert mp is not None and mp.owner_user_id == alice_uid

    # Dual-role login with explicit role selector
    _, cust_login = await _login(client, "p12_alice", "AlicePassword#2026", role="customer")
    _, merch_login = await _login(client, "p12_alice", "AlicePassword#2026", role="merchant")
    assert cust_login["user"]["role"] == "customer"
    assert sorted(cust_login["user"]["roles"]) == ["customer", "merchant"]
    assert merch_login["user"]["role"] == "merchant"
    assert merch_login["user"]["user_id"] == grant_body["legacy_merchant_id"]

    # Revoke merchant succeeds; revoking last remaining role (customer) fails 400
    rev_m = await client.post(
        f"/api/v1/admin/users/{alice_uid}/roles",
        headers=admin_headers,
        json={"role_code": "merchant", "action": "revoke"},
    )
    assert rev_m.status_code == 200 and rev_m.json()["roles"] == ["customer"]

    rev_last = await client.post(
        f"/api/v1/admin/users/{alice_uid}/roles",
        headers=admin_headers,
        json={"role_code": "customer", "action": "revoke"},
    )
    assert rev_last.status_code == 400
    assert rev_last.json()["code"] == "CANNOT_REVOKE_LAST_ROLE"

    # 3. Disable user -> login rejected with 403 ACCOUNT_DISABLED; re-enable restores login
    dis = await client.patch(
        f"/api/v1/admin/users/{alice_uid}/status",
        headers=admin_headers,
        json={"status": "DISABLED"},
    )
    assert dis.status_code == 200 and dis.json()["status"] == "DISABLED"

    blocked = await client.post(
        "/api/v1/auth/login",
        json={"username": "p12_alice", "password": "AlicePassword#2026"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "ACCOUNT_DISABLED"

    en = await client.patch(
        f"/api/v1/admin/users/{alice_uid}/status",
        headers=admin_headers,
        json={"status": "ACTIVE"},
    )
    assert en.status_code == 200 and en.json()["status"] == "ACTIVE"
    await _login(client, "p12_alice", "AlicePassword#2026", role="customer")


async def test_p12_addresses_isolation_and_pg_partial_unique_index(pg_app_env: AsyncClient) -> None:
    client = pg_app_env
    buyer_a_h, buyer_a_login = await _login(client, "demo_buyer", "DemoBuyer#2026")
    buyer_b_h, _ = await _login(client, "demo_buyer_2", "DemoBuyer#2026")
    uid_a = int(buyer_a_login["user"]["account_user_id"])

    # Clear demo_buyer's seeded addresses first? No, test CRUD with a freshly registered user so first-addr auto-default is tested cleanly.
    fresh = await client.post(
        "/api/v1/auth/register",
        json={"username": "p12_addr_user", "password": "AddrPassword#2026"},
    )
    assert fresh.status_code == 201
    u_headers = {"Authorization": f"Bearer {fresh.json()['access_token']}"}
    u_id = int(fresh.json()["user"]["account_user_id"])

    # First address auto-defaults even when is_default=False
    a1 = await client.post(
        "/api/v1/users/me/addresses",
        headers=u_headers,
        json={
            "recipient_name": "张三",
            "phone": "13800000001",
            "province": "上海市",
            "city": "上海市",
            "district": "徐汇区",
            "detail_address": "漕河泾路 1 号",
            "is_default": False,
        },
    )
    assert a1.status_code == 201, a1.text
    a1_id = int(a1.json()["address_id"])
    assert a1.json()["is_default"] is True

    # Second address set default -> toggles first off atomically
    a2 = await client.post(
        "/api/v1/users/me/addresses",
        headers=u_headers,
        json={
            "recipient_name": "李四",
            "phone": "13800000002",
            "province": "浙江省",
            "city": "杭州市",
            "district": "滨江区",
            "detail_address": "江南大道 2 号",
            "is_default": True,
        },
    )
    assert a2.status_code == 201, a2.text
    a2_id = int(a2.json()["address_id"])
    assert a2.json()["is_default"] is True

    lst = (await client.get("/api/v1/users/me/addresses", headers=u_headers)).json()
    defaults = [a["address_id"] for a in lst if a["is_default"]]
    assert defaults == [a2_id]

    # Edit & set default back to a1
    upd = await client.put(
        f"/api/v1/users/me/addresses/{a1_id}",
        headers=u_headers,
        json={"detail_address": "漕河泾路 99 号"},
    )
    assert upd.status_code == 200 and upd.json()["detail_address"] == "漕河泾路 99 号"

    mk_def = await client.post(f"/api/v1/users/me/addresses/{a1_id}/default", headers=u_headers)
    assert mk_def.status_code == 200 and mk_def.json()["is_default"] is True

    # Cross-user edit / default / delete return 403
    assert (
        await client.put(f"/api/v1/users/me/addresses/{a1_id}", headers=buyer_b_h, json={"city": "深圳"})
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/users/me/addresses/{a1_id}/default", headers=buyer_b_h)
    ).status_code == 403
    assert (await client.delete(f"/api/v1/users/me/addresses/{a1_id}", headers=buyer_b_h)).status_code == 403

    # Deleting current default auto-promotes remaining address (a2)
    assert (await client.delete(f"/api/v1/users/me/addresses/{a1_id}", headers=u_headers)).status_code == 204
    after_del = (await client.get("/api/v1/users/me/addresses", headers=u_headers)).json()
    assert len(after_del) == 1 and after_del[0]["address_id"] == a2_id and after_del[0]["is_default"] is True

    # Verify demo_buyer has seeded addresses and PG partial unique index rejects two defaults
    assert len((await client.get("/api/v1/users/me/addresses", headers=buyer_a_h)).json()) >= 2
    assert uid_a != u_id

    sf = get_session_factory()
    async with sf() as db:
        db.add(
            UserAddress(
                user_id=u_id,
                recipient_name="冲突测试",
                phone="13800000099",
                province="广东省",
                city="深圳市",
                district="南山区",
                detail_address="科技园",
                is_default=True,
            )
        )
        with pytest.raises(IntegrityError) as exc_info:
            await db.flush()
        assert "uq_user_addresses_one_default_pg" in str(exc_info.value.orig).lower()
        await db.rollback()


async def test_p12_merchant_directory_and_profile_sync(pg_app_env: AsyncClient) -> None:
    client = pg_app_env
    buyer_h, _ = await _login(client, "demo_buyer", "DemoBuyer#2026")
    merch_h, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", role="merchant")

    lst = await client.get("/api/v1/merchants")
    assert lst.status_code == 200
    assert len(lst.json()) >= 3

    detail = await client.get("/api/v1/merchants/1")
    assert detail.status_code == 200 and detail.json()["merchant_id"] == 1

    # Customer forbidden from editing merchant profile
    assert (
        await client.put(
            "/api/v1/merchants/me/profile",
            headers=buyer_h,
            json={"description": "illegal"},
        )
    ).status_code == 403

    upd = await client.put(
        "/api/v1/merchants/me/profile",
        headers=merch_h,
        json={
            "store_name": "拼宝东自营茶居馆·旗舰版",
            "contact_phone": "400-999-0101",
            "business_address": "上海市静安区茶韵路 10 号",
            "description": "P1.2 更新测试简介",
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["store_name"] == "拼宝东自营茶居馆·旗舰版"

    sf = get_session_factory()
    async with sf() as db:
        mp = await db.get(MerchantProfile, 1)
        leg = await db.get(Merchant, 1)
        assert mp is not None and leg is not None
        assert mp.store_name == leg.merchant_name == "拼宝东自营茶居馆·旗舰版"
        assert mp.contact_phone == leg.phone_number == "400-999-0101"
        assert mp.business_address == leg.merchant_address == "上海市静安区茶韵路 10 号"


async def test_p12_spu_sku_jsonb_conservation_and_gin_explain(pg_app_env: AsyncClient) -> None:
    client = pg_app_env

    # 1. Verify seeded SPU/SKU counts and conservation across all 200 products
    sf = get_session_factory()
    async with sf() as db:
        total_skus = int((await db.execute(select(func.count(ProductSku.sku_id)))).scalar_one())
        assert total_skus == 206
    await _assert_sku_inventory_conserved()

    p101 = (await client.get("/api/v1/catalog/products/101")).json()
    assert p101["spu_code"] == "SPU-000101"
    assert len(p101["skus"]) == 3
    assert "颜色" in p101["spec_dimensions"] and "容量" in p101["spec_dimensions"]

    # 2. Merchant creates new SKU -> inventory increases by same delta
    merch1_h, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", role="merchant")
    merch2_h, _ = await _login(client, "严选健康与好物店", "DemoMerchant#2026", role="merchant")

    created = await client.post(
        "/api/v1/merchant/products/101/skus",
        headers=merch1_h,
        json={
            "spec_combination": {"颜色": "翡翠绿", "容量": "500mL"},
            "price_cents": 15900,
            "available": 4,
        },
    )
    assert created.status_code == 201, created.text
    new_sku = created.json()
    assert new_sku["price_cents"] == 15900 and new_sku["available"] == 4
    await _assert_sku_inventory_conserved()

    # Key-order-insensitive duplicate spec returns 409 DUPLICATE_SKU_SPEC
    dup = await client.post(
        "/api/v1/merchant/products/101/skus",
        headers=merch1_h,
        json={
            "spec_combination": {"容量": "350mL", "颜色": "曜石黑"},
            "price_cents": 12900,
            "available": 1,
        },
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "DUPLICATE_SKU_SPEC"

    # Cross-merchant SKU create & update return 403
    assert (
        await client.post(
            "/api/v1/merchant/products/101/skus",
            headers=merch2_h,
            json={"spec_combination": {"颜色": "非法"}, "price_cents": 100, "available": 1},
        )
    ).status_code == 403
    assert (
        await client.put(
            f"/api/v1/merchant/skus/{new_sku['sku_id']}",
            headers=merch2_h,
            json={"price_cents": 100},
        )
    ).status_code == 403

    # Update SKU stock delta + promote to default (syncing product.Price even without price_cents)
    upd_price = await client.put(
        f"/api/v1/merchant/skus/{new_sku['sku_id']}",
        headers=merch1_h,
        json={"available": 9, "is_default": True},
    )
    assert upd_price.status_code == 200, upd_price.text
    assert upd_price.json()["available"] == 9 and upd_price.json()["is_default"] is True
    await _assert_sku_inventory_conserved()

    async with sf() as db:
        prod = await db.get(Product, 101)
        assert prod is not None and int(prod.price) == 15900

        # PG partial unique index rejects two is_default=True SKUs for the same product
        db.add(
            ProductSku(
                product_id=101,
                sku_code=f"SKU-CONFLICT-{secrets.token_hex(3)}",
                sku_name="冲突默认规格",
                spec_combination={"颜色": "冲突色", "容量": "999mL"},
                spec_fingerprint=secrets.token_hex(32),
                price_cents=19900,
                available=0,
                reserved=0,
                sold=0,
                is_default=True,
                is_active=True,
                version=1,
            )
        )
        with pytest.raises(IntegrityError) as exc_info:
            await db.flush()
        assert "uq_product_skus_one_default_pg" in str(exc_info.value.orig).lower()
        await db.rollback()

    # 3. JSONB @> spec search endpoint + real PG EXPLAIN verifying idx_product_skus_spec_gin
    srch = await client.post(
        "/api/v1/catalog/skus/search-by-specs",
        json={"specs": {"颜色": "曜石黑", "容量": "500mL"}},
    )
    assert srch.status_code == 200, srch.text
    hits = srch.json()
    assert len(hits) == 1 and hits[0]["sku_code"] == "SKU-000101-BLK-500"

    async with sf() as db:
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        plan_lines = [
            str(r[0])
            for r in (
                await db.execute(
                    text(
                        "EXPLAIN SELECT sku_id FROM product_skus "
                        "WHERE spec_combination @> '{\"颜色\":\"曜石黑\",\"容量\":\"500mL\"}'::jsonb"
                    )
                )
            ).all()
        ]
        plan_text = "\n".join(plan_lines)
        assert "idx_product_skus_spec_gin" in plan_text, f"GIN index missing in plan:\n{plan_text}"
        await db.rollback()


async def test_p12_multisku_cart_checkout_snapshots_and_concurrent_sku(pg_app_env: AsyncClient) -> None:
    client = pg_app_env
    buyer_a_h, _ = await _login(client, "demo_buyer", "DemoBuyer#2026")
    buyer_b_h, _ = await _login(client, "demo_buyer_2", "DemoBuyer#2026")
    merch1_h, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", role="merchant")

    skus_101 = (await client.get("/api/v1/catalog/products/101/skus")).json()
    sku_a = next(s for s in skus_101 if s["sku_code"] == "SKU-000101-BLK-350")
    sku_b = next(s for s in skus_101 if s["sku_code"] == "SKU-000101-BLK-500")

    # 1. Add TWO distinct SKUs of product 101 simultaneously (cart_sku_key isolation)
    c_a = await _add_sku_to_cart(client, buyer_a_h, product_id=101, sku_id=sku_a["sku_id"], quantity=2)
    c_b = await _add_sku_to_cart(client, buyer_a_h, product_id=101, sku_id=sku_b["sku_id"], quantity=1)
    assert c_a["cart_item_id"] != c_b["cart_item_id"]
    cart = (await client.get("/api/v1/cart/items", headers=buyer_a_h)).json()
    assert cart["total_items"] == 2 and cart["total_quantity"] == 3

    # Pending confirmations endpoint returns SKU-aware availability
    p_prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=buyer_a_h,
        json={"product_id": 101, "sku_id": sku_b["sku_id"], "quantity": 1},
    )
    assert p_prev.status_code == 200
    pend_list = (await client.get("/api/v1/cart/confirmations", headers=buyer_a_h)).json()
    matched_pend = next(x for x in pend_list if x["confirmation_token"] == p_prev.json()["confirmation_token"])
    assert matched_pend["sku_id"] == sku_b["sku_id"]
    assert matched_pend["available"] == sku_b["available"]
    assert matched_pend["current_cart_quantity"] == 1

    # 2. Address ownership check & Order #1 creation with shipping_address_id
    addrs_a = (await client.get("/api/v1/users/me/addresses", headers=buyer_a_h)).json()
    addrs_b = (await client.get("/api/v1/users/me/addresses", headers=buyer_b_h)).json()
    addr_a_id = int(addrs_a[0]["address_id"])
    addr_b_id = int(addrs_b[0]["address_id"])

    prev1 = await client.post(
        "/api/v1/orders/preview",
        headers=buyer_a_h,
        json={"cart_item_ids": [c_a["cart_item_id"]]},
    )
    assert prev1.status_code == 200 and prev1.json()["can_submit"] is True
    item1 = prev1.json()["items"][0]
    assert item1["sku_id"] == sku_a["sku_id"]

    # Cross-user address rejected with 403
    bad_addr = await client.post(
        "/api/v1/orders",
        headers={**buyer_a_h, "Idempotency-Key": "p12_bad_addr_0001"},
        json={
            "cart_item_ids": [c_a["cart_item_id"]],
            "shipping_address_id": addr_b_id,
        },
    )
    assert bad_addr.status_code == 403

    ord1_resp = await client.post(
        "/api/v1/orders",
        headers={**buyer_a_h, "Idempotency-Key": "p12_ord1_skua_0001"},
        json={
            "cart_item_ids": [c_a["cart_item_id"]],
            "expected_total_cents": prev1.json()["total_cents"],
            "expected_items": [
                {
                    "cart_item_id": item1["cart_item_id"],
                    "product_id": item1["product_id"],
                    "sku_id": item1["sku_id"],
                    "merchant_id": item1["merchant_id"],
                    "quantity": item1["quantity"],
                    "unit_price_cents": item1["unit_price_cents"],
                    "selected_options": item1["selected_options"],
                    "item_token": item1["item_token"],
                }
            ],
            "shipping_address_id": addr_a_id,
        },
    )
    assert ord1_resp.status_code == 200, ord1_resp.text
    ord1 = ord1_resp.json()["order"]
    assert ord1["shipping_address_id"] == addr_a_id
    orig_addr_snap = dict(ord1["shipping_address_snapshot"])
    orig_spec_snap = dict(ord1["items"][0]["sku_spec_snapshot"])
    assert orig_spec_snap == {"颜色": "曜石黑", "容量": "350mL"}

    # Mutate BOTH user address and SKU spec/price -> Order #1 snapshots MUST remain immutable
    await client.put(
        f"/api/v1/users/me/addresses/{addr_a_id}",
        headers=buyer_a_h,
        json={"recipient_name": "已修改收件人", "detail_address": "已修改街道 999 号"},
    )
    await client.put(
        f"/api/v1/merchant/skus/{sku_a['sku_id']}",
        headers=merch1_h,
        json={"spec_combination": {"颜色": "哑光黑", "容量": "350mL"}, "price_cents": 19900},
    )

    ord1_fresh = (await client.get(f"/api/v1/orders/{ord1['order_id']}", headers=buyer_a_h)).json()
    assert ord1_fresh["shipping_address_snapshot"] == orig_addr_snap
    assert ord1_fresh["items"][0]["sku_spec_snapshot"] == orig_spec_snap
    assert ord1_fresh["items"][0]["unit_price_cents"] == 12900

    # Pay Order #1 -> both product_skus and inventory move reserved -> sold
    pay1 = await client.post(
        f"/api/v1/orders/{ord1['order_id']}/pay/mock",
        headers=buyer_a_h,
        json={"event_id": "p12_ev_ord1_pay", "simulated_outcome": "succeeded"},
    )
    assert pay1.status_code == 200 and pay1.json()["order"]["status"] == "PAID"
    await _assert_sku_inventory_conserved()

    # Create Order #2 for SKU B and cancel it -> both release reserved -> available
    ord2_resp = await client.post(
        "/api/v1/orders",
        headers={**buyer_a_h, "Idempotency-Key": "p12_ord2_skub_0002"},
        json={"cart_item_ids": [c_b["cart_item_id"]]},
    )
    assert ord2_resp.status_code == 200, ord2_resp.text
    ord2_id = ord2_resp.json()["order"]["order_id"]
    cancel2 = await client.post(
        f"/api/v1/orders/{ord2_id}/cancel",
        headers=buyer_a_h,
        json={"reason": "P1.2 cancel test"},
    )
    assert cancel2.status_code == 200 and cancel2.json()["status"] == "CANCELLED"
    await _assert_sku_inventory_conserved()

    sf = get_session_factory()
    async with sf() as db:
        rep = await build_reconcile_report(db)
        assert rep.all_inventory_balanced is True

    # 3. Concurrent multi-buyer checkout burst on PG against SAME limited SKU (stock=2, 4 buyers)
    limited = await client.post(
        "/api/v1/merchant/products/101/skus",
        headers=merch1_h,
        json={
            "spec_combination": {"颜色": "限量金", "容量": "350mL"},
            "price_cents": 29900,
            "available": 2,
        },
    )
    assert limited.status_code == 201, limited.text
    lim_sku_id = int(limited.json()["sku_id"])

    buyer_entries: list[tuple[dict[str, str], int]] = []
    for idx in range(4):
        uname = f"p12_race_buyer_{idx}"
        rr = await client.post(
            "/api/v1/auth/register",
            json={"username": uname, "password": "RacePassword#2026"},
        )
        assert rr.status_code == 201
        hdr = {"Authorization": f"Bearer {rr.json()['access_token']}"}
        cart_res = await _add_sku_to_cart(client, hdr, product_id=101, sku_id=lim_sku_id, quantity=1)
        buyer_entries.append((hdr, int(cart_res["cart_item_id"])))

    async def _attempt_order(idx: int, hdr: dict[str, str], cid: int):
        return await client.post(
            "/api/v1/orders",
            headers={**hdr, "Idempotency-Key": f"p12_race_key_{idx}_{secrets.token_hex(4)}"},
            json={"cart_item_ids": [cid]},
        )

    responses = await asyncio.gather(
        *[_attempt_order(i, h, cid) for i, (h, cid) in enumerate(buyer_entries)]
    )
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 200, 409, 409], [(r.status_code, r.text) for r in responses]
    for r in responses:
        if r.status_code == 409:
            assert r.json()["code"] == "OUT_OF_STOCK"

    lim_after = (await client.get(f"/api/v1/catalog/skus/{lim_sku_id}")).json()
    assert (lim_after["available"], lim_after["reserved"], lim_after["sold"]) == (0, 2, 0)
    await _assert_sku_inventory_conserved()
    async with sf() as db:
        rep2 = await build_reconcile_report(db)
        assert rep2.all_inventory_balanced is True


async def test_p12_seeded_alembic_upgrade_downgrade_on_postgres() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)

    # Upgrade to P1.1 revision first and seed legacy rows
    await asyncio.to_thread(run_alembic_upgrade, TEST_PG_URL, "b7c9e2f4a108")
    eng = create_async_engine(TEST_PG_URL)
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    'INSERT INTO customer ("CustomerID", "CustomerName", "Password", "Money") '
                    "VALUES (10, 'leg_cust', 'hash_c', 5000)"
                )
            )
            await conn.execute(
                text(
                    'INSERT INTO merchant ("MerchantID", "MerchantName", "Password") '
                    "VALUES (20, 'leg_merch', 'hash_m')"
                )
            )
            await conn.execute(
                text(
                    'INSERT INTO admin ("AdminID", "AdminName", "Password") '
                    "VALUES (30, 'leg_admin', 'hash_a')"
                )
            )
            await conn.execute(
                text(
                    'INSERT INTO productcategory ("CategoryID", "CategoryName") VALUES (100, \'茶饮\')'
                )
            )
            await conn.execute(
                text(
                    'INSERT INTO product ("ProductID", "CategoryID", "MerchantID", "ProductName", '
                    '"Description", "Price", "IsActive", "Version") '
                    "VALUES (500, 100, 20, '旧版茶杯', '描述', 8800, true, 1)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory (product_id, available, reserved, sold) "
                    "VALUES (500, 12, 3, 5)"
                )
            )
            await conn.execute(
                text(
                    'INSERT INTO cartitem ("CustomerID", "ProductID", "Quantity", "SelectedOptions", item_token) '
                    "VALUES (10, 500, 2, '默认规格', 'tok_legacy_p11_001')"
                )
            )
    finally:
        await eng.dispose()

    # Upgrade to P1.2 head and assert backfilled rows
    await asyncio.to_thread(run_alembic_upgrade, TEST_PG_URL, "head")
    eng2 = create_async_engine(TEST_PG_URL)
    try:
        async with eng2.connect() as conn:
            rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev == EXPECTED_REVISION
            u_cnt = int((await conn.execute(text("SELECT COUNT(*) FROM users"))).scalar_one())
            r_cnt = int((await conn.execute(text("SELECT COUNT(*) FROM user_roles"))).scalar_one())
            mp_cnt = int((await conn.execute(text("SELECT COUNT(*) FROM merchant_profiles"))).scalar_one())
            assert (u_cnt, r_cnt, mp_cnt) == (3, 3, 1)

            spu_code = (
                await conn.execute(text('SELECT spu_code FROM product WHERE "ProductID" = 500'))
            ).scalar_one()
            assert spu_code == "SPU-000500"

            sku_row = (
                await conn.execute(
                    text(
                        "SELECT sku_code, price_cents, available, reserved, sold, is_default "
                        "FROM product_skus WHERE product_id = 500"
                    )
                )
            ).one()
            assert tuple(sku_row) == ("SKU-000500-DEF", 8800, 12, 3, 5, True)

            cart_key = (
                await conn.execute(text('SELECT cart_sku_key FROM cartitem WHERE "CustomerID" = 10'))
            ).scalar_one()
            assert int(cart_key) == 0
    finally:
        await eng2.dispose()

    # Downgrade back to b7c9e2f4a108 and re-upgrade to head cleanly
    await asyncio.to_thread(lambda: command.downgrade(_alembic_cfg(TEST_PG_URL), "b7c9e2f4a108"))
    eng3 = create_async_engine(TEST_PG_URL)
    try:
        async with eng3.connect() as conn:
            rev_down = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev_down == "b7c9e2f4a108"
            assert int((await conn.execute(text("SELECT COUNT(*) FROM cartitem"))).scalar_one()) == 1
    finally:
        await eng3.dispose()

    await asyncio.to_thread(run_alembic_upgrade, TEST_PG_URL, "head")
    eng4 = create_async_engine(TEST_PG_URL)
    try:
        async with eng4.connect() as conn:
            rev_up = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert rev_up == EXPECTED_REVISION
    finally:
        await eng4.dispose()


async def test_p12_review_regressions_on_postgres(pg_app_env: AsyncClient) -> None:
    """Regression suite for P1.2 Independent Review findings H1-H3, M1-M4, L1-L2."""
    client = pg_app_env
    sf = get_session_factory()
    admin_h, _ = await _login(client, "demo_admin", "DemoAdmin#2026", role="admin")
    buyer_h, _ = await _login(client, "demo_buyer", "DemoBuyer#2026")
    merch_h, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", role="merchant")

    # H1: Deleting an address referenced by a historical order must succeed (ON DELETE SET NULL) & preserve snapshot
    skus_101 = (await client.get("/api/v1/catalog/products/101/skus")).json()
    sku_a = next(s for s in skus_101 if s["is_default"])
    sku_b = next(s for s in skus_101 if s["sku_code"] == "SKU-000101-BLK-500")
    addrs = (await client.get("/api/v1/users/me/addresses", headers=buyer_h)).json()
    addr_id = int(addrs[0]["address_id"])
    cart_a = await _add_sku_to_cart(client, buyer_h, product_id=101, sku_id=sku_a["sku_id"], quantity=1)
    ord_resp = await client.post(
        "/api/v1/orders",
        headers={**buyer_h, "Idempotency-Key": "p12_reg_h1_0001"},
        json={"cart_item_ids": [cart_a["cart_item_id"]], "shipping_address_id": addr_id},
    )
    assert ord_resp.status_code == 200, ord_resp.text
    ord_id = int(ord_resp.json()["order"]["order_id"])
    orig_snap = dict(ord_resp.json()["order"]["shipping_address_snapshot"])

    del_addr = await client.delete(f"/api/v1/users/me/addresses/{addr_id}", headers=buyer_h)
    assert del_addr.status_code == 204, del_addr.text
    ord_after_del = (await client.get(f"/api/v1/orders/{ord_id}", headers=buyer_h)).json()
    assert ord_after_del["shipping_address_id"] is None
    assert ord_after_del["shipping_address_snapshot"] == orig_snap

    # H2: Two users with identical display_name can both be granted merchant role without 500
    r1 = await client.post(
        "/api/v1/auth/register",
        json={"username": "p12_dup_disp_1", "password": "Password#2026", "display_name": "同名测试店"},
    )
    r2 = await client.post(
        "/api/v1/auth/register",
        json={"username": "p12_dup_disp_2", "password": "Password#2026", "display_name": "同名测试店"},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    uid1 = int(r1.json()["user"]["account_user_id"])
    uid2 = int(r2.json()["user"]["account_user_id"])
    tok1 = {"Authorization": f"Bearer {r1.json()['access_token']}"}
    g1 = await client.post(
        f"/api/v1/admin/users/{uid1}/roles",
        headers=admin_h,
        json={"role_code": "merchant", "action": "grant"},
    )
    g2 = await client.post(
        f"/api/v1/admin/users/{uid2}/roles",
        headers=admin_h,
        json={"role_code": "merchant", "action": "grant"},
    )
    assert g1.status_code == 200 and g2.status_code == 200, (g1.text, g2.text)

    # M1: Disabling user immediately invalidates already-issued JWTs
    dis = await client.patch(
        f"/api/v1/admin/users/{uid1}/status",
        headers=admin_h,
        json={"status": "DISABLED"},
    )
    assert dis.status_code == 200
    me_disabled = await client.get("/api/v1/auth/me", headers=tok1)
    assert me_disabled.status_code == 403 and me_disabled.json()["code"] == "ACCOUNT_DISABLED"
    addr_disabled = await client.get("/api/v1/users/me/addresses", headers=tok1)
    assert addr_disabled.status_code == 403

    # M2: Register cannot shadow legacy-only admin or merchant usernames
    async with sf() as db:
        from app.core.security import hash_password
        from app.models.entities import Admin

        db.add(Admin(admin_name="legacy_only_adm", password=hash_password("AdmPass#2026")))
        await db.commit()
    shadow = await client.post(
        "/api/v1/auth/register",
        json={"username": "legacy_only_adm", "password": "AttackerPassword#1"},
    )
    assert shadow.status_code == 409 and shadow.json()["code"] == "USERNAME_TAKEN"
    await _login(client, "legacy_only_adm", "AdmPass#2026", role="admin")

    # M4a: Cannot unset the default SKU directly without promoting another
    unset_def = await client.put(
        f"/api/v1/merchant/skus/{sku_a['sku_id']}",
        headers=merch_h,
        json={"is_default": False},
    )
    assert unset_def.status_code == 409 and unset_def.json()["code"] == "CANNOT_UNSET_DEFAULT_SKU"

    # M4b: SUSPENDED merchant cannot edit profile or SKUs
    async with sf() as db:
        mp = await db.get(MerchantProfile, 1)
        assert mp is not None
        mp.status = "SUSPENDED"
        await db.commit()
    assert (
        await client.put(
            "/api/v1/merchants/me/profile",
            headers=merch_h,
            json={"description": "blocked"},
        )
    ).status_code == 403
    assert (
        await client.put(
            f"/api/v1/merchant/skus/{sku_a['sku_id']}",
            headers=merch_h,
            json={"price_cents": 19900},
        )
    ).status_code == 403
    async with sf() as db:
        mp = await db.get(MerchantProfile, 1)
        assert mp is not None
        mp.status = "ACTIVE"
        await db.commit()

    # L1: Whitespace-only strings rejected with 422
    blank_store = await client.put(
        "/api/v1/merchants/me/profile",
        headers=merch_h,
        json={"store_name": "   "},
    )
    assert blank_store.status_code == 422

    # L2: Cancelling a SKU confirmation preview returns sku_id and SKU-level available stock
    prev_b = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=buyer_h,
        json={"product_id": 101, "sku_id": sku_b["sku_id"], "quantity": 1},
    )
    assert prev_b.status_code == 200
    cancel_prev = await client.post(
        f"/api/v1/cart/confirmations/{prev_b.json()['confirmation_token']}/cancel",
        headers=buyer_h,
    )
    assert cancel_prev.status_code == 200
    assert cancel_prev.json()["sku_id"] == sku_b["sku_id"]
    assert cancel_prev.json()["available"] == sku_b["available"]

    # H3: Concurrent update_merchant_sku(is_default=True) + cancel_order on SAME product must NOT deadlock
    async def _do_cancel():
        return await client.post(
            f"/api/v1/orders/{ord_id}/cancel",
            headers=buyer_h,
            json={"reason": "H3 deadlock regression"},
        )

    async def _do_promote():
        return await client.put(
            f"/api/v1/merchant/skus/{sku_b['sku_id']}",
            headers=merch_h,
            json={"is_default": True},
        )

    c_res, p_res = await asyncio.gather(_do_cancel(), _do_promote())
    assert c_res.status_code == 200, c_res.text
    assert p_res.status_code == 200, p_res.text

    # M3: build_reconcile_report tracks SKU conservation and detects balance
    async with sf() as db:
        rep = await build_reconcile_report(db)
        assert rep.all_inventory_balanced is True
        assert rep.tracked_skus_count == 206
        assert rep.sku_mismatches == []

