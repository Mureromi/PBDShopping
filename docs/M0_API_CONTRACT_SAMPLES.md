# M0 接口契约样例与旧搜索基线

> 说明：本文件所有响应样例均基于原 Spring Boot DTO/Controller（`ProductController.java`、`ProductInfoResponse.java`、`UserController.java`、`CartController.java`、`OrderController.java`）与 Vue 买家端源码静态导出，并做了**完全脱敏处理**（不包含真实账号、密码或历史地址）。标注为“目标 v1 契约”的部分供 M1–M4 开发验收使用。

---

## 1. 兼容接口契约样例（保留给原 Vue 买家端）

### 1.1 按分类获取商品 `GET /api/merchant/product/category/{categoryId}`（标注：构造样例，字段结构静态对齐 `ProductInfoResponse.java`）

**正常返回**（构造样例，HTTP 200，顶层 JSON 数组）：
```json
[
  {
    "productId": 101,
    "categoryId": 1005000,
    "categoryName": "居家",
    "merchantId": 1,
    "productName": "便携茶水分离杯 350mL",
    "description": "316不锈钢内胆，带茶滤与防漏杯盖，可放进通勤背包。",
    "price": 129.0,
    "images": ["/images/tea-cup-101.png"]
  }
]
```

**空结果**（HTTP 200，空数组）：
```json
[]
```

**缺图样例**（旧版可能返回 `null` 或 `[""]`，新兼容层统一归一化为 `[]`）：
```json
[
  {
    "productId": 102,
    "categoryId": 1005000,
    "categoryName": "居家",
    "merchantId": 1,
    "productName": "竹木公道杯 300mL",
    "description": "简约茶具，无图片演示样本。",
    "price": 68.5,
    "images": []
  }
]
```

### 1.2 商品详情 `GET /api/merchant/product/detail/{productId}`（标注：构造样例，字段结构静态对齐 `ProductInfoResponse.java`）

**正常返回**（构造样例，HTTP 200）：
```json
{
  "productId": 101,
  "categoryId": 1005000,
  "categoryName": "居家",
  "merchantId": 1,
  "productName": "便携茶水分离杯 350mL",
  "description": "316不锈钢内胆，带茶滤与防漏杯盖，可放进通勤背包。",
  "price": 129.0,
  "images": ["/images/tea-cup-101.png"]
}
```

**缺图详情**（HTTP 200）：
```json
{
  "productId": 102,
  "categoryId": 1005000,
  "categoryName": "居家",
  "merchantId": 1,
  "productName": "竹木公道杯 300mL",
  "description": "简约茶具，无图片演示样本。",
  "price": 68.5,
  "images": []
}
```

**商品不存在**（**新旧差异单列**）：
- **旧版行为（静态推断，`ProductService.java` 第 170–176 行）**：`getProductById` 查不到商品时直接 `throw new RuntimeException("商品不存在")`，且未见全局 `@RestControllerAdvice` 映射为 404，因此不能推断旧接口返回 404（通常返回框架默认 500 错误）。
- **新版目标契约（构造样例，HTTP 404，统一错误体）**：
```json
{
  "code": "NOT_FOUND",
  "message": "商品不存在",
  "trace_id": "m0-sample-001"
}
```

### 1.3 登录 `POST /api/user/login`（标注：静态推断 + 构造样例）

**请求**（构造样例）：
```json
{
  "username": "demo_buyer",
  "password": "<DEMO_PASSWORD>",
  "userType": "customer"
}
```

**旧版风险点（静态推断）**：`UserController.login` 直接返回 `user` 实体（可能泄漏 `password` 字段）。  
**新兼容响应（构造样例，HTTP 200 + `Authorization: Bearer <token>` 响应头，字段脱敏）**：
```json
{
  "token": "<JWT_WITH_ISS_AUD_EXP_ROLE>",
  "user": {
    "customerId": 1,
    "customerName": "demo_buyer",
    "username": "demo_buyer",
    "userType": "customer",
    "phoneNumber": null,
    "address": null,
    "headPicture": null
  }
}
```

**常见错误响应（构造样例，未登录 401 / 无权限 403 / 参数错误 422）**：
```json
{
  "code": "UNAUTHORIZED",
  "message": "用户名或密码错误",
  "trace_id": "m0-sample-002"
}
```

