"""Centered, end-user-friendly YouTube Import page (/documents/youtube)."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.form_controls import qp_input
from rag_studio.components.layout import app_shell
from rag_studio.components.ui import api_key_notice, error_banner, page_header
from rag_studio.pages.document_upload import _source_switcher
from rag_studio.state import AppState


def document_youtube_page() -> rx.Component:
    breadcrumb = rx.hstack(
        rx.link(rx.text("Knowledge Base", size="1", color=rx.color("gray", 10)), href="/documents"),
        rx.icon("chevron-right", size=12, color=rx.color("gray", 8)),
        rx.text("YouTube video", size="1", weight="medium"),
        spacing="1",
        align="center",
    )

    body = rx.vstack(
        page_header(
            "Add to Knowledge Base",
            "Paste a YouTube link to save its transcript and ask questions about the video.",
            breadcrumb=breadcrumb,
            actions=rx.link(
                rx.button(rx.icon("arrow-left", size=14), "Back", variant="soft", color_scheme="gray"),
                href="/documents",
            ),
        ),
        _source_switcher("youtube"),
        api_key_notice(AppState.is_authenticated),
        error_banner(AppState.youtube_error),
        rx.card(
            rx.vstack(
                rx.vstack(
                    rx.hstack(
                        rx.text("YouTube link", size="2", weight="medium"),
                        rx.spacer(),
                        rx.button(
                            rx.icon("sparkles", size=13),
                            "Try sample video",
                            size="1",
                            variant="ghost",
                            color_scheme="gray",
                            on_click=AppState.set_youtube_input("https://www.youtube.com/watch?v=Gfr50f6ZBvo"),
                        ),
                        width="100%",
                        align="center",
                    ),
                    qp_input(
                        value=AppState.youtube_input,
                        on_change=AppState.set_youtube_input,
                        placeholder="https://www.youtube.com/watch?v=...",
                        aria_label="YouTube link",
                        leading_icon="video",
                        leading_icon_color=rx.color("red", 10),
                        size="3",
                        width="100%",
                        extra_class="rag-search-input",
                    ),
                    rx.cond(
                        AppState.youtube_input != "",
                        rx.cond(
                            AppState.youtube_id_valid,
                            rx.badge(
                                rx.icon("circle-check", size=12),
                                "Valid YouTube video detected",
                                color_scheme="green",
                                variant="soft",
                                radius="full",
                                custom_attrs={"role": "status"},
                            ),
                            rx.badge(
                                rx.icon("circle-x", size=12),
                                "Please paste a valid YouTube URL or 11-character video ID",
                                color_scheme="red",
                                variant="soft",
                                radius="full",
                                custom_attrs={"role": "alert"},
                            ),
                        ),
                    ),
                    width="100%",
                    spacing="2",
                    align="start",
                ),
                # Live thumbnail preview when a valid YouTube URL is entered
                rx.cond(
                    AppState.youtube_id_valid,
                    rx.box(
                        rx.image(
                            src=f"https://img.youtube.com/vi/{AppState.parsed_youtube_id}/hqdefault.jpg",
                            alt="YouTube video preview",
                            width="100%",
                            max_height="340px",
                            object_fit="cover",
                            border_radius="12px",
                        ),
                        width="100%",
                        overflow="hidden",
                        border_radius="14px",
                        border=f"1px solid {rx.color('gray', 5)}",
                        background=rx.color("gray", 2),
                    ),
                    rx.box(
                        rx.vstack(
                            rx.box(
                                rx.icon("video", size=28, color=rx.color("red", 10)),
                                padding="14px",
                                border_radius="9999px",
                                background=rx.color("red", 3),
                            ),
                            rx.text("Paste a YouTube link above to preview it", size="2", weight="medium", color=rx.color("gray", 11), align="center"),
                            rx.text(
                                "Works with standard watch links, youtu.be short links, and Shorts.",
                                size="1",
                                color=rx.color("gray", 9),
                                align="center",
                            ),
                            spacing="2",
                            align="center",
                            padding_y=["28px", "36px", "42px"],
                            padding_x="16px",
                        ),
                        width="100%",
                        border_radius="14px",
                        border=f"1px dashed {rx.color('gray', 6)}",
                        background=rx.color("gray", 2),
                    ),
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
                                    rx.badge(f"{AppState.youtube_chunk_size}", variant="soft", color_scheme="jade", class_name="qp-tabular"),
                                    width="100%",
                                ),
                                rx.slider(
                                    default_value=[1000],
                                    value=[AppState.youtube_chunk_size],
                                    min=200,
                                    max=2000,
                                    step=50,
                                    on_change=AppState.set_youtube_chunk_size,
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
                                    rx.badge(f"{AppState.youtube_chunk_overlap}", variant="soft", color_scheme="gray"),
                                    width="100%",
                                ),
                                rx.slider(
                                    default_value=[200],
                                    value=[AppState.youtube_chunk_overlap],
                                    min=0,
                                    max=500,
                                    step=25,
                                    on_change=AppState.set_youtube_chunk_overlap,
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
                        AppState.youtube_overlap_invalid,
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
                    rx.icon("plus", size=15),
                    rx.cond(AppState.youtube_submitting, "Importing…", "Import video"),
                    color_scheme="jade",
                    class_name="qp-primary-btn",
                    size="3",
                    width="100%",
                    loading=AppState.youtube_submitting,
                    disabled=(~AppState.youtube_id_valid) | AppState.youtube_overlap_invalid | AppState.youtube_submitting,
                    on_click=AppState.submit_youtube,
                ),
                spacing="4",
                width="100%",
            ),
            width="100%",
            padding=["18px", "24px", "28px"],
            variant="surface",
        ),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="youtube")
