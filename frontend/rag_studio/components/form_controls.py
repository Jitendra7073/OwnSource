"""Reusable design-system form controls: unified inputs, below-field dropdown, multi-format color picker, and VS Code snippet viewer."""

from __future__ import annotations

import html
import re
from typing import Sequence

import reflex as rx


# ---------------------------------------------------------------------------
# Minimal Info Popover (use sparingly — only for genuinely non-obvious fields)
# ---------------------------------------------------------------------------

def info_popover(title: str, body: str) -> rx.Component:
    return rx.popover.root(
        rx.popover.trigger(
            rx.icon_button(
                rx.icon("info", size=13),
                size="1",
                variant="ghost",
                color_scheme="gray",
                radius="full",
                type="button",
                aria_label=f"Info: {title}",
                cursor="pointer",
                style={"width": "18px", "height": "18px", "padding": "0", "flex_shrink": "0"},
            )
        ),
        rx.popover.content(
            rx.vstack(
                rx.text(title, class_name="qp-type-body-sm", weight="medium", color="var(--qp-text)"),
                rx.text(body, class_name="qp-type-caption", color="var(--qp-text-secondary)"),
                spacing="1",
                align="start",
            ),
            max_width="270px",
            side="top",
        ),
    )


def field_label(label: str, *, tip: str = "", html_for: str = "") -> rx.Component:
    lbl = (
        rx.el.label(
            label,
            html_for=html_for,
            class_name="qp-type-label",
            style={"color": "var(--qp-text-secondary)"},
        )
        if html_for
        else rx.text(label, class_name="qp-type-label", color="var(--qp-text-secondary)")
    )
    if not tip:
        return lbl
    return rx.hstack(
        lbl,
        info_popover(label, tip),
        spacing="1",
        align="center",
    )


# ---------------------------------------------------------------------------
# Consistent Border-Defined Inputs & Textareas (QUERIPORT_COLOR_THEME.md)
# ---------------------------------------------------------------------------

def _join_classes(*parts: str) -> str:
    tokens: list[str] = []
    for part in parts:
        for tok in (part or "").split():
            if tok not in tokens:
                tokens.append(tok)
    return " ".join(tokens)


def qp_input(
    *,
    value=None,
    on_change=None,
    placeholder: str = "",
    max_length: int | None = None,
    min_length: int | None = None,
    input_type: str = "text",
    min_val: str | None = None,
    max_val: str | None = None,
    disabled=False,
    required: bool = False,
    input_id: str = "",
    name: str = "",
    auto_complete: str = "",
    leading_icon: str | None = None,
    leading_icon_color: str = "var(--qp-text-muted)",
    right_slot: rx.Component | None = None,
    size: str = "2",
    width=None,
    flex=None,
    class_name: str = "",
    extra_class: str = "",
    aria_label: str = "",
    custom_attrs: dict | None = None,
    **rest,
) -> rx.Component:
    """Border-defined Queriport text input with transparent fill across light/dark surfaces."""
    kwargs: dict = {
        "placeholder": placeholder,
        "type": input_type,
        "disabled": disabled,
        "variant": "surface",
        "size": size,
        "class_name": _join_classes("qp-input", class_name, extra_class),
    }
    if value is not None:
        kwargs["value"] = value
    if on_change is not None:
        kwargs["on_change"] = on_change
    if input_id:
        kwargs["id"] = input_id
    if name:
        kwargs["name"] = name
    if required:
        kwargs["required"] = True
    if auto_complete:
        kwargs["auto_complete"] = auto_complete
    if min_length is not None:
        kwargs["min_length"] = min_length
    if max_length is not None:
        kwargs["max_length"] = max_length
    if min_val is not None:
        kwargs["min"] = min_val
    if max_val is not None:
        kwargs["max"] = max_val

    if width is not None:
        kwargs["width"] = width
    elif flex is None:
        kwargs["width"] = "100%"
    if flex is not None:
        kwargs["flex"] = flex

    attrs = dict(custom_attrs) if custom_attrs else {}
    if aria_label:
        attrs["aria-label"] = aria_label
    if attrs:
        kwargs["custom_attrs"] = attrs

    if rest:
        kwargs.update(rest)

    slots: list[rx.Component] = []
    if leading_icon:
        slots.append(rx.input.slot(rx.icon(leading_icon, size=14, color=leading_icon_color)))
    if right_slot is not None:
        slots.append(
            right_slot
            if getattr(right_slot, "tag", "") == "TextField.Slot"
            else rx.input.slot(right_slot, side="right")
        )
    if slots:
        return rx.input(*slots, **kwargs)
    return rx.input(**kwargs)


