"""Stdlib unittest suite for M5 HTTP-vs-CLI byte-identical parity across supplier classes A-E."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.config import load_connector_config, seed_default_connectors  # noqa: E402
from onboard.gates import render_deterministic_report  # noqa: E402
from onboard.pipeline import get_run_detail  # noqa: E402
from onboard.server.http_server import OnboardHTTPServer  # noqa: E402
from onboard.store import connect_db, init_store, list_stage_events  # noqa: E402

SUPPLIER_CLASSES: tuple[tuple[str, Path, Path], ...] = (
    (
        "A",
        REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml",
        REPO_ROOT / "fixtures" / "connectors" / "class-a.json",
    ),
    (
        "B",
        REPO_ROOT / "fixtures" / "samples" / "class_b_erp.csv",
        REPO_ROOT / "fixtures" / "connectors" / "class-b.json",
    ),
    (
        "C",
        REPO_ROOT / "fixtures" / "samples" / "class_c_rest_api.json",
        REPO_ROOT / "fixtures" / "connectors" / "class-c.json",
    ),
    (
        "D",
        REPO_ROOT / "fixtures" / "samples" / "class_d_legacy_flat.txt",
        REPO_ROOT / "fixtures" / "connectors" / "class-d.json",
    ),
    (
        "E",
        REPO_ROOT / "fixtures" / "samples" / "class_e_spreadsheet.xlsx",
        REPO_ROOT / "fixtures" / "connectors" / "class-e.json",
    ),
)

GOLDEN_CLASS_D_REPORT = REPO_ROOT / "tests" / "golden" / "class-d-expected.txt"


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _canonicalize_findings(findings: list[dict[str, Any]], gate: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in findings:
        details = item.get("details") or {}
        clean_details = {
            k: v for k, v in details.items() if not str(k).startswith("_")
        }
        normalized.append(
            {
                "gate": str(item.get("gate") or gate),
                "check_id": str(item.get("check_id") or ""),
                "severity": str(item.get("severity") or "WARNING").upper(),
                "category": str(item.get("category") or ""),
                "line_number": item.get("line_number"),
                "sku": item.get("sku"),
                "message": str(item.get("message") or ""),
                "sample_value": (
                    str(item["sample_value"])
                    if item.get("sample_value") is not None
                    else None
                ),
                "is_spc_anomaly": bool(item.get("is_spc_anomaly")),
                "details": clean_details,
            }
        )
    normalized.sort(
        key=lambda f: (
            f["gate"],
            f["check_id"],
            f["line_number"] if f["line_number"] is not None else -1,
            f["sku"] or "",
            f["message"],
        )
    )
    return normalized


def _parse_sse_frames(raw_sse: bytes) -> list[dict[str, Any]]:
    text = raw_sse.decode("utf-8")
    frames: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        frame: dict[str, Any] = {}
        for line in block.splitlines():
            if line.startswith("id: "):
                frame["id"] = int(line[4:].strip())
            elif line.startswith("event: "):
                frame["event"] = line[7:].strip()
            elif line.startswith("data: "):
                frame["data"] = json.loads(line[6:].strip())
        if frame:
            frames.append(frame)
    return frames


class TestHTTPvsCLIParity(unittest.TestCase):
    """Prove byte-identical parity between the thin HTTP/SSE Web App and Python CLI."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.http_data_dir = Path(self._tmp.name) / "HTTP_DATA_DIR"
        self.ui_dir = REPO_ROOT / "ui"
        _, conn = init_store(self.http_data_dir)
        try:
            seed_default_connectors(conn)
        finally:
            conn.close()

        self.srv = OnboardHTTPServer(("127.0.0.1", 0), self.http_data_dir, self.ui_dir)
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _request_json(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        data = None
        headers: dict[str, str] = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _request_bytes(self, path: str) -> tuple[int, bytes]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()

    def _upload_multipart(
        self, filename: str, content: bytes, supplier_id: str
    ) -> tuple[int, dict[str, Any]]:
        boundary = "----AutoPartsParityBoundary9a4c"
        payload = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="supplier_id"\r\n\r\n'
            f"{supplier_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                "POST",
                "/api/uploads",
                body=payload,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Content-Length": str(len(payload)),
                },
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def _run_cli(
        self,
        sample_path: Path,
        connector_path: Path,
        *,
        data_dir: Path,
        run_id: str,
        clock: str,
        output_format: str,
        sheet: str | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        env = os.environ.copy()
        env["PYTHONPATH"] = (
            f"{PIPELINE_DIR}{os.pathsep}{env['PYTHONPATH']}"
            if env.get("PYTHONPATH")
            else str(PIPELINE_DIR)
        )
        env["ONBOARD_LLM_ENABLED"] = "0"
        cmd = [
            sys.executable,
            "-m",
            "onboard",
            "run",
            str(sample_path),
            "--connector",
            str(connector_path),
            "--data-dir",
            str(data_dir),
            "--run-id",
            run_id,
            "--clock",
            clock,
            "--format",
            output_format,
        ]
        if sheet:
            cmd.extend(["--sheet", sheet])
        return subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            check=False,
        )

    def _render_report_from_http_state(
        self,
        *,
        run_detail: dict[str, Any],
        findings_payload: dict[str, Any],
        one_email: dict[str, Any],
        connector_cfg: dict[str, Any],
        input_filename: str,
        input_bytes: int,
    ) -> bytes:
        conn = connect_db(self.srv.db_path)
        try:
            stage_events = list_stage_events(conn, run_detail["run_id"])
            run_row = conn.execute(
                "SELECT mapping_total_headers, mapping_memory_hits FROM pipeline_runs WHERE run_id = ?;",
                (run_detail["run_id"],),
            ).fetchone()
            sku_rows = conn.execute(
                """
                SELECT brand_norm, part_number_norm, sku, qoh, atp, unit_price,
                       core_charge, has_fitment, supersession, payload_json
                FROM staged_skus
                WHERE run_id = ?
                ORDER BY brand_norm ASC, part_number_norm ASC, sku_row_id ASC;
                """,
                (run_detail["run_id"],),
            ).fetchall()
        finally:
            conn.close()

        detected_format = ""
        detected_encoding = ""
        resolved_headers = int(run_row["mapping_total_headers"] or 0)
        gate1_verdict = ""
        gate2_verdict = ""
        for ev in stage_events:
            payload = ev.get("payload") or {}
            if ev.get("stage") == "intake" and ev.get("status") == "completed":
                detected_format = str(payload.get("detected_format") or "")
                detected_encoding = str(payload.get("detected_encoding") or "")
            elif ev.get("stage") == "map" and ev.get("status") == "completed":
                if "resolved_headers" in payload:
                    resolved_headers = int(payload["resolved_headers"])
            elif ev.get("stage") == "gate1" and ev.get("status") == "completed":
                gate1_verdict = str(payload.get("verdict") or "")
            elif ev.get("stage") == "gate2" and ev.get("status") == "completed":
                gate2_verdict = str(payload.get("verdict") or "")

        normalized_rows: list[dict[str, Any]] = []
        for r in sku_rows:
            payload_obj = json.loads(r["payload_json"]) if r["payload_json"] else {}
            normalized_rows.append(
                {
                    "brand_norm": r["brand_norm"],
                    "part_number_norm": r["part_number_norm"],
                    "sku": r["sku"],
                    "qoh": r["qoh"],
                    "atp": r["atp"],
                    "unit_price": r["unit_price"],
                    "core_charge": r["core_charge"],
                    "has_fitment": bool(r["has_fitment"]),
                    "supersession": r["supersession"],
                    "line_number": payload_obj.get("line_number", 0),
                }
            )

        run_summary = {
            "run_id": run_detail["run_id"],
            "supplier_id": run_detail["supplier_id"],
            "connector_id": run_detail["connector_id"],
            "supplier_class": str(connector_cfg.get("supplier_class") or ""),
            "config_version": run_detail["config_version"],
            "input_filename": input_filename,
            "input_sha256": run_detail["input_sha256"],
            "input_bytes": input_bytes,
            "detected_format": detected_format,
            "detected_encoding": detected_encoding,
            "evaluated_at": run_detail["started_at"],
            "verdict": run_detail["verdict"],
            "status": run_detail["status"],
            "total_headers": int(run_row["mapping_total_headers"] or 0),
            "resolved_headers": resolved_headers,
            "mapping_memory_hits": int(run_row["mapping_memory_hits"] or 0),
            "llm_calls": run_detail["llm_calls"],
            "unseen_headers": 0,
        }
        gate1_result = {
            "verdict": gate1_verdict,
            "critical_count": run_detail["gate1_critical"],
            "warning_count": run_detail["gate1_warnings"],
            "spc_anomaly_count": run_detail["spc_anomaly_count"],
            "findings": findings_payload["gate1_findings"],
        }
        gate2_result = {
            "verdict": gate2_verdict,
            "critical_count": run_detail["gate2_critical"],
            "warning_count": run_detail["gate2_warnings"],
            "aces_pies_coverage": findings_payload["aces_pies_coverage"],
            "findings": findings_payload["gate2_findings"],
        }
        return render_deterministic_report(
            run_summary,
            stage_events,
            gate1_result,
            gate2_result,
            normalized_rows,
            one_email,
        ).encode("utf-8")

    def test_all_five_supplier_classes_http_vs_cli_parity(self) -> None:
        for supplier_class, sample_path, connector_path in SUPPLIER_CLASSES:
            with self.subTest(supplier_class=supplier_class):
                cfg = load_connector_config(connector_path)
                supplier_id = str(cfg["supplier_id"])
                connector_id = str(cfg["connector_id"])
                raw_bytes = sample_path.read_bytes()
                expected_sha = hashlib.sha256(raw_bytes).hexdigest()

                # 1) Multipart upload
                up_status, up_body = self._upload_multipart(
                    sample_path.name, raw_bytes, supplier_id
                )
                self.assertEqual(up_status, 201, up_body)
                self.assertEqual(up_body["blob_sha256"], expected_sha)

                run_req: dict[str, Any] = {
                    "supplier_id": supplier_id,
                    "connector_id": connector_id,
                    "blob_sha256": expected_sha,
                    "filename": sample_path.name,
                }

                # Class E multi-sheet contract: omitting selected_sheet -> HTTP 422
                selected_sheet: str | None = None
                if supplier_class == "E":
                    err_status, err_body = self._request_json("POST", "/api/runs", run_req)
                    self.assertEqual(err_status, 422, err_body)
                    self.assertEqual(err_body["error_code"], "SHEET_SELECTION_REQUIRED")
                    selected_sheet = str(cfg["intake"]["sheet_name"])
                    run_req["selected_sheet"] = selected_sheet

                # 2) Start run via HTTP POST /api/runs
                run_status, run_body = self._request_json("POST", "/api/runs", run_req)
                self.assertEqual(run_status, 202, run_body)
                self.assertNotEqual(run_body["status"], "AWAITING_MAPPING_CONFIRMATION")
                self.assertEqual(run_body["unseen_headers"], [])
                run_id = str(run_body["run_id"])

                # 3) Fetch run detail, findings, one-email, SSE events, receipt
                det_status, http_detail = self._request_json("GET", f"/api/runs/{run_id}")
                self.assertEqual(det_status, 200, http_detail)
                self.assertEqual(http_detail["llm_calls"], 0)
                http_clock = str(http_detail["started_at"])

                f_status, http_findings = self._request_json(
                    "GET", f"/api/runs/{run_id}/findings"
                )
                self.assertEqual(f_status, 200, http_findings)

                e_status, http_email = self._request_json(
                    "GET", f"/api/runs/{run_id}/one-email"
                )
                self.assertEqual(e_status, 200, http_email)

                ev_status, raw_sse = self._request_bytes(f"/api/runs/{run_id}/events")
                self.assertEqual(ev_status, 200)
                sse_frames = _parse_sse_frames(raw_sse)
                self.assertGreaterEqual(len(sse_frames), 10)
                seq_nums = [int(f["data"]["seq_num"]) for f in sse_frames]
                self.assertEqual(seq_nums, sorted(seq_nums))
                self.assertEqual(len(seq_nums), len(set(seq_nums)))

                r_status, http_receipt = self._request_json(
                    "GET", f"/api/runs/{run_id}/receipt"
                )
                self.assertEqual(r_status, 200, http_receipt)
                self.assertEqual(http_receipt["run_id"], run_id)
                self.assertEqual(http_receipt["supplier_id"], supplier_id)
                self.assertEqual(http_receipt["input_sha256"], expected_sha)
                self.assertEqual(http_receipt["config_version"], cfg["config_version"])

                # 4) Run CLI subprocesses in isolated temp DATA_DIRs
                cli_json_dir = Path(self._tmp.name) / f"CLI_JSON_{supplier_class}"
                cli_text_dir = Path(self._tmp.name) / f"CLI_TEXT_{supplier_class}"

                proc_json = self._run_cli(
                    sample_path,
                    connector_path,
                    data_dir=cli_json_dir,
                    run_id=run_id,
                    clock=http_clock,
                    output_format="json",
                    sheet=selected_sheet,
                )
                expected_exit = 1 if http_detail["verdict"] == "BLOCK" else 0
                self.assertEqual(
                    proc_json.returncode,
                    expected_exit,
                    proc_json.stderr.decode("utf-8", errors="replace"),
                )
                cli_json = json.loads(proc_json.stdout.decode("utf-8"))

                proc_text = self._run_cli(
                    sample_path,
                    connector_path,
                    data_dir=cli_text_dir,
                    run_id=run_id,
                    clock=http_clock,
                    output_format="text",
                    sheet=selected_sheet,
                )
                self.assertEqual(
                    proc_text.returncode,
                    expected_exit,
                    proc_text.stderr.decode("utf-8", errors="replace"),
                )
                cli_report_bytes = proc_text.stdout

                # 5) Assert byte-identical parity on run summary, findings, one-email, and report
                cli_conn = connect_db(cli_json_dir / "onboard.db")
                try:
                    cli_detail = get_run_detail(cli_conn, run_id)
                finally:
                    cli_conn.close()

                for field in (
                    "run_id",
                    "supplier_id",
                    "connector_id",
                    "config_version",
                    "input_sha256",
                    "status",
                    "verdict",
                    "gate1_critical",
                    "gate1_warnings",
                    "gate2_critical",
                    "gate2_warnings",
                    "fitment_coverage_pct",
                    "spc_anomaly_count",
                    "mapping_memory_hit_rate",
                    "llm_calls",
                ):
                    self.assertEqual(
                        http_detail[field],
                        cli_detail[field],
                        f"Class {supplier_class} mismatch on {field}",
                    )

                self.assertEqual(cli_json["run_id"], http_detail["run_id"])
                self.assertEqual(cli_json["verdict"], http_detail["verdict"])
                self.assertEqual(cli_json["status"], http_detail["status"])
                self.assertEqual(cli_json["input_sha256"], http_detail["input_sha256"])

                # Gate 1 findings, Gate 2 findings, SPC anomaly badges, ACES/PIES coverage
                self.assertEqual(
                    _canonical_json(
                        _canonicalize_findings(http_findings["gate1_findings"], "gate1")
                    ),
                    _canonical_json(
                        _canonicalize_findings(cli_json["gate1"]["findings"], "gate1")
                    ),
                )
                self.assertEqual(
                    _canonical_json(
                        _canonicalize_findings(http_findings["gate2_findings"], "gate2")
                    ),
                    _canonical_json(
                        _canonicalize_findings(cli_json["gate2"]["findings"], "gate2")
                    ),
                )
                self.assertEqual(
                    _canonical_json(http_findings["spc_anomaly_badges"]),
                    _canonical_json(cli_json["gate1"]["spc_anomalies"]),
                )
                self.assertEqual(
                    _canonical_json(http_findings["aces_pies_coverage"]),
                    _canonical_json(cli_json["gate2"]["aces_pies_coverage"]),
                )

                # One-Email parity
                for email_key in (
                    "subject",
                    "body_text",
                    "gate1_defect_count",
                    "gate2_defect_count",
                ):
                    self.assertEqual(
                        http_email[email_key],
                        cli_json["one_email"][email_key],
                        f"Class {supplier_class} one_email mismatch on {email_key}",
                    )

                # Deterministic plain-text report byte-for-byte parity
                http_report_bytes = self._render_report_from_http_state(
                    run_detail=http_detail,
                    findings_payload=http_findings,
                    one_email=http_email,
                    connector_cfg=cfg,
                    input_filename=sample_path.name,
                    input_bytes=len(raw_bytes),
                )
                self.assertEqual(http_report_bytes, cli_report_bytes)

    def test_class_a_frozen_clock_cli_determinism(self) -> None:
        _, sample_a, conn_a = SUPPLIER_CLASSES[0]
        dir1 = Path(self._tmp.name) / "DET_1"
        dir2 = Path(self._tmp.name) / "DET_2"
        p1 = self._run_cli(
            sample_a,
            conn_a,
            data_dir=dir1,
            run_id="run-det-class-a",
            clock="2026-12-10T12:00:00Z",
            output_format="text",
        )
        p2 = self._run_cli(
            sample_a,
            conn_a,
            data_dir=dir2,
            run_id="run-det-class-a",
            clock="2026-12-10T12:00:00Z",
            output_format="text",
        )
        self.assertEqual(p1.returncode, 0)
        self.assertEqual(p2.returncode, 0)
        self.assertEqual(p1.stdout, p2.stdout)

    def test_class_d_cli_matches_golden_report(self) -> None:
        _, sample_d, conn_d = SUPPLIER_CLASSES[3]
        cli_dir = Path(self._tmp.name) / "GOLDEN_D"
        proc = self._run_cli(
            sample_d,
            conn_d,
            data_dir=cli_dir,
            run_id="run-conn_class_d_legacy_flat-2022eff73131",
            clock="2026-12-10T12:00:00Z",
            output_format="text",
        )
        self.assertEqual(proc.returncode, 1)
        expected_bytes = GOLDEN_CLASS_D_REPORT.read_bytes()
        self.assertEqual(proc.stdout, expected_bytes)


if __name__ == "__main__":
    unittest.main()
