"""Signup page (/signup) using Reflex Radix auth recipe with Google and GitHub OAuth."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.ui import theme_menu
from rag_studio.pages.login import _brand_header, oauth_providers_section
from rag_studio.state import AppState


def signup_page() -> rx.Component:
    return rx.center(
        rx.box(
            theme_menu(),
            position="fixed",
            top="16px",
            right="16px",
            z_index="30",
        ),
        rx.box(
            rx.card(
                rx.vstack(
                    _brand_header("Create your isolated console space in seconds."),
                    rx.cond(
                        AppState.auth_error != "",
                        rx.callout(AppState.auth_error, icon="triangle-alert", color_scheme="red", size="2", width="100%"),
                    ),
                    rx.cond(
                        AppState.auth_notice != "",
                        rx.callout(AppState.auth_notice, icon="circle-check", color_scheme="green", size="2", width="100%"),
                    ),
                    rx.vstack(
                        rx.vstack(
                            rx.text("Full name", size="2", weight="medium"),
                            rx.input(
                                rx.input.slot(rx.icon("user", size=14)),
                                placeholder="Your name",
                                value=AppState.signup_name,
                                on_change=AppState.set_signup_name,
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.text("Email", size="2", weight="medium"),
                            rx.input(
                                rx.input.slot(rx.icon("mail", size=14)),
                                type="email",
                                placeholder="you@company.com",
                                value=AppState.signup_email,
                                on_change=AppState.set_signup_email,
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.text("Password (min 8 characters)", size="2", weight="medium"),
                            rx.input(
                                rx.input.slot(rx.icon("lock", size=14)),
                                rx.input.slot(
                                    rx.icon_button(
                                        rx.cond(AppState.show_auth_password, rx.icon("eye-off", size=15), rx.icon("eye", size=15)),
                                        variant="ghost",
                                        color_scheme="gray",
                                        size="1",
                                        type="button",
                                        on_click=AppState.toggle_show_auth_password,
                                        aria_label="Toggle password visibility",
                                        cursor="pointer",
                                    ),
                                    side="right",
                                ),
                                type=rx.cond(AppState.show_auth_password, "text", "password"),
                                placeholder="Create a strong password",
                                value=AppState.signup_password,
                                on_change=AppState.set_signup_password,
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.text("Confirm password", size="2", weight="medium"),
                            rx.input(
                                rx.input.slot(rx.icon("shield-check", size=14)),
                                rx.input.slot(
                                    rx.icon_button(
                                        rx.cond(AppState.show_auth_password, rx.icon("eye-off", size=15), rx.icon("eye", size=15)),
                                        variant="ghost",
                                        color_scheme="gray",
                                        size="1",
                                        type="button",
                                        on_click=AppState.toggle_show_auth_password,
                                        aria_label="Toggle password visibility",
                                        cursor="pointer",
                                    ),
                                    side="right",
                                ),
                                type=rx.cond(AppState.show_auth_password, "text", "password"),
                                placeholder="Re-enter your password",
                                value=AppState.signup_confirm_password,
                                on_change=AppState.set_signup_confirm_password,
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.button(
                            rx.cond(AppState.auth_loading, "Creating account…", "Create account"),
                            color_scheme="orange",
                            size="3",
                            width="100%",
                            loading=AppState.auth_loading,
                            on_click=AppState.submit_signup,
                        ),
                        spacing="3",
                        width="100%",
                    ),
                    oauth_providers_section(show_last_used=False),
                    rx.hstack(
                        rx.text("Already have an account?", size="2", color=rx.color("gray", 10)),
                        rx.link(rx.text("Sign in", size="2", weight="medium", color=rx.color("orange", 11)), href="/login"),
                        spacing="2",
                        justify="center",
                        width="100%",
                    ),
                    spacing="4",
                    width="100%",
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
