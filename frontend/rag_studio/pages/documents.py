"""Knowledge Base inventory page (/documents): multi-selection, bulk deletion, Active/Trash, and progress tracking."""

from __future__ import annotations

import reflex as rx
from reflex.components.radix.themes.components.checkbox import Checkbox as RadixCheckbox
from reflex.event import EventHandler, passthrough_event_spec
from reflex.vars import Var

from rag_studio.components.form_controls import qp_input
from rag_studio.components.layout import app_shell
from rag_studio.components.ui import (
    api_key_notice,
    empty_state,
    error_banner,
    page_header,
    stat_card,
    state_badge,
)
from rag_studio.state import AppState, BulkFailedItem, BulkOperationItem, DocumentItem


class TriStateCheckbox(RadixCheckbox):
    """Radix Themes Checkbox allowing 'indeterminate' in addition to boolean checked states."""

    checked: Var[bool | str] = rx.field(default=None)
    on_change: EventHandler[passthrough_event_spec(bool | str)]


def _tri_checkbox(**props) -> rx.Component:
    return TriStateCheckbox.create(**props)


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
                    rx.button(
                        "Cancel",
                        variant="soft",
                        color_scheme="gray",
                        disabled=AppState.trashing_doc,
                        on_click=AppState.close_trash_dialog(False),
                    )
                ),
                rx.button(
                    "Move to Trash",
                    color_scheme="red",
                    loading=AppState.trashing_doc,
                    disabled=AppState.trashing_doc,
                    on_click=AppState.confirm_trash_document,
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
                    rx.button(
                        "Cancel",
                        id="single-purge-cancel-btn",
                        variant="soft",
                        color_scheme="gray",
                        disabled=AppState.purging_doc,
                        on_click=AppState.close_purge_dialog(False),
                    )
                ),
                rx.button(
                    "Delete forever",
                    color_scheme="red",
                    loading=AppState.purging_doc,
                    disabled=AppState.purging_doc,
                    on_click=AppState.confirm_purge_document,
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
            on_open_auto_focus=rx.call_script(
                "requestAnimationFrame(() => { const el = document.getElementById('single-purge-cancel-btn'); if (el) el.focus(); })"
            ),
        ),
        open=AppState.confirm_purge_open,
        on_open_change=AppState.close_purge_dialog,
    )


def _shared_bulk_confirm_dialog() -> rx.Component:
    is_perm = AppState.bulk_confirm_action == "permanent_delete"
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title(
                rx.hstack(
                    rx.cond(
                        is_perm,
                        rx.icon("flame", size=18, color=rx.color("red", 10)),
                        rx.icon("trash-2", size=18, color="var(--qp-link)"),
                    ),
                    rx.text(AppState.bulk_confirm_title),
                    spacing="2",
                    align="center",
                )
            ),
            rx.alert_dialog.description(
                AppState.bulk_confirm_description,
                size="2",
                color=rx.color("gray", 11),
            ),
            rx.cond(
                is_perm,
                rx.callout(
                    "Irreversible action. Associated chunks, assets, and stored files will be removed.",
                    icon="triangle-alert",
                    color_scheme="red",
                    variant="soft",
                    size="1",
                    width="100%",
                    margin_top="12px",
                ),
            ),
            rx.cond(
                AppState.bulk_error != "",
                rx.callout(
                    AppState.bulk_error,
                    icon="info",
                    color_scheme="amber",
                    variant="soft",
                    size="1",
                    width="100%",
                    margin_top="12px",
                    role="alert",
                ),
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button(
                        "Cancel",
                        id="bulk-confirm-cancel-btn",
                        variant="soft",
                        color_scheme="gray",
                        disabled=AppState.bulk_submitting,
                        on_click=AppState.close_bulk_confirm_dialog(False),
                    )
                ),
                rx.button(
                    rx.cond(
                        is_perm,
                        rx.hstack(rx.icon("flame", size=14), rx.text("Delete permanently"), spacing="2", align="center"),
                        rx.hstack(rx.icon("trash-2", size=14), rx.text("Move to Trash"), spacing="2", align="center"),
                    ),
                    color_scheme="red",
                    variant="solid",
                    loading=AppState.bulk_submitting,
                    disabled=AppState.bulk_submitting,
                    on_click=AppState.submit_bulk_delete,
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
            # Always default keyboard focus to Cancel so Enter cannot trigger irreversible deletion.
            on_open_auto_focus=rx.call_script(
                "requestAnimationFrame(() => { const el = document.getElementById('bulk-confirm-cancel-btn'); if (el) el.focus(); })"
            ),
        ),
        open=AppState.bulk_confirm_open,
        on_open_change=AppState.close_bulk_confirm_dialog,
    )


