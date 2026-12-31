"""Regression tests for Queriport brand identity assets, tokens, contrast, and legacy cleanup."""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend"
ASSETS = FRONTEND / "assets"
WIDGET_STATIC = BACKEND / "static" / "widget"


def _srgb_channel(value: int) -> float:
    s = value / 255.0
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def _rel_luminance(hex_color: str) -> float:
    c = hex_color.lstrip("#")
    return (
        0.2126 * _srgb_channel(int(c[0:2], 16))
        + 0.7152 * _srgb_channel(int(c[2:4], 16))
        + 0.0722 * _srgb_channel(int(c[4:6], 16))
    )


def _contrast_ratio(hex_a: str, hex_b: str) -> float:
    la, lb = _rel_luminance(hex_a), _rel_luminance(hex_b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _normalize_path(d: str) -> str:
    return re.sub(r"\s+", " ", d).strip()


def _parse_css_tokens(css_text: str, selector_pattern: str) -> dict[str, str]:
    tokens: dict[str, str] = {}
    for match in re.finditer(selector_pattern + r"\s*\{([^}]*)\}", css_text, re.DOTALL):
        body = match.group(1)
        for decl in re.finditer(r"(--qp-[a-z0-9-]+)\s*:\s*([^;]+);", body):
            tokens[decl.group(1)] = decl.group(2).strip()
    return tokens


def _resolve_hex(value: str, token_map: dict[str, str], depth: int = 0) -> str | None:
    if depth > 6:
        return None
    v = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return v.upper()
    m = re.fullmatch(r"var\((--qp-[a-z0-9-]+)(?:,\s*([^)]+))?\)", v)
    if m:
        target = token_map.get(m.group(1))
        if target:
            return _resolve_hex(target, token_map, depth + 1)
        if m.group(2):
            return _resolve_hex(m.group(2), token_map, depth + 1)
    return None


class QueriportBrandSystemTests(unittest.TestCase):
    def test_variable_font_assets_and_licenses_match(self) -> None:
        fe_font = ASSETS / "fonts" / "SpaceGrotesk-VariableFont_wght.ttf"
        wgt_font = WIDGET_STATIC / "fonts" / "SpaceGrotesk-VariableFont_wght.ttf"
        fe_ofl = ASSETS / "fonts" / "OFL.txt"
        wgt_ofl = WIDGET_STATIC / "fonts" / "OFL.txt"

        for path in (fe_font, wgt_font, fe_ofl, wgt_ofl):
            self.assertTrue(path.is_file(), f"Missing font/license asset: {path}")

        fe_bytes = fe_font.read_bytes()
        wgt_bytes = wgt_font.read_bytes()
        self.assertEqual(
            hashlib.sha256(fe_bytes).hexdigest(),
            hashlib.sha256(wgt_bytes).hexdigest(),
            "Frontend and widget Space Grotesk TTF hashes differ",
        )
        self.assertIn(b"fvar", fe_bytes, "Font binary missing variable fvar table")
        self.assertIn(b"wght", fe_bytes, "Font binary missing wght axis tag")

    def test_manifest_and_brand_icons_exist(self) -> None:
        manifest_path = ASSETS / "site.webmanifest"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "Queriport")
        self.assertEqual(manifest["theme_color"].upper(), "#243E36")
        self.assertEqual(manifest["background_color"].upper(), "#F4F3E8")
        for icon in manifest.get("icons", []):
            src = icon["src"].lstrip("/")
            self.assertTrue((ASSETS / src).is_file(), f"Missing manifest icon: {src}")

        expected_files = [
            "favicon.svg",
            "favicon.ico",
            "favicon-16x16.png",
            "favicon-32x32.png",
            "favicon-48x48.png",
            "app-icons/apple-touch-icon.png",
            "app-icons/icon-192.png",
            "app-icons/icon-512.png",
            "app-icons/icon-maskable-512.png",
            "social/social-avatar-512.png",
        ]
        for rel in expected_files:
            self.assertTrue((ASSETS / rel).is_file(), f"Missing brand asset: {rel}")

        brand_svgs = list((ASSETS / "brand").glob("queriport-*.svg"))
        self.assertGreaterEqual(len(brand_svgs), 14, "Expected at least 14 approved TURN brand SVGs")

    def test_turn_mark_geometry_parity(self) -> None:
        ui_py = (FRONTEND / "rag_studio" / "components" / "ui.py").read_text(encoding="utf-8")
        widget_js = (WIDGET_STATIC / "widget.js").read_text(encoding="utf-8")
        favicon_svg = (ASSETS / "favicon.svg").read_text(encoding="utf-8")

        m_py = re.search(r'TURN_MARK_PATH\s*=\s*\((.*?)\)', ui_py, re.DOTALL)
        self.assertIsNotNone(m_py, "TURN_MARK_PATH missing in ui.py")
        py_path = _normalize_path("".join(re.findall(r'"([^"]+)"', m_py.group(1))))

        m_js = re.search(r"var TURN_MARK_PATH\s*=\s*(.*?);", widget_js, re.DOTALL)
        self.assertIsNotNone(m_js, "TURN_MARK_PATH missing in widget.js")
        js_path = _normalize_path("".join(re.findall(r'"([^"]+)"', m_js.group(1))))

        m_fav = re.search(r'<path[^>]*\sd="([^"]+)"', favicon_svg)
        self.assertIsNotNone(m_fav, "TURN path missing in favicon.svg")
        fav_path = _normalize_path(m_fav.group(1))

        self.assertEqual(py_path, js_path, "ui.py and widget.js TURN geometry diverged")
        self.assertEqual(py_path, fav_path, "ui.py and favicon.svg TURN geometry diverged")

    def test_no_forbidden_legacy_brand_or_external_font_references(self) -> None:
        files: list[Path] = [
            FRONTEND / "rxconfig.py",
            ASSETS / "custom.css",
            WIDGET_STATIC / "widget.css",
            WIDGET_STATIC / "widget.js",
            WIDGET_STATIC / "loader.js",
            BACKEND / "api" / "routes" / "widget_public.py",
            BACKEND / "core" / "widget_config.py",
            BACKEND / "core" / "widget_security.py",
        ]
        files.extend((FRONTEND / "rag_studio").rglob("*.py"))

        forbidden_patterns = [
            (r"fonts\.googleapis\.com", "External Google Fonts CSS URL"),
            (r"fonts\.gstatic\.com", "External Google Fonts CDN URL"),
            (r"api\.microlink\.io", "External Microlink hovercard request"),
            (r"www\.google\.com/s2/favicons", "External Google favicon request"),
            (r'color_scheme\s*=\s*"orange"', "Legacy orange Radix color_scheme"),
            (r'rx\.color\(\s*["\']orange["\']', "Legacy rx.color('orange')"),
            (r"#(?:f97316|ea580c|fb923c)\b", "Legacy orange hex literal"),
            (r"\bManrope\b", "Conflicting Manrope font reference"),
            (r"\bGeist Mono\b", "Conflicting Geist Mono font reference"),
            (r"\bRAG Studio\b", "Legacy product name RAG Studio"),
            (r"\bCognivo\b", "Legacy reference name Cognivo"),
        ]

        violations: list[str] = []
        for path in files:
            text = path.read_text(encoding="utf-8")
            for pat, desc in forbidden_patterns:
                for m in re.finditer(pat, text, re.IGNORECASE):
                    line_no = text.count("\n", 0, m.start()) + 1
                    violations.append(f"{path.relative_to(ROOT)}:{line_no}: {desc} ({m.group(0)!r})")
        self.assertEqual(violations, [], "Forbidden legacy references found:\n" + "\n".join(violations))

    def test_semantic_color_tokens_and_wcag_contrast(self) -> None:
        app_css = (ASSETS / "custom.css").read_text(encoding="utf-8")
        wgt_css = (WIDGET_STATIC / "widget.css").read_text(encoding="utf-8")

        app_light = _parse_css_tokens(app_css, r":root")
        app_light.update(_parse_css_tokens(app_css, r':root,\s*\.light,\s*\.light-theme,\s*\[data-theme="light"\]'))
        app_dark = dict(app_light)
        app_dark.update(_parse_css_tokens(app_css, r'\.dark,\s*\.dark-theme,\s*\[data-theme="dark"\]'))

        wgt_light = _parse_css_tokens(wgt_css, r":root")
        wgt_dark = dict(wgt_light)
        wgt_dark.update(_parse_css_tokens(wgt_css, r":root\.theme-dark,\s*#rag-widget-root\.theme-dark"))

        required_tokens = [
            "--qp-brand-forest",
            "--qp-brand-mint",
            "--qp-brand-midnight",
            "--qp-brand-paper",
            "--qp-canvas",
            "--qp-surface",
            "--qp-surface-subtle",
            "--qp-surface-hover",
            "--qp-surface-selected",
            "--qp-text",
            "--qp-text-secondary",
            "--qp-text-muted",
            "--qp-border",
            "--qp-border-control",
            "--qp-primary",
            "--qp-primary-hover",
            "--qp-on-primary",
            "--qp-accent",
            "--qp-on-accent",
            "--qp-link",
            "--qp-focus",
            "--qp-disabled-bg",
            "--qp-disabled-text",
            "--qp-success-bg",
            "--qp-success-fg",
            "--qp-error-bg",
            "--qp-error-fg",
            "--qp-logo-fill",
            "--qp-trace-stroke",
        ]
        for tok in required_tokens:
            self.assertIn(tok, app_light, f"App CSS missing token {tok}")
            self.assertIn(tok, wgt_light, f"Widget CSS missing token {tok}")
            self.assertEqual(
                _resolve_hex(app_light[tok], app_light),
                _resolve_hex(wgt_light[tok], wgt_light),
                f"Light token mismatch for {tok}",
            )
            self.assertEqual(
                _resolve_hex(app_dark[tok], app_dark),
                _resolve_hex(wgt_dark[tok], wgt_dark),
                f"Dark token mismatch for {tok}",
            )

        text_pairs = [
            ("--qp-text", "--qp-canvas"),
            ("--qp-text", "--qp-surface"),
            ("--qp-text", "--qp-surface-subtle"),
            ("--qp-text", "--qp-surface-hover"),
            ("--qp-text", "--qp-surface-selected"),
            ("--qp-text-secondary", "--qp-canvas"),
            ("--qp-text-secondary", "--qp-surface"),
            ("--qp-text-muted", "--qp-canvas"),
            ("--qp-text-muted", "--qp-surface"),
            ("--qp-link", "--qp-canvas"),
            ("--qp-link", "--qp-surface"),
            ("--qp-on-primary", "--qp-primary"),
            ("--qp-on-primary", "--qp-primary-hover"),
            ("--qp-on-accent", "--qp-accent"),
            ("--qp-disabled-text", "--qp-disabled-bg"),
            ("--qp-success-fg", "--qp-success-bg"),
            ("--qp-error-fg", "--qp-error-bg"),
        ]
        ui_pairs = [
            ("--qp-border-control", "--qp-canvas"),
            ("--qp-border-control", "--qp-surface"),
            ("--qp-focus", "--qp-canvas"),
            ("--qp-focus", "--qp-surface"),
            ("--qp-logo-fill", "--qp-canvas"),
            ("--qp-logo-fill", "--qp-surface"),
        ]

        for mode_name, tmap in (("light", app_light), ("dark", app_dark)):
            for fg_tok, bg_tok in text_pairs:
                fg = _resolve_hex(tmap[fg_tok], tmap)
                bg = _resolve_hex(tmap[bg_tok], tmap)
                self.assertIsNotNone(fg, f"Unresolved {mode_name} {fg_tok}")
                self.assertIsNotNone(bg, f"Unresolved {mode_name} {bg_tok}")
                ratio = _contrast_ratio(fg, bg)
                self.assertGreaterEqual(ratio, 4.5, f"{mode_name} {fg_tok}({fg}) on {bg_tok}({bg}) = {ratio:.2f} < 4.5")
            for fg_tok, bg_tok in ui_pairs:
                fg = _resolve_hex(tmap[fg_tok], tmap)
                bg = _resolve_hex(tmap[bg_tok], tmap)
                ratio = _contrast_ratio(fg, bg)
                self.assertGreaterEqual(ratio, 3.0, f"{mode_name} {fg_tok}({fg}) on {bg_tok}({bg}) = {ratio:.2f} < 3.0")

        # Verify updated VS Code punctuation/filename contrast on dark viewer chrome (#18181b)
        self.assertGreaterEqual(_contrast_ratio("#9CA3AF", "#18181B"), 4.5)
        # Verify updated accent-soft hover background contrast in both themes
        self.assertGreaterEqual(_contrast_ratio("#243E36", "#E3F2E5"), 4.5)
        self.assertGreaterEqual(_contrast_ratio("#F4F3E8", "#2B493D"), 4.5)
        # Ensure the final dark-mode Radix gray-alpha override matches [data-accent-color]/[data-gray-color] specificity
        dark_ga_matches = re.findall(
            r"\.dark \.radix-themes\[data-accent-color\][^\{]*\{([^}]*)\}",
            app_css,
            re.DOTALL,
        )
        self.assertGreaterEqual(len(dark_ga_matches), 2)
        self.assertIn("--gray-a11: rgba(244, 243, 232,", dark_ga_matches[-1])


if __name__ == "__main__":
    unittest.main()
