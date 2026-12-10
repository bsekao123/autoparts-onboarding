"""Variant B Fuzzy Header Auto-Mapper: Weighted 3-gram Cosine + Stemmer + Value Priors.

100% Python stdlib (AST Rule 3 & Rule 5 compliant).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from onboard.normalize.transforms import CANONICAL_FIELDS, normalize_header
from onboard.store.db import lookup_mapping_memory

MAX_MASKED_SAMPLE_ROWS = 5
STRATEGY_NAME = "variant_b_ngram_cosine_stemmer"
_MIN_CONFIDENCE = 0.28

_STEM_MAP: dict[str, str] = {
    "qty": "quantity",
    "mfr": "manufacturer",
    "mfg": "manufacturer",
    "whse": "warehouse",
    "dc": "warehouse",
    "chrg": "charge",
    "amt": "amount",
    "curr": "currency",
    "cd": "code",
    "ts": "timestamp",
    "desc": "description",
    "pkg": "package",
    "xref": "interchange",
    "num": "number",
    "no": "number",
    "avail": "available",
    "yr": "year",
    "mk": "make",
    "mdl": "model",
    "veh": "vehicle",
    "lbs": "weight",
    "sku": "part number",
    "mpn": "part number",
    "upc": "gtin",
    "ean": "gtin",
    "msrp": "list price",
    "aaia": "brand",
    "appid": "fitment id",
    "ymm": "aces year make model",
    "terminology": "pies category",
    "jobber": "unit price",
    "superseded": "supersession",
    "rownum": "ignore",
    "notes": "ignore",
    "internal": "ignore",
    "batch": "ignore",
}

_FIELD_PROTOTYPES: dict[str, str] = {
    "part_number": "part number manufacturer item vendor",
    "brand": "brand manufacturer line code",
    "qoh": "qoh warehouse on hand quantity physical",
    "atp": "atp available quantity sell net",
    "unit_price": "unit price cost net",
    "core_charge": "core charge deposit amount",
    "list_price": "list price retail",
    "currency": "currency iso code",
    "description": "description item title",
    "gtin": "gtin barcode 14",
    "aces_year": "aces year model",
    "aces_make": "aces make vehicle",
    "aces_model": "aces model vehicle",
    "aces_submodel": "aces submodel fitment trim",
    "aces_engine": "aces engine base displacement",
    "aces_fitment_id": "aces fitment id application",
    "pies_category": "pies category part",
    "weight_lbs": "weight package shipping",
    "supersession_part": "supersession part replacement",
    "interchange_part": "interchange part cross reference",
    "feed_timestamp": "feed timestamp generated at export utc",
    "warehouse_code": "warehouse code fulfillment",
    "ignore": "ignore do not import",
}

_CAMEL_RE1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_RE2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_PRIOR_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...], float, bool], ...] = (
    (re.compile(r"^\d{4}-\d{2}-\d{2}[T\s]"), ("feed_timestamp",), 0.25, True),
    (re.compile(r"^(?:19|20)\d{2}$"), ("aces_year",), 0.22, True),
    (re.compile(r"^(?:USD|CAD|EUR|GBP|MXN)$"), ("currency",), 0.25, True),
    (re.compile(r"\b(?:\d\.\d\s*L|V[68]|L[46])\b", re.IGNORECASE), ("aces_engine",), 0.20, False),
    (re.compile(r"^ACES-\d+$", re.IGNORECASE), ("aces_fitment_id",), 0.22, True),
    (re.compile(r"^DC-[A-Z]{2}", re.IGNORECASE), ("warehouse_code",), 0.20, True),
    (re.compile(r"^\d+[.,]\d{2}$"), ("unit_price", "core_charge", "list_price"), 0.08, True),
    (re.compile(r"^\d+$"), ("qoh", "atp"), 0.06, True),
    (re.compile(r"^[A-Z0-9]{2,}-[A-Z0-9-]+$", re.IGNORECASE), ("part_number",), 0.08, True),
)


def _stem_tokens(raw_text: str) -> list[str]:
    prepared = raw_text.replace("#", " number ")
    spaced = _CAMEL_RE2.sub(r"\1 \2", _CAMEL_RE1.sub(r"\1 \2", prepared))
    out: list[str] = []
    for tok in _TOKEN_RE.findall(spaced.lower()):
        mapped = _STEM_MAP.get(tok)
        out.extend(mapped.split() if mapped else [tok])
    return out


def _ngram_vec(tokens: Sequence[str]) -> Counter[str]:
    joined = f" {' '.join(tokens)} "
    vec: Counter[str] = Counter(joined[i : i + 3] for i in range(max(0, len(joined) - 2)))
    for tok in tokens:
        vec[f"__tok_{tok}"] += 2.2
    return vec


def _cosine(a: Counter[str], b: Counter[str]) -> float:
    dot = sum(v * b[k] for k, v in a.items() if k in b)
    if dot <= 0.0:
        return 0.0
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na > 0.0 and nb > 0.0 else 0.0


_PROTO_VECS: dict[str, Counter[str]] = {
    field: _ngram_vec(_stem_tokens(proto)) for field, proto in _FIELD_PROTOTYPES.items()
}


def _value_priors(samples: Sequence[str]) -> dict[str, float]:
    boosts: dict[str, float] = {}
    if not samples:
        return boosts
    n = float(len(samples))
    for pattern, fields, boost, use_match in _PRIOR_RULES:
        fn = pattern.match if use_match else pattern.search
        if sum(1 for s in samples if fn(s)) / n >= 0.5:
            for field in fields:
                boosts[field] = max(boosts.get(field, 0.0), boost)
    return boosts


def propose_fuzzy_header(
    raw_header: str,
    sample_values: Sequence[str] = (),
    *,
    supplier_class: str | None = None,
) -> dict[str, Any]:
    """Propose a canonical field using stemmed 3-gram cosine similarity + value priors."""
    from onboard.normalize.mapper import mask_sample_value

    del supplier_class
    masked = [
        m for m in (mask_sample_value(v) for v in list(sample_values)[:MAX_MASKED_SAMPLE_ROWS]) if m
    ][:MAX_MASKED_SAMPLE_ROWS]
    tokens = _stem_tokens(raw_header)
    if not tokens:
        return {
            "raw_header": raw_header,
            "proposed_field": None,
            "confidence": 0.0,
            "source": "unmapped",
            "masked_samples": masked,
            "strategy": STRATEGY_NAME,
        }
    h_vec, priors = _ngram_vec(tokens), _value_priors(masked)
    best_field: str | None = None
    best_score = 0.0
    for field, p_vec in _PROTO_VECS.items():
        score = _cosine(h_vec, p_vec) + priors.get(field, 0.0)
        if score > best_score:
            best_score, best_field = score, field
    conf = round(min(0.99, best_score), 4)
    mapped = best_field is not None and conf >= _MIN_CONFIDENCE
    return {
        "raw_header": raw_header,
        "proposed_field": best_field if mapped else None,
        "confidence": conf,
        "source": "fuzzy_auto_proposal" if mapped else "unmapped",
        "masked_samples": masked,
        "strategy": STRATEGY_NAME,
    }


def resolve_with_memory_and_fuzzy(
    conn: sqlite3.Connection | None,
    supplier_id: str,
    headers: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    mapping_config: Mapping[str, Any],
    *,
    confirmed_mappings: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve headers via confirmed -> mapping_memory -> field_map -> canonical -> fuzzy."""
    from onboard.normalize.mapper import collect_masked_samples

    confirmed_exact = dict(confirmed_mappings or {})
    confirmed_norm = {normalize_header(k): v for k, v in confirmed_exact.items() if normalize_header(k)}
    cfg_exact = dict(mapping_config.get("field_map", {}) or {})
    cfg_norm = {normalize_header(k): v for k, v in cfg_exact.items() if normalize_header(k)}
    canonical_set = frozenset(CANONICAL_FIELDS)

    resolved_map: dict[str, str] = {}
    unseen_proposals: list[dict[str, Any]] = []
    memory_hits = 0

    for raw_header in headers:
        norm = normalize_header(raw_header)
        if raw_header in confirmed_exact:
            resolved_map[raw_header] = confirmed_exact[raw_header]
        elif norm and norm in confirmed_norm:
            resolved_map[raw_header] = confirmed_norm[norm]
        elif conn is not None and norm and (mem := lookup_mapping_memory(conn, supplier_id, norm)) is not None:
            resolved_map[raw_header] = str(mem["canonical_field"])
            memory_hits += 1
        elif raw_header in cfg_exact:
            resolved_map[raw_header] = str(cfg_exact[raw_header])
        elif norm and norm in cfg_norm:
            resolved_map[raw_header] = str(cfg_norm[norm])
        elif norm and norm in canonical_set and norm != "ignore":
            resolved_map[raw_header] = norm
        else:
            samples = collect_masked_samples(rows, raw_header, max_sample_rows=MAX_MASKED_SAMPLE_ROWS)
            unseen_proposals.append(propose_fuzzy_header(raw_header, samples[:MAX_MASKED_SAMPLE_ROWS]))

    require_confirm = bool(mapping_config.get("require_human_confirmation_on_unseen", True))
    return {
        "llm_calls": 0,
        "resolved_map": resolved_map,
        "unseen_proposals": unseen_proposals,
        "mapping_memory_hits": memory_hits,
        "total_headers": len(headers),
        "requires_confirmation": bool(unseen_proposals) and require_confirm,
    }


