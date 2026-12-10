# Milestone M5 Implementation Plan (`PLAN.md`)

**Milestone:** M5 — Full Verification Pyramid & API Parity  
**Baseline Commit:** `4a86920` (M4 Complete)  
**Contract:** [AGENTS.md](AGENTS.md) v2.7 · [SPEC.md](SPEC.md) v1.0  
**Orchestrator:** Gemini 4 Neon (`high`) · **Workers:** Gemini 4 Hydrogen (`medium`) · **Read-Only Verifier:** Gemini 4 Hydrogen (`low`)

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

- **`[A]` Altitude (Commercial Outcome):** Prove mathematically and operationally that the AutoParts.com onboarding engine and thin HTTP/SSE Web App deliver identical deterministic verdicts across all 5 supplier classes (**A–E**), catch 100% of synthetic defects and SPC anomalies with `0` false positives, prevent all 13 historical production regressions, enforce upload/redaction/WAL concurrency boundaries, and scale to **1,000 suppliers** with **Zero-AI (`ONBOARD_LLM_ENABLED=0`)** and **`Custom Code Ratio = 0`**.
- **`[S]` Speed:** Fan out 3 completely disjoint Hydrogen (`medium`) workers in parallel (`tasks.py`+parity, mutation suite, regression/security/scale suites); enforce sub-30s execution for the 1,000-supplier rehearsal with single-transaction batching and `PRAGMA wal_checkpoint(TRUNCATE)`.
- **`[D]` Depth:** Verify byte-level HTTP-vs-CLI parity (verdicts, finding arrays, One-Email text, deterministic report text), all 13 historical wire/XML/SQLite/SPC regressions + AST lint rules 1–6, real streaming `>50 MB` HTTP `413` abort, `<=5` masked sample row redaction, and multi-process SQLite WAL write contention under `busy_timeout=5000`.
- **`[R]` Range:** Independent Adversary mutation suite (`mutate`) proving 100% SPC/defect recall (`10x` price spike, cliff-to-zero, constant-qty `999` trap, SKU collapse, distribution drift, blank-brand drift) with `0` false positives, plus independent Read-Only Verifier audit archived to `.fde/EVIDENCE/M5/verify.txt`.

---

## 2. Disjoint File Ownership & Frozen Baseline Protection

**Frozen Paths (READ-ONLY — Do Not Modify unless escalated):**
- `SPEC.md`, `kpi.yml`, `connector.schema.json`, `ui/api-contract.json`, `ui/*`, `onboarding-pipeline/onboard/**`, `fixtures/**`, `tests/golden/**`, `tests/test_store.py`, `tests/test_sink.py`, `tests/test_hostile_and_contracts.py`, `tests/test_m2_*.py`, `tests/test_m3_*.py`, `tests/test_m4_*.py`.

**Parallel Wave 1 — Disjoint Worker Assignments:**

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Primary Deliverable |
| :--- | :--- | :--- | :--- |
| **W1: Parity & Harness Engineer** | `gemini-4-hydrogen` (`medium`) | `tasks.py`, `tests/test_parity.py` | Wire `tasks.py parity`, `tasks.py mutate`, recursive test discovery; build 5-class HTTP-vs-CLI byte-identical parity suite |
| **W2: Adversary Mutation Engineer** | `gemini-4-hydrogen` (`medium`) | `scripts/mutate_gates.py`, `tests/mutation/__init__.py`, `tests/mutation/test_mutation_suite.py` | Adversary mutation suite injecting SPC & Gate 1/2 defects into clean feeds; prove 100% recall & 0 false positives |
| **W3: Regression, Security & Scale Engineer** | `gemini-4-hydrogen` (`medium`) | `tests/regression/__init__.py`, `tests/regression/test_historical_regressions.py`, `tests/regression/test_security_bounds_concurrency.py`, `tests/scale/__init__.py`, `tests/scale/test_scale_rehearsal.py` | 13 historical bug + `/learn` regressions, `>50 MB` HTTP 413 abort, `<=5` masked LLM cap, multi-process WAL stress test, 1,000-supplier scale rehearsal + `wal_checkpoint(TRUNCATE)` |

