"""Config-over-code live transport adapters (REST, SFTP, and GDrive Edge dispatch).

100% Python standard library. Streams raw payloads in 64 KB chunks directly into
Tier 1 content-addressed blob storage with strict size caps and env-only credentials.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping

from onboard.store.db import (
    DEFAULT_MAX_UPLOAD_MB,
    BlobRecord,
    UploadSizeLimitError,
    store_blob_stream,
)

_ENV_CREDENTIAL_RE = re.compile(r"^env:[A-Z][A-Z0-9_]*$")
_DEFAULT_HTTP_TIMEOUT_SEC = 30
_FORMAT_EXT_MAP: dict[str, str] = {
    "csv": "csv",
    "tsv": "tsv",
    "xlsx": "xlsx",
    "xml": "xml",
    "json": "json",
    "flat": "txt",
}


class ConnectorPullError(RuntimeError):
    """Raised when a live connector pull or credential resolution fails."""


@dataclass(frozen=True)
class PullResult:
    """Result of streaming a live supplier feed into Tier 1 blob storage."""

    blob: BlobRecord
    filename: str
    transport_type: str
    endpoint: str
    pulled_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize pull metadata into a JSON-safe dictionary."""
        return {
            "blob": {
                "sha256": self.blob.sha256,
                "byte_size": self.blob.byte_size,
                "path": str(self.blob.path),
                "deduplicated": self.blob.deduplicated,
            },
            "filename": self.filename,
            "transport_type": self.transport_type,
            "endpoint": self.endpoint,
            "pulled_at": self.pulled_at,
        }


def _utc_now_iso(clock: Callable[[], str] | None = None) -> str:
    if clock is not None:
        return str(clock())
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def resolve_credentials_ref(
    credentials_ref: str | None,
    *,
    required: bool = False,
) -> str | None:
    """Resolve an env:VAR_NAME credential reference; reject plaintext credentials."""
    if credentials_ref is None or (
        isinstance(credentials_ref, str) and credentials_ref.strip() == ""
    ):
        if required:
            raise ConnectorPullError(
                "Missing required credentials_ref (expected env:VAR_NAME)."
            )
        return None

    if not isinstance(credentials_ref, str) or not _ENV_CREDENTIAL_RE.match(
        credentials_ref
    ):
        raise ConnectorPullError(
            f"Invalid credentials_ref {credentials_ref!r}: must match "
            "^env:[A-Z][A-Z0-9_]*$ (plaintext credentials are forbidden)."
        )

    var_name = credentials_ref[4:]
    value = os.environ.get(var_name)
    if value is None or value == "":
        if required:
            raise ConnectorPullError(
                f"Environment variable {var_name!r} for credentials_ref is unset or empty."
            )
        return None
    return value


def _infer_filename(
    endpoint: str,
    connector_config: Mapping[str, Any],
    *,
    default_stem: str = "feed",
) -> str:
    parsed = urllib.parse.urlparse(endpoint)
    raw_name = Path(parsed.path).name if parsed.path else ""
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip("._")

    intake = connector_config.get("intake") or {}
    fmt = str(intake.get("format") or "").strip().lower()
    ext = _FORMAT_EXT_MAP.get(fmt, "")

    if safe_name and "." in safe_name:
        return safe_name

    connector_id = str(connector_config.get("connector_id") or "").strip()
    stem = safe_name or re.sub(r"[^A-Za-z0-9._-]", "_", connector_id) or default_stem
    if ext:
        return f"{stem}.{ext}"
    return stem


def _coerce_binary_stream(body: Any, *, source_label: str) -> BinaryIO:
    if isinstance(body, (bytes, bytearray)):
        return io.BytesIO(bytes(body))
    if isinstance(body, str):
        return io.BytesIO(body.encode("utf-8"))
    if hasattr(body, "read"):
        return body  # type: ignore[return-value]
    raise ConnectorPullError(
        f"Unsupported response body type {type(body).__name__} from {source_label}."
    )


