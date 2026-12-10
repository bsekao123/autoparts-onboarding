# Incident Response Runbook

Step-by-step triage and recovery procedures for the six primary operational incidents in the AutoParts.com supplier onboarding pipeline.

---

## Incident 1: SQLite WAL Lock or Cloud-Sync Folder Violation (`tasks.py doctor`)
- **Symptoms:** `database is locked`, `.db-wal` corruption, or `python3 tasks.py doctor` failing with a cloud-sync path error (`OneDrive`, `Google Drive`, `Dropbox`, `iCloud`).
- **Root Cause (`ADR-002`):** `ONBOARD_DATA_DIR` was pointed inside a desktop cloud-synced folder, or a crashed process left uncheckpointed WAL frames.
- **Resolution:**
  1. Move `DATA_DIR` to a local non-synced filesystem path (e.g., `/var/lib/autoparts/onboard_data` or `/tmp/onboard_data`) and export `ONBOARD_DATA_DIR=<local_path>`.
  2. Run `python3 tasks.py doctor` and confirm `OK` (`sqlite_journal_mode=wal`, `data_dir_isolated=true`).
  3. Run `PYTHONPATH=onboarding-pipeline python3 -m onboard gc --keep-last 5 --data-dir "$ONBOARD_DATA_DIR"` to execute `PRAGMA wal_checkpoint(TRUNCATE);` and clean `.tmp` remnants.

---

## Incident 2: HTTP `413` Upload Abort (`> 50 MB`)
- **Symptoms:** `POST /api/uploads` returns `413` (`UploadSizeLimitError`) because the incoming stream exceeded `52,428,800` bytes (`50 MB`).
- **Root Cause (`ADR-002`):** Supplier exported an uncompressed multi-year dump, embedded images inside `.xlsx`, or exceeded `intake.max_upload_mb`.
- **Resolution:**
  1. Verify partial `.tmp` files were cleaned up automatically (or run `onboard gc --keep-last 5`).
  2. Ask the supplier to split the catalogue by brand/category or strip embedded spreadsheet images.
  3. If a legitimate feed exceeds 50 MB (up to the schema max of `250 MB`), update `intake.max_upload_mb` in the connector JSON and set `ONBOARD_MAX_UPLOAD_MB` accordingly.

---

## Incident 3: SPC Anomaly Alerts (`spc.*`)
- **Symptoms:** Gate 1 surfaces SPC Anomaly Badges:
  - `spc.price_outlier_10x` (unit price `>= 10x` feed median)
  - `spc.cliff_to_zero` (in-stock SKU share dropped `>= 80%`)
  - `spc.constant_qty_trap` (all `>= 20` SKUs report identical `qoh`, e.g., `999`)
  - `spc.sku_collapse` (total SKUs dropped `>= 50%` vs previous run)
  - `spc.distribution_drift` (median price shifted `>= 50%` vs previous run)
- **Resolution:**
  1. **Do not promote blindly.** Inspect affected lines via `GET /api/runs/{run_id}/findings`.
  2. For `spc.cliff_to_zero` or `spc.sku_collapse`, place the run on hold (`POST /api/runs/{run_id}/hold`) and verify the supplier's export job did not truncate.
  3. If a bad snapshot was already promoted, follow [Snapshot Rollback Runbook](snapshot-rollback.md) immediately.
  4. Send `GET /api/runs/{run_id}/one-email` to the supplier with exact line numbers and SPC metrics.

---

## Incident 4: Stale Stock (`gate1.stale_feed`) or `freshness.unverifiable` Holds
- **Symptoms:** Gate 1 blocks with `gate1.stale_feed` (feed age `> transport.stale_after_hours`) or warns/blocks with `freshness.unverifiable`.
- **Resolution:**
  1. Check `transport.stale_after_hours` and `gates.gate1.freshness_mode` (`strict` vs `warn_unverifiable`).
  2. If the feed is an XML file with a root timestamp attribute (e.g., `<catalog generated_at="...">`), ensure `intake.xml_root_timestamp_attr` is set, `"@generated_at": "feed_timestamp"` is in `mapping.field_map`, and `"lift_xml_root_timestamp"` is in `mapping.transforms`.
  3. **Goodhart Guard `GG-03`:** Never suppress `freshness.unverifiable` on feeds without timestamps; request a timestamp column from the supplier.

---

## Incident 5: Staging Disk Bloat (`onboard gc` & `POST /api/ops/gc`)
- **Symptoms:** `DATA_DIR/staging/` or `DATA_DIR/uploads/.tmp/` grows large after many test or failed runs.
- **Resolution:**
  ```bash
  # CLI garbage collection + WAL truncate
  PYTHONPATH=onboarding-pipeline python3 -m onboard gc --keep-last 5 --data-dir <dir>

  # Or via HTTP API
  curl -s -X POST http://127.0.0.1:8000/api/ops/gc \
    -H 'Content-Type: application/json' \
    -d '{"keep_last": 5}'
  ```
  Note: Content-addressed blobs in `DATA_DIR/uploads/<sha256[:2]>/` are deduplicated and preserved for forensic `onboard explain` lineage.

---

## Incident 6: Goodhart Guard Violation Alerts (`GG-01` – `GG-04`)
- **Symptoms:** `onboard metrics` or `GET /api/ops/metrics` reports `goodhart_guards.overall_status != "ENFORCED"` or `violation_count > 0`.
- **Guards:**
  - `GG-01` (`forbid_generic_fitment_padding`): Generic/universal fitment padded to inflate `aces_fitment_coverage_pct`.
  - `GG-02` (`forbid_critical_gate_waivers`): Attempted promotion or waiver of a `CRITICAL` Gate 1/2 block.
  - `GG-03` (`forbid_hiding_freshness_unverifiable`): Suppressed `freshness.unverifiable` warning.
  - `GG-04` (`forbid_raw_feed_llm_leakage`): `llm_max_sample_rows > 5` or unmasked raw rows sent to LLM mapper.
- **Resolution:**
  1. Halt promotion of the offending connector/run immediately.
  2. Audit the connector JSON (`connector.schema.json`) and `python3 tasks.py lint` output.
  3. Remediate the violating configuration and re-run `onboard metrics` until `violation_count == 0`.
