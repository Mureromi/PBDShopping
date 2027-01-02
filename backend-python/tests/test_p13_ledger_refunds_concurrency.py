from __future__ import annotations

import asyncio
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory
from app.core.security import clear_revoked_tokens
from app.main import create_app, lifespan
from app.models.entities import (
    InventoryLedger,
    LogisticsInfo,
    Order,
    OrderStatusEvent,
    PaymentEvent,
    ProductSku,
    Refund,
)
from app.modules.catalog.schemas import SkuUpdateRequest
from app.modules.catalog.service import update_merchant_sku
from app.modules.trade.service import (
    build_reconcile_report,
    close_expired_orders,
    reset_sweep_backoff,
)
from scripts.pg_concurrency_stress import run_all_stress_scenarios
from scripts.verify_schema import EXPECTED_REVISION, EXPECTED_TABLES, verify_postgres_db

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


async def _create_order_via_api(
    client: AsyncClient,
    buyer_headers: dict[str, str],
    *,
    product_id: int,
    sku_id: int,
    quantity: int = 1,
) -> dict:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=buyer_headers,
        json={"product_id": product_id, "sku_id": sku_id, "quantity": quantity},
    )
    assert prev.status_code == 200, prev.text
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=buyer_headers,
        json={"confirmation_token": prev.json()["confirmation_token"]},
    )
    assert conf.status_code == 200, conf.text
    ci = conf.json()
    oprev = await client.post(
        "/api/v1/orders/preview",
        headers=buyer_headers,
        json={"cart_item_ids": [ci["cart_item_id"]]},
    )
    assert oprev.status_code == 200, oprev.text
    op_data = oprev.json()
    op_item = op_data["items"][0]
    created = await client.post(
        "/api/v1/orders",
        headers={**buyer_headers, "Idempotency-Key": f"p13_{secrets.token_hex(8)}"},
        json={
            "cart_item_ids": [ci["cart_item_id"]],
            "expected_total_cents": op_data["total_cents"],
            "expected_items": [
                {
                    "cart_item_id": op_item["cart_item_id"],
                    "product_id": op_item["product_id"],
                    "sku_id": op_item["sku_id"],
                    "merchant_id": op_item["merchant_id"],
                    "quantity": op_item["quantity"],
                    "unit_price_cents": op_item["unit_price_cents"],
                    "selected_options": op_item["selected_options"],
                    "item_token": op_item["item_token"],
                }
            ],
        },
    )
    assert created.status_code == 200, created.text
    return created.json()["order"]


