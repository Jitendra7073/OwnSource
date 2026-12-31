"""Centered, end-user-friendly Upload File page (/documents/upload)."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import api_key_notice, error_banner, page_header
from rag_studio.state import AppState, StagedUploadFile


def _source_switcher(active: str) -> rx.Component:
    return rx.hstack(
        rx.link(
            rx.button(
                rx.icon("upload", size=14),
                "Upload file",
                variant="solid" if active == "upload" else "soft",
                color_scheme="jade" if active == "upload" else "gray",
                size="2",
            ),
            href="/documents/upload",
            underline="none",
        ),
        rx.link(
            rx.button(
                rx.icon("video", size=14),
                "YouTube video",
                variant="solid" if active == "youtube" else "soft",
                color_scheme="jade" if active == "youtube" else "gray",
                size="2",
            ),
            href="/documents/youtube",
            underline="none",
        ),
        spacing="2",
        wrap="wrap",
    )


def _format_chip(label: str) -> rx.Component:
    return rx.badge(label, size="1", variant="surface", color_scheme="gray", radius="full")


def _file_tile_visual(item: StagedUploadFile, icon_size: int = 30) -> rx.Component:
    return rx.match(
        item.kind,
        (
            "image",
            rx.image(
                src=item.preview_url,
                width="100%",
                height="100%",
                object_fit="cover",
                border_radius="10px",
                alt=item.name,
            ),
        ),
        (
            "pdf",
            rx.box(
                rx.icon("file-text", size=icon_size, color=rx.color("red", 10)),
                display="flex",
                align_items="center",
                justify_content="center",
                width="100%",
                height="100%",
                border_radius="10px",
                background=rx.color("red", 3),
            ),
        ),
        (
            "office",
            rx.box(
                rx.icon("file-spreadsheet", size=icon_size, color=rx.color("blue", 10)),
                display="flex",
                align_items="center",
                justify_content="center",
                width="100%",
                height="100%",
                border_radius="10px",
                background=rx.color("blue", 3),
            ),
        ),
        (
            "text",
            rx.box(
                rx.icon("file-code", size=icon_size, color="var(--qp-link)"),
                display="flex",
                align_items="center",
                justify_content="center",
                width="100%",
                height="100%",
                border_radius="10px",
                background="var(--qp-surface-selected)",
            ),
        ),
        rx.box(
            rx.icon("file", size=icon_size, color=rx.color("gray", 10)),
            display="flex",
            align_items="center",
            justify_content="center",
            width="100%",
            height="100%",
            border_radius="10px",
            background=rx.color("gray", 3),
        ),
    )


def _staged_file_tile(item: StagedUploadFile, *, full_width: bool = False) -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.box(
                _file_tile_visual(item, icon_size=30),
                width="100%",
                height="76px",
                overflow="hidden",
                border_radius="10px",
            ),
            rx.vstack(
                rx.tooltip(
                    rx.text(
                        item.name,
                        class_name="qp-type-caption",
                        weight="medium",
                        width="100%",
                        text_align="center",
                        style={
                            "overflow": "hidden",
                            "textOverflow": "ellipsis",
                            "whiteSpace": "nowrap",
                        },
                    ),
                    content=item.name,
                ),
                rx.text(
                    item.size_label,
                    size="1",
                    color=rx.color("gray", 10),
                    width="100%",
                    text_align="center",
                ),
                spacing="0",
                width="100%",
                align="center",
            ),
            spacing="2",
            width="100%",
            align="center",
        ),
        rx.icon_button(
            rx.icon("x", size=12),
            size="1",
            variant="solid",
            color_scheme="red",
            radius="full",
            aria_label=f"Remove {item.name}",
            class_name="rag-upload-tile-close",
            position="absolute",
            top="-7px",
            right="-7px",
            width="22px",
            height="22px",
            padding="0",
            z_index="2",
            cursor="pointer",
            on_click=AppState.remove_staged_upload(item.id).stop_propagation,
        ),
        class_name="rag-upload-tile",
        position="relative",
        width="100%" if full_width else "108px",
        flex_shrink="0" if not full_width else "1",
        padding="8px",
        border_radius="14px",
        background="var(--qp-surface)",
        border="1px solid var(--qp-border-control)",
        cursor="pointer",
        _hover={"border_color": "var(--qp-focus)", "background": "var(--qp-surface-hover)"},
        transition="border-color 0.14s ease, background 0.14s ease",
        on_click=AppState.open_upload_preview(item.id),
    )


def _overflow_count_tile() -> rx.Component:
    return rx.box(
        rx.vstack(
            rx.box(
                rx.text(
                    f"+{AppState.overflow_staged_count}",
                    size="5",
                    weight="bold",
                    color="var(--qp-link)",
                ),
                display="flex",
                align_items="center",
                justify_content="center",
                width="100%",
                height="76px",
                border_radius="10px",
                background="var(--qp-surface-selected)",
            ),
            rx.vstack(
                rx.text(
                    "View all",
                    size="1",
                    weight="medium",
                    color=rx.color("gray", 12),
                    text_align="center",
                ),
                rx.text(
                    f"{AppState.staged_upload_count} files",
                    size="1",
                    color=rx.color("gray", 10),
                    text_align="center",
                ),
                spacing="0",
                width="100%",
                align="center",
            ),
            spacing="2",
            width="100%",
            align="center",
        ),
        width="108px",
        flex_shrink="0",
        padding="8px",
        border_radius="14px",
        background=rx.color("gray", 2),
        border=f"1px dashed var(--qp-border-control)",
        cursor="pointer",
        _hover={"border_color": "var(--qp-link)", "background": "var(--qp-surface-selected)"},
        transition="border-color 0.14s ease, background 0.14s ease",
        on_click=AppState.open_upload_grid_preview,
    )


def _selected_files_tray() -> rx.Component:
    return rx.cond(
        AppState.staged_upload_count > 0,
        rx.vstack(
            rx.hstack(
                rx.text(
                    rx.cond(
                        AppState.staged_upload_count == 1,
                        "1 file selected",
                        f"{AppState.staged_upload_count} files selected",
                    ),
                    size="1",
                    weight="medium",
                    color=rx.color("gray", 10),
                ),
                rx.spacer(),
                rx.cond(
                    AppState.staged_upload_count > 1,
                    rx.button(
                        "View all",
                        variant="ghost",
                        color_scheme="jade",
                        size="1",
                        on_click=AppState.open_upload_grid_preview,
                    ),
                ),
                width="100%",
                align="center",
            ),
            rx.flex(
                rx.foreach(AppState.visible_staged_uploads, lambda item: _staged_file_tile(item, full_width=False)),
                rx.cond(AppState.overflow_staged_count > 0, _overflow_count_tile()),
                wrap="wrap",
                gap="14px",
                width="100%",
                padding_top="6px",
                padding_bottom="4px",
            ),
            spacing="2",
            width="100%",
        ),
    )


def _upload_preview_modal() -> rx.Component:
    item = AppState.upload_preview_file
    return rx.dialog.root(
        rx.dialog.content(
            rx.cond(
                AppState.upload_preview_mode == "grid",
                rx.vstack(
                    rx.hstack(
                        rx.vstack(
                            rx.dialog.title(f"Selected files ({AppState.staged_upload_count})", margin="0"),
                            rx.dialog.description(
                                "Click any file to preview it, or hover and press × to remove.",
                                size="2",
                                color=rx.color("gray", 10),
                                margin="0",
                            ),
                            spacing="1",
                            align="start",
                        ),
                        rx.spacer(),
                        rx.icon_button(
                            rx.icon("x", size=16),
                            variant="ghost",
                            color_scheme="gray",
                            size="2",
                            on_click=AppState.close_upload_preview(False),
                            aria_label="Close",
                        ),
                        width="100%",
                        align="start",
                    ),
                    rx.box(
                        rx.grid(
                            rx.foreach(AppState.staged_uploads, lambda f: _staged_file_tile(f, full_width=True)),
                            columns=rx.breakpoints(initial="2", sm="3", md="4"),
                            gap="14px",
                            width="100%",
                            padding="10px 6px",
                        ),
                        max_height="62vh",
                        overflow_y="auto",
                        width="100%",
                    ),
                    rx.hstack(
                        rx.spacer(),
                        rx.button(
                            "Done",
                            variant="soft",
                            color_scheme="gray",
                            on_click=AppState.close_upload_preview(False),
                        ),
                        width="100%",
                    ),
                    spacing="4",
                    width="100%",
                ),
                rx.vstack(
                    rx.hstack(
                        rx.vstack(
                            rx.dialog.title(item.name, margin="0", style={"wordBreak": "break-word"}),
                            rx.hstack(
                                rx.badge(item.suffix, size="1", variant="soft", color_scheme="jade", radius="full"),
                                rx.text(item.size_label, size="1", color=rx.color("gray", 10)),
                                spacing="2",
                                align="center",
                            ),
                            spacing="1",
                            align="start",
                            flex="1",
                            min_width="0",
                        ),
                        rx.icon_button(
                            rx.icon("x", size=16),
                            variant="ghost",
                            color_scheme="gray",
                            size="2",
                            on_click=AppState.close_upload_preview(False),
                            aria_label="Close",
                        ),
                        width="100%",
                        align="start",
                        spacing="3",
                    ),
                    rx.match(
                        item.kind,
                        (
                            "image",
                            rx.center(
                                rx.image(
                                    src=item.preview_url,
                                    max_height="60vh",
                                    max_width="100%",
                                    object_fit="contain",
                                    border_radius="12px",
                                    alt=item.name,
                                ),
                                width="100%",
                                padding="12px",
                                border_radius="12px",
                                background=rx.color("gray", 2),
                                border=f"1px solid {rx.color('gray', 4)}",
                            ),
                        ),
                        (
                            "pdf",
                            rx.box(
                                rx.el.iframe(
                                    referrer_policy="no-referrer",
                                    src=item.preview_url,
                                    title=item.name,
                                    width="100%",
                                    height="600px",
                                    style={"border": "none", "borderRadius": "12px"},
                                ),
                                width="100%",
                                border_radius="12px",
                                overflow="hidden",
                                background=rx.color("gray", 2),
                                border=f"1px solid {rx.color('gray', 5)}",
                            ),
                        ),
                        (
                            "text",
                            rx.box(
                                rx.text(
                                    item.text_preview,
                                    size="1",
                                    class_name="rag-code-mono",
                                    style={"whiteSpace": "pre-wrap", "wordBreak": "break-word"},
                                ),
                                width="100%",
                                max_height="55vh",
                                overflow_y="auto",
                                padding="14px 16px",
                                border_radius="12px",
                                background=rx.color("gray", 2),
                                border=f"1px solid {rx.color('gray', 4)}",
                            ),
                        ),
                        rx.vstack(
                            rx.box(
                                _file_tile_visual(item, icon_size=40),
                                width="88px",
                                height="88px",
                            ),
                            rx.text(item.name, size="2", weight="medium", align="center"),
                            rx.text(
                                "Preview isn’t available for this file format before upload.",
                                size="2",
                                color=rx.color("gray", 10),
                                align="center",
                            ),
                            spacing="3",
                            align="center",
                            justify="center",
                            width="100%",
                            padding_y="44px",
                            border_radius="12px",
                            background=rx.color("gray", 2),
                            border=f"1px solid {rx.color('gray', 4)}",
                        ),
                    ),
                    rx.hstack(
                        rx.cond(
                            AppState.staged_upload_count > 1,
                            rx.button(
                                rx.icon("layout-grid", size=14),
                                f"All files ({AppState.staged_upload_count})",
                                variant="soft",
                                color_scheme="gray",
                                on_click=AppState.open_upload_grid_preview,
                            ),
                        ),
                        rx.spacer(),
                        rx.button(
                            rx.icon("trash-2", size=14),
                            "Remove",
                            variant="soft",
                            color_scheme="red",
                            on_click=AppState.remove_staged_upload(item.id),
                        ),
                        rx.button(
                            "Close",
                            variant="soft",
                            color_scheme="gray",
                            on_click=AppState.close_upload_preview(False),
                        ),
                        width="100%",
                        spacing="2",
                        wrap="wrap",
                    ),
                    spacing="4",
                    width="100%",
                ),
            ),
            max_width=rx.cond(AppState.upload_preview_mode == "grid", "680px", "720px"),
            width="95vw",
        ),
        open=AppState.upload_preview_open,
        on_open_change=AppState.close_upload_preview,
    )


def document_upload_page() -> rx.Component:
    breadcrumb = rx.hstack(
        rx.link(rx.text("Knowledge Base", size="1", color=rx.color("gray", 10)), href="/documents"),
        rx.icon("chevron-right", size=12, color=rx.color("gray", 8)),
        rx.text("Upload file", size="1", weight="medium"),
        spacing="1",
        align="center",
    )

    body = rx.vstack(
        page_header(
            "Add to Knowledge Base",
            "Upload documents so Queriport can read them and answer your questions.",
            breadcrumb=breadcrumb,
            actions=rx.link(
                rx.button(rx.icon("arrow-left", size=14), "Back", variant="soft", color_scheme="gray"),
                href="/documents",
            ),
        ),
        _source_switcher("upload"),
        api_key_notice(AppState.is_authenticated),
        error_banner(AppState.upload_error),
        rx.card(
            rx.vstack(
                rx.upload(
                    rx.vstack(
                        rx.box(
                            rx.icon("cloud-upload", size=32, color="var(--qp-link)"),
                            padding="16px",
                            border_radius="9999px",
                            background="var(--qp-surface-selected)",
                        ),
                        rx.text("Drop your files here, or click to browse", size="3", weight="bold", align="center"),
                        rx.text(
                            f"≤ {AppState.upload_limit_label} stored directly · larger PDFs up to {AppState.upload_raw_limit_label} can be split with confirmation",
                            size="2",
                            color=rx.color("gray", 10),
                            align="center",
                        ),
                        rx.flex(
                            _format_chip("PDF"),
                            _format_chip("Word"),
                            _format_chip("PowerPoint"),
                            _format_chip("Excel"),
                            _format_chip("Markdown"),
                            _format_chip("CSV"),
                            _format_chip("Text"),
                            _format_chip("Images"),
                            wrap="wrap",
                            justify="center",
                            gap="2",
                            padding_top="6px",
                        ),
                        spacing="2",
                        align="center",
                        padding_y=["32px", "44px", "52px"],
                        padding_x="20px",
                    ),
                    id="doc_upload",
                    multiple=True,
                    on_drop=AppState.stage_upload_files(rx.upload_files(upload_id="doc_upload")),
                    border="1.5px dashed var(--qp-border-control)",
                    border_radius="16px",
                    background="var(--qp-surface-subtle)",
                    width="100%",
                    cursor="pointer",
                    class_name="qp-dropzone",
                    transition="border-color 0.15s ease, background-color 0.15s ease",
                ),
                rx.cond(
                    AppState.staging_files,
                    rx.hstack(
                        rx.spinner(size="1", style={"color": "var(--qp-link)"}),
                        rx.text("Preparing previews…", size="1", color=rx.color("gray", 10)),
                        spacing="2",
                        align="center",
                    ),
                ),
                _selected_files_tray(),
                rx.box(
                    rx.hstack(
                        rx.vstack(
                            rx.text("Extract & index images, diagrams, charts, logos & scans", size="2", weight="medium"),
                            rx.text(
                                "Recommended ON so visual content can be found and shown directly in chat (deduplicated & capped safely).",
                                size="1",
                                color=rx.color("gray", 10),
                            ),
                            spacing="0",
                            align="start",
                            flex="1",
                            min_width="0",
                        ),
                        rx.switch(
                            checked=AppState.upload_process_images,
                            on_change=AppState.set_upload_process_images,
                            color_scheme="jade",
                            custom_attrs={"aria-label": "Extract and index images, diagrams, charts, logos, and scans"},
                        ),
                        width="100%",
                        align="center",
                        spacing="3",
                    ),
                    padding="14px 16px",
                    border_radius="12px",
                    background=rx.color("gray", 2),
                    border=f"1px solid {rx.color('gray', 4)}",
                    width="100%",
                ),
                rx.vstack(
                    rx.button(
                        rx.icon(
                            rx.cond(AppState.upload_advanced_open, "chevron-down", "chevron-right"),
                            size=14,
                        ),
                        rx.text("Advanced options", size="1", weight="medium"),
                        variant="ghost",
                        color_scheme="gray",
                        size="1",
                        on_click=AppState.toggle_upload_advanced,
                    ),
                    rx.cond(
                        AppState.upload_advanced_open,
                        rx.grid(
                            rx.vstack(
                                rx.hstack(
                                    rx.text("Section length", size="1", weight="medium"),
                                    rx.spacer(),
                                    rx.badge(f"{AppState.upload_chunk_size}", variant="soft", color_scheme="jade"),
                                    width="100%",
                                ),
                                rx.slider(
                                    default_value=[1000],
                                    value=[AppState.upload_chunk_size],
                                    min=200,
                                    max=2000,
                                    step=50,
                                    on_change=AppState.set_upload_chunk_size,
                                    color_scheme="jade",
                                    width="100%",
                                    custom_attrs={"aria-label": "Section length"},
                                ),
                                width="100%",
                                spacing="2",
                            ),
                            rx.vstack(
                                rx.hstack(
                                    rx.text("Section overlap", size="1", weight="medium"),
                                    rx.spacer(),
                                    rx.badge(f"{AppState.upload_chunk_overlap}", variant="soft", color_scheme="gray"),
                                    width="100%",
                                ),
                                rx.slider(
                                    default_value=[200],
                                    value=[AppState.upload_chunk_overlap],
                                    min=0,
                                    max=500,
                                    step=25,
                                    on_change=AppState.set_upload_chunk_overlap,
                                    width="100%",
                                    custom_attrs={"aria-label": "Section overlap"},
                                ),
                                width="100%",
                                spacing="2",
                            ),
                            columns=rx.breakpoints(initial="1", sm="2"),
                            spacing="4",
                            width="100%",
                            padding="16px",
                            border_radius="12px",
                            border=f"1px solid {rx.color('gray', 4)}",
                            background=rx.color("gray", 2),
                        ),
                    ),
                    rx.cond(
                        AppState.upload_overlap_invalid,
                        rx.callout(
                            "Section overlap must be smaller than section length.",
                            icon="triangle-alert",
                            color_scheme="red",
                            size="1",
                            width="100%",
                            role="alert",
                        ),
                    ),
                    spacing="2",
                    width="100%",
                    align="start",
                ),
                rx.button(
                    rx.icon("upload", size=15),
                    rx.cond(
                        AppState.uploading,
                        "Uploading…",
                        rx.cond(
                            AppState.staged_upload_count > 1,
                            f"Upload {AppState.staged_upload_count} files",
                            "Upload file",
                        ),
                    ),
                    color_scheme="jade",
                    size="3",
                    width="100%",
                    loading=AppState.uploading,
                    disabled=AppState.uploading | AppState.staging_files | AppState.upload_overlap_invalid | (AppState.staged_upload_count == 0),
                    on_click=AppState.submit_staged_uploads,
                ),
                spacing="4",
                width="100%",
            ),
            width="100%",
            padding=["18px", "24px", "28px"],
            variant="surface",
        ),
        _upload_preview_modal(),
        rx.dialog.root(
            rx.dialog.content(
                rx.vstack(
                    rx.hstack(
                        rx.box(
                            rx.icon("triangle-alert", size=20, color=rx.color("amber", 10)),
                            padding="9px",
                            border_radius="10px",
                            background=rx.color("amber", 3),
                        ),
                        rx.vstack(
                            rx.dialog.title("File exceeds cloud storage limit", margin="0"),
                            rx.dialog.description(
                                f"'{AppState.oversize_filename}' is {AppState.oversize_size_mb} MB — above the {AppState.upload_limit_label} limit.",
                                size="2",
                                color=rx.color("gray", 11),
                                margin="0",
                            ),
                            spacing="1",
                            align="start",
                        ),
                        spacing="3",
                        align="start",
                    ),
                    rx.cond(
                        AppState.oversize_is_pdf,
                        rx.callout(
                            f"Recommended: Split this PDF along page boundaries into ~{AppState.oversize_est_parts} smaller parts (≤ 9 MB each). It stays grouped as one single document in your Knowledge Base, Chat, and Trash.",
                            icon="layers",
                            color_scheme="jade",
                            variant="soft",
                            size="1",
                            width="100%",
                        ),
                        rx.callout(
                            "Only PDF files can be automatically split into smaller cloud parts. You can still extract and index this file for Q&A without storing the original in cloud storage.",
                            icon="info",
                            color_scheme="amber",
                            variant="soft",
                            size="1",
                            width="100%",
                        ),
                    ),
                    rx.hstack(
                        rx.button(
                            "Cancel",
                            variant="soft",
                            color_scheme="gray",
                            on_click=AppState.cancel_oversize_upload,
                        ),
                        rx.spacer(),
                        rx.button(
                            rx.icon("sparkles", size=14),
                            "Index for Q&A only",
                            variant="soft",
                            color_scheme="gray",
                            loading=AppState.uploading,
                            on_click=AppState.confirm_oversize_upload("rag_only"),
                        ),
                        rx.cond(
                            AppState.oversize_is_pdf,
                            rx.button(
                                rx.icon("layers", size=14),
                                "Split & Upload",
                                color_scheme="jade",
                                loading=AppState.uploading,
                                on_click=AppState.confirm_oversize_upload("split"),
                            ),
                        ),
                        width="100%",
                        spacing="2",
                        wrap="wrap",
                    ),
                    spacing="4",
                    width="100%",
                ),
                max_width="520px",
            ),
            open=AppState.oversize_dialog_open,
            on_open_change=AppState.on_oversize_open_change,
        ),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="upload")
