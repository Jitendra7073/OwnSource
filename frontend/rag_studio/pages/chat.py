"""Queriport Chat Studio: welcome hero, compact auto-grow active composer, source-grouped citations, thinking accordion, and rich exports."""

from __future__ import annotations

import reflex as rx
from reflex_components_radix.themes.components.checkbox import Checkbox

from rag_studio.components.form_controls import qp_input, qp_textarea
from rag_studio.components.layout import app_shell
from rag_studio.components.ui import (
    api_key_notice,
    brand_mark,
    chat_messages_skeleton,
    error_banner,
    theme_menu,
    thinking_accordion,
)
from rag_studio.state import AppState, AssetItem, ChatMessage, DocumentItem, RequestMarker, SourceCitation, SourceGroup


_ENTER_SEND_SCRIPT = """
(function() {
  if (window.__ragComposerBound) return;
  window.__ragComposerBound = true;
  document.addEventListener('keydown', function(e) {
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
    var el = e.target;
    if (!el || el.tagName !== 'TEXTAREA') return;
    if (!el.classList.contains('rag-native-textarea')) return;
    e.preventDefault();
    var btn = document.getElementById('rag-send-btn');
    if (btn && !btn.disabled) {
      btn.click();
      if (el.classList.contains('rag-compact-textarea')) el.style.height = '36px';
    }
  }, true);
  document.addEventListener('input', function(e) {
    var el = e.target;
    if (!el || el.tagName !== 'TEXTAREA') return;
    if (!el.classList.contains('rag-compact-textarea')) return;
    el.style.height = '36px';
    el.style.height = Math.min(el.scrollHeight, 142) + 'px';
  }, true);

  // Zero-egress local link hovercard (F10): never sends URLs or hostnames to external services.
  var hoverEl = null;

  function hideHover() {
    if (hoverEl) { hoverEl.remove(); hoverEl = null; }
  }
  function positionCard(card, anchor) {
    var r = anchor.getBoundingClientRect();
    var cw = card.getBoundingClientRect().width;
    var ch = 96;
    var left = Math.min(window.innerWidth - cw - 12, Math.max(12, r.left));
    var top = r.bottom + 8;
    if (top + ch > window.innerHeight) top = Math.max(12, r.top - ch - 8);
    card.style.left = left + 'px';
    card.style.top = top + 'px';
  }
  function showHover(anchor) {
    hideHover();
    var href = anchor.getAttribute('href') || '';
    var host = href;
    try { host = new URL(href).hostname; } catch (err) {}

    var card = document.createElement('div');
    card.className = 'rag-link-hovercard';

    var chrome = document.createElement('div');
    chrome.className = 'rag-link-hovercard-chrome';
    var row = document.createElement('div');
    row.className = 'rag-link-hovercard-row';
    var h = document.createElement('span');
    h.className = 'rag-link-hovercard-host';
    h.textContent = host;
    row.appendChild(h);
    chrome.appendChild(row);

    var footer = document.createElement('div');
    footer.className = 'rag-link-hovercard-footer';
    var u = document.createElement('div');
    u.className = 'rag-link-hovercard-url';
    u.textContent = href;
    footer.appendChild(u);

    card.appendChild(chrome);
    card.appendChild(footer);
    document.body.appendChild(card);
    positionCard(card, anchor);
    hoverEl = card;
  }

  document.addEventListener('pointerover', function(e) {
    var a = e.target && e.target.closest ? e.target.closest('.rag-markdown a[href^="http"]') : null;
    if (!a) return;
    a.setAttribute('target', '_blank');
    a.setAttribute('rel', 'noopener noreferrer');
    showHover(a);
  }, true);
  document.addEventListener('pointerout', function(e) {
    var a = e.target && e.target.closest ? e.target.closest('.rag-markdown a[href^="http"]') : null;
    if (a) hideHover();
  }, true);
  document.addEventListener('click', function(e) {
    const marker = e.target.closest('[data-message-target]');
    if (marker) document.getElementById('rag-msg-' + marker.dataset.messageTarget)?.scrollIntoView({block: 'start'});
    var a = e.target && e.target.closest ? e.target.closest('.rag-markdown a[href^="http"]') : null;
    if (!a) return;
    a.setAttribute('target', '_blank');
    a.setAttribute('rel', 'noopener noreferrer');
    hideHover();
  }, true);
  document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') hideHover();
  }, true);
})();
"""


def _source_group_pill(group: SourceGroup) -> rx.Component:
    return rx.el.button(
        rx.hstack(
            rx.box(
                rx.cond(
                    group.source_type == "youtube",
                    rx.icon("video", size=14, color=rx.color("red", 10)),
                    rx.icon("file-text", size=14, color="var(--qp-link)"),
                ),
                padding="6px",
                border_radius="7px",
                background=rx.cond(group.source_type == "youtube", rx.color("red", 3), "var(--qp-surface-selected)"),
                flex_shrink="0",
                display="flex",
                align_items="center",
                justify_content="center",
            ),
            rx.vstack(
                rx.tooltip(
                    rx.text(
                        group.source_name,
                        size="2",
                        weight="medium",
                        color="var(--qp-text)",
                        white_space="nowrap",
                        overflow="hidden",
                        text_overflow="ellipsis",
                        max_width="240px",
                    ),
                    content=group.source_name,
                ),
                rx.text(
                    rx.cond(
                        group.excerpt_count == 1,
                        "1 passage used",
                        f"{group.excerpt_count} passages used",
                    ),
                    size="1",
                    color="var(--qp-text-muted)",
                    line_height="1.2",
                    class_name="qp-tabular",
                ),
                spacing="0",
                align="start",
                min_width="0",
            ),
            rx.icon("chevron-right", size=14, color="var(--qp-text-muted)", flex_shrink="0"),
            spacing="3",
            align="center",
        ),
        type="button",
        padding="10px 14px",
        border_radius="12px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        color="inherit",
        font_family="inherit",
        text_align="left",
        display="inline-flex",
        align_items="center",
        width="fit-content",
        max_width="100%",
        cursor="pointer",
        on_click=AppState.open_source_group_modal(group),
        _hover={"background": "var(--qp-surface-hover)", "border_color": "var(--qp-focus)"},
        transition="background 0.12s ease, border-color 0.12s ease",
    )