**Sequential Wave 2 — Independent Audit & Checkpoint:**

| Role | Model / Reasoning | Owned Paths | Primary Deliverable |
| :--- | :--- | :--- | :--- |
| **W4: Read-Only Verifier** | `gemini-4-hydrogen` (`low`) | Read-only (no repo mutations) | Independently execute all 6 verification commands + frozen baseline diff check + zero-AI audit |
| **Orchestrator (Gate & Checkpoint)** | `gemini-4-neon` (`high`) | `.fde/EVIDENCE/M5/verify.txt`, `.agents/lessons/2026-12-10-m5-parity-mutation-scale.md`, `.fde/DELTA_LOG.jsonl`, `.fde/STATE.md` | Archive raw verifier output, record `/learn` lesson + delta entry, commit M5 cleanly, emit M5 Gate Report |

---

## 3. Detailed Deliverable Specifications

### 3.1 `tasks.py` & `tests/test_parity.py` (W1)
- `tasks.py`:
  - `_cmd_test`: Set `PYTHONPATH=onboarding-pipeline`, `ONBOARD_LLM_ENABLED=0`; run `pytest tests` if available, else `unittest discover -s tests -p "test_*.py" -t .` so nested packages (`tests/regression`, `tests/mutation`, `tests/scale`) are all discovered.
  - `_cmd_parity`: Set `PYTHONPATH=onboarding-pipeline`, `ONBOARD_LLM_ENABLED=0`; run `tests/test_parity.py` via `pytest` or `unittest`; exit non-zero if missing or failed (no silent skip).
  - `_cmd_mutate`: Set `PYTHONPATH=onboarding-pipeline`, `ONBOARD_LLM_ENABLED=0`; execute `scripts/mutate_gates.py`; exit non-zero if missing, recall < 100%, or false positives > 0.
- `tests/test_parity.py`:
  - Covers all 5 classes:
    - Class A: `fixtures/samples/class_a_nexpart.xml` + `fixtures/connectors/class-a.json` (`conn_class_a_nexpart`)
    - Class B: `fixtures/samples/class_b_erp.csv` + `fixtures/connectors/class-b.json` (`conn_class_b_erp`)
    - Class C: `fixtures/samples/class_c_rest_api.json` + `fixtures/connectors/class-c.json` (`conn_class_c_rest_api`)
    - Class D: `fixtures/samples/class_d_legacy_flat.txt` + `fixtures/connectors/class-d.json` (`conn_class_d_legacy`)
    - Class E: `fixtures/samples/class_e_spreadsheet.xlsx` + `fixtures/connectors/class-e.json` (`conn_class_e_spreadsheet`, `selected_sheet="Inventory_2026"`; also verifies omitting `selected_sheet` yields HTTP `422 SHEET_SELECTION_REQUIRED`)
  - For each class: uploads raw bytes via `POST /api/uploads`, starts run via `POST /api/runs`, fetches `/api/runs/{id}`, `/findings`, `/one-email`, `/events` (SSE), and `/receipt`, then runs CLI `python3 -m onboard run ... --run-id <http_run_id> --clock <http_started_at> --format json` and `--format text` in fresh isolated `DATA_DIR`s.
  - Asserts byte-identical parity for: verdict, status, input SHA-256, config version, critical/warning/SPC counts, fitment coverage %, `llm_calls == 0`, canonical JSON of Gate 1 & Gate 2 findings + SPC badges + ACES/PIES coverage, One-Email `subject` & `body_text`, and deterministic plain-text report rendered from HTTP DB state vs CLI `--format text` stdout.

