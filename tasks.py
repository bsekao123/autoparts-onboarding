#!/usr/bin/env python3
"""AutoParts.com Onboarding Pipeline — Task Runner & Scoped AST Linter.

100% Python stdlib. Supports:
  doctor, lint, ui-check, test, parity, mutate, build
"""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent

CLOUD_SYNC_TOKENS: tuple[str, ...] = (
    "onedrive",
    "google drive",
    "googledrive",
    "my drive",
    "dropbox",
    "icloud",
    "cloudstorage",
    "box sync",
)

SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        ".fde",
        "DATA_DIR",
    }
)

STDLIB_CORE_SUBDIRS: frozenset[str] = frozenset(
    {"store", "checks", "gates", "normalize", "metrics"}
)

CREATE_TABLE_RE = re.compile(r"\bCREATE\s+TABLE\b", re.IGNORECASE)
CREATE_VIRTUAL_TABLE_RE = re.compile(r"\bCREATE\s+VIRTUAL\s+TABLE\b", re.IGNORECASE)
STRICT_RE = re.compile(r"\bSTRICT\b", re.IGNORECASE)

LLM_MAPPER_SECONDARIES: tuple[str, ...] = (
    "map",
    "header",
    "propose",
    "sample",
    "prompt",
)
SAMPLE_LIMIT_KWARGS: frozenset[str] = frozenset(
    {"max_rows", "max_sample_rows", "sample_limit", "num_samples"}
)
LLM_CALL_KWARGS: frozenset[str] = frozenset(
    {"sample_rows", "max_sample_rows", "max_rows", "sample_limit", "num_samples"}
)


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_cli_entrypoint(rel_path: str) -> bool:
    if rel_path == "tasks.py":
        return True
    if rel_path == "onboarding-pipeline/onboard/__main__.py":
        return True
    if rel_path.startswith("scripts/") and rel_path.endswith(".py"):
        return True
    return False


def _is_core_stdlib_module(rel_path: str) -> bool:
    prefix = "onboarding-pipeline/onboard/"
    if not rel_path.startswith(prefix) or not rel_path.endswith(".py"):
        return False
    rest = rel_path[len(prefix) :]
    top_pkg = rest.split("/", 1)[0]
    return top_pkg in STDLIB_CORE_SUBDIRS


def _is_store_module(rel_path: str) -> bool:
    return rel_path.startswith("onboarding-pipeline/onboard/store/") and rel_path.endswith(".py")


