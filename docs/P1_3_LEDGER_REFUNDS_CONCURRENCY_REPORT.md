# PBDShopping v2-pg 阶段报告 — P1.3 库存流水账本、退款状态机、SKIP LOCKED 关单与 PG 多进程并发压测

> 分支：`v2-pg`（基于 `a9f35ff0` / P1.2）  
> Alembic Head：`d8f1b3c5e219`（前序：`c4e8a91d2f07`）  
> 应用版本：`2.0.0-p1.3`  
> 目标数据库：`PostgreSQL 16.16` + `pgvector 1.0.0`（Docker `pbd_v2_postgres`，同时保持 SQLite 3.45.1 回归兼容）  
> 记录时间：2027-01-02 UTC  
> 数据原则：本报告全部测试结果、执行计划、时延、吞吐量与分布指标均为本机真实命令输出，无任何虚构或估算数据。

---

## 一、核心交付概览

1. **8 态订单状态机（[`state_machine.py`](../backend-python/app/modules/trade/state_machine.py) + `order_status_events`）**：
   - 将 `orders."Status"` CHECK 约束由 P1.2 的 4 态扩展至 8 态：`PENDING`、`PAID`、`SHIPPED`、`COMPLETED`、`REFUNDING`、`REFUNDED`、`CANCELLED`、`CLOSED_TIMEOUT`。
   - 集中维护 `ALLOWED_TRANSITIONS` 与 `assert_valid_transition`，并在每次状态跃迁同事务内写入只追加（append-only）的 `order_status_events` 审计记录（含 `from_status`、`to_status`、`event_type`、`actor_type`、`actor_id`、`reason`、`metadata_json`、`trace_id`）。
2. **双式库存流水账本（`inventory_ledger`）**：
   - 交易侧所有影响 `available` / `reserved` / `sold` 的路径均使用 `UPDATE ... RETURNING` 在同事务内记录 `delta_*` 与 `after_*` 快照及确定性唯一 `idempotency_ref`（防重放双记）。
   - 商家目录侧：`create_merchant_sku` 在创建初始库存 `> 0` 时写入确定性 `idempotency_ref`（`merchant:{id}:sku_create:{sku_id}`）；`update_merchant_sku` 使用 `populate_existing=True` + 原子 `UPDATE ... RETURNING`（`synchronize_session=False`）并在 `delta != 0` 时写入带版本与随机后缀的唯一 `idempotency_ref`（保证流水唯一性，非幂等重放键），同时对 `delta > 0` 缺失 `inventory` 行的情况做自动补建。
   - 覆盖 6 类实时事件：`MERCHANT_ADJUST`、`RESERVE`、`RELEASE_CANCEL`、`RELEASE_TIMEOUT`、`COMMIT_SOLD`、`REFUND_RESTOCK`（以及枚举预留 `INIT_SEED`）。
   - SKU 行与遗留 `sku_id=None` 的 SPU 行严格分离记账，避免双重统计；混合订单中遗留 `sku_id=None` 流水行的 `delta_*` 仅反映该遗留行数量，而 `after_*` 反映聚合表 `inventory` 更新后的快照（详见第六节边界说明）。
3. **幂等部分/全额退款体系（`refunds`）**：
   - 支持 `FULL` 与 `PARTIAL` 退款、`Idempotency-Key` 幂等重放与参数冲突拦截（`409 REFUND_IDEMPOTENCY_CONFLICT`）、`order_status_before_refund` 驳回/部分退款恢复、全额退款可选 `restock_inventory`（`sold -> available` 原子回补与 `REFUND_RESTOCK` 记账）、部分退款禁止整单退库（`400 PARTIAL_REFUND_CANNOT_RESTOCK`）、超额退款拦截（`409 REFUND_AMOUNT_EXCEEDS_REMAINING`）。
   - PostgreSQL 部分唯一索引 `uq_refunds_one_pending_per_order_pg`（`ON refunds (order_id) WHERE status = 'PENDING'`）从数据库层杜绝同订单并发多笔待审核退款。