def _excerpt_card(cit: SourceCitation) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.hstack(
                rx.badge(f"Passage {cit.index}", size="1", variant="soft", color_scheme="jade", radius="full"),
                rx.cond(cit.page_label != "", rx.badge(cit.page_label, size="1", variant="surface", color_scheme="gray", radius="full")),
                rx.spacer(),
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("copy", size=13),
                        size="1",
                        variant="ghost",
                        color_scheme="gray",
                        on_click=AppState.copy_text(cit.content, "Passage copied"),
                        aria_label="Copy passage",
                    ),
                    content="Copy passage",
                ),
                width="100%",
                align="center",
                spacing="2",
            ),
            rx.text(cit.content, size="2", white_space="pre-wrap", line_height="1.68", color=rx.color("gray", 12)),
            spacing="2",
            width="100%",
        ),
        padding="14px 16px",
        border_radius="10px",
        border_left="3px solid var(--qp-border-control)",
        background=rx.color("gray", 2),
        border_top=f"1px solid {rx.color('gray', 4)}",
        border_right=f"1px solid {rx.color('gray', 4)}",
        border_bottom=f"1px solid {rx.color('gray', 4)}",
        width="100%",
    )


def _citation_modal() -> rx.Component:
    grp = AppState.inspected_source_group
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.hstack(
                    rx.hstack(
                        rx.box(
                            rx.cond(
                                grp.source_type == "youtube",
                                rx.icon("video", size=18, color=rx.color("red", 10)),
                                rx.icon("file-text", size=18, color="var(--qp-link)"),
                            ),
                            padding="9px",
                            border_radius="10px",
                            background=rx.cond(grp.source_type == "youtube", rx.color("red", 3), "var(--qp-surface-selected)"),
                            flex_shrink="0",
                        ),
                        rx.vstack(
                            rx.dialog.title(grp.source_name, margin="0", size="4"),
                            rx.text(
                                rx.cond(
                                    grp.excerpt_count == 1,
                                    "1 passage used to build this answer",
                                    f"{grp.excerpt_count} passages used to build this answer",
                                ),
                                size="1",
                                color=rx.color("gray", 10),
                            ),
                            spacing="0",
                            align="start",
                        ),
                        align="center",
                        spacing="3",
                    ),
                    rx.spacer(),
                    rx.dialog.close(rx.icon_button(rx.icon("x", size=16), variant="ghost", size="1", color_scheme="gray", aria_label="Close")),
                    width="100%",
                    align="start",
                ),
                rx.text(
                    "These are the exact sections retrieved from your document to ground the response above.",
                    size="2",
                    color=rx.color("gray", 10),
                ),
                rx.box(
                    rx.vstack(
                        rx.foreach(grp.excerpts, _excerpt_card),
                        spacing="3",
                        width="100%",
                    ),
                    max_height="420px",
                    overflow_y="auto",
                    width="100%",
                    padding_right="4px",
                    class_name="rag-scroll",
                ),
                rx.hstack(
                    rx.link(
                        rx.button(rx.icon("external-link", size=14), "Open full document", size="2", variant="soft", color_scheme="gray"),
                        href=f"/documents/{grp.document_id}",
                        on_click=AppState.close_citation_modal(False),
                    ),
                    rx.spacer(),
                    rx.button("Done", size="2", color_scheme="jade", on_click=AppState.close_citation_modal(False)),
                    width="100%",
                    align="center",
                    padding_top="4px",
                ),
                spacing="3",
                width="100%",
            ),
            max_width="680px",
        ),
        open=AppState.citation_modal_open,
        on_open_change=AppState.close_citation_modal,
    )


def _source_picker_row(doc: DocumentItem) -> rx.Component:
    selected = AppState.selected_doc_ids.contains(doc.id)
    return rx.el.label(
        Checkbox.create(
            checked=selected,
            on_change=lambda _v: AppState.toggle_doc_selection(doc.id),
            color_scheme="jade",
        ),
        rx.cond(
            doc.source_type == "youtube",
            rx.icon("video", size=15, color=rx.color("red", 10), flex_shrink="0"),
            rx.icon("file-text", size=15, color="var(--qp-link)", flex_shrink="0"),
        ),
        rx.vstack(
            rx.text(doc.name, size="2", weight="medium", color=rx.color("gray", 12), truncate=True),
            rx.text(
                rx.cond(doc.source_type == "youtube", "YouTube video", "Uploaded document"),
                size="1",
                color=rx.color("gray", 10),
            ),
            spacing="0",
            align="start",
            min_width="0",
            flex="1",
        ),
        width="100%",
        padding_x="12px",
        padding_y="9px",
        border_radius="10px",
        background=rx.cond(selected, "var(--qp-surface-selected)", "transparent"),
        border=rx.cond(selected, "1px solid var(--qp-focus)", "1px solid var(--qp-border-control)"),
        display="flex",
        align_items="center",
        gap="12px",
        cursor="pointer",
        key=doc.id,
        _hover={"background": rx.cond(selected, "var(--qp-surface-selected)", rx.color("gray", 3))},
        transition="background 0.12s ease",
    )


