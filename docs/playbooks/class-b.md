# Class B Playbook — Major ERP Exports (CSV / TSV)

**Supplier Class:** `B` (`intake.format = "csv"` or `"tsv"`)  
**Reference Connector:** [fixtures/connectors/class-b.json](../../fixtures/connectors/class-b.json)

---

## 1. Commercial Outcome
Normalize major ERP exports (`MFG_ITEM_NO`, `AAIA_BRAND`, `CORE_DEPOSIT`, `SUPERSEDED_BY_SKU`) with **core charges isolated** from `unit_price`, **brand aliases** resolved (`"AC DELCO" -> "ACDELCO"`), and **supersessions flagged**—preventing margin leakage and dead-SKU orders on AutoParts.com.

---

## 2. Wire-Physics Hazards
1. **UTF-8 BOM (`\xef\xbb\xbf`) & `cp1252` Exports:** Windows ERP exports frequently prepend a UTF-8 BOM to the first column header (`\ufeffMFG_ITEM_NO`). Always set `intake.encoding: "utf-8-sig"` and include `"strip_bom"` in `mapping.transforms`.
2. **Brand & Part-Number Punctuation Drift:** ERP systems mix `"FEL-PRO"` vs `"FELPRO"` or `"AC DELCO"` vs `"ACDELCO"`. Populate `mapping.brand_aliases` and include `"normalize_brand_part"`.
3. **Core Deposit & Supersession Leakage:** Always map `CORE_DEPOSIT -> core_charge` with `"isolate_core_charge"`, and `SUPERSEDED_BY_SKU -> supersession_part` with `"flag_supersession"`.

---

## 3. Declarative Connector Blueprint (`connector.schema.json`)
```json
{
  "schema_version": "1.0",
  "connector_id": "conn_class_b_erp",
  "supplier_id": "sup_apex_erp_national",
  "supplier_name": "Apex National Auto ERP",
  "supplier_class": "B",
  "config_version": "1.0.0",
  "transport": {
    "type": "sftp",
    "endpoint": "sftp://erp.apex-national.example.com/exports/autoparts",
    "credentials_ref": "env:APEX_ERP_SFTP_PASSWORD",
    "cadence_hours": 6,
    "stale_after_hours": 24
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
      "MFG_ITEM_NO": "part_number",
      "AAIA_BRAND": "brand",
      "WHSE_ON_HAND_QTY": "qoh",
      "JOBBER_UNIT_COST": "unit_price",
      "MSRP_LIST": "list_price",
      "CORE_DEPOSIT": "core_charge",
      "UPC_EAN_14": "gtin",
      "PIES_PartTerminology": "pies_category",
      "SUPERSEDED_BY_SKU": "supersession_part",
      "EXPORT_TS_UTC": "feed_timestamp"
    },
    "brand_aliases": {
      "AC DELCO": "ACDELCO",
      "FEL-PRO": "FELPRO"
    },
    "transforms": [
      "strip_bom",
      "trim_whitespace",
      "normalize_brand_part",
      "parse_decimal_price",
      "isolate_core_charge",
      "coerce_int_qty",
      "flag_supersession"
    ],
    "require_human_confirmation_on_unseen": true,
    "llm_max_sample_rows": 5
  },
  "gates": {
    "gate1": {
      "max_blank_brand_pct": 5.0,
      "price_outlier_median_multiple": 10.0,
      "freshness_mode": "strict",
      "constant_qty_trap_min_rows": 25,
      "cliff_to_zero_drop_pct": 80.0,
      "sku_collapse_drop_pct": 50.0
    },
    "gate2": {
      "min_aces_fitment_coverage_pct": 85.0,
      "pies_required_fields": ["part_number", "brand", "unit_price", "gtin"],
      "atp_safety_buffer": 2,
      "require_core_charge_isolation": true,
      "duplicate_brand_sku_policy": "block"
    }
  },
  "sink": {
    "type": "file",
    "target_ref": "published/sup_apex_erp_national/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 10
  },
  "metadata": {
    "active_bottleneck_id": "B-04",
    "commercial_outcome": "Isolate core deposits and flag supersessions on major ERP feeds to prevent margin leakage and dead-SKU orders.",
    "abstraction_rung": 2
  }
}
```

---

## 4. CLI & Web UI / API Walkthrough
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  /path/to/erp_export.csv \
  --connector fixtures/connectors/class-b.json \
  --data-dir /tmp/onboard_data
```
- **Web UI / API:** Upload CSV via `POST /api/uploads`, run via `POST /api/runs`, confirm any unseen ERP headers (`POST /api/runs/{run_id}/mappings/confirm`) so `mapping_memory` caches them for `0` LLM calls on future drops, then publish with `POST /api/runs/{run_id}/publish`.

---

## 5. Gate 1 & Gate 2 Thresholds
- **Gate 1:** `freshness_mode: "strict"`, `stale_after_hours: 24`, `constant_qty_trap_min_rows: 25`, `max_blank_brand_pct: 5.0%`.
- **Gate 2:** `min_aces_fitment_coverage_pct: 85.0%`, `pies_required_fields: ["part_number", "brand", "unit_price", "gtin"]`, `atp_safety_buffer: 2`, `require_core_charge_isolation: true`.

---

## 6. Escalation & One-Email Action
When `gate2.duplicate_brand_sku` (after alias normalization) or `gate2.self_supersession` triggers, export `GET /api/runs/{run_id}/one-email` so the supplier's ERP team can deduplicate colliding `AAIA_BRAND + MFG_ITEM_NO` rows and fix circular supersessions in one export patch.
