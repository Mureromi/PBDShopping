from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = BACKEND_ROOT / "data" / "pbd_shopping.db"
EVALS_DIR = BACKEND_ROOT / "evals"


def _load_catalog(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            """
            SELECT p.ProductID, p.CategoryID, c.CategoryName, p.ProductName,
                   p.Description, p.Price, COALESCE(i.available, 0), p.IsActive
            FROM product p
            JOIN productcategory c ON p.CategoryID = c.CategoryID
            LEFT JOIN inventory i ON p.ProductID = i.product_id
            ORDER BY p.ProductID
            """
        ).fetchall()
        specs_rows = conn.execute(
            "SELECT product_id, spec_key, spec_value FROM product_spec ORDER BY product_id, spec_id"
        ).fetchall()
    finally:
        conn.close()

    specs_map: dict[int, list[str]] = {}
    for pid, k, v in specs_rows:
        specs_map.setdefault(int(pid), []).append(f"{k}:{v}")

    return [
        {
            "product_id": int(r[0]),
            "category_id": int(r[1]),
            "category_name": str(r[2]),
            "name": str(r[3]),
            "description": str(r[4]),
            "price_cents": int(r[5]),
            "available": int(r[6]),
            "is_active": bool(r[7]),
            "specs_text": " ".join(specs_map.get(int(r[0]), [])),
        }
        for r in rows
    ]


def _check_constraints(item: dict, c: dict) -> bool:
    if not item["is_active"]:
        return False
    if c.get("in_stock_only") and item["available"] <= 0:
        return False
    excl = set(c.get("exclude_categories") or [])
    if item["category_name"] in excl:
        return False
    cids = c.get("category_ids") or []
    if cids and item["category_id"] not in cids:
        return False
    if c.get("max_price_cents") is not None:
        if c.get("max_price_inclusive", True):
            if item["price_cents"] > c["max_price_cents"]:
                return False
        elif item["price_cents"] >= c["max_price_cents"]:
            return False
    if c.get("min_price_cents") is not None:
        if c.get("min_price_inclusive", True):
            if item["price_cents"] < c["min_price_cents"]:
                return False
        elif item["price_cents"] <= c["min_price_cents"]:
            return False
    return True


def _pick_relevant(catalog: list[dict], keywords: list[str], constraints: dict, strict_ids: list[int] | None = None) -> dict[str, int]:
    grades: dict[str, int] = {}
    strict_set = set(strict_ids or [])
    for item in catalog:
        if not _check_constraints(item, constraints):
            continue
        pid = item["product_id"]
        if pid in strict_set:
            grades[str(pid)] = 2
            continue
        haystack = f"{item['name']} {item['category_name']} {item['description']} {item['specs_text']}".lower()
        name_l = item["name"].lower()
        hits = sum(1 for kw in keywords if kw.lower() in haystack)
        name_hits = sum(1 for kw in keywords if kw.lower() in name_l)
        if hits >= max(1, len(keywords)) or (name_hits >= 1 and hits >= 1):
            grades[str(pid)] = 2 if name_hits >= 1 and hits >= len(keywords) else 1
    return grades


