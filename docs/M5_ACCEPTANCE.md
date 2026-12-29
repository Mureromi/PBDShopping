# 拼宝东智能商城｜M5 本地交付验收报告

本报告记录 `Mureromi/PBDShopping` 从 M0 到 M5 的演进摘要、当前本地 SQLite 架构、最终版本单次全量测试与构建结果、脱离开发机的全新目录干净安装与同库核验记录、浏览器桌面与窄屏截图、已知限制及历史凭据处置状态。

> 所有敏感路径、测试临时目录及历史含凭据配置均已脱敏/排除。所有支付均为本地**模拟支付**（非真实扣款）。

---

## 一、M0–M4 演进摘要与 M5 收口内容

| 里程碑 | 核心目标与交付状态 | 关键成果 |
|---|---|---|
| M0 | 基线审计与契约盘点 | 冻结基线 `eeb51c14`，输出 `M0_BASELINE.md`、`M0_API_CONTRACT_SAMPLES.md`、`M0_DATA_DICTIONARY.md` |
| M1 | SQLite 商品目录与检索基线 | 零 Docker 本地 SQLite、Alembic 迁移、整数分金额（`Decimal ROUND_HALF_UP`）、200 商品/10 分类合成种子、前端只读浏览 |
| M2 | 智能商品检索与评测 | 自然语言约束解析（预算/排除保健品/有货）、BM25 + 本地哈希向量 RRF 混合检索、两级降级与无答案空结果保护 |
| M3 | 身份认证、购物车与 RAG 导购 | Argon2id + JWT（`jti` 吊销）、双账号隔离、SSE 流式导购、结构化两款对比、政策引用、加购预览与幂等确认 |
| M4 | 事务型订单、模拟支付与并发安全 | 库存预留/释放/成交三态（`inventory.sold`）、`orders.OrderNo` 唯一索引、单店结算强校验、持续运行后台超时关单、只读查单 `get_my_order`、管理员对账 |
| **M5** | **可独立启动交付与体验收尾** | 统一启动器 `start.sh`、锁文件镜像规范化（`npm ci` 通过）、默认生产构建裁剪演示分包、`verify_schema.py` 同库严格校验、窄屏响应式与错误提示优化、独立压缩包 `PBDShopping-M5-local.zip` |

---

## 二、当前架构图

```mermaid
flowchart LR
    U["用户浏览器<br/>桌面 / 390px 窄屏"] --> FE["Vue 3 前端<br/>dev: 127.0.0.1:8081<br/>prod: 默认裁剪演示分包"]
    FE -- "/api/* & /static/*" --> API["FastAPI 后端<br/>127.0.0.1:8000"]
    API --> AUTH["认证与 RBAC<br/>Argon2id + JWT(jti)"]
    API --> SEARCH["混合检索引擎<br/>BM25 + 本地向量 RRF"]
    API --> RAG["AI 导购 (SSE)<br/>local_rule_grounded + get_my_order"]
    API --> TRADE["交易与订单服务<br/>单店结算 / 幂等键 / 模拟支付"]
    API --> SWEEP["后台定时任务<br/>自动超时关单 (默认间隔 10s)"]
    AUTH --> DB[("本地 SQLite<br/>backend-python/data/pbd_shopping.db<br/>Alembic: d92b4c7f1a03")]
    SEARCH --> DB
    SEARCH --> IDX[("本地检索索引<br/>data/search_index")]
    RAG --> DB
    TRADE --> DB
    SWEEP --> DB
```

- **默认扫描频率与实际关单延迟说明**：`ORDER_TIMEOUT_SWEEP_SECONDS` 默认配置为 `10.0` 秒，实际关单延迟为「扫描周期 + 事务处理耗时」（约 0–10 秒）。M4 短周期自动化测试中将间隔设为 `0.25` 秒，实测从 `expires_at` 到 `closing_at` 约 `257ms`。
- **前后端演示边界**：默认生产构建通过 `vue.config.js` 的 `@demo-routes` alias 将演示路由指向空数组 `demoRoutes.disabled.js`，完全移除 `DemoBuyerView` 与 `AiAssistantView` 分包。后端 `mock_pay` 仅允许订单所属买家调用，对账与手动关单接口严格要求 `admin` 角色。

