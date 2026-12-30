from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable


def normalize_spec_combination(raw: dict[str, str] | None) -> dict[str, str]:
    """Normalize SKU spec key-value pairs into a canonical trimmed, key-sorted dictionary."""
    if not raw:
        return {"规格": "默认规格"}
    cleaned: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k).strip()
        vs = str(v).strip()
        if ks and vs:
            cleaned[ks] = vs
    if not cleaned:
        return {"规格": "默认规格"}
    return {k: cleaned[k] for k in sorted(cleaned.keys())}


def canonical_spec_fingerprint(spec_combination: dict[str, str] | None) -> str:
    """Compute deterministic SHA-256 fingerprint independent of dict insertion order."""
    norm = normalize_spec_combination(spec_combination)
    canonical_json = json.dumps(norm, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def format_spec_combination(spec_combination: dict[str, str] | None) -> str:
    """Format spec dict cleanly for UI display and cart selected_options."""
    norm = normalize_spec_combination(spec_combination)
    if norm == {"规格": "默认规格"}:
        return "默认规格"
    return " / ".join(f"{k}:{v}" for k, v in norm.items())


def build_spec_dimensions(specs_list: Iterable[dict[str, str]]) -> dict[str, list[str]]:
    """Aggregate distinct sorted option values per spec dimension across an SPU's active SKUs."""
    dims: dict[str, set[str]] = {}
    for spec in specs_list:
        norm = normalize_spec_combination(spec)
        for k, v in norm.items():
            dims.setdefault(k, set()).add(v)
    return {k: sorted(vals) for k, vals in sorted(dims.items())}
