"""Explicit Google Drive v3 HTTP API edge adapter (100% stdlib).

Strictly avoids desktop cloud-sync mounts (OneDrive, Google Drive Desktop, Dropbox,
iCloud, etc.). Used exclusively for explicit edge template/receipt export and feed import.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from onboard.store.db import DEFAULT_MAX_UPLOAD_MB, UploadSizeLimitError, store_blob_stream

from .connectors import ConnectorPullError, PullResult, resolve_credentials_ref

_GDRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart"
_GDRIVE_MEDIA_URL_TMPL = "https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
_DEFAULT_HTTP_TIMEOUT_SEC = 30
_CLOUD_SYNC_PATH_TOKENS: tuple[str, ...] = (
    "onedrive",
    "google drive",
    "googledrive",
    "my drive",
    "dropbox",
    "icloud",
    "cloudstorage",
    "box sync",
)
_FILE_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/file/d/([A-Za-z0-9_-]+)"),
    re.compile(r"/folders/([A-Za-z0-9_-]+)"),
    re.compile(r"[?&]id=([A-Za-z0-9_-]+)"),
)
_RAW_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,}$")


class GDriveEdgeError(RuntimeError):
    """Raised when an explicit Google Drive edge operation fails or violates sync isolation."""


@dataclass(frozen=True)
class GDriveExportReceipt:
    """Audit receipt for a file exported via the Google Drive v3 edge API."""

    file_id: str
    folder_id: str
    filename: str
    mime_type: str
    sha256: str
    byte_size: int
    exported_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize export receipt to a JSON-safe dictionary."""
        return {
            "file_id": self.file_id,
            "folder_id": self.folder_id,
            "filename": self.filename,
            "mime_type": self.mime_type,
            "sha256": self.sha256,
            "byte_size": self.byte_size,
            "exported_at": self.exported_at,
        }


def _utc_now_iso(clock: Callable[[], str] | None = None) -> str:
    if clock is not None:
        return str(clock())
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _assert_non_synced_data_dir(data_dir: Path | str) -> None:
    raw_lower = str(data_dir).lower()
    resolved_lower = str(Path(data_dir).expanduser().resolve()).lower()
    for token in _CLOUD_SYNC_PATH_TOKENS:
        if token in raw_lower or token in resolved_lower:
            raise GDriveEdgeError(
                f"Refusing cloud-synced data_dir {str(data_dir)!r} (matched {token!r}): "
                "DATA_DIR must reside on a non-synced local filesystem."
            )


def _resolve_required_token(credentials_ref: str) -> str:
    try:
        token = resolve_credentials_ref(credentials_ref, required=True)
    except ConnectorPullError as exc:
        raise GDriveEdgeError(str(exc)) from exc
    if not token:
        raise GDriveEdgeError("Resolved Google Drive token is empty.")
    return token


def _extract_file_id(file_id_or_url: str) -> str:
    raw = str(file_id_or_url or "").strip()
    if not raw:
        raise GDriveEdgeError("Google Drive file_id_or_url must be non-empty.")

    if raw.startswith(("http://", "https://")):
        for pattern in _FILE_ID_PATTERNS:
            match = pattern.search(raw)
            if match:
                return match.group(1)
        raise GDriveEdgeError(
            f"Could not extract Google Drive file ID from URL: {file_id_or_url!r}."
        )

    if not _RAW_FILE_ID_RE.match(raw):
        raise GDriveEdgeError(f"Invalid Google Drive file ID: {file_id_or_url!r}.")
    return raw


