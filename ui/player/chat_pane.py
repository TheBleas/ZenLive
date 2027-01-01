"""Canlı ve VOD sohbet paneli, rozet/emoji/3. parti emote ayrıştırıcı ve akıllı kaydırma motoru."""

from __future__ import annotations

import inspect
import json
import logging
import re
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps, ImageTk

from assets.logo_assets import get_megaphone_icon, get_pin_icon, get_poll_icon, get_smiley_icon
from core.display import get_window_scaling_factor, scaled_tk_font_px
from core.i18n import t
from core.models import ChannelInfo, ChatEmoteItem, ChatMessage, ChatNotice, ChatPoll, VodInfo
from themes.theme_manager import ThemePalette
from ui.widgets import FONT_FAMILY, attach_tooltip, ellipsize

__all__ = [
    "_BADGE_LABELS",
    "_BADGE_ICON_ORDER",
    "_BADGE_ALIASES",
    "_BADGE_COLORS",
    "_KICK_EMOTE_RE",
    "_UNICODE_EMOJI_RE",
    "_render_chat_badge_pil",
    "_ordered_badge_entries",
    "_ordered_badge_kinds",
    "_resolve_sub_badge_url",
    "_emoji_to_twemoji_url",
    "_split_unicode_emojis",
    "_tokenize_chat_content",
    "_supports_kwarg",
    "_ensure_readable_name_color",
    "_ChatPaneMixin",
]

_log = logging.getLogger(__name__)

# Çevrilen etiketler i18n anahtarı taşır (chat.badge.*)
_BADGE_LABELS: dict[str, str] = {
    "broadcaster": "chat.badge.broadcaster",
    "moderator": "MOD",
    "lead_moderator": "MOD",
    "vip": "VIP",
    "og": "OG",
    "founder": "chat.badge.founder",
    "subscriber": "chat.badge.subscriber",
    "partner": "✓",
    "verified": "✓",
    "staff": "STAFF",
}

# Sohbet rozetleri: görüntülenme sırası (soldan sağa) ve ikon renkleri
_BADGE_ICON_ORDER: tuple[str, ...] = (
    "broadcaster",
    "moderator",
    "vip",
    "founder",
    "subscriber",
)
_BADGE_ALIASES: dict[str, str] = {"lead_moderator": "moderator"}
_BADGE_COLORS: dict[str, tuple[str, str]] = {
    "broadcaster": ("#EF4444", "#FFFFFF"),
    "moderator": ("#00C07F", "#FFFFFF"),
    "vip": ("#E8318F", "#FFFFFF"),
    "founder": ("#F5A623", "#1A1203"),
    "subscriber": ("#53FC18", "#051B02"),
}

_KICK_EMOTE_RE = re.compile(r"\[emote:(\d{1,12}):([^\]\[]{1,64})\]")
_UNICODE_EMOJI_RE = re.compile(
    r"(?:[\U0001F1E6-\U0001F1FF]{2}"
    r"|[0-9#*]\ufe0f?\u20e3"
    r"|(?:[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u2B50\u2B55\u203C\u2049\u3030\u303D\u3297\u3299]"
    r"(?:[\U0001F3FB-\U0001F3FF]|\ufe0f)*"
    r"(?:\u200d[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u2B50\u2B55](?:[\U0001F3FB-\U0001F3FF]|\ufe0f)*)*))"
)


def _hex_rgba(color: str) -> tuple[int, int, int, int]:
    raw = color.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), 255)


def _render_chat_badge_pil(kind: str, px: int, platform: str = "kick") -> Image.Image:
    """Sohbet rozeti ikonunu 4x süper örnekleme ile çizer (yuvarlatılmış kare + sembol)."""
    bg_hex, fg_hex = _BADGE_COLORS.get(kind, ("#52525B", "#FFFFFF"))
    if kind == "subscriber" and platform == "twitch":
        bg_hex, fg_hex = "#9146FF", "#FFFFFF"
    ss = max(16, px) * 4
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, ss - 1, ss - 1], radius=int(ss * 0.24), fill=_hex_rgba(bg_hex))
    fg = _hex_rgba(fg_hex)

    def P(x: float, y: float) -> tuple[float, float]:
        return (x * ss / 100.0, y * ss / 100.0)

    if kind == "subscriber":
        import math

        pts = []
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            r = 34 if i % 2 == 0 else 14
            pts.append(P(50 + r * math.cos(ang), 53 + r * math.sin(ang)))
        d.polygon(pts, fill=fg)
    elif kind == "founder":
        d.polygon(
            [P(18, 70), P(22, 32), P(37, 50), P(50, 26), P(63, 50), P(78, 32), P(82, 70)],
            fill=fg,
        )
        d.rounded_rectangle([P(18, 73), P(82, 80)], radius=int(ss * 0.02), fill=fg)
    elif kind == "moderator":
        w = max(3, int(ss * 0.10))
        d.line([P(28, 72), P(74, 26)], fill=fg, width=w)
        d.line([P(24, 54), P(46, 76)], fill=fg, width=w)
        d.ellipse([P(18, 74), P(30, 86)], fill=fg)
    elif kind == "vip":
        d.polygon([P(50, 20), P(80, 46), P(50, 82), P(20, 46)], fill=fg)
        d.polygon([P(50, 32), P(66, 46), P(50, 66), P(34, 46)], fill=_hex_rgba(bg_hex))
    elif kind == "broadcaster":
        d.rounded_rectangle([P(18, 32), P(62, 68)], radius=int(ss * 0.06), fill=fg)
        d.polygon([P(64, 44), P(84, 32), P(84, 68), P(64, 56)], fill=fg)
    return img.resize((px, px), Image.Resampling.LANCZOS)


def _ordered_badge_entries(badges: Sequence[str]) -> list[tuple[str, str]]:
    present: dict[str, str] = {}
    for b in badges:
        base_raw, _, ver = b.partition(":")
        base = base_raw.strip().lower()
        kind = _BADGE_ALIASES.get(base, base)
        if kind and kind not in present:
            present[kind] = ver.strip()
    return [(k, present[k]) for k in _BADGE_ICON_ORDER if k in present]


def _ordered_badge_kinds(badges: Sequence[str]) -> list[str]:
    return [k for k, _ in _ordered_badge_entries(badges)]


def _safe_ascii_int(raw: str) -> int | None:
    clean = (raw or "").strip()
    if not clean or not clean.isascii() or not clean.isdigit():
        return None
    try:
        return int(clean)
    except ValueError:
        return None


def _resolve_sub_badge_url(platform: str, version: str, sub_badges: Mapping[str, str]) -> str:
    if not sub_badges:
        return ""
    ver = (version or "").strip()
    ver_num = _safe_ascii_int(ver)
    if platform == "twitch":
        if ver and ver in sub_badges:
            return sub_badges[ver]
        if ver_num is not None:
            bucket = ver_num // 1000
            same_bucket: list[tuple[int, str]] = []
            for k, url in sub_badges.items():
                k_num = _safe_ascii_int(k)
                if k_num is not None and (k_num // 1000) == bucket:
                    same_bucket.append((k_num, url))
            if same_bucket:
                eligible = [pair for pair in same_bucket if pair[0] <= ver_num]
                return max(eligible, key=lambda pair: pair[0])[1] if eligible else min(same_bucket, key=lambda pair: pair[0])[1]
        if "0" in sub_badges:
            return sub_badges["0"]
        numeric = [(k_num, url) for k, url in sub_badges.items() if (k_num := _safe_ascii_int(k)) is not None]
        if numeric:
            return min(numeric, key=lambda pair: pair[0])[1]
        return next(iter(sub_badges.values()), "")

    target = ver_num if ver_num is not None else 1
    numeric = [(k_num, url) for k, url in sub_badges.items() if (k_num := _safe_ascii_int(k)) is not None]
    if not numeric:
        return next(iter(sub_badges.values()), "")
    eligible = [pair for pair in numeric if pair[0] <= target]
    if eligible:
        return max(eligible, key=lambda pair: pair[0])[1]
    return min(numeric, key=lambda pair: pair[0])[1]


def _emoji_to_twemoji_url(cluster: str) -> str:
    has_zwj = "\u200d" in cluster
    codes: list[str] = []
    for ch in cluster:
        cp = ord(ch)
        if cp == 0xFE0F and not has_zwj:
            continue
        codes.append(f"{cp:x}")
    if not codes:
        codes = [f"{ord(ch):x}" for ch in cluster]
    return f"https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets/72x72/{'-'.join(codes)}.png"


def _split_unicode_emojis(text: str) -> list[tuple[str, str, str]]:
    if not text:
        return []
    tokens: list[tuple[str, str, str]] = []
    pos = 0
    for m in _UNICODE_EMOJI_RE.finditer(text):
        if m.start() > pos:
            tokens.append(("text", text[pos : m.start()], ""))
        cluster = m.group(0)
        tokens.append(("emote", _emoji_to_twemoji_url(cluster), cluster))
        pos = m.end()
    if pos < len(text):
        tokens.append(("text", text[pos:], ""))
    return tokens


def _tokenize_chat_content(
    platform: str,
    content: str,
    emotes: Sequence[dict[str, Any]],
    is_light: bool,
    third_party_emotes: Mapping[str, str] | None = None,
) -> list[tuple[str, str, str]]:
    """Sohbet mesajını metin ve emote/emoji görsel parçalarına ayırır (Twitch indekslerini korur)."""
    raw = (content or "").replace("\r", " ").replace("\n", " ")
    if not raw.strip():
        return []

    plat = (platform or "").strip().lower()
    raw_tokens: list[tuple[str, str, str]] = []

    if plat == "kick":
        pos = 0
        for m in _KICK_EMOTE_RE.finditer(raw):
            if m.start() > pos:
                raw_tokens.append(("text", raw[pos : m.start()], ""))
            eid, ename = m.group(1), m.group(2)
            raw_tokens.append(
                ("emote", f"https://files.kick.com/emotes/{eid}/fullsize", f":{ename}:")
            )
            pos = m.end()
        if pos < len(raw):
            raw_tokens.append(("text", raw[pos:], ""))
    elif plat == "twitch" and emotes:
        spans: list[tuple[int, int, str]] = []
        for entry in emotes:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("id") or "").strip()
            if not eid:
                continue
            for span in entry.get("positions") or ():
                if not isinstance(span, str) or "-" not in span:
                    continue
                s_str, _, e_str = span.partition("-")
                try:
                    s_idx = int(s_str)
                    e_idx = int(e_str)
                except ValueError:
                    continue
                if 0 <= s_idx <= e_idx < len(raw):
                    spans.append((s_idx, e_idx, eid))
        spans.sort(key=lambda item: (item[0], item[1]))
        variant = "light" if is_light else "dark"
        pos = 0
        for s_idx, e_idx, eid in spans:
            if s_idx < pos:
                continue
            if s_idx > pos:
                raw_tokens.append(("text", raw[pos:s_idx], ""))
            fallback_word = raw[s_idx : e_idx + 1]
            url = f"https://static-cdn.jtvnw.net/emoticons/v2/{eid}/default/{variant}/2.0"
            raw_tokens.append(("emote", url, fallback_word))
            pos = e_idx + 1
        if pos < len(raw):
            raw_tokens.append(("text", raw[pos:], ""))
    else:
        raw_tokens.append(("text", raw, ""))

    if third_party_emotes:
        expanded: list[tuple[str, str, str]] = []
        for kind, val, fb in raw_tokens:
            if kind != "text":
                expanded.append((kind, val, fb))
                continue
            for part in re.split(r"(\s+)", val):
                if not part:
                    continue
                if not part.isspace():
                    url = third_party_emotes.get(part)
                    if url:
                        expanded.append(("emote", url, part))
                        continue
                expanded.append(("text", part, ""))
        raw_tokens = expanded

    final_tokens: list[tuple[str, str, str]] = []
    for kind, val, fb in raw_tokens:
        if kind == "text":
            final_tokens.extend(_split_unicode_emojis(val))
        else:
            final_tokens.append((kind, val, fb))

    # Baş/son boşlukları temizle (emote parçalarına dokunmadan)
    while final_tokens and final_tokens[0][0] == "text":
        stripped = final_tokens[0][1].lstrip()
        if stripped:
            final_tokens[0] = ("text", stripped, "")
            break
        final_tokens.pop(0)
    while final_tokens and final_tokens[-1][0] == "text":
        stripped = final_tokens[-1][1].rstrip()
        if stripped:
            final_tokens[-1] = ("text", stripped, "")
            break
        final_tokens.pop()

    return final_tokens


def _supports_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.kind == inspect.Parameter.VAR_KEYWORD or p.name == name:
            return True
    return False


def _ensure_readable_name_color(hex_color: str, is_light_bg: bool) -> str:
    """Sohbet kullanıcı adı rengini açık veya koyu arka planda okunaklı tutar."""
    raw = (hex_color or "").strip().lstrip("#")
    if len(raw) != 6:
        return "#6D28D9" if is_light_bg else "#A78BFA"
    try:
        r = int(raw[0:2], 16)
        g = int(raw[2:4], 16)
        b = int(raw[4:6], 16)
    except ValueError:
        return "#6D28D9" if is_light_bg else "#A78BFA"

    lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
    if is_light_bg and lum > 0.62:
        r = int(r * 0.55)
        g = int(g * 0.55)
        b = int(b * 0.55)
    elif not is_light_bg and lum < 0.24:
        r = min(255, int(r + (255 - r) * 0.52))
        g = min(255, int(g + (255 - g) * 0.52))
        b = min(255, int(b + (255 - b) * 0.52))
    return f"#{r:02X}{g:02X}{b:02X}"


_URL_RE = re.compile(r"https?://[^\s<>()]+")


def _blend_hex(c1: str, c2: str, t: float) -> str:
    """İki #RRGGBB rengini [0..1] oranında doğrusal olarak karıştırır."""
    a = (c1 or "#000000").strip().lstrip("#")
    b = (c2 or "#FFFFFF").strip().lstrip("#")
    if len(a) != 6 or len(b) != 6:
        return c1
    try:
        r1, g1, b1 = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        r2, g2, b2 = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
    except ValueError:
        return c1
    u = max(0.0, min(1.0, float(t)))
    r = int(round(r1 + (r2 - r1) * u))
    g = int(round(g1 + (g2 - g1) * u))
    bl = int(round(b1 + (b2 - b1) * u))
    return f"#{r:02X}{g:02X}{bl:02X}"


