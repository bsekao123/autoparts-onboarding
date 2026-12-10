# Milestone M4 Execution Plan (`PLAN.md`)

**Milestone:** M4 — Full Multi-Class Engine (A–E) & Live Connectors  
**Contract:** Governed by [AGENTS.md](AGENTS.md) v2.7 & [SPEC.md](SPEC.md) v1.0  
**Baseline Commit:** `b08ad48` (M3 complete, `54/54` tests passing, `0` lint violations)  
**Active Bottlenecks Targeted:** `B-01` (Supplier feed round-trip & missing ACES fitment discovery), `B-02` (Stale Nexpart/ERP stock cadence), `B-03` (Class-E spreadsheet onboarding friction), `B-04` (Core deposit & supersession leakage), `B-06` (Custom REST API schema drift)

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

* **`[S]` Speed:** Parallel Wave 1 execution across sample generation + isolated 2-variant fuzzy-mapper spike (`.fde/tmp/spike-{a,b}/`, `<=300 LOC` each); `>=80%` accuracy on `fixtures/eval/messy_headers_eval.json`, `0` LLM calls on `mapping_memory`-cached headers, and 64 KB chunked streaming in live REST/SFTP pull adapters.
* **`[A]` Altitude:** Config-over-code multi-class engine (Classes A–E) with nearest-neighbour connector diff generation for unseen real uploads (`Custom Code Ratio = 0`), promoting fuzzy header matching and live transport adapters to Abstraction Rungs `2`–`4`.
* **`[D]` Depth:** Exact Class D 6-defect catch (`L7` negative qty, `L11` cp1252 mojibake, `L13` zero price, `L18/L22` blank brands `>5%`, `L24` `10x` price outlier, `L26` duplicate SKU -> Gate 1 `BLOCK` with `4 crit / 2 warn`, CLI `exit 1`) + Gate 2 `0.00%` ACES fitment coverage; strict ACES vs. PIES separation; Brand+SKU alias/punctuation/leading-zero normalization; QOH vs. ATP safety-buffer isolation; core-charge isolation; supersession/interchange flagging; 100% stdlib purity in `onboard/{store,checks,gates,normalize,metrics}/`; `env:VAR_NAME`-only credentials.
* **`[R]` Range:** SPC anomaly detection (`10x` median price, `cliff_to_zero`, `constant_qty_trap`, `sku_collapse`, cross-run `distribution_drift`), cadence/stale-stock holds (`freshness.unverifiable` warning vs. `gate1.stale_feed` `CRITICAL` hold), idempotent Two-Key `SinkInterface` (`FileSink`, `RestApiSink`, `SftpSink`) with rollback, and edge Google Drive API template/receipt export (strictly avoiding desktop sync mounts).

---

## 2. Frozen Files (Read-Only Guardrail)

The following M0–M3 artifacts MUST NOT be modified or regressed:
* `connector.schema.json`, `ui/api-contract.json`, `ui/brand-tokens.json`, `ui/assets/autoparts-logo.svg`
* `onboarding-pipeline/onboard/store/db.py`
* `fixtures/connectors/class-{a..e}.json`
* `fixtures/samples/class_a_nexpart.xml` (SHA-256 `b7acd3b41f0a7476b34542c15ddca01132ddd8420f7c42d1a9b7ccd279d99c64`, `1981` bytes)
* `tests/golden/class-a-expected.txt`

---

## 3. Disjoint Wave Ownership & Subagent Routing

All implementation workers run on **Gemini 4 Hydrogen (`medium`)**; independent read-only Verifier/Adversary runs on **Gemini 4 Hydrogen (`low`)**. Orchestrator (**Gemini 4 Neon `high`**) performs only `PLAN.md`, spike benchmarking/promotion, conflict resolution, and final M4 checkpoint/commit.

