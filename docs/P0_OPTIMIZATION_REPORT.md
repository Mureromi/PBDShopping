# PBDShopping P0 / P0.3 整改与 SQL 优化验收记录

> 基线版本：`56152f39`（后端 M5.3 / Alembic `e03c5d8a2b14`，前端 P3.1）
> 目标版本：P0 + P0.3（分支 `feature/p0-optimization`，Alembic `f14d6e9b3c25`，后端 `0.5.4-p0`）
> 测试环境：Linux `x86_64` / Python `3.12.16` / SQLite WAL 隔离临时库（未修改任何历史发布压缩包）

## 一、P0 核心修复清单（`c4b5a1fc`）

| # | 类别 | 问题 | 修复方案 | 涉及文件 |
|---|---|---|---|---|
| 1 | 业务 Bug | `trade/service.py` 无条件拒绝任何非空 `selected_options`；前端以 `includeSelectedOptions: false` 临时绕过 | 预览接口返回 `selected_options`；后端改为严格比对规范化后的 `exp.selected_options` 与购物车实际值（缺省 `None` 保持兼容旧调用）；前端默认开启 `includeSelectedOptions: true` | [trade/schemas.py](../backend-python/app/modules/trade/schemas.py), [trade/service.py](../backend-python/app/modules/trade/service.py), [orderGuard.js](../frontend/project/src/utils/orderGuard.js), [CheckoutView.vue](../frontend/project/src/views/Buyer/CheckoutView.vue) |
| 2 | 安全/业务规则 | 客户端可在 `POST /api/v1/orders` 传入 `ttl_seconds`（1–86400s）操纵库存预占时长 | 移除 `OrderCreateRequest.ttl_seconds`（`extra="forbid"` 返回 422）；统一由服务端配置 `ORDER_TTL_SECONDS`（默认 900s）控制 | [config.py](../backend-python/app/core/config.py), [trade/schemas.py](../backend-python/app/modules/trade/schemas.py), [trade/router.py](../backend-python/app/modules/trade/router.py), [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 3 | 状态机 Bug | `mock_pay_order` 中 `simulated_outcome="failed"` 分支在过期检查之前；`attempt_no` / `retry_count` 恒为默认值 | 超时关单判断前置到 `simulated_outcome` 分支前；真实递增 `attempt_no` / `retry_count`；关单与取消同步关闭关联 `PENDING`/`PROCESSING` 支付单 | [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 4 | 幂等与并发 | 并发穿透时 `UNIQUE` 冲突未分类处理，且重复 `event_id` 未核验 `order_id` 与金额 | `_is_unique_violation_for()` 精准识别目标唯一约束；回滚后重查并校验信封/订单/金额 | [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 5 | 查询性能 | 订单列表 `2 + 3N` SQL；待确认加购列表 `1 + 6N` SQL | 订单查询定向使用 `raiseload(Order.items)` + 批量 `_serialize_orders`；确认列表改用 `outerjoin` 标量批量查询 | [trade/service.py](../backend-python/app/modules/trade/service.py), [cart/service.py](../backend-python/app/modules/cart/service.py) |
| 6 | 数据库约束 | 多张表缺 `CHECK` 约束；`orders.OrderNo` 存在双唯一索引 | 迁移 `f14d6e9b3c25` 补齐 8 张表 `CHECK` 约束，移除重复 `ix_orders_OrderNo`（保留 `uq_orders_order_no`，不动仅单索引的 `cart_confirmation.token`），新增 `idx_cart_confirm_customer_status` | [entities.py](../backend-python/app/models/entities.py), [f14d6e9b3c25](../backend-python/alembic/versions/f14d6e9b3c25_p0_constraints_and_index_cleanup.py), [verify_schema.py](../backend-python/scripts/verify_schema.py) |

## 二、P0.3 独立复审整改清单（针对 Codex 在 `c4b5a1fc` 复现的 6 项问题）

| # | 严重度 | Codex 复现问题 | P0.3 修复方案 | 回归测试 |
|---|---|---|---|---|
| 1 | 🔴 高 | 双进程同步屏障下同一购物车记录可被不同幂等键重复下单、预占两份库存 | 下单写入阶段前置**逐行原子 CAS `DELETE cartitem`**（精确匹配 `CustomerID`、`CartItemID`、`ProductID`、`Quantity`、`COALESCE(SelectedOptions, '')`），严格校验 `rowcount == 1`；失败回滚后先重查 `IdempotencyKey` 再决定回放或返回 `409 CHECKOUT_ITEM_MISMATCH`；补充 SQLite 读写升级 `OperationalError`（`database is locked`）有限重试 | `test_p03_multiprocess_cart_consumption_and_idempotency`（4 种组合：同/异键 × 含/不含 `expected_items`，真实 `spawn` 双进程 + `Barrier(2)`） |
| 2 | 🔴 高 | 回滚后继续访问已过期 ORM 对象导致 `OrderNo` 重试触发 `MissingGreenlet`、同键无 `expected_items` 重试触发 `StatementError` | 读取后立即转成不可变标量快照 `_CartSnap` / `_ProdSnap`；`_resolve_existing_idem` 只访问标量；`Order` 插入与 `flush()` 包裹在 `db.begin_nested()` **SAVEPOINT** 内，仅对 `OrderNo` 唯一冲突局部回滚重试；重试耗尽后外层完整回滚并保留购物车与库存 | `test_p03_order_no_collision_savepoint_retry_and_exhaustion` + 上述同键无 `expected_items` 双进程测试 |
| 3 | 🔴 高 | 前两笔毒丸过期订单持续失败且 `batch_size=2` 时，整批无进展提前 `break`，第三笔正常订单长期滞留 `PENDING` | `close_expired_orders` 改用 `(expires_at, order_id)` **键集游标分页**，即使整批全部失败也推进游标继续处理后续批次；加入进程内按库隔离的指数退避表 `_SWEEP_FAIL_BACKOFF`，避免毒丸反复占满首批 | `test_p03_poison_orders_do_not_block_healthy_order` |
| 4 | 🔴 高 | 对账期间另一连接原子提交支付出现「平衡→误报不平衡→恢复平衡」；删除待支付商品的 `inventory` 行仍报平衡 | 将库存对比、订单汇总、订单状态计数合并为**单条 CTE 原子 SQL**（`all_pids = inventory UNION order_agg`），显式检测 `inv_exists IS NULL` 的缺失库存行并报 `balanced=False`；SQLite 下通过 `AsyncEngine(bind)` + `AUTOCOMMIT` + 显式 **`BEGIN DEFERRED`** / `ROLLBACK` 保证整份报告（含异常支付事件）落在同一读取快照 | `test_p03_reconcile_snapshot_consistency_and_missing_inventory` |
| 5 | 🟠 中 | `product.Price >= 0` 允许创建零元订单，而 `payment.amount > 0` 导致支付时报错 `PAYMENT_INTERNAL_ERROR` | 在 `preview_checkout_from_cart` 将零元订单标记 `can_submit=False`；在 `create_order_from_cart` 写入事务前直接拒绝并返回 `400 ZERO_AMOUNT_ORDER_NOT_ALLOWED`，不预占库存、不删购物车 | `test_p03_zero_yuan_order_blocked_in_preview_and_create` |
| 6 | 🟠 中 | 存量库含负余额等不合法数据时，SQLite `batch_alter_table` 失败遗留 `_alembic_tmp_customer`，修正数据后仍无法重试升级 | 在 `f14d6e9b3c25` 首条 DDL 前增加 `_run_preflight_checks()` 全量预检全部新增 `CHECK` 约束；不篡改或删除历史数据；任一违例立即抛 `RuntimeError` 并列出表名、约束名、数量及样本 ID，零临时表遗留 | `test_p03_migration_preflight_blocks_bad_data_without_tmp_tables` |
| 7 | 🧹 清理 | `EXPLAIN QUERY PLAN` 实测 SQLite 中有无 `idx_orders_customer_order_id` 均走 `ix_orders_CustomerID`（SQLite 二级索引隐式附带 `rowid`/`OrderID`）；README 版本与检查命令滞后 | 移除冗余 `idx_orders_customer_order_id`（后续 PG 迁移阶段再单独评估 `(user_id, id DESC)`）；同步更新 `README.md` 版本号、检查命令与文档链接 | `EXPLAIN QUERY PLAN` 复核 + `PRAGMA index_list(orders)` 断言 |

## 三、实测 SQL 查询次数前后对比（SQLite 隔离临时库）

| 业务场景 | 优化前基线 | P0 实测（`c4b5a1fc`） | P0.3 复测 | 相对基线降幅 |
|---|---:|---:|---:|---:|
| 查询 1 笔订单（`list_customer_orders(limit=1)`） | 5 | 4 | **4** | -20.0% |
| 查询 30 笔订单（`list_customer_orders(limit=30)`） | 92 | 4 | **4** | **-95.7%** |
| 查询 100 笔订单（`list_customer_orders(limit=100)`） | 302 | 4 | **4** | **-98.7%** |
| 查询 10 条待确认加购记录（`list_pending_confirmations`） | 61 | 3 | **3** | **-95.1%** |
| 库存对账（`build_reconcile_report`，100 笔订单 / 200 商品） | 全表 ORM 加载 `orders` + 2× `orderitem` | 4 SQL（多语句非快照） | **4 SQL**（`BEGIN DEFERRED` + 单 CTE + 异常 + `ROLLBACK`） | 常数级 SQL 且快照一致 |

> 注：以上降幅均指 SQL 执行数量，不代表接口 P95/P99 响应时间变化；端到端吞吐与延迟仍需在后续 PostgreSQL 阶段压测。

## 四、索引与验证结果

- `EXPLAIN QUERY PLAN SELECT * FROM orders WHERE CustomerID = 1 ORDER BY OrderID DESC LIMIT 30`：有无 `idx_orders_customer_order_id` 均为 `SEARCH orders USING INDEX ix_orders_CustomerID (CustomerID=?)`，故已移除该多余索引。
- `verify_schema`: `ok=True`, `revision=f14d6e9b3c25`
- `orders(OrderNo)` 唯一索引：`['sqlite_autoindex_orders_1']`（仅单唯一索引）
- `orders` 全部索引：`['idx_orders_status_expires', 'ix_orders_MerchantID', 'ix_orders_CustomerID', 'sqlite_autoindex_orders_1']`
- `cart_confirmation(token)` 唯一索引：`['ix_cart_confirmation_token']`（仅单索引，未改动）
- **后端静态检查**：`uv run ruff check app scripts tests alembic/versions/f14d6e9b3c25_p0_constraints_and_index_cleanup.py` → **`All checks passed!`**
- **P0.3 专项测试**：`uv run pytest tests/test_p03_correctness.py -v` → **`9 passed in 59.00s`**
- **后端全量测试**：`uv run pytest -v` → **`61 passed, 4 skipped in 322.99s (0:05:22)`**（4 项历史 MySQL 用例按预期跳过，零失败）
- **前端 Lint 与生产构建**：`npx vue-cli-service lint --no-fix src/utils/orderGuard.js src/views/Buyer/CheckoutView.vue src/views/Buyer/AiAssistantView.vue src/main.js src/router/index.js src/services/api.js` → **`No lint errors found!`**；`npm run build` → **`Build complete.`（Hash `0383dba9eb51f4b7`，2 条既有资源体积警告）**。
