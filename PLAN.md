# Milestone M6 Plan — Ops, KPI Dashboard, SKU Lineage & Cold-Start Proof (`PLAN.md`)

**Milestone:** M6 (`Ops, KPI Dashboard & Cold-Start Proof`)  
**Baseline Commit:** `6c91a62` (M0–M5 Complete, 90/90 tests green)  
**Contract:** [AGENTS.md](AGENTS.md) v2.7 · [SPEC.md](SPEC.md) v1.0  
**Execution Order:** `PLAN.md -> Disjoint Parallel Implementation (3 Hydrogen Medium Workers) -> Cold-Start Proof (Fresh Hydrogen Low Worker) -> Full DoD Gate & Independent Read-Only Verifier (Hydrogen Low Worker) -> Commit & Final State Checkpoint`

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

- **`[A]` Altitude (Commercial Outcome):** Give AutoParts.com onboarding operators live operational visibility into KPI health, Goodhart Guard integrity (`GG-01..GG-04`), WIP queues, 5-clock bottleneck rankings, staging GC, and end-to-end SKU lineage (`<sha256>.blob` + exact file line through Gate 2 & publish snapshot), backed by self-service per-class playbooks, plain-language analogies, rollback runbooks, a reproducible release bundle (`tasks.py build`), and a verified `<10 min` zero-custom-code cold-start onboarding proof.
- **`[S]` Speed:** Parallel 3-way disjoint fan-out across Backend/CLI/API, Web UI + `tasks.py build`, and Playbooks/Runbooks/Explainers; `<3s` targeted per-worker unit checks during coding; `0` LLM calls (`ONBOARD_LLM_ENABLED=0`).
- **`[D]` Depth:** 100% Python stdlib purity preserved in `onboard/metrics/` (AST Rule 3); live SQLite Goodhart Guard evaluation; exact content-addressed `<sha256>.blob` + source line tracing in `onboard explain <supplier> <sku>` and `/api/explain/<supplier>/<sku>`; deterministic reproducible `.tar.gz` + SHA-256 manifest verification in `python3 tasks.py build`.
- **`[R]` Range:** Operationalize Theory of Constraints (5-clock bottlenecks + WIP limits), Forensic Accounting (SKU blob-to-snapshot lineage + Goodhart Guards), Statistical Process Control (SPC anomaly explainers & incident runbooks), and Behavioral UX (plain-language domain analogies for every technical check & ADR + self-service playbooks).

---

## 2. Disjoint Worker Ownership Matrix

Frozen M0–M5 files (`onboard/store/`, `onboard/checks/`, `onboard/gates/`, `onboard/normalize/`, `onboard/pipeline.py`, `fixtures/`, `docs/adr/`, `docs/explain/m1-storage-and-sink.md`, `ui/brand-tokens.json`, `ui/assets/`) remain **READ-ONLY**.

| Worker | Model & Effort | Owned Paths (Write Allowed) | Forbidden Paths |
| :--- | :--- | :--- | :--- |
| **W1: Ops Telemetry, Lineage & CLI/API** | `gemini-4-hydrogen` (`medium`) | `onboarding-pipeline/onboard/metrics/ops.py`, `onboarding-pipeline/onboard/metrics/lineage.py`, `onboarding-pipeline/onboard/metrics/__init__.py`, `onboarding-pipeline/onboard/__main__.py`, `onboarding-pipeline/onboard/server/http_server.py`, `ui/api-contract.json`, `tests/test_m6_ops_and_lineage.py` | `ui/{index.html,styles.css,app.js}`, `tasks.py`, `scripts/`, `docs/`, `README.md`, frozen M0–M5 paths |
| **W2: Web UI `#ops` Dashboard, Lineage Lookup & `tasks.py build`** | `gemini-4-hydrogen` (`medium`) | `ui/index.html`, `ui/styles.css`, `ui/app.js`, `scripts/verify_ui.py`, `tasks.py`, `tests/test_m6_build_and_ui.py` | `onboarding-pipeline/`, `ui/api-contract.json`, `docs/`, `README.md`, frozen M0–M5 paths |
| **W3: README, Playbooks, Runbooks & Explainers** | `gemini-4-hydrogen` (`medium`) | `README.md`, `docs/playbooks/class-{a,b,c,d,e}.md`, `docs/runbooks/{snapshot-rollback,incident-response}.md`, `docs/explain/{checks-and-gates,adrs-and-operations}.md`, `tests/test_m6_docs_coverage.py` | `onboarding-pipeline/`, `ui/`, `tasks.py`, `scripts/`, frozen M0–M5 paths |
| **W4: Cold-Start Proof (Isolated)** | `gemini-4-hydrogen` (`low`) | `.fde/tmp/cold_start/` (scratch feed + declarative connector JSON only; zero Python edits), `.fde/EVIDENCE/M6/cold_start.txt` | All `.py` files, `ui/`, `docs/`, `tasks.py`, `fixtures/` |
| **W5: Independent Read-Only Verifier** | `gemini-4-hydrogen` (`low`) | `.fde/EVIDENCE/M6/verify.txt` only (audit & command execution) | All source, UI, test, doc, and config files |

---

## 3. Interface Contracts Locked Before Parallel Fan-Out

