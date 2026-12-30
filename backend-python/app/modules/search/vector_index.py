from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from app.modules.search.bm25_index import IndexedDocument, tokenize_chinese
from app.modules.search.parser import normalize_units

# Transparent offline synonym/intent bridge for colloquial Chinese e-commerce phrases.
# Explicitly documented as part of the local lexical-semantic dense vectorizer (NOT an LLM embedder).
INTENT_EXPANSIONS: dict[str, list[str]] = {
    "泡茶": ["茶", "茶具", "茶杯", "焖茶", "茶水分离", "茶叶"],
    "喝茶": ["茶", "茶具", "红茶", "龙井", "普洱", "白茶", "茶礼", "茶杯"],
    "高铁": ["便携", "通勤", "外出", "旅行", "防漏", "随身"],
    "放包里": ["便携", "通勤", "背包", "防漏", "纤细", "轻便"],
    "放包": ["便携", "通勤", "背包", "防漏", "轻便"],
    "别漏": ["防漏", "滴水不漏", "密封", "硅胶圈"],
    "不漏水": ["防漏", "滴水不漏", "密封", "硅胶圈"],
    "送礼": ["礼盒", "馈赠", "长辈", "茶叶礼罐", "双罐"],
    "礼物": ["礼盒", "馈赠", "长辈", "套装"],
    "长辈": ["礼盒", "茶叶", "红茶", "滋补", "保温"],
    "出差": ["便携", "旅行", "差旅", "登机", "折叠", "轻便"],
    "快速充电": ["快充", "65w", "氮化镓", "充电"],
    "健身": ["运动", "瑜伽", "哑铃", "跳绳", "训练"],
    "保湿": ["滋润", "舒缓", "护手霜", "身体乳"],
    "降噪": ["降噪", "静音", "耳机", "主动降噪"],
}


def _expand_text(text: str) -> str:
    norm = normalize_units((text or "").lower())
    extra: list[str] = []
    for phrase, syns in INTENT_EXPANSIONS.items():
        if phrase in norm:
            extra.extend(syns)
    if not extra:
        return norm
    return f"{norm} {' '.join(extra)}"


def _char_ngrams(text: str, n_min: int = 2, n_max: int = 3) -> list[str]:
    cleaned = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    grams: list[str] = []
    for n in range(n_min, n_max + 1):
        for i in range(max(0, len(cleaned) - n + 1)):
            grams.append(f"c{n}:{cleaned[i : i + n]}")
    return grams


