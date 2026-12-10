"""End-to-end deterministic SKU lineage tracing and topic explainers (100% stdlib)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping

_DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINE_STAGES: tuple[str, ...] = (
    "intake",
    "map",
    "gate1",
    "normalise",
    "gate2",
    "publish",
)


class SkuLineageNotFoundError(LookupError):
    """Raised when no staged SKU matches the requested supplier and SKU query."""


def _norm_token(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", str(value or "").strip().upper())


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _read_raw_line_excerpt(blob_path: Path, filename: str, line_number: int) -> str | None:
    if line_number < 1 or filename.lower().endswith(".xlsx") or not blob_path.is_file():
        return None
    try:
        with open(blob_path, "r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh, start=1):
                if idx == line_number:
                    return line.rstrip("\r\n").strip()[:240]
    except OSError:
        return None
    return None


def _get_gate_verdict(
    conn: sqlite3.Connection,
    run_id: str,
    gate: str,
    critical_count: int,
    warning_count: int,
) -> str:
    row = conn.execute(
        """
        SELECT payload_json
        FROM stage_events
        WHERE run_id = ? AND stage = ? AND status = 'completed'
        ORDER BY seq_num DESC
        LIMIT 1;
        """,
        (run_id, gate),
    ).fetchone()
    if row is not None:
        payload = _safe_json_loads(row["payload_json"], {})
        if isinstance(payload, dict) and payload.get("verdict"):
            return str(payload["verdict"])
    if critical_count > 0:
        return "BLOCK"
    if warning_count > 0:
        return "WARN"
    return "PASS"


def _row_matches_sku_query(row: sqlite3.Row, sku_query: str, *, exact_only: bool) -> bool:
    query_stripped = sku_query.strip()
    if not query_stripped:
        return False
    row_sku = str(row["sku"] or "")
    if exact_only:
        return row_sku.upper() == query_stripped.upper()

    norm_query = _norm_token(query_stripped)
    if not norm_query:
        return False

    brand_norm = _norm_token(row["brand_norm"])
    part_norm = _norm_token(row["part_number_norm"])
    sku_norm = _norm_token(row_sku)

    if ":" in query_stripped:
        q_brand, q_part = query_stripped.split(":", 1)
        if brand_norm == _norm_token(q_brand) and part_norm == _norm_token(q_part):
            return True

    return (
        part_norm == norm_query
        or sku_norm == norm_query
        or f"{brand_norm}{part_norm}" == norm_query
    )


def _fetch_gate_findings(
    conn: sqlite3.Connection,
    run_id: str,
    gate: str,
    source_line_number: int,
    sku_candidates: set[str],
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT finding_id, gate, check_id, severity, line_number, column_name,
               sku, message, is_spc_anomaly, total_failure_count, is_capped,
               details_json, created_at
        FROM gate_findings
        WHERE run_id = ? AND gate = ?
        ORDER BY line_number ASC, finding_id ASC;
        """,
        (run_id, gate),
    ).fetchall()

    matched: list[dict[str, Any]] = []
    for row in rows:
        line_no = int(row["line_number"] or 0)
        check_id = str(row["check_id"] or "")
        row_sku_norm = _norm_token(row["sku"])
        is_spc = bool(row["is_spc_anomaly"])
        sku_hit = bool(row_sku_norm and row_sku_norm in sku_candidates)

        if gate == "gate1":
            include = (
                (source_line_number > 0 and line_no == source_line_number)
                or sku_hit
                or line_no <= 1
                or check_id.startswith("freshness.")
                or is_spc
            )
        else:
            include = (
                (source_line_number > 0 and line_no == source_line_number)
                or sku_hit
                or line_no == 0
            )

        if include:
            matched.append(
                {
                    "finding_id": int(row["finding_id"]),
                    "gate": str(row["gate"]),
                    "check_id": check_id,
                    "severity": str(row["severity"]),
                    "line_number": line_no,
                    "column_name": row["column_name"],
                    "sku": row["sku"],
                    "message": str(row["message"]),
                    "is_spc_anomaly": is_spc,
                    "total_failure_count": int(row["total_failure_count"]),
                    "is_capped": bool(row["is_capped"]),
                    "details": _safe_json_loads(row["details_json"], {}),
                    "created_at": str(row["created_at"]),
                }
            )
    return matched


