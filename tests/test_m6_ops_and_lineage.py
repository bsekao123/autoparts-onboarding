"""Stdlib unittest suite for M6 Ops Telemetry, Goodhart Guards, GC, and SKU Lineage."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.__main__ import main as cli_main  # noqa: E402
from onboard.config import load_connector_config, seed_default_connectors  # noqa: E402
from onboard.pipeline import publish_run, run_pipeline  # noqa: E402
from onboard.server import create_server  # noqa: E402
from onboard.store import connect_db, init_store  # noqa: E402

CLASS_A_XML = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
CLASS_A_CFG = REPO_ROOT / "fixtures" / "connectors" / "class-a.json"
CLASS_D_TXT = REPO_ROOT / "fixtures" / "samples" / "class_d_legacy_flat.txt"
CLASS_D_CFG = REPO_ROOT / "fixtures" / "connectors" / "class-d.json"


class TestM6OpsAndLineage(unittest.TestCase):
    """Verify M6 Ops telemetry, Goodhart Guards, GC, and 6-stage SKU lineage parity."""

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
        body: dict[str, Any] | None = None,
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
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cli_main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_ops_metrics_goodhart_guards_pass_and_violations(self) -> None:
        _, conn = init_store(self.data_dir)
        try:
            seed_default_connectors(conn)
            res_a = run_pipeline(
                conn,
                self.data_dir,
                connector_config=load_connector_config(CLASS_A_CFG),
                input_path=CLASS_A_XML,
                clock="2026-12-10T10:05:00Z",
                run_id="run_m6_class_a",
            )
            self.assertEqual(res_a["verdict"], "PASS")
            publish_run(
                conn,
                self.data_dir,
                "run_m6_class_a",
                idempotency_key="idem-m6-class-a",
                approved_by="alice.operator",
                clock="2026-12-10T10:06:00Z",
            )
        finally:
            conn.close()

        # Clean state: all 4 Goodhart Guards PASS
        rc, cli_out, _ = self._run_cli(["metrics", "--data-dir", str(self.data_dir)])
        self.assertEqual(rc, 0)
        cli_metrics = json.loads(cli_out)
        code, api_metrics = self._request_json("GET", "/api/ops/metrics")
        self.assertEqual(code, 200)
        self.assertEqual(cli_metrics, api_metrics)
        self.assertEqual(api_metrics["goodhart_guards"]["overall_status"], "ENFORCED")
        self.assertEqual(api_metrics["goodhart_guards"]["violation_count"], 0)
        self.assertEqual(len(api_metrics["goodhart_guards"]["guards"]), 4)
        self.assertGreater(api_metrics["aces_fitment_coverage_pct"], 0.0)
        self.assertIn("kpi_targets", api_metrics)

        # Inject synthetic violations for GG-01, GG-02, GG-03, GG-04
        conn = connect_db(self.data_dir / "onboard.db")
        try:
            # GG-01: generic fitment token in staged_skus.payload_json
            conn.execute(
                """
                INSERT INTO staged_skus (
                    run_id, supplier_id, brand_norm, part_number_norm, sku,
                    qoh, atp, unit_price, core_charge, has_fitment, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "run_m6_class_a",
                    "sup_nexpart_midwest",
                    "BOSCH",
                    "PAD999",
                    "BOSCH:PAD999",
                    10,
                    8,
                    45.0,
                    0.0,
                    1,
                    '{"aces_fitment": "ALL MAKES / ALL MODELS"}',
                ),
            )
            # GG-02: published snapshot with gate1_verdict='BLOCK' and system actor
            conn.execute(
                """
                INSERT INTO publish_snapshots (
                    snapshot_id, run_id, supplier_id, action, status, idempotency_key,
                    parent_snapshot_id, config_version, input_sha256, payload_sha256,
                    receipt_sha256, sku_count, gate1_verdict, gate2_verdict,
                    approved_by, artifact_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "snap_bad_waiver",
                    "run_m6_class_a",
                    "sup_nexpart_midwest",
                    "PUBLISH",
                    "PUBLISHED",
                    "idem-bad-waiver",
                    None,
                    "1.0.0",
                    "0" * 64,
                    "1" * 64,
                    "2" * 64,
                    1,
                    "BLOCK",
                    "PASS",
                    "system",
                    "published/bad.json",
                    "2026-12-10T10:07:00Z",
                    "2026-12-10T10:07:00Z",
                ),
            )
            # GG-03: freshness.unverifiable finding on a PASS run
            conn.execute(
                """
                INSERT INTO gate_findings (
                    run_id, gate, check_id, severity, line_number, column_name,
                    sku, message, is_spc_anomaly, total_failure_count, is_capped,
                    details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "run_m6_class_a",
                    "gate1",
                    "freshness.unverifiable",
                    "WARNING",
                    0,
                    None,
                    None,
                    "Missing feed timestamp",
                    0,
                    1,
                    0,
                    "{}",
                    "2026-12-10T10:07:00Z",
                ),
            )
            # GG-04: connector with llm_max_sample_rows > 5
            bad_cfg = json.dumps({"mapping": {"llm_max_sample_rows": 12}})
            conn.execute(
                """
                INSERT INTO connectors (
                    connector_id, supplier_id, config_version, supplier_class,
                    format_type, config_json, config_sha256, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "conn_bad_llm_cap",
                    "sup_nexpart_midwest",
                    "1.0.0",
                    "A",
                    "xml",
                    bad_cfg,
                    "3" * 64,
                    "2026-12-10T10:07:00Z",
                    "2026-12-10T10:07:00Z",
                ),
            )
        finally:
            conn.close()

        code, bad_metrics = self._request_json("GET", "/api/ops/metrics")
        self.assertEqual(code, 200)
        gg = bad_metrics["goodhart_guards"]
        self.assertEqual(gg["overall_status"], "VIOLATION")
        self.assertEqual(gg["violation_count"], 4)
        self.assertEqual([g["status"] for g in gg["guards"]], ["VIOLATION"] * 4)

    def test_ops_queue_and_bottlenecks(self) -> None:
        conn = connect_db(self.data_dir / "onboard.db")
        try:
            seed_default_connectors(conn)
            for idx in range(3):
                run_id = f"run_active_{idx}"
                conn.execute(
                    """
                    INSERT INTO pipeline_runs (
                        run_id, supplier_id, connector_id, config_version,
                        input_sha256, input_filename, input_bytes, status, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        run_id,
                        "sup_nexpart_midwest",
                        "conn_class_a_nexpart",
                        "1.0.0",
                        "a" * 64,
                        f"feed_{idx}.xml",
                        1024,
                        "RUNNING",
                        f"2026-12-10T10:0{idx}:00Z",
                    ),
                )
            # Seed stage_events with distinct clock wait times: supplier > engineering
            conn.execute(
                """
                INSERT INTO stage_events (
                    run_id, seq_num, stage, status, clock_owner, wait_seconds, created_at
                ) VALUES
                ('run_active_0', 1, 'gate1', 'completed', 'supplier', 7200.0, '2026-12-10T10:01:00Z'),
                ('run_active_1', 1, 'gate1', 'completed', 'supplier', 7200.0, '2026-12-10T10:02:00Z'),
                ('run_active_2', 1, 'map', 'completed', 'engineering', 1800.0, '2026-12-10T10:03:00Z');
                """
            )
        finally:
            conn.close()

        # Queue with wip_limit=2 -> wip_exceeded=True, 150% utilization
        rc, cli_q_out, _ = self._run_cli(
            ["queue", "--data-dir", str(self.data_dir), "--wip-limit", "2"]
        )
        self.assertEqual(rc, 0)
        cli_q = json.loads(cli_q_out)
        code, api_q = self._request_json("GET", "/api/ops/queue?wip_limit=2")
        self.assertEqual(code, 200)
        self.assertEqual(cli_q, api_q)
        self.assertEqual(api_q["active_count"], 3)
        self.assertEqual(api_q["wip_utilization_pct"], 150.0)
        self.assertTrue(api_q["wip_exceeded"])
        self.assertEqual(len(api_q["recent_runs"]), 3)

        # Bottleneck ranking: supplier (volume 2 * 14400s = 28800) > engineering (volume 1 * 1800s = 1800)
        rc_b, cli_b_out, _ = self._run_cli(["bottleneck", "--data-dir", str(self.data_dir)])
        self.assertEqual(rc_b, 0)
        cli_b = json.loads(cli_b_out)
        code_b, api_b = self._request_json("GET", "/api/ops/bottlenecks")
        self.assertEqual(code_b, 200)
        self.assertEqual(cli_b, api_b)
        self.assertEqual(api_b["active_bottleneck_id"], "B-01")
        self.assertEqual(api_b["ranked_bottlenecks"][0]["clock_owner"], "supplier")
        self.assertEqual(api_b["ranked_bottlenecks"][0]["wait_hours"], 4.0)
        self.assertGreater(
            api_b["ranked_bottlenecks"][0]["score"],
            api_b["ranked_bottlenecks"][1]["score"],
        )

    def test_ops_gc_cli_and_http(self) -> None:
        staging_dir = self.data_dir / "staging"
        for idx in range(7):
            d = staging_dir / f"run_gc_{idx:02d}"
            d.mkdir(parents=True, exist_ok=True)
            (d / "batch.json").write_text('{"ok":true}', encoding="utf-8")

        # HTTP invalid keep_last -> 400
        bad_code, _ = self._request_json("POST", "/api/ops/gc", {"keep_last": -1})
        self.assertEqual(bad_code, 400)

        # HTTP GC keeping 5
        code, api_gc = self._request_json("POST", "/api/ops/gc", {"keep_last": 5})
        self.assertEqual(code, 200)
        self.assertEqual(api_gc["keep_last"], 5)
        self.assertEqual(api_gc["kept"], 5)
        self.assertEqual(api_gc["removed"], 2)
        self.assertEqual(len(api_gc["removed_paths"]), 2)
        self.assertIsNotNone(api_gc["wal_checkpoint"])

        # CLI GC keeping 3
        rc, cli_gc_out, _ = self._run_cli(
            ["gc", "--keep-last", "3", "--data-dir", str(self.data_dir)]
        )
        self.assertEqual(rc, 0)
        cli_gc = json.loads(cli_gc_out)
        self.assertEqual(cli_gc["kept"], 3)
        self.assertEqual(cli_gc["removed"], 2)

    def test_sku_lineage_class_a_class_d_404_and_topic_fallback(self) -> None:
        _, conn = init_store(self.data_dir)
        try:
            seed_default_connectors(conn)
            res_a = run_pipeline(
                conn,
                self.data_dir,
                connector_config=load_connector_config(CLASS_A_CFG),
                input_path=CLASS_A_XML,
                clock="2026-12-10T10:05:00Z",
                run_id="run_lineage_a",
            )
            publish_run(
                conn,
                self.data_dir,
                "run_lineage_a",
                idempotency_key="idem-lineage-a",
                approved_by="alice.operator",
                clock="2026-12-10T10:06:00Z",
            )
            res_d = run_pipeline(
                conn,
                self.data_dir,
                connector_config=load_connector_config(CLASS_D_CFG),
                input_path=CLASS_D_TXT,
                clock="2026-12-10T10:10:00Z",
                run_id="run_lineage_d",
            )
            self.assertEqual(res_d["verdict"], "BLOCK")
        finally:
            conn.close()

        # Class A: CLI --json vs HTTP /api/explain parity
        rc_a, cli_a_json, _ = self._run_cli(
            [
                "explain",
                "sup_nexpart_midwest",
                "BREMBO:ROT3041",
                "--data-dir",
                str(self.data_dir),
                "--json",
            ]
        )
        self.assertEqual(rc_a, 0)
        cli_trace_a = json.loads(cli_a_json)
        encoded_sku = urllib.parse.quote("BREMBO:ROT3041", safe="")
        code_a, api_trace_a = self._request_json(
            "GET", f"/api/explain/sup_nexpart_midwest/{encoded_sku}"
        )
        self.assertEqual(code_a, 200)
        self.assertEqual(cli_trace_a, api_trace_a)
        self.assertEqual(api_trace_a["run_id"], res_a["run_id"])
        self.assertTrue(api_trace_a["intake"]["blob_exists"])
        self.assertTrue(api_trace_a["intake"]["blob_relpath"].endswith(".blob"))
        self.assertGreater(api_trace_a["intake"]["source_line_number"], 0)
        self.assertTrue(api_trace_a["gate2"]["has_fitment"])
        self.assertEqual(api_trace_a["publish"]["latest_snapshot"]["status"], "PUBLISHED")

        # Class A: CLI text output
        rc_txt, cli_a_txt, _ = self._run_cli(
            ["explain", "sup_nexpart_midwest", "ROT-3041", "--data-dir", str(self.data_dir)]
        )
        self.assertEqual(rc_txt, 0)
        self.assertIn("SKU Lineage: BREMBO:ROT3041", cli_a_txt)
        self.assertIn("[6] PUBLISH:", cli_a_txt)

        # Class D: Blocked SKU with Gate 1 L7 defect + 0% fitment
        code_d, api_trace_d = self._request_json(
            "GET", "/api/explain/sup_heritage_flatfile/00106-F"
        )
        self.assertEqual(code_d, 200)
        self.assertEqual(api_trace_d["intake"]["source_line_number"], 7)
        self.assertEqual(api_trace_d["gate1"]["verdict"], "BLOCK")
        self.assertTrue(any(f["line_number"] == 7 for f in api_trace_d["gate1"]["findings"]))
        self.assertEqual(api_trace_d["gate2"]["run_aces_fitment_coverage_pct"], 0.0)

        # Unknown SKU -> HTTP 404 & CLI exit 1
        code_404, err_404 = self._request_json(
            "GET", "/api/explain/sup_nexpart_midwest/NO_SUCH_SKU"
        )
        self.assertEqual(code_404, 404)
        self.assertEqual(err_404["error_code"], "SKU_NOT_FOUND")
        rc_404, _, cli_err = self._run_cli(
            ["explain", "sup_nexpart_midwest", "NO_SUCH_SKU", "--data-dir", str(self.data_dir)]
        )
        self.assertEqual(rc_404, 1)
        self.assertIn("SKU_NOT_FOUND", cli_err)

        # Single-arg topic fallback
        rc_topic, topic_out, _ = self._run_cli(["explain", "m1-storage"])
        self.assertEqual(rc_topic, 0)
        self.assertTrue(len(topic_out.strip()) > 20)


if __name__ == "__main__":
    unittest.main()
