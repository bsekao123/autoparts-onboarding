"""Intake adapter boundary.

External format and transport adapters (streaming CSV/XLSX/XML/JSON/SFTP/REST)
live here, isolated from the 100% stdlib core engine.
"""

from __future__ import annotations

from .parsers import ParsedFeed, SheetSelectionRequiredError, parse_feed_file
from .sniff import SniffResult, decode_bytes, sniff_bytes, sniff_file
from .xlsx_reader import list_xlsx_sheets, parse_xlsx
from .xml_reader import parse_xml

__all__ = [
    "ParsedFeed",
    "SheetSelectionRequiredError",
    "SniffResult",
    "decode_bytes",
    "list_xlsx_sheets",
    "parse_feed_file",
    "parse_xlsx",
    "parse_xml",
    "sniff_bytes",
    "sniff_file",
]
