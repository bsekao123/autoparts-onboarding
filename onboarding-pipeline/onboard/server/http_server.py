"""100% stdlib ThreadingHTTPServer for the AutoParts.com Onboarding Web UI & REST/SSE API."""

from __future__ import annotations

import json
import mimetypes
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from onboard.config import (
    get_connector_from_db,
    list_connectors_from_db,
    seed_default_connectors,
)
from onboard.intake import SheetSelectionRequiredError, sniff_file
from onboard.metrics import (
    SkuLineageNotFoundError,
    compute_ops_bottlenecks,
    compute_ops_metrics,
    compute_ops_overview,
    compute_ops_queue,
    explain_sku_lineage,
)
from onboard.pipeline import (
    PipelineConflictError,
    PipelineValidationError,
    RunNotFoundError,
    confirm_run_mappings,
    get_run_detail,
    get_run_events,
    get_run_findings_payload,
    get_run_one_email_payload,
    get_run_receipt_payload,
    hold_run,
    publish_run,
    rollback_snapshot,
    run_pipeline,
)
from onboard.server.multipart import (
    MultipartParseError,
    parse_and_store_upload,
    parse_multipart_form,
)
from onboard.server.sse import build_run_sse_frames
from onboard.store import (
    SinkError,
    SinkGateError,
    SnapshotNotFoundError,
    UploadSizeLimitError,
    connect_db,
    gc_staging,
    get_blob_path,
    init_store,
    resolve_data_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_UI_DIR = REPO_ROOT / "ui"

_CLOUD_SYNC_TOKENS: tuple[str, ...] = (
    "onedrive",
    "google drive",
    "googledrive",
    "my drive",
    "dropbox",
    "icloud",
    "cloudstorage",
    "box sync",
)

_SUPPORTED_FORMATS: frozenset[str] = frozenset(
    {"xml", "csv", "tsv", "flat_file", "xlsx", "json"}
)

_CLASS_E_TEMPLATE_CSV = (
    "brand,part_number,qoh,atp,unit_price,core_charge,description,aces_fitment_id,pies_brand_id,supersession,interchange_part,feed_timestamp\n"
    "BOSCH,SPK4410,25,23,12.40,0.00,Iridium Spark Plug,ACES-100421,AAIA-BOSC,,,2026-12-10T12:00:00Z\n"
    "BREMBO,ROT3041,15,13,74.95,0.00,Vented Front Brake Rotor,ACES-204118,AAIA-BREM,,,2026-12-10T12:00:00Z\n"
)

_RE_RUN_ITEM = re.compile(r"^/api/runs/([^/]+)$")
_RE_RUN_EVENTS = re.compile(r"^/api/runs/([^/]+)/events$")
_RE_RUN_CONFIRM = re.compile(r"^/api/runs/([^/]+)/mappings/confirm$")
_RE_RUN_FINDINGS = re.compile(r"^/api/runs/([^/]+)/findings$")
_RE_RUN_ONE_EMAIL = re.compile(r"^/api/runs/([^/]+)/one-email$")
_RE_RUN_QUARANTINE = re.compile(r"^/api/runs/([^/]+)/quarantine\.csv$")
_RE_RUN_PUBLISH = re.compile(r"^/api/runs/([^/]+)/publish$")
_RE_RUN_HOLD = re.compile(r"^/api/runs/([^/]+)/hold$")
_RE_RUN_RECEIPT = re.compile(r"^/api/runs/([^/]+)/receipt$")
_RE_SNAP_ROLLBACK = re.compile(r"^/api/snapshots/([^/]+)/rollback$")
_RE_EXPLAIN_SKU = re.compile(r"^/api/explain/([^/]+)/([^/]+)$")


def _parse_optional_bool(raw: Any, field_name: str) -> bool | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if not low:
            return None
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise PipelineValidationError(f"Field '{field_name}' must be 'true' or 'false'.")


def _is_data_dir_isolated(data_dir: Path) -> bool:
    low = str(data_dir.resolve()).lower()
    return not any(tok in low for tok in _CLOUD_SYNC_TOKENS)


class OnboardHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying resolved data_dir and ui_dir."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        data_dir: Path,
        ui_dir: Path,
    ) -> None:
        self.data_dir = data_dir
        self.db_path = data_dir / "onboard.db"
        self.ui_dir = ui_dir
        super().__init__(server_address, OnboardRequestHandler)