def _overlay_card_colors(palette: ThemePalette) -> dict[str, str]:
    """Aktif temaya uyumlu yüzen sohbet kartı ve anket çubuğu renk belirteçlerini döner."""
    if palette.id == "oled_black":
        return {
            "card_bg": "#08090B",
            "card_border": "#26282E",
            "tile_bg": "#121317",
            "tile_hover": "#1E2026",
            "track_bg": "#121317",
            "track_border": "#26282E",
            "bar_fill": "#23262E",
            "bar_fill_lead": "#363C4A",
            "lead_border": "#566074",
        }
    ink = palette.text_primary
    if palette.is_light:
        track = _blend_hex(palette.surface, ink, 0.045)
        return {
            "card_bg": palette.surface,
            "card_border": _blend_hex(palette.border, ink, 0.10),
            "tile_bg": track,
            "tile_hover": _blend_hex(palette.surface, ink, 0.09),
            "track_bg": track,
            "track_border": palette.border,
            "bar_fill": _blend_hex(palette.surface, palette.accent, 0.13),
            "bar_fill_lead": _blend_hex(palette.surface, palette.accent, 0.24),
            "lead_border": _blend_hex(palette.border, palette.accent, 0.40),
        }
    track = _blend_hex(palette.chat_bg, ink, 0.08)
    return {
        "card_bg": _blend_hex(palette.chat_bg, ink, 0.035),
        "card_border": _blend_hex(palette.chat_bg, ink, 0.16),
        "tile_bg": track,
        "tile_hover": _blend_hex(palette.chat_bg, ink, 0.13),
        "track_bg": track,
        "track_border": _blend_hex(palette.chat_bg, ink, 0.16),
        "bar_fill": _blend_hex(track, palette.accent, 0.16),
        "bar_fill_lead": _blend_hex(track, palette.accent, 0.30),
        "lead_border": _blend_hex(palette.border, palette.accent, 0.45),
    }


def _canvas_rounded_rect(
    canvas: tk.Canvas,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    radius: float,
    *,
    fill: str,
    outline: str = "",
    width: int = 1,
) -> int:
    """tk.Canvas üzerinde yumuşak yuvarlatılmış dikdörtgen çizer."""
    r = min(radius, max(1.0, (x1 - x0) * 0.5), max(1.0, (y1 - y0) * 0.5))
    pts = (
        x0 + r, y0,
        x0 + r, y0,
        x1 - r, y0,
        x1 - r, y0,
        x1, y0,
        x1, y0 + r,
        x1, y0 + r,
        x1, y1 - r,
        x1, y1 - r,
        x1, y1,
        x1 - r, y1,
        x1 - r, y1,
        x0 + r, y1,
        x0 + r, y1,
        x0, y1,
        x0, y1 - r,
        x0, y1 - r,
        x0, y0 + r,
        x0, y0 + r,
        x0, y0,
    )
    return canvas.create_polygon(
        pts,
        smooth=True,
        splinesteps=12,
        fill=fill,
        outline=outline,
        width=width if outline else 0,
    )


