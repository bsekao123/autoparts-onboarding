# AutoParts.com Supplier Onboarding Pipeline & Web App — Specification (`SPEC.md`)

**Version:** 1.0 (Milestone M0 Locked Architecture)  
**Contract:** Governed by [AGENTS.md](AGENTS.md) v2.7  
**Status:** Locked for M0–M6 execution  

---

## 1. Commercial Outcome & System Mandate `[A]`

AutoParts.com onboards automotive aftermarket suppliers across five distinct operational classes (**Class A** Nexpart XML, **Class B** major ERP exports, **Class C** custom REST/SFTP APIs, **Class D** legacy flat files, **Class E** independent-retailer spreadsheets). Every architectural decision in `onboard` serves three commercial outcomes:

1. **Zero unsellable catalogue leakage:** Prevent parts without valid **ACES** (Year/Make/Model/Engine) fitment, corrupt encoding, duplicate SKUs, or non-positive prices from entering live AutoParts.com search where they cannot sell or trigger customer returns.
2. **Eliminate supplier round-trip latency (One-Email Rule):** Surface every Gate 1 structural/SPC defect and Gate 2 canonical/fitment gap together on the very first uploaded file, turning multi-week email ping-pong into a single actionable diagnostic.
3. **Zero-custom-code scaling:** Onboard new suppliers via declarative YAML connectors (`connector.schema.json`), deterministic mapping memory, and human-in-the-loop approvals—targeting `Custom Code Ratio = 0` and `0` LLM calls on known header layouts.

---

## 2. Six-Stage Deterministic Pipeline Architecture `[S][D]`

Every supplier feed—whether uploaded in the Web UI (`python3 -m onboard serve`), ingested via CLI (`python3 -m onboard run`), or pulled by a scheduled SFTP/REST connector—executes the exact same Python pipeline engine (`onboarding-pipeline/onboard/`):

```text
Stage 1: INTAKE    -> Stream bytes (64 KB chunks, <=50 MB cap), compute SHA-256,
                      deduplicate blob to DATA_DIR/uploads/<sha[:2]>/<sha>.blob,
                      detect BOM/encoding/delimiter/multi-sheet .xlsx, parse raw rows.
Stage 2: MAP       -> Resolve column headers via deterministic mapping_memory +
                      brand_aliases.json first (0 LLM calls). For unseen headers,
                      optional mapper receives ONLY headers + <=5 masked sample rows
                      and pauses for mandatory human confirmation before Gate 2.
Stage 3: GATE 1    -> Raw & statistical feed gate (encoding/mojibake, blank required fields,
                      negative qty, zero/negative price, duplicate SKU, freshness check /
                      freshness.unverifiable warning, SPC anomaly badges: 10x median price
                      outliers, cliff-to-zero stock, constant-quantity traps, SKU collapse).
Stage 4: NORMALISE -> Apply declarative transforms (Brand+Part-Number normalization,
                      QOH vs. ATP safety-buffer isolation, core-charge separation from
                      unit price, supersession/interchange flags, ACES vs. PIES split).
Stage 5: GATE 2    -> Canonical validation via identity mapping against normalized rows:
                      ACES fitment coverage % (explicitly renders Gate-2-only findings
                      such as 0% fitment coverage), PIES spec completeness, Brand+SKU
                      collision checks via covering index, cadence/stale-stock holds.
Stage 6: PUBLISH / -> Two-key safety: Gate PASS + explicit human approval -> idempotent
         HOLD         SinkInterface.stage() -> SinkInterface.promote(snapshot_id,
                      idempotency_key) -> immutable Forensic Audit Receipt & rollback
                      snapshot. Failed/held runs emit One-Email Supplier Diagnostic.
```

### 2.1 Determinism & Parity Guarantees
* Identical input bytes + identical connector YAML + frozen clock injection (`clock` parameter) MUST produce byte-identical reports, verdicts, and SHA-256 receipts.
* `stage_events` rows are ordered by monotonic `seq_num` per `run_id` (eliminating sub-millisecond timestamp ties) and every SQL query declares explicit `ORDER BY`.
* HTTP upload/run endpoints (`onboard/server/`) call the exact Python engine functions used by the CLI; `python3 tasks.py parity` asserts byte-identical verdicts and reports across all 5 supplier classes.
* **Zero-AI Floor:** Every pipeline stage, gate, CLI command, and UI flow runs deterministically with LLM assistance completely disabled.

### 2.2 Automotive Aftermarket Domain Rules `[D]`
* **ACES vs. PIES Separation:** Fitment data (Year/Make/Model/Submodel/Engine) is validated independently from PIES product attributes (dimensions, descriptions, GTIN, pricing).
* **Brand + Part-Number Normalization:** Canonical join keys strip punctuation, normalize casing/leading zeros, and resolve supplier brand aliases (`brand_aliases.json`), backed by a covering SQLite index `(supplier_id, brand_norm, part_number_norm)`.
* **Inventory & Pricing Isolation:** Separate Quantity-on-Hand (`QOH`) from Available-to-Promise (`ATP = max(0, QOH - safety_buffer)`), isolate refundable `core_charge` from `unit_price`, and flag `supersession` / `interchange` references.
* **Wire Physics:** Detect UTF-8 BOM (`\xef\xbb\xbf`), UTF-16 LE/BE, cp1252 mojibake, and `\r\n` vs `\n` line endings before parsing; score XML record candidates by **distinct child tag count** (never total element count); lift root-level XML timestamp attributes into row context; coerce row values safely to `str` where required.

