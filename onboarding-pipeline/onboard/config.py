"""Declarative connector configuration loader and DB seeder (100% Python stdlib)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from onboard.store.db import upsert_connector, upsert_supplier

DEFAULT_CONNECTORS_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "connectors"

DEFAULT_AUTO_REMEDIATION: dict[str, Any] = {
    "auto_map_min_confidence": 0.90,
    "deterministic_normalise": True,
    "quarantine_invalid_rows": False,
    "max_quarantine_ratio": 0.10,
}


def get_auto_remediation_policy(connector_config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return merged M7 bounded auto-remediation policy with deterministic defaults."""
    raw = (connector_config or {}).get("auto_remediation")
    cfg = raw if isinstance(raw, Mapping) else {}
    return {
        "auto_map_min_confidence": float(
            cfg.get("auto_map_min_confidence", DEFAULT_AUTO_REMEDIATION["auto_map_min_confidence"])
        ),
        "deterministic_normalise": bool(
            cfg.get("deterministic_normalise", DEFAULT_AUTO_REMEDIATION["deterministic_normalise"])
        ),
        "quarantine_invalid_rows": bool(
            cfg.get("quarantine_invalid_rows", DEFAULT_AUTO_REMEDIATION["quarantine_invalid_rows"])
        ),
        "max_quarantine_ratio": float(
            cfg.get("max_quarantine_ratio", DEFAULT_AUTO_REMEDIATION["max_quarantine_ratio"])
        ),
    }