def _bulk_failed_item_row(item: BulkFailedItem) -> rx.Component:
    return rx.hstack(
        rx.vstack(
            rx.text(item.document_name, size="2", weight="medium", color=rx.color("gray", 12), truncate=True, max_width="280px"),
            rx.text(item.document_id, size="1", color=rx.color("gray", 9), class_name="rag-code-mono"),
            spacing="0",
            align="start",
            min_width="0",
        ),
        rx.spacer(),
        rx.vstack(
            rx.badge(item.error_code, color_scheme="red", variant="soft", size="1", radius="full"),
            rx.text(item.error_message, size="1", color=rx.color("gray", 10), align="right", max_width="220px"),
            spacing="1",
            align="end",
        ),
        width="100%",
        padding_y="8px",
        border_bottom=f"1px solid {rx.color('gray', 4)}",
        align="center",
        spacing="3",
    )


def _bulk_failures_dialog() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.dialog.title("Failed items"),
            rx.dialog.description(
                "Inspect items that could not be processed. Retrying only re-queues failed items.",
                size="2",
                color=rx.color("gray", 10),
            ),
            rx.box(
                rx.cond(
                    AppState.bulk_failures_loading,
                    rx.center(rx.spinner(size="2"), padding_y="24px"),
                    rx.cond(
                        AppState.bulk_failures_items.length() > 0,
                        rx.vstack(
                            rx.foreach(AppState.bulk_failures_items, _bulk_failed_item_row),
                            spacing="0",
                            width="100%",
                            max_height="340px",
                            overflow_y="auto",
                            class_name="rag-scroll",
                        ),
                        rx.text("No failed items remain for this operation.", size="2", color=rx.color("gray", 10), padding_y="16px"),
                    ),
                ),
                margin_top="12px",
                width="100%",
            ),
            rx.flex(
                rx.dialog.close(
                    rx.button("Close", variant="soft", color_scheme="gray", on_click=AppState.close_bulk_failures(False))
                ),
                rx.cond(
                    AppState.bulk_failures_items.length() > 0,
                    rx.button(
                        rx.icon("rotate-ccw", size=14),
                        "Retry failed items",
                        color_scheme="jade",
                        loading=AppState.bulk_retrying_op_id == AppState.bulk_failures_op_id,
                        on_click=AppState.retry_bulk_operation_failures(AppState.bulk_failures_op_id),
                    ),
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
            max_width="560px",
        ),
        open=AppState.bulk_failures_open,
        on_open_change=AppState.close_bulk_failures,
    )


def _bulk_state_badge(state: rx.Var[str]) -> rx.Component:
    return rx.match(
        state,
        ("queued", rx.badge(rx.icon("clock", size=12), "Queued", color_scheme="amber", variant="soft", radius="full")),
        ("processing", rx.badge(rx.icon("loader", size=12), "Processing", color_scheme="blue", variant="soft", radius="full")),
        ("pending_cleanup", rx.badge(rx.icon("clock", size=12), "Pending cleanup", color_scheme="amber", variant="soft", radius="full")),
        ("completed", rx.badge(rx.icon("circle-check", size=12), "Completed", color_scheme="green", variant="soft", radius="full")),
        ("completed_with_errors", rx.badge(rx.icon("triangle-alert", size=12), "Completed with errors", color_scheme="amber", variant="soft", radius="full")),
        ("failed", rx.badge(rx.icon("circle-x", size=12), "Failed", color_scheme="red", variant="soft", radius="full")),
        rx.badge(state, color_scheme="gray", variant="soft", radius="full"),
    )


