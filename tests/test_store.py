"""Stdlib unittest suite for onboard.store.db (SQLite STRICT WAL, blobs, GC)."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.store.db import (  # noqa: E402
    CHUNK_SIZE,
    DEFAULT_BUSY_TIMEOUT_MS,
    DEFAULT_MAX_UPLOAD_MB,
    MAX_FINDING_SAMPLES_PER_CHECK,
    SCHEMA_VERSION,
    UploadSizeLimitError,
    append_stage_event,
    checkpoint_wal,
    connect_db,
    gc_staging,
    get_blob_path,
    init_store,
    insert_staged_skus,
    list_stage_events,
    lookup_mapping_memory,
    lookup_staged_sku,
    migrate_db,
    record_gate_findings,
    store_blob_stream,
    upsert_mapping_memory,
)

EXPECTED_STRICT_TABLES = (
    "suppliers",
    "connectors",
    "pipeline_runs",
    "stage_events",
    "gate_findings",
    "mapping_memory",
    "staged_skus",
    "publish_snapshots",
)


class TestSqliteStrictStore(unittest.TestCase):
    """Verify SQLite STRICT schema, WAL concurrency, blobs, and GC."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "DATA_DIR"
        self.resolved_dir, self.conn = init_store(self.data_dir)
        self.db_path = self.resolved_dir / "onboard.db"

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
        self._tmp.cleanup()

    def test_wal_pragmas_and_idempotent_migrations(self) -> None:
        journal = self.conn.execute("PRAGMA journal_mode;").fetchone()[0]
        busy = self.conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        fk = self.conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        user_ver = self.conn.execute("PRAGMA user_version;").fetchone()[0]

        self.assertEqual(str(journal).lower(), "wal")
        self.assertEqual(int(busy), DEFAULT_BUSY_TIMEOUT_MS)
        self.assertEqual(int(fk), 1)
        self.assertEqual(int(user_ver), SCHEMA_VERSION)
        self.assertEqual(SCHEMA_VERSION, 1)

        # Re-running migrate_db() must be idempotent.
        self.assertEqual(migrate_db(self.conn), 1)
        self.assertEqual(migrate_db(self.conn), 1)
        self.assertEqual(self.conn.execute("PRAGMA user_version;").fetchone()[0], 1)

    def test_all_eight_tables_exist_and_declare_strict(self) -> None:
        rows = self.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
        ).fetchall()
        table_sql = {row["name"]: row["sql"] for row in rows}
        for table in EXPECTED_STRICT_TABLES:
            self.assertIn(table, table_sql, f"Missing expected table: {table}")
            self.assertIn(
                "STRICT",
                table_sql[table].upper(),
                f"Table {table} must declare STRICT mode",
            )

    def test_strict_type_rejection_on_integer_columns(self) -> None:
        # Disable FK checks in this isolated test so STRICT type enforcement is
        # tested directly without masking behind parent-row FK errors.
        self.conn.execute("PRAGMA foreign_keys=OFF;")
        for table_name in ("pipeline_runs", "staged_skus"):
            cols = self.conn.execute(f"PRAGMA table_info({table_name});").fetchall()
            col_names: list[str] = []
            col_vals: list[object] = []
            found_int_col = False
            for col in cols:
                cname = col["name"]
                ctype = (col["type"] or "").upper()
                is_pk = bool(col["pk"])
                if is_pk and ctype == "INTEGER":
                    continue
                col_names.append(cname)
                if ctype == "INTEGER" and not found_int_col:
                    col_vals.append("not-an-integer")
                    found_int_col = True
                elif ctype == "INTEGER":
                    col_vals.append(1)
                elif ctype == "REAL":
                    col_vals.append(1.0)
                else:
                    col_vals.append("val")

            self.assertTrue(
                found_int_col, f"{table_name} must have at least one INTEGER column"
            )
            placeholders = ", ".join("?" for _ in col_names)
            sql = f"INSERT INTO {table_name} ({', '.join(col_names)}) VALUES ({placeholders});"
            with self.assertRaises(sqlite3.IntegrityError):
                self.conn.execute(sql, tuple(col_vals))

    def _seed_run(
        self,
        run_id: str,
        supplier_id: str = "sup-1",
        connector_id: str = "conn-1",
    ) -> None:
        now = "2026-12-10T12:00:00Z"
        self.conn.execute(
            """
            INSERT OR IGNORE INTO suppliers (
                supplier_id, name, supplier_class, status, reliability_score, created_at, updated_at
            ) VALUES (?, ?, 'D', 'active', 1.0, ?, ?);
            """,
            (supplier_id, f"Supplier {supplier_id}", now, now),
        )
        self.conn.execute(
            """
            INSERT OR IGNORE INTO connectors (
                connector_id, supplier_id, config_version, supplier_class, format_type,
                config_json, config_sha256, created_at, updated_at
            ) VALUES (?, ?, '1.0.0', 'D', 'csv', '{}', ?, ?, ?);
            """,
            (connector_id, supplier_id, "0" * 64, now, now),
        )
        self.conn.execute(
            """
            INSERT OR IGNORE INTO pipeline_runs (
                run_id, supplier_id, connector_id, config_version, input_sha256,
                input_filename, input_bytes, status, actor, started_at
            ) VALUES (?, ?, ?, '1.0.0', ?, 'feed.csv', 128, 'RUNNING', 'operator', ?);
            """,
            (run_id, supplier_id, connector_id, "a" * 64, now),
        )
        self.conn.commit()

    def test_concurrent_multithreaded_writer_monotonic_seq_num(self) -> None:
        num_threads = 6
        events_per_thread = 15
        run_id = "run-concurrent-001"
        self._seed_run(run_id)
        barrier = threading.Barrier(num_threads)
        errors: list[BaseException] = []
        allocated_seqs: list[int] = []
        seq_lock = threading.Lock()

        def worker(tid: int) -> None:
            t_conn = connect_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                for idx in range(events_per_thread):
                    seq = append_stage_event(
                        t_conn,
                        run_id,
                        "intake",
                        "started",
                        clock_owner="system",
                        payload={"thread": tid, "iter": idx},
                    )
                    with seq_lock:
                        allocated_seqs.append(seq)
            except BaseException as exc:  # pragma: no cover - failure capture
                with seq_lock:
                    errors.append(exc)
            finally:
                t_conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(num_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(errors, [], f"Concurrent writers raised errors: {errors}")
        expected_total = num_threads * events_per_thread
        events = list_stage_events(self.conn, run_id)
        self.assertEqual(len(events), expected_total)
        seqs = [ev["seq_num"] for ev in events]
        self.assertEqual(seqs, list(range(1, expected_total + 1)))
        self.assertEqual(sorted(allocated_seqs), list(range(1, expected_total + 1)))

    def test_covering_index_query_plan_and_sku_lookup(self) -> None:
        plan_rows = self.conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT * FROM staged_skus
            WHERE supplier_id = ? AND brand_norm = ? AND part_number_norm = ?
            ORDER BY sku_row_id ASC;
            """,
            ("sup-1", "BOSCH", "0986494561"),
        ).fetchall()
        details = " ".join(str(row["detail"]) for row in plan_rows)
        self.assertIn("idx_staged_skus_brand_part", details)

        self._seed_run("run-sku-001", supplier_id="sup-1")
        inserted = insert_staged_skus(
            self.conn,
            "run-sku-001",
            "sup-1",
            [
                {
                    "brand_norm": "BOSCH",
                    "part_number_norm": "0986494561",
                    "qoh": 12,
                    "atp": 10,
                    "unit_price": 45.50,
                    "core_charge": 0.0,
                    "has_aces_fitment": 1,
                    "line_number": 2,
                },
                {
                    "brand_norm": "MOOG",
                    "part_number_norm": "K750019",
                    "qoh": 4,
                    "atp": 2,
                    "unit_price": 29.99,
                    "core_charge": 0.0,
                    "has_aces_fitment": 0,
                    "line_number": 3,
                },
            ],
        )
        self.assertEqual(inserted, 2)
        matches = lookup_staged_sku(self.conn, "sup-1", "BOSCH", "0986494561")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["part_number_norm"], "0986494561")

    def test_record_gate_findings_500_row_cap(self) -> None:
        self.assertEqual(MAX_FINDING_SAMPLES_PER_CHECK, 500)
        self._seed_run("run-cap-001", supplier_id="sup-cap")
        findings = [
            {
                "check_id": "gate1.negative_qty",
                "severity": "CRITICAL",
                "category": "schema",
                "line_number": i + 2,
                "sku": f"SKU-{i:04d}",
                "message": "Negative quantity",
                "sample_value": "-1",
            }
            for i in range(1250)
        ]
        summary = record_gate_findings(
            self.conn,
            "run-cap-001",
            "gate1",
            findings,
            max_samples_per_check=500,
        )
        self.assertIn("gate1.negative_qty", summary)
        self.assertEqual(summary["gate1.negative_qty"]["stored"], 500)
        self.assertEqual(summary["gate1.negative_qty"]["total_failure_count"], 1250)
        self.assertTrue(summary["gate1.negative_qty"]["is_capped"])

        stored_rows = self.conn.execute(
            """
            SELECT COUNT(*) AS cnt, MAX(total_failure_count) AS total_cnt, MAX(is_capped) AS capped
            FROM gate_findings
            WHERE run_id = ? AND check_id = ?;
            """,
            ("run-cap-001", "gate1.negative_qty"),
        ).fetchone()
        self.assertEqual(int(stored_rows["cnt"]), 500)
        self.assertEqual(int(stored_rows["total_cnt"]), 1250)
        self.assertEqual(int(stored_rows["capped"]), 1)

    def test_blob_stream_chunked_storage_and_deduplication(self) -> None:
        import io

        payload = b"PART,BRAND,QTY,PRICE\n" + (b"12345,BOSCH,10,25.50\n" * 10000)
        self.assertGreater(len(payload), CHUNK_SIZE)

        rec1 = store_blob_stream(io.BytesIO(payload), self.resolved_dir)
        self.assertFalse(rec1.deduplicated)
        self.assertEqual(rec1.byte_size, len(payload))
        expected_path = get_blob_path(self.resolved_dir, rec1.sha256)
        self.assertEqual(rec1.path, expected_path)
        self.assertTrue(expected_path.exists())
        self.assertEqual(
            expected_path,
            self.resolved_dir / "uploads" / rec1.sha256[:2] / f"{rec1.sha256}.blob",
        )

        rec2 = store_blob_stream(io.BytesIO(payload), self.resolved_dir)
        self.assertTrue(rec2.deduplicated)
        self.assertEqual(rec2.sha256, rec1.sha256)
        self.assertEqual(rec2.path, rec1.path)

    def test_upload_size_limit_small_and_50mb_plus_one_probe(self) -> None:
        import io

        # 1) Small custom cap
        with self.assertRaises(UploadSizeLimitError):
            store_blob_stream(io.BytesIO(b"x" * 1025), self.resolved_dir, max_bytes=1024)
        tmp_dir = self.resolved_dir / "uploads" / ".tmp"
        if tmp_dir.exists():
            self.assertEqual(list(tmp_dir.iterdir()), [])

        # 2) Exact 50 MB + 1 byte (52,428,801) oversize probe via hostile generator
        probe_mod_path = REPO_ROOT / "fixtures" / "hostile" / "make_oversize_probe.py"
        if not probe_mod_path.exists():
            self.skipTest("fixtures/hostile/make_oversize_probe.py not present yet")

        import importlib.util

        spec = importlib.util.spec_from_file_location("make_oversize_probe", probe_mod_path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        probe_dest = Path(self._tmp.name) / "oversize_50mb_plus_1.bin"
        out_path, _sha, byte_len = mod.write_oversize_probe(
            probe_dest, target_bytes=DEFAULT_MAX_UPLOAD_MB * 1024 * 1024 + 1
        )
        self.assertEqual(byte_len, 52_428_801)
        with out_path.open("rb") as fh:
            with self.assertRaises(UploadSizeLimitError):
                store_blob_stream(fh, self.resolved_dir)

        if tmp_dir.exists():
            self.assertEqual(list(tmp_dir.iterdir()), [])

    def test_mapping_memory_upsert_and_hit_count(self) -> None:
        self._seed_run("run-mem-001", supplier_id="sup-mem-1")
        upsert_mapping_memory(
            self.conn,
            "sup-mem-1",
            "mfg_part_no",
            "part_number",
            approved_by="alice.ops",
            transform_name="normalize_brand_part",
            confidence=1.0,
        )
        first = lookup_mapping_memory(self.conn, "sup-mem-1", "mfg_part_no")
        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first["canonical_field"], "part_number")
        first_hits = int(first["hit_count"])

        second = lookup_mapping_memory(self.conn, "sup-mem-1", "mfg_part_no")
        self.assertIsNotNone(second)
        assert second is not None
        self.assertEqual(int(second["hit_count"]), first_hits + 1)

    def test_checkpoint_wal_and_gc_staging(self) -> None:
        staging_root = self.resolved_dir / "staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        now = time.time()
        dirs = []
        for idx in range(4):
            d = staging_root / f"run-old-{idx}"
            d.mkdir()
            (d / "batch.json").write_text("{}", encoding="utf-8")
            ts = now - (100 - idx * 10)
            os.utime(d, (ts, ts))
            dirs.append(d)

        tmp_uploads = self.resolved_dir / "uploads" / ".tmp"
        tmp_uploads.mkdir(parents=True, exist_ok=True)
        stale_tmp = tmp_uploads / "aborted.part"
        stale_tmp.write_bytes(b"partial")

        ckpt = checkpoint_wal(self.conn)
        self.assertEqual(len(ckpt), 3)

        gc_res = gc_staging(self.resolved_dir, keep_last=2)
        self.assertIsInstance(gc_res, dict)
        self.assertFalse(dirs[0].exists())
        self.assertFalse(dirs[1].exists())
        self.assertTrue(dirs[2].exists())
        self.assertTrue(dirs[3].exists())
        self.assertFalse(stale_tmp.exists())


if __name__ == "__main__":
    unittest.main()
