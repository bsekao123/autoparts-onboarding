"""Stdlib unittest suite for hostile fixtures, eval set, connector schema, and API contract."""

from __future__ import annotations

import hashlib
import json
import re
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HOSTILE_DIR = REPO_ROOT / "fixtures" / "hostile"
EVAL_PATH = REPO_ROOT / "fixtures" / "eval" / "messy_headers_eval.json"
CONNECTORS_DIR = REPO_ROOT / "fixtures" / "connectors"
SCHEMA_PATH = REPO_ROOT / "connector.schema.json"
API_CONTRACT_PATH = REPO_ROOT / "ui" / "api-contract.json"


class TestHostileManifestAndFixtures(unittest.TestCase):
    """Verify hostile manifest byte-offsets, hashes, and multi-sheet workbook."""

    def test_hostile_manifest_integrity_and_pinned_offsets(self) -> None:
        manifest_path = HOSTILE_DIR / "manifest.json"
        if not manifest_path.exists():
            self.skipTest("fixtures/hostile/manifest.json not present yet")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("max_upload_bytes"), 52428800)
        self.assertIn("oversize_probe", manifest)

        fixtures = manifest.get("fixtures", [])
        self.assertGreaterEqual(len(fixtures), 12)

        for entry in fixtures:
            fpath = HOSTILE_DIR / entry["filename"]
            self.assertTrue(fpath.exists(), f"Missing hostile fixture: {fpath}")
            raw = fpath.read_bytes()
            self.assertEqual(
                len(raw),
                entry["byte_size"],
                f"byte_size mismatch for {entry['filename']}",
            )
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(
                digest,
                entry["sha256"],
                f"sha256 mismatch for {entry['filename']}",
            )

            offsets = entry.get("pinned_offsets", [])
            self.assertGreaterEqual(len(offsets), 1, f"No pinned_offsets for {entry['filename']}")
            for pin in offsets:
                offset = pin["byte_offset"]
                self.assertGreaterEqual(offset, 0)
                self.assertLess(offset, len(raw), f"Offset out of bounds in {entry['filename']}")
                self.assertGreaterEqual(pin["line_number"], 1)

                expected = pin["hex_or_snippet"]
                # Accept either space-separated hex bytes (e.g. 'ef bb bf') or text snippet.
                cleaned_hex = expected.replace(" ", "").lower()
                is_hex = (
                    len(cleaned_hex) >= 2
                    and len(cleaned_hex) % 2 == 0
                    and all(c in "0123456789abcdef" for c in cleaned_hex)
                )
                if is_hex and raw[offset : offset + len(bytes.fromhex(cleaned_hex))] == bytes.fromhex(cleaned_hex):
                    pass
                else:
                    window = raw[offset : offset + max(len(expected.encode("utf-8")) * 2, 64)]
                    self.assertIn(
                        expected.encode("latin-1", errors="ignore"),
                        window,
                        f"Snippet {expected!r} not found near offset {offset} in {entry['filename']}",
                    )

    def test_multisheet_xlsx_exposes_three_expected_sheets(self) -> None:
        xlsx_path = HOSTILE_DIR / "06_multisheet_workbook.xlsx"
        if not xlsx_path.exists():
            self.skipTest("06_multisheet_workbook.xlsx not present yet")

        with zipfile.ZipFile(xlsx_path, "r") as zf:
            self.assertIn("xl/workbook.xml", zf.namelist())
            wb_xml = zf.read("xl/workbook.xml")
        root = ET.fromstring(wb_xml)
        sheet_names = [
            elem.attrib["name"]
            for elem in root.iter()
            if elem.tag.endswith("}sheet") or elem.tag == "sheet"
        ]
        self.assertGreaterEqual(len(sheet_names), 3)
        for expected in ("Instructions", "Inventory_2026", "ACES_Fitment"):
            self.assertIn(expected, sheet_names)


