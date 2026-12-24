"""Clean, user-friendly Settings page (/settings): Profile, Chat & Upload Preferences, and Appearance."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.layout import app_shell
from rag_studio.components.ui import page_header
from rag_studio.state import AppState


def _setting_row(title: str, description: str, control: rx.Component) -> rx.Component:
    return rx.hstack(
        rx.vstack(
            rx.text(title, size="2", weight="medium", color=rx.color("gray", 12)),
            rx.text(description, size="1", color=rx.color("gray", 10), line_height="1.45"),
            spacing="0",
            align="start",
            flex="1",
            min_width="0",
        ),
        control,
        width="100%",
        align="center",
        justify="between",
        spacing="4",
        wrap="wrap",
    )


def _profile_card() -> rx.Component:
    return rx.card(
        rx.vstack(
            rx.text("Account", size="3", weight="bold"),
            rx.separator(),
            rx.hstack(
                rx.hstack(
                    rx.avatar(
                        src=AppState.user_avatar,
                        fallback=AppState.user_initials,
                        size="4",
                        radius="full",
                        color_scheme="orange",
                    ),
                    rx.vstack(
                        rx.text(AppState.user_name, size="3", weight="bold", color=rx.color("gray", 12)),
                        rx.text(AppState.user_email, size="2", color=rx.color("gray", 10)),
                        rx.badge(
                            f"Signed in with {AppState.user_provider}",
                            size="1",
                            color_scheme="orange",
                            variant="soft",
                            radius="full",
                        ),
                        spacing="1",
                        align="start",
                    ),
                    spacing="3",
                    align="center",
                ),
                rx.spacer(),
                rx.button(
                    rx.icon("log-out", size=14),
                    "Sign out",
                    variant="soft",
                    color_scheme="red",
                    on_click=AppState.sign_out,
                ),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="3",
            ),
            spacing="4",
            width="100%",
        ),
        width="100%",
        variant="surface",
    )


def _preferences_card() -> rx.Component:
    return rx.card(
        rx.vstack(
            rx.text("Chat & Reading Preferences", size="3", weight="bold"),
            rx.separator(),
            _setting_row(
                "Default response mode",
                "Choose between written answers or just matching passages from your files.",
                rx.segmented_control.root(
                    rx.segmented_control.item("Smart Answer", value="answers"),
                    rx.segmented_control.item("Source Search", value="retrieve"),
                    value=AppState.default_query_mode,
                    on_change=AppState.set_default_query_mode,
                    size="2",
                ),
            ),
            rx.separator(),
            _setting_row(
                "Answer depth",
                "How much context from your sources should be checked for each question.",
                rx.hstack(
                    rx.button(
                        "Focused",
                        size="1",
                        variant=rx.cond(AppState.default_k <= 3, "solid", "soft"),
                        color_scheme=rx.cond(AppState.default_k <= 3, "orange", "gray"),
                        on_click=AppState.set_default_k([3]),
                    ),
                    rx.button(
                        "Balanced",
                        size="1",
                        variant=rx.cond((AppState.default_k > 3) & (AppState.default_k <= 6), "solid", "soft"),
                        color_scheme=rx.cond((AppState.default_k > 3) & (AppState.default_k <= 6), "orange", "gray"),
                        on_click=AppState.set_default_k([5]),
                    ),
                    rx.button(
                        "Thorough",
                        size="1",
                        variant=rx.cond(AppState.default_k > 6, "solid", "soft"),
                        color_scheme=rx.cond(AppState.default_k > 6, "orange", "gray"),
                        on_click=AppState.set_default_k([8]),
                    ),
                    spacing="2",
                ),
            ),
            rx.separator(),
            _setting_row(
                "Smooth typing animation",
                "Reveal new answers gradually in real time instead of showing them all at once.",
                rx.switch(
                    checked=AppState.typewriter_enabled,
                    on_change=AppState.set_typewriter_enabled,
                    color_scheme="orange",
                ),
            ),
            rx.separator(),
            _setting_row(
                "Auto-select ready sources",
                "Automatically include your ready documents and videos when you start chatting.",
                rx.switch(
                    checked=AppState.auto_select_ready_docs,
                    on_change=AppState.set_auto_select_ready_docs,
                    color_scheme="orange",
                ),
            ),
            rx.separator(),
            _setting_row(
                "Scan images & charts on upload",
                "Turn on by default if you mostly upload scanned PDFs, screenshots, or diagrams.",
                rx.switch(
                    checked=AppState.default_process_images,
                    on_change=AppState.set_default_process_images,
                    color_scheme="orange",
                ),
            ),
            spacing="4",
            width="100%",
        ),
        width="100%",
        variant="surface",
    )


def _reset_card() -> rx.Component:
    return rx.card(
        _setting_row(
            "Reset preferences",
            "Restore all chat, reading, and upload preferences to their recommended defaults.",
            rx.button(
                rx.icon("rotate-ccw", size=14),
                "Reset to default",
                variant="soft",
                color_scheme="gray",
                on_click=AppState.reset_defaults,
            ),
        ),
        width="100%",
        variant="surface",
    )


def settings_page() -> rx.Component:
    body = rx.vstack(
        page_header(
            "Settings",
            "Manage your account and chat preferences.",
        ),
        _profile_card(),
        _preferences_card(),
        _reset_card(),
        spacing="5",
        width="100%",
    )
    return app_shell(body, active_nav="settings")
