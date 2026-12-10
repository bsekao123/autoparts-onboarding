# AutoParts.com Supplier Onboarding Pipeline & Web App (`onboard`)

A deterministic, config-over-code supplier onboarding engine and thin AutoParts.com-branded Web UI for ingesting, validating, normalizing, and publishing automotive aftermarket catalogues across all five supplier classes (**Class A–E**) with **zero custom Python code per supplier** (`Custom Code Ratio = 0`).

---

## 1. Architecture at a Glance

### 1.1 Six-Stage Deterministic Pipeline
Every feed—whether run from the CLI (`onboard run`) or uploaded in the Web UI (`onboard serve`)—executes the exact same Python engine (`onboarding-pipeline/onboard/`) across six stages:

1. **`intake`** — Streams raw bytes in 64 KB chunks (50 MB / `52,428,800`-byte cap), computes `SHA-256`, deduplicates blobs to `DATA_DIR/uploads/<sha256[:2]>/<sha256>.blob`, detects BOM/encoding/delimiter/XML record tags/multi-sheet `.xlsx` tabs, and parses raw rows.
2. **`map`** — Resolves headers deterministically via `mapping_memory` and `brand_aliases` first (`0` LLM calls on known platforms). Unseen headers pause at `AWAITING_MAPPING_CONFIRMATION` for human approval (optional LLM proposals receive **only headers and at most 5 masked sample rows**).
3. **`gate1`** — Evaluates raw structural, freshness (`freshness.unverifiable`, `gate1.stale_feed`, `gate1.cadence_overdue`), and Statistical Process Control (`spc.*`) checks.
4. **`normalise`** — Applies declarative transforms (`normalize_brand_part`, `isolate_core_charge`, `compute_atp_buffer`, `split_aces_pies`, `lift_xml_root_timestamp`, `flag_supersession`).
5. **`gate2`** — Runs canonical validation via identity mapping on normalized rows: **ACES** Year/Make/Model/Engine fitment coverage, **PIES** completeness, normalized `Brand + SKU` collision detection, and core-charge isolation. Runs even if Gate 1 `BLOCK`s so the supplier receives every defect in one pass (**One-Email Rule**).
6. **`publish` / `hold`** — Two-key idempotent promotion via `SinkInterface` (`stage -> promote -> rollback`) requiring both Gate `PASS` (or approved `WARN`) and a non-`"system"` human `approved_by` + `idempotency_key`. Emits an immutable **Forensic Audit Receipt**.

### 1.2 Three-Tier Storage & Sync-Folder Isolation
- **Tier 1 (Content-Addressed Blob Vault):** `DATA_DIR/uploads/<sha256[:2]>/<sha256>.blob` — raw supplier files deduplicated by SHA-256, never stored inside SQLite BLOBs.
- **Tier 2 (Single OLTP & Analytics Store):** `DATA_DIR/onboard.db` — 100% Python stdlib `sqlite3` using `STRICT` tables, `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout=5000;`, `PRAGMA foreign_keys=ON;`, idempotent `PRAGMA user_version` migrations, monotonic `seq_num` event ordering, covering index `(supplier_id, brand_norm, part_number_norm)`, and a 500-row finding sample cap per check.
- **Tier 3 (Sync-Folder Isolation):** `DATA_DIR` must live on a local non-synced filesystem (never inside OneDrive, Google Drive Desktop, Dropbox, or iCloud). `python3 tasks.py doctor` enforces this guard.

### 1.3 Zero-AI Floor (`ONBOARD_LLM_ENABLED=0`)
All 6 pipeline stages, gates, CLI commands, and Web UI workflows run 100% deterministically offline with `ONBOARD_LLM_ENABLED=0`.

---

## 2. Quickstart Commands

All commands run from the repository root using `python3` and `PYTHONPATH=onboarding-pipeline`:

```bash
# 1. Environment, AST lint & deterministic release bundle checks
python3 tasks.py doctor
python3 tasks.py lint
python3 tasks.py build

# 2. Run the 6-stage pipeline via CLI
PYTHONPATH=onboarding-pipeline python3 -m onboard run <feed_path> \
  --connector <connector.json> \
  [--data-dir <dir>] [--sheet <name>] [--clock <iso8601>] [--format text|json]

# 3. Start the thin Web UI + HTTP/SSE server
PYTHONPATH=onboarding-pipeline python3 -m onboard serve \
  --host 127.0.0.1 --port 8000 [--data-dir <dir>]

# 4. Operational telemetry, WIP queue, bottlenecks, GC & SKU lineage
PYTHONPATH=onboarding-pipeline python3 -m onboard metrics [--data-dir <dir>]
PYTHONPATH=onboarding-pipeline python3 -m onboard queue --wip-limit 10 [--data-dir <dir>]
PYTHONPATH=onboarding-pipeline python3 -m onboard bottleneck [--data-dir <dir>]
PYTHONPATH=onboarding-pipeline python3 -m onboard gc --keep-last 5 [--data-dir <dir>]
PYTHONPATH=onboarding-pipeline python3 -m onboard explain <supplier_id> <sku> [--run-id <id>] [--data-dir <dir>] [--json]
PYTHONPATH=onboarding-pipeline python3 -m onboard explain <topic>
```

