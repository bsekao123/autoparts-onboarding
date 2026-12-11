"""Canonical row normalization (Brand+SKU, QOH/ATP, Core Charge, ACES/PIES).

100% Python stdlib (AST Rule 3 compliant).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from onboard.normalize.transforms import (
    coerce_int_qty,
    compute_atp_buffer,
    isolate_core_charge,
    normalize_brand_part,
    parse_decimal_price,
    trim_whitespace,
)

_PRICE_FIELDS: tuple[str, ...] = ("unit_price", "core_charge", "list_price")
_CURRENCY_STRIP_RE = re.compile(r"[$€£,]")
_STRICT_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_YMD_SLASH_RE = re.compile(r"^(\d{4})/(\d{2})/(\d{2})(?:[ T](\d{2}):(\d{2}):(\d{2}))?$")
_YMD_DASH_SPACE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$")
_YMD_DASH_ONLY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_MDY_SLASH_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:[ T](\d{2}):(\d{2}):(\d{2}))?$")

# Longest sequences first so 3-char mojibake tokens are repaired before 2-char fallbacks
_CP1252_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("â€œ", '"'),
    ("â€\x9d", '"'),
    ("â€˜", "'"),
    ("â€™", "'"),
    ("â€“", "-"),
    ("â€”", "--"),
    ("â€", '"'),
    ("\u201c", '"'),
    ("\u201d", '"'),
    ("\u2018", "'"),
    ("\u2019", "'"),
    ("\u2013", "-"),
    ("\u2014", "--"),
)


def _normalize_unambiguous_iso8601_utc(text: str) -> str | None:
    """Normalize unambiguous date/timestamps to YYYY-MM-DDTHH:MM:SSZ; leave ambiguous dates untouched."""
    val = text.strip()
    if not val or _STRICT_ISO_UTC_RE.match(val):
        return None

    m = _YMD_SLASH_RE.match(val)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
        try:
            dt = datetime(y, mo, d, hh, mm, ss)
        except ValueError:
            return None
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    m = _YMD_DASH_SPACE_RE.match(val)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6))
        try:
            dt = datetime(y, mo, d, hh, mm, ss)
        except ValueError:
            return None
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    m = _YMD_DASH_ONLY_RE.match(val)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            dt = datetime(y, mo, d, 0, 0, 0)
        except ValueError:
            return None
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    m = _MDY_SLASH_RE.match(val)
    if m:
        mo, d, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # Only unambiguous MM/DD/YYYY where day > 12; leave ambiguous dates (e.g. 03/04/2026) untouched
        if 1 <= mo <= 12 and 13 <= d <= 31:
            hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
            try:
                dt = datetime(y, mo, d, hh, mm, ss)
            except ValueError:
                return None
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return None

    return None


def apply_deterministic_normalizations(
    mapped_rows: Sequence[Mapping[str, Any]],
    connector_config: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run lossless Stage 4 formatting normalizations and log every mutation to remediation_log."""
    del connector_config
    cleaned_rows: list[dict[str, Any]] = []
    remediation_log: list[dict[str, Any]] = []

    for idx, row in enumerate(mapped_rows, start=1):
        out = dict(row)
        line_number = int(out.get("_line_number") or idx)

        # (a) norm.strip_whitespace: Trim leading/trailing whitespace on all string fields
        for key in sorted(k for k in out if not str(k).startswith("_")):
            val = out[key]
            if isinstance(val, str):
                trimmed = val.strip()
                if trimmed != val:
                    out[key] = trimmed
                    remediation_log.append(
                        {
                            "rule_id": "norm.strip_whitespace",
                            "stage": "normalise",
                            "field": str(key),
                            "line_number": line_number,
                            "before_sample": val[:80],
                            "after_sample": trimmed[:80],
                        }
                    )

        # (b) norm.currency_symbol_strip: Strip $, €, £, and thousands commas from valid numeric prices
        for field_name in _PRICE_FIELDS:
            val = out.get(field_name)
            if not isinstance(val, str):
                continue
            if not any(ch in val for ch in ("$", "€", "£", ",")):
                continue
            stripped = _CURRENCY_STRIP_RE.sub("", val).strip().replace(" ", "")
            if not stripped:
                continue
            try:
                parsed_num = float(stripped)
            except ValueError:
                continue
            if not math.isfinite(parsed_num):
                continue
            # Hard safety: never coerce 0 or negative unit_price (or negative core/list_price) into valid prices
            if field_name == "unit_price" and parsed_num <= 0.0:
                continue
            if field_name != "unit_price" and parsed_num < 0.0:
                continue
            if stripped != val:
                out[field_name] = stripped
                remediation_log.append(
                    {
                        "rule_id": "norm.currency_symbol_strip",
                        "stage": "normalise",
                        "field": field_name,
                        "line_number": line_number,
                        "before_sample": val[:80],
                        "after_sample": stripped[:80],
                    }
                )

        # (c) norm.brand_uppercase: Normalize brand names to trimmed uppercase
        brand_val = out.get("brand")
        if isinstance(brand_val, str) and brand_val.strip():
            upper_brand = brand_val.strip().upper()
            if upper_brand != brand_val:
                out["brand"] = upper_brand
                remediation_log.append(
                    {
                        "rule_id": "norm.brand_uppercase",
                        "stage": "normalise",
                        "field": "brand",
                        "line_number": line_number,
                        "before_sample": brand_val[:80],
                        "after_sample": upper_brand[:80],
                    }
                )

        # (d) norm.cp1252_repair: Repair cp1252/mojibake punctuation and curly quotes into ASCII
        for key in sorted(k for k in out if not str(k).startswith("_")):
            val = out[key]
            if not isinstance(val, str) or not val:
                continue
            repaired = val
            for bad, good in _CP1252_REPLACEMENTS:
                if bad in repaired:
                    repaired = repaired.replace(bad, good)
            if repaired != val:
                out[key] = repaired
                remediation_log.append(
                    {
                        "rule_id": "norm.cp1252_repair",
                        "stage": "normalise",
                        "field": str(key),
                        "line_number": line_number,
                        "before_sample": val[:80],
                        "after_sample": repaired[:80],
                    }
                )

        # (e) norm.iso8601_utc: Normalize unambiguous timestamps into strict YYYY-MM-DDTHH:MM:SSZ
        ts_val = out.get("feed_timestamp")
        if isinstance(ts_val, str) and ts_val.strip():
            iso_norm = _normalize_unambiguous_iso8601_utc(ts_val)
            if iso_norm is not None and iso_norm != ts_val:
                out["feed_timestamp"] = iso_norm
                remediation_log.append(
                    {
                        "rule_id": "norm.iso8601_utc",
                        "stage": "normalise",
                        "field": "feed_timestamp",
                        "line_number": line_number,
                        "before_sample": ts_val[:80],
                        "after_sample": iso_norm[:80],
                    }
                )

        cleaned_rows.append(out)

    return cleaned_rows, remediation_log


