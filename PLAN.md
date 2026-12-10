# Milestone M2 Execution Plan (`PLAN.md`) — Walking Skeleton + Live Upload API

**Version:** 2.0 (Milestone M2 Locked Plan)  
**Contract:** Governed by [AGENTS.md](AGENTS.md) v2.7 and [SPEC.md](SPEC.md) v1.0  
**Baseline Commit:** `8412945` (M0–M1 frozen: `onboard/store/`, `connector.schema.json`, `ui/api-contract.json`, `fixtures/hostile/`, `fixtures/connectors/`)  
**Execution Order:** `PLAN.md -> GOLDEN FILE (tests/golden/class-a-expected.txt) -> CODE -> VERIFY`  
**Zero-Dependency Mandate:** 100% Python 3.13 standard library across ALL M2 modules (`intake/`, `normalize/`, `checks/`, `gates/`, `metrics/`, `server/`, `pipeline.py`, `config.py`, `__main__.py`) — zero third-party pip packages required.

---

## 1. Commercial Outcome & Ambition Targets `[S][A][D][R]`

* **`[S]` Speed:** Parallel disjoint Hydrogen Medium fan-out across Wave 1 (`intake/`, `normalize/`, `checks/+gates/+metrics/`), single-transaction batch inserts (`record_gate_findings`, `insert_staged_skus`), 64 KB chunked SHA-256 upload streaming, and `mapping_memory` SQLite cache lookup resolving known headers with `0` LLM calls.
* **`[A]` Altitude:** Prevent zero-fitment, corrupt-encoding, duplicate-SKU, and invalid-price SKUs from leaking into AutoParts.com search (`B-01`/`B-02`) while tagging every `stage_events` row with its operational clock owner (`operator`/`supplier`/`system`/`engineering`/`approval`).
* **`[D]` Depth:** Byte-level sniffing (UTF-8 BOM, UTF-16 LE/BE, cp1252 mojibake, CRLF/LF, delimiter sniffing, empty-after-BOM), OOXML `.xlsx` multi-sheet discovery via stdlib `zipfile` + `xml.etree.ElementTree`, XML distinct-child-tag record scoring + root timestamp attribute lifting, identity-mapped Gate 2 validation surfacing Gate-2-only findings (`0% fitment coverage`), strict `<= 5` masked sample row redaction cap, and byte-identical Class A golden report match.
* **`[R]` Range:** Dedicated SPC Anomaly Badges (`10x` median price outlier, cliff-to-zero, constant-qty trap, SKU collapse, distribution drift), One-Email Rule supplier diagnostic (`copy_ready: true`), Two-Key Publish safety (`FileSink.promote`), and SHA-256 `publish_snapshots` idempotent rollback.

---

## 2. Locked Module Contracts & Disjoint Worker Ownership

Frozen M0–M1 paths (`ACCEPT = read-only`): `onboard/store/db.py`, `onboard/store/sink.py`, `connector.schema.json`, `ui/api-contract.json`, `fixtures/hostile/*`, `fixtures/connectors/*`, `tests/golden/class-a-expected.txt`, `SPEC.md`, `PLAN.md`.

### Wave 1 — Parallel Implementation Workers (`gemini-4-hydrogen`, `medium`)

#### Worker A: Intake & Format Parser Engineer
* **OWNED PATHS:**
  * `onboarding-pipeline/onboard/intake/__init__.py`
  * `onboarding-pipeline/onboard/intake/sniff.py`
  * `onboarding-pipeline/onboard/intake/xlsx_reader.py`
  * `onboarding-pipeline/onboard/intake/xml_reader.py`
  * `onboarding-pipeline/onboard/intake/parsers.py`