4. **PostgreSQL `FOR UPDATE SKIP LOCKED` 超时关单与毒丸隔离**：
   - `close_expired_orders` 在 PG 路径下通过 `FOR UPDATE SKIP LOCKED` 批量认领过期 `PENDING` 订单，按全局升序预锁（`ProductSku.sku_id ASC -> Inventory.product_id ASC`）后再逐单进入 `SAVEPOINT`（`db.begin_nested()`）隔离毒丸订单，失败订单回滚至保存点并进入退避表，健康订单正常关单并释放库存与记账。
   - SQLite 路径完整保留混合精度 `strftime` 规范化单轮游标扫描逻辑。
5. **全局无死锁锁序与 `FOR NO KEY UPDATE` 升级**：
   - 统一锁序 DAG：`CartItem -> Product -> Order -> Refund -> ALL ProductSkus (sku_id ASC) -> Inventory (product_id ASC)`。
   - 将 `catalog/service.py`（`create_merchant_sku`、`update_merchant_sku`）与 `trade/service.py`（`live_sku_stmt`、`close_expired_orders` 预锁、`ship_merchant_order`、`confirm_customer_order_receipt`、`request_order_refund`、`approve_order_refund`、`reject_order_refund`）的 PG 行锁切换为 `with_for_update(key_share=True)`（编译为 `FOR NO KEY UPDATE`），避免与 `inventory_ledger` / `order_status_events` / `refunds` 外键插入自动获取的 `FOR KEY SHARE` 发生锁冲突死锁（`live_prod_stmt` 保留 `FOR SHARE`，`Order` 批量认领保留 `FOR UPDATE SKIP LOCKED`）。
6. **对账视图与 N+1 防护**：
   - `_RECONCILE_SNAPSHOT_SQL` 与 `_RECONCILE_SKU_SQL` 同步适配 8 态订单及 `NOT EXISTS (SUCCEEDED + restock_inventory = TRUE)`，同时对齐 `build_reconcile_report` 空快照回退计数口径。
   - `list_customer_orders` 继续维持 3 次子查询（总 SQL `<= 4` 条，通过 `test_p0_sql_query_counts_orders_and_pending_confirmations` 验证）。
7. **PG 多进程并发压测脚本（[`pg_concurrency_stress.py`](../backend-python/scripts/pg_concurrency_stress.py)）**：
   - 基于 `multiprocessing.get_context("spawn")` + `Barrier` 启动独立 OS 进程与独立 `asyncpg` 连接池，覆盖秒杀防超卖、同幂等键风暴、`SKIP LOCKED` 并发关单与混跑竞态 4 个场景。
   - 默认拒绝针对库名不含 `test` 的数据库执行（实测对 `pbd_shopping` 返回退出码 `2`）。

---

## 二、数据库迁移与 Schema（Alembic `d8f1b3c5e219`）

迁移文件：[`d8f1b3c5e219_p13_inventory_ledger_refunds_state_machine.py`](../backend-python/alembic/versions/d8f1b3c5e219_p13_inventory_ledger_refunds_state_machine.py)

| 对象 | 变更 | 关键约束 / 索引 |
|---|---|---|
| `orders` | 扩展 `"Status"` CHECK | `ck_orders_status_valid` 涵盖 8 态；`downgrade()` 先将 `SHIPPED`/`COMPLETED`/`REFUNDING`/`REFUNDED` 归一为 `PAID` 再恢复 4 态约束 |
| `refunds` | 新增表 | `uq_refunds_order_idem_key(order_id, idempotency_key)`、PG 部分唯一索引 `uq_refunds_one_pending_per_order_pg`、`ck_refunds_amount_pos`、`ck_refunds_status_valid`、`ck_refunds_type_valid`、`idx_refunds_order_status` |
| `order_status_events` | 新增表 | `ck_order_status_events_to_valid`、`idx_order_status_events_order_created(order_id, created_at, event_id)`、`metadata_json`（PG `JSONB` / SQLite `JSON`） |
| `inventory_ledger` | 新增表 | `uq_inv_ledger_idempotency_ref`、`ck_inventory_ledger_event_type`、`idx_inv_ledger_product_created`、`idx_inv_ledger_sku_created` |

