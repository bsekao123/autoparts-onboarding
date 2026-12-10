# Tracked Gap Register (`GAP_REGISTER.md`)

Tracks open architectural, integration, and verification gaps across Milestones **M0–M6**.

| Gap ID | Target Milestone | Component / Path | Description | Exit / Resolution Criteria | Status |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **G-01** | **M1** | `onboarding-pipeline/onboard/store/` | SQLite `STRICT` WAL schema, `PRAGMA user_version` migrations, monotonic `seq_num`, and 64 KB chunked SHA-256 blob store not yet implemented. | `onboard.db` initializes with all 8 `STRICT` tables, covering index, and passing store unit/concurrency tests. | `OPEN` |
| **G-02** | **M1** | `ui/api-contract.json` | HTTP/SSE JSON API contract between `onboard/server/` and `ui/` not yet locked. | `ui/api-contract.json` schema locked and validated before M4 UI implementation. | `OPEN` |
| **G-03** | **M2** | `onboarding-pipeline/onboard/{intake,checks,gates,normalize}/` | 6-stage deterministic pipeline, Class A–E connectors, Gate 1 + Gate 2 checks, SPC detectors, and `mapping_memory` not yet implemented. | All Class A–E golden tests + 13 historical regression tests (`F-01`–`F-13`) pass with 0 LLM calls. | `OPEN` |
| **G-04** | **M3** | `scripts/extract_brand.py`, `ui/brand-tokens.json`, `ui/assets/` | AutoParts.com brand colors, typography, and logo assets not yet extracted from `https://autoparts.com/`. | Isolated extractor populates `ui/brand-tokens.json` + `ui/assets/` and passes `tasks.py ui-check`. | `OPEN` |
| **G-05** | **M4** | `onboarding-pipeline/onboard/server/`, `ui/` | Interactive Web UI (upload, `.xlsx` sheet picker, SSE progress, Gate 1/2 inspector, One-Email copy, zero-upload preflight) not yet built. | `python3 tasks.py ui-check` passes Tier 1/Tier 2 verification across all interactive views. | `OPEN` |
| **G-06** | **M5** | `onboarding-pipeline/onboard/sink/` | Production AutoParts.com `SinkInterface` target endpoint/credentials (`env:VAR_NAME`) require operator confirmation; idempotent `stage/promote/rollback` + `tasks.py parity` + `mutate` pending. | `SinkInterface` contract verified with idempotent snapshots, Forensic Audit Receipt, and `parity`/`mutate` exit `0`. | `OPEN` |
| **G-07** | **M6** | `onboarding-pipeline/onboard/metrics/`, `tests/` | 1,000-supplier scale rehearsal, `onboard gc`, `onboard metrics/queue/bottleneck` live telemetry, and final M6 sign-off pending. | Scale rehearsal, upload-bound/redaction tests, and full verification pyramid exit `0`. | `OPEN` |
