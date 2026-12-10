#!/usr/bin/env python3
"""Generate 10 real-world supplier case study feeds across XML, CSV, JSON, XLSX, and TXT."""
from datetime import datetime, timedelta, timezone
import json
import sys
import zipfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

OUT_DIR = Path(__file__).resolve().parent.parent / "case-studies"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def write_minimal_xlsx(path: Path, sheets: dict[str, list[list[str]]]) -> None:
    """Write a valid OOXML .xlsx workbook using 100% Python stdlib."""
    content_types = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    wb_rels = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
    ]
    wb_sheets = []
    sheet_xmls = {}

    for idx, (sheet_name, rows) in enumerate(sheets.items(), start=1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        wb_rels.append(
            f'<Relationship Id="rId{idx}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{idx}.xml"/>'
        )
        wb_sheets.append(f'<sheet name="{sheet_name}" sheetId="{idx}" r:id="rId{idx}"/>')

        ws_lines = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>',
        ]
        for r_idx, row in enumerate(rows, start=1):
            ws_lines.append(f'<row r="{r_idx}">')
            for c_idx, val in enumerate(row, start=1):
                col_letter = chr(64 + c_idx)
                escaped = (
                    str(val)
                    .replace("&", "&amp;")
                    .replace("<", "&lt;")
                    .replace(">", "&gt;")
                    .replace('"', "&quot;")
                )
                ws_lines.append(
                    f'<c r="{col_letter}{r_idx}" t="inlineStr"><is><t>{escaped}</t></is></c>'
                )
            ws_lines.append("</row>")
        ws_lines.append("</sheetData></worksheet>")
        sheet_xmls[f"xl/worksheets/sheet{idx}.xml"] = "".join(ws_lines)

    content_types.append("</Types>")
    wb_rels.append("</Relationships>")

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{''.join(wb_sheets)}</sheets></workbook>"
    )

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        for fname, xml_str in sheet_xmls.items():
            zf.writestr(fname, xml_str)