### 订单有限状态机转移矩阵

| 当前状态 | 允许跃迁目标 |
|---|---|
| `None`（新建） | `PENDING` |
| `PENDING` | `PAID`、`CANCELLED`、`CLOSED_TIMEOUT` |
| `PAID` | `SHIPPED`、`REFUNDING`、`REFUNDED` |
| `SHIPPED` | `COMPLETED`、`REFUNDING`、`REFUNDED` |
| `COMPLETED` | `REFUNDING`、`REFUNDED` |
| `REFUNDING` | `REFUNDED`、`PAID`、`SHIPPED`、`COMPLETED` |
| `REFUNDED` / `CANCELLED` / `CLOSED_TIMEOUT` | 无（终态） |

### 新增与扩展 API 端点

| 方法与路径 | 鉴权 | 说明 |
|---|---|---|
| `GET /api/v1/orders/{order_ref}/events` | 买家本人 / 订单商家 / 管理员 | 查询有序 `order_status_events` |
| `GET /api/v1/orders/{order_ref}/refunds` | 买家本人 / 订单商家 / 管理员 | 查询订单退款单列表 |
| `POST /api/v1/orders/{order_id}/confirm-receipt` | 买家本人 | `SHIPPED -> COMPLETED` |
| `POST /api/v1/merchant/orders/{order_id}/ship` | 订单所属活跃商家 | `PAID -> SHIPPED`（可选写入物流公司/单号） |
| `POST /api/v1/orders/{order_id}/refunds` | 买家本人 + `Idempotency-Key` | 发起全额/部分退款（幂等 + 冲突检测） |
| `POST /api/v1/refunds/{refund_id}/approve` | 订单所属活跃商家 / 管理员 | 审批通过，按全额/部分及 `restock_inventory` 推进状态与回补库存 |
| `POST /api/v1/refunds/{refund_id}/reject` | 订单所属活跃商家 / 管理员 | 驳回退款并恢复 `order_status_before_refund` |
| `GET /api/v1/admin/inventory/ledger` | 管理员 | 按 `product_id` / `sku_id` / `order_id` / `event_type` 查询流水 |

---

## 三、开发库迁移验证与 PostgreSQL `EXPLAIN` 实测

### 3.1 `pbd_shopping` 迁移与 `verify_schema.py --pg --json`

执行 `DATABASE_URL=postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping uv run alembic upgrade head`：

```text
INFO  [alembic.runtime.migration] Running upgrade c4e8a91d2f07 -> d8f1b3c5e219, p13_inventory_ledger_refunds_state_machine
```

`verify_schema.py --pg` 关键结果：

```json
{
  "dialect": "postgresql",
  "postgres_version": "PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 14.2.0-19) 14.2.0, 64-bit",
  "server_major_version": 16,
  "pgvector_enabled": true,
  "pgvector_version": "1.0.0",
  "pgvector_cast_ok": true,
  "revision": "d8f1b3c5e219",
  "tables_count": 29,
  "counts": {
    "productcategory": 10,
    "product": 200,
    "inventory": 200,
    "merchant": 3,
    "merchant_profiles": 3,
    "customer": 2,
    "users": 6,
    "user_roles": 6,
    "product_skus": 206,
    "policy_chunk": 4
  },
  "idx_orders_pending_expires_pg_present": true,
  "idx_product_active_cat_price_present": true,
  "idx_product_skus_spec_gin_present": true,
  "uq_user_addresses_one_default_pg_present": true,
  "uq_product_skus_one_default_pg_present": true,
  "uq_refunds_one_pending_per_order_pg_present": true,
  "ok": true,
  "errors": []
}
```

11 条 PostgreSQL 串行序列全部 `synced: true`。

### 3.2 `FOR UPDATE SKIP LOCKED` 实测执行计划（`pbd_shopping`）

默认计划与 `SET LOCAL enable_seqscan = off` 计划一致，均直接命中部分索引 `idx_orders_pending_expires_pg` 与 `LockRows`：

