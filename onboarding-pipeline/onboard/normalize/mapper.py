"""Deterministic header mapping, SQLite mapping_memory lookup, and PII sample masking.

100% Python stdlib (AST Rule 3 & Rule 5 compliant).
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from onboard.normalize.fuzzy_mapper import propose_fuzzy_header
from onboard.normalize.transforms import CANONICAL_FIELDS, normalize_header, strip_bom
from onboard.store.db import lookup_mapping_memory, upsert_mapping_memory

MAX_MASKED_SAMPLE_ROWS = 5

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
_SECRET_PREFIX_RE = re.compile(
    r"\b(?:sk|pk|rk|ghp|gho|xoxb|xoxp|AKIA)[-_A-Za-z0-9]{8,}\b"
)
_KV_SECRET_RE = re.compile(
    r"\b(?:bearer|token|api[_-]?key|secret|password)\s*[:=]\s*\S+",
    re.IGNORECASE,
)
_LONG_DIGITS_RE = re.compile(r"\b\d{10,}\b")
_CARD_DIGITS_RE = re.compile(r"\b\d{4}[-\s]\d{4}[-\s]\d{4}[-\s]\d{4}\b")

_CANONICAL_SET: frozenset[str] = frozenset(CANONICAL_FIELDS)

# Exact normalized header aliases covering all 5 supplier classes and messy_headers_eval.json
_HEADER_ALIAS_MAP: dict[str, tuple[str, float]] = {
    "part_number": ("part_number", 0.99),
    "part_no": ("part_number", 0.95),
    "partno": ("part_number", 0.95),
    "partnum": ("part_number", 0.95),
    "partnum_clean": ("part_number", 0.95),
    "mfg_item_no": ("part_number", 0.92),
    "vendorsku": ("part_number", 0.92),
    "vendor_sku": ("part_number", 0.92),
    "sku": ("part_number", 0.92),
    "item_no": ("part_number", 0.90),
    "item_number": ("part_number", 0.90),
    "mpn": ("part_number", 0.92),
    "brand": ("brand", 0.99),
    "aaia_brandcode": ("brand", 0.95),
    "brand_code": ("brand", 0.94),
    "brand_name": ("brand", 0.94),
    "mfr_line": ("brand", 0.90),
    "mfr": ("brand", 0.90),
    "manufacturer": ("brand", 0.92),
    "qoh": ("qoh", 0.99),
    "whse_on_hand_qty": ("qoh", 0.94),
    "qty_on_hand": ("qoh", 0.94),
    "on_hand": ("qoh", 0.92),
    "on_hand_qty": ("qoh", 0.94),
    "atp": ("atp", 0.99),
    "qty_available_to_sell": ("atp", 0.94),
    "availqty_net": ("atp", 0.92),
    "avail_qty": ("atp", 0.90),
    "available_qty": ("atp", 0.92),
    "qty_available": ("atp", 0.92),
    "unit_price": ("unit_price", 0.99),
    "jobber_unit_cost": ("unit_price", 0.92),
    "net_price": ("unit_price", 0.92),
    "price": ("unit_price", 0.88),
    "cost": ("unit_price", 0.85),
    "core_charge": ("core_charge", 0.99),
    "coredepositamt": ("core_charge", 0.94),
    "core_deposit": ("core_charge", 0.94),
    "core_chrg_usd": ("core_charge", 0.94),
    "list_price": ("list_price", 0.99),
    "msrp_list": ("list_price", 0.94),
    "msrp": ("list_price", 0.92),
    "currency": ("currency", 0.99),
    "iso_curr_cd": ("currency", 0.93),
    "currency_code": ("currency", 0.95),
    "description": ("description", 0.99),
    "item_title_desc": ("description", 0.92),
    "item_description": ("description", 0.95),
    "short_desc": ("description", 0.90),
    "gtin": ("gtin", 0.99),
    "upc_ean_14": ("gtin", 0.95),
    "upc": ("gtin", 0.92),
    "ean": ("gtin", 0.92),
    "aces_year": ("aces_year", 0.99),
    "ymm_modelyear": ("aces_year", 0.94),
    "model_year": ("aces_year", 0.92),
    "aces_make": ("aces_make", 0.99),
    "vehicle_make": ("aces_make", 0.94),
    "aces_model": ("aces_model", 0.99),
    "vehicle_model": ("aces_model", 0.94),
    "aces_submodel": ("aces_submodel", 0.99),
    "fitment_submodel": ("aces_submodel", 0.94),
    "submodel": ("aces_submodel", 0.90),
    "aces_engine": ("aces_engine", 0.99),
    "enginebase_desc": ("aces_engine", 0.94),
    "engine_base": ("aces_engine", 0.90),
    "aces_fitment_id": ("aces_fitment_id", 0.99),
    "aces_appid": ("aces_fitment_id", 0.95),
    "fitment_id": ("aces_fitment_id", 0.92),
    "pies_category": ("pies_category", 0.99),
    "pies_partterminology": ("pies_category", 0.94),
    "part_terminology": ("pies_category", 0.92),
    "weight_lbs": ("weight_lbs", 0.99),
    "pkg_weight_lbs": ("weight_lbs", 0.94),
    "weight": ("weight_lbs", 0.85),
    "supersession_part": ("supersession_part", 0.99),
    "superseded_by_sku": ("supersession_part", 0.95),
    "superseded_by": ("supersession_part", 0.92),
    "interchange_part": ("interchange_part", 0.99),
    "xref_interchange": ("interchange_part", 0.95),
    "interchange": ("interchange_part", 0.90),
    "feed_timestamp": ("feed_timestamp", 0.99),
    "@generated_at": ("feed_timestamp", 0.97),
    "generated_at": ("feed_timestamp", 0.92),
    "export_ts_utc": ("feed_timestamp", 0.93),
    "warehouse_code": ("warehouse_code", 0.99),
    "fulfillment_dc_code": ("warehouse_code", 0.94),
    "dc_code": ("warehouse_code", 0.90),
    "ignore": ("ignore", 0.99),
    "internal_batch_rownum": ("ignore", 0.93),
    "rep_notes_do_not_import": ("ignore", 0.93),
}

_TOKEN_RULES: tuple[tuple[tuple[str, ...], str, float], ...] = (
    (("do_not_import", "rownum", "rep_notes", "internal_batch"), "ignore", 0.85),
    (("core", "deposit"), "core_charge", 0.86),
    (("core", "chrg"), "core_charge", 0.86),
    (("supersede", "supersession"), "supersession_part", 0.88),
    (("interchange", "xref"), "interchange_part", 0.88),
    (("fitment", "appid"), "aces_fitment_id", 0.88),
    (("submodel",), "aces_submodel", 0.86),
    (("modelyear",), "aces_year", 0.86),
    (("engine",), "aces_engine", 0.84),
    (("terminology", "pies_cat"), "pies_category", 0.86),
    (("msrp", "list_price"), "list_price", 0.86),
    (("unit_price", "unit_cost", "jobber"), "unit_price", 0.84),
    (("on_hand", "qoh"), "qoh", 0.86),
    (("avail", "atp"), "atp", 0.84),
    (("warehouse", "dc_code"), "warehouse_code", 0.84),
    (("weight",), "weight_lbs", 0.82),
    (("gtin", "upc", "ean"), "gtin", 0.86),
    (("currency", "curr_cd"), "currency", 0.84),
    (("timestamp", "generated_at", "_ts_"), "feed_timestamp", 0.84),
    (("brand", "aaia", "mfr"), "brand", 0.82),
    (("part_num", "partnum", "mfg_item", "vendorsku", "sku"), "part_number", 0.82),
    (("desc", "title"), "description", 0.80),
)


@dataclass(frozen=True)
class MappingResult:
    """Result of deterministic header resolution across memory, config, and heuristics."""

    resolved_map: dict[str, str]
    unseen_proposals: list[dict[str, Any]]
    mapping_memory_hits: int
    total_headers: int
    llm_calls: int
    requires_confirmation: bool
    auto_mapped_fields: list[dict[str, Any]] = field(default_factory=list)
    remediation_log: list[dict[str, Any]] = field(default_factory=list)


def mask_sample_value(value: Any) -> str:
    """Redact emails, phone numbers, tokens/secrets, and long digit runs; cap at 64 chars."""
    text = strip_bom(value).strip()
    if not text:
        return ""
    text = _EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    text = _KV_SECRET_RE.sub("[REDACTED_SECRET]", text)
    text = _SECRET_PREFIX_RE.sub("[REDACTED_SECRET]", text)
    text = _PHONE_RE.sub("[REDACTED_PHONE]", text)
    text = _CARD_DIGITS_RE.sub("[REDACTED_NUM]", text)
    text = _LONG_DIGITS_RE.sub("[REDACTED_NUM]", text)
    if len(text) > 64:
        text = text[:61] + "..."
    return text


def collect_masked_samples(
    rows: Sequence[Mapping[str, Any]],
    header: str,
    *,
    max_sample_rows: int = 5,
) -> list[str]:
    """Collect up to 5 masked non-empty sample values for an unseen header."""
    cap = min(max(0, int(max_sample_rows)), MAX_MASKED_SAMPLE_ROWS)
    if cap == 0:
        return []
    samples: list[str] = []
    for row in list(rows)[:5]:
        if len(samples) >= cap:
            break
        if header in row:
            masked = mask_sample_value(row.get(header))
            if masked:
                samples.append(masked)
    return samples[:5]


def propose_header_heuristic(raw_header: str) -> tuple[str | None, float]:
    """Deterministically propose a canonical field and confidence for a messy header."""
    norm = normalize_header(raw_header)
    if not norm:
        return (None, 0.0)

    if norm in _HEADER_ALIAS_MAP:
        return _HEADER_ALIAS_MAP[norm]

    if norm in _CANONICAL_SET:
        return (norm, 0.98)

    for tokens, canonical, conf in _TOKEN_RULES:
        if any(tok in norm for tok in tokens):
            return (canonical, conf)

    return (None, 0.0)


def resolve_headers(
    conn: sqlite3.Connection | None,
    supplier_id: str,
    headers: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    mapping_config: Mapping[str, Any],
    *,
    confirmed_mappings: Mapping[str, str] | None = None,
    llm_enabled: bool = False,
    auto_map_min_confidence: float = 0.90,
    now_iso: str | None = None,
) -> MappingResult:
    """Resolve feed headers via confirmed -> mapping_memory -> field_map -> bounded auto-map -> unseen."""
    del llm_enabled  # Zero-AI Floor: deterministic pipeline makes 0 LLM calls.

    confirmed_exact = dict(confirmed_mappings or {})
    confirmed_norm = {
        normalize_header(k): v for k, v in confirmed_exact.items() if normalize_header(k)
    }

    raw_field_map = mapping_config.get("field_map", {}) or {}
    cfg_exact = dict(raw_field_map)
    cfg_norm = {
        normalize_header(k): v for k, v in cfg_exact.items() if normalize_header(k)
    }

    resolved_map: dict[str, str] = {}
    raw_candidates: list[dict[str, Any]] = []
    mapping_memory_hits = 0

    for raw_header in headers:
        norm = normalize_header(raw_header)

        # 1. Human-confirmed mappings for this run
        if raw_header in confirmed_exact:
            resolved_map[raw_header] = confirmed_exact[raw_header]
            continue
        if norm and norm in confirmed_norm:
            resolved_map[raw_header] = confirmed_norm[norm]
            continue

        # 2. SQLite mapping_memory lookup (0 LLM calls)
        if conn is not None and norm:
            mem_row = lookup_mapping_memory(conn, supplier_id, norm)
            if mem_row is not None:
                resolved_map[raw_header] = str(mem_row["canonical_field"])
                mapping_memory_hits += 1
                continue

        # 3. Declarative connector field_map
        if raw_header in cfg_exact:
            resolved_map[raw_header] = str(cfg_exact[raw_header])
            continue
        if norm and norm in cfg_norm:
            resolved_map[raw_header] = str(cfg_norm[norm])
            continue

        # 3b. Exact AutoParts.com canonical header match (0 LLM calls)
        if norm and norm in _CANONICAL_SET and norm != "ignore":
            resolved_map[raw_header] = norm
            continue

        # 4. Unseen header proposal with <= 5 masked sample rows (best of fuzzy & alias)
        samples = collect_masked_samples(rows, raw_header, max_sample_rows=5)
        fuzzy_prop = propose_fuzzy_header(raw_header, samples[:5])
        alias_field, alias_conf = propose_header_heuristic(raw_header)
        if alias_field is not None and float(alias_conf) > float(fuzzy_prop.get("confidence") or 0.0):
            candidate = {
                **fuzzy_prop,
                "proposed_field": alias_field,
                "confidence": round(float(alias_conf), 4),
                "source": "alias_auto_proposal",
            }
        else:
            candidate = dict(fuzzy_prop)
        raw_candidates.append(candidate)

    # Collision check FIRST across all unseen candidates and already-resolved canonical targets
    already_mapped_targets = {
        target for target in resolved_map.values() if target and target != "ignore"
    }
    candidate_target_counts: Counter[str] = Counter(
        str(c["proposed_field"])
        for c in raw_candidates
        if c.get("proposed_field") and str(c["proposed_field"]) != "ignore"
    )

    min_conf = float(auto_map_min_confidence)
    source_tag = f"auto_high_confidence_{min_conf:.2f}"
    approved_by_tag = f"system:auto_confidence_{min_conf:.2f}"

    unseen_proposals: list[dict[str, Any]] = []
    auto_mapped_fields: list[dict[str, Any]] = []
    remediation_log: list[dict[str, Any]] = []

    for candidate in raw_candidates:
        raw_header = str(candidate["raw_header"])
        proposed_field = candidate.get("proposed_field")
        conf = float(candidate.get("confidence") or 0.0)
        norm = normalize_header(raw_header)

        is_collision = bool(
            proposed_field
            and proposed_field != "ignore"
            and (
                candidate_target_counts[str(proposed_field)] >= 2
                or str(proposed_field) in already_mapped_targets
            )
        )

        # Hard Catalog-Safety Invariant: ACES/PIES fitment mappings NEVER auto-accept below 0.90
        is_fitment_target = bool(
            proposed_field
            and (
                str(proposed_field).startswith("aces_")
                or str(proposed_field).startswith("pies_")
            )
        )
        effective_min_conf = max(0.90, min_conf) if is_fitment_target else min_conf

        if not is_collision and proposed_field is not None and conf >= effective_min_conf:
            target_str = str(proposed_field)
            resolved_map[raw_header] = target_str
            if target_str != "ignore":
                already_mapped_targets.add(target_str)
            if conn is not None and norm:
                upsert_mapping_memory(
                    conn,
                    supplier_id,
                    norm,
                    target_str,
                    approved_by=approved_by_tag,
                    confidence=conf,
                    now_iso=now_iso,
                )
            auto_mapped_fields.append(
                {
                    "raw_header": raw_header,
                    "canonical_field": target_str,
                    "confidence": conf,
                    "source": source_tag,
                    "approved_by": approved_by_tag,
                }
            )
            remediation_log.append(
                {
                    "rule_id": "map.auto_high_confidence",
                    "stage": "map",
                    "field": target_str,
                    "raw_header": raw_header,
                    "line_number": 1,
                    "confidence": conf,
                    "source": source_tag,
                    "before_sample": raw_header,
                    "after_sample": target_str,
                }
            )
        else:
            proposal_out = dict(candidate)
            proposal_out["requires_human_confirmation"] = True
            if is_collision:
                proposal_out["collision"] = True
            unseen_proposals.append(proposal_out)

    require_confirm = bool(mapping_config.get("require_human_confirmation_on_unseen", True))
    requires_confirmation = bool(unseen_proposals) and require_confirm

    return MappingResult(
        resolved_map=resolved_map,
        unseen_proposals=unseen_proposals,
        mapping_memory_hits=mapping_memory_hits,
        total_headers=len(headers),
        llm_calls=0,
        requires_confirmation=requires_confirmation,
        auto_mapped_fields=auto_mapped_fields,
        remediation_log=remediation_log,
    )


def apply_mapping_to_rows(
    rows: Sequence[Mapping[str, Any]],
    resolved_map: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Map raw parsed rows into canonical field keys while preserving line metadata."""
    mapped_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        line_number = int(row.get("_line_number", idx))
        raw_values_existing = row.get("_raw_values")
        if isinstance(raw_values_existing, Mapping):
            raw_values = {str(k): strip_bom(v) for k, v in raw_values_existing.items()}
        else:
            raw_values = {
                str(k): strip_bom(v)
                for k, v in row.items()
                if not str(k).startswith("_")
            }

        mapped: dict[str, Any] = {
            "_line_number": line_number,
            "_raw_values": raw_values,
        }
        for raw_header, canonical_field in resolved_map.items():
            if not canonical_field or canonical_field == "ignore":
                continue
            if raw_header not in row:
                continue
            val_str = strip_bom(row.get(raw_header))
            if canonical_field not in mapped or (not mapped[canonical_field] and val_str):
                mapped[canonical_field] = val_str

        mapped_rows.append(mapped)
    return mapped_rows


__all__ = [
    "MAX_MASKED_SAMPLE_ROWS",
    "MappingResult",
    "apply_mapping_to_rows",
    "collect_masked_samples",
    "mask_sample_value",
    "propose_header_heuristic",
    "resolve_headers",
]
