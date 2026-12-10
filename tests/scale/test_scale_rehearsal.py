"""1,000-supplier scale rehearsal, 500-row finding cap, WAL truncation, and GC verification."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.metrics.ops import (  # noqa: E402
    compute_ops_bottlenecks,
    compute_ops_metrics,
    compute_ops_queue,
)
from onboard.pipeline import run_pipeline  # noqa: E402
from onboard.store import (  # noqa: E402
    checkpoint_wal,
    gc_staging,
    init_store,
    store_blob_file,
)


def _scale_connector(supplier_id: str, connector_id: str) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "connector_id": connector_id,
        "supplier_id": supplier_id,
        "supplier_name": f"Scale Supplier {supplier_id}",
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
                "aces_year": "aces_year",
                "aces_make": "aces_make",
                "aces_model": "aces_model",
                "aces_engine": "aces_engine",
            },
            "transforms": ["trim_whitespace", "normalize_brand_part", "parse_decimal_price", "coerce_int_qty"],
            "require_human_confirmation_on_unseen": False,
        },
        "gates": {
            "gate1": {"freshness_mode": "warn_unverifiable"},
            "gate2": {"min_aces_fitment_coverage_pct": 0.0},
        },
        "sink": {"type": "file", "target_ref": f"published/{supplier_id}/active.json"},
    }


class TestScaleRehearsal(unittest.TestCase):
    """Prove 1,000-supplier operational scale, finding caps, WAL truncation, and GC hygiene."""

    def setUp(self) -> None:
        self._prev_llm = os.environ.get("ONBOARD_LLM_ENABLED")
        os.environ["ONBOARD_LLM_ENABLED"] = "0"

    def tearDown(self) -> None:
        if self._prev_llm is None:
            os.environ.pop("ONBOARD_LLM_ENABLED", None)
        else:
            os.environ["ONBOARD_LLM_ENABLED"] = self._prev_llm

    def test_1000_supplier_scale_rehearsal_and_finding_cap(self) -> None:
        """Onboard 1,000 suppliers + 620-row high-defect feed; verify caps, WAL truncate, GC, and ops telemetry."""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "DATA_DIR"
            _, conn = init_store(data_dir)
            try:
                # 1. Shared 2-row CSV feed stored once in content-addressed blob store
                small_feed = Path(tmp) / "scale_small.csv"
                small_feed.write_text(
                    "part_number,brand,qoh,unit_price,feed_timestamp,aces_year,aces_make,aces_model,aces_engine\n"
                    "BP-100,BENDIX,12,25.00,2026-12-10T11:30:00Z,2022,Ford,F-150,3.5L V6\n"
                    "BP-101,BENDIX,8,31.00,2026-12-10T11:30:00Z,2022,Ford,F-150,3.5L V6\n",
                    encoding="utf-8",
                )
                blob_rec = store_blob_file(small_feed, data_dir)

                t0 = time.perf_counter()
                for idx in range(1, 1001):
                    sup_id = f"sup_scale_{idx:04d}"
                    conn_id = f"conn_scale_{idx:04d}"
                    cfg = _scale_connector(sup_id, conn_id)
                    run_pipeline(
                        conn,
                        data_dir,
                        connector_config=cfg,
                        blob_sha256=blob_rec.sha256,
                        filename="scale_small.csv",
                        clock="2026-12-10T12:00:00Z",
                        run_id=f"run_scale_{idx:04d}",
                        llm_enabled=False,
                    )
                scale_elapsed = time.perf_counter() - t0
                self.assertLess(scale_elapsed, 30.0, f"1,000-supplier scale rehearsal took {scale_elapsed:.2f}s")

                # 2. 620-row high-defect feed (620 rows with qoh=-1) -> assert 500-row cap & exact total_failure_count=620
                defect_feed = Path(tmp) / "defect_620.csv"
                lines = ["part_number,brand,qoh,unit_price,feed_timestamp"]
                for i in range(620):
                    lines.append(f"DEF-{i:04d},ACME,-1,12.50,2026-12-10T11:30:00Z")
                defect_feed.write_text("\n".join(lines) + "\n", encoding="utf-8")

                defect_res = run_pipeline(
                    conn,
                    data_dir,
                    connector_config=_scale_connector("sup_scale_defect", "conn_scale_defect"),
                    input_path=defect_feed,
                    clock="2026-12-10T12:05:00Z",
                    run_id="run_scale_defect_620",
                    llm_enabled=False,
                )
                self.assertEqual(defect_res["verdict"], "BLOCK")

                stored_rows = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt, MAX(total_failure_count) AS total_cnt, MAX(is_capped) AS capped
                    FROM gate_findings
                    WHERE run_id = ? AND check_id = 'gate1.negative_qty';
                    """,
                    ("run_scale_defect_620",),
                ).fetchone()
                self.assertLessEqual(int(stored_rows["cnt"]), 500)
                self.assertEqual(int(stored_rows["cnt"]), 500)
                self.assertEqual(int(stored_rows["total_cnt"]), 620)
                self.assertEqual(int(stored_rows["capped"]), 1)

                # 3. WAL truncation & disk budget verification
                checkpoint_wal(conn)
                wal_path = data_dir / "onboard.db-wal"
                wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
                self.assertEqual(wal_bytes, 0, f"WAL file not truncated: {wal_bytes} bytes")

                db_bytes = (data_dir / "onboard.db").stat().st_size
                self.assertLess(db_bytes, 50 * 1024 * 1024, f"onboard.db exceeded 50 MB: {db_bytes} bytes")

                # 4. Ops telemetry at 1,000+ supplier scale
                metrics = compute_ops_metrics(conn)
                queue = compute_ops_queue(conn)
                bottlenecks = compute_ops_bottlenecks(conn)

                self.assertGreaterEqual(metrics["total_runs"], 1001)
                self.assertEqual(metrics["llm_calls_per_onboarding"], 0.0)
                self.assertGreaterEqual(metrics["mapping_memory_hit_rate"], 0.0)
                self.assertLessEqual(metrics["mapping_memory_hit_rate"], 1.0)
                self.assertIn("active_runs", queue)
                self.assertIn("held_runs", queue)
                self.assertIn("active_bottleneck_id", bottlenecks)
                self.assertGreater(len(bottlenecks["ranked_bottlenecks"]), 0)
            finally:
                conn.close()

            # 5. GC staging pruning (--keep-last 5)
            gc_res = gc_staging(data_dir, keep_last=5)
            self.assertLessEqual(len(gc_res["kept_runs"]), 5)
            staging_subdirs = [p for p in (data_dir / "staging").iterdir() if p.is_dir()]
            self.assertLessEqual(len(staging_subdirs), 5)

            print(
                f"\n[SCALE TELEMETRY] 1,000 suppliers in {scale_elapsed:.2f}s | "
                f"onboard.db={db_bytes / (1024 * 1024):.2f} MB | wal_bytes={wal_bytes} | "
                f"staging_kept={len(staging_subdirs)}"
            )


if __name__ == "__main__":
    unittest.main()
