# P2.1 pgvector HNSW + BGE-small-zh ONNX + BM25 RRF 混合检索实测报告

- **分支 / 基线**：`v2-pg`（基于 P1.3 提交 `6566c0fe`，Alembic 迁移 `d8f1b3c5e219 -> e2a4c7d9f301`）
- **运行环境**：Python `3.12.16` / `Linux-6.18.65-x86_64-with-glibc2.39` / 4 vCPU / PostgreSQL `16.16` / `pgvector 1.0.0` / `onnxruntime 1.32.0` (`CPUExecutionProvider`) / `tokenizers 1.0.1`
- **商品快照 SHA-256**：`0ce4fe1c79404ba9b320d8143e1fef025bf7f06b1582ef7f3c0137d985a003b4`（`seed=2026`，200 件在售商品，SQLite 与 PostgreSQL 完全一致）
- **严格约束**：全程零虚构指标；不引入 RabbitMQ / Kafka / Elasticsearch / Qdrant / Celery / 微服务；不提交 `.onnx` 模型二进制（`backend-python/data/` 已 gitignore）；保留 SQLite `local_hashed_tfidf_dense` 向后兼容契约。

---

## 一、架构与数据库变更（Alembic `e2a4c7d9f301`）

### 1.1 `product_embeddings` 表与 HNSW 索引
- 新增迁移 [e2a4c7d9f301_p21_product_embeddings_pgvector_hnsw.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/alembic/versions/e2a4c7d9f301_p21_product_embeddings_pgvector_hnsw.py)（`down_revision = "d8f1b3c5e219"`），数据库总表数由 **29** 增至 **30**。
- PostgreSQL 上自动执行 `CREATE EXTENSION IF NOT EXISTS vector`，字段 `embedding` 使用 `Vector(512)`；SQLite 上自动退化为 `TEXT` 保持双库 ORM 结构一致（`Embedding512Col`）。
- 索引：
  - `idx_product_embeddings_model_ver`（`model_name`, `product_version`）
  - `idx_product_embeddings_hnsw_cosine`（PostgreSQL 专用）：`USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)`。
- 外键与约束：`product_id` 引用 `product.ProductID ON DELETE CASCADE`；`embedding_dim > 0`、`product_version >= 1`。

### 1.2 编码器与 pgvector 读写链路
- [bge_onnx.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/bge_onnx.py)：线程安全 `BgeOnnxEncoder`（兼容 `tokenizers 1.0+` `Truncation`/`Padding`/`compile()` 与 `0.20+` API），CLS pooling（对齐 `BAAI/bge-small-zh-v1.5/1_Pooling/config.json`）+ L2 归一化，动态 batch padding，`configure()` 变更时在锁内安全快照 `(tokenizer, session, input_names)`，避免与推理线程竞态。
- [pgvector_store.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/pgvector_store.py)：不在 SQLAlchemy `asyncpg` 连接上注册二进制 `pgvector` codec（避免与 SQLAlchemy bind processor 冲突），统一采用 `CAST(:embedding AS vector)` 文本绑定写入与 `CAST(:qvec AS vector(512))` 检索；增量同步依据 `(model_name, product_version, content_hash)` 跳过未变更商品并自动删除已下架商品的陈旧向量；检索时在事务内执行 `SET LOCAL hnsw.ef_search = {eff_ef:d}` 并应用 `min_cosine_sim` 过滤。
- [service.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/service.py)：
  - `resolve_vector_backend(dialect)` 诚实调度：SQLite 恒走 `local_tfidf`（保持 `tests/test_m2_search.py:97` 断言兼容）；PostgreSQL 在 `auto` 且本地模型存在或 `bge_onnx` 时走 `pgvector_bge`；缺模型且 `auto` 时回退 `local_tfidf`；缺模型且 `bge_onnx` 时降级 `bm25_fallback`（零 500、先 `db.rollback()` 再降级）。
  - `has_unhashed_overlap` 哈希碰撞防误杀守卫**严格限定**仅用于 `local_hashed_tfidf_dense`，绝不误杀 `pgvector_bge_small_zh_onnx` 的零词面重叠语义命中。
  - 所有检索模式均在候选融合后实时回查数据库强制执行价格、库存、排除分类与上架状态硬约束。
