"""Declarative Rung-2 field transforms and automotive aftermarket canonicalizers.

100% Python stdlib (AST Rule 3 compliant).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from typing import Any

CANONICAL_FIELDS: tuple[str, ...] = (
    "part_number",
    "brand",
    "qoh",
    "atp",
    "unit_price",
    "core_charge",
    "list_price",
    "currency",
    "description",
    "gtin",
    "aces_year",
    "aces_make",
    "aces_model",
    "aces_submodel",
    "aces_engine",
    "aces_fitment_id",
    "pies_category",
    "weight_lbs",
    "supersession_part",
    "interchange_part",
    "feed_timestamp",
    "warehouse_code",
    "ignore",
)

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")
_HEADER_SEP_RE = re.compile(r"[^a-z0-9]+")
_CURRENCY_RE = re.compile(r"[$€£¥]|\b(?:USD|CAD|EUR|GBP|MXN)\b", re.IGNORECASE)
_EU_DECIMAL_RE = re.compile(r"^-?\d+,\d{1,2}$")
_US_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_EU_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:\.\d{3})+,\d{1,2}$")
_INT_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.0+)?$")


def strip_bom(value: Any) -> str:
    """Strip leading UTF-8 BOM and coerce None to empty string."""
    if value is None:
        return ""
    return str(value).lstrip("\ufeff")


def trim_whitespace(value: Any) -> str:
    """Strip BOM and leading/trailing whitespace."""
    return strip_bom(value).strip()


def normalize_header(header: str) -> str:
    """Normalize a raw column/element header while preserving leading '@' for XML attrs."""
    text = strip_bom(header).strip()
    if not text:
        return ""
    prefix = "@" if text.startswith("@") else ""
    body = text[1:] if prefix else text
    norm_body = _HEADER_SEP_RE.sub("_", body.lower()).strip("_")
    return f"{prefix}{norm_body}" if norm_body else prefix


def parse_decimal_price(value: Any) -> float | None:
    """Parse currency/decimal strings (US & EU commas) into a finite float or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None

    text = trim_whitespace(value)
    if not text:
        return None

    cleaned = _CURRENCY_RE.sub("", text).strip().replace(" ", "")
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        if _EU_THOUSANDS_RE.match(cleaned):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if _EU_DECIMAL_RE.match(cleaned):
            cleaned = cleaned.replace(",", ".")
        elif _US_THOUSANDS_RE.match(cleaned):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")

    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def coerce_int_qty(value: Any) -> int | None:
    """Coerce integer or whole-number float strings (e.g. '15', '15.0', '-3') to int."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None

    text = trim_whitespace(value)
    if not text:
        return None

    if _INT_THOUSANDS_RE.match(text):
        text = text.replace(",", "")

    try:
        return int(text)
    except ValueError:
        pass

    try:
        num = float(text)
    except ValueError:
        return None
    if math.isfinite(num) and num.is_integer():
        return int(num)
    return None


def normalize_brand_part(
    brand: Any,
    part_number: Any,
    brand_aliases: Mapping[str, str] | None = None,
    *,
    strip_leading_zeros: bool = False,
) -> tuple[str, str, str]:
    """Normalize Brand + Part-Number into (brand_norm, part_number_norm, canonical_sku)."""
    brand_str = trim_whitespace(brand)
    if brand_aliases:
        alias_lookup = {
            trim_whitespace(k).upper(): trim_whitespace(v)
            for k, v in brand_aliases.items()
        }
        resolved_brand = alias_lookup.get(brand_str.upper(), brand_str)
    else:
        resolved_brand = brand_str

    brand_norm = _NON_ALNUM_RE.sub("", resolved_brand.upper())
    part_number_norm = _NON_ALNUM_RE.sub("", trim_whitespace(part_number).upper())

    if strip_leading_zeros and part_number_norm:
        part_number_norm = part_number_norm.lstrip("0") or "0"

    canonical_sku = f"{brand_norm}:{part_number_norm}" if (brand_norm or part_number_norm) else ""
    return (brand_norm, part_number_norm, canonical_sku)


def compute_atp_buffer(qoh: int, atp_raw: int | None, safety_buffer: int = 2) -> int:
    """Return explicit valid ATP if present, else max(0, qoh - safety_buffer)."""
    if atp_raw is not None and atp_raw >= 0:
        return int(atp_raw)
    return max(0, int(qoh) - max(0, int(safety_buffer)))


def isolate_core_charge(unit_price: float | None, core_charge_raw: Any) -> tuple[float, float]:
    """Isolate refundable core charge from unit price (preserving negative values for Gate 2)."""
    price = float(unit_price) if (unit_price is not None and math.isfinite(float(unit_price))) else 0.0
    core_parsed = parse_decimal_price(core_charge_raw)
    core = float(core_parsed) if core_parsed is not None else 0.0
    return (round(price, 4), round(core, 4))


def strip_leading_zeros(value: Any) -> str:
    """Strip leading zeros from alphanumeric SKU/part tokens while preserving '0'."""
    text = trim_whitespace(value)
    if not text:
        return ""
    return text.lstrip("0") or "0"


def split_aces_pies(row: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a mapped/canonical row into separate ACES fitment and PIES spec dicts."""
    aces_fitment = {
        "aces_fitment_id": trim_whitespace(row.get("aces_fitment_id", "")),
        "aces_year": trim_whitespace(row.get("aces_year", "")),
        "aces_make": trim_whitespace(row.get("aces_make", "")),
        "aces_model": trim_whitespace(row.get("aces_model", "")),
        "aces_submodel": trim_whitespace(row.get("aces_submodel", "")),
        "aces_engine": trim_whitespace(row.get("aces_engine", "")),
    }
    pies_specs = {
        "part_number": trim_whitespace(row.get("part_number", "")),
        "brand": trim_whitespace(row.get("brand", "")),
        "unit_price": parse_decimal_price(row.get("unit_price")),
        "description": trim_whitespace(row.get("description", "")),
        "gtin": trim_whitespace(row.get("gtin", "")),
        "pies_category": trim_whitespace(row.get("pies_category", "")),
        "weight_lbs": parse_decimal_price(row.get("weight_lbs")),
        "list_price": parse_decimal_price(row.get("list_price")),
        "currency": trim_whitespace(row.get("currency", "")) or "USD",
    }
    return (aces_fitment, pies_specs)


