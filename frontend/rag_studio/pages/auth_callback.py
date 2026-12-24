"""OAuth PKCE callback page (/auth/callback)."""

from __future__ import annotations

import reflex as rx

from rag_studio.state import AppState


def auth_callback_page() -> rx.Component:
    return rx.center(
        rx.box(
            rx.card(
                rx.vstack(
                    rx.cond(
                        AppState.auth_error != "",
                        rx.vstack(
                            rx.icon("circle-x", size=28, color=rx.color("red", 10)),
                            rx.heading("Sign-in could not be completed", size="4", weight="bold"),
                            rx.text(AppState.auth_error, size="2", color=rx.color("gray", 10), align="center"),
                            rx.link(rx.button("Back to Sign in", color_scheme="orange"), href="/login"),
                            spacing="3",
                            align="center",
                        ),
                        rx.vstack(
                            rx.spinner(size="3"),
                            rx.heading("Completing sign-in…", size="4", weight="bold"),
                            rx.text("Exchanging your verified OAuth token securely.", size="2", color=rx.color("gray", 10)),
                            spacing="3",
                            align="center",
                        ),
                    ),
                    padding="20px",
                    align="center",
                ),
                size="4",
                variant="surface",
                width="100%",
            ),
            width="100%",
            max_width="440px",
            padding="20px",
        ),
        min_height="100vh",
        width="100%",
        background=rx.color("gray", 2),
    )