* **Locked Public Interfaces:**
  * `SniffResult` dataclass: `detected_format: str`, `detected_encoding: str`, `delimiter: str | None`, `has_bom: bool`, `line_ending: str`, `has_mojibake: bool`, `mojibake_lines: tuple[int, ...]`, `sheets: tuple[str, ...]`, `requires_sheet_selection: bool`, `is_empty: bool`.
  * `ParsedFeed` dataclass: `sniff: SniffResult`, `headers: tuple[str, ...]`, `rows: tuple[dict[str, Any], ...]` (each row dict includes `"_line_number": int` and `"_raw_values": dict[str, str]`, plus lifted root attrs like `"@generated_at"`), `selected_sheet: str | None`, `xml_record_tag: str | None`, `warnings: tuple[dict[str, Any], ...]`.
  * `sniff_bytes(data: bytes, filename: str = "", configured_format: str | None = None, configured_encoding: str = "auto", configured_delimiter: str | None = None) -> SniffResult`
  * `sniff_file(path: Path | str, ...) -> SniffResult`
  * `list_xlsx_sheets(path_or_bytes: Path | str | bytes) -> list[str]`
  * `parse_xlsx(path_or_bytes: Path | str | bytes, sheet_name: str | None = None) -> tuple[tuple[str, ...], list[dict[str, Any]], str]`
  * `parse_xml(text_or_bytes: str | bytes, *, xml_record_tag: str | None = None, xml_root_timestamp_attr: str | None = None) -> tuple[tuple[str, ...], list[dict[str, Any]], str | None]`
  * `parse_feed_file(path: Path | str, *, filename: str = "", intake_config: Mapping[str, Any] | None = None, selected_sheet: str | None = None) -> ParsedFeed`
  * Must handle all 13 hostile fixtures (`01`..`13`), `fixtures/samples/class_a_nexpart.xml`, `str` value coercion, ragged rows without crashing, distinct-child-tag XML scoring (beating 15 decoy `<meta>` elements), root attribute lifting, multi-sheet `.xlsx` discovery & parsing via stdlib `zipfile` + `xml.etree.ElementTree`, and cp1252/mojibake line detection.

#### Worker B: Normalize & Mapping Memory Engineer
* **OWNED PATHS:**
  * `onboarding-pipeline/onboard/normalize/__init__.py`
  * `onboarding-pipeline/onboard/normalize/transforms.py`
  * `onboarding-pipeline/onboard/normalize/mapper.py`
  * `onboarding-pipeline/onboard/normalize/canonical.py`
* **Locked Public Interfaces (100% stdlib — AST Rule 3 & Rule 5 enforced):**
  * `CANONICAL_FIELDS: tuple[str, ...]` matching `connector.schema.json`.
  * `normalize_header(header: str) -> str`
  * `mask_sample_value(value: Any) -> str` and `collect_masked_samples(rows: Sequence[Mapping[str, Any]], header: str, *, max_sample_rows: int = 5) -> list[str]` (hard capped at `min(max_sample_rows, 5)` and slicing `[:5]`).
  * `MappingResult` dataclass: `resolved_map: dict[str, str]`, `unseen_proposals: list[dict[str, Any]]` (conforming to `$defs.UnseenMappingProposal`), `mapping_memory_hits: int`, `total_headers: int`, `llm_calls: int`, `requires_confirmation: bool`.
  * `resolve_headers(conn: sqlite3.Connection | None, supplier_id: str, headers: Sequence[str], rows: Sequence[Mapping[str, Any]], mapping_config: Mapping[str, Any], *, confirmed_mappings: Mapping[str, str] | None = None, llm_enabled: bool = False) -> MappingResult`
    * Resolution precedence: (1) `confirmed_mappings`, (2) `mapping_memory` SQLite lookup (`lookup_mapping_memory` -> increments `mapping_memory_hits`, `0` LLM calls), (3) `mapping_config["field_map"]` (exact or normalized match, `0` LLM calls), (4) deterministic alias heuristic -> emits `UnseenMappingProposal` with `masked_samples` (`<= 5` items).
  * `apply_mapping_to_rows(rows: Sequence[Mapping[str, Any]], resolved_map: Mapping[str, str]) -> list[dict[str, Any]]`
  * `normalize_brand_part(brand: str, part_number: str, brand_aliases: Mapping[str, str] | None = None, *, strip_leading_zeros: bool = False) -> tuple[str, str, str]` returning `(brand_norm, part_number_norm, canonical_sku)` where `brand_norm` is upper alphanumeric (after alias resolution), `part_number_norm` strips hyphens/spaces/punctuation and uppercases (preserving leading zeros unless `strip_leading_zeros=True`), and `canonical_sku = f"{brand_norm}:{part_number_norm}"`.
  * `normalize_rows(mapped_rows: Sequence[Mapping[str, Any]], connector_config: Mapping[str, Any]) -> list[dict[str, Any]]` returning canonical rows sorted deterministically by `(brand_norm, part_number_norm, line_number)` with fields: `line_number`, `brand_raw`, `brand_norm`, `part_number_raw`, `part_number_norm`, `sku`, `qoh`, `atp`, `unit_price`, `core_charge`, `description`, `has_fitment`, `aces_fitment`, `pies_specs`, `supersession`, `interchange_part`, `feed_timestamp`, `payload`.