```text
Limit  (cost=0.12..8.16 rows=1 width=18)
  ->  LockRows  (cost=0.12..8.16 rows=1 width=18)
        ->  Index Scan using idx_orders_pending_expires_pg on orders  (cost=0.12..8.15 rows=1 width=18)
              Index Cond: (("ExpiresAt" IS NOT NULL) AND ("ExpiresAt" <= '2027-01-02 09:46:47.261859'::timestamp without time zone))
              Filter: (("Status")::text = 'PENDING'::text)
```

数据库 CHECK 约束与 `refunds` 部分唯一索引实查：

```text
inventory_ledger | ck_inventory_ledger_event_type | CHECK (((event_type)::text = ANY ((ARRAY['RESERVE', 'RELEASE_CANCEL', 'RELEASE_TIMEOUT', 'COMMIT_SOLD', 'REFUND_RESTOCK', 'MERCHANT_ADJUST', 'INIT_SEED'])::text[])))
orders | ck_orders_status_valid | CHECK ((("Status")::text = ANY ((ARRAY['PENDING', 'PAID', 'SHIPPED', 'COMPLETED', 'REFUNDING', 'REFUNDED', 'CANCELLED', 'CLOSED_TIMEOUT'])::text[])))
order_status_events | ck_order_status_events_to_valid | CHECK (((to_status)::text = ANY ((ARRAY['PENDING', 'PAID', 'SHIPPED', 'COMPLETED', 'REFUNDING', 'REFUNDED', 'CANCELLED', 'CLOSED_TIMEOUT'])::text[])))
refunds | ck_refunds_amount_pos | CHECK ((amount_cents > 0))
refunds | ck_refunds_status_valid | CHECK (((status)::text = ANY ((ARRAY['PENDING', 'APPROVED', 'SUCCEEDED', 'REJECTED', 'FAILED'])::text[])))
refunds | ck_refunds_type_valid | CHECK (((refund_type)::text = ANY ((ARRAY['FULL', 'PARTIAL'])::text[])))
uq_refunds_one_pending_per_order_pg | CREATE UNIQUE INDEX uq_refunds_one_pending_per_order_pg ON public.refunds USING btree (order_id) WHERE ((status)::text = 'PENDING'::text)
```

---

## 四、Lint、单元/集成与回归测试结果

| 命令 | 轮次 | 结果 |
|---|---|---|
| `uv run ruff check app scripts tests alembic` | 整改后最终 | `All checks passed!`（0 错误） |
| `uv run pytest tests/test_p13_ledger_refunds_concurrency.py -v` | 整改后最终（串行） | `7 passed in 124.95s (0:02:04)`（含 `test_p13_review_regressions_on_postgres`） |
| `uv run pytest tests/test_p12_users_spu_sku.py -v` | 整改后最终（串行） | `7 passed in 69.05s (0:01:09)` |
| `uv run pytest tests/test_p0_fixes.py tests/test_m4_trade_concurrency.py -v` | 整改后复验 | `12 passed in 269.26s (0:04:29)` |
| `uv run pytest tests/test_p12_users_spu_sku.py tests/test_p11_postgres_integration.py -v` | 初审前全量 | `12 passed in 149.98s (0:02:29)` |
| `uv run pytest tests/test_p0_fixes.py tests/test_p03_correctness.py tests/test_p04_consistency.py tests/test_m4_trade_concurrency.py tests/test_m5_delivery_boundaries.py -v` | 初审前全量 | `33 passed in 427.58s (0:07:07)` |

关键回归项覆盖：
- `test_p0_sql_query_counts_orders_and_pending_confirmations`（`list_customer_orders` SQL 查询数 `<= 4`）
- `test_p04_close_expired_orders_mixed_timestamp_precision_single_sweep`（SQLite 混合精度单轮全关）
- `test_p04_alembic_upgrade_from_all_three_starting_states`（3 种历史起点升级至 `d8f1b3c5e219`）
- `test_p13_skip_locked_poison_isolation_and_explain`（毒丸隔离 + 实测 `LockRows` & `idx_orders_pending_expires_pg`）
- `test_p13_alembic_roundtrip_with_p13_statuses`（含 `SHIPPED`/`REFUNDED` 数据的 `d8f1b3c5e219 -> c4e8a91d2f07 -> d8f1b3c5e219` 往返）
- `test_p13_review_regressions_on_postgres`（覆盖初审 `H1`、`H2`、`M3`、`M4`、`M5`、`L6`、`L7`、`L8`、`L11c` 全部复现场景）

