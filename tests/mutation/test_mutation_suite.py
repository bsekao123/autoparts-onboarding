"""Unittest suite for Adversary Mutation & Clean-Run False-Positive Audit."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from mutate_gates import run_mutation_suite  # noqa: E402


class TestMutationSuite(unittest.TestCase):
    """Verify 0 false positives on clean feeds and 100% recall across 12 adversary mutations."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ["ONBOARD_LLM_ENABLED"] = "0"
        cls.summary = run_mutation_suite()

    def test_clean_baseline_and_multiclass_zero_false_positives(self) -> None:
        self.assertEqual(self.summary["false_positives"], 0)
        for chk in self.summary["clean_audit"]["checks"]:
            with self.subTest(clean_check=chk["name"]):
                self.assertTrue(chk["passed"], f"Clean check failed: {chk}")
                self.assertEqual(chk["critical_count"], 0)
                self.assertEqual(chk["spc_anomaly_count"], 0)
                self.assertEqual(chk["llm_calls"], 0)

    def test_all_twelve_mutations_caught_with_zero_llm(self) -> None:
        self.assertEqual(self.summary["total_mutations"], 12)
        self.assertEqual(self.summary["caught_mutations"], 12)
        self.assertEqual(self.summary["recall"], 1.0)
        self.assertEqual(self.summary["llm_calls"], 0)
        for mut in self.summary["mutations"]:
            with self.subTest(mutation=mut["name"]):
                self.assertTrue(mut["caught"], f"Mutation missed: {mut}")
                self.assertEqual(mut["llm_calls"], 0)
                self.assertGreater(mut["finding_count"], 0)

    def test_cli_script_exits_zero(self) -> None:
        env = dict(os.environ)
        env["ONBOARD_LLM_ENABLED"] = "0"
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "mutate_gates.py")],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"mutate_gates.py failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("Mutation recall: 12/12 = 100.0%", proc.stdout)
        self.assertIn("Clean-run false positives: 0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
