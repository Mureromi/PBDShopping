# PBDShopping P0 整改与 SQL 优化验收记录

> 基线版本：`56152f39`（后端 M5.3 / Alembic `e03c5d8a2b14`，前端 P3.1）
> 目标版本：P0（Alembic `f14d6e9b3c25`，后端 `0.5.4-p0`）
> 测试环境：Linux `x86_64` / Python `3.12.16` / SQLite WAL 隔离临时库（未修改任何历史发布压缩包）

## 一、核心修复清单

| # | 类别 | 问题 | 修复方案 | 涉及文件 |
|---|---|---|---|---|
| 1 | 业务 Bug | `trade/service.py:498` 无条件拒绝任何非空 `selected_options`；前端 `CheckoutView.vue` 与 `orderGuard.js` 以 `includeSelectedOptions: false` 临时绕过 | 预览接口返回 `selected_options`；后端改为严格比对规范化后的 `exp.selected_options` 与购物车实际值（缺省 `None` 保持兼容旧调用）；前端默认开启 `includeSelectedOptions: true` | [trade/schemas.py](../backend-python/app/modules/trade/schemas.py), [trade/service.py](../backend-python/app/modules/trade/service.py), [orderGuard.js](../frontend/project/src/utils/orderGuard.js), [CheckoutView.vue](../frontend/project/src/views/Buyer/CheckoutView.vue) |
| 2 | 安全/业务规则 | 客户端可在 `POST /api/v1/orders` 传入 `ttl_seconds`（1–86400s）操纵库存预占时长 | 移除 `OrderCreateRequest.ttl_seconds`（`extra="forbid"` 返回 422）；统一由服务端配置 `ORDER_TTL_SECONDS`（默认 900s）控制 | [config.py](../backend-python/app/core/config.py), [trade/schemas.py](../backend-python/app/modules/trade/schemas.py), [trade/router.py](../backend-python/app/modules/trade/router.py), [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 3 | 状态机 Bug | `mock_pay_order` 中 `simulated_outcome="failed"` 分支在过期检查之前，导致过期订单仍保持 `PENDING`；`attempt_no` / `retry_count` 恒为默认值 | 将超时关单判断前置到 `simulated_outcome` 分支前；真实递增 `attempt_no` / `retry_count`；关单与取消同步关闭关联 `PENDING`/`PROCESSING` 支付单 | [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 4 | 幂等与并发 | 并发穿透时 `idempotency_key` 与 `payment_event` 的 `UNIQUE` 冲突未分类处理，且 `event_id` 重复未核验 `order_id` 与金额 | 按 DBAPI 错误精准识别目标唯一约束（不吞没其他 `IntegrityError`）；回滚后重查并严格校验信封/订单/金额；`OrderNo` 冲突支持最多 3 次重试 | [trade/service.py](../backend-python/app/modules/trade/service.py) |
| 5 | 查询性能 | 订单列表 `2 + 3N` SQL；待确认加购列表 `1 + 6N` SQL | 订单查询定向使用 `raiseload(Order.items)` + 批量 `_serialize_orders`；确认列表改用 `outerjoin` 标量批量查询 | [trade/service.py](../backend-python/app/modules/trade/service.py), [cart/service.py](../backend-python/app/modules/cart/service.py) |
| 6 | 对账与关单 | `build_reconcile_report` 全表加载 `Order` 与双倍 `OrderItem`；`close_expired_orders` 无分批、单一大事务 | 对账改为 SQL `GROUP BY` 条件聚合（`SUM(CASE ...)` + 状态计数）；超时关单按 `order_timeout_sweep_batch_size` 分批、单单独立提交/回滚隔离故障 | [trade/service.py](../backend-python/app/modules/trade/service.py), [config.py](../backend-python/app/core/config.py) |
| 7 | 数据库约束 | 多张表缺金额/数量/状态/评分 `CHECK` 约束；`orders.OrderNo` 存在双唯一索引；缺高频联合索引 | 新增迁移 `f14d6e9b3c25`：补齐 8 张表 `CHECK` 约束、移除重复 `ix_orders_OrderNo`（保留 `uq_orders_order_no`，不改动仅单索引的 `cart_confirmation.token`）、新增 `idx_orders_customer_order_id` 与 `idx_cart_confirm_customer_status` | [entities.py](../backend-python/app/models/entities.py), [f14d6e9b3c25](../backend-python/alembic/versions/f14d6e9b3c25_p0_constraints_and_index_cleanup.py), [verify_schema.py](../backend-python/scripts/verify_schema.py) |
| 8 | 工程细节 | 非 dev 环境缺失 `JWT_SECRET` 静默生成随机密钥；`main.py` 版本滞后于 M4；`vector_index.py` docstring 误写 `128-dim` | 非 dev 环境强制校验 `JWT_SECRET`；同步 `main.py` 版本号为 `0.5.4-p0`；修正 docstring 为 `1024-dim` | [config.py](../backend-python/app/core/config.py), [main.py](../backend-python/app/main.py), [vector_index.py](../backend-python/app/modules/search/vector_index.py) |

## 二、实测 SQL 查询次数前后对比（SQLite 隔离临时库）

| 业务场景 | 优化前（Codex / 独立复现基线） | 优化后（P0 实测） | 变化 |
|---|---:|---:|---:|
| 查询 1 笔订单（`list_customer_orders(limit=1)`） | 5 | **4** | -20.0% |
| 查询 30 笔订单（`list_customer_orders(limit=30)`） | 92 | **4** | **-95.7%** |
| 查询 100 笔订单（`list_customer_orders(limit=100)`） | 302 | **4** | **-98.7%** |
| 查询 10 条待确认加购记录（`list_pending_confirmations`） | 61 | **3** | **-95.1%** |
| 库存对账（`build_reconcile_report`，100 笔订单 / 200 商品） | 全表加载 `orders` + 2× `orderitem` | **4 SQL**（纯聚合） | 常数级 SQL，内存不随订单量膨胀 |

## 三、索引与校验结果

- `verify_schema`: `ok=True`, `revision=f14d6e9b3c25`
- `orders(OrderNo)` 唯一索引：`['sqlite_autoindex_orders_1']`（已消除重复的 `ix_orders_OrderNo`）
- `cart_confirmation(token)` 唯一索引：`['ix_cart_confirmation_token']`（确认仅单索引，保持不动）
- 新增 `tests/test_p0_fixes.py`（6 项回归，含 DB CHECK、规格校验、TTL 拦截、过期支付失败关单、SQL 计数断言、分批关单故障隔离与 `IntegrityError` 分类）。
- 全量后端回归测试：`uv run pytest -v` → **`52 passed, 4 skipped in 246.12s (0:04:06)`**（原 46 passed + 新增 6 项 P0 回归，4 项历史 MySQL 用例按预期跳过，零失败）。
- 静态检查：`uv run ruff check app scripts tests alembic/versions/f14d6e9b3c25_p0_constraints_and_index_cleanup.py` → **`All checks passed!`**
- 前端检查：`npm ci --no-audit --no-fund`（安装 989 包）、`npx vue-cli-service lint --no-fix src/utils/orderGuard.js src/views/Buyer/CheckoutView.vue src/views/Buyer/AiAssistantView.vue src/main.js src/router/index.js src/services/api.js` → **`No lint errors found!`**；`npm run build` → **`Build complete.`（Hash `0383dba9eb51f4b7`，仅 2 条既有资源体积警告，`dist/` 未入库）**。
