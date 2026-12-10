"""Regression tests for all 13 historical bugs and /learn AST/policy guardrails."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import http.client
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import tasks  # noqa: E402
from onboard.checks.gate1_checks import evaluate_gate1  # noqa: E402
from onboard.checks.gate2_checks import evaluate_gate2  # noqa: E402
from onboard.gates.report import render_deterministic_report  # noqa: E402
from onboard.intake.connectors import (  # noqa: E402
    ConnectorPullError,
    resolve_credentials_ref,
)
from onboard.intake.parsers import parse_feed_file  # noqa: E402
from onboard.intake.sniff import sniff_bytes  # noqa: E402
from onboard.intake.xml_reader import parse_xml  # noqa: E402
from onboard.normalize.canonical import normalize_rows  # noqa: E402
from onboard.normalize.mapper import apply_mapping_to_rows  # noqa: E402
from onboard.normalize.transforms import isolate_core_charge  # noqa: E402
from onboard.pipeline import (  # noqa: E402
    _load_previous_run_stats,
    get_run_findings_payload,
    get_run_one_email_payload,
    run_pipeline,
)
from onboard.server import create_server  # noqa: E402
from onboard.store import (  # noqa: E402
    FileSink,
    NormalizedBatch,
    SinkError,
    connect_db,
    init_store,
    resolve_env_credential,
    upsert_connector,
    upsert_supplier,
)

FIXTURES_HOSTILE = REPO_ROOT / "fixtures" / "hostile"
FIXTURES_CONNECTORS = REPO_ROOT / "fixtures" / "connectors"


def _load_connector(name: str) -> dict[str, Any]:
    path = FIXTURES_CONNECTORS / name
    return json.loads(path.read_text(encoding="utf-8-sig").lstrip("\ufeff"))


def _make_base_connector(
    supplier_id: str = "sup_reg_test",
    connector_id: str = "conn_reg_test",
    *,
    fmt: str = "csv",
    delimiter: str | None = ",",
    min_aces_pct: float = 0.0,
    freshness_mode: str = "warn_unverifiable",
    warn_on_cadence_overdue: bool = False,
    cadence_hours: float = 24.0,
    stale_after_hours: float = 72.0,
) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "connector_id": connector_id,
        "supplier_id": supplier_id,
        "supplier_name": f"Regression {supplier_id}",
        "supplier_class": "E",
        "config_version": "1.0.0",
        "transport": {
            "type": "upload",
            "endpoint": None,
            "credentials_ref": None,
            "cadence_hours": cadence_hours,
            "stale_after_hours": stale_after_hours,
        },
        "intake": {
            "format": fmt,
            "encoding": "auto",
            "delimiter": delimiter,
            "has_header": True,
            "sheet_name": None,
            "xml_record_tag": None,
            "xml_root_timestamp_attr": None,
            "json_records_path": None,
            "max_upload_mb": 50,
        },
        "mapping": {
            "field_map": {
                "part_number": "part_number",
                "brand": "brand",
                "qoh": "qoh",
                "unit_price": "unit_price",
                "core_charge": "core_charge",
                "feed_timestamp": "feed_timestamp",
                "aces_year": "aces_year",
                "aces_make": "aces_make",
                "aces_model": "aces_model",
                "aces_engine": "aces_engine",
                "aces_fitment_id": "aces_fitment_id",
            },
            "brand_aliases": {},
            "transforms": [
                "strip_bom",
                "trim_whitespace",
                "normalize_brand_part",
                "parse_decimal_price",
                "isolate_core_charge",
                "coerce_int_qty",
            ],
            "require_human_confirmation_on_unseen": False,
            "llm_max_sample_rows": 5,
        },
        "gates": {
            "gate1": {
                "max_blank_brand_pct": 5.0,
                "price_outlier_median_multiple": 10.0,
                "freshness_mode": freshness_mode,
                "warn_on_cadence_overdue": warn_on_cadence_overdue,
                "constant_qty_trap_min_rows": 20,
                "cliff_to_zero_drop_pct": 80.0,
                "sku_collapse_drop_pct": 50.0,
            },
            "gate2": {
                "min_aces_fitment_coverage_pct": min_aces_pct,
                "pies_required_fields": ["part_number", "brand", "unit_price"],
                "atp_safety_buffer": 2,
                "require_core_charge_isolation": True,
                "duplicate_brand_sku_policy": "block",
            },
        },
        "sink": {
            "type": "file",
            "target_ref": f"published/{supplier_id}/active.json",
            "require_two_key_approval": True,
            "retention_keep_last": 5,
        },
    }


class TestHistoricalRegressions(unittest.TestCase):
    """Named regression suite covering all 13 historical bugs and /learn guardrails."""

    def setUp(self) -> None:
        self._prev_llm = os.environ.get("ONBOARD_LLM_ENABLED")
        os.environ["ONBOARD_LLM_ENABLED"] = "0"

    def tearDown(self) -> None:
        if self._prev_llm is None:
            os.environ.pop("ONBOARD_LLM_ENABLED", None)
        else:
            os.environ["ONBOARD_LLM_ENABLED"] = self._prev_llm

    def test_reg01_utf8_bom_stripping_and_ast_rule1(self) -> None:
        """REG-01: UTF-8 BOM CSV & BOM-prefixed config load cleanly; AST Rule 1 catches bad YAML reads without binary false-positives."""
        bom_csv = FIXTURES_HOSTILE / "01_utf8_bom_csv.csv"
        parsed = parse_feed_file(bom_csv)
        self.assertTrue(parsed.sniff.has_bom)
        self.assertEqual(parsed.sniff.detected_encoding, "utf-8-sig")
        for header in parsed.headers:
            self.assertFalse(header.startswith("\ufeff"), f"BOM leaked into header: {header!r}")
        self.assertGreater(len(parsed.rows), 0)
        for row in parsed.rows:
            for k, v in row.items():
                if isinstance(k, str):
                    self.assertFalse(k.startswith("\ufeff"))
                if isinstance(v, str):
                    self.assertFalse(v.startswith("\ufeff"))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bom_connector.json"
            raw_json = json.dumps({"connector_id": "c1", "supplier_id": "s1"}).encode("utf-8")
            cfg_path.write_bytes(b"\xef\xbb\xbf" + raw_json)
            loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig").lstrip("\ufeff"))
            self.assertEqual(loaded["connector_id"], "c1")

        bad_yaml_src = (
            "from pathlib import Path\n"
            "def load_yaml(p: Path):\n"
            "    return Path('connector.yaml').read_text(encoding='utf-8')\n"
        )
        violations = tasks.lint_source("onboarding-pipeline/onboard/intake/bad_reader.py", bad_yaml_src)
        self.assertTrue(
            any("[Rule 1]" in v for v in violations),
            f"Expected Rule 1 violation for utf-8 YAML read without utf-8-sig/lstrip, got: {violations}",
        )

        binary_read_src = (
            "from pathlib import Path\n"
            "def read_blob(p: Path) -> bytes:\n"
            "    with open(p, 'rb') as f:\n"
            "        return f.read()\n"
        )
        bin_violations = tasks.lint_source("onboarding-pipeline/onboard/intake/bin_reader.py", binary_read_src)
        self.assertEqual(bin_violations, [], f"Unexpected violation on binary 'rb' open: {bin_violations}")

    def test_reg02_freshness_unverifiable_loud_warning(self) -> None:
        """REG-02: Missing feed_timestamp emits named freshness.unverifiable warning loudly."""
        cfg = _make_base_connector(freshness_mode="warn_unverifiable")
        rows = [
            {
                "_line_number": 2,
                "part_number": "BP-100",
                "brand": "ACME",
                "qoh": "10",
                "unit_price": "25.00",
            }
        ]
        res = evaluate_gate1(rows, cfg, evaluated_at="2026-12-10T12:00:00Z")
        check_ids = [f["check_id"] for f in res["findings"]]
        self.assertIn("freshness.unverifiable", check_ids)
        unverif = next(f for f in res["findings"] if f["check_id"] == "freshness.unverifiable")
        self.assertEqual(unverif["severity"], "WARNING")
        self.assertEqual(res["verdict"], "WARN")

    def test_reg03_str_row_coercion_safety(self) -> None:
        """REG-03: Non-string cell values (int, float, bool, None) coerce cleanly without crashing."""
        cfg = _make_base_connector(min_aces_pct=0.0)
        raw_rows = [
            {
                "_line_number": 2,
                "part_number": 12345,
                "brand": "BENDIX",
                "qoh": 14,
                "unit_price": 49.95,
                "core_charge": 5.0,
                "feed_timestamp": "2026-12-10T11:00:00Z",
                "extra_bool": True,
                "extra_none": None,
            }
        ]
        mapped = apply_mapping_to_rows(
            raw_rows,
            {
                "part_number": "part_number",
                "brand": "brand",
                "qoh": "qoh",
                "unit_price": "unit_price",
                "core_charge": "core_charge",
                "feed_timestamp": "feed_timestamp",
            },
        )
        self.assertIsInstance(mapped[0]["part_number"], str)
        self.assertIsInstance(mapped[0]["qoh"], str)
        g1 = evaluate_gate1(mapped, cfg, evaluated_at="2026-12-10T12:00:00Z")
        self.assertEqual(g1["critical_count"], 0)
        norm = normalize_rows(mapped, cfg)
        self.assertEqual(len(norm), 1)
        g2 = evaluate_gate2(norm, cfg)
        self.assertEqual(g2["verdict"], "PASS")

    def test_reg04_xml_distinct_child_tag_scoring(self) -> None:
        """REG-04: XML distinct-child-tag scoring selects true record tag over repeated shallow meta tags."""
        xml_path = FIXTURES_HOSTILE / "09_xml_root_timestamp_distinct_tags.xml"
        headers, rows, chosen_tag = parse_xml(xml_path.read_bytes())
        self.assertTrue(len(rows) >= 2)
        self.assertIn("part_number", headers)
        self.assertNotEqual(chosen_tag, "meta")

        adversarial_xml = (
            '<feed generated_at="2026-12-10T11:30:00Z">'
            + "".join(f"<meta><key>k{i}</key></meta>" for i in range(12))
            + "<part><part_number>P-1</part_number><brand>MOOG</brand><qoh>8</qoh>"
            "<unit_price>19.50</unit_price><description>Ball Joint</description></part>"
            + "<part><part_number>P-2</part_number><brand>MOOG</brand><qoh>4</qoh>"
            "<unit_price>22.00</unit_price><description>Tie Rod</description></part>"
            + "</feed>"
        )
        adv_headers, adv_rows, adv_tag = parse_xml(adversarial_xml)
        self.assertEqual(adv_tag, "part")
        self.assertEqual(len(adv_rows), 2)
        self.assertIn("part_number", adv_headers)

    def test_reg05_xml_root_attribute_lifting(self) -> None:
        """REG-05: Root XML @generated_at attribute is lifted into row context for freshness check."""
        xml_path = FIXTURES_HOSTILE / "09_xml_root_timestamp_distinct_tags.xml"
        headers, rows, _ = parse_xml(xml_path.read_bytes())
        self.assertIn("@generated_at", headers)
        self.assertTrue(all(r.get("@generated_at") for r in rows))
        root_ts = rows[0]["@generated_at"]

        cfg = _make_base_connector(fmt="xml", delimiter=None, freshness_mode="strict")
        cfg["mapping"]["field_map"]["@generated_at"] = "feed_timestamp"
        mapped = apply_mapping_to_rows(rows, cfg["mapping"]["field_map"])
        g1 = evaluate_gate1(mapped, cfg, evaluated_at=root_ts)
        check_ids = [f["check_id"] for f in g1["findings"]]
        self.assertNotIn("freshness.unverifiable", check_ids)
        self.assertNotIn("gate1.stale_feed", check_ids)

    def test_reg06_gate2_identity_mapping_canonical_validation(self) -> None:
        """REG-06: Gate 2 validates normalized canonical rows via identity mapping without double-remapping."""
        cfg = _make_base_connector(min_aces_pct=0.0)
        canonical_rows = [
            {
                "_line_number": 2,
                "brand": "CARDONE",
                "brand_norm": "CARDONE",
                "part_number": "18-4012",
                "part_number_norm": "184012",
                "sku": "CARDONE:184012",
                "qoh": 10,
                "atp": 8,
                "unit_price": 64.5,
                "core_charge": 15.0,
                "has_fitment": False,
                "pies_complete": True,
                "has_supersession": False,
                "has_interchange": False,
            }
        ]
        g2 = evaluate_gate2(canonical_rows, cfg)
        self.assertEqual(g2["verdict"], "PASS")
        self.assertEqual(g2["critical_count"], 0)
        self.assertEqual(canonical_rows[0]["brand_norm"], "CARDONE")
        self.assertEqual(canonical_rows[0]["part_number_norm"], "184012")
        self.assertEqual(canonical_rows[0]["unit_price"], 64.5)
        self.assertEqual(canonical_rows[0]["core_charge"], 15.0)
        self.assertEqual(canonical_rows[0]["atp"], 8)

    def test_reg07_gate2_only_findings_rendering(self) -> None:
        """REG-07: Clean Gate 1 feed with 0% ACES fitment surfaces gate2.aces_fitment_coverage across all outputs."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            _, conn = init_store(data_dir)
            try:
                feed_path = Path(tmp) / "clean_no_fitment.csv"
                feed_path.write_text(
                    "part_number,brand,qoh,unit_price,feed_timestamp\n"
                    "BP-100,BENDIX,12,42.50,2026-12-10T11:30:00Z\n"
                    "BP-101,BENDIX,8,31.00,2026-12-10T11:30:00Z\n",
                    encoding="utf-8",
                )
                cfg = _make_base_connector(
                    supplier_id="sup_reg07",
                    connector_id="conn_reg07",
                    min_aces_pct=80.0,
                )
                res = run_pipeline(
                    conn,
                    data_dir,
                    connector_config=cfg,
                    input_path=feed_path,
                    clock="2026-12-10T12:00:00Z",
                    llm_enabled=False,
                )
                self.assertEqual(res["gate1"]["verdict"], "PASS")
                self.assertEqual(res["gate2"]["verdict"], "BLOCK")

                g2_only = res["gate2"]["aces_pies_coverage"]["gate2_only_findings"]
                self.assertTrue(
                    any(f["check_id"] == "gate2.aces_fitment_coverage" for f in g2_only),
                    f"Missing gate2.aces_fitment_coverage in gate2_only_findings: {g2_only}",
                )

                findings_payload = get_run_findings_payload(conn, data_dir, res["run_id"])
                payload_g2_only = findings_payload["aces_pies_coverage"]["gate2_only_findings"]
                self.assertTrue(
                    any(f["check_id"] == "gate2.aces_fitment_coverage" for f in payload_g2_only)
                )

                one_email = get_run_one_email_payload(conn, data_dir, res["run_id"])
                self.assertIn("gate2.aces_fitment_coverage", one_email["body_text"])
                self.assertEqual(one_email["aces_fitment_coverage_pct"], 0.0)

                self.assertIn("gate2.aces_fitment_coverage", res["report_text"])
            finally:
                conn.close()

    def test_reg08_crlf_line_endings_and_regex_matching(self) -> None:
        """REG-08: CRLF fixture strips \\r cleanly so SKUs, brands, and prices match LF identically."""
        crlf_path = FIXTURES_HOSTILE / "08_crlf_line_endings.csv"
        parsed_crlf = parse_feed_file(crlf_path)
        self.assertEqual(parsed_crlf.sniff.line_ending, "\r\n")
        for row in parsed_crlf.rows:
            for k, v in row.items():
                if isinstance(k, str):
                    self.assertNotIn("\r", k)
                if isinstance(v, str):
                    self.assertNotIn("\r", v)

        with tempfile.TemporaryDirectory() as tmp:
            lf_path = Path(tmp) / "lf_copy.csv"
            lf_bytes = crlf_path.read_bytes().replace(b"\r\n", b"\n")
            lf_path.write_bytes(lf_bytes)
            parsed_lf = parse_feed_file(lf_path)

            self.assertEqual(parsed_crlf.headers, parsed_lf.headers)
            self.assertEqual(len(parsed_crlf.rows), len(parsed_lf.rows))
            for r_crlf, r_lf in zip(parsed_crlf.rows, parsed_lf.rows):
                self.assertEqual(r_crlf["_raw_values"], r_lf["_raw_values"])

    def test_reg09_multisheet_xlsx_http_422_and_selection(self) -> None:
        """REG-09: Multi-sheet XLSX returns HTTP 422 SHEET_SELECTION_REQUIRED without selected_sheet, 202 with it."""
        xlsx_path = FIXTURES_HOSTILE / "06_multisheet_workbook.xlsx"
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            srv = create_server("127.0.0.1", 0, data_dir=data_dir)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                cfg = _load_connector("class-e.json")
                cfg["supplier_id"] = "sup_reg09"
                cfg["connector_id"] = "conn_reg09"
                conn = connect_db(data_dir / "onboard.db")
                try:
                    upsert_supplier(conn, "sup_reg09", "Reg 09", "E")
                    upsert_connector(
                        conn, "conn_reg09", "sup_reg09", "1.0.0", "E", "xlsx", cfg
                    )
                finally:
                    conn.close()

                boundary = "----Reg09Boundary"
                content = xlsx_path.read_bytes()
                body = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="supplier_id"\r\n\r\nsup_reg09\r\n'
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="06_multisheet_workbook.xlsx"\r\n'
                    f"Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")

                hc = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    hc.putrequest("POST", "/api/uploads")
                    hc.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
                    hc.putheader("Content-Length", str(len(body)))
                    hc.endheaders()
                    hc.send(body)
                    resp = hc.getresponse()
                    up_json = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 201)
                finally:
                    hc.close()

                self.assertTrue(up_json["requires_sheet_selection"])
                self.assertGreater(len(up_json["sheets"]), 1)

                def _post_run(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/runs",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as r:
                            return r.status, json.loads(r.read().decode("utf-8"))
                    except urllib.error.HTTPError as e:
                        return e.code, json.loads(e.read().decode("utf-8"))

                code_422, err_body = _post_run(
                    {
                        "supplier_id": "sup_reg09",
                        "connector_id": "conn_reg09",
                        "blob_sha256": up_json["blob_sha256"],
                        "filename": "06_multisheet_workbook.xlsx",
                    }
                )
                self.assertEqual(code_422, 422)
                self.assertEqual(err_body["error_code"], "SHEET_SELECTION_REQUIRED")
                self.assertEqual(err_body["details"]["sheets"], up_json["sheets"])

                code_202, ok_body = _post_run(
                    {
                        "supplier_id": "sup_reg09",
                        "connector_id": "conn_reg09",
                        "blob_sha256": up_json["blob_sha256"],
                        "filename": "06_multisheet_workbook.xlsx",
                        "selected_sheet": up_json["sheets"][0],
                    }
                )
                self.assertEqual(code_202, 202)
                self.assertIn("run_id", ok_body)
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3.0)

    def test_reg10_delimiter_mismatch_fallback(self) -> None:
        """REG-10: Comma-delimited CSV under pipe-delimited Class D connector falls back to ','."""
        csv_bytes = (
            b"part_number,brand,qoh,unit_price,core_charge\n"
            b"00451,STANDARD,12,28.50,0.00\n"
        )
        sniff = sniff_bytes(
            csv_bytes,
            filename="comma_under_pipe.csv",
            configured_format="flat_file",
            configured_delimiter="|",
        )
        self.assertEqual(sniff.delimiter, ",")

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "comma_under_pipe.csv"
            p.write_bytes(csv_bytes)
            parsed = parse_feed_file(
                p,
                intake_config={"format": "flat_file", "delimiter": "|"},
            )
            self.assertEqual(parsed.headers, ("part_number", "brand", "qoh", "unit_price", "core_charge"))
            self.assertEqual(parsed.rows[0]["part_number"], "00451")

    def test_reg11_spc_published_only_historical_baseline(self) -> None:
        """REG-11: Only PUBLISHED snapshots act as historical baseline for SPC cliff/collapse checks."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            _, conn = init_store(data_dir)
            try:
                cfg = _make_base_connector(
                    supplier_id="sup_reg11",
                    connector_id="conn_reg11",
                    min_aces_pct=0.0,
                )
                ten_rows_csv = Path(tmp) / "ten_skus.csv"
                lines = ["part_number,brand,qoh,unit_price,feed_timestamp"]
                for i in range(10):
                    lines.append(f"SKU-{i:03d},MOOG,25,20.00,2026-12-10T10:00:00Z")
                ten_rows_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

                # Run 1: COMPLETED (un-published)
                r1 = run_pipeline(
                    conn, data_dir, connector_config=cfg, input_path=ten_rows_csv,
                    clock="2026-12-10T10:05:00Z", run_id="run_reg11_completed",
                )
                self.assertEqual(r1["status"], "COMPLETED")

                # Run 2: HELD (due to negative qty)
                held_csv = Path(tmp) / "ten_skus_held.csv"
                held_lines = ["part_number,brand,qoh,unit_price,feed_timestamp"]
                for i in range(10):
                    q = -1 if i == 0 else 25
                    held_lines.append(f"SKU-{i:03d},MOOG,{q},20.00,2026-12-10T10:10:00Z")
                held_csv.write_text("\n".join(held_lines) + "\n", encoding="utf-8")
                r2 = run_pipeline(
                    conn, data_dir, connector_config=cfg, input_path=held_csv,
                    clock="2026-12-10T10:15:00Z", run_id="run_reg11_held",
                )
                self.assertEqual(r2["status"], "HELD")

                # Neither COMPLETED nor HELD may poison _load_previous_run_stats
                self.assertIsNone(_load_previous_run_stats(conn, "sup_reg11", "run_reg11_probe"))

                # 1-SKU feed should NOT trigger spc.sku_collapse without a PUBLISHED baseline
                one_csv = Path(tmp) / "one_sku.csv"
                one_csv.write_text(
                    "part_number,brand,qoh,unit_price,feed_timestamp\n"
                    "SKU-000,MOOG,25,20.00,2026-12-10T10:20:00Z\n",
                    encoding="utf-8",
                )
                r3 = run_pipeline(
                    conn, data_dir, connector_config=cfg, input_path=one_csv,
                    clock="2026-12-10T10:25:00Z", run_id="run_reg11_no_base",
                )
                g1_ids_before = [f["check_id"] for f in r3["gate1"]["findings"]]
                self.assertNotIn("spc.sku_collapse", g1_ids_before)

                # Promote Run 1 snapshot to PUBLISHED
                sink = FileSink(data_dir, conn, clock=lambda: "2026-12-10T10:30:00Z")
                sink.promote(r1["snapshot_id"], "idem_reg11_pub", approved_by="ops_lead")

                stats = _load_previous_run_stats(conn, "sup_reg11", "run_reg11_after_pub")
                self.assertIsNotNone(stats)
                self.assertEqual(stats["total_skus"], 10)

                r4 = run_pipeline(
                    conn, data_dir, connector_config=cfg, input_path=one_csv,
                    clock="2026-12-10T10:35:00Z", run_id="run_reg11_after_pub",
                )
                g1_ids_after = [f["check_id"] for f in r4["gate1"]["findings"]]
                self.assertIn("spc.sku_collapse", g1_ids_after)
            finally:
                conn.close()

    def test_reg12_plaintext_credential_rejection(self) -> None:
        """REG-12: Plaintext secrets rejected by both resolve_env_credential and resolve_credentials_ref."""
        for bad_secret in ("sk-live-secret123", "my-plaintext-password", "Bearer abc123", "env:bad_lower"):
            with self.assertRaises(SinkError):
                resolve_env_credential(bad_secret, required=True)
            with self.assertRaises(ConnectorPullError):
                resolve_credentials_ref(bad_secret, required=True)

        os.environ["AUTOPARTS_TEST_TOKEN"] = "tok_value_ok"
        try:
            self.assertEqual(resolve_env_credential("env:AUTOPARTS_TEST_TOKEN", required=True), "tok_value_ok")
            self.assertEqual(resolve_credentials_ref("env:AUTOPARTS_TEST_TOKEN", required=True), "tok_value_ok")
        finally:
            os.environ.pop("AUTOPARTS_TEST_TOKEN", None)

    def test_reg13_negative_core_charge_cadence_policy_ast_and_zero_custom_code(self) -> None:
        """REG-13: Negative core_charge preserved; cadence_overdue gated; AST Rules 2-6 enforce; Custom Code Ratio == 0."""
        # 1. Negative core_charge preserved & blocked by Gate 2
        price, core = isolate_core_charge(100.0, "-5.00")
        self.assertEqual(price, 100.0)
        self.assertEqual(core, -5.0)
        cfg = _make_base_connector(min_aces_pct=0.0)
        g2 = evaluate_gate2(
            [
                {
                    "_line_number": 2,
                    "brand": "CARDONE",
                    "brand_norm": "CARDONE",
                    "part_number": "18-4012",
                    "part_number_norm": "184012",
                    "sku": "CARDONE:184012",
                    "qoh": 5,
                    "atp": 3,
                    "unit_price": price,
                    "core_charge": core,
                    "has_fitment": False,
                    "pies_complete": True,
                }
            ],
            cfg,
        )
        self.assertEqual(g2["verdict"], "BLOCK")
        self.assertTrue(any(f["check_id"] == "gate2.negative_core_charge" for f in g2["findings"]))

        # 2. gate1.cadence_overdue only warns when warn_on_cadence_overdue: true
        row_30h = [
            {
                "_line_number": 2,
                "part_number": "P-1",
                "brand": "MOOG",
                "qoh": "5",
                "unit_price": "10.00",
                "feed_timestamp": "2026-12-09T06:00:00Z",
            }
        ]
        cfg_off = _make_base_connector(warn_on_cadence_overdue=False, cadence_hours=24.0, stale_after_hours=72.0)
        g1_off = evaluate_gate1(row_30h, cfg_off, evaluated_at="2026-12-10T12:00:00Z")
        self.assertNotIn("gate1.cadence_overdue", [f["check_id"] for f in g1_off["findings"]])

        cfg_on = _make_base_connector(warn_on_cadence_overdue=True, cadence_hours=24.0, stale_after_hours=72.0)
        g1_on = evaluate_gate1(row_30h, cfg_on, evaluated_at="2026-12-10T12:00:00Z")
        self.assertIn("gate1.cadence_overdue", [f["check_id"] for f in g1_on["findings"]])

        # 3. AST Rules 2, 3, 4, 5, and 6 (Rule-of-Three)
        r2 = tasks.lint_source("scripts/bad_cli.py", "print('hello')\n")
        self.assertTrue(any("[Rule 2]" in v for v in r2))

        r3 = tasks.lint_source("onboarding-pipeline/onboard/store/bad_mod.py", "import requests\n")
        self.assertTrue(any("[Rule 3]" in v for v in r3))

        r4 = tasks.lint_source(
            "onboarding-pipeline/onboard/store/bad_ddl.py",
            'import sqlite3\nDDL = "CREATE TABLE foo (id INTEGER PRIMARY KEY);"\n'
            'def open_it(p):\n    return sqlite3.connect(p)\n',
        )
        self.assertTrue(any("[Rule 4]" in v and "STRICT" in v for v in r4))
        self.assertTrue(any("[Rule 4]" in v and "busy_timeout" in v for v in r4))

        r5 = tasks.lint_source(
            "onboarding-pipeline/onboard/normalize/bad_llm.py",
            "def map_with_llm(rows):\n    return rows[:10]\n",
        )
        self.assertTrue(any("[Rule 5]" in v for v in r5))

        with tempfile.TemporaryDirectory() as tmp:
            delta_p = Path(tmp) / "DELTA_LOG.jsonl"
            entries = [
                {
                    "active_bottleneck_id": "B-99",
                    "commercial_outcome": "Fix quirk",
                    "abstraction_rung": 1,
                    "quirk_key": "same_quirk",
                }
                for _ in range(3)
            ]
            delta_p.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
            r6 = tasks.lint_delta_log(delta_p, root=Path(tmp))
            self.assertTrue(any("[Rule 6]" in v and "Rule-of-Three" in v for v in r6))

        # 4. Custom Code Ratio == 0 (no supplier-specific Python modules under onboard/)
        onboard_root = REPO_ROOT / "onboarding-pipeline" / "onboard"
        py_names = [p.name.lower() for p in onboard_root.rglob("*.py")]
        supplier_specific = [
            n for n in py_names
            if n.startswith("sup_") or "nexpart" in n or "heritage" in n or "summit" in n
        ]
        self.assertEqual(supplier_specific, [], f"Found supplier-specific modules: {supplier_specific}")


if __name__ == "__main__":
    unittest.main()
