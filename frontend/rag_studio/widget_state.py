"""Dedicated Reflex state for the Embeddable RAG Chatbot Widget Studio (/widgets).

Accesses Supabase auth tokens strictly via `await self.get_state(AppState)` to avoid
duplicating session state across state classes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import colorsys
import json
import re
from urllib.parse import urlsplit

import reflex as rx

from rag_studio.api_client import ApiResult, RagBackendClient
from rag_studio.meta import sync_browser_meta, widget_meta
from rag_studio.state import AppState, DEFAULT_BACKEND_URL

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
_RGB_RE = re.compile(r"^(?:rgba?\s*\(\s*)?(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})(?:\s*[,/]\s*[\d.]+)?\s*\)?$", re.I)
_HSL_RE = re.compile(r"^(?:hsla?\s*\(\s*)?([\d.]+)(?:deg)?\s*[, ]\s*([\d.]+)%\s*[, ]\s*([\d.]+)%(?:\s*[,/]\s*[\d.]+)?\s*\)?$", re.I)

# Strict allowlists protecting Reflex WebSocket event handlers from arbitrary setattr/getattr.
_COLOR_FIELDS = frozenset({
    "launcher_bg_color",
    "launcher_icon_color",
    "primary_color",
    "secondary_color",
    "header_bg_color",
    "header_text_color",
    "user_message_bg_color",
    "user_message_text_color",
    "assistant_message_bg_color",
    "assistant_message_text_color",
    "chat_bg_color",
    "input_bg_color",
    "input_text_color",
    "input_border_color",
})
_EDITABLE_FIELDS = frozenset({
    "display_name",
    "subtitle",
    "avatar_url",
    "launcher_icon",
    "font_family",
    "theme",
    "welcome_message",
    "input_placeholder",
    "starters_text",
    "show_branding",
    "branding_text",
    "show_citations",
    "show_images",
    "show_message_actions",
    "position",
    "mobile_fullscreen",
    "default_expanded",
    "default_open",
    "auto_open_enabled",
    "show_welcome_message",
    "persistence",
    "show_launcher",
    "enable_streaming",
    "allow_localhost_dev",
})
_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "border_radius": (0, 28),
    "offset_x": (0, 200),
    "offset_y": (0, 200),
    "launcher_size": (44, 80),
    "window_width": (300, 560),
    "window_height": (380, 820),
    "z_index": (100, 2147483600),
    "auto_open_delay_sec": (1, 120),
    "rate_limit_rpm": (1, 300),
    "retrieval_k": (1, 12),
}


def _parse_color_to_hex(raw: str) -> str | None:
    s = (raw or "").strip()
    m_hex = _HEX_RE.match(s)
    if m_hex:
        h = m_hex.group(1).lower()
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        return f"#{h}"
    m_rgb = _RGB_RE.match(s)
    if m_rgb:
        r, g, b = (int(m_rgb.group(i)) for i in (1, 2, 3))
        if all(0 <= c <= 255 for c in (r, g, b)):
            return f"#{r:02x}{g:02x}{b:02x}"
    m_hsl = _HSL_RE.match(s)
    if m_hsl:
        h = (float(m_hsl.group(1)) % 360.0) / 360.0
        sat = max(0.0, min(100.0, float(m_hsl.group(2)))) / 100.0
        lig = max(0.0, min(100.0, float(m_hsl.group(3)))) / 100.0
        r, g, b = colorsys.hls_to_rgb(h, lig, sat)
        return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"
    return None


def _format_hex_as(hex_val: str, fmt: str) -> str:
    parsed = _parse_color_to_hex(hex_val) or "#243e36"
    r, g, b = int(parsed[1:3], 16), int(parsed[3:5], 16), int(parsed[5:7], 16)
    if fmt == "rgb":
        return f"rgb({r}, {g}, {b})"
    if fmt == "hsl":
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        return f"hsl({round(h * 360)}, {round(s * 100)}%, {round(l * 100)}%)"
    return parsed

FONT_STACKS: dict[str, str] = {
    "space_grotesk": '"Space Grotesk", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "system": 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "inter": '"Inter", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "plus_jakarta_sans": '"Plus Jakarta Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "dm_sans": '"DM Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "roboto": '"Roboto", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "georgia": 'Georgia, "Times New Roman", serif',
    "mono": 'ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace',
}


@dataclass
class WidgetSummary:
    id: str = ""
    public_id: str = ""
    name: str = ""
    description: str = ""
    display_name: str = ""
    status: str = "draft"
    is_enabled: bool = True
    is_revoked: bool = False
    published_version: int = 0
    document_count: int = 0
    origin_count: int = 0
    active_session_count: int = 0
    primary_color: str = "#243e36"
    launcher_icon: str = "turn"
    launcher_bg_color: str = "#243e36"
    launcher_icon_color: str = "#f4f3e8"
    updated_at: str = ""


@dataclass
class WidgetGroup:
    label: str = ""
    widgets: list[WidgetSummary] = field(default_factory=list)


@dataclass
class WidgetOriginItem:
    id: str = ""
    origin_pattern: str = ""
    match_type: str = "exact"
    is_dev: bool = False
    is_enabled: bool = True
    label: str = ""


@dataclass
class WidgetVersionItem:
    id: str = ""
    version: int = 0
    published_at: str = ""


@dataclass
class WidgetDocOption:
    id: str = ""
    name: str = ""
    source_type: str = "file"
    state: str = "ready"
    chunk_count: int = 0
    classification: str = "L1_INTERNAL"
    public_approved: bool = False
    selected: bool = False


def _fmt_ts(raw: object) -> str:
    if not raw:
        return "—"
    return str(raw).replace("T", " ").replace("Z", " UTC")[:19]


def _extract_origin(url: str) -> str:
    try:
        p = urlsplit((url or "").strip())
        if p.scheme in {"http", "https"} and p.netloc:
            return f"{p.scheme}://{p.netloc}"
    except Exception:
        pass
    return ""


_SECTION_META: dict[str, tuple[str, str]] = {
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


class WidgetState(rx.State):
    widgets: list[WidgetSummary] = []
    # Granular per-action loading flags
    loading: bool = False
    refreshing: bool = False
    creating: bool = False
    saving: bool = False
    publishing: bool = False
    deleting: bool = False
    revoking: bool = False
    toggling_enabled: bool = False
    adding_origin: bool = False
    busy_origin_id: str = ""
    busy_doc_id: str = ""
    bulk_classifying: bool = False
    rolling_back_version: int = 0
    error: str = ""
    notice: str = ""

    # Create page fields (/widgets/new)
    new_widget_name: str = ""
    new_widget_desc: str = ""
    new_allow_localhost_dev: bool = False
    new_selected_doc_ids: list[str] = []
    new_available_docs: list[WidgetDocOption] = []

    # Selected widget metadata
    selected_id: str = ""
    public_id: str = ""
    widget_name: str = ""
    widget_desc: str = ""
    system_instructions: str = ""
    status: str = "draft"
    is_enabled: bool = True
    is_revoked: bool = False
    published_version: int = 0
    published_at: str = "—"
    has_unpublished_changes: bool = False
    retrieval_k: int = 4
    allow_localhost_dev: bool = False
    rate_limit_rpm: int = 30

    # Dashboard tab & collapsible right-side preview panel (closed by default)
    active_tab: str = "appearance"
    embed_lang: str = "html"  # html | react | next
    preview_panel_open: bool = False
    preview_mode: str = "desktop"  # desktop | laptop | tablet | mobile
    preview_open: bool = True
    preview_iframe_url: str = ""

    # Smart color picker popover state
    color_format: str = "hex"  # hex | rgb | hsl
    active_color_field: str = ""
    manual_color_text: str = ""

    # Sidebar quick-access list of widgets & display options
    sidebar_widgets: list[WidgetSummary] = []
    sidebar_widgets_loading: bool = False
    sidebar_widgets_loaded: bool = False
    opening_widget_id: str = ""
    sidebar_widgets_group_by: str = "none"          # "none" | "status" | "availability" | "icon"
    sidebar_widgets_sort_by: str = "updated_desc"   # "updated_desc" | "updated_asc" | "name_asc" | "name_desc" | "status"
    sidebar_widgets_filter: str = "all"             # "all" | "published" | "draft" | "active" | "paused"
    sidebar_search: str = ""

    # Appearance draft config
    display_name: str = "Assistant"
    subtitle: str = "Ask anything about our docs"
    avatar_url: str = ""
    launcher_icon: str = "turn"
    launcher_bg_color: str = "#243e36"
    launcher_icon_color: str = "#f4f3e8"
    primary_color: str = "#243e36"
    secondary_color: str = "#36584b"
    header_bg_color: str = "#243e36"
    header_text_color: str = "#f4f3e8"
    user_message_bg_color: str = "#e3f2e5"
    user_message_text_color: str = "#243e36"
    assistant_message_bg_color: str = "#e8eee7"
    assistant_message_text_color: str = "#243e36"
    chat_bg_color: str = "#f4f3e8"
    input_bg_color: str = "#ffffff"
    input_text_color: str = "#243e36"
    input_border_color: str = "#78897e"
    border_radius: int = 16
    font_family: str = "space_grotesk"
    theme: str = "light"
    welcome_message: str = "Hi! Ask me a question and I will answer using our knowledge base."
    input_placeholder: str = "Ask a question…"
    starters_text: str = ""
    show_branding: bool = True
    branding_text: str = "Powered by Queriport"
    show_citations: bool = True
    show_images: bool = True
    show_message_actions: bool = True

    # Layout draft config
    position: str = "bottom-right"
    offset_x: int = 20
    offset_y: int = 20
    launcher_size: int = 58
    window_width: int = 390
    window_height: int = 600
    z_index: int = 2147483000
    mobile_fullscreen: bool = True
    default_expanded: bool = False

    # Behavior draft config
    default_open: bool = False
    auto_open_enabled: bool = False
    auto_open_delay_sec: int = 5
    show_welcome_message: bool = True
    persistence: str = "memory"
    show_launcher: bool = True
    enable_streaming: bool = True

    # Knowledge base association
    available_docs: list[WidgetDocOption] = []
    selected_doc_ids: list[str] = []

    # Allowed origins
    origins: list[WidgetOriginItem] = []
    new_origin_input: str = ""
    new_origin_label: str = ""

    # Versions & rollback
    versions: list[WidgetVersionItem] = []

    # Integration snippets
    script_snippet: str = ""
    react_snippet: str = ""
    nextjs_snippet: str = ""
    loader_url: str = ""
    frame_url: str = ""
    csp_frame_ancestors: str = "'none'"

    # Analytics
    stat_total_sessions: int = 0
    stat_active_sessions: int = 0
    stat_conversations: int = 0
    stat_visitor_messages: int = 0
    stat_assistant_messages: int = 0

    # Confirmation dialogs & /widgets card quick-action state
    delete_open: bool = False
    revoke_open: bool = False
    busy_card_widget_id: str = ""
    action_target_id: str = ""
    action_target_name: str = ""
    action_from_list: bool = False

    # ------------------------------------------------------------------
    # Auth helper delegating strictly to AppState
    # ------------------------------------------------------------------
    async def _call_authed(self, fn) -> tuple[ApiResult, str]:
        app_state = await self.get_state(AppState)
        if not await app_state._ensure_authenticated():
            return ApiResult(ok=False, status_code=401, error="Sign in required"), DEFAULT_BACKEND_URL
        res = await fn(app_state._client())
        app_state._record_rate_limit(res)
        if res.status_code == 401 and await app_state._try_refresh_tokens():
            res = await fn(app_state._client())
            app_state._record_rate_limit(res)
        return res, DEFAULT_BACKEND_URL

    def _build_draft_config(self) -> dict:
        starters = [s.strip()[:120] for s in self.starters_text.splitlines() if s.strip()][:6]
        return {
            "appearance": {
                "display_name": (self.display_name or "Assistant").strip()[:60] or "Assistant",
                "subtitle": self.subtitle.strip()[:90],
                "avatar_url": self.avatar_url.strip()[:500],
                "logo_url": "",
                "launcher_icon": self.launcher_icon,
                "launcher_bg_color": self.launcher_bg_color,
                "launcher_icon_color": self.launcher_icon_color,
                "primary_color": self.primary_color,
                "secondary_color": self.secondary_color,
                "header_bg_color": self.header_bg_color,
                "header_text_color": self.header_text_color,
                "user_message_bg_color": self.user_message_bg_color,
                "user_message_text_color": self.user_message_text_color,
                "assistant_message_bg_color": self.assistant_message_bg_color,
                "assistant_message_text_color": self.assistant_message_text_color,
                "chat_bg_color": self.chat_bg_color,
                "input_bg_color": self.input_bg_color,
                "input_text_color": self.input_text_color,
                "input_border_color": self.input_border_color,
                "border_radius": int(self.border_radius),
                "font_family": self.font_family,
                "theme": self.theme,
                "welcome_message": self.welcome_message.strip()[:500],
                "input_placeholder": self.input_placeholder.strip()[:120],
                "suggested_starters": starters,
                "show_branding": bool(self.show_branding),
                "branding_text": self.branding_text.strip()[:60],
                "show_citations": bool(self.show_citations),
                "show_images": bool(self.show_images),
                "show_message_actions": bool(self.show_message_actions),
            },
            "layout": {
                "position": self.position,
                "offset_x": int(self.offset_x),
                "offset_y": int(self.offset_y),
                "launcher_size": int(self.launcher_size),
                "window_width": int(self.window_width),
                "window_height": int(self.window_height),
                "z_index": int(self.z_index),
                "mobile_fullscreen": bool(self.mobile_fullscreen),
                "default_expanded": bool(self.default_expanded),
            },
            "behavior": {
                "default_open": bool(self.default_open),
                "auto_open_enabled": bool(self.auto_open_enabled),
                "auto_open_delay_sec": int(self.auto_open_delay_sec),
                "show_welcome_message": bool(self.show_welcome_message),
                "persistence": self.persistence,
                "show_launcher": bool(self.show_launcher),
                "enable_streaming": bool(self.enable_streaming),
                "enable_sound": False,
            },
        }

    def _preview_sync_script(self):
        target_origin = _extract_origin(self.preview_iframe_url)
        if not target_origin:
            return None
        cfg = self._build_draft_config()
        cfg["appearance"]["font_stack"] = FONT_STACKS.get(self.font_family, FONT_STACKS["system"])
        msg = {
            "source": "rag-studio-preview",
            "type": "config",
            "isOpen": bool(self.preview_open),
            "config": cfg,
        }
        # Escape `<` so serialized JSON can never break out of a script context.
        payload_js = json.dumps(msg).replace("<", "\\u003c")
        origin_js = json.dumps(target_origin).replace("<", "\\u003c")
        script = (
            "(function(){var frames=document.querySelectorAll('#rag-widget-preview-frame, .qp-widget-preview-frame');"
            "if(!frames||!frames.length)return;"
            "frames.forEach(function(f){"
            f"var send=function(){{if(f.contentWindow){{f.contentWindow.postMessage({payload_js},{origin_js});}}}};"
            "f.onload=send;clearTimeout(f.previewTimer);f.previewTimer=setTimeout(send,80);"
            "});})();"
        )
        return rx.call_script(script)

    def _apply_widget_detail(self, data: dict) -> None:
        self.selected_id = str(data.get("id") or "")
        self.public_id = str(data.get("public_id") or "")
        self.widget_name = str(data.get("name") or "")
        self.widget_desc = str(data.get("description") or "")
        self.system_instructions = str(data.get("system_instructions") or "")
        self.status = str(data.get("status") or "draft")
        self.is_enabled = bool(data.get("is_enabled", True))
        self.is_revoked = bool(data.get("revoked_at"))
        self.published_version = int(data.get("published_version") or 0)
        self.published_at = _fmt_ts(data.get("published_at"))
        self.has_unpublished_changes = bool(data.get("has_unpublished_changes", False))
        self.retrieval_k = int(data.get("retrieval_k") or 4)
        self.allow_localhost_dev = bool(data.get("allow_localhost_dev", False))
        self.rate_limit_rpm = int(data.get("rate_limit_rpm") or 30)

        draft = data.get("draft_config") or {}
        app = draft.get("appearance") or {}
        lay = draft.get("layout") or {}
        beh = draft.get("behavior") or {}

        self.display_name = str(app.get("display_name") or "Assistant")
        self.subtitle = str(app.get("subtitle") or "")
        self.avatar_url = str(app.get("avatar_url") or "")
        self.launcher_icon = str(app.get("launcher_icon") or "turn")
        self.launcher_bg_color = str(app.get("launcher_bg_color") or "#243e36")
        self.launcher_icon_color = str(app.get("launcher_icon_color") or "#f4f3e8")
        self.primary_color = str(app.get("primary_color") or "#243e36")
        self.secondary_color = str(app.get("secondary_color") or "#36584b")
        self.header_bg_color = str(app.get("header_bg_color") or "#243e36")
        self.header_text_color = str(app.get("header_text_color") or "#f4f3e8")
        self.user_message_bg_color = str(app.get("user_message_bg_color") or "#e3f2e5")
        self.user_message_text_color = str(app.get("user_message_text_color") or "#243e36")
        self.assistant_message_bg_color = str(app.get("assistant_message_bg_color") or "#e8eee7")
        self.assistant_message_text_color = str(app.get("assistant_message_text_color") or "#243e36")
        self.chat_bg_color = str(app.get("chat_bg_color") or "#f4f3e8")
        self.input_bg_color = str(app.get("input_bg_color") or "#ffffff")
        self.input_text_color = str(app.get("input_text_color") or "#243e36")
        self.input_border_color = str(app.get("input_border_color") or "#78897e")
        self.border_radius = int(app.get("border_radius") if app.get("border_radius") is not None else 16)
        self.font_family = str(app.get("font_family") or "space_grotesk")
        self.theme = str(app.get("theme") or "light")
        self.welcome_message = str(app.get("welcome_message") or "")
        self.input_placeholder = str(app.get("input_placeholder") or "Ask a question…")
        self.starters_text = "\n".join(app.get("suggested_starters") or [])
        self.show_branding = bool(app.get("show_branding", True))
        self.branding_text = str(app.get("branding_text") or "Powered by Queriport")
        self.show_citations = bool(app.get("show_citations", True))
        self.show_images = bool(app.get("show_images", True))
        self.show_message_actions = bool(app.get("show_message_actions", True))

        self.position = str(lay.get("position") or "bottom-right")
        self.offset_x = int(lay.get("offset_x") if lay.get("offset_x") is not None else 20)
        self.offset_y = int(lay.get("offset_y") if lay.get("offset_y") is not None else 20)
        self.launcher_size = int(lay.get("launcher_size") or 58)
        self.window_width = int(lay.get("window_width") or 390)
        self.window_height = int(lay.get("window_height") or 600)
        self.z_index = int(lay.get("z_index") or 2147483000)
        self.mobile_fullscreen = bool(lay.get("mobile_fullscreen", True))
        self.default_expanded = bool(lay.get("default_expanded", False))

        self.default_open = bool(beh.get("default_open", False))
        self.auto_open_enabled = bool(beh.get("auto_open_enabled", False))
        self.auto_open_delay_sec = int(beh.get("auto_open_delay_sec") or 5)
        self.show_welcome_message = bool(beh.get("show_welcome_message", True))
        self.persistence = str(beh.get("persistence") or "local")
        self.show_launcher = bool(beh.get("show_launcher", True))
        self.enable_streaming = bool(beh.get("enable_streaming", True))

        self.selected_doc_ids = [str(d) for d in (data.get("document_ids") or [])]
        self._sync_doc_checkboxes()

        self.origins = [
            WidgetOriginItem(
                id=str(o.get("id") or ""),
                origin_pattern=str(o.get("origin_pattern") or ""),
                match_type=str(o.get("match_type") or "exact"),
                is_dev=bool(o.get("is_dev", False)),
                is_enabled=bool(o.get("is_enabled", True)),
                label=str(o.get("label") or ""),
            )
            for o in (data.get("origins") or [])
        ]

        integ = data.get("integration") or {}
        self.script_snippet = str(integ.get("script_snippet") or "")
        self.react_snippet = str(integ.get("react_snippet") or "")
        self.nextjs_snippet = str(integ.get("nextjs_snippet") or "")
        self.loader_url = str(integ.get("loader_url") or "")
        self.frame_url = str(integ.get("frame_url") or "")
        self.preview_iframe_url = str(integ.get("preview_url") or self.preview_iframe_url)
        csp = integ.get("csp_recommendations") or {}
        self.csp_frame_ancestors = str(csp.get("frame_ancestors") or "'none'")

    def _sync_doc_checkboxes(self) -> None:
        sel = set(self.selected_doc_ids)
        self.available_docs = [
            WidgetDocOption(
                id=d.id,
                name=d.name,
                source_type=d.source_type,
                state=d.state,
                chunk_count=d.chunk_count,
                classification=d.classification,
                public_approved=d.public_approved,
                selected=d.id in sel,
            )
            for d in self.available_docs
        ]

    # ------------------------------------------------------------------
    # Lifecycle & Loading
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Route Handlers: /widgets, /widgets/new, /widgets/[widget_id]
    # ------------------------------------------------------------------
    async def _fetch_widgets_list(self) -> tuple[bool, int, str]:
        res, backend_url = await self._call_authed(lambda c: c.list_widgets())
        if res.status_code == 401:
            return False, 401, backend_url
        if not res.ok:
            self.error = res.error or "Could not load widgets."
            return False, res.status_code, backend_url
        rows = res.data if isinstance(res.data, list) else []
        self.widgets = [
            WidgetSummary(
                id=str(r.get("id") or ""),
                public_id=str(r.get("public_id") or ""),
                name=str(r.get("name") or ""),
                description=str(r.get("description") or ""),
                display_name=str(r.get("display_name") or r.get("name") or ""),
                status=str(r.get("status") or "draft"),
                is_enabled=bool(r.get("is_enabled", True)),
                is_revoked=bool(r.get("revoked_at")),
                published_version=int(r.get("published_version") or 0),
                document_count=int(r.get("document_count") or 0),
                origin_count=int(r.get("origin_count") or 0),
                active_session_count=int(r.get("active_session_count") or 0),
                primary_color=str(r.get("primary_color") or "#243e36"),
                launcher_icon=str(r.get("launcher_icon") or "turn"),
                launcher_bg_color=str(r.get("launcher_bg_color") or r.get("primary_color") or "#243e36"),
                launcher_icon_color=str(r.get("launcher_icon_color") or "#f4f3e8"),
                updated_at=_fmt_ts(r.get("updated_at")),
            )
            for r in rows
        ]
        self.sidebar_widgets = list(self.widgets[:12])
        self.sidebar_widgets_loaded = True
        self.sidebar_widgets_loading = False
        return True, 200, backend_url

    @rx.event
    async def on_widgets_list_load(self):
        self.loading = True
        self.error = ""
        self.preview_panel_open = False
        self.action_from_list = False
        self.action_target_id = ""
        self.action_target_name = ""
        self.revoke_open = False
        self.delete_open = False
        yield sync_browser_meta(
            "Embed Widgets · Queriport",
            "Create, customize, publish, and manage embeddable Queriport AI chatbot widgets for your websites.",
        )
        yield
        ok, status, _ = await self._fetch_widgets_list()
        self.loading = False
        if status == 401:
            app_state = await self.get_state(AppState)
            app_state._clear_session_and_workspace()
            yield rx.redirect("/login")

    @rx.event
    async def on_widget_new_load(self):
        self.loading = True
        self.error = ""
        self.new_widget_name = ""
        self.new_widget_desc = ""
        self.new_allow_localhost_dev = False
        self.new_selected_doc_ids = []
        yield sync_browser_meta(
            "New Embed Widget · Queriport",
            "Configure a new embeddable chatbot widget with custom branding, allowed origins, and knowledge sources.",
        )
        yield
        docs_res, _ = await self._call_authed(lambda c: c.list_documents(limit=100))
        if docs_res.status_code == 401:
            self.loading = False
            yield rx.redirect("/login")
            return
        if docs_res.ok and isinstance(docs_res.data, list):
            # F01: Never preselect documents automatically for public widgets.
            self.new_selected_doc_ids = []
            self.new_available_docs = [
                WidgetDocOption(
                    id=str(d.get("id") or ""),
                    name=str(d.get("name") or "Untitled"),
                    source_type=str(d.get("source_type") or "file"),
                    state=str(d.get("state") or "pending"),
                    chunk_count=int(d.get("chunk_count") or 0),
                    classification=str(d.get("classification") or "L1_INTERNAL"),
                    public_approved=bool(d.get("public_approved")),
                    selected=False,
                )
                for d in docs_res.data
            ]
        else:
            self.new_available_docs = []
        self.loading = False

    @rx.event
    async def on_widget_detail_load(self):
        allowed_tabs = {"appearance", "layout", "behavior", "knowledge", "origins", "embed", "history"}
        q_tab = str((self.router.url.query_parameters or {}).get("tab") or "").strip().lower()
        self.active_tab = q_tab if q_tab in allowed_tabs else "appearance"
        target_id = self._extract_route_widget_id()
        if not target_id:
            yield rx.redirect("/widgets")
            return
        self.loading = True
        self.error = ""
        self.preview_panel_open = False
        self.action_from_list = False
        self.action_target_id = ""
        self.action_target_name = ""
        self.revoke_open = False
        self.delete_open = False
        self.selected_id = target_id
        yield
        _, status, backend_url = await self._fetch_widgets_list()
        if status == 401:
            self.loading = False
            yield rx.redirect("/login")
            return
        self.preview_iframe_url = f"{backend_url.rstrip('/')}/widget/v1/preview"
        docs_res, _ = await self._call_authed(lambda c: c.list_documents(limit=100))
        if docs_res.ok and isinstance(docs_res.data, list):
            self.available_docs = [
                WidgetDocOption(
                    id=str(d.get("id") or ""),
                    name=str(d.get("name") or "Untitled"),
                    source_type=str(d.get("source_type") or "file"),
                    state=str(d.get("state") or "pending"),
                    chunk_count=int(d.get("chunk_count") or 0),
                    classification=str(d.get("classification") or "L1_INTERNAL"),
                    public_approved=bool(d.get("public_approved")),
                    selected=False,
                )
                for d in docs_res.data
            ]
        async for ev in self._load_selected(target_id):
            yield ev
        w_title, w_desc = widget_meta(self.widget_name, self.widget_desc)
        yield sync_browser_meta(w_title, w_desc)
        self.loading = False
        self.opening_widget_id = ""

    async def _load_selected(self, widget_id: str):
        res, _ = await self._call_authed(lambda c: c.get_widget(widget_id))
        if not res.ok or not isinstance(res.data, dict):
            self.error = res.error or "Could not load widget details."
            return
        self._apply_widget_detail(res.data)

        ver_res, _ = await self._call_authed(lambda c: c.list_widget_versions(widget_id))
        if ver_res.ok and isinstance(ver_res.data, list):
            self.versions = [
                WidgetVersionItem(
                    id=str(v.get("id") or ""),
                    version=int(v.get("version") or 0),
                    published_at=_fmt_ts(v.get("published_at")),
                )
                for v in ver_res.data
            ]
        else:
            self.versions = []

        stat_res, _ = await self._call_authed(lambda c: c.get_widget_analytics(widget_id))
        if stat_res.ok and isinstance(stat_res.data, dict):
            self.stat_total_sessions = int(stat_res.data.get("total_sessions") or 0)
            self.stat_active_sessions = int(stat_res.data.get("active_sessions") or 0)
            self.stat_conversations = int(stat_res.data.get("total_conversations") or 0)
            self.stat_visitor_messages = int(stat_res.data.get("visitor_messages") or 0)
            self.stat_assistant_messages = int(stat_res.data.get("assistant_messages") or 0)

        ev = self._preview_sync_script()
        if ev is not None:
            yield ev

    @rx.event
    async def on_widgets_load(self):
        async for ev in self.on_widgets_list_load():
            yield ev

    @rx.event
    async def refresh_list_and_selected(self):
        self.refreshing = True
        try:
            async for ev in self.on_widgets_list_load():
                yield ev
        finally:
            self.refreshing = False

    @rx.event
    async def refresh_detail(self):
        if not self.selected_id:
            return
        self.refreshing = True
        try:
            async for ev in self._load_selected(self.selected_id):
                yield ev
        finally:
            self.refreshing = False

    @rx.event
    async def create_new_widget(self):
        name = self.new_widget_name.strip()
        if not name:
            yield rx.toast.error("Please enter a widget name.")
            return
        self.creating = True
        self.error = ""
        try:
            res, _ = await self._call_authed(
                lambda c: c.create_widget({
                    "name": name,
                    "description": self.new_widget_desc.strip(),
                    "document_ids": list(self.new_selected_doc_ids),
                    "allow_localhost_dev": bool(self.new_allow_localhost_dev),
                })
            )
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or "Failed to create widget."
                return
            new_id = str(res.data.get("id") or "")
            self.selected_id = new_id
            yield rx.toast.success(f"Created widget '{name}'")
            yield rx.redirect(f"/widgets/{new_id}?tab=appearance")
        finally:
            self.creating = False

    @rx.var
    def embed_active_code(self) -> str:
        if self.embed_lang == "react":
            return self.react_snippet
        if self.embed_lang == "next":
            return self.nextjs_snippet
        return self.script_snippet

    @rx.var
    def embed_active_filename(self) -> str:
        if self.embed_lang == "react":
            return "RagChatWidget.tsx"
        if self.embed_lang == "next":
            return "app/layout.tsx"
        return "index.html"

    @rx.var
    def active_section_title(self) -> str:
        return _SECTION_META.get(self.active_tab, _SECTION_META["appearance"])[0]

    @rx.var
    def active_section_subtitle(self) -> str:
        return _SECTION_META.get(self.active_tab, _SECTION_META["appearance"])[1]

    @rx.var
    def dialog_widget_name(self) -> str:
        return self.action_target_name or self.widget_name or "this widget"

    @rx.var
    def active_color_formatted(self) -> str:
        fname = self.active_color_field if self.active_color_field in _COLOR_FIELDS else "primary_color"
        val = getattr(self, fname, "#243e36")
        return _format_hex_as(str(val), self.color_format)

    @rx.event
    def set_embed_lang(self, lang: str | list[str]):
        val = lang[0] if isinstance(lang, list) else lang
        if val in {"html", "react", "next"}:
            self.embed_lang = val

    @rx.event
    def open_color_picker(self, field_name: str):
        if field_name not in _COLOR_FIELDS:
            return
        self.active_color_field = field_name
        val = str(getattr(self, field_name, "#243e36"))
        self.manual_color_text = _format_hex_as(val, self.color_format)

    @rx.event
    def set_color_format(self, fmt: str | list[str]):
        val = fmt[0] if isinstance(fmt, list) else fmt
        if val in {"hex", "rgb", "hsl"}:
            self.color_format = val
            if self.active_color_field in _COLOR_FIELDS:
                cur = str(getattr(self, self.active_color_field, "#243e36"))
                self.manual_color_text = _format_hex_as(cur, val)

    @rx.event
    def set_manual_color_text(self, val: str):
        self.manual_color_text = val

    @rx.event
    def apply_manual_color(self, field_name: str):
        if field_name not in _COLOR_FIELDS:
            return None
        parsed = _parse_color_to_hex(self.manual_color_text)
        if not parsed:
            return rx.toast.error("Enter a valid HEX (#243e36), RGB (rgb(36, 62, 54)), or HSL (hsl(162, 27%, 19%)) color.")
        setattr(self, field_name, parsed)
        self.manual_color_text = _format_hex_as(parsed, self.color_format)
        self.has_unpublished_changes = True
        return self._preview_sync_script()

    @rx.event
    def pick_color_value(self, field_name: str, hex_val: str):
        if field_name not in _COLOR_FIELDS:
            return None
        parsed = _parse_color_to_hex(hex_val)
        if not parsed:
            return None
        setattr(self, field_name, parsed)
        self.active_color_field = field_name
        self.manual_color_text = _format_hex_as(parsed, self.color_format)
        self.has_unpublished_changes = True
        return self._preview_sync_script()

    @rx.event
    async def load_sidebar_widgets(self):
        if not self.sidebar_widgets_loaded:
            self.sidebar_widgets_loading = True
            yield
        app_state = await self.get_state(AppState)
        if not await app_state._ensure_authenticated():
            self.sidebar_widgets = []
            self.sidebar_widgets_loading = False
            self.sidebar_widgets_loaded = False
            return
        try:
            res, _ = await self._call_authed(lambda c: c.list_widgets())
            if not res.ok or not isinstance(res.data, list):
                return
            self.sidebar_widgets = [
                WidgetSummary(
                    id=str(r.get("id") or ""),
                    public_id=str(r.get("public_id") or ""),
                    name=str(r.get("name") or ""),
                    display_name=str(r.get("display_name") or r.get("name") or ""),
                    status=str(r.get("status") or "draft"),
                    is_enabled=bool(r.get("is_enabled", True)),
                    is_revoked=bool(r.get("revoked_at")),
                    published_version=int(r.get("published_version") or 0),
                    primary_color=str(r.get("primary_color") or "#243e36"),
                    launcher_icon=str(r.get("launcher_icon") or "turn"),
                    launcher_bg_color=str(r.get("launcher_bg_color") or r.get("primary_color") or "#243e36"),
                    launcher_icon_color=str(r.get("launcher_icon_color") or "#f4f3e8"),
                    updated_at=str(r.get("updated_at") or ""),
                )
                for r in res.data[:12]
            ]
        finally:
            self.sidebar_widgets_loaded = True
            self.sidebar_widgets_loading = False

    def _filtered_sorted_sidebar_widgets(self) -> list[WidgetSummary]:
        q = self.sidebar_search.strip().lower()
        items = list(self.sidebar_widgets)
        if q:
            items = [
                w for w in items
                if q in w.name.lower() or q in w.display_name.lower()
            ]
        flt = self.sidebar_widgets_filter
        if flt == "published":
            items = [w for w in items if w.status == "published"]
        elif flt == "draft":
            items = [w for w in items if w.status != "published"]
        elif flt == "active":
            items = [w for w in items if w.is_enabled]
        elif flt == "paused":
            items = [w for w in items if not w.is_enabled]

        sort_by = self.sidebar_widgets_sort_by
        if sort_by == "name_asc":
            items.sort(key=lambda w: w.name.lower())
        elif sort_by == "name_desc":
            items.sort(key=lambda w: w.name.lower(), reverse=True)
        elif sort_by == "updated_asc":
            items.sort(key=lambda w: w.updated_at or "")
        elif sort_by == "status":
            items.sort(key=lambda w: (0 if w.status == "published" else 1, w.name.lower()))
        else:
            items.sort(key=lambda w: w.updated_at or "", reverse=True)
        return items

    @rx.var
    def visible_sidebar_widgets(self) -> list[WidgetSummary]:
        return self._filtered_sorted_sidebar_widgets()

    @rx.var
    def sidebar_widget_groups(self) -> list[WidgetGroup]:
        items = self._filtered_sorted_sidebar_widgets()
        mode = self.sidebar_widgets_group_by
        if mode == "status":
            buckets = [
                ("Published", [w for w in items if w.status == "published"]),
                ("Draft", [w for w in items if w.status != "published"]),
            ]
        elif mode == "availability":
            buckets = [
                ("Active", [w for w in items if w.is_enabled]),
                ("Paused", [w for w in items if not w.is_enabled]),
            ]
        elif mode == "icon":
            labels = {
                "message": "Message Bubble",
                "turn": "Queriport TURN",
                "sparkles": "Sparkles",
                "bot": "Bot",
                "help": "Help Circle",
                "book": "Book",
            }
            seen: dict[str, list[WidgetSummary]] = {}
            for w in items:
                key = labels.get(w.launcher_icon, "Message Bubble")
                seen.setdefault(key, []).append(w)
            buckets = list(seen.items())
        else:
            return []
        return [WidgetGroup(label=label, widgets=grp) for label, grp in buckets if grp]

    @rx.var
    def sidebar_widgets_group_label(self) -> str:
        return {
            "none": "None",
            "status": "Status",
            "availability": "Availability",
            "icon": "Icon",
        }.get(self.sidebar_widgets_group_by, "None")

    @rx.var
    def sidebar_widgets_sort_label(self) -> str:
        return {
            "updated_desc": "Newest",
            "updated_asc": "Oldest",
            "name_asc": "A–Z",
            "name_desc": "Z–A",
            "status": "Status",
        }.get(self.sidebar_widgets_sort_by, "Newest")

    @rx.var
    def sidebar_widgets_filter_label(self) -> str:
        return {
            "all": "All",
            "published": "Published",
            "draft": "Draft",
            "active": "Active",
            "paused": "Paused",
        }.get(self.sidebar_widgets_filter, "All")

    @rx.event
    def set_sidebar_widgets_group_by(self, val: str):
        self.sidebar_widgets_group_by = val if val in {"none", "status", "availability", "icon"} else "none"

    @rx.event
    def set_sidebar_widgets_sort_by(self, val: str):
        self.sidebar_widgets_sort_by = val if val in {"updated_desc", "updated_asc", "name_asc", "name_desc", "status"} else "updated_desc"

    @rx.event
    def set_sidebar_widgets_filter(self, val: str):
        self.sidebar_widgets_filter = val if val in {"all", "published", "draft", "active", "paused"} else "all"

    @rx.event
    def set_sidebar_search(self, val: str):
        self.sidebar_search = val

    @rx.event
    async def open_widget_from_sidebar(self, widget_id: str):
        app_state = await self.get_state(AppState)
        app_state.mobile_nav_open = False
        self.opening_widget_id = widget_id
        self.selected_id = widget_id
        self.preview_panel_open = False
        yield
        yield rx.redirect(f"/widgets/{widget_id}?tab=appearance")

    # ------------------------------------------------------------------
    # Explicit text field setters (Reflex 0.12 disables implicit setters)
    # ------------------------------------------------------------------
    @rx.event
    def set_new_widget_name(self, val: str):
        self.new_widget_name = val

    @rx.event
    def set_new_widget_desc(self, val: str):
        self.new_widget_desc = val

    @rx.event
    def set_widget_name(self, val: str):
        self.widget_name = val

    @rx.event
    def set_system_instructions(self, val: str):
        self.system_instructions = val

    @rx.event
    def set_new_origin_input(self, val: str):
        self.new_origin_input = val

    @rx.event
    def set_new_origin_label(self, val: str):
        self.new_origin_label = val

    # ------------------------------------------------------------------
    # Config setters that immediately push live draft to preview iframe
    # ------------------------------------------------------------------
    @rx.event
    def set_field_and_preview(self, field_name: str, value: str | bool | list[str]):
        if field_name not in _EDITABLE_FIELDS:
            return None
        if isinstance(value, list):
            value = value[0] if value else ""
        setattr(self, field_name, value)
        self.has_unpublished_changes = True
        return self._preview_sync_script()

    @rx.event
    def sync_preview(self):
        return self._preview_sync_script()

    def _extract_route_widget_id(self) -> str:
        path = (self.router.url.path or "").strip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "widgets" and parts[1] != "new":
            return parts[1]
        query = self.router.url.query_parameters or {}
        if "widget_id" in query:
            return str(query["widget_id"])
        return self.selected_id

    @rx.event
    def set_new_allow_localhost_dev(self, val: bool):
        self.new_allow_localhost_dev = val

    @rx.event
    def toggle_new_doc_selected(self, doc_id: str, checked: bool):
        cur = set(self.new_selected_doc_ids)
        if checked:
            cur.add(doc_id)
        else:
            cur.discard(doc_id)
        self.new_selected_doc_ids = list(cur)
        self.new_available_docs = [
            WidgetDocOption(
                id=d.id,
                name=d.name,
                source_type=d.source_type,
                state=d.state,
                chunk_count=d.chunk_count,
                classification=d.classification,
                public_approved=d.public_approved,
                selected=d.id in cur,
            )
            for d in self.new_available_docs
        ]

    @rx.event
    def set_active_tab(self, tab: str):
        allowed = {"appearance", "layout", "behavior", "knowledge", "origins", "embed", "history"}
        clean = tab if tab in allowed else "appearance"
        self.active_tab = clean
        # Update URL query parameter without reloading page or interrupting state.
        tab_js = json.dumps(clean)
        return rx.call_script(
            f"(function(){{var u=new URL(window.location.href);u.searchParams.set('tab',{tab_js});window.history.replaceState({{}},'',u.toString());}})();"
        )

    @rx.event
    def set_preview_panel_open(self, open_: bool):
        self.preview_panel_open = bool(open_)
        if self.preview_panel_open:
            return self._preview_sync_script()
        return None

    @rx.event
    def open_preview_panel(self):
        self.preview_panel_open = True
        return self._preview_sync_script()

    @rx.event
    def close_preview_panel(self):
        self.preview_panel_open = False

    @rx.event
    def toggle_preview_panel(self):
        self.preview_panel_open = not self.preview_panel_open
        if self.preview_panel_open:
            return self._preview_sync_script()
        return None

    @rx.event
    def set_preview_mode(self, mode: str | list[str]):
        val = mode[0] if isinstance(mode, list) else mode
        self.preview_mode = val or "desktop"
        return self._preview_sync_script()

    @rx.event
    def toggle_preview_open(self):
        self.preview_open = not self.preview_open
        return self._preview_sync_script()

    @rx.event
    def apply_theme_preset(self, preset: str | list[str]):
        """Switch surface polarity without overwriting custom tenant brand/accent colors."""
        val = preset[0] if isinstance(preset, list) else preset
        self.theme = val if val in {"light", "dark"} else "light"
        if self.theme == "dark":
            self.chat_bg_color = "#162921"
            self.assistant_message_bg_color = "#243e36"
            self.assistant_message_text_color = "#f4f3e8"
            self.input_bg_color = "#1d332a"
            self.input_text_color = "#f4f3e8"
            self.input_border_color = "#78a18b"
        else:
            self.chat_bg_color = "#f4f3e8"
            self.assistant_message_bg_color = "#e8eee7"
            self.assistant_message_text_color = "#243e36"
            self.input_bg_color = "#ffffff"
            self.input_text_color = "#243e36"
            self.input_border_color = "#78897e"
        self.has_unpublished_changes = True
        return self._preview_sync_script()

    @rx.event
    def reset_appearance_defaults(self):
        self.display_name = self.widget_name or "Assistant"
        self.subtitle = "Ask anything about our docs"
        self.avatar_url = ""
        self.launcher_icon = "turn"
        self.launcher_bg_color = "#243e36"
        self.launcher_icon_color = "#f4f3e8"
        self.primary_color = "#243e36"
        self.secondary_color = "#36584b"
        self.header_bg_color = "#243e36"
        self.header_text_color = "#f4f3e8"
        self.user_message_bg_color = "#e3f2e5"
        self.user_message_text_color = "#243e36"
        self.assistant_message_bg_color = "#e8eee7"
        self.assistant_message_text_color = "#243e36"
        self.chat_bg_color = "#f4f3e8"
        self.input_bg_color = "#ffffff"
        self.input_text_color = "#243e36"
        self.input_border_color = "#78897e"
        self.border_radius = 16
        self.font_family = "space_grotesk"
        self.theme = "light"
        self.welcome_message = "Hi! Ask me a question and I will answer using our knowledge base."
        self.input_placeholder = "Ask a question…"
        self.starters_text = ""
        self.show_branding = True
        self.branding_text = "Powered by Queriport"
        self.show_citations = True
        self.show_images = True
        self.show_message_actions = True
        self.position = "bottom-right"
        self.offset_x = 20
        self.offset_y = 20
        self.launcher_size = 58
        self.window_width = 390
        self.window_height = 600
        self.has_unpublished_changes = True
        return [rx.toast.info("Draft reset to default styling"), self._preview_sync_script()]

    @rx.event
    def set_int_field(self, field_name: str, raw_val: str):
        bounds = _INT_BOUNDS.get(field_name)
        if bounds is None:
            return None
        try:
            lo, hi = bounds
            clamped = max(lo, min(hi, int(str(raw_val).strip())))
            setattr(self, field_name, clamped)
            self.has_unpublished_changes = True
        except ValueError:
            return None
        return self._preview_sync_script()

    @rx.event
    def toggle_doc_selected(self, doc_id: str, checked: bool):
        current = set(self.selected_doc_ids)
        if checked:
            current.add(doc_id)
        else:
            current.discard(doc_id)
        self.selected_doc_ids = list(current)
        self._sync_doc_checkboxes()

    def _update_doc_option_classification(self, doc_id: str, new_class: str, new_approved: bool):
        self.available_docs = [
            WidgetDocOption(
                id=d.id,
                name=d.name,
                source_type=d.source_type,
                state=d.state,
                chunk_count=d.chunk_count,
                classification=new_class if d.id == doc_id else d.classification,
                public_approved=new_approved if d.id == doc_id else d.public_approved,
                selected=d.selected,
            )
            for d in self.available_docs
        ]
        self.new_available_docs = [
            WidgetDocOption(
                id=d.id,
                name=d.name,
                source_type=d.source_type,
                state=d.state,
                chunk_count=d.chunk_count,
                classification=new_class if d.id == doc_id else d.classification,
                public_approved=new_approved if d.id == doc_id else d.public_approved,
                selected=d.selected,
            )
            for d in self.new_available_docs
        ]

    @rx.event
    def select_all_docs(self, is_new: bool = False):
        if is_new:
            self.new_selected_doc_ids = [d.id for d in self.new_available_docs if d.id]
            cur = set(self.new_selected_doc_ids)
            self.new_available_docs = [
                WidgetDocOption(
                    id=d.id,
                    name=d.name,
                    source_type=d.source_type,
                    state=d.state,
                    chunk_count=d.chunk_count,
                    classification=d.classification,
                    public_approved=d.public_approved,
                    selected=d.id in cur,
                )
                for d in self.new_available_docs
            ]
        else:
            self.selected_doc_ids = [d.id for d in self.available_docs if d.id]
            self._sync_doc_checkboxes()

    @rx.event
    def clear_selected_docs(self, is_new: bool = False):
        if is_new:
            self.new_selected_doc_ids = []
            self.new_available_docs = [
                WidgetDocOption(
                    id=d.id,
                    name=d.name,
                    source_type=d.source_type,
                    state=d.state,
                    chunk_count=d.chunk_count,
                    classification=d.classification,
                    public_approved=d.public_approved,
                    selected=False,
                )
                for d in self.new_available_docs
            ]
        else:
            self.selected_doc_ids = []
            self._sync_doc_checkboxes()

    @rx.event
    async def set_doc_classification(self, doc_id: str, classification: str):
        """Explicitly set a document's classification (L0_PUBLIC, L1_INTERNAL, or L2_CONFIDENTIAL)."""
        clean_class = (classification or "").strip().upper()
        if not doc_id or clean_class not in {"L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL"}:
            return
        approve = clean_class == "L0_PUBLIC"
        self.busy_doc_id = doc_id
        self.error = ""
        try:
            res, _ = await self._call_authed(
                lambda c: c.update_document_classification(
                    doc_id,
                    classification=clean_class,
                    public_approved=approve,
                )
            )
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or f"Could not set classification to {clean_class}."
                return
            new_class = str(res.data.get("classification") or clean_class)
            new_approved = bool(res.data.get("public_approved"))
            self._update_doc_option_classification(doc_id, new_class, new_approved)
            if new_approved:
                yield rx.toast.success("Set to L0_PUBLIC (approved for public widgets)")
            else:
                yield rx.toast.info(f"Set to {new_class} (private)")
        finally:
            self.busy_doc_id = ""

    @rx.event
    async def bulk_set_selected_classification(self, classification: str, is_new: bool = False):
        """Apply a classification change explicitly to all currently selected documents."""
        clean_class = (classification or "").strip().upper()
        if clean_class not in {"L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL"}:
            return
        target_ids = list(self.new_selected_doc_ids if is_new else self.selected_doc_ids)
        docs_list = self.new_available_docs if is_new else self.available_docs
        if not target_ids:
            yield rx.toast.info("Select at least one document first.")
            return
        approve = clean_class == "L0_PUBLIC"
        docs_by_id = {d.id: d for d in docs_list}
        self.bulk_classifying = True
        self.error = ""
        updated_count = 0
        skipped_not_ready = 0
        failed_count = 0
        try:
            for doc_id in target_ids:
                doc = docs_by_id.get(doc_id)
                if approve and doc and doc.state != "ready":
                    skipped_not_ready += 1
                    continue
                res, _ = await self._call_authed(
                    lambda c, did=doc_id: c.update_document_classification(
                        did,
                        classification=clean_class,
                        public_approved=approve,
                    )
                )
                if res.ok and isinstance(res.data, dict):
                    self._update_doc_option_classification(
                        doc_id,
                        str(res.data.get("classification") or clean_class),
                        bool(res.data.get("public_approved")),
                    )
                    updated_count += 1
                else:
                    failed_count += 1
                    if not self.error:
                        self.error = res.error or f"Could not update {doc.name if doc else doc_id}."
            parts = [f"Updated {updated_count} doc(s) to {clean_class}"]
            if skipped_not_ready:
                parts.append(f"skipped {skipped_not_ready} not ready")
            if failed_count:
                parts.append(f"{failed_count} failed")
            if updated_count and not failed_count:
                yield rx.toast.success(" · ".join(parts))
            else:
                yield rx.toast.warning(" · ".join(parts))
        finally:
            self.bulk_classifying = False

    @rx.event
    async def toggle_doc_public_approval(self, doc_id: str, approve: bool):
        """Explicitly approve a document as L0_PUBLIC or revert it to L1_INTERNAL (F01/P1)."""
        async for ev in self.set_doc_classification(doc_id, "L0_PUBLIC" if approve else "L1_INTERNAL"):
            yield ev

    # ------------------------------------------------------------------
    # Save Draft, Publish, Rollback, Enable/Disable, Revoke, Delete
    # ------------------------------------------------------------------
    @rx.event
    async def save_draft(self):
        if not self.selected_id:
            return
        self.saving = True
        self.error = ""
        payload = {
            "name": self.widget_name.strip() or "Widget",
            "description": self.widget_desc.strip(),
            "system_instructions": self.system_instructions.strip(),
            "retrieval_k": int(self.retrieval_k),
            "allow_localhost_dev": bool(self.allow_localhost_dev),
            "rate_limit_rpm": int(self.rate_limit_rpm),
            "document_ids": list(self.selected_doc_ids),
            "draft_config": self._build_draft_config(),
        }
        res, _ = await self._call_authed(lambda c: c.update_widget(self.selected_id, payload))
        self.saving = False
        if not res.ok or not isinstance(res.data, dict):
            self.error = res.error or "Failed to save draft."
            return
        self._apply_widget_detail(res.data)
        yield rx.toast.success("Draft saved")
        ev = self._preview_sync_script()
        if ev is not None:
            yield ev

    @rx.event
    async def publish_current(self):
        if not self.selected_id:
            return
        self.publishing = True
        self.error = ""
        # Persist current draft edits first so publish is always what the user sees.
        save_res, _ = await self._call_authed(
            lambda c: c.update_widget(
                self.selected_id,
                {
                    "name": self.widget_name.strip() or "Widget",
                    "description": self.widget_desc.strip(),
                    "system_instructions": self.system_instructions.strip(),
                    "retrieval_k": int(self.retrieval_k),
                    "allow_localhost_dev": bool(self.allow_localhost_dev),
                    "rate_limit_rpm": int(self.rate_limit_rpm),
                    "document_ids": list(self.selected_doc_ids),
                    "draft_config": self._build_draft_config(),
                },
            )
        )
        if not save_res.ok:
            self.publishing = False
            self.error = save_res.error or "Failed to save draft before publishing."
            return

        res, _ = await self._call_authed(lambda c: c.publish_widget(self.selected_id))
        self.publishing = False
        if not res.ok or not isinstance(res.data, dict):
            self.error = res.error or "Failed to publish widget."
            return
        self._apply_widget_detail(res.data)
        yield rx.toast.success(f"Published version v{self.published_version}")
        async for ev in self._load_selected(self.selected_id):
            yield ev

    @rx.event
    async def rollback_to_version(self, version: int):
        if not self.selected_id:
            return
        self.rolling_back_version = version
        self.error = ""
        try:
            res, _ = await self._call_authed(lambda c: c.rollback_widget(self.selected_id, version))
            if not res.ok:
                self.error = res.error or "Rollback failed."
                return
            yield rx.toast.success(f"Rolled back to configuration from v{version}")
            async for ev in self._load_selected(self.selected_id):
                yield ev
        finally:
            self.rolling_back_version = 0

    @rx.event
    async def toggle_widget_enabled(self):
        if not self.selected_id:
            return
        self.toggling_enabled = True
        self.error = ""
        try:
            res, _ = await self._call_authed(
                lambda c: c.disable_widget(self.selected_id) if self.is_enabled else c.enable_widget(self.selected_id)
            )
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or "Could not update widget status."
                return
            self._apply_widget_detail(res.data)
            yield rx.toast.success("Widget enabled" if self.is_enabled else "Widget disabled")
        finally:
            self.toggling_enabled = False

    def _clear_action_target(self) -> None:
        self.action_from_list = False
        self.action_target_id = ""
        self.action_target_name = ""

    @rx.event
    async def copy_widget_embed(self, widget_id: str):
        if not widget_id:
            return
        self.busy_card_widget_id = widget_id
        self.error = ""
        try:
            res, _ = await self._call_authed(lambda c: c.get_widget(widget_id))
            if res.status_code == 401:
                app_state = await self.get_state(AppState)
                app_state._clear_session_and_workspace()
                yield rx.redirect("/login")
                return
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or "Could not fetch embed snippet."
                yield rx.toast.error(self.error)
                return
            integ = res.data.get("integration") or {}
            snippet = str(integ.get("script_snippet") or "")
            if not snippet:
                self.error = "No embed script available for this widget."
                yield rx.toast.error(self.error)
                return
            yield rx.set_clipboard(snippet)
            yield rx.toast.success("Copied embed code")
        finally:
            self.busy_card_widget_id = ""

    @rx.event
    async def toggle_card_publish(self, widget_id: str, status: str, is_enabled: bool, is_revoked: bool):
        if not widget_id:
            return
        self.busy_card_widget_id = widget_id
        self.error = ""
        try:
            if status == "published" and is_enabled and not is_revoked:
                res, _ = await self._call_authed(lambda c: c.disable_widget(widget_id))
                success_msg = "Widget unpublished"
            elif status == "published" and not is_enabled and not is_revoked:
                res, _ = await self._call_authed(lambda c: c.enable_widget(widget_id))
                success_msg = "Widget published"
            else:
                res, _ = await self._call_authed(lambda c: c.publish_widget(widget_id))
                success_msg = "Widget published"

            if res.status_code == 401:
                app_state = await self.get_state(AppState)
                app_state._clear_session_and_workspace()
                yield rx.redirect("/login")
                return
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or "Could not update widget status."
                yield rx.toast.error(self.error)
                return
            _, refresh_status, _ = await self._fetch_widgets_list()
            if refresh_status == 401:
                app_state = await self.get_state(AppState)
                app_state._clear_session_and_workspace()
                yield rx.redirect("/login")
                return
            if self.selected_id == widget_id:
                self._apply_widget_detail(res.data)
            yield rx.toast.success(success_msg)
        finally:
            self.busy_card_widget_id = ""

    @rx.event
    def prompt_card_revoke(self, widget_id: str, widget_name: str):
        self.action_target_id = widget_id
        self.action_target_name = widget_name
        self.action_from_list = True
        self.revoke_open = True

    @rx.event
    def prompt_card_delete(self, widget_id: str, widget_name: str):
        self.action_target_id = widget_id
        self.action_target_name = widget_name
        self.action_from_list = True
        self.delete_open = True

    @rx.event
    def prompt_detail_revoke(self):
        self._clear_action_target()
        self.revoke_open = True

    @rx.event
    def prompt_detail_delete(self):
        self._clear_action_target()
        self.delete_open = True

    @rx.event
    def set_revoke_open(self, val: bool):
        self.revoke_open = bool(val)
        if not val:
            self._clear_action_target()

    @rx.event
    async def revoke_current_widget(self):
        from_list = self.action_from_list
        target_id = self.action_target_id if from_list else self.selected_id
        if not target_id:
            return
        self.revoking = True
        self.error = ""
        try:
            res, _ = await self._call_authed(lambda c: c.revoke_widget(target_id))
            if res.status_code == 401:
                app_state = await self.get_state(AppState)
                app_state._clear_session_and_workspace()
                yield rx.redirect("/login")
                return
            if not res.ok or not isinstance(res.data, dict):
                self.error = res.error or "Could not revoke widget."
                yield rx.toast.error(self.error)
                return
            self.revoke_open = False
            self._clear_action_target()
            if self.selected_id == target_id:
                self._apply_widget_detail(res.data)
            if from_list:
                _, refresh_status, _ = await self._fetch_widgets_list()
                if refresh_status == 401:
                    app_state = await self.get_state(AppState)
                    app_state._clear_session_and_workspace()
                    yield rx.redirect("/login")
                    return
            yield rx.toast.warning("Widget revoked — all active visitor sessions terminated.")
        finally:
            self.revoking = False

    @rx.event
    def set_delete_open(self, val: bool):
        self.delete_open = bool(val)
        if not val:
            self._clear_action_target()

    @rx.event
    async def confirm_delete_widget(self):
        from_list = self.action_from_list
        target_id = self.action_target_id if from_list else self.selected_id
        if not target_id:
            return
        self.deleting = True
        self.error = ""
        try:
            res, _ = await self._call_authed(lambda c: c.delete_widget(target_id, permanent=True))
            if res.status_code == 401:
                app_state = await self.get_state(AppState)
                app_state._clear_session_and_workspace()
                yield rx.redirect("/login")
                return
            if not res.ok:
                self.error = res.error or "Failed to delete widget."
                yield rx.toast.error(self.error)
                return
            self.delete_open = False
            self._clear_action_target()
            if self.selected_id == target_id:
                self.preview_panel_open = False
                self.selected_id = ""
            if from_list:
                _, refresh_status, _ = await self._fetch_widgets_list()
                if refresh_status == 401:
                    app_state = await self.get_state(AppState)
                    app_state._clear_session_and_workspace()
                    yield rx.redirect("/login")
                    return
                yield rx.toast.success("Widget deleted permanently")
            else:
                self.preview_panel_open = False
                self.selected_id = ""
                yield rx.toast.success("Widget deleted permanently")
                yield rx.redirect("/widgets")
        finally:
            self.deleting = False

    # ------------------------------------------------------------------
    # Origin Allowlist Management
    # ------------------------------------------------------------------
    @rx.event
    async def add_origin(self):
        if not self.selected_id or not self.new_origin_input.strip():
            return
        self.adding_origin = True
        self.error = ""
        try:
            res, _ = await self._call_authed(
                lambda c: c.add_widget_origin(
                    self.selected_id,
                    origin=self.new_origin_input.strip(),
                    label=self.new_origin_label.strip(),
                )
            )
            if not res.ok:
                self.error = res.error or "Invalid origin format."
                return
            self.new_origin_input = ""
            self.new_origin_label = ""
            yield rx.toast.success("Authorized origin added")
            async for ev in self._load_selected(self.selected_id):
                yield ev
        finally:
            self.adding_origin = False

    @rx.event
    async def toggle_origin(self, origin_id: str, enabled: bool):
        if not self.selected_id:
            return
        self.busy_origin_id = origin_id
        self.error = ""
        try:
            res, _ = await self._call_authed(
                lambda c: c.update_widget_origin(self.selected_id, origin_id, is_enabled=enabled)
            )
            if not res.ok:
                self.error = res.error or "Could not update origin."
                return
            yield rx.toast.info("Origin enabled" if enabled else "Origin disabled — active sessions blocked")
            async for ev in self._load_selected(self.selected_id):
                yield ev
        finally:
            self.busy_origin_id = ""

    @rx.event
    async def remove_origin(self, origin_id: str):
        if not self.selected_id:
            return
        self.busy_origin_id = origin_id
        self.error = ""
        try:
            res, _ = await self._call_authed(lambda c: c.delete_widget_origin(self.selected_id, origin_id))
            if not res.ok:
                self.error = res.error or "Could not delete origin."
                return
            yield rx.toast.success("Origin removed")
            async for ev in self._load_selected(self.selected_id):
                yield ev
        finally:
            self.busy_origin_id = ""

    @rx.event
    def copy_text(self, text: str, label: str):
        return [rx.set_clipboard(text), rx.toast.success(f"Copied {label}")]