def normalize_rows(
    mapped_rows: Sequence[Mapping[str, Any]],
    connector_config: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Produce deterministic canonical rows sorted by (brand_norm, part_number_norm, line_number)."""
    mapping_cfg = connector_config.get("mapping", {}) or {}
    gates_cfg = connector_config.get("gates", {}) or {}
    gate2_cfg = gates_cfg.get("gate2", {}) or {}

    brand_aliases = mapping_cfg.get("brand_aliases") or {}
    transforms_set = set(mapping_cfg.get("transforms") or [])
    strip_leading_zeros = "strip_leading_zeros" in transforms_set
    atp_safety_buffer = int(gate2_cfg.get("atp_safety_buffer", 2))

    normalized: list[dict[str, Any]] = []
    for idx, row in enumerate(mapped_rows, start=1):
        line_number = int(row.get("_line_number", idx))
        brand_raw = trim_whitespace(row.get("brand", ""))
        part_number_raw = trim_whitespace(row.get("part_number", ""))

        brand_norm, part_number_norm, sku = normalize_brand_part(
            brand_raw,
            part_number_raw,
            brand_aliases,
            strip_leading_zeros=strip_leading_zeros,
        )

        qoh_parsed = coerce_int_qty(row.get("qoh"))
        qoh = qoh_parsed if qoh_parsed is not None else 0
        atp_parsed = coerce_int_qty(row.get("atp"))
        atp = compute_atp_buffer(qoh, atp_parsed, safety_buffer=atp_safety_buffer)

        unit_price_parsed = parse_decimal_price(row.get("unit_price"))
        unit_price, core_charge = isolate_core_charge(
            unit_price_parsed, row.get("core_charge")
        )
        list_price = parse_decimal_price(row.get("list_price"))
        weight_lbs = parse_decimal_price(row.get("weight_lbs"))

        description = trim_whitespace(row.get("description", ""))
        gtin = trim_whitespace(row.get("gtin", ""))
        pies_category = trim_whitespace(row.get("pies_category", ""))
        currency = trim_whitespace(row.get("currency", "")) or "USD"

        aces_fitment_id = trim_whitespace(row.get("aces_fitment_id", ""))
        aces_year = trim_whitespace(row.get("aces_year", ""))
        aces_make = trim_whitespace(row.get("aces_make", ""))
        aces_model = trim_whitespace(row.get("aces_model", ""))
        aces_submodel = trim_whitespace(row.get("aces_submodel", ""))
        aces_engine = trim_whitespace(row.get("aces_engine", ""))

        has_fitment = bool(aces_fitment_id) or bool(
            aces_year and aces_make and aces_model
        )

        aces_fitment = {
            "aces_fitment_id": aces_fitment_id,
            "aces_year": aces_year,
            "aces_make": aces_make,
            "aces_model": aces_model,
            "aces_submodel": aces_submodel,
            "aces_engine": aces_engine,
        }
        pies_specs = {
            "part_number": part_number_raw,
            "brand": brand_raw,
            "unit_price": unit_price if unit_price_parsed is not None else None,
            "description": description,
            "gtin": gtin,
            "pies_category": pies_category,
            "weight_lbs": weight_lbs,
            "list_price": list_price,
            "currency": currency,
        }

        supersession = trim_whitespace(row.get("supersession_part", "")) or None
        interchange_part = trim_whitespace(row.get("interchange_part", "")) or None
        has_supersession = bool(supersession)
        has_interchange = bool(interchange_part)
        feed_timestamp = trim_whitespace(row.get("feed_timestamp", "")) or None
        warehouse_code = trim_whitespace(row.get("warehouse_code", "")) or None

        payload = {
            "line_number": line_number,
            "brand_raw": brand_raw,
            "brand_norm": brand_norm,
            "part_number_raw": part_number_raw,
            "part_number_norm": part_number_norm,
            "sku": sku,
            "qoh": qoh,
            "atp": atp,
            "unit_price": unit_price,
            "core_charge": core_charge,
            "description": description,
            "has_fitment": has_fitment,
            "has_supersession": has_supersession,
            "has_interchange": has_interchange,
            "aces_fitment": aces_fitment,
            "pies_specs": pies_specs,
            "supersession": supersession,
            "interchange_part": interchange_part,
            "feed_timestamp": feed_timestamp,
            "warehouse_code": warehouse_code,
        }

        normalized.append(
            {
                "line_number": line_number,
                "brand_raw": brand_raw,
                "brand_norm": brand_norm,
                "part_number_raw": part_number_raw,
                "part_number_norm": part_number_norm,
                "sku": sku,
                "qoh": qoh,
                "atp": atp,
                "unit_price": unit_price,
                "core_charge": core_charge,
                "description": description,
                "has_fitment": has_fitment,
                "has_supersession": has_supersession,
                "has_interchange": has_interchange,
                "aces_fitment": aces_fitment,
                "pies_specs": pies_specs,
                "supersession": supersession,
                "interchange_part": interchange_part,
                "feed_timestamp": feed_timestamp,
                "payload": payload,
            }
        )

    normalized.sort(
        key=lambda item: (
            item["brand_norm"],
            item["part_number_norm"],
            item["line_number"],
        )
    )
    return normalized


__all__ = ["apply_deterministic_normalizations", "normalize_rows"]
