"""Queriport mobile-first app shell with TURN brand lockup, semantic tokens, chat list, and profile menu."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.form_controls import qp_input
from rag_studio.components.ui import (
    brand_lockup,
    brand_mark,
    profile_card_skeleton,
    sidebar_chat_skeleton_list,
    sidebar_widget_skeleton_list,
    theme_menu,
)
from rag_studio.state import AppState, ChatThread
from rag_studio.widget_state import WidgetGroup, WidgetState, WidgetSummary


def _nav_item(label: str, icon_name: str, href: str, active: bool = False) -> rx.Component:
    return rx.link(
        rx.hstack(
            rx.icon(
                icon_name,
                size=16,
                color="var(--qp-link)" if active else "var(--qp-text-secondary)",
            ),
            rx.text(label, as_="span"),
            class_name="qp-nav-item qp-nav-item-active" if active else "qp-nav-item",
            width="100%",
            align="center",
            spacing="2",
        ),
        href=href,
        underline="none",
        width="100%",
        custom_attrs={"aria-current": "page"} if active else {},
        on_click=AppState.close_mobile_nav,
    )


_WIDGET_SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("appearance", "Appearance", "palette"),
    ("layout", "Layout", "layout-template"),
    ("behavior", "Behavior", "sliders-horizontal"),
    ("knowledge", "Knowledge", "book-open"),
    ("origins", "Origins", "globe"),
    ("embed", "Embed", "code"),
    ("history", "History", "history"),
)


def _widget_section_subnav() -> rx.Component:
    """Nested sidebar navigation for the 7 Widget Studio configuration sections."""
    return rx.el.nav(
        *[
            rx.el.button(
                rx.icon(
                    icon_name,
                    size=14,
                    color=rx.cond(WidgetState.active_tab == key, "var(--qp-link)", "var(--qp-text-secondary)"),
                    flex_shrink="0",
                ),
                rx.text(label, as_="span", class_name="qp-type-nav"),
                type="button",
                on_click=[WidgetState.set_active_tab(key), AppState.close_mobile_nav],
                class_name=rx.cond(
                    WidgetState.active_tab == key,
                    "qp-nav-subitem qp-nav-subitem-active",
                    "qp-nav-subitem",
                ),
                custom_attrs={"aria-current": rx.cond(WidgetState.active_tab == key, "page", None)},
            )
            for key, label, icon_name in _WIDGET_SECTIONS
        ],
        class_name="qp-nav-sublist",
        custom_attrs={"aria-label": "Widget sections"},
    )


def _thread_row(thread: ChatThread) -> rx.Component:
    is_active = AppState.active_thread_id == thread.id
    is_busy = (AppState.busy_thread_id == thread.id) | (AppState.opening_thread_id == thread.id)
    return rx.hstack(
            rx.el.button(
                rx.hstack(
                    rx.cond(
                        thread.is_pinned,
                        rx.icon("pin", size=12, color="var(--qp-link)", flex_shrink="0"),
                    ),
                    rx.tooltip(
                        rx.text(
                            thread.title,
                            class_name="qp-type-body-sm rag-thread-title",
                            weight=rx.cond(is_active, "medium", "regular"),
                            color=rx.cond(is_active, "var(--qp-text)", "var(--qp-text-secondary)"),
                        ),
                        content=thread.title,
                    ),
                    spacing="2",
                    align="center",
                    width="100%",
                    min_width="0",
                    overflow="hidden",
                ),
                type="button",
                on_click=AppState.open_thread_and_navigate(thread.id),
                style={
                    "flex": "1",
                    "minWidth": "0",
                    "overflow": "hidden",
                    "background": "transparent",
                    "border": "none",
                    "padding": "0",
                    "textAlign": "left",
                    "cursor": "pointer",
                },
            ),
        rx.cond(
            is_busy,
            rx.center(rx.spinner(size="1"), width="24px", height="24px", flex_shrink="0"),
            rx.dropdown_menu.root(
                rx.dropdown_menu.trigger(
                    rx.icon_button(
                        rx.icon("ellipsis", size=14),
                        size="1",
                        variant="ghost",
                        color_scheme="gray",
                        aria_label="Chat options",
                    )
                ),
                rx.dropdown_menu.content(
                    rx.dropdown_menu.item(
                        rx.hstack(
                            rx.cond(thread.is_pinned, rx.icon("pin-off", size=13), rx.icon("pin", size=13)),
                            rx.cond(thread.is_pinned, rx.text("Unpin chat"), rx.text("Pin chat")),
                            spacing="2",
                            align="center",
                        ),
                        on_click=AppState.toggle_pin_thread(thread),
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("pencil", size=13), rx.text("Rename"), spacing="2", align="center"),
                        on_click=AppState.prompt_rename_thread(thread),
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("copy", size=13), rx.text("Copy as Markdown"), spacing="2", align="center"),
                        on_click=AppState.copy_thread_markdown(thread.id),
                    ),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("files", size=13), rx.text("Duplicate"), spacing="2", align="center"),
                        on_click=AppState.duplicate_thread(thread.id),
                    ),
                    rx.dropdown_menu.separator(),
                    rx.dropdown_menu.item(
                        rx.hstack(rx.icon("trash-2", size=13), rx.text("Delete"), spacing="2", align="center"),
                        color_scheme="red",
                        on_click=AppState.prompt_delete_thread(thread),
                    ),
                    side="right",
                    align="start",
                    width="192px",
                ),
            ),
        ),
        width="100%",
        padding_x="9px",
        padding_y="6px",
        border_radius="8px",
        align="center",
        spacing="1",
        background=rx.cond(is_active, "var(--qp-surface-selected)", "transparent"),
        border_left=rx.cond(is_active, "3px solid var(--qp-link)", "3px solid transparent"),
        _hover={"background": rx.cond(is_active, "var(--qp-surface-selected)", "var(--qp-surface-hover)")},
        transition="background-color 0.12s ease",
    )


def _rename_chat_dialog() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.dialog.title("Rename chat", margin="0", class_name="qp-type-h3"),
                qp_input(
                    value=AppState.rename_chat_title,
                    on_change=AppState.set_rename_chat_title,
                    placeholder="Enter a chat title",
                    aria_label="Chat title",
                    max_length=120,
                    size="3",
                    width="100%",
                ),
                rx.hstack(
                    rx.button("Cancel", variant="soft", color_scheme="gray", disabled=AppState.renaming_chat, on_click=AppState.close_rename_chat(False)),
                    rx.button(
                        "Save",
                        color_scheme="jade",
                        loading=AppState.renaming_chat,
                        disabled=AppState.renaming_chat | (AppState.rename_chat_title.strip() == ""),
                        on_click=AppState.confirm_rename_thread,
                    ),
                    spacing="2",
                    justify="end",
                    width="100%",
                ),
                spacing="3",
                width="100%",
            ),
            max_width="420px",
        ),
        open=AppState.rename_chat_open,
        on_open_change=AppState.close_rename_chat,
    )


def _delete_chat_dialog() -> rx.Component:
    return rx.alert_dialog.root(
        rx.alert_dialog.content(
            rx.alert_dialog.title("Delete chat?", class_name="qp-type-h3"),
            rx.alert_dialog.description(
                rx.text(
                    f"This will permanently delete '{AppState.delete_chat_title}' and all of its messages. "
                    "Your documents and embeddings stay untouched.",
                    class_name="qp-type-body-sm",
                    color="var(--qp-text-secondary)",
                )
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button("Cancel", id="delete-chat-cancel-btn", variant="soft", color_scheme="gray", disabled=AppState.deleting_chat, on_click=AppState.close_delete_chat(False))
                ),
                rx.button(
                    "Delete chat",
                    color_scheme="red",
                    loading=AppState.deleting_chat,
                    disabled=AppState.deleting_chat,
                    on_click=AppState.confirm_delete_thread,
                ),
                spacing="3",
                margin_top="16px",
                justify="end",
            ),
            on_open_auto_focus=rx.call_script(
                "requestAnimationFrame(() => { const el = document.getElementById('delete-chat-cancel-btn'); if (el) el.focus(); })"
            ),
        ),
        open=AppState.delete_chat_open,
        on_open_change=AppState.close_delete_chat,
    )


def _profile_card_menu() -> rx.Component:
    return rx.cond(
        AppState.auth_checking & ~AppState.is_authenticated,
        profile_card_skeleton(),
        rx.dropdown_menu.root(
            rx.dropdown_menu.trigger(
                rx.box(
                    rx.hstack(
                        rx.avatar(
                            src=AppState.user_avatar,
                            fallback=AppState.user_initials,
                            size="2",
                            radius="full",
                            color_scheme="jade",
                        ),
                        rx.vstack(
                            rx.text(
                                rx.cond(AppState.is_authenticated, AppState.user_name, "Account"),
                                class_name="qp-type-body-sm",
                                weight="medium",
                                color="var(--qp-text)",
                                max_width="136px",
                                truncate=True,
                            ),
                            rx.text(
                                rx.cond(AppState.is_authenticated, AppState.user_email, "Sign in"),
                                class_name="qp-type-caption",
                                color="var(--qp-text-muted)",
                                max_width="136px",
                                truncate=True,
                            ),
                            spacing="0",
                            align="start",
                        ),
                        rx.spacer(),
                        rx.icon("chevrons-up-down", size=14, color="var(--qp-text-muted)"),
                        width="100%",
                        align="center",
                        spacing="2",
                    ),
                    padding="9px 10px",
                    border_radius="12px",
                    background="var(--qp-surface)",
                    border="1px solid var(--qp-border-control)",
                    width="100%",
                    cursor="pointer",
                    _hover={"background": "var(--qp-surface-hover)"},
                    transition="background-color 0.12s ease",
                )
            ),
            rx.dropdown_menu.content(
                rx.text("Knowledge & Documents", class_name="qp-type-label", color="var(--qp-text-muted)", padding_x="10px", padding_y="4px"),
                rx.dropdown_menu.item(
                    rx.link(
                        rx.hstack(rx.icon("folder-open", size=14), rx.text("Manage documents"), spacing="2", align="center"),
                        href="/documents",
                        underline="none",
                        color="var(--qp-text)",
                        width="100%",
                    )
                ),
                rx.dropdown_menu.item(
                    rx.link(
                        rx.hstack(rx.icon("upload", size=14), rx.text("Upload file"), spacing="2", align="center"),
                        href="/documents/upload",
                        underline="none",
                        color="var(--qp-text)",
                        width="100%",
                    )
                ),
                rx.dropdown_menu.item(
                    rx.link(
                        rx.hstack(rx.icon("video", size=14), rx.text("YouTube import"), spacing="2", align="center"),
                        href="/documents/youtube",
                        underline="none",
                        color="var(--qp-text)",
                        width="100%",
                    )
                ),
                rx.dropdown_menu.separator(),
                rx.text("Workspace", class_name="qp-type-label", color="var(--qp-text-muted)", padding_x="10px", padding_y="4px"),
                rx.dropdown_menu.item(
                    rx.link(
                        rx.hstack(rx.icon("settings", size=14), rx.text("Settings & Account"), spacing="2", align="center"),
                        href="/settings",
                        underline="none",
                        color="var(--qp-text)",
                        width="100%",
                    )
                ),
                rx.dropdown_menu.separator(),
                rx.cond(
                    AppState.is_authenticated,
                    rx.dropdown_menu.item(
                        rx.hstack(
                            rx.cond(AppState.signing_out, rx.spinner(size="1"), rx.icon("log-out", size=14)),
                            rx.cond(AppState.signing_out, rx.text("Signing out…"), rx.text("Sign out")),
                            spacing="2",
                            align="center",
                        ),
                        color_scheme="red",
                        disabled=AppState.signing_out,
                        on_click=AppState.sign_out,
                    ),
                    rx.dropdown_menu.item(
                        rx.link(
                            rx.hstack(rx.icon("log-in", size=14), rx.text("Sign in"), spacing="2", align="center"),
                            href="/login",
                            underline="none",
                            width="100%",
                        )
                    ),
                ),
                side="top",
                align="start",
                width="236px",
            ),
        ),
    )


def _widget_launcher_icon(w: WidgetSummary) -> rx.Component:
    """Mini launcher badge reflecting the widget's configured launcher icon & colors."""
    icon_color = rx.cond(~w.is_enabled, "var(--qp-disabled-text)", w.launcher_icon_color)
    icon = rx.match(
        w.launcher_icon,
        ("turn", brand_mark(11, decorative=True, inherit_color=True)),
        ("sparkles", rx.icon("sparkles", size=11, color=icon_color)),
        ("bot", rx.icon("bot", size=11, color=icon_color)),
        ("help", rx.icon("circle-help", size=11, color=icon_color)),
        ("book", rx.icon("book-open", size=11, color=icon_color)),
        rx.icon("message-circle", size=11, color=icon_color),
    )
    return rx.center(
        icon,
        width="18px",
        height="18px",
        border_radius="6px",
        background=rx.cond(~w.is_enabled, "var(--qp-disabled-bg)", w.launcher_bg_color),
        color=icon_color,
        flex_shrink="0",
    )


