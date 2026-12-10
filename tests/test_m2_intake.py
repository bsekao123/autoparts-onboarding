"""Stdlib unittest suite for M2 intake sniffing and multi-format feed parsing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.intake import (  # noqa: E402
    SheetSelectionRequiredError,
    parse_feed_file,
    sniff_file,
)

HOSTILE_DIR = REPO_ROOT / "fixtures" / "hostile"
SAMPLES_DIR = REPO_ROOT / "fixtures" / "samples"


class TestM2Intake(unittest.TestCase):
    """Verify Class A XML and all 13 hostile fixtures in fixtures/hostile/."""

    def test_class_a_nexpart_xml_parsing(self) -> None:
        xml_path = SAMPLES_DIR / "class_a_nexpart.xml"
        parsed = parse_feed_file(
            xml_path,
            intake_config={
                "format": "xml",
                "encoding": "utf-8",
                "xml_root_timestamp_attr": "generated_at",
            },
        )
        self.assertEqual(parsed.sniff.detected_format, "xml")
        self.assertEqual(parsed.sniff.detected_encoding, "utf-8")
        self.assertEqual(parsed.xml_record_tag, "part")
        self.assertEqual(len(parsed.rows), 4)
        self.assertEqual(len(parsed.headers), 9)
        self.assertIn("@generated_at", parsed.headers)
        for row in parsed.rows:
            self.assertEqual(row["@generated_at"], "2026-12-10T10:00:00Z")

    def test_hostile_01_utf8_bom_csv(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "01_utf8_bom_csv.csv")
        self.assertTrue(parsed.sniff.has_bom)
        self.assertEqual(parsed.sniff.detected_encoding, "utf-8-sig")
        self.assertEqual(parsed.sniff.detected_format, "csv")
        self.assertEqual(parsed.headers[0], "part_number")
        self.assertFalse(parsed.headers[0].startswith("\ufeff"))
        self.assertEqual(len(parsed.rows), 3)

    def test_hostile_02_utf16_le_csv(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "02_utf16_le_csv.csv")
        self.assertTrue(parsed.sniff.has_bom)
        self.assertEqual(parsed.sniff.detected_encoding, "utf-16-le")
        self.assertEqual(len(parsed.rows), 2)
        self.assertEqual(parsed.headers[0], "part_number")

    def test_hostile_03_utf16_be_csv(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "03_utf16_be_csv.csv")
        self.assertTrue(parsed.sniff.has_bom)
        self.assertEqual(parsed.sniff.detected_encoding, "utf-16-be")
        self.assertEqual(len(parsed.rows), 2)
        self.assertEqual(parsed.headers[0], "part_number")

    def test_hostile_04_cp1252_mojibake(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "04_cp1252_mojibake.csv")
        self.assertTrue(parsed.sniff.has_mojibake)
        self.assertEqual(parsed.sniff.mojibake_lines, (2, 3, 4))
        codes = [w["code"] for w in parsed.warnings]
        self.assertIn("intake.encoding_mojibake", codes)
        self.assertEqual(len(parsed.rows), 3)

    def test_hostile_05_semicolon_delimited(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "05_semicolon_delimited.csv")
        self.assertEqual(parsed.sniff.delimiter, ";")
        self.assertEqual(len(parsed.rows), 3)
        self.assertIn("unit_price", parsed.headers)
        self.assertEqual(parsed.rows[0]["unit_price"], "64,90")

    def test_hostile_06_multisheet_xlsx(self) -> None:
        xlsx_path = HOSTILE_DIR / "06_multisheet_workbook.xlsx"
        sniff = sniff_file(xlsx_path)
        self.assertEqual(sniff.detected_format, "xlsx")
        self.assertTrue(sniff.requires_sheet_selection)
        self.assertEqual(sniff.sheets, ("Instructions", "Inventory_2026", "ACES_Fitment"))

        with self.assertRaises(SheetSelectionRequiredError) as ctx:
            parse_feed_file(xlsx_path)
        self.assertEqual(ctx.exception.sheets, ("Instructions", "Inventory_2026", "ACES_Fitment"))

        parsed = parse_feed_file(xlsx_path, selected_sheet="Inventory_2026")
        self.assertEqual(parsed.selected_sheet, "Inventory_2026")
        self.assertGreaterEqual(len(parsed.rows), 1)
        self.assertTrue(all(isinstance(v, str) for r in parsed.rows for v in r["_raw_values"].values()))

    def test_hostile_07_trailing_junk_ragged(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "07_trailing_junk_ragged.csv")
        ragged_warnings = [w for w in parsed.warnings if w["code"] == "intake.ragged_row"]
        self.assertGreaterEqual(len(ragged_warnings), 1)
        ragged_lines = {w["line_number"] for w in ragged_warnings}
        self.assertIn(3, ragged_lines)

    def test_hostile_08_crlf_line_endings(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "08_crlf_line_endings.csv")
        self.assertEqual(parsed.sniff.line_ending, "\r\n")
        self.assertGreaterEqual(len(parsed.rows), 2)
        last_col = parsed.headers[-1]
        for row in parsed.rows:
            self.assertFalse(str(row[last_col]).endswith("\r"))

    def test_hostile_09_xml_root_timestamp_distinct_tags(self) -> None:
        parsed = parse_feed_file(
            HOSTILE_DIR / "09_xml_root_timestamp_distinct_tags.xml",
            intake_config={"format": "xml", "xml_root_timestamp_attr": "generated_at"},
        )
        self.assertEqual(parsed.xml_record_tag, "part")
        self.assertEqual(len(parsed.rows), 3)
        self.assertIn("@generated_at", parsed.headers)
        self.assertEqual(parsed.rows[0]["@generated_at"], "2026-12-10T08:00:00Z")

    def test_hostile_10_json_nested_feed(self) -> None:
        parsed = parse_feed_file(
            HOSTILE_DIR / "10_json_nested_feed.json",
            intake_config={"format": "json", "json_records_path": "inventory.items"},
        )
        self.assertEqual(parsed.sniff.detected_format, "json")
        self.assertGreaterEqual(len(parsed.rows), 2)
        for row in parsed.rows:
            for val in row["_raw_values"].values():
                self.assertIsInstance(val, str)

    def test_hostile_11_spc_and_seeded_defects(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "11_spc_and_seeded_defects.csv")
        self.assertEqual(parsed.sniff.detected_format, "csv")
        self.assertEqual(len(parsed.rows), 20)
        self.assertEqual(parsed.rows[0]["_line_number"], 2)
        self.assertEqual(parsed.rows[-1]["_line_number"], 21)

    def test_hostile_12_empty_after_bom(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "12_empty_after_bom.csv")
        self.assertTrue(parsed.sniff.has_bom)
        self.assertTrue(parsed.sniff.is_empty)
        self.assertEqual(parsed.rows, ())
        codes = [w["code"] for w in parsed.warnings]
        self.assertIn("intake.empty_feed", codes)

    def test_hostile_13_pipe_leading_zeros_core(self) -> None:
        parsed = parse_feed_file(HOSTILE_DIR / "13_pipe_leading_zeros_core.csv")
        self.assertEqual(parsed.sniff.delimiter, "|")
        self.assertEqual(len(parsed.rows), 2)
        self.assertEqual(parsed.rows[0]["part_number"], "00451-A")
        self.assertEqual(parsed.rows[1]["part_number"], "00092-B")
        self.assertEqual(parsed.rows[0]["core_charge"], "30.00")


if __name__ == "__main__":
    unittest.main()
