"""Nested live job monitor (/documents/jobs/[job_id]) with Cloudinary resume banner & preview."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import error_banner, page_header, state_badge, turn_loader
from rag_studio.state import AppState


def _stage_pill(label: str, percent: str, idx: int) -> rx.Component:
    done = (AppState.active_job.step_index > idx) | (AppState.active_job.state == "succeeded")
    current = AppState.active_job.step_index == idx
    return rx.vstack(
        rx.box(
            rx.cond(
                done,
                rx.icon("check", size=14, color="var(--qp-on-primary)"),
                rx.text(str(idx + 1), class_name="qp-type-caption qp-tabular", weight="bold", color=rx.cond(current, "var(--qp-text)", "var(--qp-text-secondary)")),
            ),
            width="28px",
            height="28px",
            border_radius="9999px",
            display="flex",
            align_items="center",
            justify_content="center",
            background=rx.cond(done, "var(--qp-primary)", rx.cond(current, "var(--qp-surface-selected)", "var(--qp-surface-subtle)")),
            border=rx.cond(current & ~done, "1.5px solid var(--qp-focus)", "1px solid transparent"),
            class_name=rx.cond(current & AppState.polling_active, "rag-live-dot", ""),
        ),
        rx.text(label, size="1", weight="medium", align="center"),
        rx.text(percent, size="1", color=rx.color("gray", 9)),
        spacing="1",
        align="center",
    )


def _detail_row(label: str, value: rx.Var | str, mono: bool = False) -> rx.Component:
    return rx.hstack(
        rx.text(label, size="2", color=rx.color("gray", 10), min_width="140px"),
        rx.text(value, size="2", weight="medium", class_name="rag-code-mono" if mono else ""),
        width="100%",
        padding_y="6px",
        border_bottom=f"1px solid {rx.color('gray', 4)}",
        align="center",
        wrap="wrap",
    )


def job_detail_page() -> rx.Component:
    breadcrumb = rx.hstack(
        rx.link(rx.text("Documents", size="1", color=rx.color("gray", 10)), href="/documents"),
        rx.icon("chevron-right", size=12, color=rx.color("gray", 8)),
        rx.text("Job", size="1", color=rx.color("gray", 10)),
        rx.icon("chevron-right", size=12, color=rx.color("gray", 8)),
        rx.text(AppState.route_job_id, size="1", weight="medium", class_name="rag-code-mono"),
        spacing="1",
        align="center",
    )

    job = AppState.active_job
    body = rx.vstack(
        page_header(
            "Ingestion Job Tracker",
            "Live worker activity and completed work. Overall percentages mark milestones, not a time estimate.",
            breadcrumb=breadcrumb,
            actions=rx.hstack(
                rx.button(
                    rx.icon("refresh-cw", size=14),
                    "Refresh",
                    variant="soft",
                    color_scheme="gray",
                    loading=AppState.job_loading,
                    on_click=AppState.load_job_detail,
                ),
                rx.cond(
                    job.state == "failed",
                    rx.button(
                        rx.icon("rotate-ccw", size=14),
                        rx.cond(job.cloud_public_id != "", "Resume from Cloudinary", "Retry job"),
                        color_scheme="amber",
                        loading=AppState.job_retrying,
                        on_click=AppState.retry_active_job,
                    ),
                ),
                rx.cond(
                    job.document_id != "",
                    rx.link(
                        rx.button(rx.icon("file-text", size=14), "Preview & document", variant="soft", color_scheme="jade"),
                        href=f"/documents/{job.document_id}",
                    ),
                ),
                spacing="2",
                wrap="wrap",
            ),
        ),
        error_banner(AppState.job_error),
        rx.cond(
            job.cloud_public_id != "",
            rx.callout(
                rx.hstack(
                    rx.vstack(
                        rx.text("Original safely stored on Cloudinary", size="2", weight="bold"),
                        rx.text(
                            "Any failure after storing can be resumed directly from this copy — no re-upload needed.",
                            size="1",
                        ),
                        spacing="0",
                        align="start",
                    ),
                    rx.spacer(),
                    rx.cond(
                        AppState.preview_url != "",
                        rx.link(
                            rx.button(rx.icon("external-link", size=13), "Open preview", size="1", color_scheme="green"),
                            href=AppState.preview_url,
                            is_external=True,
                        ),
                    ),
                    width="100%",
                    align="center",
                    wrap="wrap",
                    spacing="2",
                ),
                icon="cloud-check",
                color_scheme="green",
                variant="soft",
                width="100%",
            ),
        ),
        rx.card(
            rx.vstack(
                rx.hstack(
                    rx.hstack(
                        rx.cond(
                            (job.state == "running") | (job.state == "queued") | (job.state == "pending"),
                            turn_loader(22, uid="job-status"),
                        ),
                        state_badge(job.state),
                        rx.badge(f"Stage: {job.stage}", variant="soft", color_scheme="blue"),
                        rx.cond(
                            AppState.polling_active,
                            rx.badge(rx.icon("radio", size=12), "Auto-refreshing", color_scheme="green", variant="soft"),
                        ),
                        spacing="2",
                        align="center",
                        wrap="wrap",
                    ),
                    rx.spacer(),
                    rx.heading(f"{job.progress}%", as_="p", class_name="qp-type-metric qp-tabular"),
                    width="100%",
                    align="center",
                ),
                rx.progress(value=job.progress, max=100, size="3", color_scheme="jade", width="100%"),
                rx.vstack(
                    rx.hstack(
                        rx.text(job.activity, size="3", weight="bold"),
                        rx.spacer(),
                        rx.text(f"Elapsed: {job.elapsed}", size="2", color=rx.color("gray", 10)),
                        width="100%", wrap="wrap",
                    ),
                    rx.text(job.detail, size="2", color=rx.color("gray", 11)),
                    rx.cond(job.work_count != "", rx.text(job.work_count, size="3", weight="bold")),
                    rx.cond(
                        job.state == "running",
                        rx.text(f"This stage: {job.stage_elapsed} · Worker heartbeat: {job.heartbeat_age}", size="1", color=rx.color("gray", 10)),
                    ),
                    spacing="2", width="100%", align="start",
                ),
                rx.grid(
                    _stage_pill("Queued", "0%", 0),
                    _stage_pill("Starting", "1%", 1),
                    _stage_pill("Storing", "5%", 2),
                    _stage_pill("Parsing", "10–32%", 3),
                    _stage_pill("Screening", "33%", 4),
                    _stage_pill("Chunking", "35%", 5),
                    _stage_pill("Embedding", "40–90%", 6),
                    _stage_pill("Saving index", "95%", 7),
                    _stage_pill("Complete", "100%", 8),
                    columns=rx.breakpoints(initial="3", md="5"),
                    spacing="3",
                    width="100%",
                    padding_top="8px",
                ),
                spacing="4",
                width="100%",
            ),
            width="100%",
            variant="surface",
        ),
        rx.cond(
            job.error != "",
            rx.callout(
                rx.vstack(
                    rx.text("Worker failure category", size="2", weight="bold"),
                    rx.text(job.error, size="2", class_name="rag-code-mono"),
                    spacing="1",
                    align="start",
                ),
                icon="triangle-alert",
                color_scheme="red",
                width="100%",
            ),
        ),
        rx.card(
            rx.vstack(
                rx.text("Job Telemetry", size="3", weight="bold"),
                rx.separator(),
                _detail_row("Job ID", job.id, mono=True),
                _detail_row("Document ID", job.document_id, mono=True),
                _detail_row("Cloud asset", rx.cond(job.cloud_public_id != "", job.cloud_public_id, "Pending upload"), mono=True),
                _detail_row("Attempts", f"{job.attempts} / 3"),
                _detail_row("Last heartbeat", job.heartbeat_at),
                _detail_row("Dispatched at", job.dispatched_at),
                _detail_row("Available at", job.available_at),
                _detail_row("Created at", job.created_at),
                _detail_row("Updated at", job.updated_at),
                rx.cond(
                    job.state == "succeeded",
                    rx.hstack(
                        rx.spacer(),
                        rx.link(
                            rx.button(
                                rx.icon("message-square-text", size=14),
                                "Start chatting with this document",
                                color_scheme="jade",
                                class_name="qp-primary-btn",
                            ),
                            href=f"/chat?doc={job.document_id}",
                        ),
                        width="100%",
                        padding_top="8px",
                    ),
                ),
                spacing="2",
                width="100%",
            ),
            width="100%",
            variant="surface",
        ),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="documents")
