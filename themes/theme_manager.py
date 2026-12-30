"""Dynamic theme engine and semantic color palettes for ZenLive."""

from __future__ import annotations

import ctypes
import inspect
import sys
import tkinter as tk
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable

import customtkinter as ctk

__all__ = [
    "DEFAULT_THEME_ID",
    "ThemePalette",
    "THEMES",
    "ThemeManager",
]

DEFAULT_THEME_ID = "oled_black"

# Windows DWM constants for native dark/light titlebar & custom caption/border colors
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_FALLBACK = 19
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
_SWP_FRAMECHANGED_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED


def _hex_to_colorref(hex_color: str) -> int:
    """Convert #RRGGBB hex string to Win32 COLORREF (0x00BBGGRR)."""
    raw = (hex_color or "#000000").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return 0x00000000
    r = int(raw[0:2], 16)
    g = int(raw[2:4], 16)
    b = int(raw[4:6], 16)
    return (b << 16) | (g << 8) | r


@dataclass(frozen=True)
class ThemePalette:
    """Complete semantic color token palette for a ZenLive UI theme."""

    id: str
    name: str
    description: str
    is_light: bool
    bg: str
    surface: str
    surface_alt: str
    card: str
    card_hover: str
    sidebar: str
    topbar: str
    border: str
    border_focus: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_fg: str
    danger: str
    danger_hover: str
    success: str
    warning: str
    input_bg: str
    chat_bg: str
    swatches: tuple[str, str, str, str]


