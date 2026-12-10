"""M6 Tests for deterministic release build (`tasks.py build`) and Web UI `#ops`."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tarfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestM6BuildAndUI(unittest.TestCase):
    """Verify reproducible release bundle and M6 #ops Web UI."""

    def test_build_is_reproducible_and_clean(self) -> None:
        release_dir = REPO_ROOT / "out" / "release"
        bundle_path = release_dir / "autoparts-onboard-bundle.tar.gz"
        manifest_path = release_dir / "manifest.json"

        proc1 = subprocess.run(
            [sys.executable, "tasks.py", "build"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc1.returncode, 0, msg=proc1.stdout + proc1.stderr)
        self.assertTrue(bundle_path.is_file())
        self.assertTrue(manifest_path.is_file())

        bundle_bytes_1 = bundle_path.read_bytes()
        manifest_bytes_1 = manifest_path.read_bytes()
        manifest_1 = json.loads(manifest_bytes_1.decode("utf-8"))

        proc2 = subprocess.run(
            [sys.executable, "tasks.py", "build"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc2.returncode, 0, msg=proc2.stdout + proc2.stderr)

        bundle_bytes_2 = bundle_path.read_bytes()
        manifest_bytes_2 = manifest_path.read_bytes()
        manifest_2 = json.loads(manifest_bytes_2.decode("utf-8"))

        self.assertEqual(
            hashlib.sha256(bundle_bytes_1).hexdigest(),
            hashlib.sha256(bundle_bytes_2).hexdigest(),
            "Consecutive builds must produce byte-identical tar.gz archives",
        )
        self.assertEqual(manifest_1["bundle_sha256"], manifest_2["bundle_sha256"])
        self.assertEqual(manifest_bytes_1, manifest_bytes_2)
        self.assertGreater(manifest_1["file_count"], 10)

        with tarfile.open(bundle_path, "r:gz") as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
        for name in names:
            self.assertNotIn("DATA_DIR", name)
            self.assertNotIn("__pycache__", name)
            self.assertFalse(Path(name).name.startswith(".env"), f"Leaked .env: {name}")
            self.assertFalse(name.endswith((".blob", ".db", ".db-wal", ".db-shm", ".pyc")))

    def test_ui_ops_elements_and_tier2_static_checks(self) -> None:
        html_text = (REPO_ROOT / "ui" / "index.html").read_text(encoding="utf-8-sig").lstrip("\ufeff")
        for required_id in (
            'id="tab-ops"',
            'id="ops-metrics-box"',
            'id="ops-goodhart-box"',
            'id="ops-queue-box"',
            'id="ops-bottlenecks-box"',
            'id="gc-keep-last"',
            'id="btn-run-gc"',
            'id="ops-gc-status"',
            'id="explain-supplier"',
            'id="explain-sku"',
            'id="explain-run-id"',
            'id="btn-explain-sku"',
            'id="explain-status"',
            'id="explain-result"',
        ):
            self.assertIn(required_id, html_text, f"Missing {required_id} in ui/index.html")

        proc = subprocess.run(
            [sys.executable, "scripts/verify_ui.py", "--no-live"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

        # Run full live check if W1 lineage endpoint is present
        pipeline_pkg = str(REPO_ROOT / "onboarding-pipeline")
        if pipeline_pkg not in sys.path:
            sys.path.insert(0, pipeline_pkg)
        if importlib.util.find_spec("onboard.metrics.lineage") is not None:
            live_proc = subprocess.run(
                [sys.executable, "scripts/verify_ui.py"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(live_proc.returncode, 0, msg=live_proc.stdout + live_proc.stderr)


if __name__ == "__main__":
    unittest.main()
