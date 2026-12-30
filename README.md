# 拼宝东智能商城（M5.3 本地 SQLite 独立演示版）

解压即可运行的 **FastAPI + Vue 3 + 本地 SQLite** 智能商城演示包。**免 Docker、免 MySQL/Redis、免付费 API 密钥、无需访问原 Git 仓库。**

> 安全说明：本演示包不包含任何历史含凭据配置文件（已排除旧版含凭据的 `application.properties` 与 `.env`）。所有金额均使用整数分（`Decimal ROUND_HALF_UP`），所有支付均为本地**模拟支付**（非真实扣款）。普通使用过程中不请求旧远端域名。

---

## 一、已验证的基础工具、平台与版本

| 工具 | 已验证版本 | 说明 |
|---|---|---|
| 操作系统 | Linux `x86_64`（Ubuntu 24.04） | **未验证 macOS 或原生 Windows**；启动器 `start.sh` 依赖 `bash`、`python3` 与 `setsid` |
| Python | `3.12.16`（亦经 `3.12.14` 独立复验） | 由 `uv` 自动管理虚拟环境 |
| uv | `0.13.9` | 后端依赖锁定与安装（[官方安装](https://docs.astral.sh/uv/getting-started/installation/)） |
| Node.js | `v22.23.5`（亦经 `v24.22.3` 独立复验） | 前端构建与本地开发代理 |
| npm | `12.2.2`（亦经 `11.19.1` 独立复验） | 前端依赖安装 |

---

## 二、首次联网安装 vs 安装后本地运行

### 1. 首次运行（需要联网安装依赖，只需一次）

解压后在包根目录直接执行：

```bash
chmod +x start.sh
./start.sh
```

脚本会自动完成以下工作：
1. 检查 `python3`、`uv`、`node`、`npm` 及版本。
2. 检查端口（默认后端 `8000`、前端 `8081`）是否空闲、数据目录是否可写。
3. 首次自动执行后端锁定安装 `uv sync --frozen`（基于 `backend-python/uv.lock`）。
4. 首次自动执行前端锁定安装 `npm ci`（基于 `frontend/project/package-lock.json`，源地址已规范化为 `https://registry.npmjs.org/`）。
   - *如受限网络/npm 镜像与锁文件不兼容导致 `npm ci` 失败*，可使用替代命令：
     ```bash
     cd frontend/project
     npm install --no-package-lock --legacy-peer-deps
     cd ../..
     ./start.sh
     ```
   - *依赖告警说明*：`npm ci` 会提示上游旧依赖（如 `eslint@7`、`rimraf@3` 等）存在 `67` 项 npm audit 告警（含 `5` 项严重、`36` 项高危），当前仅用于本地离线演示，暂不盲目大版本升级，上线前需另行评估。
5. 在稳定路径 `backend-python/data/pbd_shopping.db` 自动建表、执行 Alembic 迁移至 **`a25e7f1c4d36`**、导入合成演示数据（10 个分类 / 200 件商品 / 200 行库存 / 4 条演示政策）、构建本地检索索引并启动后台超时关单扫描任务（默认扫描间隔 `10.0s`，实际关单延迟为扫描周期 + 处理耗时，通常约 0–10 秒）。

### 2. 安装完成后日常本地使用（无需联网、保留已有数据）

```bash
./start.sh          # 启动后端与前端，保留已有 SQLite 数据
./start.sh status   # 查看运行状态与地址
./start.sh stop     # 仅停止由本脚本启动的服务
```

如需更换端口：

```bash
BACKEND_PORT=8010 FRONTEND_PORT=8090 ./start.sh
```

---

## 三、访问入口与演示账号

启动成功后可打开：
- **商品首页**：`http://127.0.0.1:8081/demo/products`
- **智能导购 · 购物车 · 订单**：`http://127.0.0.1:8081/demo/assistant`
- **后端健康检查**：`http://127.0.0.1:8000/health`
- **后端 OpenAPI 文档**：`http://127.0.0.1:8000/docs`

本地合成演示账号（密码经 Argon2id 哈希存储，仅用于本地 SQLite 沙盒验收，也可在 `backend-python/scripts/seed_data.py` 查看）：

| 角色 | 用户名 | 演示密码 | 用途 |
|---|---|---|---|
| 买家 1 | `demo_buyer` | `DemoBuyer#2026` | 导购、加购确认、下单、模拟支付、查本人订单 |
| 买家 2 | `demo_buyer_2` | `DemoBuyer#2026` | 双账号购物车/订单/导购隔离验收 |
| 商家 | `拼宝东自营茶居馆` | `DemoMerchant#2026` | RBAC 拦截测试（不可访问买家模拟支付或管理端对账；另两店为 `严选健康与好物店`、`数码与运动体验店`，同密码） |
| 管理员 | `demo_admin` | `DemoAdmin#2026` | 访问 `/api/v1/trade/reconcile` 对账与关单接口 |

> 后端接口 `GET /api/v1/auth/demo-accounts` 仅返回用户名与角色标签，不返回任何明文密码。

---

## 四、可复现的连贯购物演示路线

1. 打开 `http://127.0.0.1:8081/demo/products`，切换分类、搜索关键词并进入商品详情页浏览规格与价格（缺失属性标注「资料未标注」；已知合成数据瑕疵：`#1016` 木制茶杯托盘当前显示了玻璃材质与容量，待后续优化合成规格）。
2. 进入 `http://127.0.0.1:8081/demo/assistant`，使用 `demo_buyer` / `DemoBuyer#2026` 登录。
3. 发送：`找 160 元以内、有货的茶，不要保健品`（确认返回实时在售、预算内、非保健品商品）。
4. 发送：`对比前两款`（确认生成安全 HTML 结构化 `<table>`，仅含两款商品列，缺失项显示「资料未标注」）。
5. 发送：`把第2款加两件` → 检查预览卡片 → 点击「确认加入购物车」；可再次点击幂等按钮确认数量不翻倍。
6. 发送：`草本茶多酚` → 将 `#201`（严选健康与好物店）预览并确认加购。
7. 在右侧「购物车」同时勾选 `#101`（拼宝东自营茶居馆）与 `#201`（严选健康与好物店）：确认显示黄色警告 **「请按商家分别结算」**，且结算按钮被禁用。
8. 取消 `#201`，仅勾选同商家商品 → 点击「去结算（核对选中报价）」→ 若中途取消勾选、改选、改数量或删除，旧报价立即失效并禁止提交。重新报价后点击「提交订单（预留库存）」。
9. 若提交遇断网/超时，界面会保留原提交意图提示「核实我的订单 / 用原标识重试」，切换其他商品会自动生成独立提交标识，无需手动清理。
10. 在「我的订单」点击「模拟支付失败」（订单保持待支付），再点击「模拟支付成功」（订单变为已支付（模拟））。
11. 发送：`查一下我的订单`，核对导购只读返回同一订单号、状态与金额。
12. 退出后改用 `demo_buyer_2` 登录，确认看不到 `demo_buyer` 的购物车、订单及导购记录。
13. 执行 `./start.sh stop` 后重新 `./start.sh`，确认已支付订单仍然保留。

---

## 五、数据库校验与隔离演示库重置

### 1. 同库严格校验（支持相对路径、绝对路径、含空格路径与跨目录调用）

```bash
./start.sh verify-db
# 或显式指定相对/绝对路径（相对于调用者当前目录解析，不存在时不会创建空库）：
./start.sh verify-db ./backend-python/data/pbd_shopping.db
./start.sh verify-db ./backend-python/data/isolated/sandbox_demo.db
```

校验项：`alembic_version = a25e7f1c4d36`、`productcategory = 10`、`product = 200`、`inventory = 200`、`inventory.sold`、`cartitem.item_token`、`orders.OrderNo`、`orders(OrderNo)` 的 `UNIQUE` 索引，以及 `idempotency_key.request_payload_json`。任一缺失均以非零退出码明确报错。

### 2. 重置隔离演示库（严格范围与归属保护，不会误删默认库或其他文件）

隔离演示库必须放在 `backend-python/data/isolated/*.db` 并经 `./start.sh` 启动登记：

```bash
# 1) 启动并自动登记隔离演示库：
DEMO_DB_PATH=./backend-python/data/isolated/sandbox_demo.db ./start.sh
# 2) 停止服务后才允许重置：
./start.sh stop
./start.sh reset-isolated ./backend-python/data/isolated/sandbox_demo.db
```

即使附带 `--yes`，脚本仍会强制拒绝以下目标：默认库 `data/pbd_shopping.db`、目录外路径、符号链接、普通文件、其他用途的 SQLite 库、未登记的 `.db` 文件，以及正被进程占用的数据库。

---

## 六、测试、默认构建裁剪与常见故障

### 运行测试与检查

```bash
# 后端代码检查与全量测试（4 项历史 MySQL 测试在 SQLite 模式下按预期跳过）
cd backend-python
uv run ruff check app scripts tests alembic/env.py alembic/versions/c81a9f2d4e11_m3_cart_confirm_fields.py alembic/versions/d92b4c7f1a03_m4_inventory_sold_and_order_no.py alembic/versions/e03c5d8a2b14_m51_idempotency_payload.py alembic/versions/f14d6e9b3c25_p0_constraints_and_index_cleanup.py alembic/versions/a25e7f1c4d36_p04_cart_token_and_drop_redundant_index.py
uv run pytest -v

# 前端 Lint 与生产构建
cd ../frontend/project
npx vue-cli-service lint --no-fix src/utils/orderGuard.js src/views/Buyer/CheckoutView.vue src/views/Buyer/AiAssistantView.vue src/main.js src/router/index.js src/services/api.js
npm run build
```

### 常见故障排查

| 现象 | 原因 | 处理方式 |
|---|---|---|
| `BACKEND/FRONTEND 端口已被占用` | 旧进程未关闭 | 执行 `./start.sh stop`，或改用 `BACKEND_PORT=8010 FRONTEND_PORT=8090 ./start.sh` |
| `数据目录不可写` | 当前用户对目录无写权限 | 检查 `backend-python/data` 权限或通过 `DEMO_DB_PATH` 指定可写路径 |
| 页面提示「服务不可用」 | 后端未启动或端口断开 | 检查 `./start.sh status` 与 `.local_run/backend.log`；恢复后点击「用原标识重试」或先「核实我的订单」 |
| 页面提示「暂无结果」 | 查询条件无匹配商品 | 放宽预算或更换关键词（与「服务不可用」明确区分） |
| 页面提示「订单已过期」 | 订单超过有效期未支付 | 系统已自动关闭并释放一次预留库存，如需购买请重新下单 |
| `npm ci` 安装失败 | 锁文件或镜像兼容问题 | 可设置 `NPM_REGISTRY` 或使用 `npm install --no-package-lock --legacy-peer-deps` |

更多演进记录、架构图、M5.3 整改证据与已知限制见 [docs/M5.3_ACCEPTANCE.md](docs/M5.3_ACCEPTANCE.md)；本分支 P0/P0.3 修复与实测数据见 [docs/P0_OPTIMIZATION_REPORT.md](docs/P0_OPTIMIZATION_REPORT.md)。
