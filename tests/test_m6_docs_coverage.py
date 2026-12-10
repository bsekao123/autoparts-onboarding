"""M6 Documentation, Playbooks, Runbooks & Plain-Language Explain Coverage Tests."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CHECKS_DIR = REPO_ROOT / "onboarding-pipeline" / "onboard" / "checks"
ADR_DIR = REPO_ROOT / "docs" / "adr"
EXPLAIN_DIR = REPO_ROOT / "docs" / "explain"
PLAYBOOKS_DIR = REPO_ROOT / "docs" / "playbooks"
RUNBOOKS_DIR = REPO_ROOT / "docs" / "runbooks"

CHECK_ID_RE = re.compile(r"""["']((?:gate1|gate2|spc|freshness)\.[a-z0-9_]+)["']""")


def _read_all_explain_text() -> str:
    parts: list[str] = []
    for path in sorted(EXPLAIN_DIR.glob("*.md")):
        parts.append(path.read_text(encoding="utf-8"))
    return "\n".join(parts)


class TestM6DocsCoverage(unittest.TestCase):
    def test_all_check_ids_documented_with_analogies(self) -> None:
        check_files = [
            CHECKS_DIR / "gate1_checks.py",
            CHECKS_DIR / "gate2_checks.py",
            CHECKS_DIR / "spc.py",
        ]
        discovered_ids: set[str] = set()
        for cf in check_files:
            self.assertTrue(cf.exists(), f"Missing check module: {cf}")
            content = cf.read_text(encoding="utf-8")
            discovered_ids.update(CHECK_ID_RE.findall(content))

        self.assertGreaterEqual(len(discovered_ids), 18)

        checks_doc = EXPLAIN_DIR / "checks-and-gates.md"
        self.assertTrue(checks_doc.exists(), "Missing docs/explain/checks-and-gates.md")
        doc_text = checks_doc.read_text(encoding="utf-8")

        for check_id in sorted(discovered_ids):
            with self.subTest(check_id=check_id):
                self.assertIn(check_id, doc_text, f"Check ID {check_id} missing from checks-and-gates.md")
                idx = doc_text.index(check_id)
                section = doc_text[idx : idx + 1200]
                self.assertIn("Analogy:", section, f"Analogy missing for {check_id}")

    def test_all_adrs_documented_in_explain(self) -> None:
        adr_files = sorted(ADR_DIR.glob("ADR-*.md"))
        self.assertGreaterEqual(len(adr_files), 4)
        explain_text = _read_all_explain_text()

        for adr_path in adr_files:
            match = re.match(r"^(ADR-\d+)", adr_path.name)
            self.assertIsNotNone(match, f"Unexpected ADR filename: {adr_path.name}")
            adr_id = match.group(1)
            with self.subTest(adr_id=adr_id):
                self.assertIn(adr_id, explain_text, f"{adr_id} missing from docs/explain/")

    def test_goodhart_guards_and_toc_clocks_documented(self) -> None:
        explain_text = _read_all_explain_text()
        for gg in ("GG-01", "GG-02", "GG-03", "GG-04"):
            with self.subTest(goodhart_guard=gg):
                self.assertIn(gg, explain_text, f"Goodhart Guard {gg} missing from docs/explain/")

        for clock in ("operator", "supplier", "system", "engineering", "approval"):
            with self.subTest(toc_clock=clock):
                self.assertIn(clock, explain_text, f"TOC clock '{clock}' missing from docs/explain/")

    def test_readme_playbooks_and_runbooks_exist_with_anchors(self) -> None:
        readme = REPO_ROOT / "README.md"
        self.assertTrue(readme.exists(), "Missing README.md")
        readme_text = readme.read_text(encoding="utf-8")
        self.assertGreater(len(readme_text), 1000)
        for anchor in ("connector.schema.json", "Custom Code Ratio", "onboard explain", "onboard gc"):
            self.assertIn(anchor, readme_text, f"README.md missing anchor: {anchor}")

        for cls in ("a", "b", "c", "d", "e"):
            pb = PLAYBOOKS_DIR / f"class-{cls}.md"
            self.assertTrue(pb.exists(), f"Missing playbook: {pb}")
            pb_text = pb.read_text(encoding="utf-8")
            self.assertGreater(len(pb_text), 500)
            self.assertIn("connector.schema.json", pb_text)

        rollback_rb = RUNBOOKS_DIR / "snapshot-rollback.md"
        self.assertTrue(rollback_rb.exists(), "Missing snapshot-rollback.md")
        rollback_text = rollback_rb.read_text(encoding="utf-8")
        self.assertIn("rollback", rollback_text)
        self.assertIn("onboard explain", rollback_text)

        incident_rb = RUNBOOKS_DIR / "incident-response.md"
        self.assertTrue(incident_rb.exists(), "Missing incident-response.md")
        incident_text = incident_rb.read_text(encoding="utf-8")
        self.assertIn("onboard gc", incident_text)
        self.assertIn("GG-01", incident_text)


if __name__ == "__main__":
    unittest.main()
