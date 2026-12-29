from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from app.core.config import get_settings
from app.core.database import dispose_engine
from app.main import app, lifespan

PROMPT_MARKER = "输入 YES 继续"


def _wait_for_prompt(proc: subprocess.Popen[bytes], timeout: float = 10.0) -> str:
    """Wait until the interactive reset confirmation prompt actually appears on stdout."""
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    buf = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            if proc.poll() is not None:
                break
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        buf += chunk
        text = buf.decode("utf-8", errors="replace")
        if PROMPT_MARKER in text:
            return text
    out_so_far = buf.decode("utf-8", errors="replace")
    raise AssertionError(f"Timed out waiting for confirmation prompt. rc={proc.poll()} stdout={out_so_far!r}")


def _finish_prompt(proc: subprocess.Popen[bytes], answer: str, out_prefix: str = "") -> tuple[int, str, str]:
    rem_out, rem_err = proc.communicate(input=answer.encode("utf-8"), timeout=10)
    return (
        proc.returncode,
        out_prefix + rem_out.decode("utf-8", errors="replace"),
        rem_err.decode("utf-8", errors="replace"),
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def test_m53_reset_isolated_rejects_registry_change_after_prompt(tmp_path: Path, monkeypatch) -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    proj = tmp_path / "sandbox_proj_m53"
    bp = proj / "backend-python"
    iso_dir = bp / "data" / "isolated"
    iso_dir.mkdir(parents=True)
    (bp / "scripts").mkdir(parents=True)
    (proj / ".local_run").mkdir(parents=True)
    shutil.copy2(repo_root / "start.sh", proj / "start.sh")
    os.chmod(proj / "start.sh", 0o755)
    shutil.copy2(repo_root / "backend-python" / "scripts" / "verify_schema.py", bp / "scripts" / "verify_schema.py")

    sample_db = iso_dir / "reg_race_demo.db"
    other_db = iso_dir / "other_demo.db"
    idx_dir = tmp_path / "idx"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{sample_db}")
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

    shutil.copy2(sample_db, other_db)
    target_key = str(sample_db.resolve())
    other_key = str(other_db.resolve())
    t1 = "2026-12-24T01:00:00+00:00"
    t2 = "2026-12-24T01:05:00+00:00"
    t_other = "2026-12-24T02:00:00+00:00"

    reg_path = iso_dir / ".registry.json"
    reg_initial = {
        target_key: {
            "project_tag": "pbd_shopping_isolated_demo",
            "registered_at": t1,
            "last_started_at": t1,
        },
        other_key: {
            "project_tag": "pbd_shopping_isolated_demo",
            "registered_at": t1,
            "last_started_at": t1,
        },
    }
    reg_path.write_text(json.dumps(reg_initial, indent=2), encoding="utf-8")
    start_sh = str(proj / "start.sh")
    orig_sha = _sha256(sample_db)

    # 1) ONLY target's last_started_at changes after prompt is visible -> MUST refuse and preserve latest registry!
    proc1 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre1 = _wait_for_prompt(proc1)
    reg_updated = json.loads(reg_path.read_text(encoding="utf-8"))
    reg_updated[target_key]["last_started_at"] = t2
    reg_path.write_text(json.dumps(reg_updated, indent=2), encoding="utf-8")
    rc1, out1, err1 = _finish_prompt(proc1, "YES\n", out_pre1)
    assert rc1 != 0, f"Expected refusal when last_started_at changed! stdout={out1} stderr={err1}"
    assert "登记记录发生变化" in err1, err1
    assert sample_db.exists() and _sha256(sample_db) == orig_sha
    reg_after1 = json.loads(reg_path.read_text(encoding="utf-8"))
    assert reg_after1[target_key]["last_started_at"] == t2

    # 2) New read-only SQLite connection opened & kept open after prompt -> MUST refuse!
    proc2 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre2 = _wait_for_prompt(proc2)
    con = sqlite3.connect(sample_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        rc2, out2, err2 = _finish_prompt(proc2, "YES\n", out_pre2)
    finally:
        con.close()
    assert rc2 != 0, f"Expected refusal when DB opened during confirm! stdout={out2} stderr={err2}"
    assert "REJECT:" in err2
    assert sample_db.exists() and _sha256(sample_db) == orig_sha
    assert json.loads(reg_path.read_text(encoding="utf-8"))[target_key]["last_started_at"] == t2

    # 3) File inode swapped after prompt -> MUST refuse!
    proc3 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre3 = _wait_for_prompt(proc3)
    swapped = iso_dir / "swapped_tmp.db"
    shutil.copy2(sample_db, swapped)
    os.replace(swapped, sample_db)
    rc3, out3, err3 = _finish_prompt(proc3, "YES\n", out_pre3)
    assert rc3 != 0, f"Expected refusal when inode changed during confirm! stdout={out3} stderr={err3}"
    assert "变化" in err3
    assert sample_db.exists() and _sha256(sample_db) == orig_sha
    assert target_key in json.loads(reg_path.read_text(encoding="utf-8"))

    # 4) Target registry entry revoked after prompt -> MUST refuse!
    proc4 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre4 = _wait_for_prompt(proc4)
    reg_revoked = json.loads(reg_path.read_text(encoding="utf-8"))
    saved_target_entry = reg_revoked.pop(target_key)
    reg_path.write_text(json.dumps(reg_revoked, indent=2), encoding="utf-8")
    rc4, out4, err4 = _finish_prompt(proc4, "YES\n", out_pre4)
    assert rc4 != 0, f"Expected refusal when registry revoked during confirm! stdout={out4} stderr={err4}"
    assert "REJECT:" in err4
    assert sample_db.exists() and _sha256(sample_db) == orig_sha
    assert target_key not in json.loads(reg_path.read_text(encoding="utf-8"))

    # Restore target registration for cancel & unrelated-update tests
    reg_restored = json.loads(reg_path.read_text(encoding="utf-8"))
    reg_restored[target_key] = saved_target_entry
    reg_path.write_text(json.dumps(reg_restored, indent=2), encoding="utf-8")

    # 5) Cancel ("NO") preserves file & registry
    proc5 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre5 = _wait_for_prompt(proc5)
    rc5, out5, err5 = _finish_prompt(proc5, "NO\n", out_pre5)
    assert rc5 == 0, err5
    assert sample_db.exists() and _sha256(sample_db) == orig_sha
    assert target_key in json.loads(reg_path.read_text(encoding="utf-8"))

    # 6) UNRELATED DB's registry entry changes after prompt while target is unchanged -> MUST succeed for target only!
    proc6 = subprocess.Popen(
        [start_sh, "reset-isolated", "./backend-python/data/isolated/reg_race_demo.db"],
        cwd=proj,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    out_pre6 = _wait_for_prompt(proc6)
    reg_other_changed = json.loads(reg_path.read_text(encoding="utf-8"))
    reg_other_changed[other_key]["last_started_at"] = t_other
    reg_path.write_text(json.dumps(reg_other_changed, indent=2), encoding="utf-8")
    rc6, out6, err6 = _finish_prompt(proc6, "YES\n", out_pre6)
    assert rc6 == 0, f"Unrelated registry update must not block target reset! stdout={out6} stderr={err6}"
    assert not sample_db.exists()
    assert other_db.exists()
    reg_final = json.loads(reg_path.read_text(encoding="utf-8"))
    assert target_key not in reg_final
    assert reg_final[other_key]["last_started_at"] == t_other

    # 7) Default DB remains protected even with --yes
    default_db = bp / "data" / "pbd_shopping.db"
    default_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(other_db, default_db)
    r_def = subprocess.run(
        [start_sh, "reset-isolated", "./backend-python/data/pbd_shopping.db", "--yes"],
        cwd=proj,
        capture_output=True,
        text=True,
    )
    assert r_def.returncode != 0
    assert default_db.exists()
