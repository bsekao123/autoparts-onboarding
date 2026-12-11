"""Stdlib unittest suite for Milestone M7: Bounded Auto-Remediation & Row Quarantine."""

from __future__ import annotations

import copy
import csv
import http.client
import io
import json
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

from onboard.config import get_auto_remediation_policy, load_connector_config  # noqa: E402
from onboard.pipeline import (  # noqa: E402
    get_run_detail,
    get_run_one_email_payload,
    get_run_receipt_payload,
    publish_run,
    run_pipeline,
)
from onboard.server import create_server  # noqa: E402
from onboard.store import SinkGateError, init_store  # noqa: E402

CONNECTORS_DIR = REPO_ROOT / "fixtures" / "connectors"
UI_DIR = REPO_ROOT / "ui"
FROZEN_CLOCK = "2026-12-10T12:00:00Z"


def _make_csv_connector(
    *,
    connector_id: str = "conn_m7_test",
    supplier_id: str = "sup_m7_test",
    field_map: dict[str, str] | None = None,
    freshness_mode: str = "warn_unverifiable",
    min_aces_pct: float = 80.0,
    quarantine_invalid_rows: bool = False,
    max_quarantine_ratio: float = 0.10,
    auto_map_min_confidence: float = 0.90,
    deterministic_normalise: bool = True,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "connector_id": connector_id,
        "supplier_id": supplier_id,
        "supplier_name": "M7 Test Supplier",
        "supplier_class": "E",
        "config_version": "1.0.0",
        "transport": {
            "type": "upload",
            "endpoint": None,
            "credentials_ref": None,
            "cadence_hours": 24,
            "stale_after_hours": 72,
        },
        "intake": {
            "format": "csv",
            "encoding": "utf-8",
            "delimiter": ",",
            "has_header": True,
            "sheet_name": None,
            "max_upload_mb": 50,
        },
        "mapping": {
            "field_map": field_map if field_map is not None else {},
            "brand_aliases": {},
            "transforms": ["trim_whitespace", "normalize_brand_part"],
            "require_human_confirmation_on_unseen": True,
            "llm_max_sample_rows": 5,
        },
        "gates": {
            "gate1": {
                "max_blank_brand_pct": 5.0,
                "price_outlier_median_multiple": 10.0,
                "freshness_mode": freshness_mode,
                "constant_qty_trap_min_rows": 20,
            },
            "gate2": {
                "min_aces_fitment_coverage_pct": min_aces_pct,
                "pies_required_fields": ["part_number", "brand", "unit_price"],
                "atp_safety_buffer": 2,
                "require_core_charge_isolation": True,
                "duplicate_brand_sku_policy": "block",
            },
        },
        "auto_remediation": {
            "auto_map_min_confidence": auto_map_min_confidence,
            "deterministic_normalise": deterministic_normalise,
            "quarantine_invalid_rows": quarantine_invalid_rows,
            "max_quarantine_ratio": max_quarantine_ratio,
        },
        "sink": {
            "type": "file",
            "target_ref": f"published/{supplier_id}/active.json",
            "require_two_key_approval": True,
            "retention_keep_last": 5,
        },
    }


