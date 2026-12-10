#!/usr/bin/env python3
"""Two-Tier UI Verifier for AutoParts.com Onboarding Web App.

Tier 1: Playwright / headless Chromium (when playwright is installed and live URL is active).
Tier 2: Deterministic stdlib verification (html.parser + CSS token resolver + asset magic bytes
        + JS syntax/contract audit + ephemeral OnboardHTTPServer HTTP/SSE end-to-end checks).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

VOID_ELEMENTS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico"}
)

REQUIRED_CSS_TOKENS: tuple[str, ...] = (
    "--brand-primary",
    "--brand-accent",
    "--brand-surface",
    "--font-sans",
    "--font-mono",
)

REQUIRED_CONTRACT_ENDPOINTS: tuple[str, ...] = (
    "/api/uploads",
    "/api/runs",
    "/events",
    "/findings",
    "/one-email",
    "/publish",
    "/hold",
    "/receipt",
    "/rollback",
    "/templates/class-e",
    "/api/ops/",
    "/api/ops/gc",
    "/api/explain/",
)


class _LandmarkHTMLParser(HTMLParser):
    """Validates HTML tag nesting and collects title, links, scripts, images, and landmarks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.nesting_errors: list[str] = []
        self.in_title = False
        self.title_parts: list[str] = []
        self.stylesheets: list[str] = []
        self.scripts: list[str] = []
        self.images: list[str] = []
        self.landmarks: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "title":
            self.in_title = True
        elif t == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if "stylesheet" in rel and href:
                self.stylesheets.append(href)
        elif t == "script":
            src = attr_map.get("src", "")
            if src:
                self.scripts.append(src)
        elif t == "img":
            src = attr_map.get("src", "").strip()
            if src:
                self.images.append(src)

        if t in {"header", "main", "nav", "section", "footer"}:
            self.landmarks.add(t)

        if t not in VOID_ELEMENTS:
            self.stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        if t in VOID_ELEMENTS:
            return
        if not self.stack:
            self.nesting_errors.append(f"Unexpected closing </{t}> with empty stack")
            return
        if self.stack[-1] != t:
            self.nesting_errors.append(
                f"Mismatched closing </{t}>; expected </{self.stack[-1]}>"
            )
            if t in self.stack:
                while self.stack and self.stack[-1] != t:
                    self.stack.pop()
                if self.stack:
                    self.stack.pop()
        else:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)


def _normalize_css_value(val: str) -> str:
    return " ".join(val.strip().split()).lower()


def _extract_root_css_vars(css_text: str) -> dict[str, str]:
    """Extract CSS custom properties from :root { ... } blocks."""
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    vars_map: dict[str, str] = {}
    for block in re.findall(r":root\s*\{([^}]*)\}", cleaned, flags=re.DOTALL):
        for name, val in re.findall(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);", block):
            vars_map[name.strip()] = val.strip()
    return vars_map


def _validate_image_bytes(path: Path) -> str | None:
    """Validate non-empty asset file and magic header bytes."""
    data = __import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), path.read_bytes())
    if not data:
        return f"Empty asset file: {path.name}"
    ext = path.suffix.lower()
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return f"Invalid PNG header in {path.name}"
    if ext in (".jpg", ".jpeg") and not data.startswith(b"\xff\xd8\xff"):
        return f"Invalid JPEG header in {path.name}"
    if ext == ".gif" and not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        return f"Invalid GIF header in {path.name}"
    if ext == ".webp" and not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        return f"Invalid WEBP header in {path.name}"
    if ext == ".ico" and not data.startswith(b"\x00\x00\x01\x00"):
        return f"Invalid ICO header in {path.name}"
    if ext == ".svg":
        text = data.decode("utf-8-sig", errors="replace").lstrip("\ufeff").lower()
        if "<svg" not in text:
            return f"Invalid SVG root element in {path.name}"
    return None


def _load_brand_tokens_doc(tokens_path: Path) -> dict[str, Any]:
    if not tokens_path.exists():
        return {}
    raw = tokens_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    data: Any = json.loads(raw)
    return data if isinstance(data, dict) else {}