def qp_textarea(
    *,
    value=None,
    on_change=None,
    placeholder: str = "",
    max_length: int | None = None,
    min_length: int | None = None,
    rows: str = "3",
    disabled=False,
    required: bool = False,
    input_id: str = "",
    name: str = "",
    size: str = "2",
    width=None,
    flex=None,
    class_name: str = "",
    extra_class: str = "",
    aria_label: str = "",
    custom_attrs: dict | None = None,
    **rest,
) -> rx.Component:
    """Border-defined Queriport textarea with transparent fill across light/dark surfaces."""
    kwargs: dict = {
        "placeholder": placeholder,
        "rows": rows,
        "disabled": disabled,
        "variant": "surface",
        "size": size,
        "class_name": _join_classes("qp-textarea", class_name, extra_class),
    }
    if value is not None:
        kwargs["value"] = value
    if on_change is not None:
        kwargs["on_change"] = on_change
    if input_id:
        kwargs["id"] = input_id
    if name:
        kwargs["name"] = name
    if required:
        kwargs["required"] = True
    if min_length is not None:
        kwargs["min_length"] = min_length
    if max_length is not None:
        kwargs["max_length"] = max_length

    if width is not None:
        kwargs["width"] = width
    elif flex is None:
        kwargs["width"] = "100%"
    if flex is not None:
        kwargs["flex"] = flex

    attrs = dict(custom_attrs) if custom_attrs else {}
    if aria_label:
        attrs["aria-label"] = aria_label
    if attrs:
        kwargs["custom_attrs"] = attrs

    if rest:
        kwargs.update(rest)

    return rx.text_area(**kwargs)


def styled_input(
    *,
    value=None,
    on_change=None,
    placeholder: str = "",
    max_length: int | None = None,
    input_type: str = "text",
    min_val: str | None = None,
    max_val: str | None = None,
    disabled=False,
    leading_icon: str | None = None,
    extra_class: str = "",
    aria_label: str = "",
    **rest,
) -> rx.Component:
    return qp_input(
        value=value,
        on_change=on_change,
        placeholder=placeholder,
        max_length=max_length,
        input_type=input_type,
        min_val=min_val,
        max_val=max_val,
        disabled=disabled,
        leading_icon=leading_icon,
        extra_class=extra_class,
        aria_label=aria_label,
        **rest,
    )


def styled_textarea(
    *,
    value=None,
    on_change=None,
    placeholder: str = "",
    max_length: int | None = None,
    rows: str = "3",
    disabled=False,
    aria_label: str = "",
    **rest,
) -> rx.Component:
    return qp_textarea(
        value=value,
        on_change=on_change,
        placeholder=placeholder,
        max_length=max_length,
        rows=rows,
        disabled=disabled,
        aria_label=aria_label,
        **rest,
    )


def form_field(label: str, control: rx.Component, *, tip: str = "", html_for: str = "") -> rx.Component:
    return rx.vstack(
        field_label(label, tip=tip, html_for=html_for),
        control,
        spacing="1",
        align="start",
        width="100%",
        min_width="0",
    )


# ---------------------------------------------------------------------------
# Custom Dropdown (ALWAYS opens cleanly BELOW the trigger, never over it)
# ---------------------------------------------------------------------------