def build_dataset() -> tuple[dict, dict]:
    catalog = _load_catalog(DB_PATH)
    snapshot_hash = hashlib.sha256(
        json.dumps(
            [
                (x["product_id"], x["category_id"], x["price_cents"], x["available"], x["is_active"])
                for x in catalog
            ],
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()

    cat_counts: dict[str, int] = {}
    for x in catalog:
        cat_counts[x["category_name"]] = cat_counts.get(x["category_name"], 0) + 1

    snapshot_meta = {
        "seed": 2026,
        "db_path": str(DB_PATH),
        "total_products": len(catalog),
        "active_products": sum(1 for x in catalog if x["is_active"]),
        "zero_stock_products": sum(1 for x in catalog if x["available"] == 0),
        "min_product_id": min(x["product_id"] for x in catalog),
        "max_product_id": max(x["product_id"] for x in catalog),
        "category_counts": cat_counts,
        "snapshot_sha256": snapshot_hash,
    }

    # Define 20 dev + 40 frozen test queries covering all required categories.
    specs: list[tuple[str, str, str, str, list[str], dict, list[int] | None, bool, str]] = [
        # --- DEV SPLIT (20 queries: allowed for parameter inspection) ---
        ("dev_01", "dev", "exact", "350 mL 茶水分离杯", ["350", "茶水分离"], {}, [101], False, "空格与单位格式差异"),
        ("dev_02", "dev", "exact", "竹木公道杯 300mL", ["竹木公道杯"], {}, [102], False, "精确商品名查找（缺图样本）"),
        ("dev_03", "dev", "exact", "旗舰降噪耳机 X900", ["X900", "耳机"], {}, [401], False, "精确型号查找"),
        ("dev_04", "dev", "exact", "S0210", ["S0210"], {}, [1027], False, "商品编码查找"),
        ("dev_05", "dev", "scene", "防漏硅胶圈", ["防漏硅胶圈"], {}, [103], False, "仅描述命中（零库存）"),
        ("dev_06", "dev", "scene", "茶水分离方便携带", ["茶水分离", "携带"], {}, [101, 1006], False, "描述短语场景"),
        ("dev_07", "dev", "scene", "防潮铝罐红茶", ["铝罐", "红茶"], {}, [301], False, "跨名称与描述组合"),
        ("dev_08", "dev", "scene", "主动降噪长续航耳机", ["降噪", "续航"], {}, [401, 1118, 1126], False, "功能诉求组合"),
        ("dev_09", "dev", "constraint", "160元以内的茶", ["茶"], {"max_price_cents": 16000, "max_price_inclusive": True}, [101, 102, 1014, 1016, 1027, 1028, 1034], False, "预算上限含边界"),
        ("dev_10", "dev", "constraint", "200元以内不要保健品 茶", ["茶"], {"max_price_cents": 20000, "max_price_inclusive": True, "exclude_categories": ["保健品"]}, [101, 102, 301, 302], False, "预算+排除保健品"),
        ("dev_11", "dev", "constraint", "仅看有货 防漏硅胶圈", ["防漏硅胶圈"], {"in_stock_only": True}, None, True, "仅看有货排除唯一零库存#103"),
        ("dev_12", "dev", "constraint", "不超过200元的保温杯", ["保温杯"], {"max_price_cents": 20000, "max_price_inclusive": True}, [104], False, "精确200.00边界入选"),
        ("dev_13", "dev", "constraint", "158元以内的草本茶多酚", ["草本茶多酚"], {"max_price_cents": 15800, "max_price_inclusive": True}, [201], False, "158.00元含边界入选"),
        ("dev_14", "dev", "constraint", "低于158元的草本茶多酚", ["草本茶多酚"], {"max_price_cents": 15800, "max_price_inclusive": False}, None, True, "严格小于158.00排除#201"),
        ("dev_15", "dev", "constraint", "有货的 瑜伽垫", ["瑜伽垫"], {"in_stock_only": True}, [1131, 1139, 1147], False, "运动品类有货筛选"),
        ("dev_16", "dev", "category", "快充头", ["快充"], {"category_ids": [1043000]}, [1111, 1119, 1127], False, "数码分类限定"),
        ("dev_17", "dev", "category", "维生素", ["维生素"], {"category_ids": [10990001]}, None, False, "保健品分类限定"),
        ("dev_18", "dev", "no_answer", "10元以内的旗舰降噪耳机", ["降噪耳机"], {"max_price_cents": 1000, "max_price_inclusive": True}, None, True, "超低预算无匹配"),
        ("dev_19", "dev", "no_answer", "200元以内的紫砂旅行茶具", ["紫砂"], {"max_price_cents": 20000, "max_price_inclusive": True}, None, True, "#105价格为200.01超预算"),
        ("dev_20", "dev", "no_answer", "高于500元且低于100元的茶", ["茶"], {"min_price_cents": 50000, "min_price_inclusive": False, "max_price_cents": 10000, "max_price_inclusive": False}, None, True, "价格区间冲突无解"),

        # --- FROZEN TEST SPLIT (40 queries: never tune parameters on this split) ---
        ("test_01", "test", "exact", "便携茶水分离杯 350mL", ["便携茶水分离杯"], {}, [101], False, "精确商品名"),
        ("test_02", "test", "exact", "350ml茶水分离杯", ["350", "茶水分离"], {}, [101], False, "无空格小写单位归一化"),
        ("test_03", "test", "exact", "420mL 保温杯", ["420", "保温杯"], {}, [104], False, "容量+品类"),
        ("test_04", "test", "exact", "500 mL 焖茶壶", ["500", "焖茶壶"], {}, [103], False, "容量单位含空格"),
        ("test_05", "test", "exact", "正山小种红茶 250g", ["正山小种", "250"], {}, [301], False, "茶名+克重"),
        ("test_06", "test", "exact", "碧螺春 120g", ["碧螺春", "120"], {}, [302], False, "茶名+克重"),
        ("test_07", "test", "exact", "深海鱼油 120粒", ["深海鱼油", "120粒"], {}, [202], False, "保健品规格精确查"),
        ("test_08", "test", "exact", "紫砂旅行茶具", ["紫砂旅行茶具"], {}, [105], False, "精准名称"),
        ("test_09", "test", "exact", "S0006", ["S0006"], {}, [1006], False, "编码查找"),
        ("test_10", "test", "exact", "65W氮化镓快充头", ["65W", "快充"], {}, [1111, 1119, 1127], False, "功率规格"),
        ("test_11", "test", "exact", "机械键盘 87键 茶轴", ["机械键盘", "茶轴"], {}, [1113, 1121, 1129], False, "多词规格"),
        ("test_12", "test", "exact", "DHA EPA 鱼油", ["DHA", "EPA"], {}, [202], False, "描述英文成分词"),
        ("test_13", "test", "scene", "坐高铁泡茶，放包里别漏", ["茶", "防漏", "包"], {}, [101], False, "典型口语场景"),
        ("test_14", "test", "scene", "送给爱喝茶的长辈的礼盒", ["喝茶", "长辈", "礼盒"], {}, [301, 201], False, "送礼场景"),
        ("test_15", "test", "scene", "能放进通勤背包的茶杯", ["背包", "茶"], {}, [101, 104], False, "尺寸适配场景"),
        ("test_16", "test", "scene", "滴水不漏的外出茶壶", ["滴水不漏"], {}, [103], False, "描述语义词"),
        ("test_17", "test", "scene", "双设备切换降噪耳机", ["双设备", "降噪"], {}, [401], False, "描述特性词"),
        ("test_18", "test", "scene", "高纯度鱼油软胶囊", ["高纯度", "鱼油"], {}, [202], False, "保健品描述特征"),
        ("test_19", "test", "scene", "出差登机便携个护", ["出差登机", "便携"], {}, None, False, "个护出行场景"),
        ("test_20", "test", "scene", "不占空间的运动健身器材", ["运动", "不占空间"], {}, None, False, "运动场景"),
        ("test_21", "test", "scene", "松烟蜜香传统工艺红茶", ["松烟蜜香"], {}, [301], False, "描述风味特征"),
        ("test_22", "test", "scene", "清香鲜爽小袋分装新茶", ["清香鲜爽", "新茶"], {}, [302], False, "描述特征"),
        ("test_23", "test", "constraint", "找 160 元以内、有货的茶，不要保健品", ["茶"], {"max_price_cents": 16000, "max_price_inclusive": True, "in_stock_only": True, "exclude_categories": ["保健品"]}, [101, 102, 1014, 1016, 1027, 1028, 1034], False, "PM核心演示句"),
        ("test_24", "test", "constraint", "排除保健品 草本茶多酚", ["草本茶多酚"], {"exclude_categories": ["保健品"]}, None, True, "排除保健品后#201必须消失"),
        ("test_25", "test", "constraint", "不要保健品 送爱喝茶的长辈", ["长辈", "喝茶"], {"exclude_categories": ["保健品"]}, [301], False, "保留#301排除#201"),
        ("test_26", "test", "constraint", "157.99元以内的草本茶多酚", ["草本茶多酚"], {"max_price_cents": 15799, "max_price_inclusive": True}, None, True, "差1分钱排除#201"),
        ("test_27", "test", "constraint", "200.01元以内的紫砂旅行茶具", ["紫砂"], {"max_price_cents": 20001, "max_price_inclusive": True}, [105], False, "恰好命中200.01边界#105"),
        ("test_28", "test", "constraint", "低于200元的保温杯", ["保温杯"], {"max_price_cents": 20000, "max_price_inclusive": False}, None, True, "严格低于200.00排除#104"),
        ("test_29", "test", "constraint", "有货的红茶礼盒", ["红茶", "礼盒"], {"in_stock_only": True}, [301], False, "有货茶礼"),
        ("test_30", "test", "constraint", "100元以内的有货茶叶", ["茶"], {"max_price_cents": 10000, "max_price_inclusive": True, "in_stock_only": True}, [102, 1027, 1028, 1034], False, "100元内有货"),
        ("test_31", "test", "constraint", "90元以内的瑜伽垫", ["瑜伽垫"], {"max_price_cents": 9000, "max_price_inclusive": True}, [1147], False, "价格过滤只留#1147"),
        ("test_32", "test", "constraint", "100元以内的机械键盘", ["机械键盘"], {"max_price_cents": 10000, "max_price_inclusive": True}, [1129], False, "价格过滤只留#1129"),
        ("test_33", "test", "constraint", "只要有货的茶具", ["茶具"], {"in_stock_only": True}, [1001, 1009, 1017], False, "过滤掉缺货款"),
        ("test_34", "test", "constraint", "排除数码 耳机", ["耳机"], {"exclude_categories": ["数码"]}, None, True, "排除数码后无耳机"),
        ("test_35", "test", "category", "益生菌", ["益生菌"], {"category_ids": [10990001]}, None, False, "保健品分类内检索"),
        ("test_36", "test", "category", "奶瓶", ["奶瓶"], {"category_ids": [1011000]}, None, False, "母婴分类内检索"),
        ("test_37", "test", "no_answer", "10 元以内的全新旗舰手机", ["旗舰手机"], {"max_price_cents": 1000, "max_price_inclusive": True}, None, True, "无匹配空集测试"),
        ("test_38", "test", "no_answer", "有货的西洋参枸杞元气礼盒", ["西洋参枸杞"], {"in_stock_only": True}, None, True, "#203零库存应无解"),
        ("test_39", "test", "no_answer", "只要保健品但不要保健品", ["保健品"], {"category_ids": [10990001], "exclude_categories": ["保健品"]}, None, True, "类目冲突无解"),
        ("test_40", "test", "no_answer", "量子纠缠时光机", ["量子纠缠时光机"], {}, None, True, "目录外词无匹配"),
    ]

    queries = []
    for qid, split, qtype, qtext, kws, constraints, strict_ids, unanswerable, note in specs:
        if unanswerable:
            rel: dict[str, int] = {}
        else:
            rel = _pick_relevant(catalog, kws, constraints, strict_ids=strict_ids)
            if not rel:
                raise AssertionError(f"Query {qid} ({qtext}) unexpectedly matched 0 catalog items!")
        queries.append(
            {
                "query_id": qid,
                "split": split,
                "type": qtype,
                "query": qtext,
                "expected_constraints": constraints,
                "relevant_grades": rel,
                "unanswerable": unanswerable,
                "notes": note,
                "annotation_source": "machine_initial_draft_pending_human_review",
            }
        )

    assert len(queries) == 60
    assert sum(1 for q in queries if q["split"] == "dev") == 20
    assert sum(1 for q in queries if q["split"] == "test") == 40

    dataset = {
        "dataset_version": "m2-v1.0-frozen",
        "snapshot_sha256": snapshot_hash,
        "annotation_disclaimer": "由脚本基于 seed=2026 固定商品目录初标生成，待人工复核后可升级为 human_verified。",
        "split_counts": {"dev": 20, "test": 40},
        "queries": queries,
    }
    return snapshot_meta, dataset


if __name__ == "__main__":
    EVALS_DIR.mkdir(parents=True, exist_ok=True)
    meta, dataset = build_dataset()
    (EVALS_DIR / "catalog_snapshot_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (EVALS_DIR / "eval_dataset.json").write_text(
        json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("Snapshot SHA256:", meta["snapshot_sha256"])
    print("Total queries:", len(dataset["queries"]), "split:", dataset["split_counts"])
    print("Answered test:", sum(1 for q in dataset["queries"] if q["split"] == "test" and not q["unanswerable"]))
    print("Unanswerable test:", sum(1 for q in dataset["queries"] if q["split"] == "test" and q["unanswerable"]))
