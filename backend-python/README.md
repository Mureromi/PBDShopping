# 拼宝东智能商城 FastAPI 后端（M1 · SQLite 一条命令启动）

## 启动方式（无需 Docker / MySQL / 预建库 / 环境变量）

```bash
cd backend-python
uv sync --extra dev
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

首次启动会自动：
1. 创建 `backend-python/data/` 目录（路径基于源码位置固定，不随当前工作目录变化）；
2. 创建文件型 SQLite 数据库 `backend-python/data/pbd_shopping.db`（启用 `PRAGMA foreign_keys=ON`、`WAL` 模式）；
3. 自动执行 Alembic 迁移至 `head`（当前版本 `b638d11520a6`）；
4. 仅当商品表为空时自动导入 `seed=2026` 的 10 个分类、200 件商品、200 条库存、本地合成图片与核实规格（重启不会覆盖已修改的商品）。

若路径不可写或迁移失败，服务启动将明确报错，`/ready` 返回 HTTP 503，绝不悄悄换库。

## 前端单独启动（本地只读演示模式）

```bash
cd frontend/project
npm install --no-package-lock --legacy-peer-deps --registry=https://registry.npmjs.org
VUE_APP_LOCAL_DEMO_MODE=true VUE_APP_API_BASE_URL=/api VUE_APP_IMAGE_BASE_URL= VUE_APP_BACKEND_ORIGIN=http://127.0.0.1:8000 npx vue-cli-service serve --host 127.0.0.1 --port 8081
```

访问演示页面：`http://127.0.0.1:8081/demo/products`。默认生产构建未设置 `VUE_APP_LOCAL_DEMO_MODE=true`，`/demo/*` 路由不会挂载。

## 金额存储规范

- 六处核心金额字段（`product.Price`、`orders.TotalPrice`、`orderitem.Price`、`customer.Money`、`payment.amount`、`payment_event.amount`）及 `cart_confirmation.quoted_price` 均以 **`INTEGER`（整数分）** 存储。
- 转换严格使用十进制 `ROUND_HALF_UP`（`19.995` 元 → `2000` 分 → v1 接口 `"20.00"` / 兼容接口 `20.0`）。

## 可选 MySQL 驱动与历史记录

- 默认依赖仅含 `aiosqlite`，`asyncmy` 已移至可选依赖：`uv sync --extra mysql`。
- 早期 MySQL 8.0.46 测试仅保留作历史记录（`tests/test_m1_mysql_integration.py`），在默认 SQLite 环境下自动跳过。

## 测试与检查

```bash
uv run ruff check app scripts tests alembic/env.py
uv run pytest tests/test_m1_unit.py tests/test_m1_sqlite_integration.py -v
```

## M2 计划修订备注（仅计划，暂未实施）

- M2 混合检索（中文 jieba BM25 + 向量召回 + RRF）的**价格、库存、上架状态和排除分类复核统一基于 SQLite 执行**（金额比较统一使用整数分），无需额外数据库容器。
