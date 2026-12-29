# M0 基线盘点与安全体检报告

**基线提交**：`eeb51c14`（`前端最终增加图片显示`）  
**改造策略**：保留原 `backend/`（Spring Boot 3.4.5 / Java 17）及完整 Git 历史；新建 `backend-python/`（FastAPI）并行开发，先迁移买家主链路与 AI 找货/导购能力。  
**验证边界说明**：本阶段完成静态源码审计、数据库快照比对、契约样例固化与脱敏数据字典编制。未启动原 Spring Boot 服务（本地环境未连历史 MySQL/远端 `algorineko.top`），以下“可运行 / 模拟 / 缺失 / 未验证”状态均基于源码与 SQL 快照客观标注。

---

## 1. 功能现状、缺口与迁移矩阵

| 模块 | 原 Spring Boot / Vue 入口 | 当前状态 | 发现的问题 | M1–M4 改造目标 |
| :--- | :--- | :--- | :--- | :--- |
| 商品分类列表 | `GET /api/merchant/product/category/{categoryId}`（`ProductList.vue`） | 未验证（静态源码可对应） | 前端硬编码 9 个大数值分类 ID（`1005000` 等），与 `shopping6.sql` 中 `1..12` 不一致 | 保留兼容路由；M1 演示库采用前端兼容的 9 个分类 + 新增 `保健品` 分类用于否定约束测试 |
| 商品详情 | `GET /api/merchant/product/detail/{productId}` | 未验证（静态源码可对应） | `ProductMapper.xml` 未查询 `images` 与 `categoryName`（需 Service 拼接）；无库存与核实规格字段 | 保留兼容字段，缺图统一返回 `[]`；新接口补充可售库存与核实规格 |
| 商品搜索 | 页面内 `includes` 过滤；服务端 `GET /api/merchant/product/search?keyword=` | 缺失/基线体验差 | 页面未调用服务端搜索接口；`LIKE` 仅匹配 `ProductName` | 新增 `POST /api/v1/search`（中文 BM25 + 向量 + RRF + 硬约束 DB 复核），保留旧搜索对照开关 |
| 注册与登录 | `POST /api/user/register`、`POST /api/user/login` | 缺失安全基线 | `CustomerServiceImpl` 明文存储/比较密码；登录响应返回含密码字段的实体；`JwtUtils` 未校验 `iss`/`aud`/过期 | Argon2id（`pwdlib`）哈希 + PyJWT 严格校验 `iss`/`aud`/`exp`/`role` + 响应脱敏白名单 |
| 个人资料与改密 | `GET /api/customer/profile`、`PUT /api/customer/putProfile`、`PUT /api/customer/change-password` | 未验证 | 同为明文密码；无统一错误体 | 后续 M3 迁移，全部走依赖注入鉴权 |
| 购物车 | `/api/customer/cart/add`、`get`、`PUT/DELETE /{cartItemId}` | 高危越权隐患 | `add`/`update`/`delete` 均未校验当前登录用户与归属；前端逐项查详情 | `/api/v1/cart/items` 从 Bearer 解析用户，批量返回商品/价格/图片/商家/库存 |
| 下单 | `POST /api/order/create`（返回 `Boolean`） | 数据一致性隐患 | `OrderService` 用 `double` 计算；`@Transactional` 内 `catch (Exception)` 返回 `false` 吞掉事务回滚；无幂等键、无库存表 | 纯 `Decimal`（`ROUND_HALF_UP`）+ `Idempotency-Key` + `inventory` 条件更新预占 |
| 支付与订单状态 | `PUT /api/order/updateStatus?orderId=&status=` | 高危隐患 | 买家点击付款直接改状态为 `PAID`，更新条件只有 `orderid`；无支付流水与回调去重 | 服务端模拟支付流水与事件唯一去重；状态机校验；超时关单释放预占 |
| 查单 | `GET /api/order/customer/{customerId}`、`GET /api/order/merchant/{merchantId}` | 高危越权隐患 | 未校验路径 ID 与令牌用户是否一致 | `GET /api/v1/me/orders` 限制本人查询 |
| 发货/物流 | `POST /api/order/shipping`、`GET /api/order/tracking/{orderId}` | 未验证（后移） | `LogisticsinfoMapper.xml` 依赖订单项 | 后续扩展（演示入口隐藏未迁移操作） |
| 评价 | `/api/customer/review/*` | 未验证（后移） | `add`/`delete` 未校验归属；`ReviewMapper.xml` 联表使用 `orderItem` 大写表名 | M1/M3 保留只读评价兼容或标注后续扩展 |
| 退换货 | `database/shopping8.sql` 仅存在 `returnexchange` 表 | 缺失 | 无对应 Controller/Service 完整资金退款链路 | 后续扩展 |
| AI 导购与确认加购 | 无 | 缺失（新增） | — | M3 新增 `POST /api/v1/assistant/stream`（SSE）与 `POST /api/v1/cart/confirm` |

---

## 2. 安全体检发现（严禁带入新系统）

> 以下仅记录文件位置与键名，**不输出任何密钥或密码明文**。