class ConfigError(ValueError):
    """Raised when a connector config file cannot be parsed or is invalid."""


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val or val in ("null", "Null", "NULL", "~"):
        return None
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if (val.startswith('"') and val.endswith('"')) or (
        val.startswith("'") and val.endswith("'")
    ):
        if val.startswith('"'):
            try:
                return json.loads(val)
            except json.JSONDecodeError:
                return val[1:-1]
        return val[1:-1]
    if val.startswith("[") and val.endswith("]"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            if not inner:
                return []
            return [_parse_yaml_scalar(part) for part in inner.split(",")]
    if val.startswith("{") and val.endswith("}"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            pass
    try:
        if "." in val or "e" in val.lower():
            return float(val)
        return int(val)
    except ValueError:
        return val


def _strip_yaml_comment(line: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx]
    return line


def _parse_basic_yaml(text: str) -> dict[str, Any]:
    """Parse JSON-subset or basic indented YAML mapping/list configs using stdlib only."""
    stripped = text.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        data = json.loads(stripped)
        if not isinstance(data, dict):
            raise ConfigError("Connector YAML/JSON root must be an object.")
        return data

    lines: list[tuple[int, str]] = []
    for raw_line in text.splitlines():
        no_comment = _strip_yaml_comment(raw_line).rstrip()
        if not no_comment.strip():
            continue
        indent = len(no_comment) - len(no_comment.lstrip(" "))
        lines.append((indent, no_comment.strip()))

    if not lines:
        return {}

    def _parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        indent0, content0 = lines[idx]
        if content0.startswith("- "):
            items: list[Any] = []
            while idx < len(lines):
                ind, content = lines[idx]
                if ind < min_indent or ind != indent0 or not content.startswith("- "):
                    break
                rest = content[2:].strip()
                if not rest:
                    child, idx = _parse_block(idx + 1, ind + 1)
                    items.append(child)
                elif ":" in rest and not rest.startswith(('"', "'")):
                    k, _, v = rest.partition(":")
                    item_dict: dict[str, Any] = {}
                    key_clean = str(_parse_yaml_scalar(k.strip())) if k.strip().startswith(('"', "'")) else k.strip()
                    if v.strip():
                        item_dict[key_clean] = _parse_yaml_scalar(v)
                        idx += 1
                    else:
                        child, idx = _parse_block(idx + 1, ind + 2)
                        item_dict[key_clean] = child
                    while idx < len(lines) and lines[idx][0] > ind and not lines[idx][1].startswith("- "):
                        sub_ind, sub_content = lines[idx]
                        sk, _, sv = sub_content.partition(":")
                        sk_clean = str(_parse_yaml_scalar(sk.strip())) if sk.strip().startswith(('"', "'")) else sk.strip()
                        if sv.strip():
                            item_dict[sk_clean] = _parse_yaml_scalar(sv)
                            idx += 1
                        else:
                            sub_child, idx = _parse_block(idx + 1, sub_ind + 1)
                            item_dict[sk_clean] = sub_child
                    items.append(item_dict)
                else:
                    items.append(_parse_yaml_scalar(rest))
                    idx += 1
            return items, idx

        mapping: dict[str, Any] = {}
        while idx < len(lines):
            ind, content = lines[idx]
            if ind < min_indent or ind != indent0:
                break
            if content.startswith("- "):
                break
            if ":" not in content:
                raise ConfigError(f"Invalid YAML line: {content!r}")
            k, _, v = content.partition(":")
            key_str = k.strip()
            if (key_str.startswith('"') and key_str.endswith('"')) or (
                key_str.startswith("'") and key_str.endswith("'")
            ):
                key_str = str(_parse_yaml_scalar(key_str))
            if v.strip():
                mapping[key_str] = _parse_yaml_scalar(v)
                idx += 1
            else:
                if idx + 1 < len(lines) and lines[idx + 1][0] > ind:
                    child, idx = _parse_block(idx + 1, lines[idx + 1][0])
                    mapping[key_str] = child
                elif idx + 1 < len(lines) and lines[idx + 1][0] == ind and lines[idx + 1][1].startswith("- "):
                    child, idx = _parse_block(idx + 1, ind)
                    mapping[key_str] = child
                else:
                    mapping[key_str] = {}
                    idx += 1
        return mapping, idx

    parsed, _ = _parse_block(0, lines[0][0])
    if not isinstance(parsed, dict):
        raise ConfigError("Connector YAML root must be a mapping.")
    return parsed


def load_yaml_config(path: Path | str) -> dict[str, Any]:
    """Load a .yaml/.yml connector config with UTF-8 BOM handling (AST Rule 1)."""
    file_path = Path(path)
    with open(file_path, "r", encoding="utf-8-sig") as fh:
        raw_text = fh.read().lstrip("\ufeff")
    return _parse_basic_yaml(raw_text)


def load_connector_config(path: Path | str) -> dict[str, Any]:
    """Load a declarative connector configuration from .json or .yaml/.yml."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"Connector config file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        data = load_yaml_config(file_path)
    else:
        with open(file_path, "r", encoding="utf-8-sig") as fh:
            raw_text = fh.read().lstrip("\ufeff")
        data = json.loads(raw_text)

    if not isinstance(data, dict):
        raise ConfigError(f"Connector config must be a JSON/YAML object: {file_path}")
    return data


def seed_default_connectors(
    conn: sqlite3.Connection,
    connectors_dir: Path | str | None = None,
    *,
    now_iso: str | None = None,
) -> int:
    """Seed declarative connectors from fixtures/connectors/ into onboard.db."""
    target_dir = Path(connectors_dir) if connectors_dir is not None else DEFAULT_CONNECTORS_DIR
    if not target_dir.is_dir():
        return 0

    seeded = 0
    for cfg_path in sorted(target_dir.glob("*.json")):
        cfg = load_connector_config(cfg_path)
        connector_id = str(cfg.get("connector_id") or "").strip()
        supplier_id = str(cfg.get("supplier_id") or "").strip()
        if not connector_id or not supplier_id:
            continue
        supplier_name = str(cfg.get("supplier_name") or supplier_id)
        supplier_class = str(cfg.get("supplier_class") or "E")
        config_version = str(cfg.get("config_version") or "1.0.0")
        format_type = str((cfg.get("intake") or {}).get("format") or "auto")

        upsert_supplier(
            conn,
            supplier_id,
            supplier_name,
            supplier_class,
            now_iso=now_iso,
        )
        upsert_connector(
            conn,
            connector_id,
            supplier_id,
            config_version,
            supplier_class,
            format_type,
            cfg,
            now_iso=now_iso,
        )
        seeded += 1
    return seeded


def get_connector_from_db(
    conn: sqlite3.Connection, connector_id: str
) -> dict[str, Any] | None:
    """Fetch a stored connector config dict from onboard.db by connector_id."""
    row = conn.execute(
        "SELECT config_json FROM connectors WHERE connector_id = ? LIMIT 1;",
        (connector_id,),
    ).fetchone()
    if row is None:
        return None
    data = json.loads(str(row["config_json"]))
    return data if isinstance(data, dict) else None


def list_connectors_from_db(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all seeded connectors with merged auto_remediation policies."""
    rows = conn.execute(
        """
        SELECT connector_id, supplier_id, supplier_class, config_version, config_json
        FROM connectors
        ORDER BY connector_id ASC;
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        cfg = json.loads(str(row["config_json"])) if row["config_json"] else {}
        if not isinstance(cfg, dict):
            cfg = {}
        out.append(
            {
                "connector_id": str(row["connector_id"]),
                "supplier_id": str(row["supplier_id"]),
                "supplier_class": str(row["supplier_class"]),
                "config_version": str(row["config_version"]),
                "auto_remediation": get_auto_remediation_policy(cfg),
            }
        )
    return out