- [router.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/router.py)：`GET /api/v1/search/status` 新增 `active_vector_backend`、`local_vector_info`、`pgvector_info`（包含 `model_present`、`model_loaded`、`doc_count`、`ready`），查询异常时显式回滚并清零 `_pgvector_ready`；`POST /api/v1/search/index/rebuild` 新增管理员专用 `force_embeddings: bool = Query(default=False)`。
- [main.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/main.py)：应用版本与 `/health` 响应升级为 `2.0.0-p2.1-{dialect}`，启动时在 PG 环境下自动触发 `ensure_pgvector_synced(db)`。

---

## 二、本地模型清单与 ONNX Runtime 遥测阻塞根因定位

### 2.1 模型文件（`Xenova/bge-small-zh-v1.5` FP32，本地 gitignore 目录）
通过 [download_embedding_model.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/scripts/download_embedding_model.py) 下载并校验写入 `backend-python/data/models/bge-small-zh-v1.5/manifest.json`：

| 文件 | 大小 (Bytes) | SHA-256 |
| :--- | ---: | :--- |
| `config.json` | `716` | `d4193ead3a810fd694fa8a31d7fc72fbaebc0668b603e398734bf2f6538ff42f` |
| `tokenizer.json` | `439,125` | `48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26` |
| `model.onnx` (FP32) | `94,851,877` | `69a0b846f4f116b5e6aabf9546ea6754d02264f3211a13a1bd69b31b8040749a` |

- 冒烟测试输出：`shape=[1, 512]`、`dtype=float32`、`l2_norm=1.0`、`input_names=["attention_mask","input_ids","token_type_ids"]`、`providers=["CPUExecutionProvider"]`、`ort_version="1.32.0"`、`smoke_encode_ms=14.01`。

### 2.2 根因修复：`onnxruntime 1.32.0` SQLite WAL 遥测卡顿（65.2s → 0.49s）
- **现象**：首次基准中 `load_ms` 高达 **`65,193.87 ms`** 且进程在打印结果后陷入 `Dl` 状态（`jbd2_log_wait_commit`），`intra_op_num_threads` 默认值测试甚至触发 20s 超时。
- **定位**：检查 `/proc/<pid>/fd` 与 `wchan` 发现 `onnxruntime 1.32.0` 打开了 `~/.cache/Microsoft/DeveloperTools/.onnxruntime/onnxruntime.db`（WAL 模式 SQLite）进行遥测记录，引发磁盘提交阻塞。
- **修复**：在 `bge_onnx.py` 与 `download_embedding_model.py` 中于 **`import onnxruntime as ort` 之前**调用 `os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")`，并新增配置项 `embedding_intra_op_threads: int = 2`（校验范围 `1..32`）。
- **修复后实测**（3 次连续验证均干净退出）：
  - `import_ms`：`242.4 / 262.7 / 253.3 ms`，`load_ms`：`416.2 / 361.3 / 398.8 ms`
  - 200 商品端到端基准：`load_ms = 492.45 ms`（提升 **132×**），`encode_200_ms = 6,143.71 ms`（`6.14 s`），5 条查询 `query_avg_ms = 11.65 ms`（`[19.71, 9.7, 9.29, 10.12, 9.42]`）。

---

## 三、增量索引构建与 PostgreSQL HNSW `EXPLAIN (ANALYZE, BUFFERS)`

### 3.1 `scripts.build_index` 两次连续实测（`pbd_shopping`）
- **第 1 次构建（全量写入）**：`total_active=200`、`encoded=200`、`skipped_unchanged=0`、`deleted_stale=0`、`encode_ms=5609.35`、`upsert_ms=411.7`（`vector_info.ready=true`）。
- **第 2 次构建（幂等跳过）**：`total_active=200`、`encoded=0`、`skipped_unchanged=200`、`deleted_stale=0`、`encode_ms=0.0`、`upsert_ms=0.0`。

