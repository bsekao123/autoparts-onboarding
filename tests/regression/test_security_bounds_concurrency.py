"""Security bounds, LLM redaction cap, and multi-process SQLite WAL concurrency tests."""

from __future__ import annotations

import http.client
import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

import tasks  # noqa: E402
from onboard.normalize.fuzzy_mapper import resolve_with_memory_and_fuzzy  # noqa: E402
from onboard.normalize.mapper import resolve_headers  # noqa: E402
from onboard.pipeline import run_pipeline  # noqa: E402
from onboard.server import create_server  # noqa: E402
from onboard.store import connect_db, init_store  # noqa: E402


def _wal_worker(
    worker_idx: int,
    data_dir_str: str,
    feed_path_str: str,
    barrier: Any,
    out_queue: Any,
) -> None:
    """Module-level worker for multi-process SQLite WAL concurrent writer stress test."""
    if str(PIPELINE_DIR) not in sys.path:
        sys.path.insert(0, str(PIPELINE_DIR))
    from onboard.pipeline import run_pipeline as worker_run_pipeline
    from onboard.store import connect_db as worker_connect_db

    data_dir = Path(data_dir_str)
    feed_path = Path(feed_path_str)
    cfg = {
        "schema_version": "1.0",
        "connector_id": f"conn_wal_w{worker_idx}",
        "supplier_id": f"sup_wal_w{worker_idx}",
        "supplier_name": f"WAL Worker {worker_idx}",
        "supplier_class": "E",
        "config_version": "1.0.0",
        "transport": {"type": "upload", "cadence_hours": 24, "stale_after_hours": 72},
        "intake": {"format": "csv", "encoding": "auto", "delimiter": ",", "has_header": True},
        "mapping": {
            "field_map": {
                "part_number": "part_number",
                "brand": "brand",
                "qoh": "qoh",
                "unit_price": "unit_price",
                "feed_timestamp": "feed_timestamp",
            },
            "transforms": ["trim_whitespace", "normalize_brand_part", "parse_decimal_price", "coerce_int_qty"],
            "require_human_confirmation_on_unseen": False,
        },
        "gates": {
            "gate1": {"freshness_mode": "warn_unverifiable"},
            "gate2": {"min_aces_fitment_coverage_pct": 0.0},
        },
        "sink": {"type": "file", "target_ref": f"published/sup_wal_w{worker_idx}/active.json"},
    }

    barrier.wait(timeout=15.0)
    conn = worker_connect_db(data_dir / "onboard.db")
    try:
        for run_idx in range(3):
            res = worker_run_pipeline(
                conn,
                data_dir,
                connector_config=cfg,
                input_path=feed_path,
                clock=f"2026-12-10T12:00:0{run_idx}Z",
                run_id=f"run_wal_w{worker_idx}_{run_idx}",
                llm_enabled=False,
            )
            out_queue.put(("ok", res["run_id"]))
    except Exception as exc:  # noqa: BLE001
        out_queue.put(("err", f"worker {worker_idx}: {type(exc).__name__}: {exc}"))
    finally:
        conn.close()


