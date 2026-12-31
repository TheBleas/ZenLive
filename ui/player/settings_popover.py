"""Oynatıcı ayarlar açılır menüsü (_PlayerSettingsPopover)."""

from __future__ import annotations

import ctypes
import logging
import sys
import tkinter as tk
from collections.abc import Sequence
from typing import Any

import customtkinter as ctk

from assets.logo_assets import get_check_icon
from core.config import PLAYBACK_SPEEDS, QUALITY_PRESETS, SCALERS
from core.display import get_monitor_physical_work_area, get_widget_scaling_factor
from core.i18n import t
from themes.theme_manager import ThemePalette
from ui.widgets import FONT_FAMILY, bind_clickable_tree

__all__ = ["_PlayerSettingsPopover"]

_log = logging.getLogger(__name__)


class _PlayerSettingsPopover(tk.Toplevel):
    """Kick tarzı yuvarlatılmış köşeli oynatıcı ayarlar menüsü (ana menü + alt menüler)."""

    _MENU_W = 292

    def __init__(
        self,
        master: Any,
        anchor_widget: tk.Widget,
        palette: ThemePalette,
        current_quality: str,
        current_speed: float,
        shader_enabled: bool,
        current_scaler: str,
        chat_font_size: int,
        chat_open: bool,
        on_select_quality,
        on_select_speed,
        on_toggle_shader,
        on_select_scaler,
        on_adjust_chat_font,
        on_toggle_chat,
        on_toggle_stats,
        chat_delay_auto: bool = True,
        chat_delay: float = 5.5,
        on_toggle_chat_delay_auto=None,
        on_adjust_chat_delay=None,
        available_qualities: Sequence[tuple[str, str]] | None = None,
        current_upscale_label: str = "",
        upscale_options: Sequence[tuple[str, str, bool]] | None = None,
        on_select_upscale=None,
        chat_input_enabled: bool = True,
        on_toggle_chat_input=None,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.transient(master)
        self.attributes("-topmost", True)

        self._anchor = anchor_widget
        self._palette = palette
        self._current_quality = current_quality
        self._current_speed = float(current_speed)
        self._current_scaler = current_scaler
        self._font_size = int(chat_font_size)
        self._chat_delay = max(0.0, min(60.0, float(chat_delay)))
        self._available_qualities = list(available_qualities or [])
        self._current_upscale_label = str(current_upscale_label or "")
        self._upscale_options = list(upscale_options or [])
        self._on_select_upscale = on_select_upscale
        self._switching_page = False

        self._on_select_quality = on_select_quality
        self._on_select_speed = on_select_speed
        self._on_toggle_shader = on_toggle_shader
        self._on_select_scaler = on_select_scaler
        self._on_adjust_chat_font = on_adjust_chat_font
        self._on_toggle_chat = on_toggle_chat
        self._on_toggle_stats = on_toggle_stats
        self._on_toggle_chat_delay_auto = on_toggle_chat_delay_auto
        self._on_adjust_chat_delay = on_adjust_chat_delay
        self._on_toggle_chat_input = on_toggle_chat_input

        self._shader_var = tk.BooleanVar(value=bool(shader_enabled))
        self._chat_var = tk.BooleanVar(value=bool(chat_open))
        self._chat_input_var = tk.BooleanVar(value=bool(chat_input_enabled))
        self._chat_delay_auto_var = tk.BooleanVar(value=bool(chat_delay_auto))

        # Windows'ta görev çubuğu / Alt+Tab girişini gizle
        if sys.platform == "win32":
            try:
                from ctypes import wintypes

                self.update_idletasks()
                raw_hwnd = int(self.winfo_id())
                u32 = ctypes.windll.user32
                get_parent = u32.GetParent
                get_parent.argtypes = [wintypes.HWND]
                get_parent.restype = wintypes.HWND
                top_hwnd = int(get_parent(wintypes.HWND(raw_hwnd)) or 0) or raw_hwnd
                gwl_ex = -20
                ws_ex_tool = 0x00000080
                ws_ex_app = 0x00040000
                get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
                get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
                get_lp.restype = ctypes.c_ssize_t
                set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
                set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                set_lp.restype = ctypes.c_ssize_t
                cur_ex = int(get_lp(wintypes.HWND(top_hwnd), gwl_ex))
                set_lp(wintypes.HWND(top_hwnd), gwl_ex, (cur_ex | ws_ex_tool) & ~ws_ex_app)
            except Exception as exc:
                _log.debug("Popover Win32 stil ayarı başarısız: %s", exc)

        # Yuvarlatılmış dış köşeler için şeffaf anahtar rengi
        self._chroma_key = "#FEFEFD" if palette.is_light else "#010102"
        self.configure(bg=self._chroma_key)
        try:
            self.wm_attributes("-transparentcolor", self._chroma_key)
        except Exception as exc:
            _log.debug("Popover saydamlık özniteliği ayarlanamadı: %s", exc)

        self._card_bg = (
            palette.card
            if palette.is_light
            else (palette.surface_alt if palette.id == "oled_black" else palette.surface)
        )
        self._row_hover = palette.surface_alt if palette.is_light else palette.border

        self._box = ctk.CTkFrame(
            self,
            corner_radius=16,
            border_width=1,
            bg_color=self._chroma_key,
            fg_color=self._card_bg,
            border_color=palette.border,
        )
        self._box.pack(fill="both", expand=True)

        self._body = ctk.CTkFrame(self._box, fg_color="transparent")
        self._body.pack(fill="both", expand=True, padx=8, pady=8)

        self._font_lbl: ctk.CTkLabel | None = None
        self._delay_lbl: ctk.CTkLabel | None = None
        self._delay_minus_btn: ctk.CTkButton | None = None
        self._delay_plus_btn: ctk.CTkButton | None = None
        self._show_main()

        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<FocusOut>", self._on_focus_out)
        self.deiconify()
        self.after(20, self.focus_force)

    def _clear_body(self) -> None:
        for child in self._body.winfo_children():
            child.destroy()
        self._font_lbl = None
        self._delay_lbl = None
        self._delay_minus_btn = None
        self._delay_plus_btn = None

    def _reposition(self) -> None:
        try:
            self.update_idletasks()
            self._anchor.update_idletasks()
            mon_x, mon_y, mon_w, mon_h, _ = get_monitor_physical_work_area(self._anchor)
            sc = get_widget_scaling_factor(self._box)
            w = max(int(round(self._MENU_W * sc)), int(self._box.winfo_reqwidth()))
            h = max(120, int(self._box.winfo_reqheight()))
            ax = int(self._anchor.winfo_rootx())
            ay = int(self._anchor.winfo_rooty())
            aw = int(self._anchor.winfo_width())
            ah = int(self._anchor.winfo_height())
            x = max(mon_x + 12, min(mon_x + mon_w - w - 12, ax - w + aw + int(round(24 * sc))))
            y = ay - h - 10
            if y < mon_y + 12:
                y = ay + ah + 8
            y = max(mon_y + 12, min(mon_y + mon_h - h - 12, y))
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            self.geometry(f"{self._MENU_W}x320")

    def _make_row(
        self,
        parent: Any,
        *,
        height: int = 38,
        active: bool = False,
    ) -> ctk.CTkFrame:
        idle_bg = self._row_hover if active else "transparent"
        row = ctk.CTkFrame(
            parent,
            height=height,
            corner_radius=10,
            border_width=0,
            fg_color=idle_bg,
        )
        row.pack(fill="x", pady=1)
        row.pack_propagate(False)
        return row

    def _bind_row(
        self,
        row: ctk.CTkFrame,
        *,
        active: bool = False,
        on_click=None,
        exclude: Sequence[tk.Widget] = (),
    ) -> None:
        """Satırın tüm alt etiketleri yerleştirildikten sonra tıklama ve hover bağlar."""
        idle_bg = self._row_hover if active else "transparent"

        def _enter() -> None:
            try:
                row.configure(fg_color=self._row_hover)
            except Exception:
                pass

        def _leave() -> None:
            try:
                row.configure(fg_color=idle_bg)
            except Exception:
                pass

        bind_clickable_tree(
            row,
            on_click=on_click,
            on_enter=_enter,
            on_leave=_leave,
            exclude=exclude,
        )
        if on_click is not None:
            for child in row.winfo_children():
                if isinstance(child, ctk.CTkLabel):
                    for inner in (getattr(child, "_label", None), getattr(child, "_canvas", None)):
                        if inner is not None:
                            try:
                                inner.configure(cursor="hand2")
                            except Exception:
                                pass

    def _add_divider(self) -> None:
        ctk.CTkFrame(self._body, height=1, fg_color=self._palette.border).pack(
            fill="x", padx=6, pady=6
        )

    def _show_main(self) -> None:
        self._switching_page = True
        self._clear_body()
        p = self._palette

        def _disp_q(q_val: str) -> str:
            return t("quality.best") if q_val == "En iyi" else q_val

        # 1) Alt menüye açılan ana satırlar
        nav_items = [
            (t("popover.quality"), _disp_q(self._current_quality), self._show_quality_sub),
            (t("popover.speed"), f"{self._current_speed:g}x", self._show_speed_sub),
            (t("popover.scaler"), self._current_scaler, self._show_scaler_sub),
        ]
        if self._upscale_options and callable(self._on_select_upscale):
            nav_items.append(
                (t("popover.upscale"), self._current_upscale_label or t("common.open"), self._show_upscale_sub)
            )
        for label, val_txt, opener in nav_items:
            row = self._make_row(self._body, height=38)
            ctk.CTkLabel(
                row,
                text=label,
                anchor="w",
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            ).pack(side="left", padx=(12, 6))
            ctk.CTkLabel(
                row,
                text=f"{val_txt}  ›",
                anchor="e",
                text_color=p.text_secondary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            ).pack(side="right", padx=(6, 12))
            self._bind_row(row, on_click=opener)

        self._add_divider()

        # 2) Anahtar satırları
        toggles: list[tuple[str, tk.BooleanVar, Any]] = []
        if not (self._upscale_options and callable(self._on_select_upscale)):
            toggles.append((t("popover.shader"), self._shader_var, self._on_toggle_shader))
        toggles.extend([
            (t("popover.chat"), self._chat_var, self._on_toggle_chat),
        ])
        if callable(self._on_toggle_chat_input):
            toggles.append((t("popover.chat_input"), self._chat_input_var, self._handle_chat_input_toggle))
        toggles.append((t("popover.chat_delay"), self._chat_delay_auto_var, self._handle_chat_delay_auto_toggle))
        for txt, var, cmd in toggles:
            sw_row = self._make_row(self._body, height=38)
            ctk.CTkLabel(
                sw_row,
                text=txt,
                anchor="w",
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            ).pack(side="left", padx=(12, 6))
            sw = ctk.CTkSwitch(
                sw_row,
                text="",
                width=40,
                variable=var,
                progress_color=p.accent,
                fg_color=p.border,
                button_color=p.accent_fg if p.is_light else p.text_primary,
                button_hover_color=p.accent_hover,
                command=cmd,
            )
            sw.pack(side="right", padx=(0, 10))
            self._bind_row(
                sw_row,
                on_click=lambda v=var, c=cmd: self._toggle_switch_row(v, c),
            )

        # 3) Sohbet Yazı Boyutu satırı
        font_row = self._make_row(self._body, height=38)
        ctk.CTkLabel(
            font_row,
            text=t("popover.chat_font"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(side="left", padx=(12, 6))

        f_ctrl = ctk.CTkFrame(font_row, fg_color="transparent")
        f_ctrl.pack(side="right", padx=(0, 10))

        minus_btn = ctk.CTkButton(
            f_ctrl,
            text="-",
            width=28,
            height=26,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self._step_font(-1),
        )
        minus_btn.pack(side="left")

        self._font_lbl = ctk.CTkLabel(
            f_ctrl,
            text=f"{self._font_size} px",
            width=44,
            text_color=p.text_primary,
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
        )
        self._font_lbl.pack(side="left", padx=4)

        plus_btn = ctk.CTkButton(
            f_ctrl,
            text="+",
            width=28,
            height=26,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self._step_font(1),
        )
        plus_btn.pack(side="left")
        self._bind_row(font_row)

        # 3b) Sohbet Gecikmesi satırı
        delay_row = self._make_row(self._body, height=38)
        ctk.CTkLabel(
            delay_row,
            text=t("popover.chat_delay"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(side="left", padx=(12, 6))

        d_ctrl = ctk.CTkFrame(delay_row, fg_color="transparent")
        d_ctrl.pack(side="right", padx=(0, 10))

        self._delay_minus_btn = ctk.CTkButton(
            d_ctrl,
            text="-",
            width=28,
            height=26,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            text_color_disabled=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self._step_chat_delay(-0.5),
        )
        self._delay_minus_btn.pack(side="left")

        self._delay_lbl = ctk.CTkLabel(
            d_ctrl,
            text=t("popover.auto") if self._chat_delay_auto_var.get() else f"{self._chat_delay:.1f} {t('popover.sec_unit')}",
            width=52,
            text_color=p.text_primary,
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
        )
        self._delay_lbl.pack(side="left", padx=4)

        self._delay_plus_btn = ctk.CTkButton(
            d_ctrl,
            text="+",
            width=28,
            height=26,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            text_color_disabled=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=lambda: self._step_chat_delay(0.5),
        )
        self._delay_plus_btn.pack(side="left")
        self._sync_delay_controls()
        self._bind_row(delay_row)

        self._add_divider()

        # 4) mpv Teknik İstatistikler satırı
        stats_row = self._make_row(self._body, height=38)
        ctk.CTkLabel(
            stats_row,
            text=t("popover.stats"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(side="left", padx=12)
        self._bind_row(
            stats_row,
            on_click=lambda: self._pick_and_close(lambda _=None: self._on_toggle_stats(), None),
        )

        self._reposition()
        self.after(50, self._end_page_switch)

    def _show_sub_list(
        self,
        title: str,
        items: Sequence[tuple[str, Any, bool]],
        on_pick,
    ) -> None:
        self._switching_page = True
        self._clear_body()
        p = self._palette

        back_row = self._make_row(self._body, height=38)
        ctk.CTkLabel(
            back_row,
            text=f"‹   {title}",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        ).pack(side="left", padx=12)
        self._bind_row(back_row, on_click=self._show_main)

        self._add_divider()

        check_img = get_check_icon(p.text_primary, size=15)
        row_h = 34 if len(items) > 6 else 40
        for label, value, is_active in items:
            row = self._make_row(
                self._body,
                height=row_h,
                active=is_active,
            )
            ctk.CTkLabel(
                row,
                text=label,
                anchor="w",
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            ).pack(side="left", padx=12)
            if is_active:
                ctk.CTkLabel(row, text="", image=check_img).pack(side="right", padx=12)
            self._bind_row(
                row,
                active=is_active,
                on_click=lambda v=value: self._pick_and_close(on_pick, v),
            )

        self._reposition()
        self.after(50, self._end_page_switch)

    def _show_quality_sub(self) -> None:
        labels = (
            [lbl for lbl, _spec in self._available_qualities]
            if self._available_qualities
            else list(QUALITY_PRESETS.keys())
        )
        items = [((t("quality.best") if q == "En iyi" else q), q, q == self._current_quality) for q in labels]
        self._show_sub_list(t("popover.quality"), items, self._on_select_quality)

    def _show_speed_sub(self) -> None:
        items = [
            (f"{spd:g}x", f"{spd:g}x", abs(float(spd) - self._current_speed) < 0.01)
            for spd in PLAYBACK_SPEEDS
        ]
        self._show_sub_list(t("popover.speed"), items, self._on_select_speed)

    def _show_scaler_sub(self) -> None:
        items = [(sc, sc, sc == self._current_scaler) for sc in SCALERS]
        self._show_sub_list(t("popover.scaler"), items, self._on_select_scaler)

    def _show_upscale_sub(self) -> None:
        if callable(self._on_select_upscale) and self._upscale_options:
            self._show_sub_list(t("popover.upscale"), self._upscale_options, self._on_select_upscale)

    def _toggle_switch_row(self, var: tk.BooleanVar, cmd: Any) -> None:
        var.set(not bool(var.get()))
        if callable(cmd):
            cmd()

    def _end_page_switch(self) -> None:
        self._switching_page = False
        if self.winfo_exists():
            try:
                self.focus_force()
            except Exception:
                pass

    def _step_font(self, delta: int) -> None:
        self._font_size = max(9, min(18, self._font_size + delta))
        if self._font_lbl is not None:
            self._font_lbl.configure(text=f"{self._font_size} px")
        self._on_adjust_chat_font(delta)

    def _sync_delay_controls(self) -> None:
        auto = bool(self._chat_delay_auto_var.get())
        if self._delay_lbl is not None:
            self._delay_lbl.configure(
                text=t("popover.auto") if auto else f"{self._chat_delay:.1f} {t('popover.sec_unit')}",
                text_color=self._palette.text_secondary if auto else self._palette.text_primary,
            )
        for btn in (self._delay_minus_btn, self._delay_plus_btn):
            if btn is not None:
                btn.configure(state="normal")

    def _handle_chat_delay_auto_toggle(self) -> None:
        self._sync_delay_controls()
        if callable(self._on_toggle_chat_delay_auto):
            self._on_toggle_chat_delay_auto(bool(self._chat_delay_auto_var.get()))

    def _handle_chat_input_toggle(self) -> None:
        if callable(self._on_toggle_chat_input):
            self._on_toggle_chat_input(bool(self._chat_input_var.get()))

    def _step_chat_delay(self, delta: float) -> None:
        if self._chat_delay_auto_var.get():
            self._chat_delay_auto_var.set(False)
            if callable(self._on_toggle_chat_delay_auto):
                self._on_toggle_chat_delay_auto(False)
        self._chat_delay = round(max(0.0, min(60.0, self._chat_delay + delta)), 1)
        self._sync_delay_controls()
        if callable(self._on_adjust_chat_delay):
            self._on_adjust_chat_delay(self._chat_delay)

    def _on_focus_out(self, _event: tk.Event) -> None:
        if not self._switching_page:
            self.after(90, self._check_close)

    def _check_close(self) -> None:
        if not self.winfo_exists() or self._switching_page:
            return
        try:
            focused = self.focus_get()
            if focused is None or not str(focused).startswith(str(self)):
                self.destroy()
        except Exception:
            self.destroy()

    def _pick_and_close(self, cb, value: Any) -> None:
        if value is not None:
            cb(value)
        else:
            cb(None)
        self.destroy()
