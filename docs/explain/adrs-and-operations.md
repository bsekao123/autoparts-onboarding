# ADRs, Goodhart Guards, Theory of Constraints & SKU Lineage Explainer

This guide translates AutoParts.com's architectural decisions, operational safeguards, and SKU traceability into plain-language analogies.

---

## 1. Architecture Decision Records (`ADR-001` – `ADR-004`)

### `ADR-001` — Single OLTP & Analytics SQLite `STRICT` WAL Storage Engine
- **Decision:** Store all operational and analytical state (`suppliers`, `connectors`, `pipeline_runs`, `stage_events`, `gate_findings`, `mapping_memory`, `staged_skus`, `publish_snapshots`) in **one** stdlib SQLite database (`DATA_DIR/onboard.db`) using `STRICT` tables, `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout=5000;`, `PRAGMA user_version` migrations, monotonic `seq_num` ordering, covering index `(supplier_id, brand_norm, part_number_norm)`, and a 500-row sample cap per check.
- **Analogy:** *One well-organized parts ledger with strict column ink—numbers stay numbers, every entry gets a sequential ticket number so two clerks never tie on the clock, and if 100,000 screws are defective, you staple 500 samples to the clipboard and write the exact total count instead of stuffing 100,000 screws into the filing cabinet.*
- **Reference:** [ADR-001-sqlite-strict-wal-storage.md](../adr/ADR-001-sqlite-strict-wal-storage.md)

### `ADR-002` — Content-Addressed Blob Vault & Sync-Folder Isolation
- **Decision:** Stream raw supplier files in 64 KB chunks (capped at 50 MB / `52,428,800` bytes) to `DATA_DIR/uploads/<sha256[:2]>/<sha256>.blob` with O(1) SHA-256 deduplication, and forbid placing `DATA_DIR` inside cloud-synced folders (OneDrive, Google Drive Desktop, Dropbox, iCloud).
- **Analogy:** *Storing original supplier invoices in a fireproof numbered vault (by SHA-256 fingerprint) rather than stapling 50 MB binders inside the daily ledger—and never putting the live ledger on a shared desktop sync folder where two people editing at once corrupt the binding.*
- **Reference:** [ADR-002-content-addressed-blobs-and-sync-isolation.md](../adr/ADR-002-content-addressed-blobs-and-sync-isolation.md)

### `ADR-003` — Idempotent Sink Interface, Two-Key Publish Safety & Snapshot Rollback
- **Decision:** Lock all live catalogue writes behind `SinkInterface` (`stage -> promote -> rollback`) with two-key publish safety (Gate `PASS`/`WARN_APPROVED` + non-`"system"` human `approved_by`), `idempotency_key` deduplication, and hash-chained Forensic Audit Receipts (`receipt_sha256`).
- **Analogy:** *A nuclear launch console requiring two keys: the automated safety computer (`Gate 1 + Gate 2`) must be green, AND a named human operator must turn their physical key with a one-time launch code—plus an instant "undo" button (`rollback`) that restores the exact previous snapshot.*
- **Reference:** [ADR-003-idempotent-sink-and-two-key-publish.md](../adr/ADR-003-idempotent-sink-and-two-key-publish.md)

### `ADR-004` — Thin Web UI API Contract, One-Email Rule & LLM Privacy Cap
- **Decision:** Keep `ui/` as a thin client over `ui/api-contract.json` with zero duplicated validation logic in JavaScript, run Gate 2 even after a Gate 1 `BLOCK` (**One-Email Rule**), and cap optional LLM header proposals at **at most 5 masked sample rows**.
- **Analogy:** *One doctor's visit instead of five: instead of telling a supplier "fix your handwriting and come back next week" only to find a missing signature next time, we hand them one complete checklist on day one—and if we ever ask an outside translator for help on an unfamiliar column name, we only show them 5 redacted sample lines, never the whole price book.*
- **Reference:** [ADR-004-thin-ui-api-contract-and-one-email-rule.md](../adr/ADR-004-thin-ui-api-contract-and-one-email-rule.md)

---

## 2. Goodhart Guards (`GG-01` – `GG-04`)

*"When a measure becomes a target, it ceases to be a good measure."* AutoParts.com enforces four programmatic **Goodhart Guards** (evaluated live in `onboard metrics` and `/api/ops/metrics`) so teams cannot game KPIs at the expense of catalogue integrity:

| Guard ID | Rule (`kpi.yml`) | Plain-Language Analogy | What It Forbids |
| :--- | :--- | :--- | :--- |
| **`GG-01`** | `forbid_generic_fitment_padding` | *Labeling every spark plug "Fits All Vehicles" just to hit a 95% fitment score.* | Inflating `aces_fitment_coverage_pct` by assigning generic/universal fitment to vehicle-specific parts. |
| **`GG-02`** | `forbid_critical_gate_waivers` | *Putting tape over the "Check Engine" light so the car passes inspection.* | Allowing human approvals or policy profiles to waive Gate 1/2 `CRITICAL` blocks (negative qty, `<= 0` price, duplicate SKU, stale feed). |
| **`GG-03`** | `forbid_hiding_freshness_unverifiable` | *Scraping the expiration date off a milk carton and marking it "Fresh."* | Suppressing or coercing `freshness.unverifiable` warnings into `PASS` when a feed lacks a verifiable timestamp. |
| **`GG-04`** | `forbid_raw_feed_llm_leakage` | *Faxing the entire confidential vendor price book to a contractor just to translate three column headers.* | Passing unmasked rows or `> 5` sample rows (`llm_max_sample_rows > 5`) to an optional LLM mapper. |

---

## 3. Theory of Constraints: The 5 Clocks & WIP Limits

`onboard bottleneck` (`/api/ops/bottlenecks`) ranks onboarding delays by **`volume × wait_time`** across five distinct ownership clocks:

| Clock Owner | Default Bottleneck | Analogy | How We Relieve It |
| :--- | :--- | :--- | :--- |
| **`supplier`** | `B-01` (email ping-pong), `B-03` (multi-sheet `.xlsx`) | *Waiting for the vendor to mail back corrected paperwork.* | One-Email Rule + Zero-Upload Preflight + Class-E template. |
| **`engineering`** | `B-02` (unseen headers needing custom code) | *Waiting for a mechanic to custom-weld a bracket for every new truck.* | Declarative `connector.schema.json` + `mapping_memory` (`Custom Code Ratio = 0`). |
| **`approval`** | `B-04` (manual review on clean repeat feeds) | *A manager's inbox piled high with routine restock slips.* | Clear `PASS`/`WARN` badges + `idempotency_key` two-key publish + WIP queue. |
| **`operator`** | `B-05` (brand/part punctuation mismatches) | *Manually cross-referencing "AC DELCO" vs "ACDELCO" on paper.* | `brand_aliases` + `normalize_brand_part` + covering SQLite index. |
| **`system`** | `B-09` (slow/unbounded raw file ingestion) | *Unloading a 500 MB truck with a hand trowel.* | 64 KB chunked streaming + SHA-256 blob dedup + single-transaction batch inserts. |

**WIP Limit (`onboard queue --wip-limit 10`):** Just like a repair shop with 10 bays, pulling 30 cars into the lot only slows every car down. Monitoring `wip_utilization_pct` and `wip_exceeded` keeps active onboardings flowing to `PUBLISHED` instead of stalling in `HELD`.

---

## 4. Rule of Three Abstraction Ladder (Rungs 1–5)

First supplier quirk = Rung 1 override; second occurrence = Abstraction Proposal; **third bespoke fix is blocked** until promoted up the ladder:

1. **Rung 1 — Value Override in Connector JSON:** *Adjusting the mirror on one truck* (e.g., adding a `brand_aliases` entry or `field_map` key).
2. **Rung 2 — Named Transform (`onboard/normalize/transforms.py`):** *Adding a reusable wrench to the toolbox* (e.g., `isolate_core_charge`, `lift_xml_root_timestamp`).
3. **Rung 3 — Parameterized Check (`onboard/checks/`):** *Adding a configurable gauge to the inspection bay* (e.g., `max_blank_brand_pct`, `price_outlier_median_multiple`).
4. **Rung 4 — New Transport/Format Adapter (`onboard/intake/`):** *Building a new loading-dock ramp* (e.g., `json_records_path` or `.xlsx` multi-sheet selector).
5. **Rung 5 — Severity / Threshold Policy Profile per Supplier Class:** *Setting distinct inspection standards for Class A warehouse distributors vs. Class E independent garages.*

---

## 5. End-to-End SKU Lineage (`onboard explain <supplier> <sku>`)

Every published or staged SKU can be traced from raw uploaded bytes to live snapshot via:
```bash
PYTHONPATH=onboarding-pipeline python3 -m onboard explain <supplier_id> <sku> [--run-id <id>] [--json]
# HTTP API:
GET /api/explain/{supplier_id}/{sku}
```
- **Analogy:** *A vehicle VIN history report—starting from the exact sealed shipping container (`<sha256>.blob` + `source_line_number` + `raw_line_excerpt`), through column translation (`mapping_memory_hits`), Gate 1 inspection, normalization (`brand_norm`, `part_number_norm`, `atp`, `core_charge`), Gate 2 fitment check, all the way to the signed `publish_snapshots` receipt (`receipt_sha256`).*
