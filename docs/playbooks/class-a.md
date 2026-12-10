# Class A Playbook — Nexpart / Warehouse Distributor XML

**Supplier Class:** `A` (`intake.format = "xml"`)  
**Reference Connector:** [fixtures/connectors/class-a.json](../../fixtures/connectors/class-a.json)

---

## 1. Commercial Outcome
Keep high-velocity warehouse distributor inventory (brakes, alternators, starters) fresh within a **4-hour cadence** with **>=90% ACES fitment coverage** so customers searching Year/Make/Model on AutoParts.com see accurate Available-to-Promise (`ATP`) stock and zero oversells.

---

## 2. Wire-Physics Hazards
1. **Nested XML Wrapper Elements:** Feeds often wrap `<part>` records inside `<catalog><header>...</header><items>...</items></catalog>`. Setting `intake.xml_record_tag: null` triggers **distinct-child-tag scoring** (selecting the repeating element with the most distinct child tags, never raw element count).
2. **Root-Level Timestamp Attributes:** Nexpart XML frequently places `generated_at="2026-12-10T12:00:00Z"` on the root `<catalog>` element rather than each `<part>` row. Set `intake.xml_root_timestamp_attr: "generated_at"`, map `"@generated_at": "feed_timestamp"`, and include `"lift_xml_root_timestamp"` in `mapping.transforms`. Otherwise `freshness.unverifiable` fires.
3. **Core Deposits & ATP Safety Buffer:** Remanufactured SKUs include refundable core charges; always include `"isolate_core_charge"` and `"compute_atp_buffer"` (`atp_safety_buffer: 2`).

---

## 3. Declarative Connector Blueprint (`connector.schema.json`)
```json
{
  "schema_version": "1.0",
  "connector_id": "conn_class_a_nexpart",
  "supplier_id": "sup_nexpart_midwest",
  "supplier_name": "Midwest Nexpart Distribution",
  "supplier_class": "A",
  "config_version": "1.0.0",
  "transport": {
    "type": "sftp",
    "endpoint": "sftp://feeds.nexpart-midwest.example.com/outbound",
    "credentials_ref": "env:NEXPART_MIDWEST_SFTP_KEY",
    "cadence_hours": 4,
    "stale_after_hours": 12
  },
  "intake": {
    "format": "xml",
    "encoding": "utf-8",
    "delimiter": null,
    "has_header": true,
    "sheet_name": null,
    "xml_record_tag": null,
    "xml_root_timestamp_attr": "generated_at",
    "json_records_path": null,
    "max_upload_mb": 50
  },
  "mapping": {
    "field_map": {
      "part_number": "part_number",
      "brand": "brand",
      "qoh": "qoh",
      "atp": "atp",
      "unit_price": "unit_price",
      "core_charge": "core_charge",
      "description": "description",
      "aces_fitment_id": "aces_fitment_id",
      "@generated_at": "feed_timestamp"
    },
    "brand_aliases": {
      "BREMBO NORTH AMERICA": "BREMBO",
      "ROBERT BOSCH": "BOSCH"
    },
    "transforms": [
      "trim_whitespace",
      "lift_xml_root_timestamp",
      "normalize_brand_part",
      "isolate_core_charge",
      "compute_atp_buffer",
      "split_aces_pies"
    ],
    "require_human_confirmation_on_unseen": true,
    "llm_max_sample_rows": 5
  },
  "gates": {
    "gate1": {
      "max_blank_brand_pct": 2.0,
      "price_outlier_median_multiple": 10.0,
      "freshness_mode": "strict",
      "constant_qty_trap_min_rows": 20,
      "cliff_to_zero_drop_pct": 80.0,
      "sku_collapse_drop_pct": 50.0
    },
    "gate2": {
      "min_aces_fitment_coverage_pct": 90.0,
      "pies_required_fields": ["part_number", "brand", "unit_price", "description"],
      "atp_safety_buffer": 2,
      "require_core_charge_isolation": true,
      "duplicate_brand_sku_policy": "block"
    }
  },
  "sink": {
    "type": "file",
    "target_ref": "published/sup_nexpart_midwest/active.json",
    "require_two_key_approval": true,
    "retention_keep_last": 5
  },
  "metadata": {
    "active_bottleneck_id": "B-02",
    "commercial_outcome": "Keep Nexpart XML fitment and ATP stock fresh within 4 hours so high-velocity brake and alternator SKUs convert in YMM search.",
    "abstraction_rung": 3
  }
}
```

---

## 4. CLI & Web UI / API Walkthrough
```bash
# CLI run
ONBOARD_LLM_ENABLED=0 PYTHONPATH=onboarding-pipeline python3 -m onboard run \
  fixtures/feeds/class-a-nexpart.xml \
  --connector fixtures/connectors/class-a.json \
  --data-dir /tmp/onboard_data
```
- **Web UI / API:** Upload XML via `POST /api/uploads` (`detected_format: "xml"`), start run via `POST /api/runs`, watch SSE stages on `GET /api/runs/{run_id}/events`, inspect `GET /api/runs/{run_id}/findings`, and publish via `POST /api/runs/{run_id}/publish` with `approved_by` and `idempotency_key`.

---

## 5. Gate 1 & Gate 2 Thresholds
- **Gate 1:** `freshness_mode: "strict"` (`freshness.unverifiable` is `CRITICAL` if `@generated_at` is missing), `stale_after_hours: 12`, `max_blank_brand_pct: 2.0%`.
- **Gate 2:** `min_aces_fitment_coverage_pct: 90.0%`, `atp_safety_buffer: 2`, `require_core_charge_isolation: true`, `duplicate_brand_sku_policy: "block"`.

---

## 6. Escalation & One-Email Action
If Gate 1 or Gate 2 returns `BLOCK` (e.g., `gate1.stale_feed` or `gate2.aces_fitment_coverage < 90%`), do **not** send partial feedback. Click **Copy One-Email Supplier Diagnostic** in the UI (or fetch `GET /api/runs/{run_id}/one-email`) to send all line-numbered XML defects and missing ACES fitment counts in a single message.
