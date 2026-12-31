"""Shared Queriport visual primitives: TURN logo, Contour to Core loader, badges, cards, theme menu, and skeletons."""

from __future__ import annotations

import reflex as rx
from reflex.style import color_mode, set_color_mode

# Approved Queriport TURN symbol vector path (single source of truth; do not modify geometry).
TURN_MARK_PATH = (
    "M 12,26 Q 12,12 26,12 H 61 Q 88,12 88,39 V 44 H 66 V 39 Q 66,34 61,34 "
    "H 34 V 45 Q 34,50 39,50 H 57 Q 70,50 70,63 V 67 H 88 V 73 Q 88,88 73,88 "
    "H 39 Q 12,88 12,61 Z"
)


def brand_mark(size: int = 32, *, decorative: bool = True, inherit_color: bool = False) -> rx.Component:
    """Approved static Queriport TURN symbol adapting to active theme or inheriting parent color."""
    a11y = 'aria-hidden="true"' if decorative else 'role="img" aria-label="Queriport"'
    return rx.html(
        f'<svg width="{size}" height="{size}" viewBox="0 0 100 100" fill="none" '
        f'xmlns="http://www.w3.org/2000/svg" {a11y}>'
        f'<path d="{TURN_MARK_PATH}" fill="currentColor"/>'
        "</svg>",
        class_name="qp-turn-mark-inherit" if inherit_color else "qp-turn-mark",
    )


def brand_lockup(size: int = 28, *, compact: bool = False) -> rx.Component:
    """Inline Queriport TURN mark + Space Grotesk wordmark adapting cleanly to active theme."""
    return rx.hstack(
        brand_mark(size, decorative=True),
        rx.text(
            "Queriport",
            as_="span",
            class_name="qp-type-wordmark-compact" if compact else "qp-type-wordmark",
            color="var(--qp-text)",
        ),
        spacing="2",
        align="center",
    )


_TURN_LOADER_SEQ = 0


def turn_loader(size: int = 24, uid: str | None = None) -> rx.Component:
    """Approved Contour to Core animation (2.45s cycle, reduced-motion static fallback)."""
    global _TURN_LOADER_SEQ
    if not uid:
        _TURN_LOADER_SEQ += 1
        uid = f"tl-{_TURN_LOADER_SEQ}"
    grad_id = f"qp-tl-grad-{uid}"
    return rx.html(
        f'<svg class="qp-turn-loader" width="{size}" height="{size}" viewBox="0 0 100 100" '
        f'xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
        f"<defs>"
        f'<linearGradient id="{grad_id}" x1="0" y1="0" x2="100" y2="100" gradientUnits="userSpaceOnUse">'
        f'<stop offset="0" stop-color="#529780"/>'
        f'<stop offset="0.52" stop-color="#B8F2C2"/>'
        f'<stop offset="1" stop-color="#F4FFED"/>'
        f"</linearGradient>"
        f"</defs>"
        f'<g class="qp-tl-anim">'
        f'<path class="qp-tl-base" d="{TURN_MARK_PATH}"/>'
        f'<path class="qp-tl-trace qp-tl-trace-light" d="{TURN_MARK_PATH}" pathLength="100"/>'
        f'<path class="qp-tl-trace qp-tl-trace-dark" d="{TURN_MARK_PATH}" pathLength="100" style="stroke:url(#{grad_id})"/>'
        f"</g>"
        f'<g class="qp-tl-static">'
        f'<path fill="var(--qp-logo-fill)" d="{TURN_MARK_PATH}"/>'
        f"</g>"
        f"</svg>",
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
        ("running", rx.badge(rx.icon("loader", size=12), "Running", color_scheme="blue", variant="soft", radius="full")),
        ("pending", rx.badge(rx.icon("clock", size=12), "Pending", color_scheme="amber", variant="soft", radius="full")),
        ("queued", rx.badge(rx.icon("clock", size=12), "Queued", color_scheme="amber", variant="soft", radius="full")),
        ("failed", rx.badge(rx.icon("circle-x", size=12), "Failed", color_scheme="red", variant="soft", radius="full")),
        ("error", rx.badge(rx.icon("circle-x", size=12), "Error", color_scheme="red", variant="soft", radius="full")),
        rx.badge(state, color_scheme="gray", variant="soft", radius="full"),
    )