class TestM7BoundedAutoRemediation(unittest.TestCase):
    """Verify M7 auto-mapping, deterministic Stage 4 normalise, row quarantine, and invariants."""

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

    def test_connector_fixtures_declare_m7_policy_defaults(self) -> None:
        for cls in ("a", "b", "c", "d"):
            cfg = load_connector_config(CONNECTORS_DIR / f"class-{cls}.json")
            policy = get_auto_remediation_policy(cfg)
            self.assertEqual(policy["auto_map_min_confidence"], 0.90)
            self.assertTrue(policy["deterministic_normalise"])
            self.assertFalse(policy["quarantine_invalid_rows"])
            self.assertEqual(policy["max_quarantine_ratio"], 0.10)

        cfg_e = load_connector_config(CONNECTORS_DIR / "class-e.json")
        policy_e = get_auto_remediation_policy(cfg_e)
        self.assertEqual(policy_e["auto_map_min_confidence"], 0.90)
        self.assertTrue(policy_e["deterministic_normalise"])
        self.assertTrue(policy_e["quarantine_invalid_rows"])
        self.assertEqual(policy_e["max_quarantine_ratio"], 0.10)

    def test_auto_confirm_high_confidence_vs_low_confidence_and_collision(self) -> None:
        # 1. All unseen headers have alias confidence >= 0.90 and zero collisions -> auto-confirms without pausing
        csv_auto = Path(self._tmp.name) / "auto_high_conf.csv"
        csv_auto.write_text(
            "part_no,brand_name,qty_on_hand,jobber_unit_cost,aces_appid,export_ts_utc\n"
            "SPK-101,BOSCH,12,24.95,ACES-1001,2026-12-10T11:00:00Z\n"
            "SPK-102,DENSO,8,31.50,ACES-1002,2026-12-10T11:00:00Z\n",
            encoding="utf-8",
        )
        cfg = _make_csv_connector(connector_id="conn_m7_auto", supplier_id="sup_m7_auto")
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_auto,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["unseen_headers"], [])
        self.assertEqual(res["auto_mapped_count"], 6)
        sources = {item["source"] for item in res["auto_mapped_fields"]}
        self.assertEqual(sources, {"auto_high_confidence_0.90"})

        # Verify persisted in mapping_memory with system:auto_confidence_0.90
        mem_rows = self.conn.execute(
            "SELECT header_norm, canonical_field, approved_by FROM mapping_memory WHERE supplier_id = ?;",
            ("sup_m7_auto",),
        ).fetchall()
        self.assertEqual(len(mem_rows), 6)
        self.assertTrue(all(r["approved_by"] == "system:auto_confidence_0.90" for r in mem_rows))

        # Verify run detail & forensic receipt expose auto_mapped_count and auto_mapped_fields
        detail = get_run_detail(self.conn, res["run_id"], data_dir=self.resolved_dir)
        self.assertEqual(detail["auto_mapped_count"], 6)
        self.assertEqual(len(detail["auto_mapped_fields"]), 6)
        self.assertTrue(any(e["rule_id"] == "map.auto_high_confidence" for e in detail["remediation_log"]))

        receipt = get_run_receipt_payload(self.conn, res["run_id"])
        self.assertEqual(receipt["auto_mapped_count"], 6)
        self.assertEqual(len(receipt["auto_mapped_fields"]), 6)

        # 2. Low-confidence header (< 0.90) pauses for human confirmation
        csv_low = Path(self._tmp.name) / "low_conf.csv"
        csv_low.write_text(
            "part_no,brand_name,qoh,unit_price,weird_mystery_hdr\n"
            "SPK-101,BOSCH,12,24.95,abc\n",
            encoding="utf-8",
        )
        cfg_low = _make_csv_connector(connector_id="conn_m7_low", supplier_id="sup_m7_low")
        res_low = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_low,
            input_path=csv_low,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_low["status"], "AWAITING_MAPPING_CONFIRMATION")
        self.assertEqual(len(res_low["unseen_headers"]), 1)
        self.assertEqual(res_low["unseen_headers"][0]["raw_header"], "weird_mystery_hdr")
        self.assertTrue(res_low["unseen_headers"][0]["requires_human_confirmation"])

        # 3. Target collision: two >= 0.90 headers proposing the same canonical target ('part_number') MUST pause
        csv_coll = Path(self._tmp.name) / "collision.csv"
        csv_coll.write_text(
            "part_no,vendor_sku,brand,qoh,unit_price,aces_fitment_id\n"
            "SPK-101,V-101,BOSCH,12,24.95,ACES-1001\n",
            encoding="utf-8",
        )
        cfg_coll = _make_csv_connector(connector_id="conn_m7_coll", supplier_id="sup_m7_coll")
        res_coll = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_coll,
            input_path=csv_coll,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_coll["status"], "AWAITING_MAPPING_CONFIRMATION")
        coll_headers = {u["raw_header"] for u in res_coll["unseen_headers"]}
        self.assertEqual(coll_headers, {"part_no", "vendor_sku"})
        for item in res_coll["unseen_headers"]:
            self.assertTrue(item["requires_human_confirmation"])
            self.assertTrue(item.get("collision"))

    def test_stage4_deterministic_normalise_rules_and_ambiguous_date_untouched(self) -> None:
        csv_norm = Path(self._tmp.name) / "deterministic_norm.csv"
        csv_norm.write_text(
            "part_number,brand,qoh,unit_price,description,aces_fitment_id,feed_timestamp\n"
            '  BP-101  ,  moog  ,10,"$24.95","Heavy\u2014Duty \u201cPro\u201d Pad",ACES-101,2026/12/10\n'
            'BP-102,brembo,8,"1,420.00","Brake â€™Kitâ€œ â€” Pro",ACES-102,2026-12-10 11:30:00\n'
            "BP-103,denso,15,€35.50,Spark Plug,ACES-103,12/25/2026\n",
            encoding="utf-8",
        )
        cfg = _make_csv_connector(
            connector_id="conn_m7_norm",
            supplier_id="sup_m7_norm",
            freshness_mode="strict",
        )
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_norm,
            clock="2026-12-25T12:00:00Z",
        )
        self.assertEqual(res["status"], "COMPLETED")
        self.assertIn(res["verdict"], ("PASS", "WARN"))

        rule_ids = {entry["rule_id"] for entry in res["remediation_log"]}
        for expected_rule in (
            "norm.strip_whitespace",
            "norm.currency_symbol_strip",
            "norm.brand_uppercase",
            "norm.cp1252_repair",
            "norm.iso8601_utc",
        ):
            self.assertIn(expected_rule, rule_ids)

        # Verify normalized staged rows contain uppercase brands, clean numeric prices, repaired ASCII, strict UTC ISO
        staged = self.conn.execute(
            "SELECT brand_norm, unit_price, payload_json FROM staged_skus WHERE run_id = ? ORDER BY part_number_norm;",
            (res["run_id"],),
        ).fetchall()
        self.assertEqual(len(staged), 3)
        payloads = {json.loads(r["payload_json"])["part_number_raw"]: json.loads(r["payload_json"]) for r in staged}
        self.assertEqual(payloads["BP-101"]["brand_raw"], "MOOG")
        self.assertAlmostEqual(payloads["BP-101"]["unit_price"], 24.95)
        self.assertEqual(payloads["BP-101"]["description"], 'Heavy--Duty "Pro" Pad')
        self.assertEqual(payloads["BP-101"]["feed_timestamp"], "2026-12-10T00:00:00Z")

        self.assertEqual(payloads["BP-102"]["brand_raw"], "BREMBO")
        self.assertAlmostEqual(payloads["BP-102"]["unit_price"], 1420.0)
        self.assertEqual(payloads["BP-102"]["description"], "Brake 'Kit\" -- Pro")
        self.assertEqual(payloads["BP-102"]["feed_timestamp"], "2026-12-10T11:30:00Z")

        self.assertEqual(payloads["BP-103"]["brand_raw"], "DENSO")
        self.assertAlmostEqual(payloads["BP-103"]["unit_price"], 35.5)
        self.assertEqual(payloads["BP-103"]["feed_timestamp"], "2026-12-25T00:00:00Z")

        # Ambiguous date (03/04/2026) must remain untouched for Gate 1 -> freshness.unverifiable under strict mode
        csv_ambig = Path(self._tmp.name) / "ambiguous_date.csv"
        csv_ambig.write_text(
            "part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp\n"
            "BP-201,MOOG,10,24.95,ACES-201,03/04/2026\n",
            encoding="utf-8",
        )
        res_ambig = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_ambig,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_ambig["verdict"], "BLOCK")
        self.assertTrue(
            any(f["check_id"] == "freshness.unverifiable" for f in res_ambig["gate1"]["findings"])
        )
        self.assertFalse(
            any(e["rule_id"] == "norm.iso8601_utc" for e in res_ambig["remediation_log"])
        )

    def test_row_quarantine_under_cap_warns_and_publishes_vs_over_cap_blocks(self) -> None:
        # 1 bad row out of 12 (8.33% <= 10%) -> quarantined, WARN verdict, valid 11 rows publishable
        csv_12 = Path(self._tmp.name) / "quarantine_1_of_12.csv"
        lines = ["part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp"]
        for i in range(1, 12):
            lines.append(f"PN-{i:03d},BOSCH,{10 + i},25.00,ACES-{100 + i},2026-12-10T11:00:00Z")
        # Row 12 (line 13): invalid zero price
        lines.append("PN-BAD,BOSCH,5,0.00,ACES-999,2026-12-10T11:00:00Z")
        csv_12.write_text("\n".join(lines) + "\n", encoding="utf-8")

        cfg = _make_csv_connector(
            connector_id="conn_m7_quar",
            supplier_id="sup_m7_quar",
            quarantine_invalid_rows=True,
            max_quarantine_ratio=0.10,
        )
        res = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_12,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res["verdict"], "WARN")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(res["quarantined_count"], 1)
        self.assertTrue(res["quarantine_available"])
        self.assertEqual(res["normalized_sku_count"], 11)

        q_path = Path(res["quarantine_csv_path"])
        self.assertTrue(q_path.is_file())
        with q_path.open("r", encoding="utf-8", newline="") as fh:
            q_rows = list(csv.DictReader(fh))
        self.assertEqual(len(q_rows), 1)
        self.assertEqual(q_rows[0]["part_number"], "PN-BAD")
        self.assertEqual(int(q_rows[0]["quarantine_line"]), 13)
        self.assertIn("gate1.non_positive_price", q_rows[0]["quarantine_check_id"])
        self.assertTrue(q_rows[0]["quarantine_reason"])

        # One-Email diagnostic must include Quarantined Rows Summary
        one_email = get_run_one_email_payload(self.conn, self.resolved_dir, res["run_id"])
        self.assertIn("Quarantined Rows Summary", one_email["body_text"])
        self.assertIn(f"/api/runs/{res['run_id']}/quarantine.csv", one_email["body_text"])

        # Valid 11 rows can proceed through Two-Key Publish!
        pub = publish_run(
            self.conn,
            self.resolved_dir,
            res["run_id"],
            idempotency_key="m7-quar-pub-1",
            approved_by="alice",
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(pub["what"], "PUBLISH")
        self.assertEqual(pub["sku_count"], 11)

        # 3 bad rows out of 10 (30% > 10% cap) -> fail-closed BLOCK, NO quarantine file
        csv_10 = Path(self._tmp.name) / "quarantine_3_of_10.csv"
        lines_10 = ["part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp"]
        for i in range(1, 8):
            lines_10.append(f"OK-{i:03d},BOSCH,10,25.00,ACES-{200 + i},2026-12-10T11:00:00Z")
        lines_10.append("BAD-1,BOSCH,-4,25.00,ACES-301,2026-12-10T11:00:00Z")
        lines_10.append("BAD-2,BOSCH,5,0.00,ACES-302,2026-12-10T11:00:00Z")
        lines_10.append("BAD-3,BOSCH,5,-12.00,ACES-303,2026-12-10T11:00:00Z")
        csv_10.write_text("\n".join(lines_10) + "\n", encoding="utf-8")

        res_over = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg,
            input_path=csv_10,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_over["verdict"], "BLOCK")
        self.assertEqual(res_over["status"], "HELD")
        self.assertEqual(res_over["quarantined_count"], 0)
        self.assertFalse(res_over["quarantine_available"])
        self.assertIsNone(res_over["quarantine_csv_path"])

        with self.assertRaises(SinkGateError):
            publish_run(
                self.conn,
                self.resolved_dir,
                res_over["run_id"],
                idempotency_key="m7-overcap-blocked",
                approved_by="alice",
                clock=FROZEN_CLOCK,
            )

    def test_hard_catalog_safety_invariants_never_auto_fixed(self) -> None:
        # (a) Negative qty and (b) Zero/negative/unparseable price are NEVER auto-corrected
        csv_bad = Path(self._tmp.name) / "hard_invariants.csv"
        csv_bad.write_text(
            "part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp\n"
            "INV-1,BOSCH,-5,$0.00,ACES-1,2026-12-10T11:00:00Z\n"
            "INV-2,BOSCH,10,-$15.00,ACES-2,2026-12-10T11:00:00Z\n"
            "INV-3,BOSCH,10,$TBD,ACES-3,2026-12-10T11:00:00Z\n",
            encoding="utf-8",
        )
        cfg_strict = _make_csv_connector(
            connector_id="conn_m7_inv",
            supplier_id="sup_m7_inv",
            quarantine_invalid_rows=False,
            deterministic_normalise=True,
        )
        res_bad = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_strict,
            input_path=csv_bad,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_bad["verdict"], "BLOCK")
        g1_ids = {f["check_id"] for f in res_bad["gate1"]["findings"]}
        self.assertIn("gate1.negative_qty", g1_ids)
        self.assertIn("gate1.non_positive_price", g1_ids)
        self.assertFalse(
            any(e["rule_id"] == "norm.currency_symbol_strip" for e in res_bad["remediation_log"])
        )

        # (c) 10x SPC price anomaly is NEVER auto-fixed or silenced
        csv_spc = Path(self._tmp.name) / "spc_invariant.csv"
        csv_spc.write_text(
            "part_number,brand,qoh,unit_price,aces_fitment_id,feed_timestamp\n"
            "SPC-1,BOSCH,10,20.00,ACES-1,2026-12-10T11:00:00Z\n"
            "SPC-2,BOSCH,10,22.00,ACES-2,2026-12-10T11:00:00Z\n"
            "SPC-3,BOSCH,10,21.00,ACES-3,2026-12-10T11:00:00Z\n"
            "SPC-4,BOSCH,10,250.00,ACES-4,2026-12-10T11:00:00Z\n",
            encoding="utf-8",
        )
        res_spc = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_strict,
            input_path=csv_spc,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_spc["verdict"], "WARN")
        self.assertTrue(
            any(b["check_id"] == "spc.price_outlier_10x" for b in res_spc["gate1"]["spc_anomalies"])
        )

        # (d) Low-confidence (< 0.90) ACES/PIES fitment mapping NEVER auto-accepts (even if threshold lowered)
        csv_aces = Path(self._tmp.name) / "low_conf_aces.csv"
        csv_aces.write_text(
            "part_number,brand,qoh,unit_price,veh_yr,feed_timestamp\n"
            "AC-1,BOSCH,10,25.00,2022,2026-12-10T11:00:00Z\n",
            encoding="utf-8",
        )
        cfg_low_thresh = copy.deepcopy(cfg_strict)
        cfg_low_thresh["connector_id"] = "conn_m7_aces_guard"
        cfg_low_thresh["supplier_id"] = "sup_m7_aces_guard"
        cfg_low_thresh["auto_remediation"]["auto_map_min_confidence"] = 0.50
        res_aces = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_low_thresh,
            input_path=csv_aces,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_aces["status"], "AWAITING_MAPPING_CONFIRMATION")
        self.assertEqual(res_aces["unseen_headers"][0]["raw_header"], "veh_yr")

        # (e) Strict missing timestamp NEVER auto-fixed or bypassed by quarantine
        csv_no_ts = Path(self._tmp.name) / "strict_missing_ts.csv"
        lines_ts = ["part_number,brand,qoh,unit_price,aces_fitment_id"]
        for i in range(1, 12):
            lines_ts.append(f"TS-{i:03d},BOSCH,10,25.00,ACES-{i}")
        lines_ts.append("TS-BAD,BOSCH,10,0.00,ACES-99")
        csv_no_ts.write_text("\n".join(lines_ts) + "\n", encoding="utf-8")

        cfg_ts = _make_csv_connector(
            connector_id="conn_m7_strict_ts",
            supplier_id="sup_m7_strict_ts",
            freshness_mode="strict",
            quarantine_invalid_rows=True,
        )
        res_ts = run_pipeline(
            self.conn,
            self.resolved_dir,
            connector_config=cfg_ts,
            input_path=csv_no_ts,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(res_ts["verdict"], "BLOCK")
        self.assertEqual(res_ts["quarantined_count"], 0)
        self.assertTrue(
            any(
                f["check_id"] == "freshness.unverifiable" and f["severity"] == "CRITICAL"
                for f in res_ts["gate1"]["findings"]
            )
        )


class TestM7LiveHTTPAndUI(unittest.TestCase):
    """Verify live HTTP quarantine CSV endpoint, multipart override, and dark-mode UI controls."""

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

    def _post_multipart(
        self,
        path: str,
        fields: dict[str, str],
        file_part: tuple[str, bytes] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        boundary = "----M7TestBoundary42f8"
        chunks: list[bytes] = []
        for k, v in fields.items():
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                    f"{v}\r\n"
                ).encode("utf-8")
            )
        if file_part is not None:
            fname, content = file_part
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'
                    f"Content-Type: text/csv\r\n\r\n"
                ).encode("utf-8")
                + content
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(chunks)

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                "POST",
                path,
                body=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Content-Length": str(len(body)),
                },
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def _get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, resp.read()
        except urllib.error.HTTPError as err:
            hdrs = {k.lower(): v for k, v in err.headers.items()}
            return err.code, hdrs, err.read()

    def test_http_quarantine_csv_override_and_ui_elements(self) -> None:
        # 1. Verify UI HTML contains #chk-quarantine-rows and #btn-download-quarantine
        st_html, _, raw_html = self._get("/")
        self.assertEqual(st_html, 200)
        html = raw_html.decode("utf-8")
        self.assertIn('id="chk-quarantine-rows"', html)
        self.assertIn('id="m7-remediation-summary"', html)
        self.assertIn('id="m7-remediation-badges"', html)
        self.assertIn('id="btn-download-quarantine"', html)

        # Verify /api/connectors exposes Class E default = true and Class D default = false
        st_conn, _, raw_conn = self._get("/api/connectors")
        self.assertEqual(st_conn, 200)
        by_id = {c["connector_id"]: c for c in json.loads(raw_conn.decode("utf-8"))["connectors"]}
        self.assertTrue(by_id["conn_class_e_spreadsheet"]["auto_remediation"]["quarantine_invalid_rows"])
        self.assertFalse(by_id["conn_class_d_legacy_flat"]["auto_remediation"]["quarantine_invalid_rows"])

        # 2. Upload 12-row CSV with 1 bad price row (8.3% <= 10%)
        lines = ["part_number,brand,qoh,unit_price,core_charge,aces_year,aces_make,aces_model,aces_engine"]
        for i in range(1, 12):
            lines.append(f"HTTP-{i:03d},moog,{10 + i},$24.95,0.00,2022,Ford,F-150,5.0L V8")
        lines.append("HTTP-BAD,moog,5,0.00,0.00,2022,Ford,F-150,5.0L V8")
        csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")

        st_up, up = self._post_multipart(
            "/api/uploads",
            {"supplier_id": "sup_independent_garage_xlsx"},
            file_part=("m7_http_quarantine.csv", csv_bytes),
        )
        self.assertEqual(st_up, 201)

        # Start run via multipart FormData with quarantine_invalid_rows="true"
        st_run, run_res = self._post_multipart(
            "/api/runs",
            {
                "supplier_id": "sup_independent_garage_xlsx",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up["blob_sha256"],
                "filename": up["filename"],
                "quarantine_invalid_rows": "true",
            },
        )
        self.assertEqual(st_run, 202, run_res)
        self.assertEqual(run_res["verdict"], "WARN")
        self.assertEqual(run_res["quarantined_count"], 1)
        self.assertTrue(run_res["quarantine_available"])
        run_id = run_res["run_id"]

        # GET /api/runs/<run_id> returns remediation_log, auto_mapped_fields, quarantined_count, quarantine_available
        st_det, _, raw_det = self._get(f"/api/runs/{run_id}")
        self.assertEqual(st_det, 200)
        detail = json.loads(raw_det.decode("utf-8"))
        self.assertEqual(detail["quarantined_count"], 1)
        self.assertTrue(detail["quarantine_available"])
        self.assertIsInstance(detail["remediation_log"], list)
        self.assertIsInstance(detail["auto_mapped_fields"], list)
        self.assertTrue(any(e["rule_id"] == "norm.brand_uppercase" for e in detail["remediation_log"]))
        self.assertTrue(any(e["rule_id"] == "norm.currency_symbol_strip" for e in detail["remediation_log"]))

        # GET /api/runs/<run_id>/quarantine.csv returns text/csv attachment with rejected row
        st_q, q_hdrs, q_raw = self._get(f"/api/runs/{run_id}/quarantine.csv")
        self.assertEqual(st_q, 200)
        self.assertIn("text/csv", q_hdrs.get("content-type", ""))
        self.assertIn(f"{run_id}_rejected_rows.csv", q_hdrs.get("content-disposition", ""))
        parsed_q = list(csv.DictReader(io.StringIO(q_raw.decode("utf-8"))))
        self.assertEqual(len(parsed_q), 1)
        self.assertEqual(parsed_q[0]["part_number"], "HTTP-BAD")
        self.assertEqual(int(parsed_q[0]["quarantine_line"]), 13)
        self.assertIn("gate1.non_positive_price", parsed_q[0]["quarantine_check_id"])

        # 3. Override quarantine_invalid_rows="false" on Class E -> BLOCK and 404 on quarantine.csv
        st_run_off, run_off = self._post_multipart(
            "/api/runs",
            {
                "supplier_id": "sup_independent_garage_xlsx",
                "connector_id": "conn_class_e_spreadsheet",
                "blob_sha256": up["blob_sha256"],
                "filename": up["filename"],
                "quarantine_invalid_rows": "false",
            },
        )
        self.assertEqual(st_run_off, 202, run_off)
        self.assertEqual(run_off["verdict"], "BLOCK")
        self.assertEqual(run_off["quarantined_count"], 0)
        self.assertFalse(run_off["quarantine_available"])

        st_404, _, raw_404 = self._get(f"/api/runs/{run_off['run_id']}/quarantine.csv")
        self.assertEqual(st_404, 404)
        err_404 = json.loads(raw_404.decode("utf-8"))
        self.assertEqual(err_404["error_code"], "QUARANTINE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