def custom_dropdown(
    *,
    value: rx.Var[str],
    options: Sequence[tuple[str, str]],
    on_select,
    placeholder: str = "Select…",
) -> rx.Component:
    """Dropdown menu anchored strictly below the trigger field matching app theme."""
    label_expr = rx.match(
        value,
        *[(val, lbl) for val, lbl in options],
        placeholder,
    )
    items = [
        rx.dropdown_menu.item(
            rx.hstack(
                rx.text(lbl, class_name="qp-type-body-sm", color="var(--qp-text)"),
                rx.spacer(),
                rx.cond(
                    value == val,
                    rx.icon("check", size=14, color="var(--qp-link)"),
                ),
                width="100%",
                align="center",
                spacing="2",
            ),
            on_click=on_select(val),
        )
        for val, lbl in options
    ]
    return rx.dropdown_menu.root(
        rx.dropdown_menu.trigger(
            rx.el.button(
                rx.text(label_expr, class_name="qp-type-body-sm", color="var(--qp-text)", truncate=True),
                rx.icon("chevron-down", size=15, color="var(--qp-text-muted)", flex_shrink="0"),
                type="button",
                class_name="rag-dropdown-trigger",
            )
        ),
        rx.dropdown_menu.content(
            *items,
            side="bottom",
            align="start",
            side_offset=6,
            class_name="rag-dropdown-content",
        ),
    )


# ---------------------------------------------------------------------------
# Smart Color Picker (swatch-first, optional HEX / RGB / HSL manual entry)
# ---------------------------------------------------------------------------

PRESET_SWATCHES = [
    "#243e36", "#b8f2c2", "#162921", "#2d6a52",
    "#3b82f6", "#0ea5e9", "#6366f1", "#8b5cf6",
    "#14b8a6", "#17603d", "#815208", "#a12636",
    "#18181b", "#50665c", "#f4f3e8", "#ffffff",
]


def color_picker_field(
    *,
    label: str,
    field_name: str,
    value: rx.Var[str],
    on_pick,
    on_open_picker,
    color_format: rx.Var[str],
    on_format_change,
    manual_text: rx.Var[str],
    on_manual_change,
    on_manual_apply,
    format_preview: rx.Var[str],
) -> rx.Component:
    """Compact swatch button opening a popover with native picker, presets, and HEX/RGB/HSL input."""
    return rx.popover.root(
        rx.popover.trigger(
            rx.el.button(
                rx.hstack(
                    rx.box(
                        width="22px",
                        height="22px",
                        border_radius="6px",
                        background=value,
                        border="1px solid var(--qp-border-control)",
                        flex_shrink="0",
                    ),
                    rx.text(label, class_name="qp-type-body-sm", weight="medium", color="var(--qp-text)", truncate=True),
                    rx.spacer(),
                    rx.icon("chevron-down", size=13, color="var(--qp-text-muted)", flex_shrink="0"),
                    spacing="2",
                    align="center",
                    width="100%",
                    min_width="0",
                ),
                type="button",
                on_click=on_open_picker,
                style={
                    "width": "100%",
                    "min_width": "0",
                    "padding": "7px 10px",
                    "border_radius": "10px",
                    "border": "1.5px solid var(--qp-border-control)",
                    "background": "transparent",
                    "cursor": "pointer",
                    "display": "flex",
                    "align_items": "center",
                },
            )
        ),
        rx.popover.content(
            rx.vstack(
                rx.hstack(
                    rx.text(label, class_name="qp-type-body-sm", weight="medium", color="var(--qp-text)"),
                    rx.spacer(),
                    rx.badge(format_preview, size="1", variant="soft", color_scheme="gray", style={"fontFamily": "var(--qp-font-mono)"}),
                    width="100%",
                    align="center",
                ),
                rx.el.input(
                    type="color",
                    value=value,
                    on_change=on_pick,
                    style={
                        "width": "100%",
                        "height": "40px",
                        "padding": "0",
                        "border": "1px solid var(--qp-border-control)",
                        "border_radius": "8px",
                        "background": "transparent",
                        "cursor": "pointer",
                    },
                ),
                rx.grid(
                    *[
                        rx.el.button(
                            type="button",
                            aria_label=f"Use {sw}",
                            on_click=on_pick(sw),
                            style={
                                "width": "100%",
                                "aspect_ratio": "1 / 1",
                                "border_radius": "6px",
                                "background": sw,
                                "border": "1px solid var(--qp-border-control)",
                                "cursor": "pointer",
                                "padding": "0",
                            },
                        )
                        for sw in PRESET_SWATCHES
                    ],
                    columns="8",
                    spacing="1",
                    width="100%",
                ),
                rx.separator(),
                rx.vstack(
                    rx.hstack(
                        rx.text("Custom code", class_name="qp-type-label", color="var(--qp-text-secondary)"),
                        rx.spacer(),
                        rx.segmented_control.root(
                            rx.segmented_control.item("HEX", value="hex"),
                            rx.segmented_control.item("RGB", value="rgb"),
                            rx.segmented_control.item("HSL", value="hsl"),
                            value=color_format,
                            on_change=on_format_change,
                            size="1",
                        ),
                        width="100%",
                        align="center",
                    ),
                    rx.hstack(
                        styled_input(
                            value=manual_text,
                            on_change=on_manual_change,
                            placeholder="#243e36 · rgb(...) · hsl(...)",
                            extra_class="rag-code-mono",
                        ),
                        rx.button(
                            "Apply",
                            size="2",
                            color_scheme="jade",
                            on_click=on_manual_apply,
                            flex_shrink="0",
                        ),
                        spacing="2",
                        width="100%",
                    ),
                    spacing="2",
                    width="100%",
                ),
                spacing="3",
                width="100%",
            ),
            width="284px",
            max_width="92vw",
            side="bottom",
            align="start",
        ),
    )


