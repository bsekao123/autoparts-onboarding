"""Stdlib unittest suite for M4: multi-class connectors, fuzzy mapping, aftermarket depth, SPC, live sinks & edge adapters."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.checks import evaluate_gate1, evaluate_gate2  # noqa: E402
from onboard.config import load_connector_config  # noqa: E402
from onboard.intake import (  # noqa: E402
    ConnectorPullError,
    GDriveEdgeError,
    SheetSelectionRequiredError,
    export_class_e_template,
    export_forensic_receipt,
    import_feed_from_gdrive,
    pull_connector_feed,
    pull_rest_feed,
    pull_sftp_feed,
    resolve_credentials_ref,
)
from onboard.normalize import (  # noqa: E402
    benchmark_eval_set,
    normalize_rows,
    propose_fuzzy_header,
    resolve_with_memory_and_fuzzy,
)
from onboard.pipeline import (  # noqa: E402
    get_run_findings_payload,
    publish_run,
    run_pipeline,
)
from onboard.store import (  # noqa: E402
    FileSink,
    NormalizedBatch,
    RestApiSink,
    SftpSink,
    SinkError,
    SinkGateError,
    UploadSizeLimitError,
    create_sink,
    init_store,
    resolve_env_credential,
    upsert_mapping_memory,
    upsert_supplier,
)

FROZEN_CLOCK = "2026-12-10T12:00:00Z"
SAMPLES_DIR = REPO_ROOT / "fixtures" / "samples"
CONNECTORS_DIR = REPO_ROOT / "fixtures" / "connectors"
GOLDEN_CLASS_A = REPO_ROOT / "tests" / "golden" / "class-a-expected.txt"
GOLDEN_CLASS_D = REPO_ROOT / "tests" / "golden" / "class-d-expected.txt"
EVAL_PATH = REPO_ROOT / "fixtures" / "eval" / "messy_headers_eval.json"
CLASS_A_SHA256 = "b7acd3b41f0a7476b34542c15ddca01132ddd8420f7c42d1a9b7ccd279d99c64"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


class TestM4MultiClassAndConnectors(unittest.TestCase):
    """Comprehensive M4 verification across all 5 supplier classes, fuzzy mapping, SPC, sinks, and adapters."""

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

    def _fetch_staged_payloads(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT payload_json FROM staged_skus WHERE run_id = ? ORDER BY brand_norm, part_number_norm;",
            (run_id,),
        ).fetchall()
        return [json.loads(r["payload_json"]) for r in rows]

    # ------------------------------------------------------------------
    # 1. Sample Generator Determinism
    # ------------------------------------------------------------------
    def test_sample_generator_determinism_and_manifest(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "make_samples.py"), "--check"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

        class_a_path = SAMPLES_DIR / "class_a_nexpart.xml"
        self.assertEqual(_sha256_file(class_a_path), CLASS_A_SHA256)

        manifest = json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
        samples = manifest["samples"]
        self.assertEqual(len(samples), 5)
        for entry in samples:
            fpath = SAMPLES_DIR / entry["filename"]
            self.assertTrue(fpath.is_file(), msg=f"Missing sample file {fpath}")
            self.assertEqual(fpath.stat().st_size, entry["byte_size"])
            self.assertEqual(_sha256_file(fpath), entry["sha256"])

    # ------------------------------------------------------------------
    # 2. All 5 Classes End-to-End (A-E)
    # ------------------------------------------------------------------
    def test_class_a_matches_golden_byte_for_byte(self) -> None:
        cfg = load_connector_config(CONNECTORS_DIR / "class-a.json")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=SAMPLES_DIR / "class_a_nexpart.xml",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["report_text"], GOLDEN_CLASS_A.read_text(encoding="utf-8"))

    def test_class_b_erp_csv_bom_aliases_core_and_supersession(self) -> None:
        cfg = load_connector_config(CONNECTORS_DIR / "class-b.json")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=SAMPLES_DIR / "class_b_erp.csv",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["gate2"]["aces_pies_coverage"]["aces_fitment_coverage_pct"], 100.0)

        skus = self._fetch_staged_payloads(res["run_id"])
        brands = {s["brand_norm"] for s in skus}
        self.assertIn("ACDELCO", brands)
        self.assertIn("FELPRO", brands)
        self.assertNotIn("AC DELCO", brands)
        self.assertNotIn("FEL-PRO", brands)
        self.assertTrue(any(float(s["core_charge"]) > 0.0 and float(s["unit_price"]) != float(s["core_charge"]) for s in skus))
        self.assertTrue(any(bool(s.get("has_supersession")) for s in skus))

    def test_class_c_rest_json_nested_items_coercion_atp_and_supersession(self) -> None:
        cfg = load_connector_config(CONNECTORS_DIR / "class-c.json")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=SAMPLES_DIR / "class_c_rest_api.json",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["status"], "COMPLETED")

        raw_doc = json.loads((SAMPLES_DIR / "class_c_rest_api.json").read_text(encoding="utf-8"))
        raw_items = raw_doc["inventory"]["items"]
        self.assertEqual(res["normalized_sku_count"], len(raw_items))

        skus = self._fetch_staged_payloads(res["run_id"])
        by_part = {s["part_number_norm"]: s for s in skus}
        for item in raw_items:
            pnorm = "".join(ch for ch in str(item["sku"]).upper() if ch.isalnum())
            self.assertIn(pnorm, by_part)
            self.assertEqual(int(by_part[pnorm]["atp"]), int(item["atp"]))
            self.assertGreater(float(by_part[pnorm]["unit_price"]), 0.0)
        self.assertTrue(any(bool(s.get("has_supersession")) for s in skus))

    def test_class_d_legacy_flat_cli_golden_and_seeded_defects(self) -> None:
        cli_data_dir = Path(self._tmp.name) / "CLI_CLASS_D"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "onboard",
                "run",
                str(SAMPLES_DIR / "class_d_legacy_flat.txt"),
                "--connector",
                str(CONNECTORS_DIR / "class-d.json"),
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
        self.assertEqual(proc.returncode, 1)
        expected_text = GOLDEN_CLASS_D.read_text(encoding="utf-8")
        self.assertEqual(proc.stdout, expected_text)

        cfg = load_connector_config(CONNECTORS_DIR / "class-d.json")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=SAMPLES_DIR / "class_d_legacy_flat.txt",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "BLOCK")
        self.assertEqual(res["status"], "HELD")
        self.assertEqual(res["report_text"], expected_text)

        g1 = res["gate1"]
        self.assertEqual(g1["critical_count"], 4)
        self.assertEqual(g1["warning_count"], 2)
        g1_map = {(f["check_id"], f["line_number"]): f for f in g1["findings"]}
        self.assertIn(("gate1.negative_qty", 7), g1_map)
        self.assertIn(("gate1.encoding_mojibake", 11), g1_map)
        self.assertIn(("gate1.non_positive_price", 13), g1_map)
        self.assertIn(("gate1.blank_brand", 18), g1_map)
        self.assertIn(22, g1_map[("gate1.blank_brand", 18)]["details"]["affected_lines"])
        self.assertIn(("spc.price_outlier_10x", 24), g1_map)
        self.assertIn(("gate1.duplicate_sku", 26), g1_map)

        findings_payload = get_run_findings_payload(self.conn, self.resolved_dir, res["run_id"])
        g2_only = findings_payload["aces_pies_coverage"]["gate2_only_findings"]
        self.assertTrue(any(f["check_id"] == "gate2.aces_fitment_coverage" for f in g2_only))
        self.assertEqual(findings_payload["aces_pies_coverage"]["aces_fitment_coverage_pct"], 0.0)

        skus = self._fetch_staged_payloads(res["run_id"])
        self.assertTrue(any(s["part_number_norm"] == "00101A" for s in skus))
        brands = {s["brand_norm"] for s in skus if s["brand_norm"]}
        self.assertIn("STANDARD", brands)
        self.assertIn("CARDONE", brands)
        self.assertTrue(any(bool(s.get("has_interchange")) for s in skus))
        self.assertTrue(res["one_email"]["copy_ready"])
        self.assertIn("BLOCK", res["one_email"]["subject"])

    def test_class_e_spreadsheet_sheet_selection_fitment_and_atp_buffer(self) -> None:
        cfg = load_connector_config(CONNECTORS_DIR / "class-e.json")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=SAMPLES_DIR / "class_e_spreadsheet.xlsx",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["gate2"]["aces_pies_coverage"]["aces_fitment_coverage_pct"], 100.0)

        skus = self._fetch_staged_payloads(res["run_id"])
        self.assertGreater(len(skus), 0)
        for s in skus:
            self.assertEqual(int(s["atp"]), max(0, int(s["qoh"]) - 3))
            self.assertTrue(s["aces_fitment"].get("aces_year"))
            self.assertTrue(s["aces_fitment"].get("aces_make"))
            self.assertTrue(s["aces_fitment"].get("aces_model"))
            self.assertTrue(s["aces_fitment"].get("aces_engine"))

        cfg_no_sheet = copy.deepcopy(cfg)
        cfg_no_sheet["intake"]["sheet_name"] = None
        with self.assertRaises(SheetSelectionRequiredError) as ctx:
            run_pipeline(
                self.conn,
                self.resolved_dir,
                connector_config=cfg_no_sheet,
                input_path=SAMPLES_DIR / "class_e_spreadsheet.xlsx",
                clock=FROZEN_CLOCK,
            )
        self.assertIn("Inventory_2026", ctx.exception.sheets)

    # ------------------------------------------------------------------
    # 3. Fuzzy Header Auto-Proposal & Nearest-Neighbour Diff
    # ------------------------------------------------------------------
    def test_fuzzy_eval_benchmark_and_holdout_headers(self) -> None:
        bench = benchmark_eval_set(EVAL_PATH)
        self.assertEqual(bench["llm_calls"], 0)
        self.assertGreaterEqual(bench["hit_rate"], 0.80)
        self.assertGreaterEqual(bench["hit_rate"], 0.95)

        holdout = [
            ("Part#", ["BP-1001", "BP-1002"], "part_number"),
            ("MfrName", ["BOSCH", "DENSO"], "brand"),
            ("QtyOnHand", ["12", "4"], "qoh"),
            ("Wholesale_Cost_USD", ["29.99", "45.50"], "unit_price"),
            ("CoreFee", ["15.00", "0.00"], "core_charge"),
            ("Veh_Yr", ["2021", "2022"], "aces_year"),
            ("Veh_Mk", ["Ford", "Toyota"], "aces_make"),
            ("Veh_Mdl", ["F-150", "Camry"], "aces_model"),
            ("ReplacementSKU", ["BP-2001", "BP-2002"], "supersession_part"),
            ("CrossRef_PN", ["XR-111", "XR-222"], "interchange_part"),
            ("LastUpdatedUTC", ["2026-12-10T10:00:00Z"], "feed_timestamp"),
            ("DC_Location", ["DC-TX1", "DC-OH2"], "warehouse_code"),
            ("Notes_Ignore", ["internal memo", "batch 4"], "ignore"),
        ]
        hits = sum(
            1
            for hdr, samples, expected in holdout
            if propose_fuzzy_header(hdr, samples)["proposed_field"] == expected
        )
        self.assertGreaterEqual(hits / len(holdout), 0.90)

    def test_resolve_with_memory_masking_and_nearest_connector_diff(self) -> None:
        upsert_supplier(
            self.conn,
            "sup_mem_test",
            "Memory Test Supplier",
            "E",
            now_iso=FROZEN_CLOCK,
        )
        upsert_mapping_memory(
            self.conn,
            "sup_mem_test",
            "legacy_sku",
            "part_number",
            approved_by="alice@autoparts.com",
        )
        rows = [
            {
                "legacy_sku": "P-100",
                "mystery_col_x": f"contact user{i}@secret.example.com sk-abc1234567890",
            }
            for i in range(8)
        ]
        res = resolve_with_memory_and_fuzzy(
            self.conn,
            "sup_mem_test",
            ["legacy_sku", "mystery_col_x"],
            rows,
            {"field_map": {}, "require_human_confirmation_on_unseen": True},
        )
        self.assertEqual(res["llm_calls"], 0)
        self.assertEqual(res["mapping_memory_hits"], 1)
        self.assertEqual(res["resolved_map"]["legacy_sku"], "part_number")
        self.assertTrue(res["requires_confirmation"])
        self.assertEqual(len(res["unseen_proposals"]), 1)
        samples = res["unseen_proposals"][0]["masked_samples"]
        self.assertLessEqual(len(samples), 5)
        joined_samples = " ".join(samples)
        self.assertNotIn("secret.example.com", joined_samples)
        self.assertNotIn("sk-abc1234567890", joined_samples)

        csv_path = Path(self._tmp.name) / "unseen_upload.csv"
        csv_path.write_text(
            "Part#,MfrName,QtyOnHand,Wholesale_Cost_USD,Veh_Yr,Veh_Mk,Veh_Mdl\n"
            "00101-A,BOSCH,10,49.99,2022,Ford,F-150\n",
            encoding="utf-8",
        )
        cfg = copy.deepcopy(load_connector_config(CONNECTORS_DIR / "class-e.json"))
        cfg["connector_id"] = "conn_unseen_test"
        cfg["supplier_id"] = "sup_unseen_test"
        cfg["intake"]["format"] = "csv"
        cfg["intake"]["sheet_name"] = None
        cfg["mapping"]["field_map"] = {}

        pipe_res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_path,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(pipe_res["status"], "AWAITING_MAPPING_CONFIRMATION")
        diff = pipe_res["nearest_connector_diff"]
        self.assertIn("nearest_connector_id", diff)
        self.assertIn("nearest_supplier_class", diff)
        self.assertIn("proposed_field_map_additions", diff)
        self.assertIn("yaml_patch_preview", diff)
        self.assertTrue(diff["nearest_connector_id"])

    # ------------------------------------------------------------------
    # 4. Automotive Aftermarket Depth
    # ------------------------------------------------------------------
    def test_aftermarket_depth_aces_pies_leading_zeros_core_and_self_supersession(self) -> None:
        raw_rows = [
            {
                "part_number": "00101-A",
                "brand": "CARDONE",
                "qoh": "10",
                "unit_price": "50.00",
                "core_charge": "-15.00",
                "aces_year": "2022",
                "aces_make": "Ford",
                "aces_model": "F-150",
                "aces_engine": "5.0L V8",
                "description": "Alternator",
                "pies_category": "Alternators",
                "gtin": "00012345678905",
                "supersession_part": "00101-A",
                "_line_number": 2,
            }
        ]
        norm_preserved = normalize_rows(
            raw_rows,
            {
                "mapping": {
                    "transforms": [
                        "trim_whitespace",
                        "normalize_brand_part",
                        "parse_decimal_price",
                        "isolate_core_charge",
                    ]
                },
                "gates": {"gate2": {"atp_safety_buffer": 2}},
            },
        )
        self.assertEqual(norm_preserved[0]["part_number_norm"], "00101A")
        aces_keys = set(norm_preserved[0]["aces_fitment"].keys())
        pies_keys = set(norm_preserved[0]["pies_specs"].keys())
        self.assertEqual(aces_keys & pies_keys, set())

        norm_stripped = normalize_rows(
            raw_rows,
            {
                "mapping": {
                    "transforms": [
                        "trim_whitespace",
                        "normalize_brand_part",
                        "strip_leading_zeros",
                    ]
                },
                "gates": {"gate2": {"atp_safety_buffer": 2}},
            },
        )
        self.assertEqual(norm_stripped[0]["part_number_norm"], "101A")

        g2 = evaluate_gate2(
            norm_preserved,
            {
                "gates": {
                    "gate2": {
                        "min_aces_fitment_coverage_pct": 80.0,
                        "pies_required_fields": ["part_number", "brand", "unit_price"],
                        "require_core_charge_isolation": True,
                        "duplicate_brand_sku_policy": "block",
                    }
                }
            },
        )
        check_ids = {f["check_id"]: f for f in g2["findings"]}
        self.assertIn("gate2.negative_core_charge", check_ids)
        self.assertEqual(check_ids["gate2.negative_core_charge"]["severity"], "CRITICAL")
        self.assertIn("gate2.self_supersession", check_ids)
        self.assertEqual(check_ids["gate2.self_supersession"]["severity"], "WARNING")

    # ------------------------------------------------------------------
    # 5. Cadence, Stale-Stock Holds & Cross-Run SPC
    # ------------------------------------------------------------------
    def test_cadence_freshness_modes_and_constant_qty_trap(self) -> None:
        base_rows = [
            {
                "part_number": f"PN-{i:03d}",
                "brand": "BOSCH",
                "qoh": "999",
                "unit_price": f"{20 + i}.00",
                "_line_number": i + 2,
            }
            for i in range(20)
        ]

        g1_warn = evaluate_gate1(
            base_rows,
            {
                "transport": {"cadence_hours": 6, "stale_after_hours": 24},
                "gates": {"gate1": {"freshness_mode": "warn_unverifiable", "constant_qty_trap_min_rows": 20}},
            },
            evaluated_at=FROZEN_CLOCK,
        )
        w_map = {f["check_id"]: f for f in g1_warn["findings"]}
        self.assertEqual(w_map["freshness.unverifiable"]["severity"], "WARNING")
        self.assertIn("spc.constant_qty_trap", w_map)

        g1_strict = evaluate_gate1(
            base_rows[:2],
            {
                "transport": {"cadence_hours": 6, "stale_after_hours": 24},
                "gates": {"gate1": {"freshness_mode": "strict"}},
            },
            evaluated_at=FROZEN_CLOCK,
        )
        s_map = {f["check_id"]: f for f in g1_strict["findings"]}
        self.assertEqual(s_map["freshness.unverifiable"]["severity"], "CRITICAL")

        overdue_rows = [dict(r, feed_timestamp="2026-12-10T02:00:00Z") for r in base_rows[:3]]
        g1_overdue = evaluate_gate1(
            overdue_rows,
            {
                "transport": {"cadence_hours": 6, "stale_after_hours": 24},
                "gates": {"gate1": {"warn_on_cadence_overdue": True}},
            },
            evaluated_at=FROZEN_CLOCK,
        )
        o_ids = {f["check_id"]: f for f in g1_overdue["findings"]}
        self.assertIn("gate1.cadence_overdue", o_ids)
        self.assertEqual(o_ids["gate1.cadence_overdue"]["severity"], "WARNING")

        stale_csv = Path(self._tmp.name) / "stale.csv"
        stale_csv.write_text(
            "part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp\n"
            "PN-001,BOSCH,10,25.00,ACES-1001,2026-12-01T00:00:00Z\n",
            encoding="utf-8",
        )
        cfg = copy.deepcopy(load_connector_config(CONNECTORS_DIR / "class-c.json"))
        cfg["connector_id"] = "conn_stale_test"
        cfg["supplier_id"] = "sup_stale_test"
        cfg["intake"]["format"] = "csv"
        cfg["intake"]["json_records_path"] = None
        cfg["mapping"]["field_map"] = {
            "part_number": "part_number",
            "brand": "brand",
            "qoh": "qoh",
            "unit_price": "unit_price",
            "aces_fitment_id": "aces_fitment_id",
            "feed_timestamp": "feed_timestamp",
        }
        stale_res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=stale_csv,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(stale_res["status"], "HELD")
        self.assertEqual(stale_res["verdict"], "BLOCK")
        self.assertTrue(any(f["check_id"] == "gate1.stale_feed" and f["severity"] == "CRITICAL" for f in stale_res["gate1"]["findings"]))

    def test_cross_run_spc_cliff_collapse_and_drift(self) -> None:
        cfg = copy.deepcopy(load_connector_config(CONNECTORS_DIR / "class-c.json"))
        cfg["connector_id"] = "conn_spc_cross"
        cfg["supplier_id"] = "sup_spc_cross"
        cfg["intake"]["format"] = "csv"
        cfg["intake"]["json_records_path"] = None
        cfg["mapping"]["field_map"] = {
            "part_number": "part_number",
            "brand": "brand",
            "qoh": "qoh",
            "unit_price": "unit_price",
            "aces_fitment_id": "aces_fitment_id",
            "feed_timestamp": "feed_timestamp",
        }
        cfg["gates"]["gate1"]["cliff_to_zero_drop_pct"] = 80.0
        cfg["gates"]["gate1"]["sku_collapse_drop_pct"] = 50.0
        cfg["gates"]["gate1"]["distribution_drift_pct"] = 50.0

        run1_csv = Path(self._tmp.name) / "run1.csv"
        lines1 = ["part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp"]
        for i in range(10):
            lines1.append(f"PN-{i:03d},BOSCH,{10 + i},20.00,ACES-{100 + i},2026-12-10T11:30:00Z")
        run1_csv.write_text("\n".join(lines1) + "\n", encoding="utf-8")

        res1 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=run1_csv,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res1["verdict"], "PASS")
        publish_run(
            self.conn,
            self.resolved_dir,
            run1_id := res1["run_id"],
            approved_by="ops@autoparts.com",
            idempotency_key="idem-spc-run1",
            clock=FROZEN_CLOCK,
        )
        self.assertTrue(run1_id)

        run2_csv = Path(self._tmp.name) / "run2.csv"
        lines2 = [
            "part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp",
            "PN-000,BOSCH,0,100.00,ACES-100,2026-12-10T11:45:00Z",
            "PN-001,BOSCH,0,100.00,ACES-101,2026-12-10T11:45:00Z",
            "PN-002,BOSCH,0,100.00,ACES-102,2026-12-10T11:45:00Z",
            "PN-003,BOSCH,0,100.00,ACES-103,2026-12-10T11:45:00Z",
        ]
        run2_csv.write_text("\n".join(lines2) + "\n", encoding="utf-8")

        res2 = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=run2_csv,
            clock="2026-12-10T12:05:00Z",
        )
        g1_ids = {f["check_id"] for f in res2["gate1"]["findings"]}
        self.assertIn("spc.cliff_to_zero", g1_ids)
        self.assertIn("spc.sku_collapse", g1_ids)
        self.assertIn("spc.distribution_drift", g1_ids)

    # ------------------------------------------------------------------
    # 6. Live SinkInterface (RestApiSink, SftpSink, create_sink)
    # ------------------------------------------------------------------
    def test_sink_credentials_rest_sftp_two_key_idempotency_and_rollback(self) -> None:
        with self.assertRaises(SinkError):
            resolve_env_credential("plaintext_secret_123", required=True)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SinkError):
                resolve_env_credential("env:MISSING_SINK_TOKEN", required=True)

        batch1 = NormalizedBatch(
            run_id="run-sink-1",
            supplier_id="sup_sink",
            config_version="1.0.0",
            input_sha256="a" * 64,
            gate1_verdict="PASS",
            gate2_verdict="PASS",
            rows=({"brand_norm": "BOSCH", "part_number_norm": "P1", "qoh": 10},),
            created_at=FROZEN_CLOCK,
        )
        batch2 = NormalizedBatch(
            run_id="run-sink-2",
            supplier_id="sup_sink",
            config_version="1.0.0",
            input_sha256="b" * 64,
            gate1_verdict="PASS",
            gate2_verdict="PASS",
            rows=({"brand_norm": "BOSCH", "part_number_norm": "P2", "qoh": 20},),
            created_at=FROZEN_CLOCK,
        )
        blocked_batch = NormalizedBatch(
            run_id="run-sink-blocked",
            supplier_id="sup_sink",
            config_version="1.0.0",
            input_sha256="c" * 64,
            gate1_verdict="BLOCK",
            gate2_verdict="PASS",
            rows=({"brand_norm": "BOSCH", "part_number_norm": "P3", "qoh": 1},),
            created_at=FROZEN_CLOCK,
        )

        # RestApiSink
        http_calls: list[dict[str, Any]] = []
        http_status = {"code": 200}

        def fake_http(req: Any) -> tuple[int, bytes]:
            http_calls.append(
                {
                    "url": req.full_url,
                    "headers": {k.lower(): v for k, v in req.header_items()},
                    "body": json.loads(req.data.decode("utf-8")),
                }
            )
            return http_status["code"], b'{"ok":true}'

        with patch.dict(os.environ, {"TEST_SINK_TOKEN": "tok-rest-secret"}):
            rest_sink = RestApiSink(
                self.resolved_dir,
                self.conn,
                endpoint="https://catalog.autoparts.example/promote",
                credentials_ref="env:TEST_SINK_TOKEN",
                http_opener=fake_http,
                clock=lambda: FROZEN_CLOCK,
            )
            s1 = rest_sink.stage(batch1)
            s2 = rest_sink.stage(batch2)
            sb = rest_sink.stage(blocked_batch)

            with self.assertRaises(SinkGateError):
                rest_sink.promote(s1.snapshot_id, "k1", approved_by="system")
            with self.assertRaises(SinkGateError):
                rest_sink.promote(sb.snapshot_id, "kb", approved_by="ops@autoparts.com")

            p1 = rest_sink.promote(s1.snapshot_id, "k1", approved_by="ops@autoparts.com")
            self.assertFalse(p1.idempotent_replay)
            self.assertEqual(len(http_calls), 1)
            self.assertEqual(http_calls[0]["headers"]["idempotency-key"], "k1")
            self.assertEqual(http_calls[0]["headers"]["authorization"], "Bearer tok-rest-secret")

            p1_replay = rest_sink.promote(s1.snapshot_id, "k1", approved_by="ops@autoparts.com")
            self.assertTrue(p1_replay.idempotent_replay)
            self.assertEqual(len(http_calls), 1)

            http_status["code"] = 500
            with self.assertRaises(SinkError):
                rest_sink.promote(s2.snapshot_id, "k2-fail", approved_by="ops@autoparts.com")
            row_s2 = self.conn.execute(
                "SELECT status FROM publish_snapshots WHERE snapshot_id = ?;",
                (s2.snapshot_id,),
            ).fetchone()
            self.assertEqual(row_s2["status"], "STAGED")

            http_status["code"] = 200
            rest_sink.promote(s2.snapshot_id, "k2-ok", approved_by="ops@autoparts.com")
            rb = rest_sink.rollback(s1.snapshot_id, approved_by="ops@autoparts.com")
            self.assertEqual(rb.target_snapshot_id, s1.snapshot_id)
            self.assertTrue(any(c["url"].endswith("/rollback") for c in http_calls))

        # SftpSink
        sftp_uploads: list[tuple[str, bytes, str | None]] = []

        def fake_sftp_up(remote_path: str, payload: bytes, cred: str | None) -> str:
            sftp_uploads.append((remote_path, payload, cred))
            return remote_path

        with patch.dict(os.environ, {"TEST_SFTP_PASS": "sftp-secret"}):
            sftp_sink = SftpSink(
                self.resolved_dir,
                self.conn,
                endpoint="sftp://catalog.autoparts.example/feeds",
                credentials_ref="env:TEST_SFTP_PASS",
                sftp_uploader=fake_sftp_up,
                clock=lambda: FROZEN_CLOCK,
            )
            ss1 = sftp_sink.stage(batch1)
            ss2 = sftp_sink.stage(batch2)
            with self.assertRaises(SinkGateError):
                sftp_sink.promote(ss1.snapshot_id, "sftp-sys", approved_by="system")

            sp1 = sftp_sink.promote(ss1.snapshot_id, "sftp-k1", approved_by="ops@autoparts.com")
            self.assertFalse(sp1.idempotent_replay)
            self.assertEqual(len(sftp_uploads), 2)
            self.assertTrue(sftp_uploads[1][0].endswith("/active.json"))

            sp1_replay = sftp_sink.promote(ss1.snapshot_id, "sftp-k1", approved_by="ops@autoparts.com")
            self.assertTrue(sp1_replay.idempotent_replay)
            self.assertEqual(len(sftp_uploads), 2)

            sftp_sink.promote(ss2.snapshot_id, "sftp-k2", approved_by="ops@autoparts.com")
            sftp_sink.rollback(ss1.snapshot_id, approved_by="ops@autoparts.com")
            self.assertTrue(sftp_uploads[-1][0].endswith("/active.json"))
            self.assertIn(b"P1", sftp_uploads[-1][1])

        # create_sink dispatch
        self.assertIsInstance(
            create_sink({"sink": {"type": "file"}}, self.resolved_dir, self.conn),
            FileSink,
        )
        self.assertIsInstance(
            create_sink(
                {"sink": {"type": "rest_api", "endpoint": "https://x.test/api"}},
                self.resolved_dir,
                self.conn,
            ),
            RestApiSink,
        )
        self.assertIsInstance(
            create_sink(
                {"sink": {"type": "sftp", "endpoint": "sftp://x.test/dir"}},
                self.resolved_dir,
                self.conn,
            ),
            SftpSink,
        )

    # ------------------------------------------------------------------
    # 7. Live REST/SFTP Pull & Edge Google Drive Adapters
    # ------------------------------------------------------------------
    def test_live_pull_adapters_and_gdrive_edge(self) -> None:
        with self.assertRaises(ConnectorPullError):
            resolve_credentials_ref("raw_plaintext_token", required=True)

        rest_cfg = {
            "transport": {
                "type": "rest",
                "endpoint": "https://api.supplier.example/catalog.json",
                "credentials_ref": "env:PULL_REST_TOKEN",
            },
            "intake": {"format": "json", "max_upload_mb": 1},
        }
        payload_bytes = b'{"items":[{"sku":"A1"}]}'
        with patch.dict(os.environ, {"PULL_REST_TOKEN": "rest-tok"}):
            pr1 = pull_rest_feed(
                rest_cfg,
                self.resolved_dir,
                http_opener=lambda req: (200, io.BytesIO(payload_bytes)),
                clock=lambda: FROZEN_CLOCK,
            )
            pr2 = pull_connector_feed(
                rest_cfg,
                self.resolved_dir,
                http_opener=lambda req: (200, io.BytesIO(payload_bytes)),
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertFalse(pr1.blob.deduplicated)
            self.assertTrue(pr2.blob.deduplicated)
            self.assertEqual(pr1.blob.sha256, pr2.blob.sha256)

            oversized = b"x" * (1024 * 1024 + 128)
            with self.assertRaises(UploadSizeLimitError):
                pull_rest_feed(
                    rest_cfg,
                    self.resolved_dir,
                    http_opener=lambda req: (200, io.BytesIO(oversized)),
                    clock=lambda: FROZEN_CLOCK,
                )

        sftp_cfg = {
            "transport": {
                "type": "sftp",
                "endpoint": "sftp://sftp.supplier.example/out/feed.csv",
                "credentials_ref": "env:PULL_SFTP_PASS",
            },
            "intake": {"format": "csv", "max_upload_mb": 1},
        }
        with patch.dict(os.environ, {"PULL_SFTP_PASS": "sftp-tok"}):
            sp1 = pull_sftp_feed(
                sftp_cfg,
                self.resolved_dir,
                sftp_fetcher=lambda ep, cred: b"sku,brand\nP1,BOSCH\n",
                clock=lambda: FROZEN_CLOCK,
            )
            sp2 = pull_connector_feed(
                sftp_cfg,
                self.resolved_dir,
                sftp_fetcher=lambda ep, cred: b"sku,brand\nP1,BOSCH\n",
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertEqual(sp1.blob.sha256, sp2.blob.sha256)
            self.assertTrue(sp2.blob.deduplicated)
            with self.assertRaises(UploadSizeLimitError):
                pull_sftp_feed(
                    sftp_cfg,
                    self.resolved_dir,
                    sftp_fetcher=lambda ep, cred: b"y" * (1024 * 1024 + 128),
                    clock=lambda: FROZEN_CLOCK,
                )

        with self.assertRaises(ConnectorPullError):
            pull_connector_feed({"transport": {"type": "upload"}}, self.resolved_dir)

        # Edge Google Drive adapter
        seen_auth: list[str] = []

        def fake_gdrive_http(req: Any) -> tuple[int, bytes]:
            headers = {k.lower(): v for k, v in req.header_items()}
            seen_auth.append(headers.get("authorization", ""))
            if req.method == "POST":
                return 200, b'{"id":"gdrive_file_123"}'
            return 200, b"part_number,brand,qoh,unit_price\n00101-A,BOSCH,5,19.99\n"

        with patch.dict(os.environ, {"GDRIVE_EDGE_SERVICE_TOKEN": "gd-secret-tok"}):
            tmpl_receipt = export_class_e_template(
                "folder_abc",
                "env:GDRIVE_EDGE_SERVICE_TOKEN",
                http_opener=fake_gdrive_http,
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertEqual(tmpl_receipt.file_id, "gdrive_file_123")
            self.assertEqual(len(tmpl_receipt.sha256), 64)

            audit_receipt = export_forensic_receipt(
                {"run_id": "r1", "verdict": "PASS"},
                "folder_abc",
                "env:GDRIVE_EDGE_SERVICE_TOKEN",
                http_opener=fake_gdrive_http,
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertEqual(audit_receipt.file_id, "gdrive_file_123")
            self.assertEqual(audit_receipt.mime_type, "application/json")

            imp = import_feed_from_gdrive(
                "https://drive.google.com/file/d/feed_xyz_99/view",
                self.resolved_dir,
                "env:GDRIVE_EDGE_SERVICE_TOKEN",
                http_opener=fake_gdrive_http,
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertEqual(imp.transport_type, "gdrive_edge")
            self.assertTrue(Path(imp.blob.path).is_file())

            gd_cfg = {
                "transport": {
                    "type": "gdrive_edge",
                    "endpoint": "https://drive.google.com/file/d/feed_xyz_99/view",
                    "credentials_ref": "env:GDRIVE_EDGE_SERVICE_TOKEN",
                },
                "intake": {"format": "csv", "max_upload_mb": 5},
            }
            imp2 = pull_connector_feed(
                gd_cfg,
                self.resolved_dir,
                http_opener=fake_gdrive_http,
                clock=lambda: FROZEN_CLOCK,
            )
            self.assertTrue(imp2.blob.deduplicated)
            self.assertTrue(all(a == "Bearer gd-secret-tok" for a in seen_auth))

            for bad_dir in ("/tmp/OneDrive/DATA_DIR", "/tmp/Google Drive/DATA_DIR"):
                with self.assertRaises(GDriveEdgeError):
                    import_feed_from_gdrive(
                        "feed_xyz_99",
                        bad_dir,
                        "env:GDRIVE_EDGE_SERVICE_TOKEN",
                        http_opener=fake_gdrive_http,
                    )


if __name__ == "__main__":
    unittest.main()
