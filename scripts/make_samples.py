#!/usr/bin/env python3
"""Deterministic generator and verifier for Class A-E supplier sample feeds."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT / "fixtures" / "samples"

FROZEN_CLASS_A_FILENAME = "class_a_nexpart.xml"
FROZEN_CLASS_A_SIZE = 1981
FROZEN_CLASS_A_SHA256 = "b7acd3b41f0a7476b34542c15ddca01132ddd8420f7c42d1a9b7ccd279d99c64"

FIXED_ZIP_DT = (2026, 12, 10, 12, 0, 0)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_class_b_csv() -> bytes:
    headers = [
        "MFG_ITEM_NO",
        "AAIA_BRAND",
        "WHSE_ON_HAND_QTY",
        "JOBBER_UNIT_COST",
        "MSRP_LIST",
        "CORE_DEPOSIT",
        "UPC_EAN_14",
        "PIES_PartTerminology",
        "SUPERSEDED_BY_SKU",
        "EXPORT_TS_UTC",
        "aces_fitment_id",
    ]
    rows = [
        [
            "18A2931",
            "AC DELCO",
            "14",
            "62.40",
            "98.95",
            "0.00",
            "00021000018293",
            "Disc Brake Rotor",
            "",
            "2026-12-10T10:30:00Z",
            "ACES-10421",
        ],
        [
            "VS50504R",
            "FEL-PRO",
            "22",
            "28.75",
            "46.50",
            "0.00",
            "00084113505042",
            "Engine Valve Cover Gasket Set",
            "",
            "2026-12-10T10:30:00Z",
            "ACES-20814",
        ],
        [
            "337-1019",
            "AC DELCO",
            "7",
            "148.00",
            "229.99",
            "45.00",
            "00021000337101",
            "Starter Motor",
            "337-1199",
            "2026-12-10T10:30:00Z",
            "ACES-30912",
        ],
        [
            "MS97204",
            "FEL-PRO",
            "19",
            "34.20",
            "54.95",
            "0.00",
            "00084113972048",
            "Intake Manifold Gasket Set",
            "",
            "2026-12-10T10:30:00Z",
            "ACES-41205",
        ],
        [
            "210-0182",
            "DENSO",
            "5",
            "164.50",
            "254.00",
            "50.00",
            "00042511210184",
            "Alternator",
            "",
            "2026-12-10T10:30:00Z",
            "ACES-51789",
        ],
        [
            "K500040",
            "MOOG",
            "31",
            "41.80",
            "68.25",
            "0.00",
            "00080066500041",
            "Suspension Ball Joint",
            "",
            "2026-12-10T10:30:00Z",
            "ACES-62340",
        ],
    ]
    lines = [",".join(headers)]
    lines.extend(",".join(row) for row in rows)
    text = "\n".join(lines) + "\n"
    return b"\xef\xbb\xbf" + text.encode("utf-8")


def _build_class_c_json() -> bytes:
    payload: dict[str, Any] = {
        "inventory": {
            "generated_at": "2026-12-10T11:00:00Z",
            "items": [
                {
                    "sku": "BC-7710",
                    "brand": "BREMBO",
                    "qoh": 18,
                    "atp": 17,
                    "unit_price": 89.95,
                    "core_charge": 0.00,
                    "aces_fitment_id": "ACES-71001",
                    "supersession_part": "",
                    "feed_timestamp": "2026-12-10T11:00:00Z",
                },
                {
                    "sku": "ALT-9920",
                    "brand": "BOSCH",
                    "qoh": 8,
                    "atp": 7,
                    "unit_price": "194.50",
                    "core_charge": 45.00,
                    "aces_fitment_id": "ACES-71002",
                    "supersession_part": "ALT-9921",
                    "feed_timestamp": "2026-12-10T11:00:00Z",
                },
                {
                    "sku": "WP-4402",
                    "brand": "AISIN",
                    "qoh": 12,
                    "atp": 11,
                    "unit_price": 112.00,
                    "core_charge": "0.00",
                    "aces_fitment_id": "ACES-71003",
                    "supersession_part": "",
                    "feed_timestamp": "2026-12-10T11:00:00Z",
                },
                {
                    "sku": "CAL-5518",
                    "brand": "CARDONE",
                    "qoh": 6,
                    "atp": 5,
                    "unit_price": "78.25",
                    "core_charge": 35.00,
                    "aces_fitment_id": "ACES-71004",
                    "supersession_part": "",
                    "feed_timestamp": "2026-12-10T11:00:00Z",
                },
                {
                    "sku": "STR-3310",
                    "brand": "KYB",
                    "qoh": 24,
                    "atp": 23,
                    "unit_price": 64.80,
                    "core_charge": 0.00,
                    "aces_fitment_id": "ACES-71005",
                    "supersession_part": "",
                    "feed_timestamp": "2026-12-10T11:00:00Z",
                },
            ],
        }
    }
    return (json.dumps(payload, indent=2) + "\n").encode("utf-8")


def _build_class_d_legacy_flat() -> bytes:
    header = (
        "part_number|brand|qoh|unit_price|core_charge|"
        "description|interchange_part|feed_timestamp"
    )
    ts = "2026-12-10T10:00:00Z"
    # 25 data rows -> Lines 2..26 (26 lines total)
    # Seeded defects:
    #   L7  (row 6): negative qoh (-5)
    #   L11 (row 10): raw cp1252 byte 0x92 in description
    #   L13 (row 12): zero unit_price (0.00)
    #   L18 (row 17) & L22 (row 21): blank brand ("") -> 2/25 = 8.0% > 5.0%
    #   L24 (row 23): 10x median price outlier (999.00 vs median ~50.00)
    #   L26 (row 25): duplicate SKU repeating L2's normalized Brand+SKU (CARDONE + 00101-A)
    rows: list[bytes] = [
        f"00101-A|CARDONE|14|54.00|25.00|Remanufactured Power Steering Pump|PSP-101|{ts}".encode("ascii"),  # L2
        f"00102-B|STD|9|38.50|0.00|Ignition Coil Pack|IC-204|{ts}".encode("ascii"),  # L3
        f"00103-C|CARD|6|72.00|30.00|Remanufactured Brake Booster|BB-309|{ts}".encode("ascii"),  # L4
        f"00104-D|MOOG|21|42.00|0.00|Front Lower Ball Joint||{ts}".encode("ascii"),  # L5
        f"00105-E|RAYBESTOS|16|49.50|0.00|Ceramic Front Brake Pad Set|BP-501|{ts}".encode("ascii"),  # L6
        f"00106-F|GATES|-5|24.00|0.00|Serpentine Drive Belt||{ts}".encode("ascii"),  # L7: negative qoh
        f"00107-G|DENSO|12|115.00|0.00|Oxygen Sensor Upstream|OS-701|{ts}".encode("ascii"),  # L8
        f"00108-H|STD|19|31.25|0.00|Crankshaft Position Sensor||{ts}".encode("ascii"),  # L9
        f"00109-J|BOSCH|28|14.50|0.00|Spin-On Engine Oil Filter|OF-902|{ts}".encode("ascii"),  # L10
        b"00110-K|CARD|7|68.00|35.00|Driver\x92s Side Brake Caliper|BC-110|" + ts.encode("ascii"),  # L11: cp1252 0x92
        f"00111-L|MONROE|10|58.00|0.00|Rear Gas Shock Absorber||{ts}".encode("ascii"),  # L12
        f"00112-M|WAGNER|15|0.00|0.00|Front Disc Brake Rotor|DR-112|{ts}".encode("ascii"),  # L13: zero unit_price
        f"00113-N|TIMKEN|8|84.00|0.00|Front Wheel Hub Bearing Assembly||{ts}".encode("ascii"),  # L14
        f"00114-P|NGK|34|12.75|0.00|Laser Iridium Spark Plug|SP-114|{ts}".encode("ascii"),  # L15
        f"00115-Q|STD|11|45.00|0.00|Camshaft Position Sensor||{ts}".encode("ascii"),  # L16
        f"00116-R|CARDONE|4|162.00|40.00|Remanufactured Steering Rack|SR-116|{ts}".encode("ascii"),  # L17
        f"00117-S||13|29.50|0.00|Thermostat Housing Assembly||{ts}".encode("ascii"),  # L18: blank brand
        f"00118-T|DAYCO|22|36.00|0.00|Timing Belt Tensioner Pulley|TB-118|{ts}".encode("ascii"),  # L19
        f"00119-U|AISIN|9|92.00|0.00|Engine Water Pump Kit||{ts}".encode("ascii"),  # L20
        f"00120-V|MOOG|17|51.00|0.00|Outer Tie Rod End|TR-120|{ts}".encode("ascii"),  # L21
        f"00121-W||20|19.75|0.00|Cabin Air Filter Activated Carbon||{ts}".encode("ascii"),  # L22: blank brand
        f"00122-X|DELPHI|5|135.00|0.00|Electric Fuel Pump Module|FP-122|{ts}".encode("ascii"),  # L23
        f"00123-Y|BOSCH|3|999.00|0.00|High Pressure Fuel Injection Pump||{ts}".encode("ascii"),  # L24: 10x price outlier
        f"00124-Z|GATES|25|47.50|0.00|Molded Upper Radiator Hose|RH-124|{ts}".encode("ascii"),  # L25
        f"00101-A|CARDONE|14|54.00|25.00|Remanufactured Power Steering Pump|PSP-101|{ts}".encode("ascii"),  # L26: dup L2
    ]
    all_lines = [header.encode("ascii")] + rows
    return b"\n".join(all_lines) + b"\n"


def _col_letter(idx: int) -> str:
    result = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        result.append(chr(ord("A") + rem))
    return "".join(reversed(result))


def _build_sheet_xml(rows: list[list[Any]], shared_index: dict[str, int]) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        "<sheetData>",
    ]
    for r_idx, row in enumerate(rows, start=1):
        lines.append(f'<row r="{r_idx}">')
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                lines.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                s_idx = shared_index[str(val)]
                lines.append(f'<c r="{ref}" t="s"><v>{s_idx}</v></c>')
        lines.append("</row>")
    lines.append("</sheetData>")
    lines.append("</worksheet>")
    return "\n".join(lines).encode("utf-8")


def _write_zip_entry(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    info = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_DT)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _build_class_e_xlsx() -> bytes:
    instructions_rows: list[list[Any]] = [
        ["AutoParts.com Class E Supplier Template", "Instructions"],
        ["1. Populate all SKUs on the Inventory_2026 worksheet.", ""],
        ["2. Include ACES Year/Make/Model/Engine columns for fitment.", ""],
        ["3. Isolate reman core charges into core_charge.", ""],
    ]
    inventory_rows: list[list[Any]] = [
        [
            "part_number",
            "brand",
            "qoh",
            "unit_price",
            "core_charge",
            "aces_year",
            "aces_make",
            "aces_model",
            "aces_engine",
            "feed_timestamp",
        ],
        [
            "BRK-2010",
            "POWER STOP",
            12,
            118.50,
            0.00,
            2021,
            "Ford",
            "F-150",
            "3.5L V6",
            "2026-12-10T09:00:00Z",
        ],
        [
            "ALT-3305",
            "REMY",
            6,
            189.00,
            40.00,
            2019,
            "Chevrolet",
            "Silverado 1500",
            "5.3L V8",
            "2026-12-10T09:00:00Z",
        ],
        [
            "STR-8812",
            "MONROE",
            9,
            94.25,
            0.00,
            2020,
            "Toyota",
            "Camry",
            "2.5L L4",
            "2026-12-10T09:00:00Z",
        ],
        [
            "CAL-4409",
            "CARDONE",
            5,
            76.80,
            30.00,
            2018,
            "Honda",
            "Civic",
            "1.5L L4",
            "2026-12-10T09:00:00Z",
        ],
        [
            "RAD-5501",
            "DENSO",
            15,
            142.00,
            0.00,
            2022,
            "Subaru",
            "Outback",
            "2.5L H4",
            "2026-12-10T09:00:00Z",
        ],
    ]

    shared_strings: list[str] = []
    shared_index: dict[str, int] = {}
    for sheet_rows in (instructions_rows, inventory_rows):
        for row in sheet_rows:
            for val in row:
                if not (isinstance(val, (int, float)) and not isinstance(val, bool)):
                    s = str(val)
                    if s not in shared_index:
                        shared_index[s] = len(shared_strings)
                        shared_strings.append(s)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n'
        '  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        '  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        '  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>\n'
        "</Types>\n"
    ).encode("utf-8")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        "  <sheets>\n"
        '    <sheet name="Instructions" sheetId="1" r:id="rId1"/>\n'
        '    <sheet name="Inventory_2026" sheetId="2" r:id="rId2"/>\n'
        "  </sheets>\n"
        "</workbook>\n"
    ).encode("utf-8")

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>\n'
        '  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>\n'
        "</Relationships>\n"
    ).encode("utf-8")

    ss_lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">',
    ]
    for s in shared_strings:
        ss_lines.append(f"<si><t>{escape(s)}</t></si>")
    ss_lines.append("</sst>")
    shared_strings_xml = ("\n".join(ss_lines) + "\n").encode("utf-8")

    sheet1_xml = _build_sheet_xml(instructions_rows, shared_index)
    sheet2_xml = _build_sheet_xml(inventory_rows, shared_index)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_zip_entry(zf, "[Content_Types].xml", content_types)
        _write_zip_entry(zf, "_rels/.rels", root_rels)
        _write_zip_entry(zf, "xl/workbook.xml", workbook_xml)
        _write_zip_entry(zf, "xl/_rels/workbook.xml.rels", workbook_rels)
        _write_zip_entry(zf, "xl/sharedStrings.xml", shared_strings_xml)
        _write_zip_entry(zf, "xl/worksheets/sheet1.xml", sheet1_xml)
        _write_zip_entry(zf, "xl/worksheets/sheet2.xml", sheet2_xml)
    return buf.getvalue()


def _build_manifest(files_bytes: dict[str, bytes]) -> bytes:
    entries = [
        {
            "supplier_class": "A",
            "filename": FROZEN_CLASS_A_FILENAME,
            "byte_size": len(files_bytes[FROZEN_CLASS_A_FILENAME]),
            "sha256": _sha256_bytes(files_bytes[FROZEN_CLASS_A_FILENAME]),
        },
        {
            "supplier_class": "B",
            "filename": "class_b_erp.csv",
            "byte_size": len(files_bytes["class_b_erp.csv"]),
            "sha256": _sha256_bytes(files_bytes["class_b_erp.csv"]),
        },
        {
            "supplier_class": "C",
            "filename": "class_c_rest_api.json",
            "byte_size": len(files_bytes["class_c_rest_api.json"]),
            "sha256": _sha256_bytes(files_bytes["class_c_rest_api.json"]),
        },
        {
            "supplier_class": "D",
            "filename": "class_d_legacy_flat.txt",
            "byte_size": len(files_bytes["class_d_legacy_flat.txt"]),
            "sha256": _sha256_bytes(files_bytes["class_d_legacy_flat.txt"]),
            "seeded_defects": {
                "L7": "negative_qoh (-5)",
                "L11": "cp1252_mojibake_0x92",
                "L13": "zero_unit_price (0.00)",
                "L18": "blank_brand",
                "L22": "blank_brand",
                "L24": "price_outlier_10x (999.00)",
                "L26": "duplicate_brand_sku (CARDONE 00101-A repeats L2)",
            },
        },
        {
            "supplier_class": "E",
            "filename": "class_e_spreadsheet.xlsx",
            "byte_size": len(files_bytes["class_e_spreadsheet.xlsx"]),
            "sha256": _sha256_bytes(files_bytes["class_e_spreadsheet.xlsx"]),
        },
    ]
    manifest = {
        "schema_version": "1.0",
        "samples": entries,
    }
    return (json.dumps(manifest, indent=2) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or verify Class A-E sample feeds.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing fixtures/samples match deterministic output byte-for-byte.",
    )
    args = parser.parse_args()

    class_a_path = SAMPLES_DIR / FROZEN_CLASS_A_FILENAME
    if not class_a_path.exists():
        print(f"ERROR: Frozen Class A sample missing: {class_a_path}", file=sys.stderr)
        return 1
    class_a_bytes = class_a_path.read_bytes()
    if len(class_a_bytes) != FROZEN_CLASS_A_SIZE or _sha256_bytes(class_a_bytes) != FROZEN_CLASS_A_SHA256:
        print(
            f"ERROR: Frozen Class A sample modified! Expected {FROZEN_CLASS_A_SIZE} bytes / {FROZEN_CLASS_A_SHA256}, "
            f"got {len(class_a_bytes)} bytes / {_sha256_bytes(class_a_bytes)}",
            file=sys.stderr,
        )
        return 1

    generated: dict[str, bytes] = {
        FROZEN_CLASS_A_FILENAME: class_a_bytes,
        "class_b_erp.csv": _build_class_b_csv(),
        "class_c_rest_api.json": _build_class_c_json(),
        "class_d_legacy_flat.txt": _build_class_d_legacy_flat(),
        "class_e_spreadsheet.xlsx": _build_class_e_xlsx(),
    }
    generated["manifest.json"] = _build_manifest(generated)

    if args.check:
        mismatches: list[str] = []
        for fname, expected in generated.items():
            target = SAMPLES_DIR / fname
            if not target.exists():
                mismatches.append(f"{fname}: missing")
                continue
            actual = target.read_bytes()
            if actual != expected:
                mismatches.append(
                    f"{fname}: byte mismatch (expected {len(expected)}B/{_sha256_bytes(expected)}, "
                    f"got {len(actual)}B/{_sha256_bytes(actual)})"
                )
        if mismatches:
            for msg in mismatches:
                print(f"FAIL: {msg}", file=sys.stderr)
            return 1
        print("CHECK PASSED: All 5 sample fixtures + manifest.json match byte-for-byte.")
        return 0

    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    for fname, data in generated.items():
        if fname == FROZEN_CLASS_A_FILENAME:
            # Never overwrite frozen Class A file
            continue
        (SAMPLES_DIR / fname).write_bytes(data)

    for fname, data in generated.items():
        print(f"{fname}: {len(data)} bytes | sha256={_sha256_bytes(data)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