async def _pay_order(client: AsyncClient, buyer_headers: dict[str, str], order: dict) -> dict:
    r = await client.post(
        f"/api/v1/orders/{order['order_id']}/pay/mock",
        headers=buyer_headers,
        json={
            "event_id": f"p13_pay_{secrets.token_hex(8)}",
            "amount_cents": order["total_cents"],
            "simulated_outcome": "succeeded",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["order"]


def _configure_app_env(url: str) -> dict[str, str | None]:
    old = {
        "DATABASE_URL": os.environ.get("DATABASE_URL"),
        "AUTO_SEED_DEMO": os.environ.get("AUTO_SEED_DEMO"),
        "RATE_LIMIT_ENABLED": os.environ.get("RATE_LIMIT_ENABLED"),
        "ORDER_TIMEOUT_SWEEP_ENABLED": os.environ.get("ORDER_TIMEOUT_SWEEP_ENABLED"),
    }
    os.environ["DATABASE_URL"] = url
    os.environ["AUTO_SEED_DEMO"] = "true"
    os.environ["RATE_LIMIT_ENABLED"] = "false"
    os.environ["ORDER_TIMEOUT_SWEEP_ENABLED"] = "false"
    get_settings.cache_clear()
    clear_revoked_tokens()
    reset_sweep_backoff()
    return old


def _restore_app_env(old: dict[str, str | None]) -> None:
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    get_settings.cache_clear()
    clear_revoked_tokens()
    reset_sweep_backoff()


async def _get_default_sku(client: AsyncClient, product_id: int) -> dict:
    r = await client.get(f"/api/v1/catalog/products/{product_id}/skus")
    assert r.status_code == 200, r.text
    skus = r.json()
    return next((s for s in skus if s["is_default"]), skus[0])


@pytest.mark.asyncio
async def test_p13_order_state_machine_and_rbac() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            b2_hdr, _ = await _login(client, "demo_buyer_2", "DemoBuyer#2026", "customer")
            m1_hdr, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
            m2_hdr, _ = await _login(client, "严选健康与好物店", "DemoMerchant#2026", "merchant")
            adm_hdr, _ = await _login(client, "demo_admin", "DemoAdmin#2026", "admin")

            sku = await _get_default_sku(client, 101)
            order = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sku["sku_id"], quantity=1)
            oid = order["order_id"]
            assert order["status"] == "PENDING"

            # Invalid transition: PENDING -> SHIPPED
            bad_ship = await client.post(
                f"/api/v1/merchant/orders/{oid}/ship",
                headers=m1_hdr,
                json={"logistics_company": "顺丰速运", "tracking_number": "SF0001"},
            )
            assert bad_ship.status_code == 409, bad_ship.text
            assert bad_ship.json()["code"] == "INVALID_ORDER_STATE_TRANSITION"

            # Pay: PENDING -> PAID
            paid_order = await _pay_order(client, b1_hdr, order)
            assert paid_order["status"] == "PAID"

            # Invalid transition: PAID -> COMPLETED
            bad_recv = await client.post(
                f"/api/v1/orders/{oid}/confirm-receipt",
                headers=b1_hdr,
                json={"note": "提前确认"},
            )
            assert bad_recv.status_code == 409, bad_recv.text
            assert bad_recv.json()["code"] == "INVALID_ORDER_STATE_TRANSITION"

            # Cross-merchant ship forbidden
            cross_ship = await client.post(
                f"/api/v1/merchant/orders/{oid}/ship",
                headers=m2_hdr,
                json={"logistics_company": "顺丰速运", "tracking_number": "SF0002"},
            )
            assert cross_ship.status_code == 403, cross_ship.text

            # Owner merchant ship: PAID -> SHIPPED
            shipped = await client.post(
                f"/api/v1/merchant/orders/{oid}/ship",
                headers=m1_hdr,
                json={"logistics_company": "顺丰速运", "tracking_number": "SF1234567890", "note": "已出库"},
            )
            assert shipped.status_code == 200, shipped.text
            assert shipped.json()["status"] == "SHIPPED"

            # Cancel SHIPPED rejected
            bad_cancel = await client.post(
                f"/api/v1/orders/{oid}/cancel",
                headers=b1_hdr,
                json={"reason": "发货后取消"},
            )
            assert bad_cancel.status_code == 409, bad_cancel.text
            assert bad_cancel.json()["code"] == "ORDER_NOT_CANCELLABLE"

            # Duplicate payment event on SHIPPED blocked cleanly
            dup_pay = await client.post(
                f"/api/v1/orders/{oid}/pay/mock",
                headers=b1_hdr,
                json={
                    "event_id": f"p13_duppay_{secrets.token_hex(6)}",
                    "amount_cents": order["total_cents"],
                    "simulated_outcome": "succeeded",
                },
            )
            assert dup_pay.status_code == 200, dup_pay.text
            assert dup_pay.json()["duplicate_payment_blocked"] is True
            assert dup_pay.json()["anomaly_flag"] == "DUPLICATE_SUCCESS"

            # Cross-buyer confirm-receipt forbidden
            cross_recv = await client.post(
                f"/api/v1/orders/{oid}/confirm-receipt",
                headers=b2_hdr,
                json={"note": "越权收货"},
            )
            assert cross_recv.status_code == 403, cross_recv.text

            # Owner buyer confirm-receipt: SHIPPED -> COMPLETED
            done = await client.post(
                f"/api/v1/orders/{oid}/confirm-receipt",
                headers=b1_hdr,
                json={"note": "已签收"},
            )
            assert done.status_code == 200, done.text
            assert done.json()["status"] == "COMPLETED"

            # Re-shipping COMPLETED rejected
            re_ship = await client.post(
                f"/api/v1/merchant/orders/{oid}/ship",
                headers=m1_hdr,
                json={"logistics_company": "顺丰速运"},
            )
            assert re_ship.status_code == 409, re_ship.text
            assert re_ship.json()["code"] == "INVALID_ORDER_STATE_TRANSITION"

            # Ordered events chain & RBAC
            ev_b1 = await client.get(f"/api/v1/orders/{order['order_no']}/events", headers=b1_hdr)
            assert ev_b1.status_code == 200, ev_b1.text
            events = ev_b1.json()
            assert [e["event_type"] for e in events] == [
                "ORDER_CREATED",
                "ORDER_PAID",
                "ORDER_SHIPPED",
                "ORDER_COMPLETED",
            ]
            assert [(e["from_status"], e["to_status"]) for e in events] == [
                (None, "PENDING"),
                ("PENDING", "PAID"),
                ("PAID", "SHIPPED"),
                ("SHIPPED", "COMPLETED"),
            ]
            assert (await client.get(f"/api/v1/orders/{oid}/events", headers=b2_hdr)).status_code == 403
            assert (await client.get(f"/api/v1/orders/{oid}/events", headers=m2_hdr)).status_code == 403
            assert (await client.get(f"/api/v1/orders/{oid}/events", headers=m1_hdr)).status_code == 200
            assert (await client.get(f"/api/v1/orders/{oid}/events", headers=adm_hdr)).status_code == 200

            # Cancelled order cannot transition to PAID
            order2 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sku["sku_id"], quantity=1)
            c2 = await client.post(
                f"/api/v1/orders/{order2['order_id']}/cancel",
                headers=b1_hdr,
                json={"reason": "取消测试"},
            )
            assert c2.status_code == 200 and c2.json()["status"] == "CANCELLED"
            late_pay = await client.post(
                f"/api/v1/orders/{order2['order_id']}/pay/mock",
                headers=b1_hdr,
                json={
                    "event_id": f"p13_late_{secrets.token_hex(6)}",
                    "amount_cents": order2["total_cents"],
                    "simulated_outcome": "succeeded",
                },
            )
            assert late_pay.status_code == 200
            assert late_pay.json()["order"]["status"] == "CANCELLED"
            assert late_pay.json()["anomaly_flag"] == "LATE_PAYMENT_AFTER_CANCEL"

            rec = await client.get("/api/v1/trade/reconcile", headers=adm_hdr)
            assert rec.status_code == 200 and rec.json()["all_inventory_balanced"] is True
        await dispose_engine()
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_partial_and_full_refunds_and_constraints() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            m1_hdr, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
            m2_hdr, _ = await _login(client, "严选健康与好物店", "DemoMerchant#2026", "merchant")
            adm_hdr, _ = await _login(client, "demo_admin", "DemoAdmin#2026", "admin")

            sku = await _get_default_sku(client, 101)
            sid = sku["sku_id"]

            # Order 1: partial refunds + reject + idempotency + DB partial unique index
            o1 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=1)
            o1 = await _pay_order(client, b1_hdr, o1)
            o1_id = o1["order_id"]
            total = o1["total_cents"]
            part1 = total // 3
            part2 = total - part1

            # Ship first so we also verify reject restores SHIPPED
            sh = await client.post(
                f"/api/v1/merchant/orders/{o1_id}/ship",
                headers=m1_hdr,
                json={"logistics_company": "京东物流", "tracking_number": "JD999"},
            )
            assert sh.status_code == 200 and sh.json()["status"] == "SHIPPED"

            # Partial refund with restock_inventory=True must be rejected 400
            bad_restock = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_bad_{secrets.token_hex(6)}"},
                json={"amount_cents": part1, "restock_inventory": True, "reason": "部分退货"},
            )
            assert bad_restock.status_code == 400, bad_restock.text
            assert bad_restock.json()["code"] == "PARTIAL_REFUND_CANNOT_RESTOCK"

            # Over-refund rejected 409
            over_ref = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_over_{secrets.token_hex(6)}"},
                json={"amount_cents": total + 1, "reason": "超额退款"},
            )
            assert over_ref.status_code == 409, over_ref.text
            assert over_ref.json()["code"] == "REFUND_AMOUNT_EXCEEDS_REMAINING"

            # Create partial refund #1
            idem_k1 = f"ref_p1_{secrets.token_hex(6)}"
            r1 = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_k1},
                json={"amount_cents": part1, "reason": "包装轻微破损"},
            )
            assert r1.status_code == 200, r1.text
            r1_body = r1.json()
            assert r1_body["order"]["status"] == "REFUNDING"
            assert r1_body["refund"]["refund_type"] == "PARTIAL"
            assert r1_body["refund"]["restock_inventory"] is False
            ref1_id = r1_body["refund"]["refund_id"]

            # Replay same Idempotency-Key
            r1_rep = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_k1},
                json={"amount_cents": part1, "reason": "包装轻微破损"},
            )
            assert r1_rep.status_code == 200 and r1_rep.json()["idempotent_replay"] is True
            assert r1_rep.json()["refund"]["refund_id"] == ref1_id

            # Conflicting payload with same Idempotency-Key
            r1_conf = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_k1},
                json={"amount_cents": part1 + 10, "reason": "金额不一致"},
            )
            assert r1_conf.status_code == 409
            assert r1_conf.json()["code"] == "REFUND_IDEMPOTENCY_CONFLICT"

            # Second competing refund while REFUNDING
            r_dup_key = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_comp_{secrets.token_hex(6)}"},
                json={"amount_cents": part1, "reason": "重复申请"},
            )
            assert r_dup_key.status_code == 409
            assert r_dup_key.json()["code"] == "REFUND_ALREADY_PENDING"

            # PG partial unique index uq_refunds_one_pending_per_order_pg blocks direct duplicate PENDING insert
            sf = get_session_factory()
            async with sf() as db:
                db.add(
                    Refund(
                        refund_no=f"REF_DBTEST_{secrets.token_hex(4)}",
                        order_id=o1_id,
                        customer_id=o1["customer_id"],
                        idempotency_key=f"db_idem_{secrets.token_hex(6)}",
                        amount_cents=100,
                        currency="CNY",
                        status="PENDING",
                        refund_type="PARTIAL",
                        restock_inventory=False,
                        order_status_before_refund="SHIPPED",
                        reason="绕过API并发插入测试",
                    )
                )
                with pytest.raises(IntegrityError):
                    await db.commit()
                await db.rollback()

            # Cross-merchant reject forbidden
            assert (
                await client.post(f"/api/v1/refunds/{ref1_id}/reject", headers=m2_hdr, json={"note": "越权"})
            ).status_code == 403

            # Owner merchant rejects -> restores SHIPPED
            rej = await client.post(
                f"/api/v1/refunds/{ref1_id}/reject",
                headers=m1_hdr,
                json={"note": "需提供照片"},
            )
            assert rej.status_code == 200, rej.text
            assert rej.json()["refund"]["status"] == "REJECTED"
            assert rej.json()["order"]["status"] == "SHIPPED"

            # Re-submit partial refund #1 and approve -> restores SHIPPED, sold untouched
            r1b = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_p1b_{secrets.token_hex(6)}"},
                json={"amount_cents": part1, "reason": "补传照片申请部分退款"},
            )
            assert r1b.status_code == 200
            ref1b_id = r1b.json()["refund"]["refund_id"]
            app1b = await client.post(
                f"/api/v1/refunds/{ref1b_id}/approve",
                headers=m1_hdr,
                json={"note": "同意部分补偿"},
            )
            assert app1b.status_code == 200, app1b.text
            assert app1b.json()["order"]["status"] == "SHIPPED"

            # Remaining check: part2 + 1 must fail
            over2 = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_over2_{secrets.token_hex(6)}"},
                json={"amount_cents": part2 + 1, "reason": "超额"},
            )
            assert over2.status_code == 409
            assert over2.json()["code"] == "REFUND_AMOUNT_EXCEEDS_REMAINING"

            # Second partial summing to total -> REFUNDED (sold unchanged)
            async with sf() as db:
                sold_before_o1 = int(
                    (await db.execute(select(ProductSku.sold).where(ProductSku.sku_id == sid))).scalar_one()
                )
            r2 = await client.post(
                f"/api/v1/orders/{o1_id}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_p2_{secrets.token_hex(6)}"},
                json={"amount_cents": part2, "reason": "补齐剩余退款"},
            )
            assert r2.status_code == 200
            app2 = await client.post(
                f"/api/v1/refunds/{r2.json()['refund']['refund_id']}/approve",
                headers=m1_hdr,
                json={"note": "全额退完"},
            )
            assert app2.status_code == 200
            assert app2.json()["order"]["status"] == "REFUNDED"
            async with sf() as db:
                sold_after_o1 = int(
                    (await db.execute(select(ProductSku.sold).where(ProductSku.sku_id == sid))).scalar_one()
                )
            assert sold_after_o1 == sold_before_o1

            # Order 2: PAID full refund with restock_inventory=True -> sold->available + REFUND_RESTOCK
            o2 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=2)
            o2 = await _pay_order(client, b1_hdr, o2)
            async with sf() as db:
                s_before = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
                avail_b, sold_b = int(s_before.available), int(s_before.sold)
            rf2 = await client.post(
                f"/api/v1/orders/{o2['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_full_r_{secrets.token_hex(6)}"},
                json={"reason": "买错了未发货全退", "restock_inventory": True},
            )
            assert rf2.status_code == 200
            rf2_id = rf2.json()["refund"]["refund_id"]
            app_rf2 = await client.post(
                f"/api/v1/refunds/{rf2_id}/approve",
                headers=m1_hdr,
                json={"note": "同意并回补库存"},
            )
            assert app_rf2.status_code == 200
            assert app_rf2.json()["order"]["status"] == "REFUNDED"
            # Duplicate approve must replay idempotently without double-restocking
            app_rf2_dup = await client.post(
                f"/api/v1/refunds/{rf2_id}/approve",
                headers=m1_hdr,
                json={"note": "重复审批"},
            )
            assert app_rf2_dup.status_code == 200 and app_rf2_dup.json()["idempotent_replay"] is True
            async with sf() as db:
                s_after = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
                assert int(s_after.available) == avail_b + 2
                assert int(s_after.sold) == sold_b - 2
                restock_rows = (
                    await db.execute(
                        select(func.count(InventoryLedger.ledger_id)).where(
                            InventoryLedger.refund_id == rf2_id,
                            InventoryLedger.event_type == "REFUND_RESTOCK",
                        )
                    )
                ).scalar_one()
                assert int(restock_rows) == 1

            # Order 3: SHIPPED full refund with restock_inventory=False -> sold unchanged
            o3 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=1)
            o3 = await _pay_order(client, b1_hdr, o3)
            await client.post(
                f"/api/v1/merchant/orders/{o3['order_id']}/ship",
                headers=m1_hdr,
                json={"logistics_company": "圆通"},
            )
            async with sf() as db:
                sold_b3 = int(
                    (await db.execute(select(ProductSku.sold).where(ProductSku.sku_id == sid))).scalar_one()
                )
            rf3 = await client.post(
                f"/api/v1/orders/{o3['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"ref_full_nr_{secrets.token_hex(6)}"},
                json={"reason": "仅退款不退货", "restock_inventory": False},
            )
            assert rf3.status_code == 200
            app_rf3 = await client.post(
                f"/api/v1/refunds/{rf3.json()['refund']['refund_id']}/approve",
                headers=adm_hdr,
                json={"note": "管理员仲裁通过"},
            )
            assert app_rf3.status_code == 200
            assert app_rf3.json()["order"]["status"] == "REFUNDED"
            async with sf() as db:
                sold_a3 = int(
                    (await db.execute(select(ProductSku.sold).where(ProductSku.sku_id == sid))).scalar_one()
                )
                assert sold_a3 == sold_b3

            # Refund list endpoint & ledger RBAC
            assert (await client.get(f"/api/v1/orders/{o1_id}/refunds", headers=b1_hdr)).status_code == 200
            assert len((await client.get(f"/api/v1/orders/{o1_id}/refunds", headers=m1_hdr)).json()) == 3
            assert (await client.get("/api/v1/admin/inventory/ledger", headers=b1_hdr)).status_code == 403
            assert (await client.get("/api/v1/admin/inventory/ledger", headers=m1_hdr)).status_code == 403
            led_adm = await client.get(
                f"/api/v1/admin/inventory/ledger?sku_id={sid}&limit=50",
                headers=adm_hdr,
            )
            assert led_adm.status_code == 200 and len(led_adm.json()) > 0

            rec = await client.get("/api/v1/trade/reconcile", headers=adm_hdr)
            assert rec.status_code == 200 and rec.json()["all_inventory_balanced"] is True
        await dispose_engine()
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_inventory_ledger_double_entry_and_merchant_adjust() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            m1_hdr, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
            adm_hdr, _ = await _login(client, "demo_admin", "DemoAdmin#2026", "admin")

            # 1. MERCHANT_ADJUST via create (available=10) and update (available=15 -> +5)
            cr = await client.post(
                "/api/v1/merchant/products/101/skus",
                headers=m1_hdr,
                json={
                    "sku_code": f"SKU-P13-{secrets.token_hex(3).upper()}",
                    "spec_combination": {"规格": "P1.3账本测试装"},
                    "price_cents": 8800,
                    "available": 10,
                },
            )
            assert cr.status_code == 201, cr.text
            sid = cr.json()["sku_id"]

            up = await client.put(
                f"/api/v1/merchant/skus/{sid}",
                headers=m1_hdr,
                json={"available": 15},
            )
            assert up.status_code == 200, up.text

            # 2. Reserve + Cancel (qty 2)
            o1 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=2)
            await client.post(f"/api/v1/orders/{o1['order_id']}/cancel", headers=b1_hdr, json={"reason": "测试释放"})

            # 3. Reserve + Timeout sweep (qty 3)
            o2 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=3)
            sf = get_session_factory()
            async with sf() as db:
                await db.execute(
                    update(Order)
                    .where(Order.order_id == o2["order_id"])
                    .values(expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5))
                )
                await db.commit()
            async with sf() as db:
                sw = await close_expired_orders(db, batch_size=5)
            assert o2["order_id"] in sw.closed_order_ids

            # 4. Reserve + Pay + Full refund w/ restock (qty 4)
            o3 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid, quantity=4)
            o3 = await _pay_order(client, b1_hdr, o3)
            rf = await client.post(
                f"/api/v1/orders/{o3['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"led_rf_{secrets.token_hex(6)}"},
                json={"reason": "全退回补", "restock_inventory": True},
            )
            assert rf.status_code == 200
            app_rf = await client.post(
                f"/api/v1/refunds/{rf.json()['refund']['refund_id']}/approve",
                headers=m1_hdr,
                json={"note": "回补"},
            )
            assert app_rf.status_code == 200

            led_resp = await client.get(
                f"/api/v1/admin/inventory/ledger?sku_id={sid}&limit=100",
                headers=adm_hdr,
            )
            assert led_resp.status_code == 200
            entries = led_resp.json()
            event_types = {e["event_type"] for e in entries}
            assert event_types == {
                "MERCHANT_ADJUST",
                "RESERVE",
                "RELEASE_CANCEL",
                "RELEASE_TIMEOUT",
                "COMMIT_SOLD",
                "REFUND_RESTOCK",
            }
            sum_avail = sum(e["delta_available"] for e in entries)
            sum_resv = sum(e["delta_reserved"] for e in entries)
            sum_sold = sum(e["delta_sold"] for e in entries)
            async with sf() as db:
                sku_row = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
                assert (sum_avail, sum_resv, sum_sold) == (
                    int(sku_row.available),
                    int(sku_row.reserved),
                    int(sku_row.sold),
                )
                assert (sum_avail, sum_resv, sum_sold) == (15, 0, 0)
                rec = await build_reconcile_report(db)
                assert rec.all_inventory_balanced is True
        await dispose_engine()
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_skip_locked_poison_isolation_and_explain() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            sku_101 = await _get_default_sku(client, 101)
            sku_102 = await _get_default_sku(client, 102)

            # Poison order on product 102; 3 healthy orders on product 101
            poison = await _create_order_via_api(client, b1_hdr, product_id=102, sku_id=sku_102["sku_id"], quantity=1)
            healthy = [
                await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sku_101["sku_id"], quantity=1)
                for _ in range(3)
            ]
            past = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=15)
            sf = get_session_factory()
            async with sf() as db:
                await db.execute(
                    update(Order)
                    .where(Order.order_id.in_([poison["order_id"], *[o["order_id"] for o in healthy]]))
                    .values(expires_at=past)
                )
                # Corrupt poison order's SKU reserved so release invariant raises RuntimeError
                await db.execute(
                    update(ProductSku)
                    .where(ProductSku.sku_id == sku_102["sku_id"])
                    .values(reserved=0)
                )
                await db.commit()

            async with sf() as db:
                sw = await close_expired_orders(db, batch_size=2, max_batches=5)
            assert sorted(sw.closed_order_ids) == sorted(o["order_id"] for o in healthy)
            assert poison["order_id"] not in sw.closed_order_ids

            async with sf() as db:
                p_row = await db.get(Order, poison["order_id"])
                assert p_row is not None and p_row.status == "PENDING"
                rel_cnt = int(
                    (
                        await db.execute(
                            select(func.count(InventoryLedger.ledger_id)).where(
                                InventoryLedger.order_id.in_([o["order_id"] for o in healthy]),
                                InventoryLedger.event_type == "RELEASE_TIMEOUT",
                            )
                        )
                    ).scalar_one()
                )
                assert rel_cnt == 3
                ev_cnt = int(
                    (
                        await db.execute(
                            select(func.count(OrderStatusEvent.event_id)).where(
                                OrderStatusEvent.order_id.in_([o["order_id"] for o in healthy]),
                                OrderStatusEvent.event_type == "ORDER_CLOSED_TIMEOUT",
                            )
                        )
                    ).scalar_one()
                )
                assert ev_cnt == 3

                # Verify real PG EXPLAIN for FOR UPDATE SKIP LOCKED query
                sql_sweep = text(
                    """
                    SELECT "OrderID", "ExpiresAt"
                    FROM orders
                    WHERE "Status" = 'PENDING' AND "ExpiresAt" IS NOT NULL AND "ExpiresAt" <= :now_ts
                    ORDER BY "ExpiresAt" ASC, "OrderID" ASC
                    LIMIT 10
                    FOR UPDATE SKIP LOCKED
                    """
                )
                default_plan = "\n".join(
                    str(r[0])
                    for r in (
                        await db.execute(text("EXPLAIN (FORMAT TEXT) " + sql_sweep.text), {"now_ts": past})
                    ).all()
                )
                assert "LockRows" in default_plan, default_plan

                await db.execute(text("SET LOCAL enable_seqscan = off"))
                idx_plan = "\n".join(
                    str(r[0])
                    for r in (
                        await db.execute(text("EXPLAIN (FORMAT TEXT) " + sql_sweep.text), {"now_ts": past})
                    ).all()
                )
                assert "LockRows" in idx_plan, idx_plan
                assert "idx_orders_pending_expires_pg" in idx_plan, idx_plan
                await db.rollback()
        await dispose_engine()
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_alembic_roundtrip_with_p13_statuses() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        cfg = _alembic_cfg(TEST_PG_URL)
        await asyncio.to_thread(command.upgrade, cfg, "c4e8a91d2f07")
        await asyncio.to_thread(command.upgrade, cfg, "d8f1b3c5e219")
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            m1_hdr, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
            sku = await _get_default_sku(client, 101)

            o_ship = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sku["sku_id"], quantity=1)
            o_ship = await _pay_order(client, b1_hdr, o_ship)
            assert (
                await client.post(
                    f"/api/v1/merchant/orders/{o_ship['order_id']}/ship",
                    headers=m1_hdr,
                    json={"logistics_company": "顺丰速运"},
                )
            ).status_code == 200

            o_ref = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sku["sku_id"], quantity=1)
            o_ref = await _pay_order(client, b1_hdr, o_ref)
            rf = await client.post(
                f"/api/v1/orders/{o_ref['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": f"rt_ref_{secrets.token_hex(6)}"},
                json={"reason": "回滚前退款测试", "restock_inventory": True},
            )
            assert rf.status_code == 200
            assert (
                await client.post(
                    f"/api/v1/refunds/{rf.json()['refund']['refund_id']}/approve",
                    headers=m1_hdr,
                    json={"note": "通过"},
                )
            ).status_code == 200
        await dispose_engine()

        # Downgrade d8f1b3c5e219 -> c4e8a91d2f07 with SHIPPED & REFUNDED orders present
        await asyncio.to_thread(command.downgrade, cfg, "c4e8a91d2f07")
        eng = create_async_engine(TEST_PG_URL)
        try:
            async with eng.connect() as conn:
                rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
                assert rev == "c4e8a91d2f07"
                statuses = {
                    int(r[0]): str(r[1])
                    for r in (
                        await conn.execute(
                            text('SELECT "OrderID", "Status" FROM orders WHERE "OrderID" IN (:a, :b)'),
                            {"a": o_ship["order_id"], "b": o_ref["order_id"]},
                        )
                    ).all()
                }
                assert statuses[o_ship["order_id"]] == "PAID"
                assert statuses[o_ref["order_id"]] == "PAID"
                tables = {
                    str(r[0])
                    for r in (
                        await conn.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                        )
                    ).all()
                }
                assert "refunds" not in tables
                assert "order_status_events" not in tables
                assert "inventory_ledger" not in tables
                idx_exists = (
                    await conn.execute(
                        text(
                            "SELECT 1 FROM pg_indexes WHERE schemaname='public' "
                            "AND indexname='uq_refunds_one_pending_per_order_pg'"
                        )
                    )
                ).scalar_one_or_none()
                assert idx_exists is None
        finally:
            await eng.dispose()

        # Re-upgrade c4e8a91d2f07 -> EXPECTED_REVISION and verify full schema
        await asyncio.to_thread(command.upgrade, cfg, EXPECTED_REVISION)
        ver = await verify_postgres_db(TEST_PG_URL)
        assert ver["ok"] is True, ver["errors"]
        assert ver["revision"] == EXPECTED_REVISION
        assert ver["tables_count"] == len(EXPECTED_TABLES)
        assert ver["uq_refunds_one_pending_per_order_pg_present"] is True
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_multiprocess_concurrency_stress() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        report = await run_all_stress_scenarios(TEST_PG_URL, reset_schema=True)
        assert report["all_passed"] is True, report
        assert report["total_deadlocks"] == 0, report
        for s in report["scenarios"]:
            assert s["passed"] is True, s
    finally:
        _restore_app_env(old)


