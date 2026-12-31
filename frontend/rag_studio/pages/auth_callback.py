"""OAuth PKCE callback page (/auth/callback) with Queriport Contour to Core loading state."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.ui import turn_loader
from rag_studio.state import AppState


def auth_callback_page() -> rx.Component:
    return rx.flex(
        rx.box(
            rx.card(
                rx.cond(
                    AppState.auth_error != "",
                    rx.vstack(
                        rx.box(
                            rx.icon("circle-alert", size=26, color="var(--qp-error-fg)"),
                            display="flex",
                            align_items="center",
                            justify_content="center",
                            width="52px",
                            height="52px",
                            border_radius="16px",
                            background="var(--qp-error-bg)",
                        ),
                        rx.vstack(
                            rx.heading(
                                "Couldn’t sign you in",
                                as_="h1",
                                class_name="qp-type-h3",
                                align="center",
                                color="var(--qp-text)",
                            ),
                            rx.text(
                                AppState.auth_error,
                                class_name="qp-type-body-sm",
                                color="var(--qp-text-secondary)",
                                align="center",
                                max_width="300px",
                                role="alert",
                            ),
                            spacing="2",
                            align="center",
                            width="100%",
                        ),
                        rx.link(
                            rx.button(
                                "Back to sign in",
                                color_scheme="jade",
                                class_name="qp-primary-btn",
                                size="3",
                                cursor="pointer",
                            ),
                            href="/login",
                        ),
                        spacing="4",
                        align="center",
                        width="100%",
                    ),
                    rx.vstack(
                        rx.box(
                            turn_loader(44, uid="auth-callback"),
                            display="flex",
                            align_items="center",
                            justify_content="center",
                            width="72px",
                            height="72px",
                            border_radius="20px",
                            background="var(--qp-surface-selected)",
                        ),
                        rx.vstack(
                            rx.heading(
                                "You’re almost in",
                                as_="h1",
                                class_name="qp-type-h3",
                                align="center",
                                color="var(--qp-text)",
                            ),
                            rx.text(
                                "Preparing your Queriport workspace…",
                                class_name="qp-type-body-sm",
                                color="var(--qp-text-secondary)",
                                align="center",
                                role="status",
                                custom_attrs={"aria-live": "polite"},
                            ),
                            spacing="1",
                            align="center",
                            width="100%",
                        ),
                        spacing="4",
                        align="center",
                        width="100%",
                    ),
                ),
                size="3",
                variant="surface",
                width="100%",
            ),
            width="100%",
            max_width="400px",
        ),
        justify="center",
        align="start",
        min_height="var(--studio-height, 100vh)",
        width="100%",
        padding_x="20px",
        padding_top="12vh",
        background="var(--qp-canvas)",
    )
