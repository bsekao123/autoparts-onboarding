"""Stdlib CLI entrypoint for the AutoParts.com supplier onboarding pipeline."""

import argparse
import json
import sys
from typing import Sequence

from onboard import PIPELINE_STAGES, __version__
from onboard.store.db import gc_staging, resolve_data_dir


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="onboard",
        description="AutoParts.com supplier onboarding pipeline CLI (M0 scaffold).",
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

    run_p = subparsers.add_parser("run", help="Run the 6-stage deterministic pipeline on a feed.")
    run_p.add_argument("input_path", nargs="?", help="Path to supplier feed file.")
    run_p.add_argument("--connector", help="Path to declarative connector YAML.")

    subparsers.add_parser("metrics", help="Display onboarding KPIs and mapping_memory hit rate.")
    subparsers.add_parser("queue", help="Display supplier WIP queue and stage limits.")
    subparsers.add_parser("bottleneck", help="Rank active cohort bottlenecks by volume * wait_time.")

    gc_p = subparsers.add_parser("gc", help="Prune old staging artifacts while keeping recent runs.")
    gc_p.add_argument("--keep-last", type=int, default=5, help="Number of recent runs to retain.")
    gc_p.add_argument("--data-dir", default=None, help="Optional DATA_DIR override.")

    explain_p = subparsers.add_parser("explain", help="Explain a gate check, ADR, or domain rule.")
    explain_p.add_argument("topic", nargs="?", default="overview", help="Topic or check ID to explain.")

    return parser


def _handle_stub(command: str, args: argparse.Namespace) -> int:
    stages = " -> ".join(PIPELINE_STAGES)
    print(f"[onboard {__version__}] M0 stub for '{command}' (stages: {stages}).")
    if command == "run" and getattr(args, "input_path", None):
        print(f"Target input: {args.input_path} (execution implemented in M1/M2).")
    elif command == "serve":
        print(f"Server target: http://{args.host}:{args.port} (HTTP/SSE implemented in M3).")
    elif command == "gc":
        print(f"Retention policy: --keep-last {args.keep_last} (storage GC implemented in M1).")
    elif command == "explain":
        print(f"Requested topic: {args.topic} (domain explainers implemented in M4).")
    return 0


def _handle_gc(args: argparse.Namespace) -> int:
    data_dir = resolve_data_dir(getattr(args, "data_dir", None))
    summary = gc_staging(data_dir, keep_last=int(args.keep_last))
    payload = {"data_dir": str(data_dir), **summary}
    print(json.dumps(payload, sort_keys=True, ensure_ascii=False))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    if args.command == "gc":
        return _handle_gc(args)

    return _handle_stub(args.command, args)


if __name__ == "__main__":
    raise SystemExit(main())
