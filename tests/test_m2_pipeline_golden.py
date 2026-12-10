"""Stdlib unittest suite for M2 end-to-end pipeline, golden parity, mapping memory, and two-key sink."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.config import load_connector_config  # noqa: E402
from onboard.pipeline import (  # noqa: E402
    confirm_run_mappings,
    get_run_events,
    get_run_findings_payload,
    get_run_one_email_payload,
    publish_run,
    rollback_snapshot,
    run_pipeline,
)
from onboard.store import SinkGateError, init_store  # noqa: E402

GOLDEN_CLASS_A = REPO_ROOT / "tests" / "golden" / "class-a-expected.txt"
CLASS_A_XML = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
CLASS_A_CONN = REPO_ROOT / "fixtures" / "connectors" / "class-a.json"
CLASS_D_CONN = REPO_ROOT / "fixtures" / "connectors" / "class-d.json"
HOSTILE_11 = REPO_ROOT / "fixtures" / "hostile" / "11_spc_and_seeded_defects.csv"
FROZEN_CLOCK = "2026-12-10T12:00:00Z"


class TestM2PipelineGolden(unittest.TestCase):
    """Verify deterministic golden output, mapping memory, SPC/Gate2, Two-Key Publish, and YAML BOM."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "DATA_DIR"
        self.resolved_dir, self.conn = init_store(self.data_dir)

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_class_a_pipeline_and_cli_match_golden_byte_for_byte(self) -> None:
        expected_text = GOLDEN_CLASS_A.read_text(encoding="utf-8")
        cfg = load_connector_config(CLASS_A_CONN)

        res1 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=CLASS_A_XML,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res1["verdict"], "PASS")
        self.assertEqual(res1["status"], "COMPLETED")
        self.assertEqual(res1["report_text"], expected_text)

        # CLI execution in fresh DATA_DIR must also match byte-for-byte
        cli_data_dir = Path(self._tmp.name) / "CLI_DATA_DIR"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "onboard",
                "run",
                str(CLASS_A_XML),
                "--connector",
                str(CLASS_A_CONN),
                "--clock",
                FROZEN_CLOCK,
                "--data-dir",
                str(cli_data_dir),
            ],
            cwd=str(PIPELINE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertEqual(proc.stdout, expected_text)

        # Repeated frozen-clock CLI run produces byte-identical report
        cli_data_dir_2 = Path(self._tmp.name) / "CLI_DATA_DIR_2"
        proc2 = subprocess.run(
            [
                sys.executable,
                "-m",
                "onboard",
                "run",
                str(CLASS_A_XML),
                "--connector",
                str(CLASS_A_CONN),
                "--clock",
                FROZEN_CLOCK,
                "--data-dir",
                str(cli_data_dir_2),
            ],
            cwd=str(PIPELINE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, msg=proc2.stderr)
        self.assertEqual(proc2.stdout, proc.stdout)

    def test_unseen_headers_masking_confirmation_and_mapping_memory_reuse(self) -> None:
        # 10 rows with PII email and token to verify <= 5 masked sample row cap
        csv_path = Path(self._tmp.name) / "unseen_supplier.csv"
        lines = ["mystery_sku_col,brand,qoh,unit_price,aces_fitment_id,description,feed_timestamp"]
        for i in range(10):
            lines.append(
                f"SKU-{i:03d} rep{i}@supplier.com sk_live_secretkey123456,BOSCH,{10 + i},19.95,ACES-{100 + i},Plug {i},2026-12-10T11:00:00Z"
            )
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        cfg = {
            "schema_version": "1.0",
            "connector_id": "conn_unseen_test",
            "supplier_id": "sup_unseen_test",
            "supplier_name": "Unseen Header Supplier",
            "supplier_class": "E",
            "config_version": "1.0.0",
            "intake": {"format": "csv", "encoding": "utf-8"},
            "mapping": {
                "field_map": {
                    "brand": "brand",
                    "qoh": "qoh",
                    "unit_price": "unit_price",
                    "aces_fitment_id": "aces_fitment_id",
                    "description": "description",
                    "feed_timestamp": "feed_timestamp",
                },
                "require_human_confirmation_on_unseen": True,
                "llm_max_sample_rows": 5,
            },
            "gates": {
                "gate1": {"freshness_mode": "warn_unverifiable"},
                "gate2": {"min_aces_fitment_coverage_pct": 80.0},
            },
        }

        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_path,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["status"], "AWAITING_MAPPING_CONFIRMATION")
        unseen = res["unseen_headers"]
        self.assertEqual(len(unseen), 1)
        self.assertEqual(unseen[0]["raw_header"], "mystery_sku_col")
        samples = unseen[0]["masked_samples"]
        self.assertLessEqual(len(samples), 5)
        for sample in samples:
            self.assertNotIn("supplier.com", sample)
            self.assertNotIn("sk_live_secretkey123456", sample)

        confirm_res = confirm_run_mappings(
            self.conn,
            self.resolved_dir,
            res["run_id"],
            approved_by="alice",
            mappings={"mystery_sku_col": "part_number"},
            save_to_memory=True,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(confirm_res["status"], "COMPLETED")
        self.assertEqual(confirm_res["verdict"], "PASS")

        # Second run with a new file for the same supplier resolves from mapping_memory with 0 LLM calls
        csv_path_2 = Path(self._tmp.name) / "unseen_supplier_v2.csv"
        lines_2 = [
            "mystery_sku_col,brand,qoh,unit_price,aces_fitment_id,description,feed_timestamp",
            "BOS-9001,BOSCH,20,25.00,ACES-901,Spark Plug,2026-12-10T11:30:00Z",
        ]
        csv_path_2.write_text("\n".join(lines_2) + "\n", encoding="utf-8")

        res2 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_path_2,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res2["status"], "COMPLETED")
        self.assertEqual(res2["verdict"], "PASS")
        run_row = self.conn.execute(
            "SELECT mapping_memory_hits, llm_calls FROM pipeline_runs WHERE run_id = ?;",
            (res2["run_id"],),
        ).fetchone()
        self.assertGreater(int(run_row["mapping_memory_hits"]), 0)
        self.assertEqual(int(run_row["llm_calls"]), 0)

    def test_stage_events_monotonic_seq_num_and_clock_owners(self) -> None:
        cfg = load_connector_config(CLASS_A_CONN)
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=CLASS_A_XML,
            clock=FROZEN_CLOCK,
        )
        events = get_run_events(self.conn, res["run_id"])
        seqs = [ev["seq_num"] for ev in events]
        self.assertEqual(seqs, list(range(1, len(events) + 1)))
        owners = {ev["clock_owner"] for ev in events}
        self.assertTrue(owners.issubset({"system", "operator", "approval", "supplier"}))
        self.assertIn("system", owners)
        self.assertIn("approval", owners)

    def test_two_key_publish_replay_and_snapshot_rollback(self) -> None:
        cfg = load_connector_config(CLASS_A_CONN)
        res_v1 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=CLASS_A_XML,
            clock=FROZEN_CLOCK,
        )

        # System approver must be rejected
        with self.assertRaises(SinkGateError):
            publish_run(
                self.conn,
                self.resolved_dir,
                res_v1["run_id"],
                idempotency_key="pub-key-1",
                approved_by="system",
                clock=FROZEN_CLOCK,
            )

        pub1 = publish_run(
            self.conn,
            self.resolved_dir,
            res_v1["run_id"],
            idempotency_key="pub-key-1",
            approved_by="alice",
            clock=FROZEN_CLOCK,
        )
        self.assertFalse(pub1["idempotent_replay"])
        self.assertEqual(pub1["what"], "PUBLISH")
        self.assertEqual(pub1["who"], "alice")

        # Idempotent replay
        pub1_replay = publish_run(
            self.conn,
            self.resolved_dir,
            res_v1["run_id"],
            idempotency_key="pub-key-1",
            approved_by="alice",
            clock=FROZEN_CLOCK,
        )
        self.assertTrue(pub1_replay["idempotent_replay"])
        self.assertEqual(pub1_replay["receipt_sha256"], pub1["receipt_sha256"])

        # Publish v2 (modified XML)
        xml_v2 = Path(self._tmp.name) / "class_a_v2.xml"
        xml_v2.write_text(
            CLASS_A_XML.read_text(encoding="utf-8").replace("SPK-4410", "SPK-4410-V2"),
            encoding="utf-8",
        )
        res_v2 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=xml_v2,
            clock=FROZEN_CLOCK,
        )
        pub2 = publish_run(
            self.conn,
            self.resolved_dir,
            res_v2["run_id"],
            idempotency_key="pub-key-2",
            approved_by="bob",
            clock=FROZEN_CLOCK,
        )
        active_file = self.resolved_dir / "published" / "sup_nexpart_midwest" / "active.json"
        self.assertIn("SPK-4410-V2", active_file.read_text(encoding="utf-8"))

        # Rollback to pub1 -> restores v1 active.json
        rb = rollback_snapshot(
            self.conn,
            self.resolved_dir,
            pub1["snapshot_id"],
            approved_by="alice",
            reason="Revert v2 SKU rename",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(rb["target_snapshot_id"], pub1["snapshot_id"])
        restored = json.loads(active_file.read_text(encoding="utf-8"))
        part_nums = [r["part_number_norm"] for r in restored["rows"]]
        self.assertIn("SPK4410", part_nums)
        self.assertNotIn("SPK4410V2", part_nums)

    def test_hostile_11_class_d_block_spc_freshness_gate2_and_one_email(self) -> None:
        cfg = load_connector_config(CLASS_D_CONN)
        cfg["intake"]["delimiter"] = ","
        cfg["mapping"]["require_human_confirmation_on_unseen"] = False
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=HOSTILE_11,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "BLOCK")

        # BLOCK verdict cannot be published
        with self.assertRaises(SinkGateError):
            publish_run(
                self.conn,
                self.resolved_dir,
                res["run_id"],
                idempotency_key="blocked-pub",
                approved_by="alice",
                clock=FROZEN_CLOCK,
            )

        findings = get_run_findings_payload(self.conn, self.resolved_dir, res["run_id"])
        g1_ids = {f["check_id"] for f in findings["gate1_findings"]}
        g2_ids = {f["check_id"] for f in findings["gate2_findings"]}
        badge_ids = {b["check_id"] for b in findings["spc_anomaly_badges"]}

        self.assertIn("spc.price_outlier_10x", badge_ids)
        self.assertIn("freshness.unverifiable", g1_ids)
        self.assertIn("gate2.aces_fitment_coverage", g2_ids)
        self.assertEqual(findings["aces_pies_coverage"]["aces_fitment_coverage_pct"], 0.0)

        one_email = get_run_one_email_payload(self.conn, self.resolved_dir, res["run_id"])
        self.assertTrue(one_email["copy_ready"])
        self.assertIn("spc.price_outlier_10x", one_email["body_text"])
        self.assertIn("0.0%", one_email["body_text"])

    def test_yaml_connector_loading_with_utf8_bom(self) -> None:
        yaml_path = Path(self._tmp.name) / "bom_connector.yaml"
        yaml_content = (
            "\ufeff"
            "schema_version: \"1.0\"\n"
            "connector_id: conn_yaml_bom\n"
            "supplier_id: sup_yaml_bom\n"
            "supplier_name: YAML BOM Supplier\n"
            "supplier_class: E\n"
            "config_version: \"1.0.0\"\n"
            "intake:\n"
            "  format: csv\n"
            "  encoding: auto\n"
        )
        yaml_path.write_bytes(yaml_content.encode("utf-8"))
        cfg = load_connector_config(yaml_path)
        self.assertEqual(cfg["connector_id"], "conn_yaml_bom")
        self.assertEqual(cfg["supplier_id"], "sup_yaml_bom")
        self.assertEqual(cfg["intake"]["format"], "csv")


if __name__ == "__main__":
    unittest.main()
