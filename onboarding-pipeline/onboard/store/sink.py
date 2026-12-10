"""Idempotent SinkInterface & FileSink with Two-Key Safety and rollback (100% stdlib)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from onboard.store.db import _run_in_write_tx, init_store, resolve_data_dir

_VALID_PROMOTE_VERDICTS: tuple[str, ...] = ("PASS", "WARN_APPROVED")
_ENV_CRED_RE = re.compile(r"^env:[A-Z][A-Z0-9_]*$")


def resolve_env_credential(credentials_ref: str | None, *, required: bool = False) -> str | None:
    """Resolve an env:VAR_NAME credential reference without ever allowing plaintext secrets."""
    if credentials_ref is None or not str(credentials_ref).strip():
        if required:
            raise SinkError("Missing required credentials_ref.")
        return None
    ref = str(credentials_ref).strip()
    if not _ENV_CRED_RE.match(ref):
        raise SinkError(
            f"Invalid credentials_ref {ref!r}: must match '^env:[A-Z][A-Z0-9_]*$' (never plaintext)."
        )
    var_name = ref.split(":", 1)[1]
    value = os.environ.get(var_name)
    if (value is None or value == "") and required:
        raise SinkError(f"Environment variable {var_name!r} referenced by {ref!r} is not set.")
    return value if value else None


class SinkError(RuntimeError):
    """Base error for downstream catalogue sink operations."""


class SinkGateError(SinkError):
    """Raised when Two-Key Safety (gate verdict + human approval) is violated."""


class SnapshotNotFoundError(SinkError):
    """Raised when a referenced snapshot or its published artifact does not exist."""


@dataclass(frozen=True)
class NormalizedBatch:
    """Immutable normalized supplier batch ready for staging and promotion."""

    run_id: str
    supplier_id: str
    config_version: str
    input_sha256: str
    gate1_verdict: str
    gate2_verdict: str
    rows: tuple[dict[str, Any], ...]
    actor: str = "system"
    created_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["rows"] = [dict(r) for r in self.rows]
        return data


@dataclass(frozen=True)
class StageReceipt:
    """Receipt returned after staging a normalized batch to disk and DB."""

    snapshot_id: str
    run_id: str
    supplier_id: str
    sku_count: int
    stage_path: str
    payload_sha256: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PublishReceipt:
    """Forensic audit receipt returned after promoting a staged snapshot."""

    snapshot_id: str
    run_id: str
    supplier_id: str
    idempotency_key: str
    status: str
    sku_count: int
    input_sha256: str
    config_version: str
    receipt_sha256: str
    approved_by: str
    published_path: str
    created_at: str
    idempotent_replay: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RollbackReceipt:
    """Hash-chained receipt returned after rolling back to a prior snapshot."""

    rollback_snapshot_id: str
    target_snapshot_id: str
    supplier_id: str
    restored_sku_count: int
    receipt_sha256: str
    approved_by: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SinkInterface(ABC):
    """Abstract downstream catalogue sink contract."""

    @abstractmethod
    def stage(self, batch: NormalizedBatch) -> StageReceipt:
        """Persist a normalized batch to staging prior to promotion."""

    @abstractmethod
    def promote(
        self,
        snapshot_id: str,
        idempotency_key: str,
        *,
        approved_by: str,
    ) -> PublishReceipt:
        """Promote a staged snapshot to live catalogue with Two-Key Safety."""

    @abstractmethod
    def rollback(
        self,
        target_snapshot_id: str,
        *,
        approved_by: str,
    ) -> RollbackReceipt:
        """Restore active catalogue pointer to a previously published snapshot."""


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _atomic_write_text(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.parent / f".{dest.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _validate_human_approver(approved_by: str) -> str:
    cleaned = approved_by.strip() if isinstance(approved_by, str) else ""
    if not cleaned or cleaned.lower() == "system":
        raise SinkGateError(
            "Two-Key Safety violation: approved_by must be a non-empty human operator identifier, not 'system'."
        )
    return cleaned


class FileSink(SinkInterface):
    """Filesystem + SQLite STRICT WAL implementation of SinkInterface."""

    def __init__(
        self,
        data_dir: Path | str,
        conn: sqlite3.Connection | None = None,
        *,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._data_dir = resolve_data_dir(data_dir)
        (self._data_dir / "staging").mkdir(parents=True, exist_ok=True)
        (self._data_dir / "published").mkdir(parents=True, exist_ok=True)
        if conn is None:
            _, self._conn = init_store(self._data_dir)
        else:
            self._conn = conn
        self._clock = clock

    def _now(self) -> str:
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def _previous_receipt_hash(self, supplier_id: str) -> str:
        row = self._conn.execute(
            """
            SELECT receipt_sha256
            FROM publish_snapshots
            WHERE supplier_id = ?
              AND receipt_sha256 IS NOT NULL
              AND status IN ('PUBLISHED', 'ROLLED_BACK')
            ORDER BY created_at DESC, snapshot_id DESC
            LIMIT 1;
            """,
            (supplier_id,),
        ).fetchone()
        if row is None or not row["receipt_sha256"]:
            return "GENESIS"
        return str(row["receipt_sha256"])

    def stage(self, batch: NormalizedBatch) -> StageReceipt:
        created_at = batch.created_at or self._now()
        payload_obj = {
            "run_id": batch.run_id,
            "supplier_id": batch.supplier_id,
            "config_version": batch.config_version,
            "input_sha256": batch.input_sha256,
            "gate1_verdict": batch.gate1_verdict,
            "gate2_verdict": batch.gate2_verdict,
            "actor": batch.actor,
            "created_at": created_at,
            "rows": [dict(r) for r in batch.rows],
        }
        payload_text = _canonical_json(payload_obj)
        payload_sha256 = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
        base_id = f"snap-{batch.run_id}-{payload_sha256[:12]}"

        def _allocate_and_insert() -> tuple[str, Path]:
            existing = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM publish_snapshots WHERE snapshot_id = ? OR snapshot_id LIKE ?;",
                (base_id, f"{base_id}-%"),
            ).fetchone()
            cnt = int(existing["cnt"]) if existing is not None else 0
            snapshot_id = base_id if cnt == 0 else f"{base_id}-{cnt}"
            stage_path = self._data_dir / "staging" / snapshot_id / "batch.json"
            _atomic_write_text(stage_path, payload_text)
            self._conn.execute(
                """
                INSERT INTO publish_snapshots (
                    snapshot_id, run_id, supplier_id, action, status,
                    idempotency_key, parent_snapshot_id, config_version,
                    input_sha256, payload_sha256, receipt_sha256, sku_count,
                    gate1_verdict, gate2_verdict, approved_by, artifact_path,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'STAGE', 'STAGED', NULL, NULL, ?, ?, ?, NULL, ?, ?, ?, NULL, ?, ?, ?);
                """,
                (
                    snapshot_id,
                    batch.run_id,
                    batch.supplier_id,
                    batch.config_version,
                    batch.input_sha256,
                    payload_sha256,
                    len(batch.rows),
                    batch.gate1_verdict,
                    batch.gate2_verdict,
                    str(stage_path),
                    created_at,
                    created_at,
                ),
            )
            return snapshot_id, stage_path

        snapshot_id, stage_path = _run_in_write_tx(self._conn, _allocate_and_insert)
        return StageReceipt(
            snapshot_id=snapshot_id,
            run_id=batch.run_id,
            supplier_id=batch.supplier_id,
            sku_count=len(batch.rows),
            stage_path=str(stage_path),
            payload_sha256=payload_sha256,
            created_at=created_at,
        )

    def _find_existing_published(self, key: str) -> PublishReceipt | None:
        existing_pub = self._conn.execute(
            """
            SELECT snapshot_id, run_id, supplier_id, idempotency_key, status,
                   sku_count, input_sha256, config_version, receipt_sha256,
                   approved_by, artifact_path, updated_at
            FROM publish_snapshots
            WHERE idempotency_key = ? AND status = 'PUBLISHED'
            ORDER BY snapshot_id ASC
            LIMIT 1;
            """,
            (key,),
        ).fetchone()
        if existing_pub is None:
            return None
        return PublishReceipt(
            snapshot_id=str(existing_pub["snapshot_id"]),
            run_id=str(existing_pub["run_id"]),
            supplier_id=str(existing_pub["supplier_id"]),
            idempotency_key=str(existing_pub["idempotency_key"]),
            status=str(existing_pub["status"]),
            sku_count=int(existing_pub["sku_count"]),
            input_sha256=str(existing_pub["input_sha256"]),
            config_version=str(existing_pub["config_version"]),
            receipt_sha256=str(existing_pub["receipt_sha256"]),
            approved_by=str(existing_pub["approved_by"]),
            published_path=str(existing_pub["artifact_path"]),
            created_at=str(existing_pub["updated_at"]),
            idempotent_replay=True,
        )

    def _validate_promote_preconditions(
        self,
        snapshot_id: str,
        approved_by: str,
    ) -> tuple[str, sqlite3.Row, Path, str]:
        approver = _validate_human_approver(approved_by)
        snap = self._conn.execute(
            """
            SELECT snapshot_id, run_id, supplier_id, status, config_version,
                   input_sha256, payload_sha256, sku_count, gate1_verdict,
                   gate2_verdict, artifact_path
            FROM publish_snapshots
            WHERE snapshot_id = ?
            ORDER BY snapshot_id ASC
            LIMIT 1;
            """,
            (snapshot_id,),
        ).fetchone()
        if snap is None:
            raise SnapshotNotFoundError(f"Snapshot not found: {snapshot_id!r}")

        stage_path = Path(str(snap["artifact_path"]))
        if not stage_path.is_file():
            raise SinkError(f"Staged artifact missing on disk: {stage_path}")

        g1 = str(snap["gate1_verdict"])
        g2 = str(snap["gate2_verdict"])
        if g1 not in _VALID_PROMOTE_VERDICTS or g2 not in _VALID_PROMOTE_VERDICTS:
            raise SinkGateError(
                f"Two-Key Safety violation: gate verdicts ({g1!r}, {g2!r}) must be in {_VALID_PROMOTE_VERDICTS}."
            )

        run_row = self._conn.execute(
            "SELECT run_id, verdict FROM pipeline_runs WHERE run_id = ? ORDER BY run_id ASC LIMIT 1;",
            (snap["run_id"],),
        ).fetchone()
        if run_row is not None and run_row["verdict"] is not None:
            run_verdict = str(run_row["verdict"])
            if run_verdict not in _VALID_PROMOTE_VERDICTS:
                raise SinkGateError(
                    f"Two-Key Safety violation: pipeline_runs verdict {run_verdict!r} is not promotable."
                )

        stage_content = stage_path.read_text(encoding="utf-8")
        return approver, snap, stage_path, stage_content

    def _validate_rollback_preconditions(
        self,
        target_snapshot_id: str,
        approved_by: str,
    ) -> tuple[str, sqlite3.Row, Path, str]:
        approver = _validate_human_approver(approved_by)
        target = self._conn.execute(
            """
            SELECT snapshot_id, run_id, supplier_id, status, config_version,
                   input_sha256, payload_sha256, receipt_sha256, sku_count,
                   gate1_verdict, gate2_verdict, artifact_path
            FROM publish_snapshots
            WHERE snapshot_id = ?
            ORDER BY snapshot_id ASC
            LIMIT 1;
            """,
            (target_snapshot_id,),
        ).fetchone()
        if target is None:
            raise SnapshotNotFoundError(f"Target snapshot not found: {target_snapshot_id!r}")

        supplier_id = str(target["supplier_id"])
        published_artifact = self._data_dir / "published" / supplier_id / f"{target_snapshot_id}.json"
        if not published_artifact.is_file():
            alt_path = Path(str(target["artifact_path"]))
            if str(target["status"]) == "PUBLISHED" and alt_path.is_file():
                published_artifact = alt_path
            else:
                raise SnapshotNotFoundError(
                    f"Published artifact not found for snapshot {target_snapshot_id!r}"
                )

        target_content = published_artifact.read_text(encoding="utf-8")
        return approver, target, published_artifact, target_content

    def promote(
        self,
        snapshot_id: str,
        idempotency_key: str,
        *,
        approved_by: str,
    ) -> PublishReceipt:
        key = idempotency_key.strip() if isinstance(idempotency_key, str) else ""
        if not key:
            raise SinkError("idempotency_key must not be empty.")

        replay = self._find_existing_published(key)
        if replay is not None:
            return replay

        approver, snap, _, stage_content = self._validate_promote_preconditions(
            snapshot_id, approved_by
        )
        now_iso = self._now()
        supplier_id = str(snap["supplier_id"])
        published_dir = self._data_dir / "published" / supplier_id
        published_path = published_dir / f"{snapshot_id}.json"
        active_path = published_dir / "active.json"
        receipt_path = published_dir / f"{snapshot_id}.receipt.json"

        def _commit_promote() -> str:
            prev_hash = self._previous_receipt_hash(supplier_id)
            receipt_basis = {
                "prev_receipt_sha256": prev_hash,
                "snapshot_id": snapshot_id,
                "run_id": str(snap["run_id"]),
                "supplier_id": supplier_id,
                "idempotency_key": key,
                "input_sha256": str(snap["input_sha256"]),
                "config_version": str(snap["config_version"]),
                "payload_sha256": str(snap["payload_sha256"]),
                "sku_count": int(snap["sku_count"]),
                "approved_by": approver,
                "created_at": now_iso,
            }
            receipt_sha256 = hashlib.sha256(_canonical_json(receipt_basis).encode("utf-8")).hexdigest()
            receipt_doc = dict(receipt_basis)
            receipt_doc["receipt_sha256"] = receipt_sha256
            receipt_doc["published_path"] = str(published_path)

            _atomic_write_text(published_path, stage_content)
            _atomic_write_text(active_path, stage_content)
            _atomic_write_text(receipt_path, _canonical_json(receipt_doc))

            self._conn.execute(
                """
                UPDATE publish_snapshots
                SET action = 'PUBLISH',
                    status = 'PUBLISHED',
                    idempotency_key = ?,
                    receipt_sha256 = ?,
                    approved_by = ?,
                    artifact_path = ?,
                    updated_at = ?
                WHERE snapshot_id = ?;
                """,
                (key, receipt_sha256, approver, str(published_path), now_iso, snapshot_id),
            )
            self._conn.execute(
                """
                UPDATE pipeline_runs
                SET status = 'PUBLISHED',
                    receipt_sha256 = ?,
                    finished_at = COALESCE(finished_at, ?)
                WHERE run_id = ?;
                """,
                (receipt_sha256, now_iso, str(snap["run_id"])),
            )
            return receipt_sha256

        receipt_sha256 = str(_run_in_write_tx(self._conn, _commit_promote))
        return PublishReceipt(
            snapshot_id=snapshot_id,
            run_id=str(snap["run_id"]),
            supplier_id=supplier_id,
            idempotency_key=key,
            status="PUBLISHED",
            sku_count=int(snap["sku_count"]),
            input_sha256=str(snap["input_sha256"]),
            config_version=str(snap["config_version"]),
            receipt_sha256=receipt_sha256,
            approved_by=approver,
            published_path=str(published_path),
            created_at=now_iso,
            idempotent_replay=False,
        )

    def rollback(
        self,
        target_snapshot_id: str,
        *,
        approved_by: str,
    ) -> RollbackReceipt:
        approver, target, _, target_content = self._validate_rollback_preconditions(
            target_snapshot_id, approved_by
        )
        supplier_id = str(target["supplier_id"])
        active_path = self._data_dir / "published" / supplier_id / "active.json"
        now_iso = self._now()

        def _commit_rollback() -> tuple[str, str]:
            prev_hash = self._previous_receipt_hash(supplier_id)
            existing_rb = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM publish_snapshots WHERE parent_snapshot_id = ? AND action = 'ROLLBACK';",
                (target_snapshot_id,),
            ).fetchone()
            rb_seq = (int(existing_rb["cnt"]) if existing_rb is not None else 0) + 1
            rollback_snapshot_id = f"rb-{target_snapshot_id}-{rb_seq}"

            receipt_basis = {
                "prev_receipt_sha256": prev_hash,
                "rollback_snapshot_id": rollback_snapshot_id,
                "target_snapshot_id": target_snapshot_id,
                "supplier_id": supplier_id,
                "restored_sku_count": int(target["sku_count"]),
                "approved_by": approver,
                "created_at": now_iso,
            }
            receipt_sha256 = hashlib.sha256(_canonical_json(receipt_basis).encode("utf-8")).hexdigest()

            _atomic_write_text(active_path, target_content)

            self._conn.execute(
                """
                INSERT INTO publish_snapshots (
                    snapshot_id, run_id, supplier_id, action, status,
                    idempotency_key, parent_snapshot_id, config_version,
                    input_sha256, payload_sha256, receipt_sha256, sku_count,
                    gate1_verdict, gate2_verdict, approved_by, artifact_path,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'ROLLBACK', 'ROLLED_BACK', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    rollback_snapshot_id,
                    str(target["run_id"]),
                    supplier_id,
                    target_snapshot_id,
                    str(target["config_version"]),
                    str(target["input_sha256"]),
                    str(target["payload_sha256"]),
                    receipt_sha256,
                    int(target["sku_count"]),
                    str(target["gate1_verdict"]),
                    str(target["gate2_verdict"]),
                    approver,
                    str(active_path),
                    now_iso,
                    now_iso,
                ),
            )
            return rollback_snapshot_id, receipt_sha256

        rollback_snapshot_id, receipt_sha256 = _run_in_write_tx(self._conn, _commit_rollback)
        return RollbackReceipt(
            rollback_snapshot_id=rollback_snapshot_id,
            target_snapshot_id=target_snapshot_id,
            supplier_id=supplier_id,
            restored_sku_count=int(target["sku_count"]),
            receipt_sha256=receipt_sha256,
            approved_by=approver,
            created_at=now_iso,
        )