### 3.2 `scripts/mutate_gates.py` & `tests/mutation/test_mutation_suite.py` (W2)
- Must call `sys.stdout.reconfigure(encoding="utf-8")` (Rule 2 compliance) and enforce `ONBOARD_LLM_ENABLED=0`.
- Clean baseline checks (assert `0` false-positive criticals or SPC anomalies on clean Class A/B/C/E samples and a clean 25-row baseline feed with a `PUBLISHED` prior snapshot).
- Adversary mutation cases (must achieve `100%` recall and `0` false positives):
  1. `price_outlier_10x` -> `spc.price_outlier_10x` (SPC badge)
  2. `cliff_to_zero` -> `spc.cliff_to_zero` (against `PUBLISHED` baseline, SPC badge)
  3. `constant_qty_999_trap` -> `spc.constant_qty_trap` (SPC badge)
  4. `sku_count_collapse` -> `spc.sku_collapse` (against `PUBLISHED` baseline, SPC badge)
  5. `distribution_drift` -> `spc.distribution_drift` (against `PUBLISHED` baseline, SPC badge)
  6. `blank_brand_drift` -> `gate1.blank_brand` (critical)
  7. `negative_qty` -> `gate1.negative_qty` (critical)
  8. `zero_price` -> `gate1.non_positive_price` (critical)
  9. `duplicate_sku` -> `gate1.duplicate_sku` (critical)
  10. `cp1252_mojibake` -> `gate1.encoding_mojibake` (warning/defect)
  11. `zero_fitment_coverage` -> `gate2.aces_fitment_coverage` (critical)
  12. `negative_core_charge` -> `gate2.negative_core_charge` (critical)

### 3.3 Regression, Security/Bounds/Concurrency & 1,000-Supplier Scale Suites (W3)
- `tests/regression/test_historical_regressions.py`: 13 named regression tests (BOM stripping, `freshness.unverifiable`, `str` row coercion, XML distinct-child scoring, root XML attribute lifting, Gate 2 identity-mapping canonical validation, Gate-2-only rendering, CRLF regex matching, multi-sheet `.xlsx` selection, delimiter mismatch fallback, SPC `PUBLISHED`-only baseline, plaintext credential rejection, negative core-charge preservation + cadence policy gating + AST Rules 1–6 + `Custom Code Ratio = 0`).
- `tests/regression/test_security_bounds_concurrency.py`:
  - Streaming `>50 MB` multipart upload to live `OnboardHTTPServer` -> HTTP `413 PAYLOAD_TOO_LARGE`, zero partial `.blob` left on disk.
  - LLM redaction & `<=5` masked sample row cap (runtime verification + AST Rule 5 check).
  - Multi-process SQLite WAL concurrent writer stress test (6 separate OS processes writing concurrently via `run_pipeline` to one shared `onboard.db` -> 0 `database is locked` errors, strict monotonic `seq_num`, all runs persisted).
- `tests/scale/test_scale_rehearsal.py`:
  - Onboards **1,000 distinct suppliers** through `onboard` SQLite `STRICT` WAL store with `ONBOARD_LLM_ENABLED=0` and `Custom Code Ratio = 0`.
  - Includes a >600-defect feed verifying the **500-row `gate_findings` cap** + exact `total_failure_count` preservation.
  - Executes `PRAGMA wal_checkpoint(TRUNCATE)` and `gc_staging(..., keep_last=5)`.
  - Verifies wall-clock latency `< 30.0s`, WAL file truncated to `0` bytes, `llm_calls == 0`, and valid `compute_ops_metrics()` / `compute_ops_queue()` / `compute_ops_bottlenecks()` outputs.

---

## 4. Exact Exit Commands (M5 Gate)

All 6 commands must exit `0` under `ONBOARD_LLM_ENABLED=0` and be independently verified by the Read-Only Verifier:

1. `ONBOARD_LLM_ENABLED=0 python3 tasks.py test`
2. `ONBOARD_LLM_ENABLED=0 python3 tasks.py parity`
3. `ONBOARD_LLM_ENABLED=0 python3 tasks.py mutate`
4. `python3 tasks.py lint`
5. `python3 tasks.py ui-check`
6. `python3 tasks.py doctor`
