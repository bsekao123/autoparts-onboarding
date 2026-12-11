"""Gate 1 raw & statistical feed validation checks (100% stdlib)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .spc import evaluate_spc

_ALNUM_RE = re.compile(r"[^A-Z0-9]+")
_MDY_SLASH_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:[ T](\d{2}):(\d{2}):(\d{2}))?$")

ROW_LEVEL_CRITICAL_CHECKS: frozenset[str] = frozenset(
    {
        "gate1.negative_qty",
        "gate1.non_positive_price",
        "gate1.missing_part_number",
        "gate1.blank_brand",
        "gate1.duplicate_sku",
    }
)
_MOJIBAKE_MARKERS: tuple[str, ...] = (
    "\ufffd",
    "â€™",
    "â€œ",
    "â€\x9d",
    "â€”",
    "â€“",
    "Ã©",
    "Ã¨",
    "Ã¼",
    "Ã±",
    "Ã¶",
    "Ã¤",
    "Â ",
)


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


def _parse_iso_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            m_mdy = _MDY_SLASH_RE.match(text)
            if m_mdy:
                mo, d, y = int(m_mdy.group(1)), int(m_mdy.group(2)), int(m_mdy.group(3))
                # Only unambiguous MM/DD/YYYY when day > 12; ambiguous dates return None
                if 1 <= mo <= 12 and 13 <= d <= 31:
                    hh = int(m_mdy.group(4) or 0)
                    mm = int(m_mdy.group(5) or 0)
                    ss = int(m_mdy.group(6) or 0)
                    try:
                        dt = datetime(y, mo, d, hh, mm, ss)
                    except ValueError:
                        return None
                else:
                    return None
            else:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _norm_token(value: Any) -> str:
    if value is None:
        return ""
    return _ALNUM_RE.sub("", str(value).strip().upper())


def _extract_sku(row: Mapping[str, Any]) -> str | None:
    sku = str(row.get("sku") or "").strip()
    if sku:
        return sku
    part = str(row.get("part_number") or "").strip()
    brand = str(row.get("brand") or "").strip()
    if brand and part:
        return f"{brand}:{part}"
    return part or None


def _has_mojibake_text(value: Any) -> bool:
    if value is None:
        return False
    text = str(value)
    return any(marker in text for marker in _MOJIBAKE_MARKERS)


def _make_finding(
    *,
    check_id: str,
    severity: str,
    category: str,
    line_number: int,
    column_name: str | None,
    sku: str | None,
    message: str,
    sample_value: str | None = None,
    is_spc_anomaly: bool = False,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "gate": "gate1",
        "check_id": check_id,
        "severity": severity,
        "category": category,
        "line_number": int(line_number),
        "column_name": column_name,
        "sku": sku,
        "message": message,
        "sample_value": sample_value,
        "is_spc_anomaly": bool(is_spc_anomaly),
        "details": details or {},
    }


def evaluate_gate1(
    mapped_rows: Sequence[Mapping[str, Any]],
    connector_config: Mapping[str, Any],
    *,
    sniff_info: Mapping[str, Any] | None = None,
    evaluated_at: str,
    previous_run_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate Gate 1 raw & statistical checks on mapped supplier rows."""
    gates_cfg = connector_config.get("gates", {})
    gate1_cfg = gates_cfg.get("gate1", {})
    transport_cfg = connector_config.get("transport", {})

    max_blank_brand_pct = float(gate1_cfg.get("max_blank_brand_pct", 5.0))
    freshness_mode = str(gate1_cfg.get("freshness_mode", "warn_unverifiable")).strip().lower()
    cadence_hours = float(transport_cfg.get("cadence_hours", 0.0) or 0.0)
    stale_after_hours = float(transport_cfg.get("stale_after_hours", 24.0))

    findings: list[dict[str, Any]] = []

    if len(mapped_rows) == 0:
        findings.append(
            _make_finding(
                check_id="gate1.empty_feed",
                severity="CRITICAL",
                category="schema",
                line_number=0,
                column_name=None,
                sku=None,
                message="Feed contains 0 data rows after parsing.",
            )
        )

    mojibake_lines_seen: set[int] = set()
    if sniff_info:
        for ln in sniff_info.get("mojibake_lines") or ():
            line_int = int(ln)
            if line_int not in mojibake_lines_seen:
                mojibake_lines_seen.add(line_int)
                findings.append(
                    _make_finding(
                        check_id="gate1.encoding_mojibake",
                        severity="WARNING",
                        category="encoding",
                        line_number=line_int,
                        column_name=None,
                        sku=None,
                        message=f"Encoding mojibake detected at line {line_int}.",
                    )
                )

    seen_skus: dict[tuple[str, str], int] = {}
    blank_brand_rows: list[tuple[int, str | None]] = []
    parsed_timestamps: list[datetime] = []

    for idx, row in enumerate(mapped_rows, start=1):
        line_no = int(row.get("_line_number") or row.get("line_number") or idx)
        sku = _extract_sku(row)

        if line_no not in mojibake_lines_seen:
            for key, val in row.items():
                if str(key).startswith("_"):
                    continue
                if _has_mojibake_text(val):
                    mojibake_lines_seen.add(line_no)
                    findings.append(
                        _make_finding(
                            check_id="gate1.encoding_mojibake",
                            severity="WARNING",
                            category="encoding",
                            line_number=line_no,
                            column_name=str(key),
                            sku=sku,
                            message=f"Encoding mojibake detected in column '{key}' at line {line_no}.",
                            sample_value=str(val)[:80],
                        )
                    )
                    break

        qoh_raw = row.get("qoh")
        qoh_val = _parse_int(qoh_raw)
        if qoh_val is not None and qoh_val < 0:
            findings.append(
                _make_finding(
                    check_id="gate1.negative_qty",
                    severity="CRITICAL",
                    category="schema",
                    line_number=line_no,
                    column_name="qoh",
                    sku=sku,
                    message=f"Negative quantity on hand (qoh={qoh_val}) at line {line_no}.",
                    sample_value=str(qoh_raw),
                )
            )
        else:
            atp_raw = row.get("atp")
            atp_val = _parse_int(atp_raw)
            if atp_val is not None and atp_val < 0:
                findings.append(
                    _make_finding(
                        check_id="gate1.negative_qty",
                        severity="CRITICAL",
                        category="schema",
                        line_number=line_no,
                        column_name="atp",
                        sku=sku,
                        message=f"Negative available quantity (atp={atp_val}) at line {line_no}.",
                        sample_value=str(atp_raw),
                    )
                )

        price_raw = row.get("unit_price")
        price_val = _parse_float(price_raw)
        if price_val is None or price_val <= 0.0:
            findings.append(
                _make_finding(
                    check_id="gate1.non_positive_price",
                    severity="CRITICAL",
                    category="schema",
                    line_number=line_no,
                    column_name="unit_price",
                    sku=sku,
                    message=f"Zero, negative, or invalid unit_price ({price_raw!r}) at line {line_no}.",
                    sample_value=None if price_raw is None else str(price_raw),
                )
            )

        part_raw = str(row.get("part_number") or "").strip()
        if not part_raw:
            findings.append(
                _make_finding(
                    check_id="gate1.missing_part_number",
                    severity="CRITICAL",
                    category="schema",
                    line_number=line_no,
                    column_name="part_number",
                    sku=sku,
                    message=f"Missing required part_number at line {line_no}.",
                    sample_value="",
                )
            )

        brand_raw = str(row.get("brand") or "").strip()
        if not brand_raw:
            blank_brand_rows.append((line_no, sku))

        brand_clean = _norm_token(brand_raw)
        part_clean = _norm_token(row.get("part_number"))
        if part_clean:
            sku_key = (brand_clean, part_clean)
            if sku_key in seen_skus:
                first_line = seen_skus[sku_key]
                findings.append(
                    _make_finding(
                        check_id="gate1.duplicate_sku",
                        severity="CRITICAL",
                        category="schema",
                        line_number=line_no,
                        column_name="part_number",
                        sku=sku,
                        message=(
                            f"Duplicate SKU {sku or part_clean} at line {line_no} "
                            f"(first seen at line {first_line})."
                        ),
                        sample_value=sku,
                        details={"first_line_number": first_line},
                    )
                )
            else:
                seen_skus[sku_key] = line_no

        ts_raw = row.get("feed_timestamp") or row.get("@generated_at")
        ts_dt = _parse_iso_datetime(ts_raw)
        if ts_dt is not None:
            parsed_timestamps.append(ts_dt)

    if blank_brand_rows and len(mapped_rows) > 0:
        blank_pct = (len(blank_brand_rows) / float(len(mapped_rows))) * 100.0
        blank_sev = "CRITICAL" if blank_pct > max_blank_brand_pct else "WARNING"
        affected_lines = [ln for ln, _ in blank_brand_rows]
        lines_str = ", ".join(f"L{ln}" for ln in affected_lines)
        findings.append(
            _make_finding(
                check_id="gate1.blank_brand",
                severity=blank_sev,
                category="schema",
                line_number=affected_lines[0],
                column_name="brand",
                sku=blank_brand_rows[0][1],
                message=(
                    f"Blank brands on lines {lines_str} "
                    f"({blank_pct:.2f}% blank vs max {max_blank_brand_pct:.2f}%)."
                ),
                sample_value="",
                details={
                    "blank_brand_pct": round(blank_pct, 2),
                    "max_blank_brand_pct": max_blank_brand_pct,
                    "blank_row_count": len(blank_brand_rows),
                    "affected_lines": affected_lines,
                },
            )
        )

    if len(mapped_rows) > 0:
        eval_dt = _parse_iso_datetime(evaluated_at)
        if not parsed_timestamps or eval_dt is None:
            fresh_sev = "CRITICAL" if freshness_mode == "strict" else "WARNING"
            findings.append(
                _make_finding(
                    check_id="freshness.unverifiable",
                    severity=fresh_sev,
                    category="freshness",
                    line_number=1,
                    column_name="feed_timestamp",
                    sku=None,
                    message=(
                        f"Feed timestamp missing or unverifiable "
                        f"(freshness_mode={freshness_mode})."
                    ),
                    details={"freshness_mode": freshness_mode},
                )
            )
        else:
            newest_ts = max(parsed_timestamps)
            age_hours = (eval_dt - newest_ts).total_seconds() / 3600.0
            if age_hours > stale_after_hours:
                findings.append(
                    _make_finding(
                        check_id="gate1.stale_feed",
                        severity="CRITICAL",
                        category="freshness",
                        line_number=1,
                        column_name="feed_timestamp",
                        sku=None,
                        message=(
                            f"Feed age {age_hours:.2f}h exceeds stale_after_hours "
                            f"({stale_after_hours:.2f}h)."
                        ),
                        sample_value=newest_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        details={
                            "age_hours": round(age_hours, 2),
                            "stale_after_hours": stale_after_hours,
                        },
                    )
                )
            elif (
                bool(gate1_cfg.get("warn_on_cadence_overdue", False))
                and cadence_hours > 0.0
                and age_hours > cadence_hours
            ):
                findings.append(
                    _make_finding(
                        check_id="gate1.cadence_overdue",
                        severity="WARNING",
                        category="freshness",
                        line_number=1,
                        column_name="feed_timestamp",
                        sku=None,
                        message=(
                            f"Feed age {age_hours:.2f}h exceeds cadence_hours "
                            f"({cadence_hours:.2f}h)."
                        ),
                        sample_value=newest_ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        details={
                            "age_hours": round(age_hours, 2),
                            "cadence_hours": cadence_hours,
                        },
                    )
                )

    spc_findings, spc_badges = evaluate_spc(
        mapped_rows,
        gate1_cfg,
        previous_run_stats=previous_run_stats,
    )
    findings.extend(spc_findings)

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
        "spc_anomaly_count": len(spc_badges),
        "findings": findings,
        "spc_anomalies": spc_badges,
    }
