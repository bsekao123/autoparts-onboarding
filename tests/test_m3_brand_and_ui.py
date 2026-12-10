"""Stdlib unittest suite for M3 brand extraction, two-tier UI verification, and live Web UI/API flows."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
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

EXTRACT_BRAND_SCRIPT = REPO_ROOT / "scripts" / "extract_brand.py"
VERIFY_UI_SCRIPT = REPO_ROOT / "scripts" / "verify_ui.py"
UI_DIR = REPO_ROOT / "ui"
BRAND_TOKENS_PATH = UI_DIR / "brand-tokens.json"

CLASS_A_XML = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
HOSTILE_CLASS_D_CSV = REPO_ROOT / "fixtures" / "hostile" / "11_spc_and_seeded_defects.csv"
HOSTILE_06_XLSX = REPO_ROOT / "fixtures" / "hostile" / "06_multisheet_workbook.xlsx"

EXPECTED_NINE_TOKENS = (
    "--brand-primary",
    "--brand-accent",
    "--brand-surface",
    "--brand-ink",
    "--brand-muted",
    "--brand-card",
    "--brand-border",
    "--font-sans",
    "--font-mono",
)


class TestM3BrandExtractionAndVerifier(unittest.TestCase):
    """Verify brand token extraction, two-tier UI verifier positive/negative cases, and spike hygiene."""

    def test_extract_brand_fallback_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_tokens = tmp_path / "brand-tokens.json"
            out_assets = tmp_path / "assets"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(EXTRACT_BRAND_SCRIPT),
                    "--fallback",
                    "--out-tokens",
                    str(out_tokens),
                    "--out-assets",
                    str(out_assets),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            stdout_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertLessEqual(len(stdout_lines), 10)

            payload = json.loads(out_tokens.read_text(encoding="utf-8"))
            self.assertEqual(payload["extraction_source"], "verified_fallback")
            tokens = payload["tokens"]
            for tok in EXPECTED_NINE_TOKENS:
                self.assertIn(tok, tokens)
                self.assertTrue(tokens[tok])

            logo_path = out_assets / "autoparts-logo.svg"
            self.assertTrue(logo_path.is_file())
            self.assertIn("<svg", logo_path.read_text(encoding="utf-8").lower())

    def test_extract_brand_local_snapshot_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            snapshot_html = tmp_path / "snapshot.html"
            snapshot_html.write_text(
                """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="theme-color" content="#123456">
  <style>
    :root {
      --brand-accent: #abcdef;
    }
    body {
      font-family: "TestSans", sans-serif;
    }
  </style>
</head>
<body>
  <header>
    <svg class="brand-logo" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 24">
      <rect width="100" height="24" fill="#123456"/>
    </svg>
  </header>
