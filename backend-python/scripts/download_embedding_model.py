"""Download and verify local BGE-small-zh-v1.5 ONNX embedding model artifacts.

Streams config.json, tokenizer.json, and ONNX weights to .tmp files, atomically renames them,
records SHA-256 digests + byte sizes in manifest.json, and executes an ONNX Runtime smoke encode.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "Xenova/bge-small-zh-v1.5"
DEFAULT_ONNX_FILE = "onnx/model.onnx"
DEFAULT_ENDPOINT = "https://huggingface.co"
DEFAULT_MODEL_DIR = BACKEND_ROOT / "data" / "models" / "bge-small-zh-v1.5"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _download_file(client: httpx.Client, url: str, dest: Path, *, force: bool) -> dict[str, Any]:
    if dest.exists() and not force and dest.stat().st_size > 0:
        return {
            "file": dest.name,
            "url": url,
            "skipped_existing": True,
            "bytes": dest.stat().st_size,
            "sha256": _sha256_file(dest),
        }

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".tmp")
    h = hashlib.sha256()
    total_bytes = 0
    t0 = time.perf_counter()
    try:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with tmp_path.open("wb") as out:
                for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                    if not chunk:
                        continue
                    out.write(chunk)
                    h.update(chunk)
                    total_bytes += len(chunk)
        if total_bytes <= 0:
            raise RuntimeError(f"Downloaded empty file from {url}")
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return {
        "file": dest.name,
        "url": url,
        "skipped_existing": False,
        "bytes": total_bytes,
        "sha256": h.hexdigest(),
        "download_s": round(time.perf_counter() - t0, 3),
    }


def _smoke_encode(model_dir: Path, max_length: int = 128) -> dict[str, Any]:
    os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
    import onnxruntime as ort
    import tokenizers as tk

    raw_tok = tk.Tokenizer.from_file(str(model_dir / "tokenizer.json"))
    if hasattr(tk, "Truncation") and hasattr(raw_tok, "compile"):
        raw_tok.truncation = tk.Truncation(max_length=max_length)
        tokenizer = raw_tok.compile()
    else:
        raw_tok.enable_truncation(max_length=max_length)
        tokenizer = raw_tok
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(
        str(model_dir / "model.onnx"),
        sess_options=opts,
        providers=["CPUExecutionProvider"],
    )
    input_names = {inp.name for inp in session.get_inputs()}
    enc = tokenizer.encode("测试")
    feed: dict[str, np.ndarray] = {
        "input_ids": np.asarray([enc.ids], dtype=np.int64),
        "attention_mask": np.asarray([enc.attention_mask], dtype=np.int64),
    }
    if "token_type_ids" in input_names:
        feed["token_type_ids"] = np.asarray([enc.type_ids], dtype=np.int64)

    t0 = time.perf_counter()
    outputs = session.run(None, feed)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    cls_vec = np.asarray(outputs[0][:, 0, :], dtype=np.float32)
    norm = float(np.linalg.norm(cls_vec[0]))
    if cls_vec.shape != (1, 512):
        raise RuntimeError(f"Unexpected embedding shape {cls_vec.shape}, expected (1, 512)")
    if not np.all(np.isfinite(cls_vec)) or norm <= 0.0:
        raise RuntimeError("Smoke embedding produced non-finite or zero-norm vector")
    cls_normed = cls_vec / norm
    norm_after = float(np.linalg.norm(cls_normed[0]))
    if abs(norm_after - 1.0) > 1e-4:
        raise RuntimeError(f"Normalized vector norm {norm_after} out of tolerance")
    return {
        "shape": list(cls_normed.shape),
        "dtype": str(cls_normed.dtype),
        "l2_norm": round(norm_after, 6),
        "input_names": sorted(input_names),
        "providers": session.get_providers(),
        "ort_version": ort.__version__,
        "smoke_encode_ms": round(elapsed_ms, 2),
    }


def download_and_verify(
    *,
    repo: str = DEFAULT_REPO,
    onnx_file: str = DEFAULT_ONNX_FILE,
    endpoint: str = DEFAULT_ENDPOINT,
    model_dir: Path = DEFAULT_MODEL_DIR,
    force: bool = False,
) -> dict[str, Any]:
    base = f"{endpoint.rstrip('/')}/{repo}/resolve/main"
    targets = [
        ("config.json", f"{base}/config.json"),
        ("tokenizer.json", f"{base}/tokenizer.json"),
        ("model.onnx", f"{base}/{onnx_file.lstrip('/')}"),
    ]

    model_dir.mkdir(parents=True, exist_ok=True)
    files_meta: list[dict[str, Any]] = []
    with httpx.Client(follow_redirects=True, timeout=180.0) as client:
        for local_name, url in targets:
            files_meta.append(
                _download_file(client, url, model_dir / local_name, force=force)
            )

    smoke = _smoke_encode(model_dir)
    manifest: dict[str, Any] = {
        "repo": repo,
        "onnx_file": onnx_file,
        "endpoint": endpoint,
        "model_dir": str(model_dir),
        "downloaded_at": datetime.now(UTC).isoformat(),
        "files": files_meta,
        "smoke_test": smoke,
    }
    (model_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Download BGE-small-zh-v1.5 ONNX artifacts and run smoke test.")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--onnx-file", default=DEFAULT_ONNX_FILE)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model-dir", default=str(DEFAULT_MODEL_DIR))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    try:
        manifest = download_and_verify(
            repo=args.repo,
            onnx_file=args.onnx_file,
            endpoint=args.endpoint,
            model_dir=Path(args.model_dir).resolve(),
            force=args.force,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        sm = manifest["smoke_test"]
        print(
            f"MODEL_READY: repo={manifest['repo']} onnx={manifest['onnx_file']} "
            f"shape={sm['shape']} norm={sm['l2_norm']} smoke_ms={sm['smoke_encode_ms']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