# ---------------------------------------------------------------------------
# Pure Python VS Code Dark+ Syntax Highlighter (safe HTML-escaped spans)
# ---------------------------------------------------------------------------

_HTML_TOKEN_RE = re.compile(
    r"(<!--[\s\S]*?-->|</?[A-Za-z][A-Za-z0-9-]*|/?>|\"[^\"]*\"|'[^']*'|\b[a-zA-Z_:][a-zA-Z0-9_:-]*(?==))"
)
_JS_TOKEN_RE = re.compile(
    r"(//[^\n]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"
    r"|\b(?:import|from|export|function|return|const|let|var|if|new|null|true|false|useEffect)\b"
    r"|<\/?[A-Za-z][A-Za-z0-9]*|\/?>"
    r"|\b[a-zA-Z_$][a-zA-Z0-9_$]*(?=\s*\())"
)


def _span(cls: str, raw: str) -> str:
    return f'<span class="{cls}">{html.escape(raw)}</span>'


def highlight_code_vscode(code: str, lang: str) -> str:
    """Return safe, line-numbered VS Code Dark+ HTML for HTML / React / Next.js snippets."""
    lines = (code or "").splitlines() or [""]
    out_lines: list[str] = []
    for idx, line in enumerate(lines, start=1):
        parts: list[str] = []
        last = 0
        regex = _HTML_TOKEN_RE if lang == "html" else _JS_TOKEN_RE
        for m in regex.finditer(line):
            if m.start() > last:
                parts.append(html.escape(line[last:m.start()]))
            tok = m.group(0)
            if tok.startswith("<!--") or tok.startswith("//"):
                parts.append(_span("vs-cmt", tok))
            elif tok.startswith('"') or tok.startswith("'") or tok.startswith("`"):
                parts.append(_span("vs-str", tok))
            elif tok.startswith("<") or tok in {">", "/>"}:
                if tok.startswith("<") and len(tok) > 1:
                    prefix = "</" if tok.startswith("</") else "<"
                    name = tok[len(prefix):]
                    cls = "vs-type" if name[:1].isupper() else "vs-tag"
                    parts.append(_span("vs-punc", prefix) + _span(cls, name))
                else:
                    parts.append(_span("vs-punc", tok))
            elif tok in {"import", "from", "export", "function", "return", "const", "let", "var", "if", "new", "null", "true", "false"}:
                parts.append(_span("vs-kw", tok))
            elif tok == "useEffect":
                parts.append(_span("vs-fn", tok))
            elif lang == "html":
                parts.append(_span("vs-attr", tok))
            else:
                parts.append(_span("vs-fn", tok))
            last = m.end()
        if last < len(line):
            parts.append(html.escape(line[last:]))
        body = "".join(parts) or " "
        out_lines.append(
            f'<div class="rag-vscode-line"><span class="rag-vscode-ln">{idx}</span><span>{body}</span></div>'
        )
    return "".join(out_lines)
