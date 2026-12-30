"""Cognivo-inspired mobile-first app shell with warm orange brand, chat list, 3-dots menu, and Profile dropdown."""

from __future__ import annotations

import reflex as rx

from rag_studio.components.ui import (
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
                color=rx.color("orange", 11) if active else rx.color("gray", 11),
            ),
            rx.text(
                label,
                size="2",
                weight="medium" if active else "regular",
                color=rx.color("gray", 12) if active else rx.color("gray", 11),
            ),
            width="100%",
            padding_x="10px",
            padding_y="7px",
            border_radius="9px",
            align="center",
            spacing="2",
            background=rx.color("orange", 3) if active else "transparent",
            _hover={"background": rx.color("orange", 2) if active else rx.color("gray", 3)},
            transition="background 0.12s ease",
        ),
        href=href,
        underline="none",
        width="100%",
        on_click=AppState.close_mobile_nav,
    )


def _thread_row(thread: ChatThread) -> rx.Component:
    is_active = AppState.active_thread_id == thread.id
    is_busy = (AppState.busy_thread_id == thread.id) | (AppState.opening_thread_id == thread.id)
    return rx.hstack(
        rx.hstack(
            rx.cond(
                thread.is_pinned,
                rx.icon("pin", size=12, color=rx.color("orange", 10), flex_shrink="0"),
            ),
            rx.tooltip(
                rx.text(
                    thread.title,
                    size="2",
                    weight=rx.cond(is_active, "medium", "regular"),
                    color=rx.cond(is_active, rx.color("gray", 12), rx.color("gray", 11)),
                    class_name="rag-thread-title",
                ),
                content=thread.title,
            ),
            spacing="2",
            align="center",
            flex="1",
            min_width="0",
            overflow="hidden",
            cursor="pointer",
            on_click=AppState.open_thread_and_navigate(thread.id),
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
        background=rx.cond(is_active, rx.color("gray", 3), "transparent"),
        _hover={"background": rx.color("gray", 3)},
        transition="background 0.12s ease",
    )


def _rename_chat_dialog() -> rx.Component:
    return rx.dialog.root(
        rx.dialog.content(
            rx.vstack(
                rx.dialog.title("Rename chat", margin="0"),
                rx.input(
                    value=AppState.rename_chat_title,
                    on_change=AppState.set_rename_chat_title,
                    placeholder="Enter a chat title",
                    max_length=120,
                    size="3",
                    width="100%",
                ),
                rx.hstack(
                    rx.button("Cancel", variant="soft", color_scheme="gray", disabled=AppState.renaming_chat, on_click=AppState.close_rename_chat(False)),
                    rx.button(
                        "Save",
                        color_scheme="orange",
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
            rx.alert_dialog.title("Delete chat?"),
            rx.alert_dialog.description(
                rx.text(
                    f"This will permanently delete '{AppState.delete_chat_title}' and all of its messages from Supabase. "
                    "Your documents and embeddings stay untouched."
                )
            ),
            rx.flex(
                rx.alert_dialog.cancel(
                    rx.button("Cancel", variant="soft", color_scheme="gray", disabled=AppState.deleting_chat, on_click=AppState.close_delete_chat(False))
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
                        color_scheme="orange",
                    ),
                    rx.vstack(
                        rx.text(
                            rx.cond(AppState.is_authenticated, AppState.user_name, "Account"),
                            size="2",
                            weight="bold",
                            color=rx.color("gray", 12),
                            max_width="136px",
                            truncate=True,
                        ),
                        rx.text(
                            rx.cond(AppState.is_authenticated, AppState.user_email, "Sign in"),
                            size="1",
                            color=rx.color("gray", 10),
                            max_width="136px",
                            truncate=True,
                        ),
                        spacing="0",
                        align="start",
                    ),
                    rx.spacer(),
                    rx.icon("chevrons-up-down", size=14, color=rx.color("gray", 9)),
                    width="100%",
                    align="center",
                    spacing="2",
                ),
                padding="9px 10px",
                border_radius="12px",
                background=rx.color("gray", 1),
                border=f"1px solid {rx.color('gray', 5)}",
                width="100%",
                cursor="pointer",
                _hover={"background": rx.color("gray", 3)},
                transition="background 0.12s ease",
            )
        ),
        rx.dropdown_menu.content(
            rx.text("KNOWLEDGE & DOCUMENTS", size="1", weight="bold", color=rx.color("gray", 9), padding_x="10px", padding_y="4px"),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("folder-open", size=14), rx.text("Manage documents"), spacing="2", align="center"),
                    href="/documents",
                    underline="none",
                    color=rx.color("gray", 12),
                    width="100%",
                )
            ),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("upload", size=14), rx.text("Upload file"), spacing="2", align="center"),
                    href="/documents/upload",
                    underline="none",
                    color=rx.color("gray", 12),
                    width="100%",
                )
            ),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("video", size=14), rx.text("YouTube import"), spacing="2", align="center"),
                    href="/documents/youtube",
                    underline="none",
                    color=rx.color("gray", 12),
                    width="100%",
                )
            ),
            rx.dropdown_menu.separator(),
            rx.text("WORKSPACE", size="1", weight="bold", color=rx.color("gray", 9), padding_x="10px", padding_y="4px"),
            rx.dropdown_menu.item(
                rx.link(
                    rx.hstack(rx.icon("settings", size=14), rx.text("Settings & Account"), spacing="2", align="center"),
                    href="/settings",
                    underline="none",
                    color=rx.color("gray", 12),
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
    icon = rx.match(
        w.launcher_icon,
        ("sparkles", rx.icon("sparkles", size=11, color=w.launcher_icon_color)),
        ("bot", rx.icon("bot", size=11, color=w.launcher_icon_color)),
        ("help", rx.icon("circle-help", size=11, color=w.launcher_icon_color)),
        ("book", rx.icon("book-open", size=11, color=w.launcher_icon_color)),
        rx.icon("message-circle", size=11, color=w.launcher_icon_color),
    )
    return rx.center(
        icon,
        width="18px",
        height="18px",
        border_radius="6px",
        background=rx.cond(~w.is_enabled, rx.color("gray", 7), w.launcher_bg_color),
        flex_shrink="0",
    )


def _sidebar_widget_row(w: WidgetSummary) -> rx.Component:
    is_sel = WidgetState.selected_id == w.id
    return rx.tooltip(
        rx.hstack(
            _widget_launcher_icon(w),
            rx.text(
                w.name,
                size="2",
                weight=rx.cond(is_sel, "medium", "regular"),
                color=rx.cond(is_sel, rx.color("gray", 12), rx.color("gray", 11)),
                class_name="rag-thread-title",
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
            padding_x="9px",
            padding_y="6px",
            border_radius="8px",
            cursor="pointer",
            background=rx.cond(is_sel, rx.color("orange", 3), "transparent"),
            _hover={"background": rx.color("gray", 3)},
            transition="background 0.12s ease",
            on_click=WidgetState.open_widget_from_sidebar(w.id),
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
    """Collapsible sidebar section header matching the reference typography & spacing."""
    return rx.hstack(
        rx.hstack(
            rx.text(
                label,
                size="2",
                weight="medium",
                color=rx.color("gray", 10),
                letter_spacing="-0.01em",
            ),
            rx.cond(
                is_open,
                rx.icon("chevron-down", size=13, color=rx.color("gray", 9)),
                rx.icon("chevron-right", size=13, color=rx.color("gray", 9)),
            ),
            spacing="1",
            align="center",
            cursor="pointer",
            user_select="none",
            on_click=on_toggle,
            _hover={"color": rx.color("gray", 12), "opacity": "0.9"},
            transition="opacity 0.12s ease",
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
        rx.icon(icon_name, size=14, color=rx.color("gray", 10)),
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
        _hover={"background": rx.color("gray", 4), "color": rx.color("gray", 12)},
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
            rx.cond(selected, rx.icon("check", size=13)),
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
                rx.icon("sliders-horizontal", size=14, color=rx.color("gray", 10)),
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
                _hover={"background": rx.color("gray", 4), "color": rx.color("gray", 12)},
            )
        ),
        rx.dropdown_menu.content(
            rx.dropdown_menu.sub(
                rx.dropdown_menu.sub_trigger(
                    rx.hstack(
                        rx.text("Group By", size="2", weight="medium"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_group_label, size="2", color=rx.color("gray", 10)),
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
                        rx.text("Sort By", size="2", weight="medium"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_sort_label, size="2", color=rx.color("gray", 10)),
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
                        rx.text("Filter", size="2", weight="medium"),
                        rx.spacer(),
                        rx.text(WidgetState.sidebar_widgets_filter_label, size="2", color=rx.color("gray", 10)),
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
            size="1",
            weight="medium",
            color=rx.color("gray", 9),
            padding_x="9px",
            padding_top="4px",
        ),
        rx.foreach(group.widgets, _sidebar_widget_row),
        spacing="1",
        width="100%",
    )


def _sidebar_content(active_nav: str) -> rx.Component:
    return rx.vstack(
        # Brand header matching Cognivo top-left
        rx.hstack(
            rx.link(
                rx.hstack(
                    brand_mark(28),
                    rx.text("RAG Studio", size="4", weight="bold", letter_spacing="-0.03em", color=rx.color("gray", 12)),
                    spacing="2",
                    align="center",
                ),
                href="/chat",
                underline="none",
            ),
            rx.spacer(),
            width="100%",
            align="center",
            padding_x="6px",
            padding_y="4px",
        ),
        # Signature vibrant orange "+ New Chat" button with shortcut chip
        rx.button(
            rx.hstack(
                rx.icon("plus", size=15),
                rx.text("New Chat", size="2", weight="medium"),
                rx.spacer(),
                rx.box(
                    rx.text("⌘N", size="1", weight="medium", color="white"),
                    padding_x="6px",
                    padding_y="1px",
                    border_radius="5px",
                    background="rgba(255,255,255,0.22)",
                ),
                width="100%",
                align="center",
            ),
            size="3",
            width="100%",
            radius="large",
            class_name="rag-new-chat-btn",
            cursor="pointer",
            on_click=AppState.start_new_chat_and_navigate,
        ),
        # Clean compact links (exclusive active matching, no Explore Chat)
        rx.vstack(
            _nav_item("Knowledge Base", "git-branch", "/documents", active=active_nav == "documents"),
            _nav_item("Upload File", "upload", "/documents/upload", active=active_nav == "upload"),
            _nav_item("Embed Widgets", "message-square-code", "/widgets", active=active_nav == "widgets"),
            spacing="1",
            width="100%",
        ),
        rx.separator(margin_y="1"),
        # Quick chat search + scrollable grouped history list (with 3-dots menu!)
        rx.input(
            rx.input.slot(rx.icon("search", size=14, color=rx.color("gray", 9))),
            placeholder="Search chats & widgets…",
            value=AppState.chat_search,
            on_change=[AppState.set_chat_search, WidgetState.set_sidebar_search],
            size="2",
            variant="surface",
            width="100%",
            class_name="rag-sidebar-search",
        ),
        rx.box(
            rx.vstack(
                # Active Embed Widgets quick-access section (separate from chats)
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
                                        size="1",
                                        color=rx.color("gray", 9),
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
                        rx.text("Pinned", size="1", weight="medium", color=rx.color("gray", 9), padding_x="8px", padding_top="4px"),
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
                            size="1",
                            color=rx.color("gray", 9),
                            padding_x="8px",
                            padding_y="12px",
                        ),
                    ),
                ),
                spacing="1",
                width="100%",
            ),
            flex="1",
            min_height="0",
            width="100%",
            overflow_y="auto",
            class_name="rag-scroll",
        ),
        # Footer Profile menu card (Settings lives inside the profile dropdown)
        rx.box(
            _profile_card_menu(),
            width="100%",
            padding_top="4px",
        ),
        height="100%",
        width="100%",
        padding="14px",
        spacing="3",
        align="start",
    )


def app_shell(content: rx.Component, *, active_nav: str = "chat", full_bleed: bool = False) -> rx.Component:
    """Responsive mobile-first app shell matching the Cognivo framed card aesthetic."""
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
                    background=rx.color("gray", 2),
                    border_right=f"1px solid {rx.color('gray', 5)}",
                    padding="0",
                    z_index="50",
                )
            ),
            open=AppState.mobile_nav_open,
            direction="left",
            on_open_change=AppState.set_mobile_nav_open,
        ),
        rx.link(
            rx.hstack(
                brand_mark(22),
                rx.text("RAG Studio", size="3", weight="bold", color=rx.color("gray", 12)),
                spacing="2",
                align="center",
            ),
            href="/chat",
            underline="none",
        ),
        rx.spacer(),
        rx.hstack(
            theme_menu(),
            rx.icon_button(
                rx.icon("plus", size=17),
                variant="soft",
                color_scheme="orange",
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
        border_bottom=f"1px solid {rx.color('gray', 5)}",
        background=rx.color("gray", 1),
        align="center",
        display=["flex", "flex", "none"],
    )

    body_padding = "0" if full_bleed else ["16px", "20px", "28px"]

    return rx.box(
        rx.hstack(
            # Desktop warm off-white resizable sidebar
            rx.box(
                _sidebar_content(active_nav),
                class_name="rag-sidebar-resizable",
                background=rx.color("gray", 2),
                border_right=f"1px solid {rx.color('gray', 5)}",
                display=["none", "none", "flex"],
            ),
            # Main crisp white canvas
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
                background=rx.color("gray", 1),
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
        background=rx.color("gray", 2),
        on_mount=AppState.load_sidebar_data,
    )