def _source_picker_modal() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.hstack(
                    rx.vstack(
                        rx.dialog.title("Select sources", margin="0"),
                        rx.text("Choose which documents or videos Queriport should answer from.", class_name="qp-type-caption", color="var(--qp-text-secondary)"),
                        spacing="1",
                        align="start",
                    ),
                    rx.spacer(),
                    rx.dialog.close(rx.icon_button(rx.icon("x", size=16), variant="ghost", size="1", color_scheme="gray", aria_label="Close")),
                    width="100%",
                    align="start",
                ),
                rx.hstack(
                    qp_input(
                        value=AppState.source_search,
                        on_change=AppState.set_source_search,
                        placeholder="Search your sources…",
                        aria_label="Search your sources",
                        leading_icon="search",
                        size="2",
                        flex="1",
                    ),
                    rx.button("Select all", size="2", variant="soft", color_scheme="jade", on_click=AppState.select_all_ready_docs),
                    rx.button("Clear", size="2", variant="soft", color_scheme="gray", on_click=AppState.clear_doc_selection),
                    width="100%",
                    align="center",
                    spacing="2",
                    wrap="wrap",
                ),
                rx.box(
                    rx.cond(
                        AppState.filtered_eligible_documents.length() > 0,
                        rx.vstack(
                            rx.foreach(AppState.filtered_eligible_documents, _source_picker_row),
                            spacing="2",
                            width="100%",
                        ),
                        rx.center(
                            rx.vstack(
                                rx.icon("folder-open", size=22, color=rx.color("gray", 9)),
                                rx.text("No matching ready sources found.", size="2", color=rx.color("gray", 10)),
                                rx.link(
                                    rx.button(rx.icon("upload", size=13), "Upload a document", size="1", variant="soft", color_scheme="jade"),
                                    href="/documents/upload",
                                    on_click=AppState.close_source_modal(False),
                                ),
                                spacing="2",
                                align="center",
                                padding_y="28px",
                            ),
                            width="100%",
                        ),
                    ),
                    max_height="340px",
                    overflow_y="auto",
                    width="100%",
                    class_name="rag-scroll",
                ),
                rx.hstack(
                    rx.badge(
                        rx.cond(
                            AppState.selected_doc_count == 1,
                            "1 source selected",
                            f"{AppState.selected_doc_count} sources selected",
                        ),
                        variant="soft",
                        color_scheme="jade",
                    ),
                    rx.spacer(),
                    rx.button("Done", color_scheme="jade", size="2", on_click=AppState.close_source_modal(False)),
                    width="100%",
                    align="center",
                ),
                spacing="3",
                width="100%",
            ),
            max_width="560px",
        ),
        open=AppState.source_modal_open,
        on_open_change=AppState.close_source_modal,
    )


def _composer_options_menu() -> rx.Component:
    return rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.icon_button(
                rx.icon("plus", size=17),
                size="2",
                variant="soft",
                color_scheme="gray",
                radius="full",
                aria_label="Composer options",
                cursor="pointer",
            )
        ),
        rx.dropdown_menu.content(
            rx.dropdown_menu.item(
                rx.hstack(rx.icon("layers", size=14, color="var(--qp-link)"), rx.text("Sources"), spacing="2", align="center"),
                on_click=AppState.open_source_modal,
            ),
            rx.dropdown_menu.separator(),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("paperclip", size=14), rx.text("Upload file"), spacing="2", align="center"),
                    href="/documents/upload",
                    underline="none",
                    color=rx.color("gray", 12),
                    width="100%",
                )
            ),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("video", size=14), rx.text("Import YouTube"), spacing="2", align="center"),
                    href="/documents/youtube",
                    underline="none",
                    color=rx.color("gray", 12),
                    width="100%",
                )
            ),
            side="top",
            align="start",
            width="200px",
        ),
    )


def _source_count_caption() -> rx.Component:
    return rx.hstack(
        rx.text(
            rx.cond(
                AppState.selected_doc_count > 0,
                rx.cond(
                    AppState.selected_doc_count == 1,
                    "Using 1 active source",
                    f"Using {AppState.selected_doc_count} active sources",
                ),
                "No sources selected",
            ),
            size="1",
            color=rx.color("gray", 9),
        ),
        rx.text("·", size="1", color=rx.color("gray", 8)),
        rx.text("Enter to send · Shift+Enter for new line", size="1", color=rx.color("gray", 9), display=["none", "inline", "inline"]),
        spacing="2",
        align="center",
        justify="center",
        wrap="wrap",
    )


def _hero_composer_card() -> rx.Component:
    """Queriport welcome composer card (used only before the first message)."""
    return rx.box(
        rx.vstack(
            rx.vstack(
                rx.el.textarea(
                    placeholder="Ask me anything…",
                    custom_attrs={"aria-label": "Ask Queriport"},
                    value=AppState.chat_input,
                    on_change=AppState.set_chat_input,
                    rows="2",
                    max_length=4000,
                    class_name="rag-native-textarea rag-hero-textarea",
                ),
                rx.hstack(
                    _composer_options_menu(),
                    rx.spacer(),
                    rx.icon_button(
                        rx.cond(AppState.is_thinking, rx.spinner(size="2"), rx.icon("arrow-up", size=16)),
                        id="rag-send-btn",
                        size="2",
                        radius="full",
                        color_scheme="jade",
                        class_name="rag-new-chat-btn",
                        disabled=AppState.is_thinking | AppState.is_typing | (AppState.chat_input.strip() == ""),
                        on_click=AppState.send_chat_message,
                        aria_label="Send message",
                    ),
                    width="100%",
                    align="center",
                ),
                spacing="3",
                padding="14px 16px 12px 16px",
                width="100%",
            ),
            rx.hstack(
                rx.hstack(
                    rx.icon("layers", size=13, color="var(--qp-link)"),
                    rx.text(
                        rx.cond(
                            AppState.selected_doc_count > 0,
                            rx.cond(
                                AppState.selected_doc_count == 1,
                                "1 active source ready",
                                f"{AppState.selected_doc_count} active sources ready",
                            ),
                            "Select sources to ground your answers",
                        ),
                        size="1",
                        weight="medium",
                        color=rx.color("gray", 11),
                    ),
                    spacing="2",
                    align="center",
                ),
                rx.spacer(),
                rx.button(
                    "Sources",
                    rx.icon("chevron-right", size=13),
                    size="1",
                    variant="ghost",
                    color_scheme="jade",
                    on_click=AppState.open_source_modal,
                ),
                width="100%",
                padding_x="16px",
                padding_y="9px",
                border_top=f"1px solid {rx.color('gray', 4)}",
                background=rx.color("gray", 2),
                align="center",
            ),
            spacing="0",
            width="100%",
        ),
        width="100%",
        max_width="760px",
        margin_x="auto",
        border_radius="20px",
        border=f"1px solid {rx.color('gray', 5)}",
        background=rx.color("gray", 1),
        overflow="hidden",
        class_name="rag-composer-shell",
    )


