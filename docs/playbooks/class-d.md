# Class D Playbook — Legacy Flat Files (Pipe / Tab / Fixed-Width)

**Supplier Class:** `D` (`intake.format = "flat_file"`)  
**Reference Connector:** [fixtures/connectors/class-d.json](../../fixtures/connectors/class-d.json)

---

## 1. Commercial Outcome
Catch **100% of legacy flat-file defects on the very first upload**—mojibake, negative quantities, zero prices, blank brands, 10x price outliers, duplicate SKUs, and `0%` ACES fitment—and return a single line-numbered **One-Email Diagnostic** instead of weeks of back-and-forth emails.

---

## 2. Wire-Physics Hazards
1. **CRLF (`\r\n`) & `cp1252` Mojibake:** Legacy mainframe/AS400 exports use `\r\n` line endings and Windows-1252 bytes (`Ã©`, `â€™`, `\ufffd`). Set `intake.encoding: "auto"` so Gate 1 logs `gate1.encoding_mojibake` with exact line numbers.
2. **Leading-Zero Part Numbers:** Never strip leading zeros on part numbers unless explicitly required; `normalize_brand_part` preserves alphanumeric part identity while normalizing casing/punctuation.
3. **Seeded 6-Defect + 0% Fitment Triage Pattern:** On legacy Class D feeds, expect Gate 1 `BLOCK` (`4` critical / `2` warning) *plus* Gate-2-only finding `gate2.aces_fitment_coverage` (`0% fitment coverage`). Both are surfaced together by the One-Email Rule.

---

## 3. Declarative Connector Blueprint (`connector.schema.json`)
```json
{
  "schema_version": "1.0",
  "connector_id": "conn_class_d_legacy_flat",
  "supplier_id": "sup_heritage_flatfile",
  "supplier_name": "Heritage Auto Supply Legacy Feed",
  "supplier_class": "D",
  "config_version": "1.0.0",
  "transport": {
    "type": "upload",
    "endpoint": null,
    "credentials_ref": null,
    "cadence_hours": 24,
    "stale_after_hours": 72
  },
  "intake": {
    "format": "flat_file",
    "encoding": "auto",
    "delimiter": "|",
    "has_header": true,
    "sheet_name": null,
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
      "description": "description",
      "interchange_part": "interchange_part"
    },
    "brand_aliases": {
      "STD": "STANDARD",
      "CARD": "CARDONE"
    },
    "transforms": [
      "strip_bom",
      "trim_whitespace",
      "normalize_brand_part",
      "parse_decimal_price",
      "isolate_core_charge",
      "coerce_int_qty"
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
    "target_ref": "published/sup_heritage_flatfile/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 5
  },
  "metadata": {
    "active_bottleneck_id": "B-01",
    "commercial_outcome": "Catch legacy flat-file defects (mojibake, zero price, negative qty, blank brands, 0% fitment) in a single diagnostic email.",
    "abstraction_rung": 2
  }
}
```

---

## 4. CLI & Web UI / API Walkthrough
```bash
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  /path/to/legacy_feed.txt \
  --connector fixtures/connectors/class-d.json \
  --data-dir /tmp/onboard_data
# Expected exit code: 1 (BLOCK) when critical defects or 0% fitment are present
```
- **Web UI / API:** Upload flat file via `POST /api/uploads`, run via `POST /api/runs`, inspect both Gate 1 line-numbered defects and `gate2_only_findings` (`0%` ACES fitment) + SPC Anomaly Badges (`spc.price_outlier_10x`) in `GET /api/runs/{run_id}/findings`.

---

## 5. Gate 1 & Gate 2 Thresholds
- **Gate 1:** `max_blank_brand_pct: 5.0%`, `price_outlier_median_multiple: 10.0`, `freshness_mode: "warn_unverifiable"` (never hidden, per `GG-03`).
- **Gate 2:** `min_aces_fitment_coverage_pct: 80.0%`, `duplicate_brand_sku_policy: "block"`.

---

## 6. Escalation & One-Email Action
Never waive `CRITICAL` Gate 1/2 blocks (**Goodhart Guard `GG-02`**). Click **Copy One-Email Supplier Diagnostic** (`GET /api/runs/{run_id}/one-email`) and send the complete line-numbered defect list + ACES fitment requirement in one email.
