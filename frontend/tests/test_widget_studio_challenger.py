r"""Gate 2 empirical challenger regression tests for Queriport Widget Studio redesign.

Run from frontend/:
    .\.venv\Scripts\python.exe -m unittest tests.test_widget_studio_challenger -v
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import reflex as rx

from rag_studio.api_client import ApiResult, RagBackendClient
from rag_studio.components.layout import app_shell
from rag_studio.pages.chat import chat_page
from rag_studio.pages.document_youtube import document_youtube_page
from rag_studio.pages.documents import documents_page
from rag_studio.pages.login import login_page
from rag_studio.pages.signup import signup_page
from rag_studio.pages.widgets import _widget_list_card, widget_detail_page, widget_new_page, widgets_list_page
from rag_studio.state import AppState
from rag_studio.widget_state import WidgetState, WidgetSummary

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
PAGES = FRONTEND / "rag_studio" / "pages"
CUSTOM_CSS = FRONTEND / "assets" / "custom.css"


def _walk_rendered_nodes(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            if isinstance(v, (dict, list)):
                yield from _walk_rendered_nodes(v)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_rendered_nodes(item)


def _find_rendered_by_name(rendered: dict, target_name: str):
    for node in _walk_rendered_nodes(rendered):
        if node.get("name") == target_name:
            yield node


class TestRenderedDomAndCssInvariants(unittest.TestCase):
    def test_rendered_pages_have_no_active_duplicate_ids(self) -> None:
        pages = {
            "widgets_list": widgets_list_page(),
            "widget_detail": widget_detail_page(),
            "widget_new": widget_new_page(),
            "login": login_page(),
            "signup": signup_page(),
            "documents": documents_page(),
            "document_youtube": document_youtube_page(),
            "shell_widget_detail": app_shell(rx.box(), active_nav="widget_detail", full_bleed=True),
        }
        for name, page in pages.items():
            with self.subTest(page=name):
                rendered = page.render()
                ids: list[str] = []
                for node in _walk_rendered_nodes(rendered):
                    for prop in node.get("props") or ():
                        if isinstance(prop, str):
                            m = re.search(r'"?id"?\s*[:=]\s*["\']([^"\']+)["\']', prop)
                            if m:
                                ids.append(m.group(1))
                dups = {i for i in ids if ids.count(i) > 1}
                self.assertEqual(dups, set(), f"Duplicate element IDs in {name}: {dups}")

        # chat_page mounts rag-send-btn in two mutually exclusive branches of rx.cond(has_messages, ...)
        chat_rendered = chat_page().render()
        chat_str = json.dumps(chat_rendered, default=str)
        self.assertIn("rag-send-btn", chat_str)

    def test_custom_css_balanced_braces_and_border_input_contrast(self) -> None:
        css = CUSTOM_CSS.read_text(encoding="utf-8")
        stripped = re.sub(r"/\*[\s\S]*?\*/", "", css)
        self.assertEqual(stripped.count("{"), stripped.count("}"), "Unbalanced braces in custom.css")

        # Verify border-defined inputs override Radix .rt-TextFieldRoot / .rt-TextAreaRoot / .rt-SelectTrigger
        for cls in (".qp-input.rt-TextFieldRoot", ".qp-textarea.rt-TextAreaRoot", ".qp-select-trigger.rt-SelectTrigger"):
            self.assertIn(cls, css)

    def test_mobile_preview_modal_auto_closes_on_desktop_resize(self) -> None:
        """Bug 1: CSS-only hiding of an open modal Dialog leaves Radix body/focus/aria-hidden locks active."""
        css = CUSTOM_CSS.read_text(encoding="utf-8")
        widgets_src = (PAGES / "widgets.py").read_text(encoding="utf-8")

        # If custom.css suppresses .qp-widget-preview-modal at >= 1024px, widgets.py must also close
        # preview_panel_open across the 1024px boundary so Radix Dialog unlocks body pointer-events & aria-hidden.
        if ".qp-widget-preview-modal" in css and "@media (min-width: 1024px)" in css:
            has_resize_sync = (
                "matchMedia" in widgets_src
                and "1024px" in widgets_src
                and (
                    "set_preview_panel_open" in widgets_src
                    or "close_preview_panel" in widgets_src
                    or "qp-widget-preview-close" in widgets_src
                )
            )
            self.assertTrue(
                has_resize_sync,
                "Open mobile preview modal is only hidden via CSS at >= 1024px without closing "
                "WidgetState.preview_panel_open on resize across 1024px, leaving Radix body pointer-events/aria-hidden locked.",
            )

    def test_mobile_preview_modal_restores_focus_on_close(self) -> None:
        """Bug 3: Mobile preview modal without Dialog.Trigger or on_close_auto_focus drops focus to body on close."""
        detail_rendered = widget_detail_page().render()
        modal_contents = [
            node
            for node in _find_rendered_by_name(detail_rendered, "RadixThemesDialog.Content")
            if any("qp-widget-preview-modal" in str(p) for p in (node.get("props") or ()))
        ]
        self.assertEqual(len(modal_contents), 1)
        modal_props = " ".join(str(p) for p in (modal_contents[0].get("props") or ()))
        has_trigger = any(_find_rendered_by_name(detail_rendered, "RadixThemesDialog.Trigger"))
        has_close_focus = "onCloseAutoFocus" in modal_props or "on_close_auto_focus" in modal_props
        self.assertTrue(
            has_trigger or has_close_focus,
            "Mobile preview modal lacks Dialog.Trigger and on_close_auto_focus; closing via Esc/button drops focus to body.",
        )

    def test_widget_card_edit_menu_item_is_keyboard_activatable(self) -> None:
        """Bug 2: Card 'Edit' DropdownMenu.Item wrapping rx.link without asChild or onClick ignores Enter/Space."""
        card_rendered = _widget_list_card(
            WidgetSummary(id="w1", public_id="pub_1", name="Test Bot")
        ).render()
        edit_items = [
            node
            for node in _find_rendered_by_name(card_rendered, "RadixThemesDropdownMenu.Item")
            if "Edit" in json.dumps(node, default=str)
        ]
        self.assertEqual(len(edit_items), 1, "Expected exactly one Edit DropdownMenu.Item on widget card")
        edit_item = edit_items[0]
        props_str = " ".join(str(p) for p in (edit_item.get("props") or ()))
        has_as_child = "asChild:true" in props_str or '"asChild": true' in props_str
        has_on_click = "onClick:" in props_str or "on_click" in props_str
        self.assertTrue(
            has_as_child or has_on_click,
            "Widget card 'Edit' DropdownMenu.Item wraps a Link without as_child=True or on_click redirect; "
            "Radix MenuItem Enter/Space calls event.currentTarget.click() on the menuitem div and does not navigate.",
        )


class TestWidgetStateChallengerProbes(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app_state = AppState(_reflex_internal_init=True)
        self.app_state._apply_session({"access_token": "tok", "refresh_token": "ref", "user": {"id": "u1"}})
        self.state = WidgetState(_reflex_internal_init=True)
        self.addCleanup(self.app_state._clear_session_and_workspace)

    async def test_on_widget_detail_load_query_tab_edge_cases(self) -> None:
        async def fake_load_sel(self_obj, wid):
            if False:
                yield None

        for raw_tab, expected in [
            ("embed", "embed"),
            ("  HISTORY ", "history"),
            ("invalid-tab", "appearance"),
            ("", "appearance"),
        ]:
            with self.subTest(raw_tab=raw_tab):
                st = WidgetState(_reflex_internal_init=True)
                mock_router = SimpleNamespace(
                    url=SimpleNamespace(path="/widgets/w-123", query_parameters={"tab": raw_tab})
                )
                with (
                    patch.object(WidgetState, "router", property(lambda self_obj: mock_router)),
                    patch.object(WidgetState, "_fetch_widgets_list", AsyncMock(return_value=(True, 200, "http://127.0.0.1:8000"))),
                    patch.object(WidgetState, "_call_authed", AsyncMock(return_value=(ApiResult(ok=True, status_code=200, data=[]), "http://127.0.0.1:8000"))),
                    patch.object(WidgetState, "_load_selected", fake_load_sel),
                ):
                    async for _ in WidgetState.on_widget_detail_load.fn(st):
                        pass
                self.assertEqual(st.active_tab, expected)

    async def test_copy_widget_embed_clears_busy_on_missing_snippet_and_exception(self) -> None:
        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(
                RagBackendClient,
                "get_widget",
                AsyncMock(return_value=ApiResult(ok=True, status_code=200, data={"integration": {}})),
            ),
        ):
            events = [ev async for ev in WidgetState.copy_widget_embed.fn(self.state, "w1")]
        self.assertEqual(self.state.busy_card_widget_id, "")
        self.assertIn("No embed script", self.state.error)
        self.assertTrue(events)

        with (
            patch.object(WidgetState, "get_state", AsyncMock(return_value=self.app_state)),
            patch.object(RagBackendClient, "get_widget", AsyncMock(side_effect=RuntimeError("network"))),
        ):
            with self.assertRaises(RuntimeError):
                async for _ in WidgetState.copy_widget_embed.fn(self.state, "w1"):
                    pass
        self.assertEqual(self.state.busy_card_widget_id, "")


if __name__ == "__main__":
    unittest.main()
