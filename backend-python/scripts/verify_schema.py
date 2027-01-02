"""Strict same-DB schema and seed verification for PBDShopping (SQLite and PostgreSQL 16 + pgvector).

Exits non-zero on any missing table, missing column, missing UNIQUE/GIN/partial index,
wrong Alembic revision, missing pgvector extension, unsynced PG sequence, or unexpected seed count.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

EXPECTED_REVISION = "e2a4c7d9f301"
EXPECTED_TABLES = (
    "alembic_version",
    "admin",
    "assistant_session",
    "cart_confirmation",
    "cartitem",
    "customer",
    "idempotency_key",
    "inventory",
    "inventory_ledger",
    "logisticsinfo",
    "merchant",
    "merchant_profiles",
    "order_status_events",
    "orderitem",
    "orders",
    "payment",
    "payment_event",
    "policy_chunk",
    "product",
    "product_embeddings",
    "product_skus",
    "product_spec",
    "productcategory",
    "productimage",
    "refunds",
    "returnexchange",
    "review",
    "user_addresses",
    "user_roles",
    "users",
)
EXPECTED_EXACT_COUNTS = {
    "productcategory": 10,
    "product": 200,
    "inventory": 200,
}
EXPECTED_MIN_COUNTS = {
    "merchant": 3,
    "merchant_profiles": 3,
    "customer": 2,
    "users": 6,
    "user_roles": 6,
    "product_skus": 200,
    "policy_chunk": 4,
}
PG_SEQUENCE_CHECKS = (
    ("admin", "AdminID"),
    ("merchant", "MerchantID"),
    ("customer", "CustomerID"),
    ("productcategory", "CategoryID"),
    ("product", "ProductID"),
    ("productimage", "ProductImageID"),
    ("product_spec", "spec_id"),
    ("users", "user_id"),
    ("user_roles", "id"),
    ("user_addresses", "address_id"),
    ("product_skus", "sku_id"),
)


def verify_sqlite_db(db_path: Path) -> dict:
    errors: list[str] = []
    result: dict = {
        "dialect": "sqlite",
        "db_name": db_path.name,
        "exists": db_path.is_file(),
        "revision": None,
        "tables_count": 0,
        "counts": {},
        "inventory_has_sold": False,
        "cartitem_has_item_token": False,
        "orders_has_OrderNo": False,
        "orders_order_no_unique_indexes": [],
        "idempotency_has_payload": False,
        "ok": False,
        "errors": errors,
    }
    if not db_path.is_file():
        errors.append(f"Database file does not exist: {db_path.name}")
        return result

    # Open strictly read-only so verify_schema can never create an empty SQLite file.
    uri = db_path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        cur = con.cursor()
        tables = sorted(
            row[0] for row in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        )
        table_set = set(tables)
        result["tables_count"] = len(tables)

        for t in EXPECTED_TABLES:
            if t not in table_set:
                errors.append(f"Missing required table: {t}")

        if "alembic_version" in table_set:
            revs = [row[0] for row in cur.execute("SELECT version_num FROM alembic_version").fetchall()]
            result["revision"] = revs[0] if len(revs) == 1 else revs
            if revs != [EXPECTED_REVISION]:
                errors.append(f"Unexpected alembic_version: {revs!r} (expected [{EXPECTED_REVISION!r}])")

        for t, exp in EXPECTED_EXACT_COUNTS.items():
            if t in table_set:
                cnt = int(cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                result["counts"][t] = cnt
                if cnt != exp:
                    errors.append(f"Table {t} count={cnt}, expected exactly {exp}")

        for t, min_exp in EXPECTED_MIN_COUNTS.items():
            if t in table_set:
                cnt = int(cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                result["counts"][t] = cnt
                if cnt < min_exp:
                    errors.append(f"Table {t} count={cnt}, expected >= {min_exp}")

        if "inventory" in table_set:
            inv_cols = [row[1] for row in cur.execute("PRAGMA table_info(inventory)").fetchall()]
            has_sold = "sold" in inv_cols
            result["inventory_has_sold"] = has_sold
            if not has_sold:
                errors.append("Missing required column: inventory.sold")

        if "cartitem" in table_set:
            ci_cols = [row[1] for row in cur.execute("PRAGMA table_info(cartitem)").fetchall()]
            has_tok = "item_token" in ci_cols
            result["cartitem_has_item_token"] = has_tok
            if not has_tok:
                errors.append("Missing required column: cartitem.item_token")

        if "idempotency_key" in table_set:
            ik_cols = [row[1] for row in cur.execute("PRAGMA table_info(idempotency_key)").fetchall()]
            has_payload = "request_payload_json" in ik_cols
            result["idempotency_has_payload"] = has_payload
            if not has_payload:
                errors.append("Missing required column: idempotency_key.request_payload_json")

        if "orders" in table_set:
            ord_cols = [row[1] for row in cur.execute("PRAGMA table_info(orders)").fetchall()]
            has_order_no = "OrderNo" in ord_cols
            result["orders_has_OrderNo"] = has_order_no
            if not has_order_no:
                errors.append("Missing required column: orders.OrderNo")

            unique_order_no_indexes: list[str] = []
            for idx_row in cur.execute("PRAGMA index_list(orders)").fetchall():
                idx_name = idx_row[1]
                is_unique = int(idx_row[2]) == 1
                if not is_unique:
                    continue
                idx_cols = [c[2] for c in cur.execute(f"PRAGMA index_info('{idx_name}')").fetchall()]
                if idx_cols == ["OrderNo"]:
                    unique_order_no_indexes.append(idx_name)
            result["orders_order_no_unique_indexes"] = unique_order_no_indexes
            if not unique_order_no_indexes:
                errors.append("Missing UNIQUE index on orders(OrderNo)")

        result["ok"] = len(errors) == 0
        return result
    finally:
        con.close()


async def verify_postgres_db(database_url: str) -> dict:
    errors: list[str] = []
    result: dict = {
        "dialect": "postgresql",
        "postgres_version": None,
        "server_major_version": None,
        "pgvector_enabled": False,
        "pgvector_version": None,
        "pgvector_cast_ok": False,
        "revision": None,
        "tables_count": 0,
        "counts": {},
        "inventory_has_sold": False,
        "cartitem_has_item_token": False,
        "orders_has_OrderNo": False,
        "orders_order_no_unique_indexes": [],
        "cartitem_item_token_unique_indexes": [],
        "idx_orders_customer_order_id_present": False,
        "idx_orders_pending_expires_pg_present": False,
        "idx_product_active_cat_price_present": False,
        "idx_product_skus_spec_gin_present": False,
        "uq_user_addresses_one_default_pg_present": False,
        "uq_product_skus_one_default_pg_present": False,
        "uq_refunds_one_pending_per_order_pg_present": False,
        "idx_product_embeddings_hnsw_cosine_present": False,
        "idempotency_has_payload": False,
        "sequences": {},
        "ok": False,
        "errors": errors,
    }
    engine = create_async_engine(database_url, echo=False, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            ver_str = str((await conn.execute(text("SELECT version()"))).scalar_one())
            ver_num = int((await conn.execute(text("SHOW server_version_num"))).scalar_one())
            major = ver_num // 10000
            result["postgres_version"] = ver_str
            result["server_major_version"] = major
            if major < 16:
                errors.append(f"PostgreSQL major version {major} < 16")

            ext_ver = (
                await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
            ).scalar_one_or_none()
            if ext_ver is None:
                errors.append("Missing required PostgreSQL extension: vector (pgvector)")
            else:
                result["pgvector_enabled"] = True
                result["pgvector_version"] = str(ext_ver)
                cast_val = (await conn.execute(text("SELECT '[1,2,3]'::vector::text"))).scalar_one()
                result["pgvector_cast_ok"] = cast_val == "[1,2,3]"
                if not result["pgvector_cast_ok"]:
                    errors.append(f"Unexpected pgvector cast result: {cast_val!r}")

            tables = [
                str(r[0])
                for r in (
                    await conn.execute(
                        text(
                            "SELECT tablename FROM pg_tables "
                            "WHERE schemaname = 'public' ORDER BY tablename"
                        )
                    )
                ).all()
            ]
            table_set = set(tables)
            result["tables_count"] = len(tables)

            for t in EXPECTED_TABLES:
                if t not in table_set:
                    errors.append(f"Missing required table: {t}")

            if "alembic_version" in table_set:
                revs = [
                    str(r[0])
                    for r in (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()
                ]
                result["revision"] = revs[0] if len(revs) == 1 else revs
                if revs != [EXPECTED_REVISION]:
                    errors.append(f"Unexpected alembic_version: {revs!r} (expected [{EXPECTED_REVISION!r}])")

            for t, exp in EXPECTED_EXACT_COUNTS.items():
                if t in table_set:
                    cnt = int((await conn.execute(text(f'SELECT COUNT(*) FROM "{t}"'))).scalar_one())
                    result["counts"][t] = cnt
                    if cnt != exp:
                        errors.append(f"Table {t} count={cnt}, expected exactly {exp}")

            for t, min_exp in EXPECTED_MIN_COUNTS.items():
                if t in table_set:
                    cnt = int((await conn.execute(text(f'SELECT COUNT(*) FROM "{t}"'))).scalar_one())
                    result["counts"][t] = cnt
                    if cnt < min_exp:
                        errors.append(f"Table {t} count={cnt}, expected >= {min_exp}")

            async def _cols(tbl: str) -> set[str]:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = :tbl"
                        ),
                        {"tbl": tbl},
                    )
                ).all()
                return {str(r[0]) for r in rows}

            if "inventory" in table_set:
                has_sold = "sold" in await _cols("inventory")
                result["inventory_has_sold"] = has_sold
                if not has_sold:
                    errors.append("Missing required column: inventory.sold")

            if "cartitem" in table_set:
                has_tok = "item_token" in await _cols("cartitem")
                result["cartitem_has_item_token"] = has_tok
                if not has_tok:
                    errors.append("Missing required column: cartitem.item_token")

            if "idempotency_key" in table_set:
                has_payload = "request_payload_json" in await _cols("idempotency_key")
                result["idempotency_has_payload"] = has_payload
                if not has_payload:
                    errors.append("Missing required column: idempotency_key.request_payload_json")

            if "orders" in table_set:
                has_order_no = "OrderNo" in await _cols("orders")
                result["orders_has_OrderNo"] = has_order_no
                if not has_order_no:
                    errors.append("Missing required column: orders.OrderNo")

            idx_rows = (
                await conn.execute(
                    text(
                        """
                        SELECT
                            t.relname AS table_name,
                            i.relname AS index_name,
                            ix.indisunique AS is_unique,
                            pg_get_indexdef(ix.indexrelid) AS index_def
                        FROM pg_class t
                        JOIN pg_namespace ns ON ns.oid = t.relnamespace
                        JOIN pg_index ix ON t.oid = ix.indrelid
                        JOIN pg_class i ON i.oid = ix.indexrelid
                        WHERE ns.nspname = 'public'
                        ORDER BY t.relname, i.relname
                        """
                    )
                )
            ).all()
            idx_by_table: dict[str, list[tuple[str, bool, str]]] = {}
            for tbl_name, idx_name, is_uq, idx_def in idx_rows:
                idx_by_table.setdefault(str(tbl_name), []).append((str(idx_name), bool(is_uq), str(idx_def)))

            order_idxs = idx_by_table.get("orders", [])
            order_no_uq = [
                name for name, is_uq, idef in order_idxs if is_uq and '("OrderNo")' in idef
            ]
            result["orders_order_no_unique_indexes"] = order_no_uq
            if not order_no_uq:
                errors.append('Missing UNIQUE index on orders("OrderNo")')

            redundant_present = any(name == "idx_orders_customer_order_id" for name, _, _ in order_idxs)
            result["idx_orders_customer_order_id_present"] = redundant_present
            if redundant_present:
                errors.append("Redundant index idx_orders_customer_order_id must be absent")

            partial_present = any(name == "idx_orders_pending_expires_pg" for name, _, _ in order_idxs)
            result["idx_orders_pending_expires_pg_present"] = partial_present
            if not partial_present:
                errors.append("Missing P1.1 partial index idx_orders_pending_expires_pg on orders")

            cart_idxs = idx_by_table.get("cartitem", [])
            cart_tok_uq = [
                name for name, is_uq, idef in cart_idxs if is_uq and "(item_token)" in idef
            ]
            result["cartitem_item_token_unique_indexes"] = cart_tok_uq
            if len(cart_tok_uq) != 1:
                errors.append(
                    f"Expected exactly 1 UNIQUE index on cartitem(item_token), found {cart_tok_uq!r}"
                )

            prod_idxs = idx_by_table.get("product", [])
            prod_comp_present = any(name == "idx_product_active_cat_price" for name, _, _ in prod_idxs)
            result["idx_product_active_cat_price_present"] = prod_comp_present
            if not prod_comp_present:
                errors.append("Missing P1.1 composite index idx_product_active_cat_price on product")

            sku_idxs = idx_by_table.get("product_skus", [])
            sku_gin_present = any(
                name == "idx_product_skus_spec_gin" and "USING gin" in idef
                for name, _, idef in sku_idxs
            )
            result["idx_product_skus_spec_gin_present"] = sku_gin_present
            if not sku_gin_present:
                errors.append("Missing P1.2 GIN index idx_product_skus_spec_gin on product_skus")

            sku_def_uq = any(
                name == "uq_product_skus_one_default_pg" and is_uq
                for name, is_uq, _ in sku_idxs
            )
            result["uq_product_skus_one_default_pg_present"] = sku_def_uq
            if not sku_def_uq:
                errors.append("Missing P1.2 partial unique index uq_product_skus_one_default_pg on product_skus")

            addr_idxs = idx_by_table.get("user_addresses", [])
            addr_def_uq = any(
                name == "uq_user_addresses_one_default_pg" and is_uq
                for name, is_uq, _ in addr_idxs
            )
            result["uq_user_addresses_one_default_pg_present"] = addr_def_uq
            if not addr_def_uq:
                errors.append("Missing P1.2 partial unique index uq_user_addresses_one_default_pg on user_addresses")

            refund_idxs = idx_by_table.get("refunds", [])
            refund_pend_uq = any(
                name == "uq_refunds_one_pending_per_order_pg" and is_uq
                for name, is_uq, _ in refund_idxs
            )
            result["uq_refunds_one_pending_per_order_pg_present"] = refund_pend_uq
            if not refund_pend_uq:
                errors.append(
                    "Missing P1.3 partial unique index uq_refunds_one_pending_per_order_pg on refunds"
                )

            if "product_embeddings" in table_set:
                emb_cnt = int(
                    (await conn.execute(text('SELECT COUNT(*) FROM "product_embeddings"'))).scalar_one()
                )
                result["counts"]["product_embeddings"] = emb_cnt

            emb_idxs = idx_by_table.get("product_embeddings", [])
            emb_hnsw_ok = any(
                name == "idx_product_embeddings_hnsw_cosine"
                and "USING hnsw" in idef
                and "vector_cosine_ops" in idef
                for name, _, idef in emb_idxs
            )
            result["idx_product_embeddings_hnsw_cosine_present"] = emb_hnsw_ok
            if not emb_hnsw_ok:
                errors.append(
                    "Missing P2.1 HNSW cosine index idx_product_embeddings_hnsw_cosine on product_embeddings"
                )

            for tbl, pk_col in PG_SEQUENCE_CHECKS:
                if tbl not in table_set:
                    continue
                seq_name = (
                    await conn.execute(
                        text("SELECT pg_get_serial_sequence(:tbl, :col)"),
                        {"tbl": tbl, "col": pk_col},
                    )
                ).scalar_one_or_none()
                if not seq_name:
                    errors.append(f"Missing serial sequence for {tbl}.{pk_col}")
                    continue
                max_pk = (
                    await conn.execute(text(f'SELECT COALESCE(MAX("{pk_col}"), 0) FROM "{tbl}"'))
                ).scalar_one()
                seq_row = (
                    await conn.execute(
                        text(f"SELECT last_value, is_called FROM {seq_name}")
                    )
                ).one()
                last_val = int(seq_row[0])
                is_called = bool(seq_row[1])
                effective_next = last_val + 1 if is_called else last_val
                synced = effective_next > int(max_pk)
                result["sequences"][f"{tbl}.{pk_col}"] = {
                    "sequence": str(seq_name),
                    "last_value": last_val,
                    "is_called": is_called,
                    "max_pk": int(max_pk),
                    "synced": synced,
                }
                if not synced:
                    errors.append(
                        f"Sequence {seq_name} is behind {tbl}.{pk_col} max={max_pk} (last_value={last_val}, is_called={is_called})"
                    )

        result["ok"] = len(errors) == 0
        return result
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify PBDShopping SQLite or PostgreSQL 16 schema and seed data.")
    parser.add_argument(
        "db_path",
        nargs="?",
        default=str(Path(__file__).resolve().parent.parent / "data" / "pbd_shopping.db"),
        help="Path to SQLite database file or postgresql+asyncpg:// URL",
    )
    parser.add_argument(
        "--pg",
        dest="pg_url",
        default=None,
        help="PostgreSQL asyncpg URL to verify instead of SQLite",
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON only")
    args = parser.parse_args()

    target = args.pg_url or args.db_path
    if target.startswith("postgresql"):
        res = asyncio.run(verify_postgres_db(target))
    else:
        res = verify_sqlite_db(Path(target).resolve())

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if res["ok"] else "FAIL"
        print(f"SCHEMA_VERIFY ({res['dialect']}): {status}")
        print(f"  alembic_version: {res['revision']} (expected {EXPECTED_REVISION})")
        print(f"  tables: {res['tables_count']}")
        print(f"  counts: {res['counts']}")
        if res["dialect"] == "postgresql":
            print(f"  postgres_major: {res['server_major_version']} | pgvector: {res['pgvector_version']}")
            print(f"  orders partial idx: {res['idx_orders_pending_expires_pg_present']}")
            print(f"  product composite idx: {res['idx_product_active_cat_price_present']}")
            print(f"  sku GIN idx: {res['idx_product_skus_spec_gin_present']}")
            print(f"  sequences: { {k: v['synced'] for k, v in res['sequences'].items()} }")
        else:
            print(f"  db_file: {res['db_name']}")
            print(f"  inventory.sold: {res['inventory_has_sold']}")
            print(f"  orders.OrderNo: {res['orders_has_OrderNo']}")
            print(f"  orders.OrderNo UNIQUE indexes: {res['orders_order_no_unique_indexes']}")
            print(f"  idempotency_key.request_payload_json: {res['idempotency_has_payload']}")
        if res["errors"]:
            for err in res["errors"]:
                print(f"  ERROR: {err}", file=sys.stderr)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