def _sidebar_widget_row(w: WidgetSummary) -> rx.Component:
    is_sel = WidgetState.selected_id == w.id
    return rx.tooltip(
        rx.el.button(
            rx.hstack(
                _widget_launcher_icon(w),
                rx.text(
                    w.name,
                    class_name="qp-type-body-sm rag-thread-title",
                    weight=rx.cond(is_sel, "medium", "regular"),
                    color=rx.cond(is_sel, "var(--qp-text)", "var(--qp-text-secondary)"),
                ),
                rx.cond(
                    WidgetState.opening_widget_id == w.id,
                    rx.spinner(size="1", flex_shrink="0"),
                    rx.cond(
                        w.status == "published",
                        rx.badge("live", size="1", color_scheme="green", variant="soft", radius="full", flex_shrink="0"),
                    ),
                ),
                spacing="2",
                align="center",
                width="100%",
                min_width="0",
            ),
            type="button",
            on_click=WidgetState.open_widget_from_sidebar(w.id),
            style={
                "width": "100%",
                "padding": "6px 9px",
                "borderRadius": "8px",
                "border": "none",
                "textAlign": "left",
                "cursor": "pointer",
                "background": rx.cond(is_sel, "var(--qp-surface-selected)", "transparent"),
                "borderLeft": rx.cond(is_sel, "3px solid var(--qp-link)", "3px solid transparent"),
                "transition": "background-color 0.12s ease",
            },
        ),
        content=f"Open {w.name} ({w.status})",
    )