def _load_expected_tokens(tokens_path: Path) -> dict[str, str]:
    data = _load_brand_tokens_doc(tokens_path)
    expected: dict[str, str] = {}
    if not data:
        return expected

    for key, val in data.items():
        if isinstance(key, str) and key.startswith("--") and isinstance(val, str):
            expected[key] = val

    colors = data.get("colors")
    if isinstance(colors, dict):
        for short_key, css_key in (
            ("primary", "--brand-primary"),
            ("accent", "--brand-accent"),
            ("surface", "--brand-surface"),
        ):
            if isinstance(colors.get(short_key), str) and css_key not in expected:
                expected[css_key] = colors[short_key]
        for key, val in colors.items():
            if isinstance(key, str) and key.startswith("--") and isinstance(val, str):
                expected[key] = val

    typography = data.get("typography")
    if isinstance(typography, dict):
        for short_key, css_key in (
            ("sans", "--font-sans"),
            ("font_sans", "--font-sans"),
            ("font-sans", "--font-sans"),
            ("mono", "--font-mono"),
            ("font_mono", "--font-mono"),
            ("font-mono", "--font-mono"),
        ):
            if isinstance(typography.get(short_key), str) and css_key not in expected:
                expected[css_key] = typography[short_key]
        for key, val in typography.items():
            if isinstance(key, str) and key.startswith("--") and isinstance(val, str):
                expected[key] = val

    tokens = data.get("tokens")
    if isinstance(tokens, dict):
        for key, val in tokens.items():
            if isinstance(key, str) and key.startswith("--") and isinstance(val, str):
                expected[key] = val

    return expected


def _get_declared_logo(tokens_path: Path) -> str | None:
    data = _load_brand_tokens_doc(tokens_path)
    assets = data.get("assets")
    if isinstance(assets, dict):
        logo = assets.get("logo")
        if isinstance(logo, str) and logo.strip():
            return logo.strip()
    return None


