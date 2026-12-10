"""Stdlib-only OOXML (.xlsx) sheet enumeration and cell parser."""

from __future__ import annotations

import io
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _open_zip(path_or_bytes: Path | str | bytes) -> zipfile.ZipFile:
    if isinstance(path_or_bytes, bytes):
        return zipfile.ZipFile(io.BytesIO(path_or_bytes))
    return zipfile.ZipFile(Path(path_or_bytes))


def _col_ref_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    if not letters:
        return -1
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _normalize_target(target: str) -> str:
    clean = target.lstrip("/")
    if not clean.startswith("xl/"):
        return f"xl/{clean}"
    return clean


def _read_workbook_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rel_map: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in zf.namelist():
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for elem in rels_root.iter():
            if _localname(elem.tag) == "Relationship":
                rid = elem.attrib.get("Id")
                target = elem.attrib.get("Target")
                if rid and target:
                    rel_map[rid] = _normalize_target(target)

    sheets: list[tuple[str, str]] = []
    for elem in wb_root.iter():
        if _localname(elem.tag) == "sheet":
            name = elem.attrib.get("name", "")
            rid = ""
            for k, v in elem.attrib.items():
                if _localname(k) == "id":
                    rid = v
                    break
            target = rel_map.get(rid, "")
            if name:
                sheets.append((name, target))
    return sheets


def _read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for elem in ss_root.iter():
        if _localname(elem.tag) == "si":
            parts = [
                sub.text or ""
                for sub in elem.iter()
                if _localname(sub.tag) == "t"
            ]
            strings.append("".join(parts))
    return strings


def _extract_cell_text(cell: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell.attrib.get("t", "")
    if cell_type == "inlineStr":
        parts = [
            sub.text or ""
            for sub in cell.iter()
            if _localname(sub.tag) == "t"
        ]
        return "".join(parts)

    val_text = ""
    for child in cell:
        if _localname(child.tag) == "v" and child.text is not None:
            val_text = child.text
            break

    if cell_type == "s":
        if val_text.isdigit():
            idx = int(val_text)
            if 0 <= idx < len(shared_strings):
                return shared_strings[idx]
        return val_text
    if cell_type == "b":
        return "TRUE" if val_text == "1" else "FALSE"
    return val_text


def list_xlsx_sheets(path_or_bytes: Path | str | bytes) -> list[str]:
    """Return ordered worksheet names from an OOXML .xlsx file or bytes."""
    with _open_zip(path_or_bytes) as zf:
        return [name for name, _ in _read_workbook_sheets(zf)]


def parse_xlsx(
    path_or_bytes: Path | str | bytes,
    sheet_name: str | None = None,
) -> tuple[tuple[str, ...], list[dict[str, Any]], str]:
    """Parse an .xlsx worksheet into (headers, rows, resolved_sheet_name)."""
    with _open_zip(path_or_bytes) as zf:
        sheets = _read_workbook_sheets(zf)
        if not sheets:
            raise ValueError("Workbook contains no worksheets.")

        available = [name for name, _ in sheets]
        if sheet_name is None:
            resolved_name, target_path = sheets[0]
        else:
            matches = [(n, t) for n, t in sheets if n == sheet_name]
            if not matches:
                raise ValueError(
                    f"Sheet {sheet_name!r} not found. Available sheets: {available}"
                )
            resolved_name, target_path = matches[0]

        if not target_path or target_path not in zf.namelist():
            raise ValueError(f"Worksheet target {target_path!r} missing from workbook.")

        shared_strings = _read_shared_strings(zf)
        ws_root = ET.fromstring(zf.read(target_path))

    raw_rows: list[tuple[int, dict[int, str]]] = []
    for elem in ws_root.iter():
        if _localname(elem.tag) != "row":
            continue
        row_num_str = elem.attrib.get("r", "")
        row_num = int(row_num_str) if row_num_str.isdigit() else len(raw_rows) + 1
        row_cells: dict[int, str] = {}
        seq_col = 0
        for cell in elem:
            if _localname(cell.tag) != "c":
                continue
            ref = cell.attrib.get("r", "")
            col_idx = _col_ref_to_index(ref)
            if col_idx < 0:
                col_idx = seq_col
            seq_col = col_idx + 1
            row_cells[col_idx] = _extract_cell_text(cell, shared_strings)
        raw_rows.append((row_num, row_cells))

    if not raw_rows:
        return (), [], resolved_name

    _, header_cells = raw_rows[0]
    max_col = max(header_cells.keys(), default=-1)
    if max_col < 0:
        return (), [], resolved_name

    headers = tuple(header_cells.get(i, "").strip() for i in range(max_col + 1))
    parsed_rows: list[dict[str, Any]] = []

    for row_num, cells in raw_rows[1:]:
        values = {
            header: str(cells.get(idx, ""))
            for idx, header in enumerate(headers)
            if header
        }
        row_dict: dict[str, Any] = dict(values)
        row_dict["_line_number"] = row_num
        row_dict["_raw_values"] = dict(values)
        parsed_rows.append(row_dict)

    return headers, parsed_rows, resolved_name
