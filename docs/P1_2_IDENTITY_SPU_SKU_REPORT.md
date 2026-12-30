# P1.2 实施与实测报告：统一用户/角色/地址/商家体系与商品 SPU/SKU（JSONB）规范化

> 分支：`v2-pg`（基于 P1.1 提交 `b90e3e0e`）  
> Alembic Head：`c4e8a91d2f07`（`down_revision = b7c9e2f4a108`）  
> 架构约束：未引入 RabbitMQ / Kafka / Elasticsearch / Qdrant / Celery / 微服务；`main` 与 `v1-sqlite-p0` 基线未改动。

## 一、数据模型与 Alembic 迁移（`c4e8a91d2f07`）

### 1.1 新增 5 张规范化表
- `users`：统一账号主体（`user_id`、`username`、`password_hash`、`display_name`、`email`、`phone`、`avatar_url`、`status IN ('ACTIVE','DISABLED','LOCKED')`），保留 `legacy_customer_id` / `legacy_merchant_id` / `legacy_admin_id` 唯一外键映射以平滑兼容既有表与 JWT 声明。
- `user_roles`：多角色 RBAC 关联表（`role_code IN ('customer','merchant','admin')`，`UNIQUE(user_id, role_code)`）。
- `user_addresses`：结构化收货地址簿（PostgreSQL 下建立部分唯一索引 `uq_user_addresses_one_default_pg ON user_addresses (user_id) WHERE is_default = true`）。
- `merchant_profiles`：商家店铺档案表（`merchant_id` PK/FK、`owner_user_id` UNIQUE/FK、`store_name`、`store_slug`、`status IN ('PENDING','ACTIVE','SUSPENDED')`、`rating BETWEEN 0 AND 5`）。
- `product_skus`：SKU 规格表（`spec_combination` 在 PostgreSQL 上为原生 `JSONB`，SQLite 回退 `JSON`；`spec_fingerprint` 為按键排序标准化后的 SHA-256 指纹，`UNIQUE(product_id, spec_fingerprint)`；金额使用整型分 `price_cents >= 0`；独立 `available` / `reserved` / `sold` 非负库存列与乐观 `version`）。PostgreSQL 下新增：
  - `idx_product_skus_spec_gin`（`USING gin (spec_combination jsonb_path_ops)`）支持 `@>` 规格包含查询；
  - `uq_product_skus_one_default_pg`（`ON product_skus (product_id) WHERE is_default = true`）。

### 1.2 现有表向后兼容扩展与历史回填
- `product`（SPU 视角）：新增 `spu_code`（UNIQUE）、`brand`（索引）、`spec_dimensions`（`JSONB`/`JSON`）。
- `cartitem`：新增 `sku_id`（可空 FK）、`cart_sku_key`（`NOT NULL DEFAULT 0`）；唯一约束从 `idx_cart_product(CustomerID, ProductID)` 替换为 `uq_cart_customer_product_sku(CustomerID, ProductID, cart_sku_key)`，允许同一商品不同 SKU 同时入车；`downgrade()` 先去重同 `(CustomerID, ProductID)` 多 SKU 行再恢复 `idx_cart_product`。
- `cart_confirmation`、`orderitem`、`orders`：分别新增 `sku_id`、`sku_id + sku_spec_snapshot`、`shipping_address_id + shipping_address_snapshot`。
- **历史数据自动回填**：迁移内幂等将既有 `customer`/`merchant`/`admin` 写入 `users` + `user_roles` + `merchant_profiles`，为每个存量 `product` 生成 `SPU-{id:06d}` 与默认 SKU `SKU-{id:06d}-DEF`（严格同步 `price_cents`、`available`、`reserved`、`sold`），并在 PostgreSQL 上同步新增表的序列。
- **种子增强**（`scripts/seed_data.py`）：新增 `sync_p12_v2_data_if_needed()`，为演示买家创建 3 条默认地址（买家 A 2 条、买家 B 1 条），并为 5 个锚点商品（`101`/`104`/`105`/`301`/`401`）配置 11 条多 SKU 变体（共 206 个 SKU，`SUM(product_skus.available) == inventory.available` 严格守恒）；`_PG_SERIAL_TABLES` 扩展至 11 张表。