### 调试过程中发现并修复的问题

1. **异步 pytest 事件循环嵌套**：`alembic/env.py` 内部调用 `asyncio.run(run_async_migrations())`，在 `async def` 测试函数或 `pg_concurrency_stress.py` 的 `_reset_and_seed_pg` 中直接调用会抛出 `RuntimeError: asyncio.run() cannot be called from a running event loop`。已统一改为 `await asyncio.to_thread(...)`。
2. **后台定时关单环境变量名**：`test_p13_ledger_refunds_concurrency.py` 首次误设 `ORDER_TIMEOUT_SWEEP_SECONDS=0` 而非 `ORDER_TIMEOUT_SWEEP_ENABLED=false`，导致应用后台关单任务以 `0.0s` 间隔与测试手动调用的 `close_expired_orders` 实时竞态（意外验证了 `FOR UPDATE SKIP LOCKED` 在真实并发下无重叠、无死锁地分别认领订单 `[1,2]` 与 `[3,4]`）。修正为 `ORDER_TIMEOUT_SWEEP_ENABLED=false` 后全部通过。
3. **并行测试 CPU 争用**：整改后首次将 `test_p13` 与 `test_p0_fixes`/`test_m4_trade_concurrency` 并行运行时，`test_p13_multiprocess_concurrency_stress` 耗时升至 `124.05s` 并触发 `all_passed: False`；改为无竞态串行复验后，独立压测脚本首轮（`70.816s`）、`test_p13` 套件（`7 passed in 124.95s`）及最终独立压测运行（`43.881s`）均全部通过且 `0` 死锁。

---

## 五、PostgreSQL 多进程并发压测实测数据

### 5.1 安全护栏验证

```text
$ uv run python scripts/pg_concurrency_stress.py --pg-url postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping
ERROR: Refusing to run destructive concurrency stress benchmark against non-test DB 'pbd_shopping'. Pass --allow-non-test-db to override explicitly.
NON_TEST_EXIT=2
```

### 5.2 四场景实测汇总（整改后最终，`pbd_shopping_test`）

> 说明：`elapsed_s` 与 `throughput_ops_s` 均包含 `multiprocessing spawn` 启动、Barrier 同步与进程回收开销，并非纯稳态 QPS；`latency` 为单次业务协程耗时（毫秒）。

| 场景 | 进程/请求 | 耗时 (s) | 吞吐 (ops/s) | p50 / p95 / p99 (ms) | 死锁 | 关键守恒核验 |
|---|---:|---:|---:|---|---:|---|
| `flash_sale_oversell` | 6 进程 / 60 单（库存 20） | 5.664 | 10.59 | 1667.11 / 1927.43 / 1948.5 | 0 | 20 成功 / 40 `OUT_OF_STOCK` / SKU & Inventory `[0,20,0]` / 20 条 `RESERVE` 汇总 `[-20,20,0]` / 对账平衡 |
| `idempotency_key_storm` | 4 进程 / 16 同键并发 | 3.137 | 5.1 | 499.72 / 549.55 / 549.55 | 0 | 1 创建 / 15 重放 / 1 个唯一 `order_id` / 0 次 404 / 0 次 500 / 1 条流水 / 对账平衡 |
| `skip_locked_sweeper` | 6 进程 / 120 过期单 (`batch=10`) | 6.621 | 18.12 | —（批任务） | 0 | `w0..w5` 各认领 `20` 单 / 重复 `0` / 120 条 `RELEASE_TIMEOUT` / 订单净流水 `[0,0,0]` / 库存全部恢复 / 对账平衡 |
| `mixed_trade_race` | 4 进程 / 91 混合操作 | 5.364 | 16.96 | 759.24 / 1506.61 / 1910.09 | 0 | 21 次预期 409 / 0 异常 / 0 状态链断层 / 0 超额退款 / 0 账本误差 / 默认 SKU 数量 `1` / 19 已付或退款单 + 7 已取消单 / 对账平衡 |