def _sidebar_section_header(
    label: str,
    is_open: rx.Var[bool],
    on_toggle,
    *,
    trailing: rx.Component | None = None,
    padding_top: str = "6px",
) -> rx.Component:
    """Collapsible keyboard-accessible sidebar section header."""
    return rx.hstack(
        rx.el.button(
            rx.hstack(
                rx.text(
                    label,
                    class_name="qp-type-label",
                    color="var(--qp-text-secondary)",
                ),
                rx.cond(
                    is_open,
                    rx.icon("chevron-down", size=13, color="var(--qp-text-muted)"),
                    rx.icon("chevron-right", size=13, color="var(--qp-text-muted)"),
                ),
                spacing="1",
                align="center",
            ),
            type="button",
            on_click=on_toggle,
            custom_attrs={"aria-expanded": rx.cond(is_open, "true", "false")},
            style={
                "background": "transparent",
                "border": "none",
                "padding": "2px 0",
                "cursor": "pointer",
                "userSelect": "none",
            },
        ),
        rx.spacer(),
        trailing if trailing is not None else rx.fragment(),
        width="100%",
        align="center",
        padding_x="8px",
        padding_top=padding_top,
        padding_bottom="4px",
    )


def _sidebar_icon_action(icon_name: str, tooltip: str, on_click=None, *, href: str | None = None) -> rx.Component:
    btn = rx.icon_button(
        rx.icon(icon_name, size=14, color="var(--qp-text-secondary)"),
        size="1",
        variant="ghost",
        color_scheme="gray",
        radius="full",
        width="24px",
        height="24px",
        padding="0",
        display="inline-flex",
        align_items="center",
        justify_content="center",
        flex_shrink="0",
        cursor="pointer",
        aria_label=tooltip,
        on_click=on_click,
        _hover={"background": "var(--qp-surface-hover)", "color": "var(--qp-text)"},
    )
    if href:
        btn = rx.link(
            btn,
            href=href,
            underline="none",
            display="inline-flex",
            align_items="center",
            justify_content="center",
            line_height="0",
            on_click=AppState.close_mobile_nav,
        )
    return rx.tooltip(btn, content=tooltip)


