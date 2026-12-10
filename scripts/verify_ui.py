#!/usr/bin/env python3
"""Two-Tier UI Verifier for AutoParts.com Onboarding Web App.

Tier 1: Playwright / headless Chromium (when playwright is installed and --url is given).
Tier 2: Deterministic stdlib fallback (html.parser + CSS token resolver + asset & HTTP checks).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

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
)


class _LandmarkHTMLParser(HTMLParser):
    """Validates HTML tag nesting and collects title, links, scripts, and landmarks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.nesting_errors: list[str] = []
        self.in_title = False
        self.title_parts: list[str] = []
        self.stylesheets: list[str] = []
        self.scripts: list[str] = []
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


def _extract_root_css_vars(css_text: str) -> dict[str, str]:
    """Extract CSS custom properties from :root { ... } blocks."""
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    vars_map: dict[str, str] = {}
    for block in re.findall(r":root\s*\{([^}]*)\}", cleaned, flags=re.DOTALL):
        for name, val in re.findall(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);", block):
            vars_map[name.strip()] = val.strip()
    return vars_map


def _validate_image_bytes(path: Path) -> str | None:
    data = path.read_bytes()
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


def _load_expected_tokens(tokens_path: Path) -> dict[str, str]:
    raw = tokens_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    data: Any = json.loads(raw)
    expected: dict[str, str] = {}
    if not isinstance(data, dict):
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

    tokens = data.get("tokens")
    if isinstance(tokens, dict):
        for key, val in tokens.items():
            if isinstance(key, str) and key.startswith("--") and isinstance(val, str):
                expected[key] = val
    return expected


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
                if actual and actual.lower() != exp_val.lower():
                    errors.append(
                        f"Computed token mismatch for {key}: expected {exp_val!r}, got {actual!r}"
                    )

        browser.close()

    if console_errors:
        errors.append(f"Browser console/page errors: {console_errors}")

    return (len(errors) == 0), errors


def _run_tier2_deterministic(
    ui_dir: Path, tokens_path: Path, url: str | None
) -> tuple[bool, list[str]]:
    """Run deterministic stdlib HTML, CSS, asset, and optional HTTP checks."""
    errors: list[str] = []
    index_path = ui_dir / "index.html"
    styles_path = ui_dir / "styles.css"

    if not index_path.exists():
        errors.append(f"Missing {index_path}")
    else:
        html_text = index_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
        parser = _LandmarkHTMLParser()
        parser.feed(html_text)
        parser.close()

        title = "".join(parser.title_parts).strip()
        if not title:
            errors.append("ui/index.html missing non-empty <title>")
        if not any("styles.css" in href for href in parser.stylesheets):
            errors.append("ui/index.html missing stylesheet link to styles.css")
        if not any("app.js" in src for src in parser.scripts):
            errors.append("ui/index.html missing script tag for app.js")
        if "header" not in parser.landmarks or "main" not in parser.landmarks:
            errors.append(
                f"ui/index.html missing required structural landmarks (header, main); found {sorted(parser.landmarks)}"
            )
        if not ({"nav", "section"} & parser.landmarks):
            errors.append("ui/index.html missing nav or section landmark")
        if parser.nesting_errors:
            errors.extend(parser.nesting_errors)
        if parser.stack:
            errors.append(f"Unclosed HTML tags in ui/index.html: {parser.stack}")

    css_vars: dict[str, str] = {}
    if not styles_path.exists():
        errors.append(f"Missing {styles_path}")
    else:
        css_text = styles_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
        css_vars = _extract_root_css_vars(css_text)
        for token in REQUIRED_CSS_TOKENS:
            if not css_vars.get(token):
                errors.append(f"ui/styles.css missing or empty :root token {token}")

    if tokens_path.exists() and css_vars:
        expected = _load_expected_tokens(tokens_path)
        for key, exp_val in expected.items():
            actual = css_vars.get(key)
            if actual is None:
                errors.append(f"ui/styles.css missing token {key} defined in {tokens_path.name}")
            elif actual.lower() != exp_val.lower():
                errors.append(
                    f"Token mismatch for {key}: CSS has {actual!r}, {tokens_path.name} has {exp_val!r}"
                )

    assets_dir = ui_dir / "assets"
    if assets_dir.exists() and assets_dir.is_dir():
        for asset in sorted(assets_dir.rglob("*")):
            if asset.is_file() and asset.suffix.lower() in IMAGE_EXTENSIONS:
                err = _validate_image_bytes(asset)
                if err:
                    errors.append(err)

    if url:
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                if resp.status != 200:
                    errors.append(f"HTTP GET {url} returned status {resp.status}")
                ctype = resp.headers.get("Content-Type", "")
                if "text/html" not in ctype.lower():
                    errors.append(f"Expected text/html from {url}, got {ctype!r}")
        except (urllib.error.URLError, OSError) as exc:
            errors.append(f"HTTP check failed for {url}: {exc}")

    return (len(errors) == 0), errors


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="verify_ui.py",
        description="Two-tier UI verifier (Playwright Tier 1 + stdlib Tier 2 fallback)",
    )
    parser.add_argument("--ui-dir", default="ui", help="Path to UI directory")
    parser.add_argument(
        "--tokens", default="ui/brand-tokens.json", help="Path to brand-tokens.json"
    )
    parser.add_argument("--url", default=None, help="Live server URL for Tier 1/HTTP checks")
    parser.add_argument("--view", default=None, help="Optional UI view/hash route")
    args = parser.parse_args(argv)

    ui_dir = Path(args.ui_dir)
    tokens_path = Path(args.tokens)

    playwright_available = importlib.util.find_spec("playwright") is not None
    if playwright_available and args.url:
        print("Tier 1 (Playwright/live browser): running headless Chromium checks...")
        t1_ok, t1_errors = _run_tier1_playwright(args.url, tokens_path, args.view)
        if not t1_ok:
            print("UI-CHECK FAILED (Tier 1):")
            for err in t1_errors:
                print(f"  - {err}")
            return 1
        print("Tier 1 (Playwright/live browser): PASSED")
    else:
        print("Tier 1 (Playwright/live browser): skipped (fallback to Tier 2)")

    t2_ok, t2_errors = _run_tier2_deterministic(ui_dir, tokens_path, args.url)
    if not t2_ok:
        print("UI-CHECK FAILED (Tier 2):")
        for err in t2_errors:
            print(f"  - {err}")
        return 1

    print(
        f"UI-CHECK PASSED (Tier 2): {ui_dir}/index.html, {ui_dir}/styles.css, and brand tokens verified."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