---

## 3. Cold-Start Recipe: Onboard a Brand-New Unseen Supplier Feed in <10 Minutes (`Custom Code Ratio = 0`)

You do **not** need to edit any Python file to onboard a new supplier. `onboard run` automatically registers the supplier and connector configuration in `onboard.db`.

### Step 1: Choose Supplier Class & Inspect Raw Wire Format
Determine the supplier class (`A`–`E`) and inspect the first 5–10 lines of the raw file:
- **Class A (`xml`)**: Nexpart / Warehouse Distributor XML (check root timestamp attribute such as `generated_at` and record element tags).
- **Class B (`csv`/`tsv`)**: Major ERP exports (check UTF-8 BOM `\xef\xbb\xbf` or `cp1252` encoding, delimiter, core deposit column, supersession column).
- **Class C (`json`)**: Custom REST/JSON payloads (identify `json_records_path`, e.g. `inventory.items`).
- **Class D (`flat_file`)**: Legacy pipe `|` or tab-delimited flat files (check CRLF `\r\n`, mojibake, leading-zero part numbers).
- **Class E (`xlsx`/`csv`)**: Independent retailer spreadsheets (check `.xlsx` sheet names, messy headers, ACES columns).

### Step 2: Author a Declarative Connector JSON (`connector.schema.json`)
Copy this complete, schema-valid template (adjust `supplier_id`, `connector_id`, `intake`, `mapping.field_map`, and `gates` for your feed):

```json
{
  "schema_version": "1.0",
  "connector_id": "conn_new_supplier_01",
  "supplier_id": "sup_new_supplier_01",
  "supplier_name": "Example Auto Parts Supplier",
  "supplier_class": "B",
  "config_version": "1.0.0",
  "transport": {
    "type": "upload",
    "endpoint": null,
    "credentials_ref": null,
    "cadence_hours": 24,
    "stale_after_hours": 72
  },
  "intake": {
    "format": "csv",
    "encoding": "utf-8-sig",
    "delimiter": ",",
    "has_header": true,
    "sheet_name": null,
    "xml_record_tag": null,
    "xml_root_timestamp_attr": null,
    "json_records_path": null,
    "max_upload_mb": 50
  },
  "mapping": {
    "field_map": {
      "PartNumber": "part_number",
      "Brand": "brand",
      "QtyOnHand": "qoh",
      "Price": "unit_price",
      "CoreDeposit": "core_charge",
      "Year": "aces_year",
      "Make": "aces_make",
      "Model": "aces_model",
      "UpdatedAt": "feed_timestamp"
    },
    "brand_aliases": {
      "AC DELCO": "ACDELCO"
    },
    "transforms": [
      "strip_bom",
      "trim_whitespace",
      "normalize_brand_part",
      "parse_decimal_price",
      "isolate_core_charge",
      "compute_atp_buffer",
      "coerce_int_qty",
      "split_aces_pies"
    ],
    "require_human_confirmation_on_unseen": true,
    "llm_max_sample_rows": 5
  },
  "gates": {
    "gate1": {
      "max_blank_brand_pct": 5.0,
      "price_outlier_median_multiple": 10.0,
      "freshness_mode": "warn_unverifiable",
      "constant_qty_trap_min_rows": 20,
      "cliff_to_zero_drop_pct": 80.0,
      "sku_collapse_drop_pct": 50.0
    },
    "gate2": {
      "min_aces_fitment_coverage_pct": 80.0,
      "pies_required_fields": ["part_number", "brand", "unit_price"],
      "atp_safety_buffer": 2,
      "require_core_charge_isolation": true,
      "duplicate_brand_sku_policy": "block"
    }
  },
  "sink": {
    "type": "file",
    "target_ref": "published/sup_new_supplier_01/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 5
  },
  "metadata": {
    "active_bottleneck_id": "B-02",
    "commercial_outcome": "Onboard Example Auto Parts Supplier with verified ACES fitment and isolated core charges without custom code.",
    "abstraction_rung": 1,
    "notes": "Cold-start declarative connector."
  }
}
```

**Reference — Allowed Values from `connector.schema.json`:**
- **Canonical `field_map` targets (23):** `part_number`, `brand`, `qoh`, `atp`, `unit_price`, `core_charge`, `list_price`, `currency`, `description`, `gtin`, `aces_year`, `aces_make`, `aces_model`, `aces_submodel`, `aces_engine`, `aces_fitment_id`, `pies_category`, `weight_lbs`, `supersession_part`, `interchange_part`, `feed_timestamp`, `warehouse_code`, `ignore`.
- **Allowed `transforms` (11):** `strip_bom`, `trim_whitespace`, `normalize_brand_part`, `strip_leading_zeros`, `parse_decimal_price`, `isolate_core_charge`, `compute_atp_buffer`, `coerce_int_qty`, `split_aces_pies`, `lift_xml_root_timestamp`, `flag_supersession`.
- **Credentials:** Always use `env:VAR_NAME` (e.g., `env:SUPPLIER_SFTP_KEY`) or `null` for direct upload—never plaintext secrets.

