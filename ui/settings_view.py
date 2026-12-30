"""ZenLive Ayarlar ekranı: sade ve modern düzen (Genel, Temalar, Bildirimler)."""

from __future__ import annotations

import os
import re
import tkinter as tk
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import get_check_icon, get_platform_wordmark
from assets.media_cache import get_media_cache
from core.config import (
    BOOST_STEPS,
    LEGACY_KANALLAR_PATH,
    MONITOR_PANELS,
    MONITOR_RESOLUTIONS,
    QUALITY_PRESETS,
    SCALERS,
    describe_monitor_tuning,
    get_upscale_options_for_monitor,
    resolve_upscale_profile,
)
from core.display import get_window_scaling_factor, scaled_tk_font_px
from core.i18n import (
    LANGUAGE_TAB_TITLE,
    LanguageManager,
    get_language,
    translate_theme_description,
    translate_upscale_badge,
    translate_upscale_profile_desc,
    translate_upscale_profile_name,
    translate_upscale_profile_req,
    translate_upscale_tier,
)
from core.models import ChannelInfo
from providers.base import BasePlatformProvider
from themes.theme_manager import ThemePalette
from ui.widgets import (
    BADGE_RADIUS,
    BTN_RADIUS,
    FONT_FAMILY,
    INPUT_RADIUS,
    AnimatedToggleSwitch,
    ConfirmDialog,
    InfoIconButton,
    KickSessionDialog,
    TwitchSessionDialog,
    apply_hover_border,
    bind_clickable_tree,
    ellipsize,
    extract_initials,
    looks_like_script_or_code,
    refresh_hover_border,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["SettingsView"]

_MULTI_SPLIT_RE = re.compile(r"[\s,;]+")


class SettingsView(ctk.CTkFrame):
    """Sadeleştirilmiş 3 sekmeli Ayarlar görünümü: Genel, Temalar ve Bildirimler."""

    def __init__(self, master: Any, app: "ZenLiveApp") -> None:
        super().__init__(master, corner_radius=0)
        self.app = app
        self.theme_manager = app.theme_manager
        self.language_manager: LanguageManager = getattr(app, "language_manager", None) or LanguageManager(get_language())
        self._media = get_media_cache()

        self._active_tab: str = "general"  # "general" | "themes" | "notifications" | "language"
        self._loading_prefs: bool = False
        self._notif_render_gen: int = 0
        self._last_follows_sig: Any = None
        self._last_notif_sig: Any = None
        self._notif_chunk_after_id: str | None = None
        self._resize_after_id: str | None = None
        self._last_layout_mode: str = ""
        self._notif_rows: dict[str, list[dict[str, Any]]] = {"kick": [], "twitch": []}
        self._notif_col_refs: dict[str, dict[str, Any]] = {}
        self._theme_cards: dict[str, dict[str, Any]] = {}
        self._lang_cards: dict[str, dict[str, Any]] = {}
        self._upscale_cards: dict[str, dict[str, Any]] = {}
        self._follow_cards: dict[str, dict[str, Any]] = {}
        self._info_buttons: list[InfoIconButton] = []
        self._upscale_info_buttons: list[InfoIconButton] = []
        self._pref_rows: list[dict[str, Any]] = []
        self._pref_dividers: list[ctk.CTkFrame] = []
        self._upscale_profile_id: str = "fsrcnnx8"
        self.themes_pane: ctk.CTkFrame | None = None
        self.notifications_pane: ctk.CTkFrame | None = None
        self.language_pane: ctk.CTkFrame | None = None
        self._themes_built: bool = False
        self._notifs_built: bool = False
        self._language_built: bool = False
        self._applied_theme_id: str | None = None

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=p.bg,
            corner_radius=0,
            scrollbar_button_color=p.border,
            scrollbar_button_hover_color=p.text_muted,
        )
        self.scroll.grid(row=0, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self.content = ctk.CTkFrame(self.scroll, fg_color="transparent")
        self.content.grid(row=0, column=0, sticky="ew", padx=36, pady=24)
        self.content.grid_columnconfigure(0, weight=1)

        # ------------------------------------------------------------------
        # Üst Başlık ve Sade Sekme Seçici (Genel | Temalar | Bildirimler)
        # ------------------------------------------------------------------
        self.header_row = ctk.CTkFrame(self.content, fg_color="transparent")
        self.header_row.grid(row=0, column=0, sticky="ew", pady=(0, 18))
        self.header_row.grid_columnconfigure(0, weight=1)

        self.page_title_lbl = ctk.CTkLabel(
            self.header_row,
            text=self._t("settings.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=22, weight="bold"),
        )
        self.page_title_lbl.grid(row=0, column=0, sticky="w", padx=(2, 16))

        self.subtab_bar = ctk.CTkFrame(
            self.header_row,
            corner_radius=12,
            border_width=1,
            height=42,
            fg_color=p.surface,
            border_color=p.border,
        )
        self.subtab_bar.grid(row=0, column=1, sticky="e")
        self.subtab_bar.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="settings_tabs")

        self.tab_general_btn = ctk.CTkButton(
            self.subtab_bar,
            text=self._t("settings.tab.general"),
            width=106,
            height=34,
            corner_radius=9,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self.select_tab("general"),
        )
        self.tab_general_btn.grid(row=0, column=0, sticky="ew", padx=(4, 2), pady=4)
        apply_hover_border(self.tab_general_btn, self.theme_manager)

        self.tab_themes_btn = ctk.CTkButton(
            self.subtab_bar,
            text=self._t("settings.tab.themes"),
            width=106,
            height=34,
            corner_radius=9,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self.select_tab("themes"),
        )
        self.tab_themes_btn.grid(row=0, column=1, sticky="ew", padx=2, pady=4)
        apply_hover_border(self.tab_themes_btn, self.theme_manager)

        self.tab_notifs_btn = ctk.CTkButton(
            self.subtab_bar,
            text=self._t("settings.tab.notifications"),
            width=112,
            height=34,
            corner_radius=9,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self.select_tab("notifications"),
        )
        self.tab_notifs_btn.grid(row=0, column=2, sticky="ew", padx=2, pady=4)
        apply_hover_border(self.tab_notifs_btn, self.theme_manager)

        # Strict rule: 'Language' tab button label ALWAYS remains English
        self.tab_language_btn = ctk.CTkButton(
            self.subtab_bar,
            text=LANGUAGE_TAB_TITLE,
            width=106,
            height=34,
            corner_radius=9,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self.select_tab("language"),
        )
        self.tab_language_btn.grid(row=0, column=3, sticky="ew", padx=(2, 4), pady=4)
        apply_hover_border(self.tab_language_btn, self.theme_manager)

        # Sekme gövdeleri
        self.tab_holder = ctk.CTkFrame(self.content, fg_color="transparent")
        self.tab_holder.grid(row=1, column=0, sticky="ew")
        self.tab_holder.grid_columnconfigure(0, weight=1)

        self._build_general_tab(p)
        self.general_pane.grid(row=0, column=0, sticky="ew")
        self._style_subtabs(p)
        self._applied_theme_id = p.id

        self._unsub = self.theme_manager.subscribe(self.apply_theme)
        self._lang_unsub = self.language_manager.subscribe(self.apply_language)
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _t(self, key: str, **kwargs: Any) -> str:
        return self.language_manager.t(key, **kwargs)

    def _make_info_btn(self, master: Any, text: str | Any, wraplength: int = 310) -> InfoIconButton:
        btn = InfoIconButton(
            master,
            text=text,
            theme_manager=self.theme_manager,
            wraplength=wraplength,
        )
        self._info_buttons.append(btn)
        return btn

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self or event.widget is getattr(self, "_canvas", None):
            self._cancel_notif_chunk_job()
            if self._resize_after_id:
                try:
                    self.after_cancel(self._resize_after_id)
                except Exception:
                    pass
                self._resize_after_id = None
            if self._unsub:
                self._unsub()
                self._unsub = None
            if getattr(self, "_lang_unsub", None):
                self._lang_unsub()
                self._lang_unsub = None

    def _on_configure(self, _event: tk.Event) -> None:
        if self._resize_after_id:
            try:
                self.after_cancel(self._resize_after_id)
            except Exception:
                pass
        self._resize_after_id = self.after(50, self.on_dpi_or_resize_changed)

    def on_dpi_or_resize_changed(self) -> None:
        self._resize_after_id = None
        if not self.winfo_exists():
            return
        try:
            scale = get_window_scaling_factor(self.app)
            lw = max(400, int(round(self.winfo_width() / scale)))
        except Exception:
            lw = 1100
        if lw < 420:
            return

        compact = lw < 820
        mode = "compact" if compact else "wide"
        pad_outer = 16 if compact else 36
        self.content.grid_configure(padx=pad_outer, pady=16 if compact else 24)

        if mode != self._last_layout_mode:
            self._last_layout_mode = mode
            self._relayout_responsive_grids(compact=compact, lw=lw)

        if self._notifs_built and self._active_tab == "notifications":
            self._configure_notif_fonts(self.theme_manager.current)

    def _relayout_responsive_grids(self, *, compact: bool, lw: int) -> None:
        # 0. Üst başlık ve sekme çubuğu
        if compact:
            self.header_row.grid_columnconfigure(0, weight=1)
            self.header_row.grid_columnconfigure(1, weight=0)
            self.page_title_lbl.grid_configure(row=0, column=0, padx=0, pady=(0, 10))
            self.subtab_bar.grid_configure(row=1, column=0, sticky="ew")
        else:
            self.header_row.grid_columnconfigure(0, weight=1)
            self.header_row.grid_columnconfigure(1, weight=0)
            self.page_title_lbl.grid_configure(row=0, column=0, padx=(2, 16), pady=0)
            self.subtab_bar.grid_configure(row=0, column=1, sticky="e")

        # 1. Takip Listesi Kartları
        cards = [self._follow_cards[k]["card"] for k in self._follow_cards]
        if cards:
            if compact:
                self.follows_grid.grid_columnconfigure(0, weight=1, uniform="")
                self.follows_grid.grid_columnconfigure(1, weight=0, uniform="")
                for idx, c in enumerate(cards):
                    c.grid_configure(row=idx, column=0, padx=0, pady=6)
            else:
                self.follows_grid.grid_columnconfigure((0, 1), weight=1, uniform="follow_col")
                for idx, c in enumerate(cards):
                    r, col = divmod(idx, 2)
                    c.grid_configure(row=r, column=col, padx=(0 if col == 0 else 8, 0 if col == 1 else 8), pady=4)

        # 2. Oynatıcı & Monitör Sütunları
        if compact:
            self.playback_grid.grid_columnconfigure(0, weight=1)
            self.playback_grid.grid_columnconfigure(1, weight=0)
            self._quality_col.grid_configure(row=0, column=0, padx=0, pady=(0, 10))
            self._scaler_col.grid_configure(row=0, column=0)
            self._scaler_col.grid_configure(row=1, column=0, padx=0, pady=(0, 10))

            self._monitor_box.grid_columnconfigure((0, 1), weight=0)
            self._monitor_box.grid_columnconfigure(0, weight=1)
            for idx, mon_col in enumerate(self._mon_cols):
                mon_col.grid_configure(row=idx, column=0, padx=0, pady=(0, 8))
        else:
            self.playback_grid.grid_columnconfigure((0, 1), weight=1)
            self._quality_col.grid_configure(row=0, column=0, padx=(0, 10), pady=0)
            self._scaler_col.grid_configure(row=0, column=1, padx=(10, 0), pady=0)

            self._monitor_box.grid_columnconfigure((0, 1), weight=1)
            for idx, mon_col in enumerate(self._mon_cols):
                px = (0, 8) if idx == 0 else (8, 0)
                mon_col.grid_configure(row=0, column=idx, padx=px, pady=0)

        # 3. Temalar Izgarası
        if self._themes_built and self.themes_pane is not None:
            t_cards = [v["card"] for v in self._theme_cards.values()]
            if compact:
                self.theme_grid.grid_columnconfigure(0, weight=1, uniform="")
                self.theme_grid.grid_columnconfigure(1, weight=0, uniform="")
                for idx, card in enumerate(t_cards):
                    card.grid_configure(row=idx, column=0, padx=0, pady=6)
            else:
                self.theme_grid.grid_columnconfigure((0, 1), weight=1, uniform="theme_col")
                for idx, card in enumerate(t_cards):
                    r, c = divmod(idx, 2)
                    card.grid_configure(row=r, column=c, padx=(0 if c == 0 else 8, 0 if c == 1 else 8), pady=7)

        # 4. Bildirimler Sütunları
        if self._notifs_built and self.notifications_pane is not None:
            k_card = self._notif_col_refs.get("kick", {}).get("card")
            t_card = self._notif_col_refs.get("twitch", {}).get("card")
            if k_card is not None and t_card is not None:
                if compact:
                    self.notif_split.grid_columnconfigure(0, weight=1, uniform="")
                    self.notif_split.grid_columnconfigure(1, weight=0, uniform="")
                    k_card.grid_configure(row=0, column=0, padx=0, pady=(0, 10))
                    t_card.grid_configure(row=1, column=0, padx=0, pady=0)
                else:
                    self.notif_split.grid_columnconfigure((0, 1), weight=1, uniform="notif_cols")
                    k_card.grid_configure(row=0, column=0, padx=(0, 8), pady=0)
                    t_card.grid_configure(row=0, column=1, padx=(8, 0), pady=0)

        # 5. Language Kartları
        if self._language_built and self.language_pane is not None:
            l_cards = [v["card"] for v in self._lang_cards.values()]
            if compact:
                self.lang_grid.grid_columnconfigure(0, weight=1, uniform="")
                self.lang_grid.grid_columnconfigure(1, weight=0, uniform="")
                for idx, card in enumerate(l_cards):
                    card.grid_configure(row=idx, column=0, padx=0, pady=5)
            else:
                self.lang_grid.grid_columnconfigure((0, 1), weight=1, uniform="lang_col")
                for idx, card in enumerate(l_cards):
                    r, c = divmod(idx, 2)
                    card.grid_configure(row=r, column=c, padx=(0 if c == 0 else 8, 0 if c == 1 else 8), pady=5)

    # ======================================================================
    # SEKME 1: Genel (Takip Listeleri + Oynatıcı & Ses + Monitör & AI + Tercihler)
    # ======================================================================

    def _build_general_tab(self, p: ThemePalette | None = None) -> None:
        if p is None:
            p = self.theme_manager.current
        self.general_pane = ctk.CTkFrame(self.tab_holder, fg_color="transparent")
        self.general_pane.grid_columnconfigure(0, weight=1)

        # ------------------------------------------------------------------
        # Kart 1: Takip Listeleri (Kick & Twitch)
        # ------------------------------------------------------------------
        self.follows_card = ctk.CTkFrame(
            self.general_pane,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        self.follows_card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self.follows_card.grid_columnconfigure(0, weight=1)

        f_hdr = ctk.CTkFrame(self.follows_card, fg_color="transparent")
        f_hdr.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 12))

        self.follows_title_lbl = ctk.CTkLabel(
            f_hdr,
            text=self._t("settings.follows.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.follows_title_lbl.pack(side="left")

        self.follows_info_btn = self._make_info_btn(
            f_hdr,
            lambda: self._t("settings.follows.info"),
        )
        self.follows_info_btn.pack(side="left", padx=(6, 0))

        self.follows_grid = ctk.CTkFrame(self.follows_card, fg_color="transparent")
        self.follows_grid.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 18))
        self._build_follow_list_cards(p)

        # ------------------------------------------------------------------
        # Kart 2: Oynatıcı & Ses
        # ------------------------------------------------------------------
        self.player_cfg_card = ctk.CTkFrame(
            self.general_pane,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        self.player_cfg_card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self.player_cfg_card.grid_columnconfigure(0, weight=1)

        p_hdr = ctk.CTkFrame(self.player_cfg_card, fg_color="transparent")
        p_hdr.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 12))

        self.cfg_title_1 = ctk.CTkLabel(
            p_hdr,
            text=self._t("settings.player.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.cfg_title_1.pack(side="left")

        self.playback_grid = ctk.CTkFrame(self.player_cfg_card, fg_color="transparent")
        self.playback_grid.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 14))
        self.playback_grid.grid_columnconfigure((0, 1), weight=1)

        col_q = ctk.CTkFrame(self.playback_grid, fg_color="transparent")
        col_q.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self._quality_col = col_q

        q_hdr = ctk.CTkFrame(col_q, fg_color="transparent")
        q_hdr.pack(fill="x", pady=(0, 5))
        self.lbl_quality = ctk.CTkLabel(
            q_hdr,
            text=self._t("settings.player.quality"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.lbl_quality.pack(side="left")
        self._make_info_btn(
            q_hdr,
            lambda: self._t("settings.player.quality_info"),
        ).pack(side="left", padx=(5, 0))

        self.quality_menu = ctk.CTkOptionMenu(
            col_q,
            values=self._quality_display_values(),
            height=38,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface_alt,
            button_color=p.border,
            button_hover_color=p.card_hover,
            dropdown_fg_color=p.card,
            dropdown_hover_color=p.card_hover,
            dropdown_text_color=p.text_primary,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            command=lambda _v: self._persist_settings_from_controls(),
        )
        self.quality_menu.pack(fill="x")

        col_s = ctk.CTkFrame(self.playback_grid, fg_color="transparent")
        col_s.grid(row=0, column=1, sticky="ew", padx=(10, 0))
        self._scaler_col = col_s

        scaler_hdr = ctk.CTkFrame(col_s, fg_color="transparent")
        scaler_hdr.pack(fill="x", pady=(0, 5))
        self.lbl_scaler = ctk.CTkLabel(
            scaler_hdr,
            text=self._t("settings.player.scaler"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.lbl_scaler.pack(side="left")
        self._make_info_btn(
            scaler_hdr,
            lambda: self._t("settings.player.scaler_info"),
        ).pack(side="left", padx=(5, 0))

        self.scaler_menu = ctk.CTkOptionMenu(
            col_s,
            values=list(SCALERS),
            height=38,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface_alt,
            button_color=p.border,
            button_hover_color=p.card_hover,
            dropdown_fg_color=p.card,
            dropdown_hover_color=p.card_hover,
            dropdown_text_color=p.text_primary,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            command=lambda _v: self._persist_settings_from_controls(),
        )
        self.scaler_menu.pack(fill="x")

        boost_box = ctk.CTkFrame(self.player_cfg_card, fg_color="transparent")
        boost_box.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 18))
        self._boost_box = boost_box

        boost_hdr = ctk.CTkFrame(boost_box, fg_color="transparent")
        boost_hdr.pack(fill="x", pady=(0, 6))
        self.lbl_boost = ctk.CTkLabel(
            boost_hdr,
            text=self._t("settings.player.boost"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.lbl_boost.pack(side="left")
        self._make_info_btn(
            boost_hdr,
            lambda: self._t("settings.player.boost_info"),
        ).pack(side="left", padx=(5, 0))

        boost_labels = [f"{b}%" for b in BOOST_STEPS]
        self.boost_seg = ctk.CTkSegmentedButton(
            boost_box,
            values=boost_labels,
            height=38,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface,
            selected_color=p.accent,
            selected_hover_color=p.accent_hover,
            unselected_color=p.surface,
            unselected_hover_color=p.card_hover,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._on_boost_seg_changed,
        )
        self.boost_seg.pack(fill="x")

        # ------------------------------------------------------------------
        # Kart 3: Monitör & AI Upscale
        # ------------------------------------------------------------------
        self.monitor_card = ctk.CTkFrame(
            self.general_pane,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        self.monitor_card.grid(row=2, column=0, sticky="ew", pady=(0, 14))
        self.monitor_card.grid_columnconfigure(0, weight=1)

        mon_top = ctk.CTkFrame(self.monitor_card, fg_color="transparent")
        mon_top.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 12))

        self.lbl_monitor_hdr = ctk.CTkLabel(
            mon_top,
            text=self._t("settings.monitor.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.lbl_monitor_hdr.pack(side="left")

        # Mevcut monitör ayarlama özeti arayüzü bozmadan (i) ipucunda gösterilir
        self.mon_tuning_lbl = ctk.CTkLabel(
            mon_top,
            text=describe_monitor_tuning("1080p", "ips_va"),
            text_color=p.text_secondary,
        )
        self.monitor_info_btn = self._make_info_btn(
            mon_top,
            lambda: str(self.mon_tuning_lbl.cget("text")),
            wraplength=360,
        )
        self.monitor_info_btn.pack(side="left", padx=(6, 0))

        self._mon_res_to_lbl = dict(MONITOR_RESOLUTIONS)
        self._mon_lbl_to_res = {lbl: key for key, lbl in MONITOR_RESOLUTIONS}
        self._mon_panel_to_lbl = dict(MONITOR_PANELS)
        self._mon_lbl_to_panel = {lbl: key for key, lbl in MONITOR_PANELS}

        monitor_box = ctk.CTkFrame(self.monitor_card, fg_color="transparent")
        monitor_box.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 14))
        monitor_box.grid_columnconfigure((0, 1), weight=1)
        self._monitor_box = monitor_box

        mon_c0 = ctk.CTkFrame(monitor_box, fg_color="transparent")
        mon_c0.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.lbl_mon_res = ctk.CTkLabel(
            mon_c0,
            text=self._t("settings.monitor.res"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.lbl_mon_res.pack(fill="x", pady=(0, 4))
        self.mon_res_menu = ctk.CTkOptionMenu(
            mon_c0,
            values=[lbl for _k, lbl in MONITOR_RESOLUTIONS],
            height=36,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface_alt,
            button_color=p.border,
            button_hover_color=p.card_hover,
            dropdown_fg_color=p.card,
            dropdown_hover_color=p.card_hover,
            dropdown_text_color=p.text_primary,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            command=self._on_monitor_spec_changed,
        )
        self.mon_res_menu.pack(fill="x")

        mon_c1 = ctk.CTkFrame(monitor_box, fg_color="transparent")
        mon_c1.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        self.lbl_mon_panel = ctk.CTkLabel(
            mon_c1,
            text=self._t("settings.monitor.panel"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.lbl_mon_panel.pack(fill="x", pady=(0, 4))
        self.mon_panel_menu = ctk.CTkOptionMenu(
            mon_c1,
            values=[lbl for _k, lbl in MONITOR_PANELS],
            height=36,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface_alt,
            button_color=p.border,
            button_hover_color=p.card_hover,
            dropdown_fg_color=p.card,
            dropdown_hover_color=p.card_hover,
            dropdown_text_color=p.text_primary,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            command=self._on_monitor_spec_changed,
        )
        self.mon_panel_menu.pack(fill="x")
        self._mon_cols = (mon_c0, mon_c1)

        upscale_hdr_row = ctk.CTkFrame(self.monitor_card, fg_color="transparent")
        upscale_hdr_row.grid(row=2, column=0, sticky="ew", padx=20, pady=(2, 8))

        self.lbl_upscale_hdr = ctk.CTkLabel(
            upscale_hdr_row,
            text=self._t("settings.monitor.upscale_hdr"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        self.lbl_upscale_hdr.pack(side="left")
        self._make_info_btn(
            upscale_hdr_row,
            lambda: self._t("settings.monitor.upscale_info"),
        ).pack(side="left", padx=(6, 0))

        self.upscale_list_frame = ctk.CTkFrame(self.monitor_card, fg_color="transparent")
        self.upscale_list_frame.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 14))
        self.upscale_list_frame.grid_columnconfigure(0, weight=1)
        self._rebuild_upscale_profile_cards()

        # ------------------------------------------------------------------
        # Kart 4: Davranış & Tercihler
        # ------------------------------------------------------------------
        self.prefs_card = ctk.CTkFrame(
            self.general_pane,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        self.prefs_card.grid(row=3, column=0, sticky="ew", pady=(0, 14))
        self.prefs_card.grid_columnconfigure(0, weight=1)

        self.prefs_title_lbl = ctk.CTkLabel(
            self.prefs_card,
            text=self._t("settings.prefs.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.prefs_title_lbl.grid(row=0, column=0, sticky="w", padx=20, pady=(16, 8))

        sw_btn_color = p.accent_fg if p.is_light else p.text_primary
        self.reconnect_var = tk.BooleanVar(value=True)
        self.notif_var = tk.BooleanVar(value=True)
        self.open_last_var = tk.BooleanVar(value=False)
        self.minimize_to_tray_var = tk.BooleanVar(value=False)
        self.keep_bg_playing_var = tk.BooleanVar(value=False)
        self.chat_input_enabled_var = tk.BooleanVar(value=True)

        pref_specs: list[tuple[str, str, tk.BooleanVar, str]] = [
            ("sw_reconnect", "settings.prefs.reconnect", self.reconnect_var, "settings.prefs.reconnect_info"),
            ("sw_notif", "settings.prefs.notifs", self.notif_var, "settings.prefs.notifs_info"),
            ("sw_open_last", "settings.prefs.open_last", self.open_last_var, "settings.prefs.open_last_info"),
            ("sw_minimize_to_tray", "settings.prefs.tray", self.minimize_to_tray_var, "settings.prefs.tray_info"),
            ("sw_keep_bg_playing", "settings.prefs.keep_bg", self.keep_bg_playing_var, "settings.prefs.keep_bg_info"),
            ("sw_chat_input", "settings.prefs.chat_input", self.chat_input_enabled_var, "settings.prefs.chat_input_info"),
        ]

        rows_wrap = ctk.CTkFrame(self.prefs_card, fg_color="transparent")
        rows_wrap.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 12))
        rows_wrap.grid_columnconfigure(0, weight=1)

        self._pref_rows.clear()
        self._pref_dividers.clear()
        grid_r = 0
        for idx, (attr_name, lbl_key, var_obj, help_key) in enumerate(pref_specs):
            row = ctk.CTkFrame(rows_wrap, fg_color="transparent", height=44)
            row.grid(row=grid_r, column=0, sticky="ew")
            row.grid_propagate(False)
            row.grid_columnconfigure(0, weight=1)
            row.grid_rowconfigure(0, weight=1)
            grid_r += 1

            left = ctk.CTkFrame(row, fg_color="transparent")
            left.grid(row=0, column=0, sticky="w")

            lbl = ctk.CTkLabel(
                left,
                text=self._t(lbl_key),
                anchor="w",
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            )
            lbl.pack(side="left")

            info_btn = self._make_info_btn(left, lambda k=help_key: self._t(k))
            info_btn.pack(side="left", padx=(6, 0))

            sw = ctk.CTkSwitch(
                row,
                text="",
                width=46,
                variable=var_obj,
                progress_color=p.accent,
                button_color=sw_btn_color,
                button_hover_color=p.accent_hover,
                fg_color=p.border,
                command=self._persist_settings_from_controls,
            )
            sw.grid(row=0, column=1, sticky="e")
            setattr(self, attr_name, sw)
            self._pref_rows.append({"lbl": lbl, "lbl_key": lbl_key, "info": info_btn, "sw": sw})

            if idx < len(pref_specs) - 1:
                div = ctk.CTkFrame(rows_wrap, height=1, corner_radius=0, fg_color=p.border)
                div.grid(row=grid_r, column=0, sticky="ew")
                grid_r += 1
                self._pref_dividers.append(div)

        # ------------------------------------------------------------------
        # Kart 5: Eski Ayarlar (kanallar.json — yalnızca mevcutsa görünür)
        # ------------------------------------------------------------------
        self.legacy_card = ctk.CTkFrame(
            self.general_pane,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        self.legacy_card.grid_columnconfigure(0, weight=1)

        leg_left = ctk.CTkFrame(self.legacy_card, fg_color="transparent")
        leg_left.grid(row=0, column=0, sticky="w", padx=20, pady=16)

        self.legacy_title_lbl = ctk.CTkLabel(
            leg_left,
            text=self._t("settings.legacy.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
        )
        self.legacy_title_lbl.pack(side="left")

        legacy_found = os.path.isfile(LEGACY_KANALLAR_PATH)
        self.legacy_info_btn = self._make_info_btn(
            leg_left,
            lambda: self._t("settings.legacy.info"),
            wraplength=360,
        )
        self.legacy_info_btn.pack(side="left", padx=(6, 0))

        self.import_legacy_btn = ctk.CTkButton(
            self.legacy_card,
            text=self._t("settings.legacy.btn"),
            height=36,
            width=164,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            text_color_disabled=p.text_muted,
            state="normal" if legacy_found else "disabled",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._run_legacy_import,
        )
        self.import_legacy_btn.grid(row=0, column=1, padx=(12, 20), pady=16)
        apply_hover_border(self.import_legacy_btn, self.theme_manager)
        if legacy_found:
            self.legacy_card.grid(row=4, column=0, sticky="ew")

    # ======================================================================
    # Takip Listeleri Kartları (Sade Görünüm)
    # ======================================================================

    def _ordered_providers(self) -> list[BasePlatformProvider]:
        providers = list(self.app.registry.all())
        order_map = {"kick": 0, "twitch": 1}
        providers.sort(key=lambda p: order_map.get(p.platform_meta.id, 99))
        return providers

    def _build_follow_list_cards(self, p: ThemePalette) -> None:
        for child in self.follows_grid.winfo_children():
            child.destroy()
        self._follow_cards.clear()

        providers = self._ordered_providers()
        cols = 2 if len(providers) <= 2 else min(3, len(providers))
        for c in range(max(1, cols)):
            self.follows_grid.grid_columnconfigure(c, weight=1, uniform="follow_col")

        for idx, provider in enumerate(providers):
            meta = provider.platform_meta
            r, c = divmod(idx, cols)
            pad_l = 0 if c == 0 else 8
            pad_r = 0 if c == (cols - 1) else 8

            card = ctk.CTkFrame(
                self.follows_grid,
                corner_radius=12,
                border_width=1,
                fg_color=p.surface,
                border_color=p.border,
            )
            card.grid(row=r, column=c, sticky="nsew", padx=(pad_l, pad_r), pady=4)
            card.grid_columnconfigure(0, weight=1)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 12))

            wm_color = "#16A34A" if (meta.id == "kick" and p.is_light) else None
            logo_lbl = ctk.CTkLabel(
                top,
                text="",
                image=get_platform_wordmark(meta.id, height=22, color=wm_color),
            )
            logo_lbl.pack(side="left", padx=(0, 10))

            count_lbl = ctk.CTkLabel(
                top,
                text=self._t("settings.notifs.no_channels"),
                anchor="w",
                text_color=p.text_secondary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            )
            count_lbl.pack(side="left", fill="x", expand=True)

            open_btn = ctk.CTkButton(
                top,
                text=self._t("common.open"),
                width=52,
                height=28,
                corner_radius=8,
                border_width=0,
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda pid=meta.id: self.app.open_platform(pid),
            )
            open_btn.pack(side="right")
            apply_hover_border(open_btn, self.theme_manager)

            entry_row = ctk.CTkFrame(card, fg_color="transparent")
            entry_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
            entry_row.grid_columnconfigure(0, weight=1)

            entry = ctk.CTkEntry(
                entry_row,
                height=36,
                corner_radius=INPUT_RADIUS,
                placeholder_text=f"{self._t('sidebar.add_placeholder')} ({meta.id}.com/...)",
                fg_color=p.input_bg,
                border_color=p.border,
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            )
            entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

            add_btn = ctk.CTkButton(
                entry_row,
                text=self._t("sidebar.add_btn"),
                width=64,
                height=36,
                corner_radius=BTN_RADIUS,
                border_width=0,
                fg_color=p.accent,
                hover_color=p.accent_hover,
                text_color=p.accent_fg,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                command=lambda pid=meta.id: self._add_channels_from_card(pid),
            )
            add_btn.grid(row=0, column=1)
            apply_hover_border(add_btn, self.theme_manager)
            entry.bind("<Return>", lambda _e, pid=meta.id: self._add_channels_from_card(pid))

            extra_row = ctk.CTkFrame(card, fg_color="transparent")
            extra_row.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))

            session_btn: ctk.CTkButton | None = None
            import_btn: ctk.CTkButton | None = None
            hint_lbl: ctk.CTkLabel | None = None
            if meta.id == "kick":
                session_btn = ctk.CTkButton(
                    extra_row,
                    text=self._t("settings.follows.connect"),
                    height=32,
                    corner_radius=8,
                    border_width=0,
                    fg_color=p.surface_alt,
                    hover_color=p.card_hover,
                    text_color=p.text_primary,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                    command=lambda prov=provider: self._open_kick_session_dialog(prov),
                )
                session_btn.pack(side="left", padx=(0, 6))
                apply_hover_border(session_btn, self.theme_manager)

                import_btn = ctk.CTkButton(
                    extra_row,
                    text=self._t("settings.follows.import"),
                    height=32,
                    corner_radius=8,
                    border_width=0,
                    fg_color=p.surface_alt,
                    hover_color=p.card_hover,
                    text_color=p.text_primary,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                    command=self.app.open_kick_follow_import,
                )
                import_btn.pack(side="left", padx=(0, 6))
                apply_hover_border(import_btn, self.theme_manager)
            elif meta.id == "twitch":
                session_btn = ctk.CTkButton(
                    extra_row,
                    text=self._t("settings.follows.connect"),
                    height=32,
                    corner_radius=8,
                    border_width=0,
                    fg_color=p.surface_alt,
                    hover_color=p.card_hover,
                    text_color=p.text_primary,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                    command=lambda prov=provider: self._open_twitch_session_dialog(prov),
                )
                session_btn.pack(side="left", padx=(0, 6))
                apply_hover_border(session_btn, self.theme_manager)

                import_btn = ctk.CTkButton(
                    extra_row,
                    text=self._t("settings.follows.import"),
                    height=32,
                    corner_radius=8,
                    border_width=0,
                    fg_color=p.surface_alt,
                    hover_color=p.card_hover,
                    text_color=p.text_primary,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                    command=self.app.open_twitch_follow_import,
                )
                import_btn.pack(side="left", padx=(0, 6))
                apply_hover_border(import_btn, self.theme_manager)
            else:
                hint_lbl = ctk.CTkLabel(
                    extra_row,
                    text=self._t("sidebar.add_tooltip"),
                    anchor="w",
                    text_color=p.text_muted,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=11),
                )
                hint_lbl.pack(side="left", fill="x", expand=True)

            clear_btn = ctk.CTkButton(
                extra_row,
                text=self._t("settings.follows.disconnect"),
                width=78,
                height=32,
                corner_radius=8,
                border_width=0,
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.danger,
                text_color_disabled=p.text_muted,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda pid=meta.id, dname=meta.display_name: self._confirm_clear_platform(pid, dname),
            )
            clear_btn.pack(side="right")
            apply_hover_border(clear_btn, self.theme_manager, border_token="danger")

            self._follow_cards[meta.id] = {
                "card": card,
                "logo_lbl": logo_lbl,
                "count_lbl": count_lbl,
                "open_btn": open_btn,
                "entry": entry,
                "add_btn": add_btn,
                "session_btn": session_btn,
                "import_btn": import_btn,
                "clear_btn": clear_btn,
                "hint_lbl": hint_lbl,
            }

    def _add_channels_from_card(self, platform_id: str) -> None:
        refs = self._follow_cards.get(platform_id)
        if refs is None:
            return
        user = self.app.current_user
        if user is None:
            return
        raw = refs["entry"].get().strip()
        if not raw:
            self.app.toast.show("Lütfen eklenecek kanal adını veya bağlantısını girin.", kind="warning")
            return
        if looks_like_script_or_code(raw):
            self.app.toast.show(
                "Kod/script metni kanal olarak eklenemez. Yalnızca kanal adı veya URL girin.",
                kind="warning",
            )
            return

        provider = self.app.registry.get(platform_id)
        tokens = [tok.strip() for tok in _MULTI_SPLIT_RE.split(raw) if tok.strip()]
        added_slugs: list[str] = []
        for tok in tokens:
            slug = provider.normalize_channel(tok) if provider else tok.lower()
            if not slug or len(slug) < 2:
                continue
            self.app.db.add_manual_channel(
                user_id=user.id,
                platform=platform_id,
                channel_slug=slug,
                display_name=slug,
                source="manual",
            )
            added_slugs.append(slug)

        if not added_slugs:
            self.app.toast.show("Geçerli bir kanal kullanıcı adı veya bağlantısı girin.", kind="warning")
            return

        self.app.db.checkpoint()
        refs["entry"].delete(0, "end")
        self.app.reload_channels_from_db()
        self.app.trigger_refresh(sync_follows=False)
        if len(added_slugs) == 1:
            self.app.toast.show(f"@{added_slugs[0]} takip listesine eklendi.", kind="success")
        else:
            self.app.toast.show(f"{len(added_slugs)} kanal takip listesine eklendi.", kind="success")

    def _confirm_clear_platform(self, platform_id: str, display_name: str) -> None:
        ConfirmDialog(
            self.app,
            theme_manager=self.theme_manager,
            title=f"{display_name} Listesini Temizle",
            message=(
                f"Kayıtlı tüm {display_name} kanalları takip listenizden kaldırılacak. "
                "Devam etmek istiyor musunuz?"
            ),
            confirm_text="Listeyi Temizle",
            cancel_text="Vazgeç",
            danger=True,
            on_confirm=lambda: self._clear_platform(platform_id, display_name),
        )

    def _clear_platform(self, platform_id: str, display_name: str) -> None:
        user = self.app.current_user
        if user is None:
            return
        disc_fn = getattr(self.app, "disconnect_platform_account", None)
        if callable(disc_fn):
            disc_fn(platform_id)
        self.app.db.clear_platform_channels(user.id, platform_id)
        self.app.db.checkpoint()
        self.app.reload_channels_from_db()
        self._refresh_follow_cards(force=True)
        self.app.toast.show(f"{display_name} bağlantısı kaldırıldı ve liste temizlendi.", kind="info")

    def _open_kick_session_dialog(self, provider: BasePlatformProvider) -> None:
        user = self.app.current_user
        if user is None:
            return
        validate_fn = getattr(provider, "validate_session_token", None)
        if not callable(validate_fn):
            self.app.toast.show("Kick oturum doğrulaması kullanılamıyor.", kind="error")
            return

        has_existing = bool(self.app.get_kick_session_token())

        def _on_save(tok: str) -> None:
            self.app.save_kick_session_token(tok)
            self._refresh_follow_cards(force=True)
            self._sync_kick_with_session(provider, tok)

        def _on_clear() -> None:
            disc_fn = getattr(self.app, "disconnect_platform_account", None)
            if callable(disc_fn):
                disc_fn("kick")
            else:
                self.app.clear_kick_session_token()
            self._refresh_follow_cards(force=True)
            self.app.toast.show("Kick oturum jetonu ve bağlı hesap kaldırıldı.", kind="info")

        KickSessionDialog(
            self.app,
            theme_manager=self.theme_manager,
            on_validate=validate_fn,
            on_save=_on_save,
            has_existing=has_existing,
            on_clear=_on_clear,
        )

    def _sync_kick_with_session(self, provider: BasePlatformProvider, session_token: str) -> None:
        user = self.app.current_user
        if user is None:
            return
        self.app.toast.show("Kick takip listesi çekiliyor...", kind="info", duration_ms=2200)

        def _worker() -> None:
            count = 0
            err = ""
            try:
                followed = provider.get_followed_channels(
                    None,
                    session_token=session_token,
                    raise_on_error=True,
                )
                if followed:
                    self.app.db.upsert_oauth_channels(
                        user_id=user.id,
                        platform="kick",
                        channels=followed,
                        prune_stale_oauth=True,
                    )
                    self.app.db.checkpoint()
                count = len(followed)
            except Exception as exc:
                err = str(exc)

            self.app.poller.refresh_now(sync_follows=True)

            def _done() -> None:
                self.app.reload_channels_from_db()
                self._refresh_follow_cards(force=True)
                if err:
                    self.app.toast.show(
                        f"Kick oturumu doğrulanamadı: {err}",
                        kind="warning",
                        duration_ms=4200,
                    )
                else:
                    self.app.toast.show(
                        f"Kick: {count} takip edilen kanal eşitlendi.",
                        kind="success",
                    )

            self.app.call_ui(_done)

        self.app.run_bg(_worker, name="ZenSyncKickSession")

    def _open_twitch_session_dialog(self, provider: BasePlatformProvider) -> None:
        user = self.app.current_user
        if user is None:
            return
        validate_fn = getattr(provider, "validate_session_token", None)
        if not callable(validate_fn):
            self.app.toast.show("Twitch oturum doğrulaması kullanılamıyor.", kind="error")
            return

        get_tw_fn = getattr(self.app, "get_twitch_session_token", None)
        has_existing = bool(get_tw_fn()) if callable(get_tw_fn) else False

        def _on_save(tok: str) -> None:
            save_tw_fn = getattr(self.app, "save_twitch_session_token", None)
            if callable(save_tw_fn):
                save_tw_fn(tok)
            self._refresh_follow_cards(force=True)
            self._sync_twitch_with_session(provider, tok)

        def _on_clear() -> None:
            disc_fn = getattr(self.app, "disconnect_platform_account", None)
            if callable(disc_fn):
                disc_fn("twitch")
            else:
                clear_tw_fn = getattr(self.app, "clear_twitch_session_token", None)
                if callable(clear_tw_fn):
                    clear_tw_fn()
            self._refresh_follow_cards(force=True)
            self.app.toast.show("Twitch oturum jetonu ve bağlı hesap kaldırıldı.", kind="info")

        TwitchSessionDialog(
            self.app,
            theme_manager=self.theme_manager,
            on_validate=validate_fn,
            on_save=_on_save,
            has_existing=has_existing,
            on_clear=_on_clear,
        )

    def _sync_twitch_with_session(self, provider: BasePlatformProvider, session_token: str) -> None:
        user = self.app.current_user
        if user is None:
            return
        self.app.toast.show("Twitch takip listesi çekiliyor...", kind="info", duration_ms=2200)

        def _worker() -> None:
            count = 0
            err = ""
            try:
                followed = provider.get_followed_channels(
                    None,
                    session_token=session_token,
                    raise_on_error=True,
                )
                if followed:
                    self.app.db.upsert_oauth_channels(
                        user_id=user.id,
                        platform="twitch",
                        channels=followed,
                        prune_stale_oauth=True,
                    )
                    self.app.db.checkpoint()
                count = len(followed)
            except Exception as exc:
                err = str(exc)

            self.app.poller.refresh_now(sync_follows=True)

            def _done() -> None:
                self.app.reload_channels_from_db()
                self._refresh_follow_cards(force=True)
                if err:
                    self.app.toast.show(
                        f"Twitch oturumu doğrulanamadı: {err}",
                        kind="warning",
                        duration_ms=4200,
                    )
                else:
                    self.app.toast.show(
                        f"Twitch: {count} takip edilen kanal eşitlendi.",
                        kind="success",
                    )

            self.app.call_ui(_done)

        self.app.run_bg(_worker, name="ZenSyncTwitchSession")

    def _refresh_follow_cards(
        self,
        channels: Sequence[ChannelInfo] | None = None,
        *,
        force: bool = False,
    ) -> None:
        if not self._follow_cards:
            return
        p = self.theme_manager.current
        all_ch = list(channels) if channels is not None else list(self.app.channels)
        get_kick_fn = getattr(self.app, "get_kick_session_token", None)
        has_kick_sess = bool(get_kick_fn()) if callable(get_kick_fn) else False
        get_tw_fn = getattr(self.app, "get_twitch_session_token", None)
        has_twitch_sess = bool(get_tw_fn()) if callable(get_tw_fn) else False

        counts: dict[str, tuple[int, int]] = {}
        for pid in self._follow_cards:
            plat_chs = [c for c in all_ch if (c.platform or "").strip().lower() == pid]
            live_cnt = sum(1 for c in plat_chs if c.is_live)
            counts[pid] = (len(plat_chs), live_cnt)

        sig = (
            p.id,
            self.language_manager.current_code,
            has_kick_sess,
            has_twitch_sess,
            tuple(sorted(counts.items())),
        )
        if not force and sig == self._last_follows_sig:
            return
        self._last_follows_sig = sig

        for pid, refs in self._follow_cards.items():
            total, live = counts.get(pid, (0, 0))
            wm_color = "#16A34A" if (pid == "kick" and p.is_light) else None
            refs["logo_lbl"].configure(image=get_platform_wordmark(pid, height=22, color=wm_color))
            if total > 0:
                refs["count_lbl"].configure(
                    text=f"{total} • {self._t('home.live_count', count=live)}",
                    text_color=p.text_primary if live > 0 else p.text_secondary,
                )
                refs["clear_btn"].configure(state="normal")
            else:
                refs["count_lbl"].configure(
                    text=self._t("settings.notifs.no_channels"),
                    text_color=p.text_muted,
                )
                refs["clear_btn"].configure(state="disabled")

            refs["card"].configure(fg_color=p.surface, border_color=p.border)
            refs["open_btn"].configure(
                text=self._t("common.open"),
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.text_primary,
            )
            refresh_hover_border(refs["open_btn"], p)
            refs["entry"].configure(
                placeholder_text=f"{self._t('sidebar.add_placeholder')} ({pid}.com/...)",
                fg_color=p.input_bg,
                border_color=p.border,
                text_color=p.text_primary,
            )
            refs["add_btn"].configure(
                text=self._t("sidebar.add_btn"),
                fg_color=p.accent,
                hover_color=p.accent_hover,
                text_color=p.accent_fg,
            )
            refresh_hover_border(refs["add_btn"], p)
            refs["clear_btn"].configure(
                text=self._t("settings.follows.disconnect"),
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.danger,
                text_color_disabled=p.text_muted,
            )
            refresh_hover_border(refs["clear_btn"], p, border_token="danger")

            if refs["session_btn"] is not None:
                if pid == "twitch":
                    refs["session_btn"].configure(
                        text=(
                            f"Twitch {self._t('settings.follows.connected')} ✓"
                            if has_twitch_sess
                            else f"Twitch — {self._t('settings.follows.connect')}"
                        ),
                        fg_color=p.surface_alt,
                        hover_color=p.card_hover,
                        text_color=p.success if has_twitch_sess else p.text_primary,
                    )
                else:
                    refs["session_btn"].configure(
                        text=(
                            f"Kick {self._t('settings.follows.connected')} ✓"
                            if has_kick_sess
                            else f"Kick — {self._t('settings.follows.connect')}"
                        ),
                        fg_color=p.surface_alt,
                        hover_color=p.card_hover,
                        text_color=p.success if has_kick_sess else p.text_primary,
                    )
                refresh_hover_border(refs["session_btn"], p)
            if refs["import_btn"] is not None:
                refs["import_btn"].configure(
                    text=self._t("settings.follows.import"),
                    fg_color=p.surface_alt,
                    hover_color=p.card_hover,
                    text_color=p.text_primary,
                )
                refresh_hover_border(refs["import_btn"], p)
            if refs["hint_lbl"] is not None:
                refs["hint_lbl"].configure(text_color=p.text_muted)

    def refresh_linked_accounts(self) -> None:
        if self.winfo_exists():
            self._refresh_follow_cards(force=True)

    # ======================================================================
    # SEKME 2: Temalar (Tüm Temalar Korunur, Sade Kart + (i) İpucu)
    # ======================================================================

    def _build_themes_tab(self) -> None:
        self.themes_pane = ctk.CTkFrame(self.tab_holder, fg_color="transparent")
        self.themes_pane.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(self.themes_pane, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="w", pady=(0, 14))

        self.theme_hdr_lbl = ctk.CTkLabel(
            hdr,
            text=self._t("settings.themes.title"),
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"),
        )
        self.theme_hdr_lbl.pack(side="left")

        self.theme_hdr_info = self._make_info_btn(
            hdr,
            lambda: self._t("settings.themes.info"),
        )
        self.theme_hdr_info.pack(side="left", padx=(6, 0))

        self.theme_grid = ctk.CTkFrame(self.themes_pane, fg_color="transparent")
        self.theme_grid.grid(row=1, column=0, sticky="ew")
        self.theme_grid.grid_columnconfigure((0, 1), weight=1, uniform="theme_col")

        self._theme_cards: dict[str, dict[str, Any]] = {}
        for idx, t_pal in enumerate(self.theme_manager.list_themes()):
            r, c = divmod(idx, 2)
            pad_l = 0 if c == 0 else 8
            pad_r = 0 if c == 1 else 8

            card = ctk.CTkFrame(
                self.theme_grid,
                corner_radius=14,
                border_width=2,
            )
            card.grid(row=r, column=c, sticky="nsew", padx=(pad_l, pad_r), pady=7)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=18, pady=(16, 12))

            title_lbl = ctk.CTkLabel(
                top,
                text=t_pal.name,
                anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
            )
            title_lbl.pack(side="left")

            theme_info_btn = self._make_info_btn(
                top,
                lambda pal_obj=t_pal: translate_theme_description(
                    pal_obj.id,
                    pal_obj.description,
                    self.language_manager.current_code,
                ),
            )
            theme_info_btn.pack(side="left", padx=(6, 0))

            active_pill = ctk.CTkFrame(top, corner_radius=BADGE_RADIUS)
            check_lbl = ctk.CTkLabel(active_pill, text="")
            check_lbl.pack(side="left", padx=(8, 4), pady=3)
            active_txt = ctk.CTkLabel(
                active_pill,
                text=self._t("common.active"),
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            )
            active_txt.pack(side="left", padx=(0, 9), pady=3)

            swatch_bar = ctk.CTkFrame(
                card,
                corner_radius=10,
                border_width=1,
                fg_color=t_pal.bg,
                border_color=t_pal.border,
                height=50,
            )
            swatch_bar.pack(fill="x", padx=18, pady=(0, 14))
            swatch_bar.grid_columnconfigure((0, 1, 2, 3), weight=1)

            for s_idx, hex_c in enumerate(t_pal.swatches):
                chip = ctk.CTkFrame(
                    swatch_bar,
                    height=32,
                    corner_radius=6,
                    border_width=1,
                    fg_color=hex_c,
                    border_color=t_pal.border,
                )
                chip.grid(row=0, column=s_idx, sticky="ew", padx=5, pady=8)

            apply_btn = ctk.CTkButton(
                card,
                text=self._t("settings.themes.apply"),
                height=38,
                corner_radius=BTN_RADIUS,
                border_width=0,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                command=lambda tid=t_pal.id: self.app.set_user_theme(tid),
            )
            apply_btn.pack(fill="x", padx=18, pady=(0, 16))
            apply_hover_border(apply_btn, self.theme_manager)

            bind_clickable_tree(
                card,
                on_click=lambda tid=t_pal.id: self.app.set_user_theme(tid),
                exclude=(apply_btn, theme_info_btn),
            )

            self._theme_cards[t_pal.id] = {
                "card": card,
                "title_lbl": title_lbl,
                "info_btn": theme_info_btn,
                "active_pill": active_pill,
                "check_lbl": check_lbl,
                "active_txt": active_txt,
                "apply_btn": apply_btn,
            }

    # ======================================================================
    # SEKME 3: Bildirimler (Kick & Twitch Kanal Anahtarları)
    # ======================================================================

    def _build_notifications_tab(self) -> None:
        self.notifications_pane = ctk.CTkFrame(self.tab_holder, fg_color="transparent")
        self.notifications_pane.grid_columnconfigure(0, weight=1)

        self.notif_hdr_card = ctk.CTkFrame(self.notifications_pane, corner_radius=14, border_width=1)
        self.notif_hdr_card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self.notif_hdr_card.grid_columnconfigure(0, weight=1)

        hdr_left = ctk.CTkFrame(self.notif_hdr_card, fg_color="transparent")
        hdr_left.grid(row=0, column=0, sticky="w", padx=20, pady=16)

        self.notif_hdr_title = ctk.CTkLabel(
            hdr_left,
            text=self._t("settings.notifs.title"),
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"),
        )
        self.notif_hdr_title.pack(side="left")

        self.notif_hdr_info = self._make_info_btn(
            hdr_left,
            lambda: self._t("settings.notifs.info"),
        )
        self.notif_hdr_info.pack(side="left", padx=(6, 0))

        hdr_right = ctk.CTkFrame(self.notif_hdr_card, fg_color="transparent")
        hdr_right.grid(row=0, column=1, sticky="e", padx=(12, 20), pady=16)

        self.notif_master_lbl = ctk.CTkLabel(
            hdr_right,
            text=self._t("settings.notifs.master"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.notif_master_lbl.pack(side="left", padx=(0, 10))

        self.notif_master_sw = AnimatedToggleSwitch(
            hdr_right,
            value=True,
            width=46,
            height=25,
            command=self._on_master_notif_toggled,
        )
        self.notif_master_sw.pack(side="left")

        self.notif_split = ctk.CTkFrame(self.notifications_pane, fg_color="transparent")
        self.notif_split.grid(row=1, column=0, sticky="nsew")
        self.notif_split.grid_columnconfigure((0, 1), weight=1, uniform="notif_cols")

        col_specs = (
            ("kick", "Kick", 0, (0, 8)),
            ("twitch", "Twitch", 1, (8, 0)),
        )
        for plat, disp_name, col_i, pad_x in col_specs:
            card = ctk.CTkFrame(self.notif_split, corner_radius=14, border_width=1)
            card.grid(row=0, column=col_i, sticky="nsew", padx=pad_x)
            card.grid_columnconfigure(0, weight=1)

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.grid(row=0, column=0, sticky="ew", padx=18, pady=(16, 12))
            top_row.grid_columnconfigure(1, weight=1)

            use_wordmark = plat in ("kick", "twitch")
            logo_lbl = ctk.CTkLabel(
                top_row,
                text="",
                image=get_platform_wordmark(plat, height=18),
            )
            logo_lbl.grid(row=0, column=0, padx=(0, 10))

            title_box = ctk.CTkFrame(top_row, fg_color="transparent")
            title_box.grid(row=0, column=1, sticky="w")

            title_lbl: ctk.CTkLabel | None = None
            if not use_wordmark:
                title_lbl = ctk.CTkLabel(
                    title_box,
                    text=disp_name,
                    anchor="w",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
                )
                title_lbl.pack(side="left")

            count_lbl = ctk.CTkLabel(
                title_box,
                text=self._t("settings.notifs.count", enabled=0, total=0),
                anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            )
            count_lbl.pack(side="left", padx=(0 if use_wordmark else 8, 0))

            bulk_btn = ctk.CTkButton(
                top_row,
                text=self._t("settings.notifs.turn_all_off"),
                height=30,
                width=108,
                corner_radius=9,
                border_width=0,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
                command=lambda pl=plat: self._toggle_platform_notifications(pl),
            )
            bulk_btn.grid(row=0, column=2, sticky="e")
            apply_hover_border(bulk_btn, self.theme_manager)

            divider = ctk.CTkFrame(card, height=1, corner_radius=0)
            divider.grid(row=1, column=0, sticky="ew", padx=18)

            list_frame = ctk.CTkFrame(card, fg_color="transparent")
            list_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=(10, 14))
            list_frame.grid_columnconfigure(0, weight=1)

            self._notif_col_refs[plat] = {
                "card": card,
                "logo_lbl": logo_lbl,
                "title_lbl": title_lbl,
                "count_lbl": count_lbl,
                "bulk_btn": bulk_btn,
                "divider": divider,
                "list_frame": list_frame,
                "empty_lbl": None,
            }

    def _notif_platform_accent(self, platform: str, palette: ThemePalette) -> str:
        if platform == "kick":
            return "#16A34A" if palette.is_light else "#53FC18"
        if platform == "twitch":
            return "#9146FF"
        return palette.accent

    def _notif_switch_colors(self, platform: str, palette: ThemePalette, row_bg: str) -> dict[str, str]:
        track_on = self._notif_platform_accent(platform, palette)
        thumb_on = "#051B02" if (platform == "kick" and not palette.is_light) else "#FFFFFF"
        return {
            "bg_color": row_bg,
            "track_off": palette.border,
            "track_on": track_on,
            "thumb_off": "#FFFFFF",
            "thumb_on": thumb_on,
        }

    def _get_muted_notif_set(self) -> set[str]:
        prefs = self.app.current_prefs
        if prefs is None:
            return set()
        raw = prefs.extra.get("muted_notif_channels") or []
        return {str(k).strip().lower() for k in raw if str(k).strip()}

    def _save_muted_notif_set(self, muted: set[str]) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        prefs.extra["muted_notif_channels"] = sorted(muted)
        self.app.save_user_preferences(prefs, sync_player=False)

    def _on_master_notif_toggled(self, enabled: bool) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        prefs.notifications_enabled = bool(enabled)
        self._loading_prefs = True
        try:
            self.notif_var.set(bool(enabled))
        finally:
            self._loading_prefs = False
        self.app.save_user_preferences(prefs, sync_player=False)

    def _on_channel_notif_toggled(self, channel_key: str, platform: str, enabled: bool) -> None:
        muted = self._get_muted_notif_set()
        key = channel_key.strip().lower()
        if enabled:
            muted.discard(key)
        else:
            muted.add(key)
        self._save_muted_notif_set(muted)
        self._update_notif_column_header(platform)

    def _toggle_platform_notifications(self, platform: str) -> None:
        rows = self._notif_rows.get(platform) or []
        if not rows:
            return
        muted = self._get_muted_notif_set()
        all_enabled = all(r["channel_key"] not in muted for r in rows)
        target_enabled = not all_enabled
        for r in rows:
            key = r["channel_key"]
            if target_enabled:
                muted.discard(key)
            else:
                muted.add(key)
            sw: AnimatedToggleSwitch = r["switch"]
            sw.set(target_enabled, animate=True, notify=False)
        self._save_muted_notif_set(muted)
        self._update_notif_column_header(platform)

    def _update_notif_column_header(self, platform: str) -> None:
        refs = self._notif_col_refs.get(platform)
        if not refs:
            return
        rows = self._notif_rows.get(platform) or []
        total = len(rows)
        muted = self._get_muted_notif_set()
        enabled_cnt = sum(1 for r in rows if r["channel_key"] not in muted)
        refs["count_lbl"].configure(text=self._t("settings.notifs.count", enabled=enabled_cnt, total=total))
        if total == 0:
            refs["bulk_btn"].configure(state="disabled", text=self._t("settings.notifs.no_channels"))
        elif enabled_cnt == total:
            refs["bulk_btn"].configure(state="normal", text=self._t("settings.notifs.turn_all_off"))
        else:
            refs["bulk_btn"].configure(state="normal", text=self._t("settings.notifs.turn_all_on"))

    def _cancel_notif_chunk_job(self) -> None:
        if self._notif_chunk_after_id:
            try:
                self.after_cancel(self._notif_chunk_after_id)
            except Exception:
                pass
            self._notif_chunk_after_id = None

    def _load_notif_row_avatar(
        self,
        av_lbl: ctk.CTkLabel,
        ch: ChannelInfo,
        p: ThemePalette,
        gen: int,
        *,
        bg_color: str | None = None,
    ) -> None:
        initials = extract_initials(ch.display_name or ch.channel_slug)
        url = ch.avatar_url or ""
        av_bg = bg_color or (p.surface_alt if p.id == "oled_black" else p.surface)
        get_cached = getattr(self._media, "get_cached_avatar_ctk", None)
        fetch_async = getattr(self._media, "fetch_avatar_async", None)
        wrap_ctk = getattr(self._media, "wrap_pil_ctk", None)

        if callable(get_cached) and callable(fetch_async) and callable(wrap_ctk):
            cached = get_cached(
                url or None,
                initials,
                30,
                bg_color=av_bg,
                fg_color=p.text_primary,
            )
            if cached is not None:
                av_lbl.configure(image=cached)
                return

            placeholder = self._media.render_circular_avatar(
                None,
                30,
                initials=initials,
                bg_color=av_bg,
                fg_color=p.text_primary,
            )
            av_lbl.configure(image=placeholder)
            if url:
                def _on_done(pil_img: Any, cache_key: tuple[Any, ...]) -> None:
                    if pil_img is None:
                        return

                    def _apply() -> None:
                        if gen != self._notif_render_gen or not av_lbl.winfo_exists():
                            return
                        img = wrap_ctk(cache_key, pil_img, (30, 30))
                        if img is not None:
                            av_lbl.configure(image=img)

                    self.app.call_ui(_apply)

                fetch_async(
                    url,
                    initials,
                    30,
                    bg_color=av_bg,
                    fg_color=p.text_primary,
                    on_done=_on_done,
                )
            return

        av_img, av_final = self._media.get_avatar_sync_or_placeholder(
            ch.avatar_url,
            initials,
            size=30,
            bg_color=av_bg,
            fg_color=p.text_primary,
        )
        av_lbl.configure(image=av_img)
        if not av_final and url:
            def _on_av_ready(
                pil_im: Any,
                g: int = gen,
                target: ctk.CTkLabel = av_lbl,
                u: str = url,
                ini: str = initials,
            ) -> None:
                if pil_im is None:
                    return

                def _apply() -> None:
                    if g != self._notif_render_gen or not target.winfo_exists():
                        return
                    pal = self.theme_manager.current
                    pal_row_bg = pal.surface_alt if pal.id == "oled_black" else pal.surface
                    img = self._media.render_circular_avatar(
                        pil_im,
                        size=30,
                        initials=ini,
                        bg_color=pal_row_bg,
                        fg_color=pal.text_primary,
                        cache_tag=u,
                    )
                    if img is not None:
                        target.configure(image=img)

                self.app.call_ui(_apply)

            self._media.fetch_pil_async(url, _on_av_ready)

    def _configure_notif_fonts(self, palette: ThemePalette) -> None:
        name_px = scaled_tk_font_px(self, 13, min_px=11)
        sub_px = scaled_tk_font_px(self, 11, min_px=10)
        badge_px = scaled_tk_font_px(self, 10, min_px=9)
        empty_px = scaled_tk_font_px(self, 13, min_px=11)
        for plat, refs in self._notif_col_refs.items():
            empty_lbl = refs.get("empty_lbl")
            if empty_lbl is not None and empty_lbl.winfo_exists():
                empty_lbl.configure(font=(FONT_FAMILY, empty_px))
            for item in self._notif_rows.get(plat, ()):
                try:
                    item["name_lbl"].configure(font=(FONT_FAMILY, name_px, "bold"))
                    item["sub_lbl"].configure(font=(FONT_FAMILY, sub_px))
                    if item["live_lbl"] is not None:
                        item["live_lbl"].configure(font=(FONT_FAMILY, badge_px, "bold"))
                except Exception:
                    pass

    def _rebuild_notifications_lists(
        self,
        channels: Sequence[ChannelInfo] | None = None,
        *,
        force: bool = False,
    ) -> None:
        if not self._notifs_built or self.notifications_pane is None or not self.winfo_exists():
            return

        self._cancel_notif_chunk_job()

        prefs = self.app.current_prefs
        master_on = bool(prefs.notifications_enabled) if prefs is not None else True
        self.notif_master_sw.set(master_on, animate=False, notify=False)

        all_chs = list(channels) if channels is not None else list(self.app.channels)
        muted = self._get_muted_notif_set()
        p = self.theme_manager.current

        grouped: dict[str, list[ChannelInfo]] = {}
        for plat in ("kick", "twitch"):
            plat_chs = [c for c in all_chs if (c.platform or "").strip().lower() == plat]
            plat_chs.sort(key=lambda c: (not c.is_live, (c.display_name or c.channel_slug).lower()))
            grouped[plat] = plat_chs

        sig = (
            p.id,
            self.language_manager.current_code,
            tuple(
                (
                    plat,
                    tuple(
                        (c.key.lower(), c.display_name, bool(c.is_live), c.category or "", c.avatar_url or "")
                        for c in grouped[plat]
                    ),
                )
                for plat in ("kick", "twitch")
            ),
        )
        if not force and sig == self._last_notif_sig:
            for plat in ("kick", "twitch"):
                for item in self._notif_rows.get(plat, ()):
                    item["switch"].set(item["channel_key"] not in muted, animate=False, notify=False)
                self._update_notif_column_header(plat)
            return

        self._last_notif_sig = sig
        self._notif_render_gen += 1
        gen = self._notif_render_gen

        empty_px = scaled_tk_font_px(self, 13, min_px=11)
        pending_rows: list[tuple[str, int, ChannelInfo, Any]] = []
        for plat in ("kick", "twitch"):
            refs = self._notif_col_refs.get(plat)
            if not refs:
                continue
            list_frame = refs["list_frame"]
            for child in list_frame.winfo_children():
                child.destroy()
            self._notif_rows[plat] = []
            refs["empty_lbl"] = None

            plat_chs = grouped[plat]
            if not plat_chs:
                plat_name = "Kick" if plat == "kick" else "Twitch"
                empty_lbl = tk.Label(
                    list_frame,
                    text=self._t("settings.notifs.empty", platform=plat_name),
                    anchor="center",
                    bg=p.card,
                    fg=p.text_muted,
                    font=(FONT_FAMILY, empty_px),
                )
                empty_lbl.grid(row=0, column=0, sticky="ew", pady=28)
                refs["empty_lbl"] = empty_lbl
                self._update_notif_column_header(plat)
                continue

            for idx, ch in enumerate(plat_chs):
                pending_rows.append((plat, idx, ch, list_frame))

        if not pending_rows:
            return

        name_px = scaled_tk_font_px(self, 13, min_px=11)
        sub_px = scaled_tk_font_px(self, 11, min_px=10)
        badge_px = scaled_tk_font_px(self, 10, min_px=9)

        def _create_chunk(offset: int) -> None:
            self._notif_chunk_after_id = None
            if gen != self._notif_render_gen or not self.winfo_exists():
                return

            live_p = self.theme_manager.current
            live_row_bg = live_p.surface_alt if live_p.id == "oled_black" else live_p.surface
            live_muted = self._get_muted_notif_set()
            sw_colors_by_plat: dict[str, dict[str, str]] = {}
            accent_by_plat: dict[str, str] = {}

            touched_plats: set[str] = set()
            chunk = pending_rows[offset : offset + 8]
            for plat, idx, ch, list_frame in chunk:
                if not list_frame.winfo_exists():
                    continue
                touched_plats.add(plat)
                if plat not in sw_colors_by_plat:
                    sw_colors_by_plat[plat] = self._notif_switch_colors(plat, live_p, live_row_bg)
                    accent_by_plat[plat] = self._notif_platform_accent(plat, live_p)
                sw_colors = sw_colors_by_plat[plat]
                accent_c = accent_by_plat[plat]

                ch_key = ch.key.lower()
                is_on = ch_key not in live_muted

                row = tk.Frame(
                    list_frame,
                    bg=live_row_bg,
                    bd=0,
                    highlightthickness=0,
                    height=48,
                )
                row.grid(row=idx, column=0, sticky="ew", pady=(0, 5))
                row.grid_propagate(False)
                row.grid_columnconfigure(1, weight=1)
                row.grid_rowconfigure(0, weight=1)

                av_lbl = ctk.CTkLabel(row, text="", width=30, height=30, fg_color=live_row_bg)
                av_lbl.grid(row=0, column=0, padx=(10, 10))
                self._load_notif_row_avatar(av_lbl, ch, live_p, gen, bg_color=live_row_bg)

                meta = tk.Frame(row, bg=live_row_bg, bd=0, highlightthickness=0)
                meta.grid(row=0, column=1, sticky="ew", pady=5)

                name_row = tk.Frame(meta, bg=live_row_bg, bd=0, highlightthickness=0)
                name_row.pack(fill="x")

                name_lbl = tk.Label(
                    name_row,
                    text=ellipsize(ch.display_name or ch.channel_slug, 22),
                    anchor="w",
                    bg=live_row_bg,
                    fg=live_p.text_primary,
                    font=(FONT_FAMILY, name_px, "bold"),
                )
                name_lbl.pack(side="left")

                live_lbl: tk.Label | None = None
                if ch.is_live:
                    live_lbl = tk.Label(
                        name_row,
                        text=self._t("settings.notifs.live_badge"),
                        anchor="w",
                        bg=live_row_bg,
                        fg=accent_c,
                        font=(FONT_FAMILY, badge_px, "bold"),
                    )
                    live_lbl.pack(side="left", padx=(6, 0))

                sub_txt = (
                    ellipsize(ch.category, 26)
                    if (ch.is_live and ch.category)
                    else f"@{ch.channel_slug}"
                )
                sub_lbl = tk.Label(
                    meta,
                    text=sub_txt,
                    anchor="w",
                    bg=live_row_bg,
                    fg=live_p.text_secondary,
                    font=(FONT_FAMILY, sub_px),
                )
                sub_lbl.pack(fill="x")

                sw = AnimatedToggleSwitch(
                    row,
                    value=is_on,
                    width=44,
                    height=24,
                    **sw_colors,
                    command=lambda val, k=ch_key, pl=plat: self._on_channel_notif_toggled(k, pl, val),
                )
                sw.grid(row=0, column=2, padx=(8, 12), sticky="e")

                self._notif_rows[plat].append(
                    {
                        "channel_key": ch_key,
                        "row": row,
                        "av_lbl": av_lbl,
                        "meta": meta,
                        "name_row": name_row,
                        "name_lbl": name_lbl,
                        "sub_lbl": sub_lbl,
                        "live_lbl": live_lbl,
                        "switch": sw,
                    }
                )

            for plat in touched_plats:
                self._update_notif_column_header(plat)

            next_offset = offset + 8
            if next_offset < len(pending_rows):
                self._notif_chunk_after_id = self.after(1, lambda o=next_offset: _create_chunk(o))

        _create_chunk(0)

    # ======================================================================
    # Monitör, AI Upscale ve Oynatıcı Tercihleri
    # ======================================================================

    def _on_boost_seg_changed(self, value: str) -> None:
        self._style_boost_seg(self.theme_manager.current)
        self._persist_settings_from_controls()

    def _style_boost_seg(self, palette: ThemePalette) -> None:
        selected = self.boost_seg.get()
        try:
            for val, btn in self.boost_seg._buttons_dict.items():
                btn.configure(text_color=palette.accent_fg if val == selected else palette.text_primary)
                apply_hover_border(btn, self.theme_manager)
                refresh_hover_border(btn, palette)
        except Exception:
            pass

    def _current_monitor_specs(self) -> tuple[str, str]:
        res = self._mon_lbl_to_res.get(self.mon_res_menu.get(), "1080p")
        pan = self._mon_lbl_to_panel.get(self.mon_panel_menu.get(), "ips_va")
        return res, pan

    def _rebuild_upscale_profile_cards(self) -> None:
        if not hasattr(self, "upscale_list_frame") or not self.upscale_list_frame.winfo_exists():
            return
        for ib in self._upscale_info_buttons:
            if ib in self._info_buttons:
                self._info_buttons.remove(ib)
        self._upscale_info_buttons.clear()
        for child in self.upscale_list_frame.winfo_children():
            child.destroy()
        self._upscale_cards.clear()

        p = self.theme_manager.current
        res, pan = self._current_monitor_specs()
        options = get_upscale_options_for_monitor(res, pan)
        valid_ids = {o.id for o in options}
        if self._upscale_profile_id not in valid_ids:
            self._upscale_profile_id = resolve_upscale_profile(
                self._upscale_profile_id,
                shader_enabled=True,
                resolution=res,
                panel=pan,
            ).id

        lang_code = self.language_manager.current_code
        for idx, opt in enumerate(options):
            is_sel = opt.id == self._upscale_profile_id
            idle_bg = p.surface_alt if is_sel else p.surface
            card = ctk.CTkFrame(
                self.upscale_list_frame,
                corner_radius=10,
                border_width=2 if is_sel else 1,
                border_color=p.accent if is_sel else p.border,
                fg_color=idle_bg,
                cursor="hand2",
            )
            card.grid(row=idx, column=0, sticky="ew", pady=(0, 6))
            card.grid_columnconfigure(1, weight=1)

            dot_lbl = ctk.CTkLabel(
                card,
                text="●" if is_sel else "○",
                width=18,
                anchor="w",
                text_color=p.accent if is_sel else p.text_muted,
                font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            )
            dot_lbl.grid(row=0, column=0, sticky="w", padx=(14, 6), pady=10)

            title_row = ctk.CTkFrame(card, fg_color="transparent")
            title_row.grid(row=0, column=1, sticky="w", pady=10)

            name_lbl = ctk.CTkLabel(
                title_row,
                text=translate_upscale_profile_name(opt.id, opt.name, lang_code),
                anchor="w",
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            )
            name_lbl.pack(side="left")

            if opt.badge_text:
                rec_badge = ctk.CTkFrame(
                    title_row,
                    corner_radius=BADGE_RADIUS,
                    fg_color=p.accent,
                )
                rec_badge.pack(side="left", padx=(8, 0))
                ctk.CTkLabel(
                    rec_badge,
                    text=translate_upscale_badge(opt.badge_text, lang_code),
                    text_color=p.accent_fg,
                    font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
                ).pack(padx=8, pady=1)

            right_box = ctk.CTkFrame(card, fg_color="transparent")
            right_box.grid(row=0, column=2, sticky="e", padx=(8, 12), pady=8)

            tier_bg = p.card if is_sel else p.surface_alt
            tier_badge = ctk.CTkFrame(
                right_box,
                corner_radius=BADGE_RADIUS,
                fg_color=tier_bg,
                border_width=1,
                border_color=p.border,
            )
            tier_badge.pack(side="left", padx=(0, 6))
            tier_text = translate_upscale_tier(opt.gpu_tier, lang_code)
            tier_lbl = ctk.CTkLabel(
                tier_badge,
                text=self._t("settings.monitor.gpu_prefix", tier=tier_text),
                text_color=p.text_primary if opt.gpu_tier in ("Yüksek", "Ultra") else p.text_secondary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            )
            tier_lbl.pack(padx=8, pady=2)

            desc_loc = translate_upscale_profile_desc(opt.id, opt.description, lang_code)
            req_loc = translate_upscale_profile_req(opt.gpu_requirement, lang_code)
            info_btn = self._make_info_btn(
                right_box,
                f"{desc_loc}\n{self._t('settings.monitor.rec_sys', req=req_loc)}",
                wraplength=330,
            )
            info_btn.pack(side="left")
            self._upscale_info_buttons.append(info_btn)

            def _enter(pid: str = opt.id) -> None:
                entry = self._upscale_cards.get(pid)
                if entry is None:
                    return
                pal = self.theme_manager.current
                sel = pid == self._upscale_profile_id
                try:
                    entry["card"].configure(
                        fg_color=pal.card_hover,
                        border_color=pal.accent if sel else pal.border_focus,
                    )
                except Exception:
                    pass

            def _leave(pid: str = opt.id) -> None:
                entry = self._upscale_cards.get(pid)
                if entry is None:
                    return
                pal = self.theme_manager.current
                sel = pid == self._upscale_profile_id
                try:
                    entry["card"].configure(
                        fg_color=pal.surface_alt if sel else pal.surface,
                        border_color=pal.accent if sel else pal.border,
                    )
                except Exception:
                    pass

            bind_clickable_tree(
                card,
                on_click=lambda pid=opt.id: self._select_upscale_profile(pid),
                on_enter=_enter,
                on_leave=_leave,
                exclude=(info_btn,),
            )
            self._upscale_cards[opt.id] = {
                "card": card,
                "dot": dot_lbl,
                "name_lbl": name_lbl,
                "tier_badge": tier_badge,
                "info_btn": info_btn,
            }

    def _refresh_upscale_card_selection_styles(self) -> None:
        p = self.theme_manager.current
        for pid, refs in self._upscale_cards.items():
            is_sel = pid == self._upscale_profile_id
            try:
                refs["card"].configure(
                    fg_color=p.surface_alt if is_sel else p.surface,
                    border_width=2 if is_sel else 1,
                    border_color=p.accent if is_sel else p.border,
                )
                refs["dot"].configure(
                    text="●" if is_sel else "○",
                    text_color=p.accent if is_sel else p.text_muted,
                )
                refs["tier_badge"].configure(fg_color=p.card if is_sel else p.surface_alt)
            except Exception:
                pass

    def _select_upscale_profile(self, profile_id: str) -> None:
        self._upscale_profile_id = str(profile_id).strip().lower() or "off"
        self._refresh_upscale_card_selection_styles()
        self._persist_settings_from_controls()

    def _on_monitor_spec_changed(self, _value: str = "") -> None:
        res, pan = self._current_monitor_specs()
        self.mon_tuning_lbl.configure(text=describe_monitor_tuning(res, pan))
        options = get_upscale_options_for_monitor(res, pan)
        if self._upscale_profile_id not in {o.id for o in options}:
            self._upscale_profile_id = next(
                (o.id for o in options if o.recommended),
                options[0].id,
            )
        self._rebuild_upscale_profile_cards()
        self._persist_settings_from_controls()

    def _quality_display_values(self) -> list[str]:
        best_lbl = self._t("quality.best")
        return [best_lbl if k == "En iyi" else k for k in QUALITY_PRESETS.keys()]

    def _quality_to_display(self, raw_q: str) -> str:
        return self._t("quality.best") if raw_q == "En iyi" else raw_q

    def _quality_from_display(self, disp_q: str) -> str:
        return "En iyi" if disp_q not in QUALITY_PRESETS else disp_q

    def _load_preferences_into_controls(self) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        self._loading_prefs = True
        try:
            if prefs.scaler in SCALERS:
                self.scaler_menu.set(prefs.scaler)
            self.quality_menu.configure(values=self._quality_display_values())
            if prefs.quality in QUALITY_PRESETS:
                self.quality_menu.set(self._quality_to_display(prefs.quality))
            boost_val = prefs.boost if prefs.boost in BOOST_STEPS else 100
            self.boost_seg.set(f"{boost_val}%")
            self._style_boost_seg(self.theme_manager.current)

            res = str(prefs.extra.get("monitor_resolution") or "1080p").strip().lower()
            pan = str(prefs.extra.get("monitor_panel") or "ips_va").strip().lower()
            self.mon_res_menu.set(self._mon_res_to_lbl.get(res, self._mon_res_to_lbl["1080p"]))
            self.mon_panel_menu.set(self._mon_panel_to_lbl.get(pan, self._mon_panel_to_lbl["ips_va"]))
            res_n, pan_n = self._current_monitor_specs()
            self.mon_tuning_lbl.configure(text=describe_monitor_tuning(res_n, pan_n))

            raw_profile = str(prefs.extra.get("upscale_profile") or "")
            resolved = resolve_upscale_profile(
                raw_profile,
                shader_enabled=bool(prefs.shader_enabled),
                resolution=res_n,
                panel=pan_n,
            )
            self._upscale_profile_id = resolved.id
            self._rebuild_upscale_profile_cards()

            self.reconnect_var.set(bool(prefs.extra.get("auto_reconnect", True)))
            self.notif_var.set(bool(prefs.notifications_enabled))
            self.open_last_var.set(bool(prefs.open_last_channel))
            self.minimize_to_tray_var.set(bool(prefs.extra.get("minimize_to_tray", False)))
            self.keep_bg_playing_var.set(bool(prefs.extra.get("keep_bg_streams_playing", False)))
            self.chat_input_enabled_var.set(bool(prefs.extra.get("chat_input_enabled", True)))
        finally:
            self._loading_prefs = False

    def _persist_settings_from_controls(self) -> None:
        if self._loading_prefs:
            return
        prefs = self.app.current_prefs
        if prefs is None:
            return

        prefs.scaler = self.scaler_menu.get()
        prefs.quality = self._quality_from_display(self.quality_menu.get())
        raw_boost = self.boost_seg.get().rstrip("%").strip()
        try:
            prefs.boost = int(raw_boost)
        except ValueError:
            prefs.boost = 100

        res, pan = self._current_monitor_specs()
        resolved = resolve_upscale_profile(
            self._upscale_profile_id,
            shader_enabled=(self._upscale_profile_id != "off"),
            resolution=res,
            panel=pan,
        )
        self._upscale_profile_id = resolved.id
        prefs.extra["monitor_resolution"] = res
        prefs.extra["monitor_panel"] = pan
        prefs.extra["upscale_profile"] = resolved.id
        prefs.shader_enabled = resolved.id != "off"

        prefs.extra["auto_reconnect"] = bool(self.reconnect_var.get())
        prefs.notifications_enabled = bool(self.notif_var.get())
        prefs.open_last_channel = bool(self.open_last_var.get())
        prefs.extra["minimize_to_tray"] = bool(self.minimize_to_tray_var.get())
        prefs.extra["keep_bg_streams_playing"] = bool(self.keep_bg_playing_var.get())
        prefs.extra["chat_input_enabled"] = bool(self.chat_input_enabled_var.get())

        self.app.save_user_preferences(prefs)

    def _run_legacy_import(self) -> None:
        user = self.app.current_user
        if user is None:
            return
        if not os.path.isfile(LEGACY_KANALLAR_PATH):
            self.app.toast.show(self._t("settings.legacy.missing"), kind="warning")
            return

        summary = self.app.auth_service.import_legacy_kanallar(user.id)
        self.app.reload_user_preferences()
        self._load_preferences_into_controls()
        self.app.reload_channels_from_db()
        self.app.trigger_refresh(sync_follows=False)
        self.app.toast.show(
            self._t("settings.legacy.done", channels=summary["channels"], vods=summary["vods"]),
            kind="success",
        )

    # ======================================================================
    # SEKME 4: Language (Her Zaman İngilizce Başlık: "Language")
    # ======================================================================

    def _build_language_tab(self) -> None:
        self.language_pane = ctk.CTkFrame(self.tab_holder, fg_color="transparent")
        self.language_pane.grid_columnconfigure(0, weight=1)

        hdr = ctk.CTkFrame(self.language_pane, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="w", pady=(0, 14))

        # Strict rule: Language section heading ALWAYS stays "Language"
        self.lang_hdr_lbl = ctk.CTkLabel(
            hdr,
            text=LANGUAGE_TAB_TITLE,
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"),
        )
        self.lang_hdr_lbl.pack(side="left")

        self.lang_hdr_info = self._make_info_btn(
            hdr,
            lambda: self._t("settings.language.info"),
        )
        self.lang_hdr_info.pack(side="left", padx=(6, 0))

        self.lang_grid = ctk.CTkFrame(self.language_pane, fg_color="transparent")
        self.lang_grid.grid(row=1, column=0, sticky="ew")
        self.lang_grid.grid_columnconfigure((0, 1), weight=1, uniform="lang_col")

        self._lang_cards.clear()
        for idx, spec in enumerate(self.language_manager.list_languages()):
            r, c = divmod(idx, 2)
            pad_l = 0 if c == 0 else 8
            pad_r = 0 if c == 1 else 8

            card = ctk.CTkFrame(
                self.lang_grid,
                corner_radius=12,
                border_width=2,
                cursor="hand2",
            )
            card.grid(row=r, column=c, sticky="nsew", padx=(pad_l, pad_r), pady=5)
            card.grid_columnconfigure(1, weight=1)

            code_pill = ctk.CTkFrame(card, corner_radius=8, width=42, height=30)
            code_pill.grid(row=0, column=0, padx=(14, 12), pady=12, sticky="w")
            code_pill.grid_propagate(False)
            code_lbl = ctk.CTkLabel(
                code_pill,
                text=spec.short_code,
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            )
            code_lbl.place(relx=0.5, rely=0.5, anchor="center")

            name_box = ctk.CTkFrame(card, fg_color="transparent")
            name_box.grid(row=0, column=1, sticky="ew", pady=10)

            native_lbl = ctk.CTkLabel(
                name_box,
                text=spec.native_name,
                anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            )
            native_lbl.pack(anchor="w")

            eng_lbl = ctk.CTkLabel(
                name_box,
                text=spec.english_name,
                anchor="w",
                font=ctk.CTkFont(family=FONT_FAMILY, size=11),
            )
            eng_lbl.pack(anchor="w")

            active_pill = ctk.CTkFrame(card, corner_radius=BADGE_RADIUS)
            check_lbl = ctk.CTkLabel(active_pill, text="")
            check_lbl.pack(side="left", padx=(8, 4), pady=3)
            active_txt = ctk.CTkLabel(
                active_pill,
                text=self._t("common.active"),
                font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            )
            active_txt.pack(side="left", padx=(0, 9), pady=3)
            active_pill.grid(row=0, column=2, padx=(8, 14), sticky="e")

            def _enter(lcode: str = spec.code) -> None:
                entry = self._lang_cards.get(lcode)
                if entry is None:
                    return
                pal = self.theme_manager.current
                sel = lcode == self.language_manager.current_code
                try:
                    entry["card"].configure(
                        fg_color=pal.card_hover,
                        border_color=pal.accent if sel else pal.border_focus,
                    )
                except Exception:
                    pass

            def _leave(lcode: str = spec.code) -> None:
                entry = self._lang_cards.get(lcode)
                if entry is None:
                    return
                pal = self.theme_manager.current
                sel = lcode == self.language_manager.current_code
                try:
                    entry["card"].configure(
                        fg_color=pal.surface_alt if sel else pal.card,
                        border_color=pal.accent if sel else pal.border,
                    )
                except Exception:
                    pass

            bind_clickable_tree(
                card,
                on_click=lambda lcode=spec.code: self._select_language(lcode),
                on_enter=_enter,
                on_leave=_leave,
            )

            self._lang_cards[spec.code] = {
                "card": card,
                "code_pill": code_pill,
                "code_lbl": code_lbl,
                "native_lbl": native_lbl,
                "eng_lbl": eng_lbl,
                "active_pill": active_pill,
                "check_lbl": check_lbl,
                "active_txt": active_txt,
            }

    def _ensure_language_tab(self) -> None:
        if self._language_built:
            return
        self._build_language_tab()
        self._language_built = True
        self._apply_language_tab_theme(self.theme_manager.current)

    def _select_language(self, code: str) -> None:
        set_fn = getattr(self.app, "set_ui_language", None)
        if callable(set_fn):
            set_fn(code)
        else:
            self.language_manager.set_language(code)

    # ======================================================================
    # Sekme Seçimi, Yenileme, Dil & Tema Uygulaması
    # ======================================================================

    def _ensure_themes_tab(self) -> None:
        if self._themes_built:
            return
        self._build_themes_tab()
        self._themes_built = True
        self._apply_themes_tab_theme(self.theme_manager.current)

    def _ensure_notifications_tab(self) -> None:
        if self._notifs_built:
            return
        self._build_notifications_tab()
        self._notifs_built = True
        self._apply_notifs_tab_theme(self.theme_manager.current)

    def select_tab(self, tab_name: str) -> None:
        if tab_name in ("theme", "themes"):
            tab_name = "themes"
        elif tab_name in ("notif", "notifs", "notifications", "bildirimler"):
            tab_name = "notifications"
        elif tab_name in ("lang", "language", "languages", "dil"):
            tab_name = "language"
        else:
            tab_name = "general"
        self._active_tab = tab_name

        for pane in (self.general_pane, self.themes_pane, self.notifications_pane, self.language_pane):
            if pane is not None:
                pane.grid_forget()

        if tab_name == "general":
            self._refresh_follow_cards()
            self._load_preferences_into_controls()
            legacy_found = os.path.isfile(LEGACY_KANALLAR_PATH)
            if legacy_found:
                self.import_legacy_btn.configure(state="normal")
                self.legacy_card.grid(row=4, column=0, sticky="ew")
            else:
                self.legacy_card.grid_forget()
            self.general_pane.grid(row=0, column=0, sticky="ew")
        elif tab_name == "themes":
            self._ensure_themes_tab()
            if self.themes_pane is not None:
                self.themes_pane.grid(row=0, column=0, sticky="ew")
        elif tab_name == "language":
            self._ensure_language_tab()
            self._apply_language_tab_theme(self.theme_manager.current)
            if self.language_pane is not None:
                self.language_pane.grid(row=0, column=0, sticky="ew")
        else:
            self._ensure_notifications_tab()
            self._rebuild_notifications_lists()
            if self.notifications_pane is not None:
                self.notifications_pane.grid(row=0, column=0, sticky="ew")

        self._style_subtabs(self.theme_manager.current)
        self.after(20, self.on_dpi_or_resize_changed)

    def refresh_content(self, channels: Sequence[ChannelInfo] | None = None) -> None:
        self._refresh_follow_cards(channels)
        self._load_preferences_into_controls()
        if self._active_tab == "notifications":
            self._rebuild_notifications_lists(channels)

    def _style_subtabs(self, palette: ThemePalette) -> None:
        mapping = [
            ("general", self.tab_general_btn),
            ("themes", self.tab_themes_btn),
            ("notifications", self.tab_notifs_btn),
            ("language", self.tab_language_btn),
        ]
        for key, btn in mapping:
            active = self._active_tab == key
            btn.configure(
                fg_color=palette.accent if active else "transparent",
                hover_color=palette.accent_hover if active else palette.card_hover,
                text_color=palette.accent_fg if active else palette.text_secondary,
            )
            refresh_hover_border(btn, palette)

    def _apply_themes_tab_theme(self, palette: ThemePalette) -> None:
        if not self._themes_built or self.themes_pane is None:
            return
        self.theme_hdr_lbl.configure(
            text=self._t("settings.themes.title"),
            text_color=palette.text_primary,
        )
        for tid, refs in self._theme_cards.items():
            is_curr = tid == palette.id
            refs["card"].configure(
                fg_color=palette.card,
                border_color=palette.accent if is_curr else palette.border,
                border_width=2 if is_curr else 1,
            )
            refs["title_lbl"].configure(text_color=palette.text_primary)
            refs["active_txt"].configure(text=self._t("common.active"))
            if is_curr:
                refs["active_pill"].configure(fg_color=palette.accent)
                refs["check_lbl"].configure(image=get_check_icon(palette.accent_fg, size=13))
                refs["active_txt"].configure(text_color=palette.accent_fg)
                refs["active_pill"].pack(side="right")
                refs["apply_btn"].configure(
                    text=self._t("settings.themes.active_btn"),
                    fg_color=palette.surface_alt,
                    hover_color=palette.surface_alt,
                    text_color=palette.text_secondary,
                )
            else:
                refs["active_pill"].pack_forget()
                refs["apply_btn"].configure(
                    text=self._t("settings.themes.apply"),
                    fg_color=palette.surface_alt,
                    hover_color=palette.card_hover,
                    text_color=palette.text_primary,
                )
            refresh_hover_border(refs["apply_btn"], palette)

    def _apply_language_tab_theme(self, palette: ThemePalette) -> None:
        if not self._language_built or self.language_pane is None:
            return
        self.lang_hdr_lbl.configure(text=LANGUAGE_TAB_TITLE, text_color=palette.text_primary)
        cur_code = self.language_manager.current_code
        for lcode, refs in self._lang_cards.items():
            is_curr = lcode == cur_code
            refs["card"].configure(
                fg_color=palette.surface_alt if is_curr else palette.card,
                border_color=palette.accent if is_curr else palette.border,
                border_width=2 if is_curr else 1,
            )
            refs["code_pill"].configure(fg_color=palette.accent if is_curr else palette.surface_alt)
            refs["code_lbl"].configure(text_color=palette.accent_fg if is_curr else palette.text_primary)
            refs["native_lbl"].configure(text_color=palette.text_primary)
            refs["eng_lbl"].configure(text_color=palette.text_secondary)
            refs["active_txt"].configure(text=self._t("common.active"))
            if is_curr:
                refs["active_pill"].configure(fg_color=palette.accent)
                refs["check_lbl"].configure(image=get_check_icon(palette.accent_fg, size=13))
                refs["active_txt"].configure(text_color=palette.accent_fg)
                refs["active_pill"].grid(row=0, column=2, padx=(8, 14), sticky="e")
            else:
                refs["active_pill"].grid_forget()

    def apply_language(self, _code: str = "") -> None:
        if not self.winfo_exists():
            return
        p = self.theme_manager.current
        self.page_title_lbl.configure(text=self._t("settings.title"))
        self.tab_general_btn.configure(text=self._t("settings.tab.general"))
        self.tab_themes_btn.configure(text=self._t("settings.tab.themes"))
        self.tab_notifs_btn.configure(text=self._t("settings.tab.notifications"))
        # Strict rule: Language tab button & section title NEVER change from "Language"
        self.tab_language_btn.configure(text=LANGUAGE_TAB_TITLE)

        self.follows_title_lbl.configure(text=self._t("settings.follows.title"))
        self.cfg_title_1.configure(text=self._t("settings.player.title"))
        self.lbl_quality.configure(text=self._t("settings.player.quality"))
        self.lbl_scaler.configure(text=self._t("settings.player.scaler"))
        self.lbl_boost.configure(text=self._t("settings.player.boost"))
        self.lbl_monitor_hdr.configure(text=self._t("settings.monitor.title"))
        self.lbl_mon_res.configure(text=self._t("settings.monitor.res"))
        self.lbl_mon_panel.configure(text=self._t("settings.monitor.panel"))
        self.lbl_upscale_hdr.configure(text=self._t("settings.monitor.upscale_hdr"))
        self.prefs_title_lbl.configure(text=self._t("settings.prefs.title"))
        self.legacy_title_lbl.configure(text=self._t("settings.legacy.title"))
        self.import_legacy_btn.configure(text=self._t("settings.legacy.btn"))

        for row_ref in self._pref_rows:
            lbl_key = row_ref.get("lbl_key")
            if lbl_key:
                row_ref["lbl"].configure(text=self._t(lbl_key))

        res_n, pan_n = self._current_monitor_specs()
        self.mon_tuning_lbl.configure(text=describe_monitor_tuning(res_n, pan_n))

        self._load_preferences_into_controls()
        self._refresh_follow_cards(force=True)

        if self._themes_built:
            self._apply_themes_tab_theme(p)
        if self._notifs_built:
            self.notif_hdr_title.configure(text=self._t("settings.notifs.title"))
            self.notif_master_lbl.configure(text=self._t("settings.notifs.master"))
            self._rebuild_notifications_lists(force=True)
        if self._language_built:
            self._apply_language_tab_theme(p)

    def _apply_notifs_tab_theme(self, palette: ThemePalette) -> None:
        if not self._notifs_built or self.notifications_pane is None:
            return
        self.notif_hdr_card.configure(fg_color=palette.card, border_color=palette.border)
        self.notif_hdr_title.configure(text_color=palette.text_primary)
        self.notif_master_lbl.configure(text_color=palette.text_primary)
        self.notif_master_sw.apply_colors(
            bg_color=palette.card,
            track_off=palette.border,
            track_on=palette.accent,
            thumb_off="#FFFFFF",
            thumb_on=palette.accent_fg if palette.id == "oled_black" else "#FFFFFF",
        )

        row_bg = palette.surface_alt if palette.id == "oled_black" else palette.surface
        for plat, refs in self._notif_col_refs.items():
            refs["card"].configure(fg_color=palette.card, border_color=palette.border)
            wm_color = "#16A34A" if (plat == "kick" and palette.is_light) else None
            refs["logo_lbl"].configure(image=get_platform_wordmark(plat, height=18, color=wm_color))
            if refs["title_lbl"] is not None:
                refs["title_lbl"].configure(text_color=palette.text_primary)
            refs["count_lbl"].configure(text_color=palette.text_secondary)
            refs["divider"].configure(fg_color=palette.border)
            refs["bulk_btn"].configure(
                fg_color=palette.surface_alt,
                hover_color=palette.card_hover,
                text_color=palette.text_primary,
                text_color_disabled=palette.text_muted,
            )
            refresh_hover_border(refs["bulk_btn"], palette)

            empty_lbl = refs.get("empty_lbl")
            if empty_lbl is not None and empty_lbl.winfo_exists():
                empty_lbl.configure(bg=palette.card, fg=palette.text_muted)

            sw_colors = self._notif_switch_colors(plat, palette, row_bg)
            accent_c = self._notif_platform_accent(plat, palette)
            for item in self._notif_rows.get(plat, ()):
                item["row"].configure(bg=row_bg)
                item["av_lbl"].configure(fg_color=row_bg)
                item["meta"].configure(bg=row_bg)
                item["name_row"].configure(bg=row_bg)
                item["name_lbl"].configure(bg=row_bg, fg=palette.text_primary)
                item["sub_lbl"].configure(bg=row_bg, fg=palette.text_secondary)
                if item["live_lbl"] is not None:
                    item["live_lbl"].configure(bg=row_bg, fg=accent_c)
                item["switch"].apply_colors(**sw_colors)
        self._configure_notif_fonts(palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._applied_theme_id = palette.id
        self.configure(fg_color=palette.bg)
        self.scroll.configure(
            fg_color=palette.bg,
            scrollbar_button_color=palette.border,
            scrollbar_button_hover_color=palette.text_muted,
        )

        self.page_title_lbl.configure(text_color=palette.text_primary)
        self.subtab_bar.configure(fg_color=palette.surface, border_color=palette.border)
        self._style_subtabs(palette)

        for card in (
            self.follows_card,
            self.player_cfg_card,
            self.monitor_card,
            self.prefs_card,
            self.legacy_card,
        ):
            card.configure(fg_color=palette.card, border_color=palette.border)

        self._refresh_follow_cards(force=True)

        for lbl in (
            self.follows_title_lbl,
            self.cfg_title_1,
            self.lbl_scaler,
            self.lbl_quality,
            self.lbl_boost,
            self.lbl_monitor_hdr,
            self.lbl_mon_res,
            self.lbl_mon_panel,
            self.lbl_upscale_hdr,
            self.prefs_title_lbl,
            self.legacy_title_lbl,
        ):
            lbl.configure(text_color=palette.text_primary)

        for menu in (
            self.scaler_menu,
            self.quality_menu,
            self.mon_res_menu,
            self.mon_panel_menu,
        ):
            menu.configure(
                fg_color=palette.surface_alt,
                button_color=palette.border,
                button_hover_color=palette.card_hover,
                dropdown_fg_color=palette.card,
                dropdown_hover_color=palette.card_hover,
                dropdown_text_color=palette.text_primary,
                text_color=palette.text_primary,
            )

        self.boost_seg.configure(
            fg_color=palette.surface,
            selected_color=palette.accent,
            selected_hover_color=palette.accent_hover,
            unselected_color=palette.surface,
            unselected_hover_color=palette.card_hover,
        )
        self._style_boost_seg(palette)
        self._rebuild_upscale_profile_cards()

        sw_btn_color = palette.accent_fg if palette.is_light else palette.text_primary
        for row_ref in self._pref_rows:
            row_ref["lbl"].configure(text_color=palette.text_primary)
            row_ref["sw"].configure(
                progress_color=palette.accent,
                button_color=sw_btn_color,
                button_hover_color=palette.accent_hover,
                fg_color=palette.border,
            )
        for div in self._pref_dividers:
            div.configure(fg_color=palette.border)

        self.import_legacy_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
            text_color_disabled=palette.text_muted,
        )
        refresh_hover_border(self.import_legacy_btn, palette)

        if self._themes_built:
            self._apply_themes_tab_theme(palette)
        if self._notifs_built:
            self._apply_notifs_tab_theme(palette)
        if self._language_built:
            self._apply_language_tab_theme(palette)

        for info_btn in list(self._info_buttons):
            if info_btn.winfo_exists():
                info_btn.apply_theme(palette)
