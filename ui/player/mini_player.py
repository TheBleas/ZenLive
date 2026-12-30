"""Discord tarzı saf video + hover yüzen HUD arayüzlü, sürüklenebilir Mini Oynatıcı (PiP)."""

from __future__ import annotations

import ctypes
import logging
import sys
import tkinter as tk
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import (
    get_back_arrow_icon,
    get_eye_icon,
    get_gear_icon,
    get_speaker_icon,
    get_stop_screen_icon,
)
from core.i18n import format_compact_number, t
from themes.theme_manager import ThemePalette
from ui.widgets import FONT_FAMILY, attach_tooltip, bind_clickable_tree, ellipsize

if TYPE_CHECKING:
    from ui.player.view import PlayerView

__all__ = ["_MiniPlayerOverlayHUD", "_MiniPlayerMixin"]

_log = logging.getLogger(__name__)


class _MiniPlayerOverlayHUD(tk.Toplevel):
    """Mini oynatıcı üzerine fare gelince beliren Discord tarzı saydam üst HUD penceresi.

    Win32 `-transparentcolor` anahtar rengi sayesinde boş alanlar hem tamamen saydam
    hem de fare tıklamalarına/sürüklemeye geçirgendir; yalnızca sol-üst geri tuşu
    ve sağ-alt izleyici/ses/ayar/kapatma kontrolleri görünür ve tıklanabilir.
    """

    _CHROMA_KEY = "#010102"
    _PILL_BG = "#121418"
    _PILL_HOVER = "#1F242D"
    _CLOSE_HOVER = "#4C1D24"
    _TARGET_ALPHA = 0.94

    def __init__(
        self,
        master: Any,
        *,
        theme_manager: Any,
        top_hwnd_getter: Any,
        on_return: Any,
        on_toggle_mute: Any,
        on_open_settings: Any,
        on_close: Any,
        on_drag_start: Any,
        on_drag_motion: Any,
        on_drag_end: Any,
        on_resize_start: Any = None,
        on_resize_motion: Any = None,
        on_resize_end: Any = None,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.transient(master)

        self._theme_manager = theme_manager
        self._top_hwnd_getter = top_hwnd_getter
        self._on_return = on_return
        self._on_toggle_mute = on_toggle_mute
        self._on_open_settings = on_open_settings
        self._on_close = on_close
        self._on_resize_start = on_resize_start
        self._on_resize_motion = on_resize_motion
        self._on_resize_end = on_resize_end

        self.is_shown: bool = False
        self._win32_configured: bool = False
        self._last_geom: tuple[int, int, int, int] | None = None
        self._top_left_hovered: bool = False

        self.configure(bg=self._CHROMA_KEY)
        try:
            self.wm_attributes("-transparentcolor", self._CHROMA_KEY)
        except Exception:
            pass
        try:
            self.attributes("-alpha", self._TARGET_ALPHA)
        except Exception:
            pass

        self._canvas_bg = tk.Frame(
            self,
            bg=self._CHROMA_KEY,
            bd=0,
            highlightthickness=0,
        )
        self._canvas_bg.pack(fill="both", expand=True)

        # Sol üst: ← Kanal Adı (Tam oynatıcıya dönüş; sol-üst köşe tutamacına yer bırak)
        self.top_left_pill = ctk.CTkFrame(
            self._canvas_bg,
            height=30,
            corner_radius=10,
            border_width=0,
            bg_color=self._CHROMA_KEY,
            fg_color=self._PILL_BG,
        )
        self.top_left_pill.place(x=22, y=8, anchor="nw")

        self.back_icon_lbl = ctk.CTkLabel(
            self.top_left_pill,
            text="",
            fg_color="transparent",
            image=get_back_arrow_icon("#FFFFFF", size=16),
            cursor="hand2",
        )
        self.back_icon_lbl.pack(side="left", padx=(8, 5), pady=5)

        self.channel_name_lbl = ctk.CTkLabel(
            self.top_left_pill,
            text="",
            anchor="w",
            text_color="#FFFFFF",
            fg_color="transparent",
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            cursor="hand2",
        )
        self.channel_name_lbl.pack(side="left", padx=(0, 10), pady=4)

        bind_clickable_tree(
            self.top_left_pill,
            on_click=self._on_return,
            on_enter=lambda: self._set_top_left_hover(True),
            on_leave=lambda: self._set_top_left_hover(False),
        )
        attach_tooltip(self.top_left_pill, lambda: t("mini.return_tooltip"), theme_manager)

        # Sağ alt: [👁 izleyici sayısı] [ses] [ayar] [ekran x kapat] (sağ-alt köşe tutamacına yer bırak)
        self.bottom_right_pill = ctk.CTkFrame(
            self._canvas_bg,
            height=32,
            corner_radius=10,
            border_width=0,
            bg_color=self._CHROMA_KEY,
            fg_color=self._PILL_BG,
        )
        self.bottom_right_pill.place(relx=1.0, rely=1.0, x=-24, y=-8, anchor="se")

        self.viewer_box = ctk.CTkFrame(self.bottom_right_pill, fg_color="transparent")
        self.viewer_box.pack(side="left", padx=(8, 4), pady=4)

        self.eye_lbl = ctk.CTkLabel(
            self.viewer_box,
            text="",
            fg_color="transparent",
            image=get_eye_icon("#FFFFFF", size=15),
        )
        self.eye_lbl.pack(side="left", padx=(0, 4))

        self.viewer_lbl = ctk.CTkLabel(
            self.viewer_box,
            text="",
            anchor="w",
            text_color="#FFFFFF",
            fg_color="transparent",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.viewer_lbl.pack(side="left", padx=(0, 2))
        attach_tooltip(self.viewer_box, lambda: t("mini.viewers_tooltip"), theme_manager)

        self.mute_btn = ctk.CTkButton(
            self.bottom_right_pill,
            text="",
            width=26,
            height=24,
            corner_radius=7,
            border_width=0,
            fg_color="transparent",
            hover_color=self._PILL_HOVER,
            cursor="hand2",
            command=self._on_toggle_mute,
        )
        self.mute_btn.pack(side="left", padx=1, pady=3)
        attach_tooltip(self.mute_btn, lambda: t("mini.mute_tooltip"), theme_manager)

        self.settings_btn = ctk.CTkButton(
            self.bottom_right_pill,
            text="",
            width=26,
            height=24,
            corner_radius=7,
            border_width=0,
            fg_color="transparent",
            hover_color=self._PILL_HOVER,
            image=get_gear_icon("#FFFFFF", size=15, alpha=0.95),
            cursor="hand2",
            command=lambda: self._on_open_settings(self.settings_btn),
        )
        self.settings_btn.pack(side="left", padx=1, pady=3)
        attach_tooltip(self.settings_btn, lambda: t("mini.settings_tooltip"), theme_manager)

        self.close_btn = ctk.CTkButton(
            self.bottom_right_pill,
            text="",
            width=28,
            height=24,
            corner_radius=7,
            border_width=0,
            fg_color="transparent",
            hover_color=self._CLOSE_HOVER,
            image=get_stop_screen_icon("#FFFFFF", size=17),
            cursor="hand2",
            command=self._on_close,
        )
        self.close_btn.pack(side="left", padx=(1, 6), pady=3)
        attach_tooltip(self.close_btn, lambda: t("mini.close_tooltip"), theme_manager)

        for drag_w in (self._canvas_bg, self.bottom_right_pill, self.viewer_box, self.eye_lbl, self.viewer_lbl):
            drag_w.bind("<ButtonPress-1>", on_drag_start, add="+")
            drag_w.bind("<B1-Motion>", on_drag_motion, add="+")
            drag_w.bind("<ButtonRelease-1>", on_drag_end, add="+")

        self.resize_handles: dict[str, tk.Canvas] = {}
        self._build_resize_handles()

    def _build_resize_handles(self) -> None:
        corner_specs = (
            ("se", 1.0, 1.0, -2, -2, "se", "size_nw_se"),
            ("sw", 0.0, 1.0, 2, -2, "sw", "size_ne_sw"),
            ("ne", 1.0, 0.0, -2, 2, "ne", "size_ne_sw"),
            ("nw", 0.0, 0.0, 2, 2, "nw", "size_nw_se"),
        )
        for corner, relx, rely, ox, oy, anchor, cursor_name in corner_specs:
            canvas = tk.Canvas(
                self._canvas_bg,
                width=18,
                height=18,
                bg=self._PILL_BG,
                highlightthickness=0,
                bd=0,
            )
            try:
                canvas.configure(cursor=cursor_name)
            except tk.TclError:
                pass
            canvas.place(relx=relx, rely=rely, x=ox, y=oy, anchor=anchor)
            self._draw_resize_handle(canvas, corner, "#94A3B8")
            canvas.bind(
                "<Enter>",
                lambda _e, c=canvas, cr=corner: (
                    c.configure(bg=self._PILL_HOVER),
                    self._draw_resize_handle(c, cr, "#FFFFFF"),
                ),
                add="+",
            )
            canvas.bind(
                "<Leave>",
                lambda _e, c=canvas, cr=corner: (
                    c.configure(bg=self._PILL_BG),
                    self._draw_resize_handle(c, cr, "#94A3B8"),
                ),
                add="+",
            )
            if self._on_resize_start is not None:
                canvas.bind(
                    "<ButtonPress-1>",
                    lambda e, cr=corner: self._on_resize_start(cr, e),
                    add="+",
                )
            if self._on_resize_motion is not None:
                canvas.bind("<B1-Motion>", self._on_resize_motion, add="+")
            if self._on_resize_end is not None:
                canvas.bind("<ButtonRelease-1>", self._on_resize_end, add="+")
            attach_tooltip(canvas, lambda: t("mini.resize_tooltip"), self._theme_manager)
            self.resize_handles[corner] = canvas

    @staticmethod
    def _draw_resize_handle(canvas: tk.Canvas, corner: str, color: str) -> None:
        canvas.delete("all")
        if corner == "se":
            canvas.create_line(6, 15, 15, 15, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(15, 6, 15, 15, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(10, 13, 13, 10, fill=color, width=1.5, capstyle=tk.ROUND)
        elif corner == "sw":
            canvas.create_line(3, 6, 3, 15, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(3, 15, 12, 15, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(5, 10, 8, 13, fill=color, width=1.5, capstyle=tk.ROUND)
        elif corner == "ne":
            canvas.create_line(6, 3, 15, 3, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(15, 3, 15, 12, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(10, 5, 13, 8, fill=color, width=1.5, capstyle=tk.ROUND)
        else:  # "nw"
            canvas.create_line(3, 3, 12, 3, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(3, 3, 3, 12, fill=color, width=2, capstyle=tk.ROUND)
            canvas.create_line(5, 8, 8, 5, fill=color, width=1.5, capstyle=tk.ROUND)

    def _set_top_left_hover(self, hovered: bool) -> None:
        self._top_left_hovered = bool(hovered)
        if self.top_left_pill.winfo_exists():
            self.top_left_pill.configure(fg_color=self._PILL_HOVER if hovered else self._PILL_BG)

    def _configure_win32(self) -> None:
        if self._win32_configured or sys.platform != "win32" or not self.winfo_exists():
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
            ws_ex_app = 0x00040000
            cur_ex = int(get_lp(ov_hwnd, gwl_ex))
            # WS_EX_TRANSPARENT eklenmez; -transparentcolor anahtar rengi boş alanları tıklamaya geçirgen yapar
            set_lp(
                ov_hwnd,
                gwl_ex,
                (cur_ex | ws_ex_tool | ws_ex_noactivate) & ~ws_ex_app,
            )
            self._win32_configured = True
        except Exception as exc:
            _log.debug("Mini HUD Win32 stil hatası: %s", exc)

    def sync_geometry(
        self,
        anchor: tk.Widget,
        *,
        force: bool = False,
        target_rect: tuple[int, int, int, int] | None = None,
    ) -> None:
        if not self.winfo_exists():
            return
        if target_rect is None and (anchor is None or not anchor.winfo_exists()):
            return
        try:
            if target_rect is not None:
                rx, ry, rw, rh = (int(v) for v in target_rect)
            else:
                if force:
                    anchor.update_idletasks()
                rx = int(anchor.winfo_rootx())
                ry = int(anchor.winfo_rooty())
                rw = int(anchor.winfo_width())
                rh = int(anchor.winfo_height())
            if rw < 80 or rh < 60:
                return
            geom = (rx, ry, rw, rh)
            if not force and geom == self._last_geom and self.winfo_ismapped():
                return
            self._last_geom = geom
            self.geometry(f"{rw}x{rh}+{rx}+{ry}")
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
                flags = 0x0010 | 0x0004  # SWP_NOACTIVATE | SWP_NOZORDER
                if self.is_shown and not self.winfo_ismapped():
                    flags |= 0x0040  # SWP_SHOWWINDOW
                set_pos(ov_hwnd, 0, rx, ry, rw, rh, flags)
        except Exception as exc:
            _log.debug("Mini HUD konumlandırma hatası: %s", exc)

    def show_for(self, anchor: tk.Widget) -> None:
        if not self.winfo_exists():
            return
        self.is_shown = True
        self._configure_win32()
        try:
            self.update_idletasks()
            if not self.winfo_ismapped():
                self.deiconify()
        except Exception:
            pass
        self.sync_geometry(anchor, force=True)
        try:
            self.lift()
        except Exception:
            pass

    def hide(self) -> None:
        self.is_shown = False
        self._set_top_left_hover(False)
        if not self.winfo_exists():
            return
        try:
            if self.winfo_ismapped():
                self.withdraw()
        except Exception:
            pass

    def update_content(
        self,
        *,
        title: str,
        viewer_text: str,
        show_eye: bool,
        volume: int,
        muted: bool,
    ) -> None:
        if not self.winfo_exists():
            return
        self.channel_name_lbl.configure(text=ellipsize(title, 20))
        if viewer_text:
            if show_eye:
                if not self.eye_lbl.winfo_manager():
                    self.eye_lbl.pack(side="left", padx=(0, 4))
            else:
                if self.eye_lbl.winfo_manager():
                    self.eye_lbl.pack_forget()
            self.viewer_lbl.configure(text=viewer_text)
            if not self.viewer_box.winfo_manager():
                self.viewer_box.pack(side="left", padx=(8, 4), pady=4, before=self.mute_btn)
        else:
            if self.viewer_box.winfo_manager():
                self.viewer_box.pack_forget()

        self.mute_btn.configure(
            image=get_speaker_icon(level=volume, muted=muted, color="#FFFFFF", size=15)
        )
        self.settings_btn.configure(image=get_gear_icon("#FFFFFF", size=15, alpha=0.95))
        self.close_btn.configure(image=get_stop_screen_icon("#FFFFFF", size=17))
        self.back_icon_lbl.configure(image=get_back_arrow_icon("#FFFFFF", size=16))

    def destroy_safe(self) -> None:
        self.is_shown = False
        if self.winfo_exists():
            try:
                self.destroy()
            except Exception:
                pass


class _MiniPlayerMixin:
    """Aktif libmpv yüzeyini yeniden başlatmadan saf 16:9 mini oynatıcı + hover HUD yöneten mixin."""

    _MINI_DEFAULT_W = 368
    _MINI_MIN_W = 240
    _MINI_MAX_W = 760
    _MINI_BAR_H = 0
    _MINI_MARGIN = 16
    _MINI_EDGE_MARGIN = 6
    _MINI_DRAG_POLL_MS = 16
    _MINI_HOVER_POLL_MS = 60
    _MINI_RESIZE_TICK_MS = 16
    _MINI_RESIZE_EASE = 0.45
    _MINI_DRAG_CLICK_PX = 5

    def _init_mini_player_state(self) -> None:
        self._mini_mode: bool = False
        self._mini_dismissed: bool = False
        self._mini_custom_w: int | None = None
        self._mini_pos: tuple[float, float] | None = None
        self._mini_size: tuple[int, int] = (
            self._MINI_DEFAULT_W,
            int(round(self._MINI_DEFAULT_W * 9.0 / 16.0)),
        )
        self._mini_drag_active: bool = False
        self._mini_drag_start_ptr: tuple[int, int] = (0, 0)
        self._mini_drag_start_pos: tuple[float, float] = (
            float(self._MINI_MARGIN),
            float(self._MINI_MARGIN),
        )
        self._mini_drag_moved: bool = False
        self._mini_resize_active: bool = False
        self._mini_resize_corner: str = ""
        self._mini_resize_start_ptr: tuple[int, int] = (0, 0)
        self._mini_resize_start_rect: tuple[float, float, int, int] = (
            float(self._MINI_MARGIN),
            float(self._MINI_MARGIN),
            self._MINI_DEFAULT_W,
            int(round(self._MINI_DEFAULT_W * 9.0 / 16.0)),
        )
        self._mini_resize_target: tuple[float, float, int, int] | None = None
        self._mini_applied_geom: tuple[int, int, int, int] | None = None
        self._mini_resize_after_id: str | None = None
        self._mini_video_drag_after_id: str | None = None
        self._mini_hover_after_id: str | None = None
        self._mini_hud: _MiniPlayerOverlayHUD | None = None

    def _build_mini_hud(self) -> None:
        if self._mini_hud is not None and self._mini_hud.winfo_exists():
            return
        self._mini_hud = _MiniPlayerOverlayHUD(
            self.app,
            theme_manager=self.theme_manager,
            top_hwnd_getter=self._fs_helper._top_hwnd,
            on_return=self.return_from_mini_player,
            on_toggle_mute=self.toggle_mute,
            on_open_settings=lambda anchor: self._open_settings_popover(anchor_widget=anchor),
            on_close=self.close_mini_player,
            on_drag_start=self._on_mini_drag_start,
            on_drag_motion=self._on_mini_drag_motion,
            on_drag_end=self._on_mini_drag_end,
            on_resize_start=self._on_mini_resize_start,
            on_resize_motion=self._on_mini_resize_motion,
            on_resize_end=self._on_mini_resize_end,
        )

    @property
    def is_mini_player_active(self) -> bool:
        return bool(self._mini_mode)

    @property
    def is_mini_player_dismissed(self) -> bool:
        return bool(self._mini_dismissed)

    def reset_mini_player_dismissed(self) -> None:
        """Yeni yayın açılışında veya oynatıcıya dönüşte mini mod kapatma bayrağını sıfırlar."""
        self._mini_dismissed = False

    def has_active_playback(self) -> bool:
        if self._user_stopped or not self._active_tab_id or self.player is None:
            return False
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is None:
            return False
        return bool(tab.started or tab.loading)

    def _mini_scaling(self) -> float:
        try:
            return max(0.75, float(self._get_widget_scaling()))
        except Exception:
            return 1.0

    def _compute_mini_container_logical(self) -> tuple[float, float]:
        sc = self._mini_scaling()
        container = getattr(self.app, "view_container", None) or self.master
        pw = 0
        ph = 0
        if container is not None and container.winfo_exists():
            pw = int(container.winfo_width() or 0)
            ph = int(container.winfo_height() or 0)
            if pw <= 40:
                pw = int(container.winfo_reqwidth() or 0)
            if ph <= 40:
                ph = int(container.winfo_reqheight() or 0)
        if pw <= 40 and hasattr(self.app, "winfo_width"):
            pw = max(640, int(self.app.winfo_width() or 1080))
        if ph <= 40 and hasattr(self.app, "winfo_height"):
            ph = max(400, int(self.app.winfo_height() or 680) - 64)
        return max(320.0, pw / sc), max(220.0, ph / sc)

    def _compute_mini_dimensions(self) -> tuple[int, int]:
        cw, ch = self._compute_mini_container_logical()
        pad = self._MINI_EDGE_MARGIN
        max_h = max(135, int(ch) - 2 * pad)
        max_w_by_h = max(self._MINI_MIN_W, int(round(max_h * 16.0 / 9.0)))
        max_w = max(self._MINI_MIN_W, min(self._MINI_MAX_W, int(round(cw * 0.78)), max_w_by_h))
        if self._mini_custom_w is not None:
            w = max(self._MINI_MIN_W, min(max_w, int(self._mini_custom_w)))
        else:
            w = min(self._MINI_DEFAULT_W, max(260, int(round(cw * 0.34))))
            w = max(self._MINI_MIN_W, min(max_w, w))
        h = int(round(w * 9.0 / 16.0))
        if h > max_h:
            h = max_h
            w = max(self._MINI_MIN_W, min(max_w, int(round(h * 16.0 / 9.0))))
            h = int(round(w * 9.0 / 16.0))
        return int(w), int(h)

    def _clamp_mini_pos(
        self,
        x: float,
        y: float,
        w: int,
        h: int,
        *,
        edge_margin: int | None = None,
    ) -> tuple[float, float]:
        cw, ch = self._compute_mini_container_logical()
        pad = float(self._MINI_EDGE_MARGIN if edge_margin is None else edge_margin)
        max_x = max(pad, cw - float(w) - pad)
        max_y = max(pad, ch - float(h) - pad)
        cx = max(pad, min(max_x, float(x)))
        cy = max(pad, min(max_y, float(y)))
        return cx, cy

    def _sync_mini_hud_content(self) -> None:
        if self._mini_hud is None or not self._mini_hud.winfo_exists():
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        ch = tab.channel if tab is not None else self.active_channel
        if tab is not None and tab.is_vod and tab.vod is not None:
            title = tab.vod.channel_slug or tab.title or "VOD"
            viewer_text = t("mini.vod_label")
            show_eye = False
        elif ch is not None:
            title = ch.display_name or ch.channel_slug
            if ch.is_live and int(ch.viewer_count or 0) > 0:
                viewer_text = format_compact_number(int(ch.viewer_count))
                show_eye = True
            elif ch.is_live:
                viewer_text = ""
                show_eye = False
            else:
                viewer_text = ""
                show_eye = False
        elif tab is not None:
            title = tab.title
            viewer_text = ""
            show_eye = False
        else:
            title = "ZenLive"
            viewer_text = ""
            show_eye = False

        muted = bool(self.app.current_prefs.muted) if getattr(self.app, "current_prefs", None) else False
        try:
            vol = int(round(self._active_control_bar().vol_slider.get()))
        except Exception:
            vol = 80

        self._mini_hud.update_content(
            title=title,
            viewer_text=viewer_text,
            show_eye=show_eye,
            volume=vol,
            muted=muted,
        )

    def _sync_mini_bar_content(self) -> None:
        self._sync_mini_hud_content()

    def _apply_mini_bar_theme(self, _palette: ThemePalette) -> None:
        self._sync_mini_hud_content()

    def _set_mini_hud_visible(self, visible: bool) -> None:
        hud = self._mini_hud
        if hud is None or not hud.winfo_exists():
            return
        if visible and self._mini_mode:
            self._sync_mini_hud_content()
            hud.show_for(self.video_holder)
        else:
            hud.hide()

    def _sync_mini_hud_geometry(self) -> None:
        if not self._mini_mode or self._mini_hud is None or not self._mini_hud.winfo_exists():
            return
        if self._mini_hud.is_shown:
            self._mini_hud.sync_geometry(self.video_holder, force=True)

    def _is_pointer_in_mini_player(self) -> bool:
        if not self._mini_mode or not self.video_holder.winfo_exists():
            return False
        pop = getattr(self, "_popover", None)
        if pop is not None and pop.winfo_exists():
            return True
        try:
            mx, my = self.winfo_pointerxy()
            for w in (self.video_holder, self._mini_hud):
                if w is None or not w.winfo_exists() or not w.winfo_ismapped():
                    continue
                rx = int(w.winfo_rootx())
                ry = int(w.winfo_rooty())
                rw = int(w.winfo_width())
                rh = int(w.winfo_height())
                if rw > 0 and rh > 0 and rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                    return True
        except Exception:
            return False
        return False

    def _start_mini_hover_watch(self) -> None:
        self._stop_mini_hover_watch()
        if self._mini_mode and self.winfo_exists():
            self._mini_hover_after_id = self.after(self._MINI_HOVER_POLL_MS, self._poll_mini_hover)

    def _stop_mini_hover_watch(self) -> None:
        if self._mini_hover_after_id:
            try:
                self.after_cancel(self._mini_hover_after_id)
            except Exception:
                pass
            self._mini_hover_after_id = None

    def _poll_mini_hover(self) -> None:
        self._mini_hover_after_id = None
        if not self.winfo_exists() or not self._mini_mode:
            return
        try:
            app_viewable = bool(self.app.winfo_viewable()) if hasattr(self.app, "winfo_viewable") else True
        except Exception:
            app_viewable = True

        if not app_viewable or self._mini_drag_moved:
            self._set_mini_hud_visible(False)
        elif self._mini_resize_active:
            if self._mini_hud is None or not self._mini_hud.is_shown:
                self._set_mini_hud_visible(True)
            else:
                self._mini_hud.sync_geometry(self.video_holder)
        else:
            hovered = self._is_pointer_in_mini_player()
            if hovered:
                if self._mini_hud is None or not self._mini_hud.is_shown:
                    self._set_mini_hud_visible(True)
                else:
                    self._mini_hud.sync_geometry(self.video_holder)
            elif self._mini_hud is not None and self._mini_hud.is_shown:
                self._set_mini_hud_visible(False)

        if self._mini_mode and self.winfo_exists():
            self._mini_hover_after_id = self.after(self._MINI_HOVER_POLL_MS, self._poll_mini_hover)

    def enter_mini_player(self, *, reset_to_top_left: bool = False) -> bool:
        """Aktif yayını kesmeden/yeniden yüklemeden saf 16:9 sürüklenebilir mini moda alır."""
        if not self.has_active_playback() or not self.winfo_exists():
            return False

        self._mini_dismissed = False
        if self._mini_custom_w is None:
            prefs = getattr(self.app, "current_prefs", None)
            extra = getattr(prefs, "extra", None) if prefs is not None else None
            if isinstance(extra, dict) and extra.get("mini_player_width") is not None:
                try:
                    saved_w = int(float(extra["mini_player_width"]))
                    if saved_w >= self._MINI_MIN_W:
                        self._mini_custom_w = saved_w
                except (TypeError, ValueError):
                    pass

        self._build_mini_hud()
        self._mini_applied_geom = None
        mini_w, mini_h = self._compute_mini_dimensions()
        self._mini_size = (mini_w, mini_h)
        if reset_to_top_left or self._mini_pos is None:
            self._mini_pos = (float(self._MINI_MARGIN), float(self._MINI_MARGIN))
        self._mini_pos = self._clamp_mini_pos(
            self._mini_pos[0],
            self._mini_pos[1],
            mini_w,
            mini_h,
            edge_margin=self._MINI_MARGIN if reset_to_top_left else self._MINI_EDGE_MARGIN,
        )

        p = self.theme_manager.current
        if not self._mini_mode:
            self._mini_mode = True
            self._cancel_video_pointer_gesture(restore_speed=True, immediate_hide=True)
            self._set_controls_overlay_visible(False, immediate=True)
            self._close_add_drawer(immediate=True)
            if getattr(self, "_popover", None) is not None:
                try:
                    self._popover.destroy()
                except Exception:
                    pass
                self._popover = None
            if self._fs_helper.active:
                self.exit_fullscreen()
            if self._theater_mode:
                self._theater_mode = False
                self._stop_pointer_watch()
                self.app.set_chrome_visible(topbar_visible=True)
                self._fs_controls_visible = True

            self.left_sidebar.grid_remove()
            self.chat_panel.grid_remove()
            self.stream_tab_bar.grid_remove()
            self.status_bar.grid_remove()
            self.controls_deck.grid_remove()
            if hasattr(self, "vod_panel") and self.vod_panel.winfo_exists():
                self.vod_panel.grid_remove()

            self.grid_remove()
            self.grid_propagate(False)

        self.configure(
            width=mini_w,
            height=mini_h,
            border_width=1,
            border_color=p.border_focus,
        )
        self._sync_mini_hud_content()
        self._set_mini_hud_visible(False)
        px, py = self._mini_pos
        self.place(x=int(round(px)), y=int(round(py)))
        self.lift()
        self._start_mini_hover_watch()
        return True

    def exit_mini_player(self, *, restore_grid: bool = True, reset_pos: bool = False) -> None:
        """Mini oynatıcıdan tam oynatıcı düzenine kesintisiz geri döner."""
        self._stop_mini_hover_watch()
        self._stop_mini_video_drag()
        self._cancel_mini_resize_tick()
        self._mini_drag_active = False
        self._mini_resize_active = False
        self._mini_resize_corner = ""
        self._mini_resize_target = None
        self._mini_applied_geom = None
        self._set_mini_hud_visible(False)
        if restore_grid:
            self._mini_dismissed = False
        if reset_pos:
            self._mini_pos = None
        if not self._mini_mode:
            return
        self._mini_mode = False

        self.place_forget()
        self.configure(border_width=0)
        self.grid_propagate(True)

        self.status_bar.grid(row=0, column=0, sticky="ew")
        self.controls_deck.grid(row=2, column=0, sticky="ew")
        self.stream_tab_bar.grid(row=0, column=1, columnspan=2, sticky="ew")
        self._apply_pane_visibility()
        self._style_mode_buttons(self.theme_manager.current)

        if restore_grid and self.winfo_exists():
            self.grid(row=0, column=0, sticky="nsew")
            self.lift()
            try:
                self.after(20, self.on_dpi_or_resize_changed)
            except Exception:
                pass

    def reposition_mini_player(self) -> None:
        """Pencere yeniden boyutlandığında mini oynatıcıyı güvenli sınırlar içinde tutar."""
        if not self._mini_mode or not self.winfo_exists():
            return
        mini_w, mini_h = self._compute_mini_dimensions()
        self._mini_size = (mini_w, mini_h)
        cur_pos = self._mini_pos or (float(self._MINI_MARGIN), float(self._MINI_MARGIN))
        self._mini_pos = self._clamp_mini_pos(
            cur_pos[0],
            cur_pos[1],
            mini_w,
            mini_h,
            edge_margin=self._MINI_EDGE_MARGIN,
        )
        self.configure(width=mini_w, height=mini_h)
        self.place(x=int(round(self._mini_pos[0])), y=int(round(self._mini_pos[1])))
        self.lift()
        self._sync_mini_hud_geometry()

    def return_from_mini_player(self) -> None:
        """Aktif yayın sekmesine kesintisiz biçimde geri döner."""
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        target_plat = (tab.platform if tab is not None else self.platform_id) or "kick"
        self.app.open_platform(target_plat)

    def close_mini_player(self) -> None:
        """Yalnızca mini oynatıcı penceresini kapatır; açık yayın ve oynatıcı çalışmayı sürdürür."""
        self._mini_dismissed = True
        self.exit_mini_player(restore_grid=False, reset_pos=True)
        try:
            self.grid_remove()
        except Exception:
            pass

    def _cancel_mini_resize_tick(self) -> None:
        aid = getattr(self, "_mini_resize_after_id", None)
        if aid:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
            self._mini_resize_after_id = None

    def _repaint_mini_backdrop(self) -> None:
        """Mini oynatıcı küçülürken veya taşınırken arkasında kalan alanı anında yeniden boyar."""
        if sys.platform != "win32" or not self.winfo_exists():
            return
        try:
            from ctypes import wintypes

            container = getattr(self.app, "view_container", None) or self.master
            if container is None or not container.winfo_exists() or not container.winfo_ismapped():
                return
            hwnd = int(container.winfo_id() or 0)
            if not hwnd:
                return
            u32 = ctypes.windll.user32
            u32.RedrawWindow.argtypes = [
                wintypes.HWND,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.UINT,
            ]
            u32.RedrawWindow.restype = wintypes.BOOL
            # RDW_INVALIDATE (0x0001) | RDW_UPDATENOW (0x0100); RDW_ERASE verilmez (titremeyi önler)
            u32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0100)
        except Exception:
            pass

    def _apply_mini_rect(
        self,
        x: float,
        y: float,
        w: int,
        h: int,
        *,
        sync_hud: bool = True,
        repaint_backdrop: bool = False,
    ) -> None:
        px = int(round(x))
        py = int(round(y))
        nw = int(w)
        nh = int(h)
        geom = (px, py, nw, nh)
        prev = self._mini_applied_geom
        if prev == geom:
            return

        if prev is None or prev[2] != nw or prev[3] != nh:
            self.configure(width=nw, height=nh)
        if prev is None or prev[0] != px or prev[1] != py:
            self.place(x=px, y=py)

        self._mini_size = (nw, nh)
        self._mini_pos = (float(x), float(y))
        self._mini_applied_geom = geom

        if sync_hud and self._mini_hud is not None and self._mini_hud.winfo_exists() and self._mini_hud.is_shown:
            target_rect: tuple[int, int, int, int] | None = None
            container = getattr(self.app, "view_container", None) or self.master
            if container is not None and container.winfo_exists() and container.winfo_ismapped():
                sc = self._mini_scaling()
                cx = int(container.winfo_rootx())
                cy = int(container.winfo_rooty())
                try:
                    bw = int(self.cget("border_width") or 0)
                except Exception:
                    bw = 0
                bw_px = int(round(bw * sc))
                target_rect = (
                    cx + int(round(px * sc)) + bw_px,
                    cy + int(round(py * sc)) + bw_px,
                    max(80, int(round(nw * sc)) - 2 * bw_px),
                    max(60, int(round(nh * sc)) - 2 * bw_px),
                )
            self._mini_hud.sync_geometry(self.video_holder, force=True, target_rect=target_rect)

        if repaint_backdrop and (
            prev is None
            or nw < prev[2]
            or nh < prev[3]
            or px != prev[0]
            or py != prev[1]
        ):
            self._repaint_mini_backdrop()

    def _on_mini_resize_start(self, corner: str, event: tk.Event) -> None:
        if not self._mini_mode:
            return
        self._cancel_mini_resize_tick()
        self._mini_resize_active = True
        self._mini_resize_corner = corner if corner in ("se", "sw", "ne", "nw") else "se"
        self._mini_drag_active = False
        self._mini_drag_moved = False
        self._mini_resize_start_ptr = (
            int(getattr(event, "x_root", 0)),
            int(getattr(event, "y_root", 0)),
        )
        cur_x, cur_y = self._mini_pos or (float(self._MINI_MARGIN), float(self._MINI_MARGIN))
        cur_w, cur_h = self._mini_size
        self._mini_resize_start_rect = (float(cur_x), float(cur_y), int(cur_w), int(cur_h))
        self._mini_resize_target = self._mini_resize_start_rect
        self._mini_applied_geom = (int(round(cur_x)), int(round(cur_y)), int(cur_w), int(cur_h))
        self.lift()

    def _on_mini_resize_motion(self, event: tk.Event) -> None:
        if not self._mini_mode or not self._mini_resize_active:
            return
        sc = self._mini_scaling()
        dx = (int(getattr(event, "x_root", 0)) - self._mini_resize_start_ptr[0]) / sc
        dy = (int(getattr(event, "y_root", 0)) - self._mini_resize_start_ptr[1]) / sc
        start_x, start_y, start_w, start_h = self._mini_resize_start_rect
        corner = self._mini_resize_corner or "se"

        sx = 1.0 if corner in ("se", "ne") else -1.0
        sy = 1.0 if corner in ("se", "sw") else -1.0
        w_from_x = start_w + sx * dx
        w_from_y = (start_h + sy * dy) * (16.0 / 9.0)
        raw_w = w_from_x if abs(dx) >= abs(dy * (16.0 / 9.0)) else w_from_y

        cw, ch = self._compute_mini_container_logical()
        pad = float(self._MINI_EDGE_MARGIN)
        anchor_right = start_x + float(start_w)
        anchor_bottom = start_y + float(start_h)

        avail_w = (cw - pad - start_x) if corner in ("se", "ne") else (anchor_right - pad)
        avail_h = (ch - pad - start_y) if corner in ("se", "sw") else (anchor_bottom - pad)
        max_w_by_anchor = min(avail_w, avail_h * (16.0 / 9.0))
        max_w = max(
            float(self._MINI_MIN_W),
            min(float(self._MINI_MAX_W), cw * 0.78, (ch - 2.0 * pad) * (16.0 / 9.0), max_w_by_anchor),
        )
        new_w = int(round(max(float(self._MINI_MIN_W), min(max_w, raw_w))))
        new_h = int(round(new_w * 9.0 / 16.0))

        new_x = start_x if corner in ("se", "ne") else (anchor_right - float(new_w))
        new_y = start_y if corner in ("se", "sw") else (anchor_bottom - float(new_h))
        clamped_x, clamped_y = self._clamp_mini_pos(new_x, new_y, new_w, new_h, edge_margin=self._MINI_EDGE_MARGIN)

        self._mini_resize_target = (clamped_x, clamped_y, new_w, new_h)
        self._mini_custom_w = new_w
        if self._mini_resize_after_id is None and self.winfo_exists():
            self._mini_resize_after_id = self.after(self._MINI_RESIZE_TICK_MS, self._tick_mini_resize)

    def _tick_mini_resize(self) -> None:
        self._mini_resize_after_id = None
        if not self.winfo_exists() or not self._mini_mode or not self._mini_resize_active:
            return
        target = self._mini_resize_target
        if target is None:
            return
        target_x, target_y, target_w, target_h = target
        cur_w = float(self._mini_size[0])
        diff = float(target_w) - cur_w

        if abs(diff) <= 1.2:
            self._apply_mini_rect(
                target_x,
                target_y,
                target_w,
                target_h,
                sync_hud=True,
                repaint_backdrop=True,
            )
            return

        next_w_f = cur_w + diff * self._MINI_RESIZE_EASE
        next_w = int(round(next_w_f))
        if next_w == int(round(cur_w)):
            next_w = int(cur_w + (1 if diff > 0 else -1))
        next_w = max(self._MINI_MIN_W, min(self._MINI_MAX_W, next_w))
        if (diff > 0 and next_w >= target_w) or (diff < 0 and next_w <= target_w):
            self._apply_mini_rect(
                target_x,
                target_y,
                target_w,
                target_h,
                sync_hud=True,
                repaint_backdrop=True,
            )
            return

        start_x, start_y, start_w, start_h = self._mini_resize_start_rect
        corner = self._mini_resize_corner or "se"
        anchor_right = start_x + float(start_w)
        anchor_bottom = start_y + float(start_h)
        next_h = int(round(next_w * 9.0 / 16.0))
        next_x = start_x if corner in ("se", "ne") else (anchor_right - float(next_w))
        next_y = start_y if corner in ("se", "sw") else (anchor_bottom - float(next_h))
        clamped_x, clamped_y = self._clamp_mini_pos(
            next_x,
            next_y,
            next_w,
            next_h,
            edge_margin=self._MINI_EDGE_MARGIN,
        )
        self._apply_mini_rect(
            clamped_x,
            clamped_y,
            next_w,
            next_h,
            sync_hud=True,
            repaint_backdrop=True,
        )
        if self._mini_resize_active and self.winfo_exists():
            self._mini_resize_after_id = self.after(self._MINI_RESIZE_TICK_MS, self._tick_mini_resize)

    def _on_mini_resize_end(self, _event: tk.Event) -> None:
        if not self._mini_resize_active:
            return
        self._cancel_mini_resize_tick()
        target = self._mini_resize_target
        self._mini_resize_active = False
        self._mini_resize_corner = ""
        self._mini_resize_target = None
        if target is not None:
            tx, ty, tw, th = target
            self._mini_custom_w = tw
            self._apply_mini_rect(tx, ty, tw, th, sync_hud=True, repaint_backdrop=True)
        self._sync_mini_hud_geometry()
        prefs = getattr(self.app, "current_prefs", None)
        save_fn = getattr(self.app, "save_user_preferences", None)
        if prefs is not None and callable(save_fn) and self._mini_custom_w is not None:
            if not isinstance(getattr(prefs, "extra", None), dict):
                prefs.extra = {}
            if prefs.extra.get("mini_player_width") != int(self._mini_custom_w):
                prefs.extra["mini_player_width"] = int(self._mini_custom_w)
                try:
                    save_fn(prefs, sync_player=False)
                except Exception as exc:
                    _log.debug("Mini oynatıcı boyutu kaydedilemedi: %s", exc)
        if self._mini_mode and self._is_pointer_in_mini_player():
            self._set_mini_hud_visible(True)

    def _on_mini_drag_start(self, event: tk.Event) -> None:
        if not self._mini_mode:
            return
        self._mini_drag_active = True
        self._mini_drag_moved = False
        self._mini_drag_start_ptr = (int(getattr(event, "x_root", 0)), int(getattr(event, "y_root", 0)))
        self._mini_drag_start_pos = self._mini_pos or (float(self._MINI_MARGIN), float(self._MINI_MARGIN))
        self.lift()

    def _on_mini_drag_motion(self, event: tk.Event) -> None:
        if not self._mini_mode or not self._mini_drag_active:
            return
        px_root = int(getattr(event, "x_root", 0))
        py_root = int(getattr(event, "y_root", 0))
        dx_phys = px_root - self._mini_drag_start_ptr[0]
        dy_phys = py_root - self._mini_drag_start_ptr[1]
        if abs(dx_phys) >= self._MINI_DRAG_CLICK_PX or abs(dy_phys) >= self._MINI_DRAG_CLICK_PX:
            if not self._mini_drag_moved:
                self._mini_drag_moved = True
                self._set_mini_hud_visible(False)
        sc = self._mini_scaling()
        raw_x = self._mini_drag_start_pos[0] + (dx_phys / sc)
        raw_y = self._mini_drag_start_pos[1] + (dy_phys / sc)
        mini_w, mini_h = self._mini_size
        clamped = self._clamp_mini_pos(raw_x, raw_y, mini_w, mini_h, edge_margin=self._MINI_EDGE_MARGIN)
        self._mini_pos = clamped
        self.place(x=int(round(clamped[0])), y=int(round(clamped[1])))
        self.lift()
        self._repaint_mini_backdrop()

    def _on_mini_drag_end(self, _event: tk.Event) -> None:
        self._mini_drag_active = False
        self._mini_drag_moved = False
        if self._mini_mode and self._is_pointer_in_mini_player():
            self._set_mini_hud_visible(True)

    def _start_mini_video_drag(self) -> None:
        if not self._mini_mode:
            return
        self._stop_mini_video_drag()
        try:
            mx, my = self.winfo_pointerxy()
        except Exception:
            mx, my = 0, 0
        self._mini_drag_active = True
        self._mini_drag_moved = False
        self._mini_drag_start_ptr = (int(mx), int(my))
        self._mini_drag_start_pos = self._mini_pos or (float(self._MINI_MARGIN), float(self._MINI_MARGIN))
        self.lift()
        self._mini_video_drag_after_id = self.after(self._MINI_DRAG_POLL_MS, self._poll_mini_video_drag)

    def _poll_mini_video_drag(self) -> None:
        self._mini_video_drag_after_id = None
        if not self.winfo_exists() or not self._mini_mode or not self._mini_drag_active:
            return
        if not self._is_primary_mouse_button_down():
            self._stop_mini_video_drag()
            if self._is_pointer_in_mini_player():
                self._set_mini_hud_visible(True)
            return
        try:
            mx, my = self.winfo_pointerxy()
        except Exception:
            mx, my = self._mini_drag_start_ptr
        dx_phys = int(mx) - self._mini_drag_start_ptr[0]
        dy_phys = int(my) - self._mini_drag_start_ptr[1]
        if abs(dx_phys) >= self._MINI_DRAG_CLICK_PX or abs(dy_phys) >= self._MINI_DRAG_CLICK_PX:
            if not self._mini_drag_moved:
                self._mini_drag_moved = True
                self._set_mini_hud_visible(False)
        if self._mini_drag_moved:
            sc = self._mini_scaling()
            raw_x = self._mini_drag_start_pos[0] + (dx_phys / sc)
            raw_y = self._mini_drag_start_pos[1] + (dy_phys / sc)
            mini_w, mini_h = self._mini_size
            clamped = self._clamp_mini_pos(raw_x, raw_y, mini_w, mini_h, edge_margin=self._MINI_EDGE_MARGIN)
            self._mini_pos = clamped
            self.place(x=int(round(clamped[0])), y=int(round(clamped[1])))
            self.lift()
            self._repaint_mini_backdrop()
        self._mini_video_drag_after_id = self.after(self._MINI_DRAG_POLL_MS, self._poll_mini_video_drag)

    def _stop_mini_video_drag(self) -> bool:
        if self._mini_video_drag_after_id:
            try:
                self.after_cancel(self._mini_video_drag_after_id)
            except Exception:
                pass
            self._mini_video_drag_after_id = None
        moved = bool(self._mini_drag_moved)
        self._mini_drag_active = False
        self._mini_drag_moved = False
        return moved