THEMES: OrderedDict[str, ThemePalette] = OrderedDict(
    [
        (
            "oled_black",
            ThemePalette(
                id="oled_black",
                name="OLED Black",
                description="True pitch-black surfaces for OLED displays with white high-contrast controls.",
                is_light=False,
                bg="#000000",
                surface="#000000",
                surface_alt="#0E0E0E",
                card="#000000",
                card_hover="#121212",
                sidebar="#000000",
                topbar="#000000",
                border="#262626",
                border_focus="#FFFFFF",
                text_primary="#FFFFFF",
                text_secondary="#A1A1AA",
                text_muted="#71717A",
                accent="#FFFFFF",
                accent_hover="#E5E7EB",
                accent_fg="#000000",
                danger="#EF4444",
                danger_hover="#DC2626",
                success="#22C55E",
                warning="#F59E0B",
                input_bg="#050505",
                chat_bg="#000000",
                swatches=("#000000", "#0E0E0E", "#262626", "#FFFFFF"),
            ),
        ),
        (
            "zen_dark",
            ThemePalette(
                id="zen_dark",
                name="Zen Dark",
                description="Neutral charcoal-slate surfaces tuned for low eye strain in dim rooms.",
                is_light=False,
                bg="#0F1115",
                surface="#14171D",
                surface_alt="#1D2129",
                card="#181B21",
                card_hover="#22262E",
                sidebar="#12151B",
                topbar="#151820",
                border="#272C35",
                border_focus="#E2E8F0",
                text_primary="#F1F5F9",
                text_secondary="#94A3B8",
                text_muted="#64748B",
                accent="#E2E8F0",
                accent_hover="#CBD5E1",
                accent_fg="#0F1115",
                danger="#EF4444",
                danger_hover="#DC2626",
                success="#22C55E",
                warning="#F59E0B",
                input_bg="#12151B",
                chat_bg="#12151B",
                swatches=("#0F1115", "#181B21", "#272C35", "#E2E8F0"),
            ),
        ),
        (
            "midnight_blue",
            ThemePalette(
                id="midnight_blue",
                name="Midnight Blue",
                description="Deep navy surfaces paired with sky-blue interactive accents.",
                is_light=False,
                bg="#0B101E",
                surface="#101729",
                surface_alt="#172138",
                card="#131B2E",
                card_hover="#1C2742",
                sidebar="#0E1424",
                topbar="#11192C",
                border="#22304F",
                border_focus="#60A5FA",
                text_primary="#F0F6FF",
                text_secondary="#93A8C7",
                text_muted="#64799B",
                accent="#60A5FA",
                accent_hover="#3B82F6",
                accent_fg="#0B101E",
                danger="#F87171",
                danger_hover="#EF4444",
                success="#34D399",
                warning="#FBBF24",
                input_bg="#0D1323",
                chat_bg="#0E1424",
                swatches=("#0B101E", "#131B2E", "#22304F", "#60A5FA"),
            ),
        ),
        (
            "soft_light",
            ThemePalette(
                id="soft_light",
                name="Soft Light",
                description="Daylight paper-gray background with crisp white cards and dark ink text.",
                is_light=True,
                bg="#F4F5F7",
                surface="#FFFFFF",
                surface_alt="#E9ECF1",
                card="#FFFFFF",
                card_hover="#EBEDF0",
                sidebar="#ECEEF2",
                topbar="#FFFFFF",
                border="#DCE0E6",
                border_focus="#111827",
                text_primary="#111827",
                text_secondary="#4B5563",
                text_muted="#6B7280",
                accent="#111827",
                accent_hover="#1F2937",
                accent_fg="#FFFFFF",
                danger="#DC2626",
                danger_hover="#B91C1C",
                success="#16A34A",
                warning="#D97706",
                input_bg="#FFFFFF",
                chat_bg="#F8F9FB",
                swatches=("#F4F5F7", "#FFFFFF", "#DCE0E6", "#111827"),
            ),
        ),
        (
            "cyber_slate",
            ThemePalette(
                id="cyber_slate",
                name="Emerald / Cyber Slate",
                description="Dark teal-slate surfaces highlighted with emerald active controls.",
                is_light=False,
                bg="#090E11",
                surface="#0D1419",
                surface_alt="#152028",
                card="#11191F",
                card_hover="#19262F",
                sidebar="#0B1115",
                topbar="#0E161C",
                border="#1E2D36",
                border_focus="#10B981",
                text_primary="#ECFDF5",
                text_secondary="#94A3B8",
                text_muted="#64748B",
                accent="#10B981",
                accent_hover="#059669",
                accent_fg="#052E16",
                danger="#EF4444",
                danger_hover="#DC2626",
                success="#10B981",
                warning="#F59E0B",
                input_bg="#0C1317",
                chat_bg="#0B1115",
                swatches=("#090E11", "#11191F", "#1E2D36", "#10B981"),
            ),
        ),
    ]
)


def _invoke_listener(fn: Callable[..., Any], palette: ThemePalette) -> None:
    """Invoke a theme subscriber accepting either (palette) or () arguments."""
    try:
        sig = inspect.signature(fn)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
        ]
        if len(positional) == 0:
            fn()
        else:
            fn(palette)
    except (ValueError, TypeError):
        fn(palette)