def _compact_composer_bar() -> rx.Component:
    """ChatGPT-style single-row auto-growing composer (1 -> 6 rows -> scroll) for active conversations."""
    return rx.box(
        rx.hstack(
            _composer_options_menu(),
            rx.box(
                rx.el.textarea(
                    placeholder="Ask a follow-up…",
                    custom_attrs={"aria-label": "Ask a follow-up"},
                    value=AppState.chat_input,
                    on_change=AppState.set_chat_input,
                    rows="1",
                    max_length=4000,
                    class_name="rag-native-textarea rag-compact-textarea",
                ),
                flex="1",
                min_width="0",
            ),
            rx.icon_button(
                rx.cond(AppState.is_thinking, rx.spinner(size="2"), rx.icon("arrow-up", size=16)),
                id="rag-send-btn",
                size="2",
                radius="full",
                color_scheme="jade",
                class_name="rag-new-chat-btn",
                disabled=AppState.is_thinking | AppState.is_typing | (AppState.chat_input.strip() == ""),
                on_click=AppState.send_chat_message,
                aria_label="Send message",
                flex_shrink="0",
            ),
            width="100%",
            align="end",
            spacing="2",
            padding="8px 10px",
        ),
        width="100%",
        max_width="760px",
        margin_x="auto",
        border_radius="24px",
        border=f"1px solid {rx.color('gray', 5)}",
        background=rx.color("gray", 1),
        class_name="rag-composer-shell",
    )


def _starter_card(icon_name: str, title: str, description: str, prompt: str) -> rx.Component:
    return rx.el.button(
        rx.vstack(
            rx.icon(icon_name, size=18, color="var(--qp-text-secondary)"),
            rx.text(title, size="2", weight="bold", color="var(--qp-text)"),
            rx.text(description, size="1", color="var(--qp-text-secondary)", line_height="1.5"),
            spacing="2",
            align="start",
        ),
        type="button",
        padding="18px",
        border_radius="16px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        color="inherit",
        font_family="inherit",
        text_align="left",
        width="100%",
        cursor="pointer",
        class_name="rag-starter-card",
        on_click=AppState.use_starter_prompt(prompt),
    )


def _request_dot_item(marker: RequestMarker) -> rx.Component:
    return rx.hover_card.root(
        rx.hover_card.trigger(
            rx.el.button(
                rx.box(
                    class_name=rx.cond(marker.is_latest, "rag-nav-dot-latest", "rag-nav-dot"),
                ),
                padding_y="4px",
                padding_x="6px",
                cursor="pointer",
                custom_attrs={"data-message-target": marker.msg_id},
                aria_label=marker.question,
            )
        ),
        rx.hover_card.content(
            rx.vstack(
                rx.text(marker.question, size="2", weight="bold", color=rx.color("gray", 12), line_height="1.35"),
                rx.text(marker.answer_preview, size="1", color=rx.color("gray", 10), line_height="1.45"),
                rx.hstack(
                    rx.text(f"{marker.index} of {marker.total}", size="1", color=rx.color("gray", 9)),
                    rx.spacer(),
                    rx.text(marker.created_at, size="1", color=rx.color("gray", 9)),
                    width="100%",
                    align="center",
                    padding_top="2px",
                ),
                spacing="2",
                align="start",
                width="100%",
            ),
            side="right",
            align="center",
            width="280px",
        ),
        open_delay=120,
        close_delay=80,
    )


def _request_dot_rail() -> rx.Component:
    return rx.cond(
        AppState.request_markers.length() > 1,
        rx.box(
            rx.vstack(
                rx.foreach(AppState.request_markers, _request_dot_item),
                spacing="0",
                align="center",
            ),
            position="absolute",
            left="10px",
            top="50%",
            transform="translateY(-50%)",
            max_height="68%",
            overflow_y="auto",
            z_index="15",
            display=["none", "none", "flex"],
            class_name="rag-dot-rail",
        ),
    )


def _scroll_controls() -> rx.Component:
    return rx.vstack(
        rx.tooltip(
            rx.icon_button(
                rx.icon("chevron-up", size=15),
                size="2",
                variant="surface",
                color_scheme="gray",
                radius="full",
                class_name="rag-scroll-fab",
                aria_label="Scroll to top",
                cursor="pointer",
                on_click=rx.call_script(
                    "document.getElementById('rag-chat-scroll')?.scrollTo({top: 0, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'})"
                ),
            ),
            content="Scroll to top",
            side="left",
        ),
        rx.tooltip(
            rx.icon_button(
                rx.icon("chevron-down", size=15),
                size="2",
                variant="surface",
                color_scheme="gray",
                radius="full",
                class_name="rag-scroll-fab",
                aria_label="Scroll to bottom",
                cursor="pointer",
                on_click=rx.call_script(
                    "(function(){var el=document.getElementById('rag-chat-scroll');if(el)el.scrollTo({top:el.scrollHeight,behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});})()"
                ),
            ),
            content="Scroll to bottom",
            side="left",
        ),
        position="absolute",
        right="16px",
        bottom="16px",
        spacing="2",
        z_index="15",
    )


