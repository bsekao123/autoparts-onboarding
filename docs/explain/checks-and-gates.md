# Checks & Gates Plain-Language Explainer (`gate1.*`, `spc.*`, `gate2.*`)

Every validation check in `onboarding-pipeline/onboard/checks/` exists to protect a concrete commercial outcome on AutoParts.com. This guide pairs **every check ID** with a plain-language explanation, a memorable analogy, its commercial impact, and exact remediation.

---

## 1. Two-Gate Architecture Overview

| Gate | Purpose | Analogy |
| :--- | :--- | :--- |
| **Gate 1 (`gate1.*`, `freshness.*`, `spc.*`)** | Raw wire-level, schema, freshness, and statistical sanity checks before normalization. | **Receiving Dock Inspection:** Before unpacking pallets into warehouse bins, count the boxes, check the expiration date on the manifest, and flag if a $20 brake pad is suddenly billed at $2,000. |
| **Gate 2 (`gate2.*`)** | Canonical catalogue validation via identity mapping on normalized rows (ACES fitment, PIES specs, Brand+SKU collisions, core charges). | **Counter Fitment Test:** Even if a box arrived undamaged, does the key actually have teeth cut for a specific car's Year/Make/Model/Engine, and is the refundable core deposit kept separate from the part price? |

> **One-Email Rule (`ADR-004`):** Even when Gate 1 returns `BLOCK`, Gate 2 still evaluates the normalized rows so the supplier receives every line-numbered structural defect, SPC anomaly, and missing ACES fitment gap in a single diagnostic email.

---

## 2. Gate 1 Structural & Freshness Checks (`gate1_checks.py`)

### `gate1.empty_feed`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** The uploaded file parsed to zero data rows (header-only or empty payload).
- **Analogy:** *An empty delivery truck pulling up to the loading dock with a signed manifest.*
- **Commercial Impact:** Promoting an empty feed would wipe out or stall a supplier's active inventory.
- **Remediation:** Verify the supplier's export query, `intake.xml_record_tag` / `intake.json_records_path`, or `.xlsx` `sheet_name`, then re-export a populated feed.

### `gate1.encoding_mojibake`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** Garbled character sequences (such as `Ã©`, `â€™`, `Â `, or `\ufffd`) were detected when decoding text (typically `cp1252` bytes decoded as UTF-8 or double-encoded text).
- **Analogy:** *A smudged shipping label where "Citroën" prints as "CitroÃ«n"—the part is still in the box, but customers searching the site can't read it.*
- **Commercial Impact:** Corrupts product titles/descriptions in AutoParts.com search and breaks brand/attribute matching.
- **Remediation:** Set `intake.encoding` in the connector JSON (e.g., `"cp1252"` or `"auto"`) or ask the supplier to export clean UTF-8 without Windows-1252 double-encoding.

### `gate1.negative_qty`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** One or more rows report a negative `qoh` (quantity on hand `< 0`).
- **Analogy:** *Claiming you have `-5` alternators on the shelf—you cannot ship negative metal.*
- **Commercial Impact:** Corrupts ATP inventory math and triggers oversell/backorder cancellations.
- **Remediation:** Fix the supplier's ERP export (clamp backordered/negative allocations to `0` at source) at the reported `line_number`.

### `gate1.non_positive_price`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** `unit_price` is missing, non-numeric, `0.00`, or negative (`<= 0`).
- **Analogy:** *Putting a "$0.00" or "-$15.00" sticker on a brake rotor on the showroom floor.*
- **Commercial Impact:** Listing $0 or negative-price parts causes immediate financial loss or checkout failures.
- **Remediation:** Populate valid positive unit prices (`> 0`) for every reported line before re-submitting (or isolate <=10% defective rows via `quarantine_invalid_rows`).

### `gate1.missing_part_number`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** The required `part_number` field is blank or missing on one or more rows.
- **Analogy:** *A blank shipping invoice with a price and a manufacturer name, but no part number to pull off the warehouse rack.*
- **Commercial Impact:** Without a part number, a row cannot form a canonical `Brand + Part-Number` SKU key or link to ACES/PIES catalog records.
- **Remediation:** Populate a non-empty `part_number` for every reported line (or isolate <=10% defective rows into `rejected_rows.csv` when `quarantine_invalid_rows` is enabled).

