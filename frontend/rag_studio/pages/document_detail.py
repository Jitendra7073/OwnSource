"""Mobile-first Document Details page (/documents/[document_id]) with clean preview, toggle, and collapsed technical info."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import error_banner, source_type_badge, stat_card, state_badge
from rag_studio.state import AppState, AssetItem


def _meta_row(label: str, value: rx.Component) -> rx.Component:
    return rx.hstack(
        rx.text(label, size="2", color=rx.color("gray", 10), min_width="140px"),
        value,
        width="100%",
        padding_y="8px",
        border_bottom=f"1px solid {rx.color('gray', 4)}",
        align="center",
        wrap="wrap",
        spacing="2",
    )


def _transcript_chunk_card(chunk) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.badge(f"Section {chunk.ordinal}", size="1", variant="soft", color_scheme="jade"),
            rx.text(chunk.content, size="2", white_space="pre-wrap", line_height="1.65"),
            spacing="2",
            align="start",
        ),
        padding="14px",
        border_radius="12px",
        background=rx.color("gray", 2),
        border=f"1px solid {rx.color('gray', 4)}",
        width="100%",
    )


def _youtube_preview_panel() -> rx.Component:
    return rx.card(
        rx.vstack(
            rx.hstack(
                rx.segmented_control.root(
                    rx.segmented_control.item("Video", value="video"),
                    rx.segmented_control.item("Transcript", value="transcript"),
                    value=AppState.youtube_preview_tab,
                    on_change=AppState.set_youtube_preview_tab,
                    size="2",
                ),
                rx.spacer(),
                rx.hstack(
                    rx.cond(
                        (AppState.youtube_preview_tab == "transcript") & (AppState.transcript_text != ""),
                        rx.button(
                            rx.icon("copy", size=13),
                            "Copy transcript",
                            size="1",
                            variant="soft",
                            color_scheme="gray",
                            on_click=AppState.copy_text(AppState.transcript_text, "Transcript copied"),
                        ),
                    ),
                    rx.cond(
                        AppState.preview_url != "",
                        rx.link(
                            rx.button(rx.icon("external-link", size=13), "Open on YouTube", size="1", color_scheme="gray", variant="soft"),
                            href=AppState.preview_url,
                            is_external=True,
                        ),
                    ),
                    spacing="2",
                    wrap="wrap",
                ),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="2",
            ),
            rx.cond(
                AppState.youtube_preview_tab == "video",
                rx.cond(
                    AppState.preview_loading,
                    rx.center(rx.spinner(size="2"), padding_y="48px", width="100%"),
                    rx.cond(
                        AppState.preview_embed_url != "",
                        rx.box(
                            rx.el.iframe(
                                sandbox="allow-scripts allow-same-origin allow-presentation",
                                referrer_policy="strict-origin",
                                src=AppState.preview_embed_url,
                                title=AppState.active_document.name,
                                allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share",
                                allow_full_screen=True,
                                style={
                                    "position": "absolute",
                                    "top": "0",
                                    "left": "0",
                                    "width": "100%",
                                    "height": "100%",
                                    "border": "none",
                                },
                            ),
                            position="relative",
                            width="100%",
                            padding_bottom="56.25%",
                            border_radius="12px",
                            overflow="hidden",
                            border=f"1px solid {rx.color('gray', 5)}",
                            background="black",
                        ),
                        rx.callout(
                            AppState.preview_error,
                            icon="triangle-alert",
                            color_scheme="amber",
                            variant="soft",
                            width="100%",
                            role="alert",
                        ),
                    ),
                ),
                rx.cond(
                    AppState.transcript_loading,
                    rx.center(rx.spinner(size="2"), padding_y="48px", width="100%"),
                    rx.cond(
                        AppState.transcript_error != "",
                        rx.callout(AppState.transcript_error, icon="triangle-alert", color_scheme="red", width="100%", role="alert"),
                        rx.cond(
                            AppState.transcript_chunks.length() > 0,
                            rx.box(
                                rx.vstack(
                                    rx.foreach(AppState.transcript_chunks, _transcript_chunk_card),
                                    spacing="2",
                                    width="100%",
                                ),
                                max_height="540px",
                                overflow_y="auto",
                                width="100%",
                                class_name="rag-scroll",
                            ),
                            rx.callout(
                                "Transcript will appear here once processing completes.",
                                icon="info",
                                color_scheme="gray",
                                variant="soft",
                                width="100%",
                            ),
                        ),
                    ),
                ),
            ),
            spacing="3",
            width="100%",
        ),
        width="100%",
        variant="surface",
    )


def _preview_panel() -> rx.Component:
    return rx.cond(
        AppState.active_document.source_type == "youtube",
        _youtube_preview_panel(),
        rx.card(
            rx.vstack(
                rx.hstack(
                    rx.hstack(
                        rx.icon("eye", size=16, color="var(--qp-link)"),
                        rx.text("Preview", size="3", weight="bold"),
                        spacing="2",
                        align="center",
                    ),
                    rx.spacer(),
                    rx.hstack(
                        rx.button(
                            rx.icon("refresh-cw", size=13),
                            "Reload",
                            size="1",
                            variant="soft",
                            color_scheme="gray",
                            loading=AppState.preview_loading,
                            on_click=AppState.load_document_preview(AppState.active_document.id),
                        ),
                        rx.cond(
                            AppState.preview_url != "",
                            rx.link(
                                rx.button(rx.icon("external-link", size=13), "Open / Download", size="1", variant="soft", color_scheme="jade"),
                                href=AppState.preview_url,
                                is_external=True,
                            ),
                        ),
                        spacing="2",
                        wrap="wrap",
                    ),
                    width="100%",
                    align="center",
                    wrap="wrap",
                    spacing="2",
                ),
                rx.cond(
                    AppState.preview_error != "",
                    rx.callout(AppState.preview_error, icon="triangle-alert", color_scheme="amber", size="1", width="100%", role="alert"),
                ),
                rx.cond(
                    AppState.preview_parts.length() > 1,
                    rx.hstack(
                        rx.text("Split PDF parts:", size="1", weight="medium", color=rx.color("gray", 10)),
                        rx.foreach(
                            AppState.preview_parts,
                            lambda p: rx.button(
                                p.label,
                                size="1",
                                variant=rx.cond(AppState.preview_active_part == p.part, "solid", "soft"),
                                color_scheme=rx.cond(AppState.preview_active_part == p.part, "jade", "gray"),
                                on_click=AppState.select_preview_part(p.part),
                            ),
                        ),
                        spacing="2",
                        align="center",
                        wrap="wrap",
                        width="100%",
                    ),
                ),
                rx.cond(
                    AppState.preview_loading,
                    rx.center(rx.spinner(size="2"), padding_y="48px", width="100%"),
                    rx.cond(
                        AppState.preview_kind == "rag_only",
                        rx.vstack(
                            rx.callout(
                                "This oversized file was indexed for Q&A without storing the original in cloud storage. All extracted sections below are searchable in Chat.",
                                icon="info",
                                color_scheme="amber",
                                variant="soft",
                                size="1",
                                width="100%",
                            ),
                            rx.cond(
                                AppState.transcript_loading,
                                rx.center(rx.spinner(size="2"), padding_y="24px", width="100%"),
                                rx.cond(
                                    AppState.transcript_chunks.length() > 0,
                                    rx.box(
                                        rx.vstack(
                                            rx.foreach(AppState.transcript_chunks, _transcript_chunk_card),
                                            spacing="2",
                                            width="100%",
                                        ),
                                        max_height="520px",
                                        overflow_y="auto",
                                        width="100%",
                                        class_name="rag-scroll",
                                    ),
                                    rx.callout(
                                        "Extracted sections will appear here once processing finishes.",
                                        icon="info",
                                        color_scheme="gray",
                                        variant="soft",
                                        width="100%",
                                    ),
                                ),
                            ),
                            spacing="3",
                            width="100%",
                        ),
                        rx.cond(
                            AppState.preview_url != "",
                            rx.cond(
                                AppState.preview_is_image,
                                rx.center(
                                    rx.image(
                                        src=AppState.preview_url,
                                        alt=AppState.active_document.name,
                                        max_height="520px",
                                        border_radius="12px",
                                        object_fit="contain",
                                    ),
                                    width="100%",
                                    padding="12px",
                                    background=rx.color("gray", 2),
                                    border_radius="12px",
                                ),
                                rx.cond(
                                    AppState.preview_is_pdf,
                                    rx.box(
                                        rx.el.iframe(
                                            title="Document preview",
                                            referrer_policy="no-referrer",
                                            src=AppState.preview_url,
                                            width="100%",
                                            height="600px",
                                            style={"border": "none", "borderRadius": "12px"},
                                        ),
                                        width="100%",
                                        border=f"1px solid {rx.color('gray', 5)}",
                                        border_radius="12px",
                                        overflow="hidden",
                                    ),
                                    rx.callout(
                                        "Your file is safely saved. Click 'Open / Download' above to view it.",
                                        icon="circle-check",
                                        color_scheme="green",
                                        variant="soft",
                                        width="100%",
                                    ),
                                ),
                            ),
                            rx.callout(
                                "Preview will be available once processing finishes.",
                                icon="info",
                                color_scheme="gray",
                                variant="soft",
                                width="100%",
                            ),
                        ),
                    ),
                ),
                spacing="3",
                width="100%",
            ),
            width="100%",
            variant="surface",
        ),
    )


def _extracted_asset_card(asset: AssetItem) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.cond(
                asset.unavailable | (asset.url == ""),
                rx.center(
                    rx.icon("image-off", size=20, color=rx.color("gray", 8)),
                    width="100%",
                    height="120px",
                    border_radius="8px",
                    background=rx.color("gray", 3),
                ),
                rx.image(
                    src=asset.url,
                    alt=asset.title,
                    width="100%",
                    height="120px",
                    object_fit="contain",
                    border_radius="8px",
                    background=rx.color("gray", 1),
                    cursor="pointer",
                    on_click=AppState.open_asset_lightbox(asset),
                ),
            ),
            rx.hstack(
                rx.badge(asset.asset_type, size="1", variant="soft", color_scheme="jade"),
                rx.cond(asset.page_label != "", rx.badge(asset.page_label, size="1", variant="surface", color_scheme="gray")),
                spacing="1",
                wrap="wrap",
            ),
            rx.text(asset.title, size="1", weight="medium", truncate=True, width="100%"),
            spacing="2",
            width="100%",
        ),
        padding="10px",
        border_radius="12px",
        border="1px solid var(--qp-border-control)",
        background="var(--qp-surface)",
        class_name="rag-asset-card",
    )


def _extracted_assets_panel() -> rx.Component:
    return rx.card(
        rx.vstack(
            rx.hstack(
                rx.icon("images", size=16, color="var(--qp-link)"),
                rx.text("Extracted visuals", size="3", weight="bold"),
                rx.badge(AppState.doc_assets.length(), size="1", variant="soft", color_scheme="jade"),
                rx.spacer(),
                rx.button(
                    rx.icon("refresh-cw", size=13),
                    "Reload",
                    size="1",
                    variant="soft",
                    color_scheme="gray",
                    loading=AppState.doc_assets_loading,
                    on_click=AppState.load_document_assets(AppState.active_document.id),
                ),
                width="100%",
                align="center",
            ),
            rx.cond(
                AppState.doc_assets_loading,
                rx.center(rx.spinner(size="2"), padding_y="24px", width="100%"),
                rx.cond(
                    AppState.doc_assets.length() > 0,
                    rx.box(
                        rx.foreach(AppState.doc_assets, _extracted_asset_card),
                        class_name="rag-asset-grid",
                        width="100%",
                    ),
                    rx.text(
                        "No extracted visual assets stored for this document yet.",
                        size="2",
                        color=rx.color("gray", 10),
                    ),
                ),
            ),
            spacing="3",
            width="100%",
        ),
        width="100%",
        variant="surface",
    )


def document_detail_page() -> rx.Component:
    doc = AppState.active_document

    breadcrumb = rx.hstack(
        rx.link(rx.text("Knowledge Base", size="1", color=rx.color("gray", 10)), href="/documents"),
        rx.icon("chevron-right", size=12, color=rx.color("gray", 8)),
        rx.text(rx.cond(doc.name != "", doc.name, "Document"), size="1", weight="medium", max_width="240px", truncate=True),
        spacing="1",
        align="center",
    )

    actions_menu = rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.icon_button(
                rx.cond(AppState.busy_doc_id == doc.id, rx.spinner(size="1"), rx.icon("ellipsis", size=16)),
                size="2",
                variant="surface",
                color_scheme="gray",
                disabled=AppState.busy_doc_id == doc.id,
                aria_label="More actions",
                cursor="pointer",
            )
        ),
        rx.dropdown_menu.content(
            rx.dropdown_menu.item(
                rx.hstack(rx.icon("refresh-cw", size=14), rx.text("Refresh"), spacing="2", align="center"),
                on_click=AppState.load_document_detail,
            ),
            rx.dropdown_menu.item(
                rx.hstack(rx.icon("copy", size=14), rx.text("Copy ID"), spacing="2", align="center"),
                on_click=AppState.copy_text(doc.id, "Document ID copied"),
            ),
            rx.dropdown_menu.separator(),
            rx.cond(
                doc.deleted_at != "",
                rx.dropdown_menu.item(
                    rx.hstack(rx.icon("rotate-ccw", size=14, color=rx.color("green", 10)), rx.text("Restore"), spacing="2", align="center"),
                    on_click=AppState.restore_document(doc.id),
                ),
                rx.dropdown_menu.item(
                    rx.hstack(rx.icon("trash-2", size=14), rx.text("Move to Trash"), spacing="2", align="center"),
                    color_scheme="red",
                    on_click=AppState.trash_document(doc.id),
                ),
            ),
            align="end",
            width="180px",
        ),
    )

    body = rx.vstack(
        breadcrumb,
        error_banner(AppState.doc_detail_error),
        rx.cond(
            doc.deleted_at != "",
            rx.callout(
                f"This item is in Trash (removed {doc.deleted_at}) and is excluded from chat answers.",
                icon="trash-2",
                color_scheme="red",
                variant="soft",
                width="100%",
            ),
        ),
        rx.cond(
            AppState.doc_detail_loading,
            rx.center(rx.spinner(size="3"), padding_y="64px", width="100%"),
            rx.vstack(
                # Clean hero header card
                rx.card(
                    rx.vstack(
                        rx.hstack(
                            rx.box(
                                rx.cond(
                                    doc.source_type == "youtube",
                                    rx.icon("video", size=22, color=rx.color("red", 10)),
                                    rx.icon("file-text", size=22, color="var(--qp-link)"),
                                ),
                                padding="12px",
                                border_radius="12px",
                                background=rx.cond(doc.source_type == "youtube", rx.color("red", 3), "var(--qp-surface-selected)"),
                                flex_shrink="0",
                            ),
                            rx.vstack(
                                rx.heading(
                                    rx.cond(doc.name != "", doc.name, "Untitled source"),
                                    size=rx.breakpoints(initial="4", md="5"),
                                    weight="bold",
                                    line_height="1.25",
                                ),
                                rx.hstack(
                                    state_badge(doc.state),
                                    source_type_badge(doc.source_type),
                                    rx.text(f"Added {doc.created_at}", size="1", color=rx.color("gray", 10)),
                                    spacing="2",
                                    align="center",
                                    wrap="wrap",
                                ),
                                spacing="2",
                                align="start",
                                flex="1",
                                min_width="0",
                            ),
                            rx.hstack(
                                rx.cond(
                                    (doc.state == "ready") & doc.retrieval_enabled & (doc.deleted_at == ""),
                                    rx.link(
                                        rx.button(rx.icon("message-square-text", size=14), "Chat", color_scheme="jade"),
                                        href=f"/chat?doc={doc.id}",
                                    ),
                                ),
                                actions_menu,
                                spacing="2",
                                align="center",
                            ),
                            width="100%",
                            align="start",
                            wrap="wrap",
                            spacing="3",
                        ),
                        rx.separator(),
                        rx.hstack(
                            rx.hstack(
                                rx.switch(
                                    checked=doc.retrieval_enabled,
                                    disabled=(doc.state != "ready") | (doc.deleted_at != ""),
                                    on_change=lambda v: AppState.toggle_document_retrieval(doc.id, v),
                                    color_scheme="jade",
                                    custom_attrs={"aria-label": "Use in chat answers"},
                                ),
                                rx.vstack(
                                    rx.text("Use in chat answers", size="2", weight="medium"),
                                    rx.text(
                                        rx.cond(
                                            doc.retrieval_enabled,
                                            "Active — Queriport can pull answers from this source.",
                                            "Paused — hidden from answers without deleting.",
                                        ),
                                        size="1",
                                        color=rx.color("gray", 10),
                                    ),
                                    spacing="0",
                                    align="start",
                                ),
                                spacing="3",
                                align="center",
                            ),
                            width="100%",
                            align="center",
                        ),
                        spacing="4",
                        width="100%",
                    ),
                    width="100%",
                    variant="surface",
                ),
                # Compact responsive metadata strip
                rx.grid(
                    stat_card("Status", doc.state, "activity", "gray"),
                    stat_card("Sections indexed", doc.chunk_count, "layers", "jade"),
                    stat_card(
                        "Image scan",
                        rx.cond(doc.process_images, "On", "Off"),
                        "scan-eye",
                        "gray",
                    ),
                    stat_card(
                        "Type",
                        rx.cond(doc.source_type == "youtube", "YouTube", "File"),
                        "file-text",
                        "gray",
                    ),
                    columns=rx.breakpoints(initial="2", md="4"),
                    spacing="3",
                    width="100%",
                ),
                # Full-width Preview panel
                _preview_panel(),
                # Extracted visual assets gallery
                _extracted_assets_panel(),
                # Collapsed-by-default Technical details
                rx.card(
                    rx.vstack(
                        rx.hstack(
                            rx.icon(rx.cond(AppState.doc_tech_details_open, "chevron-down", "chevron-right"), size=15, color=rx.color("gray", 10)),
                            rx.text("Technical details", size="2", weight="medium", color=rx.color("gray", 11)),
                            spacing="2",
                            align="center",
                            width="100%",
                            cursor="pointer",
                            on_click=AppState.toggle_doc_tech_details,
                        ),
                        rx.cond(
                            AppState.doc_tech_details_open,
                            rx.vstack(
                                rx.separator(),
                                _meta_row(
                                    "Document ID",
                                    rx.hstack(
                                        rx.text(doc.id, class_name="qp-type-code", style={"overflowWrap": "anywhere"}),
                                        rx.icon_button(
                                            rx.icon("copy", size=12),
                                            size="1",
                                            variant="ghost",
                                            aria_label="Copy document ID",
                                            on_click=AppState.copy_text(doc.id, "Document ID copied"),
                                        ),
                                        spacing="1",
                                        align="center",
                                        wrap="wrap",
                                    ),
                                ),
                                _meta_row("Storage mode", rx.text(doc.storage_mode, size="2")),
                                _meta_row("Cloud asset", rx.text(rx.cond(doc.cloud_public_id != "", doc.cloud_public_id, "—"), size="1", class_name="rag-code-mono")),
                                _meta_row("Section length", rx.text(f"{doc.chunk_size} chars", size="2")),
                                _meta_row("Section overlap", rx.text(f"{doc.chunk_overlap} chars", size="2")),
                                spacing="1",
                                width="100%",
                            ),
                        ),
                        spacing="2",
                        width="100%",
                    ),
                    width="100%",
                    variant="surface",
                ),
                spacing="4",
                width="100%",
            ),
        ),
        spacing="4",
        width="100%",
    )
    return app_shell(
        rx.fragment(
            body,
            rx.dialog.root(
                rx.dialog.content(
                    rx.vstack(
                        rx.hstack(
                            rx.dialog.title(AppState.active_asset.title, margin="0", size="4"),
                            rx.spacer(),
                            rx.dialog.close(rx.icon_button(rx.icon("x", size=16), variant="ghost", size="1", color_scheme="gray", aria_label="Close")),
                            width="100%",
                            align="center",
                        ),
                        rx.cond(
                            ~AppState.active_asset.unavailable & (AppState.active_asset.url != ""),
                            rx.center(
                                rx.image(
                                    src=AppState.active_asset.url,
                                    alt=AppState.active_asset.title,
                                    max_height="62vh",
                                    max_width="100%",
                                    object_fit="contain",
                                    border_radius="10px",
                                ),
                                width="100%",
                                padding="12px",
                                background=rx.color("gray", 2),
                                border_radius="12px",
                            ),
                        ),
                        rx.cond(
                            AppState.active_asset.caption != "",
                            rx.text(AppState.active_asset.caption, size="2", color=rx.color("gray", 11)),
                        ),
                        rx.cond(
                            ~AppState.active_asset.unavailable & (AppState.active_asset.download_url != ""),
                            rx.hstack(
                                rx.spacer(),
                                rx.link(
                                    rx.button(rx.icon("download", size=14), "Download image", size="2", color_scheme="jade"),
                                    href=AppState.active_asset.download_url,
                                    is_external=True,
                                ),
                                width="100%",
                            ),
                        ),
                        spacing="3",
                        width="100%",
                    ),
                    max_width="760px",
                ),
                open=AppState.asset_lightbox_open,
                on_open_change=AppState.close_asset_lightbox,
            ),
        ),
        active_nav="documents",
    )