def source_type_badge(source_type: rx.Var[str] | str) -> rx.Component:
    return rx.match(
        source_type,
        ("youtube", rx.badge(rx.icon("video", size=12), "YouTube", color_scheme="red", variant="soft", radius="full")),
        rx.badge(rx.icon("file-text", size=12), "File", color_scheme="jade", variant="soft", radius="full"),
    )


def stat_card(label: str, value: rx.Var | str, icon_name: str, color: str = "jade") -> rx.Component:
    icon_bg_map = {
        "green": "var(--qp-success-bg)",
        "amber": "var(--qp-warning-bg)",
        "red": "var(--qp-error-bg)",
        "blue": "var(--qp-info-bg)",
        "gray": "var(--qp-surface-subtle)",
    }
    icon_fg_map = {
        "green": "var(--qp-success-fg)",
        "amber": "var(--qp-warning-fg)",
        "red": "var(--qp-error-fg)",
        "blue": "var(--qp-info-fg)",
        "gray": "var(--qp-text-secondary)",
    }
    icon_bg = icon_bg_map.get(color, "var(--qp-surface-selected)")
    icon_fg = icon_fg_map.get(color, "var(--qp-link)")
    return rx.card(
        rx.hstack(
            rx.vstack(
                rx.text(label, class_name="qp-type-label", color="var(--qp-text-secondary)"),
                rx.heading(value, as_="p", class_name="qp-type-metric qp-tabular", color="var(--qp-text)"),
                spacing="1",
                align="start",
            ),
            rx.spacer(),
            rx.box(
                rx.icon(icon_name, size=18, color=icon_fg),
                padding="10px",
                border_radius="12px",
                background=icon_bg,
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
            role="alert",
        ),
    )


def api_key_notice(is_authenticated: rx.Var[bool]) -> rx.Component:
    return rx.cond(
        ~is_authenticated,
        rx.callout(
            rx.hstack(
                rx.text("Sign in to access your private knowledge base and chat history.", class_name="qp-type-body-sm"),
                rx.spacer(),
                rx.link(rx.button("Sign in", size="1", variant="solid", color_scheme="jade"), href="/login"),
                width="100%",
                align="center",
                wrap="wrap",
                spacing="2",
            ),
            icon="lock",
            color_scheme="jade",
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
                "Appearance",
                class_name="qp-type-label",
                color="var(--qp-text-muted)",
                padding_x="10px",
                padding_y="4px",
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("sun", size=14),
                    rx.text("Light"),
                    rx.spacer(),
                    rx.cond(color_mode == "light", rx.icon("check", size=13, color="var(--qp-link)")),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                role="menuitemradio",
                custom_attrs={"aria-checked": rx.cond(color_mode == "light", "true", "false")},
                on_click=set_color_mode("light"),
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("moon", size=14),
                    rx.text("Dark"),
                    rx.spacer(),
                    rx.cond(color_mode == "dark", rx.icon("check", size=13, color="var(--qp-link)")),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                role="menuitemradio",
                custom_attrs={"aria-checked": rx.cond(color_mode == "dark", "true", "false")},
                on_click=set_color_mode("dark"),
            ),
            rx.dropdown_menu.item(
                rx.hstack(
                    rx.icon("monitor", size=14),
                    rx.text("System"),
                    rx.spacer(),
                    rx.cond(color_mode == "system", rx.icon("check", size=13, color="var(--qp-link)")),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
                role="menuitemradio",
                custom_attrs={"aria-checked": rx.cond(color_mode == "system", "true", "false")},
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
    """Minimal borderless accordion pairing Contour to Core motion with real backend status text."""
    status_icon = turn_loader(24, uid="chat-thinking") if live else brand_mark(18, decorative=True)
    label_text = rx.text(
        rx.cond(current_label != "", current_label, "Working on your answer…"),
        class_name="qp-type-label rag-thinking-label" if live else "qp-type-label",
        color="var(--qp-text-secondary)",
        white_space="nowrap",
        overflow="hidden",
        text_overflow="ellipsis",
        role="status" if live else None,
        custom_attrs={"aria-live": "polite"} if live else {},
    )
    trigger_inner = rx.hstack(
        status_icon,
        rx.box(
            label_text,
            key=current_label if live else None,
            class_name="rag-step-rotate" if live else "",
            min_width="0",
            overflow="hidden",
        ),
        rx.cond(
            is_open,
            rx.icon("chevron-down", size=14, color="var(--qp-text-muted)"),
            rx.icon("chevron-right", size=14, color="var(--qp-text-muted)"),
        ),
        align="center",
        spacing="2",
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
                    rx.icon("circle-check", size=12, color="var(--qp-link)", flex_shrink="0"),
                    rx.text(step, class_name="qp-type-caption", color="var(--qp-text-secondary)"),
                    spacing="2",
                    align="center",
                    width="100%",
                ),
            ),
            spacing="2",
            padding_left="12px",
            padding_top="6px",
            padding_bottom="2px",
            margin_left="10px",
            border_left="2px solid var(--qp-border)",
            width="100%",
        ),
    )

    shell = rx.vstack(
        rx.el.button(
            trigger_inner,
            type="button",
            on_click=on_toggle,
            aria_expanded=rx.cond(is_open, "true", "false"),
            style={
                "padding": "2px 0",
                "cursor": "pointer",
                "background": "transparent",
                "border": "none",
                "width": "fit-content",
                "maxWidth": "100%",
                "textAlign": "left",
            },
        ),
        body,
        spacing="0",
        align="start",
        background="transparent",
        border="none",
        width="100%",
        max_width="66ch",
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
        turn_loader(26, uid="indicator"),
        rx.box(
            rx.text(
                rx.cond(phase != "", phase, "Preparing your answer…"),
                class_name="qp-type-label",
                color="var(--qp-text-secondary)",
                role="status",
                custom_attrs={"aria-live": "polite"},
            ),
            padding_x="14px",
            padding_y="9px",
            border_radius="12px",
            background="var(--qp-surface)",
            border="1px solid var(--qp-border)",
        ),
        align="center",
        spacing="3",
        class_name="rag-msg-enter",
    )


def empty_state(icon_name: str, title: str, subtitle: str, action: rx.Component | None = None) -> rx.Component:
    children: list[rx.Component] = [
        rx.box(
            rx.icon(icon_name, size=24, color="var(--qp-link)"),
            padding="14px",
            border_radius="16px",
            background="var(--qp-surface-selected)",
            border="1px solid var(--qp-border)",
        ),
        rx.heading(title, as_="h3", class_name="qp-type-h3", align="center", color="var(--qp-text)"),
        rx.text(subtitle, class_name="qp-type-body-sm", color="var(--qp-text-secondary)", align="center", max_width="420px"),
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
                rx.heading(title, as_="h1", class_name="qp-type-h1", color="var(--qp-text)"),
                rx.text(subtitle, class_name="qp-type-body-sm", color="var(--qp-text-secondary)"),
                spacing="1",
                align="start",
                min_width="0",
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


# ---------------------------------------------------------------------------
# Reusable Flex Skeleton Loaders
# ---------------------------------------------------------------------------

def skeleton_block(
    width: str = "100%",
    height: str = "12px",
    radius: str = "6px",
    *,
    accent: bool = False,
    flex: str | None = None,
) -> rx.Component:
    """Single skeleton placeholder bar honoring prefers-reduced-motion."""
    props: dict = {
        "width": width,
        "height": height,
        "border_radius": radius,
        "class_name": "rag-skeleton-accent" if accent else "rag-skeleton",
        "flex_shrink": "0",
        "aria_hidden": "true",
    }
    if flex is not None:
        props["flex"] = flex
        props["min_width"] = "0"
    return rx.box(**props)


def profile_card_skeleton() -> rx.Component:
    """Sidebar account card placeholder while verifying auth token."""
    return rx.box(
        rx.flex(
            skeleton_block("32px", "32px", "9999px"),
            rx.vstack(
                skeleton_block("96px", "12px", "5px"),
                skeleton_block("132px", "10px", "5px"),
                spacing="2",
                align="start",
                flex="1",
                min_width="0",
            ),
            skeleton_block("14px", "18px", "4px"),
            width="100%",
            align="center",
            gap="10px",
        ),
        padding="9px 10px",
        border_radius="12px",
        background="var(--qp-surface)",
        border="1px solid var(--qp-border)",
        width="100%",
    )


def sidebar_widget_skeleton_list() -> rx.Component:
    """Flex skeleton rows mimicking sidebar Embed Widget entries (icon + label + badge)."""
    def _row(bar_width: str, show_pill: bool) -> rx.Component:
        return rx.flex(
            skeleton_block("18px", "18px", "6px"),
            rx.box(
                skeleton_block(bar_width, "12px", "5px"),
                flex="1",
                min_width="0",
            ),
            skeleton_block("32px", "16px", "9999px", accent=False) if show_pill else rx.fragment(),
            width="100%",
            align="center",
            gap="8px",
            padding_x="9px",
            padding_y="6px",
        )

    return rx.vstack(
        _row("78%", True),
        _row("62%", False),
        _row("84%", True),
        spacing="1",
        width="100%",
    )


def sidebar_chat_skeleton_list() -> rx.Component:
    """Flex skeleton rows mimicking sidebar Conversation entries."""
    def _row(bar_width: str) -> rx.Component:
        return rx.flex(
            rx.box(
                skeleton_block(bar_width, "12px", "5px"),
                flex="1",
                min_width="0",
            ),
            skeleton_block("16px", "10px", "4px"),
            width="100%",
            align="center",
            gap="8px",
            padding_x="9px",
            padding_y="7px",
        )

    return rx.vstack(
        _row("86%"),
        _row("64%"),
        _row("78%"),
        _row("54%"),
        _row("72%"),
        spacing="1",
        width="100%",
    )


def chat_messages_skeleton() -> rx.Component:
    """Flex user + assistant message bubble skeleton shown while loading a chat thread."""
    return rx.vstack(
        rx.flex(
            rx.spacer(),
            rx.box(
                skeleton_block("220px", "14px", "6px", accent=True),
                padding_x="16px",
                padding_y="13px",
                border_radius="18px 18px 4px 18px",
                background="var(--qp-surface-selected)",
                border="1px solid var(--qp-border)",
            ),
            width="100%",
            align="center",
        ),
        rx.vstack(
            skeleton_block("92%", "13px", "6px"),
            skeleton_block("84%", "13px", "6px"),
            skeleton_block("68%", "13px", "6px"),
            rx.flex(
                skeleton_block("130px", "36px", "10px"),
                skeleton_block("112px", "36px", "10px"),
                gap="8px",
                wrap="wrap",
                padding_top="4px",
            ),
            spacing="2",
            align="start",
            width="100%",
            max_width="680px",
        ),
        rx.flex(
            rx.spacer(),
            rx.box(
                skeleton_block("168px", "14px", "6px", accent=True),
                padding_x="16px",
                padding_y="13px",
                border_radius="18px 18px 4px 18px",
                background="var(--qp-surface-selected)",
                border="1px solid var(--qp-border)",
            ),
            width="100%",
            align="center",
        ),
        rx.vstack(
            skeleton_block("88%", "13px", "6px"),
            skeleton_block("74%", "13px", "6px"),
            spacing="2",
            align="start",
            width="100%",
            max_width="680px",
        ),
        max_width="780px",
        margin_x="auto",
        width="100%",
        spacing="6",
        padding_top="12px",
    )


def widget_card_skeleton_grid() -> rx.Component:
    """Responsive flex/grid card skeletons matching `_widget_list_card` on `/widgets`."""
    def _card() -> rx.Component:
        return rx.card(
            rx.vstack(
                rx.flex(
                    skeleton_block("28px", "28px", "8px"),
                    rx.box(skeleton_block("62%", "16px", "6px"), flex="1", min_width="0"),
                    skeleton_block("62px", "20px", "9999px"),
                    width="100%",
                    align="center",
                    gap="10px",
                ),
                rx.vstack(
                    skeleton_block("95%", "12px", "5px"),
                    skeleton_block("70%", "12px", "5px"),
                    spacing="2",
                    width="100%",
                ),
                rx.flex(
                    skeleton_block("58px", "20px", "9999px"),
                    skeleton_block("66px", "20px", "9999px"),
                    skeleton_block("62px", "20px", "9999px"),
                    gap="8px",
                    wrap="wrap",
                    width="100%",
                ),
                rx.separator(),
                rx.flex(
                    rx.box(skeleton_block("110px", "12px", "5px"), flex="1", min_width="0"),
                    skeleton_block("84px", "32px", "8px", accent=True),
                    width="100%",
                    align="center",
                    gap="8px",
                ),
                spacing="3",
                width="100%",
                align="start",
            ),
            variant="surface",
            width="100%",
            min_width="0",
            box_sizing="border-box",
        )

    return rx.grid(
        _card(),
        _card(),
        _card(),
        columns=rx.breakpoints(initial="1", sm="2", lg="3"),
        spacing="4",
        width="100%",
    )


def widget_detail_skeleton() -> rx.Component:
    """Full-bleed two-column studio skeleton for `/widgets/[widget_id]` without tab-bar pills."""
    header_skeleton = rx.box(
        rx.flex(
            rx.vstack(
                skeleton_block("156px", "12px", "5px"),
                rx.flex(
                    skeleton_block("190px", "28px", "6px"),
                    skeleton_block("72px", "22px", "9999px"),
                    gap="10px",
                    align="center",
                ),
                skeleton_block("320px", "14px", "5px"),
                spacing="2",
                align="start",
                flex="1",
                min_width="0",
            ),
            rx.flex(
                skeleton_block("34px", "34px", "8px"),
                skeleton_block("104px", "34px", "8px"),
                skeleton_block("92px", "34px", "8px", accent=True),
                gap="8px",
                wrap="wrap",
                align="center",
            ),
            width="100%",
            align="center",
            justify="between",
            wrap="wrap",
            gap="12px",
        ),
        class_name="qp-widget-studio-header",
    )

    settings_skeleton = rx.box(
        rx.vstack(
            rx.card(
                rx.vstack(
                    skeleton_block("140px", "16px", "6px"),
                    rx.separator(),
                    rx.grid(
                        rx.vstack(skeleton_block("110px", "12px"), skeleton_block("100%", "42px", "10px"), spacing="2", width="100%"),
                        rx.vstack(skeleton_block("96px", "12px"), skeleton_block("100%", "42px", "10px"), spacing="2", width="100%"),
                        columns=rx.breakpoints(initial="1", sm="2"),
                        spacing="4",
                        width="100%",
                    ),
                    rx.vstack(skeleton_block("130px", "12px"), skeleton_block("100%", "84px", "10px"), spacing="2", width="100%"),
                    spacing="4",
                    width="100%",
                ),
                variant="surface",
                width="100%",
            ),
            rx.card(
                rx.vstack(
                    skeleton_block("120px", "16px", "6px"),
                    rx.separator(),
                    rx.grid(
                        skeleton_block("100%", "42px", "10px"),
                        skeleton_block("100%", "42px", "10px"),
                        skeleton_block("100%", "42px", "10px"),
                        columns=rx.breakpoints(initial="1", sm="2", md="3"),
                        spacing="3",
                        width="100%",
                    ),
                    spacing="4",
                    width="100%",
                ),
                variant="surface",
                width="100%",
            ),
            spacing="4",
            width="100%",
        ),
        class_name="qp-widget-studio-settings",
    )

    preview_skeleton = rx.box(
        rx.box(
            rx.flex(
                skeleton_block("112px", "18px", "6px"),
                rx.spacer(),
                skeleton_block("104px", "28px", "8px"),
                width="100%",
                align="center",
            ),
            skeleton_block("100%", "420px", "12px"),
            rx.box(
                skeleton_block("100%", "54px", "10px"),
                skeleton_block("100%", "54px", "10px"),
                skeleton_block("100%", "54px", "10px"),
                skeleton_block("100%", "54px", "10px"),
                class_name="qp-widget-size-grid",
            ),
            class_name="qp-widget-preview-stage",
        ),
        class_name="qp-widget-studio-preview",
    )

    return rx.fragment(
        header_skeleton,
        rx.box(
            settings_skeleton,
            preview_skeleton,
            class_name="qp-widget-studio-grid",
        ),
    )