@pytest.mark.asyncio
async def test_p13_review_regressions_on_postgres() -> None:
    await _ensure_pg_available(TEST_PG_URL)
    await _reset_pg_schema(TEST_PG_URL)
    old = _configure_app_env(TEST_PG_URL)
    try:
        app = create_app()
        async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            b1_hdr, _ = await _login(client, "demo_buyer", "DemoBuyer#2026", "customer")
            m1_hdr, _ = await _login(client, "拼宝东自营茶居馆", "DemoMerchant#2026", "merchant")
            adm_hdr, _ = await _login(client, "demo_admin", "DemoAdmin#2026", "admin")

            sku_101 = await _get_default_sku(client, 101)
            sku_102 = await _get_default_sku(client, 102)
            sid_101 = sku_101["sku_id"]
            sid_102 = sku_102["sku_id"]
            sf = get_session_factory()

            # H1 + M3 + L7: buyer squats mock_pay event_id=f"ref_{refund_no}", reviewer overrides restock_inventory,
            # buyer retries original refund Idempotency-Key (must replay 200), reviewer replays with conflicting flag (409).
            o1 = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid_101, quantity=1)
            o1 = await _pay_order(client, b1_hdr, o1)
            idem_h1 = f"rev_h1_{secrets.token_hex(6)}"
            rf1 = await client.post(
                f"/api/v1/orders/{o1['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_h1},
                json={"reason": "全退申请", "restock_inventory": True},
            )
            assert rf1.status_code == 200, rf1.text
            ref1_id = rf1.json()["refund"]["refund_id"]
            ref1_no = rf1.json()["refund"]["refund_no"]

            squat = await client.post(
                f"/api/v1/orders/{o1['order_id']}/pay/mock",
                headers=b1_hdr,
                json={
                    "event_id": f"ref_{ref1_no}",
                    "amount_cents": o1["total_cents"],
                    "simulated_outcome": "succeeded",
                },
            )
            assert squat.status_code == 200, squat.text
            assert squat.json()["anomaly_flag"] == "DUPLICATE_SUCCESS"

            # Reviewer overrides restock_inventory True -> False and approves; must NOT collide with mock_pay event_id!
            app1 = await client.post(
                f"/api/v1/refunds/{ref1_id}/approve",
                headers=m1_hdr,
                json={"note": "改为不退库", "restock_inventory": False},
            )
            assert app1.status_code == 200, app1.text
            assert app1.json()["refund"]["status"] == "SUCCEEDED"
            assert app1.json()["refund"]["restock_inventory"] is False
            async with sf() as db:
                ref_ev = (
                    await db.execute(
                        select(PaymentEvent).where(
                            PaymentEvent.provider == "mock_refund",
                            PaymentEvent.event_id == f"ref_{ref1_no}",
                        )
                    )
                ).scalar_one_or_none()
                assert ref_ev is not None and ref_ev.event_type == "REFUND_SUCCEEDED"

            # M3: buyer retrying original request (restock_inventory=True) must replay 200 idempotently!
            retry_orig = await client.post(
                f"/api/v1/orders/{o1['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_h1},
                json={"reason": "全退申请", "restock_inventory": True},
            )
            assert retry_orig.status_code == 200, retry_orig.text
            assert retry_orig.json()["idempotent_replay"] is True
            assert retry_orig.json()["refund"]["refund_id"] == ref1_id

            # L7: reviewer replaying approve with conflicting restock_inventory=True must return 409!
            app1_conflict = await client.post(
                f"/api/v1/refunds/{ref1_id}/approve",
                headers=m1_hdr,
                json={"note": "冲突重放", "restock_inventory": True},
            )
            assert app1_conflict.status_code == 409, app1_conflict.text
            assert app1_conflict.json()["code"] == "REFUND_IDEMPOTENCY_CONFLICT"

            # M3 reverse direction on SHIPPED: buyer False -> reviewer True -> buyer retries False (200 replay)
            o_rev = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid_101, quantity=1)
            o_rev = await _pay_order(client, b1_hdr, o_rev)
            assert (
                await client.post(
                    f"/api/v1/merchant/orders/{o_rev['order_id']}/ship",
                    headers=m1_hdr,
                    json={"logistics_company": "中通"},
                )
            ).status_code == 200
            idem_rev = f"rev_m3_{secrets.token_hex(6)}"
            rf_rev = await client.post(
                f"/api/v1/orders/{o_rev['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_rev},
                json={"reason": "仅退款", "restock_inventory": False},
            )
            assert rf_rev.status_code == 200
            assert (
                await client.post(
                    f"/api/v1/refunds/{rf_rev.json()['refund']['refund_id']}/approve",
                    headers=m1_hdr,
                    json={"note": "退货回补", "restock_inventory": True},
                )
            ).status_code == 200
            rf_rev_retry = await client.post(
                f"/api/v1/orders/{o_rev['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_rev},
                json={"reason": "仅退款", "restock_inventory": False},
            )
            assert rf_rev_retry.status_code == 200, rf_rev_retry.text
            assert rf_rev_retry.json()["idempotent_replay"] is True

            # M5: simulated_outcome='failed' on non-PENDING order logs PAYMENT_ANOMALY with duplicate_payment_blocked=True
            fail_on_refunded = await client.post(
                f"/api/v1/orders/{o1['order_id']}/pay/mock",
                headers=b1_hdr,
                json={
                    "event_id": f"rev_m5_{secrets.token_hex(6)}",
                    "amount_cents": o1["total_cents"],
                    "simulated_outcome": "failed",
                },
            )
            assert fail_on_refunded.status_code == 200, fail_on_refunded.text
            assert fail_on_refunded.json()["duplicate_payment_blocked"] is True
            assert fail_on_refunded.json()["anomaly_flag"] == "PAYMENT_AFTER_PAID"

            # L6: replay partial refund with amount_cents=None must return 409 REFUND_IDEMPOTENCY_CONFLICT
            o_part = await _create_order_via_api(client, b1_hdr, product_id=101, sku_id=sid_101, quantity=1)
            o_part = await _pay_order(client, b1_hdr, o_part)
            idem_l6 = f"rev_l6_{secrets.token_hex(6)}"
            assert (
                await client.post(
                    f"/api/v1/orders/{o_part['order_id']}/refunds",
                    headers={**b1_hdr, "Idempotency-Key": idem_l6},
                    json={"amount_cents": o_part["total_cents"] // 2, "reason": "部分退款"},
                )
            ).status_code == 200
            l6_replay = await client.post(
                f"/api/v1/orders/{o_part['order_id']}/refunds",
                headers={**b1_hdr, "Idempotency-Key": idem_l6},
                json={"reason": "省略金额重放"},
            )
            assert l6_replay.status_code == 409, l6_replay.text
            assert l6_replay.json()["code"] == "REFUND_IDEMPOTENCY_CONFLICT"

            # M4: overflow INT32 and non-ASCII digits must return 404 (never 500 or coerce Arabic-Indic digits)
            for bad_ref in ("999999999999999999999999", "²", "٢"):
                assert (await client.get(f"/api/v1/orders/{bad_ref}/events", headers=b1_hdr)).status_code == 404
                assert (await client.get(f"/api/v1/orders/{bad_ref}", headers=b1_hdr)).status_code == 404

            # L8: multi-item order shipping creates LogisticsInfo for ALL OrderItems
            p1 = await client.post(
                "/api/v1/cart/confirmations/preview",
                headers=b1_hdr,
                json={"product_id": 101, "sku_id": sid_101, "quantity": 1},
            )
            c1 = (
                await client.post(
                    "/api/v1/cart/confirm",
                    headers=b1_hdr,
                    json={"confirmation_token": p1.json()["confirmation_token"]},
                )
            ).json()
            p2 = await client.post(
                "/api/v1/cart/confirmations/preview",
                headers=b1_hdr,
                json={"product_id": 102, "sku_id": sid_102, "quantity": 1},
            )
            c2 = (
                await client.post(
                    "/api/v1/cart/confirm",
                    headers=b1_hdr,
                    json={"confirmation_token": p2.json()["confirmation_token"]},
                )
            ).json()
            op = (
                await client.post(
                    "/api/v1/orders/preview",
                    headers=b1_hdr,
                    json={"cart_item_ids": [c1["cart_item_id"], c2["cart_item_id"]]},
                )
            ).json()
            o_multi = (
                await client.post(
                    "/api/v1/orders",
                    headers={**b1_hdr, "Idempotency-Key": f"rev_l8_{secrets.token_hex(6)}"},
                    json={
                        "cart_item_ids": [c1["cart_item_id"], c2["cart_item_id"]],
                        "expected_total_cents": op["total_cents"],
                    },
                )
            ).json()["order"]
            o_multi = await _pay_order(client, b1_hdr, o_multi)
            sh_multi = await client.post(
                f"/api/v1/merchant/orders/{o_multi['order_id']}/ship",
                headers=m1_hdr,
                json={"logistics_company": "顺丰速运", "tracking_number": "SFMULTI01"},
            )
            assert sh_multi.status_code == 200, sh_multi.text
            async with sf() as db:
                log_cnt = int(
                    (
                        await db.execute(
                            select(func.count(LogisticsInfo.logistics_id)).where(
                                LogisticsInfo.order_item_id.in_(
                                    [it["order_item_id"] for it in o_multi["items"]]
                                )
                            )
                        )
                    ).scalar_one()
                )
                assert log_cnt == 2

            # L11c: invalid event_type filter returns 400
            bad_led = await client.get("/api/v1/admin/inventory/ledger?event_type=BOGUS", headers=adm_hdr)
            assert bad_led.status_code == 400, bad_led.text
            assert bad_led.json()["code"] == "INVALID_LEDGER_EVENT_TYPE"

            # H2: update_merchant_sku must refresh stale ORM state (populate_existing=True) and compute exact delta
            sku_new = await client.post(
                "/api/v1/merchant/products/101/skus",
                headers=m1_hdr,
                json={
                    "sku_code": f"SKU-STALE-{secrets.token_hex(3).upper()}",
                    "spec_combination": {"版本": "防覆盖测试"},
                    "price_cents": 5000,
                    "available": 20,
                },
            )
            assert sku_new.status_code == 201, sku_new.text
            sid_stale = sku_new.json()["sku_id"]

            async with sf() as stale_db:
                # Pre-load SKU with available=20 into stale_db identity map
                loaded = (
                    await stale_db.execute(select(ProductSku).where(ProductSku.sku_id == sid_stale))
                ).scalar_one()
                assert int(loaded.available) == 20

                # Concurrent session deducts 5 units (committed available=15)
                async with sf() as other_db:
                    await update_merchant_sku(
                        other_db,
                        merchant_id=1,
                        sku_id=sid_stale,
                        req=SkuUpdateRequest(available=15),
                    )

                # Reusing stale_db to set available=18 must see live 15 -> delta=+3 (NOT -2!)
                updated = await update_merchant_sku(
                    stale_db,
                    merchant_id=1,
                    sku_id=sid_stale,
                    req=SkuUpdateRequest(available=18),
                )
                assert updated.available == 18

            async with sf() as db:
                sku_row = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid_stale))).scalar_one()
                da, dr, ds = (
                    await db.execute(
                        select(
                            func.coalesce(func.sum(InventoryLedger.delta_available), 0),
                            func.coalesce(func.sum(InventoryLedger.delta_reserved), 0),
                            func.coalesce(func.sum(InventoryLedger.delta_sold), 0),
                        ).where(InventoryLedger.sku_id == sid_stale)
                    )
                ).one()
                assert (int(sku_row.available), int(sku_row.reserved), int(sku_row.sold)) == (18, 0, 0)
                assert (int(da), int(dr), int(ds)) == (18, 0, 0)
                rec = await build_reconcile_report(db)
                assert rec.all_inventory_balanced is True
    finally:
        _restore_app_env(old)