class RestApiSink(FileSink):
    """REST API Sink using stdlib urllib.request + SQLite audit receipts."""

    def __init__(
        self,
        data_dir: Path | str,
        conn: sqlite3.Connection | None = None,
        *,
        endpoint: str,
        credentials_ref: str | None = None,
        http_opener: Callable[[urllib.request.Request], tuple[int, bytes]] | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(data_dir, conn, clock=clock)
        cleaned_endpoint = endpoint.strip().rstrip("/") if isinstance(endpoint, str) else ""
        if not cleaned_endpoint:
            raise SinkError("RestApiSink requires a non-empty endpoint URL.")
        self._endpoint = cleaned_endpoint
        self._credentials_ref = credentials_ref
        self._http_opener = http_opener

    def _post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> tuple[int, bytes]:
        body = _canonical_json(payload).encode("utf-8")
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        token = resolve_env_credential(
            self._credentials_ref, required=bool(self._credentials_ref)
        )
        if token:
            headers["Authorization"] = f"Bearer {token}"

        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        if self._http_opener is not None:
            status, resp_bytes = self._http_opener(req)
        else:
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    status = int(resp.status)
                    resp_bytes = resp.read()
            except urllib.error.HTTPError as exc:
                raise SinkError(
                    f"RestApiSink HTTP {exc.code} at {url}: {exc.reason}"
                ) from exc
            except urllib.error.URLError as exc:
                raise SinkError(
                    f"RestApiSink request failed at {url}: {exc.reason}"
                ) from exc

        if not (200 <= int(status) < 300):
            raise SinkError(
                f"RestApiSink received non-2xx HTTP status {status} from {url}"
            )
        return int(status), resp_bytes

    def promote(
        self,
        snapshot_id: str,
        idempotency_key: str,
        *,
        approved_by: str,
    ) -> PublishReceipt:
        key = idempotency_key.strip() if isinstance(idempotency_key, str) else ""
        if not key:
            raise SinkError("idempotency_key must not be empty.")

        replay = self._find_existing_published(key)
        if replay is not None:
            return replay

        approver, snap, _, stage_content = self._validate_promote_preconditions(
            snapshot_id, approved_by
        )
        payload = {
            "action": "PROMOTE",
            "snapshot_id": snapshot_id,
            "run_id": str(snap["run_id"]),
            "supplier_id": str(snap["supplier_id"]),
            "idempotency_key": key,
            "approved_by": approver,
            "batch": json.loads(stage_content),
        }
        self._post_json(self._endpoint, payload, idempotency_key=key)
        return super().promote(snapshot_id, key, approved_by=approver)

    def rollback(
        self,
        target_snapshot_id: str,
        *,
        approved_by: str,
    ) -> RollbackReceipt:
        approver, target, _, target_content = self._validate_rollback_preconditions(
            target_snapshot_id, approved_by
        )
        payload = {
            "action": "ROLLBACK",
            "target_snapshot_id": target_snapshot_id,
            "supplier_id": str(target["supplier_id"]),
            "approved_by": approver,
            "batch": json.loads(target_content),
        }
        self._post_json(f"{self._endpoint}/rollback", payload)
        return super().rollback(target_snapshot_id, approved_by=approver)


class SftpSink(FileSink):
    """SFTP Sink using 100% stdlib subprocess/injectable uploader + SQLite audit receipts."""

    def __init__(
        self,
        data_dir: Path | str,
        conn: sqlite3.Connection | None = None,
        *,
        endpoint: str,
        credentials_ref: str | None = None,
        sftp_uploader: Callable[[str, bytes, str | None], str] | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(data_dir, conn, clock=clock)
        cleaned_endpoint = endpoint.strip().rstrip("/") if isinstance(endpoint, str) else ""
        if not cleaned_endpoint:
            raise SinkError("SftpSink requires a non-empty sftp:// endpoint.")
        self._endpoint = cleaned_endpoint
        self._credentials_ref = credentials_ref
        self._sftp_uploader = sftp_uploader

    def _upload_bytes(self, remote_path: str, payload: bytes) -> str:
        cred = resolve_env_credential(
            self._credentials_ref, required=bool(self._credentials_ref)
        )
        if self._sftp_uploader is not None:
            return self._sftp_uploader(remote_path, payload, cred)

        parsed = urllib.parse.urlparse(self._endpoint)
        host = parsed.hostname
        if not host:
            raise SinkError(f"SftpSink invalid endpoint host: {self._endpoint!r}")
        target_host = f"{parsed.username}@{host}" if parsed.username else host
        port_args = ["-P", str(parsed.port)] if parsed.port else []
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(payload)
            tmp_path = Path(tmp.name)
        try:
            proc = subprocess.run(
                ["sftp", "-b", "-", *port_args, target_host],
                input=f"put {tmp_path} {remote_path}\n",
                text=True,
                capture_output=True,
                timeout=30,
                check=False,
            )
        except OSError as exc:
            raise SinkError(f"SftpSink subprocess failed: {exc}") from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        if proc.returncode != 0:
            raise SinkError(
                f"SftpSink upload failed ({proc.returncode}): {proc.stderr.strip()}"
            )
        return remote_path

    def promote(
        self,
        snapshot_id: str,
        idempotency_key: str,
        *,
        approved_by: str,
    ) -> PublishReceipt:
        key = idempotency_key.strip() if isinstance(idempotency_key, str) else ""
        if not key:
            raise SinkError("idempotency_key must not be empty.")

        replay = self._find_existing_published(key)
        if replay is not None:
            return replay

        approver, snap, _, stage_content = self._validate_promote_preconditions(
            snapshot_id, approved_by
        )
        supplier_id = str(snap["supplier_id"])
        payload_bytes = stage_content.encode("utf-8")
        self._upload_bytes(f"{self._endpoint}/{supplier_id}/{snapshot_id}.json", payload_bytes)
        self._upload_bytes(f"{self._endpoint}/{supplier_id}/active.json", payload_bytes)
        return super().promote(snapshot_id, key, approved_by=approver)

    def rollback(
        self,
        target_snapshot_id: str,
        *,
        approved_by: str,
    ) -> RollbackReceipt:
        approver, target, _, target_content = self._validate_rollback_preconditions(
            target_snapshot_id, approved_by
        )
        supplier_id = str(target["supplier_id"])
        self._upload_bytes(
            f"{self._endpoint}/{supplier_id}/active.json",
            target_content.encode("utf-8"),
        )
        return super().rollback(target_snapshot_id, approved_by=approver)


def create_sink(
    connector_config: Mapping[str, Any] | dict[str, Any],
    data_dir: Path | str,
    conn: sqlite3.Connection | None = None,
    *,
    clock: Callable[[], str] | None = None,
    http_opener: Callable[[urllib.request.Request], tuple[int, bytes]] | None = None,
    sftp_uploader: Callable[[str, bytes, str | None], str] | None = None,
) -> SinkInterface:
    """Instantiate the configured SinkInterface implementation ('file', 'rest_api', 'sftp')."""
    sink_cfg = connector_config.get("sink") or {}
    transport_cfg = connector_config.get("transport") or {}
    sink_type = str(sink_cfg.get("type") or "file").strip().lower()
    endpoint = (
        sink_cfg.get("endpoint")
        or transport_cfg.get("endpoint")
        or sink_cfg.get("target_ref")
        or ""
    )
    credentials_ref = sink_cfg.get("credentials_ref") or transport_cfg.get("credentials_ref")

    if sink_type == "file":
        return FileSink(data_dir, conn, clock=clock)
    if sink_type in ("rest_api", "rest"):
        return RestApiSink(
            data_dir,
            conn,
            endpoint=str(endpoint),
            credentials_ref=credentials_ref,
            http_opener=http_opener,
            clock=clock,
        )
    if sink_type == "sftp":
        return SftpSink(
            data_dir,
            conn,
            endpoint=str(endpoint),
            credentials_ref=credentials_ref,
            sftp_uploader=sftp_uploader,
            clock=clock,
        )
    raise SinkError(f"Unsupported sink type: {sink_type!r}")
