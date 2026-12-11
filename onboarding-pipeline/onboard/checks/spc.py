"""Statistical Process Control (SPC) anomaly detectors (100% stdlib)."""

from __future__ import annotations

import statistics
from typing import Any, Mapping, Sequence


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    cleaned = (
        text.replace("$", "")
        .replace("€", "")
        .replace("£", "")
        .replace(",", "")
        .strip()
    )
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    if not text:
        return None
    cleaned = text.replace(",", "").strip()
    try:
        return int(cleaned)
    except ValueError:
        try:
            fval = float(cleaned)
            return int(fval) if fval.is_integer() else None
        except ValueError:
            return None


def _extract_sku(row: Mapping[str, Any]) -> str | None:
    sku = str(row.get("sku") or "").strip()
    if sku:
        return sku
    part = str(row.get("part_number") or "").strip()
    brand = str(row.get("brand") or "").strip()
    if brand and part:
        return f"{brand}:{part}"
    return part or None


def _make_spc_finding(
    *,
    check_id: str,
    severity: str,
    line_number: int,
    column_name: str | None,
    sku: str | None,
    message: str,
    sample_value: str | None,
    details: dict[str, Any],
) -> dict[str, Any]:
    return {
        "gate": "gate1",
        "check_id": check_id,
        "severity": severity,
        "category": "spc_anomaly",
        "line_number": int(line_number),
        "column_name": column_name,
        "sku": sku,
        "message": message,
        "sample_value": sample_value,
        "is_spc_anomaly": True,
        "details": details,
    }


