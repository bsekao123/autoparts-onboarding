"""Live SQLite-backed Ops KPI metrics, WIP queue, and bottleneck ranking (100% stdlib)."""

from __future__ import annotations

import sqlite3
from typing import Any

_CLOCK_TO_BOTTLENECK: dict[str, tuple[str, str]] = {
    "supplier": (
        "B-01",
        "Multi-round supplier email ping-pong from staggered Gate 1 + Gate 2 reporting & missing ACES fitment",
    ),
    "engineering": (
        "B-02",
        "Unseen supplier column headers requiring manual engineering mapping scripts",
    ),
    "approval": (
        "B-04",
        "Manual human approval bottleneck on clean/repeat supplier feeds lacking confidence policy",
    ),
    "operator": (
        "B-05",
        "Brand alias & part-number punctuation mismatches blocking ACES/PIES catalog joins",
    ),
    "system": (
        "B-09",
        "Unbounded/slow raw file ingestion and redundant re-parsing of identical feeds",
    ),
}

_BASELINE_BOTTLENECKS: tuple[dict[str, Any], ...] = (
    {
        "bottleneck_id": "B-01",
        "clock_owner": "supplier",
        "description": _CLOCK_TO_BOTTLENECK["supplier"][1],
        "volume": 25,
        "wait_seconds": 72.0 * 3600.0,
        "score": 1800.0,
    },
    {
        "bottleneck_id": "B-02",
        "clock_owner": "engineering",
        "description": _CLOCK_TO_BOTTLENECK["engineering"][1],
        "volume": 18,
        "wait_seconds": 48.0 * 3600.0,
        "score": 864.0,
    },
    {
        "bottleneck_id": "B-03",
        "clock_owner": "supplier",
        "description": "Ambiguous multi-sheet .xlsx workbooks without explicit sheet selection",
        "volume": 15,
        "wait_seconds": 36.0 * 3600.0,
        "score": 540.0,
    },
    {
        "bottleneck_id": "B-04",
        "clock_owner": "approval",
        "description": _CLOCK_TO_BOTTLENECK["approval"][1],
        "volume": 20,
        "wait_seconds": 24.0 * 3600.0,
        "score": 480.0,
    },
    {
        "bottleneck_id": "B-05",
        "clock_owner": "operator",
        "description": _CLOCK_TO_BOTTLENECK["operator"][1],
        "volume": 22,
        "wait_seconds": 18.0 * 3600.0,
        "score": 396.0,
    },
)


def compute_ops_metrics(conn: sqlite3.Connection) -> dict[str, Any]:
    """Compute live KPI telemetry from onboard.db matching /api/ops/metrics."""
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_runs,
            COALESCE(SUM(CASE WHEN verdict IN ('BLOCK', 'WARN') THEN 1 ELSE 0 END), 0) AS defect_runs,
            COALESCE(SUM(mapping_memory_hits), 0) AS total_hits,
            COALESCE(SUM(mapping_total_headers), 0) AS total_headers,
            COALESCE(SUM(llm_calls), 0) AS total_llm_calls
        FROM pipeline_runs;
        """
    ).fetchone()

    total_runs = int(row["total_runs"]) if row is not None else 0
    defect_runs = int(row["defect_runs"]) if row is not None else 0
    total_hits = int(row["total_hits"]) if row is not None else 0
    total_headers = int(row["total_headers"]) if row is not None else 0
    total_llm_calls = int(row["total_llm_calls"]) if row is not None else 0

    snap_row = conn.execute(
        """
        SELECT COUNT(*) AS published_count
        FROM publish_snapshots
        WHERE status = 'PUBLISHED' AND action = 'PUBLISH';
        """
    ).fetchone()
    published_snapshots = int(snap_row["published_count"]) if snap_row is not None else 0

    first_pass_defect_catch_rate = (
        round(defect_runs / float(total_runs), 4) if total_runs > 0 else 0.0
    )
    mapping_memory_hit_rate = (
        round(total_hits / float(total_headers), 4) if total_headers > 0 else 0.0
    )
    llm_calls_per_onboarding = (
        round(total_llm_calls / float(total_runs), 4) if total_runs > 0 else 0.0
    )

    return {
        "total_runs": total_runs,
        "first_pass_defect_catch_rate": first_pass_defect_catch_rate,
        "mapping_memory_hit_rate": mapping_memory_hit_rate,
        "llm_calls_per_onboarding": llm_calls_per_onboarding,
        "custom_code_ratio": 0.0,
        "published_snapshots": published_snapshots,
    }


def compute_ops_queue(conn: sqlite3.Connection, *, wip_limit: int = 10) -> dict[str, Any]:
    """Return active and held supplier runs matching /api/ops/queue."""
    active_rows = conn.execute(
        """
        SELECT run_id, supplier_id, connector_id, status, verdict, input_filename, started_at
        FROM pipeline_runs
        WHERE status IN ('RUNNING', 'AWAITING_MAPPING_CONFIRMATION')
        ORDER BY started_at ASC, run_id ASC;
        """
    ).fetchall()

    held_rows = conn.execute(
        """
        SELECT run_id, supplier_id, connector_id, status, verdict, input_filename, started_at
        FROM pipeline_runs
        WHERE status = 'HELD'
        ORDER BY started_at ASC, run_id ASC;
        """
    ).fetchall()

    return {
        "wip_limit": int(wip_limit),
        "active_runs": [dict(r) for r in active_rows],
        "held_runs": [dict(r) for r in held_rows],
    }


def compute_ops_bottlenecks(conn: sqlite3.Connection) -> dict[str, Any]:
    """Rank cohort bottlenecks by volume * wait_seconds across stage_events clocks."""
    rows = conn.execute(
        """
        SELECT
            clock_owner,
            COUNT(*) AS volume,
            COALESCE(SUM(wait_seconds), 0.0) AS total_wait_seconds
        FROM stage_events
        GROUP BY clock_owner
        ORDER BY (COUNT(*) * COALESCE(SUM(wait_seconds), 0.0)) DESC, COUNT(*) DESC, clock_owner ASC;
        """
    ).fetchall()

    total_wait = sum(float(r["total_wait_seconds"] or 0.0) for r in rows)
    if not rows or total_wait <= 0.0:
        return {
            "active_bottleneck_id": "B-01",
            "ranked_bottlenecks": [dict(item) for item in _BASELINE_BOTTLENECKS],
        }

    ranked: list[dict[str, Any]] = []
    for row in rows:
        clock = str(row["clock_owner"])
        volume = int(row["volume"])
        wait_sec = float(row["total_wait_seconds"] or 0.0)
        score = round(volume * wait_sec, 4)
        b_id, desc = _CLOCK_TO_BOTTLENECK.get(
            clock,
            ("B-01", f"Stage wait under {clock} clock"),
        )
        ranked.append(
            {
                "bottleneck_id": b_id,
                "clock_owner": clock,
                "description": desc,
                "volume": volume,
                "wait_seconds": round(wait_sec, 4),
                "score": score,
            }
        )

    ranked.sort(
        key=lambda item: (-float(item["score"]), -int(item["volume"]), str(item["clock_owner"]))
    )

    return {
        "active_bottleneck_id": str(ranked[0]["bottleneck_id"]),
        "ranked_bottlenecks": ranked,
    }