## 二、核心接口与并发安全设计

### 2.1 新增/增强 API 端点
- **认证与 RBAC**：`POST /api/v1/auth/register`（同时创建 `customer` + `users` + `user_roles`）、`POST /api/v1/auth/login`（优先查 `users` + `user_roles`，支持 `ACCOUNT_DISABLED` 403 与多角色显式选择，保留遗留表兜底）；`GET /api/v1/admin/users`、`POST /api/v1/admin/users/{user_id}/roles`、`PATCH /api/v1/admin/users/{user_id}/status`。
- **地址与商家**：`GET/POST/PUT/DELETE /api/v1/users/me/addresses*`、`POST /api/v1/users/me/addresses/{id}/default`；`GET /api/v1/merchants`、`GET /api/v1/merchants/{id}`、`PUT /api/v1/merchants/me/profile`（同步更新 `merchant_profiles` 与遗留 `merchant`）。
- **SPU/SKU 与 JSONB 检索**：`GET /api/v1/catalog/products/{id}/skus`、`GET /api/v1/catalog/skus/{id}`、`POST /api/v1/catalog/skus/search-by-specs`（PostgreSQL 使用原生 `@>` 运算符 + `JSONB` 参数绑定；SQLite 回退 Python 精确匹配）；`POST /api/v1/merchant/products/{id}/skus`、`PUT /api/v1/merchant/skus/{id}`（含增量同步 `inventory.available` 与默认 SKU 价格同步至 `product.Price`）。
- **购物车与交易**：`cart/service.py`（预览/确认/待确认列表/修改数量全链路支持 `sku_id` 与 `cart_sku_key` 隔离）；`trade/service.py`（下单支持可选 `shipping_address_id` 并持久化不可变 `shipping_address_snapshot` 与 `sku_spec_snapshot`；幂等信封仅在显式提供 `sku_id` 或 `shipping_address_id` 时追加键，保持历史请求哈希兼容）。

### 2.2 死锁规避与关键缺陷修复（开发与自测期间发现）
1. **全局锁序统一**：PostgreSQL 上商家写 SKU（`create_merchant_sku` / `update_merchant_sku`）严格按 `Product → ProductSku → Inventory` 加排他锁；下单（`create_order_from_cart`）对 `Product` 与 `UserAddress` 加 `FOR SHARE`，对 `ProductSku` 按 `sku_id ASC` 直接加排他 `FOR UPDATE`（避免 `FOR SHARE → UPDATE` 锁升级死锁），随后按 `sku_id ASC` 扣减 `product_skus`、按 `product_id ASC` 扣减 `inventory`；取消与支付成交同样按 `sku_id ASC` → `product_id ASC` 更新。
2. **默认地址并发序列化**：`users/service.py` 在 PostgreSQL 上执行地址增改删/设默认前先对 `users.user_id` 加 `FOR UPDATE`，防止并发切换默认地址触发部分唯一索引冲突。
3. **修复 `update_user_role` 角色刷新脏读**：因会话采用 `expire_on_commit=False`，提交后重查 `User.roles` 补充 `execution_options(populate_existing=True)`。
4. **修复 SQLAlchemy `with_variant(JSONB(), "postgresql")` 编译漏洞**：实测 `ProductSku.spec_combination.contains(cleaned_specs)` 在 PostgreSQL 上被编译成 `LIKE '%' || $1::JSONB || '%'` 并报 `DataError` 且产生 `SADeprecationWarning`；已改为原生 `.op("@>")(bindparam("spec_filter", value=cleaned_specs, type_=JSONB()))`，无告警且直接适配 `idx_product_skus_spec_gin` GIN 索引。
5. **修复 `users/router.py` 缺失 `update_user_address` 导入**与 `list_pending_confirmations` 缺少 SKU 级库存/数量映射的问题。

## 三、实测验证数据（零虚构）

