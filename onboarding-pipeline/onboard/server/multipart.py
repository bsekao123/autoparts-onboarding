"""Streaming 64 KB chunked multipart/form-data and raw upload parser (100% stdlib)."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Mapping

from onboard.store import CHUNK_SIZE, DEFAULT_MAX_UPLOAD_MB, BlobRecord, UploadSizeLimitError, store_blob_stream

_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_NAME_RE = re.compile(r'name="([^"]+)"', re.IGNORECASE)
_FILENAME_RE = re.compile(r'filename="([^"]*)"', re.IGNORECASE)


class MultipartParseError(ValueError):
    """Raised when an upload request is malformed or missing required fields."""


@dataclass(frozen=True)
class UploadParseResult:
    """Result of streaming an HTTP upload to Tier 1 content-addressed blob storage."""

    blob: BlobRecord
    filename: str
    supplier_id: str


@dataclass(frozen=True)
class MultipartFormResult:
    """Parsed multipart/form-data fields plus optional streamed file blob."""

    fields: dict[str, str] = field(default_factory=dict)
    blob: BlobRecord | None = None
    filename: str | None = None


def resolve_max_upload_bytes(override: int | None = None) -> int:
    if override is not None:
        return int(override)
    raw_mb = os.environ.get("ONBOARD_MAX_UPLOAD_MB", "").strip()
    if raw_mb:
        try:
            mb = int(raw_mb)
            if mb > 0:
                return mb * 1024 * 1024
        except ValueError:
            pass
    return DEFAULT_MAX_UPLOAD_MB * 1024 * 1024


class _BoundedStream:
    """Read-only wrapper over HTTP rfile enforcing max_bytes in 64 KB chunks."""

    def __init__(self, stream: BinaryIO, content_length: int | None, max_bytes: int) -> None:
        self._stream = stream
        self._remaining = content_length
        self._max_bytes = max_bytes
        self._read_total = 0
        if content_length is not None and content_length > max_bytes:
            raise UploadSizeLimitError(
                f"Content-Length {content_length} exceeds max upload size ({max_bytes} bytes)."
            )

    def read(self, size: int = CHUNK_SIZE) -> bytes:
        to_read = size if size > 0 else CHUNK_SIZE
        if self._remaining is not None:
            if self._remaining <= 0:
                return b""
            to_read = min(to_read, self._remaining)
        chunk = self._stream.read(to_read)
        if not chunk:
            return b""
        if self._remaining is not None:
            self._remaining -= len(chunk)
        self._read_total += len(chunk)
        if self._read_total > self._max_bytes:
            raise UploadSizeLimitError(
                f"Upload stream exceeded max upload size ({self._max_bytes} bytes)."
            )
        return chunk


def _extract_boundary(content_type: str) -> bytes | None:
    match = _BOUNDARY_RE.search(content_type or "")
    if not match:
        return None
    token = match.group(1) or match.group(2)
    return token.encode("latin-1")


def _parse_part_headers(header_bytes: bytes) -> tuple[str, str | None]:
    text = header_bytes.decode("utf-8", errors="replace")
    field_name = ""
    filename: str | None = None
    for line in text.split("\r\n"):
        if line.lower().startswith("content-disposition:"):
            nm = _NAME_RE.search(line)
            if nm:
                field_name = nm.group(1)
            fn = _FILENAME_RE.search(line)
            if fn:
                filename = Path(fn.group(1)).name
    return field_name, filename


def parse_and_store_upload(
    rfile: BinaryIO,
    headers: Mapping[str, str],
    data_dir: Path | str,
    *,
    max_bytes: int | None = None,
) -> UploadParseResult:
    """Stream multipart/form-data or raw binary body into Tier 1 blob storage."""
    cap = resolve_max_upload_bytes(max_bytes)
    raw_cl = headers.get("Content-Length") or headers.get("content-length")
    content_length: int | None = None
    if raw_cl is not None and str(raw_cl).strip():
        try:
            content_length = int(str(raw_cl).strip())
        except ValueError as exc:
            raise MultipartParseError("Invalid Content-Length header.") from exc
        if content_length < 0:
            raise MultipartParseError("Negative Content-Length header.")

    bounded = _BoundedStream(rfile, content_length, cap)
    content_type = headers.get("Content-Type") or headers.get("content-type") or ""

    if "multipart/form-data" not in content_type.lower():
        raw_filename = (
            headers.get("X-Filename")
            or headers.get("x-filename")
            or ""
        ).strip()
        raw_supplier = (
            headers.get("X-Supplier-Id")
            or headers.get("x-supplier-id")
            or ""
        ).strip()
        if not raw_filename:
            raise MultipartParseError("Missing X-Filename header for raw upload.")
        if not raw_supplier:
            raise MultipartParseError("Missing X-Supplier-Id header for raw upload.")
        blob = store_blob_stream(bounded, data_dir, max_bytes=cap)
        return UploadParseResult(
            blob=blob,
            filename=Path(raw_filename).name,
            supplier_id=raw_supplier,
        )

    boundary = _extract_boundary(content_type)
    if not boundary:
        raise MultipartParseError("Missing multipart boundary in Content-Type.")

    delim = b"--" + boundary
    end_delim = delim + b"--"

    supplier_id = (headers.get("X-Supplier-Id") or headers.get("x-supplier-id") or "").strip()
    uploaded_filename = ""
    file_tmp: tempfile.SpooledTemporaryFile[bytes] | None = None

    try:
        buf = b""
        # Read until first boundary
        while True:
            idx = buf.find(delim)
            if idx != -1:
                buf = buf[idx + len(delim) :]
                break
            chunk = bounded.read(CHUNK_SIZE)
            if not chunk:
                raise MultipartParseError("Malformed multipart payload: missing opening boundary.")
            buf += chunk

        while True:
            # Ensure we have enough bytes after boundary to inspect CRLF or --
            while len(buf) < 4:
                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    break
                buf += chunk

            if buf.startswith(b"--"):
                break
            if buf.startswith(b"\r\n"):
                buf = buf[2:]
            elif buf.startswith(b"\n"):
                buf = buf[1:]

            # Read part headers up to \r\n\r\n
            while b"\r\n\r\n" not in buf:
                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    raise MultipartParseError("Malformed multipart part headers.")
                buf += chunk

            hdr_end = buf.index(b"\r\n\r\n")
            hdr_bytes = buf[:hdr_end]
            buf = buf[hdr_end + 4 :]
            field_name, part_filename = _parse_part_headers(hdr_bytes)

            is_file_part = field_name == "file" or part_filename is not None
            if is_file_part:
                if part_filename:
                    uploaded_filename = part_filename
                if file_tmp is None:
                    file_tmp = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
                part_target: BinaryIO = file_tmp
            else:
                small_buf = bytearray()

            # Stream part body until \r\n--boundary
            marker = b"\r\n" + delim
            keep_tail = len(marker) + 2
            while True:
                pos = buf.find(marker)
                if pos != -1:
                    body_slice = buf[:pos]
                    if is_file_part:
                        part_target.write(body_slice)
                    else:
                        small_buf.extend(body_slice)
                    buf = buf[pos + 2 + len(delim) :]
                    break

                if len(buf) > keep_tail:
                    flush_len = len(buf) - keep_tail
                    if is_file_part:
                        part_target.write(buf[:flush_len])
                    else:
                        small_buf.extend(buf[:flush_len])
                    buf = buf[flush_len:]

                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    # Handle case where stream ends right at end_delim without trailing CRLF
                    pos_end = buf.find(end_delim)
                    if pos_end != -1:
                        tail_slice = buf[:pos_end]
                        if tail_slice.endswith(b"\r\n"):
                            tail_slice = tail_slice[:-2]
                        if is_file_part:
                            part_target.write(tail_slice)
                        else:
                            small_buf.extend(tail_slice)
                        buf = b"--"
                        break
                    raise MultipartParseError("Unexpected EOF in multipart body.")
                buf += chunk

            if not is_file_part and field_name == "supplier_id":
                supplier_id = bytes(small_buf).decode("utf-8", errors="replace").strip()

        if file_tmp is None:
            raise MultipartParseError("Missing 'file' part in multipart upload.")
        if not uploaded_filename:
            uploaded_filename = (headers.get("X-Filename") or headers.get("x-filename") or "upload.bin").strip()
        if not supplier_id:
            raise MultipartParseError("Missing required 'supplier_id' field.")

        file_tmp.seek(0)
        blob = store_blob_stream(file_tmp, data_dir, max_bytes=cap)
        return UploadParseResult(
            blob=blob,
            filename=Path(uploaded_filename).name,
            supplier_id=supplier_id,
        )
    finally:
        if file_tmp is not None:
            file_tmp.close()


def parse_multipart_form(
    rfile: BinaryIO,
    headers: Mapping[str, str],
    data_dir: Path | str,
    *,
    max_bytes: int | None = None,
) -> MultipartFormResult:
    """Parse multipart/form-data fields and optional uploaded file into Tier 1 blob storage."""
    cap = resolve_max_upload_bytes(max_bytes)
    raw_cl = headers.get("Content-Length") or headers.get("content-length")
    content_length: int | None = None
    if raw_cl is not None and str(raw_cl).strip():
        try:
            content_length = int(str(raw_cl).strip())
        except ValueError as exc:
            raise MultipartParseError("Invalid Content-Length header.") from exc
        if content_length < 0:
            raise MultipartParseError("Negative Content-Length header.")

    bounded = _BoundedStream(rfile, content_length, cap)
    content_type = headers.get("Content-Type") or headers.get("content-type") or ""
    boundary = _extract_boundary(content_type)
    if not boundary:
        raise MultipartParseError("Missing multipart boundary in Content-Type.")

    delim = b"--" + boundary
    end_delim = delim + b"--"

    fields: dict[str, str] = {}
    uploaded_filename: str | None = None
    file_tmp: tempfile.SpooledTemporaryFile[bytes] | None = None

    try:
        buf = b""
        while True:
            idx = buf.find(delim)
            if idx != -1:
                buf = buf[idx + len(delim) :]
                break
            chunk = bounded.read(CHUNK_SIZE)
            if not chunk:
                raise MultipartParseError("Malformed multipart payload: missing opening boundary.")
            buf += chunk

        while True:
            while len(buf) < 4:
                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    break
                buf += chunk

            if buf.startswith(b"--"):
                break
            if buf.startswith(b"\r\n"):
                buf = buf[2:]
            elif buf.startswith(b"\n"):
                buf = buf[1:]

            while b"\r\n\r\n" not in buf:
                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    raise MultipartParseError("Malformed multipart part headers.")
                buf += chunk

            hdr_end = buf.index(b"\r\n\r\n")
            hdr_bytes = buf[:hdr_end]
            buf = buf[hdr_end + 4 :]
            field_name, part_filename = _parse_part_headers(hdr_bytes)

            is_file_part = field_name == "file" or part_filename is not None
            if is_file_part:
                if part_filename:
                    uploaded_filename = part_filename
                if file_tmp is None:
                    file_tmp = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
                part_target: BinaryIO = file_tmp
            else:
                small_buf = bytearray()

            marker = b"\r\n" + delim
            keep_tail = len(marker) + 2
            while True:
                pos = buf.find(marker)
                if pos != -1:
                    body_slice = buf[:pos]
                    if is_file_part:
                        part_target.write(body_slice)
                    else:
                        small_buf.extend(body_slice)
                    buf = buf[pos + 2 + len(delim) :]
                    break

                if len(buf) > keep_tail:
                    flush_len = len(buf) - keep_tail
                    if is_file_part:
                        part_target.write(buf[:flush_len])
                    else:
                        small_buf.extend(buf[:flush_len])
                    buf = buf[flush_len:]

                chunk = bounded.read(CHUNK_SIZE)
                if not chunk:
                    pos_end = buf.find(end_delim)
                    if pos_end != -1:
                        tail_slice = buf[:pos_end]
                        if tail_slice.endswith(b"\r\n"):
                            tail_slice = tail_slice[:-2]
                        if is_file_part:
                            part_target.write(tail_slice)
                        else:
                            small_buf.extend(tail_slice)
                        buf = b"--"
                        break
                    raise MultipartParseError("Unexpected EOF in multipart body.")
                buf += chunk

            if not is_file_part and field_name:
                fields[field_name] = bytes(small_buf).decode("utf-8", errors="replace").strip()

        blob: BlobRecord | None = None
        if file_tmp is not None:
            file_tmp.seek(0)
            blob = store_blob_stream(file_tmp, data_dir, max_bytes=cap)
            if not uploaded_filename:
                uploaded_filename = fields.get("filename") or "upload.bin"
        return MultipartFormResult(
            fields=fields,
            blob=blob,
            filename=Path(uploaded_filename).name if uploaded_filename else None,
        )
    finally:
        if file_tmp is not None:
            file_tmp.close()