def _bulk_progress_card(op: BulkOperationItem) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.hstack(
                rx.hstack(
                    _bulk_state_badge(op.state),
                    rx.text(op.title, size="2", weight="bold", color=rx.color("gray", 12)),
                    spacing="2",
                    align="center",
                    wrap="wrap",
                ),
                rx.spacer(),
                rx.hstack(
                    rx.text(f"{op.progress_percent}%", size="2", weight="bold", color=rx.color("gray", 11)),
                    rx.icon_button(
                        rx.icon("x", size=14),
                        size="1",
                        variant="ghost",
                        color_scheme="gray",
                        aria_label="Hide progress notification (operation continues in background)",
                        title="Hide (operation continues running)",
                        on_click=AppState.dismiss_bulk_operation(op.operation_id),
                    ),
                    spacing="2",
                    align="center",
                ),
                width="100%",
                align="center",
            ),
            rx.progress(
                value=op.progress_percent,
                max=100,
                size="2",
                color_scheme=rx.match(
                    op.state,
                    ("completed", "green"),
                    ("failed", "red"),
                    ("completed_with_errors", "amber"),
                    ("pending_cleanup", "amber"),
                    "jade",
                ),
                width="100%",
            ),
            rx.flex(
                rx.text(op.summary, size="2", color=rx.color("gray", 11)),
                rx.hstack(
                    rx.cond(
                        op.succeeded > 0,
                        rx.badge(f"{op.succeeded:,} succeeded", color_scheme="green", variant="surface", size="1"),
                    ),
                    rx.cond(
                        op.skipped > 0,
                        rx.badge(f"{op.skipped:,} skipped", color_scheme="gray", variant="surface", size="1"),
                    ),
                    rx.cond(
                        op.pending_cleanup > 0,
                        rx.badge(f"{op.pending_cleanup:,} pending cleanup", color_scheme="amber", variant="surface", size="1"),
                    ),
                    rx.cond(
                        op.failed > 0,
                        rx.badge(f"{op.failed:,} failed", color_scheme="red", variant="surface", size="1"),
                    ),
                    spacing="2",
                    wrap="wrap",
                ),
                rx.spacer(),
                rx.cond(
                    op.failed > 0,
                    rx.hstack(
                        rx.button(
                            "Inspect failures",
                            size="1",
                            variant="soft",
                            color_scheme="gray",
                            on_click=AppState.open_bulk_failures(op.operation_id),
                        ),
                        rx.button(
                            rx.icon("rotate-ccw", size=12),
                            "Retry failed items",
                            size="1",
                            variant="soft",
                            color_scheme="jade",
                            loading=AppState.bulk_retrying_op_id == op.operation_id,
                            on_click=AppState.retry_bulk_operation_failures(op.operation_id),
                        ),
                        spacing="2",
                    ),
                ),
                width="100%",
                align="center",
                wrap="wrap",
                gap="8px",
            ),
            spacing="2",
            width="100%",
        ),
        class_name="rag-bulk-progress-card",
        width="100%",
    )


def _bulk_toolbar() -> rx.Component:
    is_trash = AppState.docs_view_mode == "trash"
    return rx.cond(
        AppState.bulk_selected_count > 0,
        rx.flex(
            rx.hstack(
                rx.badge(
                    rx.cond(
                        AppState.bulk_is_all_matching,
                        f"{AppState.bulk_selected_count:,} selected (all matching)",
                        f"{AppState.bulk_selected_count:,} selected",
                    ),
                    color_scheme="jade",
                    variant="soft",
                    size="2",
                    radius="full",
                ),
                rx.button(
                    "Clear selection",
                    size="1",
                    variant="ghost",
                    color_scheme="gray",
                    on_click=AppState.clear_bulk_selection,
                ),
                spacing="2",
                align="center",
                wrap="wrap",
            ),
            rx.spacer(),
            rx.cond(
                is_trash,
                rx.button(
                    rx.icon("flame", size=14),
                    "Delete permanently",
                    size="2",
                    color_scheme="red",
                    on_click=AppState.open_bulk_confirm_dialog("permanent_delete"),
                ),
                rx.button(
                    rx.icon("trash-2", size=14),
                    "Move to Trash",
                    size="2",
                    color_scheme="red",
                    on_click=AppState.open_bulk_confirm_dialog("move_to_trash"),
                ),
            ),
            width="100%",
            align="center",
            wrap="wrap",
            gap="10px",
            class_name="rag-bulk-toolbar",
            role="toolbar",
            custom_attrs={"aria-label": "Bulk document actions"},
        ),
    )


