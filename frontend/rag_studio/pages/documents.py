"""Knowledge Base inventory page (/documents): clean table, 3-dots row menu, Active/Trash, and retrieval toggle."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import (
    api_key_notice,
    empty_state,
    error_banner,
    page_header,
    stat_card,
    state_badge,
)
from rag_studio.state import AppState, DocumentItem


def _shared_trash_dialog() -> rx.Component:
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title("Move to Trash?"),
            rx.alert_dialog.description(
                rx.text(
                    f"'{AppState.confirm_trash_name}' will stop being used in chat answers. "
                    "You can restore it anytime from Trash."
                )
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button("Cancel", variant="soft", color_scheme="gray", on_click=AppState.close_trash_dialog(False))
                ),
                rx.alert_dialog.action(
                    rx.button("Move to Trash", color_scheme="red", on_click=AppState.confirm_trash_document)
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
        ),
        open=AppState.confirm_trash_open,
        on_open_change=AppState.close_trash_dialog,
    )


def _shared_purge_dialog() -> rx.Component:
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title("Delete forever?"),
            rx.alert_dialog.description(
                rx.text(
                    f"This permanently removes '{AppState.confirm_purge_name}' and all indexed data. "
                    "This cannot be undone."
                )
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button("Cancel", variant="soft", color_scheme="gray", on_click=AppState.close_purge_dialog(False))
                ),
                rx.alert_dialog.action(
                    rx.button("Delete forever", color_scheme="red", on_click=AppState.confirm_purge_document)
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
        ),
        open=AppState.confirm_purge_open,
        on_open_change=AppState.close_purge_dialog,
    )


def _row_actions_menu(doc: DocumentItem) -> rx.Component:
    is_trash = AppState.docs_view_mode == "trash"
    return rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.icon_button(
                rx.icon("ellipsis", size=16),
                size="2",
                variant="ghost",
                color_scheme="gray",
                aria_label="Document actions",
                cursor="pointer",
            )
        ),
        rx.dropdown_menu.content(
            rx.cond(
                is_trash,
                rx.fragment(
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("rotate-ccw", size=14, color=rx.color("green", 10)), rx.text("Restore"), spacing="2", align="center"),
                        on_click=AppState.restore_document(doc.id),
                    ),
                    rx.dropdown_menu.separator(),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("flame", size=14), rx.text("Delete forever"), spacing="2", align="center"),
                        color_scheme="red",
                        on_click=AppState.prompt_purge_document(doc),
                    ),
                ),
                rx.fragment(
                    rx.dropdown_menu.item(
                        rx.link(
                            rx.hstack(rx.icon("eye", size=14), rx.text("View & preview"), spacing="2", align="center"),
                            href=f"/documents/{doc.id}",
                            underline="none",
                            color=rx.color("gray", 12),
                            width="100%",
                        )
                    ),
                    rx.cond(
                        (doc.state == "ready") & doc.retrieval_enabled,
                        rx.dropdown_menu.item(
                            rx.link(
                                rx.hstack(rx.icon("message-square-text", size=14, color=rx.color("orange", 10)), rx.text("Chat with source"), spacing="2", align="center"),
                                href=f"/chat?doc={doc.id}",
                                underline="none",
                                color=rx.color("gray", 12),
                                width="100%",
                            )
                        ),
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("copy", size=14), rx.text("Copy ID"), spacing="2", align="center"),
                        on_click=AppState.copy_text(doc.id, "Document ID copied"),
                    ),
                    rx.dropdown_menu.separator(),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("trash-2", size=14), rx.text("Move to Trash"), spacing="2", align="center"),
                        color_scheme="red",
                        on_click=AppState.prompt_trash_document(doc),
                    ),
                ),
            ),
            align="end",
            width="190px",
        ),
    )


def _doc_row(doc: DocumentItem) -> rx.Component:
    is_trash = AppState.docs_view_mode == "trash"
    return rx.table.row(
        rx.table.cell(
            rx.link(
                rx.hstack(
                    rx.box(
                        rx.cond(
                            doc.source_type == "youtube",
                            rx.icon("video", size=15, color=rx.color("red", 10)),
                            rx.icon("file-text", size=15, color=rx.color("orange", 10)),
                        ),
                        padding="8px",
                        border_radius="9px",
                        background=rx.cond(doc.source_type == "youtube", rx.color("red", 3), rx.color("orange", 3)),
                        flex_shrink="0",
                    ),
                    rx.vstack(
                        rx.text(doc.name, size="2", weight="medium", color=rx.color("gray", 12), max_width="320px", truncate=True),
                        rx.text(
                            rx.cond(doc.source_type == "youtube", "YouTube video", "Uploaded file"),
                            size="1",
                            color=rx.color("gray", 9),
                        ),
                        spacing="0",
                        align="start",
                        min_width="0",
                    ),
                    spacing="3",
                    align="center",
                ),
                href=f"/documents/{doc.id}",
                underline="none",
            )
        ),
        rx.table.cell(state_badge(doc.state)),
        rx.table.cell(
            rx.cond(
                is_trash,
                rx.badge("Hidden", color_scheme="red", variant="soft", size="1", radius="full"),
                rx.switch(
                    checked=doc.retrieval_enabled,
                    disabled=doc.state != "ready",
                    on_change=lambda checked: AppState.toggle_document_retrieval(doc.id, checked),
                    size="1",
                    color_scheme="orange",
                ),
            )
        ),
        rx.table.cell(rx.text(doc.chunk_count, size="2", color=rx.color("gray", 11))),
        rx.table.cell(
            rx.text(rx.cond(is_trash, doc.deleted_at, doc.created_at), size="1", color=rx.color("gray", 10), white_space="nowrap")
        ),
        rx.table.cell(
            rx.flex(_row_actions_menu(doc), justify="end", width="100%"),
        ),
        align="center",
    )


def documents_page() -> rx.Component:
    body = rx.vstack(
        page_header(
            "Knowledge Base",
            "Manage your files and videos used to answer questions.",
            actions=rx.hstack(
                rx.button(
                    rx.icon("refresh-cw", size=14),
                    "Refresh",
                    variant="soft",
                    color_scheme="gray",
                    loading=AppState.docs_loading,
                    on_click=AppState.load_documents,
                ),
                rx.link(
                    rx.button(rx.icon("video", size=14), "YouTube", variant="soft", color_scheme="gray"),
                    href="/documents/youtube",
                ),
                rx.link(
                    rx.button(rx.icon("upload", size=14), "Upload file", color_scheme="orange"),
                    href="/documents/upload",
                ),
                spacing="2",
                wrap="wrap",
            ),
        ),
        api_key_notice(AppState.is_authenticated),
        error_banner(AppState.docs_error),
        rx.grid(
            stat_card("Total", AppState.docs_summary_total, "files", "gray"),
            stat_card("Ready", AppState.docs_summary_ready, "circle-check", "green"),
            stat_card("Processing", AppState.docs_summary_pending, "clock", "amber"),
            stat_card("Needs attention", AppState.docs_summary_failed, "circle-x", "red"),
            columns=rx.breakpoints(initial="2", md="4"),
            spacing="3",
            width="100%",
        ),
        rx.card(
            rx.vstack(
                rx.hstack(
                    rx.segmented_control.root(
                        rx.segmented_control.item("Active", value="active"),
                        rx.segmented_control.item("Trash", value="trash"),
                        value=AppState.docs_view_mode,
                        on_change=AppState.set_docs_view_mode,
                        size="2",
                    ),
                    rx.input(
                        rx.input.slot(rx.icon("search", size=14, color=rx.color("gray", 9))),
                        placeholder="Search your knowledge base…",
                        value=AppState.docs_search,
                        on_change=AppState.set_docs_search,
                        size="2",
                        variant="surface",
                        width=["100%", "100%", "300px"],
                        class_name="rag-search-input",
                    ),
                    rx.spacer(),
                    rx.cond(
                        AppState.docs_view_mode == "active",
                        rx.segmented_control.root(
                            rx.segmented_control.item("All", value="all"),
                            rx.segmented_control.item("Ready", value="ready"),
                            rx.segmented_control.item("Pending", value="pending"),
                            rx.segmented_control.item("Failed", value="failed"),
                            value=AppState.docs_state_filter,
                            on_change=AppState.set_docs_state_filter,
                            size="1",
                        ),
                    ),
                    width="100%",
                    align="center",
                    wrap="wrap",
                    spacing="3",
                ),
                rx.cond(
                    AppState.filtered_documents.length() > 0,
                    rx.box(
                        rx.table.root(
                            rx.table.header(
                                rx.table.row(
                                    rx.table.column_header_cell("Document"),
                                    rx.table.column_header_cell("Status"),
                                    rx.table.column_header_cell("Use in chat"),
                                    rx.table.column_header_cell("Sections"),
                                    rx.table.column_header_cell(
                                        rx.cond(AppState.docs_view_mode == "trash", "Trashed", "Added")
                                    ),
                                    rx.table.column_header_cell("", justify="end"),
                                )
                            ),
                            rx.table.body(rx.foreach(AppState.filtered_documents, _doc_row)),
                            variant="surface",
                            size="2",
                            width="100%",
                        ),
                        width="100%",
                        overflow_x="auto",
                    ),
                    empty_state(
                        rx.cond(AppState.docs_view_mode == "trash", "trash-2", "folder-open"),
                        rx.cond(AppState.docs_view_mode == "trash", "Trash is empty", "No sources yet"),
                        rx.cond(
                            AppState.docs_view_mode == "trash",
                            "Removed documents appear here so you can restore or delete them permanently.",
                            "Upload a PDF, Word file, spreadsheet, or add a YouTube video to get started.",
                        ),
                        action=rx.cond(
                            AppState.docs_view_mode == "active",
                            rx.link(
                                rx.button(rx.icon("upload", size=14), "Upload your first file", color_scheme="orange"),
                                href="/documents/upload",
                            ),
                        ),
                    ),
                ),
                rx.hstack(
                    rx.text(
                        f"Page {AppState.docs_page_number} · {AppState.filtered_documents.length()} shown",
                        size="1",
                        color=rx.color("gray", 10),
                    ),
                    rx.spacer(),
                    rx.hstack(
                        rx.button(
                            rx.icon("chevron-left", size=14),
                            "Prev",
                            size="1",
                            variant="soft",
                            color_scheme="gray",
                            disabled=AppState.docs_offset == 0,
                            on_click=AppState.docs_prev_page,
                        ),
                        rx.button(
                            "Next",
                            rx.icon("chevron-right", size=14),
                            size="1",
                            variant="soft",
                            color_scheme="gray",
                            disabled=~AppState.docs_has_more,
                            on_click=AppState.docs_next_page,
                        ),
                        spacing="2",
                    ),
                    width="100%",
                    align="center",
                    padding_top="4px",
                ),
                spacing="4",
                width="100%",
            ),
            width="100%",
            variant="surface",
        ),
        _shared_trash_dialog(),
        _shared_purge_dialog(),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="documents")