def _user_message_bubble(msg: ChatMessage) -> rx.Component:
    is_editing = AppState.editing_message_id == msg.id
    return rx.hstack(
        rx.spacer(),
        rx.vstack(
            rx.cond(
                is_editing,
                rx.box(
                    rx.vstack(
                        qp_textarea(
                            value=AppState.editing_content,
                            on_change=AppState.set_editing_content,
                            rows="3",
                            width="100%",
                            aria_label="Edit message",
                        ),
                        rx.hstack(
                            rx.button("Cancel", size="1", variant="soft", color_scheme="gray", on_click=AppState.cancel_edit),
                            rx.button(
                                rx.icon("send", size=12),
                                "Save & re-run",
                                size="1",
                                color_scheme="jade",
                                loading=AppState.rewinding_message_id == msg.id,
                                disabled=AppState.is_thinking | AppState.is_typing | (AppState.rewinding_message_id == msg.id),
                                on_click=AppState.save_edit_and_resend,
                            ),
                            spacing="2",
                            justify="end",
                            width="100%",
                        ),
                        spacing="2",
                        width="100%",
                    ),
                    padding="12px",
                    border_radius="16px",
                    background="var(--qp-surface-selected)",
                    border=f"1px solid var(--qp-border-control)",
                    width=["100%", "460px", "540px"],
                ),
                rx.box(
                    rx.text(msg.content, class_name="qp-type-chat", white_space="pre-wrap", color="var(--qp-text)"),
                    padding_x="16px",
                    padding_y="11px",
                    border_radius="18px 18px 4px 18px",
                    class_name="qp-user-bubble",
                    max_width="600px",
                ),
            ),
            rx.cond(
                ~is_editing,
                rx.hstack(
                    rx.tooltip(
                        rx.icon_button(
                            rx.cond(
                                AppState.copied_message_id == msg.id,
                                rx.icon("check-check", size=13),
                                rx.icon("copy", size=13),
                            ),
                            size="1",
                            variant="ghost",
                            color_scheme=rx.cond(AppState.copied_message_id == msg.id, "green", "gray"),
                            aria_label="Copy question",
                            on_click=AppState.copy_message_text(msg.id, msg.content, "Question copied"),
                        ),
                        content=rx.cond(AppState.copied_message_id == msg.id, "Copied", "Copy question"),
                    ),
                    rx.tooltip(
                        rx.icon_button(
                            rx.icon("pencil", size=13),
                            size="1",
                            variant="ghost",
                            color_scheme="gray",
                            aria_label="Edit & re-run",
                            on_click=AppState.start_edit_message(msg.id, msg.content),
                        ),
                        content="Edit & re-run",
                    ),
                    spacing="2",
                    align="center",
                    justify="end",
                    padding_top="4px",
                ),
            ),
            spacing="1",
            align="end",
            max_width="88%",
        ),
        width="100%",
        id=f"rag-msg-{msg.id}",
        class_name="rag-msg-enter",
    )


def _asset_card(asset: AssetItem) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.cond(
                asset.unavailable | (asset.url == ""),
                rx.center(
                    rx.vstack(
                        rx.icon("image-off", size=22, color=rx.color("gray", 8)),
                        rx.text("Image unavailable", size="1", color=rx.color("gray", 9)),
                        spacing="1",
                        align="center",
                    ),
                    width="100%",
                    height="140px",
                    border_radius="8px",
                    background=rx.color("gray", 3),
                ),
                rx.box(
                    rx.image(
                        src=asset.url,
                        alt=asset.title,
                        width="100%",
                        height="140px",
                        object_fit="contain",
                        border_radius="8px",
                        background=rx.color("gray", 1),
                    ),
                    width="100%",
                    cursor="pointer",
                    on_click=AppState.open_asset_lightbox(asset),
                ),
            ),
            rx.vstack(
                rx.hstack(
                    rx.badge(asset.asset_type, size="1", variant="soft", color_scheme="jade", radius="full"),
                    rx.cond(
                        asset.page_label != "",
                        rx.badge(asset.page_label, size="1", variant="surface", color_scheme="gray", radius="full"),
                    ),
                    spacing="1",
                    wrap="wrap",
                ),
                rx.text(asset.title, size="2", weight="medium", color=rx.color("gray", 12), truncate=True, width="100%"),
                rx.text(asset.document_name, size="1", color=rx.color("gray", 9), truncate=True, width="100%"),
                spacing="1",
                align="start",
                width="100%",
            ),
            rx.cond(
                ~asset.unavailable & (asset.download_url != ""),
                rx.hstack(
                    rx.button(
                        rx.icon("maximize-2", size=12),
                        "View",
                        size="1",
                        variant="soft",
                        color_scheme="gray",
                        on_click=AppState.open_asset_lightbox(asset),
                    ),
                    rx.spacer(),
                    rx.link(
                        rx.button(rx.icon("download", size=12), "Download", size="1", variant="soft", color_scheme="jade"),
                        href=asset.download_url,
                        is_external=True,
                    ),
                    width="100%",
                    align="center",
                ),
            ),
            spacing="2",
            width="100%",
        ),
        padding="10px",
        border_radius="12px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        class_name="rag-asset-card",
    )


