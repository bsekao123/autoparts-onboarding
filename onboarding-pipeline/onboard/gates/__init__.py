"""Gate verdict engine, One-Email diagnostic builder, and deterministic report renderer (100% stdlib)."""

from __future__ import annotations

from .engine import combine_verdicts
from .one_email import build_one_email_diagnostic
from .report import PIPELINE_STAGES, render_deterministic_report

__all__ = [
    "PIPELINE_STAGES",
    "build_one_email_diagnostic",
    "combine_verdicts",
    "render_deterministic_report",
]
