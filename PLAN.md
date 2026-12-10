# Milestone M3 Execution Plan — Brand Extraction & Isolated 2-Variant Web App UI (`PLAN.md`)

**Milestone:** M3 — Brand Extraction & Isolated 2-Variant Web App UI  
**Baseline Commit:** `5cf8861` (M2 Walking Skeleton + Live Upload API — clean working tree)  
**Contract:** [AGENTS.md](AGENTS.md) v2.7 · [SPEC.md](SPEC.md) · [ui/api-contract.json](ui/api-contract.json)

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

* **`[A]` Commercial Outcome (`B-01`, Rung 4):** Give AutoParts.com onboarding operators and suppliers a live, branded, thin-client Web UI (`python3 -m onboard serve`) that turns raw `.csv`/`.xlsx`/`.xml`/`.json` uploads into instant 6-stage SSE progress, ACES/PIES fitment visibility, SPC anomaly detection, One-Email supplier diagnostics, and Two-Key idempotent publish/rollback—with zero duplicated validation logic in JavaScript.
* **`[S]` Speed:** Parallel Hydrogen (`medium`) fan-out across strictly disjoint paths (`scripts/extract_brand.py` + `ui/brand-tokens.json` + `ui/assets/` vs. `.fde/tmp/spike-a/` vs. `.fde/tmp/spike-b/` vs. `scripts/verify_ui.py`), sub-3s `verify_ui.py` inner feedback loops, and immediate scratch cleanup after promotion.
* **`[D]` Depth:** Byte-validated logo assets, resolved CSS custom property verification (`--brand-primary`, `--brand-accent`, `--brand-surface`, `--font-sans`, `--font-mono`), `node --check` JS syntax verification, zero console/nesting errors, live HTTP/SSE end-to-end CSV/XML/XLSX verification, and strict adherence to AST lint Rules 1–6.
* **`[R]` Range:** Surface cross-domain instruments directly in the UI—Theory of Constraints Ops queue/bottlenecks (`B-01`), SPC Anomaly Badges visually distinct from schema errors, One-Email Rule copyable supplier diagnostic, Zero-Upload Client-Side Preflight Mode + Class-E template download, and Two-Key Forensic Audit Receipt with one-click Snapshot Rollback.

---

## 2. Disjoint File Ownership & Parallel Swarm Waves

### Wave 1 (Parallel Hydrogen `medium` — Strictly Disjoint Paths)

| Worker Role | Model / Effort | Owned Paths (Write Allowed) | Forbidden Paths (Read-Only / Off-Limits) |
| :--- | :--- | :--- | :--- |
| **Brand Extractor Engineer** | `gemini-4-hydrogen` (`medium`) | `scripts/extract_brand.py`, `ui/brand-tokens.json`, `ui/assets/` | `ui/{index.html,styles.css,app.js,api-contract.json}`, `.fde/tmp/*`, `scripts/verify_ui.py`, `onboarding-pipeline/*`, `tasks.py` |
| **UI Spike-A Engineer (Command Workspace)** | `gemini-4-hydrogen` (`medium`) | `.fde/tmp/spike-a/{index.html,styles.css,app.js}` | `ui/*`, `.fde/tmp/spike-b/*`, `scripts/*`, `onboarding-pipeline/*`, `tests/*` |
| **UI Spike-B Engineer (Tabbed Workbench)** | `gemini-4-hydrogen` (`medium`) | `.fde/tmp/spike-b/{index.html,styles.css,app.js}` | `ui/*`, `.fde/tmp/spike-a/*`, `scripts/*`, `onboarding-pipeline/*`, `tests/*` |
| **Two-Tier UI Verifier Engineer** | `gemini-4-hydrogen` (`medium`) | `scripts/verify_ui.py` | `ui/*`, `.fde/tmp/*`, `scripts/extract_brand.py`, `onboarding-pipeline/*`, `tasks.py` |

### Wave 2 (Orchestrator Neon `high` — Benchmark, Promote & Wipe Spikes)
1. Inspect `ui/brand-tokens.json` summary (`<=10` lines) and verify extracted/fallback assets in `ui/assets/`.
2. Benchmark `.fde/tmp/spike-a/` and `.fde/tmp/spike-b/` against the M3 Evaluation Rubric:
   - Strict `<= 300 LOC` combined budget per sandbox (`index.html` + `styles.css` + `app.js`).
   - Full `ui/api-contract.json` coverage (all 16 endpoints wired cleanly, zero duplicated backend validation rules).
   - Two-tier `python3 tasks.py ui-check` pass (HTML structure, CSS brand token resolution, JS syntax check, live HTTP/SSE integration).
   - Operator UX ergonomics: live drag-and-drop upload, multi-sheet `.xlsx` picker, SSE 6-stage stepper, unseen-header mapping confirmation, Gate 1/2 + SPC Badges + ACES/PIES coverage, One-Email copy button, Two-Key Publish/Hold/Rollback + Forensic Audit Receipt download, Zero-Upload Preflight + Class-E download, and Ops telemetry (`#ops` / metrics / queue / bottlenecks).