---

## 三、最终版本质量检查结果

### 1. 后端 Ruff 与单次全量 pytest（44 项，零失败）
- 原始脱敏日志：[acceptance/logs/m5_pytest_44_final_desensitized.log](../acceptance/logs/m5_pytest_44_final_desensitized.log)
- `ruff check`：`All checks passed!`
- `pytest -v`：**`40 passed, 0 failed, 4 skipped in 161.84s (0:02:41)`**
  - 新增 2 项 M5 边界测试全部通过：`test_backend_mock_pay_and_admin_reconcile_rbac_boundaries`、`test_verify_schema_passes_and_fails_loudly_on_missing_index_or_column`
  - **跳过的 4 项及原因**：`tests/test_m1_mysql_integration.py` 4 项为历史 MySQL 集成测试；当前架构遵循本地免 Docker SQLite 原则，未启动外部 MySQL 实例，按预期跳过。

### 2. 前端 ESLint、默认生产构建与分包裁剪
- 原始脱敏日志：[acceptance/logs/m5_frontend_lint_build_desensitized.log](../acceptance/logs/m5_frontend_lint_build_desensitized.log)
- `vue-cli-service lint --no-fix`（7 个新增/修改文件）：`DONE No lint errors found!`
- `npm run build`（默认未开启 `VUE_APP_LOCAL_DEMO_MODE`）：`DONE Build complete.`
- **JS 分包裁剪核验**：总 chunk 数由 M4 的 `17` 减为 **`15`**；`DemoBuyerView` 与 `AiAssistantView` 懒加载分包已彻底移除；入口 `app.b5945272.js` 对 `/demo/`、`DemoAssistant`、`DemoBuyerView`、`AiAssistantView`、`crossMerchantSelected`、`mockPayOrderV1`、`请按商家分别结算`、`模拟支付` 全部 **0 命中**。
- 实机打开默认构建产物 `http://127.0.0.1:8082/demo/products` 与 `/demo/assistant` 均返回空白无演示界面（见下方截图）。
- *说明*：`dist/js/264.e18b74ff.js`（`ProductDetail.vue`）和 `dist/js/85.22494754.js`（`ProductList.vue`）中仍保留不可达的 `isDemo` 分支字符串字面量 `/demo/`，但不影响默认构建隔离。

### 3. 前端锁文件兼容性修复记录
- 原始 `frontend/project/package-lock.json` 含 990 处 `https://registry.npmmirror.com/` 地址，在 `npm 12.2.2` 下执行 `npm ci` 会被拦截报错 `EALLOWREMOTE`。
- 已将锁文件中的 `https://registry.npmmirror.com/` 规范化为 `https://registry.npmjs.org/`（保留全部包版本与 `sha512` 完整性哈希不变）。
- 复现结果：全新目录无 `--legacy-peer-deps` 直接执行 `npm ci`，**27s 安装 989 个包，退出码 0**。

---

## 四、全新独立目录安装、同库校验与生命周期验收

完整脱敏日志见 [acceptance/logs/m5_cleanroom_lifecycle_desensitized.log](../acceptance/logs/m5_cleanroom_lifecycle_desensitized.log)。

1. **全新目录首次启动**（无预装 `.venv`、无 `node_modules`、无预建库、无 `DATABASE_URL` 覆盖）：
   - `uv sync --frozen` 成功安装 41 个依赖包（新建独立 `.venv`）
   - `npm ci` 成功安装 989 个包（新建独立 `node_modules`）
   - `./start.sh` 自动完成迁移（`b638d11520a6 -> c81a9f2d4e11 -> d92b4c7f1a03`）、种子导入、检索索引构建、后台超时扫描启动（默认 `10.0s`），打印可访问地址
