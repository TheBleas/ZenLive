"""Oynatıcı kontrol güvertesi, tam ekran overlay barı, hız kapsülü ve fare/ses kontrolleri."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
import tkinter as tk
from dataclasses import dataclass
from typing import Any

import customtkinter as ctk

from assets.logo_assets import (
    get_fullscreen_icon,
    get_lightning_icon,
    get_live_dot_icon,
    get_pause_icon,
    get_play_icon,
    get_speaker_icon,
    get_theater_icon,
)
from core.config import BOOST_STEPS, get_upscale_options_for_monitor, resolve_upscale_profile
from core.display import get_widget_scaling_factor
from core.i18n import t, translate_upscale_profile_name, translate_upscale_tier
from core.player import ZenLivePlayer
from themes.theme_manager import ThemePalette
from ui.player.settings_popover import _PlayerSettingsPopover
from ui.widgets import FONT_FAMILY, apply_hover_scale, attach_tooltip, format_duration

__all__ = [
    "LIVE_DELAY_THRESHOLD_SEC",
    "_mix_hex",
    "_hex_luminance",
    "_SpeedHoldPill",
    "_ControlsBarWidgets",
    "_ControlsBarMixin",
]

_log = logging.getLogger(__name__)

LIVE_DELAY_THRESHOLD_SEC: float = 10.0


def _mix_hex(c1: str, c2: str, t: float) -> str:
    a = c1.lstrip("#")
    b = c2.lstrip("#")
    if len(a) != 6 or len(b) != 6:
        return c1
    out = []
    for i in (0, 2, 4):
        x = int(a[i : i + 2], 16)
        y = int(b[i : i + 2], 16)
        out.append(int(round(x + (y - x) * t)))
    return "#{:02X}{:02X}{:02X}".format(*out)


def _hex_luminance(color: str) -> float:
    raw = color.lstrip("#")
    if len(raw) != 6:
        return 1.0
    r, g, b = (int(raw[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class _SpeedHoldPill(tk.Toplevel):
    """Basılı tutarak 2x oynatma sırasında video üstünde yüzen köşesiz '2x' kapsülü."""

    PILL_W = 68
    PILL_H = 32
    CORNER_RADIUS = 16
    TARGET_ALPHA = 0.90
    TOP_MARGIN = 18

    def __init__(
        self,
        master: Any,
        palette: ThemePalette,
        top_hwnd_getter: Any,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.transient(master)

        self._top_hwnd_getter = top_hwnd_getter
        self._target_visible: bool = False
        self._alpha: float = 0.0
        self._offset_y: float = 0.0
        self._anim_after_id: str | None = None
        self._anchor: tk.Widget | None = None
        self._chroma_key = "#FEFEFD" if palette.is_light else "#010102"

        self.configure(bg=self._chroma_key)
        try:
            self.wm_attributes("-transparentcolor", self._chroma_key)
        except Exception:
            pass
        try:
            self.attributes("-alpha", 0.0)
        except Exception:
            pass

        self._pill = ctk.CTkFrame(
            self,
            width=self.PILL_W,
            height=self.PILL_H,
            corner_radius=self.CORNER_RADIUS,
            border_width=1,
            bg_color=self._chroma_key,
        )
        self._pill.pack(fill="both", expand=True)
        self._pill.pack_propagate(False)

        self._label = ctk.CTkLabel(
            self._pill,
            text="2x",
            height=20,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        self._label.place(relx=0.5, rely=0.5, anchor="center")

        self.apply_theme(palette)

    @property
    def is_visible(self) -> bool:
        return self._target_visible

    def apply_theme(self, palette: ThemePalette) -> None:
        if not self.winfo_exists():
            return
        new_key = "#FEFEFD" if palette.is_light else "#010102"
        if new_key != self._chroma_key:
            self._chroma_key = new_key
            try:
                self.configure(bg=new_key)
                self.wm_attributes("-transparentcolor", new_key)
            except Exception:
                pass
        bg = palette.surface_alt if palette.id == "oled_black" else palette.card
        self._pill.configure(
            bg_color=self._chroma_key,
            fg_color=bg,
            border_color=palette.border,
        )
        self._label.configure(text_color=palette.text_primary)

    def _configure_win32(self) -> None:
        if sys.platform != "win32" or not self.winfo_exists():
            return
        try:
            from ctypes import wintypes

            self.update_idletasks()
            u32 = ctypes.windll.user32
            get_anc = u32.GetAncestor
            get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
            get_anc.restype = wintypes.HWND

            get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
            get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
            get_lp.restype = ctypes.c_ssize_t

            set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_lp.restype = ctypes.c_ssize_t

            raw_ov = int(self.winfo_id())
            ov_hwnd = int(get_anc(raw_ov, 2) or 0) or raw_ov
            app_hwnd = int(self._top_hwnd_getter(self.master) or 0)
            if app_hwnd:
                set_lp(ov_hwnd, -8, app_hwnd)

            gwl_ex = -20
            ws_ex_tool = 0x00000080
            ws_ex_noactivate = 0x08000000
            ws_ex_transparent = 0x00000020
            ws_ex_app = 0x00040000
            cur_ex = int(get_lp(ov_hwnd, gwl_ex))
            set_lp(
                ov_hwnd,
                gwl_ex,
                (cur_ex | ws_ex_tool | ws_ex_noactivate | ws_ex_transparent) & ~ws_ex_app,
            )
        except Exception as exc:
            _log.debug("2x hız kapsülü Win32 stil hatası: %s", exc)

    def reposition(self, anchor: tk.Widget | None = None, *, show: bool = False) -> None:
        target = anchor or self._anchor
        if target is None or not self.winfo_exists() or not target.winfo_exists():
            return
        try:
            self.update_idletasks()
            target.update_idletasks()
            w = max(56, int(self._pill.winfo_reqwidth()))
            h = max(28, int(self._pill.winfo_reqheight()))
            vx = int(target.winfo_rootx())
            vy = int(target.winfo_rooty())
            vw = int(target.winfo_width())
            vh = int(target.winfo_height())
            if vw < 80 or vh < 60:
                return
            x = vx + max(8, (vw - w) // 2)
            top_margin = int(round(self.TOP_MARGIN * get_widget_scaling_factor(self._pill)))
            y = vy + top_margin + int(round(self._offset_y))
            self.geometry(f"{w}x{h}+{x}+{y}")
            if show and not self.winfo_ismapped():
                self.deiconify()
            if sys.platform == "win32":
                from ctypes import wintypes

                u32 = ctypes.windll.user32
                get_anc = u32.GetAncestor
                get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
                get_anc.restype = wintypes.HWND
                set_pos = u32.SetWindowPos
                set_pos.argtypes = [
                    wintypes.HWND,
                    wintypes.HWND,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ]
                set_pos.restype = wintypes.BOOL
                raw_ov = int(self.winfo_id())
                ov_hwnd = int(get_anc(raw_ov, 2) or 0) or raw_ov
                flags = 0x0010 | 0x0020  # SWP_NOACTIVATE | SWP_FRAMECHANGED
                if show:
                    flags |= 0x0040  # SWP_SHOWWINDOW
                set_pos(ov_hwnd, 0, x, y, w, h, flags)
        except Exception as exc:
            _log.debug("2x hız kapsülü konumlandırma hatası: %s", exc)

    def _cancel_anim(self) -> None:
        if self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def show_for(self, anchor: tk.Widget) -> None:
        if not self.winfo_exists():
            return
        self._anchor = anchor
        self._target_visible = True
        self._cancel_anim()
        self._configure_win32()

        start_alpha = self._alpha
        start_oy = -6.0 if not self.winfo_ismapped() else self._offset_y
        steps = 7
        step_ms = 20

        def _tick(step: int) -> None:
            self._anim_after_id = None
            if not self.winfo_exists() or not self._target_visible:
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 3
            self._offset_y = start_oy * (1.0 - eased)
            self._alpha = start_alpha + (self.TARGET_ALPHA - start_alpha) * eased
            try:
                self.attributes("-alpha", max(0.0, min(1.0, self._alpha)))
            except Exception:
                pass
            self.reposition(show=(step == 1))
            if step < steps:
                self._anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def hide(self, *, immediate: bool = False) -> None:
        self._target_visible = False
        self._cancel_anim()
        if not self.winfo_exists():
            return
        if immediate:
            self._alpha = 0.0
            self._offset_y = 0.0
            try:
                self.attributes("-alpha", 0.0)
                self.withdraw()
            except Exception:
                pass
            return
        if not self.winfo_ismapped():
            self._alpha = 0.0
            self._offset_y = 0.0
            return

        start_alpha = self._alpha
        start_oy = self._offset_y
        steps = 5
        step_ms = 20

        def _tick(step: int) -> None:
            self._anim_after_id = None
            if not self.winfo_exists() or self._target_visible:
                return
            t = min(1.0, step / float(steps))
            eased = t * t
            self._offset_y = start_oy + (-4.0 - start_oy) * eased
            self._alpha = start_alpha * (1.0 - eased)
            try:
                self.attributes("-alpha", max(0.0, min(1.0, self._alpha)))
            except Exception:
                pass
            self.reposition(show=False)
            if step < steps:
                self._anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))
            elif not self._target_visible:
                try:
                    self.withdraw()
                except Exception:
                    pass

        _tick(1)

    def destroy_safe(self) -> None:
        self._target_visible = False
        self._cancel_anim()
        try:
            if self.winfo_exists():
                self.withdraw()
                self.destroy()
        except Exception:
            pass


@dataclass(slots=True)
class _ControlsBarWidgets:
    """Gömülü veya yarı saydam yüzen oynatıcı kontrol barı widget grubu."""

    deck: ctk.CTkFrame
    seek_slider: ctk.CTkSlider
    play_pause_btn: ctk.CTkButton
    mute_btn: ctk.CTkButton
    vol_slider: ctk.CTkSlider
    vol_pct_lbl: ctk.CTkLabel
    boost_btn: ctk.CTkButton
    time_lbl: ctk.CTkLabel
    clip_btn: ctk.CTkButton
    screenshot_btn: ctk.CTkButton
    settings_btn: ctk.CTkButton
    theater_btn: ctk.CTkButton
    fs_btn: ctk.CTkButton
    live_edge_btn: ctk.CTkButton


class _ControlsBarMixin:
    """PlayerView kontrol güvertesi, tam ekran overlay barı, ses/hız ve fare jest metotları."""

    def _active_control_bar(self) -> _ControlsBarWidgets:
        if self._fs_helper.active or self._theater_mode:
            return self._overlay_bar
        return self._docked_bar

    def _create_controls_overlay_window(self) -> tk.Toplevel:
        win = tk.Toplevel(self.app)
        win.withdraw()
        win.overrideredirect(True)
        win.transient(self.app)
        win.configure(bg="#09090B")
        try:
            win.attributes("-alpha", 0.0)
        except Exception:
            pass
        win.bind("<KeyPress>", self.handle_keypress, add="+")
        return win

    def _configure_overlay_win32(self) -> None:
        if sys.platform != "win32" or self._controls_overlay_win is None:
            return
        try:
            if not self._controls_overlay_win.winfo_exists():
                return
            from ctypes import wintypes

            self._controls_overlay_win.update_idletasks()
            u32 = ctypes.windll.user32
            get_anc = u32.GetAncestor
            get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
            get_anc.restype = wintypes.HWND

            get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
            get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
            get_lp.restype = ctypes.c_ssize_t

            set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_lp.restype = ctypes.c_ssize_t

            raw_ov = int(self._controls_overlay_win.winfo_id())
            ov_hwnd = int(get_anc(raw_ov, 2) or 0) or raw_ov
            app_hwnd = self._fs_helper._top_hwnd(self.app)

            if app_hwnd:
                set_lp(ov_hwnd, -8, app_hwnd)

            gwl_ex = -20
            ws_ex_tool = 0x00000080
            ws_ex_app = 0x00040000
            cur_ex = int(get_lp(ov_hwnd, gwl_ex))
            set_lp(ov_hwnd, gwl_ex, (cur_ex | ws_ex_tool) & ~ws_ex_app)
            self._overlay_win32_configured = True
        except Exception as exc:
            _log.debug("Overlay kontrol barı Win32 ayarı başarısız: %s", exc)

    def _position_controls_overlay(self) -> None:
        win = self._controls_overlay_win
        if win is None or not win.winfo_exists() or not self.video_holder.winfo_exists():
            return
        try:
            self.video_holder.update_idletasks()
            vx = int(self.video_holder.winfo_rootx())
            vy = int(self.video_holder.winfo_rooty())
            vw = int(self.video_holder.winfo_width())
            vh = int(self.video_holder.winfo_height())
            if vw < 120 or vh < 80:
                return
            self._overlay_bar.deck.update_idletasks()
            bh = max(66, int(self._overlay_bar.deck.winfo_reqheight()))
            bh = min(bh, vh)
            x = vx
            y = vy + vh - bh
            win.geometry(f"{vw}x{bh}+{x}+{y}")
            if sys.platform == "win32":
                from ctypes import wintypes

                u32 = ctypes.windll.user32
                get_anc = u32.GetAncestor
                get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
                get_anc.restype = wintypes.HWND
                set_pos = u32.SetWindowPos
                set_pos.argtypes = [
                    wintypes.HWND,
                    wintypes.HWND,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ]
                set_pos.restype = wintypes.BOOL
                raw_ov = int(win.winfo_id())
                ov_hwnd = int(get_anc(raw_ov, 2) or 0) or raw_ov
                set_pos(ov_hwnd, 0, x, y, vw, bh, 0x0010 | 0x0020 | 0x0040)
        except Exception as exc:
            _log.debug("Overlay kontrol barı konumlandırma hatası: %s", exc)

    def _cancel_overlay_fade(self) -> None:
        if self._overlay_fade_after_id:
            try:
                self.after_cancel(self._overlay_fade_after_id)
            except Exception:
                pass
            self._overlay_fade_after_id = None

    def _set_controls_overlay_visible(self, show: bool, *, immediate: bool = False) -> None:
        win = self._controls_overlay_win
        if win is None or not win.winfo_exists():
            return

        target_alpha = 0.78 if show else 0.0
        was_target = self._overlay_target_visible
        self._overlay_target_visible = bool(show)

        if show:
            self._configure_overlay_win32()
            self._position_controls_overlay()
            if not win.winfo_ismapped():
                try:
                    win.deiconify()
                except Exception:
                    pass
                self._position_controls_overlay()
            if immediate:
                self._cancel_overlay_fade()
                self._overlay_alpha = target_alpha
                try:
                    win.attributes("-alpha", target_alpha)
                except Exception:
                    pass
                return
            if was_target and self._overlay_fade_after_id is None and self._overlay_alpha >= target_alpha - 0.01:
                return
            self._start_overlay_fade(target_alpha, hide_after=False)
        else:
            if immediate:
                self._cancel_overlay_fade()
                self._overlay_alpha = 0.0
                try:
                    win.attributes("-alpha", 0.0)
                    win.withdraw()
                except Exception:
                    pass
                return
            if not win.winfo_ismapped() and not was_target:
                return
            self._start_overlay_fade(0.0, hide_after=True)

    def _start_overlay_fade(self, target_alpha: float, *, hide_after: bool) -> None:
        self._cancel_overlay_fade()
        win = self._controls_overlay_win
        if win is None or not win.winfo_exists():
            return
        start_alpha = self._overlay_alpha
        steps = 6
        step_ms = 24

        def _tick(step: int) -> None:
            self._overlay_fade_after_id = None
            if win is None or not win.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 2
            cur = start_alpha + (target_alpha - start_alpha) * eased
            self._overlay_alpha = cur
            try:
                win.attributes("-alpha", max(0.0, min(1.0, cur)))
            except Exception:
                pass
            if step < steps:
                self._overlay_fade_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))
            elif hide_after and not self._overlay_target_visible:
                try:
                    win.withdraw()
                except Exception:
                    pass

        _tick(1)

    def _on_overlay_anchor_configure(self, event: tk.Event | None = None) -> None:
        if self._mini_mode:
            self._sync_mini_hud_geometry()
        if self._speed_pill is not None and self._speed_pill.is_visible:
            self._speed_pill.reposition(self.video_holder)
        if not (self._fs_helper.active or self._theater_mode):
            return
        if not self._overlay_target_visible:
            return
        win = self._controls_overlay_win
        if win is not None and win.winfo_exists() and win.winfo_ismapped():
            self._position_controls_overlay()

    def _on_app_unmap(self, event: tk.Event) -> None:
        if event.widget is self.app:
            if self._mini_mode:
                self._set_mini_hud_visible(False)
            self._cancel_video_pointer_gesture(restore_speed=True, immediate_hide=True)
            self._set_controls_overlay_visible(False, immediate=True)

    def _build_controls_bar(self, parent: Any, *, is_overlay: bool) -> _ControlsBarWidgets:
        deck = ctk.CTkFrame(
            parent,
            fg_color="#09090B",
            corner_radius=0,
            border_width=0,
        )
        deck.grid_columnconfigure(0, weight=1)

        if is_overlay:
            top_line = ctk.CTkFrame(deck, height=1, corner_radius=0, border_width=0, fg_color="#27272A")
            top_line.place(relx=0.0, rely=0.0, relwidth=1.0, anchor="nw")

        scrub_row = ctk.CTkFrame(deck, fg_color="transparent")
        scrub_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 2))
        scrub_row.grid_columnconfigure(0, weight=1)

        seek_slider = ctk.CTkSlider(
            scrub_row,
            from_=0.0,
            to=100.0,
            height=14,
            **self._seek_style_kwargs(),
            command=self._on_seek_drag,
        )
        seek_slider.set(100.0)
        seek_slider.grid(row=0, column=0, sticky="ew")
        seek_slider.bind("<ButtonPress-1>", self._on_seek_press, add="+")
        seek_slider.bind("<ButtonRelease-1>", self._on_seek_release, add="+")
        seek_slider.bind("<Enter>", self._on_seek_hover, add="+")

        btn_row = ctk.CTkFrame(deck, fg_color="transparent")
        btn_row.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 8))
        btn_row.grid_columnconfigure(1, weight=1)

        left_cluster = ctk.CTkFrame(btn_row, fg_color="transparent")
        left_cluster.grid(row=0, column=0, sticky="w")

        play_pause_btn = ctk.CTkButton(
            left_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.toggle_pause,
        )
        play_pause_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(play_pause_btn)

        mute_btn = ctk.CTkButton(
            left_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.toggle_mute,
        )
        mute_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(mute_btn)

        vol_slider = ctk.CTkSlider(
            left_cluster,
            from_=0,
            to=200,
            width=88,
            height=14,
            command=self._on_volume_slider,
        )
        vol_slider.pack(side="left", padx=(0, 6))

        vol_pct_lbl = ctk.CTkLabel(
            left_cluster,
            text="100%",
            width=42,
            anchor="w",
            text_color="#E4E4E7",
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
        )
        vol_pct_lbl.pack(side="left", padx=(0, 2))

        boost_btn = ctk.CTkButton(
            left_cluster,
            text="",
            width=32,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.cycle_boost,
        )
        boost_btn.pack(side="left", padx=(0, 10))
        apply_hover_scale(boost_btn)

        time_lbl = ctk.CTkLabel(
            left_cluster,
            text="00:00",
            anchor="w",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
        )
        time_lbl.pack(side="left", padx=(0, 6))

        live_edge_btn = ctk.CTkButton(
            left_cluster,
            text=f" {t('controls.live_btn')}",
            image=get_live_dot_icon("#EF4444", size=8),
            compound="left",
            height=28,
            width=64,
            corner_radius=8,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._return_to_live,
        )
        live_edge_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(live_edge_btn)

        right_cluster = ctk.CTkFrame(btn_row, fg_color="transparent")
        right_cluster.grid(row=0, column=2, sticky="e")

        clip_btn = ctk.CTkButton(
            right_cluster,
            text=t("controls.clip_label"),
            width=74,
            height=34,
            corner_radius=10,
            border_width=0,
            compound="left",
            fg_color="transparent",
            hover_color="#27272A",
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self.save_30s_clip,
        )
        clip_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(clip_btn)

        screenshot_btn = ctk.CTkButton(
            right_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.take_screenshot,
        )
        screenshot_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(screenshot_btn)

        settings_btn = ctk.CTkButton(
            right_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self._open_settings_popover,
        )
        settings_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(settings_btn)

        theater_btn = ctk.CTkButton(
            right_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.toggle_theater_mode,
        )
        theater_btn.pack(side="left", padx=(0, 4))
        apply_hover_scale(theater_btn)

        fs_btn = ctk.CTkButton(
            right_cluster,
            text="",
            width=36,
            height=34,
            corner_radius=10,
            border_width=0,
            fg_color="transparent",
            hover_color="#27272A",
            command=self.toggle_fullscreen,
        )
        fs_btn.pack(side="left", padx=(0, 0))
        apply_hover_scale(fs_btn)

        attach_tooltip(play_pause_btn, lambda: t("controls.play_pause"), self.theme_manager)
        attach_tooltip(mute_btn, lambda: t("controls.mute"), self.theme_manager)
        attach_tooltip(
            boost_btn,
            lambda: f"{t('controls.boost')} ({getattr(self.app.current_prefs, 'boost', 100)}%)",
            self.theme_manager,
        )
        attach_tooltip(clip_btn, lambda: t("controls.clip"), self.theme_manager)
        attach_tooltip(screenshot_btn, lambda: t("controls.screenshot"), self.theme_manager)
        attach_tooltip(settings_btn, lambda: t("controls.settings"), self.theme_manager)
        attach_tooltip(theater_btn, lambda: t("controls.theater"), self.theme_manager)
        attach_tooltip(fs_btn, lambda: t("controls.fullscreen"), self.theme_manager)
        attach_tooltip(live_edge_btn, lambda: t("controls.back_to_live"), self.theme_manager)

        return _ControlsBarWidgets(
            deck=deck,
            seek_slider=seek_slider,
            play_pause_btn=play_pause_btn,
            mute_btn=mute_btn,
            vol_slider=vol_slider,
            vol_pct_lbl=vol_pct_lbl,
            boost_btn=boost_btn,
            time_lbl=time_lbl,
            clip_btn=clip_btn,
            screenshot_btn=screenshot_btn,
            settings_btn=settings_btn,
            theater_btn=theater_btn,
            fs_btn=fs_btn,
            live_edge_btn=live_edge_btn,
        )

    def _seek_style_kwargs(self) -> dict[str, str]:
        """Akış/ilerleme çubuğu renklerini aktif temaya göre üretir (kontrol güvertesi koyu zeminde)."""
        palette = self.theme_manager.current
        progress = palette.accent
        if _hex_luminance(progress) < 0.35:
            progress = "#FFFFFF"
        deck_bg = "#09090B"
        return {
            "fg_color": _mix_hex(deck_bg, progress, 0.24),
            "progress_color": progress,
            "button_color": progress,
            "button_hover_color": _mix_hex(progress, "#000000", 0.12),
        }

    def _update_boost_icon(self) -> None:
        boost = (
            self.app.current_prefs.boost
            if (self.app.current_prefs and self.app.current_prefs.boost in BOOST_STEPS)
            else 100
        )
        icon = get_lightning_icon(boost_level=boost, size=18)
        for bar in self._control_bars:
            bar.boost_btn.configure(image=icon)

    def _update_speaker_icon(self, palette: ThemePalette) -> None:
        muted = bool(self.app.current_prefs.muted) if self.app.current_prefs else False
        vol = int(round(self._active_control_bar().vol_slider.get()))
        icon = get_speaker_icon(level=vol, muted=muted, color="#FFFFFF", size=18)
        for bar in self._control_bars:
            bar.mute_btn.configure(
                image=icon,
                fg_color="transparent",
                hover_color="#27272A",
            )
        if hasattr(self, "mini_mute_btn") and self.mini_mute_btn.winfo_exists():
            self.mini_mute_btn.configure(
                image=get_speaker_icon(level=vol, muted=muted, color=palette.text_primary, size=14)
            )

    def _style_mode_buttons(self, palette: ThemePalette) -> None:
        in_fs = self._fs_helper.active
        theater_on = self._fs_chat_open if in_fs else self._theater_mode
        theater_icon = get_theater_icon("#FFFFFF" if not theater_on else "#53FC18", size=18)
        fs_icon = get_fullscreen_icon("#FFFFFF", size=18, exit_mode=in_fs)
        for bar in self._control_bars:
            bar.theater_btn.configure(
                image=theater_icon,
                fg_color="transparent",
                hover_color="#27272A",
            )
            bar.fs_btn.configure(
                image=fs_icon,
                fg_color="transparent",
                hover_color="#27272A",
            )

    def _is_primary_mouse_button_down(self) -> bool:
        if sys.platform == "win32":
            try:
                u32 = ctypes.windll.user32
                get_sm = u32.GetSystemMetrics
                get_sm.argtypes = [ctypes.c_int]
                get_sm.restype = ctypes.c_int
                get_aks = u32.GetAsyncKeyState
                get_aks.argtypes = [ctypes.c_int]
                get_aks.restype = ctypes.c_short
                swapped = bool(get_sm(23))  # SM_SWAPBUTTON
                vk = 0x02 if swapped else 0x01
                return bool(get_aks(vk) & 0x8000)
            except Exception as exc:
                _log.debug("Fare tuşu durumu okunamadı: %s", exc)
        return self._video_lbtn_down

    def _can_interact_with_video(self, player: ZenLivePlayer | None) -> bool:
        if not self.winfo_exists() or self.player is None:
            return False
        if player is not None and player is not self.player:
            return False
        return (
            not self._user_stopped
            and not self._state_overlay_visible
            and not self._vod_panel_open
        )

    def _on_video_left_down(self, player: ZenLivePlayer | None = None) -> None:
        if getattr(self, "_mini_mode", False):
            self._start_mini_video_drag()
            return
        if not self._can_interact_with_video(player):
            return
        if (time.monotonic() - self._last_dbl_click_ts) < 0.28:
            return
        self._video_lbtn_down = True
        try:
            self.focus_set()
        except Exception:
            pass
        self._video_dbl_consumed = False
        self._video_lbtn_press_seq += 1
        seq = self._video_lbtn_press_seq
        if self._video_hold_after_id:
            try:
                self.after_cancel(self._video_hold_after_id)
            except Exception:
                pass
            self._video_hold_after_id = None
        if not self._is_paused:
            self._video_hold_after_id = self.after(
                self._HOLD_2X_DELAY_MS,
                lambda s=seq, p=self.player: self._activate_hold_2x(s, p),
            )
        self._start_hold_watchdog(seq, self.player)

    def _activate_hold_2x(self, press_seq: int, player: ZenLivePlayer | None) -> None:
        self._video_hold_after_id = None
        if (
            not self._video_lbtn_down
            or press_seq != self._video_lbtn_press_seq
            or self._video_dbl_consumed
            or not self._can_interact_with_video(player)
            or self._is_paused
            or not self._is_primary_mouse_button_down()
        ):
            return
        if self._video_click_after_id:
            try:
                self.after_cancel(self._video_click_after_id)
            except Exception:
                pass
            self._video_click_after_id = None
        self._hold_2x_active = True
        self._hold_2x_prev_speed = float(self._current_speed or 1.0)
        self._hold_2x_player = self.player
        if self.player is not None:
            self.player.set_speed(self._HOLD_2X_SPEED)
        if self._speed_pill is not None:
            self._speed_pill.show_for(self.video_holder)

    def _on_video_left_up(self, player: ZenLivePlayer | None = None) -> None:
        if getattr(self, "_mini_mode", False):
            moved = self._stop_mini_video_drag()
            if not moved and self._can_interact_with_video(player):
                self.toggle_pause()
            return
        self._stop_hold_watchdog()
        if self._video_hold_after_id:
            try:
                self.after_cancel(self._video_hold_after_id)
            except Exception:
                pass
            self._video_hold_after_id = None
        was_pressed = self._video_lbtn_down
        self._video_lbtn_down = False
        if self._hold_2x_active:
            self._end_hold_2x(restore_speed=True, immediate_hide=False)
            return
        if self._video_dbl_consumed:
            self._video_dbl_consumed = False
            return
        if not was_pressed or not self._can_interact_with_video(player):
            return
        if self._video_click_after_id:
            try:
                self.after_cancel(self._video_click_after_id)
            except Exception:
                pass
            self._video_click_after_id = None
        target_player = self.player
        prev_paused = bool(self._is_paused)
        self.toggle_pause()
        self._instant_click_toggle_ts = time.monotonic()
        self._instant_click_prev_paused = prev_paused
        self._instant_click_player = target_player

    def _execute_video_single_click(self) -> None:
        self._video_click_after_id = None
        if self._hold_2x_active or self._video_lbtn_down or not self._can_interact_with_video(None):
            return
        self.toggle_pause()

    def _on_video_double_click(self, player: ZenLivePlayer | None = None) -> None:
        if getattr(self, "_mini_mode", False):
            self._stop_mini_video_drag()
            self.return_from_mini_player()
            return
        if player is not None and player is not self.player:
            return
        self._last_dbl_click_ts = time.monotonic()
        self._stop_hold_watchdog()
        for attr in ("_video_click_after_id", "_video_hold_after_id"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)
        if self._hold_2x_active:
            self._end_hold_2x(restore_speed=True, immediate_hide=True)
        prev_paused = self._instant_click_prev_paused
        prev_player = self._instant_click_player
        prev_ts = self._instant_click_toggle_ts
        self._instant_click_prev_paused = None
        self._instant_click_player = None
        self._instant_click_toggle_ts = 0.0
        if (
            prev_paused is not None
            and prev_player is self.player
            and (self._last_dbl_click_ts - prev_ts) <= self._DOUBLE_CLICK_REVERT_WINDOW_SEC
            and self._is_paused != prev_paused
        ):
            self.toggle_pause()
        self._video_dbl_consumed = True
        self._video_lbtn_down = False
        self.toggle_fullscreen()

    def _start_hold_watchdog(self, press_seq: int, player: ZenLivePlayer | None) -> None:
        self._stop_hold_watchdog()
        self._video_hold_watchdog_id = self.after(
            self._HOLD_WATCHDOG_MS,
            lambda s=press_seq, p=player: self._poll_hold_watchdog(s, p),
        )

    def _poll_hold_watchdog(self, press_seq: int, player: ZenLivePlayer | None) -> None:
        self._video_hold_watchdog_id = None
        if not self.winfo_exists():
            return
        if not (self._video_lbtn_down or self._hold_2x_active):
            return
        if press_seq != self._video_lbtn_press_seq:
            return
        if not self._is_primary_mouse_button_down():
            self._on_video_left_up(player)
            return
        self._video_hold_watchdog_id = self.after(
            self._HOLD_WATCHDOG_MS,
            lambda s=press_seq, p=player: self._poll_hold_watchdog(s, p),
        )

    def _stop_hold_watchdog(self) -> None:
        if self._video_hold_watchdog_id:
            try:
                self.after_cancel(self._video_hold_watchdog_id)
            except Exception:
                pass
            self._video_hold_watchdog_id = None

    def _end_hold_2x(self, *, restore_speed: bool = True, immediate_hide: bool = False) -> None:
        if self._hold_2x_active:
            self._hold_2x_active = False
            target_player = self._hold_2x_player or self.player
            prev_speed = float(self._hold_2x_prev_speed or self._current_speed or 1.0)
            self._hold_2x_player = None
            if restore_speed and target_player is not None:
                target_player.set_speed(prev_speed)
        if self._speed_pill is not None:
            self._speed_pill.hide(immediate=immediate_hide)

    def _cancel_video_pointer_gesture(
        self,
        *,
        restore_speed: bool = True,
        immediate_hide: bool = True,
    ) -> None:
        self._stop_hold_watchdog()
        for attr in ("_video_hold_after_id", "_video_click_after_id"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._video_lbtn_down = False
        self._video_dbl_consumed = False
        self._instant_click_prev_paused = None
        self._instant_click_player = None
        self._instant_click_toggle_ts = 0.0
        self._end_hold_2x(restore_speed=restore_speed, immediate_hide=immediate_hide)

    def toggle_pause(self) -> None:
        if self.player is None:
            return
        paused = self.player.toggle_pause()
        self._is_paused = bool(paused)
        icon = get_play_icon("#FFFFFF", size=18) if paused else get_pause_icon("#FFFFFF", size=18)
        for bar in self._control_bars:
            bar.play_pause_btn.configure(image=icon)

    def seek_relative(self, seconds: float) -> None:
        if not self._is_vod_playing and hasattr(self, "_seek_live_timeline_relative"):
            self._seek_live_timeline_relative(seconds)
        elif self.player is not None:
            self.player.seek_relative(seconds)

    def _on_seek_hover(self, _event: tk.Event) -> None:
        """Fare çubuğa gelince canlı kaydı hazırlar; ilk sarma çözümleme beklemeden başlar."""
        if not self._is_vod_playing and hasattr(self, "_prefetch_live_dvr"):
            self._prefetch_live_dvr()

    def _on_seek_press(self, _event: tk.Event) -> None:
        self._scrubbing = True

    def _on_seek_drag(self, val: float) -> None:
        if self._scrubbing:
            if self._is_vod_playing:
                txt, col = format_duration(val), "#FFFFFF"
            else:
                behind = max(0.0, self._seek_max - val)
                if behind > LIVE_DELAY_THRESHOLD_SEC:
                    txt, col = t("player.behind_live", time=format_duration(behind)), "#F59E0B"
                else:
                    txt, col = format_duration(max(0.0, val - self._seek_min)), "#FFFFFF"
            for bar in self._control_bars:
                bar.time_lbl.configure(text=txt, text_color=col)

    def _on_seek_release(self, _event: tk.Event) -> None:
        if not self._scrubbing:
            return
        target = float(self._active_control_bar().seek_slider.get())
        self._scrubbing = False
        for bar in self._control_bars:
            bar.seek_slider.set(target)
        if not self._is_vod_playing and hasattr(self, "_seek_live_timeline_absolute"):
            self._seek_live_timeline_absolute(target)
        elif self.player is not None:
            self.player.seek_absolute(target)

    def _return_to_live(self) -> None:
        if hasattr(self, "_return_active_tab_to_live"):
            self._return_active_tab_to_live()
        elif self.player is not None:
            self.player.return_to_live()

    def _on_volume_slider(self, value: float) -> None:
        vol = int(round(value))
        prefs = self.app.current_prefs
        if prefs is not None:
            prefs.muted = False
            prefs.volume = min(100, vol)
            prefs.extra["volume_raw"] = vol
            self._schedule_volume_prefs_save()
        if self.player is not None:
            self.player.set_mute(False)
            self.player.set_volume(vol)
        for bar in self._control_bars:
            if int(round(bar.vol_slider.get())) != vol:
                bar.vol_slider.set(vol)
            bar.vol_pct_lbl.configure(text=f"{vol}%")
        self._update_speaker_icon(self.theme_manager.current)

    def _schedule_volume_prefs_save(self) -> None:
        if self._vol_save_after_id:
            try:
                self.after_cancel(self._vol_save_after_id)
            except Exception:
                pass
        self._vol_save_after_id = self.after(300, self._flush_volume_prefs_save)

    def _flush_volume_prefs_save(self) -> None:
        self._vol_save_after_id = None
        if not self.winfo_exists() or self.app.current_prefs is None:
            return
        try:
            self.app.save_user_preferences(self.app.current_prefs, sync_player=False)
        except Exception as exc:
            _log.debug("Ses tercihi kaydedilemedi: %s", exc)

    def adjust_volume(self, delta: int) -> None:
        prefs = self.app.current_prefs
        boost = prefs.boost if (prefs and prefs.boost in BOOST_STEPS) else 100
        cur = int(round(self._active_control_bar().vol_slider.get()))
        nxt = max(0, min(boost, cur + delta))
        for bar in self._control_bars:
            bar.vol_slider.set(nxt)
        self._on_volume_slider(float(nxt))

    def toggle_mute(self) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        prefs.muted = not prefs.muted
        self.app.save_user_preferences(prefs, sync_player=False)
        if self.player is not None:
            self.player.set_mute(prefs.muted)
        vol = int(round(self._active_control_bar().vol_slider.get()))
        label = t("controls.muted") if prefs.muted else f"{vol}%"
        for bar in self._control_bars:
            bar.vol_pct_lbl.configure(text=label)
        self._update_speaker_icon(self.theme_manager.current)
        if self._mini_mode:
            self._sync_mini_hud_content()

    def cycle_boost(self) -> None:
        prefs = self.app.current_prefs
        if prefs is None:
            return
        cur = prefs.boost if prefs.boost in BOOST_STEPS else 100
        idx = BOOST_STEPS.index(cur)
        nxt = BOOST_STEPS[(idx + 1) % len(BOOST_STEPS)]
        prefs.boost = nxt

        cur_vol = int(round(self._active_control_bar().vol_slider.get()))
        clamped_vol = min(cur_vol, nxt)
        prefs.volume = min(100, clamped_vol)
        prefs.extra["volume_raw"] = clamped_vol
        self.app.save_user_preferences(prefs, sync_player=False)

        for bar in self._control_bars:
            bar.vol_slider.configure(to=nxt)
            bar.vol_slider.set(clamped_vol)
            if not prefs.muted:
                bar.vol_pct_lbl.configure(text=f"{clamped_vol}%")
        if self.player is not None:
            self.player.set_volume(clamped_vol)
        self._update_boost_icon()

    def _open_settings_popover(self, anchor_widget: tk.Widget | None = None) -> None:
        if self._popover is not None and self._popover.winfo_exists():
            self._popover.destroy()
            self._popover = None
            return
        prefs = self.app.current_prefs
        if prefs is None:
            return

        def _set_scaler(sc: str) -> None:
            prefs.scaler = sc
            self.app.save_user_preferences(prefs, sync_player=True)
            self.app.toast.show(t("toast.scaler", name=sc), kind="info", duration_ms=1800)

        def _set_chat_delay_auto(val: bool) -> None:
            prefs.chat_delay_auto = bool(val)
            self.app.save_user_preferences(prefs, sync_player=False)
            self._flush_chat_messages_ui()

        def _set_chat_delay(val: float) -> None:
            prefs.chat_delay = max(0.0, min(60.0, float(val)))
            self.app.save_user_preferences(prefs, sync_player=False)
            self._flush_chat_messages_ui()

        extra = prefs.extra if isinstance(prefs.extra, dict) else {}
        mon_res = str(extra.get("monitor_resolution") or "1080p")
        mon_pan = str(extra.get("monitor_panel") or "ips_va")
        raw_up = str(extra.get("upscale_profile") or "")
        active_up = resolve_upscale_profile(
            raw_up,
            shader_enabled=bool(prefs.shader_enabled),
            resolution=mon_res,
            panel=mon_pan,
        )
        up_list = get_upscale_options_for_monitor(mon_res, mon_pan)
        upscale_items = [
            (
                f"{translate_upscale_profile_name(opt.id, opt.name)} ({translate_upscale_tier(opt.gpu_tier)})",
                opt.id,
                opt.id == active_up.id,
            )
            for opt in up_list
        ]

        def _set_upscale_profile(pid: str) -> None:
            chosen = resolve_upscale_profile(
                pid,
                shader_enabled=(pid != "off"),
                resolution=mon_res,
                panel=mon_pan,
            )
            prefs.extra["upscale_profile"] = chosen.id
            prefs.shader_enabled = chosen.id != "off"
            self.app.save_user_preferences(prefs, sync_player=True)
            self.app.toast.show(
                t("toast.image_profile", name=translate_upscale_profile_name(chosen.id, chosen.name)),
                kind="info",
                duration_ms=2000,
            )

        chat_input_on = bool(extra.get("chat_input_enabled", True))

        def _set_chat_input_enabled(val: bool) -> None:
            if not isinstance(prefs.extra, dict):
                prefs.extra = {}
            prefs.extra["chat_input_enabled"] = bool(val)
            self.app.save_user_preferences(prefs, sync_player=True)

        active_tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        anchor = anchor_widget if (anchor_widget is not None and anchor_widget.winfo_exists()) else self._active_control_bar().settings_btn
        self._popover = _PlayerSettingsPopover(
            self.app,
            anchor_widget=anchor,
            palette=self.theme_manager.current,
            current_quality=self._current_quality,
            current_speed=self._current_speed,
            shader_enabled=bool(prefs.shader_enabled),
            current_scaler=prefs.scaler,
            chat_font_size=self._chat_font_size,
            chat_open=(self._fs_chat_open if self._fs_helper.active else self._chat_open),
            on_select_quality=self._on_quality_changed,
            on_select_speed=self._on_speed_changed,
            on_toggle_shader=self.toggle_shader,
            on_select_scaler=_set_scaler,
            on_adjust_chat_font=self._adjust_chat_font,
            on_toggle_chat=self.toggle_chat_panel,
            on_toggle_stats=self.toggle_mpv_stats,
            chat_delay_auto=bool(prefs.chat_delay_auto),
            chat_delay=float(prefs.chat_delay),
            on_toggle_chat_delay_auto=_set_chat_delay_auto,
            on_adjust_chat_delay=_set_chat_delay,
            available_qualities=active_tab.available_qualities if active_tab else None,
            current_upscale_label=translate_upscale_profile_name(active_up.id, active_up.name),
            upscale_options=upscale_items,
            on_select_upscale=_set_upscale_profile,
            chat_input_enabled=chat_input_on,
            on_toggle_chat_input=_set_chat_input_enabled,
        )

    def toggle_mpv_stats(self) -> None:
        if self.player is not None:
            self.player.toggle_stats()

    def take_screenshot(self) -> None:
        if self.player is None or self._user_stopped:
            self.app.toast.show(t("toast.screenshot_need_stream"), kind="warning")
            return
        slug = (
            self.active_channel.channel_slug
            if self.active_channel
            else (self.active_vod.vod_id[:12] if self.active_vod else "zenlive")
        )
        path = self.player.screenshot(slug)
        if path:
            self.app.toast.show(t("toast.screenshot_saved_as", name=os.path.basename(path)), kind="success")
        else:
            self.app.toast.show(t("toast.screenshot_failed"), kind="error")

    def save_30s_clip(self) -> None:
        if self.player is None or self._user_stopped:
            self.app.toast.show(t("toast.clip_need_stream"), kind="warning")
            return
        slug = (
            self.active_channel.channel_slug
            if self.active_channel
            else (self.active_vod.vod_id[:12] if self.active_vod else "zenlive")
        )
        player = self.player
        self.app.toast.show(t("toast.clip_saving"), kind="info", duration_ms=2400)

        def _worker() -> None:
            path, err = player.save_clip_30s(slug)

            def _done() -> None:
                if path:
                    self.app.toast.show(
                        t("toast.clip_saved_as", name=os.path.basename(path)),
                        kind="success",
                    )
                else:
                    self.app.toast.show(err or t("error.clip_failed"), kind="error")

            self.app.call_ui(_done)

        self.app.run_bg(_worker, name=f"ZenClip-{slug}")
