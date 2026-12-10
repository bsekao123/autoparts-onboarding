# Class E Playbook — Independent Retailer Spreadsheets (`.xlsx` / `.csv`)

**Supplier Class:** `E` (`intake.format = "xlsx"` or `"csv"`)  
**Reference Connector:** [fixtures/connectors/class-e.json](../../fixtures/connectors/class-e.json)

---

## 1. Commercial Outcome
Enable low-tech independent garages and regional retailers to self-diagnose spreadsheets locally (**Zero-Upload Client-Side Preflight Mode** + downloadable Class-E template) and onboard multi-tab `.xlsx` workbooks cleanly without engineering intervention (`Custom Code Ratio = 0`).

---

## 2. Wire-Physics Hazards
1. **Multi-Sheet `.xlsx` Workbooks:** Suppliers often send workbooks with `Summary`, `Notes`, and `Inventory_2026` tabs. If `intake.sheet_name` is `null`, `POST /api/uploads` returns `requires_sheet_selection: true` and lists `sheets`. Operators must pick the target sheet in the Web UI or pass `--sheet Inventory_2026` in the CLI.
2. **Messy Unseen Headers:** Independent retailers rename columns (`"Qty Avail"`, `"Retail $"`, `"Car Year"`). Leave `require_human_confirmation_on_unseen: true` so the run pauses at `AWAITING_MAPPING_CONFIRMATION` (showing at most `5` masked sample rows) and persists approved mappings into `mapping_memory`.
3. **Standard Template & Zero-Upload Preflight:** Offer suppliers the standard Class-E template via `GET /api/templates/class-e` and direct them to the Web UI's **Zero-Upload Client-Side Preflight** tab before they email files.

---

## 3. Declarative Connector Blueprint (`connector.schema.json`)
```json
{
  "schema_version": "1.0",
  "connector_id": "conn_class_e_spreadsheet",
  "supplier_id": "sup_independent_garage_xlsx",
  "supplier_name": "Summit Independent Auto Parts",
  "supplier_class": "E",
  "config_version": "1.0.0",
  "transport": {
    "type": "gdrive_edge",
    "endpoint": "https://drive.google.com/drive/folders/class-e-template-inbox",
    "credentials_ref": "env:GDRIVE_EDGE_SERVICE_TOKEN",
    "cadence_hours": 168,
    "stale_after_hours": 336
  },
  "intake": {
    "format": "xlsx",
    "encoding": "auto",
    "delimiter": null,
    "has_header": true,
    "sheet_name": "Inventory_2026",
    "xml_record_tag": null,
    "xml_root_timestamp_attr": null,
    "json_records_path": null,
    "max_upload_mb": 50
  },
  "mapping": {
    "field_map": {
      "part_number": "part_number",
      "brand": "brand",
      "qoh": "qoh",
      "unit_price": "unit_price",
      "core_charge": "core_charge",
      "aces_year": "aces_year",
      "aces_make": "aces_make",
      "aces_model": "aces_model",
      "aces_engine": "aces_engine"
    },
    "brand_aliases": {},
    "transforms": [
      "trim_whitespace",
      "normalize_brand_part",
      "parse_decimal_price",
      "isolate_core_charge",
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
      "constant_qty_trap_min_rows": 15,
      "cliff_to_zero_drop_pct": 85.0,
      "sku_collapse_drop_pct": 50.0
    },
    "gate2": {
      "min_aces_fitment_coverage_pct": 80.0,
      "pies_required_fields": ["part_number", "brand", "unit_price"],
      "atp_safety_buffer": 3,
      "require_core_charge_isolation": true,
      "duplicate_brand_sku_policy": "block"
    }
  },
  "sink": {
    "type": "file",
    "target_ref": "published/sup_independent_garage_xlsx/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 5
  },
  "metadata": {
    "active_bottleneck_id": "B-03",
    "commercial_outcome": "Onboard low-tech independent retailers via multi-sheet XLSX template with explicit sheet selection and preflight validation.",
    "abstraction_rung": 4
  }
}
```

---

## 4. CLI & Web UI / API Walkthrough
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  /path/to/garage_inventory.xlsx \
  --connector fixtures/connectors/class-e.json \
  --sheet Inventory_2026 \
  --data-dir /tmp/onboard_data
```
- **Web UI / API:**
  1. Download template: `GET /api/templates/class-e`.
  2. Upload `.xlsx` via `POST /api/uploads` -> pick sheet if `requires_sheet_selection: true`.
  3. If `status == "AWAITING_MAPPING_CONFIRMATION"`, confirm unseen headers via `POST /api/runs/{run_id}/mappings/confirm` (`save_to_memory: true`).
  4. Inspect findings & publish via `POST /api/runs/{run_id}/publish`.

---

## 5. Gate 1 & Gate 2 Thresholds
- **Gate 1:** `freshness_mode: "warn_unverifiable"`, `constant_qty_trap_min_rows: 15`, `cliff_to_zero_drop_pct: 85.0%`.
- **Gate 2:** `min_aces_fitment_coverage_pct: 80.0%`, `atp_safety_buffer: 3` (higher safety buffer for manual weekly spreadsheets).

---

## 6. Escalation & One-Email Action
If a Class E retailer submits an unformatted spreadsheet with missing ACES columns (`aces_year`, `aces_make`, `aces_model`), send the **One-Email Diagnostic** (`GET /api/runs/{run_id}/one-email`) together with the downloadable Class-E template link (`/api/templates/class-e`).
