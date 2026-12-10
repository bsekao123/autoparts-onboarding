"""Canonical row normalization (Brand+SKU, QOH/ATP, Core Charge, ACES/PIES).

100% Python stdlib (AST Rule 3 compliant).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from onboard.normalize.transforms import (
    coerce_int_qty,
    compute_atp_buffer,
    isolate_core_charge,
    normalize_brand_part,
    parse_decimal_price,
    trim_whitespace,
)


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


__all__ = ["normalize_rows"]