def main() -> None:
    now_utc = datetime.now(timezone.utc)
    fresh_ts = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_ts = (now_utc - timedelta(days=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # 01: Great Lakes Nexpart Warehouse (.xml - Class A Clean Happy Path)
    (OUT_DIR / "01_great_lakes_nexpart.xml").write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<NexpartCatalog generated_at="{fresh_ts}" supplier="Great Lakes Nexpart Warehouse">
  <Part>
    <Brand>MOOG</Brand><PartNumber>K750523</PartNumber><Description>Front Sway Bar Link</Description>
    <Qty>48</Qty><Price>24.95</Price><CoreCharge>0.00</CoreCharge>
    <Year>2018</Year><Make>Ford</Make><Model>F-150</Model><Engine>3.5L V6</Engine>
  </Part>
  <Part>
    <Brand>TIMKEN</Brand><PartNumber>HA590492</PartNumber><Description>Wheel Bearing and Hub Assembly</Description>
    <Qty>22</Qty><Price>118.50</Price><CoreCharge>0.00</CoreCharge>
    <Year>2019</Year><Make>Chevrolet</Make><Model>Silverado 1500</Model><Engine>5.3L V8</Engine>
  </Part>
  <Part>
    <Brand>DENSO</Brand><PartNumber>234-4668</PartNumber><Description>Downstream Oxygen Sensor</Description>
    <Qty>65</Qty><Price>46.10</Price><CoreCharge>0.00</CoreCharge>
    <Year>2017</Year><Make>Toyota</Make><Model>Camry</Model><Engine>2.5L L4</Engine>
  </Part>
</NexpartCatalog>
""",
        encoding="utf-8",
    )

    # 02: Apex Brake & Rotor Corp. (.csv - Class B ERP with Core Charges & Fitment)
    (OUT_DIR / "02_apex_brake_erp.csv").write_text(
        "brand,part_number,description,qoh,atp,unit_price,core_charge,year,make,model,engine,updated_at\n"
        f"AKEBONO,ACT1089,ProACT Ultra-Premium Ceramic Pad Set,120,115,54.25,0.00,2020,Honda,Accord,1.5L L4,{fresh_ts}\n"
        f"CENTRIC,141.44577,Semi-Loaded Brake Caliper Front Left,18,16,68.00,35.00,2016,Toyota,Tacoma,3.5L V6,{fresh_ts}\n"
        f"BREMBO,09.B548.11,UV Coated Vented Front Brake Rotor,44,40,79.90,0.00,2021,BMW,330i,2.0L L4,{fresh_ts}\n"
        f"WAGNER,BD126498E,E-Shield Coated Brake Rotor,82,78,41.60,0.00,2018,Ford,Escape,2.0L L4,{fresh_ts}\n",
        encoding="utf-8",
    )

    # 03: Bavarian Euro-Performance GmbH (.json - Class C API with 999 Constant Qty Trap & Supersession)
    (OUT_DIR / "03_bavarian_euro_api.json").write_text(
        json.dumps(
            {
                f"feed_timestamp": "{fresh_ts}",
                "items": [
                    {
                        "brand": "BILSTEIN",
                        "part_number": "24-186728",
                        "description": "B6 Performance Monotube Shock Absorber",
                        "qty": 999,
                        "price": 134.00,
                        "supersedes": "24-145921",
                        "year": "2019",
                        "make": "Volkswagen",
                        "model": "GTI",
                        "engine": "2.0L L4",
                    },
                    {
                        "brand": "LEMFORDER",
                        "part_number": "3539501",
                        "description": "Front Lower Control Arm Bushing",
                        "qty": 999,
                        "price": 29.50,
                        "supersedes": "",
                        "year": "2018",
                        "make": "Audi",
                        "model": "A4",
                        "engine": "2.0L L4",
                    },
                    {
                        "brand": "SACHS",
                        "part_number": "3000951042",
                        "description": "Clutch Kit Dual Mass",
                        "qty": 999,
                        "price": 412.00,
                        "supersedes": "",
                        "year": "2017",
                        "make": "BMW",
                        "model": "328i",
                        "engine": "2.0L L4",
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # 04: Lone Star Diesel & Turbo (.txt - Class D Legacy Pipe Flat File with Defects & 10x Outlier)
    raw_txt = (
        "BRAND|SKU|DESC|QTY|PRICE|UPDATED_AT\r\n"
        f"GARRETT|848212-5001S|GT3788VA Turbocharger Assembly|12|1420.00|{fresh_ts}\r\n"
        f"BORGWARNER|177287|S300SX-E Super Core Turbo|8|985.00|{fresh_ts}\r\n"
        f"HOLSET|4043980|HE351VE VGT Actuator Kit|-4|410.00|{fresh_ts}\r\n"
        f"MAHLE|224-3503|Diesel Piston Ring Set \u2013 6.7L \u201cOEM\u201d|19|185.00|{fresh_ts}\r\n"
        f"BOSCH|0445120238|Common Rail Fuel Injector|25|0.00|{fresh_ts}\r\n"
        f"|BD-1045779|Billet Exhaust Manifold|7|620.00|{fresh_ts}\r\n"
        f"ARP|250-4202|6.0L Powerstroke Head Stud Kit|14|14850.00|{fresh_ts}\r\n"
        f"GARRETT|848212-5001S|GT3788VA Turbocharger Assembly|12|1420.00|{fresh_ts}\r\n"
    )
    (OUT_DIR / "04_lone_star_diesel_flat.txt").write_bytes(raw_txt.encode("cp1252"))

    # 05: Appalachian Independent Auto Supply (.xlsx - Class E Multi-Sheet Workbook)
    write_minimal_xlsx(
        OUT_DIR / "05_appalachian_multisheet.xlsx",
        {
            "Cover_Notes": [["Supplier", "Appalachian Independent Auto Supply"], ["Note", "See 2026_Price_Sheet tab"]],
            "2026_Price_Sheet": [
                ["brand", "part_number", "description", "qty", "price", "year", "make", "model", "engine"],
                ["GATES", "K060935", "Micro-V Serpentine Belt", "34", "28.40", "2019", "Subaru", "Outback", "2.5L H4"],
                ["NGK", "93175", "Laser Iridium Spark Plug", "140", "13.95", "2020", "Honda", "Civic", "1.5L L4"],
                ["ACDELCO", "PF63", "Professional Engine Oil Filter", "90", "8.75", "2021", "GMC", "Sierra 1500", "5.3L V8"],
            ],
            "Discontinued": [["part_number", "status"], ["OLD-991", "OBSOLETE"]],
        },
    )

    # 06: Pacific Rim Aftermarket Imports (.csv - BOM + Semicolon + Unseen Headers)
    bom_csv = (
        "\ufeffMFG_NM;ITEM_NO;ITEM_TITLE;WHSE_AVAIL;UNIT_USD;YEAR;MAKE;MODEL;ENGINE\n"
        "AISIN;WPT-190;Engine Water Pump with Gasket;31;64.50;2018;Toyota;Prius;1.8L L4\n"
        "KYB;339114;Excel-G Gas Strut Front Right;19;72.80;2016;Mazda;CX-5;2.5L L4\n"
        "ADVICS;AD1324;Ultra-Premium Ceramic Brake Pads;52;44.10;2019;Lexus;RX350;3.5L V6\n"
    )
    (OUT_DIR / "06_pacific_rim_semicolon_bom.csv").write_bytes(bom_csv.encode("utf-8"))

    # 07: Midwest Heavy-Duty Fleet Parts (.xml - Complex Wrapper + Self-Supersession)
    (OUT_DIR / "07_midwest_fleet_heavy_duty.xml").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<FleetFeed export_date=f"{fresh_ts}">
  <HeaderMetadata>
    <Sender>MIDWEST_HD</Sender>
    <BatchId>20261210-A</BatchId>
  </HeaderMetadata>
  <CatalogItems>
    <CatalogItem>
      <Brand>BENDIX</Brand><PartNumber>800833</PartNumber><Description>MV-3 Dash Control Valve</Description>
      <Qty>15</Qty><Price>162.00</Price><Supersedes>800833</Supersedes>
      <Year>2020</Year><Make>Freightliner</Make><Model>Cascadia</Model><Engine>14.8L L6</Engine>
    </CatalogItem>
    <CatalogItem>
      <Brand>MERITOR</Brand><PartNumber>R955205</PartNumber><Description>System Saver 1200 Air Dryer</Description>
      <Qty>9</Qty><Price>289.00</Price><Supersedes>R955100</Supersedes>
      <Year>2019</Year><Make>Kenworth</Make><Model>T680</Model><Engine>12.9L L6</Engine>
    </CatalogItem>
  </CatalogItems>
</FleetFeed>
""",
        encoding="utf-8",
    )

    # 08: Heartland Ignition & Sensors (.json - Cliff-to-Zero Stock Collapse)
    (OUT_DIR / "08_heartland_cliff_zero.json").write_text(
        json.dumps(
            {
                f"generated_at": "{fresh_ts}",
                "records": [
                    {
                        "brand": "STANDARD",
                        "part_number": "UF-540",
                        "description": "Direct Ignition Coil",
                        "qty": 0,
                        "price": 38.90,
                        "year": "2018",
                        "make": "Hyundai",
                        "model": "Elantra",
                        "engine": "2.0L L4",
                    },
                    {
                        "brand": "DELPHI",
                        "part_number": "GN10328",
                        "description": "Pencil Ignition Coil",
                        "qty": 0,
                        "price": 42.15,
                        "year": "2019",
                        "make": "Chevrolet",
                        "model": "Cruze",
                        "engine": "1.4L L4",
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # 09: Sunbelt Classic & Muscle Restoration (.xlsx - Leading Zeros & 0% ACES Fitment)
    write_minimal_xlsx(
        OUT_DIR / "09_sunbelt_classic_leading_zeros.xlsx",
        {
            "Catalog": [
                ["brand", "part_number", "description", "qty", "price"],
                ["MOROSO", "00459-A", "Billet Aluminum Valve Cover Breather", "14", "34.99"],
                ["EDELBROCK", "001406", "Performer 600 CFM Carburetor", "6", "389.95"],
                ["HOLLEY", "0080457S", "4160 600 CFM Vacuum Secondary Carb", "9", "419.00"],
            ]
        },
    )

    # 10: Keystone Remanufactured Alternators (.csv - Stale Feed + Negative Core + Duplicate SKU)
    (OUT_DIR / "10_keystone_stale_and_core.csv").write_text(
        "brand,part_number,description,qty,price,core_charge,year,make,model,engine,updated_at\n"
        f"REMY,21844,Remanufactured Alternator 130A,11,148.00,-25.00,2015,Ford,Fusion,2.5L L4,{stale_ts}\n"
        f"TYC,2-11294,Replacement Alternator 110A,7,132.50,20.00,2016,Nissan,Altima,2.5L L4,{stale_ts}\n"
        f"TYC,2-11294,Replacement Alternator 110A,7,132.50,20.00,2016,Nissan,Altima,2.5L L4,{stale_ts}\n",
        encoding="utf-8",
    )

    print(f"Generated 10 supplier case study feeds in {OUT_DIR}")


if __name__ == "__main__":
    main()