| 风险级别 | 文件位置 | 发现内容 | 处置建议 |
| :--- | :--- | :--- | :--- |
| 严重 | `backend/src/main/resources/application.properties` | 已跟踪明文数据库账号密码与 `jwt.secret`（含注释中的历史公网库连接信息） | 立即轮换有效密钥；公开仓库前清理 Git 历史；`backend-python/` 仅保留空值 `.env.example` |
| 严重 | `docker/deploy/.env` | 已被 Git 跟踪，包含 `PROD_MYSQL_FMS_*` 与 `PROD_JWT_SECRET` | 移出版本跟踪并加入 `.gitignore`，轮换凭据 |
| 严重 | `backend/src/main/java/com/pbdcompany/service/impl/CustomerServiceImpl.java` | 顾客密码明文入库与明文比对 | M1/M3 新系统全部采用 Argon2id 哈希，演示账号重新生成 |
| 严重 | `backend/src/main/java/com/pbdcompany/Utils/JwtUtils.java` | `extractCustomerId(String)` / `isTokenValid(String)` 使用已废弃 `Jwts.parser().setSigningKey(SECRET_KEY)` 传原始 Base64 字符串（与签发时 `Decoders.BASE64.decode` 不一致），且未校验 `iss`/`aud`/`exp` | 新系统统一用 `PyJWT` + `require: ["exp", "iss", "aud", "sub", "userType"]` |
| 高危 | `backend/src/main/java/com/pbdcompany/controller/OrderController.java`、`CartController.java`、`ReviewController.java` | 多处写接口未做 JWT 鉴权与资源归属校验；客户端可直接提交 `customerId` 和目标订单 `status` | 新 v1 接口全部实施 RBAC 与归属校验，关闭客户端任意改状态入口 |
| 中危 | `frontend/project/src/`（14 个受跟踪文件，44 处匹配） | 硬编码历史地址 `algorineko.top`（`http://algorineko.top:8080/api` 与 `http://algorineko.top:8081`）。此前误写“17 个文件”，系将 `password`/`secret`/`algorineko` 合并检索所致，现已更正 | M1 收敛买家列表与详情至 `src/services/api.js`（走环境变量与本地代理），其余文件后续阶段迁移 |
| 中危 | `backend/pom.xml` | 同时引入 `com.mysql:mysql-connector-j` 与旧版 `mysql:mysql-connector-java:8.0.33` | 保留原 Java 目录不动，仅在基线记录 |

---

## 3. 数据库快照差异审计

| 快照文件 | 建表数 | INSERT 行数 | 关键差异 |
| :--- | ---: | ---: | :--- |
| `database/shopping6.sql` | 12 | 84（含 22 件商品、12 个分类、13 名顾客、5 个商家、3 笔订单、4 条订单项、7 条图片、4 条评价、6 条退换货） | 含完整测试数据，但分类 ID 为 `1..12`；`admin`/`customer`/`merchant` 主表缺少 `(Name, Password)` 唯一索引；`logisticsinfo.OrderItemID` 非唯一索引 |
| `database/shopping7.sql` | 12 | 0（本次 `rg "^INSERT INTO"` 未检出，与 `database/readme` 描述存在差异） | 结构与 `shopping6` 近似但无数据 |
| `database/shopping8.sql` | 12 | 1（仅 `admin` 表 1 条记录） | 新增 `(Name, Password)` 唯一索引及 `logisticsinfo_1` 唯一索引；仍使用 `DOUBLE(10,2)` 与 `utf8mb3_bin`；无库存/支付/幂等表 |

### 重大兼容性隐患
1. **表名大小写不一致**：`database/shopping8.sql` 中表名全为小写（`orderitem`、`cartitem`），但 `OrderItemMapper.xml`、`ReviewMapper.xml`、`CartItemMapper.xml` SQL 中写成 `orderItem`、`cartItem`。在 Linux MySQL 默认大小写敏感模式下会报表不存在。新系统 SQLAlchemy 模型统一使用小写表名。
2. **分类 ID 错位**：`shopping6.sql` 分类 ID 为 `1..12`（如 `10` = 医药保健/医疗器械），而 `ProductList.vue` 硬编码了 `1005000`、`1005002`、`1010000`、`1011000`、`1013001`、`1019000`、`1043000`、`109243029`、`19999999`。M1 演示数据需对齐前端分类 ID 并增加 `10990001`（保健品）。
3. **字符集与金额类型**：原表使用 `utf8mb3_bin` 与 `DOUBLE(10,2)`；新库升级为 `utf8mb4` 与 `DECIMAL(12,2)`（Python 侧全链路 `Decimal`，舍入模式 `ROUND_HALF_UP`）。
4. **库存与支付缺失**：原快照未见 `inventory`、`payment`、`payment_event`、`idempotency_key`、`cart_confirmation`、`product_spec`、`policy_chunk`、`assistant_session`，已在脱敏数据字典中定义。

---

## 4. 环境与可复现基线记录

| 检查项 | 当前环境实测结果 |
| :--- | :--- |
| Git 基线提交 | `eeb51c14`（`前端最终增加图片显示`） |
| 建议 Java 基线标签 | 待项目经理确认后打标签（例如 `legacy-java-eeb51c14`），当前未改动远程/本地标签 |
| Python / uv | Python `3.12.16`、`uv 0.13.9` |
| Node / npm | Node `v22.23.5` |
| Docker | Docker `29.10.0`、Docker Compose `v5.8.0`（引擎已启动，当前 0 容器 / 0 镜像） |
| 隔离库策略 | 原 Java 沿用原 `database/` 不动；`backend-python/` 开发测试默认隔离本地库（SQLite fallback）或独立 Docker MySQL 8 实例 |
| 旧系统运行验证 | **未启动**（隔离原则：不连接远端 `algorineko.top`，当前容器内未预置 Maven/JDK 与历史 MySQL；如项目经理要求启动 Java 实测，需先确认安装/拉取容器） |

---

## 5. M0 验收材料索引

- 基线盘点与安全体检（本文档）：`docs/M0_BASELINE.md`
- 契约样例与旧搜索 5 条代表性查询基线：`docs/M0_API_CONTRACT_SAMPLES.md`
- 脱敏数据字典与新增表设计：`docs/M0_DATA_DICTIONARY.md`
- 无敏感值环境配置模板：`backend-python/.env.example`
