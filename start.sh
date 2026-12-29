#!/usr/bin/env bash
set -euo pipefail

ORIG_PWD="$(pwd)"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend-python"
FRONTEND_DIR="$ROOT_DIR/frontend/project"
RUN_DIR="$ROOT_DIR/.local_run"
DATA_DIR="$BACKEND_DIR/data"
DEFAULT_DB="$DATA_DIR/pbd_shopping.db"
ISOLATED_DIR="$DATA_DIR/isolated"
ISOLATED_REGISTRY="$ISOLATED_DIR/.registry.json"

BACKEND_HOST="${BACKEND_HOST:-127.0.0.1}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_HOST="${FRONTEND_HOST:-127.0.0.1}"
FRONTEND_PORT="${FRONTEND_PORT:-8081}"
DEMO_DB_PATH="${DEMO_DB_PATH:-$DEFAULT_DB}"

BACKEND_PID_FILE="$RUN_DIR/backend.pid"
FRONTEND_PID_FILE="$RUN_DIR/frontend.pid"
ACTIVE_DB_FILE="$RUN_DIR/active_db.path"
ISOLATED_LOCK="$RUN_DIR/.isolated_ops.lock"
BACKEND_LOG="$RUN_DIR/backend.log"
FRONTEND_LOG="$RUN_DIR/frontend.log"

log() { printf '[PBD-Local] %s\n' "$*"; }
err() { printf '[PBD-Local][ERROR] %s\n' "$*" >&2; }

