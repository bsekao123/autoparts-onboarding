"""Gate verdict combination logic (100% stdlib)."""

from __future__ import annotations


def combine_verdicts(gate1_verdict: str, gate2_verdict: str) -> str:
    """Combine Gate 1 and Gate 2 verdicts into an overall deterministic verdict."""
    v1 = str(gate1_verdict or "").strip().upper()
    v2 = str(gate2_verdict or "").strip().upper()
    if v1 == "BLOCK" or v2 == "BLOCK":
        return "BLOCK"
    if v1 == "WARN" or v2 == "WARN":
        return "WARN"
    return "PASS"
