"""Autonomous Batch Folder Watcher (`onboard watch`) for supplier drop-folders (100% stdlib)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from onboard.config import (
    get_connector_from_db,
    list_connectors_from_db,
    seed_default_connectors,
)
from onboard.intake import SheetSelectionRequiredError
from onboard.pipeline import run_pipeline
from onboard.store import (
    CHUNK_SIZE,
    checkpoint_wal,
    init_store,
    record_watch_sweep,
    resolve_data_dir,
)

SUPPORTED_WATCH_EXTENSIONS: frozenset[str] = frozenset(
    {".csv", ".xlsx", ".xml", ".json", ".txt"}
)
IGNORED_TEMP_SUFFIXES: tuple[str, ...] = (
    ".tmp",
    ".part",
    ".crdownload",
    ".lock",
    ".swp",
)
RESERVED_SUBDIRS: frozenset[str] = frozenset({"processed", "escalations"})
DEFAULT_WORKBENCH_URL = "http://127.0.0.1:8000"


def _resolve_now_iso(clock: str | Callable[[], str] | None = None) -> str:
    if isinstance(clock, str) and clock.strip():
        return clock.strip()
    if callable(clock):
        return str(clock())
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_filename_ts(now_iso: str) -> str:
    cleaned = now_iso.replace(":", "").replace("-", "").replace(".", "")
    cleaned = "".join(ch for ch in cleaned if ch.isalnum() or ch == "_")
    return cleaned or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def compute_file_sha256(path: Path, *, chunk_size: int = CHUNK_SIZE) -> str:
    """Compute SHA-256 hex digest of a file in 64 KB chunks."""
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def is_candidate_feed_file(path: Path) -> bool:
    """Return True if path is a supported non-hidden, non-temp feed file."""
    if not path.is_file():
        return False
    name = path.name
    if not name or name.startswith("."):
        return False
    low = name.lower()
    if any(low.endswith(sfx) for sfx in IGNORED_TEMP_SUFFIXES):
        return False
    return path.suffix.lower() in SUPPORTED_WATCH_EXTENSIONS


def is_file_stable(path: Path, *, delay_seconds: float = 0.05) -> bool:
    """Verify non-empty file size and mtime stability across a brief check."""
    try:
        st1 = path.stat()
    except OSError:
        return False
    if st1.st_size <= 0:
        return False
    if delay_seconds > 0:
        time.sleep(float(delay_seconds))
    try:
        st2 = path.stat()
    except OSError:
        return False
    return (
        st2.st_size > 0
        and st1.st_size == st2.st_size
        and st1.st_mtime_ns == st2.st_mtime_ns
    )


def scaffold_inbox_folders(
    conn: sqlite3.Connection,
    inbox_dir: Path | str,
) -> list[str]:
    """Create <inbox_dir>/<connector_id>/ folders for all configured connectors."""
    inbox_root = Path(inbox_dir).expanduser().resolve()
    inbox_root.mkdir(parents=True, exist_ok=True)
    connectors = list_connectors_from_db(conn)
    connector_ids: list[str] = []
    for item in connectors:
        cid = str(item.get("connector_id") or "").strip()
        if not cid:
            continue
        (inbox_root / cid).mkdir(parents=True, exist_ok=True)
        connector_ids.append(cid)
    return sorted(connector_ids)


def _atomic_archive_file(
    src_path: Path,
    connector_inbox_dir: Path,
    now_iso: str,
) -> Path:
    """Atomically move a processed feed into processed/<timestamp>_<filename>."""
    processed_dir = connector_inbox_dir / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    ts_prefix = _safe_filename_ts(now_iso)
    base_name = f"{ts_prefix}_{src_path.name}"
    dest = processed_dir / base_name
    counter = 2
    while dest.exists():
        dest = processed_dir / f"{ts_prefix}_{counter}_{src_path.name}"
        counter += 1
    try:
        os.replace(src_path, dest)
    except OSError:
        shutil.move(str(src_path), str(dest))
    return dest


def _format_one_email_block(one_email: Mapping[str, Any] | None) -> str:
    if not isinstance(one_email, Mapping):
        return ""
    subject = str(one_email.get("subject") or "").strip()
    body = str(one_email.get("body_text") or "").strip()
    parts: list[str] = []
    if subject:
        parts.append(f"Subject: {subject}")
    if body:
        parts.append(body)
    return "\n\n".join(parts)


def _format_unseen_headers_block(unseen_headers: list[dict[str, Any]]) -> str:
    if not unseen_headers:
        return "None."
    lines: list[str] = []
    for item in unseen_headers:
        raw_hdr = str(item.get("raw_header") or "")
        proposed = str(item.get("proposed_field") or "(unmapped)")
        conf = float(item.get("confidence") or 0.0)
        source = str(item.get("source") or "unknown")
        samples = [str(s) for s in (item.get("masked_samples") or [])[:5]]
        collision_note = ""
        if "collision" in source.lower() or item.get("collision"):
            collision_note = " [COLLISION]"
        elif conf < 0.90:
            collision_note = " [BELOW 0.90 AUTO-MAP THRESHOLD]"
        lines.append(
            f"- {raw_hdr} -> {proposed} (confidence={conf:.2f}, source={source}){collision_note}"
            + (f" | samples: {', '.join(samples)}" if samples else "")
        )
    return "\n".join(lines)


def _write_case_b_diagnostic(
    connector_inbox_dir: Path,
    data_dir: Path,
    result: Mapping[str, Any],
) -> Path:
    """Case B: COMPLETED with WARN and quarantined_count > 0."""
    esc_dir = connector_inbox_dir / "escalations"
    esc_dir.mkdir(parents=True, exist_ok=True)
    run_id = str(result["run_id"])
    dest = esc_dir / f"{run_id}_diagnostic.txt"
    q_path = str(
        result.get("quarantine_csv_path")
        or (data_dir / "quarantine" / f"{run_id}_rejected_rows.csv")
    )
    email_block = _format_one_email_block(result.get("one_email"))
    lines = [
        "AUTOPARTS.COM AUTONOMOUS WATCHER — QUARANTINE DIAGNOSTIC (CASE B)",
        f"Run ID: {run_id}",
        f"Connector ID: {result.get('connector_id')}",
        f"Supplier ID: {result.get('supplier_id')}",
        f"Status: {result.get('status')}",
        f"Verdict: {result.get('verdict')}",
        f"Input File: {result.get('input_filename')}",
        f"Input SHA-256: {result.get('input_sha256')}",
        f"Quarantined Rows: {int(result.get('quarantined_count') or 0)}",
        f"Quarantine CSV: {q_path}",
        "",
        "--- ONE-EMAIL SUPPLIER DIAGNOSTIC ---",
        email_block or "(No One-Email diagnostic body available.)",
        "",
    ]
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def _write_case_c_action_required(
    connector_inbox_dir: Path,
    result: Mapping[str, Any],
    *,
    workbench_url: str = DEFAULT_WORKBENCH_URL,
    error_message: str | None = None,
) -> Path:
    """Case C: AWAITING_MAPPING_CONFIRMATION, BLOCK, or intake error requiring operator action."""
    esc_dir = connector_inbox_dir / "escalations"
    esc_dir.mkdir(parents=True, exist_ok=True)
    run_id = str(result.get("run_id") or "intake-error")
    dest = esc_dir / f"{run_id}_ACTION_REQUIRED.txt"
    inspector_link = f"{workbench_url.rstrip('/')}/#inspector"

    unseen_headers = list(result.get("unseen_headers") or [])
    email_block = _format_one_email_block(result.get("one_email"))
    if not email_block and str(result.get("status") or "") == "AWAITING_MAPPING_CONFIRMATION":
        email_block = (
            f"Subject: [ACTION REQUIRED] Header Mapping Confirmation Needed — "
            f"{result.get('supplier_id')} ({result.get('input_filename')})\n\n"
            f"Run {run_id} paused at Stage 2 (Map) because one or more headers fell below "
            f"the 0.90 auto-mapping confidence threshold or collided on a canonical target.\n"
            f"Please confirm mappings in the Workbench before Gate 1/2 validation resumes:\n"
            f"{inspector_link}"
        )
    elif not email_block and error_message:
        email_block = (
            f"Subject: [ACTION REQUIRED] Feed Intake Error — "
            f"{result.get('supplier_id')} ({result.get('input_filename')})\n\n"
            f"{error_message}"
        )

    lines = [
        "AUTOPARTS.COM AUTONOMOUS WATCHER — ACTION REQUIRED (CASE C)",
        f"Run ID: {run_id}",
        f"Connector ID: {result.get('connector_id')}",
        f"Supplier ID: {result.get('supplier_id')}",
        f"Status: {result.get('status')}",
        f"Verdict: {result.get('verdict') or 'PENDING'}",
        f"Input File: {result.get('input_filename')}",
        f"Input SHA-256: {result.get('input_sha256')}",
        f"Workbench Deep-Link: {inspector_link}",
    ]
    if error_message:
        lines.append(f"Error: {error_message}")
    if unseen_headers:
        lines.extend(
            [
                "",
                "--- UNMAPPED LOW-CONFIDENCE HEADERS (< 0.90) / COLLISIONS ---",
                _format_unseen_headers_block(unseen_headers),
            ]
        )
    lines.extend(
        [
            "",
            "--- ONE-EMAIL SUPPLIER DIAGNOSTIC ---",
            email_block or "(No One-Email diagnostic body available.)",
            "",
        ]
    )
    dest.write_text("\n".join(lines), encoding="utf-8")
    return dest


def run_watch_cycle(
    conn: sqlite3.Connection,
    data_dir: Path | str,
    *,
    inbox_dir: Path | str | None = None,
    max_files: int = 50,
    stability_delay: float = 0.05,
    clock: str | Callable[[], str] | None = None,
    workbench_url: str = DEFAULT_WORKBENCH_URL,
) -> dict[str, Any]:
    """Execute one deterministic poll cycle across all configured connector drop-folders."""
    if max_files <= 0:
        raise ValueError("max_files must be positive.")

    resolved_data = resolve_data_dir(data_dir)
    resolved_inbox = (
        Path(inbox_dir).expanduser().resolve()
        if inbox_dir is not None
        else (resolved_data / "inbox").resolve()
    )

    connector_ids = scaffold_inbox_folders(conn, resolved_inbox)
    processed_items: list[dict[str, Any]] = []
    escalations_count = 0
    skipped_unstable = 0

    for cid in connector_ids:
        if len(processed_items) >= max_files:
            break
        connector_dir = resolved_inbox / cid
        if not connector_dir.is_dir():
            continue

        connector_cfg = get_connector_from_db(conn, cid)
        if connector_cfg is None:
            continue

        entries = sorted(connector_dir.iterdir(), key=lambda p: p.name)
        for entry in entries:
            if len(processed_items) >= max_files:
                break
            if entry.is_dir() or entry.name in RESERVED_SUBDIRS:
                continue
            if not is_candidate_feed_file(entry):
                continue
            if not is_file_stable(entry, delay_seconds=stability_delay):
                skipped_unstable += 1
                continue

            now_iso = _resolve_now_iso(clock)
            file_sha256 = compute_file_sha256(entry)
            original_name = entry.name
            supplier_id = str(connector_cfg.get("supplier_id") or "")

            triage_case = "A"
            escalated = False
            escalation_path: Path | None = None
            error_msg: str | None = None

            try:
                res = run_pipeline(
                    conn,
                    resolved_data,
                    connector_config=connector_cfg,
                    input_path=entry,
                    actor="watch:autonomous",
                    clock=now_iso,
                )
            except SheetSelectionRequiredError as exc:
                error_msg = str(exc)
                res = {
                    "run_id": f"err-{cid}-{file_sha256[:12]}",
                    "supplier_id": supplier_id,
                    "connector_id": cid,
                    "status": "FAILED",
                    "verdict": "BLOCK",
                    "input_filename": original_name,
                    "input_sha256": file_sha256,
                    "unseen_headers": [],
                    "quarantined_count": 0,
                    "auto_mapped_count": 0,
                }
            except Exception as exc:  # pragma: no cover - defensive guard
                error_msg = str(exc)
                res = {
                    "run_id": f"err-{cid}-{file_sha256[:12]}",
                    "supplier_id": supplier_id,
                    "connector_id": cid,
                    "status": "FAILED",
                    "verdict": "BLOCK",
                    "input_filename": original_name,
                    "input_sha256": file_sha256,
                    "unseen_headers": [],
                    "quarantined_count": 0,
                    "auto_mapped_count": 0,
                }

            status = str(res.get("status") or "")
            verdict = res.get("verdict")
            quarantined_count = int(res.get("quarantined_count") or 0)
            auto_mapped_count = int(res.get("auto_mapped_count") or 0)

            if status == "COMPLETED" and verdict in ("PASS", "WARN") and quarantined_count == 0:
                triage_case = "A"
                escalated = False
                escalation_path = None
            elif status == "COMPLETED" and verdict == "WARN" and quarantined_count > 0:
                triage_case = "B"
                escalated = True
                escalation_path = _write_case_b_diagnostic(connector_dir, resolved_data, res)
            else:
                # Case C: AWAITING_MAPPING_CONFIRMATION, BLOCK (status=HELD), or FAILED
                triage_case = "C"
                escalated = True
                escalation_path = _write_case_c_action_required(
                    connector_dir,
                    res,
                    workbench_url=workbench_url,
                    error_message=error_msg,
                )

            archived_path = _atomic_archive_file(entry, connector_dir, now_iso)
            if escalated:
                escalations_count += 1

            processed_items.append(
                {
                    "run_id": str(res.get("run_id") or ""),
                    "connector_id": cid,
                    "supplier_id": str(res.get("supplier_id") or supplier_id),
                    "filename": original_name,
                    "input_sha256": str(res.get("input_sha256") or file_sha256),
                    "status": status,
                    "verdict": verdict,
                    "triage_case": triage_case,
                    "quarantined_count": quarantined_count,
                    "auto_mapped_count": auto_mapped_count,
                    "escalated": escalated,
                    "escalation_path": str(escalation_path) if escalation_path else None,
                    "archived_path": str(archived_path),
                    "processed_at": now_iso,
                }
            )

    sweep_ts = _resolve_now_iso(clock)
    stats = record_watch_sweep(
        conn,
        processed_delta=len(processed_items),
        escalations_delta=escalations_count,
        recent_events=list(reversed(processed_items)),
        now_iso=sweep_ts,
    )
    checkpoint_wal(conn)

    return {
        "inbox_dir": str(resolved_inbox),
        "scaffolded_connectors": connector_ids,
        "processed": processed_items,
        "processed_count": len(processed_items),
        "escalations_count": escalations_count,
        "skipped_unstable": skipped_unstable,
        "last_watch_sweep_at": stats["last_watch_sweep_at"],
        "watch_processed_total": stats["watch_processed_total"],
        "watch_escalations_total": stats["watch_escalations_total"],
    }


def watch_inbox(
    *,
    data_dir: Path | str | None = None,
    inbox_dir: Path | str | None = None,
    poll_interval: float = 2.0,
    once: bool = False,
    max_files: int = 50,
    stability_delay: float = 0.05,
    clock: str | Callable[[], str] | None = None,
    workbench_url: str = DEFAULT_WORKBENCH_URL,
    on_file_processed: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run the autonomous folder watcher once (--once) or in a polling loop."""
    if poll_interval <= 0:
        raise ValueError("poll_interval must be positive.")

    resolved_data, conn = init_store(data_dir)
    try:
        seed_default_connectors(conn)
        last_cycle: dict[str, Any] = {}
        while True:
            last_cycle = run_watch_cycle(
                conn,
                resolved_data,
                inbox_dir=inbox_dir,
                max_files=max_files,
                stability_delay=stability_delay,
                clock=clock,
                workbench_url=workbench_url,
            )
            if on_file_processed is not None:
                for item in last_cycle["processed"]:
                    on_file_processed(item)
            if once:
                return last_cycle
            time.sleep(float(poll_interval))
    except KeyboardInterrupt:
        return last_cycle
    finally:
        conn.close()


def format_watch_item_text(item: Mapping[str, Any]) -> str:
    """Format a concise human-readable log line for one watched feed."""
    esc_note = f" -> ESCALATED ({item.get('escalation_path')})" if item.get("escalated") else ""
    return (
        f"[watch:{item.get('triage_case')}] {item.get('connector_id')}/{item.get('filename')} "
        f"run={item.get('run_id')} status={item.get('status')} verdict={item.get('verdict')} "
        f"quarantined={item.get('quarantined_count', 0)}{esc_note}"
    )


def format_watch_item_json(item: Mapping[str, Any]) -> str:
    """Format a deterministic JSON summary line for one watched feed."""
    return json.dumps(dict(item), sort_keys=True, ensure_ascii=False)
