"""Shared visual primitives styled with the warm orange Cognivo-inspired Radix theme."""

from __future__ import annotations

import reflex as rx
from reflex.style import color_mode, set_color_mode


def brand_mark(size: int = 32) -> rx.Component:
    """Crisp geometric woven-square brand emblem echoing the Cognivo prototype."""
    return rx.html(
        f"""
        <svg width="{size}" height="{size}" viewBox="0 0 36 36" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <rect x="4" y="10" width="22" height="4.5" rx="1.5" fill="#F97316"/>
          <rect x="10" y="21.5" width="22" height="4.5" rx="1.5" fill="#FB923C"/>
          <rect x="10" y="4" width="4.5" height="22" rx="1.5" fill="#EA580C"/>
          <rect x="21.5" y="10" width="4.5" height="22" rx="1.5" fill="#F97316"/>
          <rect x="14.5" y="14.5" width="7" height="7" rx="1.5" fill="#FFFFFF" fill-opacity="0.18"/>
        </svg>
        """,
        display="inline-flex",
        align_items="center",
        justify_content="center",
        flex_shrink="0",
    )


def state_badge(state: rx.Var[str] | str) -> rx.Component:
    return rx.match(
        state,
        ("ready", rx.badge(rx.icon("circle-check", size=12), "Ready", color_scheme="green", variant="soft", radius="full")),
        ("succeeded", rx.badge(rx.icon("circle-check", size=12), "Succeeded", color_scheme="green", variant="soft", radius="full")),
        ("ok", rx.badge(rx.icon("circle-check", size=12), "Healthy", color_scheme="green", variant="soft", radius="full")),
        ("running", rx.badge(rx.icon("loader", size=12), "Running", color_scheme="orange", variant="soft", radius="full")),
        ("pending", rx.badge(rx.icon("clock", size=12), "Pending", color_scheme="amber", variant="soft", radius="full")),
        ("queued", rx.badge(rx.icon("clock", size=12), "Queued", color_scheme="amber", variant="soft", radius="full")),
        ("failed", rx.badge(rx.icon("circle-x", size=12), "Failed", color_scheme="red", variant="soft", radius="full")),
        ("error", rx.badge(rx.icon("circle-x", size=12), "Error", color_scheme="red", variant="soft", radius="full")),
        rx.badge(state, color_scheme="gray", variant="soft", radius="full"),
    )


def source_type_badge(source_type: rx.Var[str] | str) -> rx.Component:
    return rx.match(
        source_type,
        ("youtube", rx.badge(rx.icon("video", size=12), "YouTube", color_scheme="red", variant="surface", radius="full")),
        rx.badge(rx.icon("file-text", size=12), "File", color_scheme="orange", variant="surface", radius="full"),
    )


def stat_card(label: str, value: rx.Var | str, icon_name: str, color: str = "orange") -> rx.Component:
    return rx.card(
        rx.hstack(
            rx.vstack(
                rx.text(label, size="1", color=rx.color("gray", 10), weight="medium"),
                rx.heading(value, size="6", weight="bold"),
                spacing="1",
                align="start",
            ),
            rx.spacer(),
            rx.box(
                rx.icon(icon_name, size=18, color=rx.color(color, 11)),
                padding="10px",
                border_radius="12px",
                background=rx.color(color, 3),
            ),
            width="100%",
            align="center",
        ),
        width="100%",
        variant="surface",
    )


def error_banner(message: rx.Var[str]) -> rx.Component:
    return rx.cond(
        message != "",
        rx.callout(
            message,
            icon="triangle-alert",
            color_scheme="red",
            variant="soft",
            size="2",
            width="100%",
        ),
    )


def api_key_notice(is_authenticated: rx.Var[bool]) -> rx.Component:
    return rx.cond(
        ~is_authenticated,
        rx.callout(
            rx.hstack(
                rx.text("Sign in to access your private knowledge base and chat history.", size="2"),
                rx.spacer(),
                rx.link(rx.button("Sign in", size="1", variant="soft", color_scheme="orange"), href="/login"),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="2",
            ),
            icon="lock",
            color_scheme="orange",
            variant="soft",
            width="100%",
        ),
    )


def theme_menu() -> rx.Component:
    """Light / Dark / System theme switcher persisted across login and app pages."""
    return rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.icon_button(
                rx.match(
                    color_mode,
                    ("light", rx.icon("sun", size=16)),
                    ("dark", rx.icon("moon", size=16)),
                    rx.icon("monitor", size=16),
                ),
                size="2",
                variant="surface",
                color_scheme="gray",
                radius="large",
                aria_label="Change theme",
                cursor="pointer",
            )
        ),
        rx.dropdown_menu.content(
            rx.text(
                "APPEARANCE",
                size="1",
                weight="bold",
                color=rx.color("gray", 9),
                padding_x="10px",
                padding_y="4px",
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("sun", size=14),
                    rx.text("Light"),
                    rx.spacer(),
                    rx.cond(color_mode == "light", rx.icon("check", size=13, color=rx.color("orange", 10))),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                on_click=set_color_mode("light"),
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("moon", size=14),
                    rx.text("Dark"),
                    rx.spacer(),
                    rx.cond(color_mode == "dark", rx.icon("check", size=13, color=rx.color("orange", 10))),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                on_click=set_color_mode("dark"),
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("monitor", size=14),
                    rx.text("System"),
                    rx.spacer(),
                    rx.cond(color_mode == "system", rx.icon("check", size=13, color=rx.color("orange", 10))),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                on_click=set_color_mode("system"),
            ),
            align="end",
            width="160px",
        ),
    )


