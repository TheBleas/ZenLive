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

    @property
    def divider(self) -> str:
        """Paneller arası ince ayırıcı rengi; OLED'de sabit gri çizgi kalmasın diye zeminle aynıdır."""
        return self.bg if self.id == "oled_black" else self.border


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
                description="Neutral charcoal surfaces with soft silver controls, easy on the eyes in dim rooms.",
                is_light=False,
                bg="#101216",
                surface="#15181D",
                surface_alt="#1E222A",
                card="#191C22",
                card_hover="#252A33",
                sidebar="#13151A",
                topbar="#15181D",
                border="#2C313B",
                border_focus="#D5DCE6",
                text_primary="#F2F4F8",
                text_secondary="#A4AEBD",
                text_muted="#7E899A",
                accent="#DCE3EC",
                accent_hover="#C3CCD9",
                accent_fg="#101216",
                danger="#E5565B",
                danger_hover="#CC4247",
                success="#3FB97A",
                warning="#E0A23C",
                input_bg="#121419",
                chat_bg="#121419",
                swatches=("#101216", "#1E222A", "#2C313B", "#DCE3EC"),
            ),
        ),
        (
            "midnight_blue",
            ThemePalette(
                id="midnight_blue",
                name="Midnight Blue",
                description="Deep navy surfaces with calm steel-blue controls.",
                is_light=False,
                bg="#0A1020",
                surface="#0F172A",
                surface_alt="#18223A",
                card="#131C31",
                card_hover="#1F2C49",
                sidebar="#0C1325",
                topbar="#0F172A",
                border="#28375A",
                border_focus="#8CB4F5",
                text_primary="#EDF3FC",
                text_secondary="#A3B5D1",
                text_muted="#7A8EB0",
                accent="#7FAAF0",
                accent_hover="#6794DE",
                accent_fg="#0A1020",
                danger="#EE7272",
                danger_hover="#DC5A5A",
                success="#46BE90",
                warning="#E6B450",
                input_bg="#0C1426",
                chat_bg="#0C1426",
                swatches=("#0A1020", "#18223A", "#28375A", "#7FAAF0"),
            ),
        ),
        (
            "cyber_slate",
            ThemePalette(
                id="cyber_slate",
                name="Emerald / Cyber Slate",
                description="Dark teal-slate surfaces with muted emerald controls.",
                is_light=False,
                bg="#0A1012",
                surface="#0F171A",
                surface_alt="#18242A",
                card="#131D21",
                card_hover="#1F2E35",
                sidebar="#0C1316",
                topbar="#0F171A",
                border="#27383F",
                border_focus="#5CC8A0",
                text_primary="#EAF4F0",
                text_secondary="#A0B4B4",
                text_muted="#768C8E",
                accent="#3DB58A",
                accent_hover="#2F9C75",
                accent_fg="#04150E",
                danger="#E86A63",
                danger_hover="#D2534C",
                success="#3DB58A",
                warning="#DFA445",
                input_bg="#0D1417",
                chat_bg="#0D1417",
                swatches=("#0A1012", "#18242A", "#27383F", "#3DB58A"),
            ),
        ),
        (
            "forest_night",
            ThemePalette(
                id="forest_night",
                name="Forest Night",
                description="Dark pine-green surfaces with soft sage controls and warm white text.",
                is_light=False,
                bg="#0E1410",
                surface="#131B15",
                surface_alt="#1D2820",
                card="#18221A",
                card_hover="#253329",
                sidebar="#101812",
                topbar="#131B15",
                border="#2E3E32",
                border_focus="#A9CBA4",
                text_primary="#EFF4EC",
                text_secondary="#AEBDAB",
                text_muted="#82937F",
                accent="#9CC297",
                accent_hover="#86AE81",
                accent_fg="#0E1A10",
                danger="#E0706A",
                danger_hover="#C95A54",
                success="#6DBB7B",
                warning="#D9AC56",
                input_bg="#111913",
                chat_bg="#111913",
                swatches=("#0E1410", "#1D2820", "#2E3E32", "#9CC297"),
            ),
        ),
        (
            "espresso",
            ThemePalette(
                id="espresso",
                name="Espresso",
                description="Dark roast-brown surfaces with cream controls for warm evening viewing.",
                is_light=False,
                bg="#15110E",
                surface="#1C1713",
                surface_alt="#2A231D",
                card="#231D18",
                card_hover="#352C24",
                sidebar="#181410",
                topbar="#1C1713",
                border="#40352B",
                border_focus="#E3CBA4",
                text_primary="#F6EFE6",
                text_secondary="#C2B3A1",
                text_muted="#978674",
                accent="#DDC19A",
                accent_hover="#C9AB82",
                accent_fg="#1E150C",
                danger="#E0736A",
                danger_hover="#C95D54",
                success="#82B57A",
                warning="#DDA650",
                input_bg="#191411",
                chat_bg="#191411",
                swatches=("#15110E", "#2A231D", "#40352B", "#DDC19A"),
            ),
        ),
        (
            "plum_velvet",
            ThemePalette(
                id="plum_velvet",
                name="Plum Velvet",
                description="Deep plum surfaces with dusty lilac controls and clear light text.",
                is_light=False,
                bg="#141019",
                surface="#1A1521",
                surface_alt="#282031",
                card="#211A2A",
                card_hover="#33293F",
                sidebar="#17121D",
                topbar="#1A1521",
                border="#3D3149",
                border_focus="#D0B3E0",
                text_primary="#F4EFF8",
                text_secondary="#B9ACC6",
                text_muted="#8F809E",
                accent="#C6A5D8",
                accent_hover="#B18DC5",
                accent_fg="#1B1022",
                danger="#E66F7C",
                danger_hover="#CF5866",
                success="#69B98C",
                warning="#DDAA5B",
                input_bg="#18131E",
                chat_bg="#18131E",
                swatches=("#141019", "#282031", "#3D3149", "#C6A5D8"),
            ),
        ),
        (
            "soft_light",
            ThemePalette(
                id="soft_light",
                name="Soft Light",
                description="Paper-gray background with white cards, visible borders and dark ink text.",
                is_light=True,
                bg="#F3F4F6",
                surface="#FFFFFF",
                surface_alt="#E8EBEF",
                card="#FFFFFF",
                card_hover="#EDF0F4",
                sidebar="#EAEDF1",
                topbar="#FFFFFF",
                border="#D3D8E0",
                border_focus="#1F2937",
                text_primary="#14181F",
                text_secondary="#454E5C",
                text_muted="#646E7D",
                accent="#1F2937",
                accent_hover="#374151",
                accent_fg="#FFFFFF",
                danger="#C93636",
                danger_hover="#AE2A2A",
                success="#17813F",
                warning="#B45F06",
                input_bg="#FFFFFF",
                chat_bg="#F7F8FA",
                swatches=("#F3F4F6", "#E8EBEF", "#D3D8E0", "#1F2937"),
            ),
        ),
        (
            "sandstone",
            ThemePalette(
                id="sandstone",
                name="Sandstone",
                description="Warm sand background with ivory cards and walnut-brown controls.",
                is_light=True,
                bg="#F5F0E7",
                surface="#FDFAF4",
                surface_alt="#EAE2D4",
                card="#FDFAF4",
                card_hover="#F0E9DC",
                sidebar="#EFE8DB",
                topbar="#FDFAF4",
                border="#D8CCB8",
                border_focus="#7A4B2A",
                text_primary="#2A211A",
                text_secondary="#5A4B3D",
                text_muted="#756554",
                accent="#7A4B2A",
                accent_hover="#653C20",
                accent_fg="#FDF8F0",
                danger="#B93A2E",
                danger_hover="#9E2F24",
                success="#3F7A3A",
                warning="#A85F0C",
                input_bg="#FFFDF9",
                chat_bg="#F9F5ED",
                swatches=("#F5F0E7", "#EAE2D4", "#D8CCB8", "#7A4B2A"),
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
        # CustomTkinter başlık çubuğunu boyamak için pencereyi gizleyip yeniden açar; uygulama baştan
        # yükleniyormuş gibi görünür. Başlık çubuğunu _apply_win11_dwm zaten boyadığından bu adım atlanır.
        flag = "_deactivate_windows_window_header_manipulation"
        previous = [(cls, getattr(cls, flag, False)) for cls in (ctk.CTk, ctk.CTkToplevel)]
        try:
            for cls, _old in previous:
                setattr(cls, flag, True)
            ctk.set_appearance_mode("Light" if palette.is_light else "Dark")
        except Exception:
            pass
        finally:
            for cls, old in previous:
                setattr(cls, flag, old)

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
