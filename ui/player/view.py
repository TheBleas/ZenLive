"""ZenLive Oynatıcı Görünümü (PlayerView) ana koordinatörü."""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from collections import OrderedDict, deque
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import (
    get_camera_icon,
    get_clip_icon,
    get_live_dot_icon,
    get_gear_icon,
    get_pause_icon,
    get_menu_icon,
    get_platform_logo,
    get_platform_wordmark,
    get_play_icon,
    get_zenlive_logo_image,
)
from assets.media_cache import get_media_cache
from core.config import BOOST_STEPS, QUALITY_PRESETS
from core.display import get_window_scaling_factor
from core.i18n import t
from core.models import ChannelInfo, ChatMessage, VodInfo
from core.player import PlayerState, ZenLivePlayer
from providers.third_party_emotes import ThirdPartyEmoteManager
from providers.ws_client import ChatHandle
from themes.theme_manager import ThemePalette
from ui.motion import DeferredThemeMixin
from ui.player.chat_pane import _ChatPaneMixin
from ui.player.controls_bar import (
    LIVE_DELAY_THRESHOLD_SEC,
    _ControlsBarMixin,
    _ControlsBarWidgets,
    _SpeedHoldPill,
)
from ui.player.fullscreen import _FullscreenMixin, _Win32FullscreenState
from ui.player.live_dvr import _LiveDvrMixin
from ui.player.mini_player import _MiniPlayerMixin
from ui.player.sidebar_list import _SidebarMixin
from ui.player.tabs import _StreamTab, _TabsMixin
from ui.vod_panel import ChannelVodPanel
from ui.widgets import (
    FONT_FAMILY,
    apply_hover_scale,
    attach_glow_hover,
    format_duration,
    sync_tk_backgrounds,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["PlayerView"]

_log = logging.getLogger(__name__)


class PlayerView(
    DeferredThemeMixin,
    _TabsMixin,
    _LiveDvrMixin,
    _MiniPlayerMixin,
    _SidebarMixin,
    _ControlsBarMixin,
    _FullscreenMixin,
    _ChatPaneMixin,
    ctk.CTkFrame,
):
    """3 bölmeli yayın ve VOD izleme ekranı: Sol Kanal/VOD paneli, Orta libmpv alanı, Sağ Canlı Sohbet."""

    MAX_CHAT_MESSAGES = 550
    MAX_STREAM_TABS = 8
    _HOLD_2X_DELAY_MS = 260
    _SINGLE_CLICK_DELAY_MS = 0
    _DOUBLE_CLICK_REVERT_WINDOW_SEC = 0.45
    _HOLD_WATCHDOG_MS = 60
    _HOLD_2X_SPEED = 2.0

    def __init__(self, master: Any, app: "ZenLiveApp") -> None:
        super().__init__(master, corner_radius=0)
        self.app = app
        self.theme_manager = app.theme_manager

        self.platform_id: str = "kick"
        self.active_channel: ChannelInfo | None = None
        self.active_vod: VodInfo | None = None
        self._is_vod_playing: bool = False
        self._user_stopped: bool = True
        self._stream_request_seq: int = 0
        self._reconnect_attempts: int = 0
        self._reconnect_after_id: str | None = None

        # Gömülü libmpv oynatıcısı (video_surface HWND haritalandıktan sonra tembel başlatılır)
        self.player: ZenLivePlayer | None = None
        self._player_init_error: str = ""
        self._latest_state = PlayerState()
        self._state_lock = threading.Lock()
        self._state_flush_pending = False

        # Düzen durumları
        self._init_mini_player_state()
        self._sidebar_open: bool = True
        self._chat_open: bool = True
        self._theater_mode: bool = False
        self._fs_chat_open: bool = False
        self._fs_helper = _Win32FullscreenState()
        self._fs_controls_visible: bool = True
        self._last_pointer_xy: tuple[int, int] = (0, 0)
        self._last_pointer_move_ts: float = time.monotonic()
        self._fs_poll_after_id: str | None = None
        self._controls_overlay_win: tk.Toplevel | None = None
        self._overlay_target_visible: bool = False
        self._overlay_alpha: float = 0.0
        self._overlay_fade_after_id: str | None = None
        self._overlay_win32_configured: bool = False
        self._state_overlay_visible: bool = True
        self._video_lbtn_down: bool = False
        self._video_lbtn_press_seq: int = 0
        self._video_hold_after_id: str | None = None
        self._video_click_after_id: str | None = None
        self._video_hold_watchdog_id: str | None = None
        self._video_dbl_consumed: bool = False
        self._last_dbl_click_ts: float = 0.0
        self._instant_click_toggle_ts: float = 0.0
        self._instant_click_prev_paused: bool | None = None
        self._instant_click_player: ZenLivePlayer | None = None
        self._hold_2x_active: bool = False
        self._hold_2x_prev_speed: float = 1.0
        self._hold_2x_player: ZenLivePlayer | None = None
        self._speed_pill: _SpeedHoldPill | None = None
        self._popover: Any = None
        self._current_quality: str = "En iyi"
        self._current_speed: float = 1.0
        self._is_paused: bool = False
        self._live_delayed: bool = False
        self._root_bind_ids: list[tuple[str, str]] = []
        self._stream_tabs: list[_StreamTab] = []
        self._active_tab_id: str | None = None
        self._restored_tabs_for_user_id: int | None = None
        self._tab_widgets: list[ctk.CTkFrame] = []
        self._tab_pill_map: dict[str, ctk.CTkFrame] = {}
        self._tab_drag_tid: str | None = None
        self._tab_drag_start_x: int = 0
        self._tab_drag_moved: bool = False
        self._tab_drag_active: bool = False
        self._tab_drag_offset_x: float = 0.0
        self._tab_drag_cur_x: float = 0.0
        self._tab_drag_scale: float = 0.0
        self._tab_drop_tid: str | None = None
        self._tab_pill_widths: dict[str, int] = {}
        self._tab_pill_x: dict[str, float] = {}
        self._tab_pill_target_x: dict[str, float] = {}
        self._tab_pill_idle_bg: dict[str, str] = {}
        self._tab_anim_after_id: str | None = None
        self._player_ui_cache: dict[str, Any] = {}

        # Sarma (seek) ve VOD kayıt zamanlayıcısı
        self._scrubbing: bool = False
        self._seek_min: float = 0.0
        self._seek_max: float = 100.0
        self._last_vod_save_ts: float = 0.0
        self._vod_timer_after_id: str | None = None
        self._vol_save_after_id: str | None = None
        self._last_status_dot_color: str = ""
        self._media = get_media_cache()
        self._vod_panel_open: bool = False
        self._vod_panel_channel: ChannelInfo | None = None
        self._sb_render_gen: int = 0
        self._sb_render_sig: Any = None
        self._sb_refresh_after_id: str | None = None
        self._sb_refresh_angle: int = 0
        self._sb_refresh_continuous: bool = False

        # Sohbet durumu
        self._chat_handle: ChatHandle | None = None
        self._chat_queue: deque[tuple[float, ChatMessage]] = deque()
        self._chat_queue_lock = threading.Lock()
        self._chat_flush_scheduled = False
        self._chat_delay_after_id: str | None = None
        self._chat_status_text: str = t("chat.ready")
        self._chat_font_size: int = 11
        self._chat_auto_scroll: bool = True
        self._chat_msg_count: int = 0
        self._chat_raw_colors: OrderedDict[str, str] = OrderedDict()
        self._chat_msg_authors: dict[str, str] = {}
        self._pending_emotes: dict[str, list[tuple[str, int, tuple[str, ...], int]]] = {}
        self._loaded_emote_batch: dict[str, Any] = {}
        self._emote_batch_after_id: str | None = None
        self._emote_tag_seq: int = 0
        self._chat_photo_refs: OrderedDict[tuple[str, int], Any] = OrderedDict()
        self._chat_line_tags: deque[tuple[str, ...]] = deque()
        self._chat_line_usr_tags: deque[tuple[str, ...]] = deque()
        self._chat_usr_tag_counts: dict[str, int] = {}
        self._badge_photos: dict[tuple[str, int, str], Any] = {}
        self._channel_sub_badges: dict[str, str] = {}
        self._channel_badges_loaded: bool = False
        self._channel_badges_seq: int = 0
        self._pending_sub_badge_slots: list[tuple[str, str, str, int]] = []
        self._emote_manager = ThirdPartyEmoteManager()
        self._channel_third_party_emotes: dict[str, str] = {}
        self._third_party_emotes_seq: int = 0
        self._theater_chat_open: bool = True
        self._ensure_chat_overlay_state()

        # Ana 3 sütunlu + üst sekme çubuğu ızgarası
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)

        self._build_left_sidebar()
        self._build_center_stage()
        self._build_right_chat()

        self.vod_panel = ChannelVodPanel(
            self,
            app=self.app,
            theme_manager=self.theme_manager,
            on_select_vod=self.play_vod,
            on_watch_live=self.play_channel,
            on_middle_click_vod=self.open_vod_in_new_tab,
            on_middle_click_live=self.open_channel_in_new_tab,
        )

        self._unsub = self.theme_manager.subscribe(self._on_theme_changed)
        self._lang_unsub = (
            self.app.language_manager.subscribe(self.apply_language)
            if getattr(self.app, "language_manager", None) is not None
            else None
        )
        self._player_resize_after_id: str | None = None
        self._last_responsive_widths: tuple[int, int, int] | None = None
        self.bind("<Configure>", self._on_player_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.apply_theme(self.theme_manager.current)
        self._schedule_periodic_tick()

    def _on_player_configure(self, _event: tk.Event) -> None:
        if self._mini_mode and (
            getattr(self, "_mini_resize_active", False)
            or getattr(self, "_mini_drag_active", False)
        ):
            return
        if self._player_resize_after_id:
            try:
                self.after_cancel(self._player_resize_after_id)
            except Exception:
                pass
        self._player_resize_after_id = self.after(50, self.on_dpi_or_resize_changed)

    def on_dpi_or_resize_changed(self) -> None:
        self._player_resize_after_id = None
        if not self.winfo_exists():
            return
        if self._mini_mode:
            self.reposition_mini_player()
            return
        try:
            scale = get_window_scaling_factor(self.app)
            lw = max(480, int(round(self.winfo_width() / scale)))
        except Exception:
            lw = 1280
        if lw < 500:
            return

        if lw >= 1280:
            sb_w, chat_w, vol_w = 268, 340, 88
        elif lw >= 1020:
            sb_w = max(210, int(round(lw * 0.205)))
            chat_w = max(250, int(round(lw * 0.255)))
            vol_w = 80
        else:
            sb_w = max(188, int(round(lw * 0.21)))
            chat_w = max(220, int(round(lw * 0.26)))
            vol_w = 68

        sig = (sb_w, chat_w, vol_w)
        if sig != self._last_responsive_widths:
            self._last_responsive_widths = sig
            try:
                self.left_sidebar.configure(width=sb_w)
                self.chat_panel.configure(width=chat_w)
                for bar in self._control_bars:
                    bar.vol_slider.configure(width=vol_w)
            except Exception:
                pass

        try:
            self.sb_channel_list.refresh_dpi_scaling()
            self._configure_chat_tags(self.theme_manager.current)
        except Exception:
            pass

    # ======================================================================
    # Orta Video Sahnesi İnşası
    # ======================================================================

    def _build_center_stage(self) -> None:
        self.stream_tab_bar = ctk.CTkFrame(self, height=40, corner_radius=0)
        self.stream_tab_bar.grid(row=0, column=1, columnspan=2, sticky="ew")
        self.stream_tab_bar.grid_propagate(False)
        self.stream_tab_bar.grid_rowconfigure(0, weight=1)
        self.stream_tab_bar.grid_columnconfigure(0, weight=1)

        self.stream_tabs_inner = ctk.CTkFrame(self.stream_tab_bar, fg_color="transparent", corner_radius=0)
        self.stream_tabs_inner.grid(row=0, column=0, sticky="nsew", padx=(8, 8), pady=(0, 1))

        self.stream_tab_border = ctk.CTkFrame(self.stream_tab_bar, height=1, corner_radius=0)
        self.stream_tab_border.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw")

        self.center_stage = ctk.CTkFrame(self, corner_radius=0)
        self.center_stage.grid(row=1, column=1, sticky="nsew")
        self.center_stage.grid_rowconfigure(0, weight=0)
        self.center_stage.grid_rowconfigure(1, weight=1)
        self.center_stage.grid_rowconfigure(2, weight=0)
        self.center_stage.grid_columnconfigure(0, weight=1)

        self.status_bar = ctk.CTkFrame(self.center_stage, height=40, corner_radius=0)
        self.status_bar.grid(row=0, column=0, sticky="ew")
        self.status_bar.grid_propagate(False)
        self.status_bar.grid_columnconfigure(2, weight=1)

        self.sidebar_toggle_btn = ctk.CTkButton(
            self.status_bar,
            text="",
            width=36,
            height=32,
            corner_radius=7,
            border_width=0,
            fg_color="transparent",
            hover=False,
            command=self.toggle_sidebar,
        )
        self.sidebar_toggle_btn.grid(row=0, column=0, padx=(10, 8), pady=4)
        self._redraw_sidebar_toggle = attach_glow_hover(self.sidebar_toggle_btn, self._draw_sidebar_toggle)

        self.stream_badge = ctk.CTkFrame(self.status_bar, corner_radius=7, height=26)
        self.stream_badge.grid(row=0, column=1, padx=(0, 10), pady=7)
        self.stream_dot_lbl = ctk.CTkLabel(self.stream_badge, text="")
        self.stream_dot_lbl.pack(side="left", padx=(8, 4), pady=3)
        self.stream_badge_lbl = ctk.CTkLabel(
            self.stream_badge,
            text=t("player.status.ready"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
        )
        self.stream_badge_lbl.pack(side="left", padx=(0, 9), pady=3)

        self.stream_title_lbl = ctk.CTkLabel(
            self.status_bar,
            text=t("player.status.no_channel"),
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        self.stream_title_lbl.grid(row=0, column=2, sticky="ew", padx=(0, 12))

        self._build_mini_hud()

        self.video_holder = tk.Frame(
            self.center_stage,
            bg="#000000",
            bd=0,
            highlightthickness=0,
            width=2,
            height=2,
        )
        self.video_holder.grid(row=1, column=0, sticky="nsew")
        self.video_holder.grid_propagate(False)
        self.video_holder.grid_rowconfigure(0, weight=1)
        self.video_holder.grid_columnconfigure(0, weight=1)

        self.video_surface = tk.Frame(
            self.video_holder,
            bg="#000000",
            bd=0,
            highlightthickness=0,
        )
        self.video_surface.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
        self.video_surface.bind("<ButtonPress-1>", lambda _e: self._on_video_left_down())
        self.video_surface.bind("<ButtonRelease-1>", lambda _e: self._on_video_left_up())
        self.video_surface.bind("<Double-Button-1>", lambda _e: self._on_video_double_click())
        self.video_surface.bind("<Motion>", self._on_stage_pointer_motion, add="+")
        self.video_holder.bind("<Motion>", self._on_stage_pointer_motion, add="+")

        self.state_overlay = ctk.CTkFrame(self.video_holder, corner_radius=0)
        self.state_overlay.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
        self.state_overlay.bind("<Motion>", self._on_stage_pointer_motion, add="+")

        self.overlay_card = ctk.CTkFrame(self.state_overlay, corner_radius=16, border_width=1)
        self.overlay_card.place(relx=0.5, rely=0.5, anchor="center")

        self.overlay_logo_lbl = ctk.CTkLabel(self.overlay_card, text="")
        self.overlay_logo_lbl.pack(pady=(24, 10))

        self.overlay_title_lbl = ctk.CTkLabel(
            self.overlay_card,
            text=t("player.overlay.ready_title"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=18, weight="bold"),
        )
        self.overlay_title_lbl.pack(padx=32)

        self.overlay_desc_lbl = ctk.CTkLabel(
            self.overlay_card,
            text=t("player.overlay.ready_desc"),
            wraplength=420,
            justify="center",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.overlay_desc_lbl.pack(padx=32, pady=(6, 18))

        self.overlay_retry_btn = ctk.CTkButton(
            self.overlay_card,
            text=t("player.overlay.retry"),
            height=40,
            width=150,
            corner_radius=9,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._retry_last_stream,
        )

        self._docked_bar = self._build_controls_bar(self.center_stage, is_overlay=False)
        self.controls_deck = self._docked_bar.deck
        self.controls_deck.grid(row=2, column=0, sticky="ew")

        self._controls_overlay_win = self._create_controls_overlay_window()
        self._speed_pill = _SpeedHoldPill(
            self.app,
            self.theme_manager.current,
            self._fs_helper._top_hwnd,
        )
        self._overlay_bar = self._build_controls_bar(self._controls_overlay_win, is_overlay=True)
        self._overlay_bar.deck.pack(fill="both", expand=True)
        self._control_bars: tuple[_ControlsBarWidgets, ...] = (self._docked_bar, self._overlay_bar)

        self.seek_slider = self._docked_bar.seek_slider
        self.play_pause_btn = self._docked_bar.play_pause_btn
        self.mute_btn = self._docked_bar.mute_btn
        self.vol_slider = self._docked_bar.vol_slider
        self.vol_pct_lbl = self._docked_bar.vol_pct_lbl
        self.boost_btn = self._docked_bar.boost_btn
        self.time_lbl = self._docked_bar.time_lbl
        self.clip_btn = self._docked_bar.clip_btn
        self.screenshot_btn = self._docked_bar.screenshot_btn
        self.settings_btn = self._docked_bar.settings_btn
        self.theater_btn = self._docked_bar.theater_btn
        self.fs_btn = self._docked_bar.fs_btn
        self.live_edge_btn = self._docked_bar.live_edge_btn

        self.video_holder.bind("<Configure>", self._on_overlay_anchor_configure, add="+")
        self._root_bind_ids.append(
            ("<Configure>", self.app.bind("<Configure>", self._on_overlay_anchor_configure, add="+"))
        )
        self._root_bind_ids.append(
            ("<Unmap>", self.app.bind("<Unmap>", self._on_app_unmap, add="+"))
        )

    # ======================================================================
    # libmpv Bağlama, Tercih Eşitleme ve Durum Güncelleme
    # ======================================================================

    def _register_mpv_key_bindings(self, player: ZenLivePlayer) -> None:
        """Video yüzeyi (HWND) odaktayken tüm klavye kısayollarını UI thread'ine yönlendirir."""
        bindings = {
            "SPACE": self.toggle_pause,
            "LEFT": lambda: self.seek_relative(-5.0),
            "RIGHT": lambda: self.seek_relative(5.0),
            "UP": lambda: self.adjust_volume(5),
            "DOWN": lambda: self.adjust_volume(-5),
            "m": self.toggle_mute,
            "M": self.toggle_mute,
            "f": self.toggle_fullscreen,
            "F": self.toggle_fullscreen,
            "F11": self.app.toggle_app_fullscreen,
            "MBTN_LEFT_DBL": lambda p=player: self._on_video_double_click(p),
            "ESC": self.handle_escape,
            "t": self.toggle_theater_mode,
            "T": self.toggle_theater_mode,
            "u": self.toggle_shader,
            "U": self.toggle_shader,
            "i": self.toggle_mpv_stats,
            "I": self.toggle_mpv_stats,
            "s": self.take_screenshot,
            "S": self.take_screenshot,
            "c": self.save_30s_clip,
            "C": self.save_30s_clip,
        }
        for key_name, action in bindings.items():
            player.bind_key(key_name, lambda fn=action: self.app.call_ui(fn))
        player.bind_key_press_release(
            "MBTN_LEFT",
            on_down=lambda p=player: self.app.call_ui(lambda pl=p: self._on_video_left_down(pl)),
            on_up=lambda p=player: self.app.call_ui(lambda pl=p: self._on_video_left_up(pl)),
        )

    def sync_preferences_to_player(self) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return

        boost = prefs.boost if prefs.boost in BOOST_STEPS else 100
        raw_vol = int(prefs.extra.get("volume_raw", prefs.volume))
        vol = max(0, min(boost, raw_vol))

        for bar in self._control_bars:
            bar.vol_slider.configure(to=max(100, boost))
            bar.vol_slider.set(vol)
            bar.vol_pct_lbl.configure(text=t("controls.muted") if prefs.muted else f"{vol}%")

        if prefs.quality in QUALITY_PRESETS:
            self._current_quality = prefs.quality

        self._current_speed = float(prefs.playback_speed or 1.0)

        if self._chat_open != bool(prefs.chat_open) and not self._fs_helper.active:
            self._chat_open = bool(prefs.chat_open)
            self._apply_pane_visibility()

        self._sync_chat_composer_visibility()
        self._update_boost_icon()
        self._update_speaker_icon(self.theme_manager.current)

        video_kwargs = self._get_video_settings_kwargs()
        if self.player is not None:
            self.player.apply_video_settings(**video_kwargs)
            self.player.set_volume(vol)
            self.player.set_mute(prefs.muted)
            self.player.set_speed(prefs.playback_speed)

        keep_bg = self._keep_bg_streams_playing()
        for tab in self._stream_tabs:
            if tab.tab_id == self._active_tab_id or tab.player is None:
                continue
            if keep_bg:
                self._resume_live_tab_proxy(tab)
                tab.player.apply_video_settings(**video_kwargs)
                tab.player.throttle_for_background(True, keep_playing=True)
            else:
                tab.player.throttle_for_background(True)
                self._pause_live_tab_proxy(tab)

    def _on_mpv_state_bg(self, tab_id: str, state: PlayerState) -> None:
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if tab is not None:
            tab.latest_state = state
        if tab_id != self._active_tab_id:
            return
        with self._state_lock:
            self._latest_state = state
            if self._state_flush_pending:
                return
            self._state_flush_pending = True
        self.app.call_ui(self._flush_player_state_ui)

    def _flush_player_state_ui(self) -> None:
        with self._state_lock:
            state = self._latest_state
            self._state_flush_pending = False
        if not self.winfo_exists():
            return

        cache = self._player_ui_cache
        paused_flag = bool(state.paused)
        self._is_paused = paused_flag
        if cache.get("paused") != paused_flag:
            cache["paused"] = paused_flag
            icon = get_play_icon("#FFFFFF", size=18) if paused_flag else get_pause_icon("#FFFFFF", size=18)
            for bar in self._control_bars:
                bar.play_pause_btn.configure(image=icon)

        if state.is_vod:
            self._live_delayed = False
            dur = state.duration if (state.duration and state.duration > 0) else 0.0
            pos = state.position if (state.position is not None and state.position >= 0) else 0.0
            t_key = (f"{format_duration(pos)} / {format_duration(dur)}", "#FFFFFF")
            if cache.get("time") != t_key:
                cache["time"] = t_key
                for bar in self._control_bars:
                    bar.time_lbl.configure(text=t_key[0], text_color=t_key[1])
            if dur > 1.0 and not self._scrubbing:
                self._seek_min = 0.0
                self._seek_max = dur
                b_key = ("vod", round(dur, 1))
                if cache.get("seek_bounds") != b_key:
                    cache["seek_bounds"] = b_key
                    sk = self._seek_style_kwargs()
                    for bar in self._control_bars:
                        bar.seek_slider.configure(from_=0.0, to=dur, **sk)
                clamped_pos = min(dur, max(0.0, pos))
                for bar in self._control_bars:
                    bar.seek_slider.set(clamped_pos)
            if cache.get("live_edge_vis") is not False:
                cache["live_edge_vis"] = False
                for bar in self._control_bars:
                    bar.live_edge_btn.pack_forget()
            if self._chat_handle is not None and pos > 0:
                self._chat_handle.update_vod_time(pos)
        else:
            active_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
            if self._flush_live_dvr_state_ui(state, active_tab):
                return

            if cache.get("live_edge_vis") is not True or not self.live_edge_btn.winfo_manager():
                cache["live_edge_vis"] = True
                for bar in self._control_bars:
                    if not bar.live_edge_btn.winfo_manager():
                        bar.live_edge_btn.pack(side="left", padx=(0, 4))

            s_range = state.seekable_range
            pos = state.position
            if s_range and (s_range[1] - s_range[0]) > 1.0:
                start, end = s_range
                cur = pos if pos is not None else end
                behind = max(0.0, end - cur)
                at_live = (behind <= LIVE_DELAY_THRESHOLD_SEC) and (not state.paused)
                self._live_delayed = not at_live

                if at_live:
                    t_key = (format_duration(max(0.0, cur - start)), "#FFFFFF")
                    if cache.get("time") != t_key:
                        cache["time"] = t_key
                        for bar in self._control_bars:
                            bar.time_lbl.configure(text=t_key[0], text_color=t_key[1])
                    if not self._scrubbing:
                        self._seek_min = start
                        self._seek_max = end
                        b_key = ("live", round(start, 1), round(end, 1))
                        if cache.get("seek_bounds") != b_key:
                            cache["seek_bounds"] = b_key
                            sk = self._seek_style_kwargs()
                            for bar in self._control_bars:
                                bar.seek_slider.configure(from_=start, to=end, **sk)
                        for bar in self._control_bars:
                            bar.seek_slider.set(end)
                    if cache.get("live_dot") != "#EF4444":
                        cache["live_dot"] = "#EF4444"
                        dot_icon = get_live_dot_icon("#EF4444", size=8)
                        for bar in self._control_bars:
                            bar.live_edge_btn.configure(
                                state="normal",
                                text=f" {t('controls.live_btn')}",
                                image=dot_icon,
                                fg_color="transparent",
                                hover_color="#27272A",
                                border_width=0,
                                text_color="#FFFFFF",
                            )
                else:
                    delay_txt = (
                        t("player.behind_live", time=format_duration(behind))
                        if behind > LIVE_DELAY_THRESHOLD_SEC
                        else t("player.paused")
                    )
                    t_key = (delay_txt, "#F59E0B")
                    if cache.get("time") != t_key:
                        cache["time"] = t_key
                        for bar in self._control_bars:
                            bar.time_lbl.configure(text=t_key[0], text_color=t_key[1])
                    if not self._scrubbing:
                        self._seek_min = start
                        self._seek_max = end
                        b_key = ("live", round(start, 1), round(end, 1))
                        if cache.get("seek_bounds") != b_key:
                            cache["seek_bounds"] = b_key
                            sk = self._seek_style_kwargs()
                            for bar in self._control_bars:
                                bar.seek_slider.configure(from_=start, to=end, **sk)
                        clamped_cur = min(end, max(start, cur))
                        for bar in self._control_bars:
                            bar.seek_slider.set(clamped_cur)
                    if cache.get("live_dot") != "#F59E0B":
                        cache["live_dot"] = "#F59E0B"
                        dot_icon = get_live_dot_icon("#F59E0B", size=8)
                        for bar in self._control_bars:
                            bar.live_edge_btn.configure(
                                state="normal",
                                text=f" {t('controls.live_btn')}",
                                image=dot_icon,
                                fg_color="transparent",
                                hover_color="#27272A",
                                border_width=0,
                                text_color="#FFFFFF",
                            )
            else:
                self._live_delayed = False
                t_key = (format_duration(pos or 0.0), "#FFFFFF")
                if cache.get("time") != t_key:
                    cache["time"] = t_key
                    for bar in self._control_bars:
                        bar.time_lbl.configure(text=t_key[0], text_color=t_key[1])
                if cache.get("seek_bounds") != "default":
                    cache["seek_bounds"] = "default"
                    sk = self._seek_style_kwargs()
                    for bar in self._control_bars:
                        bar.seek_slider.configure(**sk)
                if cache.get("live_dot") != "#EF4444":
                    cache["live_dot"] = "#EF4444"
                    dot_icon = get_live_dot_icon("#EF4444", size=8)
                    for bar in self._control_bars:
                        bar.live_edge_btn.configure(
                            state="normal",
                            text=f" {t('controls.live_btn')}",
                            image=dot_icon,
                            fg_color="transparent",
                            hover_color="#27272A",
                            border_width=0,
                            text_color="#FFFFFF",
                        )

    def _on_mpv_end_bg(self, tab_id: str, reason: str) -> None:
        self.app.call_ui(lambda: self._handle_stream_ended_ui(tab_id, reason))

    def _handle_stream_ended_ui(self, tab_id: str, reason: str) -> None:
        if not self.winfo_exists():
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if tab is None:
            return
        if tab.is_vod:
            if tab_id == self._active_tab_id:
                self.save_current_vod_position()
            return
        if getattr(tab, "dvr_mode", False):
            if tab_id == self._active_tab_id and not self._user_stopped:
                self._handle_dvr_stream_ended(tab, reason)
            return

        if tab_id != self._active_tab_id:
            if getattr(tab, "bg_paused_live", False):
                return
            tab.started = False
            tab.error_msg = t("error.stream_ended", reason=reason)
            return
        if self._user_stopped:
            return

        prefs = self.app.current_prefs
        auto_rec = bool(prefs.extra.get("auto_reconnect", True)) if prefs else True
        if auto_rec and tab.channel is not None and tab.reconnect_attempts < 3:
            tab.reconnect_attempts += 1
            ch = tab.channel
            if self._reconnect_after_id:
                try:
                    self.after_cancel(self._reconnect_after_id)
                except Exception:
                    pass
            self._reconnect_after_id = self.after(
                3200,
                lambda tid=tab_id, c=ch: self._reconnect_tab(tid, c),
            )
        else:
            self._show_overlay(
                title=t("player.overlay.ended_title"),
                desc=t("player.overlay.ended_desc", reason=reason),
                show_retry=tab.channel is not None,
            )

    def _reconnect_tab(self, tab_id: str, channel: ChannelInfo) -> None:
        """Kopan yayını yalnızca aynı sekme hâlâ etkinse yeniden bağlar."""
        self._reconnect_after_id = None
        if self._active_tab_id != tab_id or not any(t.tab_id == tab_id for t in self._stream_tabs):
            return
        self.play_channel(channel, is_retry=True, force_reload=True)

    def set_platform(
        self,
        platform_id: str,
        channel: ChannelInfo | None = None,
        vod: VodInfo | None = None,
    ) -> None:
        """Aktif platformu ayarlar, yan paneli yeniler ve istenirse kanalı/VOD'u başlatır."""
        pid = (platform_id or "kick").strip().lower()
        platform_changed = pid != self.platform_id
        self.platform_id = pid

        prov = self.app.registry.get(pid)
        disp = prov.platform_meta.display_name if prov else pid.capitalize()
        if pid in ("kick", "twitch"):
            self.sb_plat_logo.configure(image=get_platform_wordmark(pid, height=22))
            self.sb_plat_title.grid_remove()
        else:
            self.sb_plat_logo.configure(image=get_platform_logo(pid, size=22))
            self.sb_plat_title.configure(text=disp)
            self.sb_plat_title.grid(row=0, column=1, sticky="w")

        if platform_changed:
            self._close_add_drawer(immediate=True)

        self._render_sidebar_channels(force=platform_changed, reset_scroll=platform_changed)
        self._restore_saved_stream_tabs_if_needed()

        if self.player is not None:
            self.player.throttle_for_background(False)
            prefs = self.app.current_prefs
            if prefs:
                self.player.set_mute(prefs.muted)

        active_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if vod is not None:
            self.play_vod(vod)
        elif channel is not None:
            self.play_channel(channel)
        elif active_tab is not None and (active_tab.started or active_tab.loading):
            self._update_header_for_tab(active_tab)
        else:
            self.app.update_window_title()

    def on_view_hidden(self) -> None:
        """Kullanıcı Ana Sayfa veya Ayarlar ekranına geçtiğinde VOD konumunu kaydeder ve overlay barı gizler."""
        self._close_add_drawer(immediate=True)
        self.save_current_vod_position()
        self._set_controls_overlay_visible(False, immediate=True)
        if self._fs_helper.active:
            self.exit_fullscreen()
        if self._theater_mode:
            self._theater_mode = False
            self._stop_pointer_watch()
            self.app.set_chrome_visible(topbar_visible=True)
            self._fs_controls_visible = True
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)

    def _stop_all_provider_proxies(self) -> None:
        """Önceki canlı yayın/VOD streamlink vekil süreçlerini temizler."""
        for prov in self.app.registry.all():
            for attr in ("stop_stream_proxy", "stop_vod_proxy"):
                stopper = getattr(prov, attr, None)
                if callable(stopper):
                    try:
                        stopper()
                    except Exception as exc:
                        _log.debug("Sağlayıcı proxy durdurma hatası (%s): %s", attr, exc)

    def _show_overlay(self, title: str, desc: str, show_retry: bool) -> None:
        self._state_overlay_visible = True
        self._set_state_card_visible(True)
        self._state_card_since = time.monotonic()
        self._cancel_video_pointer_gesture(restore_speed=True, immediate_hide=True)
        self.overlay_title_lbl.configure(text=title)
        self.overlay_desc_lbl.configure(text=desc)
        if show_retry:
            self.overlay_retry_btn.pack(pady=(0, 24))
        else:
            self.overlay_retry_btn.pack_forget()
        self.state_overlay.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
        self.state_overlay.lift()

    def _hide_overlay(self) -> None:
        self._state_overlay_visible = False
        self.state_overlay.place_forget()

    def _update_status_header(self, badge: str, dot_color: str, title: str, meta: str = "") -> None:
        self._last_status_dot_color = dot_color
        self.stream_dot_lbl.configure(image=get_live_dot_icon(dot_color, size=9))
        self.stream_badge_lbl.configure(text=badge)
        self.stream_title_lbl.configure(text=title)
        if self._mini_mode:
            self._sync_mini_bar_content()

    def _draw_sidebar_toggle(self, progress: float) -> None:
        p = self.theme_manager.current
        self.sidebar_toggle_btn.configure(
            image=get_menu_icon(
                p.text_primary if progress > 0.05 else p.text_secondary,
                size=22,
                glow_color=p.border_focus if p.is_light else p.accent,
                glow_alpha=progress,
            )
        )

    def handle_keypress(self, event: tk.Event) -> None:
        """Ana pencereden gelen klavye kısayollarını işler (metin girişleri odaktayken yoksayar)."""
        focused = self.focus_get()
        is_text_input = isinstance(focused, (tk.Entry, ctk.CTkEntry)) or (
            isinstance(focused, tk.Text) and str(focused.cget("state")) != "disabled"
        )
        if is_text_input:
            if event.keysym == "Escape":
                self.focus_set()
            return

        sym = event.keysym
        low = sym.lower()
        ctrl_held = bool(int(getattr(event, "state", 0)) & 0x0004)
        shift_held = bool(int(getattr(event, "state", 0)) & 0x0001)
        if ctrl_held:
            if sym in ("Tab", "Next"):
                self.switch_stream_tab_relative(-1 if shift_held else 1)
                return
            if sym in ("ISO_Left_Tab", "Prior"):
                self.switch_stream_tab_relative(-1)
                return
            if low == "w" and self._active_tab_id:
                self.close_stream_tab(self._active_tab_id)
                return
            if sym.isdigit() and 1 <= int(sym) <= self.MAX_STREAM_TABS:
                idx = int(sym) - 1
                if idx < len(self._stream_tabs):
                    self.switch_stream_tab(self._stream_tabs[idx].tab_id)
                return

        if sym == "space":
            self.toggle_pause()
        elif sym == "Left":
            self.seek_relative(-5.0)
        elif sym == "Right":
            self.seek_relative(5.0)
        elif sym == "Up":
            self.adjust_volume(5)
        elif sym == "Down":
            self.adjust_volume(-5)
        elif low == "m":
            self.toggle_mute()
        elif low == "f":
            self.toggle_fullscreen()
        elif sym == "Escape":
            self.handle_escape()
        elif low == "t":
            self.toggle_theater_mode()
        elif low == "u":
            self.toggle_shader()
        elif low in ("i", "idotless"):
            self.toggle_mpv_stats()
        elif low == "s":
            self.take_screenshot()
        elif low == "c":
            self.save_30s_clip()

    def _schedule_periodic_tick(self) -> None:
        if not self.winfo_exists():
            return
        now = time.monotonic()
        if self._is_vod_playing and (now - self._last_vod_save_ts) >= 30.0:
            self.save_current_vod_position()
        self._vod_timer_after_id = self.after(5000, self._schedule_periodic_tick)

    def _cancel_all_after_jobs(self) -> None:
        self._unbind_add_drawer_outside_click()
        for aid_attr in (
            "_add_drawer_anim_id",
            "_add_btn_anim_id",
            "_refresh_btn_anim_id",
            "_player_resize_after_id",
        ):
            aid = getattr(self, aid_attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, aid_attr, None)
        self.sb_channel_list.dispose()
        self._cancel_tab_drag_anim()
        for attr in (
            "_vod_timer_after_id",
            "_chat_delay_after_id",
            "_poll_tick_after_id",
            "_composer_feedback_after_id",
            "_fs_poll_after_id",
            "_overlay_fade_after_id",
            "_mini_video_drag_after_id",
            "_mini_hover_after_id",
            "_mini_resize_after_id",
            "_reconnect_after_id",
            "_vol_save_after_id",
            "_sb_refresh_after_id",
            "_video_hold_after_id",
            "_video_click_after_id",
            "_video_hold_watchdog_id",
            "_tab_anim_after_id",
        ):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def shutdown(self) -> None:
        """Uygulama kapanırken veya oturum kapatılırken sohbeti ve tüm sekme libmpv örneklerini temiz biçimde durdurur."""
        self._user_stopped = True
        self._stream_request_seq += 1
        if self._mini_mode:
            self.exit_mini_player(restore_grid=False, reset_pos=True)
        self._cancel_video_pointer_gesture(restore_speed=False, immediate_hide=True)
        self._set_controls_overlay_visible(False, immediate=True)
        self._save_active_tab_state()
        self._persist_stream_tabs(sync=True)
        self._flush_volume_prefs_save()
        self.save_current_vod_position(sync=True)
        self._stop_chat()
        self._cancel_all_after_jobs()
        self._emote_manager.close()
        for tab in list(self._stream_tabs):
            self._dispose_tab(tab, sync=True)
        self._stream_tabs.clear()
        self._active_tab_id = None
        self.player = None
        self._stop_all_provider_proxies()

    def stop_playback_only(self, clear_tabs: bool = True) -> None:
        """Oturum değiştirirken açık sekmeleri temizler ve oynatmayı durdurur."""
        self._user_stopped = True
        self._stream_request_seq += 1
        self._cancel_tab_drag_anim()
        self._cancel_video_pointer_gesture(restore_speed=False, immediate_hide=True)
        self._flush_volume_prefs_save()
        self.save_current_vod_position()
        self._stop_chat()
        if self._reconnect_after_id:
            try:
                self.after_cancel(self._reconnect_after_id)
            except Exception:
                pass
            self._reconnect_after_id = None
        if clear_tabs:
            self._save_active_tab_state()
            self._persist_stream_tabs(sync=True)
            for tab in list(self._stream_tabs):
                self._dispose_tab(tab, sync=False)
            self._stream_tabs.clear()
            self._active_tab_id = None
            self._sync_vod_list_state(None)
            self._restored_tabs_for_user_id = None
            self._render_stream_tabs()
        elif self.player is not None:
            self.player.stop()
        self.player = None
        self._stop_all_provider_proxies()
        self.active_channel = None
        self.active_vod = None
        self._is_vod_playing = False
        self.app.update_window_title()
        if self._theater_mode:
            self._theater_mode = False
            self._stop_pointer_watch()
            self.app.set_chrome_visible(topbar_visible=True)
            self._fs_controls_visible = True
            self._style_mode_buttons(self.theme_manager.current)
        self._apply_pane_visibility()
        self._show_overlay(
            title=t("player.overlay.ready_title"),
            desc=t("player.overlay.ready_desc"),
            show_retry=False,
        )

    def apply_language(self, _code: str = "") -> None:
        if not self.winfo_exists():
            return
        self.sb_plat_title.configure(text=t("sidebar.channels"))
        self.sb_add_entry.configure(placeholder_text=t("sidebar.add_placeholder"))
        self.sb_add_submit_btn.configure(text=t("sidebar.add_btn"))
        self.sb_tab_live_btn.configure(text=t("sidebar.tab_live"))
        self.sb_tab_vod_btn.configure(text=t("sidebar.tab_vods"))
        self.overlay_retry_btn.configure(text=t("player.overlay.retry"))
        self.new_msgs_btn.configure(text=f"↓ {t('chat.jump_bottom')}")
        if not self.has_active_playback():
            self.stream_badge_lbl.configure(text=t("player.status.ready"))
            self.stream_title_lbl.configure(text=t("player.status.no_channel"))
            if self._state_overlay_visible:
                self.overlay_title_lbl.configure(text=t("player.overlay.ready_title"))
                self.overlay_desc_lbl.configure(text=t("player.overlay.ready_desc"))
        else:
            tab = next((item for item in self._stream_tabs if item.tab_id == self._active_tab_id), None)
            if tab is not None and tab.loading:
                self._update_loading_ui_for_tab(tab)
            elif tab is not None and not tab.error_msg and not tab.is_vod_list:
                self._update_header_for_tab(tab)
        for bar in self._control_bars:
            bar.live_edge_btn.configure(text=f" {t('controls.live_btn')}")
            bar.clip_btn.configure(text=t("controls.clip_label"))
        prefs = self.app.current_prefs
        if prefs is not None and prefs.muted:
            for bar in self._control_bars:
                bar.vol_pct_lbl.configure(text=t("controls.muted"))
        self._render_sidebar_channels(force=True)
        self._update_chat_channel_header()
        self._render_chat_overlays()
        self._sync_chat_composer_visibility()
        if self._mini_mode:
            self._sync_mini_hud_content()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self or event.widget is getattr(self, "_canvas", None):
            self._cancel_all_after_jobs()
            if self._unsub:
                self._unsub()
                self._unsub = None
            if getattr(self, "_lang_unsub", None):
                self._lang_unsub()
                self._lang_unsub = None
            if self._mini_hud is not None:
                self._mini_hud.destroy_safe()
                self._mini_hud = None
            if self._speed_pill is not None:
                self._speed_pill.destroy_safe()
                self._speed_pill = None
            if self._controls_overlay_win is not None:
                try:
                    if self._controls_overlay_win.winfo_exists():
                        self._controls_overlay_win.destroy()
                except Exception:
                    pass
                self._controls_overlay_win = None
            for seq, bid in self._root_bind_ids:
                try:
                    self.app.unbind(seq, bid)
                except Exception:
                    pass
            self._root_bind_ids.clear()
            self._pending_emotes.clear()
            self._loaded_emote_batch.clear()
            self._pending_sub_badge_slots.clear()
            self._chat_photo_refs.clear()
            self._chat_line_tags.clear()
            self._chat_line_usr_tags.clear()
            self._chat_usr_tag_counts.clear()
            self._stop_chat()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._player_ui_cache.clear()
        self.configure(fg_color=palette.bg)
        if self._speed_pill is not None:
            self._speed_pill.apply_theme(palette)

        self.left_sidebar.configure(fg_color=palette.sidebar)
        self.sb_channel_list.apply_theme(palette)
        self.sb_right_border.configure(fg_color=palette.divider)
        self.sb_plat_title.configure(text_color=palette.text_primary)
        self._apply_add_btn_visual(1.0 if self._add_btn_hovered else (0.7 if self._add_drawer_open else 0.0))
        self._style_add_drawer(palette)
        self._apply_refresh_btn_visual(1.0 if self._refresh_btn_hovered else 0.0)
        self.sb_tab_bar.configure(fg_color=palette.surface)
        self._style_sidebar_tabs(palette)

        self.center_stage.configure(fg_color="#000000")
        self.stream_tab_bar.configure(fg_color=palette.topbar)
        self.stream_tab_border.configure(fg_color=palette.divider)
        self._render_stream_tabs()
        self.video_holder.configure(bg="#000000")
        self.video_surface.configure(bg="#000000")

        self.status_bar.configure(fg_color=palette.surface)
        self._redraw_sidebar_toggle()
        self.stream_badge.configure(fg_color=palette.card)
        dot_color = self._last_status_dot_color or palette.text_muted
        self.stream_dot_lbl.configure(image=get_live_dot_icon(dot_color, size=9))
        self.stream_badge_lbl.configure(text_color=palette.text_primary)
        self.stream_title_lbl.configure(text_color=palette.text_primary)

        self.state_overlay.configure(fg_color=palette.bg)
        self.overlay_card.configure(fg_color=palette.card, border_color=palette.border)
        diamond_c = "#111827" if palette.is_light else "#FFFFFF"
        self.overlay_logo_lbl.configure(image=get_zenlive_logo_image(size=48, color=diamond_c))
        self.overlay_title_lbl.configure(text_color=palette.text_primary)
        self.overlay_desc_lbl.configure(text_color=palette.text_secondary)
        self.overlay_retry_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
        )

        sk = self._seek_style_kwargs()
        live_dot = get_live_dot_icon("#F59E0B" if self._live_delayed else "#EF4444", size=8)
        pp_icon = get_play_icon("#FFFFFF", size=18) if self._is_paused else get_pause_icon("#FFFFFF", size=18)
        clip_icon = get_clip_icon("#FFFFFF", "#09090B", size=18)
        camera_icon = get_camera_icon("#FFFFFF", size=18)
        gear_icon = get_gear_icon("#FFFFFF", size=18)
        for bar in self._control_bars:
            bar.deck.configure(fg_color="#09090B")
            bar.vol_pct_lbl.configure(text_color="#E4E4E7")
            bar.vol_slider.configure(
                fg_color="#3F3F46",
                progress_color="#FFFFFF",
                button_color="#FFFFFF",
                button_hover_color="#E4E4E7",
            )
            bar.seek_slider.configure(**sk)
            bar.live_edge_btn.configure(
                text=f" {t('controls.live_btn')}",
                image=live_dot,
                fg_color="transparent",
                hover_color="#27272A",
                border_width=0,
                text_color="#FFFFFF",
            )
            bar.play_pause_btn.configure(image=pp_icon)
            bar.clip_btn.configure(image=clip_icon, text_color="#FFFFFF")
            bar.screenshot_btn.configure(image=camera_icon)
            bar.settings_btn.configure(image=gear_icon)
        self._update_boost_icon()
        self._update_speaker_icon(palette)
        self._style_mode_buttons(palette)
        self._apply_mini_bar_theme(palette)
        if self._mini_mode:
            self.configure(border_color=palette.border_focus)

        self.chat_panel.configure(fg_color=palette.chat_bg)
        self.chat_left_border.configure(fg_color=palette.divider)
        self.chat_body.configure(fg_color=palette.chat_bg)
        self.new_msgs_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
        )
        self._configure_chat_tags(palette)
        self._apply_chat_overlay_theme(palette)
        self._apply_chat_composer_theme(palette)
        schedule_sync = getattr(self.app, "schedule_background_sync", None)
        if schedule_sync is not None and self.winfo_viewable():
            schedule_sync()
        else:
            sync_tk_backgrounds(self)

        if self.player is not None and self.app.current_prefs is not None:
            try:
                self.player.apply_video_settings(**self._get_video_settings_kwargs())
            except Exception as exc:
                _log.debug("Tema değişikliğinde video ayarları güncellenemedi: %s", exc)