### 3.2 查询计划诊断与 Variant C 子查询修正
最初 SQL 在内层带有 `WHERE pe.model_name = :model_name` 且使用 `CAST(:qvec AS vector)` 时，PostgreSQL 在 `enable_seqscan = off` 下仍选择了 `Bitmap Heap Scan on idx_product_embeddings_model_ver` + `Sort`（`Execution Time: 2.606 ms`），未命中 HNSW 索引。

将 `_HNSW_SEARCH_SQL` 改为内层 `ORDER BY pe.embedding <=> CAST(:qvec AS vector(512)) ASC LIMIT :top_k` 子查询、外层过滤 `WHERE sub.model_name = :model_name`（Variant C）后实测对比如下（`top_k=60`, `hnsw.ef_search=64`）：

- **关闭顺序扫描（`SET LOCAL enable_seqscan = off`）**：
```text
Subquery Scan on sub  (cost=273.50..288.35 rows=60 width=20) (actual time=0.599..1.043 rows=60 loops=1)
  Filter: ((sub.model_name)::text = 'BAAI/bge-small-zh-v1.5'::text)
  Buffers: shared hit=443
  ->  Limit  (cost=273.50..287.45 rows=60 width=35) (actual time=0.596..1.024 rows=60 loops=1)
        Buffers: shared hit=443
        ->  Index Scan using idx_product_embeddings_hnsw_cosine on product_embeddings pe  (cost=273.50..320.00 rows=200 width=35) (actual time=0.594..1.012 rows=60 loops=1)
              Order By: (embedding <=> '[-0.02999295,...]'::vector(512))
              Buffers: shared hit=443
Planning Time: 0.256 ms
Execution Time: 1.083 ms
```
- **默认规划器（仅 200 行小表）**：`Seq Scan on product_embeddings` + `top-N heapsort`（`cost=20.41..21.46`，`Buffers: shared hit=411`，`Execution Time: 6.860 ms`）。200 行小表下规划器偏好顺序扫描属正常成本估算，大表（成本超过 HNSW 估算 `273.50`）或强制关闭顺序扫描时可稳定命中 `idx_product_embeddings_hnsw_cosine` 且保留 `model_name` 隔离过滤。

---

## 四、阈值校准（严格限定在 `dev` 分片，零测试集泄漏）

在 `evals/eval_dataset.json` 的 **20 条 `dev` 查询**（15 有答案 / 5 无答案）上扫描 `embedding_query_instruction`（ON/OFF）× `pgvector_min_cosine_sim`（`[0.35, 0.40, 0.45, 0.50, 0.55]`），原始结果已保存至 [p21_dev_calibration.json](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/p21_dev_calibration.json)：

