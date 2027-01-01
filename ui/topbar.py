"""ZenLive üst gezinme çubuğu: çerçevesiz marka logosu, sabit boyutlu parlamalı navigasyon ve Ayarlar ikonu."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import (
    get_gear_icon,
    get_home_icon,
    get_platform_logo,
    get_zenlive_logo_image,
)
from core.i18n import t
from core.models import ChannelInfo, User
from themes.theme_manager import ThemePalette
from ui.widgets import (
    BTN_RADIUS,
    FONT_FAMILY,
    attach_tooltip,
    bind_clickable_tree,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["TopBar"]


@dataclass
class _NavItem:
    key: str
    label: str
    icon_size: int
    btn: ctk.CTkButton


class TopBar(ctk.CTkFrame):
    """Üst gezinme çubuğu: solda ZenLive logosu, ortada çerçevesiz navigasyon ikonları, sağda Ayarlar ikonu."""

    _NAV_BTN_SIZE = 42
    _NAV_ICON_PAD = 6
    _SETTINGS_ICON_SIZE = 21
    _SETTINGS_ICON_PAD = 6
    _PASSIVE_ICON_ALPHA = 0.58

    def __init__(self, master: Any, app: "ZenLiveApp") -> None:
        super().__init__(master, height=64, corner_radius=0, border_width=0)
        self.app = app
        self.theme_manager = app.theme_manager

        self._active_view: str = ""
        self._active_platform: str | None = None
        self._live_counts: dict[str, int] = {}
        self._user: User | None = None
        self._brand_hovered: bool = False
        self._settings_hovered: bool = False
        self._settings_hover_p: float = 0.0
        self._settings_anim_id: str | None = None

        self._nav_items: dict[str, _NavItem] = {}
        self._nav_anim_after_ids: dict[str, str] = {}
        self._nav_progress: dict[str, float] = {}
        self._nav_hovered: dict[str, bool] = {}
        self._nav_last_sig: dict[str, Any] = {}
        self._last_nav_tones: dict[str, tuple[str, float]] = {}
        self._last_settings_pill_sig: Any = None
        self._last_settings_tone: tuple[str, float] = ("", self._PASSIVE_ICON_ALPHA)
        self._last_theme_sig: Any = None

        self.grid_propagate(False)
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_columnconfigure(2, weight=0)
        self.grid_rowconfigure(0, weight=1)

        # Sol: Çerçevesiz, kutusuz ZenLive elmas logosu + başlık
        self.brand_box = ctk.CTkFrame(
            self,
            fg_color="transparent",
            corner_radius=12,
            border_width=0,
            height=46,
        )
        self.brand_box.grid(row=0, column=0, padx=(16, 12), pady=9, sticky="w")

        self.logo_lbl = ctk.CTkLabel(self.brand_box, text="", fg_color="transparent")
        self.logo_lbl.pack(side="left", padx=(8, 7), pady=4)

        self.brand_lbl = ctk.CTkLabel(
            self.brand_box,
            text="ZenLive",
            fg_color="transparent",
            font=ctk.CTkFont(family=FONT_FAMILY, size=19, weight="bold"),
        )
        self.brand_lbl.pack(side="left", padx=(0, 12), pady=6)

        bind_clickable_tree(
            self.brand_box,
            on_click=self.app.show_home,
            on_enter=self._on_brand_enter,
            on_leave=self._on_brand_leave,
        )

        # Orta: Sabit boyutlu, çerçevesiz ve arka plan kutusuz navigasyon ikonları (Home görünümünde gizlenir)
        self.center_bar = ctk.CTkFrame(self, fg_color="transparent")

        self.nav_stage = ctk.CTkFrame(
            self.center_bar,
            height=self._NAV_BTN_SIZE,
            fg_color="transparent",
            corner_radius=0,
            border_width=0,
        )
        self.nav_stage.pack()

        self.home_btn: ctk.CTkButton | None = None
        self._pills: dict[str, ctk.CTkButton] = {}
        self.rebuild_platform_pills()

        # Sağ: Sabit boyutlu, çerçevesiz, hover'da yalnızca parlayan Ayarlar çark ikonu düğmesi
        self.right_bar = ctk.CTkFrame(self, fg_color="transparent")
        self.right_bar.grid(row=0, column=2, padx=(12, 16), pady=10, sticky="e")

        # Yeni sürüm bulununca Ayarlar ikonunun solunda görünür
        self.update_btn = ctk.CTkButton(
            self.right_bar,
            text="",
            width=88,
            height=32,
            corner_radius=BTN_RADIUS,
            border_width=0,
            cursor="hand2",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._on_update_click,
        )

        self.settings_btn = ctk.CTkButton(
            self.right_bar,
            text="",
            width=self._NAV_BTN_SIZE,
            height=self._NAV_BTN_SIZE,
            corner_radius=12,
            border_width=0,
            fg_color="transparent",
            hover=False,
            cursor="hand2",
            command=lambda: self.app.show_settings(),
        )
        self.settings_btn.pack(side="left")
        self.profile_btn = self.settings_btn
        attach_tooltip(self.settings_btn, lambda: t("topbar.settings"), self.theme_manager)
        self.settings_btn.bind("<Enter>", lambda _e: self._on_settings_hover(True), add="+")
        self.settings_btn.bind("<Leave>", lambda _e: self._on_settings_hover(False), add="+")

        # Alt 1px ayırıcı çizgi (Home görünümünde arka planla birleşir)
        self.bottom_border = ctk.CTkFrame(self, height=1, corner_radius=0)
        self.bottom_border.grid(row=1, column=0, columnspan=3, sticky="ew")

        updates = getattr(app, "updates", None)
        languages = getattr(app, "language_manager", None)
        self._update_unsubs = [
            source.subscribe(self._refresh_update_btn) for source in (updates, languages) if source is not None
        ]
        self._unsub = self.theme_manager.subscribe(self.apply_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")
        if hasattr(self, "bottom_border"):
            self.apply_theme(self.theme_manager.current)

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self or event.widget is getattr(self, "_canvas", None):
            self._cancel_all_nav_anims()
            if self._settings_anim_id:
                try:
                    self.after_cancel(self._settings_anim_id)
                except Exception:
                    pass
                self._settings_anim_id = None
            if self._unsub:
                self._unsub()
                self._unsub = None
            for unsub in self._update_unsubs:
                unsub()
            self._update_unsubs.clear()

    def _on_update_click(self) -> None:
        self.app.updates.open_dialog()

    def _refresh_update_btn(self, _code: str = "") -> None:
        updates = getattr(self.app, "updates", None)
        if updates is not None and updates.has_update:
            self.update_btn.configure(text=t("topbar.update"))
            if not self.update_btn.winfo_manager():
                self.update_btn.pack(side="left", padx=(0, 10), before=self.settings_btn)
        elif self.update_btn.winfo_manager():
            self.update_btn.pack_forget()

    def _on_home_click(self) -> None:
        self.app.show_home()

    def _on_pill_click(self, pid: str) -> None:
        self.app.open_platform(pid)

    def _on_nav_click(self, key: str) -> None:
        if key == "home":
            self._on_home_click()
        else:
            self._on_pill_click(key)

    def _is_nav_active(self, key: str) -> bool:
        if key == "home":
            return self._active_view == "home"
        return self._active_view == "player" and self._active_platform == key

    def _cancel_nav_anim(self, key: str) -> None:
        old_aid = self._nav_anim_after_ids.pop(key, None)
        if old_aid:
            try:
                self.after_cancel(old_aid)
            except Exception:
                pass

    def _cancel_all_nav_anims(self) -> None:
        for aid in list(self._nav_anim_after_ids.values()):
            try:
                self.after_cancel(aid)
            except Exception:
                pass
        self._nav_anim_after_ids.clear()

    def _is_pointer_inside_widget(self, widget: tk.Misc) -> bool:
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return False
            mx, my = widget.winfo_pointerxy()
            rx = widget.winfo_rootx()
            ry = widget.winfo_rooty()
            rw = widget.winfo_width()
            rh = widget.winfo_height()
            return rx <= mx < (rx + rw) and ry <= my < (ry + rh)
        except Exception:
            return False

    def _glow_color(self, palette: ThemePalette) -> str:
        return palette.accent if not palette.is_light else palette.border_focus

    def _icon_tone(
        self,
        palette: ThemePalette,
        *,
        active: bool,
        prog: float,
    ) -> tuple[str, float]:
        """Pasif ve aktif/hover ikonlar için birebir eşleşen renk ve opaklık döner."""
        eff = max(float(prog), 0.45 if active else 0.0)
        lit = eff > 0.05 or active
        color = palette.text_primary if lit else palette.text_secondary
        t = min(1.0, eff / 0.45) if eff > 0.0 else 0.0
        alpha = round(self._PASSIVE_ICON_ALPHA + (1.0 - self._PASSIVE_ICON_ALPHA) * t, 2)
        return color, alpha

    def _refresh_nav_item_visual(self, key: str, palette: ThemePalette) -> None:
        item = self._nav_items.get(key)
        if item is None or not item.btn.winfo_exists():
            return
        is_active = self._is_nav_active(key)
        prog = max(self._nav_progress.get(key, 0.0), 0.45 if is_active else 0.0)
        sig = (palette.id, is_active, round(prog, 2))
        if sig == self._nav_last_sig.get(key):
            return
        self._nav_last_sig[key] = sig

        icon_color, icon_alpha = self._icon_tone(palette, active=is_active, prog=prog)
        self._last_nav_tones[key] = (icon_color, icon_alpha)
        glow_col = self._glow_color(palette)
        icon_img = (
            get_home_icon(
                color=icon_color,
                size=item.icon_size,
                glow_color=glow_col,
                glow_alpha=prog,
                pad=self._NAV_ICON_PAD,
                alpha=icon_alpha,
            )
            if key == "home"
            else get_platform_logo(
                key,
                size=item.icon_size,
                color=icon_color,
                glow_color=glow_col,
                glow_alpha=prog,
                pad=self._NAV_ICON_PAD,
                alpha=icon_alpha,
            )
        )
        item.btn.configure(
            image=icon_img,
            fg_color="transparent",
            border_width=0,
        )

    def _animate_nav_hover(self, key: str, target: float) -> None:
        self._cancel_nav_anim(key)
        if not self.winfo_exists():
            return
        item = self._nav_items.get(key)
        if item is None or not item.btn.winfo_exists():
            return

        start_p = self._nav_progress.get(key, 0.0)
        delta = target - start_p
        if abs(delta) < 0.02:
            self._nav_progress[key] = target
            self._refresh_nav_item_visual(key, self.theme_manager.current)
            return

        steps = 6
        step_ms = 18

        def _tick(step: int) -> None:
            self._nav_anim_after_ids.pop(key, None)
            if not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 2
            self._nav_progress[key] = target if step >= steps else (start_p + delta * eased)
            self._refresh_nav_item_visual(key, self.theme_manager.current)
            if step < steps:
                self._nav_anim_after_ids[key] = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def _on_nav_hover(self, key: str, hovered: bool) -> None:
        item = self._nav_items.get(key)
        if item is None or not item.btn.winfo_exists():
            return
        if not hovered and self._is_pointer_inside_widget(item.btn):
            return
        self._nav_hovered[key] = bool(hovered)
        target = 1.0 if hovered else (0.45 if self._is_nav_active(key) else 0.0)
        self._animate_nav_hover(key, target)

    def _on_brand_enter(self) -> None:
        self._brand_hovered = True
        self._last_theme_sig = None
        self.apply_theme(self.theme_manager.current)

    def _on_brand_leave(self) -> None:
        self._brand_hovered = False
        self._last_theme_sig = None
        self.apply_theme(self.theme_manager.current)

    def rebuild_platform_pills(self) -> None:
        """Ana Sayfa, Kick ve Twitch navigasyon ikonlarını çerçevesiz ve kutusuz olarak kurar."""
        self._cancel_all_nav_anims()
        for item in self._nav_items.values():
            if item.btn.winfo_exists():
                item.btn.destroy()
        self._nav_items.clear()
        self._nav_progress.clear()
        self._nav_hovered.clear()
        self._nav_last_sig.clear()
        self._pills.clear()
        self._last_theme_sig = None
        self.home_btn = None

        providers = list(self.app.registry.all())
        order_map = {"kick": 0, "twitch": 1}
        providers.sort(key=lambda p: order_map.get(p.platform_meta.id, 99))

        raw_entries: list[tuple[str, Any, int]] = [("home", lambda: t("topbar.home"), 21)]
        for provider in providers:
            meta = provider.platform_meta
            raw_entries.append((meta.id, meta.display_name, 20))

        palette = self.theme_manager.current
        for key, label, icon_size in raw_entries:
            btn = ctk.CTkButton(
                self.nav_stage,
                text="",
                width=self._NAV_BTN_SIZE,
                height=self._NAV_BTN_SIZE,
                corner_radius=12,
                border_width=0,
                fg_color="transparent",
                hover=False,
                cursor="hand2",
                command=lambda k=key: self._on_nav_click(k),
            )
            btn.pack(side="left", padx=6)
            attach_tooltip(btn, label, self.theme_manager)
            btn.bind("<Enter>", lambda _e, k=key: self._on_nav_hover(k, True), add="+")
            btn.bind("<Leave>", lambda _e, k=key: self._on_nav_hover(k, False), add="+")

            item = _NavItem(key=key, label=label, icon_size=icon_size, btn=btn)
            self._nav_items[key] = item
            self._nav_progress[key] = 0.45 if self._is_nav_active(key) else 0.0
            self._nav_hovered[key] = False

            if key == "home":
                self.home_btn = btn
            else:
                self._pills[key] = btn

            self._refresh_nav_item_visual(key, palette)

        if hasattr(self, "bottom_border"):
            self.apply_theme(palette)

    def update_user(self, user: User | None) -> None:
        self._user = user
        self._refresh_settings_btn(self.theme_manager.current)

    def _on_settings_hover(self, hovered: bool) -> None:
        if not hovered and self._is_pointer_inside_widget(self.settings_btn):
            return
        self._settings_hovered = bool(hovered)
        target = 1.0 if self._settings_hovered else (0.45 if self._active_view == "settings" else 0.0)
        self._animate_settings_hover(target)

    def _animate_settings_hover(self, target: float) -> None:
        if self._settings_anim_id:
            try:
                self.after_cancel(self._settings_anim_id)
            except Exception:
                pass
            self._settings_anim_id = None
        if not self.winfo_exists():
            return
        start_p = self._settings_hover_p
        delta = target - start_p
        if abs(delta) < 0.02:
            self._settings_hover_p = target
            self._refresh_settings_btn(self.theme_manager.current)
            return
        steps = 6
        step_ms = 18

        def _tick(step: int) -> None:
            self._settings_anim_id = None
            if not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 2
            self._settings_hover_p = target if step >= steps else (start_p + delta * eased)
            self._refresh_settings_btn(self.theme_manager.current)
            if step < steps:
                self._settings_anim_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def update_channels(self, channels: Sequence[ChannelInfo]) -> None:
        counts: dict[str, int] = {pid: 0 for pid in self._pills}
        for ch in channels:
            if ch.is_live:
                counts[ch.platform] = counts.get(ch.platform, 0) + 1
        self._live_counts = counts

    def set_navigation_state(self, view_name: str, platform_id: str | None = None) -> None:
        norm_plat = platform_id.lower() if platform_id else None
        if view_name == self._active_view and norm_plat == self._active_platform:
            return
        self._active_view = view_name
        self._active_platform = norm_plat
        self._cancel_all_nav_anims()
        for key in list(self._nav_items.keys()):
            self._nav_hovered[key] = False
            self._nav_progress[key] = 0.45 if self._is_nav_active(key) else 0.0
        if not self._settings_hovered:
            self._settings_hover_p = 0.45 if self._active_view == "settings" else 0.0
        if view_name == "home":
            self.center_bar.grid_remove()
        else:
            self.center_bar.grid(row=0, column=1, pady=10)
        if hasattr(self, "bottom_border"):
            self.apply_theme(self.theme_manager.current)

    def animate_refresh(self) -> None:
        """Oyuncu yan panelindeki yenileme ikonunun dönme animasyonunu tetikler."""
        pv = getattr(self.app, "_player_view", None)
        if pv is not None:
            try:
                pv.start_refresh_spin(continuous=True)
            except Exception:
                pass

    def _refresh_settings_btn(self, palette: ThemePalette) -> None:
        is_settings = self._active_view == "settings"
        prog = max(self._settings_hover_p, 0.45 if is_settings else 0.0)
        sig = (palette.id, is_settings, self._settings_hovered, round(prog, 2))
        if sig == self._last_settings_pill_sig:
            return
        self._last_settings_pill_sig = sig

        icon_color, icon_alpha = self._icon_tone(palette, active=is_settings, prog=prog)
        self._last_settings_tone = (icon_color, icon_alpha)
        glow_col = self._glow_color(palette)
        self.settings_btn.configure(
            text="",
            image=get_gear_icon(
                color=icon_color,
                size=self._SETTINGS_ICON_SIZE,
                glow_color=glow_col,
                glow_alpha=prog,
                pad=self._SETTINGS_ICON_PAD,
                alpha=icon_alpha,
            ),
            fg_color="transparent",
            border_width=0,
        )

    def apply_theme(self, palette: ThemePalette) -> None:
        theme_sig = (palette.id, self._active_view, self._active_platform, self._brand_hovered)
        if theme_sig == self._last_theme_sig:
            self._refresh_settings_btn(palette)
            return
        self._last_theme_sig = theme_sig

        self.configure(fg_color=palette.topbar)
        border_col = palette.bg if self._active_view == "home" else palette.divider
        self.bottom_border.configure(fg_color=border_col)

        diamond_color = palette.text_primary if palette.is_light else "#FFFFFF"
        glow_col = self._glow_color(palette)
        self.logo_lbl.configure(
            image=get_zenlive_logo_image(
                size=28,
                color=diamond_color,
                glow_color=glow_col,
                glow_alpha=1.0 if self._brand_hovered else 0.0,
                pad=5,
            )
        )
        self.brand_lbl.configure(text_color=palette.text_primary)
        self.update_btn.configure(
            fg_color=palette.accent, hover_color=palette.accent_hover, text_color=palette.accent_fg
        )
        self.brand_box.configure(fg_color="transparent", border_width=0)

        for key in self._nav_items:
            self._nav_last_sig.pop(key, None)
            self._refresh_nav_item_visual(key, palette)

        self._last_settings_pill_sig = None
        self._refresh_settings_btn(palette)