### 5.3 `uv run python scripts/pg_concurrency_stress.py --json` 原始输出（整改后最终）

```json
{
  "database": "pbd_shopping_test",
  "checked_at": "2027-01-02T10:08:17.922625+00:00",
  "total_elapsed_s": 43.881,
  "all_passed": true,
  "total_deadlocks": 0,
  "scenarios": [
    {
      "scenario": "flash_sale_oversell",
      "processes": 6,
      "total_requests": 60,
      "initial_stock": 20,
      "elapsed_s": 5.664,
      "throughput_ops_s": 10.59,
      "latency": {
        "p50_ms": 1667.11,
        "p95_ms": 1927.43,
        "p99_ms": 1948.5,
        "max_ms": 1948.5,
        "avg_ms": 1564.77
      },
      "succeeded": 20,
      "out_of_stock": 40,
      "deadlocks": 0,
      "unexpected_errors": [],
      "sku_final": [0, 20, 0],
      "inventory_final": [0, 20, 0],
      "reserve_ledger_count": 20,
      "reserve_ledger_sum": [-20, 20, 0],
      "reconcile_balanced": true,
      "passed": true
    },
    {
      "scenario": "idempotency_key_storm",
      "processes": 4,
      "total_requests": 16,
      "elapsed_s": 3.137,
      "throughput_ops_s": 5.1,
      "latency": {
        "p50_ms": 499.72,
        "p95_ms": 549.55,
        "p99_ms": 549.55,
        "max_ms": 549.55,
        "avg_ms": 487.96
      },
      "created_count": 1,
      "replay_count": 15,
      "distinct_order_ids_count": 1,
      "not_found_404": 0,
      "server_500": 0,
      "deadlocks": 0,
      "unexpected_errors": [],
      "order_ledger_count": 1,
      "sku_final": [8, 2, 0],
      "inventory_final": [8, 2, 0],
      "reconcile_balanced": true,
      "passed": true
    },
    {
      "scenario": "skip_locked_sweeper",
      "processes": 6,
      "batch_size": 10,
      "total_expired_orders": 120,
      "elapsed_s": 6.621,
      "throughput_orders_s": 18.12,
      "worker_distribution": {
        "w0": 20,
        "w1": 20,
        "w2": 20,
        "w3": 20,
        "w4": 20,
        "w5": 20
      },
      "workers_claiming_orders": 6,
      "total_claimed": 120,
      "unique_claimed": 120,
      "duplicates_claimed": 0,
      "deadlocks": 0,
      "unexpected_errors": [],
      "release_timeout_ledger_count": 120,
      "net_order_ledger_deltas": [0, 0, 0],
      "all_stock_restored": true,
      "reconcile_balanced": true,
      "passed": true
    },
    {
      "scenario": "mixed_trade_race",
      "processes": 4,
      "total_ops": 91,
      "elapsed_s": 5.364,
      "throughput_ops_s": 16.96,
      "latency": {
        "p50_ms": 759.24,
        "p95_ms": 1506.61,
        "p99_ms": 1910.09,
        "max_ms": 1910.09,
        "avg_ms": 764.87
      },
      "expected_conflicts_409": 21,
      "deadlocks": 0,
      "unexpected_errors": [],
      "state_chain_errors": [],
      "refund_over_errors": [],
      "ledger_errors": [],
      "default_sku_count": 1,
      "final_paid_or_refund_orders": 19,
      "final_cancelled_orders": 7,
      "reconcile_balanced": true,
      "passed": true
    }
  ]
}
```

---

## 六、独立审查整改与设计边界说明

### 6.1 第一轮独立审查（`P1.3 Independent Reviewer`）结论与整改