class TestEvalAndContracts(unittest.TestCase):
    """Verify mapping eval dataset, connector.schema.json, and ui/api-contract.json."""

    def test_messy_headers_eval_dataset(self) -> None:
        if not EVAL_PATH.exists():
            self.skipTest("fixtures/eval/messy_headers_eval.json not present yet")

        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        valid_fields = set(
            schema["properties"]["mapping"]["properties"]["field_map"][
                "additionalProperties"
            ]["enum"]
        )

        data = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
        cases = data.get("cases", [])
        self.assertGreaterEqual(len(cases), 30)

        seen_classes: set[str] = set()
        for case in cases:
            seen_classes.add(case["supplier_class"])
            samples = case["sample_values"]
            self.assertGreaterEqual(len(samples), 1)
            self.assertLessEqual(len(samples), 5)
            self.assertIn(case["expected_canonical_field"], valid_fields)

        self.assertEqual(seen_classes, {"A", "B", "C", "D", "E"})

    def test_connector_schema_and_five_class_fixtures(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        required_top = set(schema["required"])
        valid_fields = set(
            schema["properties"]["mapping"]["properties"]["field_map"][
                "additionalProperties"
            ]["enum"]
        )
        valid_transforms = set(
            schema["properties"]["mapping"]["properties"]["transforms"]["items"]["enum"]
        )

        if not CONNECTORS_DIR.exists():
            self.skipTest("fixtures/connectors not present yet")

        cred_re = re.compile(r"^env:[A-Z][A-Z0-9_]*$")
        for cls in ("a", "b", "c", "d", "e"):
            cpath = CONNECTORS_DIR / f"class-{cls}.json"
            self.assertTrue(cpath.exists(), f"Missing connector fixture: {cpath}")
            cfg = json.loads(cpath.read_text(encoding="utf-8"))
            self.assertTrue(required_top.issubset(cfg.keys()))
            self.assertEqual(cfg["supplier_class"], cls.upper())

            cred_ref = cfg["transport"].get("credentials_ref")
            if cred_ref is not None:
                self.assertRegex(cred_ref, cred_re)

            self.assertLessEqual(cfg["mapping"]["llm_max_sample_rows"], 5)
            self.assertTrue(cfg["sink"]["require_two_key_approval"])
            for target in cfg["mapping"]["field_map"].values():
                self.assertIn(target, valid_fields)
            for tr in cfg["mapping"].get("transforms", []):
                self.assertIn(tr, valid_transforms)

            if cfg["supplier_class"] == "A":
                self.assertEqual(cfg["intake"]["format"], "xml")
            if cfg["supplier_class"] == "E":
                self.assertIn(cfg["intake"]["format"], ("xlsx", "csv"))

    def test_ui_api_contract_endpoints_and_defs(self) -> None:
        contract = json.loads(API_CONTRACT_PATH.read_text(encoding="utf-8"))
        paths = {ep["path"] for ep in contract["endpoints"]}
        required_paths = {
            "/api/health",
            "/api/uploads",
            "/api/runs",
            "/api/runs/{run_id}",
            "/api/runs/{run_id}/events",
            "/api/runs/{run_id}/mappings/confirm",
            "/api/runs/{run_id}/findings",
            "/api/runs/{run_id}/one-email",
            "/api/runs/{run_id}/publish",
            "/api/runs/{run_id}/hold",
            "/api/runs/{run_id}/receipt",
            "/api/snapshots/{snapshot_id}/rollback",
            "/api/templates/class-e",
            "/api/ops/metrics",
            "/api/ops/queue",
            "/api/ops/bottlenecks",
        }
        self.assertTrue(required_paths.issubset(paths))

        defs = contract["$defs"]
        for key in (
            "ForensicAuditReceipt",
            "OneEmailDiagnostic",
            "GateFinding",
            "SpcAnomalyBadge",
            "StageEvent",
            "UnseenMappingProposal",
        ):
            self.assertIn(key, defs)

        self.assertEqual(
            defs["UnseenMappingProposal"]["properties"]["masked_samples"]["maxItems"],
            5,
        )


if __name__ == "__main__":
    unittest.main()
