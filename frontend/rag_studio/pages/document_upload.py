"""Centered, end-user-friendly Upload File page (/documents/upload)."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import api_key_notice, error_banner, page_header
from rag_studio.state import AppState


def _source_switcher(active: str) -> rx.Component:
    return rx.hstack(
        rx.link(
            rx.button(
                rx.icon("upload", size=14),
                "Upload file",
                variant="solid" if active == "upload" else "soft",
                color_scheme="orange" if active == "upload" else "gray",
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
                color_scheme="orange" if active == "youtube" else "gray",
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
            "Upload a document so RAG Studio can read it and answer your questions.",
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
                            rx.icon("cloud-upload", size=32, color=rx.color("orange", 10)),
                            padding="16px",
                            border_radius="9999px",
                            background=rx.color("orange", 3),
                        ),
                        rx.text("Drop your file here, or click to browse", size="3", weight="bold", align="center"),
                        rx.text(
                            f"One file at a time · ≤ {AppState.upload_limit_label} stored directly (larger PDFs up to {AppState.upload_raw_limit_label} can be split with confirmation)",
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
                        padding_y=["36px", "48px", "56px"],
                        padding_x="20px",
                    ),
                    id="doc_upload",
                    multiple=False,
                    border=f"1.5px dashed {rx.color('gray', 7)}",
                    border_radius="16px",
                    background=rx.color("gray", 2),
                    width="100%",
                    cursor="pointer",
                    _hover={"border_color": rx.color("orange", 8), "background": rx.color("orange", 1)},
                    transition="border-color 0.15s ease, background 0.15s ease",
                ),
                rx.cond(
                    rx.selected_files("doc_upload").length() > 0,
                    rx.foreach(
                        rx.selected_files("doc_upload"),
                        lambda name: rx.hstack(
                            rx.box(
                                rx.icon("file-check", size=17, color=rx.color("green", 10)),
                                padding="9px",
                                border_radius="10px",
                                background=rx.color("green", 3),
                                flex_shrink="0",
                            ),
                            rx.vstack(
                                rx.text(name, size="2", weight="medium", truncate=True),
                                rx.text("Ready to upload", size="1", color=rx.color("green", 10)),
                                spacing="0",
                                align="start",
                                flex="1",
                                min_width="0",
                            ),
                            rx.button(
                                "Remove",
                                size="1",
                                variant="ghost",
                                color_scheme="gray",
                                on_click=rx.clear_selected_files("doc_upload"),
                            ),
                            width="100%",
                            padding="12px 14px",
                            border_radius="12px",
                            background=rx.color("gray", 2),
                            border=f"1px solid {rx.color('gray', 5)}",
                            align="center",
                            spacing="3",
                        ),
                    ),
                ),
                rx.box(
                    rx.hstack(
                        rx.vstack(
                            rx.text("Read text inside images & charts", size="2", weight="medium"),
                            rx.text(
                                "Turn this on for scanned PDFs, screenshots, or standalone images.",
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
                            color_scheme="orange",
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
                                    rx.badge(f"{AppState.upload_chunk_size}", variant="soft", color_scheme="orange"),
                                    width="100%",
                                ),
                                rx.slider(
                                    default_value=[1000],
                                    value=[AppState.upload_chunk_size],
                                    min=200,
                                    max=2000,
                                    step=50,
                                    on_change=AppState.set_upload_chunk_size,
                                    color_scheme="orange",
                                    width="100%",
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
                        ),
                    ),
                    spacing="2",
                    width="100%",
                    align="start",
                ),
                rx.button(
                    rx.icon("upload", size=15),
                    rx.cond(AppState.uploading, "Uploading…", "Upload file"),
                    color_scheme="orange",
                    size="3",
                    width="100%",
                    loading=AppState.uploading,
                    disabled=AppState.uploading | AppState.upload_overlap_invalid | (rx.selected_files("doc_upload").length() == 0),
                    on_click=AppState.handle_document_upload(rx.upload_files(upload_id="doc_upload")),
                ),
                spacing="4",
                width="100%",
            ),
            width="100%",
            padding=["18px", "24px", "28px"],
            variant="surface",
        ),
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
                            color_scheme="orange",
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
                                color_scheme="orange",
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
        ),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="upload")