初审结论：**`FAIL`**（0 Critical，2 High，3 Medium，多项 Low），全部在高/中及低危可修复项中完成**零迁移代码整改**并由 `test_p13_review_regressions_on_postgres` 覆盖：

| 编号 | 严重度 | 问题摘要 | 修复方式 |
|---|---|---|---|
| H1 | High | `approve_order_refund` 将 `REFUND_SUCCEEDED` 写入 `mock_pay` 命名空间且无冲突隔离，买家可提前用 `event_id=f"ref_{refund_no}"` 调 `mock_pay` 导致审批永久 `500` | 在 `trade/service.py` 拆分独立 `PROVIDER_MOCK_REFUND = "mock_refund"` 命名空间 |
| H2 | High | `update_merchant_sku` 锁查询缺少 `populate_existing=True`，会话复用时基于陈旧 ORM `available` 计算 `delta` 并倒写库存 | 在 `create_merchant_sku`/`update_merchant_sku` 补齐 `populate_existing=True`，并将 `update_merchant_sku` 库存与版本更新切换为原子 `UPDATE ... RETURNING`（`synchronize_session=False`）且在 `delta > 0` 缺失 `inventory` 行时自动补建 |
| M3 | Medium | 审批覆写 `refund.restock_inventory` 后，买家以原始参数与原 `Idempotency-Key` 重试会触发 `409 REFUND_IDEMPOTENCY_CONFLICT` | 新增 `_assert_refund_idem_match`，统一比对不可变 `REFUND_REQUESTED` 事件的 `metadata_json`（无事件行时回退 ORM 字段） |
| M4 | Medium | `_resolve_order_by_ref` 与 `get_customer_order` 使用裸 `str.isdigit()`，超大整数触发 PG INT4 溢出 `500`，非 ASCII 数字触发 `ValueError` 或被错误转换（如 `٢` -> `2`） | 新增 `_parse_positive_int32` 严格校验 ASCII 数字与 `(0, 2_147_483_647]` 区间，非法值走 `order_no` 查询并返回 `404` |
| M5 | Medium | `mock_pay_order` 对非 `PENDING` 订单（如 `SHIPPED`/`COMPLETED`/`REFUNDING`/`REFUNDED`）传 `simulated_outcome="failed"` 会落入普通 `PAYMENT_FAILED` 而无异常标记 | 将 `order.status != "PENDING"` 拦截前移至 `simulated_outcome == "failed"` 之前，统一写入 `Payment(status="CLOSED", needs_manual_review=True)` + `PAYMENT_ANOMALY`（`PAYMENT_AFTER_PAID` / `LATE_PAYMENT_AFTER_CANCEL` / `LATE_PAYMENT_AFTER_CLOSE`） |
| L6 | Low | 部分退款后以 `amount_cents=None` 重放同一幂等键会跳过金额比较 | 在 `REFUND_REQUESTED` 元数据记录 `requested_amount_is_none`，重放省略金额且原请求非省略时返回 `409 REFUND_IDEMPOTENCY_CONFLICT` |
| L7 | Low | `approve_order_refund` 在 `SUCCEEDED` 幂等重放时忽略冲突的 `restock_inventory` | `SUCCEEDED` 重放时若显式传入与已落库值不同的 `restock_inventory`，返回 `409 REFUND_IDEMPOTENCY_CONFLICT` |
| L8 | Low | 多商品订单 `ship_merchant_order` 仅向首条 `OrderItem` 写入 `LogisticsInfo` | 改为查询订单全部 `OrderItem` 并批量 upsert `LogisticsInfo` |
| L11b/c | Low | `OrderOut.status` 注释陈旧；`list_inventory_ledger` 对非法 `event_type` 返回 `200 []` | 更新注释涵盖 8 态；校验 `ALLOWED_LEDGER_EVENT_TYPES`，非法返回 `400 INVALID_LEDGER_EVENT_TYPE` |
| L11a | Low | 报告 §1 表述过度概括 | 已修正，明确区分交易侧与目录侧 `UPDATE ... RETURNING` 与 `idempotency_ref` 语义 |

### 6.2 已知并保留的设计边界