#### Worker C: Checks, SPC, Gate Engine & Ops Metrics Engineer
* **OWNED PATHS:**
  * `onboarding-pipeline/onboard/checks/__init__.py`
  * `onboarding-pipeline/onboard/checks/gate1_checks.py`
  * `onboarding-pipeline/onboard/checks/spc.py`
  * `onboarding-pipeline/onboard/checks/gate2_checks.py`
  * `onboarding-pipeline/onboard/gates/__init__.py`
  * `onboarding-pipeline/onboard/gates/engine.py`
  * `onboarding-pipeline/onboard/gates/one_email.py`
  * `onboarding-pipeline/onboard/gates/report.py`
  * `onboarding-pipeline/onboard/metrics/__init__.py`
  * `onboarding-pipeline/onboard/metrics/ops.py`
* **Locked Public Interfaces (100% stdlib — AST Rule 3 enforced):**
  * `evaluate_gate1(mapped_rows: Sequence[Mapping[str, Any]], connector_config: Mapping[str, Any], *, sniff_info: Mapping[str, Any] | None = None, evaluated_at: str, previous_run_stats: Mapping[str, Any] | None = None) -> dict[str, Any]`
    * Returns `{"verdict": "PASS"|"WARN"|"BLOCK", "critical_count": int, "warning_count": int, "findings": list[dict], "spc_anomalies": list[dict]}`.
    * Checks: encoding/mojibake (`CRITICAL`), negative qty (`CRITICAL`), zero/negative price (`CRITICAL`), duplicate SKU (`CRITICAL`), blank brand % > `max_blank_brand_pct` (`CRITICAL` when exceeded, `WARNING` if >0 and <= threshold), freshness check against `stale_after_hours` (emits named warning `freshness.unverifiable` when timestamp missing in `warn_unverifiable` mode, `CRITICAL` in `strict` mode when missing or stale), plus SPC checks (`spc.price_outlier_10x`, `spc.constant_qty_trap`, `spc.cliff_to_zero`, `spc.sku_collapse`, `spc.distribution_drift`) returning `$defs.SpcAnomalyBadge` objects AND corresponding findings with `is_spc_anomaly=True`.
  * `evaluate_gate2(normalized_rows: Sequence[Mapping[str, Any]], connector_config: Mapping[str, Any]) -> dict[str, Any]`
    * Identity-mapped canonical validation against normalized rows.
    * Checks: ACES fitment coverage % vs `min_aces_fitment_coverage_pct` (explicitly produces Gate-2-only finding `gate2.aces_fitment_coverage`, e.g., `0% fitment coverage`), PIES completeness vs `pies_required_fields`, Brand+SKU collision (`duplicate_brand_sku_policy`), core charge isolation.
    * Returns `{"verdict": "PASS"|"WARN"|"BLOCK", "critical_count": int, "warning_count": int, "findings": list[dict], "aces_pies_coverage": {...}}`.
  * `combine_verdicts(gate1_verdict: str, gate2_verdict: str) -> str`
  * `build_one_email_diagnostic(...) -> dict[str, Any]` matching `$defs.OneEmailDiagnostic` (`copy_ready: True`).
  * `render_deterministic_report(run_summary: Mapping[str, Any], stage_events: Sequence[Mapping[str, Any]], gate1_result: Mapping[str, Any], gate2_result: Mapping[str, Any], normalized_rows: Sequence[Mapping[str, Any]], one_email: Mapping[str, Any]) -> str` — MUST match `tests/golden/class-a-expected.txt` byte-for-byte for `fixtures/samples/class_a_nexpart.xml` + `fixtures/connectors/class-a.json` at `evaluated_at="2026-12-10T12:00:00Z"`.
  * `compute_ops_metrics(conn)`, `compute_ops_queue(conn, wip_limit=10)`, `compute_ops_bottlenecks(conn)` matching `/api/ops/{metrics,queue,bottlenecks}`.

---

### Wave 2 — Pipeline Engine, CLI & HTTP/SSE Server (`gemini-4-hydrogen`, `medium`)

#### Worker D: Pipeline Orchestrator & HTTP/SSE Server Engineer
* **OWNED PATHS:**
  * `onboarding-pipeline/onboard/config.py`
  * `onboarding-pipeline/onboard/pipeline.py`
  * `onboarding-pipeline/onboard/__main__.py`
  * `onboarding-pipeline/onboard/server/__init__.py`
  * `onboarding-pipeline/onboard/server/multipart.py`
  * `onboarding-pipeline/onboard/server/sse.py`
  * `onboarding-pipeline/onboard/server/http_server.py`
