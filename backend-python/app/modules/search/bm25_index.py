from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import jieba
from rank_bm25 import BM25Okapi

from app.modules.search.parser import normalize_units

STOPWORDS: frozenset[str] = frozenset(
    {
        "的", "了", "和", "与", "或", "及", "把", "在", "是", "有", "找", "帮", "我",
        "想", "给", "件", "个", "款", "一下", "一点", "推荐", "什么", "哪些", "可以",
        "能", "吧", "啊", "呢", "吗", "别", "不要", "不", "里", "中",
    }
)

_TOKEN_FILTER = re.compile(r"^[0-9a-zA-Z\u4e00-\u9fff]+$")

# Generic domain compound words so jieba preserves technical/product terms instead of
# splitting e.g. "茶轴" (keyboard switch) into "茶" + "轴".
CUSTOM_DOMAIN_TERMS: tuple[str, ...] = (
    "茶轴", "红轴", "青轴", "黑轴", "机械键盘",
    "保温杯", "焖茶壶", "茶水分离", "茶水分离杯", "公道杯", "茶具",
    "茶多酚", "西洋参", "黑枸杞", "花青素", "益生菌",
    "正山小种", "碧螺春", "铁观音", "龙井", "老白茶", "冷泡茶",
    "红茶", "绿茶", "白茶", "乌龙茶", "熟茶", "生茶", "新茶", "花茶",
    "氮化镓", "降噪耳机", "护手霜", "洗发水", "洁面乳", "瑜伽垫",
    "时光机",
)

# Protected compound words whose sub-characters (e.g. "茶" inside "茶轴") must NOT be emitted
# as standalone tokens.
PROTECTED_COMPOUNDS: frozenset[str] = frozenset({"茶轴", "红轴", "青轴", "黑轴"})

_JIEBA_READY = False


def warmup_tokenizer() -> None:
    """Eagerly load jieba dictionary and register domain compound terms once at startup."""
    global _JIEBA_READY
    if _JIEBA_READY:
        return
    for term in CUSTOM_DOMAIN_TERMS:
        jieba.add_word(term, freq=100000)
    # Trigger dictionary build immediately so first user query stays fast.
    list(jieba.cut("预热分词词典"))
    _JIEBA_READY = True


def tokenize_chinese(text: str) -> list[str]:
    """Tokenize Chinese + English/model/unit strings cleanly with domain compounds preserved."""
    warmup_tokenizer()
    norm = normalize_units((text or "").lower())
    if not norm.strip():
        return []

    tokens: list[str] = []
    seen_raw: list[str] = []
    # Use exact mode first for protected compounds, then search-mode split only on non-protected tokens.
    for seg in jieba.cut(norm, cut_all=False):
        s = seg.strip()
        if not s:
            continue
        if s in PROTECTED_COMPOUNDS:
            tokens.append(s)
            seen_raw.append(s)
            continue
        for tok in jieba.cut_for_search(s):
            t = tok.strip()
            if not t or t in STOPWORDS or not _TOKEN_FILTER.match(t):
                continue
            tokens.append(t)
            seen_raw.append(t)
            # Preserve recall for genuine tea/teaware compounds (e.g. 红茶/熟茶/茶水分离杯/茶叶)
            # while NEVER doing this for PROTECTED_COMPOUNDS (e.g. 茶轴 keyboard switches).
            if (
                len(t) >= 2
                and "茶" in t
                and s not in PROTECTED_COMPOUNDS
                and t not in PROTECTED_COMPOUNDS
                and t != "茶多酚"
            ):
                tokens.append("茶")
                seen_raw.append("茶")

    # Also add compact alphanumeric unit codes (e.g. "350ml", "x900", "250g")
    for tok in re.findall(r"[0-9a-z]+", norm):
        if len(tok) >= 2 and tok not in seen_raw:
            tokens.append(tok)

    return tokens


@dataclass
class IndexedDocument:
    product_id: int
    version: int
    name: str
    category_name: str
    description: str
    specs_text: str

    @property
    def combined_text(self) -> str:
        # Boost name & category slightly by repeating once in lexical index.
        return f"{self.name} {self.name} {self.category_name} {self.description} {self.specs_text}"


class BM25SearchIndex:
    """In-memory BM25 index persisted as JSON metadata for reproducible offline runs."""

    INDEX_FILENAME = "bm25_index.json"
    INDEX_VERSION = "jieba-bm25-v1.1"

    def __init__(self) -> None:
        self.doc_ids: list[int] = []
        self.tokenized_corpus: list[list[str]] = []
        self.bm25: BM25Okapi | None = None
        self.doc_count: int = 0
        self.ready: bool = False

    def build_and_save(self, docs: list[IndexedDocument], index_dir: Path) -> None:
        index_dir.mkdir(parents=True, exist_ok=True)
        doc_ids: list[int] = []
        corpus: list[list[str]] = []
        for doc in docs:
            doc_ids.append(doc.product_id)
            corpus.append(tokenize_chinese(doc.combined_text))

        self.doc_ids = doc_ids
        self.tokenized_corpus = corpus
        self.bm25 = BM25Okapi(corpus) if corpus else None
        self.doc_count = len(doc_ids)
        self.ready = True

        payload = {
            "version": self.INDEX_VERSION,
            "doc_count": self.doc_count,
            "doc_ids": self.doc_ids,
            "tokenized_corpus": self.tokenized_corpus,
        }
        (index_dir / self.INDEX_FILENAME).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def load(self, index_dir: Path) -> bool:
        path = index_dir / self.INDEX_FILENAME
        if not path.exists():
            self.ready = False
            return False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("version") != self.INDEX_VERSION:
                self.ready = False
                self.bm25 = None
                return False
            doc_ids = [int(x) for x in payload["doc_ids"]]
            corpus = payload["tokenized_corpus"]
            if len(doc_ids) != len(corpus):
                raise ValueError("Corrupted BM25 index: length mismatch")
            self.doc_ids = doc_ids
            self.tokenized_corpus = corpus
            self.bm25 = BM25Okapi(corpus) if corpus else None
            self.doc_count = len(doc_ids)
            self.ready = True
            return True
        except Exception:
            self.ready = False
            self.bm25 = None
            return False

    def search(self, query: str, top_k: int = 30) -> list[tuple[int, float]]:
        if not self.ready:
            raise RuntimeError("BM25 text index unavailable")
        if not self.bm25 or not self.doc_ids:
            return []
        q_tokens = tokenize_chinese(query)
        if not q_tokens:
            return []

        scores = self.bm25.get_scores(q_tokens)
        ranked = sorted(
            ((self.doc_ids[i], float(scores[i])) for i in range(len(self.doc_ids)) if scores[i] > 0.0),
            key=lambda pair: (-pair[1], pair[0]),
        )
        return ranked[:top_k]
