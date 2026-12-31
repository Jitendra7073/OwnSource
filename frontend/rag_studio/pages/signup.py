"""Signup page (/signup) using Reflex Radix auth recipe with Google and GitHub OAuth."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.form_controls import qp_input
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
                    _brand_header("Create your isolated workspace in seconds."),
                    rx.cond(
                        AppState.auth_error != "",
                        rx.callout(AppState.auth_error, icon="triangle-alert", color_scheme="red", size="2", width="100%", role="alert"),
                    ),
                    rx.cond(
                        AppState.auth_notice != "",
                        rx.callout(AppState.auth_notice, icon="circle-check", color_scheme="green", size="2", width="100%", role="status"),
                    ),
                    rx.form.root(
                        rx.vstack(
                            rx.el.label("Full name", html_for="signup-name", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="signup-name",
                                placeholder="Your name",
                                name="name",
                                auto_complete="name",
                                leading_icon="user",
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.el.label("Email", html_for="signup-email", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="signup-email",
                                input_type="email",
                                placeholder="you@company.com",
                                name="email",
                                required=True,
                                auto_complete="email",
                                leading_icon="mail",
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.el.label("Password (min 8 characters)", html_for="signup-password", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="signup-password",
                                input_type=rx.cond(AppState.show_auth_password, "text", "password"),
                                placeholder="Create a strong password",
                                name="password",
                                required=True,
                                min_length=8,
                                auto_complete="new-password",
                                leading_icon="lock",
                                right_slot=rx.icon_button(
                                    rx.cond(AppState.show_auth_password, rx.icon("eye-off", size=15), rx.icon("eye", size=15)),
                                    variant="ghost",
                                    color_scheme="gray",
                                    size="1",
                                    type="button",
                                    on_click=AppState.toggle_show_auth_password,
                                    aria_label="Toggle password visibility",
                                    cursor="pointer",
                                ),
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.vstack(
                            rx.el.label("Confirm password", html_for="signup-confirm", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="signup-confirm",
                                input_type=rx.cond(AppState.show_auth_password, "text", "password"),
                                placeholder="Re-enter your password",
                                name="confirm_password",
                                required=True,
                                auto_complete="new-password",
                                leading_icon="shield-check",
                                right_slot=rx.icon_button(
                                    rx.cond(AppState.show_auth_password, rx.icon("eye-off", size=15), rx.icon("eye", size=15)),
                                    variant="ghost",
                                    color_scheme="gray",
                                    size="1",
                                    type="button",
                                    on_click=AppState.toggle_show_auth_password,
                                    aria_label="Toggle password visibility",
                                    cursor="pointer",
                                ),
                                size="3",
                                width="100%",
                            ),
                            spacing="1",
                            width="100%",
                        ),
                        rx.button(
                            rx.cond(AppState.auth_loading, "Creating account…", "Create account"),
                            color_scheme="jade",
                            class_name="qp-primary-btn",
                            size="3",
                            width="100%",
                            loading=AppState.auth_loading,
                            type="submit",
                        ),
                        on_submit=AppState.submit_signup,
                        display="flex",
                        flex_direction="column",
                        gap="12px",
                        width="100%",
                    ),
                    oauth_providers_section(show_last_used=False),
                    rx.hstack(
                        rx.text("Already have an account?", class_name="qp-type-body-sm", color="var(--qp-text-secondary)"),
                        rx.link(rx.text("Sign in", class_name="qp-type-body-sm", weight="medium", color="var(--qp-link)"), href="/login", underline="always"),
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
            padding_x=["14px", "20px", "20px"],
            padding_top=["60px", "20px", "20px"],
            padding_bottom="20px",
        ),
        min_height="var(--studio-height, 100vh)",
        width="100%",
        background="var(--qp-canvas)",
    )