def _extract_str_from_expr(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for val in node.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                parts.append(val.value)
        return "".join(parts)
    return None


def _get_call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _get_dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _get_dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _get_kwarg(node: ast.Call, name: str) -> ast.AST | None:
    for kw in node.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _is_exempt_open_mode(call: ast.Call) -> bool:
    call_name = _get_call_name(call)
    if call_name == "read_text":
        return False

    mode_node = _get_kwarg(call, "mode")
    if mode_node is None and len(call.args) >= 2:
        mode_node = call.args[1]
    if mode_node is None:
        return False

    mode_str = _extract_str_from_expr(mode_node)
    if mode_str is None:
        return False
    if "b" in mode_str:
        return True
    if any(ch in mode_str for ch in ("w", "a", "x")) and "+" not in mode_str:
        return True
    return False


def _scope_has_bom_strip(scope_node: ast.AST) -> bool:
    for child in ast.walk(scope_node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            if "\ufeff" in child.value:
                return True
    return False


def _is_llm_mapper_name(name: str) -> bool:
    low = name.lower()
    return "llm" in low and any(tok in low for tok in LLM_MAPPER_SECONDARIES)


def _collect_string_literals(node: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            found.append((getattr(child, "lineno", 1), child.value))
        elif isinstance(child, ast.JoinedStr):
            text = _extract_str_from_expr(child)
            if text:
                found.append((getattr(child, "lineno", 1), text))
    return found


def _check_rule1_config_reads(
    tree: ast.AST, rel_path: str, violations: list[str]
) -> None:
    """Rule 1: Scoped .yaml/.yml opens require encoding='utf-8-sig' and BOM strip."""

    def visit_scope(node: ast.AST, fn_name: str, active_scope: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit_scope(child, child.name, child)
                continue
            if isinstance(child, ast.Call):
                cname = _get_call_name(child)
                if cname in ("open", "read_text"):
                    first_arg_str = (
                        _extract_str_from_expr(child.args[0]) if child.args else None
                    )
                    is_cfg_path = bool(
                        first_arg_str
                        and first_arg_str.lower().endswith((".yaml", ".yml"))
                    )
                    is_cfg_fn = "yaml" in fn_name.lower() or "yml" in fn_name.lower()
                    if (is_cfg_path or is_cfg_fn) and not _is_exempt_open_mode(child):
                        enc_node = _get_kwarg(child, "encoding")
                        enc_val = (
                            _extract_str_from_expr(enc_node) if enc_node is not None else None
                        )
                        if not enc_val or enc_val.lower() != "utf-8-sig":
                            violations.append(
                                f"{rel_path}:{child.lineno}: [Rule 1] Config open/read_text must specify encoding='utf-8-sig'"
                            )
                        elif not _scope_has_bom_strip(active_scope):
                            violations.append(
                                f"{rel_path}:{child.lineno}: [Rule 1] Config reader must strip '\\ufeff' BOM"
                            )
            visit_scope(child, fn_name, active_scope)

    visit_scope(tree, "", tree)


def _check_rule2_cli_stdout(
    tree: ast.AST, rel_path: str, violations: list[str]
) -> None:
    """Rule 2: CLI entrypoints must call sys.stdout.reconfigure(encoding='utf-8')."""
    if not _is_cli_entrypoint(rel_path):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            dotted = _get_dotted_name(node.func)
            if dotted == "sys.stdout.reconfigure":
                enc_node = _get_kwarg(node, "encoding")
                enc_val = _extract_str_from_expr(enc_node) if enc_node is not None else None
                if enc_val and enc_val.lower() == "utf-8":
                    return
    violations.append(
        f"{rel_path}:1: [Rule 2] CLI entrypoint missing sys.stdout.reconfigure(encoding='utf-8')"
    )


def _check_rule3_stdlib_purity(
    tree: ast.AST, rel_path: str, violations: list[str]
) -> None:
    """Rule 3: Core/store modules must only import Python stdlib or onboard."""
    if not _is_core_stdlib_module(rel_path):
        return
    allowed = sys.stdlib_module_names | {"onboard", "__future__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top not in allowed:
                    violations.append(
                        f"{rel_path}:{node.lineno}: [Rule 3] Non-stdlib import '{alias.name}' forbidden in core/store module"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                continue
            if node.module:
                top = node.module.split(".", 1)[0]
                if top not in allowed:
                    violations.append(
                        f"{rel_path}:{node.lineno}: [Rule 3] Non-stdlib import '{node.module}' forbidden in core/store module"
                    )


def _check_rule4_sqlite_strict(
    tree: ast.AST, rel_path: str, violations: list[str]
) -> None:
    """Rule 4: SQLite DDL in onboard/store/ must declare STRICT and set busy_timeout."""
    if not _is_store_module(rel_path):
        return

    for lineno, text in _collect_string_literals(tree):
        if CREATE_TABLE_RE.search(text) and not CREATE_VIRTUAL_TABLE_RE.search(text):
            if not STRICT_RE.search(text):
                violations.append(
                    f"{rel_path}:{lineno}: [Rule 4] CREATE TABLE in store/ must declare STRICT"
                )

    has_sqlite_connect_import = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
            if any(a.name == "connect" for a in node.names):
                has_sqlite_connect_import = True

    def is_connect_call(call: ast.Call) -> bool:
        dotted = _get_dotted_name(call.func)
        if dotted == "sqlite3.connect":
            return True
        if has_sqlite_connect_import and dotted == "connect":
            return True
        return False

    def scope_has_busy_timeout(scope: ast.AST) -> bool:
        for _, text in _collect_string_literals(scope):
            if "busy_timeout" in text.lower():
                return True
        return False

    def walk_scopes(node: ast.AST, current_fn: ast.AST | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk_scopes(child, child)
                continue
            if isinstance(child, ast.Call) and is_connect_call(child):
                target_scope = current_fn if current_fn is not None else tree
                if not scope_has_busy_timeout(target_scope):
                    violations.append(
                        f"{rel_path}:{child.lineno}: [Rule 4] sqlite3.connect must configure busy_timeout in same scope"
                    )
            walk_scopes(child, current_fn)

    walk_scopes(tree, None)


def _check_rule5_llm_sample_cap(
    tree: ast.AST, rel_path: str, violations: list[str]
) -> None:
    """Rule 5: LLM mapper functions/calls must cap masked sample rows at <= 5."""

    def visit(node: ast.AST, in_llm_fn: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, _is_llm_mapper_name(child.name))
                continue

            if isinstance(child, ast.Call):
                cname = _get_call_name(child)
                has_sample_kw = any(kw.arg in LLM_CALL_KWARGS for kw in child.keywords)
                if _is_llm_mapper_name(cname) or has_sample_kw or in_llm_fn:
                    for kw in child.keywords:
                        if kw.arg in SAMPLE_LIMIT_KWARGS and isinstance(kw.value, ast.Constant):
                            val = kw.value.value
                            if isinstance(val, int) and not isinstance(val, bool) and val > 5:
                                violations.append(
                                    f"{rel_path}:{child.lineno}: [Rule 5] LLM mapper {kw.arg}={val} exceeds max 5 sample rows"
                                )

            if in_llm_fn and isinstance(child, ast.Subscript):
                sl = child.slice
                if isinstance(sl, ast.Slice) and isinstance(sl.upper, ast.Constant):
                    val = sl.upper.value
                    if isinstance(val, int) and not isinstance(val, bool) and val > 5:
                        target_name = _get_dotted_name(child.value).lower()
                        if "row" in target_name or "sample" in target_name:
                            violations.append(
                                f"{rel_path}:{child.lineno}: [Rule 5] Slice [:{val}] on '{target_name}' exceeds max 5 sample rows"
                            )

            visit(child, in_llm_fn)

    visit(tree, False)


def lint_source(path: Path | str, source: str, *, root: Path | str | None = None) -> list[str]:
    """Run all AST lint rules (Rules 1-5) on a single Python source string."""
    p = Path(path)
    base = Path(root) if root is not None else REPO_ROOT
    rel_path = _rel_posix(p, base) if p.is_absolute() else p.as_posix()

    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return [f"{rel_path}:{exc.lineno or 1}: [SyntaxError] {exc.msg}"]

    violations: list[str] = []
    _check_rule1_config_reads(tree, rel_path, violations)
    _check_rule2_cli_stdout(tree, rel_path, violations)
    _check_rule3_stdlib_purity(tree, rel_path, violations)
    _check_rule4_sqlite_strict(tree, rel_path, violations)
    _check_rule5_llm_sample_cap(tree, rel_path, violations)
    return violations


def lint_delta_log(delta_path: Path, *, root: Path | None = None) -> list[str]:
    """Rule 6: Validate .fde/DELTA_LOG.jsonl schema and Rule-of-Three promotion."""
    base = root if root is not None else REPO_ROOT
    rel_path = _rel_posix(delta_path, base)
    if not delta_path.exists():
        return [f"{rel_path}:1: [Rule 6] Missing {rel_path}"]

    raw = delta_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    violations: list[str] = []
    rung1_counts: dict[str, int] = defaultdict(int)
    promoted_keys: set[str] = set()

    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            entry: Any = json.loads(stripped)
        except json.JSONDecodeError as exc:
            violations.append(f"{rel_path}:{lineno}: [Rule 6] Invalid JSON: {exc.msg}")
            continue
        if not isinstance(entry, dict):
            violations.append(f"{rel_path}:{lineno}: [Rule 6] Entry must be a JSON object")
            continue

        bid = entry.get("active_bottleneck_id")
        outcome = entry.get("commercial_outcome")
        rung = entry.get("abstraction_rung")

        if not isinstance(bid, str) or not bid.strip():
            violations.append(
                f"{rel_path}:{lineno}: [Rule 6] Missing or empty active_bottleneck_id"
            )
        if not isinstance(outcome, str) or not outcome.strip():
            violations.append(
                f"{rel_path}:{lineno}: [Rule 6] Missing or empty commercial_outcome"
            )
        if isinstance(rung, bool) or not isinstance(rung, int) or rung not in (1, 2, 3, 4, 5):
            violations.append(
                f"{rel_path}:{lineno}: [Rule 6] abstraction_rung must be integer in 1..5"
            )
            continue

        key = str(entry.get("quirk_key") or bid or "").strip()
        if key:
            if rung == 1:
                rung1_counts[key] += 1
            elif rung >= 2:
                promoted_keys.add(key)

    for key, count in sorted(rung1_counts.items()):
        if count >= 3 and key not in promoted_keys:
            violations.append(
                f"{rel_path}: [Rule 6] Rule-of-Three violation for '{key}': {count} Rung-1 entries without promotion (abstraction_rung >= 2)"
            )

    return violations


def _iter_python_files(root: Path) -> list[Path]:
    py_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                py_files.append(Path(dirpath) / fname)
    return py_files


def run_lint(root: Path | str = REPO_ROOT) -> tuple[int, list[str]]:
    """Run all 6 lint rules across the repository."""
    root_path = Path(root).resolve()
    violations: list[str] = []
    py_files = _iter_python_files(root_path)

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8-sig").lstrip("\ufeff")
        violations.extend(lint_source(py_file, source, root=root_path))

    delta_path = root_path / ".fde" / "DELTA_LOG.jsonl"
    violations.extend(lint_delta_log(delta_path, root=root_path))

    return (1 if violations else 0), violations


def _cmd_lint(_args: argparse.Namespace) -> int:
    code, violations = run_lint(REPO_ROOT)
    py_count = len(_iter_python_files(REPO_ROOT))
    if violations:
        print(f"LINT FAILED ({len(violations)} issue(s) across {py_count} Python files):")
        for item in violations:
            print(f"  - {item}")
        return 1
    print(f"LINT PASSED: 0 violations across {py_count} Python files and .fde/DELTA_LOG.jsonl (Rules 1-6).")
    return 0


def _parse_version_tuple(ver_str: str) -> tuple[int, ...]:
    nums: list[int] = []
    for part in ver_str.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            nums.append(int(digits))
    return tuple(nums)


def _has_cloud_sync_path(path: Path) -> str | None:
    resolved_lower = path.resolve().as_posix().lower()
    segments = [seg.lower() for seg in path.resolve().parts]
    for token in CLOUD_SYNC_TOKENS:
        if token in resolved_lower or any(token in seg for seg in segments):
            return token
    return None


def _cmd_doctor(_args: argparse.Namespace) -> int:
    failures: list[str] = []

    py_ver = sys.version_info[:3]
    print(f"Python: {sys.executable} ({py_ver[0]}.{py_ver[1]}.{py_ver[2]})")
    if sys.version_info < (3, 10):
        failures.append("Python >= 3.10 is required")

    sqlite_ver = sqlite3.sqlite_version
    print(f"SQLite: {sqlite_ver}")
    if _parse_version_tuple(sqlite_ver) < (3, 37, 0):
        failures.append("SQLite >= 3.37.0 is required for STRICT tables")

    stdout_enc = (sys.stdout.encoding or "").lower()
    print(f"Stdout encoding: {sys.stdout.encoding}")
    if stdout_enc.replace("-", "") != "utf8":
        failures.append(f"sys.stdout.encoding must be UTF-8, got {sys.stdout.encoding!r}")

    raw_data_dir = os.environ.get("ONBOARD_DATA_DIR")
    data_dir = (Path(raw_data_dir) if raw_data_dir else REPO_ROOT / "DATA_DIR").resolve()
    print(f"DATA_DIR: {data_dir}")
    sync_token = _has_cloud_sync_path(data_dir)
    if sync_token:
        failures.append(
            f"DATA_DIR '{data_dir}' resides inside cloud-synced folder matching '{sync_token}'"
        )

    try:
        with tempfile.NamedTemporaryFile(
            dir=REPO_ROOT, prefix=".doctor_write_", delete=True
        ) as tmp:
            tmp.write(b"ok")
            tmp.flush()
        print("Workspace write check: OK")
    except OSError as exc:
        failures.append(f"Workspace write check failed: {exc}")

    print("Runtime & optional adapters:")
    for cmd in ("node", "npm"):
        found = shutil.which(cmd)
        print(f"  {cmd}: {found or 'not installed (optional)'}")

    chrome_found = shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
    print(f"  chromium/google-chrome: {chrome_found or 'not installed (Tier 2 UI fallback active)'}")

    for mod in ("pytest", "playwright", "openpyxl", "fastapi", "uvicorn"):
        spec = importlib.util.find_spec(mod)
        status = "available" if spec is not None else "not installed (optional)"
        print(f"  {mod}: {status}")

    required_paths = [
        "SPEC.md",
        "PLAN.md",
        "kpi.yml",
        ".agents/hooks.json",
        ".fde/DELTA_LOG.jsonl",
        "onboarding-pipeline/onboard",
        "ui/index.html",
        "ui/styles.css",
    ]
    missing = [rel for rel in required_paths if not (REPO_ROOT / rel).exists()]
    if missing:
        for rel in missing:
            failures.append(f"Missing required harness path: {rel}")
    else:
        print(f"Harness files: all {len(required_paths)} required paths present")

    if failures:
        print("DOCTOR FAILED:")
        for msg in failures:
            print(f"  - {msg}")
        return 1

    print("DOCTOR PASSED: environment, SQLite STRICT, UTF-8, and DATA_DIR isolation verified.")
    return 0


def _cmd_ui_check(args: argparse.Namespace) -> int:
    script = REPO_ROOT / "scripts" / "verify_ui.py"
    if not script.exists():
        print(f"UI-CHECK FAILED: missing {script}")
        return 1
    cmd = [sys.executable, str(script), *args.extra]
    proc = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
    return proc.returncode


def _build_pipeline_env(*, force_zero_ai: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    paths = [str(REPO_ROOT / "onboarding-pipeline"), str(REPO_ROOT)]
    existing = env.get("PYTHONPATH")
    if existing:
        paths.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    if force_zero_ai:
        env["ONBOARD_LLM_ENABLED"] = "0"
    else:
        env.setdefault("ONBOARD_LLM_ENABLED", "0")
    return env


def _cmd_test(_args: argparse.Namespace) -> int:
    tests_dir = REPO_ROOT / "tests"
    env = _build_pipeline_env(force_zero_ai=False)

    if tests_dir.exists() and any(tests_dir.rglob("test_*.py")):
        if importlib.util.find_spec("pytest") is not None:
            proc = subprocess.run([sys.executable, "-m", "pytest", str(tests_dir)], cwd=REPO_ROOT, env=env, check=False)
            return proc.returncode
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                "tests",
                "-p",
                "test_*.py",
            ],
            cwd=REPO_ROOT,
            env=env,
            check=False,
        )
        return proc.returncode

    import_proc = subprocess.run(
        [sys.executable, "-c", "import onboard; print('onboard package import: OK')"],
        cwd=REPO_ROOT,
        env=env,
        check=False,
    )
    if import_proc.returncode != 0:
        return import_proc.returncode

    help_proc = subprocess.run(
        [sys.executable, "-m", "onboard", "--help"],
        cwd=REPO_ROOT,
        env=env,
        check=False,
    )
    if help_proc.returncode != 0:
        return help_proc.returncode

    print("TEST PASSED: M0 scaffold sanity passed (no tests/test_*.py suite yet).")
    return 0


def _cmd_parity(_args: argparse.Namespace) -> int:
    parity_test = REPO_ROOT / "tests" / "test_parity.py"
    if not parity_test.is_file():
        print(f"PARITY FAILED: missing {parity_test}")
        return 1
    env = _build_pipeline_env(force_zero_ai=True)
    if importlib.util.find_spec("pytest") is not None:
        cmd = [sys.executable, "-m", "pytest", str(parity_test)]
    else:
        cmd = [sys.executable, "-m", "unittest", "tests/test_parity.py"]
    proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=False)
    return proc.returncode


def _cmd_mutate(_args: argparse.Namespace) -> int:
    mutate_script = REPO_ROOT / "scripts" / "mutate_gates.py"
    if not mutate_script.is_file():
        print(f"MUTATE FAILED: missing {mutate_script}")
        return 1
    env = _build_pipeline_env(force_zero_ai=True)
    proc = subprocess.run([sys.executable, str(mutate_script)], cwd=REPO_ROOT, env=env, check=False)
    return proc.returncode


BUILD_REQUIRED_TOP_FILES: tuple[str, ...] = (
    "SPEC.md",
    "connector.schema.json",
    "kpi.yml",
    "tasks.py",
)
BUILD_OPTIONAL_TOP_FILES: tuple[str, ...] = ("README.md",)
BUILD_INCLUDE_DIRS: tuple[str, ...] = (
    "onboarding-pipeline",
    "ui",
    "docs",
    "scripts",
)
BUILD_FORBIDDEN_PARTS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        "DATA_DIR",
        "uploads",
        "staging",
        "out",
        ".fde",
        ".git",
        "node_modules",
        ".venv",
        "venv",
    }
)
BUILD_FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".pyc",
    ".pyo",
    ".db",
    ".db-wal",
    ".db-shm",
    ".blob",
)


def _is_forbidden_release_path(rel_posix: str) -> bool:
    parts = Path(rel_posix).parts
    if any(p in BUILD_FORBIDDEN_PARTS for p in parts):
        return True
    name = parts[-1] if parts else ""
    if name.startswith(".env"):
        return True
    if name.endswith(BUILD_FORBIDDEN_SUFFIXES):
        return True
    return False


def _read_bundle_version() -> str:
    init_file = REPO_ROOT / "onboarding-pipeline" / "onboard" / "__init__.py"
    if init_file.is_file():
        text = init_file.read_text(encoding="utf-8-sig").lstrip("\ufeff")
        m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, flags=re.MULTILINE)
        if m:
            return m.group(1)
    return "0.1.0"


def _collect_release_files() -> tuple[list[tuple[str, Path]], list[str]]:
    errors: list[str] = []
    collected: dict[str, Path] = {}

    for fname in BUILD_REQUIRED_TOP_FILES:
        fpath = REPO_ROOT / fname
        if not fpath.is_file():
            errors.append(f"Missing required release file: {fname}")
        else:
            collected[fname] = fpath

    for fname in BUILD_OPTIONAL_TOP_FILES:
        fpath = REPO_ROOT / fname
        if fpath.is_file():
            collected[fname] = fpath

    for dname in BUILD_INCLUDE_DIRS:
        dpath = REPO_ROOT / dname
        if not dpath.is_dir():
            errors.append(f"Missing required release directory: {dname}")
            continue
        for dirpath, dirnames, filenames in os.walk(dpath):
            dirnames[:] = sorted(d for d in dirnames if d not in BUILD_FORBIDDEN_PARTS)
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                rel = _rel_posix(fpath, REPO_ROOT)
                if not _is_forbidden_release_path(rel):
                    collected[rel] = fpath

    sorted_items = sorted(collected.items(), key=lambda kv: kv[0])
    return sorted_items, errors


def _cmd_build(_args: argparse.Namespace) -> int:
    files, collect_errors = _collect_release_files()
    if collect_errors:
        print("BUILD FAILED:")
        for err in collect_errors:
            print(f"  - {err}")
        return 1

    release_dir = REPO_ROOT / "out" / "release"
    release_dir.mkdir(parents=True, exist_ok=True)
    bundle_filename = "autoparts-onboard-bundle.tar.gz"
    bundle_path = release_dir / bundle_filename
    manifest_path = release_dir / "manifest.json"

    manifest_files: list[dict[str, Any]] = []
    total_source_bytes = 0

    with open(bundle_path, "wb") as raw_fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_fh, mtime=0) as gz_fh:
            with tarfile.open(fileobj=gz_fh, mode="w") as tf:
                for rel_path, abs_path in files:
                    if _is_forbidden_release_path(rel_path):
                        print(f"BUILD FAILED: forbidden path in release set: {rel_path}")
                        return 1
                    data = abs_path.read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    size = len(data)
                    total_source_bytes += size
                    manifest_files.append(
                        {
                            "bytes": size,
                            "path": rel_path,
                            "sha256": digest,
                        }
                    )
                    ti = tarfile.TarInfo(name=rel_path)
                    ti.size = size
                    ti.mtime = 0
                    ti.uid = 0
                    ti.gid = 0
                    ti.uname = ""
                    ti.gname = ""
                    ti.mode = 0o755 if os.access(abs_path, os.X_OK) else 0o644
                    tf.addfile(ti, io.BytesIO(data))

    bundle_bytes_raw = bundle_path.read_bytes()
    bundle_sha256 = hashlib.sha256(bundle_bytes_raw).hexdigest()
    bundle_bytes = len(bundle_bytes_raw)

    manifest = {
        "bundle_bytes": bundle_bytes,
        "bundle_filename": bundle_filename,
        "bundle_sha256": bundle_sha256,
        "bundle_version": _read_bundle_version(),
        "file_count": len(manifest_files),
        "files": manifest_files,
        "total_source_bytes": total_source_bytes,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Self-verify archive members against manifest.json
    expected_map = {item["path"]: item["sha256"] for item in manifest_files}
    observed_map: dict[str, str] = {}
    with tarfile.open(bundle_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            if _is_forbidden_release_path(member.name):
                print(f"BUILD FAILED: forbidden member leaked into bundle: {member.name}")
                return 1
            extracted = tf.extractfile(member)
            if extracted is None:
                print(f"BUILD FAILED: unable to read member {member.name} from bundle")
                return 1
            observed_map[member.name] = hashlib.sha256(extracted.read()).hexdigest()

    if set(observed_map.keys()) != set(expected_map.keys()):
        print("BUILD FAILED: bundle member set does not match manifest.json")
        return 1
    for path_key, exp_sha in expected_map.items():
        if observed_map.get(path_key) != exp_sha:
            print(f"BUILD FAILED: SHA-256 mismatch for {path_key} in bundle")
            return 1

    print(
        f"BUILD PASSED: {bundle_path.relative_to(REPO_ROOT).as_posix()} "
        f"({manifest['file_count']} files, {bundle_bytes} bytes, sha256={bundle_sha256[:12]}...)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="tasks.py",
        description="AutoParts.com Onboarding Pipeline Task Runner & Harness",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Verify environment, SQLite STRICT, and DATA_DIR isolation")
    sub.add_parser("lint", help="Run scoped AST and DELTA_LOG schema linter (Rules 1-6)")

    ui_p = sub.add_parser("ui-check", help="Run two-tier UI verification")
    ui_p.add_argument("extra", nargs=argparse.REMAINDER, help="Arguments forwarded to scripts/verify_ui.py")

    sub.add_parser("test", help="Run test suite or M0 scaffold sanity check")
    sub.add_parser("parity", help="Run HTTP-vs-CLI parity suite")
    sub.add_parser("mutate", help="Run gate mutation verification")
    sub.add_parser("build", help="Verify package/UI build readiness")

    args = parser.parse_args(argv)
    dispatch = {
        "doctor": _cmd_doctor,
        "lint": _cmd_lint,
        "ui-check": _cmd_ui_check,
        "test": _cmd_test,
        "parity": _cmd_parity,
        "mutate": _cmd_mutate,
        "build": _cmd_build,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