def _menu_check_item(label: str, selected: rx.Var[bool], on_click) -> rx.Component:
    return rx.dropdown_menu.item(
        rx.hstack(
            rx.text(label),
            rx.spacer(),
            rx.cond(selected, rx.icon("check", size=13, color="var(--qp-link)")),
            width="100%",
            align="center",
        ),
        on_click=on_click,
    )


def _widgets_filter_popover() -> rx.Component:
    """Right-side dropdown menu for Embed Widgets: Group By, Sort By, and Filter."""
    return rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.icon_button(
                rx.icon("sliders-horizontal", size=14, color="var(--qp-text-secondary)"),
                size="1",
                variant="ghost",
                color_scheme="gray",
                radius="full",
                width="24px",
                height="24px",
                padding="0",
                display="inline-flex",
                align_items="center",
                justify_content="center",
                flex_shrink="0",
                cursor="pointer",
                aria_label="Widget display options",
                title="Display options",
                _hover={"background": "var(--qp-surface-hover)", "color": "var(--qp-text)"},
            )
        ),
        rx.dropdown_menu.content(
            rx.dropdown_menu.sub(
                rx.dropdown_menu.sub_trigger(
                    rx.hstack(
                        rx.text("Group By", class_name="qp-type-nav"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_group_label, class_name="qp-type-caption", color="var(--qp-text-muted)"),
                        width="100%",
                        align="center",
                        padding_right="4px",
                    )
                ),
                rx.dropdown_menu.sub_content(
                    _menu_check_item("None", WidgetState.sidebar_widgets_group_by == "none", WidgetState.set_sidebar_widgets_group_by("none")),
                    _menu_check_item("Status", WidgetState.sidebar_widgets_group_by == "status", WidgetState.set_sidebar_widgets_group_by("status")),
                    _menu_check_item("Availability", WidgetState.sidebar_widgets_group_by == "availability", WidgetState.set_sidebar_widgets_group_by("availability")),
                    _menu_check_item("Launcher Icon", WidgetState.sidebar_widgets_group_by == "icon", WidgetState.set_sidebar_widgets_group_by("icon")),
                    width="160px",
                ),
            ),
            rx.dropdown_menu.sub(
                rx.dropdown_menu.sub_trigger(
                    rx.hstack(
                        rx.text("Sort By", class_name="qp-type-nav"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_sort_label, class_name="qp-type-caption", color="var(--qp-text-muted)"),
                        width="100%",
                        align="center",
                        padding_right="4px",
                    )
                ),
                rx.dropdown_menu.sub_content(
                    _menu_check_item("Updated (Newest)", WidgetState.sidebar_widgets_sort_by == "updated_desc", WidgetState.set_sidebar_widgets_sort_by("updated_desc")),
                    _menu_check_item("Updated (Oldest)", WidgetState.sidebar_widgets_sort_by == "updated_asc", WidgetState.set_sidebar_widgets_sort_by("updated_asc")),
                    _menu_check_item("Name (A–Z)", WidgetState.sidebar_widgets_sort_by == "name_asc", WidgetState.set_sidebar_widgets_sort_by("name_asc")),
                    _menu_check_item("Name (Z–A)", WidgetState.sidebar_widgets_sort_by == "name_desc", WidgetState.set_sidebar_widgets_sort_by("name_desc")),
                    _menu_check_item("Published First", WidgetState.sidebar_widgets_sort_by == "status", WidgetState.set_sidebar_widgets_sort_by("status")),
                    width="180px",
                ),
            ),
            rx.dropdown_menu.sub(
                rx.dropdown_menu.sub_trigger(
                    rx.hstack(
                        rx.text("Filter", class_name="qp-type-nav"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_filter_label, class_name="qp-type-caption", color="var(--qp-text-muted)"),
                        width="100%",
                        align="center",
                        padding_right="4px",
                    )
                ),
                rx.dropdown_menu.sub_content(
                    _menu_check_item("All", WidgetState.sidebar_widgets_filter == "all", WidgetState.set_sidebar_widgets_filter("all")),
                    _menu_check_item("Published", WidgetState.sidebar_widgets_filter == "published", WidgetState.set_sidebar_widgets_filter("published")),
                    _menu_check_item("Draft", WidgetState.sidebar_widgets_filter == "draft", WidgetState.set_sidebar_widgets_filter("draft")),
                    _menu_check_item("Active", WidgetState.sidebar_widgets_filter == "active", WidgetState.set_sidebar_widgets_filter("active")),
                    _menu_check_item("Paused", WidgetState.sidebar_widgets_filter == "paused", WidgetState.set_sidebar_widgets_filter("paused")),
                    width="150px",
                ),
            ),
            side="right",
            align="start",
            width="224px",
        ),
    )