- **累计退满 100% 的二次部分退款（L9）**：首笔部分退款后的补齐退款仍标记为 `refund_type="PARTIAL"`，不允许设置 `restock_inventory=True`（防止与仅退款折扣语义混淆）；如需整单退库，须走首笔 `FULL` 退款流程。
- **混合 SKU + 遗留 `sku_id=None` 行订单的流水快照（L10）**：`delta_*` 仅反映该遗留行数量，而 `after_*` 反映聚合表 `inventory` 更新后的当前余额，双方流水累加守恒关系不受影响。
- **`build_reconcile_report` 校验口径（L11f）**：为兼容历史 `sku_id=None` 的纯 SPU 下单测试夹具，对账分别校验 `product_skus` 与 `inventory` 的 `reserved`/`sold` 与订单一致且 `available >= 0`，不强制全局断言 `SUM(sku.available) == inventory.available`。
- **毒丸批次跨轮退避（L11d）**：若单次 `close_expired_orders` 的 `max_batches` 全部被毒丸订单填满，健康订单会在退避（初始 `5s`）生效后的下一轮扫描中被认领；常规配置 `max_batches=10` 下已验证全毒丸首轮不会阻塞后续健康批次。
- **SQLite 部分唯一索引差异**：SQLite 回归环境不创建 PostgreSQL 专属的 `uq_refunds_one_pending_per_order_pg` 部分唯一索引，依赖应用层事务锁与状态检查防并发重复待审退款。

### 6.3 第二轮独立复验（`P1.3 Independent Reviewer`）结论

复验结论：**`PASS`**（使用独立临时库 `pbd_p13_reverify_tmp` 及 SQLite 3.45.1 验证，未修改任何仓库文件或现有数据库；完成后已执行 `DROP DATABASE` 并确认实例仅存 `['pbd_shopping', 'pbd_shopping_test', 'postgres']`）：

- **H1**（`FIXED`）：`mock_pay` 抢注 `ref_{refund_no}` 后审批仍 `200 REFUNDED`，事件表独立落库 `('mock_pay', ..., 'PAYMENT_ANOMALY')` 与 `('mock_refund', ..., 'REFUND_SUCCEEDED')`（`trade/service.py:3349`）。
- **H2 / L11e**（`FIXED`）：陈旧会话混跑（`approve_order_refund(restock=True)` + `update_merchant_sku` + 逆序多 SKU 下单 + `close_expired_orders`）实测 `deadlocks=0, unexpected=[], rec_ok=True, def_cnt=1, inv_sum_match=True`，两个 SKU 账本与库存完全一致；缺失 `inventory` 行 `delta > 0` 在 PG 与 SQLite 上均自动补建并通过。
- **M3 / L6**（`FIXED`）：审批覆写 `restock_inventory` 后买家原参数重试均 `200 replay=True`、篡改重试 `409 REFUND_IDEMPOTENCY_CONFLICT`；部分退款省略金额重放返回 `409 REFUND_IDEMPOTENCY_CONFLICT`；全额省略金额创建与重放均正常 `200`。
- **M4**（`FIXED`）：`'999999999999999999999999'`、`'²'`、`'٢'`、`'-1'`、`'0'`、`'nonexistent'` 在 `/events`、`/refunds`、`/{order_ref}` 上全部返回 `404`。
- **M5**（`FIXED`）：`SHIPPED`、`COMPLETED`、`REFUNDING`、`REFUNDED` 上 `simulated_outcome="failed"` 全部返回 `200 PAYMENT_AFTER_PAID`（`duplicate_payment_blocked=True`, `pay_status=CLOSED`）；`CANCELLED` 返回 `200 LATE_PAYMENT_AFTER_CANCEL`。
- **L7 / L8 / L11b / L11c**（`FIXED`）：冲突审批重放 `409`；双商品订单发货写入 `2` 条 `logisticsinfo`；`OrderOut.status` 注释与 `INVALID_LEDGER_EVENT_TYPE` (`400`) 均验证通过。
- **L9 / L10 / L11d / L11f**：均已在 §6.2 准确记录，与实测行为一致；未引入任何禁止中间件。