</body>
</html>
""",
                encoding="utf-8",
            )
            out_tokens = tmp_path / "brand-tokens.json"
            out_assets = tmp_path / "assets"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(EXTRACT_BRAND_SCRIPT),
                    "--local-snapshot",
                    str(snapshot_html),
                    "--out-tokens",
                    str(out_tokens),
                    "--out-assets",
                    str(out_assets),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            stdout_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertLessEqual(len(stdout_lines), 10)

            payload = json.loads(out_tokens.read_text(encoding="utf-8"))
            self.assertEqual(payload["extraction_source"], "local_snapshot")
            self.assertEqual(payload["tokens"]["--brand-primary"], "#123456")
            self.assertEqual(payload["tokens"]["--brand-accent"], "#abcdef")
            self.assertEqual(payload["tokens"]["--font-sans"], '"TestSans", sans-serif')

            logo_path = out_assets / "autoparts-logo.svg"
            self.assertTrue(logo_path.is_file())
            self.assertIn("<svg", logo_path.read_text(encoding="utf-8").lower())

    def test_verify_ui_positive_live_json(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(VERIFY_UI_SCRIPT),
                "--ui-dir",
                "ui",
                "--tokens",
                "ui/brand-tokens.json",
                "--live",
                "--json",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        summary = json.loads(proc.stdout)
        self.assertIs(summary["passed"], True)
        checks = summary["checks"]
        self.assertEqual(checks["html"], "passed")
        self.assertEqual(checks["css"], "passed")
        self.assertEqual(checks["live_http_sse"], "passed")
        self.assertEqual(checks["js"]["status"], "passed")

    def test_verify_ui_negative_regressions(self) -> None:
        # 1. Mutating --brand-primary in temp styles.css reports token mismatch and exits non-zero
        with tempfile.TemporaryDirectory() as tmp:
            temp_ui = Path(tmp) / "ui"
            shutil.copytree(UI_DIR, temp_ui)
            css_path = temp_ui / "styles.css"
            css_text = css_path.read_text(encoding="utf-8")
            mutated_css = css_text.replace("#ea290f", "#000001")
            self.assertNotEqual(mutated_css, css_text)
            css_path.write_text(mutated_css, encoding="utf-8")

            proc_css = subprocess.run(
                [
                    sys.executable,
                    str(VERIFY_UI_SCRIPT),
                    "--ui-dir",
                    str(temp_ui),
                    "--tokens",
                    str(temp_ui / "brand-tokens.json"),
                    "--no-live",
                    "--json",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(proc_css.returncode, 0)
            res_css = json.loads(proc_css.stdout)
            self.assertIs(res_css["passed"], False)
            self.assertTrue(
                any("mismatch" in err.lower() and "--brand-primary" in err for err in res_css["errors"]),
                msg=f"Expected token mismatch error, got: {res_css['errors']}",
            )

        # 2. Corrupting temp assets/autoparts-logo.svg causes verify_ui.py --no-live to exit non-zero
        with tempfile.TemporaryDirectory() as tmp:
            temp_ui = Path(tmp) / "ui"
            shutil.copytree(UI_DIR, temp_ui)
            (temp_ui / "assets" / "autoparts-logo.svg").write_bytes(b"not an svg")

            proc_svg = subprocess.run(
                [
                    sys.executable,
                    str(VERIFY_UI_SCRIPT),
                    "--ui-dir",
                    str(temp_ui),
                    "--tokens",
                    str(temp_ui / "brand-tokens.json"),
                    "--no-live",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(proc_svg.returncode, 0)

        # 3. Breaking HTML tag nesting in temp index.html causes verify_ui.py --no-live to exit non-zero
        with tempfile.TemporaryDirectory() as tmp:
            temp_ui = Path(tmp) / "ui"
            shutil.copytree(UI_DIR, temp_ui)
            index_path = temp_ui / "index.html"
            html_text = index_path.read_text(encoding="utf-8")
            index_path.write_text(html_text.replace("</body>", "<div><span></div></body>"), encoding="utf-8")

            proc_html = subprocess.run(
                [
                    sys.executable,
                    str(VERIFY_UI_SCRIPT),
                    "--ui-dir",
                    str(temp_ui),
                    "--tokens",
                    str(temp_ui / "brand-tokens.json"),
                    "--no-live",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(proc_html.returncode, 0)

    def test_no_spike_leftovers_in_fde_tmp(self) -> None:
        self.assertFalse((REPO_ROOT / ".fde" / "tmp" / "spike-a").exists())
        self.assertFalse((REPO_ROOT / ".fde" / "tmp" / "spike-b").exists())


class TestM3LiveWebUIAndEndToEndFlows(unittest.TestCase):
    """Verify live OnboardHTTPServer serving ui/ and full XML, hostile CSV, and multi-sheet XLSX flows."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "DATA_DIR"
        self.srv = create_server("127.0.0.1", 0, data_dir=self.data_dir, ui_dir=UI_DIR)
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _get_raw(self, path: str) -> tuple[int, str, bytes]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def _request_json(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = None
        headers: dict[str, str] = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _upload_multipart(self, filename: str, content: bytes, supplier_id: str) -> tuple[int, dict]:
        boundary = "----AutoPartsM3Boundary9e3a"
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
            conn.putrequest("POST", "/api/uploads")
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(len(payload)))
            conn.endheaders()
            conn.send(payload)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def _assert_sse_monotonic(self, run_id: str, min_frames: int = 6) -> None:
        status, ctype, raw = self._get_raw(f"/api/runs/{run_id}/events")
        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", ctype)
        frames = [f.strip() for f in raw.decode("utf-8").strip().split("\n\n") if f.strip()]
        self.assertGreaterEqual(len(frames), min_frames)
        seq_ids: list[int] = []
        for frame in frames:
            kv = {ln.split(":", 1)[0]: ln.split(":", 1)[1].strip() for ln in frame.splitlines() if ":" in ln}
            seq_ids.append(int(kv["id"]))
            data_obj = json.loads(kv["data"])
            self.assertEqual(data_obj["run_id"], run_id)
        self.assertEqual(seq_ids, sorted(seq_ids))
        self.assertEqual(len(seq_ids), len(set(seq_ids)))
        self.assertEqual(seq_ids[0], 1)

    def test_static_ui_serving(self) -> None:
        code, ctype, body = self._get_raw("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("autoparts-logo.svg", body.decode("utf-8"))

        code, _, body = self._get_raw("/styles.css")
        self.assertEqual(code, 200)
        self.assertIn("#ea290f", body.decode("utf-8").lower())

        code, _, body = self._get_raw("/app.js")
        self.assertEqual(code, 200)
        self.assertGreater(len(body), 100)

        code, _, body = self._get_raw("/brand-tokens.json")
        self.assertEqual(code, 200)
        tokens_doc = json.loads(body.decode("utf-8"))
        self.assertIn("tokens", tokens_doc)

        code, _, body = self._get_raw("/assets/autoparts-logo.svg")
        self.assertEqual(code, 200)
        self.assertIn("<svg", body.decode("utf-8").lower())

    def test_xml_end_to_end_publish_and_rollback(self) -> None:
        c_up, up = self._upload_multipart(
            "class_a_nexpart.xml",
            __import__("re").sub(r"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), CLASS_A_XML.read_text(encoding="utf-8")).encode("utf-8"),
            "sup_nexpart_midwest",
        )
        self.assertEqual(c_up, 201)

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

        self._assert_sse_monotonic(run_id)

        c_find, findings = self._request_json("GET", f"/api/runs/{run_id}/findings")
        self.assertEqual(c_find, 200)
        self.assertEqual(findings["verdict"], "PASS")

        c_pub, pub = self._request_json(
            "POST",
            f"/api/runs/{run_id}/publish",
            {"idempotency_key": "m3-xml-pub-1", "approved_by": "alice"},
        )
        self.assertEqual(c_pub, 200)
        self.assertEqual(pub["what"], "PUBLISH")

        c_rcpt, rcpt = self._request_json("GET", f"/api/runs/{run_id}/receipt")
        self.assertEqual(c_rcpt, 200)
        self.assertEqual(rcpt["snapshot_id"], pub["snapshot_id"])

        c_rb, rb = self._request_json(
            "POST",
            f"/api/snapshots/{pub['snapshot_id']}/rollback",
            {"approved_by": "alice", "reason": "M3 end-to-end rollback check"},
        )
        self.assertEqual(c_rb, 200)
        self.assertEqual(rb["target_snapshot_id"], pub["snapshot_id"])

    def test_csv_hostile_class_d_end_to_end(self) -> None:
        c_up, up = self._upload_multipart(
            "11_spc_and_seeded_defects.csv",
            HOSTILE_CLASS_D_CSV.read_bytes(),
            "sup_heritage_flatfile",
        )
        self.assertEqual(c_up, 201)

        c_run, run_res = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_heritage_flatfile",
                "connector_id": "conn_class_d_legacy_flat",
                "blob_sha256": up["blob_sha256"],
                "filename": "11_spc_and_seeded_defects.csv",
            },
        )
        self.assertEqual(c_run, 202)
        run_id = run_res["run_id"]

        c_find, findings = self._request_json("GET", f"/api/runs/{run_id}/findings")
        self.assertEqual(c_find, 200)
        self.assertEqual(findings["verdict"], "BLOCK")
        self.assertTrue(len(findings["spc_anomaly_badges"]) > 0)
        coverage = findings["aces_pies_coverage"]
        self.assertEqual(coverage["aces_fitment_coverage_pct"], 0)
        self.assertTrue(
            len(coverage.get("gate2_only_findings", [])) > 0 or len(findings["gate2_findings"]) > 0
        )

        c_mail, mail = self._request_json("GET", f"/api/runs/{run_id}/one-email")
        self.assertEqual(c_mail, 200)
        self.assertIs(mail["copy_ready"], True)

        c_pub, _ = self._request_json(
            "POST",
            f"/api/runs/{run_id}/publish",
            {"idempotency_key": "m3-blocked-pub-1", "approved_by": "alice"},
        )
        self.assertEqual(c_pub, 422)

        c_hold, hold = self._request_json(
            "POST",
            f"/api/runs/{run_id}/hold",
            {"approved_by": "alice", "reason": "Blocked by Gate 1/2 defects"},
        )
        self.assertEqual(c_hold, 200)
        self.assertEqual(hold["status"], "HELD")

    def test_xlsx_multisheet_end_to_end(self) -> None:
        c_up, up = self._upload_multipart(
            "06_multisheet_workbook.xlsx",
            HOSTILE_06_XLSX.read_bytes(),
            "sup_independent_garage_xlsx",
        )
        self.assertEqual(c_up, 201)
        self.assertIs(up["requires_sheet_selection"], True)
        sheets = up["sheets"]
        self.assertGreaterEqual(len(sheets), 2)

        c_err, err = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_independent_garage_xlsx",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up["blob_sha256"],
                "filename": "06_multisheet_workbook.xlsx",
            },
        )
        self.assertEqual(c_err, 422)
        self.assertEqual(err["error_code"], "SHEET_SELECTION_REQUIRED")

        c_run, run_res = self._request_json(
            "POST",
            "/api/runs",
            {
                "supplier_id": "sup_independent_garage_xlsx",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up["blob_sha256"],
                "filename": "06_multisheet_workbook.xlsx",
                "selected_sheet": sheets[0],
            },
        )
        self.assertEqual(c_run, 202)
        self._assert_sse_monotonic(run_res["run_id"], min_frames=1)


if __name__ == "__main__":
    unittest.main()
