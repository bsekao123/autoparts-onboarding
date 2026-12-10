"""Deterministic onboarding report renderer (100% stdlib)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

PIPELINE_STAGES: tuple[str, ...] = (
    "intake",
    "map",
    "gate1",
    "normalise",
    "gate2",
    "publish",
)


def _format_findings_block(findings: Sequence[Mapping[str, Any]]) -> list[str]:
    if not findings:
        return ["findings: none"]
    ordered = sorted(
        findings,
        key=lambda f: (
            str(f.get("check_id", "")),
            int(f.get("line_number") or 0),
            str(f.get("sku") or ""),
            str(f.get("message", "")),
        ),
    )
    return [
        f"- [{str(f.get('severity', 'WARNING')).upper()}] "
        f"{f.get('check_id', '')} (L{int(f.get('line_number') or 0)}): "
        f"{f.get('message', '')}"
        for f in ordered
    ]


def _resolve_hit_rate_pct(run_summary: Mapping[str, Any]) -> float:
    if "mapping_memory_hit_rate_pct" in run_summary:
        return float(run_summary["mapping_memory_hit_rate_pct"])
    total_headers = int(run_summary.get("total_headers") or 0)
    hits = int(run_summary.get("mapping_memory_hits") or 0)
    if total_headers > 0:
        return (hits / float(total_headers)) * 100.0
    raw_rate = run_summary.get("mapping_memory_hit_rate")
    if raw_rate is None:
        return 0.0
    val = float(raw_rate)
    return val * 100.0 if val <= 1.0 else val


def render_deterministic_report(
    run_summary: Mapping[str, Any],
    stage_events: Sequence[Mapping[str, Any]],
    gate1_result: Mapping[str, Any],
    gate2_result: Mapping[str, Any],
    normalized_rows: Sequence[Mapping[str, Any]],
    one_email: Mapping[str, Any],
) -> str:
    """Render deterministic plain-text onboarding report matching golden output byte-for-byte."""
    lines: list[str] = [
        "AUTOPARTS.COM ONBOARDING REPORT",
        "=" * 60,
        f"run_id: {run_summary.get('run_id', '')}",
        f"supplier_id: {run_summary.get('supplier_id', '')}",
        f"connector_id: {run_summary.get('connector_id', '')}",
        f"supplier_class: {run_summary.get('supplier_class', '')}",
        f"config_version: {run_summary.get('config_version', '')}",
        f"input_filename: {run_summary.get('input_filename', '')}",
        f"input_sha256: {run_summary.get('input_sha256', '')}",
        f"input_bytes: {int(run_summary.get('input_bytes') or 0)}",
        f"detected_format: {run_summary.get('detected_format', '')}",
        f"detected_encoding: {run_summary.get('detected_encoding', '')}",
        f"evaluated_at: {run_summary.get('evaluated_at', '')}",
        f"verdict: {run_summary.get('verdict', '')}",
        f"status: {run_summary.get('status', '')}",
        "",
        "STAGE SUMMARY",
        "-" * 60,
    ]

    latest_by_stage: dict[str, Mapping[str, Any]] = {}
    for ev in sorted(stage_events, key=lambda e: int(e.get("seq_num") or 0)):
        stage_name = str(ev.get("stage") or "").strip()
        if stage_name:
            latest_by_stage[stage_name] = ev

    for idx, stage_name in enumerate(PIPELINE_STAGES, start=1):
        ev = latest_by_stage.get(stage_name)
        if ev is not None:
            st = ev.get("status", "pending")
            clk = ev.get("clock_owner", "system")
        else:
            st = "pending"
            clk = "system"
        lines.append(f"{idx}. {stage_name}: {st} (clock={clk})")

    total_headers = int(run_summary.get("total_headers") or 0)
    resolved_headers = int(run_summary.get("resolved_headers", total_headers) or 0)
    mapping_memory_hits = int(run_summary.get("mapping_memory_hits") or 0)
    hit_rate_pct = _resolve_hit_rate_pct(run_summary)
    llm_calls = int(run_summary.get("llm_calls") or 0)
    unseen_headers = int(run_summary.get("unseen_headers") or 0)

    lines.extend(
        [
            "",
            "MAPPING TELEMETRY",
            "-" * 60,
            f"total_headers: {total_headers}",
            f"resolved_headers: {resolved_headers}",
            f"mapping_memory_hits: {mapping_memory_hits}",
            f"mapping_memory_hit_rate: {hit_rate_pct:.2f}%",
            f"llm_calls: {llm_calls}",
            f"unseen_headers: {unseen_headers}",
        ]
    )

    g1_findings = list(gate1_result.get("findings") or [])
    g1_spc_count = int(
        gate1_result.get("spc_anomaly_count", len(gate1_result.get("spc_anomalies") or []))
    )
    lines.extend(
        [
            "",
            "GATE 1 SUMMARY",
            "-" * 60,
            f"verdict: {gate1_result.get('verdict', '')}",
            f"critical_count: {int(gate1_result.get('critical_count') or 0)}",
            f"warning_count: {int(gate1_result.get('warning_count') or 0)}",
            f"spc_anomaly_count: {g1_spc_count}",
        ]
    )
    lines.extend(_format_findings_block(g1_findings))

    g2_findings = list(gate2_result.get("findings") or [])
    cov = gate2_result.get("aces_pies_coverage") or {}
    lines.extend(
        [
            "",
            "GATE 2 SUMMARY",
            "-" * 60,
            f"verdict: {gate2_result.get('verdict', '')}",
            f"critical_count: {int(gate2_result.get('critical_count') or 0)}",
            f"warning_count: {int(gate2_result.get('warning_count') or 0)}",
            f"total_skus: {int(cov.get('total_skus') or 0)}",
            f"skus_with_aces_fitment: {int(cov.get('skus_with_aces_fitment') or 0)}",
            f"aces_fitment_coverage_pct: {float(cov.get('aces_fitment_coverage_pct') or 0.0):.2f}%",
            f"pies_complete_skus: {int(cov.get('pies_complete_skus') or 0)}",
            f"pies_completeness_pct: {float(cov.get('pies_completeness_pct') or 0.0):.2f}%",
        ]
    )
    lines.extend(_format_findings_block(g2_findings))

    lines.extend(
        [
            "",
            "NORMALIZED SKUS (SORTED BY BRAND_NORM, PART_NUMBER_NORM)",
            "-" * 60,
        ]
    )
    sorted_rows = sorted(
        normalized_rows,
        key=lambda r: (
            str(r.get("brand_norm") or ""),
            str(r.get("part_number_norm") or ""),
            int(r.get("line_number") or 0),
        ),
    )
    if not sorted_rows:
        lines.append("- none")
    else:
        for row in sorted_rows:
            brand_norm = str(row.get("brand_norm") or "")
            part_norm = str(row.get("part_number_norm") or "")
            sku = str(row.get("sku") or f"{brand_norm}:{part_norm}")
            qoh = int(row.get("qoh") or 0)
            atp = int(row.get("atp") or 0)
            unit_price = float(row.get("unit_price") or 0.0)
            core_charge = float(row.get("core_charge") or 0.0)
            fitment_flag = "YES" if row.get("has_fitment") else "NO"
            lines.append(
                f"- {brand_norm} | {part_norm} | sku={sku} | "
                f"qoh={qoh} | atp={atp} | price={unit_price:.2f} | "
                f"core={core_charge:.2f} | fitment={fitment_flag}"
            )

    lines.extend(
        [
            "",
            "ONE-EMAIL DIAGNOSTIC",
            "-" * 60,
            f"subject: {one_email.get('subject', '')}",
            f"gate1_defects: {int(one_email.get('gate1_defect_count') or 0)}",
            f"gate2_defects: {int(one_email.get('gate2_defect_count') or 0)}",
        ]
    )

    return "\n".join(lines) + "\n"