def explain_sku_lineage(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    supplier_id: str,
    sku_query: str,
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Trace a staged SKU from raw <sha256>.blob & line number through Gate 2 & publish snapshot."""
    params: list[Any] = [supplier_id]
    run_filter = ""
    if run_id is not None and str(run_id).strip():
        run_filter = "AND s.run_id = ?"
        params.append(str(run_id).strip())

    rows = conn.execute(
        f"""
        SELECT
            s.sku_row_id, s.run_id, s.supplier_id, s.brand_norm, s.part_number_norm, s.sku,
            s.qoh, s.atp, s.unit_price, s.core_charge, s.has_fitment, s.supersession, s.payload_json,
            r.connector_id, r.config_version, r.input_sha256, r.input_filename, r.input_bytes,
            r.selected_sheet, r.status AS run_status, r.verdict AS run_verdict,
            r.gate1_critical, r.gate1_warnings, r.gate2_critical, r.gate2_warnings,
            r.fitment_coverage_pct, r.spc_anomaly_count, r.llm_calls,
            r.mapping_memory_hits, r.mapping_total_headers,
            r.started_at, r.finished_at, r.receipt_sha256
        FROM staged_skus s
        JOIN pipeline_runs r ON r.run_id = s.run_id
        WHERE s.supplier_id = ? {run_filter}
        ORDER BY r.started_at DESC, r.run_id DESC, s.sku_row_id DESC;
        """,
        tuple(params),
    ).fetchall()

    matched_row: sqlite3.Row | None = None
    for row in rows:
        if _row_matches_sku_query(row, sku_query, exact_only=True):
            matched_row = row
            break
    if matched_row is None:
        for row in rows:
            if _row_matches_sku_query(row, sku_query, exact_only=False):
                matched_row = row
                break

    if matched_row is None:
        raise SkuLineageNotFoundError(
            f"No staged SKU matching {sku_query!r} found for supplier {supplier_id!r}."
        )

    matched_run_id = str(matched_row["run_id"])
    connector_id = str(matched_row["connector_id"])
    payload = _safe_json_loads(matched_row["payload_json"], {})
    if not isinstance(payload, dict):
        payload = {}

    try:
        source_line_number = int(payload.get("line_number") or 0)
    except (TypeError, ValueError):
        source_line_number = 0

    input_sha256 = str(matched_row["input_sha256"])
    blob_relpath = f"uploads/{input_sha256[:2]}/{input_sha256}.blob"
    blob_path = Path(data_dir) / blob_relpath
    blob_exists = blob_path.is_file()
    input_filename = str(matched_row["input_filename"])
    raw_line_excerpt = _read_raw_line_excerpt(blob_path, input_filename, source_line_number)

    # Mapping stage details
    conn_row = conn.execute(
        "SELECT config_json FROM connectors WHERE connector_id = ?;",
        (connector_id,),
    ).fetchone()
    cfg = _safe_json_loads(conn_row["config_json"], {}) if conn_row is not None else {}
    if not isinstance(cfg, dict):
        cfg = {}
    mapping_cfg = cfg.get("mapping") if isinstance(cfg.get("mapping"), dict) else {}

    mem_rows = conn.execute(
        """
        SELECT header_norm, canonical_field, transform_name, confidence, approved_by, hit_count, updated_at
        FROM mapping_memory
        WHERE supplier_id = ?
        ORDER BY header_norm ASC;
        """,
        (supplier_id,),
    ).fetchall()

    sku_candidates = {
        tok
        for tok in (
            _norm_token(matched_row["sku"]),
            _norm_token(matched_row["part_number_norm"]),
            _norm_token(payload.get("part_number_raw")),
            _norm_token(f"{matched_row['brand_norm']}{matched_row['part_number_norm']}"),
        )
        if tok
    }

    gate1_critical = int(matched_row["gate1_critical"])
    gate1_warnings = int(matched_row["gate1_warnings"])
    gate2_critical = int(matched_row["gate2_critical"])
    gate2_warnings = int(matched_row["gate2_warnings"])

    gate1_verdict = _get_gate_verdict(conn, matched_run_id, "gate1", gate1_critical, gate1_warnings)
    gate2_verdict = _get_gate_verdict(conn, matched_run_id, "gate2", gate2_critical, gate2_warnings)

    gate1_findings = _fetch_gate_findings(
        conn, matched_run_id, "gate1", source_line_number, sku_candidates
    )
    gate2_findings = _fetch_gate_findings(
        conn, matched_run_id, "gate2", source_line_number, sku_candidates
    )

    latest_snap_row = conn.execute(
        """
        SELECT snapshot_id, run_id, supplier_id, action, status, idempotency_key,
               parent_snapshot_id, config_version, input_sha256, payload_sha256,
               receipt_sha256, sku_count, gate1_verdict, gate2_verdict,
               approved_by, artifact_path, created_at, updated_at
        FROM publish_snapshots
        WHERE run_id = ?
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT 1;
        """,
        (matched_run_id,),
    ).fetchone()

    active_snap_row = conn.execute(
        """
        SELECT snapshot_id, run_id, supplier_id, action, status, idempotency_key,
               parent_snapshot_id, config_version, input_sha256, payload_sha256,
               receipt_sha256, sku_count, gate1_verdict, gate2_verdict,
               approved_by, artifact_path, created_at, updated_at
        FROM publish_snapshots
        WHERE supplier_id = ? AND status IN ('PUBLISHED', 'ROLLED_BACK')
        ORDER BY created_at DESC, snapshot_id DESC
        LIMIT 1;
        """,
        (supplier_id,),
    ).fetchone()

    return {
        "supplier_id": supplier_id,
        "query_sku": sku_query,
        "matched_sku": str(matched_row["sku"]),
        "run_id": matched_run_id,
        "connector_id": connector_id,
        "config_version": str(matched_row["config_version"]),
        "started_at": str(matched_row["started_at"]),
        "finished_at": matched_row["finished_at"],
        "intake": {
            "input_filename": input_filename,
            "input_sha256": input_sha256,
            "blob_relpath": blob_relpath,
            "blob_exists": blob_exists,
            "input_bytes": int(matched_row["input_bytes"]),
            "selected_sheet": matched_row["selected_sheet"],
            "source_line_number": source_line_number,
            "raw_line_excerpt": raw_line_excerpt,
        },
        "mapping": {
            "field_map": dict(mapping_cfg.get("field_map") or {}),
            "brand_aliases": dict(mapping_cfg.get("brand_aliases") or {}),
            "transforms": list(mapping_cfg.get("transforms") or []),
            "mapping_memory_hits": int(matched_row["mapping_memory_hits"]),
            "mapping_total_headers": int(matched_row["mapping_total_headers"]),
            "llm_calls": int(matched_row["llm_calls"]),
            "memory_entries": [dict(r) for r in mem_rows],
        },
        "gate1": {
            "verdict": gate1_verdict,
            "critical_count": gate1_critical,
            "warning_count": gate1_warnings,
            "spc_anomaly_count": int(matched_row["spc_anomaly_count"]),
            "findings": gate1_findings,
        },
        "normalise": {
            "brand_raw": payload.get("brand_raw"),
            "brand_norm": str(matched_row["brand_norm"]),
            "part_number_raw": payload.get("part_number_raw"),
            "part_number_norm": str(matched_row["part_number_norm"]),
            "sku": str(matched_row["sku"]),
            "qoh": int(matched_row["qoh"]),
            "atp": int(matched_row["atp"]),
            "unit_price": float(matched_row["unit_price"]),
            "core_charge": float(matched_row["core_charge"]),
            "supersession": matched_row["supersession"],
            "interchange_part": payload.get("interchange_part"),
            "warehouse_code": payload.get("warehouse_code"),
            "feed_timestamp": payload.get("feed_timestamp"),
        },
        "gate2": {
            "verdict": gate2_verdict,
            "critical_count": gate2_critical,
            "warning_count": gate2_warnings,
            "has_fitment": bool(matched_row["has_fitment"]),
            "aces_fitment": payload.get("aces_fitment"),
            "pies_specs": payload.get("pies_specs"),
            "run_aces_fitment_coverage_pct": matched_row["fitment_coverage_pct"],
            "findings": gate2_findings,
        },
        "publish": {
            "run_status": str(matched_row["run_status"]),
            "run_verdict": matched_row["run_verdict"],
            "receipt_sha256": matched_row["receipt_sha256"],
            "latest_snapshot": dict(latest_snap_row) if latest_snap_row is not None else None,
            "active_supplier_snapshot": dict(active_snap_row) if active_snap_row is not None else None,
        },
    }


def format_sku_lineage_text(trace: Mapping[str, Any]) -> str:
    """Format a 6-stage SKU lineage trace into crisp deterministic CLI output."""
    intake = trace["intake"]
    mapping = trace["mapping"]
    gate1 = trace["gate1"]
    norm = trace["normalise"]
    gate2 = trace["gate2"]
    pub = trace["publish"]

    lines = [
        f"SKU Lineage: {trace['matched_sku']} (supplier={trace['supplier_id']}, run={trace['run_id']})",
        f"Connector:   {trace['connector_id']} (config_version={trace['config_version']})",
        "------------------------------------------------------------------------",
        f"[1] INTAKE:    file={intake['input_filename']} line={intake['source_line_number']} bytes={intake['input_bytes']}",
        f"               blob={intake['blob_relpath']} (exists={intake['blob_exists']})",
    ]
    if intake.get("raw_line_excerpt"):
        lines.append(f"               raw={intake['raw_line_excerpt']}")
    lines.extend(
        [
            f"[2] MAP:       memory_hits={mapping['mapping_memory_hits']}/{mapping['mapping_total_headers']} llm_calls={mapping['llm_calls']} memory_entries={len(mapping['memory_entries'])}",
            f"[3] GATE 1:    verdict={gate1['verdict']} critical={gate1['critical_count']} warnings={gate1['warning_count']} spc={gate1['spc_anomaly_count']} matched_findings={len(gate1['findings'])}",
        ]
    )
    for f in gate1["findings"]:
        lines.append(f"               - [{f['severity']}] L{f['line_number']} {f['check_id']}: {f['message']}")
    lines.extend(
        [
            f"[4] NORMALISE: brand={norm['brand_norm']} part={norm['part_number_norm']} sku={norm['sku']} qoh={norm['qoh']} atp={norm['atp']} price={norm['unit_price']} core={norm['core_charge']}",
            f"[5] GATE 2:    verdict={gate2['verdict']} has_fitment={gate2['has_fitment']} aces={gate2['aces_fitment']} run_coverage={gate2['run_aces_fitment_coverage_pct']}% matched_findings={len(gate2['findings'])}",
        ]
    )
    for f in gate2["findings"]:
        lines.append(f"               - [{f['severity']}] L{f['line_number']} {f['check_id']}: {f['message']}")

    snap = pub.get("latest_snapshot") or {}
    snap_desc = (
        f"snapshot={snap.get('snapshot_id')} status={snap.get('status')} action={snap.get('action')}"
        if snap
        else "snapshot=None"
    )
    lines.append(
        f"[6] PUBLISH:   run_status={pub['run_status']} run_verdict={pub['run_verdict']} {snap_desc}"
    )
    return "\n".join(lines)


def explain_topic(topic: str, repo_root: Path | None = None) -> str:
    """Resolve plain-language explainers from docs/explain/*.md for single-arg `onboard explain <topic>`."""
    root = repo_root if repo_root is not None else _DEFAULT_REPO_ROOT
    explain_dir = root / "docs" / "explain"
    clean_topic = (topic or "overview").strip()
    low_topic = clean_topic.lower()

    md_files: list[Path] = []
    if explain_dir.is_dir():
        md_files = sorted(explain_dir.glob("*.md"), key=lambda p: p.name)

    if low_topic not in ("", "overview"):
        for path in md_files:
            if low_topic in path.stem.lower():
                return path.read_text(encoding="utf-8").strip()
        for path in md_files:
            content = path.read_text(encoding="utf-8")
            if low_topic in content.lower():
                return content.strip()

    available = ", ".join(p.stem for p in md_files) if md_files else "none"
    stages = " -> ".join(_PIPELINE_STAGES)
    return (
        f"AutoParts.com Onboarding Explainer (topic={clean_topic!r})\n"
        f"Pipeline Stages: {stages}\n"
        f"Available docs/explain topics: {available}\n"
        "Usage:\n"
        "  onboard explain <topic>             Read plain-language domain/ADR explainer\n"
        "  onboard explain <supplier> <sku>    Trace a staged SKU from raw .blob to publish snapshot"
    )
