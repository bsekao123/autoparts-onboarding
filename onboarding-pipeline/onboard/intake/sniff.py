"""Byte-level format sniffing, encoding detection, and mojibake localization."""

from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .xlsx_reader import list_xlsx_sheets

CANDIDATE_DELIMITERS: tuple[str, ...] = (",", ";", "\t", "|")
MOJIBAKE_MARKERS: tuple[str, ...] = (
    "\ufffd",
    "Ã",
    "Â",
    "â€",
    "â€™",
    "â€“",
    "â€”",
)


@dataclass(frozen=True)
class SniffResult:
    """Result of sniffing raw supplier feed bytes or file."""

    detected_format: str
    detected_encoding: str
    delimiter: str | None
    has_bom: bool
    line_ending: str
    has_mojibake: bool
    mojibake_lines: tuple[int, ...]
    sheets: tuple[str, ...]
    requires_sheet_selection: bool
    is_empty: bool


def _detect_line_ending(text: str) -> str:
    if not text:
        return "none"
    crlf_count = text.count("\r\n")
    lf_total = text.count("\n")
    lf_only = lf_total - crlf_count
    if crlf_count > 0 and lf_only > 0:
        return "mixed"
    if crlf_count > 0:
        return "\r\n"
    if lf_only > 0:
        return "\n"
    return "none"


def _has_mojibake_marker(line: str) -> bool:
    return any(marker in line for marker in MOJIBAKE_MARKERS)


def decode_bytes(data: bytes, encoding: str) -> tuple[str, tuple[int, ...]]:
    """Decode raw bytes and return (decoded_text, 1-based_mojibake_lines)."""
    if not data:
        return "", ()

    enc = encoding.lower()
    if enc in ("utf-16-le", "utf-16le"):
        body = data[2:] if data.startswith(b"\xff\xfe") else data
        text = body.decode("utf-16-le", errors="replace")
        bad_lines = tuple(
            idx for idx, line in enumerate(text.splitlines(), start=1) if _has_mojibake_marker(line)
        )
        return text, bad_lines

    if enc in ("utf-16-be", "utf-16be"):
        body = data[2:] if data.startswith(b"\xfe\xff") else data
        text = body.decode("utf-16-be", errors="replace")
        bad_lines = tuple(
            idx for idx, line in enumerate(text.splitlines(), start=1) if _has_mojibake_marker(line)
        )
        return text, bad_lines

    body = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    raw_lines = body.split(b"\n")
    decoded_lines: list[str] = []
    bad_line_nums: list[int] = []

    for idx, raw_line in enumerate(raw_lines, start=1):
        line_has_issue = False
        try:
            line_text = raw_line.decode("utf-8")
        except UnicodeDecodeError:
            line_has_issue = True
            line_text = raw_line.decode("cp1252", errors="replace")

        if not line_has_issue and _has_mojibake_marker(line_text):
            line_has_issue = True

        if line_has_issue:
            bad_line_nums.append(idx)
        decoded_lines.append(line_text)

    return "\n".join(decoded_lines), tuple(bad_line_nums)


def _sniff_delimiter(text: str, configured_delimiter: str | None) -> str:
    sample_lines: list[str] = [ln for ln in text.splitlines() if ln.strip()][:10]
    if configured_delimiter:
        if not sample_lines or any(configured_delimiter in ln for ln in sample_lines):
            return configured_delimiter

    if not sample_lines:
        return ","

    best_delim = ","
    best_score: tuple[int, int, int] = (-1, -1, -1)

    for delim in CANDIDATE_DELIMITERS:
        counts: list[int] = []
        for ln in sample_lines:
            try:
                row = next(csv.reader(io.StringIO(ln), delimiter=delim))
                counts.append(len(row))
            except csv.Error:
                counts.append(1)

        if not counts or max(counts) <= 1:
            continue

        header_cols = counts[0]
        consistent = sum(1 for c in counts if c == header_cols and c > 1)
        score = (1 if header_cols > 1 else 0, consistent, header_cols)
        if score > best_score:
            best_score = score
            best_delim = delim

    return best_delim


