"""Stdlib-only XML feed parser with distinct-child-tag scoring and root attribute lifting."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from collections import defaultdict
from typing import Any

DEFAULT_TIMESTAMP_ATTRS: tuple[str, ...] = (
    "generated_at",
    "timestamp",
    "exported_at",
    "created_at",
)


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _decode_xml_input(text_or_bytes: str | bytes) -> str:
    if isinstance(text_or_bytes, str):
        return text_or_bytes.lstrip("\ufeff")
    if text_or_bytes.startswith(b"\xff\xfe"):
        return text_or_bytes[2:].decode("utf-16-le", errors="replace").lstrip("\ufeff")
    if text_or_bytes.startswith(b"\xfe\xff"):
        return text_or_bytes[2:].decode("utf-16-be", errors="replace").lstrip("\ufeff")
    if text_or_bytes.startswith(b"\xef\xbb\xbf"):
        return text_or_bytes[3:].decode("utf-8", errors="replace")
    return text_or_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")


def _select_record_tag(root: ET.Element) -> str | None:
    scores: dict[str, list[int]] = defaultdict(list)
    for elem in root.iter():
        if elem is root or len(elem) == 0:
            continue
        distinct_children = len({_localname(child.tag) for child in elem})
        if distinct_children > 0:
            scores[_localname(elem.tag)].append(distinct_children)

    if not scores:
        return None

    best_tag: str | None = None
    best_key: tuple[int, float, int] = (-1, -1.0, -1)
    for tag, counts in scores.items():
        key = (max(counts), sum(counts) / len(counts), len(counts))
        if key > best_key:
            best_key = key
            best_tag = tag
    return best_tag


def _find_record_line_numbers(xml_text: str, record_tag: str) -> list[int]:
    pattern = re.compile(rf"<(?:[A-Za-z_][\w.-]*:)?{re.escape(record_tag)}(?=[\s/>])")
    lines: list[int] = []
    for match in pattern.finditer(xml_text):
        lines.append(xml_text.count("\n", 0, match.start()) + 1)
    return lines


def parse_xml(
    text_or_bytes: str | bytes,
    *,
    xml_record_tag: str | None = None,
    xml_root_timestamp_attr: str | None = None,
) -> tuple[tuple[str, ...], list[dict[str, Any]], str | None]:
    """Parse XML into (headers, rows, chosen_record_tag) using distinct-child scoring."""
    xml_text = _decode_xml_input(text_or_bytes)
    if not xml_text.strip():
        return (), [], None

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed XML feed: {exc}") from exc
    chosen_tag = xml_record_tag or _select_record_tag(root)
    if not chosen_tag:
        return (), [], None

    records = [
        elem for elem in root.iter()
        if elem is not root and _localname(elem.tag) == chosen_tag
    ]
    if not records:
        return (), [], chosen_tag

    lifted_attrs: dict[str, str] = {}
    if xml_root_timestamp_attr is not None:
        if xml_root_timestamp_attr in root.attrib:
            lifted_attrs[f"@{xml_root_timestamp_attr}"] = str(
                root.attrib[xml_root_timestamp_attr]
            )
    else:
        for attr_name in DEFAULT_TIMESTAMP_ATTRS:
            if attr_name in root.attrib:
                lifted_attrs[f"@{attr_name}"] = str(root.attrib[attr_name])

    ordered_headers: list[str] = []
    seen_headers: set[str] = set()
    extracted_records: list[dict[str, str]] = []

    for rec in records:
        rec_fields: dict[str, str] = {}
        for child in rec:
            key = _localname(child.tag)
            val = "".join(child.itertext()) if len(child) > 0 else (child.text or "")
            rec_fields[key] = str(val)
            if key not in seen_headers:
                seen_headers.add(key)
                ordered_headers.append(key)
        for attr_key, attr_val in lifted_attrs.items():
            rec_fields[attr_key] = attr_val
        extracted_records.append(rec_fields)

    for attr_key in lifted_attrs:
        if attr_key not in seen_headers:
            seen_headers.add(attr_key)
            ordered_headers.append(attr_key)

    headers = tuple(ordered_headers)
    line_numbers = _find_record_line_numbers(xml_text, chosen_tag)
    rows: list[dict[str, Any]] = []

    for idx, rec_fields in enumerate(extracted_records):
        line_num = line_numbers[idx] if idx < len(line_numbers) else idx + 1
        values = {h: str(rec_fields.get(h, "")) for h in headers}
        row_dict: dict[str, Any] = dict(values)
        row_dict["_line_number"] = line_num
        row_dict["_raw_values"] = dict(values)
        rows.append(row_dict)

    return headers, rows, chosen_tag
