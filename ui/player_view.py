"""Geriye dönük uyumluluk sarmalayıcısı: asıl uygulama `ui.player` paketindedir."""

from __future__ import annotations

from ui.player import (
    LIVE_DELAY_THRESHOLD_SEC,
    PlayerView,
    _ControlsBarWidgets,
    _PlayerSettingsPopover,
    _SidebarChannelList,
    _SpeedHoldPill,
    _StreamTab,
    _Win32FullscreenState,
    _ensure_readable_name_color,
    _ordered_badge_entries,
    _ordered_badge_kinds,
    _render_chat_badge_pil,
    _resolve_sub_badge_url,
    _tokenize_chat_content,
)

__all__ = [
    "PlayerView",
    "LIVE_DELAY_THRESHOLD_SEC",
    "_Win32FullscreenState",
    "_PlayerSettingsPopover",
    "_SpeedHoldPill",
    "_StreamTab",
    "_ControlsBarWidgets",
    "_SidebarChannelList",
    "_tokenize_chat_content",
    "_render_chat_badge_pil",
    "_ensure_readable_name_color",
    "_resolve_sub_badge_url",
    "_ordered_badge_entries",
    "_ordered_badge_kinds",
]