def _resolve_max_bytes(connector_config: Mapping[str, Any]) -> int:
    intake = connector_config.get("intake") or {}
    raw_mb = intake.get("max_upload_mb")
    if raw_mb is None:
        max_mb = DEFAULT_MAX_UPLOAD_MB
    else:
        try:
            max_mb = int(raw_mb)
        except (TypeError, ValueError) as exc:
            raise ConnectorPullError(f"Invalid intake.max_upload_mb: {raw_mb!r}") from exc
    if max_mb <= 0:
        raise ConnectorPullError(f"intake.max_upload_mb must be positive, got {max_mb}.")
    return max_mb * 1024 * 1024


def pull_rest_feed(
    connector_config: Mapping[str, Any],
    data_dir: Path | str,
    *,
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    clock: Callable[[], str] | None = None,
) -> PullResult:
    """Pull a supplier feed over HTTP/HTTPS and stream directly into Tier 1 blob storage."""
    transport = connector_config.get("transport") or {}
    endpoint = str(transport.get("endpoint") or "").strip()
    if not endpoint.startswith(("http://", "https://")):
        raise ConnectorPullError(
            f"REST transport requires http:// or https:// endpoint, got {endpoint!r}."
        )

    token = resolve_credentials_ref(transport.get("credentials_ref"), required=False)
    max_bytes = _resolve_max_bytes(connector_config)

    headers = {
        "Accept": "application/json, application/xml, text/csv, */*",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(endpoint, headers=headers, method="GET")
    opener = http_opener or (
        lambda req: urllib.request.urlopen(req, timeout=_DEFAULT_HTTP_TIMEOUT_SEC)
    )

    try:
        response = opener(request)
    except UploadSizeLimitError:
        raise
    except urllib.error.HTTPError as exc:
        raise ConnectorPullError(
            f"REST feed pull failed with HTTP {exc.code} from {endpoint}: {exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise ConnectorPullError(
            f"REST feed pull failed for {endpoint}: {exc.reason}"
        ) from exc
    except ConnectorPullError:
        raise
    except Exception as exc:
        raise ConnectorPullError(f"REST feed pull error for {endpoint}: {exc}") from exc

    stream_source: Any = response
    if isinstance(response, tuple) and len(response) == 2:
        status_code, body = response
        try:
            code_int = int(status_code)
        except (TypeError, ValueError) as exc:
            raise ConnectorPullError(
                f"Invalid HTTP status code {status_code!r} from http_opener."
            ) from exc
        if code_int >= 400:
            raise ConnectorPullError(
                f"REST feed pull failed with HTTP {code_int} from {endpoint}."
            )
        stream_source = body

    stream = _coerce_binary_stream(stream_source, source_label=endpoint)
    try:
        blob = store_blob_stream(stream, data_dir, max_bytes=max_bytes)
    finally:
        close_fn = getattr(stream_source, "close", None)
        if callable(close_fn):
            close_fn()

    filename = _infer_filename(endpoint, connector_config, default_stem="rest_feed")
    return PullResult(
        blob=blob,
        filename=filename,
        transport_type="rest",
        endpoint=endpoint,
        pulled_at=_utc_now_iso(clock),
    )


def pull_sftp_feed(
    connector_config: Mapping[str, Any],
    data_dir: Path | str,
    *,
    sftp_fetcher: Callable[[str, str | None], bytes | BinaryIO] | None = None,
    clock: Callable[[], str] | None = None,
) -> PullResult:
    """Pull a supplier feed over SFTP and stream directly into Tier 1 blob storage."""
    transport = connector_config.get("transport") or {}
    endpoint = str(transport.get("endpoint") or "").strip()
    if not endpoint.startswith("sftp://"):
        raise ConnectorPullError(
            f"SFTP transport requires sftp:// endpoint, got {endpoint!r}."
        )

    credential = resolve_credentials_ref(transport.get("credentials_ref"), required=False)
    max_bytes = _resolve_max_bytes(connector_config)

    if sftp_fetcher is not None:
        try:
            payload = sftp_fetcher(endpoint, credential)
        except UploadSizeLimitError:
            raise
        except ConnectorPullError:
            raise
        except Exception as exc:
            raise ConnectorPullError(f"SFTP fetcher failed for {endpoint}: {exc}") from exc

        stream = _coerce_binary_stream(payload, source_label=endpoint)
        try:
            blob = store_blob_stream(stream, data_dir, max_bytes=max_bytes)
        finally:
            close_fn = getattr(payload, "close", None)
            if callable(close_fn):
                close_fn()
    else:
        sftp_bin = shutil.which("sftp")
        if not sftp_bin:
            raise ConnectorPullError(
                "SFTP CLI binary ('sftp') is not available on PATH and no sftp_fetcher was provided."
            )
        parsed = urllib.parse.urlparse(endpoint)
        host = parsed.hostname
        remote_path = parsed.path.lstrip("/") if parsed.path else ""
        if not host or not remote_path:
            raise ConnectorPullError(
                f"SFTP endpoint must include host and remote path, got {endpoint!r}."
            )
        target = f"{parsed.username}@{host}" if parsed.username else host
        if parsed.port:
            cmd = [sftp_bin, "-P", str(parsed.port), "-b", "-", target]
        else:
            cmd = [sftp_bin, "-b", "-", target]
        try:
            proc = subprocess.run(
                cmd,
                input=f"get {remote_path} /dev/stdout\n".encode("utf-8"),
                capture_output=True,
                timeout=_DEFAULT_HTTP_TIMEOUT_SEC,
                check=False,
            )
        except Exception as exc:
            raise ConnectorPullError(f"SFTP subprocess failed for {endpoint}: {exc}") from exc
        if proc.returncode != 0:
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            raise ConnectorPullError(
                f"SFTP pull failed for {endpoint} (exit {proc.returncode}): {err_msg}"
            )
        blob = store_blob_stream(io.BytesIO(proc.stdout), data_dir, max_bytes=max_bytes)

    filename = _infer_filename(endpoint, connector_config, default_stem="sftp_feed")
    return PullResult(
        blob=blob,
        filename=filename,
        transport_type="sftp",
        endpoint=endpoint,
        pulled_at=_utc_now_iso(clock),
    )


def pull_connector_feed(
    connector_config: Mapping[str, Any],
    data_dir: Path | str,
    *,
    http_opener: Callable[[urllib.request.Request], Any] | None = None,
    sftp_fetcher: Callable[[str, str | None], bytes | BinaryIO] | None = None,
    clock: Callable[[], str] | None = None,
) -> PullResult:
    """Dispatch a live feed pull based on connector_config['transport']['type']."""
    transport = connector_config.get("transport") or {}
    transport_type = str(transport.get("type") or "").strip().lower()

    if transport_type == "rest":
        return pull_rest_feed(
            connector_config,
            data_dir,
            http_opener=http_opener,
            clock=clock,
        )
    if transport_type == "sftp":
        return pull_sftp_feed(
            connector_config,
            data_dir,
            sftp_fetcher=sftp_fetcher,
            clock=clock,
        )
    if transport_type == "gdrive_edge":
        from .gdrive_edge import import_feed_from_gdrive

        endpoint = str(transport.get("endpoint") or "").strip()
        credentials_ref = str(transport.get("credentials_ref") or "").strip()
        intake = connector_config.get("intake") or {}
        max_upload_mb = int(intake.get("max_upload_mb") or DEFAULT_MAX_UPLOAD_MB)
        filename = _infer_filename(
            endpoint, connector_config, default_stem="gdrive_feed"
        )
        return import_feed_from_gdrive(
            endpoint,
            data_dir,
            credentials_ref,
            filename=filename,
            max_upload_mb=max_upload_mb,
            http_opener=http_opener,
            clock=clock,
        )
    if transport_type == "upload":
        raise ConnectorPullError("upload transport requires local file input")

    raise ConnectorPullError(f"Unsupported transport type: {transport_type!r}")
