"""Centrally Managed Embeddable RAG Chatbot Widget Studio (/widgets)."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.form_controls import (
    color_picker_field,
    custom_dropdown,
    form_field,
    info_popover,
    qp_input,
    qp_textarea,
)
from rag_studio.components.layout import app_shell
from rag_studio.components.ui import (
    empty_state,
    error_banner,
    page_header,
    theme_menu,
    widget_card_skeleton_grid,
    widget_detail_skeleton,
)
from rag_studio.widget_state import (
    WidgetDocOption,
    WidgetOriginItem,
    WidgetState,
    WidgetSummary,
    WidgetVersionItem,
)

LAUNCHER_ICON_OPTIONS = [
    ("turn", "Queriport TURN"),
    ("message", "Message Bubble"),
    ("sparkles", "Sparkles"),
    ("bot", "Bot"),
    ("help", "Help Circle"),
    ("book", "Book"),
]

FONT_OPTIONS = [
    ("space_grotesk", "Space Grotesk"),
    ("system", "System Sans"),
    ("georgia", "Georgia Serif"),
    ("mono", "Monospace"),
    ("plus_jakarta_sans", "Plus Jakarta Sans (system fallback)"),
    ("inter", "Inter (system fallback)"),
    ("dm_sans", "DM Sans (system fallback)"),
    ("roboto", "Roboto (system fallback)"),
]

PERSISTENCE_OPTIONS = [
    ("local", "Across reloads (localStorage)"),
    ("session", "Current tab (sessionStorage)"),
    ("memory", "In-memory only"),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _section_card(title: str, *children: rx.Component, tip: str = "", right: rx.Component | None = None) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.hstack(
                rx.hstack(
                    rx.text(title, size="2", weight="bold", color=rx.color("gray", 12)),
                    info_popover(title, tip) if tip else rx.fragment(),
                    spacing="1",
                    align="center",
                    min_width="0",
                ),
                rx.spacer(),
                right if right is not None else rx.fragment(),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="2",
            ),
            rx.separator(),
            *children,
            spacing="3",
            width="100%",
            align="start",
            min_width="0",
        ),
        padding=["14px", "16px", "18px"],
        border_radius="12px",
        border=f"1px solid {rx.color('gray', 4)}",
        background=rx.color("gray", 1),
        width="100%",
        min_width="0",
        box_sizing="border-box",
    )


def _switch_row(label: str, checked: rx.Var[bool], on_change, *, tip: str = "") -> rx.Component:
    return rx.hstack(
        rx.hstack(
            rx.text(label, size="2", color=rx.color("gray", 12), line_height="1.35"),
            info_popover(label, tip) if tip else rx.fragment(),
            spacing="1",
            align="center",
            min_width="0",
            flex="1",
        ),
        rx.switch(
            checked=checked,
            on_change=on_change,
            color_scheme="jade",
            flex_shrink="0",
            custom_attrs={"aria-label": label},
        ),
        width="100%",
        align="center",
        justify="between",
        spacing="3",
        padding="10px 12px",
        border_radius="10px",
        border=f"1px solid {rx.color('gray', 4)}",
        background=rx.color("gray", 2),
        min_width="0",
        box_sizing="border-box",
    )


def _color_control(label: str, field_name: str, value: rx.Var[str]) -> rx.Component:
    return color_picker_field(
        label=label,
        field_name=field_name,
        value=value,
        on_pick=lambda v: WidgetState.pick_color_value(field_name, v),
        on_open_picker=WidgetState.open_color_picker(field_name),
        color_format=WidgetState.color_format,
        on_format_change=WidgetState.set_color_format,
        manual_text=WidgetState.manual_color_text,
        on_manual_change=WidgetState.set_manual_color_text,
        on_manual_apply=WidgetState.apply_manual_color(field_name),
        format_preview=WidgetState.active_color_formatted,
    )


# ---------------------------------------------------------------------------
# Confirmation dialogs
# ---------------------------------------------------------------------------


def _revoke_dialog() -> rx.Component:
    target_name = rx.cond(
        WidgetState.action_target_name != "",
        WidgetState.action_target_name,
        rx.cond(WidgetState.widget_name != "", WidgetState.widget_name, "this widget"),
    )
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.dialog.title("Revoke active visitor sessions?", margin="0", class_name="qp-type-h3"),
                rx.dialog.description(
                    rx.text(
                        "Immediately disables ",
                        rx.text.strong(target_name),
                        " and terminates every active visitor session.",
                    ),
                    class_name="qp-type-body-sm",
                    color="var(--qp-text-secondary)",
                ),
                rx.hstack(
                    rx.button("Cancel", id="revoke-widget-cancel-btn", variant="soft", color_scheme="gray", disabled=WidgetState.revoking, on_click=WidgetState.set_revoke_open(False)),
                    rx.button("Revoke Sessions", color_scheme="red", loading=WidgetState.revoking, disabled=WidgetState.revoking, on_click=WidgetState.revoke_current_widget),
                    spacing="2",
                    justify="end",
                    width="100%",
                ),
                spacing="4",
                width="100%",
            ),
            max_width="440px",
            width="92vw",
            on_open_auto_focus=rx.call_script(
                "requestAnimationFrame(() => { const el = document.getElementById('revoke-widget-cancel-btn'); if (el) el.focus(); })"
            ),
        ),
        open=WidgetState.revoke_open,
        on_open_change=WidgetState.set_revoke_open,
    )


def _delete_dialog() -> rx.Component:
    target_name = rx.cond(
        WidgetState.action_target_name != "",
        WidgetState.action_target_name,
        rx.cond(WidgetState.widget_name != "", WidgetState.widget_name, "this widget"),
    )
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.dialog.title("Delete widget permanently?", margin="0", class_name="qp-type-h3"),
                rx.dialog.description(
                    rx.text(
                        "Permanently removes ",
                        rx.text.strong(target_name),
                        ", its allowed origins, version history, and visitor conversations. Your Knowledge Base documents stay intact.",
                    ),
                    class_name="qp-type-body-sm",
                    color="var(--qp-text-secondary)",
                ),
                rx.hstack(
                    rx.button("Cancel", id="delete-widget-cancel-btn", variant="soft", color_scheme="gray", disabled=WidgetState.deleting, on_click=WidgetState.set_delete_open(False)),
                    rx.button("Delete Permanently", color_scheme="red", loading=WidgetState.deleting, disabled=WidgetState.deleting, on_click=WidgetState.confirm_delete_widget),
                    spacing="2",
                    justify="end",
                    width="100%",
                ),
                spacing="4",
                width="100%",
            ),
            max_width="440px",
            width="92vw",
            on_open_auto_focus=rx.call_script(
                "requestAnimationFrame(() => { const el = document.getElementById('delete-widget-cancel-btn'); if (el) el.focus(); })"
            ),
        ),
        open=WidgetState.delete_open,
        on_open_change=WidgetState.set_delete_open,
    )


# ---------------------------------------------------------------------------
# Tab 1: Appearance
# ---------------------------------------------------------------------------

def _appearance_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Identity & Theme",
            rx.grid(
                form_field(
                    "Display Name",
                    qp_input(
                        value=WidgetState.display_name,
                        on_change=lambda v: WidgetState.set_field_and_preview("display_name", v),
                        max_length=60,
                    ),
                ),
                form_field(
                    "Subtitle",
                    qp_input(
                        value=WidgetState.subtitle,
                        on_change=lambda v: WidgetState.set_field_and_preview("subtitle", v),
                        max_length=90,
                    ),
                ),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
            rx.grid(
                form_field(
                    "Theme Mode",
                    rx.segmented_control.root(
                        rx.segmented_control.item("Light", value="light"),
                        rx.segmented_control.item("Dark", value="dark"),
                        value=WidgetState.theme,
                        on_change=WidgetState.apply_theme_preset,
                        size="2",
                        width="100%",
                    ),
                ),
                form_field(
                    "Launcher Icon",
                    custom_dropdown(
                        value=WidgetState.launcher_icon,
                        options=LAUNCHER_ICON_OPTIONS,
                        on_select=lambda v: WidgetState.set_field_and_preview("launcher_icon", v),
                    ),
                ),
                form_field(
                    "Font Family",
                    custom_dropdown(
                        value=WidgetState.font_family,
                        options=FONT_OPTIONS,
                        on_select=lambda v: WidgetState.set_field_and_preview("font_family", v),
                    ),
                ),
                columns=rx.breakpoints(initial="1", sm="2", md="3"),
                spacing="3",
                width="100%",
            ),
            rx.grid(
                form_field(
                    "Avatar / Logo URL (HTTPS)",
                    qp_input(
                        placeholder="https://example.com/logo.png",
                        value=WidgetState.avatar_url,
                        on_change=lambda v: WidgetState.set_field_and_preview("avatar_url", v),
                    ),
                ),
                form_field(
                    "Corner Radius (px)",
                    qp_input(
                        input_type="number",
                        value=WidgetState.border_radius.to(str),
                        on_change=lambda v: WidgetState.set_int_field("border_radius", v),
                        min_val="0",
                        max_val="28",
                    ),
                ),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
            right=rx.tooltip(
                rx.button(
                    rx.icon("rotate-ccw", size=13),
                    "Reset",
                    variant="soft",
                    color_scheme="gray",
                    size="1",
                    on_click=WidgetState.reset_appearance_defaults,
                ),
                content="Reset appearance defaults",
            ),
        ),
        _section_card(
            "Colors",
            rx.grid(
                _color_control("Primary Accent", "primary_color", WidgetState.primary_color),
                _color_control("Launcher BG", "launcher_bg_color", WidgetState.launcher_bg_color),
                _color_control("Launcher Icon", "launcher_icon_color", WidgetState.launcher_icon_color),
                _color_control("Header BG", "header_bg_color", WidgetState.header_bg_color),
                _color_control("Header Text", "header_text_color", WidgetState.header_text_color),
                _color_control("User Bubble", "user_message_bg_color", WidgetState.user_message_bg_color),
                _color_control("User Text", "user_message_text_color", WidgetState.user_message_text_color),
                _color_control("Bot Bubble", "assistant_message_bg_color", WidgetState.assistant_message_bg_color),
                _color_control("Bot Text", "assistant_message_text_color", WidgetState.assistant_message_text_color),
                _color_control("Chat BG", "chat_bg_color", WidgetState.chat_bg_color),
                _color_control("Input BG", "input_bg_color", WidgetState.input_bg_color),
                _color_control("Input Text", "input_text_color", WidgetState.input_text_color),
                _color_control("Input Border", "input_border_color", WidgetState.input_border_color),
                columns=rx.breakpoints(initial="1", sm="2", md="3"),
                spacing="2",
                width="100%",
            ),
        ),
        _section_card(
            "Greeting & Branding",
            form_field(
                "Input Placeholder",
                qp_input(
                    value=WidgetState.input_placeholder,
                    on_change=lambda v: WidgetState.set_field_and_preview("input_placeholder", v),
                    max_length=120,
                ),
            ),
            form_field(
                "Welcome Message",
                qp_textarea(
                    value=WidgetState.welcome_message,
                    on_change=lambda v: WidgetState.set_field_and_preview("welcome_message", v),
                    max_length=500,
                    rows="2",
                ),
            ),
            form_field(
                "Conversation Starters (one per line)",
                qp_textarea(
                    placeholder="How do I get started?\nWhat is your pricing?\nExplain API auth",
                    value=WidgetState.starters_text,
                    on_change=lambda v: WidgetState.set_field_and_preview("starters_text", v),
                    rows="3",
                ),
            ),
            rx.grid(
                _switch_row("Show source citations", WidgetState.show_citations, lambda v: WidgetState.set_field_and_preview("show_citations", v)),
                _switch_row("Show images & diagrams", WidgetState.show_images, lambda v: WidgetState.set_field_and_preview("show_images", v)),
                _switch_row("Show message actions", WidgetState.show_message_actions, lambda v: WidgetState.set_field_and_preview("show_message_actions", v)),
                _switch_row("Show branding footer", WidgetState.show_branding, lambda v: WidgetState.set_field_and_preview("show_branding", v)),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
            rx.cond(
                WidgetState.show_branding,
                qp_input(
                    value=WidgetState.branding_text,
                    on_change=lambda v: WidgetState.set_field_and_preview("branding_text", v),
                    placeholder="Powered by Queriport",
                    max_length=60,
                ),
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 2: Layout
# ---------------------------------------------------------------------------

def _layout_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Position & Dimensions",
            form_field(
                "Corner Position",
                rx.segmented_control.root(
                    rx.segmented_control.item("Bottom Right", value="bottom-right"),
                    rx.segmented_control.item("Bottom Left", value="bottom-left"),
                    value=WidgetState.position,
                    on_change=lambda v: WidgetState.set_field_and_preview("position", v),
                    size="2",
                ),
            ),
            rx.grid(
                form_field(
                    "Launcher Size (px)",
                    qp_input(input_type="number", value=WidgetState.launcher_size.to(str), on_change=lambda v: WidgetState.set_int_field("launcher_size", v), min_val="44", max_val="80"),
                ),
                form_field(
                    "Horizontal Offset (px)",
                    qp_input(input_type="number", value=WidgetState.offset_x.to(str), on_change=lambda v: WidgetState.set_int_field("offset_x", v), min_val="0", max_val="200"),
                ),
                form_field(
                    "Vertical Offset (px)",
                    qp_input(input_type="number", value=WidgetState.offset_y.to(str), on_change=lambda v: WidgetState.set_int_field("offset_y", v), min_val="0", max_val="200"),
                ),
                form_field(
                    "Window Width (px)",
                    qp_input(input_type="number", value=WidgetState.window_width.to(str), on_change=lambda v: WidgetState.set_int_field("window_width", v), min_val="300", max_val="560"),
                ),
                form_field(
                    "Window Height (px)",
                    qp_input(input_type="number", value=WidgetState.window_height.to(str), on_change=lambda v: WidgetState.set_int_field("window_height", v), min_val="380", max_val="820"),
                ),
                form_field(
                    "Z-Index",
                    qp_input(input_type="number", value=WidgetState.z_index.to(str), on_change=lambda v: WidgetState.set_int_field("z_index", v), min_val="100", max_val="2147483600"),
                    tip="Stacking order relative to host website headers, modals, and banners.",
                ),
                columns=rx.breakpoints(initial="1", sm="2", md="3"),
                spacing="3",
                width="100%",
            ),
        ),
        _section_card(
            "Responsive & Visibility",
            rx.grid(
                _switch_row("Fullscreen on mobile", WidgetState.mobile_fullscreen, lambda v: WidgetState.set_field_and_preview("mobile_fullscreen", v)),
                _switch_row("Show floating launcher", WidgetState.show_launcher, lambda v: WidgetState.set_field_and_preview("show_launcher", v)),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 3: Behavior
# ---------------------------------------------------------------------------

def _behavior_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Startup & Interaction",
            rx.grid(
                _switch_row("Open by default", WidgetState.default_open, lambda v: WidgetState.set_field_and_preview("default_open", v)),
                _switch_row("Auto-open after delay", WidgetState.auto_open_enabled, lambda v: WidgetState.set_field_and_preview("auto_open_enabled", v)),
                _switch_row("Show welcome message", WidgetState.show_welcome_message, lambda v: WidgetState.set_field_and_preview("show_welcome_message", v)),
                _switch_row("Stream responses (SSE)", WidgetState.enable_streaming, lambda v: WidgetState.set_field_and_preview("enable_streaming", v)),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
        ),
        _section_card(
            "Session & Protection",
            rx.grid(
                form_field(
                    "Conversation Persistence",
                    custom_dropdown(
                        value=WidgetState.persistence,
                        options=PERSISTENCE_OPTIONS,
                        on_select=lambda v: WidgetState.set_field_and_preview("persistence", v),
                    ),
                    tip="Falls back to in-memory automatically if a visitor's browser blocks storage.",
                ),
                form_field(
                    "Auto-open Delay (sec)",
                    qp_input(
                        input_type="number",
                        value=WidgetState.auto_open_delay_sec.to(str),
                        on_change=lambda v: WidgetState.set_int_field("auto_open_delay_sec", v),
                        min_val="1",
                        max_val="120",
                        disabled=~WidgetState.auto_open_enabled,
                    ),
                ),
                form_field(
                    "Rate Limit (req / min)",
                    qp_input(
                        input_type="number",
                        value=WidgetState.rate_limit_rpm.to(str),
                        on_change=lambda v: WidgetState.set_int_field("rate_limit_rpm", v),
                        min_val="1",
                        max_val="300",
                    ),
                    tip="Caps visitor messages per minute on this widget to protect LLM quota.",
                ),
                columns=rx.breakpoints(initial="1", sm="2", md="3"),
                spacing="3",
                width="100%",
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 4: Knowledge Base
# ---------------------------------------------------------------------------

def _doc_classification_select(doc: WidgetDocOption) -> rx.Component:
    is_busy = (WidgetState.busy_doc_id == doc.id) | WidgetState.bulk_classifying
    return rx.select.root(
        rx.select.trigger(
            size="1",
            variant="surface",
            class_name="qp-select-trigger",
            color_scheme=rx.cond(
                doc.public_approved,
                "green",
                rx.cond(doc.classification == "L2_CONFIDENTIAL", "red", "gray"),
            ),
            min_width="132px",
        ),
        rx.select.content(
            rx.select.item("L0 Public", value="L0_PUBLIC", disabled=doc.state != "ready"),
            rx.select.item("L1 Internal", value="L1_INTERNAL"),
            rx.select.item("L2 Confidential", value="L2_CONFIDENTIAL"),
        ),
        value=doc.classification,
        on_change=lambda val: WidgetState.set_doc_classification(doc.id, val),
        disabled=is_busy,
        size="1",
    )


def _bulk_doc_toolbar(*, is_new: bool = False) -> rx.Component:
    selected_count = WidgetState.new_selected_doc_ids.length() if is_new else WidgetState.selected_doc_ids.length()
    total_count = WidgetState.new_available_docs.length() if is_new else WidgetState.available_docs.length()
    return rx.hstack(
        rx.hstack(
            rx.badge(
                f"{selected_count} / {total_count} selected",
                size="1",
                variant="soft",
                color_scheme=rx.cond(selected_count > 0, "jade", "gray"),
            ),
            rx.button(
                "Select all",
                size="1",
                variant="ghost",
                color_scheme="gray",
                disabled=WidgetState.bulk_classifying,
                on_click=lambda: WidgetState.select_all_docs(is_new),
            ),
            rx.button(
                "Clear",
                size="1",
                variant="ghost",
                color_scheme="gray",
                disabled=(selected_count == 0) | WidgetState.bulk_classifying,
                on_click=lambda: WidgetState.clear_selected_docs(is_new),
            ),
            spacing="2",
            align="center",
            wrap="wrap",
        ),
        rx.spacer(),
        rx.hstack(
            rx.button(
                "Set L0 Public",
                size="1",
                variant="soft",
                color_scheme="green",
                loading=WidgetState.bulk_classifying,
                disabled=(selected_count == 0) | WidgetState.bulk_classifying,
                on_click=lambda: WidgetState.bulk_set_selected_classification("L0_PUBLIC", is_new),
                title="Classify all selected ready documents as L0_PUBLIC and approve for public widgets",
            ),
            rx.button(
                "Set L1",
                size="1",
                variant="soft",
                color_scheme="gray",
                disabled=(selected_count == 0) | WidgetState.bulk_classifying,
                on_click=lambda: WidgetState.bulk_set_selected_classification("L1_INTERNAL", is_new),
                title="Set all selected documents to L1_INTERNAL (private)",
            ),
            rx.button(
                "Set L2",
                size="1",
                variant="soft",
                color_scheme="red",
                disabled=(selected_count == 0) | WidgetState.bulk_classifying,
                on_click=lambda: WidgetState.bulk_set_selected_classification("L2_CONFIDENTIAL", is_new),
                title="Set all selected documents to L2_CONFIDENTIAL (private)",
            ),
            spacing="2",
            align="center",
            wrap="wrap",
        ),
        width="100%",
        align="center",
        wrap="wrap",
        gap="8px",
        padding="8px 10px",
        border_radius="10px",
        border=f"1px solid {rx.color('gray', 4)}",
        background=rx.color("gray", 2),
    )


def _doc_row(doc: WidgetDocOption) -> rx.Component:
    return rx.hstack(
        rx.checkbox(
            checked=doc.selected,
            on_change=lambda val: WidgetState.toggle_doc_selected(doc.id, val),
            color_scheme="jade",
            flex_shrink="0",
            custom_attrs={"aria-label": doc.name},
        ),
        rx.vstack(
            rx.text(doc.name, size="2", weight="medium", color=rx.color("gray", 12), truncate=True, width="100%"),
            rx.hstack(
                rx.text(f"{doc.source_type} · {doc.chunk_count} chunks · {doc.state}", size="1", color=rx.color("gray", 10)),
                rx.cond(
                    doc.public_approved,
                    rx.badge("Public Approved", size="1", variant="soft", color_scheme="green"),
                    rx.badge("Private", size="1", variant="surface", color_scheme="gray"),
                ),
                spacing="2",
                align="center",
                wrap="wrap",
            ),
            spacing="0",
            align="start",
            min_width="0",
            flex="1",
        ),
        _doc_classification_select(doc),
        width="100%",
        align="center",
        spacing="3",
        padding="10px 12px",
        border_radius="10px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        min_width="0",
        wrap="wrap",
    )


def _knowledge_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Widget Profile & RAG Settings",
            rx.grid(
                form_field(
                    "Internal Widget Name",
                    qp_input(value=WidgetState.widget_name, on_change=WidgetState.set_widget_name, max_length=120),
                ),
                form_field(
                    "Chunks Retrieved (k)",
                    qp_input(input_type="number", value=WidgetState.retrieval_k.to(str), on_change=lambda v: WidgetState.set_int_field("retrieval_k", v), min_val="1", max_val="12"),
                    tip="Number of top matching passages sent to Gemini per question (1–12).",
                ),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
            form_field(
                "Tone & Scope Instructions",
                qp_textarea(
                    placeholder="e.g. Keep answers concise, friendly, and focused on product setup.",
                    value=WidgetState.system_instructions,
                    on_change=WidgetState.set_system_instructions,
                    max_length=2000,
                    rows="3",
                ),
                tip="Optional style guidance kept private on the server. Never overrides RAG grounding or safety rules.",
            ),
        ),
        _section_card(
            "Connected Documents",
            rx.text(
                "Select one or more documents and switch their level (L0 Public, L1 Internal, L2 Confidential). Only active, ready L0 Public documents can be published in a widget.",
                size="1",
                color=rx.color("gray", 10),
            ),
            rx.cond(
                WidgetState.available_docs.length() > 0,
                rx.vstack(
                    _bulk_doc_toolbar(is_new=False),
                    rx.grid(
                        rx.foreach(WidgetState.available_docs, _doc_row),
                        columns=rx.breakpoints(initial="1", md="2"),
                        spacing="2",
                        width="100%",
                    ),
                    spacing="2",
                    width="100%",
                ),
                rx.text("No documents available yet. Upload sources in Knowledge Base first.", size="2", color=rx.color("gray", 10)),
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 5: Origins
# ---------------------------------------------------------------------------

def _origin_row(o: WidgetOriginItem) -> rx.Component:
    is_busy = WidgetState.busy_origin_id == o.id
    return rx.hstack(
        rx.vstack(
            rx.hstack(
                rx.text(o.origin_pattern, size="2", weight="medium", class_name="rag-code-mono", style={"word_break": "break-all"}),
                rx.badge(o.match_type, size="1", variant="soft", color_scheme="gray", radius="full"),
                rx.cond(o.is_dev, rx.badge("dev", size="1", variant="soft", color_scheme="amber", radius="full")),
                spacing="2",
                align="center",
                wrap="wrap",
            ),
            rx.cond(o.label != "", rx.text(o.label, size="1", color=rx.color("gray", 10))),
            spacing="0",
            align="start",
            flex="1",
            min_width="0",
        ),
        rx.hstack(
            rx.tooltip(
                rx.switch(
                    checked=o.is_enabled,
                    disabled=is_busy,
                    on_change=lambda val: WidgetState.toggle_origin(o.id, val),
                    color_scheme="jade",
                ),
                content=rx.cond(o.is_enabled, "Disable origin", "Enable origin"),
            ),
            rx.tooltip(
                rx.icon_button(
                    rx.icon("trash-2", size=14),
                    variant="ghost",
                    color_scheme="red",
                    size="1",
                    loading=is_busy,
                    disabled=is_busy,
                    aria_label="Remove origin",
                    on_click=WidgetState.remove_origin(o.id),
                ),
                content="Remove origin",
            ),
            spacing="2",
            align="center",
            flex_shrink="0",
        ),
        width="100%",
        align="center",
        spacing="3",
        padding="10px 12px",
        border_radius="10px",
        border=f"1px solid {rx.color('gray', 5)}",
        background=rx.color("gray", 2),
        min_width="0",
    )


def _origins_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Local Development",
            _switch_row(
                "Allow localhost origins",
                WidgetState.allow_localhost_dev,
                lambda v: WidgetState.set_field_and_preview("allow_localhost_dev", v),
                tip="Permits http://localhost:* and http://127.0.0.1:* for local testing. Keep OFF in production.",
            ),
        ),
        _section_card(
            "Authorized Website Origins",
            rx.grid(
                qp_input(
                    placeholder="https://docs.example.com or https://*.example.com",
                    value=WidgetState.new_origin_input,
                    on_change=WidgetState.set_new_origin_input,
                    disabled=WidgetState.adding_origin,
                    aria_label="Origin URL or wildcard",
                ),
                rx.hstack(
                    qp_input(
                        placeholder="Label (optional)",
                        value=WidgetState.new_origin_label,
                        on_change=WidgetState.set_new_origin_label,
                        disabled=WidgetState.adding_origin,
                        aria_label="Origin label",
                    ),
                    rx.button(
                        rx.icon("plus", size=14),
                        "Add",
                        color_scheme="jade",
                        loading=WidgetState.adding_origin,
                        disabled=WidgetState.adding_origin,
                        on_click=WidgetState.add_origin,
                        flex_shrink="0",
                    ),
                    spacing="2",
                    width="100%",
                    min_width="0",
                ),
                columns=rx.breakpoints(initial="1", md="2"),
                spacing="2",
                width="100%",
            ),
            rx.cond(
                WidgetState.origins.length() > 0,
                rx.vstack(rx.foreach(WidgetState.origins, _origin_row), spacing="2", width="100%"),
                rx.text("No production origins added yet.", size="2", color=rx.color("gray", 10)),
            ),
            tip="Exact origins (https://app.example.com) and wildcard subdomains (https://*.example.com) are distinct. Wildcards never match the bare apex domain.",
        ),
        _section_card(
            "CSP frame-ancestors Header",
            rx.box(
                rx.text(WidgetState.csp_frame_ancestors, size="1", class_name="rag-code-mono", style={"word_break": "break-all"}),
                padding="10px 12px",
                border_radius="9px",
                background=rx.color("gray", 3),
                width="100%",
            ),
            tip="Sent automatically on the widget iframe so browsers block unauthorized websites from framing it.",
            right=rx.tooltip(
                rx.icon_button(
                    rx.icon("copy", size=14),
                    size="1",
                    variant="soft",
                    aria_label="Copy CSP header",
                    on_click=WidgetState.copy_text(WidgetState.csp_frame_ancestors, "CSP frame-ancestors"),
                ),
                content="Copy CSP header",
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 6: Embed (VS Code Dark+ syntax-highlighted language tabs!)
# ---------------------------------------------------------------------------

def _vs_lang_tab(label: str, lang_key: str) -> rx.Component:
    active = WidgetState.embed_lang == lang_key
    return rx.el.button(
        label,
        type="button",
        on_click=WidgetState.set_embed_lang(lang_key),
        style={
            "border": "none",
            "background": rx.cond(active, "#1e1e1e", "transparent"),
            "color": rx.cond(active, "#ffffff", "#9ca3af"),
            "font_size": "var(--qp-type-label-size)",
            "font_weight": rx.cond(active, "600", "500"),
            "padding": "9px 14px",
            "border_top": rx.cond(active, "2px solid var(--qp-brand-mint)", "2px solid transparent"),
            "cursor": "pointer",
            "white_space": "nowrap",
            "flex_shrink": "0",
        },
    )


def _embed_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Public Widget ID",
            rx.hstack(
                rx.text(WidgetState.public_id, size="2", weight="bold", class_name="rag-code-mono", style={"word_break": "break-all"}),
                rx.spacer(),
                rx.tooltip(
                    rx.button(
                        rx.icon("copy", size=13),
                        "Copy ID",
                        size="1",
                        variant="soft",
                        on_click=WidgetState.copy_text(WidgetState.public_id, "widget ID"),
                    ),
                    content="Copy widget ID",
                ),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="2",
            ),
        ),
        # VS Code Dark+ multi-language code preview
        rx.box(
            rx.box(
                rx.hstack(
                    _vs_lang_tab("HTML", "html"),
                    _vs_lang_tab("React", "react"),
                    _vs_lang_tab("Next.js", "next"),
                    spacing="0",
                    align="center",
                ),
                rx.hstack(
                    rx.text(WidgetState.embed_active_filename, class_name="qp-type-caption", style={"color": "#9ca3af"}, display=["none", "inline", "inline"]),
                    rx.tooltip(
                        rx.icon_button(
                            rx.icon("copy", size=13),
                            size="1",
                            variant="ghost",
                            style={"color": "#d4d4d4"},
                            aria_label="Copy embed code",
                            on_click=WidgetState.copy_text(WidgetState.embed_active_code, WidgetState.embed_active_filename),
                        ),
                        content="Copy snippet",
                    ),
                    spacing="2",
                    align="center",
                    flex_shrink="0",
                ),
                class_name="rag-vscode-topbar",
            ),
            rx.el.pre(WidgetState.embed_active_code, class_name="rag-vscode-code-wrap"),
            class_name="rag-vscode-shell",
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Tab 7: History & Lifecycle (dedicated separate tab!)
# ---------------------------------------------------------------------------

def _version_row(v: WidgetVersionItem) -> rx.Component:
    is_rolling = WidgetState.rolling_back_version == v.version
    return rx.hstack(
        rx.badge(f"v{v.version}", color_scheme="jade", variant="soft", radius="full"),
        rx.text(v.published_at, size="1", color=rx.color("gray", 10)),
        rx.spacer(),
        rx.tooltip(
            rx.button(
                rx.icon("history", size=13),
                "Rollback",
                size="1",
                variant="soft",
                color_scheme="gray",
                loading=is_rolling,
                disabled=WidgetState.rolling_back_version != 0,
                on_click=WidgetState.rollback_to_version(v.version),
            ),
            content=f"Restore published config from v{v.version}",
        ),
        width="100%",
        align="center",
        padding="9px 12px",
        border_radius="10px",
        border=f"1px solid {rx.color('gray', 4)}",
        background=rx.color("gray", 2),
        wrap="wrap",
        spacing="2",
    )


def _history_tab() -> rx.Component:
    return rx.vstack(
        _section_card(
            "Usage Summary",
            rx.grid(
                rx.box(
                    rx.vstack(rx.text("Active Sessions", class_name="qp-type-label", color="var(--qp-text-secondary)"), rx.heading(WidgetState.stat_active_sessions.to(str), as_="p", class_name="qp-type-metric qp-tabular"), spacing="0"),
                    padding="12px",
                    border_radius="10px",
                    background="var(--qp-surface-subtle)",
                    border="1px solid var(--qp-border)",
                ),
                rx.box(
                    rx.vstack(rx.text("Conversations", class_name="qp-type-label", color="var(--qp-text-secondary)"), rx.heading(WidgetState.stat_conversations.to(str), as_="p", class_name="qp-type-metric qp-tabular"), spacing="0"),
                    padding="12px",
                    border_radius="10px",
                    background="var(--qp-surface-subtle)",
                    border="1px solid var(--qp-border)",
                ),
                rx.box(
                    rx.vstack(rx.text("Visitor Messages", class_name="qp-type-label", color="var(--qp-text-secondary)"), rx.heading(WidgetState.stat_visitor_messages.to(str), as_="p", class_name="qp-type-metric qp-tabular"), spacing="0"),
                    padding="12px",
                    border_radius="10px",
                    background="var(--qp-surface-subtle)",
                    border="1px solid var(--qp-border)",
                ),
                columns=rx.breakpoints(initial="1", sm="3"),
                spacing="3",
                width="100%",
            ),
        ),
        _section_card(
            "Published Version History",
            rx.cond(
                WidgetState.versions.length() > 0,
                rx.vstack(rx.foreach(WidgetState.versions, _version_row), spacing="2", width="100%"),
                rx.text("Not published yet. Click Publish to create v1.", size="2", color=rx.color("gray", 10)),
            ),
        ),
        _section_card(
            "Lifecycle & Danger Zone",
            rx.hstack(
                rx.button(
                    rx.cond(WidgetState.is_enabled, rx.icon("pause", size=14), rx.icon("play", size=14)),
                    rx.cond(WidgetState.is_enabled, "Disable", "Enable"),
                    variant="soft",
                    color_scheme=rx.cond(WidgetState.is_enabled, "amber", "green"),
                    loading=WidgetState.toggling_enabled,
                    disabled=WidgetState.toggling_enabled | WidgetState.revoking | WidgetState.deleting,
                    on_click=WidgetState.toggle_widget_enabled,
                ),
                rx.button(
                    rx.icon("shield-off", size=14),
                    "Revoke Sessions",
                    variant="soft",
                    color_scheme="red",
                    loading=WidgetState.revoking,
                    disabled=WidgetState.revoking | WidgetState.deleting,
                    on_click=WidgetState.prompt_detail_revoke,
                ),
                rx.spacer(),
                rx.button(
                    rx.icon("trash-2", size=14),
                    "Delete Widget",
                    variant="outline",
                    color_scheme="red",
                    loading=WidgetState.deleting,
                    disabled=WidgetState.deleting,
                    on_click=WidgetState.prompt_detail_delete,
                ),
                width="100%",
                wrap="wrap",
                spacing="2",
            ),
        ),
        spacing="4",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Separate Right-Side Device-Mockup Live Preview Panel
# ---------------------------------------------------------------------------

def _demo_website_backdrop() -> rx.Component:
    return rx.box(
        rx.box(
            rx.text("Acme Docs", weight="bold", size="1"),
            rx.hstack(rx.text("Docs", size="1"), rx.text("Pricing", size="1"), rx.text("Login", size="1"), spacing="2"),
            class_name="rag-demo-nav",
        ),
        rx.box(
            rx.box("DEMO WEBSITE", class_name="rag-demo-pill"),
            rx.el.p("Build faster with instant answers", class_name="rag-demo-h"),
            rx.el.p("Your embedded widget floats cleanly over any external site.", class_name="rag-demo-p"),
            class_name="rag-demo-hero",
        ),
        rx.box(
            rx.box(rx.box(class_name="rag-demo-bar", width="60%"), rx.box(class_name="rag-demo-bar", width="90%"), rx.box(class_name="rag-demo-bar", width="75%"), class_name="rag-demo-card"),
            rx.box(rx.box(class_name="rag-demo-bar", width="55%"), rx.box(class_name="rag-demo-bar", width="85%"), rx.box(class_name="rag-demo-bar", width="65%"), class_name="rag-demo-card"),
            class_name="rag-demo-cards",
        ),
        position="absolute",
        inset="0",
        pointer_events="none",
        z_index="1",
        custom_attrs={"aria-hidden": "true"},
    )


_PREVIEW_SIZE_OPTIONS = [
    ("desktop", "Desktop", "monitor"),
    ("laptop", "Laptop", "laptop"),
    ("tablet", "Tablet", "tablet"),
    ("mobile", "Mobile", "smartphone"),
]


def _widget_size_selector() -> rx.Component:
    return rx.vstack(
        rx.text("Widget Size", class_name="qp-type-label", color="var(--qp-text-secondary)"),
        rx.box(
            *[
                rx.el.button(
                    rx.icon(icon_name, size=18),
                    rx.text(label, class_name="qp-type-caption"),
                    type="button",
                    on_click=WidgetState.set_preview_mode(mode_key),
                    class_name=rx.cond(
                        WidgetState.preview_mode == mode_key,
                        "qp-widget-size-card qp-widget-size-card-active",
                        "qp-widget-size-card",
                    ),
                    custom_attrs={"aria-pressed": rx.cond(WidgetState.preview_mode == mode_key, "true", "false")},
                )
                for mode_key, label, icon_name in _PREVIEW_SIZE_OPTIONS
            ],
            class_name="qp-widget-size-grid",
        ),
        spacing="2",
        width="100%",
        align="start",
    )


def _preview_device_stage(*, iframe_id: str) -> rx.Component:
    is_mobile = WidgetState.preview_mode == "mobile"
    is_tablet = WidgetState.preview_mode == "tablet"
    is_laptop = WidgetState.preview_mode == "laptop"
    is_desktop = WidgetState.preview_mode == "desktop"

    frame_width = rx.match(
        WidgetState.preview_mode,
        ("mobile", "290px"),
        ("tablet", "352px"),
        ("laptop", "384px"),
        "100%",
    )
    frame_height = rx.match(
        WidgetState.preview_mode,
        ("mobile", "500px"),
        ("tablet", "450px"),
        ("laptop", "420px"),
        "440px",
    )
    bezel_padding = rx.match(
        WidgetState.preview_mode,
        ("mobile", "10px 8px 12px"),
        ("tablet", "12px"),
        ("laptop", "10px 10px 8px"),
        "10px 10px 14px",
    )
    bezel_radius = rx.match(
        WidgetState.preview_mode,
        ("mobile", "28px"),
        ("tablet", "18px"),
        ("laptop", "12px 12px 2px 2px"),
        "12px",
    )

    iframe_node = rx.el.iframe(
        id=iframe_id,
        class_name="qp-widget-preview-frame",
        src=WidgetState.preview_iframe_url,
        title="Live Widget Preview",
        sandbox="allow-scripts allow-same-origin",
        referrer_policy="strict-origin",
        on_mount=WidgetState.sync_preview,
        style={
            "position": "absolute",
            "inset": "0",
            "width": "100%",
            "height": "100%",
            "border": "0",
            "background": "transparent",
            "z_index": "2",
        },
    )

    return rx.center(
        rx.vstack(
            rx.box(
                rx.cond(
                    is_mobile,
                    rx.box(width="74px", height="6px", border_radius="999px", background="#3f3f46", margin="0 auto 6px"),
                ),
                rx.cond(
                    is_tablet,
                    rx.box(width="6px", height="6px", border_radius="999px", background="#52525b", margin="0 auto 6px"),
                ),
                rx.box(
                    _demo_website_backdrop(),
                    iframe_node,
                    class_name="rag-device-stage",
                    height=frame_height,
                    border_radius=rx.cond(is_mobile, "18px", "6px"),
                ),
                padding=bezel_padding,
                border_radius=bezel_radius,
                background="#18181b",
                border="1px solid #3f3f46",
                box_shadow="0 16px 36px -14px rgba(0, 0, 0, 0.55)",
                width="100%",
                box_sizing="border-box",
            ),
            rx.cond(
                is_laptop,
                rx.box(rx.box(class_name="rag-laptop-notch"), class_name="rag-laptop-base"),
            ),
            rx.cond(
                is_desktop,
                rx.vstack(
                    rx.box(class_name="rag-monitor-stand"),
                    rx.box(class_name="rag-monitor-foot"),
                    spacing="0",
                    width="100%",
                    align="center",
                ),
            ),
            spacing="0",
            width=frame_width,
            max_width="100%",
            transition="width 0.2s ease",
        ),
        width="100%",
        max_width="100%",
        padding_y="4px",
        overflow_x="hidden",
    )


def _desktop_preview_panel() -> rx.Component:
    return rx.box(
        rx.hstack(
            rx.hstack(
                rx.icon("eye", size=16, color="var(--qp-link)"),
                rx.heading("Live Preview", as_="h2", class_name="qp-type-h4", color="var(--qp-text)"),
                rx.badge("Draft", size="1", color_scheme="jade", variant="soft", radius="full"),
                spacing="2",
                align="center",
                min_width="0",
            ),
            rx.spacer(),
            rx.hstack(
                rx.button(
                    rx.cond(WidgetState.preview_open, rx.icon("minimize-2", size=13), rx.icon("maximize-2", size=13)),
                    rx.cond(WidgetState.preview_open, "Show Launcher", "Open Chat"),
                    size="1",
                    variant="soft",
                    color_scheme="gray",
                    on_click=WidgetState.toggle_preview_open,
                ),
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("refresh-cw", size=13),
                        size="1",
                        variant="soft",
                        color_scheme="gray",
                        aria_label="Sync preview",
                        on_click=WidgetState.sync_preview,
                    ),
                    content="Refresh preview",
                ),
                spacing="2",
                align="center",
                flex_shrink="0",
            ),
            width="100%",
            align="center",
            wrap="wrap",
            spacing="2",
        ),
        _preview_device_stage(iframe_id="rag-widget-preview-frame"),
        _widget_size_selector(),
        class_name="qp-widget-preview-stage",
    )


def _mobile_preview_modal() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.hstack(
                    rx.hstack(
                        rx.icon("eye", size=16, color="var(--qp-link)"),
                        rx.dialog.title("Live Preview", class_name="qp-type-h4", margin="0", color="var(--qp-text)"),
                        rx.badge("Draft", size="1", color_scheme="jade", variant="soft", radius="full"),
                        spacing="2",
                        align="center",
                    ),
                    rx.spacer(),
                    rx.icon_button(
                        rx.icon("x", size=16),
                        size="2",
                        variant="ghost",
                        color_scheme="gray",
                        class_name="qp-widget-preview-close",
                        aria_label="Close preview",
                        on_click=WidgetState.close_preview_panel,
                    ),
                    width="100%",
                    align="center",
                ),
                rx.hstack(
                    rx.button(
                        rx.cond(WidgetState.preview_open, rx.icon("minimize-2", size=13), rx.icon("maximize-2", size=13)),
                        rx.cond(WidgetState.preview_open, "Show Launcher", "Open Chat"),
                        size="1",
                        variant="soft",
                        color_scheme="gray",
                        on_click=WidgetState.toggle_preview_open,
                    ),
                    rx.spacer(),
                    rx.icon_button(
                        rx.icon("refresh-cw", size=13),
                        size="1",
                        variant="soft",
                        color_scheme="gray",
                        aria_label="Sync preview",
                        on_click=WidgetState.sync_preview,
                    ),
                    width="100%",
                    align="center",
                ),
                _preview_device_stage(iframe_id="rag-widget-preview-frame-mobile"),
                _widget_size_selector(),
                spacing="3",
                width="100%",
                min_width="0",
            ),
            class_name="qp-widget-preview-modal",
            width="95vw",
            max_width="560px",
            max_height="90dvh",
            padding="16px",
            overflow_y="auto",
            on_close_auto_focus=rx.call_script(
                "requestAnimationFrame(function(){document.getElementById('qp-widget-preview-trigger')?.focus();})"
            ),
        ),
        open=WidgetState.preview_panel_open,
        on_open_change=WidgetState.set_preview_panel_open,
    )


# ---------------------------------------------------------------------------
# Dedicated Views: /widgets, /widgets/new, /widgets/[widget_id]
# ---------------------------------------------------------------------------

def _widget_list_card(w: WidgetSummary) -> rx.Component:
    is_published_live = (w.status == "published") & w.is_enabled & (w.is_revoked == False)  # noqa: E712
    is_card_busy = WidgetState.busy_card_widget_id == w.id
    return rx.card(
        rx.vstack(
            rx.hstack(
                rx.hstack(
                    rx.box(
                        width="11px",
                        height="11px",
                        border_radius="9999px",
                        background=rx.cond(w.is_revoked | (w.is_enabled == False), rx.color("red", 9), rx.cond(w.status == "published", rx.color("green", 9), w.primary_color)),  # noqa: E712
                        flex_shrink="0",
                    ),
                    rx.heading(w.name, as_="h2", class_name="qp-type-h4", truncate=True),
                    spacing="2",
                    align="center",
                    min_width="0",
                    flex="1",
                ),
                rx.hstack(
                    rx.badge(
                        rx.cond(w.is_revoked, "revoked", rx.cond(w.is_enabled, w.status, "disabled")),
                        size="1",
                        color_scheme=rx.cond(w.is_revoked | (w.is_enabled == False), "red", rx.cond(w.status == "published", "green", "amber")),  # noqa: E712
                        variant="soft",
                        radius="full",
                        flex_shrink="0",
                    ),
                    rx.dropdown_menu.root(
                        rx.dropdown_menu.trigger(
                            rx.icon_button(
                                rx.cond(
                                    is_card_busy,
                                    rx.spinner(size="1"),
                                    rx.icon("ellipsis-vertical", size=16),
                                ),
                                size="2",
                                variant="ghost",
                                color_scheme="gray",
                                cursor="pointer",
                                disabled=is_card_busy,
                                aria_label=f"Actions for {w.name}",
                            )
                        ),
                        rx.dropdown_menu.content(
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("pencil", size=14),
                                    rx.text("Edit"),
                                    spacing="2",
                                    align="center",
                                ),
                                on_click=rx.redirect(f"/widgets/{w.id}?tab=appearance"),
                            ),
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("code", size=14),
                                    rx.text("Copy Embed Code"),
                                    spacing="2",
                                    align="center",
                                ),
                                on_click=WidgetState.copy_widget_embed(w.id),
                            ),
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("copy", size=14),
                                    rx.text("Copy Widget ID"),
                                    spacing="2",
                                    align="center",
                                ),
                                on_click=WidgetState.copy_text(w.public_id, "widget ID"),
                            ),
                            rx.dropdown_menu.separator(),
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.cond(
                                        is_published_live,
                                        rx.icon("eye-off", size=14),
                                        rx.icon("rocket", size=14),
                                    ),
                                    rx.text(rx.cond(is_published_live, "Unpublish", "Publish")),
                                    spacing="2",
                                    align="center",
                                ),
                                on_click=WidgetState.toggle_card_publish(w.id, w.status, w.is_enabled, w.is_revoked),
                            ),
                            rx.dropdown_menu.separator(),
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("shield-off", size=14),
                                    rx.text("Revoke Sessions"),
                                    spacing="2",
                                    align="center",
                                ),
                                color_scheme="red",
                                on_click=WidgetState.prompt_card_revoke(w.id, w.name),
                            ),
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("trash-2", size=14),
                                    rx.text("Delete"),
                                    spacing="2",
                                    align="center",
                                ),
                                color_scheme="red",
                                on_click=WidgetState.prompt_card_delete(w.id, w.name),
                            ),
                            align="end",
                            side_offset=6,
                        ),
                    ),
                    spacing="1",
                    align="center",
                    flex_shrink="0",
                ),
                width="100%",
                align="center",
                spacing="2",
            ),
            rx.text(
                rx.cond(w.description != "", w.description, "No description provided."),
                size="2",
                color=rx.color("gray", 10),
                line_height="1.45",
            ),
            rx.hstack(
                rx.badge(f"{w.document_count} docs", size="1", variant="surface", color_scheme="gray", radius="full"),
                rx.badge(f"{w.origin_count} origins", size="1", variant="surface", color_scheme="gray", radius="full"),
                rx.badge(f"{w.active_session_count} active", size="1", variant="surface", color_scheme="gray", radius="full"),
                rx.cond(w.published_version > 0, rx.badge(f"v{w.published_version}", size="1", variant="soft", color_scheme="jade", radius="full")),
                wrap="wrap",
                spacing="2",
                width="100%",
            ),
            rx.separator(),
            rx.hstack(
                rx.text(w.public_id, size="1", color=rx.color("gray", 9), class_name="rag-code-mono", truncate=True),
                rx.spacer(),
                rx.link(
                    rx.button(
                        rx.icon("settings-2", size=14),
                        "Manage",
                        size="2",
                        variant="soft",
                        color_scheme="jade",
                    ),
                    href=f"/widgets/{w.id}?tab=appearance",
                    underline="none",
                ),
                width="100%",
                align="center",
                spacing="2",
            ),
            spacing="3",
            width="100%",
            align="start",
        ),
        variant="surface",
        width="100%",
        min_width="0",
        box_sizing="border-box",
    )


def widgets_list_page() -> rx.Component:
    """/widgets — shows only the list of available widgets."""
    body = rx.vstack(
        page_header(
            "Embed Widgets",
            "Select a widget to customize, manage origins, preview, or grab its embed script.",
            actions=rx.hstack(
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("refresh-cw", size=15),
                        variant="soft",
                        color_scheme="gray",
                        loading=WidgetState.refreshing,
                        disabled=WidgetState.refreshing,
                        aria_label="Refresh widgets",
                        on_click=WidgetState.refresh_list_and_selected,
                    ),
                    content="Refresh widgets",
                ),
                rx.link(
                    rx.button(rx.icon("plus", size=15), "New Widget", color_scheme="jade"),
                    href="/widgets/new",
                    underline="none",
                ),
                spacing="2",
            ),
        ),
        error_banner(WidgetState.error),
        rx.cond(
            WidgetState.loading & (WidgetState.widgets.length() == 0),
            widget_card_skeleton_grid(),
            rx.cond(
                WidgetState.widgets.length() > 0,
                rx.grid(
                    rx.foreach(WidgetState.widgets, _widget_list_card),
                    columns=rx.breakpoints(initial="1", sm="2", lg="3"),
                    spacing="4",
                    width="100%",
                ),
                rx.card(
                    empty_state(
                        "message-square-code",
                        "No embeddable widgets yet",
                        "Create your first chatbot widget to customize its look, authorize domains, and embed it on any website.",
                        action=rx.link(
                            rx.button(rx.icon("plus", size=15), "Create Your First Widget", color_scheme="jade"),
                            href="/widgets/new",
                            underline="none",
                        ),
                    ),
                    variant="surface",
                    width="100%",
                ),
            ),
        ),
        _revoke_dialog(),
        _delete_dialog(),
        spacing="4",
        class_name="rag-page-safe",
    )
    return app_shell(body, active_nav="widgets")


def _new_doc_row(doc: WidgetDocOption) -> rx.Component:
    return rx.hstack(
        rx.checkbox(
            checked=doc.selected,
            on_change=lambda val: WidgetState.toggle_new_doc_selected(doc.id, val),
            color_scheme="jade",
            flex_shrink="0",
            custom_attrs={"aria-label": doc.name},
        ),
        rx.vstack(
            rx.text(doc.name, size="2", weight="medium", color=rx.color("gray", 12), truncate=True, width="100%"),
            rx.hstack(
                rx.text(f"{doc.source_type} · {doc.chunk_count} chunks · {doc.state}", size="1", color=rx.color("gray", 10)),
                rx.cond(
                    doc.public_approved,
                    rx.badge("Public Approved", size="1", variant="soft", color_scheme="green"),
                    rx.badge("Private", size="1", variant="surface", color_scheme="gray"),
                ),
                spacing="2",
                align="center",
                wrap="wrap",
            ),
            spacing="0",
            align="start",
            min_width="0",
            flex="1",
        ),
        _doc_classification_select(doc),
        width="100%",
        align="center",
        spacing="3",
        padding="10px 12px",
        border_radius="10px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        min_width="0",
        wrap="wrap",
    )


def widget_new_page() -> rx.Component:
    """/widgets/new — dedicated page to create a new embeddable widget."""
    breadcrumb = rx.link(
        rx.hstack(
            rx.icon("arrow-left", size=14),
            rx.text("Back to Embed Widgets", size="2"),
            spacing="1",
            align="center",
            color=rx.color("gray", 10),
        ),
        href="/widgets",
        underline="none",
    )
    body = rx.vstack(
        page_header(
            "Create New Widget",
            "Set up your chatbot widget name, initial knowledge base sources, and local dev access.",
            breadcrumb=breadcrumb,
        ),
        error_banner(WidgetState.error),
        _section_card(
            "Widget Details",
            rx.grid(
                form_field(
                    "Widget Name",
                    qp_input(
                        placeholder="e.g. Support Assistant",
                        value=WidgetState.new_widget_name,
                        on_change=WidgetState.set_new_widget_name,
                        max_length=120,
                        disabled=WidgetState.creating,
                    ),
                ),
                form_field(
                    "Description (optional)",
                    qp_input(
                        placeholder="Where will this widget be embedded?",
                        value=WidgetState.new_widget_desc,
                        on_change=WidgetState.set_new_widget_desc,
                        max_length=400,
                        disabled=WidgetState.creating,
                    ),
                ),
                columns=rx.breakpoints(initial="1", sm="2"),
                spacing="3",
                width="100%",
            ),
            _switch_row(
                "Allow localhost origins for local testing",
                WidgetState.new_allow_localhost_dev,
                WidgetState.set_new_allow_localhost_dev,
                tip="Permits http://localhost:* and http://127.0.0.1:* during development. Keep OFF in production.",
            ),
        ),
        _section_card(
            "Initial Knowledge Base Documents",
            rx.text(
                "Select one or more documents and choose their level (L0 Public, L1 Internal, L2 Confidential).",
                size="1",
                color=rx.color("gray", 10),
            ),
            rx.cond(
                WidgetState.new_available_docs.length() > 0,
                rx.vstack(
                    _bulk_doc_toolbar(is_new=True),
                    rx.grid(
                        rx.foreach(WidgetState.new_available_docs, _new_doc_row),
                        columns=rx.breakpoints(initial="1", md="2"),
                        spacing="2",
                        width="100%",
                    ),
                    spacing="2",
                    width="100%",
                ),
                rx.text("No documents uploaded yet. You can attach documents later inside widget settings.", size="2", color=rx.color("gray", 10)),
            ),
        ),
        rx.hstack(
            rx.link(
                rx.button("Cancel", variant="soft", color_scheme="gray", disabled=WidgetState.creating),
                href="/widgets",
                underline="none",
            ),
            rx.button(
                rx.icon("plus", size=15),
                "Create Widget",
                color_scheme="jade",
                loading=WidgetState.creating,
                disabled=WidgetState.creating,
                on_click=WidgetState.create_new_widget,
            ),
            spacing="2",
            justify="end",
            width="100%",
        ),
        spacing="4",
        class_name="rag-page-safe",
    )
    return app_shell(body, active_nav="widgets")


def widget_detail_page() -> rx.Component:
    """/widgets/[widget_id] — full-bleed two-column Widget Studio driven by nested sidebar sections."""
    breadcrumb = rx.hstack(
        rx.link(
            "Embed Widgets",
            href="/widgets",
            class_name="qp-type-body-sm",
            color="var(--qp-text-secondary)",
            underline="hover",
        ),
        rx.text("/", class_name="qp-type-body-sm", color="var(--qp-text-muted)"),
        rx.text(
            rx.cond(WidgetState.widget_name != "", WidgetState.widget_name, "Widget"),
            class_name="qp-type-body-sm",
            weight="medium",
            color="var(--qp-text)",
            truncate=True,
        ),
        spacing="2",
        align="center",
        min_width="0",
    )

    studio_header = rx.box(
        rx.hstack(
            rx.vstack(
                breadcrumb,
                rx.hstack(
                    rx.heading(
                        WidgetState.active_section_title,
                        as_="h1",
                        class_name="qp-type-h1",
                        color="var(--qp-text)",
                    ),
                    rx.badge(
                        rx.cond(WidgetState.is_revoked, "revoked", rx.cond(~WidgetState.is_enabled, "disabled", WidgetState.status)),
                        color_scheme=rx.cond(WidgetState.is_revoked | ~WidgetState.is_enabled, "red", rx.cond(WidgetState.status == "published", "green", "amber")),
                        variant="soft",
                        radius="full",
                    ),
                    rx.cond(
                        WidgetState.has_unpublished_changes,
                        rx.badge("Draft modified", color_scheme="jade", variant="outline", radius="full"),
                    ),
                    spacing="2",
                    align="center",
                    wrap="wrap",
                ),
                rx.hstack(
                    rx.text(
                        WidgetState.active_section_subtitle,
                        class_name="qp-type-body-sm",
                        color="var(--qp-text-secondary)",
                    ),
                    rx.text("·", class_name="qp-type-caption", color="var(--qp-text-muted)", display=["none", "inline", "inline"]),
                    rx.text(
                        rx.cond(
                            WidgetState.published_version > 0,
                            f"Live v{WidgetState.published_version} · {WidgetState.published_at}",
                            "Not yet published to live sites",
                        ),
                        class_name="qp-type-caption",
                        color="var(--qp-text-muted)",
                    ),
                    spacing="2",
                    align="center",
                    wrap="wrap",
                ),
                spacing="1",
                align="start",
                min_width="0",
                flex="1",
            ),
            rx.flex(
                rx.button(
                    rx.icon("eye", size=14),
                    "Preview",
                    id="qp-widget-preview-trigger",
                    variant="outline",
                    color_scheme="jade",
                    size="2",
                    class_name="qp-widget-preview-mobile-btn",
                    on_click=WidgetState.open_preview_panel,
                ),
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("refresh-cw", size=15),
                        variant="soft",
                        color_scheme="gray",
                        size="2",
                        loading=WidgetState.refreshing,
                        disabled=WidgetState.refreshing,
                        aria_label="Reload widget",
                        on_click=WidgetState.refresh_detail,
                    ),
                    content="Reload widget",
                ),
                rx.button(
                    rx.icon("save", size=14),
                    "Save Draft",
                    variant="outline",
                    color_scheme="gray",
                    size="2",
                    loading=WidgetState.saving,
                    disabled=WidgetState.saving | WidgetState.publishing | WidgetState.deleting,
                    on_click=WidgetState.save_draft,
                    style={"border": "1.5px solid var(--qp-border-control)"},
                ),
                rx.button(
                    rx.icon("rocket", size=14),
                    "Publish",
                    color_scheme="jade",
                    size="2",
                    class_name="qp-primary-btn",
                    loading=WidgetState.publishing,
                    disabled=WidgetState.publishing | WidgetState.saving | WidgetState.deleting,
                    on_click=WidgetState.publish_current,
                ),
                rx.box(theme_menu(), display=["none", "none", "block"]),
                wrap="wrap",
                align="center",
                gap="8px",
                flex_shrink="0",
            ),
            width="100%",
            align="center",
            justify="between",
            wrap="wrap",
            spacing="3",
        ),
        class_name="qp-widget-studio-header",
    )

    active_section_body = rx.match(
        WidgetState.active_tab,
        ("layout", _layout_tab()),
        ("behavior", _behavior_tab()),
        ("knowledge", _knowledge_tab()),
        ("origins", _origins_tab()),
        ("embed", _embed_tab()),
        ("history", _history_tab()),
        _appearance_tab(),
    )

    body = rx.box(
        rx.cond(
            WidgetState.loading & (WidgetState.widget_name == ""),
            rx.vstack(
                rx.cond(
                    WidgetState.error != "",
                    rx.box(error_banner(WidgetState.error), padding_x=["16px", "16px", "24px"], padding_top="14px", width="100%"),
                ),
                widget_detail_skeleton(),
                width="100%",
                height="100%",
                min_height="0",
                spacing="0",
            ),
            rx.fragment(
                studio_header,
                rx.cond(
                    WidgetState.error != "",
                    rx.box(error_banner(WidgetState.error), padding_x=["16px", "16px", "24px"], padding_top="12px", width="100%", flex_shrink="0"),
                ),
                rx.box(
                    rx.box(
                        active_section_body,
                        class_name="qp-widget-studio-settings rag-scroll",
                    ),
                    rx.box(
                        _desktop_preview_panel(),
                        class_name="qp-widget-studio-preview rag-scroll",
                    ),
                    class_name="qp-widget-studio-grid",
                ),
                _mobile_preview_modal(),
            ),
        ),
        _revoke_dialog(),
        _delete_dialog(),
        rx.script(
            "(function(){"
            "if(window.__qpPreviewMqBound)return;"
            "window.__qpPreviewMqBound=true;"
            "var mq=window.matchMedia('(min-width: 1024px)');"
            "var syncClose=function(){if(mq.matches){var btn=document.querySelector('.qp-widget-preview-close');if(btn)btn.click();}};"
            "if(typeof mq.addEventListener==='function'){mq.addEventListener('change',syncClose);}else if(typeof mq.addListener==='function'){mq.addListener(syncClose);}"
            "window.addEventListener('resize',syncClose,{passive:true});"
            "})();"
        ),
        class_name="qp-widget-studio-shell",
    )
    return app_shell(body, active_nav="widget_detail", full_bleed=True)