def _asset_lightbox_modal() -> rx.Component:
    a = AppState.active_asset
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.hstack(
                    rx.vstack(
                        rx.dialog.title(a.title, margin="0", size="4"),
                        rx.hstack(
                            rx.badge(a.asset_type, size="1", variant="soft", color_scheme="jade"),
                            rx.cond(a.page_label != "", rx.badge(a.page_label, size="1", variant="surface", color_scheme="gray")),
                            rx.text(a.document_name, size="1", color=rx.color("gray", 10)),
                            spacing="2",
                            align="center",
                            wrap="wrap",
                        ),
                        spacing="1",
                        align="start",
                    ),
                    rx.spacer(),
                    rx.dialog.close(rx.icon_button(rx.icon("x", size=16), variant="ghost", size="1", color_scheme="gray", aria_label="Close")),
                    width="100%",
                    align="start",
                ),
                rx.cond(
                    ~a.unavailable & (a.url != ""),
                    rx.center(
                        rx.image(
                            src=a.url,
                            alt=a.title,
                            max_height="62vh",
                            max_width="100%",
                            object_fit="contain",
                            border_radius="10px",
                        ),
                        width="100%",
                        padding="12px",
                        background=rx.color("gray", 2),
                        border_radius="12px",
                        border=f"1px solid {rx.color('gray', 4)}",
                    ),
                    rx.callout("This image is no longer available.", icon="image-off", color_scheme="amber", width="100%"),
                ),
                rx.cond(
                    a.caption != "",
                    rx.text(a.caption, size="2", color=rx.color("gray", 11), line_height="1.5"),
                ),
                rx.hstack(
                    rx.cond(
                        a.document_id != "",
                        rx.link(
                            rx.button(rx.icon("external-link", size=14), "Open document", size="2", variant="soft", color_scheme="gray"),
                            href=f"/documents/{a.document_id}",
                            on_click=AppState.close_asset_lightbox(False),
                        ),
                    ),
                    rx.spacer(),
                    rx.cond(
                        ~a.unavailable & (a.download_url != ""),
                        rx.link(
                            rx.button(rx.icon("download", size=14), "Download image", size="2", color_scheme="jade"),
                            href=a.download_url,
                            is_external=True,
                        ),
                    ),
                    width="100%",
                    align="center",
                ),
                spacing="3",
                width="100%",
            ),
            max_width="760px",
        ),
        open=AppState.asset_lightbox_open,
        on_open_change=AppState.close_asset_lightbox,
    )


def _assistant_message_bubble(msg: ChatMessage) -> rx.Component:
    return rx.vstack(
        rx.cond(
            (msg.thought_steps.length() > 0) & (~msg.is_typing) & (msg.error == ""),
            thinking_accordion(
                "Thought process",
                msg.thought_steps,
                msg.show_thought,
                AppState.toggle_message_thought(msg.id),
                live=False,
            ),
        ),
        rx.cond(
            msg.error != "",
            rx.callout(
                rx.hstack(
                    rx.text(msg.error, size="2"),
                    rx.spacer(),
                    rx.button(
                        rx.icon("rotate-ccw", size=12),
                        "Retry",
                        size="1",
                        variant="soft",
                        color_scheme="red",
                        loading=AppState.rewinding_message_id == msg.id,
                        disabled=AppState.rewinding_message_id == msg.id,
                        on_click=AppState.regenerate_answer(msg.id),
                    ),
                    width="100%",
                    align="center",
                    wrap="wrap",
                ),
                icon="triangle-alert",
                color_scheme="red",
                variant="soft",
                width="100%",
                role="alert",
            ),
            rx.box(
                rx.markdown(msg.content, class_name="rag-markdown"),
                rx.cond(msg.is_typing, rx.box(class_name="rag-typing-cursor")),
                width="100%",
                padding_top="0px",
                padding_bottom="0px",
                background="transparent",
                border="none",
            ),
        ),
        rx.cond(
            (msg.assets.length() > 0) & (~msg.is_typing) & (msg.error == ""),
            rx.vstack(
                rx.hstack(
                    rx.icon("images", size=13, color="var(--qp-link)"),
                    rx.text("Matched visuals from your documents:", size="1", weight="medium", color=rx.color("gray", 10)),
                    spacing="1",
                    align="center",
                ),
                rx.box(
                    rx.foreach(msg.assets, _asset_card),
                    class_name="rag-asset-grid",
                    width="100%",
                ),
                spacing="2",
                width="100%",
                padding_top="10px",
            ),
        ),
        rx.cond(
            (msg.unique_sources.length() > 0) & msg.show_citations & (~msg.is_typing),
            rx.vstack(
                rx.text("Referenced sources — click to view the exact passages used:", size="1", color=rx.color("gray", 10)),
                rx.flex(rx.foreach(msg.unique_sources, _source_group_pill), wrap="wrap", gap="2", width="100%"),
                spacing="2",
                width="100%",
                padding_top="8px",
            ),
        ),
        rx.fragment(
            rx.hstack(
                rx.tooltip(
                    rx.icon_button(
                        rx.cond(
                            AppState.copied_message_id == msg.id,
                            rx.icon("check-check", size=13),
                            rx.icon("copy", size=13),
                        ),
                        size="1",
                        variant="ghost",
                        color_scheme=rx.cond(AppState.copied_message_id == msg.id, "green", "gray"),
                        aria_label="Copy answer",
                        on_click=AppState.copy_message_text(msg.id, msg.content, "Answer copied"),
                    ),
                    content=rx.cond(AppState.copied_message_id == msg.id, "Copied", "Copy answer"),
                ),
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("thumbs-up", size=13),
                        size="1",
                        variant=rx.cond(msg.feedback == "up", "soft", "ghost"),
                        color_scheme=rx.cond(msg.feedback == "up", "green", "gray"),
                        aria_label="Helpful",
                        custom_attrs={"aria-pressed": rx.cond(msg.feedback == "up", "true", "false")},
                        on_click=AppState.set_message_feedback(msg.id, "up"),
                    ),
                    content="Helpful",
                ),
                rx.tooltip(
                    rx.icon_button(
                        rx.icon("thumbs-down", size=13),
                        size="1",
                        variant=rx.cond(msg.feedback == "down", "soft", "ghost"),
                        color_scheme=rx.cond(msg.feedback == "down", "red", "gray"),
                        aria_label="Needs improvement",
                        custom_attrs={"aria-pressed": rx.cond(msg.feedback == "down", "true", "false")},
                        on_click=AppState.set_message_feedback(msg.id, "down"),
                    ),
                    content="Needs improvement",
                ),
                rx.dropdown_menu.root(
                    rx.dropdown_menu.trigger(
                        rx.icon_button(
                            rx.cond(
                                AppState.rewinding_message_id == msg.id,
                                rx.spinner(size="1"),
                                rx.icon("ellipsis", size=14),
                            ),
                            size="1",
                            variant="ghost",
                            color_scheme="gray",
                            aria_label="More actions",
                            title="More actions",
                            cursor="pointer",
                        ),
                    ),
                    rx.dropdown_menu.content(
                        rx.vstack(
                            rx.hstack(
                                rx.text("Mode", size="1", color=rx.color("gray", 10), min_width="40px"),
                                rx.spacer(),
                                rx.badge(
                                    rx.cond(msg.mode == "retrieve", "Source Search", "Smart Answer"),
                                    size="1",
                                    variant="soft",
                                    color_scheme="jade",
                                ),
                                spacing="3",
                                width="100%",
                                align="center",
                            ),
                            rx.hstack(
                                rx.text("Time", size="1", color=rx.color("gray", 10), min_width="40px"),
                                rx.spacer(),
                                rx.text(
                                    rx.cond(msg.display_time != "", msg.display_time, msg.created_at),
                                    size="1",
                                    weight="medium",
                                    color=rx.color("gray", 12),
                                    white_space="nowrap",
                                ),
                                spacing="3",
                                width="100%",
                                align="center",
                            ),
                            spacing="2",
                            padding_x="8px",
                            padding_y="6px",
                            width="100%",
                        ),
                        rx.dropdown_menu.separator(),
                        rx.dropdown_menu.item(
                            rx.hstack(
                                rx.icon("refresh-cw", size=13),
                                rx.text("Retry", size="2"),
                                spacing="2",
                                align="center",
                            ),
                            disabled=AppState.is_thinking | AppState.is_typing | (AppState.rewinding_message_id == msg.id),
                            on_click=AppState.regenerate_answer(msg.id),
                        ),
                        rx.cond(
                            msg.unique_sources.length() > 0,
                            rx.dropdown_menu.item(
                                rx.hstack(
                                    rx.icon("book-open", size=13),
                                    rx.text(
                                        rx.cond(
                                            msg.unique_sources.length() == 1,
                                            rx.cond(msg.show_citations, "Hide 1 source", "1 source"),
                                            rx.cond(
                                                msg.show_citations,
                                                f"Hide {msg.unique_sources.length()} sources",
                                                f"{msg.unique_sources.length()} sources",
                                            ),
                                        ),
                                        size="2",
                                    ),
                                    spacing="2",
                                    align="center",
                                ),
                                on_click=AppState.toggle_message_citations(msg.id),
                            ),
                        ),
                        size="2",
                        align="start",
                        min_width="210px",
                    ),
                ),
                spacing="2",
                align="center",
                padding_top="6px",
            ),
        ),
        spacing="1",
        align="start",
        width="100%",
        max_width="760px",
        class_name="rag-msg-enter",
    )


