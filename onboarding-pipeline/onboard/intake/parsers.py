"""Unified feed parser producing ParsedFeed across XML, XLSX, JSON, CSV, TSV, and flat files."""

from __future__ import annotations

import csv
import io
import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .sniff import SniffResult, decode_bytes, sniff_bytes
from .xlsx_reader import parse_xlsx
from .xml_reader import parse_xml


class SheetSelectionRequiredError(ValueError):
    """Raised when a multi-sheet .xlsx workbook is parsed without a sheet selection."""

    def __init__(self, sheets: Sequence[str]) -> None:
        self.sheets: tuple[str, ...] = tuple(sheets)
        super().__init__(
            f"Workbook has multiple sheets; selection required: {list(self.sheets)}"
        )


@dataclass(frozen=True)
class ParsedFeed:
    """Normalized intake representation of a supplier feed."""

    sniff: SniffResult
    headers: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    selected_sheet: str | None
    xml_record_tag: str | None
    warnings: tuple[dict[str, Any], ...]


def _coerce_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _find_json_records(payload: Any, records_path: str | None) -> list[dict[str, Any]]:
    if records_path:
        cur = payload
        for part in records_path.split("."):
            if isinstance(cur, Mapping) and part in cur:
                cur = cur[part]
            else:
                return []
        if isinstance(cur, list):
            return [item for item in cur if isinstance(item, Mapping)]
        return []

    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]

    if isinstance(payload, Mapping):
        queue: deque[Any] = deque([payload])
        while queue:
            node = queue.popleft()
            if isinstance(node, list) and node and all(isinstance(x, Mapping) for x in node):
                return [dict(x) for x in node]
            if isinstance(node, Mapping):
                for val in node.values():
                    if isinstance(val, (Mapping, list)):
                        queue.append(val)
    return []


def _parse_json_feed(
    text: str,
    records_path: str | None,
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    payload = json.loads(text)
    records = _find_json_records(payload, records_path)
    if not records:
        return (), []

    ordered_headers: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for key in rec.keys():
            key_str = str(key)
            if key_str not in seen:
                seen.add(key_str)
                ordered_headers.append(key_str)

    headers = tuple(ordered_headers)
    rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(records, start=1):
        values = {h: _coerce_str(rec.get(h)) for h in headers}
        row_dict: dict[str, Any] = dict(values)
        row_dict["_line_number"] = idx
        row_dict["_raw_values"] = dict(values)
        rows.append(row_dict)

    return headers, rows


def _parse_delimited_feed(
    text: str,
    delimiter: str,
    warnings: list[dict[str, Any]],
) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    normalized_text = text.replace("\r\n", "\n").replace("\r", "\n")
    reader = csv.reader(io.StringIO(normalized_text), delimiter=delimiter)

    header_row: list[str] | None = None
    while True:
        try:
            candidate = next(reader)
        except StopIteration:
            return (), []
        if any(cell.strip() for cell in candidate):
            header_row = candidate
            break

    if not header_row:
        return (), []

    header_row[0] = header_row[0].lstrip("\ufeff")
    headers = tuple(cell.strip() for cell in header_row)
    expected_cols = len(headers)
    rows: list[dict[str, Any]] = []

    while True:
        start_line = reader.line_num + 1
        try:
            raw_row = next(reader)
        except StopIteration:
            break

        if not raw_row or (len(raw_row) == 1 and not raw_row[0].strip()):
            continue

        actual_cols = len(raw_row)
        if actual_cols != expected_cols:
            warnings.append(
                {
                    "code": "intake.ragged_row",
                    "severity": "WARNING",
                    "line_number": start_line,
                    "expected_cols": expected_cols,
                    "actual_cols": actual_cols,
                    "message": (
                        f"Line {start_line}: expected {expected_cols} columns, "
                        f"got {actual_cols}"
                    ),
                }
            )

        values: dict[str, str] = {}
        for idx, header in enumerate(headers):
            val = raw_row[idx] if idx < actual_cols else ""
            values[header] = _coerce_str(val)

        row_dict: dict[str, Any] = dict(values)
        row_dict["_line_number"] = start_line
        row_dict["_raw_values"] = dict(values)
        rows.append(row_dict)

    return headers, rows


def parse_feed_file(
    path: Path | str,
    *,
    filename: str = "",
    intake_config: Mapping[str, Any] | None = None,
    selected_sheet: str | None = None,
) -> ParsedFeed:
    """Parse a supplier feed file into a uniform ParsedFeed structure."""
    file_path = Path(path)
    data = file_path.read_bytes()
    cfg = dict(intake_config or {})

    configured_format = cfg.get("format")
    configured_encoding = cfg.get("encoding", "auto")
    configured_delimiter = cfg.get("delimiter")
    effective_name = filename or file_path.name

    sniff = sniff_bytes(
        data,
        filename=effective_name,
        configured_format=configured_format,
        configured_encoding=configured_encoding,
        configured_delimiter=configured_delimiter,
    )

    warnings: list[dict[str, Any]] = []
    if sniff.has_mojibake:
        warnings.append(
            {
                "code": "intake.encoding_mojibake",
                "severity": "WARNING",
                "lines": list(sniff.mojibake_lines),
                "message": (
                    "Detected cp1252 or mojibake characters on lines "
                    f"{list(sniff.mojibake_lines)}"
                ),
            }
        )

    if sniff.is_empty:
        warnings.append(
            {
                "code": "intake.empty_feed",
                "severity": "CRITICAL",
                "message": "Feed is empty (or contains only a BOM).",
            }
        )
        return ParsedFeed(
            sniff=sniff,
            headers=(),
            rows=(),
            selected_sheet=None,
            xml_record_tag=None,
            warnings=tuple(warnings),
        )

    if sniff.detected_format == "xlsx":
        target_sheet = selected_sheet if selected_sheet is not None else cfg.get("sheet_name")
        if target_sheet is None and len(sniff.sheets) > 1:
            raise SheetSelectionRequiredError(sniff.sheets)
        headers, rows, resolved_sheet = parse_xlsx(data, sheet_name=target_sheet)
        return ParsedFeed(
            sniff=sniff,
            headers=headers,
            rows=tuple(rows),
            selected_sheet=resolved_sheet,
            xml_record_tag=None,
            warnings=tuple(warnings),
        )

    text, _ = decode_bytes(data, sniff.detected_encoding)

    if sniff.detected_format == "xml":
        headers, rows, chosen_tag = parse_xml(
            text,
            xml_record_tag=cfg.get("xml_record_tag"),
            xml_root_timestamp_attr=cfg.get("xml_root_timestamp_attr"),
        )
        return ParsedFeed(
            sniff=sniff,
            headers=headers,
            rows=tuple(rows),
            selected_sheet=None,
            xml_record_tag=chosen_tag,
            warnings=tuple(warnings),
        )

    if sniff.detected_format == "json":
        headers, rows = _parse_json_feed(text, cfg.get("json_records_path"))
        return ParsedFeed(
            sniff=sniff,
            headers=headers,
            rows=tuple(rows),
            selected_sheet=None,
            xml_record_tag=None,
            warnings=tuple(warnings),
        )

    delimiter = sniff.delimiter or ","
    headers, rows = _parse_delimited_feed(text, delimiter, warnings)
    return ParsedFeed(
        sniff=sniff,
        headers=headers,
        rows=tuple(rows),
        selected_sheet=None,
        xml_record_tag=None,
        warnings=tuple(warnings),
    )
