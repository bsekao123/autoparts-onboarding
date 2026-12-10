# Milestone M1 Execution Plan (`PLAN.md`)

**Milestone:** M1 — SQLite `STRICT` Store, Sink Contract & Hostile Probes  
**Contract:** Governed by [AGENTS.md](AGENTS.md) v2.7 & [SPEC.md](SPEC.md) v1.0  
**Order Enforced:** `PLAN.md -> SCHEMAS/CONTRACTS -> PARALLEL CODE/FIXTURES/TESTS -> INDEPENDENT VERIFIER`

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

* **`[A]` Altitude:** Eliminate silent catalogue corruption and feed-ingestion surprises across all 5 supplier classes (`A`–`E`) by locking declarative config-over-code schemas, a `STRICT` WAL persistence engine, idempotent rollbackable publishing, and hostile wire-physics probes before building the M2 pipeline stages.
* **`[S]` Speed:** Fan out 3 strictly disjoint Hydrogen (`medium`) workers in parallel once `PLAN.md`, `connector.schema.json`, and `ui/api-contract.json` are locked; use single-transaction batch writes and 64 KB chunked SHA-256 streaming.
* **`[D]` Depth:** Enforce SQLite `STRICT` DDL, `PRAGMA user_version` migrations, `busy_timeout=5000`, monotonic `seq_num` per `run_id`, covering `(supplier_id, brand_norm, part_number_norm)` indexes, 500-row finding caps with exact failure counts, and byte-offset-pinned hostile feed manifests.
* **`[R]` Range:** Bake Forensic Audit Receipts (`input_sha256` + `config_version` + hash-chained rollback snapshots), Two-Key publish safety, SPC anomaly badge schemas, One-Email Supplier Diagnostics, and plain-language `docs/explain/` analogies directly into the M1 contracts and database layer.

---

## 2. Disjoint Ownership Map (One Owner Per Path)

| Owner / Tier | Role | Owned Paths (Write Allowed) | Forbidden Paths |
| :--- | :--- | :--- | :--- |
| **Orchestrator** (`gemini-4-neon`, `high`) | Architect & Contract Lock | `PLAN.md`, `connector.schema.json`, `ui/api-contract.json`, `.fde/STATE.md`, `.fde/DELTA_LOG.jsonl` | `onboarding-pipeline/onboard/**`, `fixtures/**`, `tests/**`, `docs/**` |
| **Worker A** (`gemini-4-hydrogen`, `medium`) | Storage & Sink Engineer | `onboarding-pipeline/onboard/store/__init__.py`, `onboarding-pipeline/onboard/store/db.py`, `onboarding-pipeline/onboard/store/sink.py`, `onboarding-pipeline/onboard/__main__.py` | `fixtures/**`, `tests/**`, `docs/**`, `ui/**`, `tasks.py` |
| **Worker B** (`gemini-4-hydrogen`, `medium`) | Hostile Probes & Eval Engineer | `fixtures/hostile/**`, `fixtures/eval/**`, `fixtures/connectors/**` | `onboarding-pipeline/**`, `tests/**`, `docs/**`, `ui/**`, `tasks.py` |
| **Worker C** (`gemini-4-hydrogen`, `medium`) | ADRs & Test Suite Engineer | `docs/adr/**`, `docs/explain/**`, `tests/test_store.py`, `tests/test_sink.py`, `tests/test_hostile_and_contracts.py` | `onboarding-pipeline/**`, `fixtures/**`, `ui/**`, `tasks.py` |
| **Worker D** (`gemini-4-hydrogen`, `low`) | Read-Only Verifier & Adversary | *(Read-only — zero repo edits)* | All tracked repository files |

---

## 3. Locked Python API & Schema Contract (Worker A <-> Worker C Interface)