### Wave 1 (Parallel — 3 Disjoint Workers)

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Deliverables |
| :--- | :--- | :--- | :--- |
| **W1A: Sample & Fixture Engineer** | Hydrogen (`medium`) | `scripts/make_samples.py`, `fixtures/samples/class_b_erp.csv`, `fixtures/samples/class_c_rest_api.json`, `fixtures/samples/class_d_legacy_flat.txt`, `fixtures/samples/class_e_spreadsheet.xlsx`, `fixtures/samples/manifest.json` | Deterministic generator (`sys.stdout.reconfigure(encoding="utf-8")`) preserving `class_a_nexpart.xml` byte-for-byte, generating Classes B–E with fixed zip timestamps for `.xlsx`, and Class D's exact 6 defects at `L7`, `L11` (raw cp1252 byte), `L13`, `L18/L22` (`8.0% > 5.0%`), `L24` (`>=10x` median), `L26` (dup SKU) + `0%` fitment coverage. |
| **W1B: Fuzzy Mapper Spike A** | Hydrogen (`medium`) | `.fde/tmp/spike-a/` | `<=300 LOC`, 100% stdlib `fuzzy_mapper.py`: Token Jaccard + `difflib.SequenceMatcher` + Value-Type Signature scoring, `mapping_memory`-first (`0` LLM calls), strict `<=5` masked sample cap, nearest-neighbour connector diff generator, and `benchmark_eval_set()`. |
| **W1C: Fuzzy Mapper Spike B** | Hydrogen (`medium`) | `.fde/tmp/spike-b/` | `<=300 LOC`, 100% stdlib `fuzzy_mapper.py`: Weighted Character 3-gram Cosine + Automotive Domain Synonym Stemmer + Value Distribution Priors, identical public interface to Spike A. |

### Orchestrator Spike Evaluation & Promotion Gate (Neon `high`)

1. Benchmark Variant A vs. Variant B head-to-head on:
   * `fixtures/eval/messy_headers_eval.json` (32 cases; must hit `>=80%` accuracy)
   * 15 unseen holdout messy automotive headers (generalization proof)
   * Cached `mapping_memory` lookup (`0` LLM calls, `100%` hit rate)
   * Strict `<=5` masked sample row redaction cap (emails/phones/secrets stripped)
   * Nearest-neighbour connector diff accuracy across Classes A–E
   * LOC (`<=300`), execution latency, and code maintainability
2. Save benchmark evidence to `.fde/EVIDENCE/M4/spike_benchmark.txt`, select the cleaner winner, and **immediately delete `.fde/tmp/spike-a/` and `.fde/tmp/spike-b/`** after promotion.

### Wave 2 (Parallel — 2 Disjoint Workers)

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Deliverables |
| :--- | :--- | :--- | :--- |
| **W2A: Multi-Class Engine & Sink Engineer** | Hydrogen (`medium`) | `onboarding-pipeline/onboard/normalize/{fuzzy_mapper,mapper,transforms,canonical,__init__}.py`, `onboarding-pipeline/onboard/checks/{gate1_checks,gate2_checks}.py`, `onboarding-pipeline/onboard/pipeline.py`, `onboarding-pipeline/onboard/store/{sink,__init__}.py` | (1) Promote winning `fuzzy_mapper.py` into `onboard/normalize/` and wire into `mapper.py` & `pipeline.py` (emitting `nearest_connector_diff` on unseen uploads); (2) Automotive depth: `split_aces_pies`, `flag_supersession`, `strip_leading_zeros` transforms, `has_supersession` / `has_interchange` flagging, core-charge & QOH/ATP isolation; (3) Gate 1 Class D exact `4 crit / 2 warn` alignment (`gate1.encoding_mojibake` as `WARNING` matching `intake.encoding_mojibake`, `gate1.blank_brand` aggregated as single threshold-breach finding citing all affected lines `L18, L22`); (4) Fix `_load_previous_run_stats` in `pipeline.py` (`total_skus`, `nonzero_qty_skus`, `nonzero_qty_pct`, `median_price`) so cross-run SPC `cliff_to_zero`, `sku_collapse`, and `distribution_drift` fire automatically; (5) Stdlib `RestApiSink`, `SftpSink`, and `create_sink()` factory in `onboard/store/sink.py` with `env:VAR_NAME` credential resolution, Two-Key Safety, idempotency, and rollback. |
| **W2B: Live Connector Pull & Edge GDrive Engineer** | Hydrogen (`medium`) | `onboarding-pipeline/onboard/intake/{connectors,gdrive_edge,__init__}.py` | (1) `connectors.py`: `resolve_credentials_ref` (`env:VAR_NAME` only), `pull_rest_feed`, `pull_sftp_feed`, `pull_connector_feed` streaming 64 KB chunks with `max_upload_mb` enforcement into Tier 1 content-addressed blob store, injectable transports for offline deterministic tests; (2) `gdrive_edge.py`: explicit Google Drive HTTP API edge adapter (`export_class_e_template`, `export_forensic_receipt`, `import_feed_from_gdrive`) with `env:VAR_NAME` token and zero desktop sync folder touch. |

