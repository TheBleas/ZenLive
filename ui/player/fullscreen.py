"""64-bit güvenli Win32 çoklu monitör tam ekran ve tiyatro modu yönetimi."""

from __future__ import annotations

import ctypes
import logging
import sys
import time
import tkinter as tk
from typing import Any

import customtkinter as ctk

__all__ = ["_Win32FullscreenState", "_FullscreenMixin"]

_log = logging.getLogger(__name__)

if sys.platform == "win32":
    from ctypes import wintypes as _wintypes

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", _wintypes.DWORD),
            ("rcMonitor", _wintypes.RECT),
            ("rcWork", _wintypes.RECT),
            ("dwFlags", _wintypes.DWORD),
        ]

    class _WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", _wintypes.UINT),
            ("flags", _wintypes.UINT),
            ("showCmd", _wintypes.UINT),
            ("ptMinPosition", _wintypes.POINT),
            ("ptMaxPosition", _wintypes.POINT),
            ("rcNormalPosition", _wintypes.RECT),
        ]
else:
    _MONITORINFO = None  # type: ignore[assignment,misc]
    _WINDOWPLACEMENT = None  # type: ignore[assignment,misc]


class _Win32FullscreenState:
    """Pencereyi bulunduğu monitörde kenarlıksız tam ekrana geçirir ve eski konumuna döndürür."""

    GWL_STYLE = -16
    GWL_EXSTYLE = -20
    WS_POPUP = 0x80000000
    WS_VISIBLE = 0x10000000
    # WS_MAXIMIZE | WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU | WS_BORDER | WS_DLGFRAME
    WS_CHROME_MASK = 0x01CF0000 | 0x00800000 | 0x00400000
    # WS_EX_DLGMODALFRAME | WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE | WS_EX_STATICEDGE
    WS_EX_CHROME_MASK = 0x00000001 | 0x00000100 | 0x00000200 | 0x00020000
    HWND_TOP = 0
    SW_RESTORE = 9
    SW_MAXIMIZE = 3
    MONITOR_DEFAULTTONEAREST = 2
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_FRAMECHANGED = 0x0020
    SWP_NOZORDER = 0x0004
    SWP_NOOWNERZORDER = 0x0200
    SWP_SHOWWINDOW = 0x0040
    DWMWA_WINDOW_CORNER_PREFERENCE = 33
    DWMWCP_DEFAULT = 0
    DWMWCP_DONOTROUND = 1

    def __init__(self) -> None:
        self.active: bool = False
        self._saved_style: int = 0
        self._saved_exstyle: int = 0
        self._saved_rect: tuple[int, int, int, int] = (100, 100, 1320, 800)
        self._saved_placement: Any = None
        self._was_zoomed: bool = False
        self._used_tk_fallback: bool = False
        self._tk_fallback_was_zoomed: bool = False
        self._window_kept: bool = False
        self._win32_ready = False
        self._dwm_set_attr: Any = None
        if sys.platform == "win32":
            self._setup_win32_prototypes()

    def _setup_win32_prototypes(self) -> None:
        try:
            from ctypes import wintypes

            if _MONITORINFO is None or _WINDOWPLACEMENT is None:
                self._win32_ready = False
                return

            self._MONITORINFO = _MONITORINFO
            self._WINDOWPLACEMENT = _WINDOWPLACEMENT
            self._RECT = wintypes.RECT
            u32 = ctypes.WinDLL("user32", use_last_error=True)

            self._GetParent = u32.GetParent
            self._GetParent.argtypes = [wintypes.HWND]
            self._GetParent.restype = wintypes.HWND

            self._GetAncestor = u32.GetAncestor
            self._GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            self._GetAncestor.restype = wintypes.HWND

            self._IsZoomed = u32.IsZoomed
            self._IsZoomed.argtypes = [wintypes.HWND]
            self._IsZoomed.restype = wintypes.BOOL

            self._ShowWindow = u32.ShowWindow
            self._ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            self._ShowWindow.restype = wintypes.BOOL

            self._GetWindowRect = u32.GetWindowRect
            self._GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            self._GetWindowRect.restype = wintypes.BOOL

            self._GetWindowPlacement = u32.GetWindowPlacement
            self._GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
            self._GetWindowPlacement.restype = wintypes.BOOL

            self._SetWindowPlacement = u32.SetWindowPlacement
            self._SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
            self._SetWindowPlacement.restype = wintypes.BOOL

            self._MonitorFromWindow = u32.MonitorFromWindow
            self._MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            self._MonitorFromWindow.restype = wintypes.HMONITOR

            self._GetMonitorInfoW = u32.GetMonitorInfoW
            self._GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
            self._GetMonitorInfoW.restype = wintypes.BOOL

            self._GetWindowLongPtr = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
            self._GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
            self._GetWindowLongPtr.restype = ctypes.c_ssize_t

            self._SetWindowLongPtr = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            self._SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            self._SetWindowLongPtr.restype = ctypes.c_ssize_t

            self._SetWindowPos = u32.SetWindowPos
            self._SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            self._SetWindowPos.restype = wintypes.BOOL

            try:
                dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
                self._dwm_set_attr = dwm.DwmSetWindowAttribute
                self._dwm_set_attr.argtypes = [
                    wintypes.HWND,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                ]
                self._dwm_set_attr.restype = ctypes.c_long
            except Exception as exc:
                _log.debug("dwmapi kullanılamadı: %s", exc)
                self._dwm_set_attr = None

            self._win32_ready = True
        except Exception as exc:
            _log.debug("Win32 tam ekran prototipleri başlatılamadı: %s", exc)
            self._win32_ready = False

    def _set_corner_preference(self, hwnd: int, pref: int) -> None:
        if self._dwm_set_attr is None:
            return
        try:
            val = ctypes.c_int(pref)
            self._dwm_set_attr(
                hwnd,
                self.DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
        except Exception as exc:
            _log.debug("DWM pencere köşe tercihi ayarlanamadı: %s", exc)

    def _top_hwnd(self, window: tk.Tk | ctk.CTk) -> int:
        window.update_idletasks()
        raw = int(window.winfo_id())
        root = int(self._GetAncestor(raw, 2) or 0)  # GA_ROOT = 2
        if root:
            return root
        parent = int(self._GetParent(raw) or 0)
        return parent or raw

    def _apply_win32_monitor_fullscreen(self, hwnd: int, base_style: int, base_exstyle: int) -> bool:
        hmon = self._MonitorFromWindow(hwnd, self.MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return False
        mi = self._MONITORINFO()
        mi.cbSize = ctypes.sizeof(self._MONITORINFO)
        if not self._GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return False

        mr = mi.rcMonitor
        new_style = (base_style & ~self.WS_CHROME_MASK) | self.WS_POPUP | self.WS_VISIBLE
        new_exstyle = base_exstyle & ~self.WS_EX_CHROME_MASK
        pos_flags = self.SWP_FRAMECHANGED | self.SWP_SHOWWINDOW | self.SWP_NOOWNERZORDER

        self._SetWindowLongPtr(hwnd, self.GWL_STYLE, new_style)
        self._SetWindowLongPtr(hwnd, self.GWL_EXSTYLE, new_exstyle)
        self._set_corner_preference(hwnd, self.DWMWCP_DONOTROUND)
        self._SetWindowPos(
            hwnd,
            self.HWND_TOP,
            mr.left,
            mr.top,
            mr.right - mr.left,
            mr.bottom - mr.top,
            pos_flags,
        )
        if self._IsZoomed(hwnd):
            self._ShowWindow(hwnd, self.SW_RESTORE)
            self._SetWindowLongPtr(hwnd, self.GWL_STYLE, new_style)
            self._SetWindowLongPtr(hwnd, self.GWL_EXSTYLE, new_exstyle)
            self._set_corner_preference(hwnd, self.DWMWCP_DONOTROUND)
            self._SetWindowPos(
                hwnd,
                self.HWND_TOP,
                mr.left,
                mr.top,
                mr.right - mr.left,
                mr.bottom - mr.top,
                pos_flags,
            )
        return True

    def enter(self, window: tk.Tk | ctk.CTk, *, keep_window: bool = False) -> None:
        """Tam ekrana geçer. Pencere zaten ekranı kaplıyorsa ``keep_window`` ile yalnızca durum değişir."""
        if self.active:
            return
        self._window_kept = keep_window
        if keep_window:
            self.active = True
            return
        self._used_tk_fallback = False
        self._tk_fallback_was_zoomed = False
        if self._win32_ready:
            try:
                hwnd = self._top_hwnd(window)
                was_zoomed = bool(self._IsZoomed(hwnd))
                wp = self._WINDOWPLACEMENT()
                wp.length = ctypes.sizeof(self._WINDOWPLACEMENT)
                saved_placement = wp if self._GetWindowPlacement(hwnd, ctypes.byref(wp)) else None
                rect = self._RECT()
                self._GetWindowRect(hwnd, ctypes.byref(rect))
                saved_rect = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
                saved_style = int(self._GetWindowLongPtr(hwnd, self.GWL_STYLE))
                saved_exstyle = int(self._GetWindowLongPtr(hwnd, self.GWL_EXSTYLE))

                if self._apply_win32_monitor_fullscreen(hwnd, saved_style, saved_exstyle):
                    self._was_zoomed = was_zoomed
                    self._saved_placement = saved_placement
                    self._saved_rect = saved_rect
                    self._saved_style = saved_style
                    self._saved_exstyle = saved_exstyle
                    self.active = True
                    return
            except Exception as exc:
                _log.warning("Win32 tam ekrana giriş hatası: %s", exc)
                self._saved_style = 0
                self._saved_placement = None

        try:
            try:
                if str(window.state()).lower() == "zoomed":
                    self._tk_fallback_was_zoomed = True
                    window.state("normal")
                    window.update_idletasks()
            except Exception:
                pass
            window.attributes("-fullscreen", True)
            self._used_tk_fallback = True
            self.active = True
        except Exception as exc:
            _log.debug("Tk tam ekrana giriş hatası: %s", exc)

    def reapply_bounds(self, window: tk.Tk | ctk.CTk) -> None:
        if not self.active or self._window_kept or self._used_tk_fallback or not self._win32_ready:
            return
        try:
            hwnd = self._top_hwnd(window)
            base_style = self._saved_style or int(self._GetWindowLongPtr(hwnd, self.GWL_STYLE))
            base_exstyle = self._saved_exstyle or int(self._GetWindowLongPtr(hwnd, self.GWL_EXSTYLE))
            self._apply_win32_monitor_fullscreen(hwnd, base_style, base_exstyle)
        except Exception as exc:
            _log.debug("Win32 tam ekran sınırları yeniden uygulanamadı: %s", exc)

    def leave(self, window: tk.Tk | ctk.CTk) -> None:
        if not self.active:
            return
        self.active = False
        if self._window_kept:
            self._window_kept = False
            return
        if not self._used_tk_fallback and self._win32_ready and self._saved_style:
            try:
                hwnd = self._top_hwnd(window)
                # WS_MAXIMIZE bayrağı varsa SetWindowPlacement/ShowWindow ile temiz geçiş yap
                restored_style = self._saved_style & ~0x01000000
                self._SetWindowLongPtr(hwnd, self.GWL_STYLE, restored_style)
                self._SetWindowLongPtr(hwnd, self.GWL_EXSTYLE, self._saved_exstyle)
                self._set_corner_preference(hwnd, self.DWMWCP_DEFAULT)
                if self._saved_placement is not None:
                    self._SetWindowPlacement(hwnd, ctypes.byref(self._saved_placement))
                    self._SetWindowPos(
                        hwnd,
                        0,
                        0,
                        0,
                        0,
                        0,
                        self.SWP_NOMOVE
                        | self.SWP_NOSIZE
                        | self.SWP_NOZORDER
                        | self.SWP_NOOWNERZORDER
                        | self.SWP_FRAMECHANGED
                        | self.SWP_SHOWWINDOW,
                    )
                else:
                    x, y, w, h = self._saved_rect
                    self._SetWindowPos(
                        hwnd,
                        0,
                        x,
                        y,
                        max(640, w),
                        max(420, h),
                        self.SWP_NOZORDER | self.SWP_NOOWNERZORDER | self.SWP_FRAMECHANGED | self.SWP_SHOWWINDOW,
                    )
                    if self._was_zoomed:
                        self._ShowWindow(hwnd, self.SW_MAXIMIZE)
                self._saved_style = 0
                self._saved_placement = None
                if hasattr(window, "theme_manager"):
                    window.theme_manager.apply_win11_titlebar(window)
                return
            except Exception as exc:
                _log.debug("Win32 tam ekrandan çıkış hatası: %s", exc)

        try:
            window.attributes("-fullscreen", False)
            if self._tk_fallback_was_zoomed:
                window.state("zoomed")
        except Exception as exc:
            _log.debug("Tk tam ekrandan çıkış hatası: %s", exc)
        finally:
            self._used_tk_fallback = False
            self._tk_fallback_was_zoomed = False


class _FullscreenMixin:
    """PlayerView için tam ekran, tiyatro modu, fare izleme ve bölme görünürlüğü metotları."""

    # Ekranı kaplayan kiplerde sabit öğelerin ekranda kalabileceği süreler (OLED yanma izi önlemi)
    _CHAT_INPUT_HOLD_SEC: float = 20.0
    _CHAT_CARD_HOLD_SEC: float = 8.0
    _STATE_CARD_HOLD_SEC: float = 30.0
    _CHAT_PAUSE_HOLD_SEC: float = 60.0
    _state_card_hidden: bool = False
    _state_card_since: float = 0.0
    _idle_chrome_hidden: bool = False

    def _covers_screen(self) -> bool:
        """Yayın ekranın tamamını kaplıyorsa True döner (tam ekran veya F11 ile tiyatro modu)."""
        if self._vod_panel_open:
            return False
        return self._fs_helper.active or (
            self._theater_mode and bool(getattr(self.app, "is_app_fullscreen", False))
        )

    def _is_idle_immersive(self) -> bool:
        return self._covers_screen() and not self._fs_controls_visible

    def _pointer_in_app(self, mx: int, my: int) -> bool:
        x, y = self.app.winfo_rootx(), self.app.winfo_rooty()
        return x <= mx < x + self.app.winfo_width() and y <= my < y + self.app.winfo_height()

    def _note_user_activity(self, _event: tk.Event | None = None) -> None:
        """Yazı yazmayı da fare hareketi gibi etkinlik sayar."""
        self._last_pointer_move_ts = time.monotonic()
        if self._is_idle_immersive():
            self._fs_controls_visible = True
            self._sync_overlay_bar()

    def _hold_chat_cards(self) -> None:
        """Yeni gelen anket/sabit mesaj kartını, kontroller gizliyken de kısa süre gösterir."""
        self._chat_cards_hold_until = time.monotonic() + self._CHAT_CARD_HOLD_SEC
        self._sync_idle_chrome()

    def _set_state_card_visible(self, show: bool) -> None:
        if show == (not self._state_card_hidden):
            return
        self._state_card_hidden = not show
        if show:
            self.overlay_card.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.overlay_card.place_forget()

    def _chat_input_in_use(self) -> bool:
        if self._emote_picker_open or self.chat_input_entry.get():
            return True
        try:
            focused = self.focus_get()
        except Exception:
            return False
        return focused is not None and str(focused).startswith(str(self.chat_input_bar))

    def _sync_idle_chrome(self) -> None:
        """Ekranı kaplayan kiplerde, fare durunca sohbetin sabit öğelerini ve imleci gizler."""
        now = time.monotonic()
        idle_for = now - self._last_pointer_move_ts
        quiet = self._is_idle_immersive()

        hide_input = quiet and (idle_for >= self._CHAT_INPUT_HOLD_SEC or not self._chat_input_in_use())
        if hide_input and not self._chat_input_idle_hidden and self.chat_input_bar.winfo_manager() == "grid":
            self._chat_input_idle_hidden = True
            # Satır yüksekliği korunur; böylece mesajlar her fare hareketinde zıplamaz
            self.chat_panel.grid_rowconfigure(3, minsize=self.chat_input_bar.winfo_height())
            self._close_emote_picker()
            self.chat_input_bar.grid_remove()
            if not self.chat_input_entry.get():
                self.focus_set()
        elif not hide_input and self._chat_input_idle_hidden:
            self._chat_input_idle_hidden = False
            self.chat_input_bar.grid()
            self.chat_panel.grid_rowconfigure(3, minsize=0)

        hide_cards = quiet and now >= self._chat_cards_hold_until
        if hide_cards and not self._chat_cards_idle_hidden and self.chat_overlay_stack.winfo_manager() == "grid":
            self._chat_cards_idle_hidden = True
            self.chat_panel.grid_rowconfigure(1, minsize=self.chat_overlay_stack.winfo_height())
            self.chat_overlay_stack.grid_remove()
        elif not hide_cards and self._chat_cards_idle_hidden:
            self._chat_cards_idle_hidden = False
            self.chat_overlay_stack.grid(row=1, column=0, sticky="ew", padx=(1, 0))
            self.chat_panel.grid_rowconfigure(1, minsize=0)

        if quiet and not self._chat_auto_scroll and idle_for >= self._CHAT_PAUSE_HOLD_SEC:
            self._resume_chat_autoscroll()

        self._set_state_card_visible(
            not (quiet and now - max(self._last_pointer_move_ts, self._state_card_since) >= self._STATE_CARD_HOLD_SEC)
        )

        if quiet != self._idle_chrome_hidden:
            self._idle_chrome_hidden = quiet
            tk.Frame.configure(self, cursor="none" if quiet else "")
            self.chat_text.configure(cursor="none" if quiet else "arrow")
            if quiet:
                self.new_msgs_btn.place_forget()
            elif not self._chat_auto_scroll:
                self._place_new_msgs_btn()

    def _toggle_fullscreen_chat(self) -> None:
        """Tam ekrandan çıkmadan sohbeti sağ tarafta açar/kapatır."""
        self._fs_chat_open = not self._fs_chat_open
        self._fs_controls_visible = True
        self._last_pointer_move_ts = time.monotonic()
        self._apply_pane_visibility()
        self._style_mode_buttons(self.theme_manager.current)

    def toggle_theater_mode(self) -> None:
        if self._fs_helper.active:
            self._toggle_fullscreen_chat()
            return
        self._theater_mode = not self._theater_mode
        if self._theater_mode:
            # Tiyatro modunda (tam ekran olmasa da) sohbet paneli açık gelir
            self._theater_chat_open = True
            self.app.set_chrome_visible(topbar_visible=False)
            self._fs_controls_visible = True
            try:
                self._last_pointer_xy = self.winfo_pointerxy()
            except Exception as exc:
                _log.debug("Fare konumu alınamadı: %s", exc)
            self._last_pointer_move_ts = time.monotonic()
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)
            self._start_fullscreen_pointer_watch()
        else:
            self._stop_pointer_watch()
            self.app.set_chrome_visible(topbar_visible=True)
            self._fs_controls_visible = True
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)

    def toggle_fullscreen(self) -> None:
        if self._fs_helper.active:
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self) -> None:
        if self._fs_helper.active or getattr(self, "_fs_transitioning", False) or self._vod_panel_open:
            return
        self._fs_transitioning = True
        try:
            self._fs_chat_open = False
            self.app.set_chrome_visible(topbar_visible=False)
            self._fs_helper.enter(self.app, keep_window=bool(getattr(self.app, "is_app_fullscreen", False)))
            self._fs_controls_visible = True
            try:
                self._last_pointer_xy = self.winfo_pointerxy()
            except Exception as exc:
                _log.debug("Tam ekranda fare konumu alınamadı: %s", exc)
            self._last_pointer_move_ts = time.monotonic()
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)
            self._start_fullscreen_pointer_watch()
            self.after(60, self._sync_overlay_bar)
            self.after(180, self._sync_overlay_bar)
        finally:
            self._fs_transitioning = False

    def exit_fullscreen(self) -> None:
        if not self._fs_helper.active or getattr(self, "_fs_transitioning", False):
            return
        self._fs_transitioning = True
        try:
            self._fs_chat_open = False
            self._fs_helper.leave(self.app)
            if self._theater_mode:
                self.app.set_chrome_visible(topbar_visible=False)
                self._fs_controls_visible = True
                self._last_pointer_move_ts = time.monotonic()
                self._start_fullscreen_pointer_watch()
            else:
                self._stop_pointer_watch()
                self.app.set_chrome_visible(topbar_visible=True)
                self._fs_controls_visible = True
            self._apply_pane_visibility()
            self._style_mode_buttons(self.theme_manager.current)
            self.after(60, self._sync_overlay_bar)
        finally:
            self._fs_transitioning = False

    def handle_escape(self) -> None:
        if getattr(self, "_add_drawer_open", False):
            self._close_add_drawer()
        elif self._fs_helper.active:
            self.exit_fullscreen()
        elif self._theater_mode:
            self.toggle_theater_mode()
        elif getattr(self.app, "is_app_fullscreen", False):
            self.app.toggle_app_fullscreen()

    def _stop_pointer_watch(self) -> None:
        if self._fs_poll_after_id:
            try:
                self.after_cancel(self._fs_poll_after_id)
            except Exception as exc:
                _log.debug("İşaretçi zamanlayıcısı iptal hatası: %s", exc)
            self._fs_poll_after_id = None

    def _on_stage_pointer_motion(self, _event: tk.Event | None = None) -> None:
        if not (self._fs_helper.active or self._theater_mode):
            return
        try:
            mx, my = self.winfo_pointerxy()
        except Exception as exc:
            _log.debug("Hareket olayında fare konumu alınamadı: %s", exc)
            return
        if abs(mx - self._last_pointer_xy[0]) < 3 and abs(my - self._last_pointer_xy[1]) < 3:
            return
        self._last_pointer_xy = (mx, my)
        self._last_pointer_move_ts = time.monotonic()
        if not self._fs_controls_visible:
            self._fs_controls_visible = True
            self._sync_overlay_bar()

    def _start_fullscreen_pointer_watch(self) -> None:
        self._stop_pointer_watch()
        self._poll_fullscreen_pointer()

    def _poll_fullscreen_pointer(self) -> None:
        self._fs_poll_after_id = None
        if not self.winfo_exists() or not (self._fs_helper.active or self._theater_mode):
            return
        try:
            mx, my = self.winfo_pointerxy()
            dx = abs(mx - self._last_pointer_xy[0])
            dy = abs(my - self._last_pointer_xy[1])
            now = time.monotonic()
            moved = dx >= 3 or dy >= 3
            if moved:
                self._last_pointer_xy = (mx, my)
            # Fare başka monitörde geziniyorsa kontroller bu ekranda açık kalmasın
            if moved and self._pointer_in_app(mx, my):
                self._last_pointer_move_ts = now
                if not self._fs_controls_visible:
                    self._fs_controls_visible = True
                    self._sync_overlay_bar()
            else:
                hovering_deck = False
                overlay_win = self._controls_overlay_win
                if (
                    self._fs_controls_visible
                    and overlay_win is not None
                    and overlay_win.winfo_exists()
                    and overlay_win.winfo_ismapped()
                ):
                    try:
                        bx = int(overlay_win.winfo_rootx())
                        by = int(overlay_win.winfo_rooty())
                        bw = int(overlay_win.winfo_width())
                        bh = int(overlay_win.winfo_height())
                        hovering_deck = (bx <= mx <= bx + bw) and ((by - 14) <= my <= by + bh)
                    except Exception:
                        hovering_deck = False
                popover_open = self._popover is not None and self._popover.winfo_exists()
                if (
                    self._fs_controls_visible
                    and not hovering_deck
                    and not popover_open
                    and not self._scrubbing
                    and (now - self._last_pointer_move_ts) >= 2.4
                ):
                    self._fs_controls_visible = False
                    self._sync_overlay_bar()
            self._sync_idle_chrome()
        except Exception as exc:
            _log.debug("Tam ekran işaretçi yoklama hatası: %s", exc)
        self._fs_poll_after_id = self.after(180, self._poll_fullscreen_pointer)

    def _sync_overlay_bar(self) -> None:
        if not self.winfo_exists():
            return
        immersive = self._fs_helper.active or self._theater_mode
        try:
            if immersive:
                # Tam ekran ve tiyatro modunda gömülü barı kaldır, video alanını hiç küçültme;
                # kontrol barını video üzerinde yarı saydam yüzen katman olarak göster/gizle.
                self._docked_bar.deck.grid_remove()
                self.video_holder.grid_configure(row=1, column=0, sticky="nsew")
                self._set_controls_overlay_visible(bool(self._fs_controls_visible))
            else:
                self._set_controls_overlay_visible(False, immediate=True)
                self._docked_bar.deck.grid(row=2, column=0, sticky="ew")
                self.video_holder.grid_configure(row=1, column=0, sticky="nsew")
            if self._speed_pill is not None and self._speed_pill.is_visible:
                self._speed_pill.reposition(self.video_holder)
            self._sync_idle_chrome()
        except Exception as exc:
            _log.debug("Overlay bar senkronizasyon hatası: %s", exc)

    def _apply_pane_visibility(self) -> None:
        in_fs = self._fs_helper.active
        immersive = in_fs or self._theater_mode
        show_left = self._sidebar_open and not immersive

        if show_left:
            self.left_sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        else:
            self.left_sidebar.grid_remove()

        if self._covers_screen():
            self.stream_tab_bar.grid_remove()
        else:
            self.stream_tab_bar.grid(row=0, column=1, columnspan=2, sticky="ew")
        if immersive:
            self.status_bar.grid_remove()

        if self._vod_panel_open and not in_fs:
            self.center_stage.grid_remove()
            show_right = self._theater_chat_open if self._theater_mode else self._chat_open
            if show_right:
                self.vod_panel.grid(row=1, column=1, columnspan=1, sticky="nsew")
                self.chat_panel.grid(row=1, column=2, sticky="nsew")
            else:
                self.chat_panel.grid_remove()
                self.vod_panel.grid(row=1, column=1, columnspan=2, sticky="nsew")
            if hasattr(self, "_update_chat_channel_header"):
                self._update_chat_channel_header()
            self._sync_overlay_bar()
            return

        self.vod_panel.grid_remove()
        if hasattr(self, "_update_chat_channel_header"):
            self._update_chat_channel_header()
        self.center_stage.grid(row=1, column=1, sticky="nsew")

        if in_fs:
            show_right = self._fs_chat_open
        elif self._theater_mode:
            show_right = self._theater_chat_open
        else:
            show_right = self._chat_open
        if show_right:
            self.chat_panel.grid(row=1, column=2, sticky="nsew")
        else:
            self.chat_panel.grid_remove()

        if not immersive:
            self.status_bar.grid(row=0, column=0, sticky="ew")
        self.center_stage.grid_configure(row=1, column=1, sticky="nsew")
        self.video_holder.grid_configure(row=1, column=0, sticky="nsew")
        self.after_idle(self._sync_overlay_bar)