def evaluate_spc(
    mapped_rows: Sequence[Mapping[str, Any]],
    gate1_config: Mapping[str, Any],
    *,
    previous_run_stats: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate SPC anomaly detectors and return (spc_findings, spc_anomaly_badges)."""
    findings: list[dict[str, Any]] = []
    badges: list[dict[str, Any]] = []

    price_multiple = float(gate1_config.get("price_outlier_median_multiple", 10.0))
    const_qty_min_rows = int(gate1_config.get("constant_qty_trap_min_rows", 20))
    cliff_drop_pct = float(gate1_config.get("cliff_to_zero_drop_pct", 80.0))
    sku_collapse_pct = float(gate1_config.get("sku_collapse_drop_pct", 50.0))
    drift_pct_threshold = float(gate1_config.get("distribution_drift_pct", 50.0))

    positive_prices: list[tuple[int, str | None, float, Any]] = []
    qoh_rows: list[tuple[int, str | None, int]] = []

    for idx, row in enumerate(mapped_rows, start=1):
        line_no = int(row.get("_line_number") or row.get("line_number") or idx)
        sku = _extract_sku(row)

        raw_price = row.get("unit_price")
        price_val = _parse_float(raw_price)
        if price_val is not None and price_val > 0.0:
            positive_prices.append((line_no, sku, price_val, raw_price))

        qoh_val = _parse_int(row.get("qoh"))
        if qoh_val is not None:
            qoh_rows.append((line_no, sku, qoh_val))

    median_price: float | None = None
    if len(positive_prices) >= 3:
        median_price = float(statistics.median(p for _, _, p, _ in positive_prices))
        if median_price > 0.0:
            threshold_price = median_price * price_multiple
            outliers = [
                item for item in positive_prices if item[2] >= threshold_price
            ]
            if outliers:
                max_ratio = max(p / median_price for _, _, p, _ in outliers)
                badges.append(
                    {
                        "check_id": "spc.price_outlier_10x",
                        "label": f"Price Outlier (>= {price_multiple:.1f}x median)",
                        "severity": "WARNING",
                        "metric_value": round(max_ratio, 4),
                        "threshold": float(price_multiple),
                        "affected_skus": len(outliers),
                    }
                )
                for line_no, sku, price_val, raw_price in outliers:
                    ratio = price_val / median_price
                    findings.append(
                        _make_spc_finding(
                            check_id="spc.price_outlier_10x",
                            severity="WARNING",
                            line_number=line_no,
                            column_name="unit_price",
                            sku=sku,
                            message=(
                                f"Unit price {price_val:.2f} is {ratio:.2f}x median "
                                f"({median_price:.2f}), threshold {price_multiple:.1f}x"
                            ),
                            sample_value=str(raw_price) if raw_price is not None else None,
                            details={
                                "unit_price": price_val,
                                "median_price": median_price,
                                "multiple": round(ratio, 4),
                                "threshold": float(price_multiple),
                            },
                        )
                    )

    if len(qoh_rows) >= const_qty_min_rows:
        distinct_qtys = {q for _, _, q in qoh_rows}
        if len(distinct_qtys) == 1:
            const_qty = next(iter(distinct_qtys))
            first_line, first_sku, _ = qoh_rows[0]
            badges.append(
                {
                    "check_id": "spc.constant_qty_trap",
                    "label": f"Constant Quantity Trap (qoh={const_qty})",
                    "severity": "WARNING",
                    "metric_value": float(len(qoh_rows)),
                    "threshold": float(const_qty_min_rows),
                    "affected_skus": len(qoh_rows),
                }
            )
            findings.append(
                _make_spc_finding(
                    check_id="spc.constant_qty_trap",
                    severity="WARNING",
                    line_number=first_line,
                    column_name="qoh",
                    sku=first_sku,
                    message=(
                        f"Constant quantity trap: all {len(qoh_rows)} SKUs report "
                        f"identical qoh={const_qty}"
                    ),
                    sample_value=str(const_qty),
                    details={
                        "constant_qoh": const_qty,
                        "row_count": len(qoh_rows),
                        "min_rows": const_qty_min_rows,
                    },
                )
            )

    if previous_run_stats:
        prev_total = int(previous_run_stats.get("total_skus") or 0)
        curr_total = len(mapped_rows)

        if prev_total > 0:
            collapse_pct = ((prev_total - curr_total) / float(prev_total)) * 100.0
            if collapse_pct >= sku_collapse_pct:
                affected = max(1, prev_total - curr_total)
                badges.append(
                    {
                        "check_id": "spc.sku_collapse",
                        "label": f"SKU Count Collapse (-{collapse_pct:.1f}%)",
                        "severity": "WARNING",
                        "metric_value": round(collapse_pct, 2),
                        "threshold": float(sku_collapse_pct),
                        "affected_skus": affected,
                    }
                )
                findings.append(
                    _make_spc_finding(
                        check_id="spc.sku_collapse",
                        severity="WARNING",
                        line_number=1,
                        column_name="part_number",
                        sku=None,
                        message=(
                            f"SKU count collapsed {collapse_pct:.1f}% "
                            f"({prev_total} -> {curr_total}, threshold {sku_collapse_pct:.1f}%)"
                        ),
                        sample_value=str(curr_total),
                        details={
                            "previous_total_skus": prev_total,
                            "current_total_skus": curr_total,
                            "drop_pct": round(collapse_pct, 2),
                        },
                    )
                )

        prev_nonzero_pct = _parse_float(previous_run_stats.get("nonzero_qty_pct"))
        if prev_nonzero_pct is None and prev_total > 0:
            prev_nz = _parse_float(previous_run_stats.get("nonzero_qty_skus"))
            if prev_nz is not None:
                prev_nonzero_pct = (prev_nz / float(prev_total)) * 100.0

        if prev_nonzero_pct is not None and prev_nonzero_pct > 0.0 and qoh_rows:
            curr_nz = sum(1 for _, _, q in qoh_rows if q > 0)
            curr_nonzero_pct = (curr_nz / float(len(qoh_rows))) * 100.0
            drop_pct = ((prev_nonzero_pct - curr_nonzero_pct) / prev_nonzero_pct) * 100.0
            if drop_pct >= cliff_drop_pct:
                sev = "CRITICAL" if curr_nz == 0 else "WARNING"
                affected = max(1, len(qoh_rows) - curr_nz)
                badges.append(
                    {
                        "check_id": "spc.cliff_to_zero",
                        "label": f"Cliff-to-Zero Stock (-{drop_pct:.1f}%)",
                        "severity": sev,
                        "metric_value": round(drop_pct, 2),
                        "threshold": float(cliff_drop_pct),
                        "affected_skus": affected,
                    }
                )
                findings.append(
                    _make_spc_finding(
                        check_id="spc.cliff_to_zero",
                        severity=sev,
                        line_number=1,
                        column_name="qoh",
                        sku=None,
                        message=(
                            f"In-stock SKU share dropped {drop_pct:.1f}% "
                            f"({prev_nonzero_pct:.1f}% -> {curr_nonzero_pct:.1f}%)"
                        ),
                        sample_value=f"{curr_nonzero_pct:.1f}%",
                        details={
                            "previous_nonzero_pct": round(prev_nonzero_pct, 2),
                            "current_nonzero_pct": round(curr_nonzero_pct, 2),
                            "drop_pct": round(drop_pct, 2),
                        },
                    )
                )

        prev_median = _parse_float(previous_run_stats.get("median_price"))
        if prev_median is not None and prev_median > 0.0 and median_price is not None:
            drift_pct = (abs(median_price - prev_median) / prev_median) * 100.0
            if drift_pct >= drift_pct_threshold:
                badges.append(
                    {
                        "check_id": "spc.distribution_drift",
                        "label": f"Price Distribution Drift ({drift_pct:.1f}%)",
                        "severity": "WARNING",
                        "metric_value": round(drift_pct, 2),
                        "threshold": float(drift_pct_threshold),
                        "affected_skus": max(1, len(positive_prices)),
                    }
                )
                findings.append(
                    _make_spc_finding(
                        check_id="spc.distribution_drift",
                        severity="WARNING",
                        line_number=1,
                        column_name="unit_price",
                        sku=None,
                        message=(
                            f"Median price drifted {drift_pct:.1f}% "
                            f"({prev_median:.2f} -> {median_price:.2f})"
                        ),
                        sample_value=f"{median_price:.2f}",
                        details={
                            "previous_median_price": prev_median,
                            "current_median_price": median_price,
                            "drift_pct": round(drift_pct, 2),
                        },
                    )
                )

    return findings, badges
