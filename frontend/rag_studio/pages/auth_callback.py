"""OAuth PKCE callback page (/auth/callback)."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.ui import brand_mark
from rag_studio.state import AppState


def auth_callback_page() -> rx.Component:
    return rx.flex(
        rx.box(
            rx.card(
                rx.cond(
                    AppState.auth_error != "",
                    rx.vstack(
                        rx.box(
                            rx.icon("circle-alert", size=26, color=rx.color("red", 10)),
                            display="flex",
                            align_items="center",
                            justify_content="center",
                            width="52px",
                            height="52px",
                            border_radius="16px",
                            background=rx.color("red", 3),
                        ),
                        rx.vstack(
                            rx.heading(
                                "Couldn’t sign you in",
                                size="5",
                                weight="bold",
                                letter_spacing="-0.02em",
                                align="center",
                            ),
                            rx.text(
                                AppState.auth_error,
                                size="2",
                                color=rx.color("gray", 10),
                                align="center",
                                max_width="300px",
                            ),
                            spacing="2",
                            align="center",
                            width="100%",
                        ),
                        rx.link(
                            rx.button(
                                "Back to sign in",
                                color_scheme="orange",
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
                            brand_mark(44),
                            display="flex",
                            align_items="center",
                            justify_content="center",
                            width="68px",
                            height="68px",
                            border_radius="20px",
                            background=rx.color("orange", 3),
                        ),
                        rx.vstack(
                            rx.heading(
                                "You’re almost in",
                                size="5",
                                weight="bold",
                                letter_spacing="-0.02em",
                                align="center",
                            ),
                            rx.text(
                                "Preparing your workspace…",
                                size="2",
                                color=rx.color("gray", 10),
                                align="center",
                            ),
                            spacing="1",
                            align="center",
                            width="100%",
                        ),
                        rx.spinner(size="2", style={"color": rx.color("orange", 10)}),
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
        background=rx.color("gray", 2),
    )