### 1.4 服务端关键词搜索（旧版备用对照）`GET /api/merchant/product/search?keyword=...`（标注：静态推断）

- `ProductMapper.xml` 第 38–42 行仅执行 `WHERE ProductName LIKE CONCAT('%', #{name}, '%')`
- 不搜索描述、不支持预算/类目过滤、不支持相关度排序、Vue 列表页未使用该接口。

---

## 2. 旧搜索在 5 条代表性查询上的基线表现（标注：静态推断，待 M1/M2 实测）

基于 `views/Buyer/ProductList.vue` 第 173–189 行实际逻辑：
```js
(product.name || '').toLowerCase().includes(keyword) ||
(product.description || '').toLowerCase().includes(keyword)
```
以及 `ProductMapper.xml` 第 38–42 行 `LIKE` 逻辑，对比 5 条代表性查询的预期表现（**本表均为静态推断**；M1 将实测“仅描述命中”对比用例，M2 将在 200 件合成商品集上给出完整实测指标）：

| # | 查询类型 | 代表性查询 | Vue 页面 `includes` 行为 | 服务端 `LIKE` 行为 | 改造原因 |
| ---: | :--- | :--- | :--- | :--- | :--- |
| 1 | 精确查找 | `350 mL 茶水分离杯` | 仅当名称或描述**连续包含**完整字符串（含空格与大小写）时命中；若描述写 `350mL` 则**漏召回** | 仅匹配 `ProductName`，同样对空格/格式敏感 | 需要中文分词（jieba）+ 规格归一化 + BM25 |
| 2 | 场景表达 | `坐高铁泡茶，放包里别漏` | **0 命中**（商品描述不会出现整句口语） | **0 命中** | 需要向量语义召回 + 融合排序（RRF） |
| 3 | 价格与否定 | `200 元以内，别推荐保健品` | **0 命中**，无法解析 `200.00` 上限，也无法排除 `保健品` 类目 | **0 命中** | 需要规则优先的结构化约束解析 + DB 精确复核 |
| 4 | 多轮指代 | `第二款还有更小的吗` | 不支持会话状态与序号指代 | 不支持 | M3 导购模块维护用户隔离的 `last_product_ids` |
| 5 | 无匹配边界 | `10 元以内的全新旗舰手机` | 返回空（但无“放宽条件建议”或解释） | 返回空 | M2 返回空集 + `applied_filters` + 可放宽项建议 |

---

## 3. 新版 `/api/v1` 核心契约概要（待 M1–M4 分阶段实施）

| 接口 | 方法 | 鉴权 | 核心约束 |
| :--- | :--- | :--- | :--- |
| `/health` | GET | 公开 | 存活检查 |
| `/ready` | GET | 公开 | 数据库与索引就绪检查 |
| `/api/v1/search` | POST | 公开（限流） | 金额字符串（两位小数）；返回 `items`、`applied_filters`、`excluded_summary`、`mode`、`trace_id` |
| `/api/v1/assistant/stream` | POST | 可选（订单/加购需登录） | SSE 事件：`sources`、`delta`、`action_preview`、`done`、`error`；Bearer 仅放 Header |
| `/api/v1/cart/items` | GET/POST/PUT/DELETE | `customer` | 用户身份来自服务端 JWT，批量返回展示与库存字段 |
| `/api/v1/cart/confirm` | POST | `customer` | 校验短时确认凭据（绑定用户、商品、数量、报价），重放幂等 |
| `/api/v1/orders` | POST | `customer` | 必传 `Idempotency-Key`；纯 `Decimal` 计价；条件更新预占库存 |
| `/api/v1/me/orders` | GET | `customer` | 仅返回本人订单 |
| `/api/v1/orders/{orderId}/cancel` | POST | `customer` | 仅本人 `PENDING` 订单可取消，安全释放预占 |
| `/api/v1/orders/{orderId}/pay` | POST | `customer` | 发起服务端模拟支付（支持 `success`/`fail`/`duplicate`/`delay`/`lost`） |
| `/api/v1/payments/mock/callback` | POST | 模拟渠道 | 按 `(provider, event_id)` 唯一去重，严格竞争推进 `PENDING` 状态 |
