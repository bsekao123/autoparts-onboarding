"""Gate 2 canonical validation (ACES fitment, PIES completeness, collisions) (100% stdlib)."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")


def _has_field_value(row: Mapping[str, Any], field: str) -> bool:
    if field == "part_number":
        return bool(str(row.get("part_number_norm") or row.get("part_number_raw") or "").strip())
    if field == "brand":
        return bool(str(row.get("brand_norm") or row.get("brand_raw") or "").strip())
    if field == "unit_price":
        val = row.get("unit_price")
        try:
            return val is not None and float(val) > 0.0
        except (TypeError, ValueError):
            return False
    val = row.get(field)
    if val is not None and str(val).strip():
        return True
    pies_specs = row.get("pies_specs")
    if isinstance(pies_specs, Mapping):
        pval = pies_specs.get(field)
        if pval is not None and str(pval).strip():
            return True
    payload = row.get("payload")
    if isinstance(payload, Mapping):
        pval = payload.get(field)
        if pval is not None and str(pval).strip():
            return True
    return False


def _make_gate2_finding(
    *,
    check_id: str,
    severity: str,
    category: str,
    line_number: int,
    column_name: str | None,
    sku: str | None,
    message: str,
    sample_value: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "gate": "gate2",
        "check_id": check_id,
        "severity": severity,
        "category": category,
        "line_number": int(line_number),
        "column_name": column_name,
        "sku": sku,
        "message": message,
        "sample_value": sample_value,
        "is_spc_anomaly": False,
        "details": details or {},
    }


def evaluate_gate2(
    normalized_rows: Sequence[Mapping[str, Any]],
    connector_config: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate Gate 2 canonical checks via identity mapping on normalized rows."""
    gate2_cfg = connector_config.get("gates", {}).get("gate2", {})
    min_aces_pct = float(gate2_cfg.get("min_aces_fitment_coverage_pct", 80.0))
    pies_required_fields = list(
        gate2_cfg.get("pies_required_fields", ["part_number", "brand", "unit_price"])
    )
    dup_policy = str(gate2_cfg.get("duplicate_brand_sku_policy", "block")).strip().lower()
    require_core_isolation = bool(gate2_cfg.get("require_core_charge_isolation", True))

    total_skus = len(normalized_rows)
    skus_with_aces_fitment = sum(1 for r in normalized_rows if bool(r.get("has_fitment")))
    aces_fitment_coverage_pct = (
        round((skus_with_aces_fitment / float(total_skus)) * 100.0, 2)
        if total_skus > 0
        else 0.0
    )

    pies_complete_skus = 0
    for row in normalized_rows:
        if all(_has_field_value(row, f) for f in pies_required_fields):
            pies_complete_skus += 1
    pies_completeness_pct = (
        round((pies_complete_skus / float(total_skus)) * 100.0, 2)
        if total_skus > 0
        else 0.0
    )

    findings: list[dict[str, Any]] = []
    gate2_only_findings: list[dict[str, Any]] = []

    if total_skus > 0 and aces_fitment_coverage_pct < min_aces_pct and min_aces_pct > 0.0:
        fitment_finding = _make_gate2_finding(
            check_id="gate2.aces_fitment_coverage",
            severity="CRITICAL",
            category="fitment",
            line_number=0,
            column_name="aces_fitment",
            sku=None,
            message=(
                f"{aces_fitment_coverage_pct:.1f}% ACES fitment coverage below "
                f"threshold {min_aces_pct:.1f}%"
            ),
            sample_value=f"{aces_fitment_coverage_pct:.1f}%",
            details={
                "aces_fitment_coverage_pct": aces_fitment_coverage_pct,
                "min_aces_fitment_coverage_pct": min_aces_pct,
                "skus_with_aces_fitment": skus_with_aces_fitment,
                "total_skus": total_skus,
            },
        )
        findings.append(fitment_finding)
        gate2_only_findings.append(fitment_finding)

    if total_skus > 0 and pies_complete_skus < total_skus:
        pies_finding = _make_gate2_finding(
            check_id="gate2.pies_completeness",
            severity="WARNING",
            category="schema",
            line_number=0,
            column_name=None,
            sku=None,
            message=(
                f"{pies_completeness_pct:.1f}% PIES completeness "
                f"({pies_complete_skus}/{total_skus} SKUs)"
            ),
            sample_value=f"{pies_completeness_pct:.1f}%",
            details={
                "pies_completeness_pct": pies_completeness_pct,
                "pies_complete_skus": pies_complete_skus,
                "total_skus": total_skus,
                "required_fields": pies_required_fields,
            },
        )
        findings.append(pies_finding)
        gate2_only_findings.append(pies_finding)

    supersession_flagged_skus = 0
    interchange_flagged_skus = 0
    seen_brand_part: dict[tuple[str, str], int] = {}
    for idx, row in enumerate(normalized_rows, start=1):
        line_no = int(row.get("line_number") or idx)
        brand_norm = str(row.get("brand_norm") or "").strip()
        part_norm = str(row.get("part_number_norm") or "").strip()
        sku = str(row.get("sku") or f"{brand_norm}:{part_norm}").strip(":")

        sup_raw = row.get("supersession") or row.get("supersession_part")
        if bool(row.get("has_supersession")) or (sup_raw is not None and str(sup_raw).strip()):
            supersession_flagged_skus += 1
        inter_raw = row.get("interchange_part")
        if bool(row.get("has_interchange")) or (inter_raw is not None and str(inter_raw).strip()):
            interchange_flagged_skus += 1

        if sup_raw is not None and part_norm:
            sup_norm = _NON_ALNUM_RE.sub("", str(sup_raw).strip().upper())
            if sup_norm and sup_norm == part_norm:
                findings.append(
                    _make_gate2_finding(
                        check_id="gate2.self_supersession",
                        severity="WARNING",
                        category="schema",
                        line_number=line_no,
                        column_name="supersession_part",
                        sku=sku,
                        message=(
                            f"SKU {sku} supersedes itself ({sup_raw}) at line {line_no}."
                        ),
                        sample_value=str(sup_raw),
                    )
                )

        if part_norm:
            key = (brand_norm, part_norm)
            if key in seen_brand_part:
                dup_sev = "CRITICAL" if dup_policy == "block" else "WARNING"
                findings.append(
                    _make_gate2_finding(
                        check_id="gate2.duplicate_brand_sku",
                        severity=dup_sev,
                        category="schema",
                        line_number=line_no,
                        column_name="sku",
                        sku=sku,
                        message=(
                            f"Normalized Brand+SKU collision for {sku} at line {line_no} "
                            f"(first seen at line {seen_brand_part[key]})."
                        ),
                        sample_value=sku,
                        details={"first_line_number": seen_brand_part[key]},
                    )
                )
            else:
                seen_brand_part[key] = line_no

        if require_core_isolation:
            try:
                core_val = float(row.get("core_charge") or 0.0)
            except (TypeError, ValueError):
                core_val = 0.0
            if core_val < 0.0:
                findings.append(
                    _make_gate2_finding(
                        check_id="gate2.negative_core_charge",
                        severity="CRITICAL",
                        category="schema",
                        line_number=line_no,
                        column_name="core_charge",
                        sku=sku,
                        message=f"Negative core_charge ({core_val:.2f}) for {sku} at line {line_no}.",
                        sample_value=f"{core_val:.2f}",
                    )
                )

    findings.sort(
        key=lambda f: (
            str(f.get("check_id", "")),
            int(f.get("line_number") or 0),
            str(f.get("sku") or ""),
            str(f.get("message", "")),
        )
    )

    critical_count = sum(1 for f in findings if f.get("severity") == "CRITICAL")
    warning_count = sum(1 for f in findings if f.get("severity") == "WARNING")
    verdict = "BLOCK" if critical_count > 0 else ("WARN" if warning_count > 0 else "PASS")

    return {
        "verdict": verdict,
        "critical_count": critical_count,
        "warning_count": warning_count,
        "findings": findings,
        "aces_pies_coverage": {
            "total_skus": total_skus,
            "skus_with_aces_fitment": skus_with_aces_fitment,
            "aces_fitment_coverage_pct": aces_fitment_coverage_pct,
            "pies_complete_skus": pies_complete_skus,
            "pies_completeness_pct": pies_completeness_pct,
            "supersession_flagged_skus": supersession_flagged_skus,
            "interchange_flagged_skus": interchange_flagged_skus,
            "gate2_only_findings": gate2_only_findings,
        },
    }