def suggest_nearest_connector_diff(
    headers: Sequence[str],
    detected_format: str | None = None,
    connectors_dir: Path | str | None = None,
    *,
    sample_rows: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Find nearest-neighbour connector and emit a declarative field_map diff."""
    from onboard.normalize.mapper import collect_masked_samples

    cdir = Path(connectors_dir) if connectors_dir else Path("fixtures/connectors")
    in_norms = {normalize_header(h) for h in headers if normalize_header(h)}
    proposals = {
        h: propose_fuzzy_header(h, collect_masked_samples(sample_rows, h, max_sample_rows=MAX_MASKED_SAMPLE_ROWS))
        for h in headers
    }
    in_canon = {p["proposed_field"] for p in proposals.values() if p["proposed_field"]}

    best_conn: dict[str, Any] = {}
    best_score = -1.0
    if cdir.is_dir():
        for path in sorted(cdir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            fmap = data.get("mapping", {}).get("field_map", {})
            c_norms = {normalize_header(k) for k in fmap if normalize_header(k)}
            c_canon = set(fmap.values())
            h_jacc = len(in_norms & c_norms) / len(in_norms | c_norms) if (in_norms | c_norms) else 0.0
            c_jacc = len(in_canon & c_canon) / len(in_canon | c_canon) if (in_canon | c_canon) else 0.0
            fmt_match = 1.0 if (detected_format and data.get("intake", {}).get("format") == detected_format) else 0.0
            score = round(0.45 * h_jacc + 0.35 * c_jacc + 0.20 * fmt_match, 4)
            if score > best_score:
                best_score, best_conn = score, data

    fmap = best_conn.get("mapping", {}).get("field_map", {})
    norm_fmap_keys = {normalize_header(k) for k in fmap}
    additions = {
        h: proposals[h]["proposed_field"]
        for h in headers
        if h not in fmap and normalize_header(h) not in norm_fmap_keys and proposals[h]["proposed_field"]
    }
    unmatched = [h for h in fmap if normalize_header(h) not in in_norms]
    c_fmt = best_conn.get("intake", {}).get("format")
    fmt_diff = {
        "connector_format": c_fmt,
        "detected_format": detected_format,
        "changed": bool(detected_format and detected_format != c_fmt),
    }
    lines = ["mapping:", "  field_map:"] + [f"    + {k}: {v}" for k, v in additions.items()]
    return {
        "nearest_connector_id": best_conn.get("connector_id"),
        "nearest_supplier_class": best_conn.get("supplier_class"),
        "similarity_score": max(0.0, best_score),
        "proposed_field_map_additions": additions,
        "unmatched_connector_headers": unmatched,
        "format_diff": fmt_diff,
        "yaml_patch_preview": "\n".join(lines),
    }


def benchmark_eval_set(eval_path: Path | str) -> dict[str, Any]:
    """Benchmark Variant B fuzzy header proposer against messy_headers_eval.json."""
    cases = json.loads(Path(eval_path).read_text(encoding="utf-8-sig")).get("cases", [])
    misses: list[dict[str, Any]] = []
    hits = 0
    t0 = time.perf_counter()
    for case in cases:
        res = propose_fuzzy_header(
            case["raw_header"],
            case.get("sample_values", [])[:MAX_MASKED_SAMPLE_ROWS],
            supplier_class=case.get("supplier_class"),
        )
        if res["proposed_field"] == case["expected_canonical_field"]:
            hits += 1
        else:
            misses.append(
                {
                    "case_id": case["case_id"],
                    "raw_header": case["raw_header"],
                    "expected": case["expected_canonical_field"],
                    "proposed": res["proposed_field"],
                    "confidence": res["confidence"],
                }
            )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    total = len(cases)
    return {
        "strategy": STRATEGY_NAME,
        "total": total,
        "hits": hits,
        "hit_rate": round(hits / total, 4) if total else 0.0,
        "llm_calls": 0,
        "misses": misses,
        "elapsed_ms": elapsed_ms,
    }


__all__ = [
    "MAX_MASKED_SAMPLE_ROWS",
    "STRATEGY_NAME",
    "benchmark_eval_set",
    "propose_fuzzy_header",
    "resolve_with_memory_and_fuzzy",
    "suggest_nearest_connector_diff",
]
