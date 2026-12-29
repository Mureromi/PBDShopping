from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, run_alembic_upgrade
from app.main import app, lifespan
from app.models.entities import CartItem
from scripts.verify_schema import verify_sqlite_db


async def _login(client: AsyncClient, username: str, password: str, role: str = "customer") -> dict[str, str]:
    r = await client.post("/api/v1/auth/login", json={"username": username, "password": password, "role": role})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _add_cart_item(client: AsyncClient, headers: dict[str, str], product_id: int, qty: int) -> int:
    prev = await client.post(
        "/api/v1/cart/confirmations/preview",
        headers=headers,
        json={"product_id": product_id, "quantity": qty},
    )
    assert prev.status_code == 200, prev.text
    tok = prev.json()["confirmation_token"]
    conf = await client.post(
        "/api/v1/cart/confirm",
        headers=headers,
        json={"confirmation_token": tok},
    )
    assert conf.status_code == 200, conf.text
    return int(conf.json()["cart_item_id"])


async def test_m51_strict_idempotency_deleted_item_and_id_reuse(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "m51_idem.db"
    idx_dir = tmp_path / "m51_idem_idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()
    await dispose_engine()

    async with lifespan(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        h_a = await _login(client, "demo_buyer", "DemoBuyer#2026")
        h_b = await _login(client, "demo_buyer_2", "DemoBuyer#2026")
        cid_101 = await _add_cart_item(client, h_a, 101, 1)
        idem_key = "m51_strict_key_0001"

        # 1. Concurrent duplicate exact submit -> 1 order created, 1 replay
        r1, r2 = await asyncio.gather(
            client.post(
                "/api/v1/orders",
                headers={**h_a, "Idempotency-Key": idem_key},
                json={"cart_item_ids": [cid_101], "expected_total_cents": 12900},
            ),
            client.post(
                "/api/v1/orders",
                headers={**h_a, "Idempotency-Key": idem_key},
                json={"cart_item_ids": [cid_101], "expected_total_cents": 12900},
            ),
        )
        assert r1.status_code == 200 and r2.status_code == 200
        orig_order_no = r1.json()["order"]["order_no"]
        assert r2.json()["order"]["order_no"] == orig_order_no
        assert sorted([r1.json()["idempotent_replay"], r2.json()["idempotent_replay"]]) == [False, True]

        # 2. Exact lost-response retry after cart item deletion -> 200 replay
        r_retry = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_101], "expected_total_cents": 12900},
        )
        assert r_retry.status_code == 200
        assert r_retry.json()["idempotent_replay"] is True
        assert r_retry.json()["order"]["order_no"] == orig_order_no

        # 3. Different cart_item_id (800001) with SAME item count (1) and SAME total (12900) -> 409!
        r_diff_id = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [800001], "expected_total_cents": 12900},
        )
        assert r_diff_id.status_code == 409
        assert r_diff_id.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 4. Changed expected_total_cents (12901) -> 409!
        r_diff_total = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_101], "expected_total_cents": 12901},
        )
        assert r_diff_total.status_code == 409
        assert r_diff_total.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 5. Changed omitted vs explicit total_cents (None vs 12900) -> 409!
        r_none_total = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_101]},
        )
        assert r_none_total.status_code == 409
        assert r_none_total.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 6. Simulate SQLite cart_item_id reuse for a DIFFERENT product (#201) -> 409!
        sf = get_session_factory()
        async with sf() as db, db.begin():
            db.add(CartItem(cart_item_id=cid_101, customer_id=1, product_id=201, quantity=1))
        r_reuse_prod = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_101], "expected_total_cents": 12900},
        )
        assert r_reuse_prod.status_code == 409
        assert r_reuse_prod.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 7. Simulate cart_item_id reuse for SAME product (#101) but DIFFERENT quantity (2 vs 1) -> 409!
        async with sf() as db, db.begin():
            row = await db.get(CartItem, cid_101)
            row.product_id = 101
            row.quantity = 2
        r_reuse_qty = await client.post(
            "/api/v1/orders",
            headers={**h_a, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_101], "expected_total_cents": 12900},
        )
        assert r_reuse_qty.status_code == 409
        assert r_reuse_qty.json()["code"] == "IDEMPOTENCY_KEY_REUSED"

        # 8. Cross-buyer isolation: demo_buyer_2 using the EXACT same key succeeds independently
        cid_b = await _add_cart_item(client, h_b, 201, 1)
        r_b = await client.post(
            "/api/v1/orders",
            headers={**h_b, "Idempotency-Key": idem_key},
            json={"cart_item_ids": [cid_b], "expected_total_cents": 15800},
        )
        assert r_b.status_code == 200
        assert r_b.json()["idempotent_replay"] is False
        assert r_b.json()["order"]["order_no"] != orig_order_no

    await dispose_engine()
    get_settings.cache_clear()


