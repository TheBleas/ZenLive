"""Çoklu yayın sekmeleri veri modeli ve sekme yaşam döngüsü yöneticisi (_TabsMixin)."""

from __future__ import annotations

import json
import logging
import re
import time
import tkinter as tk
from dataclasses import dataclass, field
from typing import Any

import customtkinter as ctk

from assets.logo_assets import get_live_dot_icon, get_platform_logo, get_platform_wordmark, get_text_glow
from core.config import BOOST_STEPS, QUALITY_PRESETS, get_upscale_options_for_monitor, resolve_upscale_profile
from core.i18n import t, translate_upscale_profile_name
from core.models import ChannelInfo, LiveDvrInfo, StreamResult, VodInfo
from core.player import PlayerState, ZenLivePlayer, compute_mpv_cache_limits
from themes.theme_manager import ThemePalette
from ui.widgets import FONT_FAMILY, _lerp_hex, ellipsize, format_viewers

__all__ = ["_StreamTab", "_TabsMixin"]

_log = logging.getLogger(__name__)


def _tab_bar_colors(palette: ThemePalette) -> dict[str, Any]:
    """Sekme kutusu zeminini ve seçili sekmenin parlayan yazı renklerini döner."""
    if palette.id == "oled_black":
        return {
            "box": "#0A0A0B",
            "hover": "#141416",
            "idle_text": "#7C7C85",
            "active_text": "#FFFFFF",
            "glow": "#FFFFFF",
            "glow_strength": 0.62,
        }
    if palette.is_light:
        return {
            "box": _lerp_hex(palette.topbar, palette.text_primary, 0.06),
            "hover": _lerp_hex(palette.topbar, palette.text_primary, 0.11),
            "idle_text": palette.text_muted,
            "active_text": _lerp_hex(palette.text_primary, "#000000", 0.40),
            "glow": palette.accent,
            "glow_strength": 0.34,
        }
    return {
        "box": _lerp_hex(palette.topbar, "#000000", 0.32),
        "hover": _lerp_hex(palette.topbar, palette.text_primary, 0.06),
        "idle_text": palette.text_muted,
        "active_text": _lerp_hex(palette.text_primary, "#FFFFFF", 0.65),
        "glow": palette.border_focus,
        "glow_strength": 0.62,
    }


@dataclass
class _StreamTab:
    """Açık bir canlı yayın, VOD veya VOD listesi sekmesinin durumunu tutar.

    VOD listesi sekmelerinde ``is_vod_list`` ve ``is_vod`` True, ``vod`` None olur; bu sekmelerin
    oynatıcısı ve video yüzeyi yoktur.
    """

    tab_id: str
    platform: str
    channel: ChannelInfo | None
    vod: VodInfo | None
    is_vod: bool
    title: str
    resume_position: float = 0.0
    quality: str = "En iyi"
    speed: float = 1.0
    surface: tk.Frame | None = None
    player: ZenLivePlayer | None = None
    latest_state: PlayerState = field(default_factory=PlayerState)
    resolved_url: str = ""
    resolved_ref: str = ""
    raw_stream_url: str = ""
    available_qualities: list[tuple[str, str]] = field(default_factory=list)
    qualities_seq: int = 0
    started: bool = False
    loading: bool = False
    error_msg: str = ""
    req_seq: int = 0
    reconnect_attempts: int = 0
    dvr_info: LiveDvrInfo | None = None
    dvr_mode: bool = False
    dvr_probe_seq: int = 0
    dvr_probing: bool = False
    dvr_probe_tries: int = 0
    dvr_probe_at: float = 0.0
    dvr_open_failures: int = 0
    dvr_transitioning: bool = False
    dvr_target_pos: float = 0.0
    dvr_resolved_url: str = ""
    dvr_resolved_ref: str = ""
    dvr_raw_url: str = ""
    dvr_resolved_quality: str = ""
    dvr_entered_at: float = 0.0
    dvr_last_pos: float = 0.0
    dvr_eof_recoveries: int = 0
    dvr_prefetch: dict[str, Any] | None = None
    live_warm_seq: int = 0
    live_warm_until: float = 0.0
    live_warm_quality: str = ""
    seek_hold_until: float = 0.0
    seek_hold_pos: float = 0.0
    bg_paused_live: bool = False
    is_vod_list: bool = False
    vod_items: list[VodInfo] | None = None
    vod_items_loading: bool = False
    vod_items_seq: int = 0
    origin_channel: ChannelInfo | None = None


