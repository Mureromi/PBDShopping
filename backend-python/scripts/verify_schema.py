"""Strict same-DB schema and seed verification for PBDShopping local SQLite.

Exits non-zero on any missing table, missing column, missing UNIQUE index,
wrong Alembic revision, or unexpected seed count.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

EXPECTED_REVISION = "a25e7f1c4d36"
EXPECTED_TABLES = (
    "alembic_version",
    "admin",
    "assistant_session",
    "cart_confirmation",
    "cartitem",
    "customer",
    "idempotency_key",
    "inventory",
    "logisticsinfo",
    "merchant",
    "orderitem",
    "orders",
    "payment",
    "payment_event",
    "policy_chunk",
    "product",
    "product_spec",
    "productcategory",
    "productimage",
    "returnexchange",
    "review",
)
EXPECTED_EXACT_COUNTS = {
    "productcategory": 10,
    "product": 200,
    "inventory": 200,
}
EXPECTED_MIN_COUNTS = {
    "merchant": 3,
    "customer": 2,
    "policy_chunk": 4,
}


def verify_sqlite_db(db_path: Path) -> dict:
    errors: list[str] = []
    result: dict = {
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify PBDShopping SQLite schema and seed data.")
    parser.add_argument(
        "db_path",
        nargs="?",
        default=str(Path(__file__).resolve().parent.parent / "data" / "pbd_shopping.db"),
        help="Path to SQLite database file (defaults to backend-python/data/pbd_shopping.db)",
    )
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON only")
    args = parser.parse_args()

    res = verify_sqlite_db(Path(args.db_path).resolve())
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if res["ok"] else "FAIL"
        print(f"SCHEMA_VERIFY: {status}")
        print(f"  db_file: {res['db_name']}")
        print(f"  alembic_version: {res['revision']} (expected {EXPECTED_REVISION})")
        print(f"  tables: {res['tables_count']}")
        print(f"  counts: {res['counts']}")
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
