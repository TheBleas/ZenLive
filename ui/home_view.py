"""ZenLive Ana Sayfa: sade, ortalanmış ve tam responsive Kick & Twitch platform seçim kartları."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import get_platform_wordmark
from core.display import get_window_scaling_factor
from core.i18n import t
from core.models import ChannelInfo, LinkedAccount, PlatformMeta
from themes.theme_manager import ThemeManager, ThemePalette
from ui.widgets import (
    FONT_FAMILY,
    apply_hover_border,
    bind_clickable_tree,
    refresh_hover_border,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["HomeView"]


class _PlatformHeroCard(ctk.CTkFrame):
    """Ortalanmış resmi logo, başlık ve yumuşak köşeli tema uyumlu CTA düğmeli platform kartı."""

    def __init__(
        self,
        master: Any,
        meta: PlatformMeta,
        theme_manager: ThemeManager,
        on_open_platform,
    ) -> None:
        super().__init__(
            master,
            width=360,
            height=320,
            corner_radius=18,
            border_width=1,
        )
        self.pack_propagate(False)
        self.meta = meta
        self.theme_manager = theme_manager
        self._on_open = on_open_platform
        self._hovered = False
        self._linked_account: LinkedAccount | None = None
        self._live_count: int = 0
        self._total_count: int = 0
        self._wordmark_h: int = 60

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=22)

        center_box = ctk.CTkFrame(body, fg_color="transparent")
        center_box.pack(fill="both", expand=True)

        self.logo_lbl = ctk.CTkLabel(
            center_box,
            text="",
            image=get_platform_wordmark(meta.id, height=self._wordmark_h),
        )
        self.logo_lbl.pack(expand=True, pady=(12, 8))

        self.meta_box = ctk.CTkFrame(center_box, fg_color="transparent")
        self.meta_box.pack(fill="x", pady=(0, 12))

        self.live_pill = ctk.CTkFrame(self.meta_box, corner_radius=12, border_width=1)
        self.live_pill.pack(pady=(0, 6))

        live_inner = ctk.CTkFrame(self.live_pill, fg_color="transparent")
        live_inner.pack(padx=12, pady=4)

        self.live_dot_lbl = ctk.CTkLabel(
            live_inner,
            text="●",
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
        )
        self.live_dot_lbl.pack(side="left", padx=(0, 6))

        self.live_lbl = ctk.CTkLabel(
            live_inner,
            text=t("home.no_live"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.live_lbl.pack(side="left")

        self.account_lbl = ctk.CTkLabel(
            self.meta_box,
            text=t("home.click_add"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.account_lbl.pack()

        self.open_btn = ctk.CTkButton(
            body,
            text=meta.display_name,
            height=44,
            corner_radius=14,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
            command=lambda: self._on_open(self.meta.id),
        )
        self.open_btn.pack(fill="x")
        apply_hover_border(self.open_btn, self.theme_manager)

        bind_clickable_tree(
            self,
            on_click=lambda: self._on_open(self.meta.id),
            on_enter=self._on_enter,
            on_leave=self._on_leave,
            exclude=(self.open_btn,),
        )

    def set_card_size(self, width: int, height: int) -> None:
        w = max(240, int(width))
        h = max(230, int(height))
        wm_h = 46 if w < 300 or h < 270 else 60
        try:
            self.configure(width=w, height=h)
        except Exception:
            pass
        if wm_h != self._wordmark_h:
            self._wordmark_h = wm_h
            if hasattr(self, "_palette"):
                self.apply_theme(self._palette)

    def _on_enter(self) -> None:
        self._hovered = True
        if hasattr(self, "_palette"):
            self.apply_theme(self._palette)

    def _on_leave(self) -> None:
        self._hovered = False
        if hasattr(self, "_palette"):
            self.apply_theme(self._palette)

    def update_data(
        self,
        linked_account: LinkedAccount | None,
        live_count: int,
        palette: ThemePalette,
        total_count: int = 0,
    ) -> None:
        self._linked_account = linked_account
        self._live_count = max(0, int(live_count or 0))
        self._total_count = max(0, int(total_count or 0))
        if self._live_count > 0:
            self.live_lbl.configure(text=t("home.live_count", count=self._live_count))
        else:
            self.live_lbl.configure(text=t("home.no_live"))

        if linked_account is not None:
            uname = linked_account.platform_username or linked_account.display_name
            self.account_lbl.configure(text=t("home.connected", user=uname))
        elif self._total_count > 0:
            self.account_lbl.configure(text=t("home.saved_channels", count=self._total_count))
        else:
            self.account_lbl.configure(text=t("home.click_add"))
        self.apply_theme(palette)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self.configure(
            fg_color=palette.card_hover if self._hovered else palette.card,
            border_color=palette.border_focus if self._hovered else palette.border,
        )
        wm_color = "#16A34A" if (self.meta.id == "kick" and palette.is_light) else None
        self.logo_lbl.configure(
            image=get_platform_wordmark(self.meta.id, height=self._wordmark_h, color=wm_color)
        )
        self.live_pill.configure(fg_color=palette.surface, border_color=palette.border)
        if self._live_count > 0:
            dot_col = "#16A34A" if (self.meta.id == "kick" and palette.is_light) else self.meta.accent_color
            self.live_dot_lbl.configure(text_color=dot_col)
            self.live_lbl.configure(text_color=palette.text_primary)
        else:
            self.live_dot_lbl.configure(text_color=palette.text_muted)
            self.live_lbl.configure(text_color=palette.text_secondary)
        has_meta = self._linked_account is not None or self._total_count > 0
        self.account_lbl.configure(
            text_color=palette.text_secondary if has_meta else palette.text_muted
        )
        self.open_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
        )
        refresh_hover_border(self.open_btn, palette)


class HomeView(ctk.CTkFrame):
    """Ana Sayfa görünümü: dikey ve yatay ortalanmış responsive Kick / Twitch kartları."""

    def __init__(self, master: Any, app: "ZenLiveApp") -> None:
        super().__init__(master, corner_radius=0)
        self.app = app
        self.theme_manager = app.theme_manager
        self._resize_after_id: str | None = None
        self._layout_sig: tuple[int, int, int] | None = None

        self.grid_rowconfigure((0, 2), weight=1)
        self.grid_rowconfigure(1, weight=0)
        self.grid_columnconfigure((0, 2), weight=1)
        self.grid_columnconfigure(1, weight=0)

        self.cards_grid = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.cards_grid.grid(row=1, column=1)

        self._hero_cards: dict[str, _PlatformHeroCard] = {}
        self.rebuild_platform_cards()

        self._unsub = self.theme_manager.subscribe(self.apply_theme)
        self._lang_unsub = (
            self.app.language_manager.subscribe(self.apply_language)
            if getattr(self.app, "language_manager", None) is not None
            else None
        )
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.apply_theme(self.theme_manager.current)

    def _on_destroy(self, event: tk.Event) -> None:
        if (event.widget is self or event.widget is getattr(self, "_canvas", None)):
            if self._resize_after_id:
                try:
                    self.after_cancel(self._resize_after_id)
                except Exception:
                    pass
                self._resize_after_id = None
            if self._unsub:
                self._unsub()
                self._unsub = None
            if self._lang_unsub:
                self._lang_unsub()
                self._lang_unsub = None

    def apply_language(self, _code: str = "") -> None:
        if self.winfo_exists():
            self.refresh_content()

    def _on_configure(self, _event: tk.Event) -> None:
        if self._resize_after_id:
            try:
                self.after_cancel(self._resize_after_id)
            except Exception:
                pass
        self._resize_after_id = self.after(40, self.on_dpi_or_resize_changed)

    def on_dpi_or_resize_changed(self) -> None:
        self._resize_after_id = None
        if not self.winfo_exists() or not self._hero_cards:
            return
        try:
            scale = get_window_scaling_factor(self.app)
            lw = max(320, int(round(self.winfo_width() / scale)))
            lh = max(240, int(round(self.winfo_height() / scale)))
        except Exception:
            lw, lh = 1280, 760

        if lw < 360:
            return

        cards = list(self._hero_cards.values())
        cols = 1 if lw < 640 else (2 if len(cards) <= 2 else min(3, len(cards)))
        if cols == 1:
            card_w = max(260, min(380, lw - 64))
            card_h = max(230, min(280, (lh - 80) // max(1, len(cards))))
            pad_x = 12
        else:
            pad_x = max(12, min(22, int(lw * 0.018)))
            card_w = max(250, min(380, (lw - (cols + 1) * pad_x * 2) // cols))
            card_h = max(240, min(350, int(lh * 0.56)))

        sig = (cols, card_w, card_h)
        if sig == self._layout_sig:
            return
        self._layout_sig = sig

        for idx, card in enumerate(cards):
            r, c = divmod(idx, cols)
            card.set_card_size(card_w, card_h)
            card.grid_configure(row=r, column=c, padx=pad_x, pady=12)

    def rebuild_platform_cards(self) -> None:
        """Kick solda, Twitch sağda olacak şekilde ortalanmış platform kartlarını kurar."""
        for card in self._hero_cards.values():
            card.destroy()
        self._hero_cards.clear()
        self._layout_sig = None

        providers = list(self.app.registry.all())
        order_map = {"kick": 0, "twitch": 1}
        providers.sort(key=lambda p: order_map.get(p.platform_meta.id, 99))

        cols = 2 if len(providers) <= 2 else min(3, len(providers))
        for idx, provider in enumerate(providers):
            meta = provider.platform_meta
            r, c = divmod(idx, cols)
            card = _PlatformHeroCard(
                self.cards_grid,
                meta=meta,
                theme_manager=self.theme_manager,
                on_open_platform=lambda pid: self.app.open_platform(pid),
            )
            card.grid(row=r, column=c, padx=20, pady=12)
            self._hero_cards[meta.id] = card
        self.after(20, self.on_dpi_or_resize_changed)

    def refresh_content(self, channels: Sequence[ChannelInfo] | None = None) -> None:
        """Aktif temaya göre platform kartlarını senkronize eder."""
        user = self.app.current_user
        palette = self.theme_manager.current
        all_channels = list(channels) if channels is not None else list(self.app.channels)

        if user is not None:
            linked_map = dict(self.app.linked_accounts)
            if not linked_map:
                linked_map = {
                    acc.platform.strip().lower(): acc
                    for acc in self.app.db.list_linked_accounts(user.id)
                }
        else:
            linked_map = {}

        for pid, card in self._hero_cards.items():
            plat_all = [ch for ch in all_channels if ch.platform == pid]
            plat_live = [ch for ch in plat_all if ch.is_live]
            card.update_data(
                linked_account=linked_map.get(pid),
                live_count=len(plat_live),
                palette=palette,
                total_count=len(plat_all),
            )

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(fg_color=palette.bg)
        self.cards_grid.configure(fg_color=palette.bg)
        for card in self._hero_cards.values():
            card.apply_theme(palette)
