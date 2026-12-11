"""Core SQLite STRICT WAL store & content-addressed blob storage (100% stdlib)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping, Sequence

SCHEMA_VERSION = 1
DEFAULT_BUSY_TIMEOUT_MS = 5000
DEFAULT_MAX_UPLOAD_MB = 50
CHUNK_SIZE = 65536
MAX_FINDING_SAMPLES_PER_CHECK = 500
VALID_CLOCK_OWNERS: tuple[str, ...] = (
    "operator",
    "supplier",
    "system",
    "engineering",
    "approval",
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


class UploadSizeLimitError(ValueError):
    """Raised when a streamed upload exceeds the configured byte limit."""


class StoreValidationError(ValueError):
    """Raised when store inputs violate schema or domain invariants."""


@dataclass(frozen=True)
class BlobRecord:
    """Metadata for a content-addressed raw supplier file."""

    sha256: str
    byte_size: int
    path: Path
    deduplicated: bool


def _utc_now_iso(now_iso: str | None = None) -> str:
    if now_iso is not None:
        return now_iso
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def resolve_data_dir(override: Path | str | None = None) -> Path:
    """Resolve DATA_DIR from explicit override, ONBOARD_DATA_DIR, or repo root."""
    if override is not None:
        return Path(override).expanduser().resolve()
    env_dir = os.environ.get("ONBOARD_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (_REPO_ROOT / "DATA_DIR").resolve()


def connect_db(
    db_path: Path | str,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL, busy_timeout, and foreign_keys."""
    path_str = str(db_path)
    if path_str != ":memory:" and not path_str.startswith("file::memory:"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    timeout_sec = max(1.0, float(busy_timeout_ms) / 1000.0)
    conn = sqlite3.connect(path_str, timeout=timeout_sec, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)};")
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _run_in_write_tx(
    conn: sqlite3.Connection,
    fn: Callable[[], Any],
    *,
    max_retries: int = 8,
) -> Any:
    """Execute a write callback inside BEGIN IMMEDIATE with SQLITE_BUSY retry."""
    delay = 0.01
    for attempt in range(max_retries + 1):
        try:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                result = fn()
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            conn.execute("COMMIT;")
            return result
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < max_retries:
                time.sleep(delay)
                delay = min(delay * 2.0, 0.25)
                continue
            raise


def _migrate_v1(conn: sqlite3.Connection) -> None:
    """Create initial STRICT tables and covering indexes for schema v1."""
    stmts = (
        """
        CREATE TABLE IF NOT EXISTS suppliers (
            supplier_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            supplier_class TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            reliability_score REAL NOT NULL DEFAULT 1.0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS connectors (
            connector_id TEXT PRIMARY KEY,
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            config_version TEXT NOT NULL,
            supplier_class TEXT NOT NULL,
            format_type TEXT NOT NULL,
            config_json TEXT NOT NULL,
            config_sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS pipeline_runs (
            run_id TEXT PRIMARY KEY,
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            connector_id TEXT NOT NULL REFERENCES connectors(connector_id),
            config_version TEXT NOT NULL,
            input_sha256 TEXT NOT NULL,
            input_filename TEXT NOT NULL,
            input_bytes INTEGER NOT NULL,
            selected_sheet TEXT,
            status TEXT NOT NULL,
            verdict TEXT,
            gate1_critical INTEGER NOT NULL DEFAULT 0,
            gate1_warnings INTEGER NOT NULL DEFAULT 0,
            gate2_critical INTEGER NOT NULL DEFAULT 0,
            gate2_warnings INTEGER NOT NULL DEFAULT 0,
            fitment_coverage_pct REAL,
            spc_anomaly_count INTEGER NOT NULL DEFAULT 0,
            llm_calls INTEGER NOT NULL DEFAULT 0,
            mapping_memory_hits INTEGER NOT NULL DEFAULT 0,
            mapping_total_headers INTEGER NOT NULL DEFAULT 0,
            actor TEXT NOT NULL DEFAULT 'system',
            started_at TEXT NOT NULL,
            finished_at TEXT,
            receipt_sha256 TEXT
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS stage_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
            seq_num INTEGER NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            clock_owner TEXT NOT NULL,
            wait_seconds REAL NOT NULL DEFAULT 0.0,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(run_id, seq_num)
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS gate_findings (
            finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
            gate TEXT NOT NULL,
            check_id TEXT NOT NULL,
            severity TEXT NOT NULL,
            line_number INTEGER NOT NULL DEFAULT 0,
            column_name TEXT,
            sku TEXT,
            message TEXT NOT NULL,
            is_spc_anomaly INTEGER NOT NULL DEFAULT 0,
            total_failure_count INTEGER NOT NULL DEFAULT 1,
            is_capped INTEGER NOT NULL DEFAULT 0,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS mapping_memory (
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            header_norm TEXT NOT NULL,
            canonical_field TEXT NOT NULL,
            transform_name TEXT,
            confidence REAL NOT NULL DEFAULT 1.0,
            approved_by TEXT NOT NULL,
            hit_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (supplier_id, header_norm)
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS staged_skus (
            sku_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES pipeline_runs(run_id),
            supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
            brand_norm TEXT NOT NULL,
            part_number_norm TEXT NOT NULL,
            sku TEXT NOT NULL,
            qoh INTEGER NOT NULL DEFAULT 0,
            atp INTEGER NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0.0,
            core_charge REAL NOT NULL DEFAULT 0.0,
            has_fitment INTEGER NOT NULL DEFAULT 0,
            supersession TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}'
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS publish_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            supplier_id TEXT NOT NULL,
            action TEXT NOT NULL,
            status TEXT NOT NULL,
            idempotency_key TEXT UNIQUE,
            parent_snapshot_id TEXT REFERENCES publish_snapshots(snapshot_id),
            config_version TEXT NOT NULL,
            input_sha256 TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            receipt_sha256 TEXT,
            sku_count INTEGER NOT NULL,
            gate1_verdict TEXT NOT NULL,
            gate2_verdict TEXT NOT NULL,
            approved_by TEXT,
            artifact_path TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        ) STRICT;
        """,
        """
        CREATE TABLE IF NOT EXISTS ops_metadata (
            meta_key TEXT PRIMARY KEY,
            meta_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        ) STRICT;
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_staged_skus_brand_part
        ON staged_skus(supplier_id, brand_norm, part_number_norm, run_id, atp, unit_price);
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_gate_findings_run_gate
        ON gate_findings(run_id, gate, check_id, line_number, finding_id);
        """,
    )
    for stmt in stmts:
        conn.execute(stmt)


MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migrate_v1,
}


def migrate_db(conn: sqlite3.Connection) -> int:
    """Apply idempotent PRAGMA user_version migrations and return current version."""
    row = conn.execute("PRAGMA user_version;").fetchone()
    current = int(row[0]) if row is not None else 0

    for version in sorted(MIGRATIONS):
        if version > current:
            def _apply(ver: int = version) -> None:
                MIGRATIONS[ver](conn)
                conn.execute(f"PRAGMA user_version = {int(ver)};")

            _run_in_write_tx(conn, _apply)
            current = version

    return current


def ensure_ops_metadata_table(conn: sqlite3.Connection) -> None:
    """Idempotently ensure the STRICT ops_metadata table exists under schema v1."""

    def _op() -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ops_metadata (
                meta_key TEXT PRIMARY KEY,
                meta_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            ) STRICT;
            """
        )

    _run_in_write_tx(conn, _op)


def set_ops_metadata(
    conn: sqlite3.Connection,
    meta_key: str,
    payload: Mapping[str, Any],
    *,
    now_iso: str | None = None,
) -> None:
    """Persist a structured JSON metadata value in SQLite ops_metadata."""
    key = meta_key.strip()
    if not key:
        raise StoreValidationError("meta_key must not be empty.")
    ensure_ops_metadata_table(conn)
    ts = _utc_now_iso(now_iso)
    meta_json = json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def _op() -> None:
        conn.execute(
            """
            INSERT INTO ops_metadata (meta_key, meta_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(meta_key) DO UPDATE SET
                meta_json = excluded.meta_json,
                updated_at = excluded.updated_at;
            """,
            (key, meta_json, ts),
        )

    _run_in_write_tx(conn, _op)


def get_ops_metadata(conn: sqlite3.Connection, meta_key: str) -> dict[str, Any] | None:
    """Read a structured JSON metadata value from SQLite ops_metadata, if present."""
    try:
        row = conn.execute(
            "SELECT meta_json FROM ops_metadata WHERE meta_key = ? LIMIT 1;",
            (meta_key,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        parsed = json.loads(str(row["meta_json"]))
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def record_gc_sweep(
    conn: sqlite3.Connection,
    sweep_summary: Mapping[str, Any],
    *,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Record a concise gc_sweep audit event in SQLite ops_metadata."""
    ts = _utc_now_iso(now_iso)
    event: dict[str, Any] = {
        "event": "gc_sweep",
        "timestamp": ts,
        "keep_last": int(sweep_summary.get("keep_last", 5)),
        "retention_hours": sweep_summary.get("retention_hours"),
        "dry_run": bool(sweep_summary.get("dry_run", False)),
        "staging_removed": len(sweep_summary.get("removed_runs", [])),
        "staging_kept": len(sweep_summary.get("kept_runs", [])),
        "quarantine_deleted_count": int(sweep_summary.get("quarantine_deleted_count", 0)),
        "quarantine_reclaimed_bytes": int(sweep_summary.get("quarantine_reclaimed_bytes", 0)),
        "quarantine_kept_count": int(sweep_summary.get("quarantine_kept_count", 0)),
        "bytes_reclaimed": int(sweep_summary.get("bytes_reclaimed", 0)),
    }
    set_ops_metadata(conn, "last_gc_sweep", event, now_iso=ts)
    return event


def get_last_gc_sweep(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the most recent gc_sweep audit event from SQLite metadata."""
    return get_ops_metadata(conn, "last_gc_sweep")


def record_watch_sweep(
    conn: sqlite3.Connection,
    *,
    processed_delta: int = 0,
    escalations_delta: int = 0,
    recent_events: Sequence[Mapping[str, Any]] = (),
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Atomically increment and persist autonomous watcher run stats in SQLite metadata."""
    ensure_ops_metadata_table(conn)
    ts = _utc_now_iso(now_iso)

    def _op() -> dict[str, Any]:
        row = conn.execute(
            "SELECT meta_json FROM ops_metadata WHERE meta_key = 'watch_stats' LIMIT 1;"
        ).fetchone()
        existing: dict[str, Any] = {}
        if row is not None:
            try:
                parsed = json.loads(str(row["meta_json"]))
                if isinstance(parsed, dict):
                    existing = parsed
            except json.JSONDecodeError:
                existing = {}

        prev_processed = int(existing.get("watch_processed_total", 0))
        prev_escalations = int(existing.get("watch_escalations_total", 0))
        prev_recent = list(existing.get("recent_events") or [])
        combined_recent = [dict(ev) for ev in recent_events] + prev_recent
        updated: dict[str, Any] = {
            "last_watch_sweep_at": ts,
            "watch_processed_total": prev_processed + int(processed_delta),
            "watch_escalations_total": prev_escalations + int(escalations_delta),
            "recent_events": combined_recent[:20],
        }
        meta_json = json.dumps(updated, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO ops_metadata (meta_key, meta_json, updated_at)
            VALUES ('watch_stats', ?, ?)
            ON CONFLICT(meta_key) DO UPDATE SET
                meta_json = excluded.meta_json,
                updated_at = excluded.updated_at;
            """,
            (meta_json, ts),
        )
        return updated

    return dict(_run_in_write_tx(conn, _op))


def get_watch_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return persisted autonomous watcher telemetry from SQLite metadata."""
    stored = get_ops_metadata(conn, "watch_stats") or {}
    return {
        "last_watch_sweep_at": stored.get("last_watch_sweep_at"),
        "watch_processed_total": int(stored.get("watch_processed_total", 0)),
        "watch_escalations_total": int(stored.get("watch_escalations_total", 0)),
        "recent_events": list(stored.get("recent_events") or []),
    }


def get_quarantine_disk_usage(data_dir: Path | str) -> dict[str, int]:
    """Return live count and total byte size of quarantine *_rejected_rows.csv files."""
    resolved = resolve_data_dir(data_dir)
    q_dir = resolved / "quarantine"
    files_count = 0
    bytes_total = 0
    if q_dir.exists() and q_dir.is_dir():
        for item in sorted(q_dir.iterdir(), key=lambda p: p.name):
            if item.is_file() and item.name.endswith("_rejected_rows.csv"):
                files_count += 1
                try:
                    bytes_total += item.stat().st_size
                except OSError:
                    pass
    return {
        "quarantine_files_count": files_count,
        "quarantine_bytes_total": bytes_total,
    }


def init_store(data_dir: Path | str | None = None) -> tuple[Path, sqlite3.Connection]:
    """Initialize DATA_DIR directories, open onboard.db, and run migrations."""
    resolved = resolve_data_dir(data_dir)
    (resolved / "uploads" / ".tmp").mkdir(parents=True, exist_ok=True)
    (resolved / "staging").mkdir(parents=True, exist_ok=True)
    (resolved / "published").mkdir(parents=True, exist_ok=True)
    (resolved / "quarantine").mkdir(parents=True, exist_ok=True)

    conn = connect_db(resolved / "onboard.db")
    migrate_db(conn)
    ensure_ops_metadata_table(conn)
    return resolved, conn


def get_blob_path(data_dir: Path | str, sha256: str) -> Path:
    """Return the content-addressed blob path for a SHA-256 hex digest."""
    digest = sha256.strip().lower()
    if len(digest) < 4 or any(ch not in "0123456789abcdef" for ch in digest):
        raise StoreValidationError(f"Invalid SHA-256 digest: {sha256!r}")
    resolved = resolve_data_dir(data_dir)
    return resolved / "uploads" / digest[:2] / f"{digest}.blob"


def store_blob_stream(
    stream: BinaryIO,
    data_dir: Path | str,
    *,
    max_bytes: int | None = None,
    chunk_size: int = CHUNK_SIZE,
) -> BlobRecord:
    """Stream raw bytes in 64 KB chunks, hash SHA-256, enforce cap, and deduplicate."""
    if chunk_size <= 0:
        raise StoreValidationError("chunk_size must be positive.")

    resolved = resolve_data_dir(data_dir)
    if max_bytes is None:
        raw_mb = os.environ.get("ONBOARD_MAX_UPLOAD_MB", str(DEFAULT_MAX_UPLOAD_MB)).strip()
        try:
            max_mb = int(raw_mb)
        except ValueError as exc:
            raise StoreValidationError(f"Invalid ONBOARD_MAX_UPLOAD_MB: {raw_mb!r}") from exc
        max_bytes = max_mb * 1024 * 1024

    if max_bytes < 0:
        raise StoreValidationError("max_bytes must be non-negative.")

    tmp_dir = resolved / "uploads" / ".tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"upload-{uuid.uuid4().hex}.tmp"

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with open(tmp_path, "wb") as out_f:
            while True:
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise UploadSizeLimitError(
                        f"Upload size {total_bytes} exceeds limit of {max_bytes} bytes."
                    )
                hasher.update(chunk)
                out_f.write(chunk)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    digest = hasher.hexdigest()
    dest_path = get_blob_path(resolved, digest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if dest_path.exists():
        tmp_path.unlink(missing_ok=True)
        return BlobRecord(
            sha256=digest,
            byte_size=total_bytes,
            path=dest_path,
            deduplicated=True,
        )

    os.replace(tmp_path, dest_path)
    return BlobRecord(
        sha256=digest,
        byte_size=total_bytes,
        path=dest_path,
        deduplicated=False,
    )


def store_blob_file(
    source_path: Path | str,
    data_dir: Path | str,
    *,
    max_bytes: int | None = None,
) -> BlobRecord:
    """Stream an existing file into content-addressed blob storage."""
    with open(Path(source_path), "rb") as src:
        return store_blob_stream(src, data_dir, max_bytes=max_bytes)


def upsert_supplier(
    conn: sqlite3.Connection,
    supplier_id: str,
    name: str,
    supplier_class: str,
    *,
    status: str = "active",
    reliability_score: float = 1.0,
    now_iso: str | None = None,
) -> None:
    """Insert or update a supplier record."""
    if not supplier_id.strip():
        raise StoreValidationError("supplier_id must not be empty.")
    ts = _utc_now_iso(now_iso)

    def _op() -> None:
        conn.execute(
            """
            INSERT INTO suppliers (
                supplier_id, name, supplier_class, status, reliability_score,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(supplier_id) DO UPDATE SET
                name = excluded.name,
                supplier_class = excluded.supplier_class,
                status = excluded.status,
                reliability_score = excluded.reliability_score,
                updated_at = excluded.updated_at;
            """,
            (supplier_id, name, supplier_class, status, float(reliability_score), ts, ts),
        )

    _run_in_write_tx(conn, _op)


def upsert_connector(
    conn: sqlite3.Connection,
    connector_id: str,
    supplier_id: str,
    config_version: str,
    supplier_class: str,
    format_type: str,
    config_dict: Mapping[str, Any],
    *,
    now_iso: str | None = None,
) -> str:
    """Insert or update a declarative connector and return its canonical config_sha256."""
    if not connector_id.strip():
        raise StoreValidationError("connector_id must not be empty.")
    ts = _utc_now_iso(now_iso)
    config_json = json.dumps(dict(config_dict), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    config_sha256 = hashlib.sha256(config_json.encode("utf-8")).hexdigest()

    def _op() -> None:
        conn.execute(
            """
            INSERT INTO connectors (
                connector_id, supplier_id, config_version, supplier_class,
                format_type, config_json, config_sha256, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(connector_id) DO UPDATE SET
                supplier_id = excluded.supplier_id,
                config_version = excluded.config_version,
                supplier_class = excluded.supplier_class,
                format_type = excluded.format_type,
                config_json = excluded.config_json,
                config_sha256 = excluded.config_sha256,
                updated_at = excluded.updated_at;
            """,
            (
                connector_id,
                supplier_id,
                config_version,
                supplier_class,
                format_type,
                config_json,
                config_sha256,
                ts,
                ts,
            ),
        )

    _run_in_write_tx(conn, _op)
    return config_sha256


def create_pipeline_run(
    conn: sqlite3.Connection,
    run_id: str,
    supplier_id: str,
    connector_id: str,
    config_version: str,
    input_sha256: str,
    input_filename: str,
    input_bytes: int,
    *,
    selected_sheet: str | None = None,
    status: str = "RUNNING",
    verdict: str | None = None,
    actor: str = "system",
    now_iso: str | None = None,
) -> None:
    """Insert a new pipeline_runs row."""
    if not run_id.strip():
        raise StoreValidationError("run_id must not be empty.")
    ts = _utc_now_iso(now_iso)

    def _op() -> None:
        conn.execute(
            """
            INSERT INTO pipeline_runs (
                run_id, supplier_id, connector_id, config_version,
                input_sha256, input_filename, input_bytes, selected_sheet,
                status, verdict, actor, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                run_id,
                supplier_id,
                connector_id,
                config_version,
                input_sha256,
                input_filename,
                int(input_bytes),
                selected_sheet,
                status,
                verdict,
                actor,
                ts,
            ),
        )

    _run_in_write_tx(conn, _op)


def update_pipeline_run_verdict(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    status: str,
    verdict: str | None,
    gate1_critical: int = 0,
    gate1_warnings: int = 0,
    gate2_critical: int = 0,
    gate2_warnings: int = 0,
    fitment_coverage_pct: float | None = None,
    spc_anomaly_count: int = 0,
    llm_calls: int = 0,
    mapping_memory_hits: int = 0,
    mapping_total_headers: int = 0,
    finished_at: str | None = None,
    receipt_sha256: str | None = None,
) -> None:
    """Update verdict, gate counts, and telemetry counters for an existing run."""
    def _op() -> None:
        cur = conn.execute(
            """
            UPDATE pipeline_runs SET
                status = ?,
                verdict = ?,
                gate1_critical = ?,
                gate1_warnings = ?,
                gate2_critical = ?,
                gate2_warnings = ?,
                fitment_coverage_pct = ?,
                spc_anomaly_count = ?,
                llm_calls = ?,
                mapping_memory_hits = ?,
                mapping_total_headers = ?,
                finished_at = ?,
                receipt_sha256 = ?
            WHERE run_id = ?;
            """,
            (
                status,
                verdict,
                int(gate1_critical),
                int(gate1_warnings),
                int(gate2_critical),
                int(gate2_warnings),
                fitment_coverage_pct,
                int(spc_anomaly_count),
                int(llm_calls),
                int(mapping_memory_hits),
                int(mapping_total_headers),
                finished_at,
                receipt_sha256,
                run_id,
            ),
        )
        if cur.rowcount == 0:
            raise StoreValidationError(f"Unknown pipeline run_id: {run_id!r}")

    _run_in_write_tx(conn, _op)


def append_stage_event(
    conn: sqlite3.Connection,
    run_id: str,
    stage: str,
    status: str,
    *,
    clock_owner: str = "system",
    wait_seconds: float = 0.0,
    payload: dict[str, Any] | None = None,
    now_iso: str | None = None,
) -> int:
    """Atomically allocate monotonic seq_num per run_id and append a stage event."""
    if clock_owner not in VALID_CLOCK_OWNERS:
        raise StoreValidationError(
            f"Invalid clock_owner {clock_owner!r}; must be one of {VALID_CLOCK_OWNERS}."
        )
    ts = _utc_now_iso(now_iso)
    payload_json = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def _op() -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq_num), 0) + 1 AS next_seq FROM stage_events WHERE run_id = ?;",
            (run_id,),
        ).fetchone()
        seq_num = int(row["next_seq"])
        conn.execute(
            """
            INSERT INTO stage_events (
                run_id, seq_num, stage, status, clock_owner,
                wait_seconds, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (run_id, seq_num, stage, status, clock_owner, float(wait_seconds), payload_json, ts),
        )
        return seq_num

    return int(_run_in_write_tx(conn, _op))


def list_stage_events(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Return stage events for a run ordered strictly by seq_num ASC."""
    rows = conn.execute(
        """
        SELECT event_id, run_id, seq_num, stage, status, clock_owner,
               wait_seconds, payload_json, created_at
        FROM stage_events
        WHERE run_id = ?
        ORDER BY seq_num ASC;
        """,
        (run_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(row["payload_json"])
        result.append(item)
    return result


def record_gate_findings(
    conn: sqlite3.Connection,
    run_id: str,
    gate: str,
    findings: Sequence[Mapping[str, Any]],
    *,
    max_samples_per_check: int = MAX_FINDING_SAMPLES_PER_CHECK,
    now_iso: str | None = None,
) -> dict[str, dict[str, int | bool]]:
    """Batch-insert capped gate findings in a single transaction per gate."""
    if max_samples_per_check < 0:
        raise StoreValidationError("max_samples_per_check must be non-negative.")
    ts = _utc_now_iso(now_iso)

    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for item in findings:
        check_id = str(item.get("check_id", "")).strip()
        if not check_id:
            raise StoreValidationError("Each finding must include a non-empty check_id.")
        grouped.setdefault(check_id, []).append(item)

    summary: dict[str, dict[str, int | bool]] = {}
    params: list[tuple[Any, ...]] = []
    for check_id, items in grouped.items():
        total_count = len(items)
        is_capped = total_count > max_samples_per_check
        samples = items[:max_samples_per_check]
        summary[check_id] = {
            "stored": len(samples),
            "total_failure_count": total_count,
            "is_capped": is_capped,
        }
        for item in samples:
            details_obj = item.get("details")
            if isinstance(details_obj, Mapping):
                details_json = json.dumps(
                    dict(details_obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
            elif isinstance(item.get("details_json"), str):
                details_json = str(item["details_json"])
            else:
                details_json = "{}"
            params.append(
                (
                    run_id,
                    gate,
                    check_id,
                    str(item.get("severity", "warning")),
                    int(item.get("line_number", 0) or 0),
                    item.get("column_name"),
                    item.get("sku"),
                    str(item.get("message", "")),
                    1 if item.get("is_spc_anomaly") else 0,
                    total_count,
                    1 if is_capped else 0,
                    details_json,
                    str(item.get("created_at") or ts),
                )
            )

    def _op() -> None:
        if params:
            conn.executemany(
                """
                INSERT INTO gate_findings (
                    run_id, gate, check_id, severity, line_number,
                    column_name, sku, message, is_spc_anomaly,
                    total_failure_count, is_capped, details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                params,
            )

    _run_in_write_tx(conn, _op)
    return summary


def list_gate_findings(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    gate: str | None = None,
) -> list[dict[str, Any]]:
    """Return gate findings in deterministic order."""
    if gate is None:
        rows = conn.execute(
            """
            SELECT finding_id, run_id, gate, check_id, severity, line_number,
                   column_name, sku, message, is_spc_anomaly,
                   total_failure_count, is_capped, details_json, created_at
            FROM gate_findings
            WHERE run_id = ?
            ORDER BY gate ASC, check_id ASC, line_number ASC, finding_id ASC;
            """,
            (run_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT finding_id, run_id, gate, check_id, severity, line_number,
                   column_name, sku, message, is_spc_anomaly,
                   total_failure_count, is_capped, details_json, created_at
            FROM gate_findings
            WHERE run_id = ? AND gate = ?
            ORDER BY gate ASC, check_id ASC, line_number ASC, finding_id ASC;
            """,
            (run_id, gate),
        ).fetchall()

    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(row["details_json"])
        result.append(item)
    return result


def insert_staged_skus(
    conn: sqlite3.Connection,
    run_id: str,
    supplier_id: str,
    rows: Sequence[Mapping[str, Any]],
) -> int:
    """Batch-insert normalized staged SKUs in a single transaction."""
    params: list[tuple[Any, ...]] = []
    for row in rows:
        payload_obj = row.get("payload")
        if isinstance(payload_obj, Mapping):
            payload_json = json.dumps(
                dict(payload_obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
        elif isinstance(row.get("payload_json"), str):
            payload_json = str(row["payload_json"])
        else:
            payload_json = "{}"
        params.append(
            (
                run_id,
                supplier_id,
                str(row.get("brand_norm", "")),
                str(row.get("part_number_norm", "")),
                str(row.get("sku", "")),
                int(row.get("qoh", 0) or 0),
                int(row.get("atp", 0) or 0),
                float(row.get("unit_price", 0.0) or 0.0),
                float(row.get("core_charge", 0.0) or 0.0),
                1 if row.get("has_fitment") else 0,
                row.get("supersession"),
                payload_json,
            )
        )

    def _op() -> int:
        if params:
            conn.executemany(
                """
                INSERT INTO staged_skus (
                    run_id, supplier_id, brand_norm, part_number_norm, sku,
                    qoh, atp, unit_price, core_charge, has_fitment,
                    supersession, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                params,
            )
        return len(params)

    return int(_run_in_write_tx(conn, _op))


def lookup_staged_sku(
    conn: sqlite3.Connection,
    supplier_id: str,
    brand_norm: str,
    part_number_norm: str,
) -> list[dict[str, Any]]:
    """Lookup staged SKUs using the covering Brand+Part-Number index."""
    rows = conn.execute(
        """
        SELECT sku_row_id, run_id, supplier_id, brand_norm, part_number_norm, sku,
               qoh, atp, unit_price, core_charge, has_fitment, supersession, payload_json
        FROM staged_skus
        WHERE supplier_id = ? AND brand_norm = ? AND part_number_norm = ?
        ORDER BY sku_row_id ASC;
        """,
        (supplier_id, brand_norm, part_number_norm),
    ).fetchall()
    return [dict(row) for row in rows]


def upsert_mapping_memory(
    conn: sqlite3.Connection,
    supplier_id: str,
    header_norm: str,
    canonical_field: str,
    *,
    approved_by: str,
    transform_name: str | None = None,
    confidence: float = 1.0,
    now_iso: str | None = None,
) -> None:
    """Persist an approved header-to-canonical mapping into mapping_memory."""
    if not approved_by.strip():
        raise StoreValidationError("approved_by must not be empty.")
    ts = _utc_now_iso(now_iso)

    def _op() -> None:
        conn.execute(
            """
            INSERT INTO mapping_memory (
                supplier_id, header_norm, canonical_field, transform_name,
                confidence, approved_by, hit_count, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            ON CONFLICT(supplier_id, header_norm) DO UPDATE SET
                canonical_field = excluded.canonical_field,
                transform_name = excluded.transform_name,
                confidence = excluded.confidence,
                approved_by = excluded.approved_by,
                updated_at = excluded.updated_at;
            """,
            (
                supplier_id,
                header_norm,
                canonical_field,
                transform_name,
                float(confidence),
                approved_by,
                ts,
                ts,
            ),
        )

    _run_in_write_tx(conn, _op)


def lookup_mapping_memory(
    conn: sqlite3.Connection,
    supplier_id: str,
    header_norm: str,
) -> dict[str, Any] | None:
    """Lookup a learned header mapping and atomically increment hit_count when found."""
    ts = _utc_now_iso()

    def _op() -> dict[str, Any] | None:
        row = conn.execute(
            """
            SELECT supplier_id, header_norm, canonical_field, transform_name,
                   confidence, approved_by, hit_count, created_at, updated_at
            FROM mapping_memory
            WHERE supplier_id = ? AND header_norm = ?
            ORDER BY header_norm ASC;
            """,
            (supplier_id, header_norm),
        ).fetchone()
        if row is None:
            return None
        new_hits = int(row["hit_count"]) + 1
        conn.execute(
            """
            UPDATE mapping_memory
            SET hit_count = ?, updated_at = ?
            WHERE supplier_id = ? AND header_norm = ?;
            """,
            (new_hits, ts, supplier_id, header_norm),
        )
        result = dict(row)
        result["hit_count"] = new_hits
        result["updated_at"] = ts
        return result

    return _run_in_write_tx(conn, _op)


def checkpoint_wal(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Run PRAGMA wal_checkpoint(TRUNCATE) and return (busy, log, checkpointed)."""
    row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
    if row is None:
        return (0, 0, 0)
    return (int(row[0]), int(row[1]), int(row[2]))


def _dir_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


PROTECTED_GC_RUN_STATUSES: frozenset[str] = frozenset(
    {"ACTIVE", "RUNNING", "AWAITING_MAPPING_CONFIRMATION", "HELD"}
)
PROTECTED_STAGING_ACTIVE_STATUSES: frozenset[str] = frozenset(
    {"ACTIVE", "RUNNING", "AWAITING_MAPPING_CONFIRMATION"}
)


def _load_gc_protected_runs(
    conn: sqlite3.Connection,
    *,
    keep_last: int,
) -> tuple[set[str], set[str], set[str]]:
    """Return (active_run_ids, active_or_held_run_ids, recent_keep_window_run_ids)."""
    active_ids: set[str] = set()
    active_or_held_ids: set[str] = set()
    recent_ids: set[str] = set()
    try:
        status_rows = conn.execute(
            """
            SELECT run_id, UPPER(status) AS st
            FROM pipeline_runs
            WHERE UPPER(status) IN ('ACTIVE', 'RUNNING', 'AWAITING_MAPPING_CONFIRMATION', 'HELD');
            """
        ).fetchall()
        for r in status_rows:
            rid = str(r["run_id"] or "")
            if not rid:
                continue
            active_or_held_ids.add(rid)
            if str(r["st"]) in PROTECTED_STAGING_ACTIVE_STATUSES:
                active_ids.add(rid)

        if keep_last > 0:
            recent_rows = conn.execute(
                """
                SELECT run_id
                FROM pipeline_runs
                ORDER BY started_at DESC, run_id DESC
                LIMIT ?;
                """,
                (int(keep_last),),
            ).fetchall()
            recent_ids = {str(r["run_id"]) for r in recent_rows if r["run_id"]}
    except sqlite3.OperationalError:
        pass
    return active_ids, active_or_held_ids, recent_ids


def _staging_dir_matches_run_ids(dir_name: str, run_ids: set[str]) -> bool:
    if not run_ids:
        return False
    if dir_name in run_ids:
        return True
    for rid in run_ids:
        if dir_name.startswith(f"snap-{rid}-") or dir_name.startswith(f"{rid}-"):
            return True
    return False


def gc_staging(
    data_dir: Path | str,
    *,
    keep_last: int = 5,
    retention_hours: float | None = None,
    dry_run: bool = False,
    now_ts: float | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Prune expired staging dirs and quarantine CSVs while protecting active/recent runs."""
    if keep_last < 0:
        raise StoreValidationError("keep_last must be non-negative.")
    if retention_hours is not None and float(retention_hours) < 0.0:
        raise StoreValidationError("retention_hours must be non-negative.")

    resolved = resolve_data_dir(data_dir)
    staging_dir = resolved / "staging"
    quarantine_dir = resolved / "quarantine"
    tmp_dir = resolved / "uploads" / ".tmp"

    effective_now = float(now_ts) if now_ts is not None else time.time()
    cutoff_ts: float | None = (
        effective_now - float(retention_hours) * 3600.0
        if retention_hours is not None
        else None
    )

    db_path = resolved / "onboard.db"
    active_run_ids: set[str] = set()
    protected_status_ids: set[str] = set()
    recent_db_run_ids: set[str] = set()
    if db_path.exists():
        conn_ro = connect_db(db_path)
        try:
            active_run_ids, protected_status_ids, recent_db_run_ids = _load_gc_protected_runs(
                conn_ro, keep_last=keep_last
            )
        finally:
            conn_ro.close()

    kept_runs: list[str] = []
    removed_runs: list[str] = []
    removed_tmp_files = 0
    bytes_reclaimed = 0

    if staging_dir.exists():
        subdirs = [p for p in staging_dir.iterdir() if p.is_dir()]
        subdirs.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
        for idx, subdir in enumerate(subdirs):
            is_active = _staging_dir_matches_run_ids(subdir.name, active_run_ids)
            if is_active or idx < keep_last:
                kept_runs.append(subdir.name)
                continue

            if cutoff_ts is not None:
                try:
                    mtime = subdir.stat().st_mtime
                except OSError:
                    mtime = effective_now
                if mtime >= cutoff_ts:
                    kept_runs.append(subdir.name)
                    continue

            bytes_reclaimed += _dir_size(subdir)
            if not dry_run:
                shutil.rmtree(subdir)
            removed_runs.append(subdir.name)

    quarantine_kept_files: list[str] = []
    quarantine_deleted_files: list[str] = []
    quarantine_reclaimed_bytes = 0

    if quarantine_dir.exists() and quarantine_dir.is_dir():
        q_files = [
            p
            for p in quarantine_dir.iterdir()
            if p.is_file() and p.name.endswith("_rejected_rows.csv")
        ]
        q_files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
        q_non_status_idx = 0
        suffix = "_rejected_rows.csv"
        for q_file in q_files:
            run_id = q_file.name[: -len(suffix)]
            if run_id in protected_status_ids:
                quarantine_kept_files.append(q_file.name)
                continue

            in_keep_window = (run_id in recent_db_run_ids) or (q_non_status_idx < keep_last)
            q_non_status_idx += 1
            if in_keep_window:
                quarantine_kept_files.append(q_file.name)
                continue

            if cutoff_ts is not None:
                try:
                    mtime = q_file.stat().st_mtime
                except OSError:
                    mtime = effective_now
                if mtime >= cutoff_ts:
                    quarantine_kept_files.append(q_file.name)
                    continue

            try:
                fsize = q_file.stat().st_size
            except OSError:
                fsize = 0
            quarantine_reclaimed_bytes += fsize
            bytes_reclaimed += fsize
            if not dry_run:
                q_file.unlink(missing_ok=True)
            quarantine_deleted_files.append(q_file.name)

    if tmp_dir.exists():
        for item in sorted(tmp_dir.iterdir(), key=lambda p: p.name):
            if item.is_file():
                try:
                    bytes_reclaimed += item.stat().st_size
                except OSError:
                    pass
                if not dry_run:
                    item.unlink(missing_ok=True)
                removed_tmp_files += 1
            elif item.is_dir():
                bytes_reclaimed += _dir_size(item)
                if not dry_run:
                    shutil.rmtree(item)
                removed_tmp_files += 1

    summary: dict[str, Any] = {
        "keep_last": keep_last,
        "retention_hours": float(retention_hours) if retention_hours is not None else None,
        "dry_run": bool(dry_run),
        "kept_runs": kept_runs,
        "removed_runs": removed_runs,
        "removed_tmp_files": removed_tmp_files,
        "quarantine_deleted_count": len(quarantine_deleted_files),
        "quarantine_reclaimed_bytes": quarantine_reclaimed_bytes,
        "quarantine_kept_count": len(quarantine_kept_files),
        "quarantine_deleted_files": quarantine_deleted_files,
        "quarantine_kept_files": quarantine_kept_files,
        "bytes_reclaimed": bytes_reclaimed,
        "wal_checkpoint": None,
        "gc_sweep": None,
    }

    if db_path.exists():
        conn = connect_db(db_path)
        try:
            if not dry_run:
                summary["gc_sweep"] = record_gc_sweep(conn, summary, now_iso=now_iso)
                summary["wal_checkpoint"] = checkpoint_wal(conn)
        finally:
            conn.close()

    return summary