def _feature_bucket(token: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(h, "little")
    idx = val % dim
    sign = 1.0 if ((val >> 63) & 1) == 0 else -1.0
    return idx, sign


class LocalDenseVectorIndex:
    """Offline deterministic 1024-dim dense vector index using TF-IDF weighted signed feature hashing.

    Zero downloads, zero external DB, zero paid API keys required.
    Clearly reports source='local_hashed_tfidf_dense' and version so benchmarks stay transparent.
    """

    VEC_FILENAME = "vector_index.npz"
    META_FILENAME = "vector_meta.json"
    VECTOR_SOURCE = "local_hashed_tfidf_dense"
    VECTOR_VERSION = "1.1.0"
    MIN_SIMILARITY = 0.12

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.doc_ids: list[int] = []
        self.matrix: np.ndarray | None = None
        self.idf: dict[str, float] = {}
        self.doc_count: int = 0
        self.ready: bool = False

    def _extract_features(self, text: str) -> list[str]:
        expanded = _expand_text(text)
        toks = tokenize_chinese(expanded)
        ngrams = _char_ngrams(expanded, 2, 3)
        return toks + toks + ngrams  # Weight word tokens 2x vs char n-grams

    def _encode(self, features: list[str]) -> np.ndarray:
        vec = np.zeros(self.dim, dtype=np.float32)
        if not features:
            return vec
        tf: dict[str, int] = {}
        for f in features:
            tf[f] = tf.get(f, 0) + 1
        for feat, count in tf.items():
            weight = (1.0 + np.log(float(count))) * self.idf.get(feat, 1.0)
            idx, sign = _feature_bucket(feat, self.dim)
            vec[idx] += sign * float(weight)
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return vec

    def build_and_save(self, docs: list[IndexedDocument], index_dir: Path) -> None:
        index_dir.mkdir(parents=True, exist_ok=True)
        doc_feats = [self._extract_features(doc.combined_text) for doc in docs]
        n_docs = len(docs)

        df: dict[str, int] = {}
        for feats in doc_feats:
            for f in set(feats):
                df[f] = df.get(f, 0) + 1

        self.idf = {f: float(np.log((n_docs + 1.0) / (cnt + 1.0)) + 1.0) for f, cnt in df.items()}
        self.doc_ids = [doc.product_id for doc in docs]
        if n_docs > 0:
            self.matrix = np.vstack([self._encode(feats) for feats in doc_feats]).astype(np.float32)
        else:
            self.matrix = np.zeros((0, self.dim), dtype=np.float32)
        self.doc_count = n_docs
        self.ready = True

        np.savez_compressed(
            index_dir / self.VEC_FILENAME,
            doc_ids=np.array(self.doc_ids, dtype=np.int64),
            matrix=self.matrix,
        )
        meta = {
            "source": self.VECTOR_SOURCE,
            "version": self.VECTOR_VERSION,
            "dim": self.dim,
            "doc_count": self.doc_count,
            "idf": self.idf,
        }
        (index_dir / self.META_FILENAME).write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8"
        )

    def load(self, index_dir: Path) -> bool:
        vec_path = index_dir / self.VEC_FILENAME
        meta_path = index_dir / self.META_FILENAME
        if not vec_path.exists() or not meta_path.exists():
            self.ready = False
            return False
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            data = np.load(vec_path)
            doc_ids = [int(x) for x in data["doc_ids"].tolist()]
            matrix = data["matrix"].astype(np.float32)
            if matrix.ndim != 2 or matrix.shape[0] != len(doc_ids):
                raise ValueError("Corrupted vector index shape mismatch")
            self.dim = int(meta["dim"])
            self.idf = {str(k): float(v) for k, v in meta["idf"].items()}
            self.doc_ids = doc_ids
            self.matrix = matrix
            self.doc_count = len(doc_ids)
            self.ready = True
            return True
        except Exception:
            self.ready = False
            self.matrix = None
            return False

    def info(self) -> dict[str, str | int | bool]:
        return {
            "source": self.VECTOR_SOURCE,
            "version": self.VECTOR_VERSION,
            "dim": self.dim,
            "doc_count": self.doc_count,
            "ready": self.ready,
        }

    def has_unhashed_overlap(self, query: str, doc_text: str) -> bool:
        """Verify query and doc share at least one real unhashed token or char n-gram after expansion.

        Prevents random blake2b signed-bucket collisions in fixed-dim feature hashing from returning
        completely unrelated products (e.g. '咖啡罐' colliding with SKU 's2910' / '运动材').
        """
        q_feats = set(self._extract_features(query))
        if not q_feats:
            return False
        d_feats = set(self._extract_features(doc_text))
        return bool(q_feats & d_feats)

    def search(self, query: str, top_k: int = 30) -> list[tuple[int, float]]:
        if not self.ready or self.matrix is None:
            raise RuntimeError("Vector index unavailable")
        if not self.doc_ids:
            return []
        q_vec = self._encode(self._extract_features(query))
        if float(np.linalg.norm(q_vec)) == 0.0:
            return []
        sims = self.matrix @ q_vec
        ranked = sorted(
            ((self.doc_ids[i], float(sims[i])) for i in range(len(self.doc_ids)) if sims[i] >= self.MIN_SIMILARITY),
            key=lambda pair: (-pair[1], pair[0]),
        )
        return ranked[:top_k]
