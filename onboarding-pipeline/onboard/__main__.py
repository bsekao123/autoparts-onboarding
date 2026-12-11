"""Stdlib CLI entrypoint for the AutoParts.com supplier onboarding pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from onboard import PIPELINE_STAGES, __version__
from onboard.config import load_connector_config, seed_default_connectors
from onboard.metrics import (
    SkuLineageNotFoundError,
    compute_ops_bottlenecks,
    compute_ops_metrics,
    compute_ops_queue,
    explain_sku_lineage,
    explain_topic,
    format_sku_lineage_text,
)
from onboard.pipeline import run_pipeline
from onboard.server import run_server
from onboard.store import gc_staging, init_store, resolve_data_dir
from onboard.watch import format_watch_item_json, format_watch_item_text, watch_inbox


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="onboard",
        description="AutoParts.com supplier onboarding pipeline CLI.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    serve_p = subparsers.add_parser("serve", help="Start the thin Web UI HTTP/SSE server.")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")
    serve_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")

    run_p = subparsers.add_parser("run", help="Run the 6-stage deterministic pipeline on a feed.")
    run_p.add_argument("input_path", help="Path to supplier feed file.")
    run_p.add_argument("--connector", required=True, help="Path to declarative connector JSON/YAML.")
    run_p.add_argument("--clock", default=None, help="Optional frozen ISO-8601 UTC timestamp.")
    run_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")
    run_p.add_argument("--run-id", default=None, help="Optional explicit run_id override.")
    run_p.add_argument("--sheet", default=None, help="Optional .xlsx sheet name.")
    run_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    run_p.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (text or json).",
    )

    metrics_p = subparsers.add_parser(
        "metrics", help="Display onboarding KPIs and mapping_memory hit rate."
    )
    metrics_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")

    queue_p = subparsers.add_parser("queue", help="Display supplier WIP queue and stage limits.")
    queue_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")
    queue_p.add_argument("--wip-limit", type=int, default=10, help="WIP queue limit (default: 10).")

    bn_p = subparsers.add_parser(
        "bottleneck", help="Rank active cohort bottlenecks by volume * wait_time."
    )
    bn_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")

    gc_p = subparsers.add_parser(
        "gc", help="Prune expired staging artifacts and quarantine CSVs while keeping recent/active runs."
    )
    gc_p.add_argument(
        "--keep-last",
        "--keep-runs",
        dest="keep_last",
        type=int,
        default=5,
        help="Number of recent runs to retain (default: 5).",
    )
    gc_p.add_argument(
        "--retention-hours",
        type=float,
        default=None,
        help="Only prune artifacts older than this retention threshold in hours.",
    )
    gc_p.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Report eligible staging/quarantine deletions without removing files.",
    )
    gc_p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        default=False,
        help="Emit structured JSON summary (default unless --format text).",
    )
    gc_p.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format (json or text).",
    )
    gc_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")

    watch_p = subparsers.add_parser(
        "watch",
        help="Monitor supplier inbox drop-folders and run autonomous onboarding.",
    )
    watch_p.add_argument(
        "--inbox-dir",
        default=None,
        help="Supplier drop-folder root (default: <data_dir>/inbox).",
    )
    watch_p.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Polling interval in seconds (default: 2.0).",
    )
    watch_p.add_argument(
        "--once",
        action="store_true",
        default=False,
        help="Process all currently pending files once and exit cleanly.",
    )
    watch_p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        default=False,
        help="Emit structured JSON summary per processed file.",
    )
    watch_p.add_argument(
        "--max-files",
        type=int,
        default=50,
        help="Maximum files to process per sweep cycle (default: 50).",
    )
    watch_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")
    watch_p.add_argument("--clock", default=None, help="Optional frozen ISO-8601 UTC timestamp.")
    watch_p.add_argument(
        "--stability-delay",
        type=float,
        default=0.05,
        help="Seconds between size stability checks (default: 0.05).",
    )
    watch_p.add_argument(
        "--workbench-url",
        default="http://127.0.0.1:8000",
        help="Workbench base URL for Action-Required escalation deep-links.",
    )

    explain_p = subparsers.add_parser(
        "explain", help="Explain a gate check, ADR, or trace a staged SKU lineage."
    )
    explain_p.add_argument(
        "target",
        nargs="?",
        default="overview",
        help="Topic/check ID, or supplier_id when tracing a SKU.",
    )
    explain_p.add_argument(
        "sku",
        nargs="?",
        default=None,
        help="Optional SKU (e.g. BOSCH:SPK4410 or SPK4410) for 6-stage lineage trace.",
    )
    explain_p.add_argument("--run-id", default=None, help="Optional run_id filter for SKU lineage.")
    explain_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")
    explain_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    return parser


def _handle_run(args: argparse.Namespace) -> int:
    data_dir = resolve_data_dir(args.data_dir)
    connector_cfg = load_connector_config(args.connector)
    _, conn = init_store(data_dir)
    try:
        result = run_pipeline(
            conn,
            data_dir,
            connector_config=connector_cfg,
            input_path=args.input_path,
            selected_sheet=args.sheet,
            clock=args.clock,
            run_id=args.run_id,
        )
    finally:
        conn.close()

    emit_json = bool(args.as_json or args.format == "json")
    if emit_json:
        summary = {k: v for k, v in result.items() if k != "report_text"}
        print(json.dumps(summary, sort_keys=True, ensure_ascii=False))
    elif result.get("status") == "AWAITING_MAPPING_CONFIRMATION":
        print(
            json.dumps(
                {
                    "run_id": result["run_id"],
                    "status": result["status"],
                    "unseen_headers": result.get("unseen_headers", []),
                },
                sort_keys=True,
                ensure_ascii=False,
            )
        )
    else:
        sys.stdout.write(result["report_text"])
        sys.stdout.flush()

    return 1 if result.get("verdict") == "BLOCK" else 0


def _handle_serve(args: argparse.Namespace) -> int:
    run_server(host=args.host, port=int(args.port), data_dir=args.data_dir)
    return 0


def _handle_gc(args: argparse.Namespace) -> int:
    data_dir = resolve_data_dir(getattr(args, "data_dir", None))
    keep_last = int(args.keep_last)
    retention_hours = getattr(args, "retention_hours", None)
    dry_run = bool(getattr(args, "dry_run", False))
    summary = gc_staging(
        data_dir,
        keep_last=keep_last,
        retention_hours=retention_hours,
        dry_run=dry_run,
    )
    cp = summary.get("wal_checkpoint")
    wal_checkpoint = (
        {"busy": int(cp[0]), "log": int(cp[1]), "checkpointed": int(cp[2])}
        if cp is not None
        else None
    )
    removed_runs = list(summary.get("removed_runs", []))
    kept_runs = list(summary.get("kept_runs", []))
    payload = {
        "data_dir": str(data_dir),
        "keep_last": keep_last,
        "retention_hours": summary.get("retention_hours"),
        "dry_run": dry_run,
        "kept": len(kept_runs),
        "removed": len(removed_runs),
        "removed_paths": [str(data_dir / "staging" / run_name) for run_name in removed_runs],
        "kept_runs": kept_runs,
        "removed_runs": removed_runs,
        "removed_tmp_files": int(summary.get("removed_tmp_files", 0)),
        "quarantine_deleted_count": int(summary.get("quarantine_deleted_count", 0)),
        "quarantine_reclaimed_bytes": int(summary.get("quarantine_reclaimed_bytes", 0)),
        "quarantine_kept_count": int(summary.get("quarantine_kept_count", 0)),
        "quarantine_deleted_files": list(summary.get("quarantine_deleted_files", [])),
        "quarantine_kept_files": list(summary.get("quarantine_kept_files", [])),
        "bytes_reclaimed": int(summary.get("bytes_reclaimed", 0)),
        "wal_checkpoint": wal_checkpoint,
        "gc_sweep": summary.get("gc_sweep"),
    }
    emit_text = getattr(args, "format", "json") == "text" and not bool(getattr(args, "as_json", False))
    if emit_text:
        mode = "DRY-RUN" if dry_run else "SWEEP"
        print(
            f"GC {mode} complete (data_dir={data_dir}, keep_last={keep_last}, "
            f"retention_hours={summary.get('retention_hours')})"
        )
        print(
            f"  staging: kept={payload['kept']} removed={payload['removed']} "
            f"tmp_removed={payload['removed_tmp_files']}"
        )
        print(
            f"  quarantine: quarantine_deleted_count={payload['quarantine_deleted_count']} "
            f"quarantine_reclaimed_bytes={payload['quarantine_reclaimed_bytes']} "
            f"quarantine_kept_count={payload['quarantine_kept_count']}"
        )
        print(f"  bytes_reclaimed={payload['bytes_reclaimed']}")
    else:
        print(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return 0


def _handle_watch(args: argparse.Namespace) -> int:
    as_json = bool(getattr(args, "as_json", False))
    emitted = 0

    def _emit(item: dict[str, object]) -> None:
        nonlocal emitted
        emitted += 1
        if as_json:
            print(format_watch_item_json(item), flush=True)
        else:
            print(format_watch_item_text(item), flush=True)

    summary = watch_inbox(
        data_dir=getattr(args, "data_dir", None),
        inbox_dir=getattr(args, "inbox_dir", None),
        poll_interval=float(args.poll_interval),
        once=bool(args.once),
        max_files=int(args.max_files),
        stability_delay=float(args.stability_delay),
        clock=getattr(args, "clock", None),
        workbench_url=str(args.workbench_url),
        on_file_processed=_emit,
    )

    if emitted == 0:
        if as_json:
            print(
                json.dumps(
                    {
                        "event": "watch_sweep",
                        "inbox_dir": summary.get("inbox_dir"),
                        "processed_count": 0,
                        "escalations_count": 0,
                        "last_watch_sweep_at": summary.get("last_watch_sweep_at"),
                        "watch_processed_total": summary.get("watch_processed_total", 0),
                        "watch_escalations_total": summary.get("watch_escalations_total", 0),
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ),
                flush=True,
            )
        else:
            print(
                f"[watch] sweep complete: 0 pending files in {summary.get('inbox_dir')} "
                f"(total_processed={summary.get('watch_processed_total', 0)}, "
                f"total_escalations={summary.get('watch_escalations_total', 0)})",
                flush=True,
            )
    return 0


def _handle_ops(command: str, args: argparse.Namespace) -> int:
    data_dir = resolve_data_dir(getattr(args, "data_dir", None))
    _, conn = init_store(data_dir)
    try:
        seed_default_connectors(conn)
        if command == "metrics":
            payload = compute_ops_metrics(conn)
        elif command == "queue":
            payload = compute_ops_queue(conn, wip_limit=int(args.wip_limit))
        else:
            payload = compute_ops_bottlenecks(conn)
    finally:
        conn.close()
    print(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return 0


def _handle_explain(args: argparse.Namespace) -> int:
    if args.sku:
        data_dir = resolve_data_dir(getattr(args, "data_dir", None))
        resolved_dir, conn = init_store(data_dir)
        try:
            trace = explain_sku_lineage(
                conn,
                resolved_dir,
                args.target,
                args.sku,
                run_id=getattr(args, "run_id", None),
            )
        except SkuLineageNotFoundError as exc:
            err = {"error_code": "SKU_NOT_FOUND", "message": str(exc)}
            print(json.dumps(err, sort_keys=True, ensure_ascii=False), file=sys.stderr)
            return 1
        finally:
            conn.close()

        if getattr(args, "as_json", False):
            print(json.dumps(trace, sort_keys=True, ensure_ascii=False))
        else:
            print(format_sku_lineage_text(trace))
        return 0

    print(explain_topic(args.target))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "run":
        return _handle_run(args)
    if args.command == "serve":
        return _handle_serve(args)
    if args.command == "gc":
        return _handle_gc(args)
    if args.command == "watch":
        return _handle_watch(args)
    if args.command in ("metrics", "queue", "bottleneck"):
        return _handle_ops(args.command, args)
    if args.command == "explain":
        return _handle_explain(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
