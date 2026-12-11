"""End-to-end 6-stage deterministic supplier onboarding pipeline engine (100% stdlib)."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from onboard.checks import ROW_LEVEL_CRITICAL_CHECKS, evaluate_gate1, evaluate_gate2
from onboard.config import get_auto_remediation_policy, get_connector_from_db
from onboard.gates import (
    build_one_email_diagnostic,
    combine_verdicts,
    render_deterministic_report,
)
from onboard.intake import SheetSelectionRequiredError, parse_feed_file
from onboard.normalize import (
    apply_deterministic_normalizations,
    apply_mapping_to_rows,
    normalize_header,
    normalize_rows,
    resolve_headers,
    suggest_nearest_connector_diff,
)
from onboard.store import (
    FileSink,
    NormalizedBatch,
    SinkGateError,
    SnapshotNotFoundError,
    append_stage_event,
    checkpoint_wal,
    create_pipeline_run,
    get_blob_path,
    insert_staged_skus,
    list_gate_findings,
    list_stage_events,
    record_gate_findings,
    store_blob_file,
    update_pipeline_run_verdict,
    upsert_connector,
    upsert_mapping_memory,
    upsert_supplier,
)


class PipelineError(RuntimeError):
    """Base error for pipeline orchestration."""


class RunNotFoundError(PipelineError):
    """Raised when a requested run_id or snapshot_id does not exist."""


class PipelineConflictError(PipelineError):
    """Raised when a run state transition is invalid for its current state."""


class PipelineValidationError(PipelineError):
    """Raised when caller inputs violate pipeline contracts."""


def _resolve_clock(clock: str | Callable[[], str] | None) -> str:
    if isinstance(clock, str) and clock.strip():
        return clock.strip()
    if callable(clock):
        return str(clock())
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _allocate_run_id(
    conn: sqlite3.Connection,
    connector_id: str,
    blob_sha256: str,
    explicit_run_id: str | None = None,
) -> str:
    if explicit_run_id is not None and explicit_run_id.strip():
        return explicit_run_id.strip()
    base = f"run-{connector_id}-{blob_sha256[:12]}"
    existing = conn.execute(
        "SELECT 1 FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (base,),
    ).fetchone()
    if existing is None:
        return base
    n = 2
    while True:
        candidate = f"{base}-{n}"
        row = conn.execute(
            "SELECT 1 FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
            (candidate,),
        ).fetchone()
        if row is None:
            return candidate
        n += 1


def _enrich_findings_for_storage(
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    for item in findings:
        copy_item = dict(item)
        details = dict(copy_item.get("details") or {})
        if "category" in copy_item and "_category" not in details:
            details["_category"] = copy_item["category"]
        if copy_item.get("sample_value") is not None and "_sample_value" not in details:
            details["_sample_value"] = copy_item["sample_value"]
        copy_item["details"] = details
        enriched.append(copy_item)
    return enriched


def _infer_finding_category(check_id: str, details: Mapping[str, Any]) -> str:
    if isinstance(details.get("_category"), str):
        return str(details["_category"])
    low = check_id.lower()
    if low.startswith("spc."):
        return "spc_anomaly"
    if "aces" in low or "pies" in low or "fitment" in low:
        return "fitment"
    if "freshness" in low:
        return "freshness"
    if "encoding" in low or "mojibake" in low:
        return "encoding"
    return "schema"


def _db_finding_to_contract(row: Mapping[str, Any]) -> dict[str, Any]:
    details = row.get("details") or {}
    if not isinstance(details, Mapping):
        details = {}
    sample_val = details.get("_sample_value")
    return {
        "gate": str(row.get("gate") or "gate1"),
        "check_id": str(row.get("check_id") or ""),
        "severity": str(row.get("severity") or "WARNING").upper(),
        "category": _infer_finding_category(str(row.get("check_id") or ""), details),
        "line_number": row.get("line_number"),
        "sku": row.get("sku"),
        "message": str(row.get("message") or ""),
        "sample_value": str(sample_val) if sample_val is not None else None,
        "total_failure_count": int(row.get("total_failure_count") or 1),
        "is_capped": bool(row.get("is_capped")),
        "is_spc_anomaly": bool(row.get("is_spc_anomaly")),
        "details": {k: v for k, v in details.items() if not str(k).startswith("_")},
    }


def _load_previous_run_stats(
    conn: sqlite3.Connection,
    supplier_id: str,
    current_run_id: str,
) -> dict[str, Any] | None:
    prev = conn.execute(
        """
        SELECT run_id, finished_at
        FROM pipeline_runs
        WHERE supplier_id = ? AND run_id != ? AND status = 'PUBLISHED'
        ORDER BY started_at DESC, rowid DESC
        LIMIT 1;
        """,
        (supplier_id, current_run_id),
    ).fetchone()
    if prev is None:
        return None
    prev_run_id = str(prev["run_id"])
    rows = conn.execute(
        "SELECT qoh, unit_price FROM staged_skus WHERE run_id = ?;",
        (prev_run_id,),
    ).fetchall()
    if not rows:
        return None
    total_skus = len(rows)
    total_qoh = sum(int(r["qoh"]) for r in rows)
    nonzero_qty_skus = sum(1 for r in rows if int(r["qoh"]) > 0)
    nonzero_qty_pct = round((nonzero_qty_skus / float(total_skus)) * 100.0, 4) if total_skus else 0.0
    prices = [float(r["unit_price"]) for r in rows if float(r["unit_price"]) > 0.0]
    median_price = 0.0
    if prices:
        s_prices = sorted(prices)
        mid = len(s_prices) // 2
        median_price = (
            s_prices[mid]
            if len(s_prices) % 2 == 1
            else (s_prices[mid - 1] + s_prices[mid]) / 2.0
        )
    return {
        "total_skus": total_skus,
        "sku_count": total_skus,
        "total_qoh": total_qoh,
        "nonzero_qty_skus": nonzero_qty_skus,
        "nonzero_qty_pct": nonzero_qty_pct,
        "median_price": median_price,
    }


def _write_quarantine_csv(
    data_dir: Path | str,
    run_id: str,
    parsed_headers: list[str],
    rejected_rows: list[Mapping[str, Any]],
    row_critical_map: Mapping[int, list[tuple[str, str]]],
) -> Path:
    """Write quarantined invalid rows with original columns plus quarantine audit columns."""
    q_dir = Path(data_dir) / "quarantine"
    q_dir.mkdir(parents=True, exist_ok=True)
    q_path = q_dir / f"{run_id}_rejected_rows.csv"

    orig_cols = [str(h) for h in parsed_headers if str(h)]
    if not orig_cols and rejected_rows:
        raw_vals = rejected_rows[0].get("_raw_values")
        if isinstance(raw_vals, Mapping):
            orig_cols = [str(k) for k in raw_vals.keys()]
    extra_cols = ["quarantine_line", "quarantine_check_id", "quarantine_reason"]
    fieldnames = orig_cols + [c for c in extra_cols if c not in orig_cols]

    ordered_rejected = sorted(
        rejected_rows,
        key=lambda r: int(r.get("_line_number") or 0),
    )
    with open(q_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for row in ordered_rejected:
            line_no = int(row.get("_line_number") or 0)
            raw_vals = row.get("_raw_values") if isinstance(row.get("_raw_values"), Mapping) else {}
            reasons = row_critical_map.get(line_no, [])
            check_ids_str = ";".join(dict.fromkeys(cid for cid, _ in reasons))
            reason_str = " | ".join(msg for _, msg in reasons)
            out_row: dict[str, Any] = {}
            for col in orig_cols:
                if col in raw_vals:
                    out_row[col] = raw_vals[col]
                else:
                    out_row[col] = row.get(col, "")
            out_row["quarantine_line"] = line_no
            out_row["quarantine_check_id"] = check_ids_str
            out_row["quarantine_reason"] = reason_str
            writer.writerow(out_row)

    return q_path


def _apply_quarantine_policy(
    data_dir: Path | str,
    run_id: str,
    mapped_rows: list[dict[str, Any]],
    parsed_headers: list[str],
    gate1_res: dict[str, Any],
    auto_rem: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
    """Isolate row-level Gate 1 critical defects if quarantine policy and cap allow."""
    if not bool(auto_rem.get("quarantine_invalid_rows", False)):
        return list(mapped_rows), gate1_res, None, []

    total_rows = len(mapped_rows)
    if total_rows == 0:
        return list(mapped_rows), gate1_res, None, []

    findings = list(gate1_res.get("findings") or [])
    feed_level_criticals: list[dict[str, Any]] = []
    row_critical_map: dict[int, list[tuple[str, str]]] = {}

    for f in findings:
        if str(f.get("severity") or "").upper() != "CRITICAL":
            continue
        cid = str(f.get("check_id") or "")
        msg = str(f.get("message") or "")
        if cid not in ROW_LEVEL_CRITICAL_CHECKS:
            feed_level_criticals.append(f)
            continue
        if cid == "gate1.blank_brand":
            details = f.get("details") or {}
            lines = details.get("affected_lines") or [int(f.get("line_number") or 0)]
            for ln in lines:
                row_critical_map.setdefault(int(ln), []).append((cid, msg))
        else:
            ln = int(f.get("line_number") or 0)
            row_critical_map.setdefault(ln, []).append((cid, msg))

    # Fail-closed on feed-level structural blocks or if nothing to quarantine
    if feed_level_criticals or not row_critical_map:
        return list(mapped_rows), gate1_res, None, []

    bad_lines = set(row_critical_map.keys())
    rejected_rows = [r for r in mapped_rows if int(r.get("_line_number") or 0) in bad_lines]
    valid_rows = [r for r in mapped_rows if int(r.get("_line_number") or 0) not in bad_lines]

    quarantined_count = len(rejected_rows)
    valid_count = len(valid_rows)
    max_ratio = float(auto_rem.get("max_quarantine_ratio", 0.10))
    ratio = quarantined_count / float(total_rows)

    # Fail-closed with BLOCK if ratio exceeds cap or no valid rows remain
    if valid_count < 1 or quarantined_count == 0 or ratio > max_ratio:
        return list(mapped_rows), gate1_res, None, []

    q_path = _write_quarantine_csv(
        data_dir,
        run_id,
        parsed_headers,
        rejected_rows,
        row_critical_map,
    )
    q_url = f"/api/runs/{run_id}/quarantine.csv"

    updated_findings: list[dict[str, Any]] = []
    for f in findings:
        f_copy = dict(f)
        if (
            str(f_copy.get("severity") or "").upper() == "CRITICAL"
            and str(f_copy.get("check_id") or "") in ROW_LEVEL_CRITICAL_CHECKS
        ):
            details = dict(f_copy.get("details") or {})
            details["quarantined"] = True
            f_copy["details"] = details
            f_copy["severity"] = "WARNING"
        updated_findings.append(f_copy)

    crit_count = sum(1 for f in updated_findings if str(f.get("severity") or "").upper() == "CRITICAL")
    warn_count = sum(1 for f in updated_findings if str(f.get("severity") or "").upper() == "WARNING")
    new_verdict = "BLOCK" if crit_count > 0 else "WARN"

    updated_gate1 = dict(gate1_res)
    updated_gate1["findings"] = updated_findings
    updated_gate1["critical_count"] = crit_count
    updated_gate1["warning_count"] = warn_count
    updated_gate1["verdict"] = new_verdict

    q_rows_meta: list[dict[str, Any]] = []
    q_remediation_log: list[dict[str, Any]] = []
    for row in sorted(rejected_rows, key=lambda r: int(r.get("_line_number") or 0)):
        line_no = int(row.get("_line_number") or 0)
        reasons = row_critical_map.get(line_no, [])
        check_ids_str = ";".join(dict.fromkeys(cid for cid, _ in reasons))
        reason_str = " | ".join(msg for _, msg in reasons)
        part_str = str(row.get("part_number") or "").strip()
        brand_str = str(row.get("brand") or "").strip()
        sku_label = f"{brand_str}:{part_str}" if (brand_str and part_str) else (part_str or f"L{line_no}")
        q_rows_meta.append(
            {
                "line_number": line_no,
                "sku": sku_label,
                "check_id": check_ids_str,
                "reason": reason_str,
            }
        )
        q_remediation_log.append(
            {
                "rule_id": "quarantine.invalid_row",
                "stage": "gate1",
                "field": check_ids_str,
                "line_number": line_no,
                "before_sample": sku_label[:80],
                "after_sample": f"quarantined:{q_path.name}",
            }
        )

    quarantine_summary = {
        "quarantined_count": quarantined_count,
        "valid_row_count": valid_count,
        "total_row_count": total_rows,
        "quarantine_ratio": round(ratio, 4),
        "quarantine_csv_path": str(q_path),
        "quarantine_csv_url": q_url,
        "rows": q_rows_meta,
    }
    return valid_rows, updated_gate1, quarantine_summary, q_remediation_log


def _extract_m7_metadata_from_events(
    events: list[dict[str, Any]],
    run_id: str,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Reconstruct M7 remediation_log, auto_mapped_fields, and quarantine summary from stage events."""
    remediation_log: list[dict[str, Any]] = []
    auto_mapped_fields: list[dict[str, Any]] = []
    seen_auto_headers: set[str] = set()
    quarantined_count = 0
    quarantine_csv_url: str | None = None
    quarantine_csv_path: str | None = None
    quarantine_summary: dict[str, Any] | None = None

    for ev in events:
        payload = ev.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        stage = str(ev.get("stage") or "")
        if stage == "map":
            for entry in payload.get("auto_mapped_fields") or []:
                if isinstance(entry, Mapping):
                    hdr = str(entry.get("raw_header") or "")
                    if hdr and hdr not in seen_auto_headers:
                        seen_auto_headers.add(hdr)
                        auto_mapped_fields.append(dict(entry))
            for entry in payload.get("remediation_log") or []:
                if isinstance(entry, Mapping):
                    remediation_log.append(dict(entry))
        elif stage == "gate1":
            for entry in payload.get("remediation_log") or []:
                if isinstance(entry, Mapping):
                    remediation_log.append(dict(entry))
            if int(payload.get("quarantined_count") or 0) > 0:
                quarantined_count = int(payload["quarantined_count"])
                quarantine_csv_url = payload.get("quarantine_csv_url") or f"/api/runs/{run_id}/quarantine.csv"
                quarantine_csv_path = payload.get("quarantine_csv_path")
                q_sum = payload.get("quarantine_summary")
                if isinstance(q_sum, Mapping):
                    quarantine_summary = dict(q_sum)
        elif stage == "normalise":
            for entry in payload.get("remediation_log") or []:
                if isinstance(entry, Mapping):
                    remediation_log.append(dict(entry))

    quarantine_available = quarantined_count > 0
    if quarantine_available and data_dir is not None:
        q_file = Path(data_dir) / "quarantine" / f"{run_id}_rejected_rows.csv"
        quarantine_available = q_file.is_file()
    if not quarantine_available:
        quarantine_csv_url = None

    return {
        "remediation_log": remediation_log,
        "auto_mapped_count": len(auto_mapped_fields),
        "auto_mapped_fields": auto_mapped_fields,
        "quarantined_count": quarantined_count,
        "quarantine_available": quarantine_available,
        "quarantine_csv_path": quarantine_csv_path,
        "quarantine_csv_url": quarantine_csv_url,
        "quarantine_summary": quarantine_summary,
    }


