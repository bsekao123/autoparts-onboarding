"""Adversary Mutation Suite for Gate 1, SPC, and Gate 2 (100% stdlib, Zero-AI)."""

from __future__ import annotations

import copy
import csv
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_ROOT = REPO_ROOT / "onboarding-pipeline"
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

os.environ["ONBOARD_LLM_ENABLED"] = "0"

from onboard.pipeline import publish_run, run_pipeline  # noqa: E402
from onboard.store import init_store  # noqa: E402

FROZEN_CLOCK = "2026-12-10T12:00:00Z"
FEED_TS = "2026-12-10T11:30:00Z"

CSV_HEADERS = [
    "MFG_ITEM_NO",
    "AAIA_BRAND",
    "WHSE_ON_HAND_QTY",
    "JOBBER_UNIT_COST",
    "MSRP_LIST",
    "CORE_DEPOSIT",
    "UPC_EAN_14",
    "PIES_PartTerminology",
    "SUPERSEDED_BY_SKU",
    "EXPORT_TS_UTC",
    "aces_fitment_id",
]

_BRANDS = ["ACDELCO", "FELPRO", "DENSO", "MOOG", "BOSCH", "BREMBO"]
_CATEGORIES = [
    "Disc Brake Rotor",
    "Engine Valve Cover Gasket Set",
    "Alternator",
    "Suspension Ball Joint",
    "Starter Motor",
    "Ceramic Brake Pad Set",
]


def _build_baseline_connector() -> dict[str, Any]:
    """Load Class B connector and tune thresholds for deterministic mutation testing."""
    cfg_path = REPO_ROOT / "fixtures" / "connectors" / "class-b.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    cfg["connector_id"] = "conn_mutation_baseline"
    cfg["supplier_id"] = "sup_mutation_baseline"
    cfg["supplier_name"] = "Mutation Baseline Auto Supply"
    gate1 = cfg.setdefault("gates", {}).setdefault("gate1", {})
    gate1["constant_qty_trap_min_rows"] = 20
    gate1["price_outlier_median_multiple"] = 10.0
    gate1["cliff_to_zero_drop_pct"] = 80.0
    gate1["sku_collapse_drop_pct"] = 50.0
    gate1["max_blank_brand_pct"] = 5.0
    gate1["distribution_drift_pct"] = 50.0
    return cfg


def _build_clean_rows(count: int = 25, *, qoh_delta: int = 0, price_delta: float = 0.0) -> list[dict[str, str]]:
    """Build a clean 25-row automotive feed with varied quantities and 100% ACES fitment."""
    rows: list[dict[str, str]] = []
    for idx in range(1, count + 1):
        brand = _BRANDS[(idx - 1) % len(_BRANDS)]
        category = _CATEGORIES[(idx - 1) % len(_CATEGORIES)]
        part_num = f"AP-{1000 + idx}"
        qoh = 5 + (idx % 17) + qoh_delta
        unit_price = round(25.00 + ((idx % 10) * 5.00) + price_delta, 2)
        msrp = round(unit_price * 1.5, 2)
        core = 25.00 if idx % 5 == 0 else 0.00
        gtin = f"00021000{100000 + idx}"
        rows.append(
            {
                "MFG_ITEM_NO": part_num,
                "AAIA_BRAND": brand,
                "WHSE_ON_HAND_QTY": str(qoh),
                "JOBBER_UNIT_COST": f"{unit_price:.2f}",
                "MSRP_LIST": f"{msrp:.2f}",
                "CORE_DEPOSIT": f"{core:.2f}",
                "UPC_EAN_14": gtin,
                "PIES_PartTerminology": category,
                "SUPERSEDED_BY_SKU": "",
                "EXPORT_TS_UTC": FEED_TS,
                "aces_fitment_id": f"ACES-{20000 + idx}",
            }
        )
    return rows