def thinking_accordion(
    current_label: rx.Var[str],
    steps: rx.Var[list[str]],
    is_open: rx.Var[bool],
    on_toggle,
    *,
    live: bool = True,
) -> rx.Component:
    """Minimal borderless accordion with shimmer directly on the text and rotating step transition."""
    trigger_inner = rx.hstack(
        rx.box(
            rx.text(
                rx.cond(current_label != "", current_label, "Working on your answer…"),
                size="2",
                weight="regular",
                color=rx.color("gray", 10),
                class_name="rag-thinking-text-shimmer" if live else "",
                white_space="nowrap",
                overflow="hidden",
                text_overflow="ellipsis",
            ),
            key=current_label if live else None,
            class_name="rag-step-rotate" if live else "",
            min_width="0",
            overflow="hidden",
        ),
        rx.cond(
            is_open,
            rx.icon("chevron-down", size=14, color=rx.color("gray", 9)),
            rx.icon("chevron-right", size=14, color=rx.color("gray", 9)),
        ),
        align="center",
        spacing="1",
        width="fit-content",
        max_width="100%",
        display="inline-flex",
    )

    body = rx.cond(
        is_open,
        rx.vstack(
            rx.foreach(
                steps,
                lambda step: rx.hstack(
                    rx.icon("circle-check", size=12, color=rx.color("orange", 10), flex_shrink="0"),
                    rx.text(step, size="1", color=rx.color("gray", 10), line_height="1.5"),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
            ),
            spacing="2",
            padding_left="12px",
            padding_top="6px",
            padding_bottom="2px",
            margin_left="6px",
            border_left=f"2px solid {rx.color('gray', 5)}",
            width="100%",
        ),
    )

    shell = rx.vstack(
        rx.box(
            trigger_inner,
            padding_y="0px",
            cursor="pointer",
            on_click=on_toggle,
            background="transparent",
            border="none",
            _hover={"opacity": "0.85"},
            transition="opacity 0.12s ease",
            width="fit-content",
            max_width="100%",
        ),
        body,
        spacing="0",
        align="start",
        background="transparent",
        border="none",
        width="100%",
        max_width="560px",
    )

    if live:
        return rx.box(
            shell,
            width="100%",
            class_name="rag-msg-enter",
        )
    return shell


def thinking_indicator(phase: rx.Var[str]) -> rx.Component:
    return rx.hstack(
        rx.box(
            brand_mark(20),
            width="32px",
            height="32px",
            border_radius="9999px",
            background=rx.color("orange", 2),
            border=f"1px solid {rx.color('orange', 5)}",
            display="flex",
            align_items="center",
            justify_content="center",
            flex_shrink="0",
            class_name="rag-live-dot",
        ),
        rx.box(
            rx.hstack(
                rx.box(class_name="rag-thinking-dot"),
                rx.box(class_name="rag-thinking-dot"),
                rx.box(class_name="rag-thinking-dot"),
                rx.text(
                    rx.cond(phase != "", phase, "Thinking…"),
                    size="2",
                    color=rx.color("gray", 11),
                    margin_left="6px",
                ),
                align="center",
                spacing="1",
            ),
            padding_x="15px",
            padding_y="10px",
            border_radius="14px",
            background=rx.color("gray", 2),
            border=f"1px solid {rx.color('gray', 5)}",
        ),
        align="center",
        spacing="3",
        class_name="rag-msg-enter",
    )


def empty_state(icon_name: str, title: str, subtitle: str, action: rx.Component | None = None) -> rx.Component:
    children: list[rx.Component] = [
        rx.box(
            rx.icon(icon_name, size=24, color=rx.color("orange", 11)),
            padding="14px",
            border_radius="16px",
            background=rx.color("orange", 2),
            border=f"1px solid {rx.color('orange', 5)}",
        ),
        rx.heading(title, size="4", weight="bold", align="center"),
        rx.text(subtitle, size="2", color=rx.color("gray", 10), align="center", max_width="420px", line_height="1.6"),
    ]
    if action is not None:
        children.append(action)
    return rx.center(
        rx.vstack(*children, spacing="3", align="center", padding_y="48px", padding_x="20px"),
        width="100%",
    )


def page_header(
    title: str,
    subtitle: str,
    *,
    actions: rx.Component | None = None,
    breadcrumb: rx.Component | None = None,
) -> rx.Component:
    return rx.vstack(
        breadcrumb if breadcrumb is not None else rx.fragment(),
        rx.hstack(
            rx.vstack(
                rx.heading(title, size=rx.breakpoints(initial="5", md="6"), weight="bold", letter_spacing="-0.025em"),
                rx.text(subtitle, size="2", color=rx.color("gray", 10), line_height="1.5"),
                spacing="1",
                align="start",
            ),
            rx.spacer(),
            actions if actions is not None else rx.fragment(),
            width="100%",
            align="center",
            wrap="wrap",
            spacing="3",
        ),
        spacing="2",
        width="100%",
    )