### 3.1 静态检查与自动化测试
- **Ruff**：`uv run ruff check app scripts tests alembic` → **`All checks passed!`**
- **P1.2 PostgreSQL 16 专项测试**（`task-535`）：`uv run pytest tests/test_p12_users_spu_sku.py -v` → **`6 passed in 122.40s (0:02:02)`**（零告警）：
  - `test_p12_auth_register_multirole_rbac_and_disable`：注册/重复 409/管理员授权多角色与双角色登录/禁止吊销最后角色 `400 CANNOT_REVOKE_LAST_ROLE`/禁用账号 `403 ACCOUNT_DISABLED` 与恢复。
  - `test_p12_addresses_isolation_and_pg_partial_unique_index`：首址自动默认、默认切换、删默认自动顺延、跨用户 `403`、PG 部分唯一索引 `uq_user_addresses_one_default_pg` 实测抛出 `IntegrityError`。
  - `test_p12_merchant_directory_and_profile_sync`：公开目录与详情、买家 `403`、商家档案修改同步遗留 `merchant` 表。
  - `test_p12_spu_sku_jsonb_conservation_and_gin_explain`：200 商品共 206 SKU 全量库存守恒、新增 SKU 增量守恒、键序无关重复规格 `409 DUPLICATE_SKU_SPEC`、跨商家 `403`、默认 SKU 提升同步 `product.Price`、PG `uq_product_skus_one_default_pg` 实测抛出 `IntegrityError`、`@>` 查询精确命中及 `EXPLAIN` 验证 `idx_product_skus_spec_gin`。
  - `test_p12_multisku_cart_checkout_snapshots_and_concurrent_sku`：同商品 2 个 SKU 同时入车（`cart_sku_key` 隔离）、待确认列表 SKU 库存准确、跨用户地址 `403`、修改地址与 SKU 后历史订单 `shipping_address_snapshot`/`sku_spec_snapshot`/`unit_price_cents` 保持不可变、支付与取消双重守恒与对账 `all_inventory_balanced=True`、**4 买家并发抢购 stock=2 限量 SKU 返回 `[200, 200, 409, 409]`**（`OUT_OF_STOCK`，无死锁/500，终态 `(0, 2, 0)`）。
  - `test_p12_seeded_alembic_upgrade_downgrade_on_postgres`：PG 16 上从 `b7c9e2f4a108` 带存量数据前向升级至 `c4e8a91d2f07`（校验回填 `users=3, user_roles=3, merchant_profiles=1, spu_code=SPU-000500, default SKU=(8800,12,3,5,True), cart_sku_key=0`），再回滚至 `b7c9e2f4a108` 并重升至 `head` 全通过。
- **全量回归说明（`task-521`，共收集 86 项）**：单条 `uv run pytest -v` 在 600s 命令超时前已完成前 82 项（**78 passed, 4 MySQL skipped, 0 failed**，覆盖全部 71 项 SQLite 测试含 `test_p04_alembic_upgrade_from_all_three_starting_states` 三态升级回滚与全部 5 项 P1.1 PG 测试，停在 `test_p12_merchant_directory_and_profile_sync`）；随后独立重跑完整 `test_p12_users_spu_sku.py` **`6 passed in 122.40s`**。合计 **82/82 可运行用例全部通过（4 项历史 MySQL 用例跳过，0 失败）**。注：后续如需单次全量 CI 跑完，需拆分或放宽单命令超时至 >= 15 分钟。

### 3.2 开发库 `pbd_shopping` 升级、校验与 JSONB `EXPLAIN`
- `alembic upgrade head`：`b7c9e2f4a108 -> c4e8a91d2f07` 退出码 `0`。
- `sync_p12_v2_data_if_needed()`：`{"users_created": 0, "addresses_created": 3, "skus_created": 11, "spus_updated": 0}`。
- `uv run python scripts/verify_schema.py --pg postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping --json`（退出码 `0`）：
  - `postgres_version`: `PostgreSQL 16.16`，`pgvector_version`: `1.0.0`，`revision`: `c4e8a91d2f07`，`tables_count`: `26`
  - `counts`: `productcategory=10, product=200, inventory=200, merchant=3, merchant_profiles=3, customer=2, users=6, user_roles=6, product_skus=206, policy_chunk=4`
  - 索引标志：`idx_product_skus_spec_gin_present=true`、`uq_user_addresses_one_default_pg_present=true`、`uq_product_skus_one_default_pg_present=true`、`idx_orders_pending_expires_pg_present=true`、`idx_product_active_cat_price_present=true`、`idx_orders_customer_order_id_present=false`
  - **11 张含序列的表全部 `synced: true`**（含 `users=6`、`user_roles=6`、`user_addresses=3`、`product_skus=211`）。
