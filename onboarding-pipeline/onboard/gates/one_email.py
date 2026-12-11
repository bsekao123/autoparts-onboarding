"""One-Email Rule supplier diagnostic builder (100% stdlib)."""

from __future__ import annotations

from typing import Any, Mapping


def _format_finding_line(finding: Mapping[str, Any]) -> str:
    sev = str(finding.get("severity") or "WARNING").upper()
    check_id = str(finding.get("check_id") or "")
    line_no = int(finding.get("line_number") or 0)
    sku = finding.get("sku")
    sku_part = f" [SKU: {sku}]" if sku else ""
    msg = str(finding.get("message") or "")
    return f"- [{sev}] {check_id} (L{line_no}){sku_part}: {msg}"


def build_one_email_diagnostic(
    *,
    run_id: str,
    supplier_id: str,
    input_filename: str,
    input_sha256: str,
    verdict: str,
    gate1_result: Mapping[str, Any],
    gate2_result: Mapping[str, Any],
    quarantine_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Bundle Gate 1 defects, SPC warnings, and Gate 2 ACES/PIES fitment into one copy-ready diagnostic."""
    g1_findings = list(gate1_result.get("findings") or [])
    g2_findings = list(gate2_result.get("findings") or [])
    spc_anomalies = list(gate1_result.get("spc_anomalies") or [])
    coverage = gate2_result.get("aces_pies_coverage") or {}
    aces_pct = float(coverage.get("aces_fitment_coverage_pct") or 0.0)
    pies_pct = float(coverage.get("pies_completeness_pct") or 0.0)

    verdict_norm = str(verdict or "PASS").upper()
    subject = f"[AutoParts.com Onboarding] {verdict_norm} \u2014 {supplier_id} ({input_filename})"

    text_lines: list[str] = [
        f"Hello {supplier_id} Team,",
        "",
        f"Here is the complete onboarding diagnostic for {input_filename} (run_id={run_id}, sha256={input_sha256[:12]}).",
        f"Overall Verdict: {verdict_norm}",
        f"ACES Fitment Coverage: {aces_pct:.2f}% | PIES Completeness: {pies_pct:.2f}%",
        "",
        f"Gate 1 Findings ({len(g1_findings)}):",
    ]
    if g1_findings:
        text_lines.extend(_format_finding_line(f) for f in g1_findings)
    else:
        text_lines.append("- None")

    text_lines.append("")
    text_lines.append(f"SPC Anomalies ({len(spc_anomalies)}):")
    if spc_anomalies:
        for badge in spc_anomalies:
            text_lines.append(
                f"- [{badge.get('severity', 'WARNING')}] {badge.get('check_id')}: "
                f"{badge.get('label')} (affected_skus={badge.get('affected_skus')})"
            )
    else:
        text_lines.append("- None")

    text_lines.append("")
    text_lines.append(f"Gate 2 Findings ({len(g2_findings)}):")
    if g2_findings:
        text_lines.extend(_format_finding_line(f) for f in g2_findings)
    else:
        text_lines.append("- None")

    md_lines: list[str] = [
        f"## {subject}",
        "",
        f"- **Run ID:** `{run_id}`",
        f"- **Input SHA-256:** `{input_sha256}`",
        f"- **Overall Verdict:** **{verdict_norm}**",
        f"- **ACES Fitment Coverage:** `{aces_pct:.2f}%`",
        f"- **PIES Completeness:** `{pies_pct:.2f}%`",
        "",
        f"### Gate 1 Findings ({len(g1_findings)})",
    ]
    if g1_findings:
        md_lines.extend(_format_finding_line(f) for f in g1_findings)
    else:
        md_lines.append("- None")

    md_lines.append("")
    md_lines.append(f"### SPC Anomalies ({len(spc_anomalies)})")
    if spc_anomalies:
        for badge in spc_anomalies:
            md_lines.append(
                f"- **[{badge.get('severity', 'WARNING')}]** `{badge.get('check_id')}`: "
                f"{badge.get('label')} (affected_skus={badge.get('affected_skus')})"
            )
    else:
        md_lines.append("- None")

    md_lines.append("")
    md_lines.append(f"### Gate 2 Findings ({len(g2_findings)})")
    if g2_findings:
        md_lines.extend(_format_finding_line(f) for f in g2_findings)
    else:
        md_lines.append("- None")

    q_count = int((quarantine_summary or {}).get("quarantined_count") or 0)
    q_url = (quarantine_summary or {}).get("quarantine_csv_url")
    q_path = (quarantine_summary or {}).get("quarantine_csv_path")
    q_rows = list((quarantine_summary or {}).get("rows") or [])
    if q_count > 0:
        dl_ref = str(q_url or q_path or "")
        text_lines.append("")
        text_lines.append(f"Quarantined Rows Summary ({q_count}):")
        text_lines.append(f"- Quarantined row count: {q_count}")
        if dl_ref:
            text_lines.append(f"- Download path: {dl_ref}")
        for qrow in q_rows:
            text_lines.append(
                f"- L{int(qrow.get('line_number') or 0)} [{qrow.get('check_id', '')}]: "
                f"{qrow.get('reason', '')}"
            )

        md_lines.append("")
        md_lines.append(f"### Quarantined Rows Summary ({q_count})")
        md_lines.append(f"- **Quarantined Rows:** `{q_count}`")
        if dl_ref:
            md_lines.append(f"- **Download Path:** `{dl_ref}`")
        for qrow in q_rows:
            md_lines.append(
                f"- L{int(qrow.get('line_number') or 0)} `{qrow.get('check_id', '')}`: "
                f"{qrow.get('reason', '')}"
            )

    result: dict[str, Any] = {
        "run_id": run_id,
        "supplier_id": supplier_id,
        "input_sha256": input_sha256,
        "verdict": verdict_norm,
        "subject": subject,
        "body_text": "\n".join(text_lines),
        "body_markdown": "\n".join(md_lines),
        "gate1_defect_count": len(g1_findings),
        "gate2_defect_count": len(g2_findings),
        "aces_fitment_coverage_pct": aces_pct,
        "spc_anomalies": spc_anomalies,
        "copy_ready": True,
    }
    if q_count > 0:
        result["quarantined_count"] = q_count
        result["quarantine_csv_url"] = q_url
    return result