class _TabsMixin:
    """PlayerView çoklu yayın sekmeleri, kalite/hız ve akış çözümleme metotları."""

    _TAB_DRAG_THRESHOLD_PX: int = 7
    _TAB_PILL_GAP: int = 6
    _TAB_IDLE_H: int = 32
    _TAB_IDLE_Y: int = 4
    _TAB_DRAG_EXTRA_W: int = 8
    _TAB_DRAG_EXTRA_H: int = 4
    _TAB_ANIM_FRAME_MS: int = 16
    _TAB_SLIDE_EASE: float = 0.28
    _TAB_SCALE_UP_EASE: float = 0.36
    _TAB_SCALE_DOWN_EASE: float = 0.28
    _TAB_SLOT_START_X: float = 4.0
    _TAB_SWAP_HYSTERESIS_PX: float = 4.0

    @staticmethod
    def _make_tab_id(
        platform: str,
        channel: ChannelInfo | None,
        vod: VodInfo | None,
        *,
        vod_list: bool = False,
    ) -> str:
        plat = (platform or "kick").strip().lower()
        if vod_list:
            return f"vods:{plat}:{(channel.channel_slug if channel else '').strip().lower()}"
        if vod is not None:
            key = (vod.vod_id or vod.url or "vod").strip()
            return f"vod:{plat}:{key}"
        slug = (channel.channel_slug if channel else "stream").strip().lower()
        return f"live:{plat}:{slug}"

    def _saved_tabs_state_key(self, user_id: int) -> str:
        return f"saved_stream_tabs_user_{user_id}"

    def _serialize_stream_tabs(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for tab in self._stream_tabs[: self.MAX_STREAM_TABS]:
            entry: dict[str, Any] = {
                "tab_id": tab.tab_id,
                "platform": tab.platform,
                "is_vod": bool(tab.is_vod),
                "is_vod_list": bool(tab.is_vod_list),
                "title": tab.title,
                "quality": tab.quality,
                "speed": float(tab.speed or 1.0),
                "resume_position": float(tab.resume_position or 0.0),
            }
            if tab.channel is not None:
                entry["channel"] = {
                    "platform": tab.channel.platform,
                    "channel_slug": tab.channel.channel_slug,
                    "display_name": tab.channel.display_name,
                    "platform_channel_id": tab.channel.platform_channel_id,
                    "chatroom_id": tab.channel.chatroom_id,
                    "avatar_url": tab.channel.avatar_url,
                    "category": tab.channel.category,
                    "stream_title": tab.channel.stream_title,
                }
            if tab.vod is not None:
                entry["vod"] = {
                    "platform": tab.vod.platform,
                    "vod_id": tab.vod.vod_id,
                    "channel_slug": tab.vod.channel_slug,
                    "title": tab.vod.title,
                    "url": tab.vod.url,
                    "duration_seconds": float(tab.vod.duration_seconds or 0.0),
                    "thumbnail_url": tab.vod.thumbnail_url,
                    "published_at": tab.vod.published_at,
                    "resume_position": float(tab.resume_position or tab.vod.resume_position or 0.0),
                }
            items.append(entry)
        return items

    def _persist_stream_tabs(self, *, sync: bool = False) -> None:
        user = self.app.current_user
        if user is None:
            return
        if self._restored_tabs_for_user_id != user.id and not self._stream_tabs:
            return
        key = self._saved_tabs_state_key(user.id)
        payload = json.dumps(
            {
                "active_tab_id": self._active_tab_id,
                "tabs": self._serialize_stream_tabs(),
            },
            ensure_ascii=False,
        )
        if sync:
            try:
                self.app.db.set_app_state(key, payload)
            except Exception as exc:
                _log.debug("Açık yayın sekmeleri kaydedilemedi: %s", exc)
        else:
            self.app.run_bg(
                lambda k=key, v=payload: self.app.db.set_app_state(k, v),
                name="ZenSaveTabs",
            )

    def _restore_saved_stream_tabs_if_needed(self) -> None:
        user = self.app.current_user
        if user is None or self._restored_tabs_for_user_id == user.id:
            return
        self._restored_tabs_for_user_id = user.id

        try:
            raw = self.app.db.get_app_state(self._saved_tabs_state_key(user.id))
        except Exception as exc:
            _log.debug("Kayıtlı sekmeler veritabanından okunamadı: %s", exc)
            raw = None
        if not raw:
            return

        try:
            data = json.loads(raw)
        except Exception as exc:
            _log.debug("Kayıtlı sekme JSON verisi ayrıştırılamadı: %s", exc)
            return

        raw_tabs = data.get("tabs") if isinstance(data, dict) else None
        if not isinstance(raw_tabs, list) or not raw_tabs:
            return

        existing_ids = {t.tab_id for t in self._stream_tabs}
        restored_any = False

        for item in raw_tabs:
            if len(self._stream_tabs) >= self.MAX_STREAM_TABS:
                break
            if not isinstance(item, dict):
                continue
            plat = str(item.get("platform") or "kick").strip().lower()
            is_vod_list = bool(item.get("is_vod_list", False))
            is_vod = bool(item.get("is_vod", False)) or is_vod_list

            ch_obj: ChannelInfo | None = None
            raw_ch = item.get("channel")
            if isinstance(raw_ch, dict):
                slug = str(raw_ch.get("channel_slug") or "").strip().lower()
                ch_plat = str(raw_ch.get("platform") or plat).strip().lower()
                if slug:
                    db_ch = self.app.db.get_channel(user.id, ch_plat, slug)
                    ch_obj = db_ch or ChannelInfo(
                        platform=ch_plat,
                        channel_slug=slug,
                        display_name=str(raw_ch.get("display_name") or slug),
                        platform_channel_id=raw_ch.get("platform_channel_id"),
                        chatroom_id=raw_ch.get("chatroom_id"),
                        avatar_url=raw_ch.get("avatar_url"),
                        category=str(raw_ch.get("category") or ""),
                        stream_title=str(raw_ch.get("stream_title") or ""),
                    )

            vod_obj: VodInfo | None = None
            raw_vod = item.get("vod")
            if is_vod and isinstance(raw_vod, dict):
                vod_id = str(raw_vod.get("vod_id") or "").strip()
                vod_url = str(raw_vod.get("url") or "").strip()
                if vod_id or vod_url:
                    vod_plat = str(raw_vod.get("platform") or plat).strip().lower()
                    vod_slug = str(raw_vod.get("channel_slug") or (ch_obj.channel_slug if ch_obj else "")).strip().lower()
                    resume_pos = float(raw_vod.get("resume_position") or item.get("resume_position") or 0.0)
                    if vod_id:
                        try:
                            saved_pos = self.app.db.get_vod_position(user.id, vod_plat, vod_id)
                            if saved_pos > 5.0:
                                resume_pos = saved_pos
                        except Exception as exc:
                            _log.debug("VOD konumu geri yüklenemedi: %s", exc)
                    vod_obj = VodInfo(
                        platform=vod_plat,
                        vod_id=vod_id,
                        channel_slug=vod_slug,
                        title=str(raw_vod.get("title") or item.get("title") or vod_id or "VOD"),
                        url=vod_url,
                        duration_seconds=float(raw_vod.get("duration_seconds") or 0.0),
                        thumbnail_url=raw_vod.get("thumbnail_url"),
                        published_at=str(raw_vod.get("published_at") or ""),
                        resume_position=resume_pos,
                    )

            if vod_obj is None and ch_obj is None:
                continue
            if is_vod_list and ch_obj is None:
                continue

            tab_id = str(item.get("tab_id") or self._make_tab_id(plat, ch_obj, vod_obj, vod_list=is_vod_list))
            if tab_id in existing_ids:
                continue

            title = (
                str(item.get("title") or "")
                or (vod_obj.title if vod_obj is not None else "")
                or (ch_obj.display_name if ch_obj is not None else t("player.tab_fallback"))
            )
            quality = str(item.get("quality") or self._current_quality)
            if quality not in QUALITY_PRESETS:
                quality = self._current_quality
            try:
                speed = float(item.get("speed") or 1.0)
            except (TypeError, ValueError):
                speed = 1.0
            resume_pos = float(
                item.get("resume_position")
                or (vod_obj.resume_position if vod_obj is not None else 0.0)
                or 0.0
            )

            tab = _StreamTab(
                tab_id=tab_id,
                platform=plat,
                channel=ch_obj,
                vod=vod_obj,
                is_vod=is_vod,
                title=title,
                resume_position=resume_pos,
                quality=quality,
                speed=speed,
                is_vod_list=is_vod_list,
            )
            self._stream_tabs.append(tab)
            existing_ids.add(tab_id)
            restored_any = True

        if restored_any:
            self._render_stream_tabs()
            self._apply_pane_visibility()

    def _save_active_tab_state(self) -> None:
        if not self._active_tab_id:
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is None or tab.is_vod_list:
            return
        tab.quality = self._current_quality
        tab.speed = self._current_speed
        if tab.is_vod:
            with self._state_lock:
                pos = float(self._latest_state.position or 0.0)
            if pos > 1.0:
                tab.resume_position = pos
                if tab.vod is not None:
                    tab.vod.resume_position = pos
            self.save_current_vod_position()

    def _upsert_stream_tab(
        self,
        platform: str,
        channel: ChannelInfo | None,
        vod: VodInfo | None,
        activate: bool = True,
        *,
        replace_active: bool = False,
        vod_list: bool = False,
    ) -> _StreamTab:
        """Sekmeyi bulur veya oluşturur.

        ``replace_active`` verilirse ve hedef zaten açık değilse, yeni sekme etkin sekmenin yerine geçer.
        """
        plat = (platform or "kick").strip().lower()
        is_vod = vod is not None or vod_list
        tab_id = self._make_tab_id(plat, channel, vod, vod_list=vod_list)
        title = (
            (vod.title or f"@{vod.channel_slug}" or "VOD")
            if vod is not None
            else (channel.display_name if channel is not None else t("player.tab_fallback"))
        )
        existing = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if existing is not None:
            existing.platform = plat
            if channel is not None:
                existing.channel = channel
            if vod is not None:
                existing.vod = vod
            existing.title = title
            if activate:
                self._active_tab_id = existing.tab_id
            self._render_stream_tabs()
            self._apply_pane_visibility()
            self._persist_stream_tabs()
            return existing

        insert_at = len(self._stream_tabs)
        if replace_active and self._active_tab_id is not None:
            old_idx = next(
                (i for i, t in enumerate(self._stream_tabs) if t.tab_id == self._active_tab_id),
                -1,
            )
            if old_idx >= 0:
                replaced = self._stream_tabs.pop(old_idx)
                self._active_tab_id = None
                self.player = None
                self._dispose_tab(replaced, sync=False)
                insert_at = old_idx

        if len(self._stream_tabs) >= self.MAX_STREAM_TABS:
            drop_idx = next(
                (i for i, t in enumerate(self._stream_tabs) if t.tab_id != self._active_tab_id),
                0,
            )
            dropped = self._stream_tabs.pop(drop_idx)
            self._dispose_tab(dropped, sync=False)
            insert_at = len(self._stream_tabs)

        tab = _StreamTab(
            tab_id=tab_id,
            platform=plat,
            channel=channel,
            vod=vod,
            is_vod=is_vod,
            title=title,
            resume_position=float(vod.resume_position or 0.0) if vod is not None else 0.0,
            quality=self._current_quality,
            speed=self._current_speed,
            is_vod_list=vod_list,
        )
        self._stream_tabs.insert(insert_at, tab)
        if activate:
            self._active_tab_id = tab.tab_id
        self._render_stream_tabs()
        self._apply_pane_visibility()
        self._persist_stream_tabs()
        return tab

    def open_channel_in_new_tab(self, channel: ChannelInfo) -> None:
        """Canlı kanalı mevcut yayını kesmeden yeni bir sekmede arka planda başlatır."""
        if self._active_tab_id is None:
            self.play_channel(channel)
            return

        tab_id = self._make_tab_id(channel.platform, channel, None)
        already_open = any(t.tab_id == tab_id for t in self._stream_tabs)
        tab = self._upsert_stream_tab(channel.platform, channel=channel, vod=None, activate=False)
        if not already_open or (not tab.started and not tab.loading):
            self._start_tab_playback(tab, is_active=False, start_pos=0.0)
        msg = (
            t("toast.already_open", name=channel.display_name)
            if already_open
            else t("toast.opened_new_tab", name=channel.display_name)
        )
        self.app.toast.show(msg, kind="info", duration_ms=2400)

    def open_vod_in_new_tab(self, vod: VodInfo) -> None:
        """VOD kaydını etkin sekmeyi değiştirmeden yeni bir sekmede arka planda başlatır."""
        user = self.app.current_user
        ch_obj: ChannelInfo | None = None
        if vod.channel_slug:
            found = (
                self.app.db.get_channel(user.id, vod.platform, vod.channel_slug)
                if user is not None
                else None
            )
            ch_obj = found or ChannelInfo(
                platform=vod.platform,
                channel_slug=vod.channel_slug,
                display_name=vod.channel_slug,
            )
        if user is not None and vod.vod_id:
            saved = self.app.db.get_vod_position(user.id, vod.platform, vod.vod_id)
            if saved > 5.0:
                vod.resume_position = saved

        if self._active_tab_id is None:
            self.play_vod(vod)
            return

        tab_id = self._make_tab_id(vod.platform, ch_obj, vod)
        already_open = any(t.tab_id == tab_id for t in self._stream_tabs)
        tab = self._upsert_stream_tab(vod.platform, channel=ch_obj, vod=vod, activate=False)
        if not already_open or (not tab.started and not tab.loading):
            self._start_tab_playback(tab, is_active=False, start_pos=float(vod.resume_position or 0.0))
        label = ellipsize(vod.title or vod.vod_id, 34)
        msg = (
            t("toast.already_open", name=label)
            if already_open
            else t("toast.opened_new_tab", name=label)
        )
        self.app.toast.show(msg, kind="info", duration_ms=2400)

    def _sync_platform_chrome_for_tab(self, platform_id: str) -> None:
        pid = (platform_id or "kick").strip().lower()
        if pid == self.platform_id:
            return
        self.platform_id = pid
        self.app.active_platform_id = pid
        self.app.topbar.set_navigation_state("player", pid)
        prov = self.app.registry.get(pid)
        disp = prov.platform_meta.display_name if prov else pid.capitalize()
        if pid in ("kick", "twitch"):
            self.sb_plat_logo.configure(image=get_platform_wordmark(pid, height=22))
            self.sb_plat_title.grid_remove()
        else:
            self.sb_plat_logo.configure(image=get_platform_logo(pid, size=22))
            self.sb_plat_title.configure(text=disp)
            self.sb_plat_title.grid(row=0, column=1, sticky="w")
        self._render_sidebar_channels(force=True)

    def _sync_vod_list_state(self, tab: _StreamTab | None) -> None:
        """Orta alanı ve yan paneli etkin sekmenin türüne (oynatıcı veya VOD listesi) göre eşitler."""
        is_list = bool(tab is not None and tab.is_vod_list)
        changed = is_list != bool(self._vod_panel_open)
        self._vod_panel_open = is_list
        self._vod_panel_channel = tab.channel if (is_list and tab is not None) else None
        self._sidebar_tab = "vods" if is_list else "live"
        if changed:
            styler = getattr(self, "_style_sidebar_tabs", None)
            if callable(styler):
                styler(self.theme_manager.current)
            self._apply_pane_visibility()
        elif is_list:
            header_fn = getattr(self, "_update_chat_channel_header", None)
            if callable(header_fn):
                header_fn()

    def switch_stream_tab(self, tab_id: str) -> None:
        """Açık yayın sekmelerinden birine yeniden yükleme olmadan anında geçiş yapar."""
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if tab is None:
            return
        if tab_id == self._active_tab_id:
            if tab.is_vod_list:
                return
            if not tab.started and not tab.loading and not tab.error_msg:
                start_pos = float(tab.resume_position or (tab.vod.resume_position if tab.vod else 0.0) or 0.0)
                self._start_tab_playback(tab, is_active=True, start_pos=start_pos)
            return

        prev_chat_key = getattr(self, "_chat_target_key", ("", ""))
        if not prev_chat_key[0] and self.active_channel is not None:
            prev_chat_key = (
                self.active_channel.key,
                self.active_vod.vod_id if self.active_vod is not None else "",
            )

        if tab.is_vod_list and self._fs_helper.active:
            self.exit_fullscreen()

        prev_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        self._save_active_tab_state()
        self._scrubbing = False
        self._cancel_video_pointer_gesture(restore_speed=True, immediate_hide=True)
        if prev_tab is not None:
            self._mute_tab_for_background(prev_tab)

        self._player_ui_cache.clear()
        self._active_tab_id = tab.tab_id
        self._current_quality = tab.quality
        self._current_speed = tab.speed
        self.platform_id = tab.platform
        self.active_channel = tab.channel
        self.active_vod = tab.vod
        self._is_vod_playing = tab.is_vod and not tab.is_vod_list
        self._user_stopped = False
        self.player = tab.player

        self._sync_vod_list_state(tab)
        self._sync_platform_chrome_for_tab(tab.platform)
        self._render_sidebar_channels()

        new_chat_key = (
            tab.channel.key if tab.channel is not None else "",
            tab.vod.vod_id if tab.vod is not None else "",
        )
        if new_chat_key != prev_chat_key and (tab.channel is not None or tab.vod is not None):
            ch_for_chat = tab.channel or ChannelInfo(
                platform=tab.platform,
                channel_slug=tab.vod.channel_slug if tab.vod else "",
                display_name=tab.vod.channel_slug if tab.vod else "",
            )
            self._connect_chat_for(channel=ch_for_chat, vod=tab.vod)

        if tab.is_vod_list:
            with self._state_lock:
                self._latest_state = PlayerState()
            self.app.update_window_title()
            self._show_vod_list_tab(tab)
        elif tab.started and tab.player is not None and tab.surface is not None:
            try:
                tab.surface.lift()
            except Exception:
                pass
            self._hide_overlay()
            self._apply_audio_and_video_for_active_tab(tab)
            tab.latest_state = tab.player.get_state()
            with self._state_lock:
                self._latest_state = tab.latest_state
            self._flush_player_state_ui()
            self._update_header_for_tab(tab)
        elif tab.loading:
            if tab.surface is not None:
                try:
                    tab.surface.lift()
                except Exception:
                    pass
            self._update_loading_ui_for_tab(tab)
        elif tab.error_msg:
            self._update_status_header(
                badge=t("player.status.offline"),
                dot_color=self.theme_manager.current.danger,
                title=tab.title,
                meta="",
            )
            self._show_overlay(title=t("player.overlay.failed_title"), desc=tab.error_msg, show_retry=True)
        else:
            start_pos = float(tab.resume_position or (tab.vod.resume_position if tab.vod else 0.0) or 0.0)
            self._start_tab_playback(tab, is_active=True, start_pos=start_pos)

        self._render_stream_tabs()
        self._persist_stream_tabs()

    def switch_stream_tab_relative(self, delta: int) -> None:
        if len(self._stream_tabs) <= 1:
            return
        cur_idx = next(
            (i for i, t in enumerate(self._stream_tabs) if t.tab_id == self._active_tab_id),
            0,
        )
        nxt_idx = (cur_idx + delta) % len(self._stream_tabs)
        self.switch_stream_tab(self._stream_tabs[nxt_idx].tab_id)

    def close_stream_tab(self, tab_id: str) -> None:
        """Belirtilen yayın sekmesini kapatır; aktifse komşu sekmeye geçer."""
        self._cancel_tab_drag_anim()
        idx = next((i for i, t in enumerate(self._stream_tabs) if t.tab_id == tab_id), -1)
        if idx < 0:
            return
        closing = self._stream_tabs.pop(idx)
        was_active = closing.tab_id == self._active_tab_id
        if was_active:
            self._cancel_video_pointer_gesture(restore_speed=False, immediate_hide=True)
        if was_active and closing.is_vod:
            self.save_current_vod_position()
        self._dispose_tab(closing, sync=False)
        self._rebalance_tab_cache_limits()
        if was_active:
            self.player = None
            if self._stream_tabs:
                nxt = self._stream_tabs[min(idx, len(self._stream_tabs) - 1)]
                self._active_tab_id = None
                self.switch_stream_tab(nxt.tab_id)
                return
            self._active_tab_id = None
            self._sync_vod_list_state(None)
            self.stop_playback_only(clear_tabs=False)
        self._render_stream_tabs()
        self._apply_pane_visibility()
        self._persist_stream_tabs()

    @staticmethod
    def _logical_px(widget: ctk.CTkBaseClass, raw_px: float) -> float:
        rev = getattr(widget, "_reverse_widget_scaling", None)
        if callable(rev):
            try:
                return float(rev(float(raw_px)))
            except Exception:
                pass
        return float(raw_px)

    @staticmethod
    def _rubber_band_x(raw_x: float, min_x: float, max_x: float) -> float:
        if raw_x < min_x:
            over = min_x - raw_x
            return min_x - (over * 0.25) / (1.0 + over / 72.0)
        if raw_x > max_x:
            over = raw_x - max_x
            return max_x + (over * 0.25) / (1.0 + over / 72.0)
        return raw_x

    def _cancel_tab_drag_anim(self) -> None:
        """Çalışan sekme sürükleme/kayma animasyonunu ve sürükleme durumunu güvenle sıfırlar."""
        aid = self._tab_anim_after_id
        if aid is not None:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
            self._tab_anim_after_id = None
        self._tab_drag_tid = None
        self._tab_drag_active = False
        self._tab_drag_moved = False
        self._tab_drop_tid = None
        self._tab_drag_scale = 0.0

    def _compute_tab_slot_xs(self) -> dict[str, float]:
        """Açık sekmelerin mevcut sıraya göre hedef slot X konumlarını hesaplar."""
        slots: dict[str, float] = {}
        cursor_x = self._TAB_SLOT_START_X
        gap = float(self._TAB_PILL_GAP)
        for tab in self._stream_tabs:
            slots[tab.tab_id] = cursor_x
            cursor_x += float(self._tab_pill_widths.get(tab.tab_id, 120)) + gap
        return slots

    def _apply_pill_geometry(
        self,
        pill: ctk.CTkFrame,
        x: float,
        base_w: int,
        scale_t: float,
    ) -> None:
        """Sekme hapının boyut ve konumunu merkezi sabit tutarak uygular."""
        try:
            if not pill.winfo_exists():
                return
            t = max(0.0, min(1.0, float(scale_t)))
            dw = self._TAB_DRAG_EXTRA_W * t
            dh = self._TAB_DRAG_EXTRA_H * t
            w = int(round(base_w + dw))
            h = int(round(self._TAB_IDLE_H + dh))
            px = int(round(x - (dw * 0.5)))
            py = int(round(self._TAB_IDLE_Y - (dh * 0.5)))
            wh = (w, h)
            geom = (px, py, w, h)
            if getattr(pill, "_zen_pill_wh", None) != wh:
                pill.configure(width=w, height=h)
                setattr(pill, "_zen_pill_wh", wh)
            if getattr(pill, "_zen_pill_geom", None) != geom:
                pill.place(x=px, y=py)
                setattr(pill, "_zen_pill_geom", geom)
        except tk.TclError:
            return

    def _restore_pill_idle_style(self, tab_id: str) -> None:
        pill = self._tab_pill_map.get(tab_id)
        if pill is None:
            return
        try:
            if pill.winfo_exists():
                idle_bg = self._tab_pill_idle_bg.get(tab_id, self.theme_manager.current.surface_alt)
                pill.configure(border_width=0, fg_color=idle_bg)
        except tk.TclError:
            pass

    def _schedule_tab_anim_tick(self) -> None:
        if self._tab_anim_after_id is not None:
            try:
                self.after_cancel(self._tab_anim_after_id)
            except Exception:
                pass
            self._tab_anim_after_id = None
        try:
            if self.winfo_exists():
                self._tab_anim_after_id = self.after(self._TAB_ANIM_FRAME_MS, self._tick_tab_drag_anim)
        except tk.TclError:
            self._tab_anim_after_id = None

    def _ensure_tab_anim_running(self) -> None:
        if self._tab_anim_after_id is not None:
            return
        self._schedule_tab_anim_tick()

    def _tick_tab_drag_anim(self) -> None:
        self._tab_anim_after_id = None
        try:
            if not self.winfo_exists():
                self._cancel_tab_drag_anim()
                return
        except tk.TclError:
            self._cancel_tab_drag_anim()
            return

        keep_running = False
        drag_tid = self._tab_drag_tid if self._tab_drag_active else None
        drop_tid = self._tab_drop_tid

        target_scale = 1.0 if drag_tid is not None else 0.0
        scale_ease = self._TAB_SCALE_UP_EASE if target_scale > self._tab_drag_scale else self._TAB_SCALE_DOWN_EASE
        ds = target_scale - self._tab_drag_scale
        if abs(ds) > 0.01:
            self._tab_drag_scale += ds * scale_ease
            keep_running = True
        else:
            self._tab_drag_scale = target_scale

        drop_settled = drop_tid is not None
        for tab in self._stream_tabs:
            tid = tab.tab_id
            pill = self._tab_pill_map.get(tid)
            if pill is None:
                continue
            try:
                if not pill.winfo_exists():
                    continue
            except tk.TclError:
                continue

            base_w = self._tab_pill_widths.get(tid, 120)
            if tid == drag_tid:
                cur_x = self._tab_drag_cur_x
                self._tab_pill_x[tid] = cur_x
                self._apply_pill_geometry(pill, cur_x, base_w, self._tab_drag_scale)
                keep_running = True
                continue

            target_x = self._tab_pill_target_x.get(tid, self._tab_pill_x.get(tid, self._TAB_SLOT_START_X))
            cur_x = self._tab_pill_x.get(tid, target_x)
            dx = target_x - cur_x
            if abs(dx) > 0.45:
                cur_x += dx * self._TAB_SLIDE_EASE
                keep_running = True
                if tid == drop_tid:
                    drop_settled = False
            else:
                cur_x = target_x
            self._tab_pill_x[tid] = cur_x

            scale_t = self._tab_drag_scale if tid == drop_tid else 0.0
            if tid == drop_tid and abs(scale_t) > 0.01:
                drop_settled = False
            self._apply_pill_geometry(pill, cur_x, base_w, scale_t)

        if drop_tid is not None and drop_settled:
            self._tab_drop_tid = None
            self._tab_drag_scale = 0.0
            self._restore_pill_idle_style(drop_tid)

        if keep_running:
            self._schedule_tab_anim_tick()

    def _on_tab_press(self, event: tk.Event, tab_id: str) -> None:
        if tab_id not in self._tab_pill_map:
            return
        if self._tab_drop_tid is not None or self._tab_anim_after_id is not None:
            prev_drop = self._tab_drop_tid
            aid = self._tab_anim_after_id
            if aid is not None:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                self._tab_anim_after_id = None
            for tid, pill in self._tab_pill_map.items():
                target_x = self._tab_pill_target_x.get(tid, self._TAB_SLOT_START_X)
                self._tab_pill_x[tid] = target_x
                self._apply_pill_geometry(pill, target_x, self._tab_pill_widths.get(tid, 120), 0.0)
            if prev_drop is not None:
                self._restore_pill_idle_style(prev_drop)
            self._tab_drop_tid = None
            self._tab_drag_scale = 0.0

        cur_root_x = float(getattr(event, "x_root", 0))
        self._tab_drag_tid = tab_id
        self._tab_drag_start_x = int(cur_root_x)
        self._tab_drag_moved = False
        self._tab_drag_active = False

        pill_x = float(self._tab_pill_x.get(tab_id, self._tab_pill_target_x.get(tab_id, self._TAB_SLOT_START_X)))
        try:
            inner_root_x = float(self.stream_tabs_inner.winfo_rootx())
            pointer_x = self._logical_px(self.stream_tabs_inner, cur_root_x - inner_root_x)
            self._tab_drag_offset_x = pointer_x - pill_x
        except tk.TclError:
            self._tab_drag_offset_x = float(self._tab_pill_widths.get(tab_id, 120)) * 0.5
        self._tab_drag_cur_x = pill_x

    def _on_tab_drag(self, event: tk.Event, tab_id: str) -> None:
        if self._tab_drag_tid != tab_id or len(self._stream_tabs) < 2:
            return
        try:
            if not self.winfo_exists() or not self.stream_tabs_inner.winfo_exists():
                self._cancel_tab_drag_anim()
                return
        except tk.TclError:
            self._cancel_tab_drag_anim()
            return

        pill = self._tab_pill_map.get(tab_id)
        if pill is None:
            return
        try:
            if not pill.winfo_exists():
                return
        except tk.TclError:
            return

        cur_root_x = int(getattr(event, "x_root", 0))
        if not self._tab_drag_active:
            if abs(cur_root_x - self._tab_drag_start_x) < self._TAB_DRAG_THRESHOLD_PX:
                return
            self._tab_drag_active = True
            self._tab_drag_moved = True
            self._tab_drop_tid = None
            self._tab_drag_scale = 0.0
            for other_tid in list(self._tab_pill_map):
                if other_tid != tab_id:
                    self._restore_pill_idle_style(other_tid)
            p = self.theme_manager.current
            try:
                pill.configure(border_width=2, border_color=p.accent, fg_color=p.card_hover)
                pill.lift()
            except tk.TclError:
                return

        try:
            inner_root_x = float(self.stream_tabs_inner.winfo_rootx())
        except tk.TclError:
            return
        pointer_x = self._logical_px(self.stream_tabs_inner, float(cur_root_x) - inner_root_x)
        raw_x = pointer_x - self._tab_drag_offset_x

        base_w = self._tab_pill_widths.get(tab_id, 120)
        gap = float(self._TAB_PILL_GAP)
        total_w = sum(self._tab_pill_widths.get(t.tab_id, 120) for t in self._stream_tabs) + gap * max(0, len(self._stream_tabs) - 1)
        min_x = self._TAB_SLOT_START_X
        max_x = max(min_x, min_x + float(total_w) - float(base_w))
        clamped_x = self._rubber_band_x(raw_x, min_x, max_x)

        self._tab_drag_cur_x = clamped_x
        self._tab_pill_x[tab_id] = clamped_x
        self._apply_pill_geometry(pill, clamped_x, base_w, self._tab_drag_scale)
        try:
            pill.lift()
        except tk.TclError:
            return

        drag_mid = clamped_x + float(base_w) * 0.5
        swapped = False
        while True:
            idx = next((i for i, t in enumerate(self._stream_tabs) if t.tab_id == tab_id), -1)
            if idx < 0:
                break
            slots = self._compute_tab_slot_xs()
            cur_slot_x = slots.get(tab_id, clamped_x)
            moved_once = False
            if idx > 0:
                left_tab = self._stream_tabs[idx - 1]
                left_w = float(self._tab_pill_widths.get(left_tab.tab_id, 120))
                left_x = slots.get(left_tab.tab_id, cur_slot_x - left_w - gap)
                threshold = left_x + (left_w + gap + float(base_w)) * 0.5 - self._TAB_SWAP_HYSTERESIS_PX
                if drag_mid < threshold:
                    self._stream_tabs[idx - 1], self._stream_tabs[idx] = (
                        self._stream_tabs[idx],
                        self._stream_tabs[idx - 1],
                    )
                    moved_once = True
            if not moved_once and idx < len(self._stream_tabs) - 1:
                right_tab = self._stream_tabs[idx + 1]
                right_w = float(self._tab_pill_widths.get(right_tab.tab_id, 120))
                threshold = cur_slot_x + (float(base_w) + gap + right_w) * 0.5 + self._TAB_SWAP_HYSTERESIS_PX
                if drag_mid > threshold:
                    self._stream_tabs[idx], self._stream_tabs[idx + 1] = (
                        self._stream_tabs[idx + 1],
                        self._stream_tabs[idx],
                    )
                    moved_once = True
            if not moved_once:
                break
            swapped = True

        if swapped:
            self._tab_pill_target_x = self._compute_tab_slot_xs()

        self._ensure_tab_anim_running()

    def _on_tab_release(self, _event: tk.Event, tab_id: str) -> None:
        if self._tab_drag_tid != tab_id:
            return
        if not self._tab_drag_active:
            self._tab_drag_tid = None
            self._tab_drag_moved = False
            self._tab_drag_active = False
            self.switch_stream_tab(tab_id)
            return

        self._tab_drop_tid = tab_id
        self._tab_drag_tid = None
        self._tab_drag_active = False
        self._tab_drag_moved = False
        self._tab_pill_target_x = self._compute_tab_slot_xs()
        self._persist_stream_tabs()
        self._ensure_tab_anim_running()

    @staticmethod
    def _tab_display_title(tab: _StreamTab) -> str:
        if tab.is_vod_list:
            name = tab.channel.display_name if tab.channel is not None else tab.title
            return f"{ellipsize(name, 14)} · VOD"
        return ellipsize(tab.title, 18)

    @staticmethod
    def _is_tab_live(tab: _StreamTab, live_by_key: dict[str, bool]) -> bool:
        if tab.is_vod or tab.channel is None:
            return False
        return bool(live_by_key.get(tab.channel.key, tab.channel.is_live))

    def _update_tab_live_dots(self) -> None:
        """Canlılık kontrolünden sonra sekmeleri yeniden kurmadan yalnızca değişen durum noktasını günceller."""
        p = self.theme_manager.current
        live_by_key = {ch.key: ch.is_live for ch in self.app.channels}
        for tab in self._stream_tabs:
            pill = self._tab_pill_map.get(tab.tab_id)
            dot = getattr(pill, "_zen_dot", None)
            if dot is None:
                continue
            color = p.success if self._is_tab_live(tab, live_by_key) else p.text_muted
            if color == dot[1]:
                continue
            try:
                dot[0].configure(image=get_live_dot_icon(color, size=6))
                setattr(pill, "_zen_dot", (dot[0], color))
            except tk.TclError:
                continue

    def _render_stream_tabs(self) -> None:
        if not self.winfo_exists():
            return
        self._cancel_tab_drag_anim()
        for w in self._tab_widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self._tab_widgets.clear()
        self._tab_pill_map.clear()
        self._tab_pill_widths.clear()
        self._tab_pill_x.clear()
        self._tab_pill_target_x.clear()
        self._tab_pill_idle_bg.clear()

        p = self.theme_manager.current
        colors = _tab_bar_colors(p)
        live_by_key = {ch.key: ch.is_live for ch in self.app.channels}
        if not self._stream_tabs:
            hint = ctk.CTkLabel(
                self.stream_tabs_inner,
                text=t("player.tabs.empty"),
                anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                text_color=p.text_muted,
            )
            hint.pack(side="left", padx=4)
            self._tab_widgets.append(hint)
            return

        slot_x = self._TAB_SLOT_START_X
        for tab in self._stream_tabs:
            is_active = tab.tab_id == self._active_tab_id
            idle_bg = colors["box"]
            text_color = colors["active_text"] if is_active else colors["idle_text"]
            tab_title = self._tab_display_title(tab)

            pill = ctk.CTkFrame(
                self.stream_tabs_inner,
                height=self._TAB_IDLE_H,
                corner_radius=8,
                border_width=0,
                border_color=p.border_focus,
                fg_color=idle_bg,
                cursor="hand2",
            )
            self._tab_widgets.append(pill)
            self._tab_pill_map[tab.tab_id] = pill
            self._tab_pill_idle_bg[tab.tab_id] = idle_bg

            content = ctk.CTkFrame(pill, fg_color="transparent", corner_radius=0, width=0, height=0)

            icon_lbl = ctk.CTkLabel(
                content,
                text="",
                height=20,
                fg_color="transparent",
                image=get_platform_logo(
                    tab.platform,
                    size=15,
                    color=text_color,
                    glow_color=colors["glow"],
                    glow_alpha=colors["glow_strength"] if is_active else 0.0,
                    pad=4,
                ),
            )
            icon_lbl.pack(side="left", padx=0, pady=0)

            is_live_now = self._is_tab_live(tab, live_by_key)
            dot_c = p.success if is_live_now else p.text_muted
            dot_lbl = ctk.CTkLabel(
                content,
                text="",
                height=20,
                fg_color="transparent",
                image=get_live_dot_icon(dot_c, size=6),
            )
            if not tab.is_vod_list:
                dot_lbl.pack(side="left", padx=0, pady=0)
            setattr(pill, "_zen_dot", (dot_lbl, dot_c))

            # Seçili sekmede kutu değişmez; yalnızca yazı ve ikon arkalarındaki ışıkla parlar.
            title_lbl = ctk.CTkLabel(
                content,
                text=tab_title,
                height=22,
                fg_color="transparent",
                compound="center",
                image=get_text_glow(
                    tab_title,
                    11,
                    colors["glow"],
                    strength=colors["glow_strength"] if is_active else 0.0,
                ),
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                text_color=text_color,
            )
            title_lbl.pack(side="left", padx=0, pady=0)

            close_btn = ctk.CTkButton(
                content,
                text="✕",
                width=20,
                height=20,
                corner_radius=6,
                fg_color="transparent",
                hover_color=_lerp_hex(colors["hover"], p.text_primary, 0.10),
                text_color=colors["idle_text"],
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                command=lambda tid=tab.tab_id: self.close_stream_tab(tid),
            )
            close_btn.pack(side="left", padx=(0, 0), pady=0)

            try:
                content.update_idletasks()
                raw_req_w = int(content.winfo_reqwidth())
            except tk.TclError:
                raw_req_w = 0
            if raw_req_w > 4:
                base_w = max(92, int(round(self._logical_px(content, raw_req_w))) + 18)
            else:
                base_w = max(92, 82 + len(tab_title) * 7)

            content.place(relx=0.5, rely=0.5, anchor="center")
            self._tab_pill_widths[tab.tab_id] = base_w
            self._tab_pill_x[tab.tab_id] = slot_x
            self._tab_pill_target_x[tab.tab_id] = slot_x
            self._apply_pill_geometry(pill, slot_x, base_w, 0.0)
            slot_x += float(base_w + self._TAB_PILL_GAP)

            def _on_tab_enter(
                _e: Any,
                pl: ctk.CTkFrame = pill,
                hover_border: str = p.border,
                hover_bg: str = colors["hover"],
                tid: str = tab.tab_id,
            ) -> None:
                if self._tab_drag_active or self._tab_drop_tid == tid:
                    return
                try:
                    if not self.winfo_exists() or not pl.winfo_exists():
                        return
                    pl.configure(border_width=1, border_color=hover_border, fg_color=hover_bg)
                except tk.TclError:
                    return

            def _on_tab_leave(
                _e: Any,
                pl: ctk.CTkFrame = pill,
                bg: str = idle_bg,
                tid: str = tab.tab_id,
            ) -> None:
                if self._tab_drag_active or self._tab_drop_tid == tid:
                    return
                try:
                    if not self.winfo_exists() or not pl.winfo_exists():
                        return
                    px, py = pl.winfo_pointerxy()
                    rx, ry = pl.winfo_rootx(), pl.winfo_rooty()
                    rw, rh = pl.winfo_width(), pl.winfo_height()
                    if rx <= px < rx + rw and ry <= py < ry + rh:
                        return
                    pl.configure(border_width=0, fg_color=bg)
                except tk.TclError:
                    return

            def _on_middle_click(_e: Any, tid: str = tab.tab_id) -> None:
                self._cancel_tab_drag_anim()
                self.close_stream_tab(tid)

            for hover_w in (pill, content, icon_lbl, dot_lbl, title_lbl, close_btn):
                hover_w.bind("<Enter>", _on_tab_enter, add="+")
                hover_w.bind("<Leave>", _on_tab_leave, add="+")

            close_btn.bind("<Button-2>", _on_middle_click, add="+")

            for target_w in (pill, content, icon_lbl, dot_lbl, title_lbl):
                target_w.bind("<ButtonPress-1>", lambda e, tid=tab.tab_id: self._on_tab_press(e, tid))
                target_w.bind("<B1-Motion>", lambda e, tid=tab.tab_id: self._on_tab_drag(e, tid))
                target_w.bind("<ButtonRelease-1>", lambda e, tid=tab.tab_id: self._on_tab_release(e, tid))
                target_w.bind("<Button-2>", _on_middle_click)

        self._tab_pill_target_x = self._compute_tab_slot_xs()

    def _update_loading_ui_for_tab(self, tab: _StreamTab) -> None:
        if tab.is_vod and tab.vod is not None:
            self._update_status_header(
                badge=t("player.status.vod"),
                dot_color="#60A5FA",
                title=ellipsize(tab.vod.title or tab.vod.vod_id, 62),
                meta=f"@{tab.vod.channel_slug}" if tab.vod.channel_slug else "",
            )
            self._show_overlay(
                title=t("player.overlay.loading_title", name="VOD"),
                desc=ellipsize(tab.vod.title or tab.vod.url, 90),
                show_retry=False,
            )
        elif tab.channel is not None:
            ch = tab.channel
            self._update_status_header(
                badge=t("player.status.loading"),
                dot_color="#F59E0B",
                title=f"{ch.display_name}" + (f" • {ch.category}" if ch.category else ""),
                meta=ellipsize(ch.stream_title, 48) if ch.stream_title else t("player.overlay.loading_desc"),
            )
            self._show_overlay(
                title=t("player.overlay.loading_title", name=ch.display_name),
                desc=t("player.overlay.loading_desc"),
                show_retry=False,
            )

    def _update_header_for_tab(self, tab: _StreamTab) -> None:
        if tab.is_vod and tab.vod is not None:
            self._update_status_header(
                badge=t("player.status.vod"),
                dot_color="#60A5FA",
                title=ellipsize(tab.vod.title or tab.vod.vod_id, 66),
                meta=f"@{tab.vod.channel_slug}" if tab.vod.channel_slug else "",
            )
            self.app.update_window_title(vod=tab.vod)
        elif tab.channel is not None:
            ch = tab.channel
            title_parts = [ch.display_name]
            if ch.category:
                title_parts.append(ch.category)
            if ch.stream_title:
                title_parts.append(ellipsize(ch.stream_title, 52))
            self._update_status_header(
                badge=t("player.status.live"),
                dot_color="#EF4444",
                title=" • ".join(title_parts),
                meta=t("player.viewers", count=format_viewers(ch.viewer_count)) if ch.is_live else "",
            )
            self.app.update_window_title(channel=ch)
        else:
            self.app.update_window_title()

    def _ensure_tab_player(self, tab: _StreamTab, make_active: bool = False) -> ZenLivePlayer | None:
        if tab.player is not None and tab.surface is not None:
            if make_active:
                self.player = tab.player
            return tab.player
        try:
            self.video_holder.update_idletasks()
            surface = tab.surface
            if surface is None or not surface.winfo_exists():
                surface = tk.Frame(
                    self.video_holder,
                    bg="#000000",
                    bd=0,
                    highlightthickness=0,
                )
                surface.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
                surface.bind("<ButtonPress-1>", lambda _e, t=tab: self._on_video_left_down(t.player))
                surface.bind("<ButtonRelease-1>", lambda _e, t=tab: self._on_video_left_up(t.player))
                surface.bind("<Double-Button-1>", lambda _e, t=tab: self._on_video_double_click(t.player))
                surface.bind("<Motion>", self._on_stage_pointer_motion, add="+")
                tab.surface = surface
                surface.update_idletasks()

            if make_active:
                surface.lift()
            else:
                surface.lower()

            wid = int(surface.winfo_id())
            if wid <= 0:
                return None

            tid = tab.tab_id
            player = ZenLivePlayer(
                wid=wid,
                on_state=lambda st, t_id=tid: self._on_mpv_state_bg(t_id, st),
                on_end=lambda reason, t_id=tid: self._on_mpv_end_bg(t_id, reason),
                tab_count=max(1, len(self._stream_tabs)),
            )
            self._register_mpv_key_bindings(player)
            tab.player = player
            self._rebalance_tab_cache_limits()
            if make_active:
                self.player = player
                self.sync_preferences_to_player()
            else:
                prefs = self.app.current_prefs
                keep_bg = self._keep_bg_streams_playing()
                if prefs is not None:
                    boost = prefs.boost if prefs.boost in BOOST_STEPS else 100
                    raw_vol = int(prefs.extra.get("volume_raw", prefs.volume))
                    player.set_volume(max(0, min(boost, raw_vol)))
                    if keep_bg:
                        player.apply_video_settings(**self._get_video_settings_kwargs())
                player.set_speed(tab.speed)
                if keep_bg:
                    player.throttle_for_background(True, keep_playing=True)
                else:
                    player.throttle_for_background(True)
            self._player_init_error = ""
            return player
        except Exception as exc:
            _log.exception("Sekme libmpv oynatıcısı başlatılamadı (%s)", tab.tab_id)
            self._player_init_error = t("error.libmpv_start", error=exc)
            return None

    def _ensure_player(self) -> ZenLivePlayer | None:
        if self._active_tab_id:
            tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
            if tab is not None:
                return self._ensure_tab_player(tab, make_active=True)
        return self.player

    def _keep_bg_streams_playing(self) -> bool:
        prefs = getattr(self.app, "current_prefs", None)
        if prefs is None:
            return False
        extra = getattr(prefs, "extra", None)
        return bool(extra.get("keep_bg_streams_playing", False)) if isinstance(extra, dict) else False

    def _rebalance_tab_cache_limits(self) -> None:
        playing = sum(1 for t in self._stream_tabs if not t.is_vod_list)
        fwd, back = compute_mpv_cache_limits(tab_count=max(1, playing))
        for tab in self._stream_tabs:
            setter = getattr(tab.player, "set_cache_limits", None)
            if callable(setter):
                try:
                    setter(fwd, back)
                except Exception as exc:
                    _log.debug("Sekme önbellek sınırı güncellenemedi (%s): %s", tab.tab_id, exc)

    def _pause_live_tab_proxy(self, tab: _StreamTab) -> None:
        if tab.is_vod or getattr(tab, "dvr_mode", False) or tab.channel is None:
            return
        slug = tab.channel.channel_slug
        still_active = any(
            t is not tab
            and not t.is_vod
            and t.tab_id == self._active_tab_id
            and t.platform == tab.platform
            and t.channel is not None
            and t.channel.channel_slug == slug
            for t in self._stream_tabs
        )
        if still_active:
            return
        prov = self.app.registry.get(tab.platform) if getattr(self.app, "registry", None) else None
        pause_fn = getattr(prov, "pause_stream_proxy", None)
        if callable(pause_fn):
            tab.bg_paused_live = True
            self.app.run_bg(lambda fn=pause_fn, s=slug: fn(s), name=f"ZenPauseProxy-{slug[:12]}")

    def _resume_live_tab_proxy(self, tab: _StreamTab) -> None:
        if not getattr(tab, "bg_paused_live", False) or tab.channel is None:
            return
        tab.bg_paused_live = False
        slug = tab.channel.channel_slug
        prov = self.app.registry.get(tab.platform) if getattr(self.app, "registry", None) else None
        resume_fn = getattr(prov, "resume_stream_proxy", None)
        if callable(resume_fn):
            self.app.run_bg(lambda fn=resume_fn, s=slug: fn(s), name=f"ZenResumeProxy-{slug[:12]}")

    def _mute_tab_for_background(self, tab: _StreamTab | None) -> None:
        if tab is None or tab.player is None:
            return
        try:
            if self._keep_bg_streams_playing():
                self._resume_live_tab_proxy(tab)
                tab.player.throttle_for_background(True, keep_playing=True)
            else:
                tab.player.throttle_for_background(True)
                self._pause_live_tab_proxy(tab)
        except Exception as exc:
            _log.debug("Sekme arka plan kısma hatası (%s): %s", tab.tab_id, exc)

    def _get_video_settings_kwargs(self) -> dict[str, Any]:
        prefs = getattr(self.app, "current_prefs", None)
        if prefs is None:
            return {
                "scaler": "ewa_lanczossharp",
                "shader_enabled": True,
                "upscale_profile": "off",
                "monitor_resolution": "1080p",
                "monitor_panel": "ips_va",
            }
        extra = prefs.extra if isinstance(prefs.extra, dict) else {}
        res = str(extra.get("monitor_resolution") or "1080p").strip().lower()
        pan = str(extra.get("monitor_panel") or "ips_va").strip().lower()
        raw_profile = str(extra.get("upscale_profile") or "")
        resolved = resolve_upscale_profile(
            raw_profile,
            shader_enabled=bool(prefs.shader_enabled),
            resolution=res,
            panel=pan,
        )
        return {
            "scaler": prefs.scaler,
            "shader_enabled": bool(prefs.shader_enabled),
            "upscale_profile": resolved.id,
            "monitor_resolution": res,
            "monitor_panel": pan,
        }

    def _apply_audio_and_video_for_active_tab(self, tab: _StreamTab) -> None:
        player = tab.player
        if player is None:
            return
        self._resume_live_tab_proxy(tab)
        prefs = self.app.current_prefs
        if prefs is not None:
            player.throttle_for_background(False)
            player.apply_video_settings(**self._get_video_settings_kwargs())
            boost = prefs.boost if prefs.boost in BOOST_STEPS else 100
            raw_vol = int(prefs.extra.get("volume_raw", prefs.volume))
            vol = max(0, min(boost, raw_vol))
            player.set_volume(vol)
            player.set_mute(prefs.muted)
        else:
            player.throttle_for_background(False)
            player.set_mute(False)
        player.set_speed(tab.speed)

    def _dispose_tab(self, tab: _StreamTab, sync: bool = False) -> None:
        player = tab.player
        surface = tab.surface
        tab.player = None
        tab.surface = None
        tab.started = False
        tab.loading = False
        tab.req_seq += 1
        tab.dvr_probe_seq += 1
        tab.dvr_probing = False
        tab.dvr_mode = False
        tab.dvr_transitioning = False
        tab.dvr_entered_at = 0.0
        tab.dvr_last_pos = 0.0
        tab.dvr_eof_recoveries = 0
        tab.seek_hold_until = 0.0
        tab.seek_hold_pos = 0.0
        if hasattr(self, "_dispose_tab_dvr_proxy"):
            self._dispose_tab_dvr_proxy(tab, sync=sync)

        if player is not None:
            try:
                player.set_mute(True)
            except Exception as exc:
                _log.debug("Kapatılan sekme sesi kısılamadı: %s", exc)
        if surface is not None:
            try:
                surface.place_forget()
            except Exception:
                pass

        prov = self.app.registry.get(tab.platform)
        stop_fn = None
        stop_arg: str | None = None
        if prov is not None:
            if tab.is_vod and tab.resolved_url:
                still_used = any(
                    t is not tab and t.is_vod and t.resolved_url == tab.resolved_url
                    for t in self._stream_tabs
                )
                if not still_used:
                    fn = getattr(prov, "stop_vod_proxy", None)
                    if callable(fn):
                        stop_fn = fn
                        stop_arg = tab.resolved_url
            elif not tab.is_vod and tab.channel is not None:
                slug = tab.channel.channel_slug
                still_used = any(
                    t is not tab and not t.is_vod and t.platform == tab.platform
                    and t.channel is not None and t.channel.channel_slug == slug
                    for t in self._stream_tabs
                )
                if not still_used:
                    fn = getattr(prov, "stop_stream_proxy", None)
                    if callable(fn):
                        stop_fn = fn
                        stop_arg = slug

        if sync:
            if stop_fn is not None and stop_arg is not None:
                try:
                    stop_fn(stop_arg)
                except Exception as exc:
                    _log.debug("Sekme proxy durdurma hatası (%s): %s", stop_arg, exc)
            if player is not None:
                try:
                    player.terminate()
                except Exception as exc:
                    _log.debug("Sekme libmpv sonlandırma hatası: %s", exc)
            if surface is not None:
                try:
                    if surface.winfo_exists():
                        surface.destroy()
                except Exception:
                    pass
            return

        def _cleanup_bg() -> None:
            if stop_fn is not None and stop_arg is not None:
                try:
                    stop_fn(stop_arg)
                except Exception as exc:
                    _log.debug("Arka plan sekme proxy durdurma hatası (%s): %s", stop_arg, exc)
            if player is not None:
                try:
                    player.terminate()
                except Exception as exc:
                    _log.debug("Arka plan sekme libmpv sonlandırma hatası: %s", exc)
            if surface is not None:
                def _destroy_surface() -> None:
                    try:
                        if surface.winfo_exists():
                            surface.destroy()
                    except Exception:
                        pass
                self.app.call_ui(_destroy_surface)

        if player is not None or stop_fn is not None:
            self.app.run_bg(_cleanup_bg, name=f"ZenDispose-{tab.tab_id[:16]}")
        elif surface is not None:
            try:
                if surface.winfo_exists():
                    surface.destroy()
            except Exception:
                pass

    def _start_tab_playback(
        self,
        tab: _StreamTab,
        *,
        is_active: bool,
        start_pos: float = 0.0,
    ) -> None:
        player = self._ensure_tab_player(tab, make_active=is_active)
        if player is None:
            if is_active:
                self._show_overlay(
                    title=t("player.overlay.engine_failed"),
                    desc=self._player_init_error or t("error.libmpv_window"),
                    show_retry=True,
                )
            return

        provider = self.app.registry.get(tab.platform)
        if provider is None:
            if is_active:
                self._show_overlay(
                    title=t("player.overlay.provider_missing_title"),
                    desc=t("player.overlay.provider_missing_desc", platform=tab.platform),
                    show_retry=False,
                )
            return

        tab.req_seq += 1
        req_id = tab.req_seq
        tab.loading = True
        tab.started = False
        tab.error_msg = ""
        q_spec = self._resolve_quality_spec(tab, tab.quality)

        def _worker() -> None:
            try:
                if tab.is_vod and tab.vod is not None:
                    res = provider.resolve_vod_url(tab.vod.url or tab.vod.vod_id, quality=q_spec)
                elif tab.channel is not None:
                    res = provider.get_stream_url(tab.channel.channel_slug, quality=q_spec)
                else:
                    res = StreamResult(
                        ok=False,
                        platform=tab.platform,
                        channel_slug="",
                        quality=q_spec,
                        error=t("error.stream_target"),
                    )
            except Exception as exc:
                _log.warning("Akış çözümleme hatası (%s): %s", tab.tab_id, exc)
                res = StreamResult(
                    ok=False,
                    platform=tab.platform,
                    channel_slug=tab.channel.channel_slug if tab.channel else "",
                    quality=q_spec,
                    is_vod=tab.is_vod,
                    error=t("error.stream_resolve", error=exc),
                )
            self.app.call_ui(
                lambda tid=tab.tab_id, rid=req_id, r=res, sp=start_pos: self._on_tab_stream_resolved_ui(
                    tid, rid, r, start_pos=sp
                )
            )

        self.app.run_bg(_worker, name=f"ZenResolve-{tab.tab_id[:16]}")

    def play_channel(
        self,
        channel: ChannelInfo,
        is_retry: bool = False,
        _from_tab_switch: bool = False,
        force_reload: bool = False,
    ) -> None:
        """Canlı kanalı etkin sekmede açar; kanal başka bir sekmede açıksa yeniden yüklemeden o sekmeye geçer."""
        target_tid = self._make_tab_id(channel.platform, channel, None)
        existing = next((t for t in self._stream_tabs if t.tab_id == target_tid), None)
        if existing is not None and not is_retry and not force_reload and (existing.started or existing.loading):
            self.switch_stream_tab(existing.tab_id)
            return

        if not _from_tab_switch:
            self._save_active_tab_state()
            prev_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
            if prev_tab is not None and prev_tab.tab_id != target_tid:
                self._mute_tab_for_background(prev_tab)
        else:
            self.save_current_vod_position()

        if self._reconnect_after_id:
            try:
                self.after_cancel(self._reconnect_after_id)
            except Exception:
                pass
            self._reconnect_after_id = None

        self._player_ui_cache.clear()
        self._sync_platform_chrome_for_tab(channel.platform)
        self.platform_id = channel.platform
        self.active_channel = channel
        self.active_vod = None
        self._is_vod_playing = False
        self._user_stopped = False
        if hasattr(self, "reset_mini_player_dismissed"):
            self.reset_mini_player_dismissed()

        tab = self._upsert_stream_tab(channel.platform, channel=channel, vod=None, activate=True, replace_active=True)
        self._sync_vod_list_state(tab)
        tab.dvr_mode = False
        tab.dvr_transitioning = False
        tab.dvr_probing = False
        tab.dvr_probe_seq += 1
        tab.dvr_target_pos = 0.0
        tab.dvr_entered_at = 0.0
        tab.dvr_last_pos = 0.0
        tab.dvr_eof_recoveries = 0
        tab.seek_hold_until = 0.0
        tab.seek_hold_pos = 0.0
        tab.dvr_info = None
        if hasattr(self, "_dispose_tab_dvr_proxy"):
            self._dispose_tab_dvr_proxy(tab)
        if not is_retry:
            tab.reconnect_attempts = 0
            self._reconnect_attempts = 0

        if self.app.current_prefs is not None:
            self.app.current_prefs.last_platform = channel.platform
            self.app.current_prefs.last_channel = channel.channel_slug
            self.app.save_user_preferences(self.app.current_prefs, sync_player=False)

        self._render_sidebar_channels()
        self._update_loading_ui_for_tab(tab)
        self._connect_chat_for(channel=channel, vod=None)
        self._start_tab_playback(tab, is_active=True, start_pos=0.0)

    def play_vod(
        self,
        vod: VodInfo,
        _from_tab_switch: bool = False,
        force_reload: bool = False,
    ) -> None:
        """VOD kaydını etkin sekmede açar; kayıt başka bir sekmede açıksa yeniden yüklemeden o sekmeye geçer."""
        user = self.app.current_user
        ch_obj: ChannelInfo | None = None
        if vod.channel_slug:
            found = (
                self.app.db.get_channel(user.id, vod.platform, vod.channel_slug)
                if user is not None
                else None
            )
            ch_obj = found or ChannelInfo(
                platform=vod.platform,
                channel_slug=vod.channel_slug,
                display_name=vod.channel_slug,
            )

        target_tid = self._make_tab_id(vod.platform, ch_obj, vod)
        existing = next((t for t in self._stream_tabs if t.tab_id == target_tid), None)
        if existing is not None and not force_reload and (existing.started or existing.loading):
            self.switch_stream_tab(existing.tab_id)
            return

        if not _from_tab_switch:
            self._save_active_tab_state()
            prev_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
            if prev_tab is not None and prev_tab.tab_id != target_tid:
                self._mute_tab_for_background(prev_tab)
        else:
            self.save_current_vod_position()

        self._player_ui_cache.clear()
        self._reconnect_attempts = 0
        self._sync_platform_chrome_for_tab(vod.platform)
        self.platform_id = vod.platform
        self.active_vod = vod
        self._is_vod_playing = True
        self._user_stopped = False
        if hasattr(self, "reset_mini_player_dismissed"):
            self.reset_mini_player_dismissed()
        if ch_obj is not None:
            self.active_channel = ch_obj

        resume_sec = vod.resume_position
        if user is not None and vod.vod_id:
            saved = self.app.db.get_vod_position(user.id, vod.platform, vod.vod_id)
            if saved > 5.0:
                resume_sec = saved
                vod.resume_position = saved

        tab = self._upsert_stream_tab(
            vod.platform,
            channel=self.active_channel,
            vod=vod,
            activate=True,
            replace_active=True,
        )
        tab.resume_position = float(resume_sec or 0.0)
        self._sync_vod_list_state(tab)
        self._render_sidebar_channels()
        self._update_loading_ui_for_tab(tab)

        if self.active_channel is not None:
            self._connect_chat_for(channel=self.active_channel, vod=vod)

        self._start_tab_playback(tab, is_active=True, start_pos=float(resume_sec or 0.0))

    def _on_tab_stream_resolved_ui(
        self,
        tab_id: str,
        req_id: int,
        result: StreamResult,
        start_pos: float = 0.0,
    ) -> None:
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if (
            tab is None
            or req_id != tab.req_seq
            or self.app.current_user is None
            or not self.winfo_exists()
        ):
            return

        tab.loading = False
        is_active = tab.tab_id == self._active_tab_id
        if is_active and self._user_stopped:
            return

        if not result.ok or not result.url:
            tab.started = False
            tab.error_msg = result.error or t("player.overlay.offline_desc")
            if is_active:
                self._update_status_header(
                    badge=t("player.status.offline"),
                    dot_color=self.theme_manager.current.danger,
                    title=tab.title,
                    meta="",
                )
                self._show_overlay(
                    title=t("player.overlay.failed_title"),
                    desc=tab.error_msg,
                    show_retry=True,
                )
            return

        player = self._ensure_tab_player(tab, make_active=is_active)
        if player is None:
            return

        tab.resolved_url = result.url
        tab.resolved_ref = result.headers.get("Referer", "")
        tab.raw_stream_url = str(result.headers.get("raw_url") or "")
        self._fetch_tab_qualities_async(tab)
        label = (
            f"vod:{tab.vod.vod_id[:10]}"
            if (result.is_vod and tab.vod)
            else (tab.channel.channel_slug if tab.channel else "live")
        )

        if is_active:
            self._hide_overlay()
            self._apply_audio_and_video_for_active_tab(tab)
            if tab.surface is not None:
                try:
                    tab.surface.lift()
                except Exception:
                    pass
        else:
            keep_bg = self._keep_bg_streams_playing()
            if keep_bg:
                prefs = self.app.current_prefs
                if prefs is not None:
                    player.apply_video_settings(**self._get_video_settings_kwargs())
                player.throttle_for_background(True, keep_playing=True)
            else:
                player.throttle_for_background(True)
                if not result.is_vod:
                    self._pause_live_tab_proxy(tab)
            if tab.surface is not None:
                try:
                    tab.surface.lower()
                except Exception:
                    pass

        try:
            player.play(
                result.url,
                is_vod=result.is_vod,
                start_pos=start_pos if result.is_vod else 0.0,
                referrer=tab.resolved_ref,
                label=label,
            )
            tab.started = True
            tab.error_msg = ""
            if not result.is_vod and hasattr(self, "_probe_tab_live_dvr_async"):
                self._probe_tab_live_dvr_async(tab)
        except Exception as exc:
            _log.exception("libmpv akışı başlatma hatası (%s)", tab.tab_id)
            tab.started = False
            tab.error_msg = t("error.libmpv_stream", error=exc)
            if is_active:
                self._show_overlay(
                    title=t("player.overlay.play_failed"),
                    desc=tab.error_msg,
                    show_retry=True,
                )
            return

        if is_active:
            self._update_header_for_tab(tab)

    def _retry_last_stream(self) -> None:
        if self._vod_panel_open:
            return
        if self._is_vod_playing and self.active_vod is not None:
            self.play_vod(self.active_vod, force_reload=True)
        elif self.active_channel is not None:
            self.play_channel(self.active_channel, is_retry=True, force_reload=True)

    @staticmethod
    def _resolve_quality_spec(tab: _StreamTab | None, quality_label: str) -> str:
        label = (quality_label or "En iyi").strip()
        if tab is not None and tab.available_qualities:
            for opt_label, opt_spec in tab.available_qualities:
                if opt_label.lower() == label.lower():
                    return opt_spec
        if label in QUALITY_PRESETS:
            return QUALITY_PRESETS[label]
        low = label.lower()
        if low in ("sadece ses", "audio_only", "audio"):
            return "audio_only"
        m = re.fullmatch(r"(\d{3,4})p(\d+)?", low)
        if m:
            fps = m.group(2)
            return f"{low},{m.group(1)}p,best" if fps else f"{low},best"
        return "best"

    def _fetch_tab_qualities_async(self, tab: _StreamTab) -> None:
        provider = self.app.registry.get(tab.platform)
        if provider is None:
            return
        tab.qualities_seq += 1
        seq = tab.qualities_seq
        slug = tab.channel.channel_slug if tab.channel else (tab.vod.channel_slug if tab.vod else "")
        vod_ref = (tab.vod.url or tab.vod.vod_id) if (tab.is_vod and tab.vod is not None) else ""
        raw_url = tab.raw_stream_url
        tab_id = tab.tab_id

        def _worker() -> None:
            try:
                qualities = provider.get_available_qualities(
                    slug,
                    vod_url_or_id=vod_ref,
                    raw_url=raw_url,
                )
            except Exception as exc:
                _log.debug("Akış kaliteleri alınamadı (%s): %s", tab_id, exc)
                qualities = []
            if qualities:
                self.app.call_ui(
                    lambda tid=tab_id, s=seq, q=qualities: self._on_tab_qualities_loaded_ui(tid, s, q)
                )

        self.app.run_bg(_worker, name=f"ZenQual-{tab_id[:16]}")

    def _on_tab_qualities_loaded_ui(
        self,
        tab_id: str,
        seq: int,
        qualities: list[tuple[str, str]],
    ) -> None:
        if not self.winfo_exists():
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if tab is None or seq != tab.qualities_seq:
            return
        tab.available_qualities = list(qualities)

    def _on_quality_changed(self, quality_label: str) -> None:
        self._current_quality = quality_label
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is not None:
            tab.quality = quality_label
            self._persist_stream_tabs()
        prefs = self.app.current_prefs
        if prefs is not None:
            prefs.quality = quality_label
            self.app.save_user_preferences(prefs, sync_player=False)
        if not self._user_stopped and not self._vod_panel_open:
            if self._is_vod_playing and self.active_vod is not None:
                self.save_current_vod_position()
                self.play_vod(self.active_vod, force_reload=True)
            elif self.active_channel is not None:
                self.play_channel(self.active_channel, force_reload=True)

    def _on_speed_changed(self, speed_label: str) -> None:
        self._cancel_video_pointer_gesture(restore_speed=False, immediate_hide=True)
        try:
            spd = float(speed_label.rstrip("x"))
        except ValueError:
            spd = 1.0
        self._current_speed = spd
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is not None:
            tab.speed = spd
            self._persist_stream_tabs()
        if self.app.current_prefs is not None:
            self.app.current_prefs.playback_speed = spd
            self.app.save_user_preferences(self.app.current_prefs, sync_player=False)
        if self.player is not None:
            self.player.set_speed(spd)

    def toggle_shader(self) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        extra = prefs.extra if isinstance(prefs.extra, dict) else {}
        res = str(extra.get("monitor_resolution") or "1080p")
        pan = str(extra.get("monitor_panel") or "ips_va")
        saved = resolve_upscale_profile(str(extra.get("upscale_profile") or ""), resolution=res, panel=pan)
        # Kayıtlı profil "Varsayılan" ise açık/kapalı bayrağı görüntüyü değiştirmez; önerilene geçilir
        prefs.shader_enabled = not prefs.shader_enabled or saved.id == "off"
        active_opt = saved
        if prefs.shader_enabled and saved.id == "off":
            opts = get_upscale_options_for_monitor(res, pan)
            active_opt = next((o for o in opts if o.recommended), opts[-1])
            prefs.extra["upscale_profile"] = active_opt.id
        self.app.save_user_preferences(prefs, sync_player=True)
        msg = (
            t("toast.image_profile", name=translate_upscale_profile_name(active_opt.id, active_opt.name))
            if prefs.shader_enabled
            else t("toast.image_profile_off")
        )
        self.app.toast.show(msg, kind="info", duration_ms=2200)

    def save_current_vod_position(self, sync: bool = False) -> None:
        """Aktif VOD'un anlık saniye konumunu veritabanına kaydeder."""
        if not self._is_vod_playing or self.active_vod is None or self.player is None:
            return
        user = self.app.current_user
        if user is None:
            return
        st = self.player.get_state()
        if st.position is None or st.position < 3.0:
            return
        vod = self.active_vod
        pos = float(st.position)
        dur = float(st.duration if (st.duration and st.duration > 0) else vod.duration_seconds or 0.0)
        vod.resume_position = pos
        self._last_vod_save_ts = time.monotonic()

        def _persist() -> None:
            try:
                self.app.db.upsert_vod_position(
                    user_id=user.id,
                    platform=vod.platform,
                    vod_id=vod.vod_id,
                    position_seconds=pos,
                    duration_seconds=dur,
                    channel_slug=vod.channel_slug,
                    title=vod.title,
                    url=vod.url,
                    thumbnail_url=vod.thumbnail_url,
                )
            except Exception as exc:
                _log.debug("VOD konumu kaydedilemedi (%s): %s", vod.vod_id, exc)

        if sync:
            _persist()
        else:
            self.app.run_bg(_persist, name="ZenSaveVodPos")
