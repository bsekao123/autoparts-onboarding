# FDE Execution State Checkpoint (`.fde/STATE.md`)

**Last Updated:** 2026-12-10T20:41:00+02:00  
**Current Milestone:** M4 — Full Multi-Class Engine (A–E) & Live Connectors  
**Milestone Status:** `COMPLETE — READY FOR M5 FRESH SESSION`  

---

## 1. Active Ambition & Bottleneck Anchor `[A]`

* **`active_bottleneck_id`:** `B-01` (Supplier feed round-trip & missing ACES fitment discovery — score `1800` = `25 suppliers * 72h wait` on `supplier` clock; also addressing `B-02`, `B-03`, `B-04`, `B-06`)
* **`commercial_outcome`:** Deliver the full multi-class supplier onboarding engine across all 5 operational classes (**Class A** Nexpart XML, **Class B** major ERP CSV, **Class C** custom REST JSON, **Class D** legacy flat file with exact 6-defect catch + `0%` fitment blocking, **Class E** multi-sheet independent-retailer `.xlsx`), backed by deterministic `>=80%` (`100%` eval / `100%` holdout) fuzzy header auto-proposal + nearest-neighbour connector diff emission at `0` LLM calls on `mapping_memory`-cached headers, automotive aftermarket depth (strict ACES vs. PIES separation, Brand+SKU normalization, QOH/ATP safety-buffer isolation, negative core-charge detection, supersession/interchange flagging), cadence/stale-stock holds, cross-run SPC (`cliff_to_zero`, `sku_collapse`, `distribution_drift`), idempotent Two-Key `SinkInterface` (`FileSink`, `RestApiSink`, `SftpSink`), live REST/SFTP pull adapters, and explicit edge Google Drive API export/import.
* **`abstraction_rung`:** `4` (Promoted stdlib char 3-gram cosine fuzzy header auto-mapper + nearest-neighbour YAML diff generator in `onboard/normalize/fuzzy_mapper.py`, 11 schema-registered aftermarket transforms, cross-run published-baseline SPC, stdlib `RestApiSink`/`SftpSink` + `create_sink()`, and streaming REST/SFTP/GDrive edge intake adapters with `env:VAR_NAME`-only credentials)

---

## 2. Verified Environment & Storage Paths `[S][D]`

| Component | Verified Value / Path | Status |
| :--- | :--- | :--- |
| **Workspace Root** | `/home/bsekao/autoparts-onboarding` | Local Linux FS (RW verified) |
| **DATA_DIR** | `/home/bsekao/autoparts-onboarding/DATA_DIR` (`ONBOARD_DATA_DIR` override supported) | Non-synced local path verified; gitignored |
| **Python Runtime** | `/usr/bin/python3` (`3.13.5`) | PASS (`>= 3.10`) |
| **SQLite Engine** | `3.46.1` (`STRICT` tables, WAL, `busy_timeout=5000`, `user_version=1`) | PASS (`>= 3.37.0`) |
| **Stdout Encoding** | `utf-8` | PASS |
| **Node / npm** | `/usr/local/bin/node`, `/usr/local/bin/npm` | Available |
| **Browser Binary** | `/usr/bin/chromium` | Available (Tier 2 deterministic + live HTTP/SSE verifier active) |

---

## 3. M4 Verification Evidence & Last Green Commands

* **Last Green Command:** `python3 scripts/make_samples.py --check && python3 tasks.py test && python3 tasks.py lint && python3 tasks.py ui-check && python3 tasks.py doctor` (all exited `0`; `67/67` tests OK in `14.96s`, `0` AST/schema lint violations across `47` Python files + `.fde/DELTA_LOG.jsonl`)
* **2-Variant Fuzzy Header Spike Benchmark & Promotion (`.fde/EVIDENCE/M4/spike_benchmark.txt`):**
  * Variant A (`.fde/tmp/spike-a/`, Token Jaccard + `difflib` + Value Sig, `297 LOC`, `32/32` eval, `16/18` holdout, `77.04 ms`) vs. Variant B (`.fde/tmp/spike-b/`, Weighted Char 3-gram Cosine + Automotive Stemmer + Value Priors, `289 LOC`, `32/32` eval, `17/18` holdout -> `18/18` with `#` -> `" number "` tokenization fix, `6.00 ms` — **12.8x faster**).
  * **Winner Promoted:** Variant B promoted into `onboarding-pipeline/onboard/normalize/fuzzy_mapper.py` (100% stdlib, `MAX_MASKED_SAMPLE_ROWS = 5`, `0` LLM calls, `nearest_connector_diff` wired into `AWAITING_MAPPING_CONFIRMATION`).
  * **Scratch Cleanup:** `.fde/tmp/spike-a/` and `.fde/tmp/spike-b/` deleted and verified absent.
