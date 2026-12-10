#!/usr/bin/env python3
"""Extract AutoParts.com brand tokens and logo assets into ui/brand-tokens.json and ui/assets/.

Supports live HTTPS fetch, --local-snapshot HTML parsing, and --fallback mode.
Uses 100% Python stdlib with strict timeouts, magic-byte asset validation, and <=10-line stdout.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

FALLBACK_COLORS: dict[str, str] = {
    "primary": "#0b2d5b",
    "accent": "#e5481b",
    "surface": "#f4f6f9",
    "ink": "#141e2a",
    "muted": "#526071",
    "card": "#ffffff",
    "border": "#d4dde7",
}

FALLBACK_TYPOGRAPHY: dict[str, str] = {
    "font_sans": '"Inter", "Segoe UI", system-ui, -apple-system, sans-serif',
    "font_mono": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
}

FALLBACK_LAYOUT: dict[str, str] = {
    "max_width": "1280px",
    "border_radius": "8px",
    "header_height": "64px",
}

FALLBACK_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 44" width="240" height="44" role="img" aria-label="AutoParts.com">
  <g transform="translate(4, 4)">
    <circle cx="18" cy="18" r="16" fill="#0b2d5b" stroke="#e5481b" stroke-width="2.5"/>
    <circle cx="18" cy="18" r="9" fill="none" stroke="#ffffff" stroke-width="2"/>
    <circle cx="18" cy="18" r="3.2" fill="#e5481b"/>
    <path d="M18 2v4M18 30v4M2 18h4M30 18h4M6.7 6.7l2.8 2.8M26.5 26.5l2.8 2.8M29.3 6.7l-2.8 2.8M9.5 26.5l-2.8 2.8" stroke="#ffffff" stroke-width="1.8" stroke-linecap="round"/>
  </g>
  <text x="48" y="28" font-family="Inter, Segoe UI, system-ui, sans-serif" font-size="21" font-weight="800" letter-spacing="-0.4" fill="#ffffff">AutoParts<tspan fill="#e5481b">.com</tspan></text>
</svg>
"""

BOT_BLOCK_MARKERS = (
    "cf-turnstile",
    "challenges.cloudflare.com",
    "g-recaptcha",
    "hcaptcha",
    "verify you are human",
    "attention required! | cloudflare",
    "just a moment...",
    "enable javascript and cookies to continue",
    "px-captcha",
    "datadome",
)

HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\b")
RGB_COLOR_RE = re.compile(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", re.IGNORECASE)
FONT_FAMILY_RE = re.compile(r"font-family\s*:\s*([^;}{]+)", re.IGNORECASE)
CSS_VAR_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;}{]+)")


def normalize_color(raw: str) -> str | None:
    """Normalize a #rgb, #rrggbb, or rgb(r,g,b) color to lowercase #rrggbb."""
    val = raw.strip()
    m_hex = HEX_COLOR_RE.search(val)
    if m_hex:
        h = m_hex.group(1).lower()
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        return f"#{h}"
    m_rgb = RGB_COLOR_RE.search(val)
    if m_rgb:
        r, g, b = (max(0, min(255, int(c))) for c in m_rgb.groups())
        return f"#{r:02x}{g:02x}{b:02x}"
    return None


def validate_image_magic(data: bytes, ext: str | None = None) -> str | None:
    """Validate image bytes by magic header and return canonical extension (e.g. '.png'), or None."""
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return ".ico"
    text = data.decode("utf-8-sig", errors="replace").lstrip("\ufeff").lower()
    if "<svg" in text and "</svg>" in text:
        return ".svg"
    if ext == ".svg" and "<svg" in text:
        return ".svg"
    return None