def _rows_to_csv_bytes(rows: list[dict[str, str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_HEADERS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def _get_llm_calls(conn: Any, run_id: str) -> int:
    row = conn.execute(
        "SELECT llm_calls FROM pipeline_runs WHERE run_id = ? LIMIT 1;",
        (run_id,),
    ).fetchone()
    return int(row["llm_calls"]) if row is not None else -1


def _run_feed(
    tmp_root: Path,
    case_name: str,
    connector_cfg: dict[str, Any],
    feed_bytes: bytes,
    *,
    filename: str = "feed.csv",
    baseline_bytes: bytes | None = None,
) -> tuple[dict[str, Any], int]:
    """Execute run_pipeline (with optional PUBLISHED baseline first) in an isolated DATA_DIR."""
    data_dir = tmp_root / case_name
    data_dir.mkdir(parents=True, exist_ok=True)
    _, conn = init_store(data_dir)
    try:
        if baseline_bytes is not None:
            base_path = data_dir / "baseline.csv"
            base_path.write_bytes(baseline_bytes)
            base_res = run_pipeline(
                conn,
                data_dir,
                connector_config=connector_cfg,
                input_path=base_path,
                filename="baseline.csv",
                clock=FROZEN_CLOCK,
                llm_enabled=False,
            )
            publish_run(
                conn,
                data_dir,
                base_res["run_id"],
                idempotency_key=f"pub-{case_name}",
                approved_by="operator",
                clock=FROZEN_CLOCK,
            )

        feed_path = data_dir / filename
        feed_path.write_bytes(feed_bytes)
        res = run_pipeline(
            conn,
            data_dir,
            connector_config=connector_cfg,
            input_path=feed_path,
            filename=filename,
            clock=FROZEN_CLOCK,
            llm_enabled=False,
        )
        llm_calls = _get_llm_calls(conn, res["run_id"])
        return res, llm_calls
    finally:
        conn.close()


def _audit_clean_runs(tmp_root: Path, base_cfg: dict[str, Any]) -> dict[str, Any]:
    """Verify 0 false positives on clean baseline + clean Class A/B/C/E fixtures."""
    clean_checks: list[dict[str, Any]] = []
    false_positives = 0

    # 1. Clean 25-row baseline -> publish -> 2nd clean run with slight normal variation
    clean1_bytes = _rows_to_csv_bytes(_build_clean_rows(25))
    clean2_bytes = _rows_to_csv_bytes(_build_clean_rows(25, qoh_delta=1, price_delta=1.00))
    res_clean2, llm_calls = _run_feed(
        tmp_root,
        "clean_baseline_followup",
        copy.deepcopy(base_cfg),
        clean2_bytes,
        baseline_bytes=clean1_bytes,
    )
    g1 = res_clean2["gate1"]
    g2 = res_clean2["gate2"]
    fp = (
        g1["critical_count"]
        + g1["warning_count"]
        + g1["spc_anomaly_count"]
        + g2["critical_count"]
        + g2["warning_count"]
        + (0 if res_clean2["verdict"] == "PASS" else 1)
        + (0 if llm_calls == 0 else 1)
    )
    false_positives += fp
    clean_checks.append(
        {
            "name": "clean_25row_published_followup",
            "verdict": res_clean2["verdict"],
            "critical_count": g1["critical_count"] + g2["critical_count"],
            "warning_count": g1["warning_count"] + g2["warning_count"],
            "spc_anomaly_count": g1["spc_anomaly_count"],
            "llm_calls": llm_calls,
            "passed": fp == 0,
        }
    )

    # 2. Clean Class A, B, C, E fixtures
    fixture_cases = [
        ("class_a_nexpart.xml", "class-a.json", None),
        ("class_b_erp.csv", "class-b.json", None),
        ("class_c_rest_api.json", "class-c.json", None),
        ("class_e_spreadsheet.xlsx", "class-e.json", "Inventory_2026"),
    ]
    for sample_name, conn_name, sheet in fixture_cases:
        data_dir = tmp_root / f"clean_{sample_name}"
        data_dir.mkdir(parents=True, exist_ok=True)
        _, conn = init_store(data_dir)
        try:
            cfg = json.loads((REPO_ROOT / "fixtures" / "connectors" / conn_name).read_text(encoding="utf-8-sig"))
            res = run_pipeline(
                conn,
                data_dir,
                connector_config=cfg,
                input_path=REPO_ROOT / "fixtures" / "samples" / sample_name,
                selected_sheet=sheet,
                clock=FROZEN_CLOCK,
                llm_enabled=False,
            )
            f_llm = _get_llm_calls(conn, res["run_id"])
        finally:
            conn.close()

        fg1 = res["gate1"]
        fg2 = res["gate2"]
        f_fp = (
            fg1["critical_count"]
            + fg1["spc_anomaly_count"]
            + fg2["critical_count"]
            + (0 if res["verdict"] == "PASS" else 1)
            + (0 if f_llm == 0 else 1)
        )
        false_positives += f_fp
        clean_checks.append(
            {
                "name": f"clean_{sample_name}",
                "verdict": res["verdict"],
                "critical_count": fg1["critical_count"] + fg2["critical_count"],
                "warning_count": fg1["warning_count"] + fg2["warning_count"],
                "spc_anomaly_count": fg1["spc_anomaly_count"],
                "llm_calls": f_llm,
                "passed": f_fp == 0,
            }
        )

    return {
        "false_positives": false_positives,
        "checks": clean_checks,
    }


def _build_mutation_cases() -> list[dict[str, Any]]:
    """Define the 12 adversary mutation cases and their exact expected assertions."""
    clean_rows = _build_clean_rows(25)

    def _mutate_price_outlier() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[0]["JOBBER_UNIT_COST"] = "999.00"
        return _rows_to_csv_bytes(rows)

    def _mutate_cliff_to_zero() -> bytes:
        rows = copy.deepcopy(clean_rows)
        for i in range(23):  # 92% drop to 0
            rows[i]["WHSE_ON_HAND_QTY"] = "0"
        return _rows_to_csv_bytes(rows)

    def _mutate_constant_qty_999() -> bytes:
        rows = copy.deepcopy(clean_rows)
        for row in rows:
            row["WHSE_ON_HAND_QTY"] = "999"
        return _rows_to_csv_bytes(rows)

    def _mutate_sku_collapse() -> bytes:
        rows = copy.deepcopy(clean_rows[:5])  # 80% SKU count drop
        return _rows_to_csv_bytes(rows)

    def _mutate_distribution_drift() -> bytes:
        rows = copy.deepcopy(clean_rows)
        for row in rows:
            new_price = float(row["JOBBER_UNIT_COST"]) * 3.0
            row["JOBBER_UNIT_COST"] = f"{new_price:.2f}"
        return _rows_to_csv_bytes(rows)

    def _mutate_blank_brand() -> bytes:
        rows = copy.deepcopy(clean_rows)
        for idx in (2, 7, 14):  # 3/25 = 12% > 5%
            rows[idx]["AAIA_BRAND"] = ""
        return _rows_to_csv_bytes(rows)

    def _mutate_negative_qty() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[6]["WHSE_ON_HAND_QTY"] = "-5"
        return _rows_to_csv_bytes(rows)

    def _mutate_zero_price() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[12]["JOBBER_UNIT_COST"] = "0.00"
        return _rows_to_csv_bytes(rows)

    def _mutate_duplicate_sku() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[24]["AAIA_BRAND"] = rows[0]["AAIA_BRAND"]
        rows[24]["MFG_ITEM_NO"] = rows[0]["MFG_ITEM_NO"]
        return _rows_to_csv_bytes(rows)

    def _mutate_cp1252_mojibake() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[10]["PIES_PartTerminology"] = "Driver__MOJIBAKE__Side Mirror"
        raw = _rows_to_csv_bytes(rows)
        return raw.replace(b"__MOJIBAKE__", b"\x92s ")

    def _mutate_zero_aces_fitment() -> bytes:
        rows = copy.deepcopy(clean_rows)
        for row in rows:
            row["aces_fitment_id"] = ""
        return _rows_to_csv_bytes(rows)

    def _mutate_negative_core_charge() -> bytes:
        rows = copy.deepcopy(clean_rows)
        rows[4]["CORE_DEPOSIT"] = "-25.00"
        return _rows_to_csv_bytes(rows)

    return [
        {
            "name": "price_outlier_10x",
            "expected_check_id": "spc.price_outlier_10x",
            "expect_spc_badge": True,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": False,
            "build_bytes": _mutate_price_outlier,
        },
        {
            "name": "cliff_to_zero_stock",
            "expected_check_id": "spc.cliff_to_zero",
            "expect_spc_badge": True,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": True,
            "build_bytes": _mutate_cliff_to_zero,
        },
        {
            "name": "constant_qty_999_trap",
            "expected_check_id": "spc.constant_qty_trap",
            "expect_spc_badge": True,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": False,
            "build_bytes": _mutate_constant_qty_999,
        },
        {
            "name": "sku_count_collapse",
            "expected_check_id": "spc.sku_collapse",
            "expect_spc_badge": True,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": True,
            "build_bytes": _mutate_sku_collapse,
        },
        {
            "name": "distribution_shift_drift",
            "expected_check_id": "spc.distribution_drift",
            "expect_spc_badge": True,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": True,
            "build_bytes": _mutate_distribution_drift,
        },
        {
            "name": "blank_brand_drift",
            "expected_check_id": "gate1.blank_brand",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "needs_baseline": False,
            "build_bytes": _mutate_blank_brand,
        },
        {
            "name": "negative_qty",
            "expected_check_id": "gate1.negative_qty",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "needs_baseline": False,
            "build_bytes": _mutate_negative_qty,
        },
        {
            "name": "zero_price",
            "expected_check_id": "gate1.non_positive_price",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "needs_baseline": False,
            "build_bytes": _mutate_zero_price,
        },
        {
            "name": "duplicate_sku",
            "expected_check_id": "gate1.duplicate_sku",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "needs_baseline": False,
            "build_bytes": _mutate_duplicate_sku,
        },
        {
            "name": "cp1252_mojibake",
            "expected_check_id": "gate1.encoding_mojibake",
            "expect_spc_badge": False,
            "expected_severity": "WARNING",
            "expected_verdict": None,
            "needs_baseline": False,
            "build_bytes": _mutate_cp1252_mojibake,
        },
        {
            "name": "zero_aces_fitment",
            "expected_check_id": "gate2.aces_fitment_coverage",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "expected_fitment_pct": 0.0,
            "needs_baseline": False,
            "build_bytes": _mutate_zero_aces_fitment,
        },
        {
            "name": "negative_core_charge",
            "expected_check_id": "gate2.negative_core_charge",
            "expect_spc_badge": False,
            "expected_severity": "CRITICAL",
            "expected_verdict": "BLOCK",
            "needs_baseline": False,
            "build_bytes": _mutate_negative_core_charge,
        },
    ]


def run_mutation_suite() -> dict[str, Any]:
    """Run clean-run false-positive audit and 12 adversary gate/SPC mutations."""
    os.environ["ONBOARD_LLM_ENABLED"] = "0"
    base_cfg = _build_baseline_connector()
    baseline_bytes = _rows_to_csv_bytes(_build_clean_rows(25))

    with tempfile.TemporaryDirectory(prefix="onboard_mutate_") as tmp_str:
        tmp_root = Path(tmp_str)
        clean_audit = _audit_clean_runs(tmp_root, base_cfg)

        cases = _build_mutation_cases()
        results: list[dict[str, Any]] = []
        caught_count = 0
        total_llm_calls = sum(c["llm_calls"] for c in clean_audit["checks"])

        for case in cases:
            mutated_bytes = case["build_bytes"]()
            res, llm_calls = _run_feed(
                tmp_root,
                f"mut_{case['name']}",
                copy.deepcopy(base_cfg),
                mutated_bytes,
                baseline_bytes=baseline_bytes if case["needs_baseline"] else None,
            )
            total_llm_calls += llm_calls

            all_findings = list(res["gate1"]["findings"]) + list(res["gate2"]["findings"])
            matching = [f for f in all_findings if f.get("check_id") == case["expected_check_id"]]
            spc_badge_ids = {b.get("check_id") for b in res["gate1"].get("spc_anomalies", [])}

            has_finding = len(matching) > 0
            sev_ok = any(f.get("severity") == case["expected_severity"] for f in matching) if has_finding else False
            badge_ok = (
                (case["expected_check_id"] in spc_badge_ids)
                and any(bool(f.get("is_spc_anomaly")) for f in matching)
                if case["expect_spc_badge"]
                else all(not bool(f.get("is_spc_anomaly")) for f in matching)
            )
            verdict_ok = (
                res["verdict"] == case["expected_verdict"]
                if case["expected_verdict"] is not None
                else True
            )
            fitment_ok = True
            if "expected_fitment_pct" in case:
                actual_pct = float(res["gate2"]["aces_pies_coverage"]["aces_fitment_coverage_pct"])
                fitment_ok = actual_pct == float(case["expected_fitment_pct"])

            caught = has_finding and sev_ok and badge_ok and verdict_ok and fitment_ok and llm_calls == 0
            if caught:
                caught_count += 1

            results.append(
                {
                    "name": case["name"],
                    "expected_check_id": case["expected_check_id"],
                    "caught": caught,
                    "verdict": res["verdict"],
                    "spc_badges": sorted(spc_badge_ids),
                    "llm_calls": llm_calls,
                    "finding_count": len(matching),
                }
            )

        total = len(cases)
        recall = caught_count / float(total) if total > 0 else 0.0
        return {
            "clean_audit": clean_audit,
            "false_positives": clean_audit["false_positives"],
            "total_mutations": total,
            "caught_mutations": caught_count,
            "recall": recall,
            "llm_calls": total_llm_calls,
            "mutations": results,
        }


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    summary = run_mutation_suite()
    fp = summary["false_positives"]
    caught = summary["caught_mutations"]
    total = summary["total_mutations"]
    recall_pct = summary["recall"] * 100.0
    llm_calls = summary["llm_calls"]

    print("=== AutoParts.com Adversary Mutation Suite (Zero-AI) ===")
    print(f"Clean-run false positives: {fp}")
    for chk in summary["clean_audit"]["checks"]:
        status = "PASS" if chk["passed"] else "FAIL"
        print(
            f"  [{status}] {chk['name']}: verdict={chk['verdict']} "
            f"crit={chk['critical_count']} warn={chk['warning_count']} "
            f"spc={chk['spc_anomaly_count']} llm_calls={chk['llm_calls']}"
        )

    print(f"Mutation recall: {caught}/{total} = {recall_pct:.1f}%")
    for mut in summary["mutations"]:
        status = "CAUGHT" if mut["caught"] else "MISSED"
        print(
            f"  [{status}] {mut['name']} -> {mut['expected_check_id']} "
            f"(verdict={mut['verdict']}, badges={mut['spc_badges']}, llm_calls={mut['llm_calls']})"
        )

    print(f"Total llm_calls={llm_calls}")
    return 0 if summary["recall"] == 1.0 and fp == 0 and llm_calls == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
