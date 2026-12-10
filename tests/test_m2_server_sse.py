"""Stdlib unittest suite for M2 HTTP/SSE server endpoints and wire contracts."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.server import create_server  # noqa: E402
from onboard.store import connect_db, upsert_connector, upsert_supplier  # noqa: E402

CLASS_A_XML = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
HOSTILE_06_XLSX = REPO_ROOT / "fixtures" / "hostile" / "06_multisheet_workbook.xlsx"


class TestM2ServerSSE(unittest.TestCase):
    """Verify ThreadingHTTPServer REST endpoints, upload bounds, SSE frames, and Two-Key lifecycle."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "DATA_DIR"
        self.srv = create_server("127.0.0.1", 0, data_dir=self.data_dir)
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
        self,
        method: str,
        path: str,
        body: dict | None = None,
    ) -> tuple[int, dict]:
        data = None
        headers = {}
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
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _upload_multipart(self, filename: str, content: bytes, supplier_id: str = "sup_test") -> tuple[int, dict]:
        boundary = "----AutoPartsTestBoundary7d9f"
        payload = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="supplier_id"\r\n\r\n'
            f"{supplier_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest("POST", "/api/uploads")
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(len(payload)))
            conn.endheaders()
            try:
                conn.send(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_health_static_and_ops_endpoints(self) -> None:
        code, health = self._request_json("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["sqlite_journal_mode"], "wal")
        self.assertEqual(health["schema_user_version"], 1)

        with urllib.request.urlopen(f"{self.base_url}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("<html", html.lower())

        with urllib.request.urlopen(f"{self.base_url}/api/templates/class-e", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/csv", resp.headers.get("Content-Type", ""))
            csv_body = resp.read().decode("utf-8")
            self.assertIn("part_number", csv_body)

        for ep in ("/api/ops/metrics", "/api/ops/queue", "/api/ops/bottlenecks"):
            c, payload = self._request_json("GET", ep)
            self.assertEqual(c, 200, msg=f"Failed endpoint {ep}: {payload}")
            self.assertIsInstance(payload, dict)

    def test_uploads_dedup_raw_binary_multisheet_and_413_cap(self) -> None:
        xml_bytes = __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), CLASS_A_XML.read_bytes())

        # 1. Multipart upload
        c1, up1 = self._upload_multipart("class_a_nexpart.xml", xml_bytes, "sup_nexpart_midwest")
        self.assertEqual(c1, 201)
        self.assertFalse(up1["deduplicated"])
        self.assertEqual(up1["detected_format"], "xml")

        # 2. Raw binary upload with X-Filename/X-Supplier-Id -> deduplicated=True
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/uploads",
                body=xml_bytes,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Filename": "class_a_nexpart.xml",
                    "X-Supplier-Id": "sup_nexpart_midwest",
                },
            )
            resp = conn.getresponse()
            up2 = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 201)
            self.assertTrue(up2["deduplicated"])
            self.assertEqual(up2["blob_sha256"], up1["blob_sha256"])
        finally:
            conn.close()

        # 3. Multi-sheet .xlsx upload + 422 prompt on POST /api/runs
        c_xlsx, up_xlsx = self._upload_multipart(
            "06_multisheet_workbook.xlsx",
            __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), HOSTILE_06_XLSX.read_bytes()),
            "sup_class_e_excel",
        )
        self.assertEqual(c_xlsx, 201)
        self.assertTrue(up_xlsx["requires_sheet_selection"])
        self.assertEqual(up_xlsx["sheets"], ["Instructions", "Inventory_2026", "ACES_Fitment"])

        # Seed a connector with xlsx format and sheet_name=None to trigger 422 prompt
        conn = connect_db(self.srv.db_path)
        try:
            upsert_supplier(conn, "sup_xlsx_prompt", "XLSX Prompt Supplier", "E")
            upsert_connector(
                conn,
                "conn_xlsx_prompt",
                "sup_xlsx_prompt",
                "1.0.0",
                "E",
                "xlsx",
                {
                    "schema_version": "1.0",
                    "connector_id": "conn_xlsx_prompt",
                    "supplier_id": "sup_xlsx_prompt",
                    "supplier_name": "XLSX Prompt Supplier",
                    "supplier_class": "E",
                    "config_version": "1.0.0",
                    "intake": {"format": "xlsx", "encoding": "auto", "sheet_name": None},
                    "mapping": {"field_map": {"part_number": "part_number"}},
                },
            )
        finally:
            conn.close()

        c_422, err_422 = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_xlsx_prompt",
                "connector_id": "conn_xlsx_prompt",
                "blob_sha256": up_xlsx["blob_sha256"],
                "filename": "06_multisheet_workbook.xlsx",
            },
        )
        self.assertEqual(c_422, 422)
        self.assertEqual(err_422["error_code"], "SHEET_SELECTION_REQUIRED")

        # 4. 413 oversize upload abort via ONBOARD_MAX_UPLOAD_MB=1
        prev_cap = os.environ.get("ONBOARD_MAX_UPLOAD_MB")
        os.environ["ONBOARD_MAX_UPLOAD_MB"] = "1"
        try:
            oversize_bytes = b"A" * (1024 * 1024 + 128)
            c_413, err_413 = self._upload_multipart("oversize.csv", oversize_bytes)
            self.assertEqual(c_413, 413)
            self.assertEqual(err_413["error_code"], "PAYLOAD_TOO_LARGE")
        finally:
            if prev_cap is None:
                os.environ.pop("ONBOARD_MAX_UPLOAD_MB", None)
            else:
                os.environ["ONBOARD_MAX_UPLOAD_MB"] = prev_cap

    def test_full_run_sse_findings_one_email_publish_rollback_and_hold(self) -> None:
        _, up = self._upload_multipart(
            "class_a_nexpart.xml",
            __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), CLASS_A_XML.read_bytes()),
            "sup_nexpart_midwest",
        )
        c_run, run_res = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_nexpart_midwest",
                "connector_id": "conn_class_a_nexpart",
                "blob_sha256": up["blob_sha256"],
                "filename": "class_a_nexpart.xml",
            },
        )
        self.assertEqual(c_run, 202)
        run_id = run_res["run_id"]
        self.assertEqual(run_res["status"], "COMPLETED")

        c_det, detail = self._request_json("GET", f"/api/runs/{run_id}")
        self.assertEqual(c_det, 200)
        for key in (
            "run_id",
            "supplier_id",
            "connector_id",
            "config_version",
            "input_sha256",
            "status",
            "verdict",
            "fitment_coverage_pct",
            "spc_anomaly_count",
            "mapping_memory_hit_rate",
            "llm_calls",
        ):
            self.assertIn(key, detail)

        # SSE frames: monotonic id: 1..N, valid event:, valid StageEvent JSON in data:
        with urllib.request.urlopen(f"{self.base_url}/api/runs/{run_id}/events", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            raw_sse = resp.read().decode("utf-8")

        frames = [f.strip() for f in raw_sse.strip().split("\n\n") if f.strip()]
        self.assertGreaterEqual(len(frames), 6)
        seq_ids: list[int] = []
        for frame in frames:
            lines = {ln.split(":", 1)[0]: ln.split(":", 1)[1].strip() for ln in frame.splitlines() if ":" in ln}
            seq_ids.append(int(lines["id"]))
            self.assertIn(
                lines["event"],
                (
                    "stage_started",
                    "stage_completed",
                    "gate_evaluated",
                    "mapping_confirmation_required",
                    "run_failed",
                    "run_completed",
                ),
            )
            data_obj = json.loads(lines["data"])
            self.assertEqual(data_obj["run_id"], run_id)
        self.assertEqual(seq_ids, sorted(seq_ids))
        self.assertEqual(len(seq_ids), len(set(seq_ids)))
        self.assertEqual(seq_ids[0], 1)

        c_find, findings = self._request_json("GET", f"/api/runs/{run_id}/findings")
        self.assertEqual(c_find, 200)
        self.assertEqual(findings["verdict"], "PASS")

        c_email, one_email = self._request_json("GET", f"/api/runs/{run_id}/one-email")
        self.assertEqual(c_email, 200)
        self.assertTrue(one_email["copy_ready"])

        # Publish rejects system approver
        c_sys, _ = self._request_json(
            "POST",
            f"/api/runs/{run_id}/publish",
            {"idempotency_key": "http-pub-1", "approved_by": "system"},
        )
        self.assertGreaterEqual(c_sys, 400)
        self.assertLess(c_sys, 500)

        # Publish succeeds with human approver
        c_pub, pub = self._request_json(
            "POST",
            f"/api/runs/{run_id}/publish",
            {"idempotency_key": "http-pub-1", "approved_by": "alice"},
        )
        self.assertEqual(c_pub, 200)
        self.assertFalse(pub["idempotent_replay"])
        self.assertEqual(pub["what"], "PUBLISH")

        # Replay returns idempotent_replay=True
        c_rep, rep = self._request_json(
            "POST",
            f"/api/runs/{run_id}/publish",
            {"idempotency_key": "http-pub-1", "approved_by": "alice"},
        )
        self.assertEqual(c_rep, 200)
        self.assertTrue(rep["idempotent_replay"])
        self.assertEqual(rep["receipt_sha256"], pub["receipt_sha256"])

        c_rcpt, rcpt = self._request_json("GET", f"/api/runs/{run_id}/receipt")
        self.assertEqual(c_rcpt, 200)
        self.assertEqual(rcpt["snapshot_id"], pub["snapshot_id"])

        # Rollback snapshot
        c_rb, rb = self._request_json(
            "POST",
            f"/api/snapshots/{pub['snapshot_id']}/rollback",
            {"approved_by": "alice", "reason": "HTTP rollback test"},
        )
        self.assertEqual(c_rb, 200)
        self.assertEqual(rb["target_snapshot_id"], pub["snapshot_id"])

        # Hold run
        c_hold, hold = self._request_json(
            "POST",
            f"/api/runs/{run_id}/hold",
            {"approved_by": "alice", "reason": "Pending supplier verification"},
        )
        self.assertEqual(c_hold, 200)
        self.assertEqual(hold["status"], "HELD")

    def test_unseen_header_confirmation_over_http(self) -> None:
        csv_bytes = (
            "mystery_part_col,brand,qoh,unit_price,core_charge,aces_year,aces_make,aces_model,aces_engine\n"
            "SPK-100,BOSCH,12,15.50,0.00,2021,Ford,F-150,3.5L V6\n"
        ).encode("utf-8")
        c_up, up = self._upload_multipart("unseen.csv", csv_bytes, "sup_class_e_excel")
        self.assertEqual(c_up, 201)

        c_run, run_res = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_class_e_excel",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up["blob_sha256"],
                "filename": "unseen.csv",
            },
        )
        self.assertEqual(c_run, 202)
        self.assertEqual(run_res["status"], "AWAITING_MAPPING_CONFIRMATION")
        self.assertEqual(len(run_res["unseen_headers"]), 1)

        c_conf, conf = self._request_json(
            "POST",
            f"/api/runs/{run_res['run_id']}/mappings/confirm",
            {
                "approved_by": "alice",
                "mappings": {"mystery_part_col": "part_number"},
                "save_to_memory": True,
            },
        )
        self.assertEqual(c_conf, 200)
        self.assertEqual(conf["status"], "COMPLETED")
        self.assertIn(conf["verdict"], ("PASS", "WARN"))

    def test_multisheet_class_e_requires_explicit_sheet_and_hostile_class_d_blocks_publish(self) -> None:
        # 1. Even with conn_class_e_spreadsheet (which defines default sheet_name),
        #    omitting selected_sheet on a multi-sheet .xlsx MUST return 422 SHEET_SELECTION_REQUIRED.
        c_up, up_xlsx = self._upload_multipart(
            "06_multisheet_workbook.xlsx",
            __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), HOSTILE_06_XLSX.read_bytes()),
            "sup_independent_garage_xlsx",
        )
        self.assertEqual(c_up, 201)
        c_run, err_xlsx = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_independent_garage_xlsx",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up_xlsx["blob_sha256"],
                "filename": "06_multisheet_workbook.xlsx",
            },
        )
        self.assertEqual(c_run, 422)
        self.assertEqual(err_xlsx["error_code"], "SHEET_SELECTION_REQUIRED")
        self.assertEqual(
            err_xlsx["details"]["sheets"],
            ["Instructions", "Inventory_2026", "ACES_Fitment"],
        )

        # 2. Comma-separated hostile Class D feed uploaded against pipe-configured conn_class_d_legacy_flat
        #    falls back cleanly to comma delimiter, evaluates Gate 1+2 to BLOCK, and rejects publish with 422.
        hostile_csv = REPO_ROOT / "fixtures" / "hostile" / "11_spc_and_seeded_defects.csv"
        c_up_d, up_d = self._upload_multipart(
            "11_spc_and_seeded_defects.csv",
            __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), hostile_csv.read_bytes()),
            "sup_heritage_flatfile",
        )
        self.assertEqual(c_up_d, 201)
        c_run_d, run_d = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_heritage_flatfile",
                "connector_id": "conn_class_d_legacy_flat",
                "blob_sha256": up_d["blob_sha256"],
                "filename": "11_spc_and_seeded_defects.csv",
            },
        )
        self.assertEqual(c_run_d, 202)
        self.assertEqual(run_d["verdict"], "BLOCK")
        self.assertEqual(run_d["status"], "HELD")

        c_pub_d, _ = self._request_json(
            "POST",
            f"/api/runs/{run_d['run_id']}/publish",
            {"idempotency_key": "blocked-pub-1", "approved_by": "alice"},
        )
        self.assertEqual(c_pub_d, 422)

        c_mail_d, mail_d = self._request_json("GET", f"/api/runs/{run_d['run_id']}/one-email")
        self.assertEqual(c_mail_d, 200)
        self.assertTrue(mail_d["copy_ready"])
        self.assertEqual(mail_d["verdict"], "BLOCK")


if __name__ == "__main__":
    unittest.main()
