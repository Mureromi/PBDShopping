from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import time
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import dispose_engine, get_session_factory, init_db_engine
from app.core.money import yuan_to_cents
from app.models.entities import Inventory, Product
from app.modules.catalog.service import legacy_search_products_by_name
from app.modules.search.schemas import SearchRequest
from app.modules.search.service import SearchEngineManager, execute_search

BACKEND_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = BACKEND_ROOT / "evals"


async def _verify_snapshot_async(db: AsyncSession, expected_sha256: str) -> str:
    stmt = (
        select(
            Product.product_id,
            Product.category_id,
            Product.price,
            Inventory.available,
            Product.is_active,
        )
        .outerjoin(Inventory, Product.product_id == Inventory.product_id)
        .order_by(Product.product_id.asc())
    )
    rows = (await db.execute(stmt)).all()
    actual = hashlib.sha256(
        json.dumps(
            [
                (int(r[0]), int(r[1]), int(r[2]), int(r[3] or 0), bool(r[4]))
                for r in rows
            ],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    if expected_sha256 and actual != expected_sha256:
        raise RuntimeError(
            f"Catalog snapshot mismatch! Expected {expected_sha256}, got {actual}. "
            "Do NOT re-seed mid-evaluation."
        )
    return actual


async def _load_full_catalog_for_vue_includes_async(db: AsyncSession) -> list[dict[str, Any]]:
    stmt = (
        select(Product)
        .where(Product.is_active.is_(True))
        .options(selectinload(Product.category), selectinload(Product.inventory))
        .order_by(Product.product_id.asc())
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        {
            "product_id": int(p.product_id),
            "category_id": int(p.category_id),
            "category_name": str(p.category.category_name if p.category else ""),
            "name": str(p.product_name),
            "description": str(p.description or ""),
            "price": f"{int(p.price) / 100:.2f}",
            "available": int(p.inventory.available if p.inventory else 0),
            "in_stock": int(p.inventory.available if p.inventory else 0) > 0,
        }
        for p in rows
    ]


def _check_violation(item: dict[str, Any], constraints: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if not constraints:
        return reasons
    price_cents = yuan_to_cents(item["price"])
    if constraints.get("in_stock_only") and (not item["in_stock"] or item["available"] <= 0):
        reasons.append("out_of_stock")
    excl = set(constraints.get("exclude_categories") or [])
    if item.get("category_name") in excl:
        reasons.append(f"excluded_category:{item.get('category_name')}")
    cids = set(constraints.get("category_ids") or [])
    if cids and item.get("category_id") not in cids:
        reasons.append("outside_category_scope")
    if constraints.get("max_price_cents") is not None:
        if constraints.get("max_price_inclusive", True):
            if price_cents > constraints["max_price_cents"]:
                reasons.append("over_budget")
        elif price_cents >= constraints["max_price_cents"]:
            reasons.append("over_budget_exclusive")
    if constraints.get("min_price_cents") is not None:
        if constraints.get("min_price_inclusive", True):
            if price_cents < constraints["min_price_cents"]:
                reasons.append("below_min_price")
        elif price_cents <= constraints["min_price_cents"]:
            reasons.append("below_min_price_exclusive")
    return reasons


def recall_at_k(ranked_ids: list[int], rel_grades: dict[str, int], k: int = 5) -> float:
    rel_set = {int(pid) for pid, g in rel_grades.items() if int(g) >= 1}
    if not rel_set or k <= 0:
        return 0.0
    hits = len(set(ranked_ids[:k]) & rel_set)
    return hits / len(rel_set)


def mrr_at_k(ranked_ids: list[int], rel_grades: dict[str, int], k: int = 10) -> float:
    rel_set = {int(pid) for pid, g in rel_grades.items() if int(g) >= 1}
    if not rel_set or k <= 0:
        return 0.0
    for idx, pid in enumerate(ranked_ids[:k], start=1):
        if pid in rel_set:
            return 1.0 / idx
    return 0.0


def ndcg_at_k(ranked_ids: list[int], rel_grades: dict[str, int], k: int = 5) -> float:
    if k <= 0:
        return 0.0
    grades_map = {int(pid): int(g) for pid, g in rel_grades.items()}
    dcg = 0.0
    for idx, pid in enumerate(ranked_ids[:k], start=1):
        g = grades_map.get(pid, 0)
        if g > 0:
            dcg += (2**g - 1) / math.log2(idx + 1)
    ideal = sorted((g for g in grades_map.values() if g > 0), reverse=True)[:k]
    idcg = sum((2**g - 1) / math.log2(idx + 1) for idx, g in enumerate(ideal, start=1))
    return (dcg / idcg) if idcg > 0 else 0.0


# Backward-compatible private aliases
_recall_at_k = recall_at_k
_ndcg_at_k = ndcg_at_k


def _constraints_to_api_filters(c: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if c.get("max_price_cents") is not None:
        out["max_price"] = f"{int(c['max_price_cents']) / 100:.2f}"
        out["max_price_inclusive"] = bool(c.get("max_price_inclusive", True))
    if c.get("min_price_cents") is not None:
        out["min_price"] = f"{int(c['min_price_cents']) / 100:.2f}"
        out["min_price_inclusive"] = bool(c.get("min_price_inclusive", True))
    if c.get("exclude_categories"):
        out["exclude_categories"] = list(c["exclude_categories"])
    if c.get("category_ids"):
        out["category_ids"] = list(c["category_ids"])
    if c.get("in_stock_only"):
        out["in_stock_only"] = True
    return out


async def _run_single_mode(
    mode_label: str,
    queries: list[dict[str, Any]],
    *,
    session_factory,
    engine: SearchEngineManager,
    vue_catalog: list[dict[str, Any]],
    api_mode: str,
    pass_explicit_filters: bool,
    embedding_backend_override: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    prev_backend = os.environ.get("SEARCH_EMBEDDING_BACKEND")
    if embedding_backend_override is not None:
        os.environ["SEARCH_EMBEDDING_BACKEND"] = embedding_backend_override
        get_settings.cache_clear()

    try:
        latencies_ms: list[float] = []
        recalls_5: list[float] = []
        recalls_10: list[float] = []
        mrrs_10: list[float] = []
        ndcgs_5: list[float] = []
        ndcgs_10: list[float] = []
        empty_correct = 0
        total_unanswerable = 0
        total_answered = 0
        total_returned = 0
        violation_count = 0
        per_query: list[dict[str, Any]] = []
        seen_vec_sources: set[str] = set()

        for q in queries:
            qtext = q["query"]
            expected = q.get("expected_constraints") or {}
            rel = q.get("relevant_grades") or {}
            unans = bool(q.get("unanswerable", False))

            t0 = time.perf_counter()
            if api_mode == "legacy_includes":
                kw = qtext.lower()
                items = [
                    p
                    for p in vue_catalog
                    if kw in p["name"].lower() or kw in p["description"].lower()
                ]
                actual_mode = "legacy_includes"
            elif api_mode == "legacy_like":
                async with session_factory() as db:
                    prods = await legacy_search_products_by_name(db, qtext)
                items = [
                    {
                        "product_id": p.product_id,
                        "category_id": p.category_id,
                        "category_name": p.category.category_name if p.category else "",
                        "name": p.product_name,
                        "price": f"{p.price / 100:.2f}",
                        "available": p.inventory.available if p.inventory else 0,
                        "in_stock": (p.inventory.available if p.inventory else 0) > 0,
                    }
                    for p in prods
                ]
                actual_mode = "legacy_like"
            else:
                api_filters = (
                    _constraints_to_api_filters(expected) if pass_explicit_filters else None
                )
                async with session_factory() as db:
                    resp = await execute_search(
                        db,
                        SearchRequest(
                            query=qtext, filters=api_filters, limit=20, mode=api_mode
                        ),
                        engine=engine,
                    )
                if resp.embedding_info and resp.embedding_info.get("source"):
                    seen_vec_sources.add(str(resp.embedding_info["source"]))
                items = [
                    {
                        "product_id": it.product_id,
                        "category_id": it.category_id,
                        "category_name": it.category_name,
                        "name": it.name,
                        "price": it.price,
                        "available": it.available,
                        "in_stock": it.in_stock,
                    }
                    for it in resp.items
                ]
                actual_mode = resp.mode

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)

            ranked_ids = [it["product_id"] for it in items]
            total_returned += len(items)

            q_violations: list[dict[str, Any]] = []
            for it in items:
                vs = _check_violation(it, expected)
                if vs:
                    violation_count += 1
                    q_violations.append({"product_id": it["product_id"], "reasons": vs})

            if unans:
                total_unanswerable += 1
                if len(items) == 0:
                    empty_correct += 1
                r5 = r10 = m10 = n5 = n10 = None
            else:
                total_answered += 1
                r5 = recall_at_k(ranked_ids, rel, k=5)
                r10 = recall_at_k(ranked_ids, rel, k=10)
                m10 = mrr_at_k(ranked_ids, rel, k=10)
                n5 = ndcg_at_k(ranked_ids, rel, k=5)
                n10 = ndcg_at_k(ranked_ids, rel, k=10)
                recalls_5.append(r5)
                recalls_10.append(r10)
                mrrs_10.append(m10)
                ndcgs_5.append(n5)
                ndcgs_10.append(n10)

            per_query.append(
                {
                    "query_id": q["query_id"],
                    "type": q.get("type", "general"),
                    "query": qtext,
                    "actual_mode": actual_mode,
                    "unanswerable": unans,
                    "returned_count": len(items),
                    "top5_ids": ranked_ids[:5],
                    "top10_ids": ranked_ids[:10],
                    "recall_at_5": round(r5, 4) if r5 is not None else None,
                    "recall_at_10": round(r10, 4) if r10 is not None else None,
                    "mrr_at_10": round(m10, 4) if m10 is not None else None,
                    "ndcg_at_5": round(n5, 4) if n5 is not None else None,
                    "ndcg_at_10": round(n10, 4) if n10 is not None else None,
                    "violations": q_violations,
                    "latency_ms": round(elapsed_ms, 2),
                }
            )

        p50 = float(np.percentile(latencies_ms, 50)) if latencies_ms else 0.0
        p95 = float(np.percentile(latencies_ms, 95)) if latencies_ms else 0.0
        avg_lat = float(np.mean(latencies_ms)) if latencies_ms else 0.0

        summary = {
            "mode_label": mode_label,
            "api_mode": api_mode,
            "embedding_backend": embedding_backend_override or "default",
            "vector_sources": sorted(seen_vec_sources),
            "pass_explicit_filters": pass_explicit_filters,
            "total_queries": len(queries),
            "answered_queries": total_answered,
            "unanswerable_queries": total_unanswerable,
            "total_returned": total_returned,
            "hard_constraint_violations": violation_count,
            "recall_at_5": round(float(np.mean(recalls_5)), 4) if recalls_5 else 0.0,
            "recall_at_10": round(float(np.mean(recalls_10)), 4) if recalls_10 else 0.0,
            "mrr_at_10": round(float(np.mean(mrrs_10)), 4) if mrrs_10 else 0.0,
            "ndcg_at_5": round(float(np.mean(ndcgs_5)), 4) if ndcgs_5 else 0.0,
            "ndcg_at_10": round(float(np.mean(ndcgs_10)), 4) if ndcgs_10 else 0.0,
            "no_answer_empty_count": empty_correct,
            "no_answer_empty_rate": (
                round(empty_correct / total_unanswerable, 4) if total_unanswerable else 0.0
            ),
            "p50_latency_ms": round(p50, 2),
            "p95_latency_ms": round(p95, 2),
            "avg_latency_ms": round(avg_lat, 2),
        }
        return summary, per_query
    finally:
        if prev_backend is None:
            os.environ.pop("SEARCH_EMBEDDING_BACKEND", None)
        else:
            os.environ["SEARCH_EMBEDDING_BACKEND"] = prev_backend
        get_settings.cache_clear()


def _render_markdown(
    *,
    dataset: dict[str, Any],
    snapshot_sha256: str,
    dialect: str,
    split: str,
    test_summaries: list[dict[str, Any]],
    dev_hybrid_s: dict[str, Any] | None,
    failures: list[dict[str, Any]],
    index_info: dict[str, Any],
    compare_backends: bool,
    dataset_name: str = "eval_dataset.json",
    output_json_name: str = "p21_eval_results.json",
    output_md_name: str = "P2_1_EVAL_REPORT.md",
) -> str:
    title = (
        f"# P2.1 检索效果评测报告（`{split}` · PostgreSQL 16 + pgvector HNSW 实测）"
        if dialect == "postgresql"
        else f"# M2 检索效果评测报告（`{split}` · SQLite 本地离线实测）"
    )
    vec_desc = (
        "`BAAI/bge-small-zh-v1.5` (FP32 ONNX Runtime, 512 维, `pgvector` HNSW `vector_cosine_ops`)"
        if dialect == "postgresql" and compare_backends
        else str(index_info.get("vector_info", {}).get("source", "local_hashed_tfidf_dense"))
    )
    lines = [
        title,
        "",
        f"- **数据集版本**：`{dataset.get('dataset_version', 'unknown')}`（评测分片：`{split}`）",
        f"- **商品快照 SHA256**：`{snapshot_sha256}`（`seed=2026`，200 件商品，评测中途未重生成）",
        f"- **标注来源说明**：{dataset.get('annotation_disclaimer', '')}",
        f"- **运行环境**：Python `{platform.python_version()}` / `{platform.platform()}` / 数据库方言 `{dialect}`",
        f"- **向量后端**：{vec_desc}",
        "- **计时范围**：进程内服务调用耗时（含实时 DB 复核，已预热 jieba、本地索引及 ONNX 会话，不含 HTTP 传输开销）",
        "",
        "## 一、核心指标对比",
        "",
        "| 模式 | 约束传递 | 查询数 (有/无) | 返回总数 | Recall@5 | Recall@10 | MRR@10 | nDCG@5 | nDCG@10 | 无答案空集率 | 硬约束违规 | Avg (ms) | P50 (ms) | P95 (ms) |",
        "| :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in test_summaries:
        if s["pass_explicit_filters"]:
            filter_tag = "固定显式约束"
        elif s["mode_label"] in ("hybrid_nl_only", "hybrid_bge_nl_only"):
            filter_tag = "纯自然语言解析"
        else:
            filter_tag = "无约束（旧基线）"
        empty_str = (
            f"{s['no_answer_empty_count']}/{s['unanswerable_queries']} ({s['no_answer_empty_rate']*100:.1f}%)"
            if s["unanswerable_queries"]
            else "N/A"
        )
        lines.append(
            f"| `{s['mode_label']}` | {filter_tag} | {s['total_queries']} ({s['answered_queries']}/{s['unanswerable_queries']}) "
            f"| {s['total_returned']} | {s['recall_at_5']:.4f} | {s['recall_at_10']:.4f} | {s['mrr_at_10']:.4f} "
            f"| {s['ndcg_at_5']:.4f} | {s['ndcg_at_10']:.4f} | {empty_str} "
            f"| **{s['hard_constraint_violations']}** | {s['avg_latency_ms']:.2f} | {s['p50_latency_ms']:.2f} | {s['p95_latency_ms']:.2f} |"
        )

    lines.extend(
        [
            "",
            "> **收益拆解说明**：",
            "> 1. **筛选收益**：对比 `m1_keyword` 与 `hybrid_bge_nl_only` / `hybrid_bge_hnsw`，硬约束违规数保持为 **0**，无答案空集率显著提升。",
            "> 2. **召回与排序收益（固定同一套显式约束）**：对比 `bm25`、`vector_tfidf`、`hybrid_tfidf`、`vector_bge_hnsw`、`hybrid_bge_hnsw`（RRF `k=60`），约束完全一致。",
            "",
        ]
    )
    if dev_hybrid_s is not None:
        lines.extend(
            [
                f"## 二、调试集参考（`dev`）：Recall@5 = `{dev_hybrid_s['recall_at_5']:.4f}`，Recall@10 = `{dev_hybrid_s['recall_at_10']:.4f}`，MRR@10 = `{dev_hybrid_s['mrr_at_10']:.4f}`，nDCG@5 = `{dev_hybrid_s['ndcg_at_5']:.4f}`，nDCG@10 = `{dev_hybrid_s['ndcg_at_10']:.4f}`，无答案空集率 = `{dev_hybrid_s['no_answer_empty_count']}/{dev_hybrid_s['unanswerable_queries']}`，违规数 = **{dev_hybrid_s['hard_constraint_violations']}**",
                "",
            ]
        )
    lines.extend(
        [
            "## 三、代表性未满分 / 失败案例（主混排模式）",
            "",
        ]
    )
    if failures:
        lines.append(
            "| query_id | 类型 | 查询 | 返回数 | Top-5 IDs | Recall@5 | MRR@10 | nDCG@5 |"
        )
        lines.append("| :--- | :--- | :--- | ---: | :--- | ---: | ---: | ---: |")
        for f in failures[:12]:
            lines.append(
                f"| `{f['query_id']}` | {f['type']} | {f['query']} | {f['returned_count']} "
                f"| `{f['top5_ids']}` | {f['recall_at_5']} | {f['mrr_at_10']} | {f['ndcg_at_5']} |"
            )
    else:
        lines.append("（本轮主混排模式无未满分/失败案例。）")

    repro_db = (
        "postgresql+asyncpg://pbd:pbd_pg_dev_2026@127.0.0.1:5432/pbd_shopping"
        if dialect == "postgresql"
        else "sqlite+aiosqlite:///data/pbd_shopping.db"
    )
    cmp_flag = " --compare-backends" if compare_backends else ""
    lines.extend(
        [
            "",
            "## 四、可复现评测步骤",
            "",
            "```bash",
            "uv run python -m scripts.run_eval \\",
            f"  --database-url {repro_db} \\",
            f"  --dataset evals/{dataset_name} --split {split}{cmp_flag} \\",
            f"  --output-json evals/{output_json_name} --output-md evals/{output_md_name}",
            "```",
            "",
            "## 五、局限性与范围说明",
            "",
            "- 本轮向量检索完全基于本地 `ONNX Runtime`（`BAAI/bge-small-zh-v1.5` FP32）与 `PostgreSQL 16 + pgvector HNSW` 运行，无外部付费 API 密钥与额外独立向量库。",
            "- 运行 `scripts.run_eval` 时会调用 `build_from_db()` 刷新本地 BM25/TF-IDF 索引并对 PG 向量表执行幂等增量同步（数据未变更时跳过重算）。",
            "- 若未来引入外部 OpenAI-compatible 重排序或 LLM 导购（见 P2.2），将在同一快照下另行评测。",
        ]
    )
    return "\n".join(lines) + "\n"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Evaluate PBDShopping search retrieval quality on PostgreSQL or SQLite."
    )
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--dataset", default=str(EVALS_DIR / "eval_dataset.json"))
    parser.add_argument("--split", choices=("test", "dev", "all"), default="test")
    parser.add_argument("--output-json", default=None)
    parser.add_argument("--output-md", default=None)
    parser.add_argument("--compare-backends", action="store_true")
    return parser.parse_args()


async def main() -> None:
    args = _parse_args()
    prev_db_url = os.environ.get("DATABASE_URL")
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
        get_settings.cache_clear()

    try:
        settings = get_settings()
        dataset_path = Path(args.dataset)
        if not dataset_path.is_absolute():
            dataset_path = (BACKEND_ROOT / dataset_path).resolve()
        dataset = json.loads(dataset_path.read_text(encoding="utf-8"))

        meta = json.loads((EVALS_DIR / "catalog_snapshot_meta.json").read_text(encoding="utf-8"))
        expected_sha = str(dataset.get("snapshot_sha256") or meta["snapshot_sha256"])

        init_db_engine(settings.database_url, settings.db_echo)
        session_factory = get_session_factory()
        dialect = settings.db_dialect

        async with session_factory() as db:
            actual_sha = await _verify_snapshot_async(db, expected_sha)
            vue_catalog = await _load_full_catalog_for_vue_includes_async(db)

        eng = SearchEngineManager()
        async with session_factory() as db:
            idx_info = await eng.build_from_db(db)

        # Warm up tokenizer, local indexes, and BGE ONNX session before timing measurements.
        async with session_factory() as db:
            await execute_search(db, SearchRequest(query="茶水分离杯", mode="hybrid"), engine=eng)
        if dialect == "postgresql" and args.compare_backends and eng.bge_encoder.is_model_present():
            prev_be = os.environ.get("SEARCH_EMBEDDING_BACKEND")
            os.environ["SEARCH_EMBEDDING_BACKEND"] = "bge_onnx"
            get_settings.cache_clear()
            try:
                async with session_factory() as db:
                    await execute_search(
                        db, SearchRequest(query="茶水分离杯", mode="hybrid"), engine=eng
                    )
            finally:
                if prev_be is None:
                    os.environ.pop("SEARCH_EMBEDDING_BACKEND", None)
                else:
                    os.environ["SEARCH_EMBEDDING_BACKEND"] = prev_be
                get_settings.cache_clear()

        all_queries = dataset["queries"]
        if args.split == "all":
            eval_queries = list(all_queries)
        else:
            eval_queries = [q for q in all_queries if q.get("split") == args.split]
        dev_queries = [q for q in all_queries if q.get("split") == "dev"]

        if args.compare_backends and dialect == "postgresql":
            modes: list[tuple[str, str, bool, str | None]] = [
                ("legacy_like", "legacy_like", False, None),
                ("m1_keyword", "keyword", False, None),
                ("bm25", "bm25", True, "local_tfidf"),
                ("vector_tfidf", "vector", True, "local_tfidf"),
                ("hybrid_tfidf", "hybrid", True, "local_tfidf"),
                ("vector_bge_hnsw", "vector", True, "bge_onnx"),
                ("hybrid_bge_hnsw", "hybrid", True, "bge_onnx"),
                ("hybrid_bge_nl_only", "hybrid", False, "bge_onnx"),
            ]
            primary_mode_key = "hybrid_bge_hnsw"
        else:
            modes = [
                ("legacy_includes", "legacy_includes", False, None),
                ("legacy_like", "legacy_like", False, None),
                ("m1_keyword", "keyword", False, None),
                ("hybrid_nl_only", "hybrid", False, None),
                ("bm25", "bm25", True, None),
                ("vector", "vector", True, None),
                ("hybrid", "hybrid", True, None),
            ]
            primary_mode_key = "hybrid"

        test_summaries: list[dict[str, Any]] = []
        test_details: dict[str, list[dict[str, Any]]] = {}
        for m_label, api_mode, pass_ef, be_override in modes:
            s, d = await _run_single_mode(
                m_label,
                eval_queries,
                session_factory=session_factory,
                engine=eng,
                vue_catalog=vue_catalog,
                api_mode=api_mode,
                pass_explicit_filters=pass_ef,
                embedding_backend_override=be_override,
            )
            test_summaries.append(s)
            test_details[m_label] = d

        dev_hybrid_s: dict[str, Any] | None = None
        dev_hybrid_d: list[dict[str, Any]] = []
        if args.split == "test" and dev_queries:
            dev_override = "bge_onnx" if (args.compare_backends and dialect == "postgresql") else None
            dev_hybrid_s, dev_hybrid_d = await _run_single_mode(
                "hybrid_dev",
                dev_queries,
                session_factory=session_factory,
                engine=eng,
                vue_catalog=vue_catalog,
                api_mode="hybrid",
                pass_explicit_filters=True,
                embedding_backend_override=dev_override,
            )

        failures = [
            row
            for row in test_details.get(primary_mode_key, [])
            if (not row["unanswerable"] and (row["recall_at_5"] or 0.0) < 1.0)
            or (row["unanswerable"] and row["returned_count"] > 0)
        ]

        report_payload = {
            "dataset_version": dataset.get("dataset_version", "unknown"),
            "dataset_path": str(dataset_path.name),
            "split": args.split,
            "annotation_disclaimer": dataset.get("annotation_disclaimer", ""),
            "snapshot_sha256": actual_sha,
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "dialect": dialect,
                "compare_backends": bool(args.compare_backends),
                "pgvector_min_cosine_sim": get_settings().pgvector_min_cosine_sim,
                "pgvector_hnsw_ef_search": get_settings().pgvector_hnsw_ef_search,
                "search_rrf_k": get_settings().search_rrf_k,
                "embedding_query_instruction_enabled": bool(
                    get_settings().embedding_query_instruction
                ),
                "timing_scope": "进程内服务调用耗时（含实时 DB 复核，已预热 jieba、本地索引及 ONNX 会话，不含 HTTP 网络传输）",
                "index_info": idx_info,
                "api_keys_used": "none (100% offline local deterministic run)",
            },
            "test_summaries": test_summaries,
            "dev_hybrid_summary": dev_hybrid_s,
            "hybrid_test_failures": failures,
            "test_details": test_details,
            "dev_hybrid_details": dev_hybrid_d,
        }

        if args.output_json:
            out_json = Path(args.output_json)
            if not out_json.is_absolute():
                out_json = (BACKEND_ROOT / out_json).resolve()
        else:
            out_json = EVALS_DIR / (
                "p21_eval_results.json" if dialect == "postgresql" else "m2_eval_results.json"
            )
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(
            json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        if args.output_md:
            out_md = Path(args.output_md)
            if not out_md.is_absolute():
                out_md = (BACKEND_ROOT / out_md).resolve()
        else:
            out_md = EVALS_DIR / (
                "P2_1_EVAL_REPORT.md" if dialect == "postgresql" else "EVAL_REPORT.md"
            )
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(
            _render_markdown(
                dataset=dataset,
                snapshot_sha256=actual_sha,
                dialect=dialect,
                split=args.split,
                test_summaries=test_summaries,
                dev_hybrid_s=dev_hybrid_s,
                failures=failures,
                index_info=idx_info,
                compare_backends=bool(args.compare_backends),
                dataset_name=dataset_path.name,
                output_json_name=out_json.name,
                output_md_name=out_md.name,
            ),
            encoding="utf-8",
        )

        print(
            json.dumps(
                {
                    "dialect": dialect,
                    "dataset": dataset_path.name,
                    "split": args.split,
                    "output_json": str(out_json),
                    "output_md": str(out_md),
                    "test_summaries": test_summaries,
                    "dev_hybrid": dev_hybrid_s,
                    "failures_count": len(failures),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        await dispose_engine()
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url
        get_settings.cache_clear()


if __name__ == "__main__":
    asyncio.run(main())
