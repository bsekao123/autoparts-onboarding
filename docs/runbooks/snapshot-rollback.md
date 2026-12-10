# Snapshot Rollback Runbook (`rollback`)

Use this runbook when a promoted supplier catalogue snapshot (`PUBLISHED`) introduces bad pricing, unexpected `spc.cliff_to_zero` / `spc.sku_collapse` regressions, or downstream search issues and must be reverted immediately to a known-good prior snapshot.

---

## 1. Exact Triggers
- A promoted snapshot causes customer checkout errors, wrong core charges, or unexpected stockouts on AutoParts.com.
- Post-publish review reveals a `WARN` feed (`spc.distribution_drift`, `spc.sku_collapse`, or `spc.cliff_to_zero`) was promoted prematurely.
- A supplier requests an immediate revert to their previous catalogue state.

---

## 2. Pre-Checks Before Rollback
1. **Identify the target `snapshot_id`:**
   - Check the current Forensic Audit Receipt (`GET /api/runs/{run_id}/receipt`) for `parent_snapshot_id` or `snapshot_id` of the last known-good `PUBLISHED` run.
   - Confirm `rollback_available: true`.
2. **Verify operator identity (Two-Key Rule `ADR-003`):**
   - `approved_by` **must** be a non-empty human operator identifier (e.g., `"jane.operator"`). `"system"` is rejected (`409` / `SinkGateError`).

---

## 3. Execute Rollback

### Option A — Web UI One-Click Rollback
1. Open the run's **Forensic Audit Receipt** panel in the AutoParts.com Web UI (`http://127.0.0.1:8000`).
2. Enter your human operator name (`approved_by`) and rollback reason.
3. Click **Snapshot Rollback** to invoke `POST /api/snapshots/{snapshot_id}/rollback`.

### Option B — HTTP API (`curl` / Python)
```bash
curl -s -X POST http://127.0.0.1:8000/api/snapshots/<target_snapshot_id>/rollback \
  -H 'Content-Type: application/json' \
  -d '{
    "approved_by": "jane.operator",
    "reason": "Revert accidental price drift; restoring prior verified snapshot."
  }'
```
Expected `200 OK` response:
```json
{
  "rollback_snapshot_id": "...",
  "target_snapshot_id": "<target_snapshot_id>",
  "supplier_id": "...",
  "restored_sku_count": 120,
  "receipt_sha256": "...",
  "approved_by": "jane.operator",
  "created_at": "2026-12-10T21:00:00Z"
}
```

---

## 4. Post-Rollback Verification
1. **Verify `ROLLBACK` Forensic Audit Receipt & `active.json`:**
   - Confirm `DATA_DIR/published/<supplier_id>/active.json` now reflects `target_snapshot_id` and `restored_sku_count`.
   - Confirm `publish_snapshots` in `onboard.db` recorded a new `ROLLBACK` row with `parent_snapshot_id = target_snapshot_id` and a non-empty `receipt_sha256`.
2. **Verify SKU Lineage (`onboard explain <supplier> <sku>`):**
   ```bash
   PYTHONPATH=onboarding-pipeline python3 -m onboard explain <supplier_id> <sample_sku> --data-dir <dir> --json
   ```
   Or via HTTP:
   ```bash
   curl -s http://127.0.0.1:8000/api/explain/<supplier_id>/<sample_sku>
   ```
   Confirm `publish.active_supplier_snapshot.snapshot_id` matches the restored state.
3. **Place Bad Run on Hold & Notify Supplier:**
   - Hold the bad run (`POST /api/runs/{bad_run_id}/hold`) and send the One-Email Diagnostic (`GET /api/runs/{bad_run_id}/one-email`).