def _day_divider(label: str) -> rx.Component:
    return rx.hstack(
        rx.box(
            flex="1",
            height="1px",
            background="linear-gradient(to right, transparent, var(--gray-a6))",
        ),
        rx.text(
            label,
            size="1",
            weight="medium",
            color=rx.color("gray", 10),
            white_space="nowrap",
            padding_x="10px",
        ),
        rx.box(
            flex="1",
            height="1px",
            background="linear-gradient(to left, transparent, var(--gray-a6))",
        ),
        width="100%",
        align="center",
        padding_y="10px",
    )


def _message_item(msg: ChatMessage) -> rx.Component:
    return rx.vstack(
        rx.cond(msg.date_divider != "", _day_divider(msg.date_divider)),
        rx.cond(msg.role == "user", _user_message_bubble(msg), _assistant_message_bubble(msg)),
        key=msg.id,
        spacing="2",
        width="100%",
        align="stretch",
    )


def chat_page() -> rx.Component:
    top_bar = rx.hstack(
        rx.dropdown_menu.root(
            rx.dropdown_menu.trigger(
                rx.button(
                    rx.text(
                        rx.cond(AppState.query_mode == "retrieve", "Source Search", "Smart Answer"),
                        size="2",
                        weight="medium",
                        color=rx.color("gray", 12),
                    ),
                    rx.icon("chevron-down", size=14, color=rx.color("gray", 10)),
                    variant="ghost",
                    color_scheme="gray",
                    size="2",
                    cursor="pointer",
                )
            ),
            rx.dropdown_menu.content(
                rx.dropdown_menu.item(
                    rx.hstack(
                        rx.icon("sparkles", size=15, color="var(--qp-link)", flex_shrink="0"),
                        rx.vstack(
                            rx.text("Smart Answer", size="2", weight="medium", line_height="1.25"),
                            rx.text("Written answer from your sources", size="1", color=rx.color("gray", 10), line_height="1.3"),
                            spacing="1",
                            align="start",
                        ),
                        spacing="3",
                        align="center",
                    ),
                    height="auto",
                    padding_y="8px",
                    padding_x="10px",
                    on_click=AppState.set_query_mode("answers"),
                ),
                rx.dropdown_menu.item(
                    rx.hstack(
                        rx.icon("search", size=15, color=rx.color("gray", 11), flex_shrink="0"),
                        rx.vstack(
                            rx.text("Source Search", size="2", weight="medium", line_height="1.25"),
                            rx.text("Exact matching passages only", size="1", color=rx.color("gray", 10), line_height="1.3"),
                            spacing="1",
                            align="start",
                        ),
                        spacing="3",
                        align="center",
                    ),
                    height="auto",
                    padding_y="8px",
                    padding_x="10px",
                    on_click=AppState.set_query_mode("retrieve"),
                ),
                align="start",
                width="270px",
            ),
        ),
        rx.spacer(),
        rx.hstack(
            rx.dropdown_menu.root(
                rx.dropdown_menu.trigger(
                    rx.button(
                        rx.icon("download", size=14),
                        rx.text("Export", display=["none", "inline", "inline"]),
                        rx.icon("chevron-down", size=13),
                        size="2",
                        variant="surface",
                        color_scheme="gray",
                        radius="large",
                        disabled=AppState.active_messages.length() == 0,
                        cursor="pointer",
                    )
                ),
                rx.dropdown_menu.content(
                    rx.text("Export", class_name="qp-type-label", color="var(--qp-text-muted)", padding_x="10px", padding_y="4px"),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("file-text", size=14, color=rx.color("red", 10)), rx.text("PDF"), spacing="2", align="center"),
                        on_click=AppState.export_chat_pdf,
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("file-type", size=14, color=rx.color("blue", 10)), rx.text("Word"), spacing="2", align="center"),
                        on_click=AppState.export_chat_docx,
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("file-code", size=14, color="var(--qp-link)"), rx.text("Markdown"), spacing="2", align="center"),
                        on_click=AppState.export_chat_markdown_file,
                    ),
                    rx.dropdown_menu.separator(),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("copy", size=14), rx.text("Copy Text (.txt)"), spacing="2", align="center"),
                        on_click=AppState.export_chat_text,
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("copy", size=14), rx.text("Copy Markdown"), spacing="2", align="center"),
                        on_click=AppState.export_chat_markdown,
                    ),
                    align="end",
                    width="180px",
                ),
            ),
            rx.box(theme_menu(), display=["none", "none", "block"]),
            spacing="2",
            align="center",
        ),
        width="100%",
        padding_x=["14px", "22px", "28px"],
        padding_y="12px",
        border_bottom=f"1px solid {rx.color('gray', 4)}",
        background=rx.color("gray", 1),
        align="center",
    )

    # Centered Queriport welcome hero with integrated composer and 3 starter cards
    hero_welcome = rx.center(
        rx.vstack(
            rx.cond(~AppState.auth_checking, api_key_notice(AppState.is_authenticated)),
            error_banner(AppState.chat_error),
            rx.box(brand_mark(52), padding_top="4px"),
            rx.heading(
                "Let’s start a smart conversation",
                as_="h1",
                class_name="qp-type-hero",
                align="center",
                color="var(--qp-text)",
                padding_bottom="8px",
            ),
            _hero_composer_card(),
            rx.grid(
                _starter_card(
                    "file-text",
                    "Summarize Text",
                    "Turn long PDFs or video transcripts into clear, cited summaries.",
                    "Summarize the core ideas and key takeaways from the selected documents.",
                ),
                _starter_card(
                    "git-compare",
                    "Compare Concepts",
                    "Explore approaches side-by-side and highlight trade-offs.",
                    "Compare the main approaches discussed and highlight their trade-offs.",
                ),
                _starter_card(
                    "brain-circuit",
                    "Answer Questions",
                    "Ask anything—from facts to steps—and get grounded answers.",
                    "List the concrete steps, parameters, or numbers mentioned in the material.",
                ),
                columns=rx.breakpoints(initial="1", sm="1", md="3"),
                spacing="3",
                width="100%",
                max_width="760px",
                padding_top="8px",
            ),
            spacing="4",
            align="center",
            width="100%",
            max_width="820px",
            padding_x=["14px", "20px", "24px"],
            padding_y=["24px", "36px", "48px"],
        ),
        flex="1",
        width="100%",
        overflow_y="auto",
        class_name="rag-scroll",
    )

    active_thread_view = rx.vstack(
        rx.box(
            rx.box(
                rx.vstack(
                    rx.cond(~AppState.auth_checking, api_key_notice(AppState.is_authenticated)),
                    error_banner(AppState.chat_error),
                    rx.cond(
                        AppState.thread_messages_loading & (AppState.active_messages.length() == 0),
                        chat_messages_skeleton(),
                        rx.foreach(AppState.display_messages, _message_item),
                    ),
                    rx.cond(
                        AppState.is_thinking,
                        thinking_accordion(
                            AppState.thinking_phase,
                            AppState.thinking_steps,
                            AppState.thinking_open,
                            AppState.toggle_thinking_open,
                            live=True,
                        ),
                    ),
                    max_width="780px",
                    margin_x="auto",
                    width="100%",
                    spacing="5",
                ),
                id="rag-chat-scroll",
                height="100%",
                width="100%",
                overflow_y="auto",
                padding_x=["14px", "24px", "44px"],
                padding_y="24px",
                class_name="rag-scroll",
            ),
            _request_dot_rail(),
            _scroll_controls(),
            position="relative",
            flex="1",
            width="100%",
            min_height="0",
        ),
        rx.vstack(
            _compact_composer_bar(),
            _source_count_caption(),
            width="100%",
            spacing="2",
            padding_x=["12px", "20px", "24px"],
            padding_top="10px",
            padding_bottom="14px",
            background=rx.color("gray", 1),
            border_top=f"1px solid {rx.color('gray', 4)}",
            align="center",
        ),
        flex="1",
        width="100%",
        min_height="0",
        spacing="0",
    )

    disclaimer_footer = rx.cond(
        AppState.active_messages.length() == 0,
        rx.center(
            rx.text(
                "Queriport grounds answers in your indexed sources. Check important info against citations.",
                size="1",
                color=rx.color("gray", 9),
                align="center",
            ),
            padding_x="16px",
            padding_y="12px",
            width="100%",
        ),
    )

    content = rx.vstack(
        rx.script(_ENTER_SEND_SCRIPT),
        top_bar,
        rx.cond(
            AppState.thread_messages_loading,
            rx.box(
                chat_messages_skeleton(),
                flex="1",
                width="100%",
                overflow_y="auto",
                padding_x=["14px", "24px", "44px"],
                padding_y="24px",
                class_name="rag-scroll",
            ),
            rx.cond(AppState.active_messages.length() == 0, hero_welcome, active_thread_view),
        ),
        disclaimer_footer,
        _citation_modal(),
        _asset_lightbox_modal(),
        _source_picker_modal(),
        padding_bottom="env(safe-area-inset-bottom)",
        height="var(--studio-height, 100vh)",
        width="100%",
        spacing="0",
    )
    return app_shell(content, active_nav="chat", full_bleed=True)