def _sidebar_widget_group_section(group: WidgetGroup) -> rx.Component:
    return rx.vstack(
        rx.text(
            group.label,
            class_name="qp-type-label",
            color="var(--qp-text-muted)",
            padding_x="9px",
            padding_top="4px",
        ),
        rx.foreach(group.widgets, _sidebar_widget_row),
        spacing="1",
        width="100%",
    )


def _sidebar_content(active_nav: str) -> rx.Component:
    return rx.vstack(
        # Brand header with approved TURN mark + Space Grotesk wordmark
        rx.hstack(
            rx.link(
                brand_lockup(26, compact=True),
                href="/chat",
                underline="none",
            ),
            rx.spacer(),
            width="100%",
            align="center",
            padding_x="6px",
            padding_y="4px",
            flex_shrink="0",
        ),
        # Primary action: Forest Ink (light) / Signal Mint (dark)
        rx.button(
            rx.hstack(
                rx.icon("plus", size=15),
                rx.text("New Chat", class_name="qp-type-button"),
                rx.spacer(),
                rx.box(
                    rx.text("⌘N", class_name="qp-type-caption"),
                    padding_x="6px",
                    padding_y="1px",
                    border_radius="5px",
                    class_name="qp-shortcut-chip",
                ),
                width="100%",
                align="center",
            ),
            size="3",
            width="100%",
            radius="large",
            color_scheme="jade",
            class_name="rag-new-chat-btn qp-primary-btn",
            cursor="pointer",
            flex_shrink="0",
            on_click=AppState.start_new_chat_and_navigate,
        ),
        qp_input(
            value=AppState.chat_search,
            on_change=[AppState.set_chat_search, WidgetState.set_sidebar_search],
            placeholder="Search chats & widgets…",
            aria_label="Search chats and widgets",
            leading_icon="search",
            right_slot=rx.cond(
                AppState.chat_search != "",
                rx.icon_button(
                    rx.icon("x", size=12),
                    type="button",
                    size="1",
                    variant="ghost",
                    color_scheme="gray",
                    radius="full",
                    cursor="pointer",
                    aria_label="Clear sidebar search",
                    on_click=[AppState.set_chat_search(""), WidgetState.set_sidebar_search("")],
                ),
                rx.fragment(),
            ),
            size="2",
            width="100%",
            extra_class="qp-input-compact",
            flex_shrink="0",
        ),
        rx.box(
            rx.vstack(
                # Navigation links + nested Widget Studio section nav inside scroll container
                # so short viewports (~600px) and 200% zoom never clip the pinned footer menu.
                rx.vstack(
                    _nav_item("Knowledge Base", "git-branch", "/documents", active=active_nav == "documents"),
                    _nav_item("Upload File", "upload", "/documents/upload", active=active_nav == "upload"),
                    _nav_item(
                        "Embed Widgets",
                        "message-square-code",
                        "/widgets",
                        active=active_nav in {"widgets", "widget_detail"},
                    ),
                    _widget_section_subnav() if active_nav == "widget_detail" else rx.fragment(),
                    spacing="1",
                    width="100%",
                ),
                rx.separator(margin_y="1"),
                rx.vstack(
                    _sidebar_section_header(
                        "Embed Widgets",
                        AppState.sidebar_widgets_open,
                        AppState.toggle_sidebar_widgets,
                        trailing=rx.hstack(
                            _sidebar_icon_action("plus", "New Widget", href="/widgets/new"),
                            _widgets_filter_popover(),
                            spacing="1",
                            align="center",
                        ),
                        padding_top="4px",
                    ),
                    rx.cond(
                        AppState.sidebar_widgets_open,
                        rx.cond(
                            (
                                WidgetState.sidebar_widgets_loading
                                | AppState.auth_checking
                                | (~WidgetState.sidebar_widgets_loaded & AppState.is_authenticated)
                            )
                            & (WidgetState.sidebar_widgets.length() == 0),
                            sidebar_widget_skeleton_list(),
                            rx.cond(
                                WidgetState.visible_sidebar_widgets.length() > 0,
                                rx.cond(
                                    WidgetState.sidebar_widgets_group_by != "none",
                                    rx.vstack(
                                        rx.foreach(WidgetState.sidebar_widget_groups, _sidebar_widget_group_section),
                                        spacing="1",
                                        width="100%",
                                    ),
                                    rx.vstack(
                                        rx.foreach(WidgetState.visible_sidebar_widgets, _sidebar_widget_row),
                                        spacing="1",
                                        width="100%",
                                    ),
                                ),
                                rx.link(
                                    rx.text(
                                        rx.cond(
                                            WidgetState.sidebar_search != "",
                                            "No matching widgets",
                                            rx.cond(
                                                WidgetState.sidebar_widgets_filter != "all",
                                                "No widgets match this filter",
                                                "No active widgets yet",
                                            ),
                                        ),
                                        class_name="qp-type-caption",
                                        color="var(--qp-text-muted)",
                                        padding_x="8px",
                                        padding_y="4px",
                                    ),
                                    href="/widgets",
                                    underline="none",
                                    on_click=AppState.close_mobile_nav,
                                ),
                            ),
                        ),
                    ),
                    spacing="1",
                    width="100%",
                ),
                rx.separator(margin_y="2"),
                rx.cond(
                    AppState.pinned_threads.length() > 0,
                    rx.vstack(
                        rx.text("Pinned", class_name="qp-type-label", color="var(--qp-text-muted)", padding_x="8px", padding_top="4px"),
                        rx.foreach(AppState.pinned_threads, _thread_row),
                        spacing="1",
                        width="100%",
                    ),
                ),
                rx.cond(
                    AppState.unpinned_threads.length() > 0,
                    rx.vstack(
                        _sidebar_section_header(
                            "Conversations",
                            AppState.sidebar_chats_open,
                            AppState.toggle_sidebar_chats,
                            trailing=_sidebar_icon_action(
                                "plus",
                                "New Conversation",
                                on_click=AppState.start_new_chat_and_navigate,
                            ),
                            padding_top="8px",
                        ),
                        rx.cond(
                            AppState.sidebar_chats_open,
                            rx.vstack(
                                rx.foreach(AppState.unpinned_threads, _thread_row),
                                spacing="1",
                                width="100%",
                            ),
                        ),
                        spacing="1",
                        width="100%",
                    ),
                ),
                rx.cond(
                    (AppState.pinned_threads.length() == 0) & (AppState.unpinned_threads.length() == 0),
                    rx.cond(
                        AppState.chats_loading
                        | AppState.auth_checking
                        | (~AppState.chats_loaded & AppState.is_authenticated),
                        rx.vstack(
                            _sidebar_section_header(
                                "Conversations",
                                AppState.sidebar_chats_open,
                                AppState.toggle_sidebar_chats,
                                trailing=_sidebar_icon_action(
                                    "plus",
                                    "New Conversation",
                                    on_click=AppState.start_new_chat_and_navigate,
                                ),
                                padding_top="8px",
                            ),
                            sidebar_chat_skeleton_list(),
                            spacing="1",
                            width="100%",
                        ),
                        rx.text(
                            rx.cond(AppState.chat_search != "", "No matching chats", "Your conversations will appear here."),
                            class_name="qp-type-caption",
                            color="var(--qp-text-muted)",
                            padding_x="8px",
                            padding_y="12px",
                        ),
                    ),
                ),
                spacing="1",
                width="100%",
                padding="6px",
            ),
            flex="1",
            min_height="0",
            width="100%",
            overflow_y="auto",
            class_name="rag-scroll",
        ),
        rx.box(
            _profile_card_menu(),
            width="100%",
            padding_top="4px",
            flex_shrink="0",
        ),
        height="100%",
        width="100%",
        padding="14px",
        spacing="3",
        align="start",
    )