### 3.1 `onboard.store.db` (100% Python stdlib)
* Constants: `SCHEMA_VERSION = 1`, `DEFAULT_BUSY_TIMEOUT_MS = 5000`, `DEFAULT_MAX_UPLOAD_MB = 50`, `CHUNK_SIZE = 65536`, `MAX_FINDING_SAMPLES_PER_CHECK = 500`, `VALID_CLOCK_OWNERS = ("operator", "supplier", "system", "engineering", "approval")`.
* Exceptions: `UploadSizeLimitError(ValueError)`, `StoreValidationError(ValueError)`.
* Dataclasses: `BlobRecord(sha256: str, byte_size: int, path: Path, deduplicated: bool)`.
* Core Functions:
  * `resolve_data_dir(override: Path | str | None = None) -> Path`
  * `connect_db(db_path: Path | str, *, busy_timeout_ms: int = 5000) -> sqlite3.Connection`
    * Configures `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout={busy_timeout_ms};`, `PRAGMA foreign_keys=ON;`, `PRAGMA synchronous=NORMAL;`, `row_factory=sqlite3.Row`.
  * `migrate_db(conn: sqlite3.Connection) -> int` (idempotent `PRAGMA user_version` migrations; returns current version `SCHEMA_VERSION`).
  * `init_store(data_dir: Path | str | None = None) -> tuple[Path, sqlite3.Connection]` (ensures `uploads/`, `staging/`, `published/` dirs, opens & migrates `onboard.db`).
  * `store_blob_stream(stream: BinaryIO, data_dir: Path | str, *, max_bytes: int | None = None, chunk_size: int = 65536) -> BlobRecord`
  * `store_blob_file(source_path: Path | str, data_dir: Path | str, *, max_bytes: int | None = None) -> BlobRecord`
  * `get_blob_path(data_dir: Path | str, sha256: str) -> Path`
  * `append_stage_event(conn: sqlite3.Connection, run_id: str, stage: str, status: str, *, clock_owner: str = "system", wait_seconds: float = 0.0, payload: dict[str, Any] | None = None, now_iso: str | None = None) -> int` (allocates monotonic `seq_num` per `run_id` atomically via `BEGIN IMMEDIATE`; returns `seq_num`).
  * `list_stage_events(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]` (explicit `ORDER BY seq_num ASC`).
  * `record_gate_findings(conn: sqlite3.Connection, run_id: str, gate: str, findings: Sequence[Mapping[str, Any]], *, max_samples_per_check: int = 500, now_iso: str | None = None) -> dict[str, dict[str, int | bool]]` (single transaction per gate; caps stored rows at `max_samples_per_check` per `check_id` while storing exact `total_failure_count` and `is_capped` flag; returns per-check summary `{check_id: {"stored": int, "total_failure_count": int, "is_capped": bool}}`).
  * `insert_staged_skus(conn: sqlite3.Connection, run_id: str, supplier_id: str, rows: Sequence[Mapping[str, Any]]) -> int` (single transaction batch insert).
  * `lookup_staged_sku(conn: sqlite3.Connection, supplier_id: str, brand_norm: str, part_number_norm: str) -> list[dict[str, Any]]` (uses covering index `idx_staged_skus_brand_part`, explicit `ORDER BY sku_row_id ASC`).
  * `upsert_mapping_memory(conn: sqlite3.Connection, supplier_id: str, header_norm: str, canonical_field: str, *, approved_by: str, transform_name: str | None = None, confidence: float = 1.0, now_iso: str | None = None) -> None`
  * `lookup_mapping_memory(conn: sqlite3.Connection, supplier_id: str, header_norm: str) -> dict[str, Any] | None` (increments `hit_count` when found).
  * `checkpoint_wal(conn: sqlite3.Connection) -> tuple[int, int, int]` (`PRAGMA wal_checkpoint(TRUNCATE)`).
  * `gc_staging(data_dir: Path | str, *, keep_last: int = 5) -> dict[str, Any]` (prunes oldest staging dirs beyond `keep_last`, removes `.tmp` upload remnants, checkpoints WAL if `onboard.db` exists).