* **Locked Responsibilities:**
  * `config.py`: Load declarative connectors from `.json` or `.yaml`/`.yml` (using `encoding="utf-8-sig"` + `.lstrip("\ufeff")` for AST Rule 1), seed connectors from `fixtures/connectors/` into DB on server startup if not present.
  * `pipeline.py`: End-to-end 6-stage engine (`run_pipeline`, `confirm_run_mappings`, `publish_run`, `hold_run`, `rollback_snapshot`, `get_run_state`, `get_run_findings`, `get_run_one_email`, `get_run_receipt`, `get_run_events`) wired to `onboard/store/db.py` and `FileSink`, deterministic `run_id = f"run-{connector_id}-{input_sha256[:12]}"` (disambiguated if already present), frozen `clock` injection, single-tx batch writes, `checkpoint_wal(conn)` after run completion.
  * `server/`: 100% stdlib `ThreadingHTTPServer` implementing EVERY endpoint in `ui/api-contract.json` (`/api/health`, `/api/uploads`, `/api/runs`, `/api/runs/{id}`, `/api/runs/{id}/events`, `/api/runs/{id}/mappings/confirm`, `/api/runs/{id}/findings`, `/api/runs/{id}/one-email`, `/api/runs/{id}/publish`, `/api/runs/{id}/hold`, `/api/runs/{id}/receipt`, `/api/snapshots/{id}/rollback`, `/api/templates/class-e`, `/api/ops/{metrics,queue,bottlenecks}`, plus static `ui/` file serving). Streaming upload enforces 50 MB / `ONBOARD_MAX_UPLOAD_MB` cap returning `413`.
  * `__main__.py`: Wires `onboard run` (with `--connector`, `--clock`, `--data-dir`, `--run-id`, `--sheet`, `--format`), `onboard serve` (with `--host`, `--port`, `--data-dir`), `onboard gc`, `onboard metrics`, `onboard queue`, `onboard bottleneck` while preserving `sys.stdout.reconfigure(encoding="utf-8")`.

---

### Wave 3 — M2 Test Suite (`gemini-4-hydrogen`, `medium`)

#### Worker E: M2 Verification & Test Engineer
* **OWNED PATHS:**
  * `tests/test_m2_intake.py`
  * `tests/test_m2_pipeline_golden.py`
  * `tests/test_m2_server_sse.py`
* **Coverage:**
  * All 13 hostile fixtures parsed & sniffed accurately (BOM, UTF-16 LE/BE, cp1252 mojibake, semicolon, 3-sheet `.xlsx` discovery & sheet parse, ragged CSV, CRLF, XML distinct-child scoring & root attr lifting, nested JSON, SPC seeded defects, empty-after-BOM, pipe leading zeros).
  * Class A golden byte-for-byte match against `tests/golden/class-a-expected.txt` (and determinism across 2 runs with frozen clock).
  * `mapping_memory` 0-LLM cache hit + unseen header pause (`AWAITING_MAPPING_CONFIRMATION`) + `<= 5` masked sample row cap + human confirmation resume + second-run `mapping_memory` hit.
  * Two-Key Publish (`FileSink.promote` rejects `system` or `BLOCK`, succeeds with human `approved_by` + idempotency replay) + SHA-256 `publish_snapshots` rollback.
  * Live HTTP/SSE server integration tests on ephemeral port: `/api/health`, multipart + raw upload, 413 oversize cap, multi-sheet `.xlsx` sheet enumeration, `/api/runs`, live SSE `text/event-stream` with monotonic `seq_num`, `/api/runs/{id}/findings`, `/api/runs/{id}/one-email`, `/api/runs/{id}/publish`, `/api/runs/{id}/receipt`, `/api/snapshots/{id}/rollback`, `/api/ops/{metrics,queue,bottlenecks}`, `/api/templates/class-e`.

---

### Wave 4 — Independent Read-Only Verifier / Adversary (`gemini-4-hydrogen`, `low`)

* **OWNED PATHS:** Read-only audit + `.fde/EVIDENCE/M2/verify.txt` only (never modifies production code or tests).
* **Exit Checks Executed:**
  1. `python3 tasks.py test`
  2. `python3 tasks.py lint`
  3. `python3 tasks.py doctor`
  4. Independent CLI golden diff: `PYTHONPATH=onboarding-pipeline python3 -m onboard run fixtures/samples/class_a_nexpart.xml --connector fixtures/connectors/class-a.json --clock 2026-12-10T12:00:00Z --data-dir <tmp>` compared byte-for-byte against `tests/golden/class-a-expected.txt`.
  5. Live HTTP upload + SSE + Two-Key Publish + Rollback adversarial probe against `python3 -m onboard serve`.
  6. AST Rule 3 stdlib-purity & Rule 5 `<= 5` redaction audit across every new M2 file.
