"""Stdlib unittest suite for Milestone M8: Quarantine Retention Pruning (gc) & Autonomous Watcher (watch)."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.__main__ import main as cli_main  # noqa: E402
from onboard.config import seed_default_connectors  # noqa: E402
from onboard.server import create_server  # noqa: E402
from onboard.store import (  # noqa: E402
    connect_db,
    gc_staging,
    get_last_gc_sweep,
    get_watch_stats,
    init_store,
)
from onboard.watch import is_file_stable, watch_inbox  # noqa: E402

CLASS_A_XML = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
CLASS_D_TXT = REPO_ROOT / "fixtures" / "samples" / "class_d_legacy_flat.txt"
FROZEN_CLOCK = "2026-12-11T12:00:00Z"


def _fresh_class_a_bytes() -> bytes:
    raw = CLASS_A_XML.read_bytes()
    ts = FROZEN_CLOCK.encode("ascii")
    return re.sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", ts, raw)


def _col_letter(idx: int) -> str:
    chars: list[str] = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _make_class_e_xlsx(
    *,
    include_one_bad_row: bool = False,
    extra_mystery_header: bool = False,
) -> bytes:
    headers: list[Any] = [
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
    ]
    if extra_mystery_header:
        headers.append("weird_mystery_hdr")

    rows: list[list[Any]] = [headers]
    for i in range(1, 11):
        qty = -5 if (include_one_bad_row and i == 2) else (10 + i)
        row: list[Any] = [
            f"SPK{4400 + i}",
            "BOSCH",
            qty,
            round(19.50 + i, 2),
            0.0,
            2020 + (i % 4),
            "Ford",
            "F-150",
            "3.5L V6",
            FROZEN_CLOCK,
        ]
        if extra_mystery_header:
            row.append(f"val_{i}")
        rows.append(row)

    shared_strings: list[str] = []
    shared_index: dict[str, int] = {}
    for r in rows:
        for val in r:
            if not (isinstance(val, (int, float)) and not isinstance(val, bool)):
                s = str(val)
                if s not in shared_index:
                    shared_index[s] = len(shared_strings)
                    shared_strings.append(s)

    sheet_lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>',
    ]
    for r_idx, r in enumerate(rows, start=1):
        sheet_lines.append(f'<row r="{r_idx}">')
        for c_idx, val in enumerate(r):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                sheet_lines.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                sheet_lines.append(f'<c r="{ref}" t="s"><v>{shared_index[str(val)]}</v></c>')
        sheet_lines.append("</row>")
    sheet_lines.append("</sheetData></worksheet>")

    ss_lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">',
        *[f"<si><t>{escape(s)}</t></si>" for s in shared_strings],
        "</sst>",
    ]

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        '  <Default Extension="xml" ContentType="application/xml"/>\n'
        '  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>\n'
        '  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>\n'
        '  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>\n'
        "</Types>\n"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>\n'
        "</Relationships>\n"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">\n'
        "  <sheets>\n"
        '    <sheet name="Inventory_2026" sheetId="1" r:id="rId1"/>\n'
        "  </sheets>\n"
        "</workbook>\n"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>\n'
        '  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>\n'
        "</Relationships>\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels.encode("utf-8"))
        zf.writestr("xl/sharedStrings.xml", "\n".join(ss_lines).encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", "\n".join(sheet_lines).encode("utf-8"))
    return buf.getvalue()


class TestM8GcAndWatch(unittest.TestCase):
    """Verify M8 quarantine retention GC, autonomous inbox watcher, /api/ops, and UI card."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "DATA_DIR"
        self.inbox_dir = self.data_dir / "inbox"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cli_main(argv)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def _seed_run_row(
        self,
        conn: Any,
        run_id: str,
        *,
        status: str,
        started_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO pipeline_runs (
                run_id, supplier_id, connector_id, config_version,
                input_sha256, input_filename, input_bytes, status, verdict,
                actor, started_at
            ) VALUES (?, ?, ?, '1.0.0', ?, ?, 100, ?, 'WARN', 'operator', ?);
            """,
            (
                run_id,
                "sup_independent_garage_xlsx",
                "conn_class_e_spreadsheet",
                "a" * 64,
                f"{run_id}.csv",
                status,
                started_at,
            ),
        )
        conn.commit()

    def test_gc_quarantine_retention_protects_active_awaiting_held_and_recent_runs(self) -> None:
        resolved, conn = init_store(self.data_dir)
        try:
            seed_default_connectors(conn)
            self._seed_run_row(conn, "run_q_active", status="ACTIVE", started_at="2026-12-01T00:00:00Z")
            self._seed_run_row(
                conn,
                "run_q_await",
                status="AWAITING_MAPPING_CONFIRMATION",
                started_at="2026-12-01T01:00:00Z",
            )
            self._seed_run_row(conn, "run_q_held", status="HELD", started_at="2026-12-01T02:00:00Z")
            self._seed_run_row(conn, "run_q_expired_1", status="COMPLETED", started_at="2026-12-01T03:00:00Z")
            self._seed_run_row(conn, "run_q_expired_2", status="COMPLETED", started_at="2026-12-01T04:00:00Z")
            self._seed_run_row(conn, "run_q_fresh_outside_keep", status="COMPLETED", started_at="2026-12-10T20:00:00Z")
            self._seed_run_row(conn, "run_q_recent_keep", status="COMPLETED", started_at="2026-12-11T10:00:00Z")
        finally:
            conn.close()

        q_dir = resolved / "quarantine"
        q_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        old_ts = now - (72 * 3600)
        fresh_ts = now - (2 * 3600)

        specs = [
            ("run_q_active", old_ts),
            ("run_q_await", old_ts),
            ("run_q_held", old_ts),
            ("run_q_expired_1", old_ts - 120),
            ("run_q_expired_2", old_ts - 60),
            ("run_q_fresh_outside_keep", fresh_ts),
            ("run_q_recent_keep", old_ts),  # Even if file mtime is old, run_id is newest in keep_runs=1!
        ]
        created_files: dict[str, Path] = {}
        for rid, mtime in specs:
            f = q_dir / f"{rid}_rejected_rows.csv"
            f.write_text(f"part_number,quarantine_reason\n{rid},negative qty\n", encoding="utf-8")
            os.utime(f, (mtime, mtime))
            created_files[rid] = f

        expected_reclaimed = (
            created_files["run_q_expired_1"].stat().st_size
            + created_files["run_q_expired_2"].stat().st_size
        )

        # 1. Dry-run reports candidates without deleting any file or writing gc_sweep
        rc_dry, dry_out, _ = self._run_cli(
            [
                "gc",
                "--keep-runs",
                "1",
                "--retention-hours",
                "24",
                "--dry-run",
                "--json",
                "--data-dir",
                str(self.data_dir),
            ]
        )
        self.assertEqual(rc_dry, 0)
        dry_json = json.loads(dry_out)
        self.assertTrue(dry_json["dry_run"])
        self.assertEqual(dry_json["quarantine_deleted_count"], 2)
        self.assertEqual(dry_json["quarantine_reclaimed_bytes"], expected_reclaimed)
        self.assertEqual(dry_json["quarantine_kept_count"], 5)
        for path in created_files.values():
            self.assertTrue(path.exists(), f"Dry run must not delete {path.name}")

        conn = connect_db(resolved / "onboard.db")
        try:
            self.assertIsNone(get_last_gc_sweep(conn))
        finally:
            conn.close()

        # 2. Human-readable text dry-run includes quarantine metrics
        rc_txt, txt_out, _ = self._run_cli(
            [
                "gc",
                "--keep-runs",
                "1",
                "--retention-hours",
                "24",
                "--dry-run",
                "--format",
                "text",
                "--data-dir",
                str(self.data_dir),
            ]
        )
        self.assertEqual(rc_txt, 0)
        self.assertIn("quarantine_deleted_count=2", txt_out)
        self.assertIn(f"quarantine_reclaimed_bytes={expected_reclaimed}", txt_out)
        self.assertIn("quarantine_kept_count=5", txt_out)

        # 3. Real sweep deletes ONLY expired unprotected files and records gc_sweep audit event
        rc_real, real_out, _ = self._run_cli(
            [
                "gc",
                "--keep-runs",
                "1",
                "--retention-hours",
                "24",
                "--json",
                "--data-dir",
                str(self.data_dir),
            ]
        )
        self.assertEqual(rc_real, 0)
        real_json = json.loads(real_out)
        self.assertFalse(real_json["dry_run"])
        self.assertEqual(real_json["quarantine_deleted_count"], 2)
        self.assertEqual(real_json["quarantine_reclaimed_bytes"], expected_reclaimed)
        self.assertEqual(real_json["quarantine_kept_count"], 5)
        self.assertIsNotNone(real_json["gc_sweep"])
        self.assertEqual(real_json["gc_sweep"]["event"], "gc_sweep")

        self.assertFalse(created_files["run_q_expired_1"].exists())
        self.assertFalse(created_files["run_q_expired_2"].exists())
        for kept_rid in (
            "run_q_active",
            "run_q_await",
            "run_q_held",
            "run_q_fresh_outside_keep",
            "run_q_recent_keep",
        ):
            self.assertTrue(
                created_files[kept_rid].exists(),
                f"Protected quarantine CSV must be preserved: {kept_rid}",
            )

        conn = connect_db(resolved / "onboard.db")
        try:
            sweep = get_last_gc_sweep(conn)
            self.assertIsNotNone(sweep)
            assert sweep is not None
            self.assertEqual(sweep["quarantine_deleted_count"], 2)
            self.assertEqual(sweep["quarantine_kept_count"], 5)
        finally:
            conn.close()

    def test_watch_scaffolding_and_ignored_temp_hidden_files(self) -> None:
        rc, out, _ = self._run_cli(
            [
                "watch",
                "--once",
                "--json",
                "--data-dir",
                str(self.data_dir),
                "--inbox-dir",
                str(self.inbox_dir),
                "--clock",
                FROZEN_CLOCK,
                "--stability-delay",
                "0.0",
            ]
        )
        self.assertEqual(rc, 0)
        sweep = json.loads(out)
        self.assertEqual(sweep["processed_count"], 0)

        for cid in (
            "conn_class_a_nexpart",
            "conn_class_b_erp",
            "conn_class_c_rest_api",
            "conn_class_d_legacy_flat",
            "conn_class_e_spreadsheet",
        ):
            self.assertTrue((self.inbox_dir / cid).is_dir(), f"Missing scaffolded dir: {cid}")

        # Place ignored hidden, temp, and 0-byte files
        drop_a = self.inbox_dir / "conn_class_a_nexpart"
        (drop_a / ".hidden.xml").write_bytes(_fresh_class_a_bytes())
        (drop_a / "uploading.xml.tmp").write_bytes(_fresh_class_a_bytes())
        (drop_a / "uploading.xml.part").write_bytes(_fresh_class_a_bytes())
        (drop_a / "uploading.xml.crdownload").write_bytes(_fresh_class_a_bytes())
        empty_xml = drop_a / "empty.xml"
        empty_xml.write_bytes(b"")
        self.assertFalse(is_file_stable(empty_xml, delay_seconds=0.0))

        rc2, out2, _ = self._run_cli(
            [
                "watch",
                "--once",
                "--json",
                "--data-dir",
                str(self.data_dir),
                "--inbox-dir",
                str(self.inbox_dir),
                "--clock",
                FROZEN_CLOCK,
                "--stability-delay",
                "0.0",
            ]
        )
        self.assertEqual(rc2, 0)
        sweep2 = json.loads(out2)
        self.assertEqual(sweep2["processed_count"], 0)
        self.assertFalse((drop_a / "processed").exists())

    def test_watch_case_a_b_c_triage_archiving_and_idempotency(self) -> None:
        # Scaffold first
        watch_inbox(
            data_dir=self.data_dir,
            inbox_dir=self.inbox_dir,
            once=True,
            stability_delay=0.0,
            clock=FROZEN_CLOCK,
        )

        # Case A: Clean Class A Nexpart XML -> COMPLETED PASS, zero escalations
        drop_a = self.inbox_dir / "conn_class_a_nexpart" / "nexpart_drop.xml"
        drop_a.write_bytes(_fresh_class_a_bytes())
        self.assertTrue(is_file_stable(drop_a, delay_seconds=0.01))

        # Case B: Class E XLSX with 1 bad row (<=10%) -> COMPLETED WARN + quarantine CSV + _diagnostic.txt
        drop_b = self.inbox_dir / "conn_class_e_spreadsheet" / "01_quarantine_feed.xlsx"
        drop_b.write_bytes(_make_class_e_xlsx(include_one_bad_row=True))

        # Case C1: Class D legacy flat file with 6 seeded defects -> BLOCK (HELD) + _ACTION_REQUIRED.txt
        drop_c1 = self.inbox_dir / "conn_class_d_legacy_flat" / "legacy_drop.txt"
        drop_c1.write_bytes(CLASS_D_TXT.read_bytes())

        # Case C2: Class E XLSX with unmapped low-confidence header -> AWAITING_MAPPING_CONFIRMATION + _ACTION_REQUIRED.txt
        drop_c2 = self.inbox_dir / "conn_class_e_spreadsheet" / "02_unmapped_headers.xlsx"
        drop_c2.write_bytes(_make_class_e_xlsx(extra_mystery_header=True))

        rc, out, _ = self._run_cli(
            [
                "watch",
                "--once",
                "--json",
                "--data-dir",
                str(self.data_dir),
                "--inbox-dir",
                str(self.inbox_dir),
                "--clock",
                FROZEN_CLOCK,
                "--stability-delay",
                "0.01",
            ]
        )
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 4)
        by_file = {item["filename"]: item for item in lines}

        # Verify Case A
        res_a = by_file["nexpart_drop.xml"]
        self.assertEqual(res_a["triage_case"], "A")
        self.assertEqual(res_a["status"], "COMPLETED")
        self.assertEqual(res_a["verdict"], "PASS")
        self.assertEqual(res_a["quarantined_count"], 0)
        self.assertFalse(res_a["escalated"])
        self.assertIsNone(res_a["escalation_path"])
        self.assertFalse(drop_a.exists())
        self.assertTrue(Path(res_a["archived_path"]).is_file())
        self.assertFalse((self.inbox_dir / "conn_class_a_nexpart" / "escalations").exists())

        # Verify Case B
        res_b = by_file["01_quarantine_feed.xlsx"]
        self.assertEqual(res_b["triage_case"], "B")
        self.assertEqual(res_b["status"], "COMPLETED")
        self.assertEqual(res_b["verdict"], "WARN")
        self.assertEqual(res_b["quarantined_count"], 1)
        self.assertTrue(res_b["escalated"])
        esc_b = Path(res_b["escalation_path"])
        self.assertTrue(esc_b.is_file())
        self.assertTrue(esc_b.name.endswith("_diagnostic.txt"))
        esc_b_text = esc_b.read_text(encoding="utf-8")
        self.assertIn(f"{res_b['run_id']}_rejected_rows.csv", esc_b_text)
        self.assertIn("ONE-EMAIL SUPPLIER DIAGNOSTIC", esc_b_text)
        self.assertFalse(drop_b.exists())
        self.assertTrue(Path(res_b["archived_path"]).is_file())

        # Verify Case C1 (BLOCK)
        res_c1 = by_file["legacy_drop.txt"]
        self.assertEqual(res_c1["triage_case"], "C")
        self.assertEqual(res_c1["verdict"], "BLOCK")
        self.assertTrue(res_c1["escalated"])
        esc_c1 = Path(res_c1["escalation_path"])
        self.assertTrue(esc_c1.is_file())
        self.assertTrue(esc_c1.name.endswith("_ACTION_REQUIRED.txt"))
        esc_c1_text = esc_c1.read_text(encoding="utf-8")
        self.assertIn("http://127.0.0.1:8000/#inspector", esc_c1_text)
        self.assertIn("ONE-EMAIL SUPPLIER DIAGNOSTIC", esc_c1_text)
        self.assertFalse(drop_c1.exists())

        # Verify Case C2 (AWAITING_MAPPING_CONFIRMATION)
        res_c2 = by_file["02_unmapped_headers.xlsx"]
        self.assertEqual(res_c2["triage_case"], "C")
        self.assertEqual(res_c2["status"], "AWAITING_MAPPING_CONFIRMATION")
        self.assertTrue(res_c2["escalated"])
        esc_c2 = Path(res_c2["escalation_path"])
        self.assertTrue(esc_c2.is_file())
        self.assertTrue(esc_c2.name.endswith("_ACTION_REQUIRED.txt"))
        esc_c2_text = esc_c2.read_text(encoding="utf-8")
        self.assertIn("weird_mystery_hdr", esc_c2_text)
        self.assertIn("http://127.0.0.1:8000/#inspector", esc_c2_text)
        self.assertFalse(drop_c2.exists())

        # Second --once run must be a no-op (no re-triggering)
        second = watch_inbox(
            data_dir=self.data_dir,
            inbox_dir=self.inbox_dir,
            once=True,
            stability_delay=0.0,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(second["processed_count"], 0)
        self.assertEqual(second["watch_processed_total"], 4)
        self.assertEqual(second["watch_escalations_total"], 3)

        # Persisted SQLite watch_stats check
        conn = connect_db(self.data_dir / "onboard.db")
        try:
            stats = get_watch_stats(conn)
            self.assertEqual(stats["watch_processed_total"], 4)
            self.assertEqual(stats["watch_escalations_total"], 3)
            self.assertEqual(stats["last_watch_sweep_at"], FROZEN_CLOCK)
        finally:
            conn.close()

    def test_watch_max_files_cap(self) -> None:
        watch_inbox(
            data_dir=self.data_dir,
            inbox_dir=self.inbox_dir,
            once=True,
            stability_delay=0.0,
            clock=FROZEN_CLOCK,
        )
        drop_dir = self.inbox_dir / "conn_class_a_nexpart"
        for idx in range(3):
            (drop_dir / f"drop_{idx}.xml").write_bytes(_fresh_class_a_bytes())

        cycle1 = watch_inbox(
            data_dir=self.data_dir,
            inbox_dir=self.inbox_dir,
            once=True,
            max_files=2,
            stability_delay=0.0,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(cycle1["processed_count"], 2)
        cycle2 = watch_inbox(
            data_dir=self.data_dir,
            inbox_dir=self.inbox_dir,
            once=True,
            max_files=2,
            stability_delay=0.0,
            clock=FROZEN_CLOCK,
        )
        self.assertEqual(cycle2["processed_count"], 1)
        self.assertEqual(cycle2["watch_processed_total"], 3)

    def test_api_ops_and_ui_dark_mode_card(self) -> None:
        srv = create_server("127.0.0.1", 0, data_dir=self.data_dir)
        port = srv.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            # Scaffold and run one Case B file (creates 1 quarantine CSV + 1 processed + 1 escalation)
            watch_inbox(
                data_dir=self.data_dir,
                inbox_dir=self.inbox_dir,
                once=True,
                stability_delay=0.0,
                clock=FROZEN_CLOCK,
            )
            drop_b = self.inbox_dir / "conn_class_e_spreadsheet" / "weekly_feed.xlsx"
            drop_b.write_bytes(_make_class_e_xlsx(include_one_bad_row=True))
            watch_inbox(
                data_dir=self.data_dir,
                inbox_dir=self.inbox_dir,
                once=True,
                stability_delay=0.0,
                clock=FROZEN_CLOCK,
            )

            # Trigger GC via HTTP POST /api/ops/gc (keep_last=5 keeps the fresh quarantine CSV)
            req_gc = urllib.request.Request(
                f"{base_url}/api/ops/gc",
                data=json.dumps({"keep_last": 5}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_gc, timeout=5) as resp_gc:
                self.assertEqual(resp_gc.status, 200)
                gc_body = json.loads(resp_gc.read().decode("utf-8"))
            self.assertEqual(gc_body["quarantine_deleted_count"], 0)
            self.assertEqual(gc_body["quarantine_kept_count"], 1)

            # Fetch GET /api/ops and verify M8 telemetry payload
            with urllib.request.urlopen(f"{base_url}/api/ops", timeout=5) as resp_ops:
                self.assertEqual(resp_ops.status, 200)
                ops = json.loads(resp_ops.read().decode("utf-8"))
            self.assertEqual(ops["quarantine_files_count"], 1)
            self.assertGreater(ops["quarantine_bytes_total"], 0)
            self.assertIsNotNone(ops["last_gc_sweep"])
            self.assertEqual(ops["last_gc_sweep"]["event"], "gc_sweep")
            self.assertEqual(ops["watch_processed_total"], 1)
            self.assertEqual(ops["watch_escalations_total"], 1)
            self.assertEqual(ops["last_watch_sweep_at"], FROZEN_CLOCK)
            self.assertEqual(len(ops["recent_watch_events"]), 1)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=3.0)

        # Verify dark-mode UI card in ui/index.html & /api/ops wiring in ui/app.js
        html_text = (REPO_ROOT / "ui" / "index.html").read_text(encoding="utf-8-sig").lstrip("\ufeff")
        self.assertIn("Autonomous Inbox &amp; Retention", html_text)
        for elem_id in (
            'id="ops-watch-retention-card"',
            'id="ops-quarantine-usage"',
            'id="ops-last-gc-sweep"',
            'id="ops-watch-processed"',
            'id="ops-watch-escalations"',
        ):
            self.assertIn(elem_id, html_text)
        js_text = (REPO_ROOT / "ui" / "app.js").read_text(encoding="utf-8-sig").lstrip("\ufeff")
        self.assertIn('api("/api/ops")', js_text)
        self.assertIn("ops-quarantine-usage", js_text)


if __name__ == "__main__":
    unittest.main()