class OnboardRequestHandler(BaseHTTPRequestHandler):
    """HTTP/SSE request handler backed directly by the Python pipeline engine."""

    server: OnboardHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status_code: int, payload: Any) -> None:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(
        self,
        status_code: int,
        error_code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "error_code": error_code,
            "message": message,
        }
        if details is not None:
            payload["details"] = details
        self._send_json(status_code, payload)

    def _read_json_body(self) -> dict[str, Any]:
        raw_cl = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_cl)
        except ValueError as exc:
            raise PipelineValidationError("Invalid Content-Length header.") from exc
        if length <= 0:
            raise PipelineValidationError("Request body must be non-empty JSON.")
        if length > 10 * 1024 * 1024:
            raise PipelineValidationError("JSON body exceeds 10 MB limit.")
        raw_bytes = self.rfile.read(length)
        try:
            parsed = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PipelineValidationError(f"Invalid JSON payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise PipelineValidationError("JSON payload must be an object.")
        return parsed

    def _serve_static(self, rel_path: str) -> None:
        ui_root = self.server.ui_dir.resolve()
        if not ui_root.is_dir():
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "UI directory not found.")
            return
        clean = rel_path.lstrip("/") or "index.html"
        target = (ui_root / clean).resolve()
        try:
            target.relative_to(ui_root)
        except ValueError:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Invalid static path.")
            return
        if not target.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Asset not found: {rel_path}")
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        if path == "/api/health":
            conn = connect_db(self.server.db_path)
            try:
                mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
                ver_row = conn.execute("PRAGMA user_version;").fetchone()
                journal_mode = str(mode_row[0]).lower() if mode_row else "unknown"
                user_version = int(ver_row[0]) if ver_row else 0
            finally:
                conn.close()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "sqlite_journal_mode": journal_mode,
                    "schema_user_version": user_version,
                    "data_dir_isolated": _is_data_dir_isolated(self.server.data_dir),
                    "llm_enabled": bool(os.environ.get("ONBOARD_LLM_ENABLED", "").strip() == "1"),
                },
            )
            return

        if path == "/api/templates/class-e":
            data = _CLASS_E_TEMPLATE_CSV.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                'attachment; filename="autoparts-class-e-template.csv"',
            )
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/connectors":
            conn = connect_db(self.server.db_path)
            try:
                self._send_json(HTTPStatus.OK, {"connectors": list_connectors_from_db(conn)})
            finally:
                conn.close()
            return

        if path == "/api/ops":
            wip_limit = 10
            if "wip_limit" in query and query["wip_limit"]:
                try:
                    wip_limit = max(1, int(query["wip_limit"][0]))
                except ValueError:
                    wip_limit = 10
            conn = connect_db(self.server.db_path)
            try:
                self._send_json(
                    HTTPStatus.OK,
                    compute_ops_overview(conn, self.server.data_dir, wip_limit=wip_limit),
                )
            finally:
                conn.close()
            return

        if path == "/api/ops/metrics":
            conn = connect_db(self.server.db_path)
            try:
                self._send_json(HTTPStatus.OK, compute_ops_metrics(conn))
            finally:
                conn.close()
            return

        if path == "/api/ops/queue":
            wip_limit = 10
            if "wip_limit" in query and query["wip_limit"]:
                try:
                    wip_limit = max(1, int(query["wip_limit"][0]))
                except ValueError:
                    wip_limit = 10
            conn = connect_db(self.server.db_path)
            try:
                self._send_json(HTTPStatus.OK, compute_ops_queue(conn, wip_limit=wip_limit))
            finally:
                conn.close()
            return

        if path == "/api/ops/bottlenecks":
            conn = connect_db(self.server.db_path)
            try:
                self._send_json(HTTPStatus.OK, compute_ops_bottlenecks(conn))
            finally:
                conn.close()
            return

        m_explain = _RE_EXPLAIN_SKU.match(path)
        if m_explain:
            supplier_id = m_explain.group(1)
            sku_query = m_explain.group(2)
            run_id = query["run_id"][0] if "run_id" in query and query["run_id"] else None
            conn = connect_db(self.server.db_path)
            try:
                trace = explain_sku_lineage(
                    conn,
                    self.server.data_dir,
                    supplier_id,
                    sku_query,
                    run_id=run_id,
                )
                self._send_json(HTTPStatus.OK, trace)
            except SkuLineageNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "SKU_NOT_FOUND", str(exc))
            finally:
                conn.close()
            return

        m_events = _RE_RUN_EVENTS.match(path)
        if m_events:
            run_id = m_events.group(1)
            conn = connect_db(self.server.db_path)
            try:
                detail = get_run_detail(conn, run_id)
                events = get_run_events(conn, run_id)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
                return
            finally:
                conn.close()

            frames = build_run_sse_frames(detail, events)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            for frame in frames:
                self.wfile.write(frame)
            self.wfile.flush()
            return

        m_findings = _RE_RUN_FINDINGS.match(path)
        if m_findings:
            run_id = m_findings.group(1)
            conn = connect_db(self.server.db_path)
            try:
                payload = get_run_findings_payload(conn, self.server.data_dir, run_id)
                self._send_json(HTTPStatus.OK, payload)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            finally:
                conn.close()
            return

        m_email = _RE_RUN_ONE_EMAIL.match(path)
        if m_email:
            run_id = m_email.group(1)
            conn = connect_db(self.server.db_path)
            try:
                payload = get_run_one_email_payload(conn, self.server.data_dir, run_id)
                self._send_json(HTTPStatus.OK, payload)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            finally:
                conn.close()
            return

        m_quarantine = _RE_RUN_QUARANTINE.match(path)
        if m_quarantine:
            run_id = m_quarantine.group(1)
            conn = connect_db(self.server.db_path)
            try:
                get_run_detail(conn, run_id, data_dir=self.server.data_dir)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
                return
            finally:
                conn.close()

            q_root = (self.server.data_dir / "quarantine").resolve()
            q_file = (q_root / f"{run_id}_rejected_rows.csv").resolve()
            try:
                q_file.relative_to(q_root)
            except ValueError:
                self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Invalid run_id.")
                return
            if not q_file.is_file():
                self._send_error_json(
                    HTTPStatus.NOT_FOUND,
                    "QUARANTINE_NOT_FOUND",
                    f"No quarantined rows CSV exists for run: {run_id}",
                )
                return
            csv_bytes = q_file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{run_id}_rejected_rows.csv"',
            )
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        m_receipt = _RE_RUN_RECEIPT.match(path)
        if m_receipt:
            run_id = m_receipt.group(1)
            conn = connect_db(self.server.db_path)
            try:
                payload = get_run_receipt_payload(conn, run_id)
                self._send_json(HTTPStatus.OK, payload)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            finally:
                conn.close()
            return

        m_run = _RE_RUN_ITEM.match(path)
        if m_run:
            run_id = m_run.group(1)
            conn = connect_db(self.server.db_path)
            try:
                payload = get_run_detail(conn, run_id, data_dir=self.server.data_dir)
                self._send_json(HTTPStatus.OK, payload)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            finally:
                conn.close()
            return

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Unknown endpoint: {path}")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/ops/gc":
            raw_cl = (self.headers.get("Content-Length") or "0").strip()
            keep_last = 5
            retention_hours: float | None = None
            dry_run = False
            if raw_cl and raw_cl != "0":
                try:
                    body = self._read_json_body()
                except PipelineValidationError as exc:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                    return
                raw_kl = body.get("keep_last")
                if raw_kl is None and "keep_runs" in body:
                    raw_kl = body.get("keep_runs")
                if raw_kl is not None:
                    if isinstance(raw_kl, bool) or not isinstance(raw_kl, int) or raw_kl < 0:
                        self._send_error_json(
                            HTTPStatus.BAD_REQUEST,
                            "INVALID_REQUEST",
                            "keep_last must be a non-negative integer.",
                        )
                        return
                    keep_last = raw_kl
                if "retention_hours" in body and body["retention_hours"] is not None:
                    raw_rh = body["retention_hours"]
                    if isinstance(raw_rh, bool) or not isinstance(raw_rh, (int, float)) or float(raw_rh) < 0.0:
                        self._send_error_json(
                            HTTPStatus.BAD_REQUEST,
                            "INVALID_REQUEST",
                            "retention_hours must be a non-negative number.",
                        )
                        return
                    retention_hours = float(raw_rh)
                if "dry_run" in body and body["dry_run"] is not None:
                    if not isinstance(body["dry_run"], bool):
                        self._send_error_json(
                            HTTPStatus.BAD_REQUEST,
                            "INVALID_REQUEST",
                            "dry_run must be a boolean.",
                        )
                        return
                    dry_run = bool(body["dry_run"])

            summary = gc_staging(
                self.server.data_dir,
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
            self._send_json(
                HTTPStatus.OK,
                {
                    "data_dir": str(self.server.data_dir),
                    "keep_last": keep_last,
                    "retention_hours": summary.get("retention_hours"),
                    "dry_run": dry_run,
                    "kept": len(kept_runs),
                    "removed": len(removed_runs),
                    "removed_paths": [
                        str(self.server.data_dir / "staging" / run_name)
                        for run_name in removed_runs
                    ],
                    "kept_runs": kept_runs,
                    "removed_runs": removed_runs,
                    "removed_tmp_files": int(summary.get("removed_tmp_files", 0)),
                    "quarantine_deleted_count": int(summary.get("quarantine_deleted_count", 0)),
                    "quarantine_reclaimed_bytes": int(summary.get("quarantine_reclaimed_bytes", 0)),
                    "quarantine_kept_count": int(summary.get("quarantine_kept_count", 0)),
                    "bytes_reclaimed": int(summary.get("bytes_reclaimed", 0)),
                    "wal_checkpoint": wal_checkpoint,
                    "gc_sweep": summary.get("gc_sweep"),
                },
            )
            return

        if path == "/api/uploads":
            try:
                upload_res = parse_and_store_upload(
                    self.rfile,
                    self.headers,
                    self.server.data_dir,
                )
            except UploadSizeLimitError as exc:
                self._send_error_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    "PAYLOAD_TOO_LARGE",
                    str(exc),
                )
                return
            except MultipartParseError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_UPLOAD", str(exc))
                return

            sniff = sniff_file(upload_res.blob.path, filename=upload_res.filename)
            if sniff.detected_format not in _SUPPORTED_FORMATS:
                self._send_error_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    "UNSUPPORTED_MEDIA_TYPE",
                    f"Unsupported feed format: {sniff.detected_format!r}",
                )
                return

            self._send_json(
                HTTPStatus.CREATED,
                {
                    "blob_sha256": upload_res.blob.sha256,
                    "filename": upload_res.filename,
                    "byte_size": upload_res.blob.byte_size,
                    "deduplicated": upload_res.blob.deduplicated,
                    "detected_format": sniff.detected_format,
                    "detected_encoding": sniff.detected_encoding,
                    "sheets": list(sniff.sheets),
                    "requires_sheet_selection": sniff.requires_sheet_selection,
                },
            )
            return

        if path == "/api/runs":
            ctype = (self.headers.get("Content-Type") or "").lower()
            try:
                if "multipart/form-data" in ctype:
                    mp = parse_multipart_form(
                        self.rfile,
                        self.headers,
                        self.server.data_dir,
                    )
                    body: dict[str, Any] = dict(mp.fields)
                    if mp.blob is not None:
                        body.setdefault("blob_sha256", mp.blob.sha256)
                        if mp.filename:
                            body.setdefault("filename", mp.filename)
                    if isinstance(body.get("confirmed_mappings"), str) and body["confirmed_mappings"]:
                        try:
                            body["confirmed_mappings"] = json.loads(body["confirmed_mappings"])
                        except json.JSONDecodeError as exc:
                            raise PipelineValidationError(
                                f"Invalid confirmed_mappings JSON: {exc}"
                            ) from exc
                elif "application/x-www-form-urlencoded" in ctype:
                    raw_cl = int(self.headers.get("Content-Length") or "0")
                    raw_qs = self.rfile.read(raw_cl).decode("utf-8", errors="replace")
                    body = {k: vals[0] for k, vals in parse_qs(raw_qs).items() if vals}
                else:
                    body = self._read_json_body()
                quarantine_override = _parse_optional_bool(
                    body.get("quarantine_invalid_rows"),
                    "quarantine_invalid_rows",
                )
            except UploadSizeLimitError as exc:
                self._send_error_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    "PAYLOAD_TOO_LARGE",
                    str(exc),
                )
                return
            except (PipelineValidationError, MultipartParseError, ValueError) as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return

            for req_key in ("supplier_id", "connector_id", "blob_sha256", "filename"):
                if not str(body.get(req_key) or "").strip():
                    self._send_error_json(
                        HTTPStatus.BAD_REQUEST,
                        "MISSING_FIELD",
                        f"Missing required field: {req_key}",
                    )
                    return

            supplier_id = str(body["supplier_id"]).strip()
            connector_id = str(body["connector_id"]).strip()
            blob_sha256 = str(body["blob_sha256"]).strip().lower()
            filename = str(body["filename"]).strip()
            selected_sheet = body.get("selected_sheet") or None
            confirmed_mappings = body.get("confirmed_mappings")
            actor = str(body.get("actor") or "operator").strip() or "operator"

            blob_path = get_blob_path(self.server.data_dir, blob_sha256)
            if not blob_path.is_file():
                self._send_error_json(
                    HTTPStatus.NOT_FOUND,
                    "BLOB_NOT_FOUND",
                    f"Blob not found: {blob_sha256}",
                )
                return

            if not (isinstance(selected_sheet, str) and selected_sheet.strip()):
                upload_sniff = sniff_file(blob_path, filename=filename)
                if upload_sniff.requires_sheet_selection:
                    self._send_error_json(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        "SHEET_SELECTION_REQUIRED",
                        f"Workbook has multiple sheets ({', '.join(upload_sniff.sheets)}); explicit selected_sheet is required.",
                        details={"sheets": list(upload_sniff.sheets)},
                    )
                    return

            conn = connect_db(self.server.db_path)
            try:
                connector_cfg = get_connector_from_db(conn, connector_id)
                if connector_cfg is None:
                    self._send_error_json(
                        HTTPStatus.NOT_FOUND,
                        "CONNECTOR_NOT_FOUND",
                        f"Connector not found: {connector_id}",
                    )
                    return

                connector_cfg = dict(connector_cfg)
                connector_cfg["supplier_id"] = supplier_id

                res = run_pipeline(
                    conn,
                    self.server.data_dir,
                    connector_config=connector_cfg,
                    blob_sha256=blob_sha256,
                    filename=filename,
                    selected_sheet=selected_sheet,
                    confirmed_mappings=confirmed_mappings,
                    actor=actor,
                    quarantine_invalid_rows=quarantine_override,
                )
            except SheetSelectionRequiredError as exc:
                self._send_error_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    "SHEET_SELECTION_REQUIRED",
                    str(exc),
                    details={"sheets": list(exc.sheets)},
                )
                return
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return
            except PipelineConflictError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, "CONFLICT", str(exc))
                return
            finally:
                conn.close()

            self._send_json(
                HTTPStatus.ACCEPTED,
                {
                    "run_id": res["run_id"],
                    "status": res["status"],
                    "events_url": f"/api/runs/{res['run_id']}/events",
                    "unseen_headers": res.get("unseen_headers", []),
                    "verdict": res.get("verdict"),
                    "auto_mapped_count": int(res.get("auto_mapped_count") or 0),
                    "quarantined_count": int(res.get("quarantined_count") or 0),
                    "quarantine_available": bool(res.get("quarantine_available")),
                },
            )
            return

        m_confirm = _RE_RUN_CONFIRM.match(path)
        if m_confirm:
            run_id = m_confirm.group(1)
            try:
                body = self._read_json_body()
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return

            approved_by = str(body.get("approved_by") or "")
            mappings = body.get("mappings")
            save_to_memory = bool(body.get("save_to_memory", True))
            if not isinstance(mappings, dict):
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST,
                    "INVALID_REQUEST",
                    "mappings must be an object mapping raw_header -> canonical_field.",
                )
                return

            conn = connect_db(self.server.db_path)
            try:
                res = confirm_run_mappings(
                    conn,
                    self.server.data_dir,
                    run_id,
                    approved_by=approved_by,
                    mappings=mappings,
                    save_to_memory=save_to_memory,
                )
                self._send_json(HTTPStatus.OK, res)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            except PipelineConflictError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, "INVALID_STATE", str(exc))
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
            finally:
                conn.close()
            return

        m_publish = _RE_RUN_PUBLISH.match(path)
        if m_publish:
            run_id = m_publish.group(1)
            try:
                body = self._read_json_body()
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return

            idempotency_key = str(body.get("idempotency_key") or "")
            approved_by = str(body.get("approved_by") or "")

            conn = connect_db(self.server.db_path)
            try:
                receipt = publish_run(
                    conn,
                    self.server.data_dir,
                    run_id,
                    idempotency_key=idempotency_key,
                    approved_by=approved_by,
                )
                self._send_json(HTTPStatus.OK, receipt)
            except (RunNotFoundError, SnapshotNotFoundError) as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", str(exc))
            except SinkGateError as exc:
                self._send_error_json(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    "TWO_KEY_SAFETY_VIOLATION",
                    str(exc),
                )
            except PipelineConflictError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, "CONFLICT", str(exc))
            except (PipelineValidationError, SinkError) as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
            finally:
                conn.close()
            return

        m_hold = _RE_RUN_HOLD.match(path)
        if m_hold:
            run_id = m_hold.group(1)
            try:
                body = self._read_json_body()
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return

            approved_by = str(body.get("approved_by") or "")
            reason = str(body.get("reason") or "")

            conn = connect_db(self.server.db_path)
            try:
                res = hold_run(
                    conn,
                    self.server.data_dir,
                    run_id,
                    approved_by=approved_by,
                    reason=reason,
                )
                self._send_json(HTTPStatus.OK, res)
            except RunNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "RUN_NOT_FOUND", str(exc))
            except PipelineConflictError as exc:
                self._send_error_json(HTTPStatus.CONFLICT, "CONFLICT", str(exc))
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
            finally:
                conn.close()
            return

        m_rb = _RE_SNAP_ROLLBACK.match(path)
        if m_rb:
            snapshot_id = m_rb.group(1)
            try:
                body = self._read_json_body()
            except PipelineValidationError as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
                return

            approved_by = str(body.get("approved_by") or "")
            reason = str(body.get("reason") or "")

            conn = connect_db(self.server.db_path)
            try:
                res = rollback_snapshot(
                    conn,
                    self.server.data_dir,
                    snapshot_id,
                    approved_by=approved_by,
                    reason=reason,
                )
                self._send_json(HTTPStatus.OK, res)
            except SnapshotNotFoundError as exc:
                self._send_error_json(HTTPStatus.NOT_FOUND, "SNAPSHOT_NOT_FOUND", str(exc))
            except (SinkGateError, SinkError, PipelineValidationError) as exc:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST", str(exc))
            finally:
                conn.close()
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Unknown endpoint: {path}")


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    data_dir: Path | str | None = None,
    ui_dir: Path | str | None = None,
) -> OnboardHTTPServer:
    """Initialize onboard.db, seed default connectors, and return configured server."""
    resolved_data = resolve_data_dir(data_dir)
    _, conn = init_store(resolved_data)
    try:
        seed_default_connectors(conn)
    finally:
        conn.close()

    resolved_ui = Path(ui_dir) if ui_dir is not None else DEFAULT_UI_DIR
    return OnboardHTTPServer((host, int(port)), resolved_data, resolved_ui)


def run_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    data_dir: Path | str | None = None,
    ui_dir: Path | str | None = None,
) -> None:
    """Start the blocking ThreadingHTTPServer."""
    srv = create_server(host, port, data_dir=data_dir, ui_dir=ui_dir)
    actual_host, actual_port = srv.server_address[:2]
    print(f"AutoParts.com Onboarding Server listening on http://{actual_host}:{actual_port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
