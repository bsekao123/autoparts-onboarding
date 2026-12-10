# Onboarding Bottlenecks & Failure Modes Register (`BOTTLENECKS.md`)

**Active Constraint:** `B-01`  
**Scoring Methodology:** `priority_score = volume * wait_time_hours` (summed across affected onboarding cohort per week).  
**Clocks:** `operator` | `supplier` | `system` | `engineering` | `approval`

Every engineering change must relieve the active constraint (`B-01`) or mitigate a registered operational failure mode (`F-01`–`F-13`). Work that does not move the active constraint is restricted to risk/hygiene only.

---

## 1. Onboarding Throughput Bottlenecks (`B-01` – `B-15`)

| ID | Bottleneck Description | Primary Clock | Volume / Wk | Wait (hrs) | Score (`V * W`) | Commercial Outcome Impact | Target Milestone |
| :--- | :--- | :--- | :---: | :---: | :---: | :--- | :--- |
| **B-01** | **Multi-round supplier email ping-pong from staggered Gate 1 + Gate 2 reporting & missing ACES fitment** | `supplier` | 25 | 72 | **1800** | Unsellable zero-fitment SKUs & multi-week time-to-live | **M2 / M4 (ACTIVE)** |
| **B-02** | Unseen supplier column headers requiring manual engineering mapping scripts | `engineering` | 18 | 48 | 864 | Custom-code backlog (`custom_code_ratio > 0`) | M2 (Mapping Memory) |
| **B-03** | Ambiguous multi-sheet `.xlsx` workbooks without explicit sheet selection | `supplier` | 15 | 36 | 540 | Silent wrong-tab ingestion or stalled Class E intake | M2 / M4 |
| **B-04** | Manual human approval bottleneck on clean/repeat supplier feeds lacking confidence policy | `approval` | 20 | 24 | 480 | Delayed catalog freshness & WIP queue buildup | M2 / M5 |
| **B-05** | Brand alias & part-number punctuation mismatches blocking ACES/PIES catalog joins | `operator` | 22 | 18 | 396 | Orphaned SKUs invisible in Year/Make/Model search | M2 (Normalize) |
| **B-06** | Unseparated core charges & QOH-vs-ATP buffer confusion causing oversells/pricing errors | `operator` | 12 | 24 | 288 | Margin leakage and customer backorder cancellations | M2 (Normalize) |
| **B-07** | Lack of supplier self-service preflight before formal submission | `supplier` | 14 | 18 | 252 | Operators flooded with malformed Class D/E files | M4 (Preflight) |
| **B-08** | Non-idempotent downstream sink pushes forcing manual cleanup on retry | `engineering` | 8 | 24 | 192 | Duplicate catalog rows and risky rollbacks | M5 (`SinkInterface`) |
| **B-09** | Unbounded/slow raw file ingestion and redundant re-parsing of identical feeds | `system` | 30 | 4 | 120 | Operator UI stalls on large Class B/C feeds | M1 (SHA-256 Blobs) |
| **B-10** | Invisible pipeline progress during multi-minute normalization/fitment checks | `operator` | 24 | 4 | 96 | Duplicate uploads and premature operator aborts | M4 (SSE Tracker) |
| **B-11** | Missing statistical anomaly (SPC) surfacing separate from hard schema errors | `operator` | 10 | 8 | 80 | 10x price spikes or constant-qty (`999`) traps slip through | M2 / M4 |
| **B-12** | Unclear WIP queue prioritization across concurrent supplier onboardings | `operator` | 16 | 4 | 64 | High-volume Class A/B suppliers starved behind stalled Class E | M5 (`onboard queue`) |
| **B-13** | Bespoke per-supplier code overrides accumulating instead of Rule-of-Three promotion | `engineering` | 6 | 10 | 60 | Maintenance drag and regression fragility | M0 / M2 (AST Lint) |
| **B-14** | Missing forensic audit receipt (`input_sha256` + `config_version`) during disputes | `approval` | 5 | 8 | 40 | Slow root-cause attribution when bad stock goes live | M5 (Audit Receipt) |
| **B-15** | Slow visual/DOM regression checks or missing AutoParts.com brand consistency | `engineering` | 4 | 6 | 24 | Operator/supplier trust erosion in Web UI | M3 (`ui-check`) |

---

## 2. Historical & Operational Failure Modes (`F-01` – `F-13`)

| ID | Failure Mode | Clock | Root Mechanism & Guardrail |
| :--- | :--- | :--- | :--- |
| **F-01** | **UTF-8 BOM (`\xef\xbb\xbf`) breaks YAML/CSV first-column key lookup** | `system` | Open text configs/feeds with `encoding="utf-8-sig"` and strip `\ufeff` (AST-enforced). |
| **F-02** | **Missing feed timestamp silently passes freshness check** | `system` | Emit named warning `freshness.unverifiable`; never mark freshness as `PASS` when timestamp is absent. |
| **F-03** | **Non-string cell coercion crash (`int`/`float`/`None` in `.xlsx` or JSON)** | `system` | Coerce row values safely to `str` at intake/normalize boundary without dropping leading zeros. |
| **F-04** | **XML record detector picks wrong node using total tag count** | `system` | Score XML record candidates by **distinct child tag count**, never total element count. |
| **F-05** | **Root-level XML timestamp/metadata dropped from row context** | `system` | Lift root-level XML attributes (e.g., `generated_at`, `feed_date`) into every parsed row context. |
| **F-06** | **Gate 2 canonical validation skipped or mis-mapped on normalized rows** | `system` | Run Gate 2 via explicit **identity mapping** against normalized rows. |
| **F-07** | **Gate-2-only findings (e.g., `0% fitment coverage`) omitted when Gate 1 passes** | `operator` | Explicitly render Gate-2-only findings in CLI, Web UI, and One-Email diagnostic. |
| **F-08** | **Windows CRLF (`\r\n`) breaks `$` anchor regexes in flat-file validators** | `system` | Normalize `\r\n` -> `\n` (or strip trailing `\r`) before regex/line validation. |
| **F-09** | **cp1252 mojibake (`â€™`, `Ã©`) corrupts PIES product descriptions** | `supplier` | Detect encoding/mojibake byte sequences in Gate 1 with exact line numbers (`L11` Class D). |
| **F-10** | **SQLite `.db-wal` corruption inside OneDrive/Google Drive desktop sync folders** | `system` | Enforce non-synced `DATA_DIR` check in `tasks.py doctor` + `PRAGMA busy_timeout=5000`. |
| **F-11** | **Sub-millisecond timestamp ties scramble pipeline stage event ordering** | `system` | Order `stage_events` by monotonic `seq_num` per `run_id` with explicit SQL `ORDER BY`. |
| **F-12** | **SPC traps: `10x` median price outlier, cliff-to-zero stock, constant `999` qty** | `supplier` | Dedicated SPC anomaly detectors in Gate 1 surfaced as distinct badges in Web UI. |
| **F-13** | **Metric gaming (generic fitment padding or silent critical-check waivers)** | `approval` | Goodhart Guards in `kpi.yml` + two-key publish safety forbid waiving critical Gate 1/2 blocks. |