- **实测 PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)`**（`ANALYZE product_skus` 后，共 206 行）：
  ```sql
  SELECT sku_id, sku_code, price_cents FROM product_skus
  WHERE spec_combination @> '{"颜色":"曜石黑","容量":"500mL"}'::jsonb;
  ```
  - 默认规划器（206 行 / 7 个数据页，优化器正确选择顺序扫描）：
    ```text
    Seq Scan on product_skus  (cost=0.00..9.57 rows=1 width=23) (actual time=0.087..0.090 rows=1 loops=1)
      Filter: (spec_combination @> '{"容量": "500mL", "颜色": "曜石黑"}'::jsonb)
      Rows Removed by Filter: 205
      Buffers: shared hit=7
    Planning Time: 0.325 ms | Execution Time: 0.207 ms
    ```
  - `SET LOCAL enable_seqscan = off`（验证 `jsonb_path_ops` GIN 索引可直接服务 `@>` 查询）：
    ```text
    Bitmap Heap Scan on product_skus  (cost=17.14..21.15 rows=1 width=23) (actual time=0.025..0.026 rows=1 loops=1)
      Recheck Cond: (spec_combination @> '{"容量": "500mL", "颜色": "曜石黑"}'::jsonb)
      Heap Blocks: exact=1
      Buffers: shared hit=5
      ->  Bitmap Index Scan on idx_product_skus_spec_gin  (cost=0.00..17.14 rows=1 width=0) (actual time=0.015..0.016 rows=1 loops=1)
            Index Cond: (spec_combination @> '{"容量": "500mL", "颜色": "曜石黑"}'::jsonb)
            Buffers: shared hit=4
    Planning Time: 0.105 ms | Execution Time: 0.048 ms
    ```

## 四、独立审查与整改复验

- **首轮独立审查**（`46fba365959658aa3eda91f89a46c1f1`）：判定 **FAIL（3 High / 4 Medium / 6 Low）**，在临时 PostgreSQL 16 库 `pbd_p12_review_tmp` 中复现了以下问题并逐项完成整改：
  1. **H1（已修复）**：`DELETE /api/v1/users/me/addresses/{id}` 在存在引用订单时报 500 `ForeignKeyViolationError`。已在 ORM `Order.shipping_address_id` 与迁移 `c4e8a91d2f07` 上补充 `ON DELETE SET NULL`，并在 `delete_user_address` 删除前显式将历史订单外键置 `NULL`（保留 `shipping_address_snapshot`）。开发库 `pbd_shopping` 已重新执行 `downgrade b7c9e2f4a108 → upgrade head → sync`，实测 `FK_DEF: FOREIGN KEY (shipping_address_id) REFERENCES user_addresses(address_id) ON DELETE SET NULL`，`verify_schema.py --pg` 输出 `"ok": true`。
  2. **H2（已修复）**：两名 `display_name` 相同的用户授予 `merchant` 角色时报 500 `UniqueViolationError`。已在 `users/service.py` 新增 `_pick_unique_value()` 对 `customer_name` / `merchant_name` / `admin_name` / `store_name` 做重名消歧，并将 `commit()` 的 `IntegrityError` 转为 `409 ROLE_PROVISION_CONFLICT`。
  3. **H3（已修复）**：`update_merchant_sku(is_default=True)` 与 `_release_order_inventory` / `_commit_order_inventory_sold` 发生 PostgreSQL AB-BA 死锁。已在 `create_merchant_sku` / `update_merchant_sku` 锁完 `Product` 后按 `sku_id ASC` 顺序锁定该商品全部 `ProductSku` 行，与下单/取消/成交锁序严格一致。
  4. **M1（已修复）**：禁用/锁定用户或回收角色后已签发 JWT 仍有效。已在 `app/core/security.py` 的 `get_current_user` / `get_optional_user` 增加在线 `users.status == 'ACTIVE'` 与当前 `user_roles` 校验（禁用返回 `403 ACCOUNT_DISABLED`，角色变更返回 `401`）。
  5. **M2（已修复）**：`POST /api/v1/auth/register` 可覆盖遗留单表 `admin`/`merchant` 用户名。已补充检查 `Merchant.merchant_name` 与 `Admin.admin_name` 并返回 `409 USERNAME_TAKEN`。
  6. **M3（已加固并显式记录过渡策略）**：`build_reconcile_report` 新增 `_RECONCILE_SKU_SQL`，校验 `product_skus` 与 `oi.sku_id IS NOT NULL` 订单行之间的 `reserved`/`sold` 守恒（返回 `tracked_skus_count`、`sku_mismatches`，并纳入 `all_inventory_balanced`）；出于向后兼容遗留 M3/M4/P0 测试夹具直接修改 `inventory` 的原因，本阶段暂保留 `sku_id=None` 的遗留 SPU 级下单路径，后续在 v2 全量切换时收口。
  7. **M4（已修复）**：`update_merchant_sku(..., is_default=False)` 禁止取消唯一默认 SKU（`409 CANNOT_UNSET_DEFAULT_SKU`）；`update_my_merchant_profile`、`create_merchant_sku`、`update_merchant_sku` 均强制校验 `MerchantProfile.status == 'ACTIVE'`（非活跃返回 `403 MERCHANT_NOT_ACTIVE`）。
  8. **L1–L5（已修复）**：Pydantic 输入模型启用 `str_strip_whitespace=True`（纯空白返回 `422`）；`cancel_cart_confirmation` 补齐 `sku_id` 与 SKU 级 `available`；`resolved_sku_ids` 始终落盘到幂等载荷；`OUT_OF_STOCK` 返回实时库存而非锁前快照；`update_user_address(is_default=False)` 自动顺延默认地址。
  9. **L6（已知语义说明）**：创建 `is_active=False` 且 `available > 0` 的 SKU 会同步累加 `inventory.available` 以保持总库存守恒。
- **整改后回归验证（`task-598`）**：
  - `uv run ruff check app scripts tests alembic` → **`All checks passed!`**
  - `uv run pytest tests/test_p12_users_spu_sku.py tests/test_p11_postgres_integration.py tests/test_m3_auth_cart_assistant.py tests/test_p04_consistency.py -v` → **`28 passed in 428.40s (0:07:08)`**（含新增 `test_p12_review_regressions_on_postgres` 覆盖 H1–H3、M1–M4、L1–L2）。
- **二轮独立复验（`46fba365959658aa3eda91f89a46c1f1`）**：判定 **`PASS WITH MINOR OBSERVATIONS`**。在新建临时 PostgreSQL 16.16 库 `pbd_p12_reverify_tmp`（复验后已删除）上逐项通过 Probes A–M（H1–H3、M1–M4、L1–L5 全部 `FIXED`）：
  - H1：`del_status=204, order_addr_id_after=None, snap_intact=True`；开发库 `fk_orders_shipping_address_id` 为 `ON DELETE SET NULL`。
  - H2：`g1=200 store='重名店铺', g2=200 store='重名店铺-m7'`。
  - H3：5 轮并发 `promote+cancel` 与显式双会话锁序探针 `deadlocks=[]`。
  - M1：`revoked_merchant_jwt=401, disabled_me=403 (ACCOUNT_DISABLED), disabled_addr=403`。
  - M2：`shadow_admin=409, shadow_merchant=409, leg_adm_login=200, leg_mch_login=200`。
  - M3：`tracked_skus=206, ok_balanced=True, sku_mismatches_ok=0, drift_balanced=False, drift_sku_mismatches=1`。
  - M4：`unset_default=409, susp_prof=403, susp_create=403, susp_upd=403`。
  - L1–L5：纯空白 `422`；取消预览返回 `sku_id=3, avail=5`；`resolved_sku_ids=[[2, None]]`；`OUT_OF_STOCK` 返回实时 `available: 0`；`update_user_address(is_default=False)` 自动顺延默认地址。

## 五、后续阶段衔接
- **P1.3**：将引入 `inventory_ledger` 库存流水、`refunds` 退款、`order_status_events` 订单状态机，为 PostgreSQL 超时关单扫描补齐 `FOR UPDATE SKIP LOCKED`，并执行多进程 PostgreSQL 并发压测。