### Step 3: Run the CLI Pipeline
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  /path/to/feed.csv \
  --connector /path/to/connector.json \
  --data-dir /tmp/onboard_data
```
- **Exit codes:** `0` for `PASS` or `WARN`; `1` for `BLOCK` (Gate 1 or Gate 2 critical defect).
- **Unseen headers:** If `require_human_confirmation_on_unseen` is `true` and the feed contains headers absent from `field_map` and `mapping_memory`, the run pauses with `status: "AWAITING_MAPPING_CONFIRMATION"` and prints `unseen_headers`. Confirm them in the Web UI (`POST /api/runs/{run_id}/mappings/confirm`) or add them to `mapping.field_map` in your connector JSON and re-run.

### Step 4: Upload, Inspect, Two-Key Publish & Trace Lineage via Web UI / HTTP API
Start the server:
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard serve --host 127.0.0.1 --port 8000 --data-dir /tmp/onboard_data
```
1. **Upload & Run:** Upload via Web UI (`http://127.0.0.1:8000`) or `POST /api/uploads` -> `POST /api/runs`. Watch live 6-stage SSE progress on `GET /api/runs/{run_id}/events`.
2. **Inspect Findings & One-Email Rule:** Review line-numbered defects, SPC Anomaly Badges, and ACES/PIES coverage via `GET /api/runs/{run_id}/findings`. If held/blocked, copy the single consolidated supplier report from `GET /api/runs/{run_id}/one-email`.
3. **Two-Key Publish:** For `PASS` (or approved `WARN`) runs, promote with a non-`"system"` `approved_by` and unique `idempotency_key`:
   ```bash
   curl -s -X POST http://127.0.0.1:8000/api/runs/<run_id>/publish \
     -H 'Content-Type: application/json' \
     -d '{"idempotency_key": "pub-001", "approved_by": "jane.operator"}'
   ```
   Retrieve the immutable Forensic Audit Receipt via `GET /api/runs/{run_id}/receipt`.
4. **Trace End-to-End SKU Lineage:**
   ```bash
   PYTHONPATH=onboarding-pipeline python3 -m onboard explain sup_new_supplier_01 PART-100 --data-dir /tmp/onboard_data --json
   # Or via HTTP:
   curl -s http://127.0.0.1:8000/api/explain/sup_new_supplier_01/PART-100
   ```

### Step 5: Verify `Custom Code Ratio = 0` & Ops Telemetry
```bash
git diff --name-only onboarding-pipeline/   # Must be empty (zero Python edits)
PYTHONPATH=onboarding-pipeline python3 -m onboard metrics --data-dir /tmp/onboard_data
PYTHONPATH=onboarding-pipeline python3 -m onboard bottleneck --data-dir /tmp/onboard_data
```

---

## 4. Documentation Index

- **Per-Class Operational Playbooks:**
  - [Class A — Nexpart / Warehouse Distributor XML](docs/playbooks/class-a.md)
  - [Class B — Major ERP Exports](docs/playbooks/class-b.md)
  - [Class C — Custom REST / JSON APIs](docs/playbooks/class-c.md)
  - [Class D — Legacy Flat Files](docs/playbooks/class-d.md)
  - [Class E — Independent Retailer Spreadsheets](docs/playbooks/class-e.md)
- **Operational Runbooks:**
  - [Snapshot Rollback Runbook](docs/runbooks/snapshot-rollback.md)
  - [Incident Response Runbook](docs/runbooks/incident-response.md)
- **Plain-Language Explainers & Domain Analogies:**
  - [Checks & Gates Explainer (`gate1.*`, `spc.*`, `gate2.*`, `freshness.unverifiable`)](docs/explain/checks-and-gates.md)
  - [ADRs, Goodhart Guards, TOC Clocks & SKU Lineage Explainer](docs/explain/adrs-and-operations.md)
  - [M1 Storage & Sink Architecture Explainer](docs/explain/m1-storage-and-sink.md)
- **Contracts & Architecture Decisions:**
  - [connector.schema.json](connector.schema.json) · [ui/api-contract.json](ui/api-contract.json) · [SPEC.md](SPEC.md) · [PLAN.md](PLAN.md) · [kpi.yml](kpi.yml)
  - [ADR-001](docs/adr/ADR-001-sqlite-strict-wal-storage.md) · [ADR-002](docs/adr/ADR-002-content-addressed-blobs-and-sync-isolation.md) · [ADR-003](docs/adr/ADR-003-idempotent-sink-and-two-key-publish.md) · [ADR-004](docs/adr/ADR-004-thin-ui-api-contract-and-one-email-rule.md)