class TestSecurityBoundsConcurrency(unittest.TestCase):
    """Verify streaming 413 abort, <=5 masked sample cap, and multi-process SQLite WAL safety."""

    def setUp(self) -> None:
        self._prev_llm = os.environ.get("ONBOARD_LLM_ENABLED")
        os.environ["ONBOARD_LLM_ENABLED"] = "0"

    def tearDown(self) -> None:
        if self._prev_llm is None:
            os.environ.pop("ONBOARD_LLM_ENABLED", None)
        else:
            os.environ["ONBOARD_LLM_ENABLED"] = self._prev_llm

    def test_streaming_upload_exceeding_50mb_aborts_413(self) -> None:
        """Stream >50 MB multipart upload in 256 KB chunks; assert HTTP 413 PAYLOAD_TOO_LARGE and 0 orphan blobs."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            srv = create_server("127.0.0.1", 0, data_dir=data_dir)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                boundary = "----OversizeStreamBoundary51MB"
                head = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="supplier_id"\r\n\r\nsup_oversize\r\n'
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="oversize_51mb.csv"\r\n'
                    f"Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8")
                tail = f"\r\n--{boundary}--\r\n".encode("utf-8")

                payload_bytes = 51 * 1024 * 1024  # 51 MB (> 50 MB limit)
                total_len = len(head) + payload_bytes + len(tail)
                chunk = b"A,B,1,9.99\n" * 24000  # ~264 KB reusable chunk

                hc = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    hc.putrequest("POST", "/api/uploads")
                    hc.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
                    hc.putheader("Content-Length", str(total_len))
                    hc.endheaders()
                    try:
                        hc.send(head)
                        remaining = payload_bytes
                        while remaining > 0:
                            to_send = chunk if remaining >= len(chunk) else chunk[:remaining]
                            hc.send(to_send)
                            remaining -= len(to_send)
                        hc.send(tail)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

                    resp = hc.getresponse()
                    raw = resp.read().decode("utf-8")
                    body = json.loads(raw)
                finally:
                    hc.close()

                self.assertEqual(resp.status, 413)
                self.assertEqual(body["error_code"], "PAYLOAD_TOO_LARGE")

                uploads_dir = data_dir / "uploads"
                blobs = list(uploads_dir.rglob("*.blob")) if uploads_dir.exists() else []
                self.assertEqual(blobs, [], f"Orphaned .blob files remained after 413 abort: {blobs}")
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3.0)

    def test_llm_redaction_and_5_row_sample_cap(self) -> None:
        """25 sensitive rows produce <=5 masked samples per unseen header, 0 LLM calls, and Rule 5 catches >5."""
        rows = []
        for i in range(25):
            rows.append(
                {
                    "_line_number": i + 2,
                    "part_number": f"PN-{i:03d}",
                    "brand": "ACME",
                    "qoh": "10",
                    "unit_price": "19.99",
                    "vendor_contact_weird": (
                        f"rep{i}@supplier.com 555-123-45{i:02d} "
                        f"token=sk_live_abcdef1234567890_{i}"
                    ),
                }
            )

        res_mapper = resolve_headers(
            None,
            "sup_redact",
            ("part_number", "brand", "qoh", "unit_price", "vendor_contact_weird"),
            rows,
            {"field_map": {}, "require_human_confirmation_on_unseen": True},
            llm_enabled=False,
        )
        self.assertEqual(res_mapper.llm_calls, 0)
        self.assertTrue(res_mapper.requires_confirmation)
        self.assertEqual(len(res_mapper.unseen_proposals), 1)
        samples = res_mapper.unseen_proposals[0]["masked_samples"]
        self.assertLessEqual(len(samples), 5)
        self.assertGreater(len(samples), 0)
        for s in samples:
            self.assertNotIn("@supplier.com", s)
            self.assertNotIn("555-123-45", s)
            self.assertNotIn("sk_live_abcdef", s)

        res_fuzzy = resolve_with_memory_and_fuzzy(
            None,
            "sup_redact",
            ("part_number", "brand", "qoh", "unit_price", "vendor_contact_weird"),
            rows,
            {"field_map": {}, "require_human_confirmation_on_unseen": True},
        )
        self.assertEqual(res_fuzzy["llm_calls"], 0)
        self.assertLessEqual(len(res_fuzzy["unseen_proposals"][0]["masked_samples"]), 5)

        # Also test pipeline AWAITING_MAPPING_CONFIRMATION payload
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            _, conn = init_store(data_dir)
            try:
                csv_p = Path(tmp) / "unseen.csv"
                hdr = "part_number,brand,qoh,unit_price,vendor_contact_weird\n"
                body = "".join(
                    f"PN-{i:03d},ACME,10,19.99,rep{i}@supplier.com 555-123-45{i:02d} bearer=secret_tok_{i}\n"
                    for i in range(25)
                )
                csv_p.write_text(hdr + body, encoding="utf-8")
                cfg = {
                    "schema_version": "1.0",
                    "connector_id": "conn_redact",
                    "supplier_id": "sup_redact",
                    "supplier_name": "Redact Supplier",
                    "supplier_class": "E",
                    "config_version": "1.0.0",
                    "intake": {"format": "csv", "delimiter": ","},
                    "mapping": {"field_map": {}, "require_human_confirmation_on_unseen": True},
                    "gates": {"gate1": {}, "gate2": {"min_aces_fitment_coverage_pct": 0.0}},
                }
                p_res = run_pipeline(conn, data_dir, connector_config=cfg, input_path=csv_p, llm_enabled=False)
                self.assertEqual(p_res["status"], "AWAITING_MAPPING_CONFIRMATION")
                self.assertLessEqual(len(p_res["unseen_headers"][0]["masked_samples"]), 5)
                for s in p_res["unseen_headers"][0]["masked_samples"]:
                    self.assertNotIn("@supplier.com", s)
                    self.assertNotIn("secret_tok_", s)
            finally:
                conn.close()

        # Rule 5 AST check
        bad_kw = tasks.lint_source(
            "onboarding-pipeline/onboard/normalize/bad_kw.py",
            "def propose_with_llm(rows):\n    return collect(rows, max_rows=6)\n",
        )
        self.assertTrue(any("[Rule 5]" in v for v in bad_kw))
        bad_slice = tasks.lint_source(
            "onboarding-pipeline/onboard/normalize/bad_slice.py",
            "def propose_with_llm(rows):\n    return rows[:10]\n",
        )
        self.assertTrue(any("[Rule 5]" in v for v in bad_slice))

    def test_multiprocess_sqlite_wal_concurrent_writers(self) -> None:
        """6 OS processes execute 3 run_pipeline() calls each (18 total) simultaneously against one SQLite WAL DB."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            _, conn = init_store(data_dir)
            conn.close()

            feed_path = Path(tmp) / "wal_feed.csv"
            feed_path.write_text(
                "part_number,brand,qoh,unit_price,feed_timestamp\n"
                "BP-100,BENDIX,15,24.50,2026-12-10T11:30:00Z\n",
                encoding="utf-8",
            )

            ctx = multiprocessing.get_context("spawn")
            barrier = ctx.Barrier(6)
            out_q = ctx.Queue()
            procs = [
                ctx.Process(
                    target=_wal_worker,
                    args=(idx, str(data_dir), str(feed_path), barrier, out_q),
                )
                for idx in range(6)
            ]
            for p in procs:
                p.start()
            for p in procs:
                p.join(timeout=30.0)
                self.assertEqual(p.exitcode, 0, f"Worker process exited with {p.exitcode}")

            results = [out_q.get(timeout=2.0) for _ in range(18)]
            errors = [msg for status, msg in results if status != "ok"]
            self.assertEqual(errors, [], f"Concurrent WAL writer errors: {errors}")

            verify_conn = connect_db(data_dir / "onboard.db")
            try:
                mode = verify_conn.execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")

                run_count = verify_conn.execute("SELECT COUNT(*) FROM pipeline_runs;").fetchone()[0]
                self.assertEqual(run_count, 18)

                run_ids = [
                    r[0]
                    for r in verify_conn.execute("SELECT run_id FROM pipeline_runs ORDER BY run_id ASC;").fetchall()
                ]
                for rid in run_ids:
                    seqs = [
                        int(r[0])
                        for r in verify_conn.execute(
                            "SELECT seq_num FROM stage_events WHERE run_id = ? ORDER BY seq_num ASC;",
                            (rid,),
                        ).fetchall()
                    ]
                    self.assertEqual(seqs, list(range(1, len(seqs) + 1)), f"Non-monotonic seq_num for {rid}: {seqs}")
            finally:
                verify_conn.close()


if __name__ == "__main__":
    unittest.main()