async def test_m51_migration_upgrade_from_d92b4c7f1a03(tmp_path: Path) -> None:
    up_db = tmp_path / "m4_to_m51.db"
    db_url = f"sqlite+aiosqlite:///{up_db}"
    await asyncio.to_thread(run_alembic_upgrade, db_url, "d92b4c7f1a03")
    con = sqlite3.connect(up_db)
    con.execute("INSERT INTO customer (CustomerID, CustomerName, Password, Money) VALUES (1, 'legacy', 'h', 10000)")
    con.execute(
        "INSERT INTO idempotency_key (customer_id, idem_key, request_hash) VALUES (1, 'legacy_key_01', 'abc123')"
    )
    con.commit()
    con.close()

    await asyncio.to_thread(run_alembic_upgrade, db_url, "e03c5d8a2b14")
    con2 = sqlite3.connect(up_db)
    rev = con2.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    cols = [r[1] for r in con2.execute("PRAGMA table_info(idempotency_key)").fetchall()]
    row = con2.execute("SELECT idem_key, request_hash, request_payload_json FROM idempotency_key").fetchone()
    con2.close()
    assert rev == "e03c5d8a2b14"
    assert "request_payload_json" in cols
    assert row == ("legacy_key_01", "abc123", None)


async def test_m51_start_sh_verify_db_paths_and_reset_isolated_guards(tmp_path: Path, monkeypatch) -> None:
    # Build a minimal sandbox project tree mirroring start.sh layout (no real data touched!)
    repo_root = Path(__file__).resolve().parent.parent.parent
    proj = tmp_path / "sandbox_proj"
    bp = proj / "backend-python"
    iso_dir = bp / "data" / "isolated"
    iso_dir.mkdir(parents=True)
    (bp / "scripts").mkdir(parents=True)
    (proj / ".local_run").mkdir(parents=True)
    shutil.copy2(repo_root / "start.sh", proj / "start.sh")
    os.chmod(proj / "start.sh", 0o755)
    shutil.copy2(repo_root / "backend-python" / "scripts" / "verify_schema.py", bp / "scripts" / "verify_schema.py")
    # Symlink existing .venv strictly so `uv run` in sandbox invokes offline python without downloading packages
    os.symlink(repo_root / "backend-python" / ".venv", bp / ".venv")

    # Create a real migrated+seeded DB at default location AND copy into isolated dir (with spaces!)
    default_db = bp / "data" / "pbd_shopping.db"
    idx_dir = tmp_path / "idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{default_db}")
    monkeypatch.setenv("SEARCH_INDEX_DIR", str(idx_dir))
    monkeypatch.setenv("AUTO_MIGRATE", "true")
    monkeypatch.setenv("AUTO_SEED_DEMO", "true")
    monkeypatch.setenv("ORDER_TIMEOUT_SWEEP_ENABLED", "false")
    get_settings.cache_clear()
    await dispose_engine()
    async with lifespan(app):
        pass
    await dispose_engine()
    get_settings.cache_clear()

    start_sh = str(proj / "start.sh")
    env = dict(os.environ, UV_OFFLINE="1")

    # --- A. verify-db path tests (default, relative, absolute, spaces, other cwd, nonexistent) ---
    assert subprocess.run([start_sh, "verify-db"], cwd=proj, env=env, capture_output=True).returncode == 0
    r_rel = subprocess.run(
        [start_sh, "verify-db", "./backend-python/data/pbd_shopping.db"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_rel.returncode == 0, r_rel.stderr
    assert subprocess.run(
        [start_sh, "verify-db", str(default_db)], cwd=proj, env=env, capture_output=True
    ).returncode == 0
    # From another directory using relative path
    r_other = subprocess.run(
        [start_sh, "verify-db", "sandbox_proj/backend-python/data/pbd_shopping.db"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_other.returncode == 0, r_other.stderr
    # Path with spaces
    spaced_db = iso_dir / "my space demo.db"
    shutil.copy2(default_db, spaced_db)
    r_space = subprocess.run(
        [start_sh, "verify-db", "./backend-python/data/isolated/my space demo.db"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_space.returncode == 0, r_space.stderr
    # Non-existent path must fail AND never create an empty file
    ghost = iso_dir / "does_not_exist.db"
    r_ghost = subprocess.run(
        [start_sh, "verify-db", str(ghost)], cwd=proj, env=env, capture_output=True, text=True
    )
    assert r_ghost.returncode != 0
    assert not ghost.exists()
    # Direct verify_sqlite_db on missing file also creates nothing
    assert verify_sqlite_db(ghost)["ok"] is False and not ghost.exists()

    # --- B. reset-isolated negative tests (all WITH --yes!) ---
    def assert_refused(target_arg: str, check_file: Path, expected_content: bytes | None = None) -> None:
        res = subprocess.run(
            [start_sh, "reset-isolated", target_arg, "--yes"],
            cwd=proj,
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, f"Expected refusal for {target_arg}, stdout={res.stdout}"
        assert check_file.exists(), f"File unexpectedly deleted for {target_arg}"
        if expected_content is not None:
            assert check_file.read_bytes() == expected_content

    # 1) Default DB refused
    assert_refused(str(default_db), default_db)
    # 2) Plain text file inside isolated/ refused
    plain = iso_dir / "notes.db"
    plain.write_bytes(b"important plain text")
    assert_refused(str(plain), plain, b"important plain text")
    # 3) Foreign SQLite DB inside isolated/ (even if registered!) refused
    foreign = iso_dir / "foreign.db"
    fcon = sqlite3.connect(foreign)
    fcon.execute("CREATE TABLE other_app (id INTEGER PRIMARY KEY)")
    fcon.commit()
    fcon.close()
    reg_path = iso_dir / ".registry.json"
    # 4) Valid schema DB outside isolated/ (even if registered!) refused
    outside = tmp_path / "outside.db"
    shutil.copy2(default_db, outside)
    # 5) Unregistered valid DB inside isolated/ refused
    unreg = iso_dir / "unregistered.db"
    shutil.copy2(default_db, unreg)
    # 6) Symlink inside isolated/ pointing to outside valid DB refused
    sym = iso_dir / "sym_outside.db"
    os.symlink(outside, sym)
    # 7) Valid registered DB held open by a live process refused
    locked_db = iso_dir / "locked.db"
    shutil.copy2(default_db, locked_db)
    # 8) Valid registered stopped DB allowed!
    good_db = iso_dir / "good demo.db"
    shutil.copy2(default_db, good_db)
    (iso_dir / "good demo.db-wal").write_bytes(b"wal")
    (iso_dir / "good demo.db-shm").write_bytes(b"shm")

    reg_data = {
        str(foreign.resolve()): {"project_tag": "pbd_shopping_isolated_demo"},
        str(outside.resolve()): {"project_tag": "pbd_shopping_isolated_demo"},
        str(locked_db.resolve()): {"project_tag": "pbd_shopping_isolated_demo"},
        str(good_db.resolve()): {"project_tag": "pbd_shopping_isolated_demo"},
    }
    reg_path.write_text(json.dumps(reg_data), encoding="utf-8")

    assert_refused(str(foreign), foreign)
    assert_refused(str(outside), outside)
    assert_refused(str(unreg), unreg)
    assert_refused(str(sym), outside)

    # Open locked_db in a background python process to simulate running backend holding FD
    holder = subprocess.Popen(
        [
            str(bp / ".venv" / "bin" / "python"),
            "-c",
            f"import time; f=open({str(locked_db)!r}, 'rb'); time.sleep(15)",
        ]
    )
    try:
        time.sleep(0.3)
        assert_refused(str(locked_db), locked_db)
    finally:
        holder.terminate()
        holder.wait(timeout=5)

    # --- C. reset-isolated positive test on registered stopped project DB ---
    r_ok = subprocess.run(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/good demo.db", "--yes"],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    assert not good_db.exists()
    assert not (iso_dir / "good demo.db-wal").exists()
    assert not (iso_dir / "good demo.db-shm").exists()
    assert str(good_db.resolve()) not in json.loads(reg_path.read_text(encoding="utf-8"))