def build_class_e_template_csv() -> bytes:
    """Build deterministic UTF-8 CSV template bytes matching Class-E connector headers."""
    lines = [
        "part_number,brand,qoh,unit_price,core_charge,aces_year,aces_make,aces_model,aces_engine",
        "P06088N,BREMBO,14,68.50,0.00,2022,Ford,F-150,3.5L V6",
        "AL0812X,BOSCH,6,184.00,45.00,2021,Toyota,Camry,2.5L L4",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _build_multipart_related(
    *,
    metadata: Mapping[str, Any],
    payload: bytes,
    mime_type: str,
    boundary: str,
) -> bytes:
    meta_json = json.dumps(dict(metadata), sort_keys=True, separators=(",", ":")).encode("utf-8")
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
        meta_json,
        b"\r\n",
        f"--{boundary}\r\n".encode("ascii"),
        f"Content-Type: {mime_type}\r\n\r\n".encode("ascii"),
        payload,
        b"\r\n",
        f"--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts)


def _unwrap_http_response(response: Any, *, endpoint: str) -> bytes:
    body_source = response
    if isinstance(response, tuple) and len(response) == 2:
        status_code, body = response
        try:
            code_int = int(status_code)
        except (TypeError, ValueError) as exc:
            raise GDriveEdgeError(
                f"Invalid HTTP status code {status_code!r} from http_opener."
            ) from exc
        if code_int >= 400:
            raise GDriveEdgeError(
                f"Google Drive API request failed with HTTP {code_int} for {endpoint}."
            )
        body_source = body

    if isinstance(body_source, (bytes, bytearray)):
        return bytes(body_source)
    if isinstance(body_source, str):
        return body_source.encode("utf-8")
    if hasattr(body_source, "read"):
        try:
            raw = body_source.read()
        finally:
            close_fn = getattr(body_source, "close", None)
            if callable(close_fn):
                close_fn()
        if isinstance(raw, str):
            return raw.encode("utf-8")
        return bytes(raw)
    raise GDriveEdgeError(
        f"Unsupported response body type {type(body_source).__name__} from {endpoint}."
    )


def _upload_multipart_to_gdrive(
    *,
    folder_id: str,
    credentials_ref: str,
    payload: bytes,
    filename: str,
    mime_type: str,
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    clock: Callable[[], str] | None = None,
) -> GDriveExportReceipt:
    if not str(folder_id or "").strip():
        raise GDriveEdgeError("Google Drive folder_id must be non-empty.")

    token = _resolve_required_token(credentials_ref)
    boundary = f"autoparts-gdrive-{uuid.uuid4().hex}"
    body = _build_multipart_related(
        metadata={
            "name": filename,
            "parents": [folder_id],
            "mimeType": mime_type,
        },
        payload=payload,
        mime_type=mime_type,
        boundary=boundary,
    )
    request = urllib.request.Request(
        _GDRIVE_UPLOAD_URL,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
            "Accept": "application/json",
        },
        method="POST",
    )
    opener = http_opener or (
        lambda req: urllib.request.urlopen(req, timeout=_DEFAULT_HTTP_TIMEOUT_SEC)
    )

    try:
        response = opener(request)
    except urllib.error.HTTPError as exc:
        raise GDriveEdgeError(
            f"Google Drive upload failed with HTTP {exc.code}: {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise GDriveEdgeError(f"Google Drive upload failed: {exc.reason}") from exc
    except GDriveEdgeError:
        raise
    except Exception as exc:
        raise GDriveEdgeError(f"Google Drive upload error: {exc}") from exc

    raw_resp = _unwrap_http_response(response, endpoint=_GDRIVE_UPLOAD_URL)
    try:
        parsed = json.loads(raw_resp.decode("utf-8"))
    except Exception as exc:
        raise GDriveEdgeError(f"Invalid JSON response from Google Drive upload: {exc}") from exc

    file_id = str(parsed.get("id") or "").strip() if isinstance(parsed, Mapping) else ""
    if not file_id:
        raise GDriveEdgeError("Google Drive upload response missing 'id' field.")

    digest = hashlib.sha256(payload).hexdigest()
    return GDriveExportReceipt(
        file_id=file_id,
        folder_id=folder_id,
        filename=filename,
        mime_type=mime_type,
        sha256=digest,
        byte_size=len(payload),
        exported_at=_utc_now_iso(clock),
    )


def export_class_e_template(
    folder_id: str,
    credentials_ref: str,
    *,
    template_bytes: bytes | None = None,
    filename: str = "autoparts_class_e_template.csv",
    mime_type: str = "text/csv",
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    clock: Callable[[], str] | None = None,
) -> GDriveExportReceipt:
    """Export a Class-E onboarding template to Google Drive via v3 multipart upload API."""
    payload = template_bytes if template_bytes is not None else build_class_e_template_csv()
    return _upload_multipart_to_gdrive(
        folder_id=folder_id,
        credentials_ref=credentials_ref,
        payload=payload,
        filename=filename,
        mime_type=mime_type,
        http_opener=http_opener,
        clock=clock,
    )


def export_forensic_receipt(
    receipt_doc: Mapping[str, Any],
    folder_id: str,
    credentials_ref: str,
    *,
    filename: str | None = None,
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    clock: Callable[[], str] | None = None,
) -> GDriveExportReceipt:
    """Canonicalize and export a Forensic Audit Receipt JSON to Google Drive v3."""
    canonical = json.dumps(
        dict(receipt_doc),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    target_filename = filename or f"forensic_receipt_{digest[:12]}.json"
    return _upload_multipart_to_gdrive(
        folder_id=folder_id,
        credentials_ref=credentials_ref,
        payload=canonical,
        filename=target_filename,
        mime_type="application/json",
        http_opener=http_opener,
        clock=clock,
    )


def import_feed_from_gdrive(
    file_id_or_url: str,
    data_dir: Path | str,
    credentials_ref: str,
    *,
    filename: str = "gdrive_feed.xlsx",
    max_upload_mb: int = DEFAULT_MAX_UPLOAD_MB,
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    clock: Callable[[], str] | None = None,
) -> PullResult:
    """Import a supplier feed from Google Drive v3 media API into Tier 1 blob storage."""
    _assert_non_synced_data_dir(data_dir)
    file_id = _extract_file_id(file_id_or_url)
    token = _resolve_required_token(credentials_ref)
    if int(max_upload_mb) <= 0:
        raise GDriveEdgeError(f"max_upload_mb must be positive, got {max_upload_mb}.")
    max_bytes = int(max_upload_mb) * 1024 * 1024

    media_url = _GDRIVE_MEDIA_URL_TMPL.format(file_id=urllib.parse.quote(file_id, safe=""))
    request = urllib.request.Request(
        media_url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "*/*",
        },
        method="GET",
    )
    opener = http_opener or (
        lambda req: urllib.request.urlopen(req, timeout=_DEFAULT_HTTP_TIMEOUT_SEC)
    )

    try:
        response = opener(request)
    except UploadSizeLimitError:
        raise
    except urllib.error.HTTPError as exc:
        raise GDriveEdgeError(
            f"Google Drive media import failed with HTTP {exc.code} for {file_id}: {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise GDriveEdgeError(
            f"Google Drive media import failed for {file_id}: {exc.reason}"
        ) from exc
    except GDriveEdgeError:
        raise
    except Exception as exc:
        raise GDriveEdgeError(
            f"Google Drive media import error for {file_id}: {exc}"
        ) from exc

    stream_source: Any = response
    if isinstance(response, tuple) and len(response) == 2:
        status_code, body = response
        try:
            code_int = int(status_code)
        except (TypeError, ValueError) as exc:
            raise GDriveEdgeError(
                f"Invalid HTTP status code {status_code!r} from http_opener."
            ) from exc
        if code_int >= 400:
            raise GDriveEdgeError(
                f"Google Drive media import failed with HTTP {code_int} for {file_id}."
            )
        stream_source = body

    if isinstance(stream_source, (bytes, bytearray)):
        stream: Any = io.BytesIO(bytes(stream_source))
    elif isinstance(stream_source, str):
        stream = io.BytesIO(stream_source.encode("utf-8"))
    elif hasattr(stream_source, "read"):
        stream = stream_source
    else:
        raise GDriveEdgeError(
            f"Unsupported response body type {type(stream_source).__name__} from {media_url}."
        )

    try:
        blob = store_blob_stream(stream, data_dir, max_bytes=max_bytes)
    finally:
        close_fn = getattr(stream_source, "close", None)
        if callable(close_fn):
            close_fn()

    return PullResult(
        blob=blob,
        filename=filename,
        transport_type="gdrive_edge",
        endpoint=media_url,
        pulled_at=_utc_now_iso(clock),
    )
