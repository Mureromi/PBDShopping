from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.money import cents_to_yuan_str, yuan_to_cents

# Supported explicit filter keys in POST /api/v1/search.
SUPPORTED_FILTER_KEYS: frozenset[str] = frozenset(
    {
        "max_price",
        "max_price_inclusive",
        "min_price",
        "min_price_inclusive",
        "exclude_categories",
        "category_ids",
        "in_stock_only",
    }
)

# Normalize common unit spacing and casing so "350 mL" matches "350ml".
_UNIT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|l|g|kg|w|db|mm|cm|粒|件|袋|盒|瓶|罐|克|毫升)", re.IGNORECASE)

_NUM = r"(\d+(?:\.\d{1,2})?)"
_CURRENCY = r"(?:元|块|rmb|¥)?"

# Exclusive upper bounds: "低于158元", "少于158元", "小于158元", "不到158元", "<158"
_MAX_EXCL_PATTERNS = [
    re.compile(rf"(?:低于|少于|小于|不到)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
    re.compile(rf"<\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
]

# Inclusive upper bounds: "160元以内", "不超过160元", "最多160元", "<=160", "≤160", "160元及以下"
_MAX_INCL_PATTERNS = [
    re.compile(rf"(?:不超过|最多|至多|预算)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
    re.compile(rf"{_NUM}\s*(?:元|块|rmb)\s*(?:以内|及以下|以下|内)", re.IGNORECASE),
    re.compile(rf"(?:<=|≤)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
]

# Exclusive lower bounds: "高于500元", "大于500元", "超过500元", ">500"
_MIN_EXCL_PATTERNS = [
    re.compile(rf"(?:高于|大于|超过)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
    re.compile(rf">\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
]

# Inclusive lower bounds: "500元以上", "不少于500元", "至少500元", ">=500", "≥500"
_MIN_INCL_PATTERNS = [
    re.compile(rf"(?:不少于|至少|最低)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
    re.compile(rf"{_NUM}\s*(?:元|块|rmb)\s*(?:以上|及以上|起)", re.IGNORECASE),
    re.compile(rf"(?:>=|≥)\s*{_NUM}\s*{_CURRENCY}", re.IGNORECASE),
]

_STOCK_PATTERN = re.compile(r"(?:仅看有货|只要有货|有现货|现货|有货的|有货)")
_NEG_PREFIX = r"(?:不要|别推荐|别要|别买|排除|不含|剔除|去掉|不要推荐|不看)"
_POS_PREFIX = r"(?:只要|仅看|仅限|只在|只看)"

_LEAD_VERBS = re.compile(r"^(?:帮我|请帮我|我想|想|给我|我要|找一下|找一件|找一款|找|搜索|搜一下|搜|挑选|挑一件|挑)\s*")
_PUNCT_CLEAN = re.compile(r"[，,。、；;！!？?]+")


def normalize_units(text: str) -> str:
    """Normalize unit expressions like '350 mL' -> '350ml' and '250 g' -> '250g'."""
    def _repl(match: re.Match[str]) -> str:
        num = match.group(1)
        unit = match.group(2).lower()
        return f"{num}{unit}"

    return _UNIT_PATTERN.sub(_repl, text)


@dataclass
class ParsedSearchConstraints:
    raw_query: str
    text_query: str
    normalized_query: str
    max_price_cents: int | None = None
    max_price_inclusive: bool = True
    min_price_cents: int | None = None
    min_price_inclusive: bool = True
    exclude_categories: list[str] = field(default_factory=list)
    exclude_category_ids: list[int] = field(default_factory=list)
    category_ids: list[int] = field(default_factory=list)
    in_stock_only: bool = False
    conflict: str | None = None
    parsed_notes: list[str] = field(default_factory=list)

    def to_applied_filters(self, cat_id_to_name: dict[int, str]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.max_price_cents is not None:
            out["max_price"] = cents_to_yuan_str(self.max_price_cents)
            out["max_price_inclusive"] = self.max_price_inclusive
        if self.min_price_cents is not None:
            out["min_price"] = cents_to_yuan_str(self.min_price_cents)
            out["min_price_inclusive"] = self.min_price_inclusive
        if self.exclude_categories:
            out["exclude_categories"] = list(dict.fromkeys(self.exclude_categories))
        if self.category_ids:
            out["category_ids"] = list(dict.fromkeys(self.category_ids))
            out["category_names"] = [cat_id_to_name.get(cid, str(cid)) for cid in out["category_ids"]]
        if self.in_stock_only:
            out["in_stock_only"] = True
        return out

    def has_any_filter(self) -> bool:
        return bool(
            self.max_price_cents is not None
            or self.min_price_cents is not None
            or self.exclude_categories
            or self.exclude_category_ids
            or self.category_ids
            or self.in_stock_only
        )


def _tighten_max(
    cur_cents: int | None,
    cur_incl: bool,
    new_cents: int,
    new_incl: bool,
) -> tuple[int, bool]:
    if cur_cents is None:
        return new_cents, new_incl
    if new_cents < cur_cents:
        return new_cents, new_incl
    if new_cents == cur_cents:
        return cur_cents, (cur_incl and new_incl)
    return cur_cents, cur_incl


def _tighten_min(
    cur_cents: int | None,
    cur_incl: bool,
    new_cents: int,
    new_incl: bool,
) -> tuple[int, bool]:
    if cur_cents is None:
        return new_cents, new_incl
    if new_cents > cur_cents:
        return new_cents, new_incl
    if new_cents == cur_cents:
        return cur_cents, (cur_incl and new_incl)
    return cur_cents, cur_incl


def parse_query_and_filters(
    raw_query: str,
    explicit_filters: dict[str, Any] | None,
    category_map: dict[str, int],
) -> ParsedSearchConstraints:
    """Rule-first Chinese query parser merging natural-language constraints with explicit filters.

    category_map maps CategoryName -> CategoryID (loaded live from SQLite).
    """
    q = (raw_query or "").strip()
    residual = q
    notes: list[str] = []

    max_cents: int | None = None
    max_incl = True
    min_cents: int | None = None
    min_incl = True
    excl_names: list[str] = []
    incl_cat_ids: list[int] = []
    in_stock_only = False

    # 1. Extract natural-language price bounds (exclusive BEFORE inclusive so "低于158元" isn't shadowed)
    for pat in _MAX_EXCL_PATTERNS:
        for m in pat.finditer(residual):
            val = yuan_to_cents(m.group(1))
            max_cents, max_incl = _tighten_max(max_cents, max_incl, val, False)
            notes.append(f"预算 < ¥{cents_to_yuan_str(val)}")
        residual = pat.sub(" ", residual)

    for pat in _MAX_INCL_PATTERNS:
        for m in pat.finditer(residual):
            val = yuan_to_cents(m.group(1))
            max_cents, max_incl = _tighten_max(max_cents, max_incl, val, True)
            notes.append(f"预算 ≤ ¥{cents_to_yuan_str(val)}")
        residual = pat.sub(" ", residual)

    for pat in _MIN_EXCL_PATTERNS:
        for m in pat.finditer(residual):
            val = yuan_to_cents(m.group(1))
            min_cents, min_incl = _tighten_min(min_cents, min_incl, val, False)
            notes.append(f"预算 > ¥{cents_to_yuan_str(val)}")
        residual = pat.sub(" ", residual)

    for pat in _MIN_INCL_PATTERNS:
        for m in pat.finditer(residual):
            val = yuan_to_cents(m.group(1))
            min_cents, min_incl = _tighten_min(min_cents, min_incl, val, True)
            notes.append(f"预算 ≥ ¥{cents_to_yuan_str(val)}")
        residual = pat.sub(" ", residual)

    # 2. Extract stock constraint
    if _STOCK_PATTERN.search(residual):
        in_stock_only = True
        notes.append("仅看有货")
        residual = _STOCK_PATTERN.sub(" ", residual)

    # 3. Extract category negations and explicit positive scopes using live category names
    # Sort longest-first to avoid partial overlaps.
    sorted_cat_names = sorted(category_map.keys(), key=len, reverse=True)
    for cname in sorted_cat_names:
        neg_pat = re.compile(rf"{_NEG_PREFIX}\s*{re.escape(cname)}(?:类目|分类|商品)?")
        if neg_pat.search(residual):
            if cname not in excl_names:
                excl_names.append(cname)
                notes.append(f"排除分类:{cname}")
            residual = neg_pat.sub(" ", residual)

        pos_pat = re.compile(rf"{_POS_PREFIX}\s*{re.escape(cname)}(?:类目|分类|商品)?")
        if pos_pat.search(residual):
            cid = category_map[cname]
            if cid not in incl_cat_ids:
                incl_cat_ids.append(cid)
                notes.append(f"限定分类:{cname}")
            residual = pos_pat.sub(" ", residual)

    # 4. Merge explicit structured filters conservatively (tightest intersection)
    if explicit_filters:
        if explicit_filters.get("max_price") is not None:
            ef_max = yuan_to_cents(str(explicit_filters["max_price"]))
            ef_max_incl = bool(explicit_filters.get("max_price_inclusive", True))
            max_cents, max_incl = _tighten_max(max_cents, max_incl, ef_max, ef_max_incl)
            op = "≤" if ef_max_incl else "<"
            notes.append(f"显式预算 {op} ¥{cents_to_yuan_str(ef_max)}")

        if explicit_filters.get("min_price") is not None:
            ef_min = yuan_to_cents(str(explicit_filters["min_price"]))
            ef_min_incl = bool(explicit_filters.get("min_price_inclusive", True))
            min_cents, min_incl = _tighten_min(min_cents, min_incl, ef_min, ef_min_incl)
            op = "≥" if ef_min_incl else ">"
            notes.append(f"显式预算 {op} ¥{cents_to_yuan_str(ef_min)}")

        if explicit_filters.get("in_stock_only"):
            in_stock_only = True

        for cname in explicit_filters.get("exclude_categories") or []:
            c_clean = str(cname).strip()
            if c_clean and c_clean not in excl_names:
                excl_names.append(c_clean)

        for raw_cid in explicit_filters.get("category_ids") or []:
            cid = int(raw_cid)
            if cid not in incl_cat_ids:
                incl_cat_ids.append(cid)

    excl_cat_ids = [category_map[c] for c in excl_names if c in category_map]

    # 5. Clean residual text query
    residual = _PUNCT_CLEAN.sub(" ", residual)
    residual = re.sub(r"\b(?:但|并且|而且|且|的|和)\b", " ", residual)
    residual = re.sub(r"\s*(?:且|但|的)\s*$", "", residual)
    residual = re.sub(r"^\s*(?:且|但|的)\s*", "", residual)
    residual = _LEAD_VERBS.sub("", residual).strip()
    residual = re.sub(r"^[的、\s]+|[的、\s]+$", "", residual)
    residual = re.sub(r"\s+", " ", residual).strip()

    # 6. Detect conflicting constraints explicitly
    conflict: str | None = None
    if (
        min_cents is not None
        and max_cents is not None
        and (min_cents > max_cents or (min_cents == max_cents and not (min_incl and max_incl)))
    ):
        conflict = (
            f"价格区间冲突：下限 {'≥' if min_incl else '>'} ¥{cents_to_yuan_str(min_cents)} "
            f"与上限 {'≤' if max_incl else '<'} ¥{cents_to_yuan_str(max_cents)} 无交集"
        )
    if conflict is None and incl_cat_ids and excl_cat_ids:
        overlap = set(incl_cat_ids) & set(excl_cat_ids)
        if overlap:
            inv_map = {v: k for k, v in category_map.items()}
            names = [inv_map.get(cid, str(cid)) for cid in sorted(overlap)]
            conflict = f"分类筛选冲突：同时要求并排除了 {', '.join(names)}"

    return ParsedSearchConstraints(
        raw_query=q,
        text_query=residual,
        normalized_query=normalize_units(residual),
        max_price_cents=max_cents,
        max_price_inclusive=max_incl,
        min_price_cents=min_cents,
        min_price_inclusive=min_incl,
        exclude_categories=excl_names,
        exclude_category_ids=excl_cat_ids,
        category_ids=incl_cat_ids,
        in_stock_only=in_stock_only,
        conflict=conflict,
        parsed_notes=notes,
    )