def app_shell(content: rx.Component, *, active_nav: str = "chat", full_bleed: bool = False) -> rx.Component:
    """Responsive mobile-first app shell using Queriport canvas/surface semantic roles."""
    mobile_header = rx.hstack(
        rx.drawer.root(
            rx.drawer.trigger(
                rx.icon_button(
                    rx.icon("menu", size=19),
                    variant="ghost",
                    color_scheme="gray",
                    aria_label="Open menu",
                    cursor="pointer",
                )
            ),
            rx.drawer.overlay(z_index="40"),
            rx.drawer.portal(
                rx.drawer.content(
                    _sidebar_content(active_nav),
                    left="0",
                    top="0",
                    height="var(--studio-height, 100vh)",
                    width="276px",
                    background="var(--qp-surface-subtle)",
                    border_right="1px solid var(--qp-border)",
                    padding="0",
                    z_index="50",
                )
            ),
            open=AppState.mobile_nav_open,
            direction="left",
            on_open_change=AppState.set_mobile_nav_open,
        ),
        rx.link(
            brand_lockup(22, compact=True),
            href="/chat",
            underline="none",
        ),
        rx.spacer(),
        rx.hstack(
            theme_menu(),
            rx.icon_button(
                rx.icon("plus", size=17),
                variant="solid",
                color_scheme="jade",
                class_name="qp-primary-btn",
                size="2",
                radius="full",
                on_click=AppState.start_new_chat_and_navigate,
                aria_label="New chat",
            ),
            spacing="2",
            align="center",
        ),
        width="100%",
        padding_x="14px",
        padding_y="10px",
        border_bottom="1px solid var(--qp-border)",
        background="var(--qp-surface)",
        align="center",
        display=["flex", "flex", "none"],
    )

    body_padding = "0" if full_bleed else ["16px", "20px", "28px"]

    return rx.box(
        rx.hstack(
            rx.box(
                _sidebar_content(active_nav),
                class_name="rag-sidebar-resizable",
                display=["none", "none", "flex"],
            ),
            rx.vstack(
                mobile_header,
                rx.fragment()
                if full_bleed
                else rx.hstack(
                    rx.spacer(),
                    theme_menu(),
                    width="100%",
                    max_width="1120px",
                    margin_x="auto",
                    padding_x=["16px", "20px", "28px"],
                    padding_top="14px",
                    display=["none", "none", "flex"],
                ),
                rx.box(
                    content,
                    width="100%",
                    max_width="100%" if full_bleed else "1120px",
                    margin_x="auto",
                    padding=body_padding,
                    flex="1" if full_bleed else "1 0 auto",
                    min_height="0" if full_bleed else "auto",
                    min_width="0",
                    box_sizing="border-box",
                ),
                width="100%",
                max_width="100vw",
                min_width="0",
                height="var(--studio-height, 100vh)",
                min_height="0",
                overflow_x="hidden",
                overflow_y="hidden" if full_bleed else "auto",
                spacing="0",
                background="var(--qp-canvas)",
            ),
            width="100%",
            max_width="100vw",
            min_width="0",
            height="var(--studio-height, 100vh)",
            spacing="0",
            align="stretch",
        ),
        _rename_chat_dialog(),
        _delete_chat_dialog(),
        width="100%",
        max_width="100vw",
        height="var(--studio-height, 100vh)",
        overflow="hidden",
        background="var(--qp-canvas)",
        on_mount=AppState.load_sidebar_data,
    )