class ThemeManager:
    """Manages active ThemePalette, CustomTkinter appearance mode, Win11 titlebars, and live subscribers."""

    def __init__(self, initial_theme_id: str = DEFAULT_THEME_ID) -> None:
        resolved = initial_theme_id if initial_theme_id in THEMES else DEFAULT_THEME_ID
        self._current_id: str = resolved
        # Entries are ("weak", WeakMethod) for bound widget methods or ("strong", callable) for closures
        self._listeners: list[tuple[str, Any]] = []
        self._tracked_windows: list[weakref.ReferenceType[Any]] = []
        self._sync_appearance_mode(self.current)

    @property
    def current(self) -> ThemePalette:
        """Return the active ThemePalette."""
        return THEMES[self._current_id]

    @property
    def current_id(self) -> str:
        """Return the active theme ID string."""
        return self._current_id

    @staticmethod
    def list_themes() -> list[ThemePalette]:
        """Return all available ThemePalette objects in display order."""
        return list(THEMES.values())

    @staticmethod
    def get_theme(theme_id: str) -> ThemePalette:
        """Look up a ThemePalette by ID, falling back to OLED Black."""
        return THEMES.get(theme_id, THEMES[DEFAULT_THEME_ID])

    @staticmethod
    def _sync_appearance_mode(palette: ThemePalette) -> None:
        try:
            ctk.set_appearance_mode("Light" if palette.is_light else "Dark")
        except Exception:
            pass

    def subscribe(self, callback: Callable[..., Any]) -> Callable[[], None]:
        """Subscribe a callback to theme updates.

        Bound methods are stored via ``weakref.WeakMethod`` so destroyed widgets
        never leak memory; plain functions and lambdas are stored directly.
        Returns an unsubscribe helper callable.
        """
        if not callable(callback):
            return lambda: None

        # Avoid duplicate registration of the exact same callback
        self.unsubscribe(callback)

        if inspect.ismethod(callback) and getattr(callback, "__self__", None) is not None:
            entry = ("weak", weakref.WeakMethod(callback))
        else:
            entry = ("strong", callback)

        self._listeners.append(entry)
        return lambda: self.unsubscribe(callback)

    def unsubscribe(self, callback: Callable[..., Any]) -> None:
        """Remove a previously subscribed callback."""
        kept: list[tuple[str, Any]] = []
        for kind, target in self._listeners:
            if kind == "weak":
                resolved = target()
                if resolved is None or resolved == callback:
                    continue
                kept.append((kind, target))
            else:
                if target == callback:
                    continue
                kept.append((kind, target))
        self._listeners = kept

    def set_theme(
        self,
        theme_id: str,
        persist_callback: Callable[[str], Any] | None = None,
    ) -> ThemePalette:
        """Switch active theme, update CTk appearance & Win11 titlebars, persist, and notify subscribers."""
        resolved_id = theme_id if theme_id in THEMES else DEFAULT_THEME_ID
        self._current_id = resolved_id
        palette = THEMES[resolved_id]

        self._sync_appearance_mode(palette)

        if callable(persist_callback):
            try:
                persist_callback(resolved_id)
            except Exception:
                pass

        # Refresh any live Windows 11 native titlebars tracked so far
        alive_windows: list[weakref.ReferenceType[Any]] = []
        for win_ref in list(self._tracked_windows):
            win = win_ref()
            if win is None:
                continue
            try:
                if hasattr(win, "winfo_exists") and not win.winfo_exists():
                    continue
                alive_windows.append(win_ref)
                self._apply_win11_dwm(win, palette)
            except (tk.TclError, Exception):
                continue
        self._tracked_windows = alive_windows

        # Prune dead weak references and destroyed Tk widgets before notifying
        pruned: list[tuple[str, Any]] = []
        for kind, target in self._listeners:
            fn = target() if kind == "weak" else target
            if fn is None:
                continue
            owner = getattr(fn, "__self__", None)
            if owner is not None and hasattr(owner, "winfo_exists"):
                try:
                    if not owner.winfo_exists():
                        continue
                except (tk.TclError, Exception):
                    continue
            pruned.append((kind, target))
        self._listeners = pruned

        # Notify subscribers safely over a snapshot while respecting mid-callback unsubscribe
        for entry in list(self._listeners):
            if entry not in self._listeners:
                continue
            kind, target = entry
            fn = target() if kind == "weak" else target
            if fn is None:
                if entry in self._listeners:
                    self._listeners.remove(entry)
                continue
            try:
                _invoke_listener(fn, palette)
            except (tk.TclError, RuntimeError):
                # Widget was destroyed mid-transition; prune and continue
                if entry in self._listeners:
                    self._listeners.remove(entry)
                continue
            except Exception:
                continue

        return palette

    def apply_win11_titlebar(self, window: Any) -> bool:
        """Apply native Windows 11 dark/light DWM titlebar attribute (1=dark, 0=soft_light) and track window."""
        if window is None:
            return False

        # Track weak reference so future set_theme() calls automatically keep titlebar synced
        try:
            if not any(ref() is window for ref in self._tracked_windows):
                self._tracked_windows.append(weakref.ref(window))
        except TypeError:
            pass

        return self._apply_win11_dwm(window, self.current)

    @staticmethod
    def _apply_win11_dwm(window: Any, palette: ThemePalette) -> bool:
        if sys.platform != "win32":
            return False

        try:
            from ctypes import wintypes

            if hasattr(window, "update_idletasks"):
                window.update_idletasks()

            raw_hwnd = int(window.winfo_id())
            user32 = ctypes.windll.user32
            dwmapi = ctypes.windll.dwmapi

            get_parent = user32.GetParent
            get_parent.argtypes = [wintypes.HWND]
            get_parent.restype = wintypes.HWND

            get_ancestor = user32.GetAncestor
            get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
            get_ancestor.restype = wintypes.HWND

            dwm_set_attr = dwmapi.DwmSetWindowAttribute
            dwm_set_attr.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            dwm_set_attr.restype = ctypes.c_long

            set_window_pos = user32.SetWindowPos
            set_window_pos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            set_window_pos.restype = wintypes.BOOL

            # Collect candidate handles: outer Win32 frame (GetParent / GA_ROOT) + raw HWND
            candidates: list[int] = []
            parent_hwnd = int(get_parent(wintypes.HWND(raw_hwnd)) or 0)
            if parent_hwnd:
                candidates.append(parent_hwnd)
            root_hwnd = int(get_ancestor(wintypes.HWND(raw_hwnd), 2) or 0)  # GA_ROOT = 2
            if root_hwnd and root_hwnd not in candidates:
                candidates.append(root_hwnd)
            if raw_hwnd not in candidates:
                candidates.append(raw_hwnd)

            dark_flag = ctypes.c_int(0 if palette.is_light else 1)
            flag_size = ctypes.sizeof(dark_flag)

            caption_hex = "#000000" if palette.id == "oled_black" else palette.topbar
            border_hex = "#000000" if palette.id == "oled_black" else palette.border
            caption_ref = ctypes.c_uint32(_hex_to_colorref(caption_hex))
            border_ref = ctypes.c_uint32(_hex_to_colorref(border_hex))
            text_ref = ctypes.c_uint32(_hex_to_colorref(palette.text_primary))
            cref_size = ctypes.sizeof(caption_ref)

            applied = False

            for hwnd in candidates:
                hwnd_arg = wintypes.HWND(hwnd)
                res = dwm_set_attr(
                    hwnd_arg,
                    wintypes.DWORD(DWMWA_USE_IMMERSIVE_DARK_MODE),
                    ctypes.byref(dark_flag),
                    wintypes.DWORD(flag_size),
                )
                if res != 0:
                    res = dwm_set_attr(
                        hwnd_arg,
                        wintypes.DWORD(DWMWA_USE_IMMERSIVE_DARK_MODE_FALLBACK),
                        ctypes.byref(dark_flag),
                        wintypes.DWORD(flag_size),
                    )
                if res == 0:
                    dwm_set_attr(
                        hwnd_arg,
                        wintypes.DWORD(DWMWA_CAPTION_COLOR),
                        ctypes.byref(caption_ref),
                        wintypes.DWORD(cref_size),
                    )
                    dwm_set_attr(
                        hwnd_arg,
                        wintypes.DWORD(DWMWA_BORDER_COLOR),
                        ctypes.byref(border_ref),
                        wintypes.DWORD(cref_size),
                    )
                    dwm_set_attr(
                        hwnd_arg,
                        wintypes.DWORD(DWMWA_TEXT_COLOR),
                        ctypes.byref(text_ref),
                        wintypes.DWORD(cref_size),
                    )
                    applied = True
                    set_window_pos(
                        hwnd_arg,
                        None,
                        0,
                        0,
                        0,
                        0,
                        _SWP_FRAMECHANGED_FLAGS,
                    )
                    break

            return applied
        except Exception:
            return False
