# P1.1 实施与实测报告：PostgreSQL 16 + pgvector + asyncpg + Docker Compose + Alembic

> 分支：`v2-pg`（基于已合并 `feature/p0-optimization` 的 `main` @ `74629a2f`，SQLite 稳定基线 Tag：`v1-sqlite-p0`）  
> Alembic Head：`b7c9e2f4a108`（`down_revision = a25e7f1c4d36`）  
> 架构约束：未引入 RabbitMQ / Kafka / Elasticsearch / Qdrant / Celery / 微服务。

## 一、基线收口（P0.4 独立复验 → 合并 → Tag）

- `feature/p0-optimization` (`726e1e85`, Head `a25e7f1c4d36`) 独立复验结论：**通过（0 Critical / 0 High / 1 Medium / 6 Low）**。
  - Ruff 全通过；`tests/test_p04_consistency.py` 10 项通过；全量 SQLite 测试 `71 passed, 4 skipped in 397.57s`。
  - 前端 Lint `No lint errors found!`；生产构建 `Build complete.`（Hash `9b4ef250f7f8eec5`）。
  - 真实浏览器结算联调（`demo_buyer`）：完成登录 → 加购确认 → 结算预览 → 提交订单（前端触发超时后经「按原单核实」幂等恢复）→ 模拟支付成功（`PENDING` → `PAID`，订单号 `ORD202612300835205905E7B9`），只读核查 SQLite `idempotency_key.request_payload_json` 确认浏览器真实透传 `Idempotency-Key`（`ord_1798619719975_f4ipiuzs`）及 32 位 `item_token`（`0f578216fb7a8510ca3df864118fc290`），库存守恒 `available=24, reserved=0, sold=1`，对账报告 `all_inventory_balanced=true`。
- 已通过 `--no-ff` 合并至 `main`（`74629a2f`），创建并推送注解标签 `v1-sqlite-p0`，随后从 `main` 切出 `v2-pg`。
- P0.4 复验遗留的 1 项 Medium 边界问题（跨进程并发 + `CartItemID` 复用导致 `use_expected_items=True` 返回假 `409 CHECKOUT_ITEM_MISMATCH`）与 1 项 Low ORM 问题（`CartItem.item_token` 硬编码 SQLite `randomblob` 默认值、`Quantity` 未加双引号）均已在 `v2-pg` P1.1 中一并修复并纳入 PG 回归测试。

## 二、基础设施与依赖变更