| 指令前缀 | `min_sim` | 模式 | Recall@5 | Recall@10 | MRR@10 | nDCG@5 | nDCG@10 | 无答案空集率 | 硬约束违规 |
| :---: | :---: | :--- | ---: | ---: | ---: | ---: | ---: | :---: | ---: |
| ON | `0.35` | `vector` | 0.8256 | 0.8946 | 0.8833 | 0.8727 | 0.8739 | 3/5 (60.0%) | 0 |
| **ON** | **`0.35`** | **`hybrid`** | **0.9256** | **0.9779** | **1.0000** | **1.0000** | **0.9920** | **3/5 (60.0%)** | **0** |
| ON | `0.40` | `vector` | 0.8256 | 0.8879 | 0.8833 | 0.8727 | 0.8693 | 3/5 (60.0%) | 0 |
| ON | `0.40` | `hybrid` | 0.9256 | 0.9713 | 1.0000 | 1.0000 | 0.9874 | 3/5 (60.0%) | 0 |
| ON | `0.45` | `vector` | 0.8190 | 0.8510 | 0.8833 | 0.8639 | 0.8426 | 3/5 (60.0%) | 0 |
| ON | `0.45` | `hybrid` | 0.9090 | 0.9546 | 1.0000 | 0.9951 | 0.9825 | 3/5 (60.0%) | 0 |
| ON | `0.50` | `vector` | 0.6687 | 0.6687 | 0.8000 | 0.7403 | 0.7105 | 4/5 (80.0%) | 0 |
| ON | `0.50` | `hybrid` | 0.8923 | 0.9713 | 1.0000 | 0.9818 | 0.9830 | 3/5 (60.0%) | 0 |
| ON | `0.55` | `vector` | 0.5633 | 0.5633 | 0.6667 | 0.5903 | 0.5903 | 5/5 (100.0%) | 0 |
| ON | `0.55` | `hybrid` | 0.9256 | 0.9713 | 1.0000 | 0.9942 | 0.9819 | 3/5 (60.0%) | 0 |
| OFF | `0.35` | `vector` | 0.8256 | 0.8946 | 0.8800 | 0.8708 | 0.8722 | 3/5 (60.0%) | 0 |
| OFF | `0.35` | `hybrid` | 0.9256 | 0.9779 | 0.9667 | 0.9749 | 0.9673 | 3/5 (60.0%) | 0 |
| OFF | `0.40` | `vector` | 0.8256 | 0.8946 | 0.8800 | 0.8708 | 0.8722 | 3/5 (60.0%) | 0 |
| OFF | `0.40` | `hybrid` | 0.9256 | 0.9779 | 0.9667 | 0.9749 | 0.9673 | 3/5 (60.0%) | 0 |
| OFF | `0.45` | `vector` | 0.8256 | 0.8879 | 0.8800 | 0.8708 | 0.8676 | 3/5 (60.0%) | 0 |
| OFF | `0.45` | `hybrid` | 0.9256 | 0.9713 | 0.9667 | 0.9749 | 0.9626 | 3/5 (60.0%) | 0 |
| OFF | `0.50` | `vector` | 0.8256 | 0.8695 | 0.8800 | 0.8708 | 0.8566 | 3/5 (60.0%) | 0 |
| OFF | `0.50` | `hybrid` | 0.9256 | 0.9713 | 0.9667 | 0.9749 | 0.9626 | 3/5 (60.0%) | 0 |
| OFF | `0.55` | `vector` | 0.7456 | 0.7674 | 0.8667 | 0.8265 | 0.7989 | 3/5 (60.0%) | 0 |
| OFF | `0.55` | `hybrid` | 0.9090 | 0.9713 | 0.9500 | 0.9571 | 0.9476 | 3/5 (60.0%) | 0 |

**选型依据**：在 `dev` 上启用 BGE 默认指令前缀（`为这个句子生成表示以用于检索相关文章：`）在 `hybrid` 上显著优于 OFF（`MRR@10`: `1.0000` vs `0.9667`、`nDCG@5`: `1.0000` vs `0.9749`）；`min_sim = 0.35` 在 `dev` 上各项召回/排序指标均为最高（且 `vector` 单路同样最优，`Violations = 0`）。因此将 [config.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/core/config.py) 默认值定为 `pgvector_min_cosine_sim = 0.35`，且此后**不再**根据 `test` 或补充语义集回调参数。

---

## 五、正式评测结果（PostgreSQL 16 + pgvector HNSW，8 组对照）

计时口径：进程内服务调用耗时（含 PG 实时复核，已预热 jieba、本地索引与 ONNX 会话，不含 HTTP 传输开销）。

### 5.1 冻结主测试集 `eval_dataset.json`（`test`：32 有答案 / 8 无答案）
完整报告与明细见 [P2_1_EVAL_REPORT.md](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/P2_1_EVAL_REPORT.md) 与 [p21_eval_results.json](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/p21_eval_results.json)：