### 3.2 `onboard.store.sink` (100% Python stdlib)
* Exceptions: `SinkError(RuntimeError)`, `SinkGateError(SinkError)`, `SnapshotNotFoundError(SinkError)`.
* Frozen Dataclasses (each with deterministic `to_dict()`):
  * `NormalizedBatch(run_id: str, supplier_id: str, config_version: str, input_sha256: str, gate1_verdict: str, gate2_verdict: str, rows: tuple[dict[str, Any], ...], actor: str = "system", created_at: str | None = None)`
  * `StageReceipt(snapshot_id: str, run_id: str, supplier_id: str, sku_count: int, stage_path: str, payload_sha256: str, created_at: str)`
  * `PublishReceipt(snapshot_id: str, run_id: str, supplier_id: str, idempotency_key: str, status: str, sku_count: int, input_sha256: str, config_version: str, receipt_sha256: str, approved_by: str, published_path: str, created_at: str, idempotent_replay: bool = False)`
  * `RollbackReceipt(rollback_snapshot_id: str, target_snapshot_id: str, supplier_id: str, restored_sku_count: int, receipt_sha256: str, approved_by: str, created_at: str)`
* Abstract Interface: `SinkInterface(ABC)` with `stage(batch) -> StageReceipt`, `promote(snapshot_id, idempotency_key, *, approved_by) -> PublishReceipt`, `rollback(target_snapshot_id, *, approved_by) -> RollbackReceipt`.
* Concrete Implementation: `FileSink(data_dir: Path | str, conn: sqlite3.Connection | None = None, *, clock: Callable[[], str] | None = None)`.
  * Enforces Two-Key Safety on `promote()`: requires `approved_by` (non-empty, not `'system'`) and linked run/stage gate verdict in `('PASS', 'WARN_APPROVED')`; raises `SinkGateError` otherwise.
  * Guarantees idempotency on `promote()`: re-calling with the same `idempotency_key` returns the recorded `PublishReceipt(idempotent_replay=True)` with zero duplicate writes.
  * `rollback(target_snapshot_id, *, approved_by)`: restores immutable snapshot payload to `published/<supplier_id>/active.json` and records a hash-chained `ROLLBACK` snapshot row referencing `parent_snapshot_id=target_snapshot_id`.

### 3.3 `fixtures/hostile/` & `fixtures/eval/` Contract (Worker B <-> Worker C Interface)
* `fixtures/hostile/manifest.json`: JSON object with `schema_version`, `max_upload_bytes` (`52428800`), `oversize_probe` (exact spec for `52428801`-byte deterministic generator), and `fixtures` list (≥12 concrete files under `fixtures/hostile/`), each entry pinning:
  * `id`, `filename`, `category`, `byte_size`, `sha256`, `encoding`, `expected_behavior`, `pinned_offsets` (list of `{label, byte_offset, line_number, hex_or_snippet}`).
* `fixtures/hostile/make_oversize_probe.py`: stdlib helper exposing `write_oversize_probe(dest: Path, target_bytes: int = 52_428_801) -> tuple[Path, str, int]` to materialize the deterministic >50 MB bound fixture without bloating git history.
* `fixtures/eval/messy_headers_eval.json`: JSON object with `schema_version` and `cases` list (≥30 entries), each containing `case_id`, `supplier_class` (`A`–`E`), `raw_header`, `sample_values` (≤5 masked strings), `expected_canonical_field`, `expected_transform`, and `notes`.
* `fixtures/connectors/class-{a,b,c,d,e}.json`: 5 complete declarative connector examples validating against `connector.schema.json`.

---

## 4. Exit Verification Commands

1. `python3 tasks.py lint` (0 AST/schema violations across all Python files and `.fde/DELTA_LOG.jsonl`)
2. `python3 tasks.py doctor` (environment, SQLite `STRICT`, UTF-8 stdout, non-synced `DATA_DIR`)
3. `python3 tasks.py test` (all M1 `unittest` suites: SQLite `STRICT`, `user_version` migrations, concurrent writer lock test, 64 KB chunked SHA-256 + >50 MB bound test, 500-row finding cap, `onboard gc`, `FileSink` idempotency/two-key/rollback, hostile manifest offset integrity, ≥30 mapping eval cases, and `connector.schema.json` + `ui/api-contract.json` structural validation)
4. `PYTHONPATH=onboarding-pipeline python3 -m onboard gc --keep-last 5` (CLI GC integration exits `0`)
5. Independent Read-Only Verifier/Adversary audit (`gemini-4-hydrogen`, `low`) passes with 0 defects.
6. Clean git commit: `git add -A && git commit -m "feat(m1): sqlite strict store, sink contract, and hostile probes"`.
