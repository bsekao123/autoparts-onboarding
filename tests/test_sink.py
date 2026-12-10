"""Stdlib unittest suite for onboard.store.sink (FileSink Two-Key, Idempotency, Rollback)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINE_DIR))

from onboard.store.db import init_store  # noqa: E402
from onboard.store.sink import (  # noqa: E402
    FileSink,
    NormalizedBatch,
    SinkGateError,
    SnapshotNotFoundError,
)


class TestFileSink(unittest.TestCase):
    """Verify FileSink stage, Two-Key Safety, idempotent promote, and rollback."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir, self.conn = init_store(Path(self._tmp.name) / "DATA_DIR")
        self.clock_value = "2026-12-10T12:00:00Z"
        self.sink = FileSink(self.data_dir, self.conn, clock=lambda: self.clock_value)

    def tearDown(self) -> None:
        self.conn.close()
        self._tmp.cleanup()

    def _make_batch(
        self,
        *,
        run_id: str = "run-001",
        supplier_id: str = "sup-apex",
        gate1_verdict: str = "PASS",
        gate2_verdict: str = "PASS",
        sku: str = "0986494561",
    ) -> NormalizedBatch:
        return NormalizedBatch(
            run_id=run_id,
            supplier_id=supplier_id,
            config_version="1.0.0",
            input_sha256="a" * 64,
            gate1_verdict=gate1_verdict,
            gate2_verdict=gate2_verdict,
            rows=(
                {
                    "brand": "BOSCH",
                    "part_number": sku,
                    "qoh": 10,
                    "atp": 8,
                    "unit_price": 42.5,
                },
            ),
            actor="alice.ops",
            created_at=self.clock_value,
        )

    def test_stage_writes_artifact_and_staged_row(self) -> None:
        receipt = self.sink.stage(self._make_batch())
        self.assertEqual(receipt.run_id, "run-001")
        self.assertEqual(receipt.supplier_id, "sup-apex")
        self.assertEqual(receipt.sku_count, 1)
        self.assertTrue(Path(receipt.stage_path).exists())

        row = self.conn.execute(
            "SELECT status, payload_sha256 FROM publish_snapshots WHERE snapshot_id = ?;",
            (receipt.snapshot_id,),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "STAGED")
        self.assertEqual(row["payload_sha256"], receipt.payload_sha256)

    def test_two_key_safety_blocks_unapproved_or_block_verdict(self) -> None:
        blocked = self.sink.stage(self._make_batch(run_id="run-blk", gate1_verdict="BLOCK"))
        with self.assertRaises(SinkGateError):
            self.sink.promote(blocked.snapshot_id, "idem-blk-1", approved_by="alice.ops")

        passed = self.sink.stage(self._make_batch(run_id="run-ok", gate1_verdict="PASS"))
        for bad_actor in ("", "   ", "system", "SYSTEM"):
            with self.assertRaises(SinkGateError):
                self.sink.promote(passed.snapshot_id, f"idem-{bad_actor}", approved_by=bad_actor)

    def test_promote_succeeds_and_is_idempotent(self) -> None:
        staged = self.sink.stage(self._make_batch())
        pub1 = self.sink.promote(staged.snapshot_id, "idem-key-100", approved_by="alice.ops")
        self.assertFalse(pub1.idempotent_replay)
        self.assertEqual(pub1.status, "PUBLISHED")
        self.assertEqual(pub1.approved_by, "alice.ops")
        self.assertTrue(Path(pub1.published_path).exists())

        row = self.conn.execute(
            "SELECT status FROM publish_snapshots WHERE snapshot_id = ?;",
            (pub1.snapshot_id,),
        ).fetchone()
        self.assertEqual(row["status"], "PUBLISHED")

        # Replaying with the exact same idempotency_key must not create duplicate rows.
        count_before = self.conn.execute(
            "SELECT COUNT(*) FROM publish_snapshots;"
        ).fetchone()[0]
        pub2 = self.sink.promote(staged.snapshot_id, "idem-key-100", approved_by="alice.ops")
        count_after = self.conn.execute(
            "SELECT COUNT(*) FROM publish_snapshots;"
        ).fetchone()[0]

        self.assertTrue(pub2.idempotent_replay)
        self.assertEqual(pub2.receipt_sha256, pub1.receipt_sha256)
        self.assertEqual(count_before, count_after)

    def test_deterministic_receipt_sha256_under_frozen_clock(self) -> None:
        tmp2 = tempfile.TemporaryDirectory()
        try:
            d2, c2 = init_store(Path(tmp2.name) / "DATA_DIR")
            try:
                sink2 = FileSink(d2, c2, clock=lambda: self.clock_value)
                s1 = self.sink.stage(self._make_batch())
                p1 = self.sink.promote(s1.snapshot_id, "idem-det", approved_by="alice.ops")

                s2 = sink2.stage(self._make_batch())
                p2 = sink2.promote(s2.snapshot_id, "idem-det", approved_by="alice.ops")
                self.assertEqual(p1.receipt_sha256, p2.receipt_sha256)
            finally:
                c2.close()
        finally:
            tmp2.cleanup()

    def test_rollback_restores_v1_payload_and_chains_parent_snapshot(self) -> None:
        s1 = self.sink.stage(self._make_batch(run_id="run-v1", sku="SKU-V1"))
        p1 = self.sink.promote(s1.snapshot_id, "idem-v1", approved_by="alice.ops")
        v1_active_bytes = Path(p1.published_path).read_bytes()

        self.clock_value = "2026-12-10T12:05:00Z"
        s2 = self.sink.stage(self._make_batch(run_id="run-v2", sku="SKU-V2"))
        p2 = self.sink.promote(s2.snapshot_id, "idem-v2", approved_by="alice.ops")
        self.assertNotEqual(Path(p2.published_path).read_bytes(), v1_active_bytes)

        self.clock_value = "2026-12-10T12:10:00Z"
        rb = self.sink.rollback(p1.snapshot_id, approved_by="bob.ops")
        self.assertEqual(rb.target_snapshot_id, p1.snapshot_id)
        self.assertEqual(rb.restored_sku_count, 1)

        active_path = Path(p2.published_path).parent / "active.json"
        restored_bytes = active_path.read_bytes()
        self.assertEqual(json.loads(restored_bytes), json.loads(v1_active_bytes))

        rb_row = self.conn.execute(
            "SELECT action, status, parent_snapshot_id FROM publish_snapshots WHERE snapshot_id = ?;",
            (rb.rollback_snapshot_id,),
        ).fetchone()
        self.assertIsNotNone(rb_row)
        self.assertEqual(rb_row["action"], "ROLLBACK")
        self.assertEqual(rb_row["status"], "ROLLED_BACK")
        self.assertEqual(rb_row["parent_snapshot_id"], p1.snapshot_id)

        with self.assertRaises(SnapshotNotFoundError):
            self.sink.rollback("snap-does-not-exist", approved_by="bob.ops")


if __name__ == "__main__":
    unittest.main()