2. **同一还原库严格核验（`./start.sh verify-db`）**：
   - `SCHEMA_VERIFY: PASS`
   - `db_file: pbd_shopping.db`（相对路径 `backend-python/data/pbd_shopping.db`）
   - `alembic_version: d92b4c7f1a03`
   - `tables: 21`
   - `counts: {'productcategory': 10, 'product': 200, 'inventory': 200, 'merchant': 3, 'customer': 2, 'policy_chunk': 4}`
   - `inventory.sold: True`、`orders.OrderNo: True`
   - `orders.OrderNo UNIQUE indexes: ['ix_orders_OrderNo', 'sqlite_autoindex_orders_1']`
3. **停止、二次启动与账号隔离验证**：
   - `./start.sh stop` 仅停止脚本自身记录的 PID，无误杀
   - 二次 `./start.sh` 保留已有已支付订单 `ORD202612231309188533BA88`（`PAID`，`25800` 分）及未选商品 `#201`
   - 切换 `demo_buyer_2` 后：订单数 `0`、购物车 `0`，越权请求返回 HTTP `403`
   - 管理员对账 `/api/v1/trade/reconcile` 返回 `all_inventory_balanced: true`（`paid=1, pending=0`）
   - `./start.sh reset-isolated ./backend-python/data/pbd_shopping.db --yes` 正确拒绝删除默认日常演示库

---

## 五、关键页面截图（均为相对路径）

### 1. 桌面端全新环境连贯购物闭环（下单 → 模拟支付先失败后成功 → `get_my_order` 一致）
- 订单号 `ORD202612231309188533BA88`（`ID #1`），`#101 × 2 = ¥258.00（25800 分）`，状态 `已支付（模拟）`，未选商品 `#201` 保留在购物车；跨店勾选时显示简化提示「请按商家分别结算」。

![M5 桌面端连贯购物闭环](../acceptance/shots/m5_01_cleanroom_e2e_paid_and_lookup.png)

### 2. 窄屏（`390×844`）重启持久化与响应式布局
- 无横向滚动溢出，顶部导航自动换行，金额 `¥258.00（25800 分）` 与规格 `350mL` 均完整展示无截断。

![M5 390px 窄屏持久化订单](../acceptance/shots/m5_02_mobile_390_persisted_order.png)

### 3. 默认生产构建关闭演示路由实测（`http://127.0.0.1:8082/demo/assistant`）
- 仅渲染空 `<nav></nav>`，无登录框、无导购助手、无模拟支付入口。

![M5 默认构建屏蔽演示路由](../acceptance/shots/m5_prod_demo_pruned.png)

---

## 六、已知限制、未执行项与历史凭据处置状态

1. **未执行项（按范围边界排除）**：
   - 4 项历史 MySQL 集成测试（`test_m1_mysql_integration.py`）因本地免 Docker SQLite 架构未启动 MySQL 而跳过。
   - 多实例调度、迁移至 PostgreSQL/MySQL、父子订单自动拆单、真实第三方支付网关与公网部署均不在 M5 范围。
2. **轻微 UI 提示细节**：桌面端点击「模拟支付失败」后，可关闭提示框的 `×` 图标与第一行长文案末尾字符略微贴近，不影响按钮操作与核心数据展示。
3. **单进程内锁与后台扫描限制**：`WeakKeyDictionary` 写入锁与进程内 `asyncio` 定时关单任务适用于本地单进程 SQLite；未来上线多实例需升级为数据库队列/分布式锁、独立调度进程及真实支付签名验签回调。
4. **历史凭据处置状态**：
   - 原仓库 `backend/src/main/resources/application.properties` 与 `docker/deploy/.env` 含历史凭据，**未在本独立演示包 `PBDShopping-M5-local.zip` 中打包**，亦未修改原 Git 历史；如需公开仓库协作，建议仓库负责人另行轮换历史凭据。
   - 演示账号 `demo_buyer`、`demo_buyer_2`、`demo_admin` 及 3 个演示商家均为合成沙盒账号，密码经 Argon2id 哈希存储。
5. **前后端构建告警说明**：前端 `npm ci` 与 `npm run build` 存在上游依赖（如 `eslint@7`、`rimraf@3`、`chunk-vendors` 体积）自带的 deprecation/size warnings，以及 `jieba` 在 Python 3.12 下的 `SyntaxWarning`，均不影响本地运行与验收。