---

## 3. Three-Tier Storage, SQLite `STRICT` WAL & Sync-Isolation `[S][D]`

### 3.1 Tier 1 — Content-Addressed Raw Blobs
* Path: `${DATA_DIR}/uploads/<sha256[:2]>/<sha256>.blob`
* Ingested via 64 KB chunked streaming with incremental SHA-256 hashing and configurable size cap (`ONBOARD_MAX_UPLOAD_MB`, default `50` MB).
* Raw files are never stored inside SQLite BLOB columns.

### 3.2 Tier 2 — Single OLTP & Analytics Store (`${DATA_DIR}/onboard.db`)
* Implemented strictly with Python stdlib `sqlite3` in `onboarding-pipeline/onboard/store/`.
* Connection invariants (enforced by AST lint):
  * `PRAGMA journal_mode=WAL;`
  * `PRAGMA busy_timeout=5000;`
  * `PRAGMA foreign_keys=ON;`
* Schema invariants (enforced by AST lint):
  * Every `CREATE TABLE` DDL statement declares `STRICT`.
  * Idempotent schema migrations managed via `PRAGMA user_version`.
  * Core tables: `suppliers`, `connectors`, `pipeline_runs`, `stage_events`, `gate_findings`, `mapping_memory`, `staged_skus`, `publish_snapshots`.
  * Composite covering index on `staged_skus(supplier_id, brand_norm, part_number_norm)`.
  * Batch-insert `gate_findings` and `staged_skus` inside a single SQLite transaction per gate.
  * Cap stored row-level findings in `gate_findings` at **500 sample rows per check** alongside exact `total_failure_count`.
  * Run `PRAGMA wal_checkpoint(TRUNCATE);` after bulk runs and expose `onboard gc --keep-last 5` to prune old staging artifacts.

### 3.3 Tier 3 — Sync-Folder Isolation & Edge Collaboration
* Default `DATA_DIR`: `${REPO_ROOT}/DATA_DIR` (overridable via `ONBOARD_DATA_DIR` environment variable).
* `python3 tasks.py doctor` MUST fail if the resolved `DATA_DIR` resides inside a desktop cloud-synced folder (`OneDrive`, `Google Drive`, `GoogleDrive`, `My Drive`, `Dropbox`, `iCloud`, `CloudStorage`, `Box Sync`) to prevent `.db-wal` file-lock corruption.
* External client templates and signed Onboarding Receipts may optionally be exported/imported via an explicit edge Google Drive API adapter (never via desktop sync mounts).
* Live data, blobs, staging outputs, scratch spikes, and secrets (`DATA_DIR/`, `uploads/`, `staging/`, `out/`, `.fde/tmp/`, `.env*`) are strictly gitignored. Credentials use `env:VAR_NAME` indirection only.

---

## 4. Idempotent `SinkInterface` & Forensic Auditability `[D][R]`

All downstream catalogue writes flow through an explicit `SinkInterface` contract:

```python
stage(batch: NormalizedBatch) -> StageReceipt
promote(snapshot_id: str, idempotency_key: str) -> PublishReceipt
rollback(target_snapshot_id: str) -> RollbackReceipt
```

* **Idempotency:** Repeated `promote(snapshot_id, idempotency_key)` calls with the same key return the existing `PublishReceipt` without duplicate side effects.
* **Two-Key Safety:** `promote()` requires both (1) Gate 1 & Gate 2 `PASS` (or explicitly recorded policy-permitted `WARN` approval, never waiving critical defects) and (2) recorded human operator approval.
* **Forensic Audit Receipt:** Every publish/hold run produces an immutable, hash-chained receipt capturing `run_id`, `who`, `what`, `input_sha256`, `config_version`, `snapshot_id`, `seq_num` event ledger, and one-click `rollback(target_snapshot_id)` reference.

---

## 5. Thin AutoParts.com Branded Web App UI & Two-Tier Verification `[S][D][R]`

