from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import numpy as np


def format_pgvector(vec: np.ndarray) -> str:
    """Validate a 1D finite numeric vector and format it as a pgvector text literal '[x1,x2,...]'."""
    arr = np.asarray(vec, dtype=np.float32)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"Expected non-empty 1D vector, got shape {arr.shape}")
    if not np.all(np.isfinite(arr)):
        raise ValueError("Vector contains NaN or Inf values")
    return "[" + ",".join(f"{float(x):.7g}" for x in arr.tolist()) + "]"


class BgeOnnxEncoder:
    """Thread-safe local BGE-small-zh-v1.5 ONNX Runtime encoder (CLS pooling + L2 normalize).

    Matches BAAI/bge-small-zh-v1.5/1_Pooling/config.json:
      - pooling_mode_cls_token = true
      - word_embedding_dimension = 512
    Supports both tokenizers 1.0+ (CompiledTokenizer) and 0.20+ APIs.
    """

    SOURCE = "pgvector_bge_small_zh_onnx"
    RUNTIME = "onnxruntime"
    STORAGE = "pgvector_hnsw"

    def __init__(
        self,
        *,
        model_dir: Path | str,
        model_name: str = "BAAI/bge-small-zh-v1.5",
        dim: int = 512,
        max_length: int = 256,
        batch_size: int = 32,
        intra_op_threads: int = 2,
        query_instruction: str = "为这个句子生成表示以用于检索相关文章：",
    ) -> None:
        self.model_dir = Path(model_dir)
        self.model_name = model_name
        self.dim = int(dim)
        self.max_length = int(max_length)
        self.batch_size = max(1, int(batch_size))
        self.intra_op_threads = max(1, int(intra_op_threads))
        self.query_instruction = query_instruction
        self._lock = threading.Lock()
        self._tokenizer: Any = None
        self._session: Any = None
        self._input_names: set[str] = set()
        self._ort_version: str | None = None
        self._last_error: str | None = None

    @property
    def model_path(self) -> Path:
        return self.model_dir / "model.onnx"

    @property
    def tokenizer_path(self) -> Path:
        return self.model_dir / "tokenizer.json"

    def is_model_present(self) -> bool:
        return (
            self.model_path.is_file()
            and self.model_path.stat().st_size > 0
            and self.tokenizer_path.is_file()
            and self.tokenizer_path.stat().st_size > 0
        )

    @property
    def is_loaded(self) -> bool:
        return self._session is not None and self._tokenizer is not None

    def configure(
        self,
        *,
        model_dir: Path | str | None = None,
        model_name: str | None = None,
        dim: int | None = None,
        max_length: int | None = None,
        batch_size: int | None = None,
        intra_op_threads: int | None = None,
        query_instruction: str | None = None,
    ) -> None:
        with self._lock:
            needs_reload = False
            if model_dir is not None and Path(model_dir) != self.model_dir:
                self.model_dir = Path(model_dir)
                needs_reload = True
            if model_name is not None:
                self.model_name = model_name
            if dim is not None and int(dim) != self.dim:
                self.dim = int(dim)
                needs_reload = True
            if max_length is not None and int(max_length) != self.max_length:
                self.max_length = int(max_length)
                needs_reload = True
            if batch_size is not None:
                self.batch_size = max(1, int(batch_size))
            if intra_op_threads is not None:
                new_threads = max(1, int(intra_op_threads))
                if new_threads != self.intra_op_threads:
                    self.intra_op_threads = new_threads
                    needs_reload = True
            if query_instruction is not None:
                self.query_instruction = query_instruction
            if needs_reload:
                self._session = None
                self._tokenizer = None
                self._input_names = set()
                self._last_error = None

    def ensure_loaded(self) -> bool:
        if self.is_loaded:
            return True
        with self._lock:
            if self.is_loaded:
                return True
            if not self.is_model_present():
                self._last_error = f"ONNX model files missing under {self.model_dir}"
                return False
            try:
                # Must be set before importing onnxruntime to avoid SQLite WAL telemetry stalls.
                os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
                import onnxruntime as ort
                import tokenizers as tk

                raw_tok = tk.Tokenizer.from_file(str(self.tokenizer_path))
                if hasattr(tk, "Truncation") and hasattr(tk, "Padding") and hasattr(raw_tok, "compile"):
                    raw_tok.truncation = tk.Truncation(max_length=self.max_length)
                    raw_tok.padding = tk.Padding(pad_id=0, pad_token="[PAD]")
                    compiled = raw_tok.compile()
                else:
                    raw_tok.enable_truncation(max_length=self.max_length)
                    raw_tok.enable_padding(pad_id=0, pad_token="[PAD]")
                    compiled = raw_tok

                opts = ort.SessionOptions()
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                opts.inter_op_num_threads = 1
                opts.intra_op_num_threads = self.intra_op_threads
                session = ort.InferenceSession(
                    str(self.model_path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                self._tokenizer = compiled
                self._session = session
                self._input_names = {inp.name for inp in session.get_inputs()}
                self._ort_version = ort.__version__
                self._last_error = None
                return True
            except Exception as exc:
                self._session = None
                self._tokenizer = None
                self._input_names = set()
                self._last_error = str(exc)
                return False

    def _run_batch(
        self,
        texts: list[str],
        *,
        tokenizer: Any,
        session: Any,
        input_names: set[str],
        dim: int,
    ) -> np.ndarray:
        encodings = tokenizer.encode_batch(texts)
        input_ids = np.asarray([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
        feed: dict[str, np.ndarray] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if "token_type_ids" in input_names:
            feed["token_type_ids"] = np.asarray([e.type_ids for e in encodings], dtype=np.int64)

        outputs = session.run(None, feed)
        # CLS pooling per BAAI/bge-small-zh-v1.5/1_Pooling/config.json
        cls_emb = np.asarray(outputs[0][:, 0, :], dtype=np.float32)
        if cls_emb.ndim != 2 or cls_emb.shape[1] != dim:
            raise RuntimeError(f"Unexpected BGE embedding shape {cls_emb.shape}, expected (*, {dim})")
        norms = np.linalg.norm(cls_emb, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        normed = (cls_emb / norms).astype(np.float32)
        if not np.all(np.isfinite(normed)):
            raise RuntimeError("BGE ONNX encoder produced non-finite embeddings")
        return normed

    def encode_passages(self, texts: list[str], batch_size: int | None = None) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        if not self.ensure_loaded():
            raise RuntimeError(self._last_error or "BGE ONNX encoder unavailable")
        with self._lock:
            tok = self._tokenizer
            sess = self._session
            input_names = set(self._input_names)
            dim = self.dim
            default_bs = self.batch_size
        if tok is None or sess is None:
            raise RuntimeError(self._last_error or "BGE ONNX encoder unavailable")
        bs = max(1, int(batch_size or default_bs))
        cleaned = [str(t or "").strip() or " " for t in texts]
        chunks: list[np.ndarray] = []
        for i in range(0, len(cleaned), bs):
            chunks.append(
                self._run_batch(
                    cleaned[i : i + bs],
                    tokenizer=tok,
                    session=sess,
                    input_names=input_names,
                    dim=dim,
                )
            )
        return np.vstack(chunks).astype(np.float32)

    def encode_query(self, query: str) -> np.ndarray:
        q = str(query or "").strip()
        if not q:
            return np.zeros(self.dim, dtype=np.float32)
        prefixed = f"{self.query_instruction}{q}" if self.query_instruction else q
        return self.encode_passages([prefixed], batch_size=1)[0]

    def info(self) -> dict[str, Any]:
        return {
            "source": self.SOURCE,
            "model_name": self.model_name,
            "runtime": self.RUNTIME,
            "storage": self.STORAGE,
            "dim": self.dim,
            "max_length": self.max_length,
            "intra_op_threads": self.intra_op_threads,
            "query_instruction_enabled": bool(self.query_instruction),
            "model_present": self.is_model_present(),
            "model_loaded": self.is_loaded,
            "ready": self.is_loaded,
            "ort_version": self._ort_version,
            "last_error": self._last_error,
        }