### `gate1.blank_brand`
- **Severity:** `CRITICAL` if blank percentage `> max_blank_brand_pct` (default `5.0%`), otherwise `WARNING`
- **Plain Language:** The `brand` field is empty on one or more rows.
- **Analogy:** *A box of spark plugs with no manufacturer logo—nobody knows whether it's Bosch, NGK, or a counterfeit.*
- **Commercial Impact:** Without a brand, `Brand + Part-Number` normalization cannot join to AutoParts.com's master catalogue, stranding the SKU.
- **Remediation:** Populate the `brand` column on all affected lines (`L18, L22`, etc.) or map the correct brand column in `mapping.field_map`.

### `gate1.duplicate_sku`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** The same normalized `(brand, part_number)` appears more than once in the raw feed.
- **Analogy:** *Two different price tags for the exact same part number in the same shipment—which one is the real price?*
- **Commercial Impact:** Causes non-deterministic last-write-wins overwrites in the live catalogue.
- **Remediation:** Deduplicate rows in the supplier export (or aggregate multi-warehouse rows with `warehouse_code` before export) at the reported `line_number` and `first_line_number`.

### `freshness.unverifiable`
- **Severity:** `CRITICAL` if `gates.gate1.freshness_mode == "strict"`, otherwise `WARNING` (`warn_unverifiable`)
- **Plain Language:** No valid `feed_timestamp` (or lifted XML `@generated_at`) was found in the feed, so inventory age cannot be verified.
- **Analogy:** *A carton of milk with no "Best By" date—it might be fresh from this morning, or it might have been sitting in the back room for three weeks.*
- **Commercial Impact:** **Goodhart Guard `GG-03`** forbids hiding this warning; unverifiable stock risks overselling out-of-date inventory.
- **Remediation:** Map a timestamp column to `feed_timestamp` or configure `intake.xml_root_timestamp_attr` + `lift_xml_root_timestamp`.

### `gate1.stale_feed`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** The newest `feed_timestamp` in the file is older than `transport.stale_after_hours`.
- **Analogy:** *A menu board advertising a sold-out dish from yesterday's dinner service.*
- **Commercial Impact:** Publishing stale inventory leads directly to customer order cancellations ("oversells") when stock is already depleted.
- **Remediation:** Trigger a fresh export from the supplier's ERP/API and verify clock/timezone formatting (`ISO-8601 UTC`).

### `gate1.cadence_overdue`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** When `warn_on_cadence_overdue` is enabled, the feed age exceeds `transport.cadence_hours` (though still within `stale_after_hours`).
- **Analogy:** *The morning parts van is 2 hours late—not spoiled yet, but the schedule is slipping.*
- **Commercial Impact:** Signals transport/cron degradation before a hard `gate1.stale_feed` outage occurs.
- **Remediation:** Check the supplier's scheduled SFTP/REST job health.

---

## 3. Gate 1 Statistical Process Control Checks (`spc.py`)

SPC checks detect feed-wide anomalies by comparing row distributions and historical run baselines without brittle hardcoded rules.

### `spc.price_outlier_10x`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** One or more `unit_price` values are `>= price_outlier_median_multiple` (default `10.0x`) the feed's median price.
- **Analogy:** *A $25 oil filter accidentally keyed in as $2,500 because someone missed a decimal point.*
- **Commercial Impact:** Destroys conversion on overpriced SKUs or signals a decimal/currency-shift bug in the supplier's export.
- **Remediation:** Inspect the flagged `unit_price` vs. `median_price` on the reported lines; confirm whether the SKU is legitimately high-value (e.g., crate engine) or a decimal error.

### `spc.constant_qty_trap`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** Across `>= constant_qty_trap_min_rows` (default `20`) rows, every single SKU reports the exact same `qoh` (e.g., `999` or `100`).
- **Analogy:** *A warehouse clerk writing "999" on every bin clipboard instead of actually counting what's on the shelf.*
- **Commercial Impact:** Masks true stockouts behind a fake placeholder constant, causing oversells.
- **Remediation:** Require real per-SKU inventory counts from the supplier ERP instead of a hardcoded placeholder quantity.

### `spc.sku_collapse`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** Total SKU count dropped by `>= sku_collapse_drop_pct` (default `50%`) compared to the supplier's previous run.
- **Analogy:** *A supplier usually delivers 10,000 parts every morning, and today's truck only has 800 boxes—half the catalogue fell off the manifest.*
- **Commercial Impact:** Usually indicates a truncated export, broken pagination, or accidental category filter that would delist thousands of active parts.
- **Remediation:** Hold promotion and confirm with the supplier that the export was not truncated before publishing.

