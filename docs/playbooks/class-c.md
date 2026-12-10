# Class C Playbook — Custom REST / JSON APIs

**Supplier Class:** `C` (`intake.format = "json"`)  
**Reference Connector:** [fixtures/connectors/class-c.json](../../fixtures/connectors/class-c.json)

---

## 1. Commercial Outcome
Ingest nested JSON API payloads (`inventory.items`), coerce mixed numeric/string prices safely, track `supersession_part` updates, and block null-fitment SKUs before they enter live Year/Make/Model search on AutoParts.com.

---

## 2. Wire-Physics Hazards
1. **Nested JSON Envelope:** REST APIs rarely return a bare top-level array; they wrap records under metadata envelopes like `{"generated_at": "...", "inventory": {"items": [...]}}`. Set `intake.json_records_path` (e.g., `"inventory.items"`).
2. **Credential Hygiene (`env:VAR_NAME`):** Never embed bearer tokens or API keys in connector JSON. Use `"credentials_ref": "env:VELOCITY_API_BEARER_TOKEN"`.
3. **Mixed JSON Types (`int` / `float` / `str`):** JSON feeds often mix `"19.99"` strings with `19.99` numbers or `null` fitment fields. Always include `"parse_decimal_price"` and `"coerce_int_qty"` in `mapping.transforms`.

---

## 3. Declarative Connector Blueprint (`connector.schema.json`)
```json
{
  "schema_version": "1.0",
  "connector_id": "conn_class_c_rest_api",
  "supplier_id": "sup_velocity_custom_api",
  "supplier_name": "Velocity Performance Parts API",
  "supplier_class": "C",
  "config_version": "1.0.0",
  "transport": {
    "type": "rest",
    "endpoint": "https://api.velocity-perf.example.com/v2/catalog/export",
    "credentials_ref": "env:VELOCITY_API_BEARER_TOKEN",
    "cadence_hours": 2,
    "stale_after_hours": 8
  },
  "intake": {
    "format": "json",
    "encoding": "utf-8",
    "delimiter": null,
    "has_header": true,
    "sheet_name": null,
    "xml_record_tag": null,
    "xml_root_timestamp_attr": null,
    "json_records_path": "inventory.items",
    "max_upload_mb": 50
  },
  "mapping": {
    "field_map": {
      "sku": "part_number",
      "brand": "brand",
      "qoh": "qoh",
      "atp": "atp",
      "unit_price": "unit_price",
      "core_charge": "core_charge",
      "aces_fitment_id": "aces_fitment_id",
      "supersession_part": "supersession_part"
    },
    "brand_aliases": {},
    "transforms": [
      "trim_whitespace",
      "normalize_brand_part",
      "parse_decimal_price",
      "isolate_core_charge",
      "compute_atp_buffer",
      "flag_supersession"
    ],
    "require_human_confirmation_on_unseen": true,
    "llm_max_sample_rows": 5
  },
  "gates": {
    "gate1": {
      "max_blank_brand_pct": 1.0,
      "price_outlier_median_multiple": 10.0,
      "freshness_mode": "warn_unverifiable",
      "constant_qty_trap_min_rows": 20,
      "cliff_to_zero_drop_pct": 75.0,
      "sku_collapse_drop_pct": 40.0
    },
    "gate2": {
      "min_aces_fitment_coverage_pct": 80.0,
      "pies_required_fields": ["part_number", "brand", "unit_price"],
      "atp_safety_buffer": 1,
      "require_core_charge_isolation": true,
      "duplicate_brand_sku_policy": "block"
    }
  },
  "sink": {
    "type": "file",
    "target_ref": "published/sup_velocity_custom_api/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 5
  },
  "metadata": {
    "active_bottleneck_id": "B-06",
    "commercial_outcome": "Coerce mixed numeric/string JSON prices and block null-fitment SKUs before they enter live YMM search.",
    "abstraction_rung": 4
  }
}
```

---

## 4. CLI & Web UI / API Walkthrough
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  /path/to/api_export.json \
  --connector fixtures/connectors/class-c.json \
  --data-dir /tmp/onboard_data
```
- **Web UI / API:** Upload JSON payload via `POST /api/uploads`, run via `POST /api/runs`, inspect `GET /api/runs/{run_id}/findings` for `spc.sku_collapse` (sensitive `40%` threshold for paginated APIs) or `gate2.aces_fitment_coverage`, and promote via `POST /api/runs/{run_id}/publish`.

---

## 5. Gate 1 & Gate 2 Thresholds
- **Gate 1:** `max_blank_brand_pct: 1.0%`, `freshness_mode: "warn_unverifiable"`, `cliff_to_zero_drop_pct: 75.0%`, `sku_collapse_drop_pct: 40.0%` (catches broken API pagination early).
- **Gate 2:** `min_aces_fitment_coverage_pct: 80.0%`, `atp_safety_buffer: 1`, `require_core_charge_isolation: true`.

---

## 6. Escalation & One-Email Action
If `spc.sku_collapse` fires (`>= 40%` drop), suspect truncated API pagination on the supplier's `/catalog/export` endpoint. Place the run on hold (`POST /api/runs/{run_id}/hold`) and send `GET /api/runs/{run_id}/one-email` to the supplier's API engineering contact.
