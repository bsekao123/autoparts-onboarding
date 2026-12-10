# FDE Execution State Checkpoint (`.fde/STATE.md`)

**Last Updated:** 2026-12-10T19:16:00+02:00  
**Current Milestone:** M1 — SQLite `STRICT` Store, Sink Contract & Hostile Probes  
**Milestone Status:** `COMPLETE — READY FOR M2 FRESH SESSION`  

---

## 1. Active Ambition & Bottleneck Anchor `[A]`

* **`active_bottleneck_id`:** `B-01` (Supplier feed round-trip & missing ACES fitment discovery — score `1800` = `25 suppliers * 72h wait` on `supplier` clock)
* **`commercial_outcome`:** Prevent unsellable zero-fitment, corrupt-encoding, duplicate-SKU, and invalid-price parts from entering live AutoParts.com search while guaranteeing idempotent, rollbackable publishing and One-Email Gate 1+2 diagnostics across Classes A–E.
* **`abstraction_rung`:** `4` (Reusable stdlib SQLite `STRICT` WAL store, content-addressed blob intake layer, declarative `connector.schema.json`, locked `ui/api-contract.json`, and hostile wire-physics probe suite)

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
| **Browser Binary** | `/usr/bin/chromium` | Available (`playwright` optional; Tier 2 fallback active) |
| **Optional Python Adapters** | `pytest`, `playwright`, `openpyxl`, `fastapi`, `uvicorn` | Not installed (core store, sink, hostile probes & test suite 100% Python stdlib) |

---

## 3. M1 Verification Evidence & Last Green Commands

* **Last Green Command:** `python3 tasks.py test && python3 tasks.py lint && python3 tasks.py doctor && PYTHONPATH=onboarding-pipeline python3 -m onboard gc --keep-last 5` (all exited `0`; `20/20` tests OK, `0` AST/schema lint violations across `18` Python files + `.fde/DELTA_LOG.jsonl`)
* **Independent Verifier / Adversary Audit:** Read-Only Verifier (`gemini-4-hydrogen`, `low`) — **PASS (0 defects found)** including:
  * All 8 `STRICT` tables verified and rejecting invalid types (`sqlite3.IntegrityError`)
  * `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, idempotent `user_version=1` migrations (3x re-run)
  * 4 concurrent Python subprocesses executing `append_stage_event` (40 total events) with 0 lock errors and strictly contiguous `seq_num` `1..40`
  * `FileSink` Two-Key Safety rejections (`BLOCK`, empty/`system` `approved_by`, empty `idempotency_key`), non-mutating idempotent `promote` replay (`mtime_ns` unchanged), and atomic `rollback` restoring exact prior `active.json`
  * All 13 concrete hostile fixtures verified against `fixtures/hostile/manifest.json` (`sha256`, `byte_size`, `pinned_offsets`, 3-sheet `.xlsx`), deterministic `52,428,801`-byte oversize probe verified, and 32 messy-header eval cases verified (`<= 5` sample values)

---

## 4. Frozen M0–M1 Deliverables (`ACCEPT = read-only` unless escalated)

* **M0 Frozen Baseline (`0c19c8b`):** `SPEC.md`, `kpi.yml`, `tasks.py`, `scripts/{inject_lessons,verify_ui}.py`, `.agents/{hooks.json,lessons/*}`, `.fde/{GAP_REGISTER,BOTTLENECKS}.md`, `.fde/EVIDENCE/M0/doctor.txt`, `.gitignore`, `onboarding-pipeline/pyproject.toml`, `ui/{index.html,styles.css,app.js}`.
* **M1 Contracts & Plan:** `PLAN.md`, `connector.schema.json`, `ui/api-contract.json`.
* **M1 Stdlib Store, Sink & CLI GC:** `onboarding-pipeline/onboard/store/{__init__,db,sink}.py`, `onboarding-pipeline/onboard/__main__.py`.
* **M1 Hostile Probes, Eval & Connectors:** `fixtures/hostile/{01..13.*,make_oversize_probe.py,manifest.json}`, `fixtures/eval/messy_headers_eval.json`, `fixtures/connectors/class-{a,b,c,d,e}.json`.
* **M1 ADRs, Explainer & Tests:** `docs/adr/ADR-00{1,2,3,4}-*.md`, `docs/explain/m1-storage-and-sink.md`, `tests/{test_store,test_sink,test_hostile_and_contracts}.py`.

---

## 5. Next Session Entrypoint (Milestone M2)

Start a **fresh Antigravity session** reading `AGENTS.md`, `SPEC.md`, and `.fde/STATE.md` only.

**Milestone M2 Scope (`Walking Skeleton + Live Upload API`):**
1. Write M2 `PLAN.md` and lock `tests/golden/class-a-expected.txt` FIRST (before implementation code).
2. Build the 6-stage stdlib pipeline engine (`intake`, `map`, `gate1`, `normalise`, `gate2`, `publish`, `receipt`) wired to `onboard/store/db.py` and `FileSink`, with `mapping_memory` resolving known headers at `0` LLM calls and `<= 5` masked sample rows enforced.
3. Build the HTTP/SSE upload & run server (`onboarding-pipeline/onboard/server/`) honoring `ui/api-contract.json` and wired to `python3 -m onboard serve` and `python3 -m onboard run`.