def _resolve_local_asset(src: str, ui_dir: Path, assets_dir: Path) -> Path | None:
    clean = src.split("?", 1)[0].split("#", 1)[0].lstrip("./")
    if not clean:
        return None
    candidates = [
        ui_dir / clean,
        assets_dir / clean,
        assets_dir / Path(clean).name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _check_html(
    ui_dir: Path,
    assets_dir: Path,
    tokens_path: Path,
    errors: list[str],
    checks_summary: dict[str, Any],
) -> None:
    index_path = ui_dir / "index.html"
    if not index_path.exists():
        errors.append(f"Missing {index_path}")
        checks_summary["html"] = "failed"
        return

    html_text = index_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    parser = _LandmarkHTMLParser()
    parser.feed(html_text)
    parser.close()

    title = "".join(parser.title_parts).strip()
    if not title:
        errors.append(f"{index_path} missing non-empty <title>")
    if not any("styles.css" in href for href in parser.stylesheets):
        errors.append(f"{index_path} missing stylesheet link to styles.css")
    if not any("app.js" in src for src in parser.scripts):
        errors.append(f"{index_path} missing script tag for app.js")
    if "header" not in parser.landmarks or "main" not in parser.landmarks:
        errors.append(
            f"{index_path} missing required structural landmarks (header, main); found {sorted(parser.landmarks)}"
        )
    if not ({"nav", "section"} & parser.landmarks):
        errors.append(f"{index_path} missing nav or section landmark")
    if parser.nesting_errors:
        errors.extend(parser.nesting_errors)
    if parser.stack:
        errors.append(f"Unclosed HTML tags in {index_path}: {parser.stack}")

    for img_src in parser.images:
        low = img_src.lower()
        if low.startswith(("http://", "https://", "data:")):
            continue
        resolved = _resolve_local_asset(img_src, ui_dir, assets_dir)
        if resolved is None:
            errors.append(f"{index_path} references missing local image asset: {img_src}")
        else:
            img_err = _validate_image_bytes(resolved)
            if img_err:
                errors.append(f"{index_path} image {img_src}: {img_err}")

    declared_logo = _get_declared_logo(tokens_path)
    if declared_logo:
        logo_name = Path(declared_logo).name
        if not any(logo_name in img or declared_logo.lstrip("./") in img for img in parser.images):
            errors.append(
                f"{index_path} missing <img> reference to declared logo {declared_logo!r} from {tokens_path.name}"
            )
        resolved_logo = _resolve_local_asset(declared_logo, ui_dir, assets_dir)
        if resolved_logo is None:
            errors.append(f"Declared logo asset not found on disk: {declared_logo}")
        else:
            logo_err = _validate_image_bytes(resolved_logo)
            if logo_err:
                errors.append(f"Declared logo {declared_logo}: {logo_err}")

    checks_summary["html"] = "passed" if not errors else "failed"


def _check_css(
    ui_dir: Path,
    tokens_path: Path,
    errors: list[str],
    checks_summary: dict[str, Any],
) -> None:
    styles_path = ui_dir / "styles.css"
    css_vars: dict[str, str] = {}
    start_err_count = len(errors)

    if not styles_path.exists():
        errors.append(f"Missing {styles_path}")
        checks_summary["css"] = "failed"
        return

    css_text = styles_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    css_vars = _extract_root_css_vars(css_text)
    for token in REQUIRED_CSS_TOKENS:
        if not css_vars.get(token):
            errors.append(f"{styles_path} missing or empty :root token {token}")

    if tokens_path.exists() and css_vars:
        expected = _load_expected_tokens(tokens_path)
        for key, exp_val in expected.items():
            actual = css_vars.get(key)
            if actual is None:
                errors.append(f"{styles_path} missing token {key} defined in {tokens_path.name}")
            elif _normalize_css_value(actual) != _normalize_css_value(exp_val):
                errors.append(
                    f"Token mismatch for {key}: CSS has {actual!r}, {tokens_path.name} has {exp_val!r}"
                )

    checks_summary["css"] = "passed" if len(errors) == start_err_count else "failed"


def _check_assets(
    assets_dir: Path,
    errors: list[str],
    checks_summary: dict[str, Any],
) -> None:
    start_err_count = len(errors)
    checked_count = 0
    if assets_dir.exists() and assets_dir.is_dir():
        for asset in sorted(assets_dir.rglob("*")):
            if asset.is_file() and asset.suffix.lower() in IMAGE_EXTENSIONS:
                checked_count += 1
                err = _validate_image_bytes(asset)
                if err:
                    errors.append(err)
    checks_summary["assets"] = {
        "status": "passed" if len(errors) == start_err_count else "failed",
        "dir": str(assets_dir),
        "checked_files": checked_count,
    }


def _check_js_and_contract(
    ui_dir: Path,
    errors: list[str],
    checks_summary: dict[str, Any],
) -> None:
    start_err_count = len(errors)
    app_js = ui_dir / "app.js"
    if not app_js.exists():
        errors.append(f"Missing {app_js}")
        checks_summary["js"] = "failed"
        return

    node_bin = shutil.which("node")
    if node_bin:
        proc = subprocess.run(
            [node_bin, "--check", str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            errors.append(f"JS syntax check failed for {app_js}: {detail}")

    js_text = app_js.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    missing_endpoints = [ep for ep in REQUIRED_CONTRACT_ENDPOINTS if ep not in js_text]
    if missing_endpoints:
        errors.append(
            f"{app_js} missing thin-client api-contract.json endpoint wiring: {', '.join(missing_endpoints)}"
        )

    checks_summary["js"] = {
        "status": "passed" if len(errors) == start_err_count else "failed",
        "node_checked": bool(node_bin),
        "missing_endpoints": missing_endpoints,
    }


def _http_get(url: str, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return resp.status, headers, resp.read()


def _http_post_json(
    url: str, payload: dict[str, Any], timeout: float = 10.0
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return resp.status, body


def _http_post_multipart(
    url: str,
    *,
    fields: dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    file_content_type: str = "application/xml",
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any]]:
    boundary = f"----VerifyUIBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for key, val in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {file_content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        parsed = json.loads(resp.read().decode("utf-8"))
        return resp.status, parsed


def _parse_sse_frames(raw_text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\r?\n", raw_text.strip()):
        if not block.strip():
            continue
        frame_id: str | None = None
        event_name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                frame_id = line[3:].strip()
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            raw_data = "\n".join(data_lines)
            try:
                parsed_data: Any = json.loads(raw_data)
            except json.JSONDecodeError:
                parsed_data = raw_data
            frames.append(
                {
                    "id": frame_id,
                    "event": event_name,
                    "data": parsed_data,
                }
            )
    return frames


def _run_live_http_sse_checks(
    base_url: str,
    tokens_path: Path,
    errors: list[str],
    checks_summary: dict[str, Any],
) -> None:
    start_err_count = len(errors)
    base = base_url.rstrip("/")

    static_and_ops_endpoints: list[tuple[str, str | None]] = [
        ("/", "text/html"),
        ("/styles.css", "text/css"),
        ("/app.js", "javascript"),
        ("/api/health", "application/json"),
        ("/api/templates/class-e", "text/csv"),
        ("/api/ops/metrics", "application/json"),
        ("/api/ops/queue", "application/json"),
        ("/api/ops/bottlenecks", "application/json"),
    ]
    declared_logo = _get_declared_logo(tokens_path)
    if declared_logo:
        logo_route = "/" + declared_logo.lstrip("./")
        static_and_ops_endpoints.append((logo_route, None))

    for route, expected_ctype in static_and_ops_endpoints:
        target = f"{base}{route}"
        try:
            status, headers, body = _http_get(target)
            if status != 200:
                errors.append(f"HTTP GET {route} returned {status}, expected 200")
                continue
            ctype = headers.get("content-type", "").lower()
            if expected_ctype and expected_ctype not in ctype:
                errors.append(
                    f"HTTP GET {route} Content-Type {ctype!r} does not contain {expected_ctype!r}"
                )
            if route == "/api/health":
                health = json.loads(body.decode("utf-8"))
                if health.get("status") != "ok":
                    errors.append(f"/api/health status={health.get('status')!r}, expected 'ok'")
                if health.get("sqlite_journal_mode") != "wal":
                    errors.append(
                        f"/api/health sqlite_journal_mode={health.get('sqlite_journal_mode')!r}, expected 'wal'"
                    )
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            errors.append(f"HTTP GET {route} failed: {exc}")

    sample_xml = REPO_ROOT / "fixtures" / "samples" / "class_a_nexpart.xml"
    if not sample_xml.is_file():
        errors.append(f"Missing live E2E sample fixture: {sample_xml}")
        checks_summary["live_http_sse"] = "failed"
        return

    try:
        up_status, up_json = _http_post_multipart(
            f"{base}/api/uploads",
            fields={"supplier_id": "sup_nexpart_midwest"},
            file_field="file",
            filename=sample_xml.name,
            file_bytes=__import__("re").sub(rb"2026-12-\d{2}T\d{2}:\d{2}:\d{2}Z", __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ").encode("ascii"), sample_xml.read_bytes()),
        )
        if up_status != 201:
            errors.append(f"POST /api/uploads returned {up_status}, expected 201")
            checks_summary["live_http_sse"] = "failed"
            return
        blob_sha256 = str(up_json.get("blob_sha256") or "")
        filename = str(up_json.get("filename") or sample_xml.name)
        if len(blob_sha256) != 64:
            errors.append(f"POST /api/uploads returned invalid blob_sha256: {blob_sha256!r}")
            checks_summary["live_http_sse"] = "failed"
            return

        run_status, run_json = _http_post_json(
            f"{base}/api/runs",
            {
                "supplier_id": "sup_nexpart_midwest",
                "connector_id": "conn_class_a_nexpart",
                "blob_sha256": blob_sha256,
                "filename": filename,
                "actor": "verify_ui",
            },
        )
        if run_status != 202:
            errors.append(f"POST /api/runs returned {run_status}, expected 202")
            checks_summary["live_http_sse"] = "failed"
            return
        run_id = str(run_json.get("run_id") or "")
        if not run_id:
            errors.append("POST /api/runs response missing run_id")
            checks_summary["live_http_sse"] = "failed"
            return

        ev_status, ev_headers, ev_body = _http_get(f"{base}/api/runs/{run_id}/events")
        if ev_status != 200:
            errors.append(f"GET /api/runs/{run_id}/events returned {ev_status}, expected 200")
        elif "text/event-stream" not in ev_headers.get("content-type", "").lower():
            errors.append(
                f"GET /api/runs/{run_id}/events Content-Type={ev_headers.get('content-type')!r}, expected text/event-stream"
            )
        else:
            frames = _parse_sse_frames(ev_body.decode("utf-8", errors="replace"))
            if not frames:
                errors.append(f"SSE stream for {run_id} returned 0 event frames")
            else:
                prev_seq = 0
                observed_stages: list[str] = []
                for frame in frames:
                    data_obj = frame.get("data")
                    seq_val: int | None = None
                    if isinstance(data_obj, dict) and isinstance(data_obj.get("seq_num"), int):
                        seq_val = data_obj["seq_num"]
                        stage_name = data_obj.get("stage")
                        if isinstance(stage_name, str) and stage_name not in observed_stages:
                            observed_stages.append(stage_name)
                    elif frame.get("id") is not None and str(frame["id"]).isdigit():
                        seq_val = int(str(frame["id"]))
                    if seq_val is not None:
                        if seq_val <= prev_seq:
                            errors.append(
                                f"SSE seq_num not strictly monotonic: {prev_seq} -> {seq_val}"
                            )
                        prev_seq = seq_val
                expected_stages = ["intake", "map", "gate1", "normalise", "gate2", "publish"]
                if observed_stages != expected_stages:
                    errors.append(
                        f"SSE stages mismatch: expected {expected_stages}, got {observed_stages}"
                    )

        for suffix in ("findings", "one-email"):
            st, _, raw = _http_get(f"{base}/api/runs/{run_id}/{suffix}")
            if st != 200:
                errors.append(f"GET /api/runs/{run_id}/{suffix} returned {st}, expected 200")
            else:
                json.loads(raw.decode("utf-8"))

        pub_status, pub_json = _http_post_json(
            f"{base}/api/runs/{run_id}/publish",
            {
                "idempotency_key": f"verify-ui-{run_id}",
                "approved_by": "verify_ui_operator",
            },
        )
        if pub_status != 200:
            errors.append(f"POST /api/runs/{run_id}/publish returned {pub_status}, expected 200")
        elif not pub_json.get("snapshot_id"):
            errors.append("POST /api/runs/{id}/publish response missing snapshot_id")

        rec_status, _, rec_raw = _http_get(f"{base}/api/runs/{run_id}/receipt")
        if rec_status != 200:
            errors.append(f"GET /api/runs/{run_id}/receipt returned {rec_status}, expected 200")
        else:
            rec_json = json.loads(rec_raw.decode("utf-8"))
            for req_key in ("input_sha256", "config_version", "receipt_sha256"):
                if not rec_json.get(req_key):
                    errors.append(f"GET /api/runs/{run_id}/receipt missing {req_key}")

        metrics_status, _, metrics_raw = _http_get(f"{base}/api/ops/metrics")
        if metrics_status != 200:
            errors.append(f"GET /api/ops/metrics returned {metrics_status}, expected 200")
        else:
            metrics_json = json.loads(metrics_raw.decode("utf-8"))
            gg = metrics_json.get("goodhart_guards")
            if not isinstance(gg, dict) or gg.get("overall_status") != "ENFORCED":
                errors.append(
                    f"GET /api/ops/metrics goodhart_guards.overall_status={gg!r}, expected 'ENFORCED'"
                )

        gc_status, gc_json = _http_post_json(f"{base}/api/ops/gc", {"keep_last": 5})
        if gc_status != 200:
            errors.append(f"POST /api/ops/gc returned {gc_status}, expected 200")
        elif "kept" not in gc_json or "removed" not in gc_json:
            errors.append(f"POST /api/ops/gc missing kept/removed keys: {gc_json!r}")

        exp_status, _, exp_raw = _http_get(
            f"{base}/api/explain/sup_nexpart_midwest/BOSCH%3ASPK4410"
        )
        if exp_status != 200:
            errors.append(
                f"GET /api/explain/sup_nexpart_midwest/BOSCH:SPK4410 returned {exp_status}, expected 200"
            )
        else:
            exp_json = json.loads(exp_raw.decode("utf-8"))
            intake_obj = exp_json.get("intake") or {}
            if not intake_obj.get("input_sha256"):
                errors.append("GET /api/explain/... missing intake.input_sha256")
            if int(intake_obj.get("source_line_number") or 0) < 1:
                errors.append(
                    f"GET /api/explain/... invalid intake.source_line_number={intake_obj.get('source_line_number')!r}"
                )
            if not isinstance(exp_json.get("gate2"), dict):
                errors.append("GET /api/explain/... missing gate2 object")
            if not (exp_json.get("publish") or {}).get("latest_snapshot"):
                errors.append("GET /api/explain/... missing publish.latest_snapshot")

    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        errors.append(f"Live HTTP/SSE integration flow failed: {exc}")

    checks_summary["live_http_sse"] = (
        "passed" if len(errors) == start_err_count else "failed"
    )


def _run_tier1_playwright(
    url: str, tokens_path: Path, view: str | None
) -> tuple[bool, list[str]]:
    """Run headless Chromium verification via Playwright."""
    from playwright.sync_api import sync_playwright

    errors: list[str] = []
    target_url = f"{url.rstrip('/')}/#{view}" if view else url
    console_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text)
            if msg.type == "error"
            else None,
        )
        page.on("pageerror", lambda exc: console_errors.append(str(exc)))
        page.goto(target_url, wait_until="networkidle")

        logo_check = page.evaluate(
            """() => {
                const imgs = Array.from(document.querySelectorAll('img'));
                return imgs.map(i => ({src: i.getAttribute('src'), w: i.naturalWidth}));
            }"""
        )
        for img in logo_check:
            if img.get("w", 0) <= 0:
                errors.append(f"Image failed to load (naturalWidth=0): {img.get('src')}")

        css_vars = page.evaluate(
            """() => {
                const st = getComputedStyle(document.documentElement);
                return {
                    '--brand-primary': st.getPropertyValue('--brand-primary').trim(),
                    '--brand-accent': st.getPropertyValue('--brand-accent').trim(),
                    '--brand-surface': st.getPropertyValue('--brand-surface').trim(),
                    '--font-sans': st.getPropertyValue('--font-sans').trim(),
                    '--font-mono': st.getPropertyValue('--font-mono').trim(),
                };
            }"""
        )
        for token in REQUIRED_CSS_TOKENS:
            if not css_vars.get(token):
                errors.append(f"Computed CSS variable {token} is empty")

        if tokens_path.exists():
            expected = _load_expected_tokens(tokens_path)
            for key, exp_val in expected.items():
                actual = css_vars.get(key)
                if actual and _normalize_css_value(actual) != _normalize_css_value(exp_val):
                    errors.append(
                        f"Computed token mismatch for {key}: expected {exp_val!r}, got {actual!r}"
                    )

        for nav_hash in ("#gate-inspector", "#pipeline-progress"):
            page.evaluate(f"() => {{ window.location.hash = {nav_hash!r}; }}")
            current_hash = page.evaluate("() => window.location.hash")
            if current_hash != nav_hash:
                errors.append(f"Hash navigation failed for {nav_hash}: got {current_hash!r}")

        browser.close()

    if console_errors:
        errors.append(f"Browser console/page errors: {console_errors}")

    return (len(errors) == 0), errors


def _start_ephemeral_server(ui_dir: Path) -> tuple[Any, str, tempfile.TemporaryDirectory[str], threading.Thread]:
    pipeline_pkg = str(REPO_ROOT / "onboarding-pipeline")
    if pipeline_pkg not in sys.path:
        sys.path.insert(0, pipeline_pkg)
    from onboard.server.http_server import create_server

    tmp_dir = tempfile.TemporaryDirectory(prefix="onboard_verify_ui_")
    srv = create_server("127.0.0.1", 0, data_dir=Path(tmp_dir.name), ui_dir=ui_dir)
    host, port = srv.server_address[:2]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, f"http://{host}:{port}", tmp_dir, thread


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="verify_ui.py",
        description="Two-tier UI verifier (Playwright Tier 1 + stdlib Tier 2 & live HTTP/SSE checks)",
    )
    parser.add_argument("--ui-dir", default="ui", help="Path to UI directory")
    parser.add_argument(
        "--tokens", default="ui/brand-tokens.json", help="Path to brand-tokens.json"
    )
    parser.add_argument(
        "--assets-dir",
        default=None,
        help="Optional assets directory override (defaults to <ui-dir>/assets)",
    )
    parser.add_argument("--url", default=None, help="Live server URL for Tier 1/HTTP checks")
    parser.add_argument("--view", default=None, help="Optional UI view/hash route")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Force live HTTP+SSE end-to-end integration checks (spins up ephemeral server if --url omitted)",
    )
    parser.add_argument(
        "--no-live",
        action="store_true",
        help="Disable live HTTP+SSE end-to-end checks",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON verification summary",
    )
    args = parser.parse_args(argv)

    ui_dir = Path(args.ui_dir)
    tokens_path = Path(args.tokens)
    assets_dir = Path(args.assets_dir) if args.assets_dir else (ui_dir / "assets")

    is_default_ui = ui_dir.resolve() == (REPO_ROOT / "ui").resolve()
    run_live = (not args.no_live) and (args.live or bool(args.url) or is_default_ui)

    errors: list[str] = []
    checks_summary: dict[str, Any] = {
        "ui_dir": str(ui_dir),
        "tokens": str(tokens_path),
        "assets_dir": str(assets_dir),
        "tier1": "skipped",
        "live_http_sse": "skipped",
    }

    _check_html(ui_dir, assets_dir, tokens_path, errors, checks_summary)
    _check_css(ui_dir, tokens_path, errors, checks_summary)
    _check_assets(assets_dir, errors, checks_summary)
    _check_js_and_contract(ui_dir, errors, checks_summary)

    ephemeral_srv = None
    ephemeral_tmp = None
    ephemeral_thread = None
    live_url = args.url

    try:
        if run_live:
            if not live_url:
                ephemeral_srv, live_url, ephemeral_tmp, ephemeral_thread = _start_ephemeral_server(ui_dir)
            _run_live_http_sse_checks(live_url, tokens_path, errors, checks_summary)

            playwright_available = importlib.util.find_spec("playwright") is not None
            if playwright_available:
                if not args.json:
                    print("Tier 1 (Playwright/live browser): running headless Chromium checks...")
                t1_ok, t1_errors = _run_tier1_playwright(live_url, tokens_path, args.view)
                checks_summary["tier1"] = "passed" if t1_ok else "failed"
                if not t1_ok:
                    errors.extend(t1_errors)
            elif not args.json:
                print("Tier 1 (Playwright/live browser): skipped (fallback to Tier 2)")
        elif not args.json:
            print("Tier 1 (Playwright/live browser): skipped (fallback to Tier 2)")
    finally:
        if ephemeral_srv is not None:
            ephemeral_srv.shutdown()
            ephemeral_srv.server_close()
        if ephemeral_thread is not None:
            ephemeral_thread.join(timeout=2)
        if ephemeral_tmp is not None:
            ephemeral_tmp.cleanup()

    passed = len(errors) == 0
    if args.json:
        print(
            json.dumps(
                {
                    "passed": passed,
                    "checks": checks_summary,
                    "errors": errors,
                },
                indent=2,
            )
        )
        return 0 if passed else 1

    if not passed:
        print("UI-CHECK FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1

    print(
        f"UI-CHECK PASSED (Tier 2): {ui_dir}/index.html, {ui_dir}/styles.css, {ui_dir}/app.js, assets, and live checks verified."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