### 3.1 `GET /api/ops/metrics` & `onboard metrics`
Preserves all M2–M5 fields (`total_runs`, `first_pass_defect_catch_rate`, `mapping_memory_hit_rate`, `llm_calls_per_onboarding`, `custom_code_ratio`, `published_snapshots`) and adds:
- `aces_fitment_coverage_pct`: float (mean across runs with non-null coverage, `0.0` if none)
- `goodhart_guards`:
  ```json
  {
    "overall_status": "ENFORCED",
    "violation_count": 0,
    "guards": [
      {"id": "GG-01", "rule": "forbid_generic_fitment_padding", "status": "PASS", "details": "..."},
      {"id": "GG-02", "rule": "forbid_critical_gate_waivers", "status": "PASS", "details": "..."},
      {"id": "GG-03", "rule": "forbid_hiding_freshness_unverifiable", "status": "PASS", "details": "..."},
      {"id": "GG-04", "rule": "forbid_raw_feed_llm_leakage", "status": "PASS", "details": "..."}
    ]
  }
  ```
- `kpi_targets`: dict of key targets from `kpi.yml`.

### 3.2 `GET /api/ops/queue` & `onboard queue --wip-limit N`
Preserves `wip_limit`, `active_runs`, `held_runs`, and adds `active_count`, `held_count`, `wip_utilization_pct`, `wip_exceeded`, `recent_runs`.

### 3.3 `GET /api/ops/bottlenecks` & `onboard bottleneck`
Preserves `active_bottleneck_id` and `ranked_bottlenecks` (each item containing `bottleneck_id`, `clock_owner`, `description`, `volume`, `wait_seconds`, `wait_hours`, `score`), ranked descending by `volume * wait_seconds` across `operator`, `supplier`, `system`, `engineering`, and `approval` clocks.

### 3.4 `POST /api/ops/gc` & `onboard gc --keep-last 5`
- Request JSON (optional): `{"keep_last": 5}` (defaults to `5`, validated `>= 0`).
- Executes `gc_staging(data_dir, keep_last=keep_last)` + `wal_checkpoint_truncate(conn)` and returns `{"data_dir": "...", "keep_last": 5, "kept": int, "removed": int, "removed_paths": [...], "wal_checkpoint": {...}}`.

### 3.5 `GET /api/explain/{supplier_id}/{sku}` & `onboard explain <supplier> <sku>`
- Optional query/flag: `?run_id=...` / `--run-id`, `--data-dir`, `--json`.
- Single-arg `onboard explain <topic>` continues to work by resolving plain-language explainers from `docs/explain/`.
- Two-arg `onboard explain <supplier> <sku>` and `GET /api/explain/{supplier_id}/{sku}` share the exact `onboard.metrics.lineage.explain_sku_lineage(...)` function returning:
  - `supplier_id`, `query_sku`, `run_id`, `connector_id`, `config_version`
  - `intake`: `input_filename`, `input_sha256`, `blob_relpath`, `blob_exists`, `input_bytes`, `selected_sheet`, `source_line_number`, `raw_line_excerpt`
  - `mapping`: `field_map`, `brand_aliases`, `mapping_memory_hits`, `mapping_total_headers`, `llm_calls`, `memory_entries`
  - `gate1`: `verdict`, `critical_count`, `warning_count`, `spc_anomaly_count`, `findings`
  - `normalise`: `brand_raw`, `brand_norm`, `part_number_raw`, `part_number_norm`, `sku`, `qoh`, `atp`, `unit_price`, `core_charge`, `supersession`, `interchange_part`, `warehouse_code`, `feed_timestamp`
  - `gate2`: `verdict`, `critical_count`, `warning_count`, `has_fitment`, `aces_fitment`, `pies_specs`, `run_aces_fitment_coverage_pct`, `findings`
  - `publish`: `run_status`, `run_verdict`, `receipt_sha256`, `latest_snapshot`, `active_supplier_snapshot`
- Returns `404` (`SKU_NOT_FOUND`) when supplier/SKU has no staged record.

### 3.6 `python3 tasks.py build`
- Builds deterministic `out/release/autoparts-onboard-bundle.tar.gz` (sorted paths, `mtime=0`, `uid=0`, `gid=0`) + `out/release/manifest.json` (`bundle_version`, `bundle_sha256`, `file_count`, `total_bytes`, `files`).
- Verifies archive members against `manifest.json` SHA-256 digests and rejects any leaked `DATA_DIR`, `.env`, `*.blob`, `*.db*`, or `__pycache__` entries.

---

## 4. Verification & Exit Commands

1. Targeted inner-loop tests:
   - `PYTHONPATH=onboarding-pipeline python3 -m unittest tests/test_m6_ops_and_lineage.py`
   - `PYTHONPATH=onboarding-pipeline python3 -m unittest tests/test_m6_build_and_ui.py`
   - `PYTHONPATH=onboarding-pipeline python3 -m unittest tests/test_m6_docs_coverage.py`
2. Cold-Start Proof (isolated Hydrogen Low worker using ONLY repo docs):
   - Archive timing, commands, declarative connector JSON, CLI + HTTP API proof, and `Custom Code Ratio = 0` check to `.fde/EVIDENCE/M6/cold_start.txt`.
3. Full Definition of Done Gate (audited by Independent Read-Only Verifier, archived to `.fde/EVIDENCE/M6/verify.txt`):
   - `ONBOARD_LLM_ENABLED=0 python3 tasks.py test && python3 tasks.py parity && python3 tasks.py mutate && python3 tasks.py lint && python3 tasks.py ui-check && python3 tasks.py build && python3 tasks.py doctor`
4. Clean commit & `.fde/STATE.md` checkpoint (`M0–M6 COMPLETE`) + `.agents/lessons/2026-12-10-m6-ops-lineage-cold-start.md` + `.fde/DELTA_LOG.jsonl`.