3. Promote ONLY the winning variant into `ui/{index.html,styles.css,app.js}`, syncing exact `:root` tokens from `ui/brand-tokens.json` and referencing the verified logo in `ui/assets/`.
4. Delete `.fde/tmp/spike-a/` and `.fde/tmp/spike-b/` immediately.

### Wave 3 (Hydrogen `medium` — M3 Automated Test Suite)
* **Owned Paths:** `tests/test_m3_brand_and_ui.py`
* **Scope:** Automated tests covering `scripts/extract_brand.py` (`--local-snapshot`, `--fallback`, ≤10-line summary, valid SVG/JSON output), `scripts/verify_ui.py` (valid pass + deliberate token mismatch / broken tag failure detection), and live `onboard serve` UI static asset serving + end-to-end CSV/XML/XLSX HTTP/SSE flows.

### Wave 4 (Independent Read-Only Verifier / Adversary — Hydrogen `low`)
* **Owned Paths:** `.fde/EVIDENCE/M3/verify.txt` (read-only audit of everything else)
* **Checks:**
  1. `python3 tasks.py ui-check` (including live HTTP/SSE transition probe)
  2. `python3 tasks.py test`
  3. `python3 tasks.py lint`
  4. `python3 tasks.py doctor`
  5. Live `python3 -m onboard serve` end-to-end CSV (Class D hostile defects), XML (Class A Nexpart), and XLSX (multi-sheet workbook) verification
  6. Confirm `.fde/tmp/spike-a` and `.fde/tmp/spike-b` are deleted
  7. Confirm frozen M1/M2 store & contracts (`onboarding-pipeline/onboard/store/`, `ui/api-contract.json`, `connector.schema.json`) have `0` unexpected diffs

### Wave 5 (Orchestrator Neon `high` — Checkpoint & Commit)
1. Update `.fde/STATE.md` with M3 evidence and M4 fresh-session entrypoint.
2. Commit cleanly: `git add -A && git commit -m "feat(m3): autoparts brand tokens and interactive web app ui"`.
3. Output the 6-part M3 Gate Report and stop for M4 session reset.

---

## 3. Shared Brand Token & UI Wiring Contract (For Parallel Alignment)

To guarantee zero merge friction between Wave 1 workers:
* **`ui/brand-tokens.json` required fields:**
  * Top-level `source_url`, `extraction_source` (`"live"` | `"local_snapshot"` | `"verified_fallback"`), `fallback_reason` (nullable string), `extracted_at`
  * `colors`: `{ "primary", "accent", "surface", "ink", "muted", "card", "border" }`
  * `typography`: `{ "font_sans", "font_mono" }`
  * `tokens`: `{ "--brand-primary", "--brand-accent", "--brand-surface", "--brand-ink", "--brand-muted", "--brand-card", "--brand-border", "--font-sans", "--font-mono" }`
  * `assets`: `{ "logo": "assets/autoparts-logo.svg" (or fetched file under ui/assets/), "favicon": ... }`
* **Seeded Supplier / Connector presets in UI:**
  * Class A (Nexpart XML): `sup_nexpart_midwest` / `conn_class_a_nexpart`
  * Class B (Major ERP): `sup_apex_erp_national` / `conn_class_b_erp`
  * Class C (Custom API): `sup_velocity_custom_api` / `conn_class_c_rest_api`
  * Class D (Legacy Flat File): `sup_heritage_flatfile` / `conn_class_d_legacy_flat`
  * Class E (Independent Spreadsheet): `sup_independent_garage_xlsx` / `conn_class_e_spreadsheet`
* **Exact Exit Commands for M3:**
  * `python3 scripts/extract_brand.py` (prints `<= 10` lines, writes `ui/brand-tokens.json` + `ui/assets/*`)
  * `python3 tasks.py ui-check` (`exit 0`, verifying logos, CSS tokens, DOM structure, JS syntax, and live HTTP/SSE transitions)
  * `python3 tasks.py test && python3 tasks.py lint && python3 tasks.py doctor` (`exit 0`)
