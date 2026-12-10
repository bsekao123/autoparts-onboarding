# ADR-001: Single OLTP & Analytics SQLite `STRICT` WAL Storage Engine

- **Status:** Accepted (Milestone M1)
- **Deciders:** AutoParts.com Onboarding Engineering (FDE Orchestrator)
- **Commercial Outcome (`[A]` Altitude):** Prevent silent type coercion, duplicate SKU writes, and database lock failures during concurrent supplier feed ingestion so live AutoParts.com catalogue data remains trustworthy, fast to query, and auditable.
- **Related Contracts:** [PLAN.md](../../PLAN.md), [AGENTS.md](../../AGENTS.md), `onboard.store.db`

---

## Context

Supplier onboarding requires both transactional state tracking (`suppliers`, `connectors`, `pipeline_runs`, `stage_events`, `publish_snapshots`) and analytical lookups across normalized SKUs, gate findings, and header mapping memory (`staged_skus`, `gate_findings`, `mapping_memory`). Splitting OLTP and analytics across two database engines (e.g., SQLite + DuckDB) introduces synchronization drift, dual SQL dialects, and external wheel dependencies. Conversely, naive SQLite usage risks silent dynamic typing ("123abc" stored in an `INTEGER` column), `database is locked` errors under concurrent SSE/CLI writers, sub-millisecond timestamp ties in event logs, and unbounded database bloat when a broken 100,000-row supplier feed fails every row.

## Decision

We standardize on **one** 100% Python stdlib `sqlite3` database (`DATA_DIR/onboard.db`) with the following invariants enforced in `onboard.store.db`:

1. **SQLite `STRICT` Mode on All 8 Core Tables:** Every table (`suppliers`, `connectors`, `pipeline_runs`, `stage_events`, `gate_findings`, `mapping_memory`, `staged_skus`, `publish_snapshots`) is declared with `STRICT` (requiring SQLite >= 3.37.0), explicit `PRIMARY KEY`s, and `FOREIGN KEY` constraints (`PRAGMA foreign_keys=ON;`).
2. **WAL Concurrency & Busy Timeout:** `connect_db()` configures `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout=5000;`, `PRAGMA synchronous=NORMAL;`, and `PRAGMA foreign_keys=ON;`. Multi-gate writes (`record_gate_findings`, `insert_staged_skus`) execute in a single transaction per gate rather than row-by-row inserts.
3. **Idempotent `PRAGMA user_version` Migrations:** `migrate_db()` inspects `PRAGMA user_version` and applies forward schema migrations atomically up to `SCHEMA_VERSION = 1`. Re-running `migrate_db()` is a safe no-op.
4. **Monotonic `seq_num` Event Ordering:** `append_stage_event()` allocates `seq_num` atomically per `run_id` inside a `BEGIN IMMEDIATE` transaction, eliminating sub-millisecond timestamp ties in SSE streams and audit logs.
5. **Covering Brand + Part-Number Index:** `staged_skus` maintains a composite covering index `idx_staged_skus_brand_part` on `(supplier_id, brand_norm, part_number_norm)` so `lookup_staged_sku()` resolves without full-table scans.
6. **500-Row Finding Cap + Exact Failure Count:** `record_gate_findings()` stores at most `500` sample rows per `(run_id, gate, check_id)` in `gate_findings` while persisting exact `total_failure_count` and `is_capped` metadata.
7. **WAL Hygiene & Retention:** `checkpoint_wal()` executes `PRAGMA wal_checkpoint(TRUNCATE)` after bulk runs, and `gc_staging(keep_last=5)` prunes stale staging directories and `.tmp` upload remnants.

## Consequences

- **Positive:** Zero external database dependencies (`100%` Python stdlib); deterministic query plans and event ordering; bounded `onboard.db` growth even on catastrophic 100% defect feeds; strict type rejection at the storage boundary.
- **Negative / Trade-offs:** Single-writer serialization at the SQLite file level requires `busy_timeout=5000` and short transactions; SQLite >= 3.37.0 is mandatory (verified by `python3 tasks.py doctor`).
- **Verification:** Enforced by `python3 tasks.py lint` (AST Rules 3 & 4) and `tests/test_store.py`.