def flag_supersession(row: Mapping[str, Any]) -> dict[str, bool]:
    """Return boolean supersession and interchange flags for a supplier row."""
    sup = trim_whitespace(row.get("supersession_part") or row.get("supersession") or "")
    inter = trim_whitespace(row.get("interchange_part") or "")
    return {
        "has_supersession": bool(sup),
        "has_interchange": bool(inter),
    }


def lift_xml_root_timestamp(row: Mapping[str, Any], root_ts: Any) -> dict[str, Any]:
    """Lift a root-level XML timestamp into row['feed_timestamp'] when absent."""
    out = dict(row)
    if not trim_whitespace(out.get("feed_timestamp", "")):
        lifted = trim_whitespace(root_ts)
        if lifted:
            out["feed_timestamp"] = lifted
    return out


NAMED_TRANSFORMS: dict[str, Callable[..., Any]] = {
    "strip_bom": strip_bom,
    "trim_whitespace": trim_whitespace,
    "normalize_brand_part": normalize_brand_part,
    "strip_leading_zeros": strip_leading_zeros,
    "parse_decimal_price": parse_decimal_price,
    "isolate_core_charge": isolate_core_charge,
    "compute_atp_buffer": compute_atp_buffer,
    "coerce_int_qty": coerce_int_qty,
    "split_aces_pies": split_aces_pies,
    "lift_xml_root_timestamp": lift_xml_root_timestamp,
    "flag_supersession": flag_supersession,
}

__all__ = [
    "CANONICAL_FIELDS",
    "NAMED_TRANSFORMS",
    "coerce_int_qty",
    "compute_atp_buffer",
    "flag_supersession",
    "isolate_core_charge",
    "lift_xml_root_timestamp",
    "normalize_brand_part",
    "normalize_header",
    "parse_decimal_price",
    "split_aces_pies",
    "strip_bom",
    "strip_leading_zeros",
    "trim_whitespace",
]
