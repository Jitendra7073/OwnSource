"""Strict, validated schema for embeddable widget appearance, layout, and behavior.

No arbitrary HTML, JavaScript, or unrestricted CSS is ever accepted. Every color,
font, URL, dimension, and text field is bounded and normalized on the backend.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

ALLOWED_FONTS: dict[str, str] = {
    "space_grotesk": '"Space Grotesk", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "system": 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "inter": '"Inter", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "plus_jakarta_sans": '"Plus Jakarta Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "dm_sans": '"DM Sans", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "roboto": '"Roboto", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
    "georgia": 'Georgia, "Times New Roman", serif',
    "mono": 'ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace',
}

FontKey = Literal["space_grotesk", "system", "inter", "plus_jakarta_sans", "dm_sans", "roboto", "georgia", "mono"]
LauncherIcon = Literal["turn", "message", "sparkles", "bot", "help", "book"]
PositionKey = Literal["bottom-right", "bottom-left"]
ThemeMode = Literal["light", "dark"]
PersistenceMode = Literal["local", "session", "memory"]


def _validate_hex(value: str, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"{field_name} must be a 6-digit hex color like #243e36")
    return cleaned.lower()


def _validate_safe_url(value: str, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) > 500:
        raise ValueError(f"{field_name} is too long (max 500 chars)")
    parts = urlsplit(cleaned)
    if parts.scheme != "https" or not parts.netloc:
        raise ValueError(f"{field_name} must be a valid https:// URL")
    if any(ch in cleaned for ch in ('"', "'", "<", ">", "`", "\n", "\r", ";")):
        raise ValueError(f"{field_name} contains disallowed characters")
    return cleaned


class AppearanceConfig(BaseModel):
    display_name: str = Field(default="Assistant", min_length=1, max_length=60)
    subtitle: str = Field(default="Ask anything about our docs", max_length=90)
    avatar_url: str = Field(default="", max_length=500)
    logo_url: str = Field(default="", max_length=500)
    launcher_icon: LauncherIcon = "turn"
    launcher_bg_color: str = "#243e36"
    launcher_icon_color: str = "#f4f3e8"
    primary_color: str = "#243e36"
    secondary_color: str = "#36584b"
    header_bg_color: str = "#243e36"
    header_text_color: str = "#f4f3e8"
    user_message_bg_color: str = "#e3f2e5"
    user_message_text_color: str = "#243e36"
    assistant_message_bg_color: str = "#e8eee7"
    assistant_message_text_color: str = "#243e36"
    chat_bg_color: str = "#f4f3e8"
    input_bg_color: str = "#ffffff"
    input_text_color: str = "#243e36"
    input_border_color: str = "#78897e"
    border_radius: int = Field(default=16, ge=0, le=28)
    font_family: FontKey = "space_grotesk"
    theme: ThemeMode = "light"
    welcome_message: str = Field(
        default="Hi! Ask me a question and I will answer using our knowledge base.",
        max_length=500,
    )
    input_placeholder: str = Field(default="Ask a question…", max_length=120)
    suggested_starters: list[str] = Field(default_factory=list, max_length=6)
    show_branding: bool = True
    branding_text: str = Field(default="Powered by Queriport", max_length=60)
    show_citations: bool = True
    show_images: bool = True
    show_message_actions: bool = True

    @field_validator(
        "launcher_bg_color",
        "launcher_icon_color",
        "primary_color",
        "secondary_color",
        "header_bg_color",
        "header_text_color",
        "user_message_bg_color",
        "user_message_text_color",
        "assistant_message_bg_color",
        "assistant_message_text_color",
        "chat_bg_color",
        "input_bg_color",
        "input_text_color",
        "input_border_color",
    )
    @classmethod
    def check_hex_colors(cls, v: str, info) -> str:
        return _validate_hex(v, info.field_name)

    @field_validator("avatar_url", "logo_url")
    @classmethod
    def check_urls(cls, v: str, info) -> str:
        return _validate_safe_url(v, info.field_name)

    @field_validator("display_name", "subtitle", "welcome_message", "input_placeholder", "branding_text")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return (v or "").strip()

    @field_validator("suggested_starters", mode="before")
    @classmethod
    def clean_starters(cls, items) -> list[str]:
        if items is None:
            return []
        if not isinstance(items, list):
            raise ValueError("suggested_starters must be a list of strings")
        cleaned: list[str] = []
        for raw in items:
            text = str(raw).strip()[:120]
            if text and text not in cleaned:
                cleaned.append(text)
        return cleaned[:6]

    @model_validator(mode="after")
    def non_empty_display_name(self):
        if not self.display_name:
            raise ValueError("display_name cannot be blank")
        return self


class LayoutConfig(BaseModel):
    position: PositionKey = "bottom-right"
    offset_x: int = Field(default=20, ge=0, le=200)
    offset_y: int = Field(default=20, ge=0, le=200)
    launcher_size: int = Field(default=58, ge=44, le=80)
    window_width: int = Field(default=390, ge=300, le=560)
    window_height: int = Field(default=600, ge=380, le=820)
    z_index: int = Field(default=2147483000, ge=100, le=2147483600)
    mobile_fullscreen: bool = True
    default_expanded: bool = False


class BehaviorConfig(BaseModel):
    default_open: bool = False
    auto_open_enabled: bool = False
    auto_open_delay_sec: int = Field(default=5, ge=1, le=120)
    show_welcome_message: bool = True
    persistence: PersistenceMode = "memory"
    show_launcher: bool = True
    enable_streaming: bool = True
    enable_sound: bool = False


class WidgetConfig(BaseModel):
    appearance: AppearanceConfig = Field(default_factory=AppearanceConfig)
    layout: LayoutConfig = Field(default_factory=LayoutConfig)
    behavior: BehaviorConfig = Field(default_factory=BehaviorConfig)


def default_widget_config_dict() -> dict:
    return WidgetConfig().model_dump()


def validate_widget_config(raw: dict | None) -> WidgetConfig:
    """Validate and backfill defaults for any partial or full config dict."""
    if not raw:
        return WidgetConfig()
    if not isinstance(raw, dict):
        raise ValueError("Widget configuration must be a JSON object")
    return WidgetConfig.model_validate(raw)


def to_public_widget_config(raw: dict | None) -> dict:
    """Return a clean, validated public-safe config dictionary."""
    cfg = validate_widget_config(raw)
    data = cfg.model_dump()
    # Attach safe resolved CSS font-family stack from the backend allowlist.
    data["appearance"]["font_stack"] = ALLOWED_FONTS.get(
        cfg.appearance.font_family, ALLOWED_FONTS["system"]
    )
    return data