* **Independent Read-Only Verifier / Adversary Audit:** Wave 4 (`gemini-4-hydrogen`, `low`) — **PASS (`8/8` checks passed, `0` defects)** recorded in `.fde/EVIDENCE/M4/verify.txt`:
  1. `python3 scripts/make_samples.py --check`: PASS (`exit 0`; Class A SHA-256 preserved byte-for-byte `b7acd3b41f0a7476b34542c15ddca01132ddd8420f7c42d1a9b7ccd279d99c64`)
  2. `python3 tasks.py test`: `67/67` tests OK (`exit 0`, `14.958s`)
  3. `python3 tasks.py lint`: `0` violations across `47` Python files + `.fde/DELTA_LOG.jsonl` (`Rules 1-6`, `exit 0`)
  4. `python3 tasks.py ui-check`: PASS (`exit 0`)
  5. `python3 tasks.py doctor`: PASS (`exit 0`)
  6. Class D Adversarial CLI Probe (`fixtures/samples/class_d_legacy_flat.txt` + `fixtures/connectors/class-d.json`): `exit 1`, `verdict: BLOCK`, `status: HELD`, Gate 1 `critical_count: 4` / `warning_count: 2` on exact lines `L7` (`gate1.negative_qty`), `L11` (`gate1.encoding_mojibake`), `L13` (`gate1.non_positive_price`), `L18/L22` (`gate1.blank_brand`, `8.00% > 5.00%`), `L24` (`spc.price_outlier_10x`, `19.88x` median), `L26` (`gate1.duplicate_sku`), Gate 2 `aces_fitment_coverage_pct: 0.00%`, stdout byte-identical to `tests/golden/class-d-expected.txt`
  7. Fuzzy Eval & Spike Cleanup: `.fde/tmp/spike-{a,b}` absent; `benchmark_eval_set` returned `32/32` (`hit_rate: 1.0`, `llm_calls: 0`, `6.086ms`)
  8. Frozen Baseline & Security Hygiene: `git diff b08ad48` on frozen paths is `0` bytes; zero plaintext credentials; `resolve_credentials_ref` and `resolve_env_credential` reject plaintext secrets

---

## 4. Frozen M0–M4 Deliverables (`ACCEPT = read-only` unless escalated)

* **M0 Frozen Baseline (`0c19c8b`):** `SPEC.md`, `kpi.yml`, `tasks.py`, `scripts/inject_lessons.py`, `.agents/{hooks.json,lessons/*}`, `.fde/{GAP_REGISTER,BOTTLENECKS}.md`, `.fde/EVIDENCE/M0/doctor.txt`, `.gitignore`, `onboarding-pipeline/pyproject.toml`.
* **M1 Frozen Baseline (`8412945`):** `connector.schema.json`, `ui/api-contract.json`, `onboarding-pipeline/onboard/store/db.py`, `fixtures/hostile/*`, `fixtures/eval/messy_headers_eval.json`, `fixtures/connectors/class-{a..e}.json`, `docs/adr/ADR-00{1..4}-*.md`, `docs/explain/m1-storage-and-sink.md`, `tests/{test_store,test_sink,test_hostile_and_contracts}.py`.
* **M2 Frozen Baseline (`5cf8861`):** `fixtures/samples/class_a_nexpart.xml`, `tests/golden/class-a-expected.txt`, `onboarding-pipeline/onboard/{config,__main__}.py`, `onboarding-pipeline/onboard/{gates,metrics,server}/*`, `tests/test_m2_{intake,pipeline_golden,server_sse}.py`, `.fde/EVIDENCE/M2/verify.txt`.
* **M3 Frozen Baseline (`b08ad48`):** `scripts/extract_brand.py`, `scripts/verify_ui.py`, `ui/brand-tokens.json`, `ui/assets/autoparts-logo.svg`, `ui/{index.html,styles.css,app.js}`, `tests/test_m3_brand_and_ui.py`, `.fde/EVIDENCE/M3/verify.txt`.
* **M4 Deliverables:**
  * `PLAN.md`
  * `scripts/make_samples.py`, `fixtures/samples/{class_b_erp.csv,class_c_rest_api.json,class_d_legacy_flat.txt,class_e_spreadsheet.xlsx,manifest.json}`
  * `onboarding-pipeline/onboard/normalize/{fuzzy_mapper,mapper,transforms,canonical,__init__}.py`
  * `onboarding-pipeline/onboard/checks/{gate1_checks,gate2_checks}.py`, `onboarding-pipeline/onboard/pipeline.py`
  * `onboarding-pipeline/onboard/store/{sink,__init__}.py` (`RestApiSink`, `SftpSink`, `create_sink`, `resolve_env_credential`)
  * `onboarding-pipeline/onboard/intake/{connectors,gdrive_edge,__init__}.py`
  * `tests/golden/class-d-expected.txt`, `tests/test_m4_multiclass_and_connectors.py`
  * `.agents/lessons/2026-12-10-m4-spc-published-baseline-and-cadence-policy.md`, `.fde/DELTA_LOG.jsonl`
  * `.fde/EVIDENCE/M4/{spike_benchmark,verify}.txt`

---

## 5. Next Session Entrypoint (Milestone M5)

Start a **fresh Antigravity session** reading `AGENTS.md`, `SPEC.md`, and `.fde/STATE.md` only.

**Milestone M5 Scope (`Full Verification Pyramid & API Parity`):**
1. Write M5 `PLAN.md` FIRST (before writing implementation code).
2. Wire `python3 tasks.py parity` proving byte-identical HTTP API vs. CLI gate verdicts and reports across all 5 supplier classes (**Class A–E**).
3. Wire `python3 tasks.py mutate` + independent Adversary/Verifier suites covering the **13 historical regression bugs** + `/learn` AST/test rules, upload-bound/redaction/WAL-concurrency stress tests, zero-upload preflight verification, and a **1,000-supplier scale rehearsal** with `PRAGMA wal_checkpoint(TRUNCATE);` within latency/disk budgets and LLM disabled (`Custom Code Ratio = 0`).
4. Verify via independent Read-Only Verifier, checkpoint `.fde/STATE.md`, and commit M5.