def _detect_encoding(data: bytes, configured_encoding: str) -> tuple[str, bool]:
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig", True
    if data.startswith(b"\xff\xfe"):
        return "utf-16-le", True
    if data.startswith(b"\xfe\xff"):
        return "utf-16-be", True

    cfg = (configured_encoding or "auto").lower()
    if cfg not in ("", "auto"):
        if cfg in ("utf-8", "utf8"):
            try:
                data.decode("utf-8")
                return "utf-8", False
            except UnicodeDecodeError:
                return "cp1252", False
        return cfg, False

    try:
        data.decode("utf-8")
        return "utf-8", False
    except UnicodeDecodeError:
        return "cp1252", False


def _detect_format(
    text: str,
    filename: str,
    configured_format: str | None,
    configured_delimiter: str | None,
) -> tuple[str, str | None]:
    ext = Path(filename).suffix.lower() if filename else ""
    cfg_fmt = configured_format.lower() if configured_format and configured_format != "auto" else None

    if cfg_fmt == "xml":
        return "xml", None
    if cfg_fmt == "json":
        return "json", None
    if cfg_fmt in ("csv", "tsv", "flat_file"):
        default_delim = "\t" if cfg_fmt == "tsv" and not configured_delimiter else configured_delimiter
        return cfg_fmt, _sniff_delimiter(text, default_delim)

    stripped = text.lstrip()
    if ext == ".xml" or stripped.startswith("<"):
        return "xml", None
    if ext == ".json" or stripped.startswith("{") or stripped.startswith("["):
        return "json", None

    delim = _sniff_delimiter(text, "\t" if ext == ".tsv" and not configured_delimiter else configured_delimiter)
    if ext == ".tsv" or delim == "\t":
        return "tsv", delim
    if delim == "|":
        return "flat_file", delim
    return "csv", delim


def sniff_bytes(
    data: bytes,
    filename: str = "",
    configured_format: str | None = None,
    configured_encoding: str = "auto",
    configured_delimiter: str | None = None,
) -> SniffResult:
    """Sniff format, encoding, BOM, line endings, mojibake, and XLSX sheets from raw bytes."""
    ext = Path(filename).suffix.lower() if filename else ""
    is_xlsx = data.startswith(b"PK\x03\x04") or (
        ext == ".xlsx" and (configured_format in (None, "auto", "xlsx"))
    )
    if is_xlsx:
        sheets: tuple[str, ...] = ()
        try:
            sheets = tuple(list_xlsx_sheets(data))
        except (zipfile.BadZipFile, KeyError, ValueError):
            sheets = ()
        return SniffResult(
            detected_format="xlsx",
            detected_encoding="binary",
            delimiter=None,
            has_bom=False,
            line_ending="none",
            has_mojibake=False,
            mojibake_lines=(),
            sheets=sheets,
            requires_sheet_selection=len(sheets) > 1,
            is_empty=len(data) == 0,
        )

    detected_encoding, has_bom = _detect_encoding(data, configured_encoding)
    text, mojibake_lines = decode_bytes(data, detected_encoding)
    line_ending = _detect_line_ending(text)
    is_empty = len(text.strip()) == 0
    detected_format, delimiter = _detect_format(
        text, filename, configured_format, configured_delimiter
    )

    return SniffResult(
        detected_format=detected_format,
        detected_encoding=detected_encoding,
        delimiter=delimiter,
        has_bom=has_bom,
        line_ending=line_ending,
        has_mojibake=len(mojibake_lines) > 0,
        mojibake_lines=mojibake_lines,
        sheets=(),
        requires_sheet_selection=False,
        is_empty=is_empty,
    )


def sniff_file(
    path: Path | str,
    *,
    filename: str = "",
    configured_format: str | None = None,
    configured_encoding: str = "auto",
    configured_delimiter: str | None = None,
) -> SniffResult:
    """Read file bytes and run sniff_bytes."""
    file_path = Path(path)
    data = file_path.read_bytes()
    return sniff_bytes(
        data,
        filename=filename or file_path.name,
        configured_format=configured_format,
        configured_encoding=configured_encoding,
        configured_delimiter=configured_delimiter,
    )
