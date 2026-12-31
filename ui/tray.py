"""ZenLive sistem tepsisi (System Tray) yöneticisi: pystray + yerel Win32 yedeği."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable, Sequence
from typing import Any

from assets.logo_assets import ensure_app_icons
from core.config import APP_NAME, ASSETS_DIR
from core.i18n import get_language, t
from core.models import ChannelInfo
from ui.widgets import ellipsize, format_compact_viewers, send_windows_desktop_notification

try:
    import pystray  # type: ignore[import-not-found]
    from PIL import Image
except Exception:
    pystray = None
    Image = None  # type: ignore[assignment]

__all__ = ["SystemTrayManager", "build_live_channel_entries"]

_log = logging.getLogger(__name__)
_MAX_TRAY_CHANNELS = 12


def build_live_channel_entries(
    channels: Sequence[ChannelInfo],
    limit: int = _MAX_TRAY_CHANNELS,
) -> list[tuple[str, ChannelInfo]]:
    """Tepsi menüsünde gösterilecek canlı kanalları sıralayıp okunabilir etiketlerle döner."""
    live = [ch for ch in channels if ch.is_live]
    live.sort(
        key=lambda c: (-int(c.viewer_count or 0), (c.display_name or c.channel_slug).lower())
    )
    entries: list[tuple[str, ChannelInfo]] = []
    for ch in live[: max(1, int(limit))]:
        name = ellipsize((ch.display_name or ch.channel_slug).strip(), 22)
        plat = "Kick" if (ch.platform or "").lower() == "kick" else (ch.platform or "").capitalize()
        viewers = int(ch.viewer_count or 0)
        if viewers > 0:
            label = f"● {name} ({plat}) — {format_compact_viewers(viewers)}"
        else:
            label = f"● {name} ({plat})"
        entries.append((label, ch))
    return entries


class SystemTrayManager:
    """Pencere simge durumuna/tepsiye küçültüldüğünde çalışan sistem tepsisi yöneticisi."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_watch_channel: Callable[[ChannelInfo], None],
        on_quit: Callable[[], None],
        call_ui: Callable[[Callable[[], Any]], None] | None = None,
        icon_path: str | None = None,
    ) -> None:
        self._on_open = on_open
        self._on_watch_channel = on_watch_channel
        self._on_quit = on_quit
        self._call_ui = call_ui or (lambda fn: fn())
        self._icon_path = icon_path or ""

        self._lock = threading.RLock()
        self._channels: list[ChannelInfo] = []
        self._menu_sig: Any = None
        self._running = False
        self._stop_requested = False

        # pystray durumu
        self._pystray_icon: Any = None
        self._pystray_thread: threading.Thread | None = None

        # Win32 yedeği durumu
        self._win32_thread: threading.Thread | None = None
        self._win32_hwnd: int = 0
        self._win32_nid: Any = None
        self._win32_started_ev = threading.Event()
        self._win32_wndproc_ref: Any = None

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def backend_name(self) -> str:
        if pystray is not None and Image is not None:
            return "pystray"
        if sys.platform == "win32":
            return "win32"
        return "none"

    def _resolve_icons(self) -> tuple[str, str]:
        if self._icon_path and os.path.isfile(self._icon_path):
            png_cand = os.path.join(os.path.dirname(self._icon_path), "zenlive_logo.png")
            return (png_cand if os.path.isfile(png_cand) else self._icon_path), self._icon_path
        try:
            png_path, ico_path = ensure_app_icons(ASSETS_DIR)
            return png_path, ico_path
        except Exception:
            return "", ""

    def get_live_entries(self) -> list[tuple[str, ChannelInfo]]:
        with self._lock:
            snapshot = list(self._channels)
        return build_live_channel_entries(snapshot, limit=_MAX_TRAY_CHANNELS)

    def update_channels(self, channels: Sequence[ChannelInfo]) -> None:
        # Menüde görünen satırlar değişmediyse menü yeniden kurulmaz.
        entries = build_live_channel_entries(channels, limit=_MAX_TRAY_CHANNELS)
        sig = (get_language(), tuple((label, c.key) for label, c in entries))
        with self._lock:
            self._channels = list(channels)
            icon = self._pystray_icon
            if icon is not None and (id(icon), sig) == self._menu_sig:
                return
            self._menu_sig = (id(icon), sig)
        if icon is not None:
            try:
                icon.menu = self._build_pystray_menu()
                icon.update_menu()
            except Exception:
                pass

    def start(self) -> bool:
        with self._lock:
            if self._running:
                return True
            self._stop_requested = False

        if pystray is not None and Image is not None:
            if self._start_pystray():
                return True

        if sys.platform == "win32":
            return self._start_win32()
        return False

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
            self._running = False
            icon = self._pystray_icon
            self._pystray_icon = None
            hwnd = self._win32_hwnd

        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

        if hwnd and sys.platform == "win32":
            try:
                from ctypes import wintypes

                post_msg = ctypes.windll.user32.PostMessageW
                post_msg.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
                post_msg.restype = wintypes.BOOL
                post_msg(wintypes.HWND(hwnd), 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass

    def notify(self, title: str, message: str, *, kind: str = "info") -> bool:
        if not (message or "").strip():
            return False
        clean_title = (title or APP_NAME).strip() or APP_NAME

        with self._lock:
            icon = self._pystray_icon
            running = self._running

        if icon is not None and running:
            try:
                if getattr(icon, "HAS_NOTIFICATION", False):
                    icon.notify(message, clean_title)
                    return True
            except Exception:
                pass

        _, ico_path = self._resolve_icons()
        return send_windows_desktop_notification(
            clean_title,
            message,
            kind=kind,
            icon_path=ico_path or None,
        )

    # ------------------------------------------------------------------
    # pystray Arka Ucu
    # ------------------------------------------------------------------

    def _build_pystray_menu(self) -> Any:
        entries = self.get_live_entries()
        if entries:
            ch_items = [
                pystray.MenuItem(
                    lbl,
                    lambda _ic, _it, c=ch: self._call_ui(lambda target=c: self._on_watch_channel(target)),
                )
                for lbl, ch in entries
            ]
        else:
            ch_items = [
                pystray.MenuItem(t("tray.no_live"), lambda *_a: None, enabled=False)
            ]

        return pystray.Menu(
            pystray.MenuItem(
                t("tray.open"),
                lambda *_a: self._call_ui(self._on_open),
                default=True,
            ),
            pystray.MenuItem(
                f"{t('sidebar.tab_live')} ({len(entries)})",
                pystray.Menu(*ch_items),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                t("tray.quit"),
                lambda *_a: self._call_ui(self._on_quit),
            ),
        )

    def _start_pystray(self) -> bool:
        png_path, ico_path = self._resolve_icons()
        img_obj = None
        for cand in (ico_path, png_path):
            if cand and os.path.isfile(cand):
                try:
                    img_obj = Image.open(cand).convert("RGBA")
                    break
                except Exception:
                    continue
        if img_obj is None:
            img_obj = Image.new("RGBA", (64, 64), (20, 20, 24, 255))

        try:
            icon = pystray.Icon(
                "ZenLive",
                img_obj,
                APP_NAME,
                menu=self._build_pystray_menu(),
            )
            with self._lock:
                self._pystray_icon = icon
                self._running = True

            def _runner() -> None:
                try:
                    icon.run()
                except Exception:
                    _log.exception("pystray çalışma döngüsü hatası")
                finally:
                    with self._lock:
                        if self._pystray_icon is icon:
                            self._pystray_icon = None
                            self._running = False

            t = threading.Thread(target=_runner, daemon=True, name="ZenTrayPystray")
            self._pystray_thread = t
            t.start()
            return True
        except Exception:
            with self._lock:
                self._pystray_icon = None
                self._running = False
            return False

    # ------------------------------------------------------------------
    # Saf Win32 Shell_NotifyIconW Arka Ucu (Ek Bağımlılık Gerektirmez)
    # ------------------------------------------------------------------

    def _start_win32(self) -> bool:
        self._win32_started_ev.clear()
        with self._lock:
            self._running = True

        t = threading.Thread(target=self._run_win32_loop, daemon=True, name="ZenTrayWin32")
        self._win32_thread = t
        t.start()
        self._win32_started_ev.wait(timeout=2.0)
        with self._lock:
            return self._running and bool(self._win32_hwnd)

    def _run_win32_loop(self) -> None:
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        s32 = ctypes.windll.shell32

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(
            LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HICON),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
            ]

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", ctypes.c_wchar * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", ctypes.c_wchar * 256),
                ("uTimeout_or_Version", wintypes.UINT),
                ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID),
                ("hBalloonIcon", wintypes.HICON),
            ]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", POINT),
            ]

        u32.DefWindowProcW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        u32.DefWindowProcW.restype = LRESULT

        k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k32.GetModuleHandleW.restype = wintypes.HMODULE

        u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u32.RegisterClassW.restype = wintypes.ATOM
        u32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        u32.UnregisterClassW.restype = wintypes.BOOL

        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL

        u32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        u32.LoadImageW.restype = wintypes.HANDLE
        u32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        u32.LoadIconW.restype = wintypes.HICON
        u32.DestroyIcon.argtypes = [wintypes.HICON]
        u32.DestroyIcon.restype = wintypes.BOOL

        u32.CreatePopupMenu.argtypes = []
        u32.CreatePopupMenu.restype = wintypes.HMENU
        u32.DestroyMenu.argtypes = [wintypes.HMENU]
        u32.DestroyMenu.restype = wintypes.BOOL
        u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u32.AppendMenuW.restype = wintypes.BOOL
        u32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        u32.SetMenuDefaultItem.restype = wintypes.BOOL
        u32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        u32.TrackPopupMenu.restype = wintypes.BOOL

        u32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u32.GetCursorPos.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.PostQuitMessage.argtypes = [ctypes.c_int]
        u32.PostQuitMessage.restype = None

        u32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        u32.GetMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u32.DispatchMessageW.restype = LRESULT

        s32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        s32.Shell_NotifyIconW.restype = wintypes.BOOL

        wm_tray = 0x8001  # WM_APP + 1
        wm_lbuttonup = 0x0202
        wm_lbuttondblclk = 0x0203
        wm_rbuttonup = 0x0205
        wm_contextmenu = 0x007B
        wm_close = 0x0010
        wm_destroy = 0x0002

        _, ico_path = self._resolve_icons()
        hinstance = k32.GetModuleHandleW(None)
        class_name = f"ZenLiveTrayWnd_{id(self)}"

        def _show_menu(hwnd_val: int) -> None:
            entries = self.get_live_entries()
            hmenu = u32.CreatePopupMenu()
            hsub = u32.CreatePopupMenu()
            if not hmenu:
                if hsub:
                    u32.DestroyMenu(hsub)
                return

            MF_STRING = 0x0000
            MF_GRAYED = 0x0001
            MF_POPUP = 0x0010
            MF_SEPARATOR = 0x0800
            TPM_LEFTALIGN = 0x0000
            TPM_BOTTOMALIGN = 0x0020
            TPM_RETURNCMD = 0x0100
            TPM_NONOTIFY = 0x0080

            CMD_OPEN = 1001
            CMD_QUIT = 1002
            CMD_CH_BASE = 2000

            try:
                u32.AppendMenuW(hmenu, MF_STRING, CMD_OPEN, t("tray.open"))
                if hsub:
                    if entries:
                        for i, (lbl, _ch) in enumerate(entries):
                            u32.AppendMenuW(hsub, MF_STRING, CMD_CH_BASE + i, lbl)
                    else:
                        u32.AppendMenuW(hsub, MF_STRING | MF_GRAYED, 0, t("tray.no_live"))
                    u32.AppendMenuW(
                        hmenu, MF_POPUP, int(hsub), t("tray.live_channels", count=len(entries))
                    )
                u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                u32.AppendMenuW(hmenu, MF_STRING, CMD_QUIT, t("tray.quit_app"))
                u32.SetMenuDefaultItem(hmenu, CMD_OPEN, False)

                pt = POINT()
                u32.GetCursorPos(ctypes.byref(pt))
                u32.SetForegroundWindow(hwnd_val)
                cmd = int(
                    u32.TrackPopupMenu(
                        hmenu,
                        TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD | TPM_NONOTIFY,
                        pt.x,
                        pt.y,
                        0,
                        hwnd_val,
                        None,
                    )
                )
                u32.PostMessageW(hwnd_val, 0, 0, 0)
            finally:
                if hsub:
                    u32.DestroyMenu(hsub)
                u32.DestroyMenu(hmenu)

            if cmd == CMD_OPEN:
                self._call_ui(self._on_open)
            elif cmd == CMD_QUIT:
                self._call_ui(self._on_quit)
            elif CMD_CH_BASE <= cmd < CMD_CH_BASE + len(entries):
                target_ch = entries[cmd - CMD_CH_BASE][1]
                self._call_ui(lambda c=target_ch: self._on_watch_channel(c))

        def _wnd_proc(hwnd_val: int, msg_val: int, wparam: int, lparam: int) -> int:
            if msg_val == wm_tray:
                ev = int(lparam) & 0xFFFF
                if ev in (wm_lbuttonup, wm_lbuttondblclk):
                    self._call_ui(self._on_open)
                    return 0
                if ev in (wm_rbuttonup, wm_contextmenu):
                    _show_menu(hwnd_val)
                    return 0
            elif msg_val == wm_close:
                u32.DestroyWindow(hwnd_val)
                return 0
            elif msg_val == wm_destroy:
                u32.PostQuitMessage(0)
                return 0
            return int(u32.DefWindowProcW(hwnd_val, msg_val, wparam, lparam))

        wndproc = WNDPROC(_wnd_proc)
        self._win32_wndproc_ref = wndproc

        wc = WNDCLASSW()
        wc.lpfnWndProc = wndproc
        wc.hInstance = hinstance
        wc.lpszClassName = class_name

        atom = u32.RegisterClassW(ctypes.byref(wc))
        if not atom:
            with self._lock:
                self._running = False
            self._win32_started_ev.set()
            return

        hwnd = 0
        hicon = 0
        loaded_custom = False
        nid = NOTIFYICONDATAW()
        try:
            hwnd = u32.CreateWindowExW(
                0, class_name, APP_NAME, 0, 0, 0, 0, 0, None, None, hinstance, None
            )
            if not hwnd:
                with self._lock:
                    self._running = False
                self._win32_started_ev.set()
                return

            if ico_path and os.path.isfile(ico_path):
                hicon = u32.LoadImageW(None, ico_path, 1, 0, 0, 0x0010 | 0x0040)
                if hicon:
                    loaded_custom = True
            if not hicon:
                hicon = u32.LoadIconW(None, ctypes.c_void_p(32512))

            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = 0x00000001 | 0x00000002 | 0x00000004  # NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = wm_tray
            nid.hIcon = hicon
            nid.szTip = APP_NAME

            added = bool(s32.Shell_NotifyIconW(0, ctypes.byref(nid)))  # NIM_ADD
            with self._lock:
                self._win32_hwnd = int(hwnd) if added else 0
                self._win32_nid = nid if added else None
                self._running = bool(added and not self._stop_requested)
            self._win32_started_ev.set()

            if not added or self._stop_requested:
                if hwnd:
                    u32.DestroyWindow(hwnd)
                return

            msg = MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            _log.exception("Win32 sistem tepsisi döngüsü hatası")
        finally:
            try:
                if hwnd:
                    s32.Shell_NotifyIconW(2, ctypes.byref(nid))  # NIM_DELETE
            except Exception:
                pass
            if loaded_custom and hicon:
                try:
                    u32.DestroyIcon(hicon)
                except Exception:
                    pass
            try:
                u32.UnregisterClassW(class_name, hinstance)
            except Exception:
                pass
            with self._lock:
                self._win32_hwnd = 0
                self._win32_nid = None
                self._running = False
                self._win32_wndproc_ref = None
            self._win32_started_ev.set()