def _select_all_banner() -> rx.Component:
    return rx.cond(
        AppState.bulk_show_select_all_banner,
        rx.box(
            rx.cond(
                AppState.bulk_is_all_matching,
                rx.flex(
                    rx.text(
                        rx.cond(
                            AppState.bulk_excluded_count > 0,
                            f"{AppState.bulk_selected_count:,} of {AppState.bulk_select_all_total_display:,} matching documents are selected ({AppState.bulk_excluded_count:,} excluded).",
                            f"All {AppState.bulk_select_all_total_display:,} matching documents are selected.",
                        ),
                        size="2",
                        color=rx.color("gray", 12),
                    ),
                    rx.button(
                        "Clear selection",
                        size="1",
                        variant="ghost",
                        color_scheme="jade",
                        on_click=AppState.clear_bulk_selection,
                    ),
                    align="center",
                    justify="center",
                    wrap="wrap",
                    gap="8px",
                    width="100%",
                ),
                rx.flex(
                    rx.text(
                        f"All {AppState.bulk_page_selected_count:,} {AppState.bulk_page_noun} on this page are selected.",
                        size="2",
                        color=rx.color("gray", 12),
                    ),
                    rx.button(
                        f"Select all {AppState.docs_total_matching:,} matching documents",
                        size="1",
                        variant="soft",
                        color_scheme="jade",
                        loading=AppState.bulk_selecting_all,
                        disabled=AppState.bulk_selecting_all,
                        on_click=AppState.select_all_matching_documents,
                    ),
                    align="center",
                    justify="center",
                    wrap="wrap",
                    gap="8px",
                    width="100%",
                ),
            ),
            class_name="rag-bulk-banner",
            width="100%",
            role="status",
            custom_attrs={"aria-live": "polite"},
        ),
    )


def _row_actions_menu(doc: DocumentItem) -> rx.Component:
    is_trash = AppState.docs_view_mode == "trash"
    return rx.cond(
        (AppState.busy_doc_id == doc.id) | doc.bulk_busy,
        rx.center(
            rx.spinner(size="1"),
            width="32px",
            height="32px",
            title=rx.cond(doc.bulk_busy, "Processing in bulk operation", "Working"),
        ),
        rx.dropdown_menu.root(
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
                                    rx.hstack(rx.icon("message-square-text", size=14, color="var(--qp-link)"), rx.text("Chat with source"), spacing="2", align="center"),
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
        ),
    )


