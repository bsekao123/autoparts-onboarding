# ADR-004: Thin Web UI API Contract, One-Email Rule & LLM Privacy Cap

- **Status:** Accepted (Milestone M1)
- **Deciders:** AutoParts.com Onboarding Engineering (FDE Orchestrator)
- **Commercial Outcome (`[A]` Altitude):** Eliminate supplier onboarding email ping-pong ("death by a thousand cuts"), guarantee HTTP-vs-CLI verdict parity, and protect sensitive supplier pricing/inventory data when optional LLM header mapping is used.
- **Related Contracts:** [ui/api-contract.json](../../ui/api-contract.json), [connector.schema.json](../../connector.schema.json), [AGENTS.md](../../AGENTS.md)

---

## Context

Onboarding pipelines frequently fail in two places: (1) validation logic drifts between a backend CLI and a browser UI when JavaScript re-implements rules, and (2) operators send partial error reports to suppliers ("fix your encoding first"), only to discover missing ACES fitment or duplicate SKUs on the next round-trip—adding days of supplier wait time. Additionally, sending raw supplier price/inventory feeds to an external LLM for header mapping risks leaking proprietary commercial data.

## Decision

We lock the boundary between the Python engine and the AutoParts.com Web UI in `ui/api-contract.json` and `connector.schema.json`:

1. **Zero Duplicated Rule Logic in Browser JS:**
   - The Web UI (`ui/`) is a thin presentation client over `ui/api-contract.json` REST + SSE endpoints (`/api/uploads`, `/api/runs`, `/api/runs/{run_id}/events`, `/api/runs/{run_id}/findings`, `/api/runs/{run_id}/one-email`, `/api/runs/{run_id}/publish`, `/api/snapshots/{snapshot_id}/rollback`, `/api/ops/*`).
   - All validation, normalization, SPC anomaly detection, and gate verdicts execute in Python so HTTP and CLI (`onboard run`) produce byte-identical reports.
2. **Strict Monotonic SSE Stage Ordering:**
   - `/api/runs/{run_id}/events` streams `StageEvent` payloads across the 6 pipeline stages (`intake -> map -> gate1 -> normalise -> gate2 -> publish`) strictly ordered by monotonic `seq_num`.
3. **The One-Email Rule (`/api/runs/{run_id}/one-email`):**
   - Even when Gate 1 fails (`BLOCK`), Gate 2 canonical and ACES/PIES fitment checks still run against normalized rows so the operator receives **every** line-numbered Gate 1 defect, SPC anomaly badge, and Gate 2 fitment gap in a single copy-ready `OneEmailDiagnostic` payload (`copy_ready: true`).
4. **Hard `<= 5` Masked Sample Row LLM Privacy Cap:**
   - Optional LLM header mapping proposals (`UnseenMappingProposal`) may inspect **at most 5 masked sample rows** (`maxItems: 5` in `ui/api-contract.json`; `llm_max_sample_rows <= 5` in `connector.schema.json`), enforced statically by `tasks.py lint` (Rule 5). Known headers resolve deterministically from `mapping_memory` with `0` LLM calls.

## Consequences

- **Positive:** Suppliers receive one complete, actionable diagnostic on their first upload; HTTP and CLI outputs cannot diverge; LLM token cost and data exposure are strictly bounded.
- **Negative / Trade-offs:** Running Gate 2 after a Gate 1 `BLOCK` requires defensive normalization on dirty rows (handled via `str` coercion and Gate-2-only finding rendering).
- **Verification:** Enforced by `tests/test_hostile_and_contracts.py` (API contract & schema validation), `tasks.py lint` (Rule 5), and `tasks.py parity` (M4).
