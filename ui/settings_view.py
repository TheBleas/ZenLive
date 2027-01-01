"""ZenLive Ayarlar ekranı: sade ve modern düzen (Genel, Temalar, Bildirimler)."""

from __future__ import annotations

import os
import re
import time
import tkinter as tk
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import get_check_icon, get_chevron_icon, get_platform_wordmark
from assets.media_cache import get_media_cache
from core.config import (
    APP_VERSION,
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
from core.display import get_widget_scaling_factor, get_window_scaling_factor, scaled_tk_font_px
from core.i18n import (
    LANGUAGE_TAB_TITLE,
    LanguageManager,
    get_language,
    t,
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
from ui.motion import (
    SUBTAB_FADE_MS,
    ParkedViewMixin,
    park_widget,
    unpark_widget,
)
from ui.widgets import (
    BADGE_RADIUS,
    BTN_RADIUS,
    FONT_FAMILY,
    INPUT_RADIUS,
    AnimatedToggleSwitch,
    ConfirmDialog,
    ConnectGuideDialog,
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


_NOTIF_ROW_MARGIN = 5  # Görünen alanın üstünde ve altında hazır tutulan bildirim satırı sayısı


class _NotifRow(tk.Canvas):
    """Tek bildirim satırı. Yazılar ve avatar tuvale çizilir; satır başına az pencere, hızlı açılış demektir."""

    def __init__(self, master: Any, *, scale: float, bg: str) -> None:
        super().__init__(master, bg=bg, bd=0, highlightthickness=0)
        self._sc = scale
        self._photo: Any = None
        self.is_live: bool = False
        text_x = 50 * scale
        self._avatar_id = self.create_image(25 * scale, 24 * scale, anchor="center")
        self._name_id = self.create_text(text_x, 16 * scale, anchor="w")
        self._live_id = self.create_text(text_x, 16 * scale, anchor="w", state="hidden")
        self._sub_id = self.create_text(text_x, 33 * scale, anchor="w")

    def set_avatar(self, image: Any) -> None:
        mode = "light" if ctk.get_appearance_mode() == "Light" else "dark"
        self._photo = image.create_scaled_photo_image(self._sc, mode)
        self.itemconfigure(self._avatar_id, image=self._photo)

    def set_content(self, *, name: str, sub: str, is_live: bool, live_text: str) -> None:
        self.is_live = bool(is_live)
        for item_id, text in ((self._name_id, name), (self._sub_id, sub), (self._live_id, live_text)):
            if self.itemcget(item_id, "text") != text:
                self.itemconfigure(item_id, text=text)
        self.itemconfigure(self._live_id, state="normal" if self.is_live else "hidden")
        self._align_live()

    def get_name(self) -> str:
        return str(self.itemcget(self._name_id, "text"))

    def set_colors(self, *, bg: str, name: str, sub: str, live: str) -> None:
        self.configure(bg=bg)
        self.itemconfigure(self._name_id, fill=name)
        self.itemconfigure(self._sub_id, fill=sub)
        self.itemconfigure(self._live_id, fill=live)

    def set_fonts(self, *, name_px: int, sub_px: int, live_px: int) -> None:
        self.itemconfigure(self._name_id, font=(FONT_FAMILY, name_px, "bold"))
        self.itemconfigure(self._sub_id, font=(FONT_FAMILY, sub_px))
        self.itemconfigure(self._live_id, font=(FONT_FAMILY, live_px, "bold"))
        self._align_live()

    def _align_live(self) -> None:
        box = self.bbox(self._name_id)
        if box:
            self.coords(self._live_id, box[2] + 7 * self._sc, 16 * self._sc)


class _SettingsSection(ctk.CTkFrame):
    """Yalnızca başlığı görünen ayar kartı; başlığa tıklanınca içeriği altında açılır.

    İçerik ilk açılışta kurulur ve kapanınca kaldırılmaz. Bölüm tek adımda açılır; hareketi, yeni
    yerleşimin üstüne konan ekran görüntüsü verir (``ScreenTransition.slide``).
    """

    _CHEVRON_PX = 14

    def __init__(
        self,
        master: Any,
        *,
        title: str,
        theme_manager: Any,
        build: Callable[[Any], Iterator[None]],
        animate: Callable[["_SettingsSection", Callable[[], None]], None],
    ) -> None:
        p = theme_manager.current
        super().__init__(master, corner_radius=14, border_width=1, fg_color=p.card, border_color=p.border)
        self.theme_manager = theme_manager
        self.is_open: bool = False
        self.is_built: bool = False
        self._build = build
        self._job: Iterator[None] | None = None
        self._animate = animate
        self._hovered: bool = False

        self.grid_columnconfigure(0, weight=1)
        self.header = ctk.CTkFrame(self, fg_color="transparent", cursor="hand2")
        self.header.grid(row=0, column=0, sticky="ew", padx=8, pady=(6, 5))
        self.title_lbl = ctk.CTkLabel(
            self.header,
            text=title,
            anchor="w",
            height=40,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.title_lbl.pack(side="left", padx=(12, 0))
        self.chevron_lbl = ctk.CTkLabel(self.header, text="", width=24)
        self.chevron_lbl.pack(side="right", padx=(0, 8))
        self._paint_chevron()

        self._clip = tk.Frame(self, height=1, bg=p.card, bd=0, highlightthickness=0)
        self._clip.grid(row=1, column=0, sticky="ew", padx=int(14 * get_widget_scaling_factor(self)), pady=(0, 2))
        self.body = ctk.CTkFrame(self._clip, fg_color=p.card, corner_radius=0)
        self.body.grid_columnconfigure(0, weight=1)
        self.body.bind("<Configure>", self._on_body_configure, add="+")

    def bind_header(self, *exclude: Any) -> None:
        bind_clickable_tree(
            self.header,
            on_click=self.toggle,
            on_enter=lambda: self._set_hovered(True),
            on_leave=lambda: self._set_hovered(False),
            exclude=exclude,
        )

    def build_step(self) -> bool:
        """İçeriğin bir parçasını kurar; kurulacak parça kalmadıysa ``False`` döner."""
        if self.is_built:
            return False
        if self._job is None:
            # Gövde kapalıyken de yerleşik kalır; açılış yalnızca kırpma yüksekliğini değiştirir
            unpark_widget(self.body)
            self._job = self._build(self.body)
        next(self._job, None)
        return not self.is_built

    def ensure_built(self) -> None:
        while self.build_step():
            pass

    def toggle(self) -> None:
        self.set_open(not self.is_open)

    def set_open(self, is_open: bool, *, animate: bool = True) -> None:
        if is_open == self.is_open:
            return
        if is_open:
            # Yerleşim, bölüm açık sayılmadan biter; yoksa gövde açılırken satır satır büyür
            self.ensure_built()
            self.update_idletasks()

        def _change() -> None:
            self.is_open = is_open
            self._fit_clip()
            self._paint_chevron()

        if animate:
            self._animate(self, _change)
        else:
            _change()

    @property
    def content_height(self) -> int:
        """Başlığın altında görünen içeriğin piksel yüksekliği."""
        return int(self._clip.cget("height"))

    @property
    def closed_height(self) -> int:
        """Kartın yalnızca başlıkken kapladığı piksel yüksekliği."""
        return int(self.winfo_height()) - int(self._clip.winfo_height()) + 1

    def _fit_clip(self) -> None:
        self._clip.configure(height=max(1, int(self.body.winfo_reqheight())) if self.is_open else 1)

    def _on_body_configure(self, _event: tk.Event) -> None:
        if self.is_open:
            self._fit_clip()

    def _set_hovered(self, hovered: bool) -> None:
        self._hovered = hovered
        p = self.theme_manager.current
        self.configure(border_color=p.border_focus if hovered else p.border)
        self._paint_chevron()

    def _paint_chevron(self) -> None:
        p = self.theme_manager.current
        angle = 180 if self.is_open else 0
        image = get_chevron_icon(p.text_primary if self._hovered else p.text_secondary, self._CHEVRON_PX, angle)
        if self.chevron_lbl.cget("image") is not image:
            self.chevron_lbl.configure(image=image)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(fg_color=palette.card, border_color=palette.border)
        self.title_lbl.configure(text_color=palette.text_primary)
        self._clip.configure(bg=palette.card)
        self.body.configure(fg_color=palette.card)
        self._paint_chevron()


class SettingsView(ParkedViewMixin, ctk.CTkFrame):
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
        self._notif_keys: dict[str, list[str]] = {"kick": [], "twitch": []}
        self._notif_channels: dict[str, list[ChannelInfo]] = {"kick": [], "twitch": []}
        self._notif_metrics: tuple[int, int] | None = None
        self._notif_col_refs: dict[str, dict[str, Any]] = {}
        self._theme_cards: dict[str, dict[str, Any]] = {}
        self._lang_cards: dict[str, dict[str, Any]] = {}
        self._upscale_cards: dict[str, dict[str, Any]] = {}
        self._follow_cards: dict[str, dict[str, Any]] = {}
        self._info_buttons: list[InfoIconButton] = []
        self._upscale_info_buttons: list[InfoIconButton] = []
        self._pref_rows: list[dict[str, Any]] = []
        self._pref_dividers: list[ctk.CTkFrame] = []
        self._upscale_profile_id: str = "off"
        self.themes_pane: ctk.CTkFrame | None = None
        self.notifications_pane: ctk.CTkFrame | None = None
        self.language_pane: ctk.CTkFrame | None = None
        self._themes_built: bool = False
        self._notifs_built: bool = False
        self._language_built: bool = False
        self._stale_theme_tabs: set[str] = set()
        self._sections: dict[str, _SettingsSection] = {}
        self._upscale_sig: Any = None
        self._tab_jobs: dict[str, Iterator[None]] = {}
        self._warm_up_id: str | None = None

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
        self.scroll._parent_canvas.configure(yscrollcommand=self._on_page_scrolled)
        self.scroll.bind("<Configure>", lambda _e: self._sync_scroll_region())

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
        # Gizli sekmeler kaldırılmaz, dışarıda bekler; yükseklik görünen sekmeden alınır
        self.tab_holder = tk.Frame(self.content, bg=p.bg, bd=0, highlightthickness=0, height=1)
        self.tab_holder.grid(row=1, column=0, sticky="ew")

        self._build_general_tab(p)
        self._show_pane(self.general_pane)
        self._style_subtabs(p)

        self._unsub = self.theme_manager.subscribe(self._on_theme_changed)
        self._lang_unsub = self.language_manager.subscribe(self.apply_language)
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._schedule_warm_up(self._WARM_UP_DELAY_MS)

    # ------------------------------------------------------------------
    # Sekme gövdeleri: dışarıda bekletme ve boşta hazırlama
    # ------------------------------------------------------------------

    _WARM_UP_DELAY_MS = 700
    _WARM_UP_STEP_MS = 45

    def _new_pane(self) -> ctk.CTkFrame:
        pane = ctk.CTkFrame(self.tab_holder, fg_color=self.theme_manager.current.bg, corner_radius=0)
        pane.grid_columnconfigure(0, weight=1)
        tk.Place.place_configure(pane, x=-30000, y=0, width=max(1, self.tab_holder.winfo_width()))
        pane.bind("<Configure>", lambda _e, w=pane: self._on_pane_configure(w), add="+")
        return pane

    def _active_pane(self) -> ctk.CTkFrame | None:
        return {
            "general": self.general_pane,
            "themes": self.themes_pane,
            "notifications": self.notifications_pane,
            "language": self.language_pane,
        }.get(self._active_tab)

    def _on_pane_configure(self, pane: ctk.CTkFrame) -> None:
        if pane is self._active_pane():
            self._fit_tab_holder(pane)

    def _fit_tab_holder(self, pane: ctk.CTkFrame) -> None:
        height = max(1, int(pane.winfo_reqheight()))
        if int(self.tab_holder.cget("height")) != height:
            self.tab_holder.configure(height=height)

    def _show_pane(self, pane: ctk.CTkFrame | None) -> None:
        for other in (self.general_pane, self.themes_pane, self.notifications_pane, self.language_pane):
            if other is not None and other is not pane and int(other.winfo_x()) >= 0:
                park_widget(other)
                tk.Place.place_configure(other, height="")
        if pane is not None:
            unpark_widget(pane)
            self._fit_tab_holder(pane)

    def _finish_tab_job(self, name: str, build: Callable[[], Iterator[None]]) -> None:
        for _ in self._tab_jobs.setdefault(name, build()):
            pass

    def _schedule_warm_up(self, delay_ms: int) -> None:
        if self._warm_up_id is None:
            self._warm_up_id = self.after(delay_ms, self._warm_up)

    def _warm_up(self) -> None:
        """Ayarlar açıkken kapalı bölümleri ve sekmeleri küçük parçalar hâlinde önceden kurar."""
        self._warm_up_id = None
        if not self.winfo_exists() or self.is_parked:
            return
        transition = getattr(self.app, "transition", None)
        busy = transition is not None and transition.is_running
        if busy or not self.winfo_viewable():
            self._schedule_warm_up(200)
            return
        for section in self._sections.values():
            if not section.is_built:
                section.build_step()
                self._schedule_warm_up(self._WARM_UP_STEP_MS)
                return
        for name, built, build, ensure in (
            ("themes", self._themes_built, self._build_themes_tab, self._ensure_themes_tab),
            ("language", self._language_built, self._build_language_tab, self._ensure_language_tab),
        ):
            if built:
                continue
            if next(self._tab_jobs.setdefault(name, build()), "done") == "done":
                ensure()
            self._schedule_warm_up(self._WARM_UP_STEP_MS)
            return

    def show_view(self) -> None:
        super().show_view()
        self._schedule_warm_up(self._WARM_UP_DELAY_MS)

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
            if self._warm_up_id:
                try:
                    self.after_cancel(self._warm_up_id)
                except Exception:
                    pass
                self._warm_up_id = None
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
            if getattr(self, "_updates_unsub", None):
                self._updates_unsub()
                self._updates_unsub = None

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
            if self._notif_metrics is not None and self._notif_metrics != self._notif_row_metrics():
                self._rebuild_notifications_lists(force=True)
            self._schedule_notif_viewport_sync()

    def _sync_scroll_region(self) -> None:
        """Kaydırma alanını içeriğe eşitler; Tk alan değişince bütün sayfayı yeniden çizer."""
        if not self.winfo_exists():
            return
        canvas = self.scroll._parent_canvas
        region = " ".join(str(v) for v in canvas.bbox("all") or ())
        if region and str(canvas.cget("scrollregion")) != region:
            canvas.configure(scrollregion=region)

    def _on_page_scrolled(self, first: Any, last: Any) -> None:
        self.scroll._scrollbar.set(first, last)
        if self._notifs_built and self._active_tab == "notifications":
            self._schedule_notif_viewport_sync()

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
        if self._is_section_built("player"):
            if compact:
                self.playback_grid.grid_columnconfigure(0, weight=1)
                self.playback_grid.grid_columnconfigure(1, weight=0)
                self._quality_col.grid_configure(row=0, column=0, padx=0, pady=(0, 10))
                self._scaler_col.grid_configure(row=1, column=0, padx=0, pady=(0, 10))
            else:
                self.playback_grid.grid_columnconfigure((0, 1), weight=1)
                self._quality_col.grid_configure(row=0, column=0, padx=(0, 10), pady=0)
                self._scaler_col.grid_configure(row=0, column=1, padx=(10, 0), pady=0)

        if self._is_section_built("monitor"):
            if compact:
                self._monitor_box.grid_columnconfigure((0, 1), weight=0)
                self._monitor_box.grid_columnconfigure(0, weight=1)
                for idx, mon_col in enumerate(self._mon_cols):
                    mon_col.grid_configure(row=idx, column=0, padx=0, pady=(0, 8))
            else:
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
        self.general_pane = self._new_pane()

        self.reconnect_var = tk.BooleanVar(value=True)
        self.notif_var = tk.BooleanVar(value=True)
        self.open_last_var = tk.BooleanVar(value=False)
        self.minimize_to_tray_var = tk.BooleanVar(value=False)
        self.keep_bg_playing_var = tk.BooleanVar(value=False)
        self.chat_input_enabled_var = tk.BooleanVar(value=True)
        self.auto_update_var = tk.BooleanVar(value=True)

        self._mon_res_to_lbl = dict(MONITOR_RESOLUTIONS)
        self._mon_lbl_to_res = {lbl: key for key, lbl in MONITOR_RESOLUTIONS}
        self._mon_panel_to_lbl = dict(MONITOR_PANELS)
        self._mon_lbl_to_panel = {lbl: key for key, lbl in MONITOR_PANELS}

        for row, (key, title_key, build) in enumerate(
            (
                ("follows", "settings.follows.title", self._build_follows_section),
                ("player", "settings.player.title", self._build_player_section),
                ("monitor", "settings.monitor.title", self._build_monitor_section),
                ("prefs", "settings.prefs.title", self._build_prefs_section),
            )
        ):
            section = _SettingsSection(
                self.general_pane,
                title=self._t(title_key),
                theme_manager=self.theme_manager,
                build=lambda body, k=key, fn=build: self._build_section(k, body, fn),
                animate=self._animate_section,
            )
            section.grid(row=row, column=0, sticky="ew", pady=(0, 12))
            self._sections[key] = section

        self.follows_card = self._sections["follows"]
        self.player_cfg_card = self._sections["player"]
        self.monitor_card = self._sections["monitor"]
        self.prefs_card = self._sections["prefs"]

        self.follows_info_btn = self._make_info_btn(
            self.follows_card.header,
            lambda: self._t("settings.follows.info"),
        )
        self.follows_info_btn.pack(side="left", padx=(6, 0))

        # Mevcut monitör ayarlama özeti arayüzü bozmadan (i) ipucunda gösterilir
        self.mon_tuning_lbl = ctk.CTkLabel(
            self.monitor_card.header,
            text=describe_monitor_tuning("1080p", "ips_va"),
            text_color=p.text_secondary,
        )
        self.monitor_info_btn = self._make_info_btn(
            self.monitor_card.header,
            lambda: str(self.mon_tuning_lbl.cget("text")),
            wraplength=360,
        )
        self.monitor_info_btn.pack(side="left", padx=(6, 0))

        self.follows_card.bind_header(self.follows_info_btn)
        self.player_cfg_card.bind_header()
        self.monitor_card.bind_header(self.monitor_info_btn)
        self.prefs_card.bind_header()

        self._build_legacy_card(p)

    def _animate_section(self, section: _SettingsSection, change: Callable[[], None]) -> None:
        """Bölümü tek adımda açıp kapatır, altındaki kartları ekran görüntüsüyle kaydırır."""
        transition = getattr(self.app, "transition", None)
        if transition is None:
            change()
            return
        viewport = self.scroll._parent_canvas
        corner = int(14 * get_widget_scaling_factor(self))
        before = section.content_height
        player = getattr(self.app, "_player_view", None)
        transition.slide(
            viewport,
            change,
            cut=section.winfo_rooty() - viewport.winfo_rooty() + section.closed_height - corner,
            distance=lambda: section.content_height - before,
            live=player if player is not None and player.is_mini_player_active else None,
        )

    def _is_section_built(self, key: str) -> bool:
        section = self._sections.get(key)
        return section is not None and section.is_built

    def ensure_general_sections(self) -> None:
        """Henüz açılmamış bütün Genel bölümlerini kurar."""
        for section in self._sections.values():
            section.ensure_built()

    def _build_section(
        self, key: str, body: Any, build: Callable[[Any, ThemePalette], Iterator[None]]
    ) -> Iterator[None]:
        yield from build(body, self.theme_manager.current)
        self._sections[key].is_built = True
        if key == "follows":
            self._refresh_follow_cards(force=True)
        else:
            self._load_preferences_into_controls()
        if self._last_layout_mode:
            self._relayout_responsive_grids(compact=self._last_layout_mode == "compact", lw=0)

    def _build_follows_section(self, body: Any, p: ThemePalette) -> Iterator[None]:
        self.follows_grid = ctk.CTkFrame(body, fg_color="transparent")
        self.follows_grid.grid(row=0, column=0, sticky="ew", padx=6, pady=(4, 6))
        self.guide_btn = ctk.CTkButton(
            body,
            text=self._t("guide.btn"),
            height=32,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._open_connect_guide,
        )
        self.guide_btn.grid(row=1, column=0, sticky="w", padx=6, pady=(0, 14))
        apply_hover_border(self.guide_btn, self.theme_manager)
        yield from self._build_follow_list_cards(p)
        yield

    def _build_player_section(self, body: Any, p: ThemePalette) -> Iterator[None]:
        self.playback_grid = ctk.CTkFrame(body, fg_color="transparent")
        self.playback_grid.grid(row=0, column=0, sticky="ew", padx=6, pady=(2, 14))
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

        yield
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

        yield
        boost_box = ctk.CTkFrame(body, fg_color="transparent")
        boost_box.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 14))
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
        yield

    def _build_monitor_section(self, body: Any, p: ThemePalette) -> Iterator[None]:
        monitor_box = ctk.CTkFrame(body, fg_color="transparent")
        monitor_box.grid(row=0, column=0, sticky="ew", padx=6, pady=(2, 14))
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

        yield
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

        upscale_hdr_row = ctk.CTkFrame(body, fg_color="transparent")
        upscale_hdr_row.grid(row=1, column=0, sticky="ew", padx=6, pady=(2, 8))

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

        self.upscale_list_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.upscale_list_frame.grid(row=2, column=0, sticky="ew", padx=6, pady=(0, 10))
        self.upscale_list_frame.grid_columnconfigure(0, weight=1)
        yield

    def _build_prefs_section(self, body: Any, p: ThemePalette) -> Iterator[None]:
        pref_specs: list[tuple[str, str, tk.BooleanVar, str]] = [
            ("sw_reconnect", "settings.prefs.reconnect", self.reconnect_var, "settings.prefs.reconnect_info"),
            ("sw_notif", "settings.prefs.notifs", self.notif_var, "settings.prefs.notifs_info"),
            ("sw_open_last", "settings.prefs.open_last", self.open_last_var, "settings.prefs.open_last_info"),
            ("sw_minimize_to_tray", "settings.prefs.tray", self.minimize_to_tray_var, "settings.prefs.tray_info"),
            ("sw_keep_bg_playing", "settings.prefs.keep_bg", self.keep_bg_playing_var, "settings.prefs.keep_bg_info"),
            ("sw_chat_input", "settings.prefs.chat_input", self.chat_input_enabled_var, "settings.prefs.chat_input_info"),
            ("sw_auto_update", "settings.prefs.updates", self.auto_update_var, "settings.prefs.updates_info"),
        ]

        rows_wrap = ctk.CTkFrame(body, fg_color="transparent")
        rows_wrap.grid(row=0, column=0, sticky="ew", padx=6, pady=(0, 10))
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

            sw = AnimatedToggleSwitch(
                row,
                value=var_obj.get(),
                width=44,
                height=24,
                **self._pref_switch_colors(p),
                command=lambda value, var=var_obj: self._on_pref_switch(var, value),
            )
            sw.grid(row=0, column=1, sticky="e")
            # Tercih başka yerden değişince (ör. Bildirimler sekmesi) anahtar da değişir
            var_obj.trace_add("write", lambda *_a, s=sw, v=var_obj: s.winfo_exists() and s.set(v.get()))
            setattr(self, attr_name, sw)
            self._pref_rows.append({"lbl": lbl, "lbl_key": lbl_key, "info": info_btn, "sw": sw})
            if idx == len(pref_specs) // 2:
                yield

            if idx < len(pref_specs) - 1:
                div = ctk.CTkFrame(rows_wrap, height=1, corner_radius=0, fg_color=p.border)
                div.grid(row=grid_r, column=0, sticky="ew")
                grid_r += 1
                self._pref_dividers.append(div)

        self._build_update_row(body, p)

    def _build_update_row(self, body: Any, p: ThemePalette) -> None:
        """Kurulu sürümü, denetim sonucunu ve elle denetim düğmesini gösteren satır."""
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 14))
        row.grid_columnconfigure(0, weight=1)
        self.update_version_lbl = ctk.CTkLabel(
            row, text="", anchor="w", height=18, font=ctk.CTkFont(family=FONT_FAMILY, size=13)
        )
        self.update_version_lbl.grid(row=0, column=0, sticky="w")
        self.update_status_lbl = ctk.CTkLabel(
            row,
            text="",
            anchor="w",
            justify="left",
            height=18,
            wraplength=420,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.update_status_lbl.grid(row=1, column=0, sticky="w")
        self.update_check_btn = ctk.CTkButton(
            row,
            text="",
            width=176,
            height=36,
            corner_radius=BTN_RADIUS,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_update_btn,
        )
        self.update_check_btn.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))
        apply_hover_border(self.update_check_btn, self.theme_manager)
        self._refresh_update_row()
        updates = getattr(self.app, "updates", None)
        if updates is not None:
            self._updates_unsub = updates.subscribe(self._refresh_update_row)

    def _on_update_btn(self) -> None:
        updates = self.app.updates
        if updates.has_update:
            updates.open_dialog()
        else:
            updates.check()

    def _refresh_update_row(self) -> None:
        if not hasattr(self, "update_check_btn") or not self.update_check_btn.winfo_exists():
            return
        p = self.theme_manager.current
        updates = getattr(self.app, "updates", None)
        status = updates.status if updates is not None else "idle"
        has_update = updates is not None and updates.has_update
        text, color = "", p.text_secondary
        if has_update:
            text, color = self._t("update.available", version=updates.release.version), p.text_primary
        elif status in ("checking", "latest"):
            text = self._t(f"update.{status}")
        elif status == "error":
            text, color = self._t(f"update.error_{updates.error_code}"), p.danger
        self.update_version_lbl.configure(
            text=self._t("settings.update.version", version=APP_VERSION), text_color=p.text_primary
        )
        self.update_status_lbl.configure(text=text, text_color=color)
        if text:
            self.update_status_lbl.grid()
        else:
            self.update_status_lbl.grid_remove()
        self.update_check_btn.configure(
            text=self._t("update.now" if has_update else "settings.update.check"),
            state="disabled" if status == "checking" else "normal",
            fg_color=p.accent if has_update else p.surface_alt,
            hover_color=p.accent_hover if has_update else p.card_hover,
            text_color=p.accent_fg if has_update else p.text_primary,
            text_color_disabled=p.text_muted,
        )

    def _on_pref_switch(self, var: tk.BooleanVar, value: bool) -> None:
        var.set(value)
        self._persist_settings_from_controls()

    @staticmethod
    def _pref_switch_colors(p: ThemePalette) -> dict[str, str]:
        return {
            "bg_color": p.card,
            "track_off": p.border,
            "track_on": p.accent,
            "thumb_off": "#FFFFFF",
            "thumb_on": p.accent_fg,
        }

    def _build_legacy_card(self, p: ThemePalette) -> None:
        """Eski kanallar.json içe aktarma kartı; yalnızca dosya varsa görünür."""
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

    def _build_follow_list_cards(self, p: ThemePalette) -> Iterator[None]:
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

            yield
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
            yield

    def _add_channels_from_card(self, platform_id: str) -> None:
        refs = self._follow_cards.get(platform_id)
        if refs is None:
            return
        user = self.app.current_user
        if user is None:
            return
        raw = refs["entry"].get().strip()
        if not raw:
            self.app.toast.show(t("error.channel_add_empty"), kind="warning")
            return
        if looks_like_script_or_code(raw):
            self.app.toast.show(
                t("error.channel_script"),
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
            self.app.toast.show(t("error.channel_invalid"), kind="warning")
            return

        self.app.db.checkpoint()
        refs["entry"].delete(0, "end")
        self.app.reload_channels_from_db()
        self.app.trigger_refresh(sync_follows=False)
        if len(added_slugs) == 1:
            self.app.toast.show(t("toast.followed_one", slug=added_slugs[0]), kind="success")
        else:
            self.app.toast.show(t("toast.followed_many", count=len(added_slugs)), kind="success")

    def _confirm_clear_platform(self, platform_id: str, display_name: str) -> None:
        ConfirmDialog(
            self.app,
            theme_manager=self.theme_manager,
            title=t("dialog.clear_title", platform=display_name),
            message=t("dialog.clear_body", platform=display_name),
            confirm_text=t("dialog.clear_confirm"),
            cancel_text=t("dialog.cancel"),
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
        prune_fn = getattr(self.app, "prune_muted_channels", None)
        if callable(prune_fn):
            prune_fn(platform_id)
        self._refresh_follow_cards(force=True)
        self.app.toast.show(t("toast.platform_cleared", platform=display_name), kind="info")

    def _open_connect_guide(self) -> None:
        openers = {"kick": self._open_kick_session_dialog, "twitch": self._open_twitch_session_dialog}
        ConnectGuideDialog(
            self.app,
            self.theme_manager,
            on_connect=lambda pid: openers[pid](self.app.registry.get(pid)),
        )

    def _open_kick_session_dialog(self, provider: BasePlatformProvider) -> None:
        user = self.app.current_user
        if user is None:
            return
        validate_fn = getattr(provider, "validate_session_token", None)
        if not callable(validate_fn):
            self.app.toast.show(t("session.unavailable", platform="Kick"), kind="error")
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
            self.app.toast.show(t("session.removed", platform="Kick"), kind="info")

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
        self.app.toast.show(t("toast.fetching_follows", platform="Kick"), kind="info", duration_ms=2200)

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
                        t("session.verify_failed", error=err, platform="Kick"),
                        kind="warning",
                        duration_ms=4200,
                    )
                else:
                    self.app.toast.show(
                        t("session.synced", count=count, platform="Kick"),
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
            self.app.toast.show(t("session.unavailable", platform="Twitch"), kind="error")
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
            self.app.toast.show(t("session.removed", platform="Twitch"), kind="info")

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
        self.app.toast.show(t("toast.fetching_follows", platform="Twitch"), kind="info", duration_ms=2200)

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
                        t("session.verify_failed", error=err, platform="Twitch"),
                        kind="warning",
                        duration_ms=4200,
                    )
                else:
                    self.app.toast.show(
                        t("session.synced", count=count, platform="Twitch"),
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
        prev_sig = self._last_follows_sig
        if not force and sig == prev_sig:
            return
        self._last_follows_sig = sig
        counts_only = not force and prev_sig is not None and prev_sig[:-1] == sig[:-1]

        if not counts_only and hasattr(self, "guide_btn"):
            self.guide_btn.configure(
                text=self._t("guide.btn"),
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.text_primary,
            )
            refresh_hover_border(self.guide_btn, p)
        for pid, refs in self._follow_cards.items():
            total, live = counts.get(pid, (0, 0))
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
            if counts_only:
                continue

            wm_color = "#16A34A" if (pid == "kick" and p.is_light) else None
            refs["logo_lbl"].configure(image=get_platform_wordmark(pid, height=22, color=wm_color))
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

    def _build_themes_tab(self) -> Iterator[None]:
        """Temalar sekmesini kart kart kurar; her adım arayüzü bekletmeyecek kadar kısadır."""
        self.themes_pane = self._new_pane()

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
            yield

    # ======================================================================
    # SEKME 3: Bildirimler (Kick & Twitch Kanal Anahtarları)
    # ======================================================================

    def _build_notifications_tab(self) -> None:
        self.notifications_pane = self._new_pane()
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
        keys = self._notif_keys.get(platform) or []
        if not keys:
            return
        muted = self._get_muted_notif_set()
        target_enabled = any(key in muted for key in keys)
        if target_enabled:
            muted.difference_update(keys)
        else:
            muted.update(keys)
        for r in self._notif_rows.get(platform) or ():
            sw: AnimatedToggleSwitch = r["switch"]
            sw.set(target_enabled, animate=True, notify=False)
        self._save_muted_notif_set(muted)
        self._update_notif_column_header(platform)

    def _update_notif_column_header(self, platform: str) -> None:
        refs = self._notif_col_refs.get(platform)
        if not refs:
            return
        keys = self._notif_keys.get(platform) or []
        total = len(keys)
        muted = self._get_muted_notif_set()
        enabled_cnt = sum(1 for key in keys if key not in muted)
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
        row: _NotifRow,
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
                row.set_avatar(cached)
                return

            placeholder = self._media.render_circular_avatar(
                None,
                30,
                initials=initials,
                bg_color=av_bg,
                fg_color=p.text_primary,
            )
            row.set_avatar(placeholder)
            if url:
                def _on_done(pil_img: Any, cache_key: tuple[Any, ...]) -> None:
                    if pil_img is None:
                        return

                    def _apply() -> None:
                        if gen != self._notif_render_gen or not row.winfo_exists():
                            return
                        img = wrap_ctk(cache_key, pil_img, (30, 30))
                        if img is not None:
                            row.set_avatar(img)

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
        row.set_avatar(av_img)
        if not av_final and url:
            def _on_av_ready(
                pil_im: Any,
                g: int = gen,
                target: _NotifRow = row,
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
                        target.set_avatar(img)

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
                item["row"].set_fonts(name_px=name_px, sub_px=sub_px, live_px=badge_px)

    def _rebuild_notifications_lists(
        self,
        channels: Sequence[ChannelInfo] | None = None,
        *,
        force: bool = False,
    ) -> None:
        """Bildirim satırlarını kanal listesiyle eşitler; yalnızca eklenen, çıkan veya değişen satırlara dokunur."""
        if not self._notifs_built or self.notifications_pane is None or not self.winfo_exists():
            return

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
            self._schedule_notif_viewport_sync()
            return

        metrics = self._notif_row_metrics()
        if metrics != self._notif_metrics:
            self._notif_metrics = metrics
            for items in self._notif_rows.values():
                for item in items:
                    item["row"].destroy()
                items.clear()
        prev_sig = self._last_notif_sig
        restyle = force or prev_sig is None or prev_sig[:2] != sig[:2]
        self._last_notif_sig = sig
        if restyle:
            self._notif_render_gen += 1
        gen = self._notif_render_gen

        for plat in ("kick", "twitch"):
            refs = self._notif_col_refs.get(plat)
            if not refs:
                continue
            plat_chs = grouped[plat]
            self._notif_channels[plat] = plat_chs
            self._notif_keys[plat] = [c.key.lower() for c in plat_chs]
            wanted = set(self._notif_keys[plat])

            existing: dict[str, dict[str, Any]] = {}
            for item in self._notif_rows.get(plat, ()):
                if item["channel_key"] in wanted and item["row"].winfo_exists():
                    existing[item["channel_key"]] = item
                else:
                    item["row"].destroy()

            kept: list[dict[str, Any]] = []
            for idx, ch in enumerate(plat_chs):
                item = existing.get(ch.key.lower())
                if item is None:
                    continue
                self._update_notif_row(item, idx, ch, p, gen, restyle=restyle)
                item["switch"].set(item["channel_key"] not in muted, animate=False, notify=False)
                kept.append(item)
            self._notif_rows[plat] = kept
            self._sync_notif_empty_label(plat, refs, is_empty=not plat_chs, palette=p)
            self._update_notif_column_header(plat)

        self._sync_notif_viewport()

    def _notif_row_metrics(self) -> tuple[int, int]:
        """Satır yüksekliğini ve iki satır başı arasındaki uzaklığı ekran pikseli olarak döner."""
        scale = max(1.0, float(get_widget_scaling_factor(self)))
        row_h = int(round(48 * scale))
        return row_h, row_h + int(round(5 * scale))

    def _notif_visible_range(self, plat: str) -> tuple[int, int]:
        """Kaydırma konumuna göre ekranda bulunması gereken satır aralığını döner."""
        total = len(self._notif_channels[plat])
        stride = self._notif_row_metrics()[1]
        canvas = self.scroll._parent_canvas
        list_frame = self._notif_col_refs[plat]["list_frame"]
        top = 0.0
        if list_frame.winfo_viewable():
            top = canvas.canvasy(0) - (list_frame.winfo_rooty() - self.scroll.winfo_rooty())
        bottom = max(top, 0.0) + max(600, canvas.winfo_height())
        first = min(total, max(0, int(top // stride) - _NOTIF_ROW_MARGIN))
        return first, min(total, int(bottom // stride) + 1 + _NOTIF_ROW_MARGIN)

    def _schedule_notif_viewport_sync(self) -> None:
        if self._notif_chunk_after_id is None:
            self._notif_chunk_after_id = self.after(1, self._sync_notif_viewport)

    def _sync_notif_viewport(self) -> None:
        """Yalnızca görünen satırları kurar, uzakta kalanları siler; uzun listeler sekmeyi bekletmez."""
        self._cancel_notif_chunk_job()
        if not self._notifs_built or not self.winfo_exists():
            return
        pending: list[tuple[int, str, int]] = []
        for plat, items in self._notif_rows.items():
            first, last = self._notif_visible_range(plat)
            kept: list[dict[str, Any]] = []
            for item in items:
                if first - _NOTIF_ROW_MARGIN <= item["index"] < last + _NOTIF_ROW_MARGIN:
                    kept.append(item)
                else:
                    item["row"].destroy()
            self._notif_rows[plat] = kept
            present = {item["index"] for item in kept}
            pending.extend((idx - first, plat, idx) for idx in range(first, last) if idx not in present)
        if not pending:
            return

        # Kick ve Twitch sırayla ilerler; bir sütun diğerinin bitmesini beklemez.
        pending.sort()
        deadline = time.perf_counter() + 0.024
        p = self.theme_manager.current
        muted = self._get_muted_notif_set()
        for done, (_order, plat, idx) in enumerate(pending, start=1):
            ch = self._notif_channels[plat][idx]
            item = self._create_notif_row(
                plat, idx, ch, p, self._notif_render_gen, is_on=ch.key.lower() not in muted
            )
            self._notif_rows[plat].append(item)
            if done < len(pending) and time.perf_counter() >= deadline:
                self._schedule_notif_viewport_sync()
                return

    def _sync_notif_empty_label(
        self,
        plat: str,
        refs: dict[str, Any],
        *,
        is_empty: bool,
        palette: ThemePalette,
    ) -> None:
        empty_lbl = refs.get("empty_lbl")
        scale = max(1.0, float(get_widget_scaling_factor(self)))
        rows_h = len(self._notif_channels[plat]) * self._notif_row_metrics()[1] / scale
        refs["list_frame"].configure(height=76 if is_empty else max(1, int(round(rows_h))))
        if not is_empty:
            if empty_lbl is not None:
                empty_lbl.destroy()
                refs["empty_lbl"] = None
            return
        text = self._t("settings.notifs.empty", platform="Kick" if plat == "kick" else "Twitch")
        if empty_lbl is None:
            empty_lbl = tk.Label(refs["list_frame"], anchor="center")
            empty_lbl.place(relx=0.5, rely=0.5, anchor="center")
            refs["empty_lbl"] = empty_lbl
        empty_lbl.configure(
            text=text,
            bg=palette.card,
            fg=palette.text_muted,
            font=(FONT_FAMILY, scaled_tk_font_px(self, 13, min_px=11)),
        )

    def _notif_sub_text(self, ch: ChannelInfo) -> str:
        return ellipsize(ch.category, 26) if (ch.is_live and ch.category) else f"@{ch.channel_slug}"

    def _update_notif_row(
        self,
        item: dict[str, Any],
        idx: int,
        ch: ChannelInfo,
        p: ThemePalette,
        gen: int,
        *,
        restyle: bool,
    ) -> None:
        """Var olan satırda yalnızca değişen alanları yazar."""
        if item["index"] != idx:
            item["row"].place_configure(y=idx * self._notif_row_metrics()[1])
            item["index"] = idx
        old: ChannelInfo = item["channel"]
        item["channel"] = ch
        self._fill_notif_row(item["row"], ch)
        if restyle or (old.avatar_url or "") != (ch.avatar_url or ""):
            row_bg = p.surface_alt if p.id == "oled_black" else p.surface
            self._load_notif_row_avatar(item["row"], ch, p, gen, bg_color=row_bg)

    def _fill_notif_row(self, row: _NotifRow, ch: ChannelInfo) -> None:
        row.set_content(
            name=ellipsize(ch.display_name or ch.channel_slug, 22),
            sub=self._notif_sub_text(ch),
            is_live=ch.is_live,
            live_text=self._t("settings.notifs.live_badge"),
        )

    def _create_notif_row(
        self,
        plat: str,
        idx: int,
        ch: ChannelInfo,
        p: ThemePalette,
        gen: int,
        *,
        is_on: bool,
    ) -> dict[str, Any]:
        row_bg = p.surface_alt if p.id == "oled_black" else p.surface
        ch_key = ch.key.lower()
        row_h, stride = self._notif_row_metrics()
        scale = max(1.0, float(get_widget_scaling_factor(self)))
        row = _NotifRow(self._notif_col_refs[plat]["list_frame"], scale=scale, bg=row_bg)
        row.set_colors(
            bg=row_bg,
            name=p.text_primary,
            sub=p.text_secondary,
            live=self._notif_platform_accent(plat, p),
        )
        row.set_fonts(
            name_px=scaled_tk_font_px(self, 13, min_px=11),
            sub_px=scaled_tk_font_px(self, 11, min_px=10),
            live_px=scaled_tk_font_px(self, 10, min_px=9),
        )
        self._fill_notif_row(row, ch)
        self._load_notif_row_avatar(row, ch, p, gen, bg_color=row_bg)

        sw = AnimatedToggleSwitch(
            row,
            value=is_on,
            width=44,
            height=24,
            **self._notif_switch_colors(plat, p, row_bg),
            command=lambda val, k=ch_key, pl=plat: self._on_channel_notif_toggled(k, pl, val),
        )
        sw.place(relx=1.0, x=-int(round(12 * scale)), rely=0.5, anchor="e")
        row.place(x=0, y=idx * stride, relwidth=1.0, height=row_h)
        return {
            "channel_key": ch_key,
            "channel": ch,
            "index": idx,
            "row": row,
            "switch": sw,
        }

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
        if not self._is_section_built("monitor"):
            extra = self.app.current_prefs.extra if self.app.current_prefs is not None else {}
            res = str(extra.get("monitor_resolution") or "").strip().lower()
            pan = str(extra.get("monitor_panel") or "").strip().lower()
            return (
                res if res in self._mon_res_to_lbl else "1080p",
                pan if pan in self._mon_panel_to_lbl else "ips_va",
            )
        res = self._mon_lbl_to_res.get(self.mon_res_menu.get(), "1080p")
        pan = self._mon_lbl_to_panel.get(self.mon_panel_menu.get(), "ips_va")
        return res, pan

    def _rebuild_upscale_profile_cards(self) -> None:
        if not hasattr(self, "upscale_list_frame") or not self.upscale_list_frame.winfo_exists():
            return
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
        sig = (p.id, lang_code, res, pan)
        if sig == self._upscale_sig:
            self._refresh_upscale_card_selection_styles()
            return
        self._upscale_sig = sig
        for ib in self._upscale_info_buttons:
            if ib in self._info_buttons:
                self._info_buttons.remove(ib)
        self._upscale_info_buttons.clear()
        for child in self.upscale_list_frame.winfo_children():
            child.destroy()
        self._upscale_cards.clear()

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
            if opt.shaders:
                tier_text = f"{tier_text} · {opt.gpu_requirement.split(' / ')[0]}+"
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
            if refs["dot"].cget("text") == ("●" if is_sel else "○"):
                continue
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
            if self._is_section_built("player"):
                if prefs.scaler in SCALERS:
                    self.scaler_menu.set(prefs.scaler)
                self.quality_menu.configure(values=self._quality_display_values())
                if prefs.quality in QUALITY_PRESETS:
                    self.quality_menu.set(self._quality_to_display(prefs.quality))
                boost_val = prefs.boost if prefs.boost in BOOST_STEPS else 100
                if self.boost_seg.get() != f"{boost_val}%":
                    self.boost_seg.set(f"{boost_val}%")
                    self._style_boost_seg(self.theme_manager.current)

            if self._is_section_built("monitor"):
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
            self.auto_update_var.set(bool(prefs.extra.get("auto_update_check", True)))
        finally:
            self._loading_prefs = False

    def _persist_settings_from_controls(self) -> None:
        if self._loading_prefs:
            return
        prefs = self.app.current_prefs
        if prefs is None:
            return

        # Hiç açılmamış bölümün denetimleri yoktur; kayıtlı tercihleri olduğu gibi kalır
        if self._is_section_built("player"):
            prefs.scaler = self.scaler_menu.get()
            prefs.quality = self._quality_from_display(self.quality_menu.get())
            raw_boost = self.boost_seg.get().rstrip("%").strip()
            try:
                prefs.boost = int(raw_boost)
            except ValueError:
                prefs.boost = 100

        if self._is_section_built("monitor"):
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
        prefs.extra["auto_update_check"] = bool(self.auto_update_var.get())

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

    def _build_language_tab(self) -> Iterator[None]:
        """Dil sekmesini kart kart kurar."""
        self.language_pane = self._new_pane()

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
            if idx % 2:
                yield

    def _ensure_language_tab(self) -> None:
        if self._language_built:
            return
        self._finish_tab_job("language", self._build_language_tab)
        self._language_built = True
        self._stale_theme_tabs.discard("language")
        self._apply_language_tab_theme(self.theme_manager.current)
        self._relayout_new_tab()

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
        self._finish_tab_job("themes", self._build_themes_tab)
        self._themes_built = True
        self._stale_theme_tabs.discard("themes")
        self._apply_themes_tab_theme(self.theme_manager.current)
        self._relayout_new_tab()

    def _relayout_new_tab(self) -> None:
        if self._last_layout_mode == "compact":
            self._relayout_responsive_grids(compact=True, lw=0)

    def _ensure_notifications_tab(self) -> None:
        if self._notifs_built:
            return
        self._build_notifications_tab()
        self._notifs_built = True
        self._relayout_new_tab()
        self._apply_notifs_tab_theme(self.theme_manager.current)

    def select_tab(self, tab_name: str) -> None:
        transition = getattr(self.app, "transition", None)
        if transition is None or not self.winfo_viewable():
            self._select_tab_now(tab_name)
            return
        transition.fade(self.scroll, lambda: self._select_tab_now(tab_name), duration_ms=SUBTAB_FADE_MS)

    def _select_tab_now(self, tab_name: str) -> None:
        if tab_name in ("theme", "themes"):
            tab_name = "themes"
        elif tab_name in ("notif", "notifs", "notifications", "bildirimler"):
            tab_name = "notifications"
        elif tab_name in ("lang", "language", "languages", "dil"):
            tab_name = "language"
        else:
            tab_name = "general"
        if tab_name != self._active_tab:
            self.scroll._parent_canvas.yview_moveto(0.0)
        self._active_tab = tab_name
        self._sync_tab_theme(tab_name)

        if tab_name == "general":
            self._refresh_follow_cards()
            self._load_preferences_into_controls()
            legacy_found = os.path.isfile(LEGACY_KANALLAR_PATH)
            if legacy_found:
                self.import_legacy_btn.configure(state="normal")
                self.legacy_card.grid(row=4, column=0, sticky="ew")
            else:
                self.legacy_card.grid_forget()
        elif tab_name == "themes":
            self._ensure_themes_tab()
        elif tab_name == "language":
            self._ensure_language_tab()
        else:
            self._ensure_notifications_tab()
            self._rebuild_notifications_lists()

        self._show_pane(self._active_pane())
        self._style_subtabs(self.theme_manager.current)
        self.after(20, self.on_dpi_or_resize_changed)

    def refresh_content(self, channels: Sequence[ChannelInfo] | None = None) -> None:
        self._load_preferences_into_controls()
        self.on_channels_updated(channels)

    def on_channels_updated(self, channels: Sequence[ChannelInfo] | None = None) -> None:
        """Kanal listesi veya canlılık değiştiğinde yalnızca sayaçları ve bildirim satırlarını günceller."""
        self._refresh_follow_cards(channels)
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

        self.follows_card.title_lbl.configure(text=self._t("settings.follows.title"))
        self.player_cfg_card.title_lbl.configure(text=self._t("settings.player.title"))
        self.monitor_card.title_lbl.configure(text=self._t("settings.monitor.title"))
        self.prefs_card.title_lbl.configure(text=self._t("settings.prefs.title"))
        if self._is_section_built("player"):
            self.lbl_quality.configure(text=self._t("settings.player.quality"))
            self.lbl_scaler.configure(text=self._t("settings.player.scaler"))
            self.lbl_boost.configure(text=self._t("settings.player.boost"))
        if self._is_section_built("monitor"):
            self.lbl_mon_res.configure(text=self._t("settings.monitor.res"))
            self.lbl_mon_panel.configure(text=self._t("settings.monitor.panel"))
            self.lbl_upscale_hdr.configure(text=self._t("settings.monitor.upscale_hdr"))
        self.legacy_title_lbl.configure(text=self._t("settings.legacy.title"))
        self.import_legacy_btn.configure(text=self._t("settings.legacy.btn"))

        for row_ref in self._pref_rows:
            lbl_key = row_ref.get("lbl_key")
            if lbl_key:
                row_ref["lbl"].configure(text=self._t(lbl_key))
        self._refresh_update_row()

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
                item["row"].set_colors(
                    bg=row_bg, name=palette.text_primary, sub=palette.text_secondary, live=accent_c
                )
                item["switch"].apply_colors(**sw_colors)
        self._configure_notif_fonts(palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(fg_color=palette.bg)
        self.scroll.configure(
            fg_color=palette.bg,
            scrollbar_button_color=palette.border,
            scrollbar_button_hover_color=palette.text_muted,
        )

        self.tab_holder.configure(bg=palette.bg)
        self.page_title_lbl.configure(text_color=palette.text_primary)
        self.subtab_bar.configure(fg_color=palette.surface, border_color=palette.border)
        self._style_subtabs(palette)

        # Yalnızca görünen sekme hemen boyanır; diğerleri açıldıkları anda güncellenir.
        self._stale_theme_tabs = {"general", "themes", "notifications", "language"}
        self._sync_tab_theme(self._active_tab)

        for info_btn in list(self._info_buttons):
            if info_btn.winfo_exists():
                info_btn.apply_theme(palette)

    def _sync_tab_theme(self, tab_name: str) -> None:
        """Sekme gizliyken tema değiştiyse güncel paleti uygular."""
        if tab_name not in self._stale_theme_tabs:
            return
        self._stale_theme_tabs.discard(tab_name)
        palette = self.theme_manager.current
        pane = getattr(self, f"{tab_name}_pane")
        if pane is not None:
            pane.configure(fg_color=palette.bg)
        if tab_name == "themes":
            self._apply_themes_tab_theme(palette)
        elif tab_name == "notifications":
            self._apply_notifs_tab_theme(palette)
        elif tab_name == "language":
            self._apply_language_tab_theme(palette)
        else:
            self._apply_general_tab_theme(palette)

    def _apply_general_tab_theme(self, palette: ThemePalette) -> None:
        for section in self._sections.values():
            section.apply_theme(palette)
        self.legacy_card.configure(fg_color=palette.card, border_color=palette.border)
        self.legacy_title_lbl.configure(text_color=palette.text_primary)

        self._refresh_follow_cards(force=True)
        if self._is_section_built("player"):
            self._apply_player_section_theme(palette)
        if self._is_section_built("monitor"):
            for lbl in (self.lbl_mon_res, self.lbl_mon_panel, self.lbl_upscale_hdr):
                lbl.configure(text_color=palette.text_primary)
            for menu in (self.mon_res_menu, self.mon_panel_menu):
                self._style_option_menu(menu, palette)
            self._rebuild_upscale_profile_cards()

        for row_ref in self._pref_rows:
            row_ref["lbl"].configure(text_color=palette.text_primary)
            row_ref["sw"].apply_colors(**self._pref_switch_colors(palette))
        for div in self._pref_dividers:
            div.configure(fg_color=palette.border)
        self._refresh_update_row()

        self.import_legacy_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
            text_color_disabled=palette.text_muted,
        )
        refresh_hover_border(self.import_legacy_btn, palette)

    @staticmethod
    def _style_option_menu(menu: ctk.CTkOptionMenu, palette: ThemePalette) -> None:
        menu.configure(
            fg_color=palette.surface_alt,
            button_color=palette.border,
            button_hover_color=palette.card_hover,
            dropdown_fg_color=palette.card,
            dropdown_hover_color=palette.card_hover,
            dropdown_text_color=palette.text_primary,
            text_color=palette.text_primary,
        )

    def _apply_player_section_theme(self, palette: ThemePalette) -> None:
        for lbl in (self.lbl_scaler, self.lbl_quality, self.lbl_boost):
            lbl.configure(text_color=palette.text_primary)
        for menu in (self.scaler_menu, self.quality_menu):
            self._style_option_menu(menu, palette)
        self.boost_seg.configure(
            fg_color=palette.surface,
            selected_color=palette.accent,
            selected_hover_color=palette.accent_hover,
            unselected_color=palette.surface,
            unselected_hover_color=palette.card_hover,
        )
        self._style_boost_seg(palette)
