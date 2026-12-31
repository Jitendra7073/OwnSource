r"""Black-box acceptance and regression tests for Queriport Widget Studio redesign & border-defined inputs (R1-R5).

Run from frontend/:
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import reflex as rx

from rag_studio.api_client import ApiResult, RagBackendClient
from rag_studio.components.form_controls import qp_input, qp_textarea, styled_input, styled_textarea
from rag_studio.components.layout import app_shell
from rag_studio.components.ui import widget_detail_skeleton
from rag_studio.pages.widgets import widget_detail_page, widgets_list_page
from rag_studio.state import AppState
from rag_studio.widget_state import WidgetState

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend"
RAG_STUDIO = FRONTEND / "rag_studio"
PAGES = RAG_STUDIO / "pages"
CUSTOM_CSS = FRONTEND / "assets" / "custom.css"


def _walk_components(node):
    """Yield every Reflex Component in a component tree."""
    if node is None or isinstance(node, (str, int, float, bool)):
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk_components(item)
        return
    if isinstance(node, rx.Component):
        yield node
        for child in getattr(node, "children", ()) or ():
            yield from _walk_components(child)
        # Some Reflex wrappers (Cond, Foreach, Match) hold branches in dedicated attributes.
        for attr in ("cond_state", "c1", "c2", "default", "iterable", "render_fn"):
            val = getattr(node, attr, None)
            if isinstance(val, rx.Component) or isinstance(val, (list, tuple)):
                yield from _walk_components(val)
        for case_pair in getattr(node, "match_cases", ()) or ():
            if isinstance(case_pair, (list, tuple)):
                for item in case_pair:
                    yield from _walk_components(item)


def _extract_css_block(css_text: str, media_header: str) -> str:
    """Extract the body of a top-level @media (...) { ... } block by brace matching."""
    idx = css_text.find(media_header)
    if idx == -1:
        return ""
    start = css_text.find("{", idx)
    if start == -1:
        return ""
    depth = 0
    for pos in range(start, len(css_text)):
        ch = css_text[pos]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return css_text[start + 1 : pos]
    return ""


def _event_text(ev) -> str:
    """Serialize a Reflex EventSpec / _BrowserCallSpec including its bound args."""
    parts = [str(ev)]
    for pair in getattr(ev, "args", ()) or ():
        if isinstance(pair, (tuple, list)) and len(pair) == 2:
            val = pair[1]
            parts.append(str(getattr(val, "_var_value", val)))
        else:
            parts.append(str(pair))
    return "\n".join(parts)


class TestR1NestedSidebarAndTypography(unittest.TestCase):
    def test_widget_detail_uses_full_bleed_and_zero_inpage_tabs(self) -> None:
        page = widget_detail_page()
        rendered = str(page)

        # app_shell(full_bleed=True) sets max_width="100%" and overflow_y="hidden" on main viewport column
        self.assertIn('["maxWidth"] : "100%"', rendered)
        self.assertIn('["overflowY"] : "hidden"', rendered)
        self.assertIn("qp-widget-studio-shell", rendered)
        self.assertIn("qp-widget-studio-header", rendered)

        # Zero in-page Radix tabs in widget_detail_page() tree or pages/widgets.py source
        tags = {getattr(c, "tag", "") for c in _walk_components(page)}
        for tab_tag in ("Tabs.Root", "Tabs.List", "Tabs.Trigger", "Tabs.Content"):
            self.assertNotIn(tab_tag, tags, f"Unexpected in-page tab primitive {tab_tag} found in widget_detail_page")
        widgets_src = (PAGES / "widgets.py").read_text(encoding="utf-8")
        self.assertNotIn("rx.tabs.", widgets_src, "pages/widgets.py must not render rx.tabs.*")

    def test_widget_detail_renders_explicit_h1_and_subheading(self) -> None:
        page = widget_detail_page()
        rendered = str(page)

        self.assertNotIn("Manage Widget", rendered)
        self.assertIn('as:"h1"', rendered)
        self.assertIn("qp-type-h1", rendered)
        self.assertIn("active_section_title", rendered)
        self.assertIn("qp-type-body-sm", rendered)
        self.assertIn("active_section_subtitle", rendered)

    def test_section_headings_subheadings_and_tab_switching(self) -> None:
        expected = {
            "appearance": (
                "Appearance",
                "Customize identity, theme colors, greeting message, and conversation starters.",
            ),
            "layout": (
                "Layout",
                "Configure widget corner placement, dimensions, offsets, and mobile viewport behavior.",
            ),
            "behavior": (
                "Behavior",
                "Control startup state, auto-open timing, streaming responses, persistence, and rate limits.",
            ),
            "knowledge": (
                "Knowledge Base",
                "Link L0 Public documents, set retrieval depth, and add private scope instructions.",
            ),
            "origins": (
                "Allowed Origins",
                "Authorize production domains, wildcard subdomains, and frame-ancestors security rules.",
            ),
            "embed": (
                "Embed Code",
                "Copy your public widget ID and installation snippet for HTML, React, or Next.js.",
            ),
            "history": (
                "History & Lifecycle",
                "Inspect usage metrics, roll back published versions, or manage widget availability.",
            ),
        }

        state = WidgetState(_reflex_internal_init=True)
        for key, (title, subtitle) in expected.items():
            with self.subTest(section=key):
                ev = WidgetState.set_active_tab.fn(state, key)
                self.assertEqual(state.active_tab, key)
                self.assertEqual(WidgetState.active_section_title.fget(state), title)
                self.assertEqual(WidgetState.active_section_subtitle.fget(state), subtitle)
                ev_str = _event_text(ev)
                self.assertIn("window.history.replaceState", ev_str)
                self.assertIn(key, ev_str)

        # Unknown fallback maps cleanly to appearance
        WidgetState.set_active_tab.fn(state, "nonexistent_section")
        self.assertEqual(state.active_tab, "appearance")
        self.assertEqual(WidgetState.active_section_title.fget(state), expected["appearance"][0])
        self.assertEqual(WidgetState.active_section_subtitle.fget(state), expected["appearance"][1])

    def test_nested_sidebar_nav_in_desktop_and_mobile_drawer_and_scroll_safety(self) -> None:
        detail_shell = app_shell(rx.box(), active_nav="widget_detail", full_bleed=True)
        detail_rendered = str(detail_shell)

        # Two <nav aria-label="Widget sections"> sublists: one in desktop sidebar, one in mobile drawer
        self.assertEqual(detail_rendered.count('"aria-label":"Widget sections"'), 2)
        self.assertEqual(detail_rendered.count("qp-nav-sublist"), 2)

        for section_label in ("Appearance", "Layout", "Behavior", "Knowledge", "Origins", "Embed", "History"):
            with self.subTest(section_label=section_label):
                self.assertGreaterEqual(
                    detail_rendered.count(section_label),
                    2,
                    f"Section {section_label!r} missing from desktop or mobile sidebar",
                )

        self.assertIn('"aria-current":', detail_rendered)
        self.assertIn("qp-nav-subitem", detail_rendered)
        self.assertIn("qp-nav-subitem-active", detail_rendered)

        # Non-detail pages must NOT render the widget sub-nav
        list_shell = app_shell(rx.box(), active_nav="widgets")
        self.assertNotIn("qp-nav-sublist", str(list_shell))

        # Scroll container structure: nav + subnav inside overflow_y="auto" flex="1" min_height="0" container,
        # while profile footer remains flex_shrink="0" outside the scroll container.
        layout_src = (RAG_STUDIO / "components" / "layout.py").read_text(encoding="utf-8")
        sidebar_src = layout_src[layout_src.index("def _sidebar_content(") : layout_src.index("def app_shell(")]
        subnav_idx = sidebar_src.index("_widget_section_subnav() if active_nav ==")
        scroll_idx = sidebar_src.index('overflow_y="auto"')
        profile_idx = sidebar_src.index("_profile_card_menu()")
        # _widget_section_subnav appears inside the flex="1"/min_height="0"/overflow_y="auto" box, before profile footer
        self.assertLess(subnav_idx, scroll_idx)
        self.assertLess(scroll_idx, profile_idx)
        self.assertIn('min_height="0"', sidebar_src)
        self.assertIn('flex_shrink="0"', sidebar_src[profile_idx:])

    def test_widget_detail_skeleton_matches_split_without_tab_pills(self) -> None:
        skel = widget_detail_skeleton()
        rendered = str(skel)
        self.assertIn("qp-widget-studio-header", rendered)
        self.assertIn("qp-widget-studio-grid", rendered)
        self.assertIn("qp-widget-studio-settings", rendered)
        self.assertIn("qp-widget-studio-preview", rendered)
        self.assertNotIn("rag-tabs-scroll", rendered)
        self.assertNotIn("Tabs.", rendered)


class TestR2TwoColumnSplitAndPreview(unittest.TestCase):
    def test_single_1024px_breakpoint_without_dead_zone(self) -> None:
        css = CUSTOM_CSS.read_text(encoding="utf-8")
        desktop_block = _extract_css_block(css, "@media (min-width: 1024px)")
        mobile_block = _extract_css_block(css, "@media (max-width: 1023.98px)")

        self.assertTrue(desktop_block, "Missing @media (min-width: 1024px) block")
        self.assertTrue(mobile_block, "Missing @media (max-width: 1023.98px) block")

        # Desktop (>= 1024px): grid two columns, preview visible, mobile button & modal hidden
        self.assertIn(".qp-widget-studio-grid", desktop_block)
        self.assertIn("grid-template-columns:", desktop_block)
        self.assertIn(".qp-widget-studio-settings", desktop_block)
        self.assertIn(".qp-widget-studio-preview", desktop_block)
        self.assertIn("display: flex", desktop_block)
        self.assertRegex(desktop_block, r"\.qp-widget-preview-mobile-btn\s*\{[^}]*display:\s*none\s*!important")
        self.assertRegex(desktop_block, r"\.qp-widget-preview-modal[^}]*\{[^}]*display:\s*none\s*!important")

        # Mobile (< 1024px): preview column hidden, mobile button visible, modal bounded
        self.assertRegex(mobile_block, r"\.qp-widget-studio-preview\s*\{[^}]*display:\s*none\s*!important")
        self.assertRegex(mobile_block, r"\.qp-widget-preview-mobile-btn\s*\{[^}]*display:\s*inline-flex\s*!important")
        self.assertIn(".qp-widget-preview-modal", mobile_block)

        # Ensure widgets.py does NOT use Reflex display=[..., "none"] on preview controls (which would break at 992px)
        widgets_src = (PAGES / "widgets.py").read_text(encoding="utf-8")
        btn_idx = widgets_src.index("qp-widget-preview-mobile-btn")
        btn_slice = widgets_src[max(0, btn_idx - 250) : btn_idx + 120]
        self.assertNotIn("display=[", btn_slice)

    def test_desktop_and_mobile_preview_iframes_and_size_selector(self) -> None:
        page = widget_detail_page()
        rendered = str(page)

        self.assertEqual(rendered.count('id:"rag-widget-preview-frame"'), 1)
        self.assertEqual(rendered.count('id:"rag-widget-preview-frame-mobile"'), 1)
        self.assertEqual(rendered.count("qp-widget-preview-frame"), 2)
        self.assertIn("qp-widget-preview-modal", rendered)

        for size_label in ("Desktop", "Laptop", "Tablet", "Mobile"):
            with self.subTest(size_label=size_label):
                self.assertEqual(rendered.count(f'"{size_label}"'), 2)

    def test_preview_sync_script_targets_both_frames_and_preserves_protocol(self) -> None:
        state = WidgetState(_reflex_internal_init=True)
        state.preview_iframe_url = "https://api.example.com/widget/v1/preview"
        state.display_name = "Test <script>Bot</script>"

        script_ev = state._preview_sync_script()
        self.assertIsNotNone(script_ev)
        script_str = _event_text(script_ev)

        self.assertIn("querySelectorAll('#rag-widget-preview-frame, .qp-widget-preview-frame')", script_str)
        self.assertIn('"source": "rag-studio-preview"', script_str)
        self.assertIn('"type": "config"', script_str)
        # XSS script breakout prevention
        self.assertNotIn("</script>", script_str)

        open_ev = WidgetState.open_preview_panel.fn(state)
        self.assertTrue(state.preview_panel_open)
        self.assertIn("rag-studio-preview", _event_text(open_ev))

        WidgetState.close_preview_panel.fn(state)
        self.assertFalse(state.preview_panel_open)

        mode_ev = WidgetState.set_preview_mode.fn(state, "tablet")
        self.assertEqual(state.preview_mode, "tablet")
        self.assertIn("rag-studio-preview", _event_text(mode_ev))


class TestR3BorderDefinedInputs(unittest.TestCase):
    def test_custom_css_border_defined_input_rules_and_accessibility(self) -> None:
        css = CUSTOM_CSS.read_text(encoding="utf-8")

        # Core border-defined classes exist and use transparent bg + --qp-border-control
        for selector in (".qp-input", ".qp-textarea", ".qp-select-trigger", ".rag-dropdown-trigger", ".rag-composer-shell"):
            self.assertIn(selector, css, f"Missing CSS selector {selector}")

        # Verify border-defined input block has transparent background and --qp-border-control, not --qp-surface fill
        input_section_start = css.index("/* Border-defined custom inputs")
        input_section_end = css.index(".rag-dropdown-content {", input_section_start)
        input_css = css[input_section_start:input_section_end]

        self.assertIn("background-color: transparent !important;", input_css)
        self.assertIn("border: 1.5px solid var(--qp-border-control) !important;", input_css)
        self.assertNotIn("background: var(--qp-surface)", input_css)
        self.assertNotIn("background-color: var(--qp-surface)", input_css)

        # Zero-specificity default width via :where(...) so Emotion responsive width props (e.g. /documents 300px) win
        self.assertRegex(
            css,
            r":where\(\.qp-input\.rt-TextFieldRoot,\s*\.qp-textarea\.rt-TextAreaRoot\)\s*\{\s*width:\s*100%;\s*\}",
        )
        root_input_rule = re.search(
            r"\.qp-input,\s*\.qp-input\.rt-TextFieldRoot,[^{]*\{([^}]*)\}",
            input_css,
            re.DOTALL,
        )
        self.assertIsNotNone(root_input_rule)
        self.assertNotIn("width: 100%", root_input_rule.group(1))
        root_textarea_rule = re.search(
            r"\.qp-textarea,\s*\.qp-textarea\.rt-TextAreaRoot,[^{]*\{([^}]*)\}",
            input_css,
            re.DOTALL,
        )
        self.assertIsNotNone(root_textarea_rule)
        self.assertNotIn("width: 100%", root_textarea_rule.group(1))

        # Focus border color (--qp-focus) is preserved even while hovered
        self.assertIn(":not(:focus-within)", input_css)
        self.assertRegex(
            input_css,
            r":is\(:focus-within,\s*:focus-within:hover\)[^{]*\{[^}]*border-color:\s*var\(--qp-focus\)\s*!important;",
        )

        # 16px (1rem) minimum input font size to prevent iOS Safari zoom
        self.assertIn("font-size: max(1rem, var(--qp-type-input-size)) !important;", input_css)

        # Post-interaction invalid states only (:user-invalid / aria-invalid), never bare :invalid
        self.assertIn(":user-invalid", input_css)
        self.assertIn('[aria-invalid="true"]', input_css)
        self.assertNotRegex(input_css, r"(?<!user):invalid\b")

        # Composer shell also uses transparent fill + border-control + focus ring
        composer_start = css.index(".rag-composer-shell {")
        composer_end = css.index(".rag-native-textarea", composer_start)
        composer_css = css[composer_start:composer_end]
        self.assertIn("background-color: transparent !important;", composer_css)
        self.assertIn("border: 1.5px solid var(--qp-border-control) !important;", composer_css)
        self.assertIn("outline: 2px solid var(--qp-focus)", composer_css)

        # Focus-outline clearance padding >= 6px on clipped containers
        page_safe_match = re.search(r"\.rag-page-safe\s*\{([^}]*)\}", css)
        self.assertIsNotNone(page_safe_match)
        self.assertIn("padding: 6px;", page_safe_match.group(1))
        self.assertIn("padding: 18px 24px 28px;", css)
        self.assertIn("padding: 14px 16px 28px;", css)

    def test_qp_input_and_qp_textarea_component_contracts(self) -> None:
        controlled = qp_input(value="hello", placeholder="Type here", aria_label="Greeting")
        c_str = str(controlled)
        self.assertIn("qp-input", c_str)
        self.assertIn('["width"] : "100%"', c_str)
        self.assertIn('"aria-label":"Greeting"', c_str)

        form_ctrl = qp_input(
            input_id="login-email",
            name="email",
            input_type="email",
            required=True,
            auto_complete="email",
            leading_icon="mail",
            right_slot=rx.button("Show", type="button"),
        )
        f_str = str(form_ctrl)
        self.assertIn('id:"login-email"', f_str)
        self.assertIn('name:"email"', f_str)
        self.assertIn("required:true", f_str)
        self.assertIn('autoComplete:"email"', f_str)

        flex_ctrl = qp_input(placeholder="Search", flex="1")
        fl_str = str(flex_ctrl)
        self.assertIn('["flex"] : "1"', fl_str)
        self.assertNotIn('["width"] : "100%"', fl_str)

        ta = qp_textarea(placeholder="Notes", rows="4", extra_class="custom-ta")
        ta_str = str(ta)
        self.assertIn("qp-textarea custom-ta", ta_str)
        self.assertIn('rows:"4"', ta_str)

        # Compatibility aliases delegate cleanly to border-defined classes
        self.assertIn("qp-input", str(styled_input(placeholder="Alias")))
        self.assertIn("qp-textarea", str(styled_textarea(placeholder="Alias")))

    def test_all_pages_migrated_to_qp_inputs_with_zero_raw_leftovers(self) -> None:
        required_qp_input_files = [
            PAGES / "login.py",
            PAGES / "signup.py",
            PAGES / "documents.py",
            PAGES / "document_youtube.py",
            PAGES / "chat.py",
            PAGES / "widgets.py",
            RAG_STUDIO / "components" / "layout.py",
        ]
        for path in required_qp_input_files:
            with self.subTest(file=path.name):
                src = path.read_text(encoding="utf-8")
                self.assertIn("qp_input(", src, f"{path.name} should use qp_input")

        for path in (PAGES / "chat.py", PAGES / "widgets.py"):
            with self.subTest(textarea_file=path.name):
                src = path.read_text(encoding="utf-8")
                self.assertIn("qp_textarea(", src, f"{path.name} should use qp_textarea")

        # Scan all pages + layout.py to ensure zero direct rx.input / rx.text_area / styled_input / styled_textarea calls
        scan_targets = list(PAGES.glob("*.py")) + [RAG_STUDIO / "components" / "layout.py"]
        forbidden_calls = {"rx.input", "rx.text_area", "styled_input", "styled_textarea"}
        violations: list[str] = []

        for path in scan_targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                        name = f"{node.func.value.id}.{node.func.attr}"
                    elif isinstance(node.func, ast.Name):
                        name = node.func.id
                    else:
                        continue
                    if name in forbidden_calls:
                        violations.append(f"{path.relative_to(FRONTEND)}:{node.lineno}: {name}()")

        self.assertEqual(violations, [], "Unmigrated input calls found:\n" + "\n".join(violations))


class TestR4WidgetCardQuickActions(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app_state = AppState(_reflex_internal_init=True)
        self.app_state._apply_session({"access_token": "tok", "refresh_token": "ref", "user": {"id": "u1"}})
        self.state = WidgetState(_reflex_internal_init=True)
        self.addCleanup(self.app_state._clear_session_and_workspace)

    def test_widget_list_card_renders_three_dots_menu_and_dialogs(self) -> None:
        list_page_str = str(widgets_list_page())
        self.assertIn("Actions for ", list_page_str)
        self.assertIn("LucideEllipsisVertical", list_page_str)
        for label in ("Edit", "Copy Embed Code", "Copy Widget ID", "Revoke Sessions", "Delete"):
            with self.subTest(menu_item=label):
                self.assertIn(label, list_page_str)
        self.assertIn("Unpublish", list_page_str)
        self.assertIn("Publish", list_page_str)
        self.assertIn("?tab=appearance", list_page_str)
        self.assertIn('"revoked"', list_page_str)
        self.assertIn("revoke-widget-cancel-btn", list_page_str)
        self.assertIn("delete-widget-cancel-btn", list_page_str)

    async def test_fetch_widgets_list_populates_is_revoked(self) -> None:
        rows = [
            {"id": "w1", "public_id": "p1", "name": "Active", "status": "published", "is_enabled": True, "revoked_at": None},
            {"id": "w2", "public_id": "p2", "name": "Revoked", "status": "published", "is_enabled": False, "revoked_at": "2026-12-30T10:00:00Z"},
        ]
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "list_widgets", AsyncMock(return_value=ApiResult(ok=True, status_code=200, data=rows))),
        ):
            ok, status, _ = await self.state._fetch_widgets_list()
        self.assertTrue(ok)
        self.assertEqual(status, 200)
        self.assertFalse(self.state.widgets[0].is_revoked)
        self.assertTrue(self.state.widgets[1].is_revoked)

    async def test_toggle_card_publish_variants_and_errors(self) -> None:
        cases = [
            ("published_live_unpublishes", "published", True, False, "disable_widget"),
            ("published_disabled_enables", "published", False, False, "enable_widget"),
            ("draft_publishes", "draft", True, False, "publish_widget"),
            ("revoked_republishes", "published", False, True, "publish_widget"),
        ]
        for name, status, enabled, revoked, expected_method in cases:
            with self.subTest(case=name):
                mock_api = AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"id": "w1", "status": "published"}))
                mock_list = AsyncMock(return_value=ApiResult(ok=True, status_code=200, data=[]))
                with (
                    patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
                    patch.object(RagBackendClient, expected_method, mock_api),
                    patch.object(RagBackendClient, "list_widgets", mock_list),
                ):
                    events = [ev async for ev in WidgetState.toggle_card_publish.fn(self.state, "w1", status, enabled, revoked)]
                mock_api.assert_awaited_once_with("w1")
                mock_list.assert_awaited_once()
                self.assertEqual(self.state.busy_card_widget_id, "")
                self.assertEqual(self.state.error, "")
                self.assertTrue(events)

        # 401 clears session & redirects to /login
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(AppState, "_try_refresh_tokens", AsyncMock(return_value=False)),
            patch.object(RagBackendClient, "publish_widget", AsyncMock(return_value=ApiResult(ok=False, status_code=401, error="Expired"))),
        ):
            events = [ev async for ev in WidgetState.toggle_card_publish.fn(self.state, "w1", "draft", True, False)]
        self.assertFalse(self.app_state.is_authenticated)
        self.assertEqual(self.state.busy_card_widget_id, "")
        self.assertTrue(any("/login" in _event_text(ev) for ev in events))

        # 409 / 503 surfaces error and clears busy flag
        self.app_state._apply_session({"access_token": "tok", "refresh_token": "ref", "user": {"id": "u1"}})
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "publish_widget", AsyncMock(return_value=ApiResult(ok=False, status_code=409, error="Attach an L0 Public document first"))),
        ):
            events = [ev async for ev in WidgetState.toggle_card_publish.fn(self.state, "w1", "draft", True, False)]
        self.assertIn("L0 Public", self.state.error)
        self.assertEqual(self.state.busy_card_widget_id, "")

    async def test_copy_widget_embed_success_and_error(self) -> None:
        snippet = '<script src="https://api.example.com/widget/v1/loader.js" data-widget-id="pub_1" defer></script>'
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(
                RagBackendClient,
                "get_widget",
                AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"integration": {"script_snippet": snippet}})),
            ),
        ):
            events = [ev async for ev in WidgetState.copy_widget_embed.fn(self.state, "w1")]
        self.assertEqual(self.state.busy_card_widget_id, "")
        self.assertTrue(any("pub_1" in _event_text(ev) for ev in events))

        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(
                RagBackendClient,
                "get_widget",
                AsyncMock(return_value=ApiResult(ok=False, status_code=503, error="Unavailable")),
            ),
        ):
            _ = [ev async for ev in WidgetState.copy_widget_embed.fn(self.state, "w1")]
        self.assertEqual(self.state.error, "Unavailable")
        self.assertEqual(self.state.busy_card_widget_id, "")

    async def test_card_revoke_delete_and_dialog_state_hygiene(self) -> None:
        # Card revoke stays on /widgets, refreshes list, clears target state
        WidgetState.prompt_card_revoke.fn(self.state, "w-list", "List Widget")
        self.assertTrue(self.state.action_from_list)
        self.assertEqual(self.state.action_target_id, "w-list")
        self.assertEqual(self.state.action_target_name, "List Widget")
        self.assertTrue(self.state.revoke_open)

        # Closing via Cancel / overlay clears card target state
        WidgetState.set_revoke_open.fn(self.state, False)
        self.assertFalse(self.state.revoke_open)
        self.assertFalse(self.state.action_from_list)
        self.assertEqual(self.state.action_target_id, "")
        self.assertEqual(self.state.action_target_name, "")

        # Detail dialog opener clears any stale list target state
        self.state.action_from_list = True
        self.state.action_target_id = "stale"
        self.state.action_target_name = "Stale"
        WidgetState.prompt_detail_revoke.fn(self.state)
        self.assertFalse(self.state.action_from_list)
        self.assertEqual(self.state.action_target_id, "")
        WidgetState.set_revoke_open.fn(self.state, False)

        # Execute card revoke
        WidgetState.prompt_card_revoke.fn(self.state, "w-list", "List Widget")
        mock_revoke = AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"id": "w-list", "revoked_at": "2026-12-31T00:00:00Z"}))
        mock_list = AsyncMock(return_value=ApiResult(ok=True, status_code=200, data=[]))
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "revoke_widget", mock_revoke),
            patch.object(RagBackendClient, "list_widgets", mock_list),
        ):
            events = [ev async for ev in WidgetState.revoke_current_widget.fn(self.state)]
        mock_revoke.assert_awaited_once_with("w-list")
        mock_list.assert_awaited_once()
        self.assertFalse(self.state.revoke_open)
        self.assertFalse(self.state.action_from_list)
        self.assertFalse(any("redirect" in _event_text(ev).lower() for ev in events))

        # Card delete clears matching selected_id and stays on /widgets
        self.state.selected_id = "w-list"
        self.state.preview_panel_open = True
        WidgetState.prompt_card_delete.fn(self.state, "w-list", "List Widget")
        mock_delete = AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"deleted": True}))
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "delete_widget", mock_delete),
            patch.object(RagBackendClient, "list_widgets", mock_list),
        ):
            events = [ev async for ev in WidgetState.confirm_delete_widget.fn(self.state)]
        mock_delete.assert_awaited_once_with("w-list", permanent=True)
        self.assertEqual(self.state.selected_id, "")
        self.assertFalse(self.state.preview_panel_open)
        self.assertFalse(self.state.delete_open)
        self.assertFalse(any("redirect" in _event_text(ev).lower() for ev in events))

        # Detail delete redirects back to /widgets
        self.state.selected_id = "w-detail"
        WidgetState.prompt_detail_delete.fn(self.state)
        self.assertFalse(self.state.action_from_list)
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "delete_widget", AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"deleted": True}))),
        ):
            events = [ev async for ev in WidgetState.confirm_delete_widget.fn(self.state)]
        self.assertEqual(self.state.selected_id, "")
        self.assertTrue(any("/widgets" in _event_text(ev) and "redirect" in _event_text(ev).lower() for ev in events))


class TestR5NonRegression(unittest.TestCase):
    def test_backend_clean_and_no_frontend_redesign_leak(self) -> None:
        res = subprocess.run(
            ["git", "status", "--short", "--", "backend/"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            self.assertEqual(res.stdout.strip(), "", f"Unexpected backend modifications:\n{res.stdout}")

        for path in BACKEND.rglob("*.py"):
            txt = path.read_text(encoding="utf-8")
            self.assertNotIn("qp-widget-studio", txt)
            self.assertNotIn("qp-input", txt)

    def test_protocol_and_storage_identifiers_intact(self) -> None:
        loader_js = (BACKEND / "static" / "widget" / "loader.js").read_text(encoding="utf-8")
        widget_js = (BACKEND / "static" / "widget" / "widget.js").read_text(encoding="utf-8")
        widget_state_py = (RAG_STUDIO / "widget_state.py").read_text(encoding="utf-8")
        rag_studio_py = (RAG_STUDIO / "rag_studio.py").read_text(encoding="utf-8")
        state_py = (RAG_STUDIO / "state.py").read_text(encoding="utf-8")

        self.assertIn("RagStudioWidget", loader_js)
        self.assertIn("rag-studio-loader", loader_js)
        self.assertIn("rag-studio-widget", loader_js)
        self.assertIn("rag_wgt_sess_", loader_js)

        self.assertIn("rag-studio-widget", widget_js)
        self.assertIn("rag-studio-preview", widget_js)
        self.assertIn("rag-studio-preview", widget_state_py)

        for key in ("rag_access_token", "rag_refresh_token", "rag_oauth_verifier", "rag_oauth_provider"):
            self.assertIn(key, rag_studio_py)
        for key in ("rag_last_auth_method", "rag_pref_answer_depth", "rag_pref_query_mode"):
            self.assertIn(key, state_py)


if __name__ == "__main__":
    unittest.main()