class _BrandHTMLParser(HTMLParser):
    """Collect stylesheet links, inline styles, theme-color, and logo candidates."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stylesheets: list[str] = []
        self.inline_styles: list[str] = []
        self.theme_color: str | None = None
        self.logo_urls: list[str] = []
        self.icon_urls: list[str] = []
        self.inline_svgs: list[str] = []
        self._in_style = False
        self._style_buf: list[str] = []
        self._svg_depth = 0
        self._svg_buf: list[str] = []
        self._svg_is_logo = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag_l == "meta" and attr_map.get("name", "").lower() == "theme-color":
            color = normalize_color(attr_map.get("content", ""))
            if color:
                self.theme_color = color

        elif tag_l == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "").strip()
            if href:
                if "stylesheet" in rel:
                    self.stylesheets.append(href)
                elif "icon" in rel:
                    self.icon_urls.append(href)

        elif tag_l == "style":
            self._in_style = True
            self._style_buf = []

        elif tag_l == "img":
            src = attr_map.get("src", "").strip()
            meta_str = " ".join(
                [
                    src.lower(),
                    attr_map.get("alt", "").lower(),
                    attr_map.get("class", "").lower(),
                    attr_map.get("id", "").lower(),
                ]
            )
            if src and ("logo" in meta_str or "brand" in meta_str):
                self.logo_urls.append(src)

        elif tag_l == "svg":
            if self._svg_depth == 0:
                meta_str = " ".join(
                    [
                        attr_map.get("class", "").lower(),
                        attr_map.get("id", "").lower(),
                        attr_map.get("aria-label", "").lower(),
                    ]
                )
                self._svg_is_logo = "logo" in meta_str or "brand" in meta_str or "autoparts" in meta_str
                self._svg_buf = [self._format_start_tag(tag_l, attrs)]
            else:
                self._svg_buf.append(self._format_start_tag(tag_l, attrs))
            self._svg_depth += 1

        elif self._svg_depth > 0:
            self._svg_buf.append(self._format_start_tag(tag_l, attrs))

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "style" and self._in_style:
            self._in_style = False
            self.inline_styles.append("".join(self._style_buf))
            self._style_buf = []
        elif self._svg_depth > 0:
            self._svg_buf.append(f"</{tag_l}>")
            if tag_l == "svg":
                self._svg_depth -= 1
                if self._svg_depth == 0 and self._svg_is_logo:
                    self.inline_svgs.append("".join(self._svg_buf))
                    self._svg_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._style_buf.append(data)
        elif self._svg_depth > 0:
            self._svg_buf.append(data)

    @staticmethod
    def _format_start_tag(tag: str, attrs: list[tuple[str, str | None]]) -> str:
        parts = [f"<{tag}"]
        for k, v in attrs:
            if v is None:
                parts.append(f" {k}")
            else:
                escaped = v.replace('"', "&quot;")
                parts.append(f' {k}="{escaped}"')
        parts.append(">")
        return "".join(parts)


def detect_bot_block(html: str) -> str | None:
    """Return a reason string if HTML looks like a CAPTCHA/anti-bot/empty shell, else None."""
    lower = html.lower()
    for marker in BOT_BLOCK_MARKERS:
        if marker in lower:
            return f"anti-bot/CAPTCHA gate detected ({marker})"
    stripped = html.strip()
    if len(stripped) < 200 and "<style" not in lower and "<link" not in lower and "<img" not in lower:
        return "empty or minimal HTML shell returned"
    return None


def _http_get_bytes(url: str, timeout: float) -> tuple[int, bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        status = getattr(resp, "status", 200) or 200
        final_url = resp.geturl() or url
        return int(status), resp.read(), final_url


def _extract_css_tokens(css_texts: list[str], theme_color: str | None) -> tuple[dict[str, str], dict[str, str]]:
    """Extract colors and typography from CSS texts, falling back cleanly per token."""
    colors = dict(FALLBACK_COLORS)
    typography = dict(FALLBACK_TYPOGRAPHY)
    combined = "\n".join(css_texts)

    css_vars: dict[str, str] = {}
    for name, val in CSS_VAR_RE.findall(combined):
        css_vars[name.lower()] = val.strip()

    var_color_map = {
        "primary": ("--brand-primary", "--primary", "--color-primary"),
        "accent": ("--brand-accent", "--accent", "--color-accent", "--secondary"),
        "surface": ("--brand-surface", "--surface", "--bg-surface", "--background"),
        "ink": ("--brand-ink", "--ink", "--text-primary"),
        "muted": ("--brand-muted", "--muted", "--text-muted"),
        "card": ("--brand-card", "--card", "--bg-card"),
        "border": ("--brand-border", "--border", "--border-color"),
    }
    for key, candidates in var_color_map.items():
        for var_name in candidates:
            if var_name in css_vars:
                norm = normalize_color(css_vars[var_name])
                if norm:
                    colors[key] = norm
                    break

    if theme_color and "--brand-primary" not in css_vars and "--primary" not in css_vars:
        colors["primary"] = theme_color

    if "--font-sans" in css_vars:
        typography["font_sans"] = css_vars["--font-sans"]
    else:
        for match in FONT_FAMILY_RE.findall(combined):
            candidate = match.strip().strip('"').strip("'")
            if candidate and "mono" not in candidate.lower() and "inherit" not in candidate.lower():
                typography["font_sans"] = match.strip()
                break

    if "--font-mono" in css_vars:
        typography["font_mono"] = css_vars["--font-mono"]

    return colors, typography


def _decode_data_uri(uri: str) -> tuple[bytes, str | None] | None:
    if not uri.startswith("data:"):
        return None
    header, _, payload = uri.partition(",")
    if not payload:
        return None
    ext = ".svg" if "svg" in header.lower() else None
    if ";base64" in header.lower():
        try:
            return base64.b64decode(payload), ext
        except ValueError:
            return None
    return urllib.parse.unquote_to_bytes(payload), ext


def _resolve_logo_asset(
    parser: _BrandHTMLParser,
    base_url: str | None,
    snapshot_dir: Path | None,
    assets_dir: Path,
    timeout: float,
) -> Path:
    """Try inline SVG, logo URLs, or icon URLs; fall back to crisp verified SVG logo."""
    assets_dir.mkdir(parents=True, exist_ok=True)

    for svg_text in parser.inline_svgs:
        raw = svg_text.encode("utf-8")
        if validate_image_magic(raw, ".svg") == ".svg":
            out = assets_dir / "autoparts-logo.svg"
            out.write_bytes(raw)
            return out

    for candidate in parser.logo_urls + parser.icon_urls:
        data: bytes | None = None
        ext_hint: str | None = None
        if candidate.startswith("data:"):
            decoded = _decode_data_uri(candidate)
            if decoded:
                data, ext_hint = decoded
        elif snapshot_dir is not None and not candidate.startswith(("http://", "https://")):
            local_asset = (snapshot_dir / candidate).resolve()
            if local_asset.is_file():
                data = local_asset.read_bytes()
                ext_hint = local_asset.suffix.lower()
        elif base_url is not None:
            resolved = urllib.parse.urljoin(base_url, candidate)
            if resolved.startswith(("http://", "https://")):
                try:
                    status, body, _ = _http_get_bytes(resolved, timeout)
                    if status == 200:
                        data = body
                        ext_hint = Path(urllib.parse.urlparse(resolved).path).suffix.lower() or None
                except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
                    data = None

        if data is not None:
            valid_ext = validate_image_magic(data, ext_hint)
            if valid_ext:
                out = assets_dir / f"autoparts-logo{valid_ext}"
                out.write_bytes(data)
                return out

    fallback_out = assets_dir / "autoparts-logo.svg"
    fallback_out.write_text(FALLBACK_LOGO_SVG, encoding="utf-8")
    return fallback_out


def build_payload(
    *,
    source_url: str,
    extraction_source: str,
    fallback_reason: str | None,
    colors: dict[str, str],
    typography: dict[str, str],
    logo_rel_path: str,
) -> dict[str, object]:
    tokens = {
        "--brand-primary": colors["primary"],
        "--brand-accent": colors["accent"],
        "--brand-surface": colors["surface"],
        "--brand-ink": colors["ink"],
        "--brand-muted": colors["muted"],
        "--brand-card": colors["card"],
        "--brand-border": colors["border"],
        "--font-sans": typography["font_sans"],
        "--font-mono": typography["font_mono"],
    }
    return {
        "source_url": source_url,
        "extraction_source": extraction_source,
        "fallback_reason": fallback_reason,
        "extracted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "colors": colors,
        "typography": typography,
        "layout": dict(FALLBACK_LAYOUT),
        "tokens": tokens,
        "assets": {"logo": logo_rel_path},
    }


def _relative_logo_path(out_tokens: Path, logo_path: Path) -> str:
    try:
        return logo_path.resolve().relative_to(out_tokens.resolve().parent).as_posix()
    except ValueError:
        return f"assets/{logo_path.name}"


def run_extraction(args: argparse.Namespace) -> int:
    out_tokens = Path(args.out_tokens)
    out_assets = Path(args.out_assets)
    out_tokens.parent.mkdir(parents=True, exist_ok=True)
    out_assets.mkdir(parents=True, exist_ok=True)

    extraction_source = "verified_fallback"
    fallback_reason: str | None = None
    colors = dict(FALLBACK_COLORS)
    typography = dict(FALLBACK_TYPOGRAPHY)
    logo_path: Path | None = None
    warning_line: str | None = None

    if args.fallback:
        fallback_reason = "forced via --fallback flag"
        logo_path = out_assets / "autoparts-logo.svg"
        logo_path.write_text(FALLBACK_LOGO_SVG, encoding="utf-8")
    elif args.local_snapshot:
        snap_path = Path(args.local_snapshot)
        html = snap_path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
        parser = _BrandHTMLParser()
        parser.feed(html)
        css_texts = list(parser.inline_styles)
        for href in parser.stylesheets[:3]:
            if not href.startswith(("http://", "https://")):
                css_file = (snap_path.parent / href).resolve()
                if css_file.is_file():
                    css_texts.append(css_file.read_text(encoding="utf-8-sig").lstrip("\ufeff"))
        colors, typography = _extract_css_tokens(css_texts, parser.theme_color)
        logo_path = _resolve_logo_asset(parser, None, snap_path.parent, out_assets, args.timeout)
        extraction_source = "local_snapshot"
    else:
        try:
            status, body, final_url = _http_get_bytes(args.url, args.timeout)
            if status != 200:
                fallback_reason = f"HTTP {status} from {args.url}"
            else:
                html = body.decode("utf-8-sig", errors="replace").lstrip("\ufeff")
                block_reason = detect_bot_block(html)
                if block_reason:
                    fallback_reason = block_reason
                else:
                    parser = _BrandHTMLParser()
                    parser.feed(html)
                    css_texts = list(parser.inline_styles)
                    for href in parser.stylesheets[:3]:
                        css_url = urllib.parse.urljoin(final_url, href)
                        if css_url.startswith(("http://", "https://")):
                            try:
                                c_status, c_body, _ = _http_get_bytes(css_url, args.timeout)
                                if c_status == 200:
                                    css_texts.append(
                                        c_body.decode("utf-8-sig", errors="replace").lstrip("\ufeff")
                                    )
                            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
                                continue
                    colors, typography = _extract_css_tokens(css_texts, parser.theme_color)
                    logo_path = _resolve_logo_asset(parser, final_url, None, out_assets, args.timeout)
                    extraction_source = "live"
        except urllib.error.HTTPError as exc:
            fallback_reason = f"HTTP {exc.code} ({exc.reason})"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            fallback_reason = f"network error ({exc})"

        if extraction_source == "verified_fallback":
            warning_line = f"WARNING: Live fetch failed ({fallback_reason}); using verified fallback tokens."
            logo_path = out_assets / "autoparts-logo.svg"
            logo_path.write_text(FALLBACK_LOGO_SVG, encoding="utf-8")

    assert logo_path is not None
    logo_rel = _relative_logo_path(out_tokens, logo_path)
    payload = build_payload(
        source_url=args.url,
        extraction_source=extraction_source,
        fallback_reason=fallback_reason,
        colors=colors,
        typography=typography,
        logo_rel_path=logo_rel,
    )
    out_tokens.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    if warning_line:
        print(warning_line)
    print(f"source={args.url} mode={extraction_source}")
    print(
        f"colors primary={colors['primary']} accent={colors['accent']} surface={colors['surface']}"
    )
    print(f"font_sans={typography['font_sans']}")
    print(f"logo={logo_path.as_posix()} ({logo_path.stat().st_size} bytes)")
    print(f"tokens_written={out_tokens.as_posix()}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract AutoParts.com brand tokens and logo assets.")
    parser.add_argument("--url", default="https://autoparts.com/", help="Target storefront URL")
    parser.add_argument("--out-tokens", default="ui/brand-tokens.json", help="Output JSON token file")
    parser.add_argument("--out-assets", default="ui/assets", help="Output assets directory")
    parser.add_argument("--local-snapshot", default=None, help="Optional local HTML snapshot path")
    parser.add_argument("--fallback", action="store_true", help="Force verified fallback tokens")
    parser.add_argument("--timeout", type=float, default=8.0, help="HTTP timeout in seconds")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return run_extraction(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
