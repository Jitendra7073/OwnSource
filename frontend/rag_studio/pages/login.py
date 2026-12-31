"""Login page (/login) using Reflex Radix auth recipe with Google and GitHub OAuth."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.form_controls import qp_input
from rag_studio.components.ui import brand_mark, theme_menu
from rag_studio.state import AppState


def _brand_header(subtitle: str) -> rx.Component:
    return rx.vstack(
        brand_mark(48, decorative=True),
        rx.heading("Queriport", as_="h1", class_name="qp-type-h1", color="var(--qp-text)"),
        rx.text(subtitle, class_name="qp-type-body-sm", color="var(--qp-text-secondary)", align="center"),
        spacing="2",
        align="center",
        width="100%",
    )


_GOOGLE_ICON_SVG = """<svg width="16" height="16" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <path fill="#4285F4" d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58v3h3.86c2.26-2.09 3.56-5.17 3.56-8.82z"/>
  <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.86-3c-1.08.72-2.45 1.16-4.07 1.16-3.13 0-5.78-2.11-6.73-4.96H1.29v3.09C3.26 21.3 7.31 24 12 24z"/>
  <path fill="#FBBC05" d="M5.27 14.29c-.25-.72-.38-1.49-.38-2.29s.14-1.57.38-2.29V6.62H1.29C.47 8.24 0 10.06 0 12s.47 3.76 1.29 5.38l3.98-3.09z"/>
  <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.7 1.29 6.62l3.98 3.09c.95-2.85 3.6-4.96 6.73-4.96z"/>
</svg>"""

_GITHUB_ICON_SVG = """<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <path d="M12 0.297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/>
</svg>"""


def _last_used_badge() -> rx.Component:
    return rx.box(
        rx.badge(
            "Last used",
            variant="soft",
            size="1",
            radius="full",
            class_name="qp-badge-mint",
        ),
        display="inline-flex",
        position="absolute",
        top="-9px",
        right="10px",
        z_index="1",
        pointer_events="none",
        background="var(--qp-surface)",
        border_radius="9999px",
        line_height="1",
    )


def _oauth_button(
    label: str,
    provider: str,
    icon_svg: str,
    color_scheme: str = "gray",
    show_last_used: bool = True,
) -> rx.Component:
    enabled = AppState.enabled_oauth_providers.contains(provider)
    button = rx.button(
        rx.hstack(
            rx.html(
                icon_svg,
                display="inline-flex",
                align_items="center",
                justify_content="center",
                flex_shrink="0",
            ),
            rx.text(label, class_name="qp-type-button"),
            align="center",
            justify="center",
            spacing="2",
        ),
        variant="surface",
        color_scheme=color_scheme,
        size="3",
        width="100%",
        disabled=(~enabled) | AppState.auth_loading,
        loading=AppState.oauth_loading_provider == provider,
        on_click=AppState.start_oauth_login(provider),
        cursor="pointer",
    )
    if not show_last_used:
        return button
    return rx.box(
        button,
        rx.cond(AppState.valid_last_auth_method == provider, _last_used_badge()),
        position="relative",
        width="100%",
    )


def oauth_providers_section(show_last_used: bool = True) -> rx.Component:
    return rx.vstack(
        rx.hstack(
            rx.separator(flex="1"),
            rx.text("Or continue with", class_name="qp-type-label", color="var(--qp-text-muted)"),
            rx.separator(flex="1"),
            width="100%",
            align="center",
            spacing="3",
        ),
        rx.vstack(
            _oauth_button("Continue with Google", "google", _GOOGLE_ICON_SVG, "gray", show_last_used=show_last_used),
            _oauth_button("Continue with GitHub", "github", _GITHUB_ICON_SVG, "gray", show_last_used=show_last_used),
            spacing="3",
            width="100%",
        ),
        rx.cond(
            ~AppState.supabase_configured,
            rx.callout(
                "Sign-in is unavailable. Contact your administrator.",
                icon="info",
                color_scheme="amber",
                variant="soft",
                size="1",
                width="100%",
            ),
        ),
        spacing="3",
        width="100%",
    )


def login_page() -> rx.Component:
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
                    _brand_header("Sign in to your private document & chat workspace."),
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
                            rx.el.label("Email", html_for="login-email", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="login-email",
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
                            rx.el.label("Password", html_for="login-password", class_name="qp-type-label", style={"color": "var(--qp-text-secondary)"}),
                            qp_input(
                                input_id="login-password",
                                input_type=rx.cond(AppState.show_auth_password, "text", "password"),
                                placeholder="Enter your password",
                                name="password",
                                required=True,
                                auto_complete="current-password",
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
                        rx.box(
                            rx.button(
                                rx.cond(AppState.auth_loading, "Signing in…", "Sign in"),
                                color_scheme="jade",
                                class_name="qp-primary-btn",
                                size="3",
                                width="100%",
                                loading=AppState.auth_loading,
                                type="submit",
                            ),
                            rx.cond(AppState.valid_last_auth_method == "email", _last_used_badge()),
                            position="relative",
                            width="100%",
                        ),
                        on_submit=AppState.submit_login,
                        display="flex",
                        flex_direction="column",
                        gap="12px",
                        width="100%",
                    ),
                    oauth_providers_section(),
                    rx.hstack(
                        rx.text("New to Queriport?", class_name="qp-type-body-sm", color="var(--qp-text-secondary)"),
                        rx.link(rx.text("Create an account", class_name="qp-type-body-sm", weight="medium", color="var(--qp-link)"), href="/signup", underline="always"),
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
