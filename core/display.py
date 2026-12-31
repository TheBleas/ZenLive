"""ZenLive çoklu ekran, yüksek DPI (Per-Monitor v2) ve responsive pencere hesaplamaları."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from typing import Any

__all__ = [
    "get_widget_scaling_factor",
    "get_window_scaling_factor",
    "get_monitor_physical_work_area",
    "get_monitor_logical_work_area",
    "detect_primary_monitor_specs",
    "compute_responsive_window_bounds",
    "scaled_tk_font_px",
]

_WIN32_READY: bool = False
_USER32: Any = None
_SHCORE: Any = None
_MONITORINFO: Any = None
_DEVMODEW: Any = None

if sys.platform == "win32":
    try:
        from ctypes import wintypes as _wintypes

        class _MONITORINFO(ctypes.Structure):  # type: ignore[no-redef]
            _fields_ = [
                ("cbSize", _wintypes.DWORD),
                ("rcMonitor", _wintypes.RECT),
                ("rcWork", _wintypes.RECT),
                ("dwFlags", _wintypes.DWORD),
            ]

        class _DEVMODEW(ctypes.Structure):  # type: ignore[no-redef]
            _fields_ = [
                ("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", _wintypes.WORD),
                ("dmDriverVersion", _wintypes.WORD),
                ("dmSize", _wintypes.WORD),
                ("dmDriverExtra", _wintypes.WORD),
                ("dmFields", _wintypes.DWORD),
                ("dmPositionX", ctypes.c_long),
                ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", _wintypes.DWORD),
                ("dmDisplayFixedOutput", _wintypes.DWORD),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", _wintypes.WORD),
                ("dmBitsPerPel", _wintypes.DWORD),
                ("dmPelsWidth", _wintypes.DWORD),
                ("dmPelsHeight", _wintypes.DWORD),
                ("dmDisplayFlags", _wintypes.DWORD),
                ("dmDisplayFrequency", _wintypes.DWORD),
                ("dmICMMethod", _wintypes.DWORD),
                ("dmICMIntent", _wintypes.DWORD),
                ("dmMediaType", _wintypes.DWORD),
                ("dmDitherType", _wintypes.DWORD),
                ("dmReserved1", _wintypes.DWORD),
                ("dmReserved2", _wintypes.DWORD),
                ("dmPanningWidth", _wintypes.DWORD),
                ("dmPanningHeight", _wintypes.DWORD),
            ]

        _USER32 = ctypes.WinDLL("user32", use_last_error=True)
        _USER32.GetAncestor.argtypes = [_wintypes.HWND, _wintypes.UINT]
        _USER32.GetAncestor.restype = _wintypes.HWND

        _USER32.MonitorFromWindow.argtypes = [_wintypes.HWND, _wintypes.DWORD]
        _USER32.MonitorFromWindow.restype = _wintypes.HMONITOR

        _USER32.MonitorFromPoint.argtypes = [_wintypes.POINT, _wintypes.DWORD]
        _USER32.MonitorFromPoint.restype = _wintypes.HMONITOR

        _USER32.GetMonitorInfoW.argtypes = [_wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        _USER32.GetMonitorInfoW.restype = _wintypes.BOOL

        _USER32.EnumDisplaySettingsW.argtypes = [
            _wintypes.LPCWSTR,
            _wintypes.DWORD,
            ctypes.POINTER(_DEVMODEW),
        ]
        _USER32.EnumDisplaySettingsW.restype = _wintypes.BOOL

        try:
            _SHCORE = ctypes.WinDLL("shcore", use_last_error=True)
            _SHCORE.GetDpiForMonitor.argtypes = [
                _wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(_wintypes.UINT),
                ctypes.POINTER(_wintypes.UINT),
            ]
            _SHCORE.GetDpiForMonitor.restype = ctypes.c_long
        except Exception:
            _SHCORE = None

        _WIN32_READY = True
    except Exception:
        _WIN32_READY = False


def get_widget_scaling_factor(widget: Any) -> float:
    """CustomTkinter bileşen ölçeğini (fallback 1.0) güvenli biçimde döner."""
    try:
        getter = getattr(widget, "_get_widget_scaling", None)
        if callable(getter):
            val = float(getter())
            if val > 0.2:
                return val
    except Exception:
        pass
    return 1.0


def get_window_scaling_factor(window: Any) -> float:
    """CustomTkinter pencere DPI ölçeğini (fallback 1.0) güvenli biçimde döner."""
    try:
        getter = getattr(window, "_get_window_scaling", None)
        if callable(getter):
            val = float(getter())
            if val > 0.2:
                return val
    except Exception:
        pass
    return 1.0


def get_monitor_physical_work_area(
    window: tk.Misc,
    *,
    point: tuple[int, int] | None = None,
) -> tuple[int, int, int, int, float]:
    """Pencerenin (veya noktanın) bulunduğu monitörün fiziksel çalışma alanını (x, y, w, h, scale) döner."""
    scale = get_window_scaling_factor(window)

    if sys.platform == "win32" and _WIN32_READY and _USER32 is not None and _MONITORINFO is not None:
        try:
            from ctypes import wintypes

            if point is not None:
                hmon = _USER32.MonitorFromPoint(
                    wintypes.POINT(int(point[0]), int(point[1])),
                    wintypes.DWORD(2),
                )
            else:
                hwnd = int(window.winfo_id())
                root_hwnd = int(_USER32.GetAncestor(wintypes.HWND(hwnd), wintypes.UINT(2)) or 0) or hwnd
                hmon = _USER32.MonitorFromWindow(wintypes.HWND(root_hwnd), wintypes.DWORD(2))

            dpi_scale = scale
            if hmon and _SHCORE is not None:
                try:
                    x_dpi = wintypes.UINT()
                    y_dpi = wintypes.UINT()
                    res = _SHCORE.GetDpiForMonitor(
                        hmon,
                        0,
                        ctypes.byref(x_dpi),
                        ctypes.byref(y_dpi),
                    )
                    if res == 0 and x_dpi.value > 0:
                        dpi_scale = max(0.5, float(x_dpi.value + y_dpi.value) / 192.0)
                except Exception:
                    pass

            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if hmon and _USER32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                wr = mi.rcWork
                phys_w = max(320, int(wr.right - wr.left))
                phys_h = max(240, int(wr.bottom - wr.top))
                return int(wr.left), int(wr.top), phys_w, phys_h, dpi_scale
        except Exception:
            pass

    try:
        sw = max(640, int(window.winfo_screenwidth()))
        sh = max(480, int(window.winfo_screenheight()))
    except Exception:
        sw, sh = 1280, 720
    return 0, 0, sw, sh, scale


def get_monitor_logical_work_area(window: tk.Misc) -> tuple[int, int, int, int, float]:
    """Pencerenin bulunduğu monitörün mantıksal çalışma alanını (x, y, w, h, scale) döner."""
    phys_x, phys_y, phys_w, phys_h, dpi_scale = get_monitor_physical_work_area(window)
    safe_scale = max(0.5, float(dpi_scale or 1.0))
    log_x = int(round(phys_x / safe_scale))
    log_y = int(round(phys_y / safe_scale))
    log_w = max(320, int(round(phys_w / safe_scale)))
    log_h = max(240, int(round(phys_h / safe_scale)))
    return log_x, log_y, log_w, log_h, dpi_scale


def detect_primary_monitor_specs() -> tuple[str, str]:
    """Birincil monitörün mevcut çözünürlük ('1080p'/'1440p'/'2160p') ve yenileme hızını ('60'/'144'/'240') algılar."""
    if sys.platform != "win32" or not _WIN32_READY or _USER32 is None or _DEVMODEW is None:
        return "1080p", "144"
    try:
        from ctypes import wintypes

        dm = _DEVMODEW()
        dm.dmSize = ctypes.sizeof(_DEVMODEW)
        # ENUM_CURRENT_SETTINGS = -1 (DWORD: 0xFFFFFFFF)
        if _USER32.EnumDisplaySettingsW(None, wintypes.DWORD(0xFFFFFFFF), ctypes.byref(dm)):
            h = int(dm.dmPelsHeight or 0)
            hz = int(dm.dmDisplayFrequency or 0)
            if h >= 2000:
                res = "2160p"
            elif h >= 1350:
                res = "1440p"
            else:
                res = "1080p"

            if hz >= 200:
                ref = "240"
            elif hz >= 100:
                ref = "144"
            else:
                ref = "60"
            return res, ref
    except Exception:
        pass
    return "1080p", "144"


def compute_responsive_window_bounds(work_w: int, work_h: int) -> tuple[int, int, int, int]:
    """Çalışma alanı boyutuna göre (min_w, min_h, init_w, init_h) mantıksal piksel sınırlarını hesaplar."""
    w = max(480, int(work_w))
    h = max(360, int(work_h))

    min_w = min(840, max(640, int(w * 0.70)))
    min_w = min(min_w, max(480, w - 24))
    min_h = min(520, max(440, int(h * 0.70)))
    min_h = min(min_h, max(360, h - 24))

    init_w = min(1340, max(min_w, int(w * 0.90)))
    init_h = min(820, max(min_h, int(h * 0.88)))
    init_w = min(init_w, w)
    init_h = min(init_h, h)
    return min_w, min_h, init_w, init_h


def scaled_tk_font_px(widget: Any, base_px: int, *, min_px: int = 10) -> int:
    """Ham Tk/Canvas/Text widget'ları için DPI ölçekli negatif piksel font boyutu döner."""
    scale = get_widget_scaling_factor(widget)
    return -max(int(min_px), int(round(float(base_px) * scale)))