* **Thin Client Architecture:** `python3 -m onboard serve` serves the interactive Web UI from `ui/` backed by JSON/SSE endpoints defined in `ui/api-contract.json` (locked in M1). Zero validation or gate logic is duplicated in JavaScript.
* **AutoParts.com Brand System:** `ui/styles.css` consumes CSS custom properties (`--brand-primary`, `--brand-accent`, `--brand-surface`, typography, logo assets) populated in M3 by an isolated script (`scripts/extract_brand.py`) from `https://autoparts.com/` into `ui/brand-tokens.json` and `ui/assets/`.
* **Required Interactive Capabilities:**
  1. Live file upload (`.csv`, `.xlsx`, `.xml`, `.json`, flat files) with 50 MB size guard and explicit multi-sheet picker for `.xlsx` workbooks.
  2. Live Server-Sent Events (SSE) 6-stage progress tracker (`Intake -> Map -> Gate 1 -> Normalise -> Gate 2 -> Publish/Hold`).
  3. Unseen-header human mapping confirmation UI (showing only masked sample values, max 5 rows) before Gate 2 executes.
  4. Gate 1 / Gate 2 Inspector surfacing exact line-level defects, **SPC Anomaly Badges** (visually distinct from hard schema errors), **ACES/PIES fitment coverage** gauges, and a one-click **Copy One-Email Supplier Diagnostic** action.
  5. Idempotent **Publish / Hold / Snapshot Rollback** controls with downloadable **Forensic Audit Receipt** (`input_sha256` + `config_version`).
  6. **Zero-Upload Client-Side Preflight Mode** + downloadable Class-E spreadsheet template so low-tech suppliers can pre-check files locally without uploading raw data.
  7. Live Ops telemetry view rendering `onboard metrics` (`mapping_memory_hit_rate`, `llm_calls_per_onboarding`), `onboard queue` (WIP limits), and `onboard bottleneck` (`volume * wait_time` across `operator`, `supplier`, `system`, `engineering`, `approval` clocks).
* **Two-Tier `tasks.py ui-check` Verification (`scripts/verify_ui.py`):**
  * **Tier 1 (Browser):** Playwright / headless Chromium when available—verifies logo `naturalWidth > 0`, computed CSS tokens against `ui/brand-tokens.json`, zero console/page errors, and live DOM/SSE state transitions.
  * **Tier 2 (Deterministic Fallback):** Python `html.parser` + CSS custom-property resolver + image header validation + live HTTP/SSE integration checks—guarantees verification never deadlocks in sandboxed or browserless environments.

---

## 6. Package Layout & Clean Adapter Separation `[D]`

```text
/home/bsekao/autoparts-onboarding/
├── AGENTS.md
├── SPEC.md
├── PLAN.md
├── kpi.yml
├── tasks.py
├── .gitignore
├── .agents/
│   ├── hooks.json
│   └── lessons/
├── .fde/
│   ├── STATE.md
│   ├── GAP_REGISTER.md
│   ├── DELTA_LOG.jsonl
│   ├── BOTTLENECKS.md
│   └── EVIDENCE/M0/
├── scripts/
│   ├── inject_lessons.py
│   └── verify_ui.py
├── ui/
│   ├── index.html
│   ├── styles.css
│   └── app.js
└── onboarding-pipeline/
    ├── pyproject.toml
    └── onboard/
        ├── __init__.py
        ├── __main__.py
        ├── store/        # 100% stdlib only (AST enforced)
        ├── checks/       # 100% stdlib only (AST enforced)
        ├── gates/        # 100% stdlib only (AST enforced)
        ├── normalize/    # 100% stdlib only (AST enforced)
        ├── metrics/      # 100% stdlib only (AST enforced)
        ├── intake/       # External format/transport adapters allowed (e.g., openpyxl)
        └── server/       # External HTTP/SSE server adapters allowed
```

---

## 7. Automated Harness Enforcement & Ambition Guardrails `[S][A][D][R]`

* **Native Hooks (`.agents/hooks.json`):**
  * `SessionStart`: runs `python3 scripts/inject_lessons.py` to print the 5 most recent `.agents/lessons/*.md` rules.
  * `Stop`: runs `python3 tasks.py lint && python3 tasks.py doctor` (`max_attempts: 3`).
* **Scoped AST Linter (`python3 tasks.py lint`):** Statically parses Python ASTs and fails non-zero on:
  1. Opening `.yaml`/`.yml` paths (or inside YAML reader functions) without `encoding="utf-8-sig"` and `\ufeff` handling (scoped so binary `"rb"` reads never false-positive).
  2. CLI entrypoints (`__main__.py`, `tasks.py`, `scripts/*.py`) omitting `sys.stdout.reconfigure(encoding="utf-8")`.
  3. Any non-stdlib import inside `onboard/store/`, `onboard/checks/`, `onboard/gates/`, `onboard/normalize/`, or `onboard/metrics/`.
  4. Any `CREATE TABLE` DDL (excluding `VIRTUAL TABLE`) in `onboard/store/` omitting `STRICT`, or SQLite connect helpers omitting `busy_timeout`.
  5. Any LLM mapper invocation/helper passing more than `5` masked sample rows.
  6. `.fde/DELTA_LOG.jsonl` entries missing `active_bottleneck_id`, `commercial_outcome`, or `abstraction_rung` (`1..5`), or violating the **Rule of Three** (3+ bespoke Rung 1 overrides for the same quirk/bottleneck without promotion to Rung 2–5).
* **KPI & Goodhart Guards (`kpi.yml`):** Starts with `status: proposed`; tracks `mapping_memory_hit_rate`, `llm_calls_per_onboarding`, first-pass Gate 1+2 defect catch rate, median time-to-live, Custom Code Ratio, and explicit Goodhart guards prohibiting generic fitment padding or critical-check waivers.