### Wave 3 (Sequential — Golden & Test Engineer)

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Deliverables |
| :--- | :--- | :--- | :--- |
| **W3: M4 Test & Golden Engineer** | Hydrogen (`medium`) | `tests/golden/class-d-expected.txt`, `tests/test_m4_multiclass_and_connectors.py` | Lock `tests/golden/class-d-expected.txt` (exact 6 defects, `BLOCK`, `4 crit / 2 warn`, Gate 2 `0.00%` ACES fitment) and add comprehensive unit/integration tests for Classes A–E, sample generator determinism, fuzzy eval (`>=80%`) + `mapping_memory` 0-LLM-call reuse + nearest-neighbour diff, aftermarket depth, cadence/stale holds, cross-run SPC, `RestApiSink`/`SftpSink`, and REST/SFTP/GDrive edge adapters. |

### Wave 4 (Independent Read-Only Verifier / Adversary)

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Verification Commands & Adversarial Probes |
| :--- | :--- | :--- | :--- |
| **W4: Read-Only Verifier** | Hydrogen (`low`) | `.fde/EVIDENCE/M4/verify.txt` ONLY | Run `python3 tasks.py test`, `python3 tasks.py lint`, `python3 tasks.py ui-check`, `python3 tasks.py doctor`; execute CLI on `fixtures/samples/class_d_legacy_flat.txt` asserting `exit 1`, `BLOCK`, `4 crit / 2 warn`, exact lines `L7, L11, L13, L18, L22, L24, L26`, and Gate 2 `0.00%` fitment; confirm `.fde/tmp/spike-*` deleted; confirm M0–M3 frozen baselines unmodified; confirm 0 plaintext credentials and 100% stdlib purity in core/store. |

---

## 4. Exact Exit Criteria

All of the following must exit `0` (except Class D CLI probe which MUST exit `1`):
1. `python3 scripts/make_samples.py --check` -> exit `0` (all 5 class fixtures deterministic; Class A SHA-256 unchanged).
2. `python3 -m onboard run fixtures/samples/class_d_legacy_flat.txt --connector fixtures/connectors/class-d.json --clock 2026-12-10T12:00:00Z` -> exit `1`, `verdict: BLOCK`, Gate 1 `critical_count: 4`, `warning_count: 2`, Gate 2 `aces_fitment_coverage_pct: 0.00%`.
3. `python3 tasks.py test` -> exit `0` (all M1–M4 tests pass).
4. `python3 tasks.py lint` -> exit `0` (0 AST/schema violations across all Python files + `.fde/DELTA_LOG.jsonl`).
5. `python3 tasks.py ui-check` -> exit `0`.
6. `python3 tasks.py doctor` -> exit `0`.
7. `.fde/tmp/spike-a` and `.fde/tmp/spike-b` absent; clean git commit `feat(m4): full multi-class engine and live connectors`; `.fde/STATE.md` checkpointed for M5.
