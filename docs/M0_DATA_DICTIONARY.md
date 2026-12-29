# M0 脱敏数据字典（已同步 M1 SQLite 整数分方案）

> 来源：`database/shopping8.sql`（基线 12 张表）与《拼宝东智能商城 FastAPI 与 AI 应用改造方案 v2.0》+《M1 复验单（SQLite）》规划。  
> 默认存储：**文件型 SQLite**（稳定路径 `backend-python/data/pbd_shopping.db`，不随工作目录变化，每次连接启用 `PRAGMA foreign_keys=ON` 与 `WAL`）；所有演示数据由 `scripts/seed_data.py` 以固定随机种子（`seed=2026`）生成，不含任何历史真实个人资料或密码。

## 1. 现有核心表（源自 `shopping8.sql`，M1 统一小写表名）

| 表名（小写） | 主键 | 关键字段与原类型 | M1 SQLite 改造后类型/约束说明 |
| :--- | :--- | :--- | :--- |
| `admin` | `AdminID` | `AdminName` VARCHAR(50)、`Password` VARCHAR(100) | 唯一用户名；密码升级 Argon2id（VARCHAR(255)） |
| `customer` | `CustomerID` | `CustomerName`、`Password`、`Money` DOUBLE(10,2)、`PhoneNumber`、`Address`、`HeadPicture` | 唯一用户名；**`Money` 改为 `INTEGER`（整数分，1 元 = 100 分）**；密码 Argon2id；日志与 API 脱敏 |
| `merchant` | `MerchantID` | `MerchantName`、`MerchantAddress`、`Password`、`PhoneNumber`、`HeadPicture` | 唯一商家名；密码 Argon2id |
| `productcategory` | `CategoryID` | `CategoryName` VARCHAR(100)、`Description`、`Image` | 对齐前端 9 个分类 ID，并新增 `10990001`（保健品） |
| `product` | `ProductID` | `CategoryID`、`MerchantID`、`ProductName`、`Description`、`Price` DOUBLE(10,2) | **`Price` 升级 `INTEGER`（整数分）**；新增 `IsActive`（上架状态）、`Version`（索引幂等版本）；`Description` 扩容至 1000 |
| `productimage` | `ProductImageID` | `ProductID`、`Image` | 缺图允许 0 行，API 返回 `[]` |
| `cartitem` | `CartItemID` | `CustomerID`、`ProductID`、`Quantity`、`SelectedOptions` | 保留 `(CustomerID, ProductID)` 唯一键与 `Quantity > 0` 约束 |
| `orders` | `OrderID` | `CustomerID`、`MerchantID`、`TotalPrice` DOUBLE(10,2)、`Status` | **`TotalPrice` 升级 `INTEGER`（整数分）**；新增 `ExpiresAt`、`ClosingAt`、`ClosedReason`、`PaidAt` 及 `(Status, ExpiresAt)` 索引 |
| `orderitem` | `OrderItemID` | `OrderID`、`ProductID`、`Quantity`、`Price` DOUBLE(10,2) | **`Price` 升级 `INTEGER`（整数分）**；新增 `ProductNameSnapshot`（下单时商品名称快照） |
| `logisticsinfo` | `LogisticsID` | `OrderItemID`（唯一）、`LogisticsCompany`、`TrackingNumber`、`Status` | 保留（后续扩展发货） |
| `review` | `ReviewID` | `CustomerID`、`OrderItemID`、`Rating` DOUBLE(4,2)、`Comment` | 新增 `ProductID` 索引字段便于检索商品评价；评分改为 `NUMERIC(5,2)`（非金额字段） |
| `returnexchange` | `RequestID` | `OrderItemID`、`CustomerID`、`RequestType`、`Reason`、`Status` | 保留（资金退款属后续扩展） |

## 2. 规划新增表（Alembic 基线迁移已创建结构）

| 表名 | 所属里程碑 | 主键 / 唯一约束 | 作用与核心不变量 |
| :--- | :--- | :--- | :--- |
| `inventory` | M1 | PK `product_id` (FK `product`) | `available >= 0`、`reserved >= 0`；无库存行商品不可售；下单预占、支付扣减预占、关单释放预占 |
| `product_spec` | M1 | PK `spec_id`；UQ `(product_id, spec_key)` | 结构化核实属性（容量、材质、保温时长、尺寸等），含 `verified` 与 `source_note`，供 RAG 引用 |
| `policy_chunk` | M3 | PK `chunk_id` | 售后政策切片（标题、适用范围、版本、正文），与商品/私人订单严格分离 |
| `assistant_session` | M3 | PK `session_id` | 按 `owner_key` 隔离保存多轮已确认条件与上轮有序 `product_id` 列表，支持“第二款”指代 |
| `cart_confirmation` | M3 | PK `confirmation_id`；UQ `token` | 短时加购确认凭据；**`quoted_price` 存 `INTEGER`（整数分）** |
| `idempotency_key` | M4 | PK `id`；UQ `(customer_id, idem_key)` | 保存 `request_hash` 与 `order_id`；同键同摘要返回原订单，同键不同摘要返回 409 |
| `payment` | M4 | PK `payment_id`；UQ `payment_no` | 模拟支付流水；**`amount` 存 `INTEGER`（整数分）** |
| `payment_event` | M4 | PK `id`；UQ `(provider, event_id)` | 回调事件幂等去重；**`amount` 存 `INTEGER`（整数分）**；异常晚到成功记 `anomaly_flag` |

## 3. 金额存储与转换规则（整数分 + 十进制 `ROUND_HALF_UP`）

1. **六处核心金额字段**（以及 `cart_confirmation.quoted_price`）全部在 SQLite 中存为 **`INTEGER`（单位：分）**：`product.Price`、`orders.TotalPrice`、`orderitem.Price`、`customer.Money`、`payment.amount`、`payment_event.amount`。
2. 写入前通过 `yuan_to_cents()` 以 `Decimal` + `ROUND_HALF_UP` 转为整数分（例如：`19.995` 元 → **`2000`** 分）。
3. 对外输出：
   - 新版 `/api/v1/*` 接口按元返回两位小数字符串（`2000` → `"20.00"`），避免前端浮点误差；
   - 兼容接口 `/api/merchant/product/*` 在边界层转为数值元（`2000` → `20.0`），保持原契约字段类型不变。
4. 历史 MySQL 8.0.46 测试留作历史记录；后续 M2 计划中的价格、库存和排除分类复核统一改用文件型 SQLite 执行。