| 模式 | 约束传递 | 返回数 | Recall@5 | Recall@10 | MRR@10 | nDCG@5 | nDCG@10 | 无答案空集率 | 硬约束违规 | Avg (ms) | P50 (ms) | P95 (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: |
| `legacy_like` | 无约束 | 15 | 0.1875 | 0.1875 | 0.1875 | 0.1875 | 0.1875 | 8/8 (100.0%) | **0** | 10.43 | 7.27 | 27.94 |
| `m1_keyword` | 无约束 | 15 | 0.1875 | 0.1875 | 0.1875 | 0.1875 | 0.1875 | 8/8 (100.0%) | **0** | 11.90 | 10.09 | 22.93 |
| `bm25` | 固定显式约束 | 353 | 0.8054 | 0.8385 | 1.0000 | 0.9695 | 0.9533 | 8/8 (100.0%) | **0** | 35.60 | 33.03 | 54.19 |
| `vector_tfidf` | 固定显式约束 | 123 | 0.7522 | 0.7615 | 0.9531 | 0.8875 | 0.8666 | 8/8 (100.0%) | **0** | 31.98 | 26.65 | 74.45 |
| `hybrid_tfidf` | 固定显式约束 | 353 | 0.7948 | 0.8174 | 1.0000 | 0.9601 | 0.9386 | 8/8 (100.0%) | **0** | 31.89 | 30.99 | 58.05 |
| `vector_bge_hnsw` | 固定显式约束 | 356 | 0.7580 | 0.7987 | 0.9688 | 0.9167 | 0.9162 | 8/8 (100.0%) | **0** | 59.68 | 57.54 | 81.28 |
| `hybrid_bge_hnsw` | 固定显式约束 | 361 | 0.7823 | 0.8379 | 1.0000 | 0.9553 | 0.9521 | 8/8 (100.0%) | **0** | 79.68 | 78.63 | 114.73 |
| `hybrid_bge_nl_only` | 纯自然语言解析 | 361 | 0.7823 | 0.8379 | 1.0000 | 0.9553 | 0.9521 | 8/8 (100.0%) | **0** | 62.94 | 58.26 | 94.16 |

关键观察：
- `vector_bge_hnsw` 全面优于旧的 `vector_tfidf`（`Recall@10` `+0.0372`、`MRR@10` `+0.0157`、`nDCG@10` `+0.0496`）。
- `hybrid_bge_hnsw` 优于 `hybrid_tfidf`（`Recall@10` `0.8379` vs `0.8174`、`nDCG@10` `0.9521` vs `0.9386`），且 `MRR@10 = 1.0000`、无答案空集率 `8/8 (100.0%)`、硬约束违规 **`0`**。
- `hybrid_bge_nl_only` 与 `hybrid_bge_hnsw` 所有质量指标完全一致，说明自然语言约束解析与显式 oracle 约束在冻结测试集上达到 100% 等价。

### 5.2 中文低词面重叠语义补充评测集 `p21_semantic_eval.json`（16 有答案 / 4 无答案）
完整报告与明细见 [P2_1_SEMANTIC_EVAL_REPORT.md](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/P2_1_SEMANTIC_EVAL_REPORT.md) 与 [p21_semantic_eval_results.json](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/p21_semantic_eval_results.json)：

| 模式 | 约束传递 | 返回数 | Recall@5 | Recall@10 | MRR@10 | nDCG@5 | nDCG@10 | 无答案空集率 | 硬约束违规 | Avg (ms) | P50 (ms) | P95 (ms) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: |
| `legacy_like` | 无约束 | 0 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 4/4 (100.0%) | **0** | 6.43 | 6.09 | 8.87 |
| `m1_keyword` | 无约束 | 0 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 4/4 (100.0%) | **0** | 9.78 | 9.11 | 13.66 |
| `bm25` | 固定显式约束 | 151 | 0.2354 | 0.2896 | 0.2750 | 0.2209 | 0.2432 | 3/4 (75.0%) | **0** | 27.37 | 28.57 | 42.12 |
| `vector_tfidf` | 固定显式约束 | 39 | 0.1208 | 0.1417 | 0.2778 | 0.1552 | 0.1640 | 3/4 (75.0%) | **0** | 22.50 | 24.38 | 36.68 |
| `hybrid_tfidf` | 固定显式约束 | 151 | 0.2146 | 0.2687 | 0.2622 | 0.1922 | 0.2202 | 3/4 (75.0%) | **0** | 30.83 | 23.53 | 46.79 |
| `vector_bge_hnsw` | 固定显式约束 | 343 | **0.6917** | **0.7531** | **0.6875** | **0.6479** | **0.6732** | 0/4 (0.0%) | **0** | 63.47 | 64.35 | 76.78 |
| `hybrid_bge_hnsw` | 固定显式约束 | 344 | 0.3708 | 0.6115 | 0.4958 | 0.3750 | 0.4683 | 0/4 (0.0%) | **0** | 69.40 | 67.21 | 88.63 |
| `hybrid_bge_nl_only` | 纯自然语言解析 | 344 | 0.3708 | 0.6115 | 0.4958 | 0.3750 | 0.4683 | 0/4 (0.0%) | **0** | 70.63 | 64.32 | 94.31 |

### 5.3 诚实工程分析（收益与局限并陈）
1. **神经语义召回跨代提升**：在零/低词面重叠的口语改写上，`legacy_like` / `m1_keyword` 全面归零，`bm25` 仅 `Recall@5 = 0.2354`、`hybrid_tfidf` 仅 `0.2146`；而 `vector_bge_hnsw` 达到 **`Recall@5 = 0.6917`（BM25 的 2.94×）**、**`MRR@10 = 0.6875`**，典型如 `sem_04`（瑜伽垫）、`sem_05`（围巾且排除零库存）、`sem_06`（雪平锅）、`sem_07`（静音桌面空气循环扇）、`sem_13`（行李箱电子秤）、`sem_14`（晴雨两用伞且排除零库存）均在 `bm25 R@5 = 0.0` 时实现 `vector_bge_hnsw R@5 = 1.0`。`hybrid_bge_hnsw` 也在全部排序与召回指标上显著击败 `bm25` / `vector_tfidf` / `hybrid_tfidf`（`Recall@5` +57.5%、`Recall@10` +111.2%、`MRR@10` +80.3% vs `bm25`），`sem_15`（真空咖啡罐）体现出 `hybrid (1.0) > vector (0.6667) > bm25 (0.3333)` 的典型协同增益。
2. **1:1 等权 RRF 稀释效应**：`sem_04/05/13/14` 上 `vector_bge_hnsw` 为 `R@5 = 1.0`，但 `hybrid_bge_hnsw` 跌至 `R@5 = 0.0`（`R@10` 仍达 `0.6115`）。原因是等权 RRF 让 BM25 在“便携/无线/防/的”等高频模板词上的误召回将 BGE 排在 Top 1–3 的语义结果挤出前 5。后续可通过加权 RRF / Cross-Encoder 重排或查询停用词治理缓解（见 P2.2）。
3. **硬词面守卫对 `sem_10` 的误拦**：`sem_10`（“出差给电脑手机同时快速回血的小巧电源插头”）返回空集，因现有 `SPECIFIC_REQUIRED_NOUNS` 包含 `"手机"`，强制要求候选商品字面出现“手机”，拦截了未写“手机”的氮化镓快充头（`1111/1119/1127`）。本轮不修改规则以保持对 `eval_dataset.json` 的诚实对比。
4. **BGE 余弦空间各向异性导致目录外负例空集率下降**：在 `p21_semantic_eval.json` 的 4 条目录外负例（洗碗机/山地车/猫粮/扫地机）上，`min_sim = 0.35` 未能过滤掉弱相关商品（`0/4` vs BM25 `3/4`），属于 `bge-small-zh-v1.5` 的典型余弦分布特征。该阈值已通过 `PGVECTOR_MIN_COSINE_SIM` 外置配置，后续可在 P2.2 引入基于 LLM / 规则拒答的语义相关性复核。

---

## 六、测试与 Schema 复验汇总（严格顺序执行）

| 验证项 | 命令 / 范围 | 结果 | 耗时 |
| :--- | :--- | :--- | ---: |
| 静态检查 | `uv run ruff check app scripts tests alembic` | `All checks passed!` | — |
| P2.1 集成与单测 | `tests/test_p21_pgvector_hybrid_search.py`（迁移往返、HNSW `EXPLAIN`、编码器理智性、增量同步、混合模型防饥饿与空查询守卫、语义无误杀、实时约束复核、两级及缺模型降级、RBAC、IR 数学公式） | `5 passed`（初跑 `41.98s`；审查修复后复跑 `73.52s`） | `73.52s` |
| SQLite 回归测试 | `test_m2_search.py` + `test_m2_closeout_and_degradation.py` + `test_m3_auth_cart_assistant.py` + `test_m5_delivery_boundaries.py` | `19 passed` | `366.99s` |
| PG 回归测试 | `test_p11_postgres_integration.py` + `test_p12_users_spu_sku.py` + `test_p13_ledger_refunds_concurrency.py` | `18 passed, 1 failed`（旧断言硬编码 `tables_count == 29`）；改为 `len(EXPECTED_TABLES)` 后重跑 `test_p13_alembic_roundtrip_with_p13_statuses`：`1 passed, 6 deselected` | `279.30s` + `17.00s` |
| Dev PG Schema 验收 | `scripts/verify_schema.py --pg ... --json` | `ok: true`、`revision: e2a4c7d9f301`、`tables_count: 30`、`pgvector_version: 1.0.0`、`idx_product_embeddings_hnsw_cosine_present: true`、`product_embeddings: 200`、11 个序列全部 `synced: true` | — |

---

## 七、独立审查复验与边界说明

### 7.1 独立审查（Round 1 `PASS WITH MINOR OBSERVATIONS`）整改记录
- **Medium-1（混合模型共存时 Variant C 子查询 `LIMIT :top_k` 饥饿）**：在 [pgvector_store.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/pgvector_store.py) 的 `search()` 中增加零稳态开销兜底：仅当 `len(rows) < eff_top_k` 且表内存在其他 `model_name` 行时，自动回退 `_FILTERED_MODEL_SEARCH_SQL` 精确按 `model_name` 过滤；已补充回归测试验证 Top-10 全属旧模型时仍可精确返回 10 条当前模型结果。
- **Low-1（`P2_1_SEMANTIC_EVAL_REPORT.md` 复现命令硬编码）**：已参数化 [run_eval.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/scripts/run_eval.py) `_render_markdown()` 并同步修正 [P2_1_SEMANTIC_EVAL_REPORT.md](file:///home/antigravity/Mureromi/PBDShopping/backend-python/evals/P2_1_SEMANTIC_EVAL_REPORT.md) 复现命令。
- **Low-2（`/search/status` 异常时残留旧 `doc_count`）**：已在 [router.py](file:///home/antigravity/Mureromi/PBDShopping/backend-python/app/modules/search/router.py) 异常分支同步清零 `_pgvector_doc_count = 0`。
- **Low-3（直调 `PgVectorProductStore.search(db, "")` 产生 `NaN` 余弦）**：已在 `search()` 入口对空/空白查询直接返回 `[]`，并补充回归测试。
- **Low-4 / Low-6（配置与测试卫生）**：`BgeOnnxEncoder.configure()` 变更 `dim` 时触发 `needs_reload = True`；`test_p21` 改用 `len(EXPECTED_TABLES)` 并清理冗余代码；`test_p13` 更新过期注释。`embedding_auto_download`、`pgvector_hnsw_m`、`pgvector_hnsw_ef_construction` 保留为声明式环境变量（迁移 DDL 固化 `m=16, ef_construction=64`）。
- **已记录的设计权衡（Low-5 / Low-7）**：每次 PG 向量/混排查询前置一次 `count_ready()` 校验，用于表被清空时即时降级（多 1 次轻量 DB 往返）；`scripts.run_eval` 会调用 `build_from_db()` 刷新本地索引并执行幂等 PG 向量增量同步（无变更时跳过重算）。

### 7.2 阶段边界
- 本阶段**不包含**异步 Outbox 向量同步 Worker（归属 **P2.3**），商品变更目前通过 `scripts.build_index`、`POST /api/v1/search/index/rebuild` 或服务启动时增量同步，但线上价格/库存/上下架硬约束均在每次检索时实时回查 DB 生效。
- 本阶段**不包含**可插拔 OpenAI-compatible LLM 与智能导购 Agent 工具调用（归属 **P2.2**）。
- 本阶段**未引入**任何禁用中间件（无 RabbitMQ / Kafka / ES / Qdrant / Celery / 微服务），亦未提交任何 `.onnx` 模型权重至 Git 仓库。
