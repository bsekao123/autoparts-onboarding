# Milestone M0 Execution Plan (`PLAN.md`)

**Milestone:** M0 — Harness, Hooks, Spec & Clean Scaffold  
**Orchestrator:** Gemini 4 Neon (High) — owns `SPEC.md`, `PLAN.md`, final `.fde/STATE.md` checkpoint, and conflict resolution.  
**Workers:** Parallel Gemini 4 Hydrogen (Medium) implementation workers on strictly disjoint paths, followed by an independent read-only Gemini 4 Hydrogen (Low) Verifier.

---

## 1. M0 Deliverable File Tree & Single-Owner Path Assignment `[S]`

| Worker | Model / Reasoning | Owned Paths (Write Allowed) | Forbidden Paths |
| :--- | :--- | :--- | :--- |
| **Orchestrator** | Gemini 4 Neon (`high`) | `SPEC.md`, `PLAN.md`, final `.fde/STATE.md` checkpoint, `.fde/EVIDENCE/M0/doctor.txt` | Implementation code in `tasks.py`, `onboard/`, `ui/`, `scripts/` |
| **Worker A: Harness & Ops Scaffold Engineer** | Gemini 4 Hydrogen (`medium`) | `.fde/STATE.md`, `.fde/GAP_REGISTER.md`, `.fde/DELTA_LOG.jsonl`, `.fde/BOTTLENECKS.md`, `.agents/hooks.json`, `.agents/lessons/.gitkeep`, `.agents/lessons/2026-12-10-m0-baseline-guardrails.md`, `scripts/inject_lessons.py`, `.gitignore`, `kpi.yml` | `SPEC.md`, `PLAN.md`, `tasks.py`, `scripts/verify_ui.py`, `onboarding-pipeline/`, `ui/` |
| **Worker B: Package & UI Skeleton Engineer** | Gemini 4 Hydrogen (`medium`) | `onboarding-pipeline/pyproject.toml`, `onboarding-pipeline/onboard/__init__.py`, `onboarding-pipeline/onboard/__main__.py`, `onboarding-pipeline/onboard/{store,intake,checks,gates,normalize,metrics,server}/__init__.py`, `ui/index.html`, `ui/styles.css`, `ui/app.js` | `SPEC.md`, `PLAN.md`, `.fde/`, `.agents/`, `tasks.py`, `scripts/`, `.gitignore`, `kpi.yml` |
| **Worker C: Task Runner & AST Linter Engineer** | Gemini 4 Hydrogen (`medium`) | `tasks.py`, `scripts/verify_ui.py` | `SPEC.md`, `PLAN.md`, `.fde/`, `.agents/`, `onboarding-pipeline/`, `ui/`, `.gitignore`, `kpi.yml`, `scripts/inject_lessons.py` |
| **Verifier: Read-Only M0 Auditor** | Gemini 4 Hydrogen (`low`) | Read-only audit across workspace (no edits to production files) | All production file writes |

---

## 2. Micro-Granular Ambition Targets for M0 `[S][A][D][R]`

* **`[S]` Speed:**
  * Disjoint 3-worker parallel fan-out across `.fde`/`.agents`/`kpi.yml`, `onboarding-pipeline/`+`ui/`, and `tasks.py`+`scripts/verify_ui.py`.
  * `python3 tasks.py doctor` and `python3 tasks.py lint` run in `< 3` seconds using 100% Python stdlib.
* **`[A]` Altitude:**
  * `.fde/DELTA_LOG.jsonl` schema strictly enforces `active_bottleneck_id`, `commercial_outcome`, and `abstraction_rung` (`1`–`5`), with Rule-of-Three promotion enforcement in `tasks.py lint`.
  * `.fde/BOTTLENECKS.md` enumerates initial system bottlenecks (`B-01`–`B-15`) and operational failure modes (`F-01`–`F-13`) ranked by `volume * wait_time`.
* **`[D]` Depth:**
  * Scoped AST linter in `tasks.py lint` checks:
    1. `.yaml`/`.yml` file opens require `encoding="utf-8-sig"` and `\ufeff` stripping (scoped so binary `"rb"` reads do not false-positive).
    2. CLI entrypoints (`onboard/__main__.py`, `tasks.py`, `scripts/*.py`) call `sys.stdout.reconfigure(encoding="utf-8")`.
    3. 100% stdlib import purity inside `onboard/{store,checks,gates,normalize,metrics}/`.
    4. `CREATE TABLE` DDL in `onboard/store/` requires `STRICT` (excluding `VIRTUAL TABLE`), and SQLite connect helpers set `busy_timeout`.
    5. LLM mapper calls cap masked sample rows at `<= 5`.
    6. `.fde/DELTA_LOG.jsonl` schema and Rule-of-Three check.
  * `tasks.py doctor` checks non-synced `DATA_DIR`, Python/SQLite/Node/Chromium/Playwright availability, UTF-8 stdout, and workspace write permissions.
  * `tasks.py ui-check` delegates to `scripts/verify_ui.py` implementing Tier 1 (Playwright/headless Chromium) and Tier 2 (Python `html.parser` + CSS custom-property resolver + HTTP/SSE fallback).
* **`[R]` Range:**
  * `kpi.yml` (`status: proposed`) includes `mapping_memory_hit_rate`, `llm_calls_per_onboarding`, operational WIP/throughput metrics, and explicit **Goodhart Guards**.
  * `.agents/hooks.json` automates `SessionStart` lesson injection (`scripts/inject_lessons.py`) and `Stop` verification (`python3 tasks.py lint && python3 tasks.py doctor`, `max_attempts: 3`).

---

## 3. Verification & Exit Gate Commands

Every M0 task must satisfy the following deterministic exit checks before M0 Gate sign-off:

1. `python3 scripts/inject_lessons.py` -> exits `0`, emits up to 5 latest lessons from `.agents/lessons/`.
2. `python3 tasks.py doctor` -> exits `0`, confirms non-synced `DATA_DIR`, UTF-8 stdout, SQLite `STRICT` support (>=3.37), and runtime availability.
3. `python3 tasks.py lint` -> exits `0`, validates all 6 scoped AST & schema rules with zero false positives.
4. `python3 tasks.py ui-check` -> exits `0`, verifies `ui/index.html` and `ui/styles.css` define `--brand-primary`, `--brand-accent`, and `--brand-surface` placeholders via Tier 2 deterministic fallback (and reports Tier 1 browser readiness).
5. `PYTHONPATH=onboarding-pipeline python3 -m onboard --help` -> exits `0`, confirms CLI entrypoint works with UTF-8 stdout.
6. Raw outputs of `python3 tasks.py doctor` and `python3 tasks.py lint` captured verbatim in `.fde/EVIDENCE/M0/doctor.txt`.
7. Independent Read-Only Verifier (`gemini-4-hydrogen`, `low`) verifies AST linter negative cases (using ephemeral in-memory/temp checks without modifying repo files), hook wiring, gitignore coverage, and `SPEC.md` compliance.
8. Orchestrator checkpoints `.fde/STATE.md` with exact environment paths, `DATA_DIR` location, `active_bottleneck_id`, and M0 exit status, then outputs the 6-part M0 Gate Report.