usage() {
  cat <<EOF
用法: ./start.sh [命令]

命令:
  start                 启动本地演示后端与前端（默认）
  stop                  仅停止由本脚本启动的后端与前端进程
  status                查看运行状态与访问地址
  verify-db [db路径]    严格校验 SQLite 表结构、迁移版本、种子数量与唯一索引
  reset-isolated <路径> [--yes]
                        仅重置经本项目登记、位于 backend-python/data/isolated/ 且已停止使用的隔离演示库
  help                  显示本帮助信息

可选环境变量:
  BACKEND_PORT=8000     后端端口（默认 8000）
  FRONTEND_PORT=8081    前端端口（默认 8081）
  DEMO_DB_PATH=...      指定 SQLite 文件路径（默认 backend-python/data/pbd_shopping.db；
                        隔离演示库请放在 backend-python/data/isolated/*.db）
  NPM_REGISTRY=...      可选 npm 镜像地址
EOF
}

check_cmd() {
  local name="$1" hint="$2"
  if ! command -v "$name" >/dev/null 2>&1; then
    err "缺少前置工具: $name。$hint"
    exit 1
  fi
}

check_port_free() {
  local port="$1" label="$2"
  if ! python3 - "$port" <<'PY'
import socket, sys
port = int(sys.argv[1])
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(("127.0.0.1", port))
except OSError:
    sys.exit(1)
finally:
    s.close()
PY
  then
    err "$label 端口 $port 已被占用。请先执行 './start.sh stop'，或通过环境变量更换端口（如 ${label}_PORT=xxx ./start.sh）。"
    exit 1
  fi
}

is_pid_running() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" >/dev/null 2>&1
}

read_pid() {
  local f="$1"
  if [[ -f "$f" ]]; then
    tr -d '[:space:]' < "$f"
  fi
}

stop_one() {
  local pid_file="$1" label="$2" expected_substr="$3"
  if [[ ! -f "$pid_file" ]]; then
    log "$label 未记录运行 PID（跳过）"
    return 0
  fi
  local pid
  pid="$(read_pid "$pid_file")"
  if [[ -z "$pid" ]] || ! is_pid_running "$pid"; then
    rm -f "$pid_file"
    log "$label 进程已不存在（已清理 PID 文件）"
    return 0
  fi
  local cmdline=""
  cmdline="$(ps -p "$pid" -o args= 2>/dev/null || true)"
  if [[ -n "$expected_substr" && "$cmdline" != *"$expected_substr"* ]]; then
    err "PID $pid ($label) 命令行不匹配预期标识 '$expected_substr'，为安全起见跳过终止。"
    rm -f "$pid_file"
    return 1
  fi
  log "正在停止 $label (PID $pid)..."
  # Kill child processes in its process group if started with setsid, then the PID itself.
  kill -TERM -- "-$pid" >/dev/null 2>&1 || kill -TERM "$pid" >/dev/null 2>&1 || true
  for _ in $(seq 1 15); do
    if ! is_pid_running "$pid"; then
      break
    fi
    sleep 0.3
  done
  if is_pid_running "$pid"; then
    kill -KILL -- "-$pid" >/dev/null 2>&1 || kill -KILL "$pid" >/dev/null 2>&1 || true
  fi
  rm -f "$pid_file"
  log "$label 已停止。"
}

cmd_stop() {
  local rc=0
  stop_one "$FRONTEND_PID_FILE" "前端服务" "vue-cli-service" || rc=1
  stop_one "$BACKEND_PID_FILE" "后端服务" "uvicorn" || rc=1
  rm -f "$ACTIVE_DB_FILE"
  return "$rc"
}

cmd_status() {
  local bpid fpid
  bpid="$(read_pid "$BACKEND_PID_FILE")"
  fpid="$(read_pid "$FRONTEND_PID_FILE")"
  if [[ -n "$bpid" ]] && is_pid_running "$bpid"; then
    log "后端运行中 (PID $bpid) -> http://$BACKEND_HOST:$BACKEND_PORT/health"
  else
    log "后端未运行"
  fi
  if [[ -n "$fpid" ]] && is_pid_running "$fpid"; then
    log "前端运行中 (PID $fpid) -> http://$FRONTEND_HOST:$FRONTEND_PORT/demo/products"
  else
    log "前端未运行"
  fi
}

wait_for_http() {
  local url="$1" label="$2" max_sec="$3" pid="$4" log_file="$5"
  for _ in $(seq 1 $((max_sec * 2))); do
    if ! is_pid_running "$pid"; then
      err "$label 启动期间提前退出。最近日志（$log_file）："
      tail -n 30 "$log_file" >&2 || true
      return 1
    fi
    if python3 - "$url" <<'PY' >/dev/null 2>&1
import sys, urllib.request
req = urllib.request.Request(sys.argv[1], headers={"Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
with urllib.request.urlopen(req, timeout=2.0) as r:
    sys.exit(0 if 200 <= r.status < 400 else 1)
PY
    then
      return 0
    fi
    sleep 0.5
  done
  err "$label 在 ${max_sec}s 内未就绪 ($url)。请查看日志：$log_file"
  tail -n 30 "$log_file" >&2 || true
  return 1
}

resolve_caller_path() {
  python3 - "$ORIG_PWD" "$1" <<'PY'
import os, sys
orig_pwd, target = sys.argv[1], sys.argv[2]
print(os.path.abspath(os.path.join(orig_pwd, target)))
PY
}

register_isolated_if_eligible() {
  local abs_db="$1"
  python3 - "$ISOLATED_DIR" "$ISOLATED_REGISTRY" "$abs_db" <<'PY'
import datetime, json, os, sys
iso_dir, reg_path, db_path = sys.argv[1], sys.argv[2], sys.argv[3]
iso_real = os.path.realpath(iso_dir)
if os.path.islink(db_path):
    sys.exit(0)
db_real = os.path.realpath(db_path)
if os.path.commonpath([iso_real, db_real]) != iso_real or db_real == iso_real:
    sys.exit(0)
if not db_real.endswith(".db"):
    sys.exit(0)
os.makedirs(iso_dir, exist_ok=True)
reg = {}
if os.path.isfile(reg_path):
    try:
        loaded = json.load(open(reg_path, encoding="utf-8"))
        if isinstance(loaded, dict):
            reg = loaded
    except Exception:
        reg = {}
reg[db_real] = {
    "project_tag": "pbd_shopping_isolated_demo",
    "registered_at": reg.get(db_real, {}).get("registered_at") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "last_started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
}
with open(reg_path, "w", encoding="utf-8") as f:
    json.dump(reg, f, ensure_ascii=False, indent=2)
PY
}

cmd_verify_db() {
  local raw_target="${1:-$DEMO_DB_PATH}"
  local abs_target
  abs_target="$(resolve_caller_path "$raw_target")"
  if [[ ! -f "$abs_target" ]]; then
    err "数据库文件不存在（未创建空文件）: $abs_target"
    exit 1
  fi
  check_cmd uv "请先安装 uv：https://docs.astral.sh/uv/"
  (cd "$BACKEND_DIR" && uv run python scripts/verify_schema.py "$abs_target")
}

_isolated_guard_py() {
  python3 - "$ORIG_PWD" "$ISOLATED_DIR" "$ISOLATED_REGISTRY" "$DEFAULT_DB" "$ACTIVE_DB_FILE" "$BACKEND_PID_FILE" "$ISOLATED_LOCK" "$@" <<'PY'
import fcntl, json, os, sqlite3, sys
from pathlib import Path

orig_pwd, iso_dir, reg_path, default_db, active_db_file, bpid_file, lock_path, phase, raw_target = sys.argv[1:10]
snapshot_arg = sys.argv[10] if len(sys.argv) > 10 else ""

def fail(msg):
    print(f"REJECT: {msg}", file=sys.stderr)
    sys.exit(1)

def file_id(path):
    try:
        st = os.lstat(path)
        return [int(st.st_dev), int(st.st_ino)]
    except FileNotFoundError:
        return None

def validate_and_snapshot():
    lex_target = os.path.abspath(os.path.join(orig_pwd, raw_target))
    default_real = os.path.realpath(default_db)
    iso_real = os.path.realpath(iso_dir)

    # 1. Reject symlinks at target or companion files, and reject non-existent files
    if os.path.islink(lex_target):
        fail(f"目标路径是符号链接，拒绝删除: {lex_target}")
    for suf in ("-wal", "-shm"):
        if os.path.islink(lex_target + suf):
            fail(f"伴随文件是符号链接，拒绝删除: {lex_target + suf}")

    if not os.path.isfile(lex_target):
        fail(f"目标文件不存在或不是普通文件: {lex_target}")

    real_target = os.path.realpath(lex_target)

    # 2. Reject default everyday demo DB explicitly
    if real_target == default_real:
        fail(f"拒绝重置默认日常演示库: {default_real}")

    # 3. Reject anything outside backend-python/data/isolated/ or without .db extension
    if not real_target.endswith(".db"):
        fail(f"仅允许重置 .db 隔离演示库文件: {real_target}")
    if os.path.commonpath([iso_real, lex_target]) != iso_real or os.path.commonpath([iso_real, real_target]) != iso_real or real_target == iso_real:
        fail(f"目标不在允许的隔离目录 ({iso_real}) 内: {real_target}")

    # Ensure no parent path component between isolated dir and target is a symlink
    rel_parts = os.path.relpath(lex_target, iso_dir).split(os.sep)
    cur_p = iso_dir
    for part in rel_parts:
        cur_p = os.path.join(cur_p, part)
        if os.path.islink(cur_p):
            fail(f"路径包含符号链接段，拒绝删除: {cur_p}")

    # 4. Require explicit registration in .registry.json written by start.sh
    if not os.path.isfile(reg_path):
        fail("未找到隔离库登记文件 (.registry.json)；仅允许重置经本项目 ./start.sh 创建登记的隔离演示库")
    try:
        reg = json.load(open(reg_path, encoding="utf-8"))
    except Exception as e:
        fail(f"隔离库登记文件不可读: {e}")
    entry = reg.get(real_target) if isinstance(reg, dict) else None
    if not isinstance(entry, dict) or entry.get("project_tag") != "pbd_shopping_isolated_demo":
        fail(f"目标未在本项目隔离库登记表 (.registry.json) 中登记: {real_target}")

    # 5. Verify SQLite file is genuinely this project's schema (open strictly read-only)
    required_tables = {"alembic_version", "productcategory", "orders", "inventory", "idempotency_key"}
    try:
        uri = Path(real_target).as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        finally:
            con.close()
    except Exception as e:
        fail(f"目标不是有效的可读 SQLite 数据库（拒绝删除普通文件或损坏文件）: {e}")

    missing = sorted(required_tables - tables)
    if missing:
        fail(f"目标 SQLite 缺少本项目核心表 {missing}，拒绝删除其他用途的数据库: {real_target}")

    # 6. Check if active_db.path + backend.pid reports this DB running
    if os.path.isfile(active_db_file) and os.path.isfile(bpid_file):
        try:
            active_real = os.path.realpath(open(active_db_file, encoding="utf-8").read().strip())
            pid_str = open(bpid_file, encoding="utf-8").read().strip()
            if pid_str.isdigit() and active_real == real_target:
                os.kill(int(pid_str), 0)
                fail(f"目标隔离库正在被本项目后端进程 (PID {pid_str}) 使用，请先执行 './start.sh stop'")
        except ProcessLookupError:
            pass
        except PermissionError:
            fail("目标隔离库可能正被运行中的后端进程使用（无法核验进程状态）")

    # 7. Check /proc/*/fd/* for any process holding target or -wal/-shm open
    targets_set = {real_target, real_target + "-wal", real_target + "-shm"}
    if os.path.isdir("/proc"):
        for pid_dir in os.listdir("/proc"):
            if not pid_dir.isdigit():
                continue
            fd_dir = f"/proc/{pid_dir}/fd"
            try:
                for fd in os.listdir(fd_dir):
                    try:
                        lnk = os.readlink(f"{fd_dir}/{fd}")
                        if lnk in targets_set:
                            fail(f"目标隔离库正在被进程 PID {pid_dir} 占用 ({lnk})，请先停止相关进程")
                    except OSError:
                        continue
            except OSError:
                continue

    return {
        "real_target": real_target,
        "db_id": file_id(real_target),
        "wal_id": file_id(real_target + "-wal"),
        "shm_id": file_id(real_target + "-shm"),
        "registry_entry": entry,
    }, reg

os.makedirs(os.path.dirname(lock_path), exist_ok=True)
if phase == "check":
    with open(lock_path, "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_SH)
        snap, _ = validate_and_snapshot()
    print(json.dumps(snap, ensure_ascii=False))
elif phase == "delete":
    expected = json.loads(snapshot_arg) if snapshot_arg else None
    with open(lock_path, "a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        # Re-run FULL validation strictly AFTER confirmation and under exclusive lock!
        snap, reg = validate_and_snapshot()
        if expected is not None:
            if "registry_entry" in expected and snap.get("registry_entry") != expected.get("registry_entry"):
                fail(
                    f"确认期间目标隔离库登记记录发生变化，已中止清理并保留全部数据与最新登记: "
                    f"{snap['real_target']}"
                )
            for k in ("real_target", "db_id", "wal_id", "shm_id"):
                if snap.get(k) != expected.get(k):
                    fail(f"确认期间目标状态发生变化 ({k}: {expected.get(k)} -> {snap.get(k)})，已中止清理并保留全部数据")
        real_target = snap["real_target"]
        # Re-check zero companion symlinks right before unlink, then unlink directly inside lock
        for path in (real_target, real_target + "-wal", real_target + "-shm"):
            if os.path.islink(path):
                fail(f"检测到符号链接变化，中止清理: {path}")
        for path in (real_target, real_target + "-wal", real_target + "-shm"):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        if isinstance(reg, dict) and real_target in reg:
            del reg[real_target]
            tmp_reg = reg_path + ".tmp"
            with open(tmp_reg, "w", encoding="utf-8") as rf:
                json.dump(reg, rf, ensure_ascii=False, indent=2)
            os.replace(tmp_reg, reg_path)
    print(real_target)
else:
    fail(f"未知校验阶段: {phase}")
PY
}

cmd_reset_isolated() {
  local target="${1:-}"
  local confirm="${2:-}"
  if [[ -z "$target" ]]; then
    err "请提供明确指定的隔离演示库路径（须位于 backend-python/data/isolated/*.db 且已通过 ./start.sh 启动登记）。"
    exit 1
  fi

  # Phase 1: Initial validation & snapshot (runs even with --yes so obvious bad targets fail fast)
  local snap_json
  if ! snap_json="$(_isolated_guard_py check "$target")"; then
    exit 1
  fi

  local abs_target
  abs_target="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["real_target"])' "$snap_json")"
  log "初步安全校验通过，即将清空已登记且已停止使用的隔离演示库及伴随文件："
  log "  目标文件: $abs_target"
  if [[ -e "${abs_target}-wal" ]]; then log "  伴随文件: ${abs_target}-wal"; fi
  if [[ -e "${abs_target}-shm" ]]; then log "  伴随文件: ${abs_target}-shm"; fi
  log "  清理范围: 仅上述隔离库文件（不会改动默认库 $DEFAULT_DB）"
  log "  说明: 确认后会在互斥锁内再次校验路径、登记、身份与占用状态。"

  if [[ "$confirm" != "--yes" ]]; then
    printf '确认删除以上隔离演示库并由下次启动重建？输入 YES 继续: '
    if ! read -r ans; then
      log "未收到确认输入，已取消重置。"
      exit 0
    fi
    if [[ "$ans" != "YES" ]]; then
      log "已取消重置。"
      exit 0
    fi
  fi

  # Phase 2: Re-validate FULL safety rules + identity snapshot under exclusive flock, then unlink atomically!
  if ! _isolated_guard_py delete "$target" "$snap_json" >/dev/null; then
    exit 1
  fi
  log "隔离演示库已清理。可使用 DEMO_DB_PATH=\"$abs_target\" ./start.sh 启动并重新初始化。"
}

cmd_start() {
  log "检查前置工具..."
  check_cmd python3 "请安装 Python 3.12+。"
  check_cmd uv "请安装 uv（https://docs.astral.sh/uv/getting-started/installation/）。"
  check_cmd node "请安装 Node.js 22+（https://nodejs.org/）。"
  check_cmd npm "请安装 npm（随 Node.js 提供）。"

  log "环境版本: $(python3 --version) | $(uv --version) | node $(node --version) | npm $(npm --version)"

  local resolved_db_arg
  resolved_db_arg="$(resolve_caller_path "$DEMO_DB_PATH")"

  mkdir -p "$RUN_DIR" "$DATA_DIR" "$ISOLATED_DIR"
  local db_parent
  db_parent="$(dirname "$resolved_db_arg")"
  mkdir -p "$db_parent"
  if ! touch "$db_parent/.write_test.$$" 2>/dev/null; then
    err "数据目录不可写: $db_parent。请检查目录权限。"
    exit 1
  fi
  rm -f "$db_parent/.write_test.$$"

  # Refuse to start if PID files already point to live processes from this launcher.
  local existing_b existing_f
  existing_b="$(read_pid "$BACKEND_PID_FILE")"
  existing_f="$(read_pid "$FRONTEND_PID_FILE")"
  if { [[ -n "$existing_b" ]] && is_pid_running "$existing_b"; } || { [[ -n "$existing_f" ]] && is_pid_running "$existing_f"; }; then
    err "检测到已有通过本脚本启动的服务在运行。请先执行 './start.sh status' 或 './start.sh stop'。"
    exit 1
  fi

  check_port_free "$BACKEND_PORT" "BACKEND"
  check_port_free "$FRONTEND_PORT" "FRONTEND"

  # 1. Backend dependencies (prefer locked uv sync --frozen)
  if [[ ! -d "$BACKEND_DIR/.venv" ]]; then
    log "首次安装后端依赖（uv sync --frozen）..."
    if ! (cd "$BACKEND_DIR" && uv sync --frozen); then
      err "后端依赖安装失败。请确认网络可访问 PyPI，或配置 UV_INDEX_URL 后重试。"
      exit 1
    fi
  fi

  # 2. Frontend dependencies (prefer npm ci with lockfile)
  if [[ ! -d "$FRONTEND_DIR/node_modules" ]]; then
    log "首次安装前端依赖（npm ci）..."
    local npm_args=(ci)
    if [[ -n "${NPM_REGISTRY:-}" ]]; then
      npm_args+=(--registry="$NPM_REGISTRY")
    fi
    if ! (cd "$FRONTEND_DIR" && npm "${npm_args[@]}"); then
      err "npm ci 安装失败（可能因 npm 12/镜像兼容或锁文件冲突）。"
      err "可尝试使用替代命令：cd frontend/project && npm install --no-package-lock --legacy-peer-deps"
      exit 1
    fi
  fi

  local abs_db
  abs_db="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$resolved_db_arg")"
  log "使用 SQLite 数据库: $abs_db（日常重启将保留已有数据）"

  # 3. Coordinate isolated DB registration, active_db marker & backend launch under shared lock
  : > "$BACKEND_LOG"
  local bpid=""
  {
    if command -v flock >/dev/null 2>&1; then
      flock -x 9
    fi
    register_isolated_if_eligible "$resolved_db_arg"
    setsid env \
      DATABASE_URL="sqlite+aiosqlite:///$abs_db" \
      AUTO_MIGRATE=true \
      AUTO_SEED_DEMO=true \
      "$BACKEND_DIR/.venv/bin/uvicorn" app.main:app \
      --host "$BACKEND_HOST" --port "$BACKEND_PORT" \
      --app-dir "$BACKEND_DIR" \
      >> "$BACKEND_LOG" 2>&1 < /dev/null 9>&- &
    bpid=$!
    echo "$bpid" > "$BACKEND_PID_FILE"
    printf '%s\n' "$abs_db" > "$ACTIVE_DB_FILE"
  } 9>>"$ISOLATED_LOCK"

  log "等待后端就绪（最多 60s）..."
  if ! wait_for_http "http://$BACKEND_HOST:$BACKEND_PORT/health" "后端服务" 60 "$bpid" "$BACKEND_LOG"; then
    stop_one "$BACKEND_PID_FILE" "后端服务" "uvicorn" || true
    rm -f "$ACTIVE_DB_FILE"
    exit 1
  fi

  # 4. Start frontend dev server with local demo mode enabled
  : > "$FRONTEND_LOG"
  (
    cd "$FRONTEND_DIR"
    exec setsid env \
      VUE_APP_LOCAL_DEMO_MODE=true \
      VUE_APP_API_BASE_URL=/api \
      VUE_APP_IMAGE_BASE_URL= \
      VUE_APP_BACKEND_ORIGIN="http://$BACKEND_HOST:$BACKEND_PORT" \
      ./node_modules/.bin/vue-cli-service serve --host "$FRONTEND_HOST" --port "$FRONTEND_PORT"
  ) >> "$FRONTEND_LOG" 2>&1 < /dev/null &
  local fpid=$!
  echo "$fpid" > "$FRONTEND_PID_FILE"

  log "等待前端就绪（最多 90s）..."
  if ! wait_for_http "http://$FRONTEND_HOST:$FRONTEND_PORT/" "前端服务" 90 "$fpid" "$FRONTEND_LOG"; then
    stop_one "$FRONTEND_PID_FILE" "前端服务" "vue-cli-service" || true
    stop_one "$BACKEND_PID_FILE" "后端服务" "uvicorn" || true
    rm -f "$ACTIVE_DB_FILE"
    exit 1
  fi

  cat <<EOF

==========================================================
  拼宝东智能商城（M5.3 本地 SQLite 演示版）已启动！
----------------------------------------------------------
  商品首页:   http://$FRONTEND_HOST:$FRONTEND_PORT/demo/products
  智能导购:   http://$FRONTEND_HOST:$FRONTEND_PORT/demo/assistant
  后端健康:   http://$BACKEND_HOST:$BACKEND_PORT/health
  接口文档:   http://$BACKEND_HOST:$BACKEND_PORT/docs
  数据库文件: $abs_db
  运行日志:   $BACKEND_LOG | $FRONTEND_LOG
  停止命令:   ./start.sh stop
==========================================================
  提示：演示账号密码见项目根目录 README.md（仅限本地模拟支付）。
EOF
}

cmd="${1:-start}"
shift || true
case "$cmd" in
  start) cmd_start "$@" ;;
  stop) cmd_stop "$@" ;;
  status) cmd_status "$@" ;;
  verify-db) cmd_verify_db "$@" ;;
  reset-isolated) cmd_reset_isolated "$@" ;;
  help|-h|--help) usage ;;
  *)
    err "未知命令: $cmd"
    usage
    exit 1
    ;;
esac
