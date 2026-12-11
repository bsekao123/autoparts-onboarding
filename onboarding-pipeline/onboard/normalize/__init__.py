"""Core normalization boundary (100% Python stdlib).

Owns Brand + Part-Number canonicalization, QOH vs. ATP safety-buffer isolation,
refundable core-charge separation, supersession flags, ACES/PIES splitting,
and deterministic header mapping + mapping_memory lookup.
"""

from __future__ import annotations

from onboard.normalize.canonical import apply_deterministic_normalizations, normalize_rows
from onboard.normalize.fuzzy_mapper import (
    benchmark_eval_set,
    propose_fuzzy_header,
    resolve_with_memory_and_fuzzy,
    suggest_nearest_connector_diff,
)
from onboard.normalize.mapper import (
    MAX_MASKED_SAMPLE_ROWS,
    MappingResult,
    apply_mapping_to_rows,
    collect_masked_samples,
    mask_sample_value,
    propose_header_heuristic,
    resolve_headers,
)
from onboard.normalize.transforms import (
    CANONICAL_FIELDS,
    NAMED_TRANSFORMS,
    coerce_int_qty,
    compute_atp_buffer,
    isolate_core_charge,
    normalize_brand_part,
    normalize_header,
    parse_decimal_price,
    strip_bom,
    trim_whitespace,
)

__all__ = [
    "CANONICAL_FIELDS",
    "MAX_MASKED_SAMPLE_ROWS",
    "NAMED_TRANSFORMS",
    "MappingResult",
    "apply_deterministic_normalizations",
    "apply_mapping_to_rows",
    "benchmark_eval_set",
    "coerce_int_qty",
    "collect_masked_samples",
    "compute_atp_buffer",
    "isolate_core_charge",
    "mask_sample_value",
    "normalize_brand_part",
    "normalize_header",
    "normalize_rows",
    "parse_decimal_price",
    "propose_fuzzy_header",
    "propose_header_heuristic",
    "resolve_headers",
    "resolve_with_memory_and_fuzzy",
    "strip_bom",
    "suggest_nearest_connector_diff",
    "trim_whitespace",
]