class _ChatPaneMixin:
    """PlayerView sağ canlı sohbet ve VOD tekrar paneli metotları."""

    MAX_EMOTES_PER_MESSAGE: int = 30
    EMOTE_BATCH_INTERVAL_MS: int = 75
    MAX_CHAT_ANNOUNCEMENTS: int = 2
    RECENT_EMOTES_STRIP_MAX: int = 9
    RECENT_EMOTES_STORE_MAX: int = 24

    def _ensure_chat_overlay_state(self) -> None:
        if not hasattr(self, "_chat_target_key"):
            self._chat_target_key: tuple[str, str] = ("", "")
        if not hasattr(self, "_chat_target_channel"):
            self._chat_target_channel: ChannelInfo | None = None
        if not hasattr(self, "_active_poll"):
            self._active_poll: ChatPoll | None = None
        if not hasattr(self, "_active_pinned"):
            self._active_pinned: ChatNotice | None = None
        if not hasattr(self, "_active_announcements"):
            self._active_announcements: list[ChatNotice] = []
        if not hasattr(self, "_dismissed_poll_ids"):
            self._dismissed_poll_ids: set[str] = set()
        if not hasattr(self, "_dismissed_pinned_ids"):
            self._dismissed_pinned_ids: set[str] = set()
        if not hasattr(self, "_dismissed_announcement_ids"):
            self._dismissed_announcement_ids: set[str] = set()
        if not hasattr(self, "_poll_tick_after_id"):
            self._poll_tick_after_id: str | None = None
        if not hasattr(self, "_chat_overlay_widgets"):
            self._chat_overlay_widgets: list[Any] = []
        if not hasattr(self, "_poll_time_lbl"):
            self._poll_time_lbl: ctk.CTkLabel | None = None
        if not hasattr(self, "_poll_badge_lbl"):
            self._poll_badge_lbl: ctk.CTkLabel | None = None
        if not hasattr(self, "_overlay_badge_imgs"):
            self._overlay_badge_imgs: dict[tuple[str, int, str], ctk.CTkImage] = {}
        if not hasattr(self, "_chat_sending"):
            self._chat_sending: bool = False
        if not hasattr(self, "_composer_feedback_after_id"):
            self._composer_feedback_after_id: str | None = None
        if not hasattr(self, "_channel_native_emotes"):
            self._channel_native_emotes: dict[str, list[ChatEmoteItem]] = {
                "channel": [],
                "global": [],
                "emojis": [],
            }
        if not hasattr(self, "_channel_native_emotes_seq"):
            self._channel_native_emotes_seq: int = 0
        if not hasattr(self, "_channel_native_emotes_loading"):
            self._channel_native_emotes_loading: bool = False
        if not hasattr(self, "_recent_emotes"):
            self._recent_emotes: list[ChatEmoteItem] = []
        if not hasattr(self, "_recent_emotes_platform"):
            self._recent_emotes_platform: str = ""
        if not hasattr(self, "_emote_picker_open"):
            self._emote_picker_open: bool = False
        if not hasattr(self, "_emote_picker_gen"):
            self._emote_picker_gen: int = 0
        if not hasattr(self, "_emote_picker_search_after_id"):
            self._emote_picker_search_after_id: str | None = None
        if not hasattr(self, "_emote_strip_gen"):
            self._emote_strip_gen: int = 0
        if not hasattr(self, "_emote_strip_widgets"):
            self._emote_strip_widgets: list[Any] = []
        if not hasattr(self, "_emote_strip_ctk_refs"):
            self._emote_strip_ctk_refs: list[Any] = []
        if not hasattr(self, "_emote_picker_photo_refs"):
            self._emote_picker_photo_refs: list[Any] = []
        if not hasattr(self, "_emote_picker_tab"):
            self._emote_picker_tab: str = "all"
        if not hasattr(self, "_emote_tab_buttons"):
            self._emote_tab_buttons: dict[str, ctk.CTkButton] = {}
        if not hasattr(self, "_chat_input_idle_hidden"):
            self._chat_input_idle_hidden: bool = False
        if not hasattr(self, "_chat_cards_idle_hidden"):
            self._chat_cards_idle_hidden: bool = False
        if not hasattr(self, "_chat_cards_hold_until"):
            self._chat_cards_hold_until: float = 0.0

    def _ensure_chat_tag_tracking(self) -> None:
        if not hasattr(self, "_loaded_emote_batch"):
            self._loaded_emote_batch = {}
        if not hasattr(self, "_emote_batch_after_id"):
            self._emote_batch_after_id = None
        if not hasattr(self, "_chat_line_usr_tags"):
            self._chat_line_usr_tags = deque()
        if not hasattr(self, "_chat_usr_tag_counts"):
            self._chat_usr_tag_counts = {}

    def _cancel_emote_batch_timer(self) -> None:
        self._ensure_chat_tag_tracking()
        if self._emote_batch_after_id:
            try:
                self.after_cancel(self._emote_batch_after_id)
            except Exception:
                pass
            self._emote_batch_after_id = None
        self._loaded_emote_batch.clear()

    def _delete_all_dynamic_chat_tags(self) -> None:
        self._cancel_emote_batch_timer()
        try:
            for tname in list(self.chat_text.tag_names()):
                if tname.startswith(("mid_", "em_", "sb_", "usr_", "col_")):
                    try:
                        self.chat_text.tag_delete(tname)
                    except Exception:
                        pass
        except Exception:
            pass
        self._chat_raw_colors.clear()
        self._chat_line_tags.clear()
        self._chat_line_usr_tags.clear()
        self._chat_usr_tag_counts.clear()
        self._pending_emotes.clear()
        self._pending_sub_badge_slots.clear()
        self._chat_msg_authors.clear()

    def _build_right_chat(self) -> None:
        self._ensure_chat_overlay_state()
        self.chat_panel = ctk.CTkFrame(self, width=340, corner_radius=0, border_width=0)
        self.chat_panel.grid(row=1, column=2, sticky="nsew")
        self.chat_panel.grid_propagate(False)
        self.chat_panel.grid_rowconfigure(0, weight=0)
        self.chat_panel.grid_rowconfigure(1, weight=0)
        self.chat_panel.grid_rowconfigure(2, weight=1)
        self.chat_panel.grid_rowconfigure(3, weight=0)
        self.chat_panel.grid_columnconfigure(0, weight=1)

        self.chat_left_border = ctk.CTkFrame(self.chat_panel, width=1, corner_radius=0)
        self.chat_left_border.place(relx=0.0, rely=0.0, relheight=1.0, anchor="nw")

        # Çevrimdışı VOD görünümünde hangi kanalın sohbeti aktığını gösteren ince başlık
        self.chat_channel_hdr = ctk.CTkFrame(self.chat_panel, height=36, corner_radius=0, border_width=0)
        self.chat_channel_hdr.grid_propagate(False)
        self.chat_channel_hdr.grid_columnconfigure(0, weight=1)

        self.chat_hdr_title_lbl = ctk.CTkLabel(
            self.chat_channel_hdr,
            text="",
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.chat_hdr_title_lbl.grid(row=0, column=0, padx=12, pady=6, sticky="ew")

        self.chat_hdr_border = ctk.CTkFrame(self.chat_channel_hdr, height=1, corner_radius=0)
        self.chat_hdr_border.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw")

        # Kapatılabilir anket / sabitlenmiş mesaj / duyuru kartları yığını
        self.chat_overlay_stack = ctk.CTkFrame(self.chat_panel, corner_radius=0, border_width=0)
        self.chat_overlay_stack.grid_columnconfigure(0, weight=1)

        # Sohbet metin alanı (ham tk.Text; kaydırma çubuğu gizli, fare tekerleği etkin)
        self.chat_body = ctk.CTkFrame(self.chat_panel, corner_radius=0)
        self.chat_body.grid(row=2, column=0, sticky="nsew", padx=(1, 0))
        self.chat_body.grid_rowconfigure(0, weight=1)
        self.chat_body.grid_columnconfigure(0, weight=1)
        self.chat_left_border.lift()

        self.chat_text = tk.Text(
            self.chat_body,
            state="disabled",
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=12,
            pady=8,
            spacing1=2,
            spacing3=4,
            cursor="arrow",
            font=(FONT_FAMILY, scaled_tk_font_px(self, max(11, self._chat_font_size + 2), min_px=11)),
        )
        self.chat_text.grid(row=0, column=0, sticky="nsew")
        self.chat_text.configure(yscrollcommand=self._on_chat_yscroll)
        self.chat_text.bind("<MouseWheel>", self._on_chat_mousewheel, add="+")
        self.chat_text.bind(
            "<Button-1>",
            lambda _e: self._close_emote_picker() if getattr(self, "_emote_picker_open", False) else None,
            add="+",
        )

        # Akıllı kaydırma durakladığında beliren "Yeni mesajlar" hapı
        self.new_msgs_btn = ctk.CTkButton(
            self.chat_body,
            text=f"↓ {t('chat.jump_bottom')}",
            height=32,
            width=142,
            corner_radius=16,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._resume_chat_autoscroll,
        )

        # Sohbet altına yerleştirilen tema uyumlu mesaj yazma alanı ve son emojiler şeridi
        self.chat_input_bar = ctk.CTkFrame(self.chat_panel, corner_radius=0, border_width=0)
        self.chat_input_bar.grid_columnconfigure(0, weight=1)

        self.chat_input_border = ctk.CTkFrame(self.chat_input_bar, height=1, corner_radius=0)
        self.chat_input_border.pack(fill="x")

        self.chat_input_feedback_lbl = ctk.CTkLabel(
            self.chat_input_bar,
            text="",
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        )

        self.chat_recent_emotes_row = ctk.CTkFrame(
            self.chat_input_bar,
            height=34,
            corner_radius=0,
            fg_color="transparent",
        )
        self.chat_recent_emotes_row.pack_propagate(False)

        self.chat_composer_wrap = ctk.CTkFrame(
            self.chat_input_bar,
            corner_radius=12,
            border_width=1,
            height=42,
        )
        self.chat_composer_wrap.pack_propagate(False)

        self.chat_input_entry = ctk.CTkEntry(
            self.chat_composer_wrap,
            height=32,
            border_width=0,
            fg_color="transparent",
            placeholder_text=t("chat.input_placeholder"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.chat_input_entry.pack(side="left", fill="both", expand=True, padx=(12, 4), pady=4)
        self.chat_input_entry.bind("<Return>", lambda _e: self._submit_chat_input())
        self.chat_input_entry.bind(
            "<Escape>",
            lambda _e: self._close_emote_picker()
            if getattr(self, "_emote_picker_open", False)
            else self.focus_set(),
        )
        self.chat_input_entry.bind("<KeyPress>", self._note_user_activity, add="+")

        self.chat_emote_btn = ctk.CTkButton(
            self.chat_composer_wrap,
            text="",
            width=30,
            height=30,
            corner_radius=8,
            border_width=0,
            fg_color="transparent",
            command=self._toggle_emote_picker,
        )
        self.chat_emote_btn.pack(side="right", padx=(0, 6), pady=5)
        try:
            attach_tooltip(self.chat_emote_btn, lambda: t("chat.emotes_tooltip"), self.theme_manager)
        except Exception:
            pass

        self.chat_session_prompt = ctk.CTkFrame(self.chat_input_bar, fg_color="transparent")
        self.chat_session_prompt_lbl = ctk.CTkLabel(
            self.chat_session_prompt,
            text=t("chat.input_need_session"),
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        )
        self.chat_session_prompt_lbl.pack(side="left", fill="x", expand=True, padx=(2, 6))

        self.chat_session_settings_btn = ctk.CTkButton(
            self.chat_session_prompt,
            text=t("chat.input_open_settings"),
            height=26,
            width=72,
            corner_radius=7,
            border_width=1,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: self.app.show_settings("general"),
        )
        self.chat_session_settings_btn.pack(side="right")

        # Yüzen kanal emojileri seçici açılır penceresi
        self.chat_emote_picker = ctk.CTkFrame(
            self.chat_panel,
            height=360,
            corner_radius=14,
            border_width=1,
        )
        self.chat_emote_picker.pack_propagate(False)

        self.chat_emote_picker_hdr = ctk.CTkFrame(self.chat_emote_picker, fg_color="transparent")
        self.chat_emote_picker_hdr.pack(fill="x", padx=10, pady=(10, 6))
        self.chat_emote_picker_hdr.grid_columnconfigure(0, weight=1)

        self.chat_emote_search_entry = ctk.CTkEntry(
            self.chat_emote_picker_hdr,
            height=30,
            corner_radius=8,
            border_width=1,
            placeholder_text=t("chat.emotes_search"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.chat_emote_search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.chat_emote_search_entry.bind("<KeyRelease>", lambda _e: self._schedule_emote_picker_render())
        self.chat_emote_search_entry.bind("<Escape>", lambda _e: self._close_emote_picker())
        self.chat_emote_search_entry.bind("<KeyPress>", self._note_user_activity, add="+")

        self.chat_emote_close_btn = ctk.CTkButton(
            self.chat_emote_picker_hdr,
            text="✕",
            width=28,
            height=28,
            corner_radius=8,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._close_emote_picker,
        )
        self.chat_emote_close_btn.grid(row=0, column=1, sticky="e")

        self.chat_emote_tabs_row = ctk.CTkFrame(self.chat_emote_picker, fg_color="transparent")
        self.chat_emote_tabs_row.pack(fill="x", padx=10, pady=(0, 6))
        self._emote_tab_buttons = {}
        for col_i, (tab_id, lbl_txt) in enumerate(self._emote_tab_specs()):
            self.chat_emote_tabs_row.grid_columnconfigure(col_i, weight=1, uniform="etab")
            t_btn = ctk.CTkButton(
                self.chat_emote_tabs_row,
                text=lbl_txt,
                height=24,
                corner_radius=7,
                border_width=0,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda tid=tab_id: self._select_emote_picker_tab(tid),
            )
            t_btn.grid(row=0, column=col_i, padx=(0 if col_i == 0 else 3, 0), sticky="ew")
            self._emote_tab_buttons[tab_id] = t_btn

        self.chat_emote_scroll = ctk.CTkScrollableFrame(
            self.chat_emote_picker,
            corner_radius=0,
            fg_color="transparent",
        )
        self.chat_emote_scroll.pack(fill="both", expand=True, padx=4, pady=(0, 8))

        self.chat_left_border.lift()
        self._configure_chat_tags(self.theme_manager.current)
        self._apply_chat_composer_theme(self.theme_manager.current)

    def _connect_chat_for(self, channel: ChannelInfo, vod: VodInfo | None) -> None:
        self._ensure_chat_overlay_state()
        self._stop_chat()
        self._clear_chat_display()

        self._chat_target_key = (channel.key, vod.vod_id if vod is not None else "")
        self._chat_target_channel = channel
        self._update_chat_channel_header()
        self._recent_emotes = self._load_recent_emotes(channel.platform)
        self._recent_emotes_platform = channel.platform.strip().lower()

        provider = self.app.registry.get(channel.platform)
        if provider is None or not provider.platform_meta.supports_chat:
            self._set_chat_status(t("chat.unsupported"))
            return

        user = self.app.current_user
        linked = (
            self.app.linked_accounts.get(channel.platform.strip().lower())
            or (self.app.db.get_linked_account(user.id, channel.platform) if user is not None else None)
        )

        self._channel_third_party_emotes = {}
        self._third_party_emotes_seq += 1
        emote_seq = self._third_party_emotes_seq
        if channel.channel_slug:
            def _fetch_third_party_emotes_bg() -> None:
                try:
                    pid = provider.resolve_emote_channel_id(channel)
                    emap = self._emote_manager.get_channel_emotes(
                        channel.platform,
                        channel.channel_slug,
                        pid,
                    )
                except Exception as exc:
                    _log.debug("3. parti emote haritası alınamadı (%s): %s", channel.channel_slug, exc)
                    emap = {}
                self.app.call_ui(lambda m=emap: self._on_third_party_emotes_loaded(emote_seq, m))

            self.app.run_bg(_fetch_third_party_emotes_bg, name=f"Zen3pEmotes-{channel.channel_slug}")

        self._channel_native_emotes = {"channel": [], "global": [], "emojis": []}
        self._channel_native_emotes_loading = False
        if vod is None:
            self._fetch_channel_native_emotes_async(channel)

        kwargs: dict[str, Any] = {
            "channel": channel,
            "on_message": self._on_chat_message_bg,
            "on_status": lambda st: self.app.call_ui(lambda s=st: self._set_chat_status(s)),
        }
        if _supports_kwarg(provider.connect_chat, "on_delete"):
            kwargs["on_delete"] = lambda tid: self.app.call_ui(lambda t=tid: self._handle_chat_delete(t))
        if vod is None and _supports_kwarg(provider.connect_chat, "on_event"):
            kwargs["on_event"] = lambda ev: self.app.call_ui(lambda e=ev: self._handle_chat_event(e))
        if vod is not None and _supports_kwarg(provider.connect_chat, "vod_info"):
            kwargs["vod_info"] = vod
        if linked is not None and _supports_kwarg(provider.connect_chat, "linked_account"):
            kwargs["linked_account"] = linked
        if (
            vod is None
            and self._is_chat_input_enabled()
            and channel.platform.strip().lower() == "twitch"
            and _supports_kwarg(provider.connect_chat, "session_token")
        ):
            sess_tok = self._get_session_token_for_platform("twitch")
            if sess_tok:
                kwargs["session_token"] = sess_tok

        self._channel_sub_badges = {}
        self._channel_badges_loaded = False
        self._channel_badges_seq += 1
        badge_seq = self._channel_badges_seq
        badge_getter = getattr(provider, "get_channel_subscriber_badges", None)
        if callable(badge_getter) and channel.channel_slug:
            def _fetch_badges_bg() -> None:
                try:
                    bmap = badge_getter(channel.channel_slug, linked_account=linked) or {}
                except Exception as exc:
                    _log.debug("Abone rozetleri alınamadı (%s): %s", channel.channel_slug, exc)
                    bmap = {}
                self.app.call_ui(lambda m=bmap: self._on_channel_sub_badges_loaded(badge_seq, m))

            self.app.run_bg(_fetch_badges_bg, name=f"ZenBadges-{channel.channel_slug}")
        else:
            self._channel_badges_loaded = True

        self._set_chat_status(t("chat.connecting"))
        try:
            self._chat_handle = provider.connect_chat(**kwargs)
        except Exception as exc:
            _log.warning("Sohbet bağlantısı kurulamadı (%s): %s", channel.channel_slug, exc)
            self._set_chat_status(t("chat.error", error=str(exc)[:40]))
        self._sync_chat_composer_visibility()

    def _on_third_party_emotes_loaded(self, seq: int, emote_map: dict[str, str]) -> None:
        self._ensure_chat_overlay_state()
        if seq != self._third_party_emotes_seq or not self.winfo_exists():
            return
        self._channel_third_party_emotes = dict(emote_map or {})
        self._render_recent_emotes_strip()
        if self._emote_picker_open:
            self._render_emote_picker_contents()

    def _on_channel_native_emotes_loaded(
        self,
        seq: int,
        emote_sets: dict[str, list[ChatEmoteItem]] | None,
    ) -> None:
        self._ensure_chat_overlay_state()
        if seq != self._channel_native_emotes_seq or not self.winfo_exists():
            return
        raw = emote_sets if isinstance(emote_sets, dict) else {}
        self._channel_native_emotes = {
            "channel": list(raw.get("channel") or ()),
            "global": list(raw.get("global") or ()),
            "emojis": list(raw.get("emojis") or ()),
        }
        self._channel_native_emotes_loading = False
        self._render_recent_emotes_strip()
        if self._emote_picker_open:
            self._render_emote_picker_contents()

    def _stop_chat(self) -> None:
        self._ensure_chat_overlay_state()
        if self._poll_tick_after_id:
            try:
                self.after_cancel(self._poll_tick_after_id)
            except Exception:
                pass
            self._poll_tick_after_id = None
        if self._composer_feedback_after_id:
            try:
                self.after_cancel(self._composer_feedback_after_id)
            except Exception:
                pass
            self._composer_feedback_after_id = None
        if self._emote_picker_search_after_id:
            try:
                self.after_cancel(self._emote_picker_search_after_id)
            except Exception:
                pass
            self._emote_picker_search_after_id = None
        if self._chat_delay_after_id:
            try:
                self.after_cancel(self._chat_delay_after_id)
            except Exception as exc:
                _log.debug("Sohbet gecikme zamanlayıcısı iptal hatası: %s", exc)
            self._chat_delay_after_id = None
        self._close_emote_picker()
        self._cancel_emote_batch_timer()
        if self._chat_handle is not None:
            try:
                self._chat_handle.stop()
            except Exception as exc:
                _log.debug("Sohbet tanıtıcısı durdurma hatası: %s", exc)
            self._chat_handle = None
        self._chat_target_key = ("", "")
        self._chat_target_channel = None
        with self._chat_queue_lock:
            self._chat_queue.clear()
            self._chat_flush_scheduled = False
        if self.winfo_exists():
            self._set_chat_status(t("chat.ready"))
            self._set_composer_feedback("")
            self._sync_chat_composer_visibility()

    def _set_chat_status(self, status_text: str) -> None:
        clean = (status_text or "").strip() or t("chat.ready")
        self._chat_status_text = clean

    def _get_effective_chat_delay(self) -> float:
        if self._is_vod_playing or getattr(self, "_vod_panel_open", False):
            return 0.0
        prefs = self.app.current_prefs
        if prefs is None:
            return 0.0
        fallback = max(0.0, min(60.0, float(prefs.chat_delay or 0.0)))
        if not prefs.chat_delay_auto:
            return fallback
        if self.player is not None:
            st = self.player.get_state()
            if st.seekable_range and st.position is not None:
                behind = float(st.seekable_range[1]) - float(st.position)
                return max(0.0, min(60.0, behind))
        return fallback

    def _on_chat_message_bg(self, msg: ChatMessage) -> None:
        rx_ts = time.monotonic()
        with self._chat_queue_lock:
            self._chat_queue.append((rx_ts, msg))
            if len(self._chat_queue) > 600:
                self._chat_queue.popleft()
            if self._chat_flush_scheduled:
                return
            self._chat_flush_scheduled = True
        self.app.call_ui(self._flush_chat_messages_ui)

    def _on_channel_sub_badges_loaded(self, seq: int, badges_map: dict[str, str]) -> None:
        if seq != self._channel_badges_seq or not self.winfo_exists():
            return
        self._channel_sub_badges = dict(badges_map or {})
        self._channel_badges_loaded = True

        urls_to_fetch: list[str] = []
        pending_slots = list(self._pending_sub_badge_slots)
        self._pending_sub_badge_slots.clear()
        if pending_slots:
            was_at_bottom = self._chat_auto_scroll
            self.chat_text.configure(state="normal")
            try:
                for pending_tag, plat, ver, bpx in pending_slots:
                    sub_url = _resolve_sub_badge_url(plat, ver, self._channel_sub_badges)
                    if not sub_url:
                        try:
                            self.chat_text.tag_delete(pending_tag)
                        except Exception:
                            pass
                        continue
                    photo, is_final = self._media.get_emote_photo_sync(sub_url, bpx)
                    if photo is not None:
                        self._remember_chat_photo((sub_url, bpx), photo)
                        ranges = self.chat_text.tag_ranges(pending_tag)
                        for idx in range(len(ranges) - 2, -1, -2):
                            self.chat_text.delete(ranges[idx], ranges[idx + 1])
                            self.chat_text.image_create(ranges[idx], image=photo, align="center", padx=1)
                        try:
                            self.chat_text.tag_delete(pending_tag)
                        except Exception:
                            pass
                    elif not is_final:
                        if sub_url not in self._pending_emotes:
                            self._pending_emotes[sub_url] = []
                            urls_to_fetch.append(sub_url)
                        self._pending_emotes[sub_url].append((pending_tag, bpx, (), 1))
            except Exception as exc:
                _log.debug("Bekleyen abone rozeti güncelleme hatası: %s", exc)
            finally:
                self.chat_text.configure(state="disabled")
            if was_at_bottom:
                self.chat_text.see("end")

        seen_prefetch: set[str] = set(urls_to_fetch)
        for u in self._channel_sub_badges.values():
            if u and u not in seen_prefetch and not self._media.get_cached_pil(u):
                seen_prefetch.add(u)
                urls_to_fetch.append(u)

        for u in urls_to_fetch:
            self._media.fetch_pil_async(
                u,
                lambda pil, url=u: self.app.call_ui(lambda: self._apply_loaded_emote_ui(url, pil)),
            )

    def _remember_chat_photo(self, key: tuple[str, int], photo: Any) -> None:
        self._chat_photo_refs[key] = photo
        self._chat_photo_refs.move_to_end(key)
        while len(self._chat_photo_refs) > 256:
            self._chat_photo_refs.popitem(last=False)

    def _apply_loaded_emote_ui(self, url: str, pil_img: Any) -> None:
        self._ensure_chat_tag_tracking()
        if not self.winfo_exists():
            return
        if url not in self._pending_emotes:
            return
        self._loaded_emote_batch[url] = pil_img
        if self._emote_batch_after_id is None:
            try:
                self._emote_batch_after_id = self.after(
                    self.EMOTE_BATCH_INTERVAL_MS,
                    self._flush_loaded_emotes_ui,
                )
            except Exception:
                self._emote_batch_after_id = None
                self._flush_loaded_emotes_ui()

    def _flush_loaded_emotes_ui(self) -> None:
        self._ensure_chat_tag_tracking()
        self._emote_batch_after_id = None
        if not self._loaded_emote_batch or not self.winfo_exists():
            self._loaded_emote_batch.clear()
            return

        batch = list(self._loaded_emote_batch.items())
        self._loaded_emote_batch.clear()

        was_at_bottom = self._chat_auto_scroll
        self.chat_text.configure(state="normal")
        try:
            for url, pil_img in batch:
                waiters = self._pending_emotes.pop(url, [])
                if not waiters:
                    continue
                if pil_img is None:
                    for pending_tag, _eh, _bt, _px in waiters:
                        try:
                            self.chat_text.tag_delete(pending_tag)
                        except Exception:
                            pass
                    continue
                for pending_tag, emote_h, body_tags, pad_x in waiters:
                    ranges = self.chat_text.tag_ranges(pending_tag)
                    if not ranges:
                        try:
                            self.chat_text.tag_delete(pending_tag)
                        except Exception:
                            pass
                        continue
                    photo = self._media.render_emote_photo(pil_img, emote_h, url)
                    self._remember_chat_photo((url, emote_h), photo)
                    for idx in range(len(ranges) - 2, -1, -2):
                        start_idx = ranges[idx]
                        end_idx = ranges[idx + 1]
                        self.chat_text.delete(start_idx, end_idx)
                        self.chat_text.image_create(start_idx, image=photo, align="center", padx=pad_x)
                        if body_tags:
                            after_idx = self.chat_text.index(f"{start_idx}+1c")
                            for t_name in body_tags:
                                self.chat_text.tag_add(t_name, start_idx, after_idx)
                    try:
                        self.chat_text.tag_delete(pending_tag)
                    except Exception:
                        pass
        except Exception as exc:
            _log.debug("Toplu emote yerleştirme hatası: %s", exc)
        finally:
            self.chat_text.configure(state="disabled")

        if was_at_bottom:
            self.chat_text.see("end")

    def _flush_chat_messages_ui(self) -> None:
        if self._chat_delay_after_id:
            try:
                self.after_cancel(self._chat_delay_after_id)
            except Exception as exc:
                _log.debug("Sohbet gecikme zamanlayıcısı iptal hatası: %s", exc)
            self._chat_delay_after_id = None

        if not self.winfo_exists():
            with self._chat_queue_lock:
                self._chat_queue.clear()
                self._chat_flush_scheduled = False
            return

        delay = self._get_effective_chat_delay()
        now = time.monotonic()
        batch: list[ChatMessage] = []
        next_wait_ms: int | None = None

        with self._chat_queue_lock:
            if delay <= 0.0:
                while self._chat_queue:
                    _, msg = self._chat_queue.popleft()
                    batch.append(msg)
            else:
                while self._chat_queue:
                    rx_ts, msg = self._chat_queue[0]
                    if msg.is_system or (now - rx_ts) >= delay:
                        self._chat_queue.popleft()
                        batch.append(msg)
                    else:
                        remaining = delay - (now - rx_ts)
                        next_wait_ms = max(40, min(500, int(round(remaining * 1000.0))))
                        break

            if next_wait_ms is not None and self._chat_queue:
                self._chat_flush_scheduled = True
            else:
                self._chat_flush_scheduled = False

        if next_wait_ms is not None:
            try:
                self._chat_delay_after_id = self.after(next_wait_ms, self._flush_chat_messages_ui)
            except Exception as exc:
                _log.debug("Sohbet gecikme yeniden zamanlama hatası: %s", exc)
                with self._chat_queue_lock:
                    self._chat_flush_scheduled = False

        if not batch:
            return

        p = self.theme_manager.current
        was_at_bottom = self._chat_auto_scroll
        emote_h = max(18, int(round(self._chat_font_size * 1.85)))
        badge_px = max(16, int(round(self._chat_font_size * 1.55)))
        urls_to_fetch: list[str] = []

        self._ensure_chat_tag_tracking()
        self.chat_text.configure(state="normal")
        try:
            for msg in batch:
                if msg.is_system and msg.raw.get("event") == "clear":
                    self.chat_text.delete("1.0", "end")
                    self._chat_msg_count = 0
                    self._delete_all_dynamic_chat_tags()
                    continue

                if msg.is_system:
                    continue

                try:
                    try:
                        ts_str = time.strftime("%H:%M", time.localtime(msg.timestamp or time.time()))
                    except (OSError, OverflowError, ValueError, TypeError):
                        ts_str = time.strftime("%H:%M", time.localtime())

                    raw_hex = (msg.author_color or "").strip().lstrip("#").upper()
                    if len(raw_hex) != 6 or any(c not in "0123456789ABCDEF" for c in raw_hex):
                        raw_hex = "9146FF" if msg.platform == "twitch" else "53FC18"
                    color_tag = f"col_{raw_hex}"
                    if color_tag in self._chat_raw_colors:
                        self._chat_raw_colors.move_to_end(color_tag)
                    else:
                        while len(self._chat_raw_colors) >= 256:
                            evicted_tag, _ = self._chat_raw_colors.popitem(last=False)
                            try:
                                self.chat_text.tag_delete(evicted_tag)
                            except Exception:
                                pass
                        raw_color = f"#{raw_hex}"
                        self._chat_raw_colors[color_tag] = raw_color
                        safe_color = _ensure_readable_name_color(raw_color, p.is_light)
                        self.chat_text.tag_configure(
                            color_tag,
                            foreground=safe_color,
                            font=(FONT_FAMILY, self._chat_font_size, "bold"),
                        )

                    msg_tag = f"mid_{msg.message_id}" if msg.message_id else ""
                    raw_meta = msg.raw if isinstance(msg.raw, Mapping) else {}
                    uid_raw = str(raw_meta.get("user_id") or "").strip().lower()
                    author_key = str(msg.author or "").strip().lower()
                    usr_tags: list[str] = []
                    if uid_raw:
                        usr_tags.append(f"usr_{uid_raw}")
                    if author_key:
                        utag = f"usr_{author_key}"
                        if utag not in usr_tags:
                            usr_tags.append(utag)

                    line_transient_tags: list[str] = []
                    if msg_tag:
                        line_transient_tags.append(msg_tag)

                    self.chat_text.insert("end", f"{ts_str} ", ("ts_tag",))

                    badge_entries = _ordered_badge_entries(msg.badges)
                    if badge_entries:
                        for kind, ver in badge_entries:
                            if kind == "subscriber":
                                sub_url = _resolve_sub_badge_url(msg.platform, ver, self._channel_sub_badges)
                                if sub_url:
                                    photo, is_final = self._media.get_emote_photo_sync(sub_url, badge_px)
                                    if photo is not None:
                                        self._remember_chat_photo((sub_url, badge_px), photo)
                                        self.chat_text.image_create("end", image=photo, align="center", padx=1)
                                    else:
                                        fb = self._get_badge_photo("subscriber", badge_px, msg.platform)
                                        if fb is not None:
                                            self._emote_tag_seq += 1
                                            ptag = f"sb_{self._emote_tag_seq}"
                                            line_transient_tags.append(ptag)
                                            img_idx = self.chat_text.index("end-1c")
                                            self.chat_text.image_create("end", image=fb, align="center", padx=1)
                                            after_idx = self.chat_text.index("end-1c")
                                            self.chat_text.tag_add(ptag, img_idx, after_idx)
                                            if not is_final:
                                                if sub_url not in self._pending_emotes:
                                                    self._pending_emotes[sub_url] = []
                                                    urls_to_fetch.append(sub_url)
                                                self._pending_emotes[sub_url].append((ptag, badge_px, (), 1))
                                elif not self._channel_badges_loaded:
                                    fb = self._get_badge_photo("subscriber", badge_px, msg.platform)
                                    if fb is not None:
                                        self._emote_tag_seq += 1
                                        ptag = f"sb_{self._emote_tag_seq}"
                                        line_transient_tags.append(ptag)
                                        img_idx = self.chat_text.index("end-1c")
                                        self.chat_text.image_create("end", image=fb, align="center", padx=1)
                                        after_idx = self.chat_text.index("end-1c")
                                        self.chat_text.tag_add(ptag, img_idx, after_idx)
                                        self._pending_sub_badge_slots.append((ptag, msg.platform, ver, badge_px))
                                else:
                                    fb = self._get_badge_photo("subscriber", badge_px, msg.platform)
                                    if fb is not None:
                                        self.chat_text.image_create("end", image=fb, align="center", padx=1)
                            else:
                                photo = self._get_badge_photo(kind, badge_px, msg.platform)
                                if photo is not None:
                                    self.chat_text.image_create("end", image=photo, align="center", padx=1)
                        self.chat_text.insert("end", " ", ("badge_tag",))
                    else:
                        for b in msg.badges[:2]:
                            b_base = b.split(":", 1)[0].lower()
                            b_txt = _BADGE_LABELS.get(b_base)
                            if b_txt:
                                b_txt = t(b_txt) if b_txt.startswith("chat.badge.") else b_txt
                                self.chat_text.insert("end", f"[{b_txt}] ", ("badge_tag",))

                    self.chat_text.insert("end", f"{msg.author}: ", (color_tag,))

                    body_tags = ["body_tag"]
                    if msg_tag:
                        body_tags.append(msg_tag)
                    body_tags.extend(usr_tags)
                    body_tuple = tuple(body_tags)

                    tokens = _tokenize_chat_content(
                        msg.platform,
                        msg.content or "",
                        msg.emotes,
                        p.is_light,
                        third_party_emotes=self._channel_third_party_emotes,
                    )
                    msg_img_count = 0
                    for kind, val, fallback in tokens:
                        if kind == "text":
                            self.chat_text.insert("end", val, body_tuple)
                        elif msg_img_count >= self.MAX_EMOTES_PER_MESSAGE:
                            self.chat_text.insert("end", fallback, body_tuple)
                        else:
                            msg_img_count += 1
                            photo, is_final = self._media.get_emote_photo_sync(val, emote_h)
                            if photo is not None:
                                self._remember_chat_photo((val, emote_h), photo)
                                img_idx = self.chat_text.index("end-1c")
                                self.chat_text.image_create("end", image=photo, align="center")
                                after_idx = self.chat_text.index("end-1c")
                                for t_name in body_tuple:
                                    self.chat_text.tag_add(t_name, img_idx, after_idx)
                            else:
                                self._emote_tag_seq += 1
                                pending_tag = f"em_{self._emote_tag_seq}"
                                line_transient_tags.append(pending_tag)
                                self.chat_text.insert("end", fallback, body_tuple + (pending_tag,))
                                if not is_final:
                                    if val not in self._pending_emotes:
                                        self._pending_emotes[val] = []
                                        urls_to_fetch.append(val)
                                    self._pending_emotes[val].append((pending_tag, emote_h, body_tuple, 0))

                    self.chat_text.insert("end", "\n", body_tuple)
                    self._chat_line_tags.append(tuple(line_transient_tags))
                    for utag in usr_tags:
                        self._chat_usr_tag_counts[utag] = self._chat_usr_tag_counts.get(utag, 0) + 1
                    self._chat_line_usr_tags.append(tuple(usr_tags))
                    self._chat_msg_count += 1
                except Exception as exc:
                    _log.debug("Bozuk sohbet mesajı atlandı: %s", exc)
                    continue

            # Bellek koruma: maksimum satır sayısını aşarsa en eski satırları ve geçici Tk tag'lerini buda
            if self._chat_msg_count > self.MAX_CHAT_MESSAGES:
                excess = self._chat_msg_count - self.MAX_CHAT_MESSAGES
                self.chat_text.delete("1.0", f"{excess + 1}.0")
                self._chat_msg_count = self.MAX_CHAT_MESSAGES
                obsolete_tags: list[str] = []
                for _ in range(min(excess, len(self._chat_line_tags))):
                    obsolete_tags.extend(self._chat_line_tags.popleft())
                for _ in range(min(excess, len(self._chat_line_usr_tags))):
                    for utag in self._chat_line_usr_tags.popleft():
                        rem = self._chat_usr_tag_counts.get(utag, 0) - 1
                        if rem <= 0:
                            self._chat_usr_tag_counts.pop(utag, None)
                            obsolete_tags.append(utag)
                        else:
                            self._chat_usr_tag_counts[utag] = rem
                if obsolete_tags:
                    try:
                        self.chat_text.tag_delete(*obsolete_tags)
                    except Exception:
                        pass
        finally:
            self.chat_text.configure(state="disabled")

        for u in urls_to_fetch:
            self._media.fetch_pil_async(
                u,
                lambda pil, url=u: self.app.call_ui(lambda: self._apply_loaded_emote_ui(url, pil)),
            )

        if was_at_bottom:
            self.chat_text.see("end")
            self.new_msgs_btn.place_forget()
        elif not self._is_idle_immersive():
            self._place_new_msgs_btn()

    def _place_new_msgs_btn(self) -> None:
        self.new_msgs_btn.place(relx=0.5, rely=1.0, y=-12, anchor="s")
        self.new_msgs_btn.lift()

    def _handle_chat_delete(self, target_id: str) -> None:
        if not self.winfo_exists() or not target_id:
            return
        self._ensure_chat_tag_tracking()
        self.chat_text.configure(state="normal")
        try:
            if target_id == "*":
                self.chat_text.delete("1.0", "end")
                self._chat_msg_count = 0
                self._delete_all_dynamic_chat_tags()
                return

            tag_name = (
                f"usr_{target_id[5:].strip().lower()}"
                if target_id.startswith("user:")
                else f"mid_{target_id}"
            )
            ranges = list(self.chat_text.tag_ranges(tag_name))
            # Sondan başa doğru değiştir ki indeksler kaymasın
            for idx in range(len(ranges) - 2, -1, -2):
                start_idx = ranges[idx]
                end_idx = ranges[idx + 1]
                self.chat_text.delete(start_idx, end_idx)
                self.chat_text.insert(start_idx, t("chat.message_deleted") + "\n", ("del_tag",))
        except Exception as exc:
            _log.debug("Sohbet mesajı silme hatası (%s): %s", target_id, exc)
        finally:
            self.chat_text.configure(state="disabled")

    def _clear_chat_display(self) -> None:
        self._ensure_chat_tag_tracking()
        self._ensure_chat_overlay_state()
        self.chat_text.configure(state="normal")
        self.chat_text.delete("1.0", "end")
        self._delete_all_dynamic_chat_tags()
        self.chat_text.configure(state="disabled")
        self._chat_msg_count = 0
        self._chat_auto_scroll = True
        self._chat_photo_refs.clear()
        self.new_msgs_btn.place_forget()
        if self._poll_tick_after_id:
            try:
                self.after_cancel(self._poll_tick_after_id)
            except Exception:
                pass
            self._poll_tick_after_id = None
        self._active_poll = None
        self._active_pinned = None
        self._active_announcements.clear()
        self._dismissed_poll_ids.clear()
        self._dismissed_pinned_ids.clear()
        self._dismissed_announcement_ids.clear()
        self._render_chat_overlays()

    # ------------------------------------------------------------------
    # Anket, Sabitlenmiş Mesaj ve Duyuru Kartları (Kapatılabilir)
    # ------------------------------------------------------------------

    def _handle_chat_event(self, event: dict[str, Any]) -> None:
        if not self.winfo_exists() or not isinstance(event, dict):
            return
        self._ensure_chat_overlay_state()
        ev_type = str(event.get("type") or "").strip().lower()

        if ev_type == "poll_update":
            poll = event.get("poll")
            if isinstance(poll, ChatPoll) and poll.poll_id not in self._dismissed_poll_ids:
                if self._active_poll is None or self._active_poll.poll_id != poll.poll_id:
                    self._hold_chat_cards()
                self._active_poll = poll
                self._render_chat_overlays()
                self._sync_poll_countdown_timer()
        elif ev_type == "poll_delete":
            pid = str(event.get("poll_id") or "").strip()
            if self._active_poll is not None and (not pid or self._active_poll.poll_id == pid):
                self._active_poll = None
                self._sync_poll_countdown_timer()
                self._render_chat_overlays()
        elif ev_type == "pinned_update":
            notice = event.get("notice")
            if isinstance(notice, ChatNotice) and notice.notice_id not in self._dismissed_pinned_ids:
                if self._active_pinned is None or self._active_pinned.notice_id != notice.notice_id:
                    self._hold_chat_cards()
                self._active_pinned = notice
                self._render_chat_overlays()
        elif ev_type == "pinned_delete":
            nid = str(event.get("notice_id") or "").strip()
            if self._active_pinned is not None and (not nid or self._active_pinned.notice_id == nid):
                self._active_pinned = None
                self._render_chat_overlays()
        elif ev_type == "announcement":
            notice = event.get("notice")
            if isinstance(notice, ChatNotice) and notice.notice_id not in self._dismissed_announcement_ids:
                if any(a.notice_id == notice.notice_id for a in self._active_announcements):
                    return
                self._hold_chat_cards()
                self._active_announcements.append(notice)
                if len(self._active_announcements) > self.MAX_CHAT_ANNOUNCEMENTS:
                    self._active_announcements = self._active_announcements[-self.MAX_CHAT_ANNOUNCEMENTS :]
                self._render_chat_overlays()

    def _dismiss_poll(self, poll_id: str) -> None:
        self._ensure_chat_overlay_state()
        if poll_id:
            self._dismissed_poll_ids.add(poll_id)
        self._active_poll = None
        if self._poll_tick_after_id:
            try:
                self.after_cancel(self._poll_tick_after_id)
            except Exception:
                pass
            self._poll_tick_after_id = None
        self._render_chat_overlays()

    def _dismiss_pinned(self, notice_id: str) -> None:
        self._ensure_chat_overlay_state()
        if notice_id:
            self._dismissed_pinned_ids.add(notice_id)
        self._active_pinned = None
        self._render_chat_overlays()

    def _dismiss_announcement(self, notice_id: str) -> None:
        self._ensure_chat_overlay_state()
        if notice_id:
            self._dismissed_announcement_ids.add(notice_id)
        self._active_announcements = [
            a for a in self._active_announcements if a.notice_id != notice_id
        ]
        self._render_chat_overlays()

    @staticmethod
    def _format_poll_remaining(seconds: int | None) -> str:
        if seconds is None or seconds < 0:
            return ""
        mins, secs = divmod(int(seconds), 60)
        return f"{mins}:{secs:02d}"

    def _sync_poll_countdown_timer(self) -> None:
        self._ensure_chat_overlay_state()
        if self._poll_tick_after_id:
            try:
                self.after_cancel(self._poll_tick_after_id)
            except Exception:
                pass
            self._poll_tick_after_id = None
        poll = self._active_poll
        if (
            poll is not None
            and not poll.is_ended
            and poll.remaining_seconds is not None
            and poll.remaining_seconds > 0
            and self.winfo_exists()
        ):
            self._poll_tick_after_id = self.after(1000, self._tick_poll_countdown)

    def _tick_poll_countdown(self) -> None:
        self._ensure_chat_overlay_state()
        self._poll_tick_after_id = None
        poll = self._active_poll
        if poll is None or poll.is_ended or poll.remaining_seconds is None or not self.winfo_exists():
            return
        nxt = max(0, int(poll.remaining_seconds) - 1)
        ended = nxt <= 0
        self._active_poll = ChatPoll(
            platform=poll.platform,
            channel_slug=poll.channel_slug,
            poll_id=poll.poll_id,
            title=poll.title,
            options=poll.options,
            total_votes=poll.total_votes,
            duration_seconds=poll.duration_seconds,
            remaining_seconds=nxt,
            is_ended=ended,
            updated_at=poll.updated_at,
        )
        if self._poll_time_lbl is not None and self._poll_time_lbl.winfo_exists():
            if ended:
                self._poll_time_lbl.configure(text="")
                try:
                    self._poll_time_lbl.master.grid_remove()
                except Exception:
                    pass
            else:
                self._poll_time_lbl.configure(text=self._format_poll_remaining(nxt))
        if ended and self._poll_badge_lbl is not None and self._poll_badge_lbl.winfo_exists():
            self._poll_badge_lbl.configure(text=t("chat.poll_ended_title"))
        if not ended:
            self._poll_tick_after_id = self.after(1000, self._tick_poll_countdown)

    def _get_overlay_badge_ctk(self, kind: str, px: int, platform: str) -> ctk.CTkImage | None:
        self._ensure_chat_overlay_state()
        plat = "twitch" if platform == "twitch" else "kick"
        key = (kind, px, plat)
        cached = self._overlay_badge_imgs.get(key)
        if cached is not None:
            return cached
        try:
            pil_img = _render_chat_badge_pil(kind, px, plat)
            img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(px, px))
        except Exception as exc:
            _log.debug("Kart rozet görseli oluşturulamadı (%s): %s", kind, exc)
            return None
        self._overlay_badge_imgs[key] = img
        return img

    def _make_overlay_icon_tile(
        self,
        parent: Any,
        icon_img: ctk.CTkImage,
        colors: dict[str, str],
    ) -> ctk.CTkFrame:
        tile = ctk.CTkFrame(
            parent,
            width=28,
            height=28,
            corner_radius=8,
            fg_color=colors["tile_bg"],
        )
        tile.pack_propagate(False)
        ctk.CTkLabel(tile, text="", image=icon_img).pack(expand=True)
        return tile

    def _make_overlay_dismiss_btn(
        self,
        parent: Any,
        palette: ThemePalette,
        colors: dict[str, str],
        command: Any,
    ) -> ctk.CTkButton:
        btn = ctk.CTkButton(
            parent,
            text="✕",
            width=28,
            height=28,
            corner_radius=8,
            fg_color=colors["tile_bg"],
            hover_color=colors["tile_hover"],
            text_color=palette.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=command,
        )
        try:
            attach_tooltip(btn, lambda: t("chat.dismiss_tooltip"), self.theme_manager)
        except Exception:
            pass
        return btn

    def _fit_overlay_text_height(self, txt: tk.Text) -> None:
        try:
            if not txt.winfo_exists():
                return
            lines = int(txt.tk.call(txt._w, "count", "-update", "-displaylines", "1.0", "end"))
            txt.configure(height=max(1, min(8, lines)))
        except Exception:
            pass

    def _draw_poll_option_canvas(
        self,
        canvas: tk.Canvas,
        label: str,
        pct: float,
        votes: int,
        is_lead: bool,
        palette: ThemePalette,
        colors: dict[str, str],
    ) -> None:
        try:
            if not canvas.winfo_exists():
                return
            w = int(canvas.winfo_width())
            h = int(canvas.winfo_height())
            if w <= 24 or h <= 12:
                return
            canvas.delete("all")
            sc = max(0.75, float(get_window_scaling_factor(self.app)))
            pad = 1.0
            radius = max(4.0, 9.0 * sc)
            outline_col = colors["lead_border"] if is_lead else colors["track_border"]
            _canvas_rounded_rect(
                canvas,
                pad,
                pad,
                w - pad,
                h - pad,
                radius,
                fill=colors["track_bg"],
                outline=outline_col,
                width=1,
            )

            clamped = max(0.0, min(1.0, float(pct)))
            if clamped > 0.005:
                fill_w = max(min(w - 2.0 * pad, max(12.0 * sc, (w - 2.0 * pad) * clamped)), 2.0)
                fill_col = colors["bar_fill_lead"] if is_lead else colors["bar_fill"]
                _canvas_rounded_rect(
                    canvas,
                    pad + 1.0,
                    pad + 1.0,
                    pad + fill_w - 1.0,
                    h - pad - 1.0,
                    max(3.0, radius - 1.0),
                    fill=fill_col,
                    outline="",
                )

            px_lbl = scaled_tk_font_px(self, 12, min_px=11)
            px_pct = scaled_tk_font_px(self, 11, min_px=10)
            lbl_font = tkfont.Font(
                family=FONT_FAMILY,
                size=-px_lbl,
                weight="bold" if is_lead else "normal",
            )
            pct_font = tkfont.Font(
                family=FONT_FAMILY,
                size=-px_pct,
                weight="bold" if is_lead else "normal",
            )
            pct_int = int(round(clamped * 100.0))
            right_txt = f"{pct_int}% · {votes}"
            right_w = pct_font.measure(right_txt)
            x_pad = int(round(11 * sc))
            max_lbl_w = max(32, w - (2 * x_pad) - right_w - int(round(10 * sc)))
            shown_lbl = label
            if lbl_font.measure(shown_lbl) > max_lbl_w:
                while len(shown_lbl) > 1 and lbl_font.measure(shown_lbl + "…") > max_lbl_w:
                    shown_lbl = shown_lbl[:-1]
                shown_lbl = shown_lbl.rstrip() + "…"

            cy = h * 0.5
            canvas.create_text(
                x_pad,
                cy,
                text=shown_lbl,
                anchor="w",
                fill=palette.text_primary,
                font=lbl_font,
            )
            canvas.create_text(
                w - x_pad,
                cy,
                text=right_txt,
                anchor="e",
                fill=palette.text_primary if is_lead else palette.text_secondary,
                font=pct_font,
            )
        except Exception as exc:
            _log.debug("Anket seçeneği çizim hatası: %s", exc)

    def _render_chat_overlays(self) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_overlay_stack") or not self.chat_overlay_stack.winfo_exists():
            return

        for w in self._chat_overlay_widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self._chat_overlay_widgets.clear()
        self._poll_time_lbl = None
        self._poll_badge_lbl = None

        poll = self._active_poll
        pinned = self._active_pinned
        anns = list(self._active_announcements)
        if poll is None and pinned is None and not anns:
            self._chat_cards_idle_hidden = False
            self.chat_panel.grid_rowconfigure(1, minsize=0)
            self.chat_overlay_stack.grid_remove()
            return

        p = self.theme_manager.current
        colors = _overlay_card_colors(p)
        self.chat_overlay_stack.configure(fg_color=p.chat_bg)
        if not self._chat_cards_idle_hidden:
            self.chat_overlay_stack.grid(row=1, column=0, sticky="ew", padx=(1, 0))

        # 1) Aktif veya yeni bitmiş anket kartı (yüzen yuvarlatılmış kart)
        if poll is not None:
            self._build_poll_overlay_card(poll, p, colors)

        # 2) Sabitlenmiş mesaj kartı
        if pinned is not None:
            self._build_notice_overlay_card(
                pinned,
                on_dismiss=lambda nid=pinned.notice_id: self._dismiss_pinned(nid),
                palette=p,
                colors=colors,
            )

        # 3) Duyuru kartları
        for ann in anns:
            self._build_notice_overlay_card(
                ann,
                on_dismiss=lambda nid=ann.notice_id: self._dismiss_announcement(nid),
                palette=p,
                colors=colors,
            )

        if hasattr(self, "chat_left_border") and self.chat_left_border.winfo_exists():
            self.chat_left_border.lift()

    def _build_poll_overlay_card(
        self,
        poll: ChatPoll,
        palette: ThemePalette,
        colors: dict[str, str],
    ) -> None:
        card = ctk.CTkFrame(
            self.chat_overlay_stack,
            corner_radius=14,
            border_width=1,
            fg_color=colors["card_bg"],
            border_color=colors["card_border"],
        )
        card.pack(fill="x", padx=8, pady=(8, 4))
        self._chat_overlay_widgets.append(card)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=12, pady=(11, 8))
        hdr.grid_columnconfigure(1, weight=1)

        icon_tile = self._make_overlay_icon_tile(
            hdr,
            get_poll_icon(palette.text_primary, size=14),
            colors,
        )
        icon_tile.grid(row=0, column=0, sticky="w")

        title_lbl = ctk.CTkLabel(
            hdr,
            text=t("chat.poll_ended_title") if poll.is_ended else t("chat.poll_title"),
            anchor="w",
            text_color=palette.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
        )
        title_lbl.grid(row=0, column=1, padx=(10, 6), sticky="w")
        self._poll_badge_lbl = title_lbl

        if not poll.is_ended and poll.remaining_seconds is not None and poll.remaining_seconds > 0:
            time_pill = ctk.CTkFrame(hdr, corner_radius=8, fg_color=colors["tile_bg"])
            time_pill.grid(row=0, column=2, padx=(0, 6), sticky="e")
            time_lbl = ctk.CTkLabel(
                time_pill,
                text=self._format_poll_remaining(poll.remaining_seconds),
                text_color=palette.text_secondary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            )
            time_lbl.pack(padx=8, pady=3)
            self._poll_time_lbl = time_lbl

        close_btn = self._make_overlay_dismiss_btn(
            hdr, palette, colors, lambda pid=poll.poll_id: self._dismiss_poll(pid)
        )
        close_btn.grid(row=0, column=3, sticky="e")

        ctk.CTkLabel(
            card,
            text=ellipsize(poll.title, 120),
            anchor="w",
            justify="left",
            wraplength=284,
            text_color=palette.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        ).pack(fill="x", padx=12, pady=(0, 10))

        total = max(0, int(poll.total_votes or 0))
        max_votes = max((o.votes for o in poll.options), default=0)
        for opt in poll.options[:5]:
            pct = (opt.votes / total) if total > 0 else 0.0
            is_lead = bool(max_votes > 0 and opt.votes == max_votes)
            cvs = tk.Canvas(
                card,
                height=34,
                bg=colors["card_bg"],
                bd=0,
                highlightthickness=0,
            )
            cvs.pack(fill="x", padx=12, pady=(0, 6))
            draw_fn = (
                lambda _e=None, c=cvs, lbl=opt.label, p_val=pct, v=opt.votes, ld=is_lead:
                self._draw_poll_option_canvas(c, lbl, p_val, v, ld, palette, colors)
            )
            cvs.bind("<Configure>", draw_fn, add="+")
            self.after_idle(draw_fn)

        foot = ctk.CTkFrame(card, fg_color="transparent")
        foot.pack(fill="x", padx=12, pady=(2, 11))
        ctk.CTkLabel(
            foot,
            text=t("chat.poll_votes", count=poll.total_votes),
            anchor="w",
            text_color=palette.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        ).pack(side="left")
        ctk.CTkLabel(
            foot,
            text=t("chat.poll_readonly_hint"),
            anchor="e",
            text_color=palette.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        ).pack(side="right")

    def _build_notice_overlay_card(
        self,
        notice: ChatNotice,
        *,
        on_dismiss: Any,
        palette: ThemePalette,
        colors: dict[str, str],
    ) -> None:
        is_pinned = notice.kind == "pinned"
        if is_pinned:
            icon_img = get_pin_icon(palette.text_primary, size=14)
            card_title = t("chat.pinned_title")
        else:
            ann_col = notice.accent_color or palette.text_primary
            if palette.is_light and ann_col.upper() == "#53FC18":
                ann_col = "#16A34A"
            icon_img = get_megaphone_icon(ann_col, size=14)
            card_title = t("chat.announcement_title")

        card = ctk.CTkFrame(
            self.chat_overlay_stack,
            corner_radius=14,
            border_width=1,
            fg_color=colors["card_bg"],
            border_color=colors["card_border"],
        )
        card.pack(fill="x", padx=8, pady=(8, 4))
        self._chat_overlay_widgets.append(card)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=12, pady=(11, 6))
        hdr.grid_columnconfigure(1, weight=1)

        icon_tile = self._make_overlay_icon_tile(hdr, icon_img, colors)
        icon_tile.grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            hdr,
            text=card_title,
            anchor="w",
            text_color=palette.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
        ).grid(row=0, column=1, padx=(10, 6), sticky="w")

        close_btn = self._make_overlay_dismiss_btn(hdr, palette, colors, on_dismiss)
        close_btn.grid(row=0, column=2, sticky="e")

        meta_row = ctk.CTkFrame(card, fg_color="transparent")
        meta_row.pack(fill="x", padx=12, pady=(0, 6))

        for kind, _ver in _ordered_badge_entries(notice.badges)[:4]:
            b_img = self._get_overlay_badge_ctk(kind, 15, notice.platform)
            if b_img is not None:
                ctk.CTkLabel(meta_row, text="", image=b_img).pack(side="left", padx=(0, 4))

        actor = (notice.pinned_by or notice.author) if is_pinned else notice.author
        actor_color = _ensure_readable_name_color(notice.author_color, palette.is_light)
        ctk.CTkLabel(
            meta_row,
            text=ellipsize(actor, 24),
            anchor="w",
            text_color=actor_color,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(side="left")

        if is_pinned:
            ctk.CTkLabel(
                meta_row,
                text=t("chat.pinned_by_suffix"),
                anchor="w",
                text_color=palette.text_secondary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            ).pack(side="left", padx=(5, 0))

        body_px = scaled_tk_font_px(self, 13, min_px=12)
        body_txt = tk.Text(
            card,
            state="normal",
            wrap="word",
            height=1,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            spacing1=1,
            spacing2=3,
            spacing3=1,
            bg=colors["card_bg"],
            fg=palette.text_primary,
            selectbackground=palette.surface,
            selectforeground=palette.text_primary,
            cursor="arrow",
            font=(FONT_FAMILY, body_px),
        )
        body_txt.pack(fill="x", padx=12, pady=(0, 12))

        if is_pinned and notice.pinned_by and notice.author and notice.pinned_by.strip().lower() != notice.author.strip().lower():
            body_txt.tag_configure(
                "orig_author",
                foreground=actor_color,
                font=(FONT_FAMILY, body_px, "bold"),
            )
            body_txt.insert("end", f"{notice.author}: ", ("orig_author",))

        content = notice.content or ""
        pos = 0
        link_idx = 0
        for m in _URL_RE.finditer(content):
            if m.start() > pos:
                body_txt.insert("end", content[pos : m.start()])
            url = m.group(0)
            link_tag = f"ov_url_{link_idx}"
            link_idx += 1
            body_txt.tag_configure(
                link_tag,
                foreground=palette.text_primary,
                underline=1,
                font=(FONT_FAMILY, body_px),
            )
            body_txt.tag_bind(
                link_tag,
                "<Enter>",
                lambda _e, tw=body_txt: tw.configure(cursor="hand2"),
            )
            body_txt.tag_bind(
                link_tag,
                "<Leave>",
                lambda _e, tw=body_txt: tw.configure(cursor="arrow"),
            )
            body_txt.tag_bind(
                link_tag,
                "<Button-1>",
                lambda _e, u=url: u.startswith(("http://", "https://")) and webbrowser.open(u),
            )
            body_txt.insert("end", url, (link_tag,))
            pos = m.end()
        if pos < len(content):
            body_txt.insert("end", content[pos:])

        body_txt.configure(state="disabled")
        body_txt.bind("<Configure>", lambda _e, tw=body_txt: self._fit_overlay_text_height(tw), add="+")
        self.after_idle(lambda tw=body_txt: self._fit_overlay_text_height(tw))

    def _update_chat_channel_header(self) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_channel_hdr") or not self.chat_channel_hdr.winfo_exists():
            return
        vod_open = bool(getattr(self, "_vod_panel_open", False))
        ch = getattr(self, "_vod_panel_channel", None) or self._chat_target_channel
        if vod_open and ch is not None:
            name = ellipsize(ch.display_name or ch.channel_slug, 24)
            self.chat_hdr_title_lbl.configure(text=t("chat.offline_channel_chat", name=name))
            self.chat_channel_hdr.grid(row=0, column=0, sticky="ew", padx=(1, 0))
            if hasattr(self, "chat_left_border") and self.chat_left_border.winfo_exists():
                self.chat_left_border.lift()
        else:
            self.chat_channel_hdr.grid_remove()

    def _apply_chat_overlay_theme(self, palette: ThemePalette) -> None:
        if hasattr(self, "chat_channel_hdr") and self.chat_channel_hdr.winfo_exists():
            self.chat_channel_hdr.configure(fg_color=palette.surface)
            self.chat_hdr_title_lbl.configure(text_color=palette.text_primary)
            self.chat_hdr_border.configure(fg_color=palette.divider)
        if hasattr(self, "chat_overlay_stack") and self.chat_overlay_stack.winfo_exists():
            self.chat_overlay_stack.configure(fg_color=palette.chat_bg)
            self._render_chat_overlays()

    # ------------------------------------------------------------------
    # OAuth'suz Oturum Jetonu ile Sohbete Mesaj Yazma
    # ------------------------------------------------------------------

    def _is_chat_input_enabled(self) -> bool:
        prefs = getattr(self.app, "current_prefs", None)
        if prefs is None:
            return True
        extra = getattr(prefs, "extra", None)
        return bool(extra.get("chat_input_enabled", True)) if isinstance(extra, dict) else True

    def _get_session_token_for_platform(self, platform: str) -> str:
        plat = (platform or "").strip().lower()
        if plat == "kick":
            getter = getattr(self.app, "get_kick_session_token", None)
            return str(getter() or "").strip() if callable(getter) else ""
        if plat == "twitch":
            getter = getattr(self.app, "get_twitch_session_token", None)
            return str(getter() or "").strip() if callable(getter) else ""
        return ""

    def _set_composer_feedback(self, message: str, *, is_error: bool = True) -> None:
        self._ensure_chat_overlay_state()
        if self._composer_feedback_after_id:
            try:
                self.after_cancel(self._composer_feedback_after_id)
            except Exception:
                pass
            self._composer_feedback_after_id = None
        if not hasattr(self, "chat_input_feedback_lbl") or not self.chat_input_feedback_lbl.winfo_exists():
            return
        clean = (message or "").strip()
        if not clean:
            self.chat_input_feedback_lbl.pack_forget()
            self.chat_input_feedback_lbl.configure(text="")
            return
        p = self.theme_manager.current
        self.chat_input_feedback_lbl.configure(
            text=ellipsize(clean, 72),
            text_color=p.danger if is_error else p.text_secondary,
        )
        before_w = None
        if hasattr(self, "chat_recent_emotes_row") and self.chat_recent_emotes_row.winfo_manager() == "pack":
            before_w = self.chat_recent_emotes_row
        elif hasattr(self, "chat_composer_wrap") and self.chat_composer_wrap.winfo_manager() == "pack":
            before_w = self.chat_composer_wrap
        elif hasattr(self, "chat_session_prompt") and self.chat_session_prompt.winfo_manager() == "pack":
            before_w = self.chat_session_prompt
        self.chat_input_feedback_lbl.pack(
            fill="x",
            padx=10,
            pady=(4, 0),
            **({"before": before_w} if before_w is not None else {}),
        )
        self._composer_feedback_after_id = self.after(
            4200,
            lambda: self.winfo_exists() and self._set_composer_feedback(""),
        )

    def _sync_chat_composer_visibility(self) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_input_bar") or not self.chat_input_bar.winfo_exists():
            return
        ch = self._chat_target_channel
        if not self._is_chat_input_enabled() or bool(getattr(self, "_is_vod_playing", False)) or ch is None:
            self._close_emote_picker()
            self._chat_input_idle_hidden = False
            self.chat_panel.grid_rowconfigure(3, minsize=0)
            self.chat_input_bar.grid_remove()
            return

        self.chat_input_entry.configure(placeholder_text=t("chat.input_placeholder"))
        if hasattr(self, "chat_emote_search_entry") and self.chat_emote_search_entry.winfo_exists():
            self.chat_emote_search_entry.configure(placeholder_text=t("chat.emotes_search"))
        for tab_id, lbl_txt in self._emote_tab_specs():
            btn = self._emote_tab_buttons.get(tab_id)
            if btn is not None and btn.winfo_exists():
                btn.configure(text=lbl_txt)
        self.chat_session_prompt_lbl.configure(text=t("chat.input_need_session"))
        self.chat_session_settings_btn.configure(text=t("chat.input_open_settings"))

        plat = ch.platform.strip().lower()
        if self._recent_emotes_platform != plat:
            self._recent_emotes = self._load_recent_emotes(plat)
            self._recent_emotes_platform = plat

        has_token = bool(self._get_session_token_for_platform(plat))
        if has_token:
            self.chat_session_prompt.pack_forget()
            if hasattr(self, "chat_recent_emotes_row") and self.chat_recent_emotes_row.winfo_exists():
                self.chat_recent_emotes_row.pack(fill="x", padx=8, pady=(6, 4))
            self.chat_composer_wrap.pack(fill="x", padx=8, pady=(0, 8))
            self._render_recent_emotes_strip()
        else:
            self._close_emote_picker()
            if hasattr(self, "chat_recent_emotes_row") and self.chat_recent_emotes_row.winfo_exists():
                self.chat_recent_emotes_row.pack_forget()
            self.chat_composer_wrap.pack_forget()
            self.chat_session_prompt.pack(fill="x", padx=8, pady=8)

        if not self._chat_input_idle_hidden:
            self.chat_input_bar.grid(row=3, column=0, sticky="ew", padx=(1, 0))
        if hasattr(self, "chat_left_border") and self.chat_left_border.winfo_exists():
            self.chat_left_border.lift()

    def _apply_chat_composer_theme(self, palette: ThemePalette) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_input_bar") or not self.chat_input_bar.winfo_exists():
            return
        colors = _overlay_card_colors(palette)
        self.chat_input_bar.configure(fg_color=palette.chat_bg)
        self.chat_input_border.configure(fg_color=palette.divider)
        if hasattr(self, "chat_recent_emotes_row") and self.chat_recent_emotes_row.winfo_exists():
            self.chat_recent_emotes_row.configure(fg_color="transparent")
        self.chat_composer_wrap.configure(
            fg_color=colors["card_bg"],
            border_color=colors["card_border"],
        )
        self.chat_input_entry.configure(
            text_color=palette.text_primary,
            placeholder_text_color=palette.text_muted,
        )
        if hasattr(self, "chat_emote_btn") and self.chat_emote_btn.winfo_exists():
            self.chat_emote_btn.configure(
                image=get_smiley_icon(palette.text_primary, size=18),
                fg_color="transparent",
                hover_color=colors["tile_hover"],
            )
        if hasattr(self, "chat_emote_picker") and self.chat_emote_picker.winfo_exists():
            self.chat_emote_picker.configure(
                fg_color=colors["card_bg"],
                border_color=colors["card_border"],
            )
            self.chat_emote_search_entry.configure(
                fg_color=colors["tile_bg"],
                border_color=colors["card_border"],
                text_color=palette.text_primary,
                placeholder_text_color=palette.text_muted,
            )
            self.chat_emote_close_btn.configure(
                fg_color=colors["tile_bg"],
                hover_color=colors["tile_hover"],
                text_color=palette.text_secondary,
            )
            # Kaydırma alanı "transparent" bırakılırsa tuvali Tk'nin beyaz zeminiyle görünür
            self.chat_emote_scroll.configure(
                fg_color=colors["card_bg"],
                scrollbar_button_color=colors["card_border"],
                scrollbar_button_hover_color=palette.text_muted,
            )
            self._style_emote_picker_tabs(palette, colors)
        self.chat_session_prompt_lbl.configure(text_color=palette.text_secondary)
        self.chat_session_settings_btn.configure(
            fg_color=colors["tile_bg"],
            hover_color=colors["tile_hover"],
            border_color=colors["card_border"],
            text_color=palette.text_primary,
        )
        self._render_recent_emotes_strip()
        if self._emote_picker_open:
            self._render_emote_picker_contents()

    # ------------------------------------------------------------------
    # Son Kullanılan Emojiler & Kanal Emoji Seçicisi
    # ------------------------------------------------------------------

    def _recent_emotes_state_key(self, platform: str) -> str:
        plat = (platform or "").strip().lower() or "kick"
        user = getattr(self.app, "current_user", None)
        uid = getattr(user, "id", None)
        return f"recent_emotes_{plat}_user_{uid}" if uid is not None else f"recent_emotes_{plat}_guest"

    def _load_recent_emotes(self, platform: str) -> list[ChatEmoteItem]:
        db = getattr(self.app, "db", None)
        if db is None:
            return []
        key = self._recent_emotes_state_key(platform)
        try:
            raw = db.get_app_state(key)
            if not raw:
                return []
            parsed = json.loads(raw)
        except Exception:
            return []
        if not isinstance(parsed, list):
            return []
        items: list[ChatEmoteItem] = []
        seen: set[str] = set()
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            insert_text = str(entry.get("insert_text") or "").strip()
            image_url = str(entry.get("image_url") or "").strip()
            if not name or not insert_text or not image_url:
                continue
            dedup = insert_text.lower()
            if dedup in seen:
                continue
            seen.add(dedup)
            items.append(
                ChatEmoteItem(
                    name=name,
                    insert_text=insert_text,
                    image_url=image_url,
                    source=str(entry.get("source") or "channel").strip() or "channel",
                    emote_id=str(entry.get("emote_id") or "").strip(),
                    subscribers_only=bool(entry.get("subscribers_only", False)),
                )
            )
            if len(items) >= self.RECENT_EMOTES_STORE_MAX:
                break
        return items

    def _save_recent_emotes(self, platform: str, items: list[ChatEmoteItem]) -> None:
        db = getattr(self.app, "db", None)
        if db is None:
            return
        key = self._recent_emotes_state_key(platform)
        payload = json.dumps(
            [
                {
                    "name": item.name,
                    "insert_text": item.insert_text,
                    "image_url": item.image_url,
                    "source": item.source,
                    "emote_id": item.emote_id,
                    "subscribers_only": bool(item.subscribers_only),
                }
                for item in items[: self.RECENT_EMOTES_STORE_MAX]
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        try:
            db.set_app_state(key, payload)
        except Exception as exc:
            _log.debug("Son kullanılan emojiler kaydedilemedi: %s", exc)

    def _record_recent_emote(self, emote: ChatEmoteItem, platform: str | None = None) -> None:
        self._ensure_chat_overlay_state()
        ch_plat = self._chat_target_channel.platform if self._chat_target_channel is not None else ""
        plat = (platform or ch_plat or self._recent_emotes_platform or "kick").strip().lower()
        if self._recent_emotes_platform != plat:
            self._recent_emotes = self._load_recent_emotes(plat)
            self._recent_emotes_platform = plat

        filtered = [
            item
            for item in self._recent_emotes
            if item.insert_text.lower() != emote.insert_text.lower()
            and not (item.name.lower() == emote.name.lower() and item.source == emote.source)
        ]
        filtered.insert(0, emote)
        self._recent_emotes = filtered[: self.RECENT_EMOTES_STORE_MAX]
        self._save_recent_emotes(plat, self._recent_emotes)
        self._render_recent_emotes_strip()
        if self._emote_picker_open and hasattr(self, "chat_emote_search_entry"):
            if not self.chat_emote_search_entry.get().strip():
                self._render_emote_picker_contents()

    def _third_party_emote_items(self) -> list[ChatEmoteItem]:
        emap = getattr(self, "_channel_third_party_emotes", None) or {}
        return [
            ChatEmoteItem(
                name=name,
                insert_text=name,
                image_url=url,
                source="third_party",
            )
            for name, url in sorted(emap.items(), key=lambda kv: kv[0].lower())
            if name and url
        ]

    def _record_emotes_from_sent_text(self, text: str, platform: str) -> None:
        self._ensure_chat_overlay_state()
        clean = (text or "").strip()
        if not clean:
            return
        plat = (platform or "").strip().lower()
        lookup: dict[str, ChatEmoteItem] = {}
        for em in (
            list(self._channel_native_emotes.get("channel") or ())
            + list(self._channel_native_emotes.get("emojis") or ())
            + list(self._channel_native_emotes.get("global") or ())
            + self._third_party_emote_items()
            + list(self._recent_emotes)
        ):
            lookup.setdefault(em.insert_text, em)
            lookup.setdefault(em.name, em)

        matched: list[ChatEmoteItem] = []
        if plat == "kick":
            for m in _KICK_EMOTE_RE.finditer(clean):
                eid, ename = m.group(1), m.group(2)
                tok = f"[emote:{eid}:{ename}]"
                matched.append(
                    lookup.get(tok)
                    or ChatEmoteItem(
                        name=ename,
                        insert_text=tok,
                        image_url=f"https://files.kick.com/emotes/{eid}/fullsize",
                        source="channel",
                        emote_id=eid,
                    )
                )
        for word in clean.split():
            if _KICK_EMOTE_RE.fullmatch(word):
                continue
            item = lookup.get(word)
            if item is not None:
                matched.append(item)

        for item in matched:
            self._record_recent_emote(item, platform=plat)

    def _get_recent_strip_emotes(self, max_count: int | None = None) -> list[ChatEmoteItem]:
        self._ensure_chat_overlay_state()
        limit = max(1, int(max_count or self.RECENT_EMOTES_STRIP_MAX))
        result: list[ChatEmoteItem] = []
        seen: set[str] = set()

        def _append_unique(pool: Sequence[ChatEmoteItem]) -> None:
            for item in pool:
                key = item.insert_text.lower()
                if key in seen:
                    continue
                seen.add(key)
                result.append(item)
                if len(result) >= limit:
                    return

        _append_unique(self._recent_emotes)
        if len(result) < limit:
            _append_unique(self._channel_native_emotes.get("channel") or ())
        if len(result) < limit:
            _append_unique(self._channel_native_emotes.get("global") or ())
        if len(result) < limit:
            _append_unique(self._channel_native_emotes.get("emojis") or ())
        if len(result) < limit:
            _append_unique(self._third_party_emote_items())
        return result[:limit]

    @staticmethod
    def _emote_tab_specs() -> tuple[tuple[str, str], ...]:
        return (
            ("all", t("chat.emotes_all")),
            ("channel", t("chat.emotes_channel_short")),
            ("global", t("chat.emotes_global")),
            ("emojis", t("chat.emotes_emojis")),
            ("third_party", "7TV+"),
        )

    def _style_emote_picker_tabs(
        self,
        palette: ThemePalette | None = None,
        colors: dict[str, str] | None = None,
    ) -> None:
        self._ensure_chat_overlay_state()
        p = palette or self.theme_manager.current
        cols = colors or _overlay_card_colors(p)
        active = self._emote_picker_tab
        for tab_id, lbl_txt in self._emote_tab_specs():
            btn = self._emote_tab_buttons.get(tab_id)
            if btn is None or not btn.winfo_exists():
                continue
            is_sel = tab_id == active
            btn.configure(
                text=lbl_txt,
                fg_color=cols["tile_hover"] if is_sel else "transparent",
                hover_color=cols["tile_hover"],
                text_color=p.text_primary if is_sel else p.text_secondary,
            )

    def _select_emote_picker_tab(self, tab_id: str) -> None:
        self._ensure_chat_overlay_state()
        if tab_id not in {"all", "channel", "global", "emojis", "third_party"}:
            return
        self._emote_picker_tab = tab_id
        self._style_emote_picker_tabs()
        if self._emote_picker_open:
            self._render_emote_picker_contents()

    def _fetch_channel_native_emotes_async(self, channel: ChannelInfo) -> None:
        self._ensure_chat_overlay_state()
        provider = self.app.registry.get(channel.platform)
        self._channel_native_emotes_seq += 1
        native_seq = self._channel_native_emotes_seq
        native_getter = getattr(provider, "get_channel_emotes", None) if provider is not None else None
        if not callable(native_getter) or not channel.channel_slug:
            self._channel_native_emotes_loading = False
            return

        self._channel_native_emotes_loading = True
        pass_light = _supports_kwarg(native_getter, "is_light")
        is_light_now = bool(self.theme_manager.current.is_light)

        def _fetch_native_emotes_bg() -> None:
            try:
                if pass_light:
                    ndata = native_getter(channel.channel_slug, is_light=is_light_now) or {}
                else:
                    ndata = native_getter(channel.channel_slug) or {}
            except Exception as exc:
                _log.debug("Kanal emojileri alınamadı (%s): %s", channel.channel_slug, exc)
                ndata = {}
            self.app.call_ui(
                lambda d=ndata: self._on_channel_native_emotes_loaded(native_seq, d)
            )

        self.app.run_bg(_fetch_native_emotes_bg, name=f"ZenChanEmotes-{channel.channel_slug}")

    @staticmethod
    def _make_square_emote_pil(pil_img: Image.Image, target_px: int) -> Image.Image:
        sq = ImageOps.contain(
            pil_img.convert("RGBA"),
            (target_px, target_px),
            Image.Resampling.LANCZOS,
        )
        canvas = Image.new("RGBA", (target_px, target_px), (0, 0, 0, 0))
        off_x = (target_px - sq.width) // 2
        off_y = (target_px - sq.height) // 2
        canvas.alpha_composite(sq, (off_x, off_y))
        return canvas

    def _render_recent_emotes_strip(self) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_recent_emotes_row") or not self.chat_recent_emotes_row.winfo_exists():
            return
        for w in self._emote_strip_widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self._emote_strip_widgets.clear()
        self._emote_strip_ctk_refs.clear()
        self._emote_strip_gen += 1
        gen = self._emote_strip_gen

        for c in range(self.RECENT_EMOTES_STRIP_MAX + 1):
            self.chat_recent_emotes_row.grid_columnconfigure(c, weight=0, uniform="")

        items = self._get_recent_strip_emotes(self.RECENT_EMOTES_STRIP_MAX)
        if not items:
            return

        p = self.theme_manager.current
        colors = _overlay_card_colors(p)
        media = getattr(self, "_media", None)
        icon_px = 24

        for idx, em in enumerate(items):
            self.chat_recent_emotes_row.grid_columnconfigure(idx, weight=1, uniform="rem_strip")
            btn = ctk.CTkButton(
                self.chat_recent_emotes_row,
                width=30,
                height=30,
                corner_radius=8,
                border_width=0,
                fg_color="transparent",
                hover_color=colors["tile_hover"],
                text=ellipsize(em.name, 4),
                text_color=p.text_muted,
                font=ctk.CTkFont(family=FONT_FAMILY, size=10),
                command=lambda item=em: self._insert_emote_into_input(item),
            )
            btn.grid(row=0, column=idx, sticky="n")
            self._emote_strip_widgets.append(btn)
            try:
                attach_tooltip(btn, lambda n=em.name: n, self.theme_manager)
            except Exception:
                pass

            if media is not None and em.image_url:
                cached_pil = media.get_cached_pil(em.image_url, check_disk=False)
                if cached_pil is not None:
                    sq = self._make_square_emote_pil(cached_pil, icon_px)
                    cimg = media.wrap_pil_ctk(("emote_strip", em.image_url, icon_px), sq, (icon_px, icon_px))
                    self._emote_strip_ctk_refs.append(cimg)
                    btn.configure(text="", image=cimg)
                else:
                    def _on_loaded(
                        pil_img: Any,
                        target_btn: ctk.CTkButton = btn,
                        url: str = em.image_url,
                        cur_gen: int = gen,
                    ) -> None:
                        if pil_img is None:
                            return
                        def _apply() -> None:
                            if cur_gen != self._emote_strip_gen or not target_btn.winfo_exists():
                                return
                            sq_pil = self._make_square_emote_pil(pil_img, icon_px)
                            ctk_im = media.wrap_pil_ctk(
                                ("emote_strip", url, icon_px),
                                sq_pil,
                                (icon_px, icon_px),
                            )
                            self._emote_strip_ctk_refs.append(ctk_im)
                            target_btn.configure(text="", image=ctk_im)
                        self.app.call_ui(_apply)

                    media.fetch_pil_async(em.image_url, _on_loaded)

    def _insert_emote_into_input(self, emote: ChatEmoteItem) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_input_entry") or not self.chat_input_entry.winfo_exists():
            return
        self.chat_input_entry.focus_set()
        cur = self.chat_input_entry.get()
        try:
            pos = int(self.chat_input_entry._entry.index("insert"))
        except Exception:
            pos = len(cur)
        pos = max(0, min(len(cur), pos))
        needs_lead_space = pos > 0 and not cur[pos - 1].isspace()
        snippet = (" " if needs_lead_space else "") + emote.insert_text + " "
        self.chat_input_entry.insert(pos, snippet)
        try:
            self.chat_input_entry._entry.icursor(pos + len(snippet))
        except Exception:
            pass
        self._record_recent_emote(emote)

    def _toggle_emote_picker(self) -> None:
        self._ensure_chat_overlay_state()
        if self._emote_picker_open:
            self._close_emote_picker()
        else:
            self._open_emote_picker()

    def _open_emote_picker(self) -> None:
        self._ensure_chat_overlay_state()
        if not hasattr(self, "chat_emote_picker") or not self.chat_emote_picker.winfo_exists():
            return
        if not self._is_chat_input_enabled() or bool(getattr(self, "_is_vod_playing", False)):
            return
        ch = self._chat_target_channel
        if ch is None:
            return
        self._emote_picker_open = True
        if not any(self._channel_native_emotes.values()) and not self._channel_native_emotes_loading:
            self._fetch_channel_native_emotes_async(ch)
        for tab_id, lbl_txt in self._emote_tab_specs():
            btn = self._emote_tab_buttons.get(tab_id)
            if btn is not None and btn.winfo_exists():
                btn.configure(text=lbl_txt)
        self._style_emote_picker_tabs()
        self.chat_emote_search_entry.configure(placeholder_text=t("chat.emotes_search"))
        self.chat_emote_search_entry.delete(0, "end")
        bar_h = max(
            95,
            int(self.chat_input_bar.winfo_reqheight() or 0),
            int(self.chat_input_bar.winfo_height() or 0),
        )
        panel_w = int(self.chat_panel.winfo_width() or 0)
        if panel_w < 160:
            panel_w = 340
        picker_w = max(220, panel_w - 17)
        picker_h = min(360, max(210, int(self.chat_panel.winfo_height() or 540) - bar_h - 48))
        self.chat_emote_picker.configure(width=picker_w, height=picker_h)
        self.chat_emote_picker.place(
            x=9,
            rely=1.0,
            y=-(bar_h + 6),
            anchor="sw",
        )
        self.chat_emote_picker.lift()
        self._render_emote_picker_contents()
        self.chat_emote_search_entry.focus_set()

    def _close_emote_picker(self) -> None:
        self._ensure_chat_overlay_state()
        self._emote_picker_open = False
        self._emote_picker_gen += 1
        if self._emote_picker_search_after_id:
            try:
                self.after_cancel(self._emote_picker_search_after_id)
            except Exception:
                pass
            self._emote_picker_search_after_id = None
        if hasattr(self, "chat_emote_picker") and self.chat_emote_picker.winfo_exists():
            self.chat_emote_picker.place_forget()
        self._emote_picker_photo_refs.clear()

    def _schedule_emote_picker_render(self) -> None:
        self._ensure_chat_overlay_state()
        if self._emote_picker_search_after_id:
            try:
                self.after_cancel(self._emote_picker_search_after_id)
            except Exception:
                pass
        self._emote_picker_search_after_id = self.after(
            120,
            lambda: self.winfo_exists() and self._emote_picker_open and self._render_emote_picker_contents(),
        )

    def _render_emote_picker_contents(self) -> None:
        self._ensure_chat_overlay_state()
        self._emote_picker_search_after_id = None
        if not hasattr(self, "chat_emote_scroll") or not self.chat_emote_scroll.winfo_exists():
            return
        for child in list(self.chat_emote_scroll.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._emote_picker_photo_refs.clear()
        self._emote_picker_gen += 1
        gen = self._emote_picker_gen

        scroll_canvas = getattr(self.chat_emote_scroll, "_parent_canvas", None)
        if scroll_canvas is not None:
            try:
                scroll_canvas.yview_moveto(0.0)
            except Exception:
                pass

        p = self.theme_manager.current
        colors = _overlay_card_colors(p)
        query = (
            self.chat_emote_search_entry.get().strip().lower()
            if hasattr(self, "chat_emote_search_entry") and self.chat_emote_search_entry.winfo_exists()
            else ""
        )

        chan_items = list(self._channel_native_emotes.get("channel") or ())
        global_only = list(self._channel_native_emotes.get("global") or ())
        emoji_only = list(self._channel_native_emotes.get("emojis") or ())
        tp_items = self._third_party_emote_items()

        sections: list[tuple[str, list[ChatEmoteItem]]] = []
        if query:
            matches: list[ChatEmoteItem] = []
            seen_q: set[str] = set()
            for item in list(self._recent_emotes) + chan_items + global_only + emoji_only + tp_items:
                if query in item.name.lower() and item.insert_text.lower() not in seen_q:
                    seen_q.add(item.insert_text.lower())
                    matches.append(item)
                    if len(matches) >= 120:
                        break
            if matches:
                sections.append(("", matches))
        else:
            tab = self._emote_picker_tab
            if tab == "channel":
                if chan_items:
                    sections.append((t("chat.emotes_channel"), chan_items[:300]))
            elif tab == "global":
                if global_only:
                    sections.append((t("chat.emotes_global"), global_only[:300]))
            elif tab == "emojis":
                if emoji_only:
                    sections.append((t("chat.emotes_emojis"), emoji_only[:300]))
            elif tab == "third_party":
                if tp_items:
                    sections.append((t("chat.emotes_third_party"), tp_items[:360]))
            else:
                if self._recent_emotes:
                    sections.append((t("chat.emotes_recent"), list(self._recent_emotes[:24])))
                if chan_items:
                    sections.append((t("chat.emotes_channel"), chan_items[:180]))
                if global_only:
                    sections.append((t("chat.emotes_global"), global_only))
                if emoji_only:
                    sections.append((t("chat.emotes_emojis"), emoji_only))
                if tp_items:
                    sections.append((t("chat.emotes_third_party"), tp_items[:120]))

        if not sections:
            msg = t("chat.emotes_loading") if self._channel_native_emotes_loading else t("chat.emotes_empty")
            ctk.CTkLabel(
                self.chat_emote_scroll,
                text=msg,
                text_color=p.text_muted,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            ).pack(pady=24)
            return

        media = getattr(self, "_media", None)
        icon_px = 26
        cols = 6
        local_photos: dict[str, ImageTk.PhotoImage] = {}

        for title_txt, items in sections:
            if title_txt:
                ctk.CTkLabel(
                    self.chat_emote_scroll,
                    text=title_txt,
                    anchor="w",
                    text_color=p.text_secondary,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                ).pack(fill="x", padx=6, pady=(6, 3))

            grid_frame = ctk.CTkFrame(self.chat_emote_scroll, fg_color="transparent")
            grid_frame.pack(fill="x", padx=4, pady=(0, 4))
            for col_i in range(cols):
                grid_frame.grid_columnconfigure(col_i, weight=1, uniform="ep_grid")

            for idx, em in enumerate(items):
                r_i, c_i = divmod(idx, cols)
                lbl = tk.Label(
                    grid_frame,
                    text=ellipsize(em.name, 4),
                    bg=colors["card_bg"],
                    fg=p.text_muted,
                    cursor="hand2",
                    font=(FONT_FAMILY, scaled_tk_font_px(self, 9, min_px=9)),
                    padx=4,
                    pady=4,
                )
                lbl.grid(row=r_i, column=c_i, padx=2, pady=2, sticky="nsew")
                lbl.bind("<Enter>", lambda _e, w=lbl, hc=colors["tile_hover"]: w.configure(bg=hc))
                lbl.bind("<Leave>", lambda _e, w=lbl, bc=colors["card_bg"]: w.configure(bg=bc))
                lbl.bind("<Button-1>", lambda _e, item=em: self._insert_emote_into_input(item))
                try:
                    attach_tooltip(lbl, lambda n=em.name: n, self.theme_manager)
                except Exception:
                    pass

                if media is not None and em.image_url:
                    photo = local_photos.get(em.image_url)
                    if photo is None:
                        cached_pil = media.get_cached_pil(em.image_url, check_disk=False)
                        if cached_pil is not None:
                            sq = self._make_square_emote_pil(cached_pil, icon_px)
                            photo = ImageTk.PhotoImage(sq, master=lbl)
                            local_photos[em.image_url] = photo
                            self._emote_picker_photo_refs.append(photo)
                    if photo is not None:
                        lbl.configure(text="", image=photo)
                    else:
                        def _on_pick_img(
                            pil_img: Any,
                            target_lbl: tk.Label = lbl,
                            url: str = em.image_url,
                            cur_gen: int = gen,
                        ) -> None:
                            if pil_img is None:
                                return
                            def _apply() -> None:
                                if cur_gen != self._emote_picker_gen or not target_lbl.winfo_exists():
                                    return
                                ph = local_photos.get(url)
                                if ph is None:
                                    sq_pil = self._make_square_emote_pil(pil_img, icon_px)
                                    ph = ImageTk.PhotoImage(sq_pil, master=target_lbl)
                                    local_photos[url] = ph
                                    self._emote_picker_photo_refs.append(ph)
                                target_lbl.configure(text="", image=ph)
                            self.app.call_ui(_apply)

                        media.fetch_pil_async(em.image_url, _on_pick_img)

    def _submit_chat_input(self) -> None:
        self._ensure_chat_overlay_state()
        if (
            self._chat_sending
            or not self._is_chat_input_enabled()
            or bool(getattr(self, "_is_vod_playing", False))
            or self._chat_target_channel is None
            or not hasattr(self, "chat_input_entry")
        ):
            return

        ch = self._chat_target_channel
        raw_text = self.chat_input_entry.get().replace("\r", " ").replace("\n", " ").strip()
        if not raw_text:
            return
        if len(raw_text) > 500:
            self._set_composer_feedback(t("error.chat_too_long"), is_error=True)
            return

        plat = ch.platform.strip().lower()
        sess_tok = self._get_session_token_for_platform(plat)
        if not sess_tok:
            self._sync_chat_composer_visibility()
            return

        provider = self.app.registry.get(plat)
        if provider is None:
            return

        self._close_emote_picker()
        self._record_emotes_from_sent_text(raw_text, plat)
        self._chat_sending = True
        self._set_composer_feedback("")
        self.chat_input_entry.delete(0, "end")
        handle = self._chat_handle

        def _finish(ok: bool, err: str) -> None:
            if not self.winfo_exists():
                return
            self._chat_sending = False
            if not ok:
                if not self.chat_input_entry.get().strip():
                    self.chat_input_entry.insert(0, raw_text)
                self._set_composer_feedback(err or t("error.chat_send_failed"), is_error=True)

        def _worker() -> None:
            try:
                if plat == "kick" and hasattr(provider, "send_chat_message_with_session"):
                    ok, err = provider.send_chat_message_with_session(ch, raw_text, sess_tok)
                elif handle is not None:
                    ok, err = handle.send_message(raw_text)
                else:
                    ok, err = False, t("error.chat_not_ready")
            except Exception as exc:
                ok, err = False, str(exc)[:100]
            self.app.call_ui(lambda res_ok=ok, res_err=err: _finish(res_ok, res_err))

        self.app.run_bg(_worker, name=f"ZenChatSend-{plat}")

    def on_chat_session_token_changed(self, platform: str) -> None:
        """Ayarlar'da oturum anahtarı güncellendiğinde sohbet yazma kutusunu ve Twitch IRC kimliğini yeniler."""
        self._ensure_chat_overlay_state()
        if not self.winfo_exists():
            return
        self._sync_chat_composer_visibility()
        plat = (platform or "").strip().lower()
        ch = self._chat_target_channel
        if (
            plat == "twitch"
            and ch is not None
            and ch.platform.strip().lower() == "twitch"
            and not bool(getattr(self, "_is_vod_playing", False))
        ):
            self._connect_chat_for(ch, None)

    def _on_chat_yscroll(self, _first: str, last: str) -> None:
        try:
            at_bottom = float(last) >= 0.975
            self._chat_auto_scroll = at_bottom
            if at_bottom:
                self.new_msgs_btn.place_forget()
        except ValueError:
            pass

    def _on_chat_mousewheel(self, _event: tk.Event) -> None:
        self.after(20, self._check_chat_scroll_position)

    def _check_chat_scroll_position(self) -> None:
        try:
            _, last = self.chat_text.yview()
            self._chat_auto_scroll = float(last) >= 0.975
            if self._chat_auto_scroll:
                self.new_msgs_btn.place_forget()
        except Exception as exc:
            _log.debug("Sohbet kaydırma konumu okunamadı: %s", exc)

    def _resume_chat_autoscroll(self) -> None:
        self._chat_auto_scroll = True
        self.chat_text.see("end")
        self.new_msgs_btn.place_forget()

    def _adjust_chat_font(self, delta: int) -> None:
        self._chat_font_size = max(9, min(18, self._chat_font_size + delta))
        self._configure_chat_tags(self.theme_manager.current)

    def _configure_chat_tags(self, palette: ThemePalette) -> None:
        base_px = scaled_tk_font_px(self, max(11, self._chat_font_size + 2), min_px=11)
        small_px = scaled_tk_font_px(self, max(10, self._chat_font_size + 1), min_px=10)
        self.chat_text.configure(
            bg=palette.chat_bg,
            fg=palette.text_primary,
            insertbackground=palette.text_primary,
            selectbackground=palette.surface_alt,
            selectforeground=palette.text_primary,
            font=(FONT_FAMILY, base_px),
        )
        self.chat_text.tag_configure(
            "ts_tag",
            foreground=palette.text_muted,
            font=("Consolas", small_px),
        )
        self.chat_text.tag_configure(
            "badge_tag",
            foreground=palette.accent if not palette.is_light else palette.text_secondary,
            font=(FONT_FAMILY, small_px, "bold"),
        )
        self.chat_text.tag_configure(
            "body_tag",
            foreground=palette.text_primary,
            font=(FONT_FAMILY, base_px),
        )
        self.chat_text.tag_configure(
            "sys_tag",
            foreground=palette.text_muted,
            font=(FONT_FAMILY, small_px, "italic"),
        )
        self.chat_text.tag_configure(
            "del_tag",
            foreground=palette.text_muted,
            overstrike=1,
            font=(FONT_FAMILY, base_px),
        )
        for color_tag, raw_color in self._chat_raw_colors.items():
            self.chat_text.tag_configure(
                color_tag,
                foreground=_ensure_readable_name_color(raw_color, palette.is_light),
                font=(FONT_FAMILY, base_px, "bold"),
            )

    def _get_badge_photo(self, kind: str, px: int, platform: str) -> Any:
        plat = "twitch" if platform == "twitch" else "kick"
        key = (kind, px, plat)
        photo = self._badge_photos.get(key)
        if photo is None:
            try:
                photo = ImageTk.PhotoImage(
                    _render_chat_badge_pil(kind, px, plat), master=self.chat_text
                )
            except Exception as exc:
                _log.debug("Sohbet rozet görseli oluşturulamadı (%s): %s", kind, exc)
                return None
            self._badge_photos[key] = photo
        return photo

    def toggle_chat_panel(self) -> None:
        if self._fs_helper.active:
            self._toggle_fullscreen_chat()
            return
        if self._theater_mode:
            self._theater_chat_open = not self._theater_chat_open
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)
            return
        self._chat_open = not self._chat_open
        if self.app.current_prefs is not None and not self._fs_helper.active:
            self.app.current_prefs.chat_open = self._chat_open
            self.app.save_user_preferences(self.app.current_prefs, sync_player=False)
        self._apply_pane_visibility()
        self._style_mode_buttons(self.theme_manager.current)