def _doc_row(doc: DocumentItem) -> rx.Component:
    is_trash = AppState.docs_view_mode == "trash"
    return rx.table.row(
        rx.table.cell(
            rx.flex(
                _tri_checkbox(
                    checked=doc.is_selected,
                    disabled=doc.bulk_busy,
                    color_scheme="jade",
                    size="2",
                    class_name="rag-bulk-checkbox",
                    custom_attrs={"aria-label": f"Select {doc.name}"},
                    on_change=lambda checked: AppState.toggle_select_document(doc.id, checked),
                    on_click=rx.stop_propagation,
                ),
                align="center",
                justify="center",
                height="100%",
            ),
            width="44px",
            on_click=rx.stop_propagation,
        ),
        rx.table.cell(
            rx.link(
                rx.hstack(
                    rx.box(
                        rx.cond(
                            doc.source_type == "youtube",
                            rx.icon("video", size=15, color=rx.color("red", 10)),
                            rx.icon("file-text", size=15, color="var(--qp-link)"),
                        ),
                        padding="8px",
                        border_radius="9px",
                        background=rx.cond(doc.source_type == "youtube", rx.color("red", 3), "var(--qp-surface-selected)"),
                        flex_shrink="0",
                    ),
                    rx.vstack(
                        rx.hstack(
                            rx.tooltip(
                            rx.text(doc.name, class_name="qp-type-body-sm", weight="medium", color="var(--qp-text)", max_width="320px", truncate=True),
                            content=doc.name,
                        ),
                            rx.cond(
                                doc.bulk_busy,
                                rx.badge("Processing", color_scheme="amber", variant="soft", size="1", radius="full"),
                            ),
                            spacing="2",
                            align="center",
                        ),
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
        rx.table.cell(
            rx.cond(
                doc.state == "pending",
                rx.link(
                    rx.vstack(
                        rx.hstack(
                            rx.text(doc.job_stage_label, size="1", weight="medium", color="var(--qp-link)", truncate=True),
                            rx.spacer(),
                            rx.cond(
                                doc.has_determinate_progress,
                                rx.text(f"{doc.job_progress}%", size="1", weight="bold", color=rx.color("gray", 11)),
                                rx.spinner(size="1", style={"color": "var(--qp-link)"}),
                            ),
                            width="100%",
                            align="center",
                            spacing="2",
                        ),
                        rx.cond(
                            doc.has_determinate_progress,
                            rx.progress(value=doc.job_progress, color_scheme="jade", size="1", width="100%"),
                            rx.box(
                                height="4px",
                                width="100%",
                                border_radius="9999px",
                                class_name="rag-skeleton-accent",
                            ),
                        ),
                        rx.cond(
                            doc.job_work_count != "",
                            rx.text(doc.job_work_count, size="1", color=rx.color("gray", 10), truncate=True),
                        ),
                        spacing="1",
                        width="160px",
                        align="start",
                    ),
                    href=rx.cond(doc.job_id != "", f"/documents/jobs/{doc.job_id}", f"/documents/{doc.id}"),
                    underline="none",
                ),
                rx.cond(
                    (doc.state == "failed") & (doc.job_id != ""),
                    rx.link(state_badge(doc.state), href=f"/documents/jobs/{doc.job_id}", underline="none"),
                    state_badge(doc.state),
                ),
            )
        ),
        rx.table.cell(
            rx.cond(
                is_trash,
                rx.badge("Hidden", color_scheme="red", variant="soft", size="1", radius="full"),
                rx.switch(
                    checked=doc.retrieval_enabled,
                    disabled=(doc.state != "ready") | doc.bulk_busy,
                    on_change=lambda checked: AppState.toggle_document_retrieval(doc.id, checked),
                    size="1",
                    color_scheme="jade",
                    custom_attrs={"aria-label": f"Use {doc.name} in chat answers"},
                ),
            )
        ),
        rx.table.cell(rx.text(doc.chunk_count, class_name="qp-type-body-sm qp-tabular", color="var(--qp-text-secondary)")),
        rx.table.cell(
            rx.text(rx.cond(is_trash, doc.deleted_at, doc.created_at), class_name="qp-type-caption qp-tabular", color="var(--qp-text-muted)", white_space="nowrap")
        ),
        rx.table.cell(
            rx.flex(_row_actions_menu(doc), justify="end", width="100%"),
        ),
        align="center",
        class_name=rx.cond(doc.is_selected, "rag-doc-row-selected", ""),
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
                    rx.button(rx.icon("upload", size=14), "Upload file", color_scheme="jade"),
                    href="/documents/upload",
                ),
                spacing="2",
                wrap="wrap",
            ),
        ),
        api_key_notice(AppState.is_authenticated),
        error_banner(AppState.docs_error),
        rx.cond(
            AppState.bulk_visible_operations.length() > 0,
            rx.vstack(
                rx.foreach(AppState.bulk_visible_operations, _bulk_progress_card),
                spacing="2",
                width="100%",
            ),
        ),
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
                    qp_input(
                        value=AppState.docs_search,
                        on_change=AppState.set_docs_search,
                        placeholder="Search your knowledge base…",
                        aria_label="Search your knowledge base",
                        leading_icon="search",
                        size="2",
                        width=["100%", "100%", "300px"],
                        extra_class="rag-search-input",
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
                error_banner(AppState.bulk_error),
                _bulk_toolbar(),
                _select_all_banner(),
                rx.cond(
                    AppState.filtered_documents.length() > 0,
                    rx.box(
                        rx.table.root(
                            rx.table.header(
                                rx.table.row(
                                    rx.table.column_header_cell(
                                        rx.flex(
                                            _tri_checkbox(
                                                checked=AppState.bulk_header_checked,
                                                disabled=AppState.bulk_page_eligible_count == 0,
                                                color_scheme="jade",
                                                size="2",
                                                class_name="rag-bulk-checkbox",
                                                custom_attrs={"aria-label": "Select all documents on this page"},
                                                on_change=AppState.toggle_select_current_page,
                                                on_click=rx.stop_propagation,
                                            ),
                                            align="center",
                                            justify="center",
                                        ),
                                        width="44px",
                                    ),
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
                                rx.button(rx.icon("upload", size=14), "Upload your first file", color_scheme="jade"),
                                href="/documents/upload",
                            ),
                        ),
                    ),
                ),
                rx.hstack(
                    rx.text(
                        f"Page {AppState.docs_page_number} of {AppState.docs_total_pages} · {AppState.filtered_documents.length()} of {AppState.docs_total_matching:,} matching",
                        class_name="qp-type-caption qp-tabular",
                        color="var(--qp-text-muted)",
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
                    wrap="wrap",
                    spacing="2",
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
        _shared_bulk_confirm_dialog(),
        _bulk_failures_dialog(),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="documents")
