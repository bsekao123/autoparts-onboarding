"""Server-Sent Events (SSE) frame encoder for 6-stage pipeline progress (100% stdlib)."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence


def _canonical_json(obj: Mapping[str, Any]) -> str:
    return json.dumps(dict(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def classify_sse_event_type(event: Mapping[str, Any]) -> str:
    """Map a StageEvent dict to its contracted SSE event name."""
    stage = str(event.get("stage") or "")
    status = str(event.get("status") or "")
    if status == "started":
        return "stage_started"
    if stage == "map" and status == "awaiting_input":
        return "mapping_confirmation_required"
    if stage in ("gate1", "gate2") and status == "completed":
        return "gate_evaluated"
    if status == "failed":
        return "run_failed"
    return "stage_completed"


def format_sse_frame(
    event_name: str,
    data: Mapping[str, Any],
    *,
    event_id: int | str | None = None,
) -> bytes:
    """Encode a single SSE wire frame as UTF-8 bytes."""
    lines: list[str] = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event_name}")
    lines.append(f"data: {_canonical_json(data)}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def build_run_sse_frames(
    run_detail: Mapping[str, Any],
    stage_events: Sequence[Mapping[str, Any]],
) -> list[bytes]:
    """Build ordered SSE frames for all stage events plus terminal/paused summary frame."""
    ordered = sorted(stage_events, key=lambda e: int(e.get("seq_num") or 0))
    frames: list[bytes] = []
    last_seq = 0
    for ev in ordered:
        seq_num = int(ev.get("seq_num") or 0)
        last_seq = max(last_seq, seq_num)
        payload = ev.get("payload")
        if not isinstance(payload, Mapping):
            payload = {}
        frame_data = {
            "run_id": str(ev.get("run_id") or run_detail.get("run_id") or ""),
            "seq_num": seq_num,
            "stage": str(ev.get("stage") or ""),
            "status": str(ev.get("status") or ""),
            "clock_owner": str(ev.get("clock_owner") or "system"),
            "wait_seconds": float(ev.get("wait_seconds") or 0.0),
            "created_at": str(ev.get("created_at") or ""),
            "payload": dict(payload),
        }
        sse_type = classify_sse_event_type(frame_data)
        frames.append(format_sse_frame(sse_type, frame_data, event_id=seq_num))

    run_status = str(run_detail.get("status") or "")
    terminal_stage = "publish"
    terminal_status = "completed"
    terminal_event = "run_completed"
    terminal_clock = "approval"

    if run_status == "AWAITING_MAPPING_CONFIRMATION":
        terminal_stage = "map"
        terminal_status = "awaiting_input"
        terminal_event = "mapping_confirmation_required"
        terminal_clock = "operator"
    elif run_status == "FAILED":
        terminal_stage = "intake"
        terminal_status = "failed"
        terminal_event = "run_failed"
        terminal_clock = "system"
    elif run_status == "HELD":
        terminal_stage = "publish"
        terminal_status = "held"
        terminal_event = "run_completed"
        terminal_clock = "supplier"

    if run_status in ("COMPLETED", "HELD", "PUBLISHED", "ROLLED_BACK", "AWAITING_MAPPING_CONFIRMATION", "FAILED"):
        summary_data = {
            "run_id": str(run_detail.get("run_id") or ""),
            "seq_num": last_seq + 1,
            "stage": terminal_stage,
            "status": terminal_status,
            "clock_owner": terminal_clock,
            "wait_seconds": 0.0,
            "created_at": str(run_detail.get("finished_at") or run_detail.get("started_at") or ""),
            "payload": {
                "status": run_status,
                "verdict": run_detail.get("verdict"),
                "fitment_coverage_pct": run_detail.get("fitment_coverage_pct"),
                "spc_anomaly_count": int(run_detail.get("spc_anomaly_count") or 0),
            },
        }
        frames.append(format_sse_frame(terminal_event, summary_data, event_id=last_seq + 1))

    return frames
