# ADR-003: Idempotent Sink Interface, Two-Key Publish Safety & Snapshot Rollback

- **Status:** Accepted (Milestone M1)
- **Deciders:** AutoParts.com Onboarding Engineering (FDE Orchestrator)
- **Commercial Outcome (`[A]` Altitude):** Prevent broken, unapproved, or duplicate supplier catalogues from reaching live AutoParts.com search, and guarantee one-click deterministic recovery if a published feed causes downstream issues.
- **Related Contracts:** [PLAN.md](../../PLAN.md), [ui/api-contract.json](../../ui/api-contract.json), `onboard.store.sink`

---

## Context

Publishing a supplier catalogue to AutoParts.com is a high-stakes state transition. Automated gate checks alone are insufficient if an operator can accidentally double-click "Publish" (causing duplicate catalogue mutations), if an automated background job (`"system"`) can self-approve a `BLOCK`ed feed, or if a bad publish cannot be cleanly reverted to the exact prior state with a complete forensic audit trail.

## Decision

We lock all catalogue publishing behind `SinkInterface` (implemented for M1 by `FileSink` in `onboard.store.sink`) with four non-negotiable guarantees:

1. **Three-Phase Explicit Lifecycle (`stage` -> `promote` -> `rollback`):**
   - `stage(batch) -> StageReceipt`: Writes normalized SKUs to a deterministic staging artifact under `DATA_DIR/staging/` and records a `STAGED` row in `publish_snapshots` with `payload_sha256`.
   - `promote(snapshot_id, idempotency_key, *, approved_by) -> PublishReceipt`: Atomically promotes a staged snapshot to `DATA_DIR/published/<supplier_id>/active.json` and records a `PUBLISHED` snapshot row.
   - `rollback(target_snapshot_id, *, approved_by) -> RollbackReceipt`: Restores the immutable payload of `target_snapshot_id` to `active.json` and records a new `ROLLBACK` row in `publish_snapshots` with `parent_snapshot_id = target_snapshot_id`.
2. **Two-Key Safety on `promote()`:**
   - Key 1 (Deterministic Gate): The linked batch/snapshot must have gate verdict in `("PASS", "WARN_APPROVED")`. A `BLOCK` verdict raises `SinkGateError`.
   - Key 2 (Human Accountability): `approved_by` must be a non-empty human operator identifier and must **not** equal `"system"`. Missing or `"system"` actors raise `SinkGateError`.
3. **Idempotency-Key Deduplication:**
   - Calling `promote()` repeatedly with the same `idempotency_key` returns the previously recorded `PublishReceipt` with `idempotent_replay=True`, identical `receipt_sha256`, and zero duplicate rows in `publish_snapshots`.
4. **Hash-Chained Forensic Audit Receipt:**
   - Every `PublishReceipt` and `RollbackReceipt` binds `who` (`approved_by`), `what`, `input_sha256`, `config_version`, `snapshot_id`, `parent_snapshot_id`, and `created_at` into a deterministic `receipt_sha256` (testable under frozen clock injection).

## Consequences

- **Positive:** Eliminates accidental double-publishes and unapproved `BLOCK` overrides; every live catalogue state is traceable to exact input bytes (`input_sha256`) and connector config (`config_version`) and can be rolled back in one action.
- **Negative / Trade-offs:** Downstream sinks (`rest_api`, `sftp`) in later milestones must implement `SinkInterface` and honor `idempotency_key` semantics.
- **Verification:** Enforced by `tests/test_sink.py` and `connector.schema.json` (`sink.require_two_key_approval: const true`).