def _execute_post_map_stages(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    *,
    run_id: str,
    connector_config: Mapping[str, Any],
    parsed: Any,
    resolved_map: Mapping[str, str],
    blob_sha256: str,
    input_filename: str,
    input_bytes: int,
    actor: str,
    now_iso: str,
    llm_calls: int,
    mapping_memory_hits: int,
    total_headers: int,
    auto_remediation_policy: Mapping[str, Any] | None = None,
    auto_mapped_fields: list[dict[str, Any]] | None = None,
    map_remediation_log: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    supplier_id = str(connector_config["supplier_id"])
    connector_id = str(connector_config["connector_id"])
    supplier_class = str(connector_config.get("supplier_class") or "E")
    config_version = str(connector_config.get("config_version") or "1.0.0")
    auto_rem = (
        dict(auto_remediation_policy)
        if auto_remediation_policy is not None
        else get_auto_remediation_policy(connector_config)
    )
    auto_mapped = list(auto_mapped_fields or [])
    full_remediation_log: list[dict[str, Any]] = list(map_remediation_log or [])

    mapped_rows = apply_mapping_to_rows(parsed.rows, resolved_map)
    prev_stats = _load_previous_run_stats(conn, supplier_id, run_id)

    # Stage 3: gate1
    append_stage_event(conn, run_id, "gate1", "started", clock_owner="system", now_iso=now_iso)
    gate1_res = evaluate_gate1(
        mapped_rows,
        connector_config,
        sniff_info=asdict(parsed.sniff),
        evaluated_at=now_iso,
        previous_run_stats=prev_stats,
    )
    active_mapped_rows, gate1_res, quarantine_summary, q_remediation_log = _apply_quarantine_policy(
        data_dir,
        run_id,
        mapped_rows,
        list(parsed.headers),
        gate1_res,
        auto_rem,
    )
    full_remediation_log.extend(q_remediation_log)

    record_gate_findings(
        conn,
        run_id,
        "gate1",
        _enrich_findings_for_storage(gate1_res["findings"]),
        now_iso=now_iso,
    )
    gate1_payload: dict[str, Any] = {
        "verdict": gate1_res["verdict"],
        "critical_count": gate1_res["critical_count"],
        "warning_count": gate1_res["warning_count"],
        "spc_anomaly_count": gate1_res["spc_anomaly_count"],
        "spc_anomalies": gate1_res["spc_anomalies"],
    }
    if quarantine_summary is not None:
        gate1_payload["quarantined_count"] = quarantine_summary["quarantined_count"]
        gate1_payload["quarantine_csv_path"] = quarantine_summary["quarantine_csv_path"]
        gate1_payload["quarantine_csv_url"] = quarantine_summary["quarantine_csv_url"]
        gate1_payload["quarantine_summary"] = quarantine_summary
        gate1_payload["remediation_log"] = q_remediation_log
    append_stage_event(
        conn,
        run_id,
        "gate1",
        "completed",
        clock_owner="system",
        payload=gate1_payload,
        now_iso=now_iso,
    )

    # Stage 4: normalise
    append_stage_event(conn, run_id, "normalise", "started", clock_owner="system", now_iso=now_iso)
    norm_remediation_log: list[dict[str, Any]] = []
    if bool(auto_rem.get("deterministic_normalise", True)):
        active_mapped_rows, norm_remediation_log = apply_deterministic_normalizations(
            active_mapped_rows,
            connector_config,
        )
        full_remediation_log.extend(norm_remediation_log)

    normalized_rows = normalize_rows(active_mapped_rows, connector_config)
    insert_staged_skus(conn, run_id, supplier_id, normalized_rows)
    norm_payload: dict[str, Any] = {"normalized_sku_count": len(normalized_rows)}
    if norm_remediation_log:
        norm_payload["remediation_log"] = norm_remediation_log
    append_stage_event(
        conn,
        run_id,
        "normalise",
        "completed",
        clock_owner="system",
        payload=norm_payload,
        now_iso=now_iso,
    )

    # Stage 5: gate2
    append_stage_event(conn, run_id, "gate2", "started", clock_owner="system", now_iso=now_iso)
    gate2_res = evaluate_gate2(normalized_rows, connector_config)
    record_gate_findings(
        conn,
        run_id,
        "gate2",
        _enrich_findings_for_storage(gate2_res["findings"]),
        now_iso=now_iso,
    )
    append_stage_event(
        conn,
        run_id,
        "gate2",
        "completed",
        clock_owner="system",
        payload={
            "verdict": gate2_res["verdict"],
            "critical_count": gate2_res["critical_count"],
            "warning_count": gate2_res["warning_count"],
            "aces_fitment_coverage_pct": gate2_res["aces_pies_coverage"][
                "aces_fitment_coverage_pct"
            ],
            "aces_pies_coverage": gate2_res["aces_pies_coverage"],
        },
        now_iso=now_iso,
    )

    # Stage 6: publish (stage batch + awaiting_input or held)
    append_stage_event(conn, run_id, "publish", "started", clock_owner="system", now_iso=now_iso)
    verdict = combine_verdicts(gate1_res["verdict"], gate2_res["verdict"])
    quarantined_count = int((quarantine_summary or {}).get("quarantined_count") or 0)
    if quarantined_count > 0 and verdict == "PASS":
        verdict = "WARN"

    one_email = build_one_email_diagnostic(
        run_id=run_id,
        supplier_id=supplier_id,
        input_filename=input_filename,
        input_sha256=blob_sha256,
        verdict=verdict,
        gate1_result=gate1_res,
        gate2_result=gate2_res,
        quarantine_summary=quarantine_summary,
    )

    sink = FileSink(data_dir, conn, clock=lambda: now_iso)
    batch = NormalizedBatch(
        run_id=run_id,
        supplier_id=supplier_id,
        config_version=config_version,
        input_sha256=blob_sha256,
        gate1_verdict=gate1_res["verdict"],
        gate2_verdict=gate2_res["verdict"],
        rows=tuple(normalized_rows),
        actor=actor,
        created_at=now_iso,
    )
    stage_receipt = sink.stage(batch)

    if verdict in ("PASS", "WARN"):
        final_status = "COMPLETED"
        append_stage_event(
            conn,
            run_id,
            "publish",
            "awaiting_input",
            clock_owner="approval",
            payload={
                "snapshot_id": stage_receipt.snapshot_id,
                "ready_for_two_key_publish": True,
                "verdict": verdict,
                "quarantined_count": quarantined_count,
                "auto_mapped_count": len(auto_mapped),
            },
            now_iso=now_iso,
        )
    else:
        final_status = "HELD"
        append_stage_event(
            conn,
            run_id,
            "publish",
            "held",
            clock_owner="supplier",
            payload={
                "snapshot_id": stage_receipt.snapshot_id,
                "reason": "gate_blocked",
                "verdict": verdict,
                "quarantined_count": quarantined_count,
                "auto_mapped_count": len(auto_mapped),
            },
            now_iso=now_iso,
        )

    fitment_pct = float(gate2_res["aces_pies_coverage"]["aces_fitment_coverage_pct"])
    update_pipeline_run_verdict(
        conn,
        run_id,
        status=final_status,
        verdict=verdict,
        gate1_critical=gate1_res["critical_count"],
        gate1_warnings=gate1_res["warning_count"],
        gate2_critical=gate2_res["critical_count"],
        gate2_warnings=gate2_res["warning_count"],
        fitment_coverage_pct=fitment_pct,
        spc_anomaly_count=gate1_res["spc_anomaly_count"],
        llm_calls=llm_calls,
        mapping_memory_hits=mapping_memory_hits,
        mapping_total_headers=total_headers,
        finished_at=now_iso,
    )
    checkpoint_wal(conn)

    stage_events = list_stage_events(conn, run_id)
    run_summary = {
        "run_id": run_id,
        "supplier_id": supplier_id,
        "connector_id": connector_id,
        "supplier_class": supplier_class,
        "config_version": config_version,
        "input_filename": input_filename,
        "input_sha256": blob_sha256,
        "input_bytes": input_bytes,
        "detected_format": parsed.sniff.detected_format,
        "detected_encoding": parsed.sniff.detected_encoding,
        "evaluated_at": now_iso,
        "verdict": verdict,
        "status": final_status,
        "total_headers": total_headers,
        "resolved_headers": len(resolved_map),
        "mapping_memory_hits": mapping_memory_hits,
        "llm_calls": llm_calls,
        "unseen_headers": 0,
    }
    report_text = render_deterministic_report(
        run_summary,
        stage_events,
        gate1_res,
        gate2_res,
        normalized_rows,
        one_email,
    )

    return {
        "run_id": run_id,
        "supplier_id": supplier_id,
        "connector_id": connector_id,
        "status": final_status,
        "verdict": verdict,
        "snapshot_id": stage_receipt.snapshot_id,
        "input_sha256": blob_sha256,
        "input_filename": input_filename,
        "input_bytes": input_bytes,
        "unseen_headers": [],
        "auto_mapped_count": len(auto_mapped),
        "auto_mapped_fields": auto_mapped,
        "remediation_log": full_remediation_log,
        "quarantined_count": quarantined_count,
        "quarantine_available": quarantined_count > 0,
        "quarantine_csv_path": (quarantine_summary or {}).get("quarantine_csv_path"),
        "quarantine_csv_url": (quarantine_summary or {}).get("quarantine_csv_url"),
        "gate1": gate1_res,
        "gate2": gate2_res,
        "one_email": one_email,
        "normalized_sku_count": len(normalized_rows),
        "report_text": report_text,
    }


def run_pipeline(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    *,
    connector_config: Mapping[str, Any],
    input_path: Path | str | None = None,
    blob_sha256: str | None = None,
    filename: str | None = None,
    selected_sheet: str | None = None,
    confirmed_mappings: Mapping[str, str] | None = None,
    actor: str = "operator",
    clock: str | Callable[[], str] | None = None,
    run_id: str | None = None,
    llm_enabled: bool = False,
    quarantine_invalid_rows: bool | None = None,
) -> dict[str, Any]:
    """Run the 6-stage deterministic onboarding pipeline on an input file or stored blob."""
    now_iso = _resolve_clock(clock)
    data_root = Path(data_dir)
    auto_rem = get_auto_remediation_policy(connector_config)
    if quarantine_invalid_rows is not None:
        auto_rem["quarantine_invalid_rows"] = bool(quarantine_invalid_rows)

    if input_path is not None:
        src_path = Path(input_path)
        if not src_path.is_file():
            raise FileNotFoundError(f"Input feed file not found: {src_path}")
        max_mb = int((connector_config.get("intake") or {}).get("max_upload_mb") or 50)
        blob_rec = store_blob_file(src_path, data_root, max_bytes=max_mb * 1024 * 1024)
        effective_sha = blob_rec.sha256
        effective_bytes = blob_rec.byte_size
        effective_filename = filename or src_path.name
        blob_path = blob_rec.path
    elif blob_sha256 is not None:
        effective_sha = blob_sha256.strip().lower()
        blob_path = get_blob_path(data_root, effective_sha)
        if not blob_path.is_file():
            raise FileNotFoundError(f"Blob not found in Tier 1 store: {effective_sha}")
        effective_bytes = blob_path.stat().st_size
        effective_filename = filename or f"{effective_sha}.blob"
    else:
        raise PipelineValidationError("Either input_path or blob_sha256 must be provided.")

    supplier_id = str(connector_config["supplier_id"])
    supplier_name = str(connector_config.get("supplier_name") or supplier_id)
    supplier_class = str(connector_config.get("supplier_class") or "E")
    connector_id = str(connector_config["connector_id"])
    config_version = str(connector_config.get("config_version") or "1.0.0")
    format_type = str((connector_config.get("intake") or {}).get("format") or "auto")

    upsert_supplier(conn, supplier_id, supplier_name, supplier_class, now_iso=now_iso)
    upsert_connector(
        conn,
        connector_id,
        supplier_id,
        config_version,
        supplier_class,
        format_type,
        connector_config,
        now_iso=now_iso,
    )

    rid = _allocate_run_id(conn, connector_id, effective_sha, explicit_run_id=run_id)
    create_pipeline_run(
        conn,
        rid,
        supplier_id,
        connector_id,
        config_version,
        effective_sha,
        effective_filename,
        effective_bytes,
        selected_sheet=selected_sheet,
        status="RUNNING",
        verdict=None,
        actor=actor,
        now_iso=now_iso,
    )

    # Stage 1: intake
    append_stage_event(conn, rid, "intake", "started", clock_owner="system", now_iso=now_iso)
    try:
        parsed = parse_feed_file(
            blob_path,
            filename=effective_filename,
            intake_config=connector_config.get("intake"),
            selected_sheet=selected_sheet,
        )
    except SheetSelectionRequiredError as exc:
        append_stage_event(
            conn,
            rid,
            "intake",
            "failed",
            clock_owner="operator",
            payload={"error": str(exc), "sheets": list(exc.sheets)},
            now_iso=now_iso,
        )
        update_pipeline_run_verdict(
            conn,
            rid,
            status="FAILED",
            verdict=None,
            finished_at=now_iso,
        )
        checkpoint_wal(conn)
        raise
    except Exception as exc:
        append_stage_event(
            conn,
            rid,
            "intake",
            "failed",
            clock_owner="system",
            payload={"error": str(exc)},
            now_iso=now_iso,
        )
        update_pipeline_run_verdict(
            conn,
            rid,
            status="FAILED",
            verdict=None,
            finished_at=now_iso,
        )
        checkpoint_wal(conn)
        raise

    append_stage_event(
        conn,
        rid,
        "intake",
        "completed",
        clock_owner="system",
        payload={
            "detected_format": parsed.sniff.detected_format,
            "detected_encoding": parsed.sniff.detected_encoding,
            "row_count": len(parsed.rows),
            "header_count": len(parsed.headers),
            "selected_sheet": parsed.selected_sheet,
        },
        now_iso=now_iso,
    )

    # Stage 2: map
    append_stage_event(conn, rid, "map", "started", clock_owner="system", now_iso=now_iso)
    mapping_res = resolve_headers(
        conn,
        supplier_id,
        parsed.headers,
        parsed.rows,
        connector_config.get("mapping", {}),
        confirmed_mappings=confirmed_mappings,
        llm_enabled=llm_enabled,
        auto_map_min_confidence=auto_rem["auto_map_min_confidence"],
        now_iso=now_iso,
    )

    if mapping_res.requires_confirmation:
        nearest_diff = suggest_nearest_connector_diff(
            parsed.headers,
            detected_format=parsed.sniff.detected_format,
            sample_rows=parsed.rows,
        )
        map_wait_payload: dict[str, Any] = {
            "unseen_headers": mapping_res.unseen_proposals,
            "resolved_map": mapping_res.resolved_map,
            "total_headers": mapping_res.total_headers,
            "mapping_memory_hits": mapping_res.mapping_memory_hits,
            "nearest_connector_diff": nearest_diff,
            "auto_mapped_count": len(mapping_res.auto_mapped_fields),
            "auto_mapped_fields": mapping_res.auto_mapped_fields,
            "remediation_log": mapping_res.remediation_log,
        }
        if quarantine_invalid_rows is not None:
            map_wait_payload["quarantine_invalid_rows_override"] = bool(quarantine_invalid_rows)
        append_stage_event(
            conn,
            rid,
            "map",
            "awaiting_input",
            clock_owner="operator",
            payload=map_wait_payload,
            now_iso=now_iso,
        )
        update_pipeline_run_verdict(
            conn,
            rid,
            status="AWAITING_MAPPING_CONFIRMATION",
            verdict=None,
            llm_calls=mapping_res.llm_calls,
            mapping_memory_hits=mapping_res.mapping_memory_hits,
            mapping_total_headers=mapping_res.total_headers,
        )
        checkpoint_wal(conn)
        return {
            "run_id": rid,
            "supplier_id": supplier_id,
            "connector_id": connector_id,
            "status": "AWAITING_MAPPING_CONFIRMATION",
            "verdict": None,
            "input_sha256": effective_sha,
            "input_filename": effective_filename,
            "input_bytes": effective_bytes,
            "unseen_headers": mapping_res.unseen_proposals,
            "resolved_map": mapping_res.resolved_map,
            "auto_mapped_count": len(mapping_res.auto_mapped_fields),
            "auto_mapped_fields": mapping_res.auto_mapped_fields,
            "remediation_log": mapping_res.remediation_log,
            "quarantined_count": 0,
            "quarantine_available": False,
            "nearest_connector_diff": nearest_diff,
            "report_text": "",
        }

    map_done_payload: dict[str, Any] = {
        "resolved_headers": len(mapping_res.resolved_map),
        "mapping_memory_hits": mapping_res.mapping_memory_hits,
        "total_headers": mapping_res.total_headers,
        "llm_calls": mapping_res.llm_calls,
        "auto_mapped_count": len(mapping_res.auto_mapped_fields),
        "auto_mapped_fields": mapping_res.auto_mapped_fields,
    }
    if mapping_res.remediation_log:
        map_done_payload["remediation_log"] = mapping_res.remediation_log
    append_stage_event(
        conn,
        rid,
        "map",
        "completed",
        clock_owner="system",
        payload=map_done_payload,
        now_iso=now_iso,
    )

    return _execute_post_map_stages(
        conn,
        data_root,
        run_id=rid,
        connector_config=connector_config,
        parsed=parsed,
        resolved_map=mapping_res.resolved_map,
        blob_sha256=effective_sha,
        input_filename=effective_filename,
        input_bytes=effective_bytes,
        actor=actor,
        now_iso=now_iso,
        llm_calls=mapping_res.llm_calls,
        mapping_memory_hits=mapping_res.mapping_memory_hits,
        total_headers=mapping_res.total_headers,
        auto_remediation_policy=auto_rem,
        auto_mapped_fields=mapping_res.auto_mapped_fields,
        map_remediation_log=mapping_res.remediation_log,
    )


def confirm_run_mappings(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    run_id: str,
    *,
    approved_by: str,
    mappings: Mapping[str, str],
    save_to_memory: bool = True,
    clock: str | Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Confirm unseen header mappings and resume stages 3..6."""
    approver = approved_by.strip() if isinstance(approved_by, str) else ""
    if not approver or approver.lower() == "system":
        raise PipelineValidationError(
            "approved_by must be a non-empty human operator identifier, not 'system'."
        )

    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")
    if str(run_row["status"]) != "AWAITING_MAPPING_CONFIRMATION":
        raise PipelineConflictError(
            f"Run {run_id!r} is in status {run_row['status']!r}, not AWAITING_MAPPING_CONFIRMATION."
        )

    connector_config = get_connector_from_db(conn, str(run_row["connector_id"]))
    if connector_config is None:
        raise RunNotFoundError(f"Connector not found: {run_row['connector_id']!r}")

    now_iso = _resolve_clock(clock)
    supplier_id = str(run_row["supplier_id"])
    blob_sha256 = str(run_row["input_sha256"])
    blob_path = get_blob_path(data_dir, blob_sha256)
    parsed = parse_feed_file(
        blob_path,
        filename=str(run_row["input_filename"]),
        intake_config=connector_config.get("intake"),
        selected_sheet=run_row["selected_sheet"],
    )

    cleaned_mappings = {
        str(k): str(v) for k, v in mappings.items() if str(k).strip() and str(v).strip()
    }
    if save_to_memory:
        for raw_header, canonical_field in cleaned_mappings.items():
            upsert_mapping_memory(
                conn,
                supplier_id,
                normalize_header(raw_header),
                canonical_field,
                approved_by=approver,
                now_iso=now_iso,
            )

    prior_events = list_stage_events(conn, run_id)
    prior_m7 = _extract_m7_metadata_from_events(prior_events, run_id, data_dir)
    auto_rem = get_auto_remediation_policy(connector_config)
    for ev in prior_events:
        if ev.get("stage") == "map" and ev.get("status") == "awaiting_input":
            ev_payload = ev.get("payload") or {}
            if "quarantine_invalid_rows_override" in ev_payload:
                auto_rem["quarantine_invalid_rows"] = bool(
                    ev_payload["quarantine_invalid_rows_override"]
                )

    mapping_res = resolve_headers(
        conn,
        supplier_id,
        parsed.headers,
        parsed.rows,
        connector_config.get("mapping", {}),
        confirmed_mappings=cleaned_mappings,
        llm_enabled=False,
        auto_map_min_confidence=auto_rem["auto_map_min_confidence"],
        now_iso=now_iso,
    )

    combined_auto_mapped = list(prior_m7["auto_mapped_fields"])
    seen_auto = {str(e.get("raw_header") or "") for e in combined_auto_mapped}
    for entry in mapping_res.auto_mapped_fields:
        if str(entry.get("raw_header") or "") not in seen_auto:
            combined_auto_mapped.append(entry)
    combined_map_rem = list(prior_m7["remediation_log"]) + list(mapping_res.remediation_log)

    append_stage_event(
        conn,
        run_id,
        "map",
        "completed",
        clock_owner="operator",
        payload={
            "approved_by": approver,
            "confirmed_count": len(cleaned_mappings),
            "resolved_headers": len(mapping_res.resolved_map),
            "mapping_memory_hits": mapping_res.mapping_memory_hits,
            "total_headers": mapping_res.total_headers,
            "auto_mapped_count": len(combined_auto_mapped),
            "auto_mapped_fields": combined_auto_mapped,
        },
        now_iso=now_iso,
    )

    result = _execute_post_map_stages(
        conn,
        data_dir,
        run_id=run_id,
        connector_config=connector_config,
        parsed=parsed,
        resolved_map=mapping_res.resolved_map,
        blob_sha256=blob_sha256,
        input_filename=str(run_row["input_filename"]),
        input_bytes=int(run_row["input_bytes"]),
        actor=approver,
        now_iso=now_iso,
        llm_calls=int(run_row["llm_calls"] or 0),
        mapping_memory_hits=mapping_res.mapping_memory_hits,
        total_headers=mapping_res.total_headers,
        auto_remediation_policy=auto_rem,
        auto_mapped_fields=combined_auto_mapped,
        map_remediation_log=combined_map_rem,
    )

    return {
        "run_id": run_id,
        "confirmed_count": len(cleaned_mappings),
        "status": result["status"],
        "verdict": result["verdict"],
    }


def _snapshot_to_forensic_receipt(
    snap: Mapping[str, Any],
    *,
    what_override: str | None = None,
    idempotent_replay: bool = False,
    auto_mapped_fields: list[dict[str, Any]] | None = None,
    quarantined_count: int = 0,
) -> dict[str, Any]:
    action = str(snap["action"])
    status = str(snap["status"])
    what = what_override or action
    if what not in ("STAGE", "PUBLISH", "HOLD", "ROLLBACK"):
        what = "STAGE"
    receipt_sha = snap["receipt_sha256"]
    if not receipt_sha:
        basis = {
            "snapshot_id": str(snap["snapshot_id"]),
            "run_id": str(snap["run_id"]),
            "supplier_id": str(snap["supplier_id"]),
            "input_sha256": str(snap["input_sha256"]),
            "payload_sha256": str(snap["payload_sha256"]),
            "status": status,
        }
        receipt_sha = hashlib.sha256(
            json.dumps(basis, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    auto_list = list(auto_mapped_fields or [])
    return {
        "run_id": str(snap["run_id"]),
        "snapshot_id": str(snap["snapshot_id"]),
        "supplier_id": str(snap["supplier_id"]),
        "who": str(snap["approved_by"] or "operator"),
        "what": what,
        "status": status,
        "idempotency_key": snap["idempotency_key"],
        "idempotent_replay": bool(idempotent_replay),
        "input_sha256": str(snap["input_sha256"]),
        "config_version": str(snap["config_version"]),
        "sku_count": int(snap["sku_count"]),
        "receipt_sha256": str(receipt_sha),
        "parent_snapshot_id": snap["parent_snapshot_id"],
        "rollback_available": status == "PUBLISHED",
        "auto_mapped_count": len(auto_list),
        "auto_mapped_fields": auto_list,
        "quarantined_count": int(quarantined_count),
        "created_at": str(snap["updated_at"] or snap["created_at"]),
    }


def publish_run(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    run_id: str,
    *,
    idempotency_key: str,
    approved_by: str,
    clock: str | Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Two-key idempotent publish promoting a run's latest staged snapshot."""
    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")

    snap = conn.execute(
        """
        SELECT *
        FROM publish_snapshots
        WHERE run_id = ?
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT 1;
        """,
        (run_id,),
    ).fetchone()
    if snap is None:
        raise PipelineConflictError(f"Run {run_id!r} has no staged snapshot ready to publish.")

    approver = approved_by.strip() if isinstance(approved_by, str) else ""
    if not approver or approver.lower() == "system":
        raise SinkGateError(
            "Two-Key Safety violation: approved_by must be a non-empty human operator identifier, not 'system'."
        )
    key = idempotency_key.strip() if isinstance(idempotency_key, str) else ""
    if not key:
        raise PipelineValidationError("idempotency_key must not be empty.")

    now_iso = _resolve_clock(clock)

    # Check if already published with this idempotency key before WARN_APPROVED check
    existing_pub = conn.execute(
        "SELECT * FROM publish_snapshots WHERE idempotency_key = ? AND status = 'PUBLISHED' LIMIT 1;",
        (key,),
    ).fetchone()
    if existing_pub is None and str(snap["status"]) == "STAGED":
        verdict = str(run_row["verdict"] or "")
        crit_total = int(run_row["gate1_critical"] or 0) + int(run_row["gate2_critical"] or 0)
        if verdict == "BLOCK" or crit_total > 0:
            raise SinkGateError(
                f"Two-Key Safety violation: run {run_id!r} has verdict {verdict!r} with {crit_total} critical findings."
            )
        if verdict == "WARN":
            conn.execute(
                """
                UPDATE publish_snapshots
                SET gate1_verdict = CASE WHEN gate1_verdict = 'WARN' THEN 'WARN_APPROVED' ELSE gate1_verdict END,
                    gate2_verdict = CASE WHEN gate2_verdict = 'WARN' THEN 'WARN_APPROVED' ELSE gate2_verdict END
                WHERE snapshot_id = ?;
                """,
                (str(snap["snapshot_id"]),),
            )
            conn.execute(
                "UPDATE pipeline_runs SET verdict = 'WARN_APPROVED' WHERE run_id = ?;",
                (run_id,),
            )
            conn.commit()

    sink = FileSink(data_dir, conn, clock=lambda: now_iso)
    pub_receipt = sink.promote(str(snap["snapshot_id"]), key, approved_by=approver)

    if not pub_receipt.idempotent_replay:
        append_stage_event(
            conn,
            run_id,
            "publish",
            "completed",
            clock_owner="approval",
            payload={
                "snapshot_id": pub_receipt.snapshot_id,
                "approved_by": pub_receipt.approved_by,
                "idempotency_key": pub_receipt.idempotency_key,
                "receipt_sha256": pub_receipt.receipt_sha256,
            },
            now_iso=now_iso,
        )
        checkpoint_wal(conn)

    updated_snap = conn.execute(
        "SELECT * FROM publish_snapshots WHERE snapshot_id = ? LIMIT 1;",
        (pub_receipt.snapshot_id,),
    ).fetchone()
    m7_meta = _extract_m7_metadata_from_events(list_stage_events(conn, run_id), run_id, data_dir)
    return _snapshot_to_forensic_receipt(
        updated_snap,
        what_override="PUBLISH",
        idempotent_replay=pub_receipt.idempotent_replay,
        auto_mapped_fields=m7_meta["auto_mapped_fields"],
        quarantined_count=m7_meta["quarantined_count"],
    )


def hold_run(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    run_id: str,
    *,
    approved_by: str,
    reason: str,
    clock: str | Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Explicitly place a run on hold with audit rationale."""
    approver = approved_by.strip() if isinstance(approved_by, str) else ""
    if not approver or approver.lower() == "system":
        raise PipelineValidationError("approved_by must be a non-empty human operator identifier.")
    if not reason or not reason.strip():
        raise PipelineValidationError("reason must not be empty.")

    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")

    now_iso = _resolve_clock(clock)
    conn.execute(
        "UPDATE pipeline_runs SET status = 'HELD', finished_at = COALESCE(finished_at, ?) WHERE run_id = ?;",
        (now_iso, run_id),
    )
    conn.commit()
    append_stage_event(
        conn,
        run_id,
        "publish",
        "held",
        clock_owner="operator",
        payload={"approved_by": approver, "reason": reason.strip()},
        now_iso=now_iso,
    )
    checkpoint_wal(conn)

    receipt = get_run_receipt_payload(conn, run_id)
    receipt["what"] = "HOLD"
    receipt["who"] = approver
    return {
        "run_id": run_id,
        "status": "HELD",
        "receipt": receipt,
        "one_email_url": f"/api/runs/{run_id}/one-email",
    }


def rollback_snapshot(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    snapshot_id: str,
    *,
    approved_by: str,
    reason: str = "",
    clock: str | Callable[[], str] | None = None,
) -> dict[str, Any]:
    """One-click idempotent snapshot rollback restoring active supplier catalogue."""
    approver = approved_by.strip() if isinstance(approved_by, str) else ""
    if not approver or approver.lower() == "system":
        raise SinkGateError(
            "Two-Key Safety violation: approved_by must be a non-empty human operator identifier, not 'system'."
        )
    now_iso = _resolve_clock(clock)
    sink = FileSink(data_dir, conn, clock=lambda: now_iso)
    rb = sink.rollback(snapshot_id, approved_by=approver)

    snap = conn.execute(
        "SELECT run_id FROM publish_snapshots WHERE snapshot_id = ? LIMIT 1;",
        (snapshot_id,),
    ).fetchone()
    if snap is not None:
        conn.execute(
            "UPDATE pipeline_runs SET status = 'ROLLED_BACK' WHERE run_id = ?;",
            (str(snap["run_id"]),),
        )
        conn.commit()
        append_stage_event(
            conn,
            str(snap["run_id"]),
            "publish",
            "completed",
            clock_owner="approval",
            payload={
                "action": "ROLLBACK",
                "rollback_snapshot_id": rb.rollback_snapshot_id,
                "target_snapshot_id": rb.target_snapshot_id,
                "reason": reason.strip(),
            },
            now_iso=now_iso,
        )
    checkpoint_wal(conn)
    return rb.to_dict()


def get_run_detail(
    conn: sqlite3.Connection,
    run_id: str,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Return run summary matching GET /api/runs/{run_id}."""
    row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")
    total_headers = int(row["mapping_total_headers"] or 0)
    hits = int(row["mapping_memory_hits"] or 0)
    hit_rate = round(hits / float(total_headers), 4) if total_headers > 0 else 0.0
    m7_meta = _extract_m7_metadata_from_events(list_stage_events(conn, run_id), run_id, data_dir)
    return {
        "run_id": str(row["run_id"]),
        "supplier_id": str(row["supplier_id"]),
        "connector_id": str(row["connector_id"]),
        "config_version": str(row["config_version"]),
        "input_sha256": str(row["input_sha256"]),
        "status": str(row["status"]),
        "verdict": row["verdict"],
        "gate1_critical": int(row["gate1_critical"] or 0),
        "gate1_warnings": int(row["gate1_warnings"] or 0),
        "gate2_critical": int(row["gate2_critical"] or 0),
        "gate2_warnings": int(row["gate2_warnings"] or 0),
        "fitment_coverage_pct": row["fitment_coverage_pct"],
        "spc_anomaly_count": int(row["spc_anomaly_count"] or 0),
        "mapping_memory_hit_rate": hit_rate,
        "llm_calls": int(row["llm_calls"] or 0),
        "auto_mapped_count": m7_meta["auto_mapped_count"],
        "auto_mapped_fields": m7_meta["auto_mapped_fields"],
        "remediation_log": m7_meta["remediation_log"],
        "quarantined_count": m7_meta["quarantined_count"],
        "quarantine_available": m7_meta["quarantine_available"],
        "quarantine_csv_url": m7_meta["quarantine_csv_url"],
        "started_at": str(row["started_at"]),
        "finished_at": row["finished_at"],
    }


def get_run_events(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Return stage events for run_id ordered by monotonic seq_num."""
    row = conn.execute(
        "SELECT 1 FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")
    return list_stage_events(conn, run_id)


def get_run_findings_payload(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    run_id: str,
) -> dict[str, Any]:
    """Return Gate 1/2 findings, SPC Anomaly Badges, and ACES/PIES coverage for GET /api/runs/{run_id}/findings."""
    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")

    g1_raw = list_gate_findings(conn, run_id, gate="gate1")
    g2_raw = list_gate_findings(conn, run_id, gate="gate2")
    g1_findings = [_db_finding_to_contract(r) for r in g1_raw]
    g2_findings = [_db_finding_to_contract(r) for r in g2_raw]

    events = list_stage_events(conn, run_id)
    spc_badges: list[dict[str, Any]] = []
    aces_pies_coverage: dict[str, Any] = {
        "total_skus": 0,
        "skus_with_aces_fitment": 0,
        "aces_fitment_coverage_pct": float(run_row["fitment_coverage_pct"] or 0.0),
        "pies_complete_skus": 0,
        "pies_completeness_pct": 0.0,
        "gate2_only_findings": [],
    }
    for ev in events:
        payload = ev.get("payload") or {}
        if ev.get("stage") == "gate1" and ev.get("status") == "completed":
            if isinstance(payload.get("spc_anomalies"), list):
                spc_badges = list(payload["spc_anomalies"])
        elif ev.get("stage") == "gate2" and ev.get("status") == "completed":
            if isinstance(payload.get("aces_pies_coverage"), Mapping):
                aces_pies_coverage = dict(payload["aces_pies_coverage"])

    verdict = str(run_row["verdict"] or "PASS")
    if verdict == "WARN_APPROVED":
        verdict = "WARN"

    return {
        "run_id": run_id,
        "verdict": verdict,
        "gate1_findings": g1_findings,
        "gate2_findings": g2_findings,
        "spc_anomaly_badges": spc_badges,
        "aces_pies_coverage": aces_pies_coverage,
    }


def get_run_one_email_payload(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    run_id: str,
) -> dict[str, Any]:
    """Return One-Email Rule diagnostic matching GET /api/runs/{run_id}/one-email."""
    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")

    findings_payload = get_run_findings_payload(conn, data_dir, run_id)
    m7_meta = _extract_m7_metadata_from_events(list_stage_events(conn, run_id), run_id, data_dir)
    return build_one_email_diagnostic(
        run_id=run_id,
        supplier_id=str(run_row["supplier_id"]),
        input_filename=str(run_row["input_filename"]),
        input_sha256=str(run_row["input_sha256"]),
        verdict=findings_payload["verdict"],
        gate1_result={
            "findings": findings_payload["gate1_findings"],
            "spc_anomalies": findings_payload["spc_anomaly_badges"],
        },
        gate2_result={
            "findings": findings_payload["gate2_findings"],
            "aces_pies_coverage": findings_payload["aces_pies_coverage"],
        },
        quarantine_summary=m7_meta["quarantine_summary"],
    )


def get_run_receipt_payload(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """Return Forensic Audit Receipt matching GET /api/runs/{run_id}/receipt."""
    run_row = conn.execute(
        "SELECT * FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    if run_row is None:
        raise RunNotFoundError(f"Run not found: {run_id!r}")

    snap = conn.execute(
        """
        SELECT *
        FROM publish_snapshots
        WHERE run_id = ?
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT 1;
        """,
        (run_id,),
    ).fetchone()
    if snap is None:
        raise RunNotFoundError(f"No snapshot receipt found for run {run_id!r}")

    what_override = "HOLD" if str(run_row["status"]) == "HELD" and str(snap["action"]) == "STAGE" else None
    m7_meta = _extract_m7_metadata_from_events(list_stage_events(conn, run_id), run_id)
    return _snapshot_to_forensic_receipt(
        snap,
        what_override=what_override,
        auto_mapped_fields=m7_meta["auto_mapped_fields"],
        quarantined_count=m7_meta["quarantined_count"],
    )