### `spc.cliff_to_zero`
- **Severity:** `CRITICAL` if in-stock SKUs drop to `0`, otherwise `WARNING`
- **Plain Language:** The percentage of in-stock (`qoh > 0`) SKUs dropped by `>= cliff_to_zero_drop_pct` (default `80%`) compared to the previous run.
- **Analogy:** *Yesterday 95% of the warehouse shelves were stocked; today 99% suddenly read `0`—either the warehouse burned down or the inventory SQL join broke.*
- **Commercial Impact:** Zeroes out sellable inventory across AutoParts.com search if published blindly.
- **Remediation:** Verify the supplier's warehouse inventory feed before promoting; roll back via `snapshot-rollback` if already promoted.

### `spc.distribution_drift`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** The feed's median `unit_price` shifted by `>= distribution_drift_pct` (default `50%`) compared to the previous run.
- **Analogy:** *Every part in the catalog suddenly doubled in price overnight—did the supplier switch from wholesale cost to MSRP or from USD to MXN?*
- **Commercial Impact:** Protects against silent currency switches, cost-vs-MSRP column swaps, or bulk pricing corruption.
- **Remediation:** Confirm with the supplier whether a legitimate price-book update occurred or if `unit_price` was mapped to the wrong column.

---

## 4. Gate 2 Canonical & Fitment Checks (`gate2_checks.py`)

### `gate2.aces_fitment_coverage`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** The percentage of normalized SKUs carrying valid ACES Year/Make/Model/Engine fitment is below `gates.gate2.min_aces_fitment_coverage_pct` (default `80%`).
- **Analogy:** *A key with no teeth—you can put it on the shelf, but it won't start any car in AutoParts.com's Year/Make/Model search.*
- **Commercial Impact:** Parts without ACES fitment are invisible to vehicle-specific shoppers and drive high return rates. **Goodhart Guard `GG-01`** forbids padding generic/universal fitment to pass this check.
- **Remediation:** Map `aces_year`, `aces_make`, `aces_model`, `aces_engine`, or `aces_fitment_id` in `mapping.field_map`, or request ACES fitment data from the supplier in the One-Email Diagnostic.

### `gate2.pies_completeness`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** One or more SKUs are missing required PIES product specification fields listed in `gates.gate2.pies_required_fields` (default `["part_number", "brand", "unit_price"]`).
- **Analogy:** *A box with a fitment label ("Fits 2020 Honda Civic") but missing the weight, description, or barcode needed to ship and display it.*
- **Commercial Impact:** Degrades search facets, shipping weight calculations, and product detail pages.
- **Remediation:** Populate the missing PIES attributes (`gtin`, `description`, `weight_lbs`, `pies_category`) in the feed or connector mapping.

### `gate2.self_supersession`
- **Severity:** `WARNING` (`WARN`)
- **Plain Language:** A SKU lists itself (`part_number_norm == supersession_norm`) as its own replacement `supersession_part`.
- **Analogy:** *A road detour sign that points right back to the exact same closed intersection.*
- **Commercial Impact:** Creates infinite redirect loops in catalogue replacement lookups.
- **Remediation:** Clear self-referential `supersession_part` values or map the true replacement part number.

### `gate2.duplicate_brand_sku`
- **Severity:** `CRITICAL` if `duplicate_brand_sku_policy == "block"`, otherwise `WARNING`
- **Plain Language:** After normalization (`normalize_brand_part`: alias resolution, uppercase, punctuation stripping), two rows collide on the same `(brand_norm, part_number_norm)` key (e.g., `"AC DELCO"` + `"PF-48"` colliding with `"ACDELCO"` + `"PF48"`).
- **Analogy:** *Two boxes with slightly different spelling ("AC DELCO PF-48" and "ACDELCO PF48") that turn out to be the exact same oil filter once you strip the spaces and hyphens.*
- **Commercial Impact:** Causes duplicate listings or silent inventory overwrites in `staged_skus`.
- **Remediation:** Deduplicate at source or reconcile conflicting rows before promotion.

### `gate2.negative_core_charge`
- **Severity:** `CRITICAL` (`BLOCK`)
- **Plain Language:** When `require_core_charge_isolation` is `true`, a SKU reports a negative `core_charge` (`< 0`).
- **Analogy:** *Offering to pay the customer a negative refundable deposit on a remanufactured alternator core.*
- **Commercial Impact:** Corrupts checkout totals and core-return accounting.
- **Remediation:** Ensure `core_charge` is `>= 0` and isolated from `unit_price` via `isolate_core_charge`.
