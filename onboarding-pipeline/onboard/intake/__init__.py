"""Intake adapter boundary.

External format and transport adapters (streaming CSV/XLSX/XML/JSON/SFTP/REST/GDrive)
live here, isolated from the 100% stdlib core engine.
"""

from __future__ import annotations

from .connectors import (
    ConnectorPullError,
    PullResult,
    pull_connector_feed,
    pull_rest_feed,
    pull_sftp_feed,
    resolve_credentials_ref,
)
from .gdrive_edge import (
    GDriveEdgeError,
    GDriveExportReceipt,
    build_class_e_template_csv,
    export_class_e_template,
    export_forensic_receipt,
    import_feed_from_gdrive,
)
from .parsers import ParsedFeed, SheetSelectionRequiredError, parse_feed_file
from .sniff import SniffResult, decode_bytes, sniff_bytes, sniff_file
from .xlsx_reader import list_xlsx_sheets, parse_xlsx
from .xml_reader import parse_xml

__all__ = [
    "ConnectorPullError",
    "GDriveEdgeError",
    "GDriveExportReceipt",
    "ParsedFeed",
    "PullResult",
    "SheetSelectionRequiredError",
    "SniffResult",
    "build_class_e_template_csv",
    "decode_bytes",
    "export_class_e_template",
    "export_forensic_receipt",
    "import_feed_from_gdrive",
    "list_xlsx_sheets",
    "parse_feed_file",
    "parse_xlsx",
    "parse_xml",
    "pull_connector_feed",
    "pull_rest_feed",
    "pull_sftp_feed",
    "resolve_credentials_ref",
    "sniff_bytes",
    "sniff_file",
]