- **Docker Compose**（根目录 [docker-compose.yml](file:///home/antigravity/Mureromi/PBDShopping/docker-compose.yml) + [deploy/postgres/init.sql](file:///home/antigravity/Mureromi/PBDShopping/deploy/postgres/init.sql)）：
  - `postgres`：`pgvector/pgvector:pg16`（容器 `pbd_v2_postgres`，实测 `PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1)`、`vector 1.0.0`、`pgcrypto 1.3`，健康检查通过，端口 `127.0.0.1:5432`）。
  - `redis`：`redis:7-alpine`（容器 `pbd_v2_redis`，预留给 P2.3，P1.1 未启动）。
- **Python 依赖**（[backend-python/pyproject.toml](file:///home/antigravity/Mureromi/PBDShopping/backend-python/pyproject.toml)）：
  - 新增主依赖：`asyncpg==0.32.0`、`pgvector==0.5.1`。
  - 移除未使用的可选依赖：`qdrant-client` 及其传递依赖（`grpcio`、`h2`、`protobuf` 等）。
- **环境变量示例**：[backend-python/.env.example](file:///home/antigravity/Mureromi/PBDShopping/backend-python/.env.example) 已补充 PostgreSQL 16 `DATABASE_URL`、连接池（`DB_POOL_SIZE=20`、`DB_MAX_OVERFLOW=30`、`DB_POOL_TIMEOUT=30`、`DB_POOL_RECYCLE=1800`）与 `DB_STATEMENT_TIMEOUT_MS=15000` 说明；留空时仍回退 SQLite 供单元测试与离线演示使用。

## 三、核心数据库、Alembic 与跨方言加固

1. **配置与引擎**（`app/core/config.py`、`app/core/database.py`、`app/main.py`）：
   - 新增 `is_postgres`、`db_dialect` 与 `postgresql+asyncpg://` → `postgresql://` 的 `sync_database_url` 转换；`/health` 版本号动态输出 `2.0.0-p1.1-{dialect}`；`/ready` 在 PostgreSQL 下校验 `pgvector` 扩展是否安装并返回 `postgres_version` / `pgvector_version` / `migration_version`。
   - **实测兼容性发现**：`pgvector.sqlalchemy.VECTOR` 的 `bind_processor` 默认输出文本向量字符串（如 `"[1.0,0.0,0.0]"`），若在 SQLAlchemy 的 `asyncpg` 连接上同时注册 `pgvector.asyncpg.register_vector`，会触发 `DataError: expected list or ndarray`。因此 SQLAlchemy 引擎不挂 `register_vector` 监听器，而原生 `asyncpg` 调用方仍可按需调用 `register_vector`（两类用法均已通过 PG 16 实测）。
2. **ORM 与 Alembic 迁移**：
   - 修复 `CartItem` 的 `CHECK` 约束标识符引号（`"Quantity" > 0`，同步修复 `b638d11520a6` 及导入排序）；移除 `CartItem.item_token` 上仅适用于 SQLite 的 `randomblob` `server_default`。
   - 新增前向迁移 `b7c9e2f4a108_p11_postgres_pgvector_baseline.py`：在 PostgreSQL 上幂等执行 `CREATE EXTENSION IF NOT EXISTS vector` / `pgcrypto`（确保裸库无 `init.sql` 也可自举），创建部分索引 `idx_orders_pending_expires_pg`（`ON orders ("ExpiresAt", "OrderID") WHERE "Status" = 'PENDING'`）；在所有方言幂等创建复合索引 `idx_product_active_cat_price`（`ON product ("IsActive", "CategoryID", "Price")`）。
3. **交易、购物车、种子与校验**：
   - `app/modules/trade/service.py`：引入 `_maybe_sqlite_write_lock(db)`，仅在 SQLite 下加进程内 `asyncio.Lock`，PostgreSQL 完全依赖 MVCC 与行锁并发；修复 P0.4 Edge Case #1（Step 3 `CHECKOUT_ITEM_MISMATCH` 前先 `rollback()` 并调用 `_try_replay_idem_after_rollback()`）；`live_prod_stmt` 按 `product_id` 升序加 `FOR SHARE`（`with_for_update(read=True)`）；`OrderNo` 冲突识别补充 `orders_orderno_key`；对账 SQL 全部混合大小写列名加双引号并 `CAST(a.product_id AS TEXT)`，PostgreSQL 下使用独立 `REPEATABLE READ READ ONLY` 事务快照执行对账读取。
   - `app/modules/cart/service.py`：引入 `_maybe_sqlite_confirm_lock(db)`；PostgreSQL 并发加购合并使用 `FOR UPDATE` 与 savepoint 捕获唯一键冲突重试合并。
   - `scripts/seed_data.py`：在显式主键导入后新增 `_sync_postgres_sequences()`，同步 7 张含自增主键表的 PostgreSQL 序列。
   - `scripts/verify_schema.py`：`EXPECTED_REVISION` 更新为 `b7c9e2f4a108`，新增 `verify_postgres_db()` 与 `--pg` 参数（校验 PG 主版本 >= 16、`pgvector` 安装与 `::vector` 转换、21 张表、种子数量、唯一/部分/复合索引、冗余索引缺失及序列同步）。

## 四、实测验证数据

### 4.1 静态检查与自动化测试
- **Ruff**：`uv run ruff check app scripts tests alembic` → **`All checks passed!`**
- **P1.1 PG 16 专项测试**：`uv run pytest tests/test_p11_postgres_integration.py -v` → **`5 passed in 28.62s`**
  - `test_p11_alembic_full_upgrade_downgrade_roundtrip_on_postgres`：裸 `public` schema 自举 `upgrade head` → `downgrade base` → `upgrade head` 全通过。
  - `test_p11_pgvector_extension_and_asyncpg_codec`：校验 `vector >= 0.5`，SQLAlchemy `Vector(3)` `<=>` 余弦距离与原生 `asyncpg` + `register_vector` 均通过。
  - `test_p11_seed_idempotent_and_sequence_sync`：双次 seed 幂等，新增无显式主键 `Customer` 自动分配 `customer_id > 2`。
  - `test_p11_health_ready_and_verify_schema_on_postgres`：`/health`、`/ready` 与 `verify_postgres_db()` 全通过。
  - `test_p11_end_to_end_trade_concurrent_idempotency_and_reconcile_on_postgres`：目录、搜索、加购确认、**无 Python 锁下 10 并发同 `Idempotency-Key` 下单**（1 笔新建 `idempotent_replay=False` + 9 笔 `200 idempotent_replay=True`，无 `404`/`500`，库存仅预占 1 次为 `(18, 2, 0)`；先导运行日志实测该 10 路并发 HTTP 请求耗时 `325.5ms`–`349.41ms`）、**Edge Case #1 回归**（并发提交 + 行 ID 复用 + 新 `item_token` 正确回放 `200` 且保留新加购行）、模拟支付 `/pay/mock`（`PAID`）、取消释放库存、超时关单与 `EXPLAIN` 部分索引检查、`SHOW transaction_isolation = repeatable read` + `SHOW transaction_read_only = on` 与 `build_reconcile_report` 平衡断言全通过。
- **全量回归测试（SQLite + PG 16）**：`uv run pytest -v` → **`76 passed, 4 skipped in 554.01s (0:09:14)`**（4 项跳过均为历史 MySQL 用例，零失败）。

### 4.2 开发库 `pbd_shopping` 校验与 `EXPLAIN`
`uv run python scripts/verify_schema.py --pg postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping --json`（退出码 `0`）：
- `server_major_version`: `16`（`PostgreSQL 16.16`），`pgvector_version`: `1.0.0`，`pgvector_cast_ok`: `true`
- `revision`: `b7c9e2f4a108`，`tables_count`: `21`
- `counts`: `productcategory=10, product=200, inventory=200, merchant=3, customer=2, policy_chunk=4`（种子另含 `images=171, specs=267, zero_stock_products=20, missing_image_products=29`）
- `orders_order_no_unique_indexes`: `["uq_orders_order_no"]`，`cartitem_item_token_unique_indexes`: `["ix_cartitem_item_token"]`
- `idx_orders_customer_order_id_present`: `false`，`idx_orders_pending_expires_pg_present`: `true`，`idx_product_active_cat_price_present`: `true`
- `sequences`（7 张含序列的种子表全部 `synced: true`）：`admin.AdminID=1`、`merchant.MerchantID=3`、`customer.CustomerID=2`、`productcategory.CategoryID=109243029`、`product.ProductID=1189`、`productimage.ProductImageID=171`、`product_spec.spec_id=267`

`psql` 实测执行计划（`BEGIN; SET LOCAL enable_seqscan = off; ...; ROLLBACK;`）：
```sql
EXPLAIN SELECT "OrderID" FROM orders
WHERE "Status" = 'PENDING' AND "ExpiresAt" <= NOW()
ORDER BY "ExpiresAt" ASC, "OrderID" ASC LIMIT 100;
```
```text
Limit  (cost=0.13..8.14 rows=1 width=12)
  ->  Index Only Scan using idx_orders_pending_expires_pg on orders  (cost=0.13..8.14 rows=1 width=12)
        Index Cond: ("ExpiresAt" <= now())
```
```sql
-- autoanalyze 完成后（reltuples=200，类目 1005000 含 22 条上架商品）：
EXPLAIN SELECT "ProductID", "Price" FROM product
WHERE "IsActive" = true AND "CategoryID" = 1005000
ORDER BY "Price" ASC LIMIT 1;
```
```text
Limit  (cost=0.14..0.93 rows=1 width=8)
  ->  Index Scan using idx_product_active_cat_price on product  (cost=0.14..17.33 rows=22 width=8)
```
> 注：不含 `LIMIT` / 价格区间时规划器倾向走 `Bitmap Index Scan on "ix_product_CategoryID"`；含价格区间（如 `Price BETWEEN 1000 AND 10000`）时走 `Bitmap Index Scan on idx_product_active_cat_price`。

### 4.3 P1.1 独立复验与整改
- 独立审查子代理核验结果：**PASS（0 Critical / 0 High / 1 Medium / 7 Low）**（复跑 `ruff` 全通过、PG 专项 `5 passed in 25.49s`、全量 `76 passed, 4 skipped in 509.23s`、裸库 `pbd_p11_review_tmp` 完整 `upgrade head → downgrade base → upgrade head` 通过）。
- 已当场修复 1 项 Medium 与 2 项 Low：
  1. `app/modules/cart/service.py`：`confirm_cart_addition` 的 `except IntegrityError` 改为严格匹配 `idx_cart_product` / `cartitem.customerid` 唯一键冲突后才执行合并重试，其余完整性错误原样上抛。
  2. `scripts/verify_schema.py`：`PG_SEQUENCE_CHECKS` 补齐 `productimage.ProductImageID` 与 `product_spec.spec_id`（共 7 张表）。
  3. `app/main.py`：`/ready` 503 文案改为兼容 `pgvector`/外键检查的表述。

## 五、已知边界与后续阶段衔接

- 当前演示与测试库仍使用合成数据（200 商品）与 P0 表结构；P1.2 将落地统一用户/角色/地址/商家与 SPU/SKU（`JSONB` 规格组合）规范化。
- 本阶段 `docker-compose.yml` 已预留 Redis 7 服务定义，尚未启动接入（按路线于 P2.3 接入限流、Token 吊销与热点缓存）。
- `pgvector` HNSW 索引与 BGE-small-zh (ONNX Runtime) 检索将于 P2.1 引入。
