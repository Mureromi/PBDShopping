"""PostgreSQL 16 multi-process concurrency stress benchmark for PBDShopping P1.3.

Spawns independent OS processes (multiprocessing 'spawn') with separate asyncpg pools
synchronized via Barriers to exercise real PostgreSQL row-locking, atomic conditional
updates, Idempotency-Key conflict/replay, FOR UPDATE SKIP LOCKED timeout sweeping,
and mixed pay/cancel/SKU-default/refund races.

By default refuses to target any database whose name does not contain 'test'.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import multiprocessing
import os
import secrets
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import func, select, text, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.database import (  # noqa: E402
    dispose_engine,
    get_session_factory,
    init_db_engine,
    run_alembic_upgrade,
)
from app.core.exceptions import AppError  # noqa: E402
from app.models.entities import (  # noqa: E402
    CartItem,
    Customer,
    Inventory,
    InventoryLedger,
    Merchant,
    Order,
    OrderStatusEvent,
    Product,
    ProductCategory,
    ProductSku,
    Refund,
)
from app.modules.catalog.schemas import SkuUpdateRequest  # noqa: E402
from app.modules.catalog.service import update_merchant_sku  # noqa: E402
from app.modules.trade.schemas import (  # noqa: E402
    ExpectedOrderItem,
    RefundCreateRequest,
    RefundReviewRequest,
)
from app.modules.trade.service import (  # noqa: E402
    approve_order_refund,
    build_reconcile_report,
    cancel_customer_order,
    close_expired_orders,
    create_order_from_cart,
    mock_pay_order,
    request_order_refund,
    reset_sweep_backoff,
)
from app.modules.trade.state_machine import ALLOWED_TRANSITIONS  # noqa: E402
from scripts.seed_data import (  # noqa: E402
    seed_if_empty,
    seed_policies_if_empty,
    sync_p12_v2_data_if_needed,
)

DEFAULT_TEST_PG_URL = "postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping_test"


def _is_deadlock_exc(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        sqlstate = getattr(cur, "sqlstate", None) or getattr(cur, "pgcode", None)
        if sqlstate in ("40P01", "40001"):
            return True
        msg = str(cur).lower()
        if "deadlock detected" in msg or "deadlock" in msg or "serializationfailure" in msg:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _percentiles_ms(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0, "avg_ms": 0.0}
    ordered = sorted(samples)
    n = len(ordered)

    def _pct(p: float) -> float:
        idx = min(n - 1, max(0, math.ceil((p / 100.0) * n) - 1))
        return round(ordered[idx], 2)

    return {
        "p50_ms": _pct(50),
        "p95_ms": _pct(95),
        "p99_ms": _pct(99),
        "max_ms": round(ordered[-1], 2),
        "avg_ms": round(sum(ordered) / n, 2),
    }


def _assert_safe_pg_url(pg_url: str, *, allow_non_test_db: bool) -> str:
    parsed = make_url(pg_url)
    if not parsed.drivername.startswith("postgresql"):
        raise ValueError(f"Expected a PostgreSQL URL, got driver: {parsed.drivername}")
    db_name = (parsed.database or "").strip()
    if not allow_non_test_db and "test" not in db_name.lower():
        raise ValueError(
            f"Refusing to run destructive concurrency stress benchmark against non-test DB '{db_name}'. "
            "Pass --allow-non-test-db to override explicitly."
        )
    return db_name


async def _reset_and_seed_pg(pg_url: str) -> None:
    eng = create_async_engine(pg_url, isolation_level="AUTOCOMMIT")
    try:
        async with eng.connect() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
            await conn.execute(text("GRANT ALL ON SCHEMA public TO CURRENT_USER"))
    finally:
        await eng.dispose()

    os.environ["DATABASE_URL"] = pg_url
    get_settings.cache_clear()
    await dispose_engine()
    await asyncio.to_thread(run_alembic_upgrade, pg_url, "head")
    init_db_engine(pg_url)
    await seed_if_empty()
    await seed_policies_if_empty()
    await sync_p12_v2_data_if_needed()


def _configure_worker_db(pg_url: str) -> None:
    os.environ["DATABASE_URL"] = pg_url
    os.environ["DB_POOL_SIZE"] = "3"
    os.environ["DB_MAX_OVERFLOW"] = "3"
    os.environ["DB_POOL_TIMEOUT"] = "30"
    get_settings.cache_clear()
    init_db_engine(pg_url)


# ---------------------------------------------------------------------------
# Scenario 1: Flash-sale oversell race (6 processes x 10 buyers vs stock=20)
# ---------------------------------------------------------------------------


def _s1_worker(
    worker_id: int,
    pg_url: str,
    buyers: list[dict[str, Any]],
    barrier: Any,
    result_queue: Any,
) -> None:
    async def _run() -> dict[str, Any]:
        _configure_worker_db(pg_url)
        try:
            sf = get_session_factory()
            latencies: list[float] = []
            succeeded = 0
            out_of_stock = 0
            deadlocks = 0
            unexpected: list[str] = []
            order_ids: list[int] = []

            async def _submit(b: dict[str, Any]) -> None:
                nonlocal succeeded, out_of_stock, deadlocks
                t0 = time.perf_counter()
                try:
                    async with sf() as db:
                        res = await create_order_from_cart(
                            db,
                            customer_id=b["customer_id"],
                            idem_key=b["idem_key"],
                            cart_item_ids=[b["cart_item_id"]],
                            expected_total_cents=b["price_cents"],
                            expected_items=[
                                ExpectedOrderItem(
                                    cart_item_id=b["cart_item_id"],
                                    product_id=b["product_id"],
                                    sku_id=b["sku_id"],
                                    merchant_id=b["merchant_id"],
                                    quantity=1,
                                    unit_price_cents=b["price_cents"],
                                    item_token=b["item_token"],
                                )
                            ],
                        )
                    succeeded += 1
                    order_ids.append(int(res.order.order_id))
                except AppError as exc:
                    if exc.code == "OUT_OF_STOCK" and exc.status_code == 409:
                        out_of_stock += 1
                    else:
                        unexpected.append(f"AppError({exc.status_code}:{exc.code}): {exc.message}")
                except Exception as exc:
                    if _is_deadlock_exc(exc):
                        deadlocks += 1
                    unexpected.append(f"{type(exc).__name__}: {exc}")
                finally:
                    latencies.append((time.perf_counter() - t0) * 1000.0)

            barrier.wait(timeout=30)
            await asyncio.gather(*[_submit(b) for b in buyers])
            return {
                "worker_id": worker_id,
                "succeeded": succeeded,
                "out_of_stock": out_of_stock,
                "deadlocks": deadlocks,
                "unexpected": unexpected,
                "order_ids": order_ids,
                "latencies_ms": latencies,
            }
        finally:
            await dispose_engine()

    result_queue.put(asyncio.run(_run()))


async def _run_scenario_1_flash_sale(pg_url: str, ctx: Any) -> dict[str, Any]:
    sf = get_session_factory()
    tag = secrets.token_hex(4)
    initial_stock = 20
    price_cents = 1999
    num_procs = 6
    buyers_per_proc = 10
    total_buyers = num_procs * buyers_per_proc

    async with sf() as db:
        cat_id = int((await db.execute(select(ProductCategory.category_id).limit(1))).scalar_one())
        merchant_id = int((await db.execute(select(Merchant.merchant_id).limit(1))).scalar_one())
        prod = Product(
            category_id=cat_id,
            merchant_id=merchant_id,
            product_name=f"P1.3秒杀压测商品-{tag}",
            description="flash sale concurrency test",
            price=price_cents,
            spu_code=f"SPU-FS-{tag}",
            is_active=True,
        )
        db.add(prod)
        await db.flush()
        pid = int(prod.product_id)

        db.add(Inventory(product_id=pid, available=initial_stock, reserved=0, sold=0))
        sku = ProductSku(
            product_id=pid,
            sku_code=f"SKU-FS-{tag}",
            sku_name="秒杀标准款",
            spec_combination={"版本": "秒杀"},
            spec_fingerprint=f"fp-fs-{tag}",
            price_cents=price_cents,
            available=initial_stock,
            reserved=0,
            sold=0,
            is_default=True,
            is_active=True,
        )
        db.add(sku)
        await db.flush()
        sid = int(sku.sku_id)

        buyers: list[dict[str, Any]] = []
        for i in range(total_buyers):
            cust = Customer(
                customer_name=f"s1_buyer_{tag}_{i}",
                password="not_used_for_login",
                money=100_000,
            )
            db.add(cust)
            await db.flush()
            tok = secrets.token_hex(16)
            ci = CartItem(
                customer_id=int(cust.customer_id),
                product_id=pid,
                sku_id=sid,
                cart_sku_key=sid,
                quantity=1,
                item_token=tok,
            )
            db.add(ci)
            await db.flush()
            buyers.append(
                {
                    "customer_id": int(cust.customer_id),
                    "cart_item_id": int(ci.cart_item_id),
                    "product_id": pid,
                    "sku_id": sid,
                    "merchant_id": merchant_id,
                    "price_cents": price_cents,
                    "item_token": tok,
                    "idem_key": f"fs_{tag}_{i:03d}_{secrets.token_hex(4)}",
                }
            )
        await db.commit()

    barrier = ctx.Barrier(num_procs)
    q = ctx.Queue()
    procs = [
        ctx.Process(
            target=_s1_worker,
            args=(
                w,
                pg_url,
                buyers[w * buyers_per_proc : (w + 1) * buyers_per_proc],
                barrier,
                q,
            ),
        )
        for w in range(num_procs)
    ]
    t0 = time.perf_counter()
    for p in procs:
        p.start()
    worker_results = [q.get(timeout=90) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    elapsed = time.perf_counter() - t0

    succeeded = sum(r["succeeded"] for r in worker_results)
    out_of_stock = sum(r["out_of_stock"] for r in worker_results)
    deadlocks = sum(r["deadlocks"] for r in worker_results)
    unexpected = [e for r in worker_results for e in r["unexpected"]]
    all_lats = [x for r in worker_results for x in r["latencies_ms"]]

    async with sf() as db:
        sku_row = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
        inv_row = (await db.execute(select(Inventory).where(Inventory.product_id == pid))).scalar_one()
        ledger_rows = (
            (
                await db.execute(
                    select(InventoryLedger).where(
                        InventoryLedger.sku_id == sid,
                        InventoryLedger.event_type == "RESERVE",
                    )
                )
            )
            .scalars()
            .all()
        )
        reconcile = await build_reconcile_report(db)

    sku_state = (int(sku_row.available), int(sku_row.reserved), int(sku_row.sold))
    inv_state = (int(inv_row.available), int(inv_row.reserved), int(inv_row.sold))
    ledger_sum = (
        sum(int(r.delta_available) for r in ledger_rows),
        sum(int(r.delta_reserved) for r in ledger_rows),
        sum(int(r.delta_sold) for r in ledger_rows),
    )
    passed = (
        succeeded == initial_stock
        and out_of_stock == total_buyers - initial_stock
        and deadlocks == 0
        and len(unexpected) == 0
        and sku_state == (0, initial_stock, 0)
        and inv_state == (0, initial_stock, 0)
        and len(ledger_rows) == initial_stock
        and ledger_sum == (-initial_stock, initial_stock, 0)
        and reconcile.all_inventory_balanced
    )
    return {
        "scenario": "flash_sale_oversell",
        "processes": num_procs,
        "total_requests": total_buyers,
        "initial_stock": initial_stock,
        "elapsed_s": round(elapsed, 3),
        "throughput_ops_s": round(total_buyers / max(elapsed, 1e-6), 2),
        "latency": _percentiles_ms(all_lats),
        "succeeded": succeeded,
        "out_of_stock": out_of_stock,
        "deadlocks": deadlocks,
        "unexpected_errors": unexpected[:10],
        "sku_final": list(sku_state),
        "inventory_final": list(inv_state),
        "reserve_ledger_count": len(ledger_rows),
        "reserve_ledger_sum": list(ledger_sum),
        "reconcile_balanced": reconcile.all_inventory_balanced,
        "passed": passed,
    }


# ---------------------------------------------------------------------------
# Scenario 2: Same Idempotency-Key storm (4 processes x 4 submits = 16)
# ---------------------------------------------------------------------------


def _s2_worker(
    worker_id: int,
    pg_url: str,
    payload: dict[str, Any],
    submits_per_proc: int,
    barrier: Any,
    result_queue: Any,
) -> None:
    async def _run() -> dict[str, Any]:
        _configure_worker_db(pg_url)
        try:
            sf = get_session_factory()
            created = 0
            replays = 0
            not_found_404 = 0
            server_500 = 0
            deadlocks = 0
            order_ids: list[int] = []
            latencies: list[float] = []
            unexpected: list[str] = []

            async def _submit() -> None:
                nonlocal created, replays, not_found_404, server_500, deadlocks
                t0 = time.perf_counter()
                try:
                    async with sf() as db:
                        res = await create_order_from_cart(
                            db,
                            customer_id=payload["customer_id"],
                            idem_key=payload["idem_key"],
                            cart_item_ids=[payload["cart_item_id"]],
                            expected_total_cents=payload["expected_total_cents"],
                            expected_items=[
                                ExpectedOrderItem(
                                    cart_item_id=payload["cart_item_id"],
                                    product_id=payload["product_id"],
                                    sku_id=payload["sku_id"],
                                    merchant_id=payload["merchant_id"],
                                    quantity=payload["quantity"],
                                    unit_price_cents=payload["price_cents"],
                                    item_token=payload["item_token"],
                                )
                            ],
                        )
                    order_ids.append(int(res.order.order_id))
                    if res.idempotent_replay:
                        replays += 1
                    else:
                        created += 1
                except AppError as exc:
                    if exc.status_code == 404:
                        not_found_404 += 1
                    elif exc.status_code >= 500:
                        server_500 += 1
                    unexpected.append(f"AppError({exc.status_code}:{exc.code}): {exc.message}")
                except Exception as exc:
                    if _is_deadlock_exc(exc):
                        deadlocks += 1
                    server_500 += 1
                    unexpected.append(f"{type(exc).__name__}: {exc}")
                finally:
                    latencies.append((time.perf_counter() - t0) * 1000.0)

            barrier.wait(timeout=30)
            await asyncio.gather(*[_submit() for _ in range(submits_per_proc)])
            return {
                "worker_id": worker_id,
                "created": created,
                "replays": replays,
                "not_found_404": not_found_404,
                "server_500": server_500,
                "deadlocks": deadlocks,
                "order_ids": order_ids,
                "latencies_ms": latencies,
                "unexpected": unexpected,
            }
        finally:
            await dispose_engine()

    result_queue.put(asyncio.run(_run()))


async def _run_scenario_2_idem_storm(pg_url: str, ctx: Any) -> dict[str, Any]:
    sf = get_session_factory()
    tag = secrets.token_hex(4)
    num_procs = 4
    submits_per_proc = 4
    total_reqs = num_procs * submits_per_proc
    price_cents = 2500
    qty = 2
    initial_stock = 10

    async with sf() as db:
        cat_id = int((await db.execute(select(ProductCategory.category_id).limit(1))).scalar_one())
        merchant_id = int((await db.execute(select(Merchant.merchant_id).limit(1))).scalar_one())
        cust = Customer(
            customer_name=f"s2_buyer_{tag}",
            password="not_used_for_login",
            money=100_000,
        )
        prod = Product(
            category_id=cat_id,
            merchant_id=merchant_id,
            product_name=f"P1.3幂等风暴商品-{tag}",
            description="idempotency storm test",
            price=price_cents,
            spu_code=f"SPU-IDEM-{tag}",
            is_active=True,
        )
        db.add_all([cust, prod])
        await db.flush()
        pid = int(prod.product_id)
        cid_user = int(cust.customer_id)

        db.add(Inventory(product_id=pid, available=initial_stock, reserved=0, sold=0))
        sku = ProductSku(
            product_id=pid,
            sku_code=f"SKU-IDEM-{tag}",
            sku_name="幂等标准款",
            spec_combination={"版本": "标准"},
            spec_fingerprint=f"fp-idem-{tag}",
            price_cents=price_cents,
            available=initial_stock,
            reserved=0,
            sold=0,
            is_default=True,
            is_active=True,
        )
        db.add(sku)
        await db.flush()
        sid = int(sku.sku_id)

        tok = secrets.token_hex(16)
        ci = CartItem(
            customer_id=cid_user,
            product_id=pid,
            sku_id=sid,
            cart_sku_key=sid,
            quantity=qty,
            item_token=tok,
        )
        db.add(ci)
        await db.commit()
        payload = {
            "customer_id": cid_user,
            "cart_item_id": int(ci.cart_item_id),
            "product_id": pid,
            "sku_id": sid,
            "merchant_id": merchant_id,
            "price_cents": price_cents,
            "quantity": qty,
            "expected_total_cents": price_cents * qty,
            "item_token": tok,
            "idem_key": f"idem_storm_{tag}_{secrets.token_hex(4)}",
        }

    barrier = ctx.Barrier(num_procs)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_s2_worker, args=(w, pg_url, payload, submits_per_proc, barrier, q))
        for w in range(num_procs)
    ]
    t0 = time.perf_counter()
    for p in procs:
        p.start()
    worker_results = [q.get(timeout=90) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    elapsed = time.perf_counter() - t0

    created = sum(r["created"] for r in worker_results)
    replays = sum(r["replays"] for r in worker_results)
    not_found_404 = sum(r["not_found_404"] for r in worker_results)
    server_500 = sum(r["server_500"] for r in worker_results)
    deadlocks = sum(r["deadlocks"] for r in worker_results)
    unexpected = [e for r in worker_results for e in r["unexpected"]]
    distinct_order_ids = sorted({oid for r in worker_results for oid in r["order_ids"]})
    all_lats = [x for r in worker_results for x in r["latencies_ms"]]

    async with sf() as db:
        sku_row = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
        inv_row = (await db.execute(select(Inventory).where(Inventory.product_id == pid))).scalar_one()
        ledger_cnt = 0
        if len(distinct_order_ids) == 1:
            ledger_cnt = int(
                (
                    await db.execute(
                        select(func.count(InventoryLedger.ledger_id)).where(
                            InventoryLedger.order_id == distinct_order_ids[0]
                        )
                    )
                ).scalar_one()
            )
        reconcile = await build_reconcile_report(db)

    sku_state = (int(sku_row.available), int(sku_row.reserved), int(sku_row.sold))
    inv_state = (int(inv_row.available), int(inv_row.reserved), int(inv_row.sold))
    passed = (
        created == 1
        and replays == total_reqs - 1
        and not_found_404 == 0
        and server_500 == 0
        and deadlocks == 0
        and len(unexpected) == 0
        and len(distinct_order_ids) == 1
        and ledger_cnt == 1
        and sku_state == (initial_stock - qty, qty, 0)
        and inv_state == (initial_stock - qty, qty, 0)
        and reconcile.all_inventory_balanced
    )
    return {
        "scenario": "idempotency_key_storm",
        "processes": num_procs,
        "total_requests": total_reqs,
        "elapsed_s": round(elapsed, 3),
        "throughput_ops_s": round(total_reqs / max(elapsed, 1e-6), 2),
        "latency": _percentiles_ms(all_lats),
        "created_count": created,
        "replay_count": replays,
        "distinct_order_ids_count": len(distinct_order_ids),
        "not_found_404": not_found_404,
        "server_500": server_500,
        "deadlocks": deadlocks,
        "unexpected_errors": unexpected[:10],
        "order_ledger_count": ledger_cnt,
        "sku_final": list(sku_state),
        "inventory_final": list(inv_state),
        "reconcile_balanced": reconcile.all_inventory_balanced,
        "passed": passed,
    }


# ---------------------------------------------------------------------------
# Scenario 3: FOR UPDATE SKIP LOCKED multi-process sweeper (120 orders, 6 procs)
# ---------------------------------------------------------------------------


def _s3_worker(
    worker_id: int,
    pg_url: str,
    batch_size: int,
    barrier: Any,
    result_queue: Any,
) -> None:
    async def _run() -> dict[str, Any]:
        _configure_worker_db(pg_url)
        reset_sweep_backoff()
        try:
            sf = get_session_factory()
            claimed: list[int] = []
            deadlocks = 0
            unexpected: list[str] = []
            t0 = 0.0
            elapsed_ms = 0.0
            barrier.wait(timeout=30)
            t0 = time.perf_counter()
            try:
                async with sf() as db:
                    res = await close_expired_orders(db, batch_size=batch_size, max_batches=40)
                claimed.extend(int(oid) for oid in res.closed_order_ids)
            except Exception as exc:
                if _is_deadlock_exc(exc):
                    deadlocks += 1
                unexpected.append(f"{type(exc).__name__}: {exc}")
            finally:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "worker_id": worker_id,
                "claimed_ids": claimed,
                "claimed_count": len(claimed),
                "deadlocks": deadlocks,
                "unexpected": unexpected,
                "elapsed_ms": round(elapsed_ms, 2),
            }
        finally:
            await dispose_engine()

    result_queue.put(asyncio.run(_run()))


async def _run_scenario_3_skip_locked_sweeper(pg_url: str, ctx: Any) -> dict[str, Any]:
    sf = get_session_factory()
    tag = secrets.token_hex(4)
    num_skus = 5
    total_orders = 120
    num_procs = 6
    batch_size = 10
    initial_stock = 40
    price_cents = 1500

    sku_ids: list[int] = []
    prod_ids: list[int] = []
    created_order_ids: list[int] = []

    async with sf() as db:
        cat_id = int((await db.execute(select(ProductCategory.category_id).limit(1))).scalar_one())
        merchant_id = int((await db.execute(select(Merchant.merchant_id).limit(1))).scalar_one())
        cust = Customer(
            customer_name=f"s3_buyer_{tag}",
            password="not_used_for_login",
            money=1_000_000,
        )
        db.add(cust)
        await db.flush()
        cust_id = int(cust.customer_id)

        for i in range(num_skus):
            p = Product(
                category_id=cat_id,
                merchant_id=merchant_id,
                product_name=f"P1.3超时关单压测商品-{tag}-{i}",
                description="skip locked sweeper test",
                price=price_cents,
                spu_code=f"SPU-SWP-{tag}-{i}",
                is_active=True,
            )
            db.add(p)
            await db.flush()
            pid = int(p.product_id)
            prod_ids.append(pid)
            db.add(Inventory(product_id=pid, available=initial_stock, reserved=0, sold=0))
            sku = ProductSku(
                product_id=pid,
                sku_code=f"SKU-SWP-{tag}-{i}",
                sku_name=f"压测规格-{i}",
                spec_combination={"批次": str(i)},
                spec_fingerprint=f"fp-swp-{tag}-{i}",
                price_cents=price_cents,
                available=initial_stock,
                reserved=0,
                sold=0,
                is_default=True,
                is_active=True,
            )
            db.add(sku)
            await db.flush()
            sku_ids.append(int(sku.sku_id))
        await db.commit()

    # Create 120 real PENDING orders overlapping across the 5 SKUs (24 per SKU)
    for idx in range(total_orders):
        sku_slot = idx % num_skus
        pid = prod_ids[sku_slot]
        sid = sku_ids[sku_slot]
        async with sf() as db:
            tok = secrets.token_hex(16)
            ci = CartItem(
                customer_id=cust_id,
                product_id=pid,
                sku_id=sid,
                cart_sku_key=sid,
                quantity=1,
                item_token=tok,
            )
            db.add(ci)
            await db.commit()
            cid = int(ci.cart_item_id)
        async with sf() as db:
            res = await create_order_from_cart(
                db,
                customer_id=cust_id,
                idem_key=f"swp_{tag}_{idx:03d}_{secrets.token_hex(3)}",
                cart_item_ids=[cid],
                expected_total_cents=price_cents,
                expected_items=[
                    ExpectedOrderItem(
                        cart_item_id=cid,
                        product_id=pid,
                        sku_id=sid,
                        merchant_id=merchant_id,
                        quantity=1,
                        unit_price_cents=price_cents,
                        item_token=tok,
                    )
                ],
            )
            created_order_ids.append(int(res.order.order_id))

    past_base = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10)
    async with sf() as db:
        for idx, oid in enumerate(created_order_ids):
            await db.execute(
                update(Order)
                .where(Order.order_id == oid)
                .values(expires_at=past_base + timedelta(milliseconds=idx * 5))
            )
        await db.commit()

    barrier = ctx.Barrier(num_procs)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_s3_worker, args=(w, pg_url, batch_size, barrier, q))
        for w in range(num_procs)
    ]
    t0 = time.perf_counter()
    for p in procs:
        p.start()
    worker_results = [q.get(timeout=90) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    elapsed = time.perf_counter() - t0

    all_claimed: list[int] = [oid for r in worker_results for oid in r["claimed_ids"]]
    unique_claimed = set(all_claimed)
    worker_dist = {f"w{r['worker_id']}": r["claimed_count"] for r in sorted(worker_results, key=lambda x: x["worker_id"])}
    workers_with_claims = sum(1 for r in worker_results if r["claimed_count"] > 0)
    deadlocks = sum(r["deadlocks"] for r in worker_results)
    unexpected = [e for r in worker_results for e in r["unexpected"]]

    async with sf() as db:
        skus = (
            (await db.execute(select(ProductSku).where(ProductSku.sku_id.in_(sku_ids))))
            .scalars()
            .all()
        )
        invs = (
            (await db.execute(select(Inventory).where(Inventory.product_id.in_(prod_ids))))
            .scalars()
            .all()
        )
        rel_cnt = int(
            (
                await db.execute(
                    select(func.count(InventoryLedger.ledger_id)).where(
                        InventoryLedger.order_id.in_(created_order_ids),
                        InventoryLedger.event_type == "RELEASE_TIMEOUT",
                    )
                )
            ).scalar_one()
        )
        net_ledger_rows = (
            await db.execute(
                select(
                    func.coalesce(func.sum(InventoryLedger.delta_available), 0),
                    func.coalesce(func.sum(InventoryLedger.delta_reserved), 0),
                    func.coalesce(func.sum(InventoryLedger.delta_sold), 0),
                ).where(InventoryLedger.order_id.in_(created_order_ids))
            )
        ).one()
        reconcile = await build_reconcile_report(db)

    all_reserved_zero = all(int(s.reserved) == 0 and int(s.available) == initial_stock for s in skus) and all(
        int(i.reserved) == 0 and int(i.available) == initial_stock for i in invs
    )
    net_ledger = (int(net_ledger_rows[0]), int(net_ledger_rows[1]), int(net_ledger_rows[2]))
    passed = (
        len(all_claimed) == total_orders
        and len(unique_claimed) == total_orders
        and unique_claimed == set(created_order_ids)
        and workers_with_claims >= 2
        and deadlocks == 0
        and len(unexpected) == 0
        and all_reserved_zero
        and rel_cnt == total_orders
        and net_ledger == (0, 0, 0)
        and reconcile.all_inventory_balanced
    )
    return {
        "scenario": "skip_locked_sweeper",
        "processes": num_procs,
        "batch_size": batch_size,
        "total_expired_orders": total_orders,
        "elapsed_s": round(elapsed, 3),
        "throughput_orders_s": round(total_orders / max(elapsed, 1e-6), 2),
        "worker_distribution": worker_dist,
        "workers_claiming_orders": workers_with_claims,
        "total_claimed": len(all_claimed),
        "unique_claimed": len(unique_claimed),
        "duplicates_claimed": len(all_claimed) - len(unique_claimed),
        "deadlocks": deadlocks,
        "unexpected_errors": unexpected[:10],
        "release_timeout_ledger_count": rel_cnt,
        "net_order_ledger_deltas": list(net_ledger),
        "all_stock_restored": all_reserved_zero,
        "reconcile_balanced": reconcile.all_inventory_balanced,
        "passed": passed,
    }


# ---------------------------------------------------------------------------
# Scenario 4: Mixed pay/cancel/SKU-default/refund concurrency race (4 procs)
# ---------------------------------------------------------------------------


def _s4_worker(
    worker_id: int,
    pg_url: str,
    cfg: dict[str, Any],
    barrier: Any,
    result_queue: Any,
) -> None:
    async def _run() -> dict[str, Any]:
        _configure_worker_db(pg_url)
        try:
            sf = get_session_factory()
            ops = 0
            expected_conflicts = 0
            deadlocks = 0
            unexpected: list[str] = []
            latencies: list[float] = []

            pending_orders: list[dict[str, int]] = cfg["pending_orders"]
            paid_orders: list[dict[str, int]] = cfg["paid_orders"]
            cust_id: int = cfg["customer_id"]
            merchant_id: int = cfg["merchant_id"]
            sku_a: int = cfg["sku_a"]
            sku_b: int = cfg["sku_b"]
            tag: str = cfg["tag"]

            allowed_codes = {
                "ORDER_NOT_CANCELLABLE",
                "REFUND_ALREADY_PENDING",
                "REFUND_IDEMPOTENCY_CONFLICT",
                "INVALID_ORDER_STATE_TRANSITION",
                "REFUND_AMOUNT_EXCEEDS_REMAINING",
                "REFUND_NOT_PENDING",
            }

            async def _timed(coro: Any) -> Any:
                nonlocal ops, expected_conflicts, deadlocks
                t0 = time.perf_counter()
                ops += 1
                try:
                    return await coro
                except AppError as exc:
                    if exc.code in allowed_codes and exc.status_code == 409:
                        expected_conflicts += 1
                    else:
                        unexpected.append(f"w{worker_id} AppError({exc.status_code}:{exc.code}): {exc.message}")
                    return None
                except Exception as exc:
                    if _is_deadlock_exc(exc):
                        deadlocks += 1
                    unexpected.append(f"w{worker_id} {type(exc).__name__}: {exc}")
                    return None
                finally:
                    latencies.append((time.perf_counter() - t0) * 1000.0)

            barrier.wait(timeout=30)

            if worker_id == 0:
                # Race mock_pay_order on all 20 PENDING orders + flip sku_b default
                async def _pay_one(o: dict[str, int]) -> None:
                    async with sf() as db:
                        await _timed(
                            mock_pay_order(
                                db,
                                customer_id=cust_id,
                                order_id=o["order_id"],
                                event_id=f"s4_pay_{tag}_{o['order_id']}",
                                amount_cents=o["amount_cents"],
                                simulated_outcome="succeeded",
                            )
                        )

                async def _flip_b() -> None:
                    for _ in range(6):
                        async with sf() as db:
                            await _timed(
                                update_merchant_sku(
                                    db,
                                    merchant_id=merchant_id,
                                    sku_id=sku_b,
                                    req=SkuUpdateRequest(is_default=True),
                                )
                            )
                        await asyncio.sleep(0.005)

                await asyncio.gather(_flip_b(), *[_pay_one(o) for o in pending_orders])

            elif worker_id == 1:
                # Race cancel_customer_order in reverse order + flip sku_a default
                async def _cancel_one(o: dict[str, int]) -> None:
                    async with sf() as db:
                        await _timed(
                            cancel_customer_order(
                                db,
                                customer_id=cust_id,
                                order_id=o["order_id"],
                                reason="混跑并发取消测试",
                            )
                        )

                async def _flip_a() -> None:
                    for _ in range(6):
                        async with sf() as db:
                            await _timed(
                                update_merchant_sku(
                                    db,
                                    merchant_id=merchant_id,
                                    sku_id=sku_a,
                                    req=SkuUpdateRequest(is_default=True),
                                )
                            )
                        await asyncio.sleep(0.005)

                await asyncio.gather(_flip_a(), *[_cancel_one(o) for o in reversed(pending_orders)])

            elif worker_id == 2:
                # Concurrent duplicate & competing refund requests + immediate approvals
                async def _refund_race(idx: int, o: dict[str, int]) -> None:
                    oid = o["order_id"]
                    is_full_restock = idx >= 3
                    amt = o["amount_cents"] if is_full_restock else (o["amount_cents"] // 2)
                    restock = bool(is_full_restock)
                    same_key = f"s4_ref_same_{tag}_{oid}"
                    alt_key = f"s4_ref_alt_{tag}_{oid}"

                    async def _req(k: str, req_amt: int, req_restock: bool) -> Any:
                        async with sf() as db:
                            return await _timed(
                                request_order_refund(
                                    db,
                                    customer_id=cust_id,
                                    order_id=oid,
                                    idem_key=k,
                                    req=RefundCreateRequest(
                                        amount_cents=req_amt,
                                        restock_inventory=req_restock,
                                        reason="并发退款压测",
                                    ),
                                )
                            )

                    r1, r2, r3 = await asyncio.gather(
                        _req(same_key, amt, restock),
                        _req(same_key, amt, restock),
                        _req(alt_key, amt, restock),
                    )
                    ref_res = r1 or r2 or r3
                    if ref_res is not None:
                        async with sf() as db:
                            await _timed(
                                approve_order_refund(
                                    db,
                                    actor_role="merchant",
                                    actor_id=merchant_id,
                                    refund_id=ref_res.refund.refund_id,
                                    req=RefundReviewRequest(note="worker2审批"),
                                )
                            )

                await asyncio.gather(*[_refund_race(i, o) for i, o in enumerate(paid_orders)])

            else:
                # Worker 3: duplicate payment events on pending orders + racing refund approvals
                async def _dup_pay(o: dict[str, int]) -> None:
                    async with sf() as db:
                        await _timed(
                            mock_pay_order(
                                db,
                                customer_id=cust_id,
                                order_id=o["order_id"],
                                event_id=f"s4_pay_w3_{tag}_{o['order_id']}",
                                amount_cents=o["amount_cents"],
                                simulated_outcome="succeeded",
                            )
                        )

                async def _race_approvals() -> None:
                    paid_oids = [o["order_id"] for o in paid_orders]
                    for _ in range(15):
                        async with sf() as db:
                            pend_ids = list(
                                (
                                    await db.execute(
                                        select(Refund.refund_id).where(
                                            Refund.order_id.in_(paid_oids),
                                            Refund.status == "PENDING",
                                        )
                                    )
                                )
                                .scalars()
                                .all()
                            )
                        for rid in pend_ids:
                            async with sf() as db:
                                await _timed(
                                    approve_order_refund(
                                        db,
                                        actor_role="merchant",
                                        actor_id=merchant_id,
                                        refund_id=int(rid),
                                        req=RefundReviewRequest(note="worker3并发审批"),
                                    )
                                )
                        await asyncio.sleep(0.01)

                await asyncio.gather(_race_approvals(), *[_dup_pay(o) for o in pending_orders[:10]])

            return {
                "worker_id": worker_id,
                "ops": ops,
                "expected_conflicts": expected_conflicts,
                "deadlocks": deadlocks,
                "unexpected": unexpected,
                "latencies_ms": latencies,
            }
        finally:
            await dispose_engine()

    result_queue.put(asyncio.run(_run()))


async def _run_scenario_4_mixed_race(pg_url: str, ctx: Any) -> dict[str, Any]:
    sf = get_session_factory()
    tag = secrets.token_hex(4)
    initial_stock = 50
    price_cents = 3000

    async with sf() as db:
        cat_id = int((await db.execute(select(ProductCategory.category_id).limit(1))).scalar_one())
        merchant_id = int((await db.execute(select(Merchant.merchant_id).limit(1))).scalar_one())
        cust = Customer(
            customer_name=f"s4_buyer_{tag}",
            password="not_used_for_login",
            money=1_000_000,
        )
        prod = Product(
            category_id=cat_id,
            merchant_id=merchant_id,
            product_name=f"P1.3混跑压测商品-{tag}",
            description="mixed race test",
            price=price_cents,
            spu_code=f"SPU-MIX-{tag}",
            is_active=True,
        )
        db.add_all([cust, prod])
        await db.flush()
        cust_id = int(cust.customer_id)
        pid = int(prod.product_id)

        db.add(Inventory(product_id=pid, available=initial_stock * 2, reserved=0, sold=0))
        sku_a_row = ProductSku(
            product_id=pid,
            sku_code=f"SKU-MIXA-{tag}",
            sku_name="混跑A款",
            spec_combination={"款": "A"},
            spec_fingerprint=f"fp-mixa-{tag}",
            price_cents=price_cents,
            available=initial_stock,
            reserved=0,
            sold=0,
            is_default=True,
            is_active=True,
        )
        sku_b_row = ProductSku(
            product_id=pid,
            sku_code=f"SKU-MIXB-{tag}",
            sku_name="混跑B款",
            spec_combination={"款": "B"},
            spec_fingerprint=f"fp-mixb-{tag}",
            price_cents=price_cents,
            available=initial_stock,
            reserved=0,
            sold=0,
            is_default=False,
            is_active=True,
        )
        db.add_all([sku_a_row, sku_b_row])
        await db.flush()
        sku_a = int(sku_a_row.sku_id)
        sku_b = int(sku_b_row.sku_id)
        await db.commit()

    async def _mk_order(sid: int, idx: int, *, pay: bool) -> dict[str, int]:
        async with sf() as db:
            tok = secrets.token_hex(16)
            ci = CartItem(
                customer_id=cust_id,
                product_id=pid,
                sku_id=sid,
                cart_sku_key=sid,
                quantity=1,
                item_token=tok,
            )
            db.add(ci)
            await db.commit()
            cid = int(ci.cart_item_id)
        async with sf() as db:
            res = await create_order_from_cart(
                db,
                customer_id=cust_id,
                idem_key=f"mix_{tag}_{idx:03d}_{secrets.token_hex(3)}",
                cart_item_ids=[cid],
                expected_total_cents=price_cents,
                expected_items=[
                    ExpectedOrderItem(
                        cart_item_id=cid,
                        product_id=pid,
                        sku_id=sid,
                        merchant_id=merchant_id,
                        quantity=1,
                        unit_price_cents=price_cents,
                        item_token=tok,
                    )
                ],
            )
            oid = int(res.order.order_id)
        if pay:
            async with sf() as db:
                await mock_pay_order(
                    db,
                    customer_id=cust_id,
                    order_id=oid,
                    event_id=f"mix_initpay_{tag}_{oid}",
                    amount_cents=price_cents,
                    simulated_outcome="succeeded",
                )
        return {"order_id": oid, "amount_cents": price_cents}

    pending_orders = [
        await _mk_order(sku_a if i % 2 == 0 else sku_b, i, pay=False) for i in range(20)
    ]
    paid_orders = [await _mk_order(sku_a, 100 + i, pay=True) for i in range(6)]
    all_oids = [o["order_id"] for o in pending_orders] + [o["order_id"] for o in paid_orders]

    cfg = {
        "pending_orders": pending_orders,
        "paid_orders": paid_orders,
        "customer_id": cust_id,
        "merchant_id": merchant_id,
        "sku_a": sku_a,
        "sku_b": sku_b,
        "tag": tag,
    }
    num_procs = 4
    barrier = ctx.Barrier(num_procs)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_s4_worker, args=(w, pg_url, cfg, barrier, q))
        for w in range(num_procs)
    ]
    t0 = time.perf_counter()
    for p in procs:
        p.start()
    worker_results = [q.get(timeout=90) for _ in procs]
    for p in procs:
        p.join(timeout=30)
    elapsed = time.perf_counter() - t0

    total_ops = sum(r["ops"] for r in worker_results)
    expected_conflicts = sum(r["expected_conflicts"] for r in worker_results)
    deadlocks = sum(r["deadlocks"] for r in worker_results)
    unexpected = [e for r in worker_results for e in r["unexpected"]]
    all_lats = [x for r in worker_results for x in r["latencies_ms"]]

    # Verify invariants on every order, refund, status event chain, and SKU ledger
    chain_errors: list[str] = []
    refund_over_errors: list[str] = []
    ledger_errors: list[str] = []

    async with sf() as db:
        orders = (
            (await db.execute(select(Order).where(Order.order_id.in_(all_oids))))
            .scalars()
            .all()
        )
        for o in orders:
            evs = (
                (
                    await db.execute(
                        select(OrderStatusEvent)
                        .where(OrderStatusEvent.order_id == o.order_id)
                        .order_by(OrderStatusEvent.event_id.asc())
                    )
                )
                .scalars()
                .all()
            )
            if not evs:
                chain_errors.append(f"order {o.order_id} has no status events")
                continue
            if evs[0].from_status is not None or evs[0].to_status != "PENDING":
                chain_errors.append(f"order {o.order_id} bad initial event {evs[0].from_status}->{evs[0].to_status}")
            for i in range(1, len(evs)):
                prev, curr = evs[i - 1], evs[i]
                if curr.from_status != prev.to_status:
                    chain_errors.append(
                        f"order {o.order_id} gap {prev.to_status} != {curr.from_status}"
                    )
                if curr.to_status not in ALLOWED_TRANSITIONS.get(prev.to_status, frozenset()):
                    chain_errors.append(
                        f"order {o.order_id} illegal {prev.to_status}->{curr.to_status}"
                    )
            if evs[-1].to_status != o.status:
                chain_errors.append(f"order {o.order_id} last event {evs[-1].to_status} != status {o.status}")

            ref_sum = int(
                (
                    await db.execute(
                        select(func.coalesce(func.sum(Refund.amount_cents), 0)).where(
                            Refund.order_id == o.order_id,
                            Refund.status == "SUCCEEDED",
                        )
                    )
                ).scalar_one()
            )
            if ref_sum > int(o.total_price):
                refund_over_errors.append(f"order {o.order_id} refunded {ref_sum} > {o.total_price}")

        for sid in (sku_a, sku_b):
            srow = (await db.execute(select(ProductSku).where(ProductSku.sku_id == sid))).scalar_one()
            da, dr, ds = (
                await db.execute(
                    select(
                        func.coalesce(func.sum(InventoryLedger.delta_available), 0),
                        func.coalesce(func.sum(InventoryLedger.delta_reserved), 0),
                        func.coalesce(func.sum(InventoryLedger.delta_sold), 0),
                    ).where(InventoryLedger.sku_id == sid)
                )
            ).one()
            expected_delta = (
                int(srow.available) - initial_stock,
                int(srow.reserved),
                int(srow.sold),
            )
            actual_delta = (int(da), int(dr), int(ds))
            if actual_delta != expected_delta:
                ledger_errors.append(f"sku {sid} ledger {actual_delta} != stock delta {expected_delta}")

        default_cnt = int(
            (
                await db.execute(
                    select(func.count(ProductSku.sku_id)).where(
                        ProductSku.product_id == pid,
                        ProductSku.is_default.is_(True),
                    )
                )
            ).scalar_one()
        )
        paid_or_refunding = sum(1 for o in orders if o.status in ("PAID", "REFUNDING", "REFUNDED"))
        cancelled = sum(1 for o in orders if o.status == "CANCELLED")
        reconcile = await build_reconcile_report(db)

    passed = (
        deadlocks == 0
        and len(unexpected) == 0
        and len(chain_errors) == 0
        and len(refund_over_errors) == 0
        and len(ledger_errors) == 0
        and default_cnt == 1
        and paid_or_refunding + cancelled == len(all_oids)
        and reconcile.all_inventory_balanced
    )
    return {
        "scenario": "mixed_trade_race",
        "processes": num_procs,
        "total_ops": total_ops,
        "elapsed_s": round(elapsed, 3),
        "throughput_ops_s": round(total_ops / max(elapsed, 1e-6), 2),
        "latency": _percentiles_ms(all_lats),
        "expected_conflicts_409": expected_conflicts,
        "deadlocks": deadlocks,
        "unexpected_errors": unexpected[:10],
        "state_chain_errors": chain_errors[:10],
        "refund_over_errors": refund_over_errors[:10],
        "ledger_errors": ledger_errors[:10],
        "default_sku_count": default_cnt,
        "final_paid_or_refund_orders": paid_or_refunding,
        "final_cancelled_orders": cancelled,
        "reconcile_balanced": reconcile.all_inventory_balanced,
        "passed": passed,
    }


async def run_all_stress_scenarios(
    pg_url: str = DEFAULT_TEST_PG_URL,
    *,
    allow_non_test_db: bool = False,
    reset_schema: bool = True,
) -> dict[str, Any]:
    """Run all 4 PostgreSQL multi-process concurrency stress scenarios and return real measured stats."""
    db_name = _assert_safe_pg_url(pg_url, allow_non_test_db=allow_non_test_db)
    t_total = time.perf_counter()

    if reset_schema:
        await _reset_and_seed_pg(pg_url)
    else:
        os.environ["DATABASE_URL"] = pg_url
        get_settings.cache_clear()
        await dispose_engine()
        init_db_engine(pg_url)

    ctx = multiprocessing.get_context("spawn")
    scenarios: list[dict[str, Any]] = []
    try:
        scenarios.append(await _run_scenario_1_flash_sale(pg_url, ctx))
        scenarios.append(await _run_scenario_2_idem_storm(pg_url, ctx))
        scenarios.append(await _run_scenario_3_skip_locked_sweeper(pg_url, ctx))
        scenarios.append(await _run_scenario_4_mixed_race(pg_url, ctx))
    finally:
        await dispose_engine()

    total_elapsed = time.perf_counter() - t_total
    all_passed = all(s["passed"] for s in scenarios)
    total_deadlocks = sum(int(s["deadlocks"]) for s in scenarios)
    return {
        "database": db_name,
        "checked_at": datetime.now(UTC).isoformat(),
        "total_elapsed_s": round(total_elapsed, 3),
        "all_passed": all_passed,
        "total_deadlocks": total_deadlocks,
        "scenarios": scenarios,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run PostgreSQL 16 multi-process concurrency stress tests for P1.3."
    )
    parser.add_argument(
        "--pg-url",
        default=os.getenv("TEST_POSTGRES_URL", DEFAULT_TEST_PG_URL),
        help="Target PostgreSQL asyncpg test database URL (default: pbd_shopping_test).",
    )
    parser.add_argument(
        "--allow-non-test-db",
        action="store_true",
        help="Explicitly allow targeting a database name that does not contain 'test'.",
    )
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="Skip dropping/recreating public schema before running scenarios.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON only.",
    )
    args = parser.parse_args()

    try:
        report = asyncio.run(
            run_all_stress_scenarios(
                args.pg_url,
                allow_non_test_db=args.allow_non_test_db,
                reset_schema=not args.no_reset,
            )
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["all_passed"] else "FAIL"
        print(
            f"PG_CONCURRENCY_STRESS: {status} | db={report['database']} | "
            f"total_elapsed={report['total_elapsed_s']}s | deadlocks={report['total_deadlocks']}"
        )
        for s in report["scenarios"]:
            st = "PASS" if s["passed"] else "FAIL"
            lat = s.get("latency")
            lat_str = f" p50={lat['p50_ms']}ms p95={lat['p95_ms']}ms p99={lat['p99_ms']}ms" if lat else ""
            print(f"  - {s['scenario']}: {st} | elapsed={s['elapsed_s']}s | deadlocks={s['deadlocks']}{lat_str}")
            if not s["passed"]:
                print(f"    details: {json.dumps(s, ensure_ascii=False)}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
