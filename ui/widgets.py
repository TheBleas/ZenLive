"""Paylaşılan ZenLive UI bileşenleri: bildirimler, OAuth kurulum penceresi, onay kutuları ve rozetler."""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from assets.logo_assets import (
    ensure_app_icons,
    get_info_icon,
    get_live_dot_icon,
    get_platform_logo,
)
from core.config import (
    APP_NAME,
    ASSETS_DIR,
    ENV_PATH,
    WINGET_STREAMLINK_CMD,
    diagnose_runtime_dependencies,
    get_env,
    get_env_int,
    is_public_release,
    load_env,
    save_env_values,
    set_portable_bin_dir,
    setup_libmpv,
)
from core.display import (
    get_monitor_physical_work_area,
    get_widget_scaling_factor,
    get_window_scaling_factor,
)
from core.error_text import TokenRejectedText
from core.i18n import format_compact_number, format_relative_time, t
from core.models import PlatformMeta
from themes.theme_manager import ThemeManager, ThemePalette
from ui.motion import animations_enabled, ease_out

__all__ = [
    "FONT_FAMILY",
    "BTN_RADIUS",
    "PILL_RADIUS",
    "INPUT_RADIUS",
    "BADGE_RADIUS",
    "format_viewers",
    "format_compact_viewers",
    "format_duration",
    "format_vod_duration",
    "format_relative_time_tr",
    "ellipsize",
    "sync_tk_backgrounds",
    "TkBackgroundSync",
    "extract_initials",
    "bind_clickable_tree",
    "apply_hover_scale",
    "apply_hover_border",
    "refresh_hover_border",
    "attach_glow_hover",
    "install_text_context_menu",
    "apply_window_icon",
    "center_toplevel",
    "Tooltip",
    "attach_tooltip",
    "InfoIconButton",
    "send_windows_desktop_notification",
    "AnimatedToggleSwitch",
    "PlatformBadge",
    "ToastManager",
    "ConfirmDialog",
    "OAuthSetupDialog",
    "ManualChannelDialog",
    "KickUsernameDialog",
    "KickSessionDialog",
    "KickFollowImportDialog",
    "TwitchSessionDialog",
    "TwitchFollowImportDialog",
    "ConnectGuideDialog",
    "looks_like_script_or_code",
    "parse_kick_follow_import",
    "parse_twitch_follow_import",
    "DependencyDiagnosticDialog",
]

FONT_FAMILY = "Segoe UI"
BTN_RADIUS = 12
PILL_RADIUS = 14
INPUT_RADIUS = 10
BADGE_RADIUS = 10


# ---------------------------------------------------------------------------
# Biçimlendirme ve Etkileşim Yardımcıları
# ---------------------------------------------------------------------------


def format_viewers(count: int) -> str:
    """İzleyici sayısını okunaklı Türkçe biçime dönüştürür (örn. 14.280)."""
    n = max(0, int(count or 0))
    return f"{n:,}".replace(",", ".")


def format_compact_viewers(count: int) -> str:
    """İzleyici/görüntüleme sayısını etkin arayüz diline göre kompakt biçimde döndürür."""
    return format_compact_number(count)


def format_duration(seconds: float | None) -> str:
    """Saniye cinsinden süreyi SS:DD veya SA:DD:SN biçimine çevirir."""
    if seconds is None or seconds < 0:
        return "00:00"
    total = int(round(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_vod_duration(seconds: float | None, pad_hours: bool = False) -> str:
    """VOD süresini Kick (08:10:48) veya Twitch (8:23:32 / 45:12) biçimine çevirir."""
    if seconds is None or seconds <= 0:
        return "00:00:00" if pad_hours else "0:00"
    total = int(round(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if pad_hours:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def format_relative_time_tr(published_at: str, style: str = "twitch") -> str:
    """Zaman damgasını etkin arayüz dilinde göreli zamana çevirir."""
    return format_relative_time(published_at, style=style)


def _stale_tk_backgrounds(root: Any) -> list[tuple[Any, str]]:
    """Ham zemini tema renginden farklı CTk widget'larını en derindekinden başlayarak döner."""
    found: list[tuple[Any, str]] = []
    level = [root]
    while level:
        children: list[Any] = []
        for widget in level:
            try:
                children.extend(widget.winfo_children())
                if isinstance(widget, ctk.CTkBaseClass):
                    color = str(widget._apply_appearance_mode(widget._bg_color))
                    if str(tk.Frame.cget(widget, "bg")).lower() != color.lower():
                        found.append((widget, color))
            except (tk.TclError, AttributeError):
                continue
        level = children
    found.reverse()
    return found


def _paint_tk_backgrounds(items: Sequence[tuple[Any, str]]) -> None:
    """Zeminleri sayfayı yeniden yerleştirmeden boyar; öğeler en derinden başlayarak sıralı olmalıdır.

    Tk, zemini değişen çerçeveye ilk genişlik ve yüksekliğini yeniden istetir. Çerçevenin kendi yerleşimi
    önce sıraya alınınca gerçek boyut, üst öğe yerleşmeden geri gelir ve hiçbir şey kaymaz.
    """
    for widget, _color in items:
        for manager in ("grid", "pack"):
            try:
                call, path = widget.tk.call, widget._w
                if call(manager, "slaves", path) and widget.tk.getboolean(call(manager, "propagate", path)):
                    call(manager, "propagate", path, False)
                    call(manager, "propagate", path, True)
            except (tk.TclError, AttributeError):
                continue
    for widget, color in items:
        try:
            tk.Frame.configure(widget, bg=color)
        except tk.TclError:
            continue


def sync_tk_backgrounds(root: Any) -> None:
    """CTk widget'larının ham Tk zeminini tema rengine eşitler.

    CustomTkinter bu zemini yalnızca oluşturma anında boyar; sonradan tema uygulanınca
    varsayılan gri kalır ve yeniden boyutlanırken görünür.
    """
    _paint_tk_backgrounds(_stale_tk_backgrounds(root))


class TkBackgroundSync:
    """Ham Tk zeminlerini, tema geçişi bittikten sonra arayüzü bekletmeden küçük parçalarla eşitler.

    Her zemin değişimi widget'ı yeniden çizdirir; yüzlercesi bir arada geçişin başlamasını geciktirir.
    """

    _BATCH = 4
    _STEP_MS = 15
    _BUSY_RETRY_MS = 60

    def __init__(self, window: Any, is_busy: Callable[[], bool]) -> None:
        self._window = window
        self._is_busy = is_busy
        self._after_id: str | None = None
        self._items: list[tuple[Any, str]] | None = None

    @property
    def is_pending(self) -> bool:
        return self._after_id is not None

    def schedule(self) -> None:
        """Eşitlemeyi baştan başlatır; süren iş varsa yerini alır."""
        self.cancel()
        self._after_id = self._window.after(self._BUSY_RETRY_MS, self._step)

    def cancel(self) -> None:
        self._items = None
        if self._after_id is not None:
            try:
                self._window.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _step(self) -> None:
        self._after_id = None
        if self._is_busy():
            self._after_id = self._window.after(self._BUSY_RETRY_MS, self._step)
            return
        if self._items is None:
            self._items = _stale_tk_backgrounds(self._window)
        batch, self._items = self._items[: self._BATCH], self._items[self._BATCH :]
        _paint_tk_backgrounds(batch)
        if not self._items:
            self._items = None
            return
        self._after_id = self._window.after(self._STEP_MS, self._step)


def ellipsize(text: str, max_chars: int = 56) -> str:
    """Metni taşma olmadan temiz biçimde kısaltır."""
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(1, max_chars - 1)].rstrip() + "…"


def extract_initials(name: str) -> str:
    """Görünen addan 1-2 karakterlik baş harf üretir."""
    raw = (name or "").strip()
    if not raw:
        return "?"
    parts = [p for p in raw.replace("_", " ").replace("-", " ").split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    alnum = "".join(ch for ch in raw if ch.isalnum())
    return (alnum[:2] if alnum else raw[:2]).upper()


_WIN32_ICON_CACHE: dict[tuple[str, float], tuple[int, int]] = {}


def _apply_win32_hicon(window: tk.Misc, ico_path: str) -> None:
    if sys.platform != "win32" or not ico_path or not os.path.isfile(ico_path):
        return
    try:
        from ctypes import wintypes

        window.update_idletasks()
        u32 = ctypes.windll.user32
        load_img = u32.LoadImageW
        load_img.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        load_img.restype = wintypes.HANDLE

        get_anc = u32.GetAncestor
        get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
        get_anc.restype = wintypes.HWND

        send_msg = u32.SendMessageW
        send_msg.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        send_msg.restype = ctypes.c_ssize_t

        mtime = os.path.getmtime(ico_path)
        cache_key = (ico_path, mtime)
        cached = _WIN32_ICON_CACHE.get(cache_key)
        if cached is None:
            # LR_LOADFROMFILE = 0x0010, IMAGE_ICON = 1
            hicon_small = int(load_img(None, ico_path, 1, 16, 16, 0x0010) or 0)
            hicon_big = int(load_img(None, ico_path, 1, 48, 48, 0x0010) or 0)
            if not hicon_big:
                hicon_big = int(load_img(None, ico_path, 1, 32, 32, 0x0010) or 0)
            cached = (hicon_small, hicon_big)
            if hicon_small or hicon_big:
                _WIN32_ICON_CACHE[cache_key] = cached

        hicon_small, hicon_big = cached
        if not hicon_small and not hicon_big:
            return

        raw_hwnd = int(window.winfo_id())
        root_hwnd = int(get_anc(wintypes.HWND(raw_hwnd), 2) or 0) or raw_hwnd
        targets = [root_hwnd] if root_hwnd == raw_hwnd else [root_hwnd, raw_hwnd]
        # WM_SETICON = 0x0080, ICON_SMALL = 0, ICON_BIG = 1
        for hwnd in targets:
            if hicon_small:
                send_msg(wintypes.HWND(hwnd), 0x0080, 0, hicon_small)
            if hicon_big:
                send_msg(wintypes.HWND(hwnd), 0x0080, 1, hicon_big)
    except Exception:
        pass


def apply_window_icon(window: tk.Misc, *, is_root: bool = False) -> None:
    """Ana pencere ve alt pencerelere yüksek çözünürlüklü ZenLive elmas logosunu uygular."""
    if window is None:
        return
    try:
        png_path, ico_path = ensure_app_icons(ASSETS_DIR)
    except Exception:
        return

    def _apply() -> None:
        try:
            if not window.winfo_exists():
                return
        except Exception:
            return
        try:
            if ico_path and os.path.isfile(ico_path):
                if is_root:
                    window.iconbitmap(default=ico_path)
                else:
                    window.iconbitmap(ico_path)
        except Exception:
            pass
        try:
            if png_path and os.path.isfile(png_path):
                icon_img = tk.PhotoImage(file=png_path)
                window.iconphoto(is_root, icon_img)
                window._zen_icon_ref = icon_img  # type: ignore[attr-defined]
        except Exception:
            pass
        _apply_win32_hicon(window, ico_path)

    _apply()
    if not is_root:
        # CustomTkinter CTkToplevel varsayılan mavi kare ikonunu 200ms sonra uygular;
        # hem 220ms hem 350ms'de elmas ikonunu garanti altına al
        try:
            window.after(220, _apply)
            window.after(350, _apply)
        except Exception:
            pass


def center_toplevel(window: ctk.CTkToplevel, parent: tk.Misc, width: int, height: int) -> None:
    """Modal pencereyi DPI'ya duyarlı olarak ana pencerenin ortasına hizalar ve bulunduğu monitöre sığdırır."""
    try:
        parent.update_idletasks()
        phys_x, phys_y, phys_w, phys_h, _ = get_monitor_physical_work_area(parent)
        ctk_scale = get_window_scaling_factor(window)
        work_w = max(320, int(round(phys_w / ctk_scale)))
        work_h = max(240, int(round(phys_h / ctk_scale)))
        w = max(280, min(int(width), max(280, work_w - 40)))
        h = max(180, min(int(height), max(180, work_h - 60)))
        dlg_pw = int(round(w * ctk_scale))
        dlg_ph = int(round(h * ctk_scale))
        px = int(parent.winfo_rootx())
        py = int(parent.winfo_rooty())
        pw = int(parent.winfo_width())
        ph = int(parent.winfo_height())
        if pw > 100 and ph > 100:
            x = max(phys_x + 12, min(phys_x + phys_w - dlg_pw - 12, px + (pw - dlg_pw) // 2))
            y = max(phys_y + 12, min(phys_y + phys_h - dlg_ph - 12, py + (ph - dlg_ph) // 2))
        else:
            x = phys_x + max(12, (phys_w - dlg_pw) // 2)
            y = phys_y + max(12, (phys_h - dlg_ph) // 2)
        window.geometry(f"{w}x{h}+{x}+{y}")
        return
    except Exception:
        w, h = int(width), int(height)
    window.geometry(f"{w}x{h}")


def bind_clickable_tree(
    root_widget: tk.Widget,
    on_click: Callable[[], None] | None = None,
    on_middle_click: Callable[[], None] | None = None,
    on_enter: Callable[[], None] | None = None,
    on_leave: Callable[[], None] | None = None,
    exclude: Sequence[tk.Widget] = (),
) -> None:
    """Kart ve içindeki etiketlere tıklama/hover bağlar; alt butonları hariç tutar."""
    excluded_set = set(exclude)
    hovered = [False]

    def _is_excluded(w: tk.Widget | None) -> bool:
        curr = w
        while curr is not None:
            if curr in excluded_set or isinstance(curr, (ctk.CTkButton, ctk.CTkEntry, ctk.CTkSwitch)):
                return True
            if curr is root_widget:
                break
            parent_name = curr.winfo_parent()
            if not parent_name:
                break
            try:
                curr = curr.nametowidget(parent_name)
            except Exception:
                break
        return False

    def _is_in_subtree(w: tk.Widget | None) -> bool:
        curr = w
        while curr is not None:
            if curr is root_widget:
                return True
            parent_name = curr.winfo_parent()
            if not parent_name:
                break
            try:
                curr = curr.nametowidget(parent_name)
            except Exception:
                break
        return False

    def _is_pointer_inside_root() -> bool:
        try:
            if not root_widget.winfo_exists() or not root_widget.winfo_ismapped():
                return False
            mx, my = root_widget.winfo_pointerxy()
            rx = root_widget.winfo_rootx()
            ry = root_widget.winfo_rooty()
            rw = root_widget.winfo_width()
            rh = root_widget.winfo_height()
            if not (rx <= mx < (rx + rw) and ry <= my < (ry + rh)):
                return False
            hit = root_widget.winfo_containing(mx, my)
            if hit is not None and not _is_in_subtree(hit):
                return False
            return True
        except Exception:
            return False

    def _handle_enter(_event: tk.Event | None = None) -> None:
        if on_enter is not None and not hovered[0]:
            hovered[0] = True
            on_enter()

    def _handle_leave(_event: tk.Event | None = None) -> None:
        if on_leave is None or not hovered[0]:
            return
        if _is_pointer_inside_root():
            return
        hovered[0] = False
        on_leave()

    def _attach(widget: tk.Widget) -> None:
        if widget in excluded_set or isinstance(widget, (ctk.CTkButton, ctk.CTkEntry, ctk.CTkSwitch)):
            if on_leave is not None:
                widget.bind("<Leave>", _handle_leave, add="+")
            return
        try:
            widget.configure(cursor="hand2")
        except Exception:
            pass
        if on_click is not None:
            widget.bind("<Button-1>", lambda e: None if _is_excluded(e.widget) else on_click(), add="+")
        if on_middle_click is not None:
            widget.bind("<Button-2>", lambda e: None if _is_excluded(e.widget) else on_middle_click(), add="+")
        if on_enter is not None:
            widget.bind("<Enter>", _handle_enter, add="+")
        if on_leave is not None:
            widget.bind("<Leave>", _handle_leave, add="+")
        if isinstance(widget, ctk.CTkLabel):
            return
        frame_canvas = getattr(widget, "_canvas", None) if isinstance(widget, ctk.CTkFrame) else None
        for child in widget.winfo_children():
            if frame_canvas is not None and child is frame_canvas:
                continue
            _attach(child)

    _attach(root_widget)


def _get_scaled_ctk_image(
    base_img: ctk.CTkImage,
    delta_px: int,
) -> ctk.CTkImage:
    """Paylaşılan CTkImage örneğini bozmadan ölçeklenmiş hafif bir kopya döner."""
    if delta_px <= 0:
        return base_img
    cache = getattr(base_img, "_zen_scale_cache", None)
    if cache is None:
        cache = {}
        try:
            setattr(base_img, "_zen_scale_cache", cache)
        except Exception:
            pass
    hit = cache.get(delta_px)
    if hit is not None:
        return hit
    bw, bh = getattr(base_img, "_size", (20, 20))
    scaled = ctk.CTkImage(
        light_image=getattr(base_img, "_light_image", None),
        dark_image=getattr(base_img, "_dark_image", None),
        size=(max(4, int(bw) + delta_px), max(4, int(bh) + delta_px)),
    )
    cache[delta_px] = scaled
    return scaled


def apply_hover_scale(
    widget: Any,
    delta_px: int = 3,
    step_ms: int = 24,
) -> None:
    """Tekil tuşlarda fare üzerine gelindiğinde (hover) hafif büyüme animasyonu uygular."""
    if not isinstance(widget, ctk.CTkButton):
        return
    if isinstance(getattr(widget, "master", None), ctk.CTkSegmentedButton):
        return
    if getattr(widget, "_zen_scale_bound", False):
        return
    widget._zen_scale_bound = True
    widget._zen_scale_step = 0
    widget._zen_scale_after_id = None
    widget._zen_scale_base_img = None
    widget._zen_last_scaled_img = None

    def _cancel() -> None:
        aid = getattr(widget, "_zen_scale_after_id", None)
        if aid:
            try:
                widget.after_cancel(aid)
            except Exception:
                pass
            widget._zen_scale_after_id = None

    def _sync_base_img() -> ctk.CTkImage | None:
        cur_img = getattr(widget, "_image", None)
        if not isinstance(cur_img, ctk.CTkImage):
            widget._zen_scale_base_img = None
            widget._zen_last_scaled_img = None
            return None
        last_scaled = getattr(widget, "_zen_last_scaled_img", None)
        if cur_img is not last_scaled:
            widget._zen_scale_base_img = cur_img
            widget._zen_last_scaled_img = None
        return getattr(widget, "_zen_scale_base_img", None)

    def _apply_step(step: int) -> None:
        widget._zen_scale_step = step
        base_img = _sync_base_img()
        if base_img is not None:
            target_img = _get_scaled_ctk_image(base_img, step)
            widget._zen_last_scaled_img = target_img
            try:
                widget.configure(image=target_img)
            except Exception:
                pass
        # Metin tabanlı butonlarda punto değiştirme (düzen titremesini önlemek için sabit tutulur)

    def _animate_to(target: int) -> None:
        _cancel()
        if not widget.winfo_exists():
            return
        cur = int(getattr(widget, "_zen_scale_step", 0))
        if cur == target:
            return
        nxt = cur + 1 if target > cur else cur - 1
        _apply_step(nxt)
        if nxt != target:
            widget._zen_scale_after_id = widget.after(step_ms, lambda t=target: _animate_to(t))

    def _on_enter(_e: tk.Event) -> None:
        try:
            if hasattr(widget, "cget") and str(widget.cget("state")) == "disabled":
                return
        except Exception:
            pass
        _animate_to(delta_px)

    def _on_leave(_e: tk.Event) -> None:
        try:
            mx, my = widget.winfo_pointerxy()
            rx = widget.winfo_rootx()
            ry = widget.winfo_rooty()
            rw = widget.winfo_width()
            rh = widget.winfo_height()
            if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                return
        except Exception:
            pass
        _animate_to(0)

    def _on_destroy(event: tk.Event) -> None:
        if event.widget is widget or event.widget is getattr(widget, "_canvas", None):
            _cancel()

    widget.bind("<Enter>", _on_enter, add="+")
    widget.bind("<Leave>", _on_leave, add="+")
    widget.bind("<Destroy>", _on_destroy, add="+")


def apply_hover_border(
    widget: Any,
    theme_manager: ThemeManager,
    border_token: str = "border_focus",
) -> None:
    """Tuşlarda normal durumda çerçeveyi gizler (border_width=0), sadece hover'da ince çerçeve gösterir."""
    widget._zen_border_token = border_token
    if not hasattr(widget, "_zen_hovered"):
        widget._zen_hovered = False

    palette = theme_manager.current
    b_col = getattr(palette, border_token, palette.border_focus)
    try:
        widget.configure(border_width=1 if widget._zen_hovered else 0, border_color=b_col)
    except Exception:
        pass

    if getattr(widget, "_zen_hover_bound", False):
        return
    widget._zen_hover_bound = True

    def _on_enter(_event: tk.Event) -> None:
        try:
            if hasattr(widget, "cget") and str(widget.cget("state")) == "disabled":
                return
        except Exception:
            pass
        widget._zen_hovered = True
        p = theme_manager.current
        tok = getattr(widget, "_zen_border_token", "border_focus")
        col = getattr(p, tok, p.border_focus)
        try:
            widget.configure(border_width=1, border_color=col)
        except Exception:
            pass

    def _on_leave(_event: tk.Event) -> None:
        try:
            mx, my = widget.winfo_pointerxy()
            rx = widget.winfo_rootx()
            ry = widget.winfo_rooty()
            rw = widget.winfo_width()
            rh = widget.winfo_height()
            if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                return
        except Exception:
            pass
        widget._zen_hovered = False
        try:
            widget.configure(border_width=0)
        except Exception:
            pass

    widget.bind("<Enter>", _on_enter, add="+")
    widget.bind("<Leave>", _on_leave, add="+")
    if isinstance(widget, ctk.CTkButton) and not isinstance(
        getattr(widget, "master", None), ctk.CTkSegmentedButton
    ):
        apply_hover_scale(widget)


def refresh_hover_border(
    widget: Any,
    palette: ThemePalette,
    border_token: str | None = None,
) -> None:
    """Tema değişiminde hover çerçeve rengini ve idle border_width=0 kuralını senkronlar."""
    if border_token is not None:
        widget._zen_border_token = border_token
    tok = getattr(widget, "_zen_border_token", "border_focus")
    col = getattr(palette, tok, palette.border_focus)
    hovered = bool(getattr(widget, "_zen_hovered", False))
    try:
        widget.configure(border_color=col, border_width=1 if hovered else 0)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# PlatformBadge
# ---------------------------------------------------------------------------


def attach_glow_hover(button: ctk.CTkButton, draw: Callable[[float], None]) -> Callable[[], None]:
    """Fare üzerine gelince düğme simgesini yumuşakça parlatır.

    ``draw`` 0 (sönük) ile 1 (tam parlak) arasında bir değerle simgeyi çizer. Dönen işlev, tema
    değiştiğinde simgeyi son parlaklığıyla yeniden çizer.
    """
    steps, step_ms = 6, 18
    state: dict[str, Any] = {"p": 0.0, "job": None}

    def _set(value: float) -> None:
        state["p"] = value
        draw(value)

    def _animate(target: float) -> None:
        if state["job"]:
            button.after_cancel(state["job"])
            state["job"] = None
        if not animations_enabled():
            _set(target)
            return
        start = state["p"]

        def _tick(step: int) -> None:
            state["job"] = None
            if not button.winfo_exists():
                return
            _set(target if step >= steps else start + (target - start) * ease_out(step / steps))
            if step < steps:
                state["job"] = button.after(step_ms, _tick, step + 1)

        _tick(1)

    def _on_leave(_event: Any) -> None:
        # İmleç düğmenin kendi alt parçaları arasında gezinirken de <Leave> gelir
        dx = button.winfo_pointerx() - button.winfo_rootx()
        dy = button.winfo_pointery() - button.winfo_rooty()
        if not (0 <= dx < button.winfo_width() and 0 <= dy < button.winfo_height()):
            _animate(0.0)

    button.bind("<Enter>", lambda _e: _animate(1.0), add="+")
    button.bind("<Leave>", _on_leave, add="+")
    return lambda: draw(state["p"])


def install_text_context_menu(root: tk.Misc, theme_manager: ThemeManager) -> None:
    """Uygulamadaki tüm yazı kutularına sağ tık menüsü (kes, kopyala, yapıştır, tümünü seç) ekler."""

    def _popup(event: tk.Event) -> None:
        box = event.widget
        if not isinstance(box, (tk.Entry, tk.Text)) or str(box.cget("state")) != "normal":
            return
        box.focus_set()
        if isinstance(box, tk.Entry):
            # CTkEntry ipucu yazısını gerçek metin gibi kutuya koyar
            has_text = bool(box.get()) and not getattr(box.master, "_placeholder_text_active", False)
            selected = has_text and box.selection_present()
            hidden = bool(box.cget("show"))
        else:
            has_text = box.compare("end-1c", ">", "1.0")
            selected = bool(box.tag_ranges("sel"))
            hidden = False
        try:
            can_paste = bool(box.clipboard_get())
        except tk.TclError:
            can_paste = False

        p = theme_manager.current
        old = getattr(root, "_text_context_menu", None)
        if old is not None:
            old.destroy()
        menu = tk.Menu(
            root,
            tearoff=0,
            bg=p.card,
            fg=p.text_primary,
            activebackground=p.surface_alt,
            activeforeground=p.text_primary,
            disabledforeground=p.text_muted,
            bd=1,
        )
        root._text_context_menu = menu  # type: ignore[attr-defined]
        for key, virtual_event, enabled in (
            ("menu.cut", "<<Cut>>", selected and not hidden),
            ("menu.copy", "<<Copy>>", selected and not hidden),
            ("menu.paste", "<<Paste>>", can_paste),
            ("menu.select_all", "<<SelectAll>>", has_text),
        ):
            menu.add_command(
                label=t(key),
                state="normal" if enabled else "disabled",
                command=lambda ev=virtual_event: box.event_generate(ev),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    for widget_class in ("Entry", "Text"):
        root.bind_class(widget_class, "<Button-3>", _popup, add="+")


class PlatformBadge(ctk.CTkFrame):
    """PlatformMeta tabanlı kompakt platform renk rozeti (Twitch mor / Kick yeşil)."""

    def __init__(
        self,
        master: Any,
        meta: PlatformMeta,
        theme_manager: ThemeManager,
        compact: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, corner_radius=BADGE_RADIUS, border_width=0, **kwargs)
        self.meta = meta
        self.theme_manager = theme_manager
        self._compact = compact

        px = 7 if compact else 9
        py = 1 if compact else 2
        fsize = 10 if compact else 11

        self.label = ctk.CTkLabel(
            self,
            text=meta.display_name,
            font=ctk.CTkFont(family=FONT_FAMILY, size=fsize, weight="bold"),
        )
        self.label.pack(padx=px, pady=py)

        self._unsub = self.theme_manager.subscribe(self.apply_theme)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.apply_theme(self.theme_manager.current)

    def _on_destroy(self, event: tk.Event) -> None:
        if (event.widget is self or event.widget is getattr(self, "_canvas", None)) and self._unsub:
            self._unsub()
            self._unsub = None

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(fg_color=palette.surface_alt)
        self.label.configure(text_color=palette.text_primary)


# ---------------------------------------------------------------------------
# AnimatedToggleSwitch (Kayma + Hafif Esneme Animasyonlu Anahtar)
# ---------------------------------------------------------------------------


def _lerp_hex(c1: str, c2: str, t: float) -> str:
    a = (c1 or "#000000").strip().lstrip("#")
    b = (c2 or "#FFFFFF").strip().lstrip("#")
    if len(a) != 6 or len(b) != 6:
        return c2 if t >= 0.5 else c1
    clamped = max(0.0, min(1.0, float(t)))
    out = []
    for i in (0, 2, 4):
        x = int(a[i : i + 2], 16)
        y = int(b[i : i + 2], 16)
        out.append(int(round(x + (y - x) * clamped)))
    return "#{:02X}{:02X}{:02X}".format(*out)


@lru_cache(maxsize=512)
def _render_switch_frame(
    width: int,
    height: int,
    bg: str,
    track: str,
    thumb: str,
    progress: float,
    squash: float,
) -> Image.Image:
    """Anahtarın tek karesini 4 kat çözünürlükte çizip küçültür; böylece kenarlar pürüzsüz olur."""
    ss = 4
    w, h = width * ss, height * ss
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h / 2.0, fill=track)

    pad = h * 0.13
    base_d = h - pad * 2.0
    thumb_w = base_d * (1.0 + 0.34 * squash)
    thumb_h = base_d * (1.0 - 0.10 * squash)
    x0 = pad + max(0.0, w - pad * 2.0 - thumb_w) * progress
    y0 = (h - thumb_h) / 2.0
    draw.rounded_rectangle((x0, y0, x0 + thumb_w - 1, y0 + thumb_h - 1), radius=thumb_h / 2.0, fill=thumb)
    return img.resize((width, height), Image.Resampling.LANCZOS)


class AnimatedToggleSwitch(tk.Canvas):
    """Kenar yumuşatmalı, DPI uyumlu ve esneme (toggle squash) animasyonlu aç/kapa anahtarı."""

    _DURATION_MS = 220
    _FRAME_MS = 10

    def __init__(
        self,
        master: Any,
        *,
        value: bool = True,
        width: int = 44,
        height: int = 24,
        bg_color: str = "#181B21",
        track_off: str = "#272C35",
        track_on: str = "#53FC18",
        thumb_off: str = "#E4E4E7",
        thumb_on: str = "#FFFFFF",
        command: Callable[[bool], None] | None = None,
    ) -> None:
        try:
            scale = max(1.0, float(get_widget_scaling_factor(master)))
        except Exception:
            scale = 1.0
        self._sw_width = int(round(width * scale))
        self._sw_height = int(round(height * scale))
        super().__init__(
            master,
            width=self._sw_width,
            height=self._sw_height,
            bg=bg_color,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._bg_color = bg_color
        self._track_off = track_off
        self._track_on = track_on
        self._thumb_off = thumb_off
        self._thumb_on = thumb_on
        self._command = command

        self._value: bool = bool(value)
        self._progress: float = 1.0 if self._value else 0.0
        self._squash: float = 0.0
        self._anim_after_id: str | None = None
        self._hovered: bool = False
        self._frame_sig: tuple[Any, ...] | None = None
        self._photo = ImageTk.PhotoImage("RGB", (self._sw_width, self._sw_height), master=self)
        self.create_image(0, 0, image=self._photo, anchor="nw")

        self.bind("<Button-1>", self._on_click, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._redraw()

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, *, animate: bool = True, notify: bool = False) -> None:
        nxt = bool(value)
        changed = nxt != self._value
        self._value = nxt
        target = 1.0 if nxt else 0.0
        if animate and abs(self._progress - target) > 0.01 and self.winfo_viewable() and animations_enabled():
            self._animate_to(target)
        elif changed or self._anim_after_id is None:
            self._cancel_anim()
            self._progress = target
            self._squash = 0.0
            self._redraw()
        if notify and changed and self._command is not None:
            try:
                self._command(self._value)
            except Exception:
                pass

    def toggle(self) -> None:
        self.set(not self._value, animate=True, notify=True)

    def apply_colors(
        self,
        *,
        bg_color: str,
        track_off: str,
        track_on: str,
        thumb_off: str,
        thumb_on: str,
    ) -> None:
        self._bg_color = bg_color
        self._track_off = track_off
        self._track_on = track_on
        self._thumb_off = thumb_off
        self._thumb_on = thumb_on
        try:
            self.configure(bg=bg_color)
        except Exception:
            pass
        self._redraw()

    def _on_click(self, _event: tk.Event) -> None:
        self.toggle()

    def _on_enter(self, _event: tk.Event) -> None:
        self._hovered = True
        self._redraw()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovered = False
        self._redraw()

    def _on_destroy(self, _event: tk.Event) -> None:
        self._cancel_anim()

    def _cancel_anim(self) -> None:
        if self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def _animate_to(self, target: float) -> None:
        self._cancel_anim()
        start = self._progress
        started_at = time.perf_counter()

        def _tick() -> None:
            self._anim_after_id = None
            if not self.winfo_exists():
                return
            t = min(1.0, (time.perf_counter() - started_at) * 1000.0 / self._DURATION_MS)
            self._progress = start + (target - start) * ease_out(t)
            # Başparmak yola çıkarken uzar, yerine otururken eski biçimine döner
            self._squash = math.sin(math.pi * math.sqrt(t))
            if t >= 1.0:
                self._progress = target
                self._squash = 0.0
            self._redraw()
            if t < 1.0:
                self._anim_after_id = self.after(self._FRAME_MS, _tick)

        _tick()

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        progress = round(self._progress, 2)
        track = _lerp_hex(self._track_off, self._track_on, progress)
        if self._hovered:
            track = _lerp_hex(track, "#FFFFFF", 0.08)
        sig = (
            self._sw_width,
            self._sw_height,
            self._bg_color,
            track,
            _lerp_hex(self._thumb_off, self._thumb_on, progress),
            progress,
            round(self._squash, 2),
        )
        if sig == self._frame_sig:
            return
        self._frame_sig = sig
        self._photo.paste(_render_switch_frame(*sig))


# ---------------------------------------------------------------------------
# ToastManager (Sağ Üst, Köşesiz Hap Formu, Tema Uyumlu ve Animasyonlu)
# ---------------------------------------------------------------------------


def _win32_top_hwnd(widget: tk.Misc) -> int:
    if sys.platform != "win32":
        return 0
    try:
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        get_anc = u32.GetAncestor
        get_anc.argtypes = [wintypes.HWND, wintypes.UINT]
        get_anc.restype = wintypes.HWND
        raw = int(widget.winfo_id())
        return int(get_anc(raw, 2) or 0) or raw
    except Exception:
        return 0


class _ToastCard(tk.Toplevel):
    """Tek bir sağ-üst, köşesiz (tam yuvarlatılmış), tema uyumlu yüzen bildirim kartı."""

    CARD_WIDTH: int = 272
    CORNER_RADIUS: int = 22
    TARGET_ALPHA: float = 0.96

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        message: str,
        kind: str,
        title: str,
        on_close: Callable[["_ToastCard"], None],
        *,
        platform: str | None = None,
        on_click: Callable[[], None] | None = None,
        duration_ms: int = 4200,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.transient(master)

        self.theme_manager = theme_manager
        self.kind = (kind or "info").strip().lower()
        self.platform = (platform or "").strip().lower() or None
        self._on_close = on_close
        self._on_click = on_click
        self._duration_ms = max(0, int(duration_ms))

        self.after_id: str | None = None
        self._anim_after_id: str | None = None
        self._y_anim_after_id: str | None = None
        self._closing: bool = False
        self._hovered: bool = False
        self._alpha: float = 0.0
        self._offset_x: float = 38.0
        self._base_x: int = 0
        self._cur_y: float = 0.0
        self._target_y: int = 0
        self._card_w: int = self.CARD_WIDTH
        self._card_h: int = 48
        self._win32_ready: bool = False

        palette = self.theme_manager.current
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

        self.card = ctk.CTkFrame(
            self,
            corner_radius=self.CORNER_RADIUS,
            border_width=1,
            bg_color=self._chroma_key,
            width=self.CARD_WIDTH,
        )
        self.card.pack(fill="both", expand=True)
        self.card.grid_columnconfigure(1, weight=1)
        self.card.grid_rowconfigure(0, weight=1)

        # Sol: Platform logosu (Kick/Twitch) veya sade semantik nokta
        self.icon_lbl = ctk.CTkLabel(self.card, text="", width=18, height=18)
        self.icon_lbl.grid(row=0, column=0, padx=(14, 8), pady=0, sticky="w")

        # Orta: Kompakt başlık / canlı etiketi ve kısa mesaj
        self._text_box = ctk.CTkFrame(self.card, fg_color="transparent")
        self._text_box.grid(row=0, column=1, sticky="ew", pady=(7, 7))
        self._text_box.grid_columnconfigure(0, weight=1)

        self._has_title = bool(title.strip())
        self.title_lbl: ctk.CTkLabel | None = None
        self.live_pill: ctk.CTkLabel | None = None
        self._title_row: ctk.CTkFrame | None = None
        if self._has_title:
            self._title_row = ctk.CTkFrame(self._text_box, fg_color="transparent")
            self._title_row.grid(row=0, column=0, sticky="ew")
            self.title_lbl = ctk.CTkLabel(
                self._title_row,
                text=title.strip(),
                height=16,
                anchor="w",
                justify="left",
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            )
            self.title_lbl.pack(side="left")

            if self.kind == "live":
                live_c = self._live_brand_color(palette)
                self.live_pill = ctk.CTkLabel(
                    self._title_row,
                    text=f" {t('player.status.live')}",
                    height=14,
                    image=get_live_dot_icon(live_c, size=6),
                    compound="left",
                    font=ctk.CTkFont(family=FONT_FAMILY, size=9, weight="bold"),
                    text_color=live_c,
                )
                self.live_pill.pack(side="left", padx=(6, 0))

        self.msg_lbl = ctk.CTkLabel(
            self._text_box,
            text=message,
            height=15 if self._has_title else 18,
            anchor="w",
            justify="left",
            wraplength=184,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11 if self._has_title else 12),
        )
        self.msg_lbl.grid(
            row=1 if self._has_title else 0,
            column=0,
            sticky="ew",
            pady=(1, 0) if self._has_title else (2, 2),
        )

        # Sağ: Minimal dairesel kapatma düğmesi
        self.close_btn = ctk.CTkButton(
            self.card,
            text="✕",
            width=22,
            height=22,
            corner_radius=11,
            border_width=0,
            fg_color="transparent",
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
            command=lambda: self._on_close(self),
        )
        self.close_btn.grid(row=0, column=2, padx=(4, 10), pady=0, sticky="e")

        if self._on_click is not None:
            bind_clickable_tree(
                self.card,
                on_click=self._handle_card_click,
                on_enter=self._on_enter,
                on_leave=self._on_leave,
                exclude=(self.close_btn,),
            )
        else:
            self.bind("<Enter>", lambda _e: self._on_enter(), add="+")
            self.bind("<Leave>", lambda _e: self._on_leave(), add="+")

        self.apply_theme(palette)

    def _handle_card_click(self) -> None:
        if self._closing:
            return
        cb = self._on_click
        self._on_close(self)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _on_enter(self) -> None:
        self._hovered = True
        self.pause_timer()
        p = self.theme_manager.current
        try:
            self.card.configure(
                fg_color=p.card_hover if self._on_click is not None else self._surface_color(p),
                border_color=self._accent_color(p) if self._on_click is not None else p.border_focus,
            )
        except Exception:
            pass

    def _on_leave(self) -> None:
        self._hovered = False
        p = self.theme_manager.current
        try:
            self.card.configure(
                fg_color=self._surface_color(p),
                border_color=p.border,
            )
        except Exception:
            pass
        if not self._closing and self._duration_ms > 0:
            self.schedule_dismiss(min(self._duration_ms, 1800))

    def _surface_color(self, palette: ThemePalette) -> str:
        if palette.id == "oled_black":
            return palette.surface_alt
        return palette.card

    def _live_brand_color(self, palette: ThemePalette) -> str:
        if self.platform == "kick":
            return "#16A34A" if palette.is_light else "#53FC18"
        if self.platform == "twitch":
            return "#9146FF"
        return palette.accent

    def _accent_color(self, palette: ThemePalette) -> str:
        if self.kind == "live":
            return self._live_brand_color(palette)
        accent_map = {
            "success": palette.success,
            "warning": palette.warning,
            "error": palette.danger,
            "info": palette.accent,
        }
        return accent_map.get(self.kind, palette.accent)

    def apply_theme(self, palette: ThemePalette) -> None:
        new_key = "#FEFEFD" if palette.is_light else "#010102"
        if new_key != self._chroma_key:
            self._chroma_key = new_key
            try:
                self.configure(bg=new_key)
                self.wm_attributes("-transparentcolor", new_key)
            except Exception:
                pass

        accent = self._accent_color(palette)
        bg = palette.card_hover if (self._hovered and self._on_click is not None) else self._surface_color(palette)
        border = (accent if self._on_click is not None else palette.border_focus) if self._hovered else palette.border

        self.card.configure(bg_color=self._chroma_key, fg_color=bg, border_color=border)
        if self.platform in ("kick", "twitch"):
            self.icon_lbl.configure(image=get_platform_logo(self.platform, size=18))
        else:
            self.icon_lbl.configure(image=get_live_dot_icon(accent, size=8))

        if self.title_lbl is not None:
            self.title_lbl.configure(text_color=palette.text_primary)
        if self.live_pill is not None:
            live_c = self._live_brand_color(palette)
            self.live_pill.configure(
                image=get_live_dot_icon(live_c, size=6),
                text_color=live_c,
            )
        self.msg_lbl.configure(
            text_color=palette.text_secondary if self._has_title else palette.text_primary
        )
        self.close_btn.configure(
            text_color=palette.text_muted,
            hover_color=palette.card_hover,
        )

    def configure_win32(self) -> None:
        if sys.platform != "win32":
            return
        try:
            from ctypes import wintypes

            self.update_idletasks()
            u32 = ctypes.windll.user32
            get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
            get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
            get_lp.restype = ctypes.c_ssize_t
            set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
            set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_lp.restype = ctypes.c_ssize_t

            ov_hwnd = _win32_top_hwnd(self)
            app_hwnd = _win32_top_hwnd(self.master)
            if app_hwnd:
                set_lp(ov_hwnd, -8, app_hwnd)
            cur_ex = int(get_lp(ov_hwnd, -20))
            set_lp(ov_hwnd, -20, (cur_ex | 0x00000080) & ~0x00040000)
            self._win32_ready = True
        except Exception:
            pass

    def measure_height(self) -> int:
        try:
            self.update_idletasks()
            sc = get_widget_scaling_factor(self.card)
            self._card_w = max(int(round(self.CARD_WIDTH * sc)), int(self.card.winfo_reqwidth()))
            self._card_h = max(int(round(44 * sc)), int(self.card.winfo_reqheight()))
        except Exception:
            self._card_w = self.CARD_WIDTH
            self._card_h = 50
        return self._card_h

    def apply_pos(self, *, show: bool = False) -> None:
        if not self.winfo_exists():
            return
        x = int(round(self._base_x + self._offset_x))
        y = int(round(self._cur_y))
        w = self._card_w
        h = self._card_h
        try:
            self.geometry(f"{w}x{h}+{x}+{y}")
            if show and not self.winfo_ismapped():
                self.deiconify()
            if sys.platform == "win32":
                from ctypes import wintypes

                u32 = ctypes.windll.user32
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
                flags = 0x0010 | 0x0020  # SWP_NOACTIVATE | SWP_FRAMECHANGED
                if show:
                    flags |= 0x0040  # SWP_SHOWWINDOW
                set_pos(_win32_top_hwnd(self), 0, x, y, w, h, flags)
        except Exception:
            pass

    def set_target_pos(self, base_x: int, target_y: int, *, animate_y: bool = True) -> None:
        self._base_x = base_x
        self._target_y = target_y
        if not animate_y or abs(self._cur_y - target_y) < 1.5:
            self._cancel_y_anim()
            self._cur_y = float(target_y)
            self.apply_pos()
            return
        self._start_y_glide(float(target_y))

    def _cancel_anim(self) -> None:
        if self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def _cancel_y_anim(self) -> None:
        if self._y_anim_after_id:
            try:
                self.after_cancel(self._y_anim_after_id)
            except Exception:
                pass
            self._y_anim_after_id = None

    def _start_y_glide(self, target_y: float) -> None:
        self._cancel_y_anim()
        start_y = self._cur_y
        steps = 9
        step_ms = 18

        def _tick(step: int) -> None:
            self._y_anim_after_id = None
            if not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 3
            self._cur_y = start_y + (target_y - start_y) * eased
            self.apply_pos()
            if step < steps:
                self._y_anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def animate_in(self, base_x: int, target_y: int) -> None:
        self._cancel_anim()
        self._base_x = base_x
        self._target_y = target_y
        self._cur_y = float(target_y)
        self._offset_x = 38.0
        self._alpha = 0.0
        self.configure_win32()
        self.apply_pos(show=True)

        steps = 11
        step_ms = 20

        def _tick(step: int) -> None:
            self._anim_after_id = None
            if self._closing or not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 3
            self._offset_x = 38.0 * (1.0 - eased)
            self._alpha = self.TARGET_ALPHA * eased
            try:
                self.attributes("-alpha", max(0.0, min(1.0, self._alpha)))
            except Exception:
                pass
            self.apply_pos()
            if step < steps:
                self._anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def animate_out(self, on_done: Callable[[], None]) -> None:
        if self._closing:
            return
        self._closing = True
        self.pause_timer()
        self._cancel_anim()
        self._cancel_y_anim()
        if not self.winfo_exists():
            on_done()
            return

        start_alpha = self._alpha
        start_ox = self._offset_x
        steps = 8
        step_ms = 20

        def _tick(step: int) -> None:
            self._anim_after_id = None
            if not self.winfo_exists():
                on_done()
                return
            t = min(1.0, step / float(steps))
            eased = t * t
            self._offset_x = start_ox + (32.0 - start_ox) * eased
            self._alpha = start_alpha * (1.0 - eased)
            try:
                self.attributes("-alpha", max(0.0, min(1.0, self._alpha)))
            except Exception:
                pass
            self.apply_pos()
            if step < steps:
                self._anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))
            else:
                on_done()

        _tick(1)

    def pause_timer(self) -> None:
        if self.after_id:
            try:
                self.master.after_cancel(self.after_id)
            except Exception:
                pass
            self.after_id = None

    def schedule_dismiss(self, delay_ms: int) -> None:
        self.pause_timer()
        if delay_ms > 0 and not self._closing:
            try:
                self.after_id = self.master.after(delay_ms, lambda: self._on_close(self))
            except Exception:
                pass

    def force_destroy(self) -> None:
        self._closing = True
        self.pause_timer()
        self._cancel_anim()
        self._cancel_y_anim()
        try:
            if self.winfo_exists():
                self.withdraw()
                self.destroy()
        except Exception:
            pass


class Tooltip:
    """Tema uyumlu, hafif ve odak çalmayan widget ipucu (Tooltip)."""

    def __init__(
        self,
        widget: Any,
        text: str | Callable[[], str],
        theme_manager: ThemeManager,
        delay_ms: int = 320,
        wraplength: int = 0,
        justify: str = "center",
    ) -> None:
        self.widget = widget
        self._text_or_fn = text
        self.theme_manager = theme_manager
        self.delay_ms = max(80, int(delay_ms))
        self._wraplength = max(0, int(wraplength))
        self._justify = str(justify or "center")
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None

        widget.bind("<Enter>", self._on_enter, add="+")
        widget.bind("<Leave>", self._on_leave, add="+")
        widget.bind("<ButtonPress>", self._on_leave, add="+")
        widget.bind("<Destroy>", self._on_destroy, add="+")

    def resolve_text(self) -> str:
        val = self._text_or_fn() if callable(self._text_or_fn) else self._text_or_fn
        return str(val or "").strip()

    def _on_enter(self, _event: tk.Event | None = None) -> None:
        self._cancel_timer()
        try:
            if hasattr(self.widget, "cget") and str(self.widget.cget("state")) == "disabled":
                return
        except Exception:
            pass
        try:
            if not self.widget.winfo_exists():
                return
            self._after_id = self.widget.after(self.delay_ms, self.show)
        except Exception:
            pass

    def _on_leave(self, _event: tk.Event | None = None) -> None:
        self._cancel_timer()
        self.hide()

    def _on_destroy(self, event: tk.Event | None = None) -> None:
        if event is None or event.widget is self.widget:
            self._cancel_timer()
            self.hide()

    def _cancel_timer(self) -> None:
        if self._after_id:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def show(self) -> None:
        self._after_id = None
        if self._tip_win is not None:
            return
        try:
            if not self.widget.winfo_exists() or not self.widget.winfo_ismapped():
                return
        except Exception:
            return

        txt = self.resolve_text()
        if not txt:
            return

        p = self.theme_manager.current
        bg = p.card if p.is_light else "#18181B"
        fg = p.text_primary if p.is_light else "#FAFAFA"
        bd = p.border

        try:
            top = self.widget.winfo_toplevel()
            win = tk.Toplevel(top)
        except Exception:
            return
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=bd)

        if sys.platform == "win32":
            try:
                from ctypes import wintypes

                win.update_idletasks()
                raw_hwnd = int(win.winfo_id())
                u32 = ctypes.windll.user32
                get_parent = u32.GetParent
                get_parent.argtypes = [wintypes.HWND]
                get_parent.restype = wintypes.HWND
                top_hwnd = int(get_parent(wintypes.HWND(raw_hwnd)) or 0) or raw_hwnd
                gwl_ex = -20
                ws_ex_tool = 0x00000080
                ws_ex_noact = 0x08000000
                ws_ex_app = 0x00040000
                get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
                get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
                get_lp.restype = ctypes.c_ssize_t
                set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
                set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                set_lp.restype = ctypes.c_ssize_t
                cur_ex = int(get_lp(wintypes.HWND(top_hwnd), gwl_ex))
                set_lp(wintypes.HWND(top_hwnd), gwl_ex, (cur_ex | ws_ex_tool | ws_ex_noact) & ~ws_ex_app)
            except Exception:
                pass

        mon_x, mon_y, mon_w, mon_h, dpi_scale = get_monitor_physical_work_area(self.widget)
        pad_x = 12 if self._wraplength > 0 else 9
        pad_y = 7 if self._wraplength > 0 else 4
        inner = tk.Frame(win, bg=bg, padx=pad_x, pady=pad_y, bd=0, highlightthickness=0)
        inner.pack(padx=1, pady=1)
        lbl_kwargs: dict[str, Any] = {
            "text": txt,
            "bg": bg,
            "fg": fg,
            "font": (FONT_FAMILY, 9) if self._wraplength > 0 else (FONT_FAMILY, 9, "bold"),
            "justify": self._justify,
        }
        if self._wraplength > 0:
            lbl_kwargs["wraplength"] = int(round(self._wraplength * max(1.0, dpi_scale)))
        lbl = tk.Label(inner, **lbl_kwargs)
        lbl.pack()

        try:
            win.update_idletasks()
            tw = max(40, int(win.winfo_reqwidth()))
            th = max(22, int(win.winfo_reqheight()))
            rx = int(self.widget.winfo_rootx())
            ry = int(self.widget.winfo_rooty())
            rw = int(self.widget.winfo_width())
            rh = int(self.widget.winfo_height())

            x = max(mon_x + 8, min(mon_x + mon_w - tw - 8, rx + (rw - tw) // 2))
            y = ry - th - 6
            if y < mon_y + 8:
                y = min(mon_y + mon_h - th - 8, ry + rh + 6)
            y = max(mon_y + 8, min(mon_y + mon_h - th - 8, y))
            win.geometry(f"{tw}x{th}+{x}+{y}")
            win.deiconify()
            self._tip_win = win
        except Exception:
            try:
                win.destroy()
            except Exception:
                pass
            self._tip_win = None

    def hide(self) -> None:
        win = self._tip_win
        self._tip_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except Exception:
                pass


def attach_tooltip(
    widget: Any,
    text: str | Callable[[], str],
    theme_manager: ThemeManager,
    delay_ms: int = 320,
    wraplength: int = 0,
    justify: str = "center",
) -> Tooltip:
    """Widget'a tema uyumlu ipucu (Tooltip) bağlar."""
    tip = Tooltip(
        widget,
        text=text,
        theme_manager=theme_manager,
        delay_ms=delay_ms,
        wraplength=wraplength,
        justify=justify,
    )
    try:
        setattr(widget, "_zen_tooltip", tip)
    except Exception:
        pass
    return tip


class InfoIconButton(ctk.CTkLabel):
    """Varsayılan olarak soluk duran, fare üzerine gelince parlayıp açıklamasını gösteren '(i)' simgesi."""

    _ICON_SIZE = 15
    _ICON_PAD = 4
    _IDLE_ALPHA = 0.52

    def __init__(
        self,
        master: Any,
        *,
        text: str | Callable[[], str],
        theme_manager: ThemeManager,
        wraplength: int = 310,
    ) -> None:
        self.theme_manager = theme_manager
        self._hovered: bool = False
        self._hover_progress: float = 0.0
        self._anim_after_id: str | None = None
        box = self._ICON_SIZE + 2 * self._ICON_PAD
        super().__init__(
            master,
            text="",
            width=box,
            height=box,
            fg_color="transparent",
            cursor="hand2",
        )
        self._tooltip = attach_tooltip(
            self,
            text=text,
            theme_manager=theme_manager,
            delay_ms=110,
            wraplength=wraplength,
            justify="left",
        )
        self.bind("<Enter>", lambda _e: self._on_hover(True), add="+")
        self.bind("<Leave>", lambda _e: self._on_hover(False), add="+")
        self.bind("<Destroy>", self._on_info_destroy, add="+")
        self._apply_visual(self.theme_manager.current, 0.0)

    def set_text(self, text: str | Callable[[], str]) -> None:
        self._tooltip._text_or_fn = text

    def _on_info_destroy(self, event: tk.Event) -> None:
        if (event.widget is self or event.widget is getattr(self, "_canvas", None)) and self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None

    def _apply_visual(self, palette: ThemePalette, progress: float) -> None:
        if not self.winfo_exists():
            return
        prog = max(0.0, min(1.0, float(progress)))
        self._hover_progress = prog
        lit = prog > 0.05
        col = palette.text_primary if lit else palette.text_muted
        alpha = round(self._IDLE_ALPHA + (1.0 - self._IDLE_ALPHA) * prog, 2)
        glow_col = palette.accent if not palette.is_light else palette.border_focus
        self.configure(
            image=get_info_icon(
                color=col,
                size=self._ICON_SIZE,
                glow_color=glow_col,
                glow_alpha=prog,
                pad=self._ICON_PAD,
                alpha=alpha,
            )
        )

    def _animate_hover(self, target: float) -> None:
        if self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None
        if not self.winfo_exists():
            return
        start_p = self._hover_progress
        delta = target - start_p
        if abs(delta) < 0.02:
            self._apply_visual(self.theme_manager.current, target)
            return
        steps = 6
        step_ms = 16

        def _tick(step: int) -> None:
            self._anim_after_id = None
            if not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 2
            cur_p = target if step >= steps else (start_p + delta * eased)
            self._apply_visual(self.theme_manager.current, cur_p)
            if step < steps:
                self._anim_after_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def _on_hover(self, hovered: bool) -> None:
        if not hovered:
            try:
                mx, my = self.winfo_pointerxy()
                rx = self.winfo_rootx()
                ry = self.winfo_rooty()
                rw = self.winfo_width()
                rh = self.winfo_height()
                if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                    return
            except Exception:
                pass
        self._hovered = bool(hovered)
        self._animate_hover(1.0 if hovered else 0.0)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._apply_visual(palette, 1.0 if self._hovered else 0.0)


def send_windows_desktop_notification(
    title: str,
    message: str,
    *,
    kind: str = "info",
    icon_path: str | None = None,
) -> bool:
    """Pencere simge durumundayken veya tepsideyken yerel Windows masaüstü bildirimi gönderir."""
    if sys.platform != "win32" or not (message or "").strip():
        return False

    clean_title = (title or APP_NAME).strip()[:63] or APP_NAME
    clean_msg = (message or "").strip()[:255]
    ico = icon_path or os.path.join(ASSETS_DIR, "zenlive.ico")

    info_flags = 0x00000001  # NIIF_INFO
    if kind == "error":
        info_flags = 0x00000003  # NIIF_ERROR
    elif kind == "warning":
        info_flags = 0x00000002  # NIIF_WARNING

    def _dispatch() -> None:
        try:
            from ctypes import wintypes

            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            class _NOTIFYICONDATAW(ctypes.Structure):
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
                    ("guidItem", _GUID),
                    ("hBalloonIcon", wintypes.HICON),
                ]

            u32 = ctypes.windll.user32
            s32 = ctypes.windll.shell32

            create_win = u32.CreateWindowExW
            create_win.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
            ]
            create_win.restype = wintypes.HWND

            destroy_win = u32.DestroyWindow
            destroy_win.argtypes = [wintypes.HWND]
            destroy_win.restype = wintypes.BOOL

            load_img = u32.LoadImageW
            load_img.argtypes = [
                wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            load_img.restype = wintypes.HANDLE

            load_ico = u32.LoadIconW
            load_ico.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
            load_ico.restype = wintypes.HICON

            destroy_ico = u32.DestroyIcon
            destroy_ico.argtypes = [wintypes.HICON]
            destroy_ico.restype = wintypes.BOOL

            notify_icon = s32.Shell_NotifyIconW
            notify_icon.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
            notify_icon.restype = wintypes.BOOL

            hwnd = create_win(
                0, "STATIC", "ZenLiveNotif", 0, 0, 0, 0, 0, None, None, None, None
            )
            if not hwnd:
                return

            loaded_custom = False
            hicon = None
            if ico and os.path.isfile(ico):
                hicon = load_img(None, ico, 1, 0, 0, 0x0010 | 0x0040)
                if hicon:
                    loaded_custom = True
            if not hicon:
                hicon = load_ico(None, ctypes.c_void_p(32516))

            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1001
            nid.uFlags = 0x00000002 | 0x00000004 | 0x00000010  # NIF_ICON | NIF_TIP | NIF_INFO
            nid.hIcon = hicon
            nid.szTip = APP_NAME
            nid.szInfoTitle = clean_title
            nid.szInfo = clean_msg
            nid.uTimeout_or_Version = 5000
            nid.dwInfoFlags = info_flags

            try:
                notify_icon(0, ctypes.byref(nid))  # NIM_ADD
                threading.Event().wait(6.0)
            finally:
                try:
                    notify_icon(2, ctypes.byref(nid))  # NIM_DELETE
                except Exception:
                    pass
                if loaded_custom and hicon:
                    try:
                        destroy_ico(hicon)
                    except Exception:
                        pass
                try:
                    destroy_win(hwnd)
                except Exception:
                    pass
        except Exception:
            pass

    try:
        threading.Thread(target=_dispatch, daemon=True, name="ZenWinNotif").start()
        return True
    except Exception:
        return False


class ToastManager:
    """Ana pencerenin sağ üst köşesinde köşesiz, tema uyumlu ve animasyonlu bildirimleri yönetir."""

    MAX_VISIBLE = 4

    def __init__(
        self,
        master: ctk.CTk,
        theme_manager: ThemeManager,
        desktop_notifier: Callable[[str, str, str], bool] | None = None,
    ) -> None:
        self.master = master
        self.theme_manager = theme_manager
        self._desktop_notifier = desktop_notifier
        self._items: list[_ToastCard] = []
        self._unsub = self.theme_manager.subscribe(self._apply_theme)
        self._bind_ids: list[tuple[str, str]] = [
            ("<Configure>", self.master.bind("<Configure>", self._on_master_configure, add="+")),
            ("<Unmap>", self.master.bind("<Unmap>", self._on_master_unmap, add="+")),
        ]

    def _compute_anchor(self, card_w: int | None = None) -> tuple[int, int]:
        self.master.update_idletasks()
        scale = get_window_scaling_factor(self.master)
        mx = int(self.master.winfo_rootx())
        my = int(self.master.winfo_rooty())
        mw = int(self.master.winfo_width())
        topbar_vis = bool(getattr(self.master, "_topbar_visible", False))
        top_pad = int(round((74 if topbar_vis else 18) * scale))
        right_pad = int(round(16 * scale))
        eff_w = int(card_w if card_w is not None else round(_ToastCard.CARD_WIDTH * scale))
        base_x = mx + max(right_pad, mw - eff_w - right_pad)
        base_y = my + top_pad
        mon_x, mon_y, mon_w, mon_h, _ = get_monitor_physical_work_area(self.master)
        base_x = max(mon_x + 8, min(mon_x + mon_w - eff_w - 8, base_x))
        base_y = max(mon_y + 8, min(mon_y + mon_h - 60, base_y))
        return base_x, base_y

    def show(
        self,
        message: str,
        kind: str = "info",
        duration_ms: int = 4200,
        title: str = "",
        *,
        platform: str | None = None,
        on_click: Callable[[], None] | None = None,
    ) -> None:
        """Sağ üstten yumuşak animasyonla yeni bir bildirim kartı gösterir."""
        if not message:
            return
        try:
            if not self.master.winfo_exists():
                return
            win_state = str(self.master.state()).lower()
            is_mapped = bool(self.master.winfo_ismapped())
        except Exception:
            return

        if win_state in ("iconic", "withdrawn") or not is_mapped:
            notif_title = (title or APP_NAME).strip() or APP_NAME
            if kind == "live" and title:
                notif_title = t("toast.live_title", name=title)
            notifier = self._desktop_notifier
            if notifier is not None:
                try:
                    if notifier(notif_title, message, kind):
                        return
                except Exception:
                    pass
            send_windows_desktop_notification(notif_title, message, kind=kind)
            return

        while len(self._items) >= self.MAX_VISIBLE:
            self._dismiss(self._items[0], reflow=False, immediate=True)

        card = _ToastCard(
            self.master,
            theme_manager=self.theme_manager,
            message=message,
            kind=kind,
            title=title,
            on_close=self._dismiss,
            platform=platform,
            on_click=on_click,
            duration_ms=duration_ms,
        )
        card.measure_height()
        self._items.append(card)

        base_x, base_y = self._compute_anchor(card._card_w)
        # En yeni bildirim en üstte; mevcut kartlar aşağı doğru yumuşakça kayar
        card.animate_in(base_x, base_y)
        self._reflow(skip_card=card, animate_y=True)

        if duration_ms > 0:
            card.schedule_dismiss(duration_ms)

    def _dismiss(
        self,
        card: _ToastCard,
        reflow: bool = True,
        immediate: bool = False,
    ) -> None:
        if card in self._items:
            self._items.remove(card)
        if reflow:
            self._reflow(animate_y=True)
        if immediate:
            card.force_destroy()
            return
        card.animate_out(card.force_destroy)

    def _reflow(
        self,
        *,
        skip_card: _ToastCard | None = None,
        animate_y: bool = True,
    ) -> None:
        if not self._items:
            return
        try:
            ref_w = max((c._card_w for c in self._items if c.winfo_exists()), default=_ToastCard.CARD_WIDTH)
            base_x, base_y = self._compute_anchor(ref_w)
        except Exception:
            return
        y_cursor = base_y
        for card in reversed(self._items):
            try:
                if not card.winfo_exists():
                    continue
                h = card.measure_height()
                if card is not skip_card:
                    card.set_target_pos(base_x, y_cursor, animate_y=animate_y)
                y_cursor += h + 8
            except Exception:
                continue

    def _on_master_configure(self, event: tk.Event) -> None:
        if event.widget is self.master and self._items:
            self._reflow(animate_y=False)

    def _on_master_unmap(self, event: tk.Event) -> None:
        if event.widget is not self.master or not self._items:
            return
        try:
            if str(self.master.state()).lower() == "iconic":
                self.clear_all()
        except Exception:
            pass

    def _apply_theme(self, palette: ThemePalette) -> None:
        for card in list(self._items):
            try:
                if card.winfo_exists():
                    card.apply_theme(palette)
            except Exception:
                continue

    def clear_all(self) -> None:
        for card in list(self._items):
            self._dismiss(card, reflow=False, immediate=True)

    def dispose(self) -> None:
        self.clear_all()
        for seq, bid in self._bind_ids:
            try:
                self.master.unbind(seq, bid)
            except Exception:
                pass
        self._bind_ids.clear()
        if self._unsub:
            try:
                self._unsub()
            except Exception:
                pass
            self._unsub = None


# ---------------------------------------------------------------------------
# ConfirmDialog
# ---------------------------------------------------------------------------


class ConfirmDialog(ctk.CTkToplevel):
    """Yıkıcı veya kritik eylemler için temalı onay penceresi."""

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        title: str,
        message: str,
        confirm_text: str | None = None,
        cancel_text: str | None = None,
        danger: bool = False,
        on_confirm: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._danger = danger
        self._on_confirm = on_confirm
        confirm_text = confirm_text or t("common.confirm")
        cancel_text = cancel_text or t("dialog.cancel")

        self.title(title)
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 440, 220)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        self.card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        self.card.pack(fill="both", expand=True, padx=16, pady=16)

        self.title_lbl = ctk.CTkLabel(
            self.card,
            text=title,
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"),
        )
        self.title_lbl.pack(fill="x", padx=20, pady=(18, 6))

        self.msg_lbl = ctk.CTkLabel(
            self.card,
            text=message,
            anchor="w",
            justify="left",
            wraplength=365,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.msg_lbl.pack(fill="x", expand=True, padx=20, pady=(0, 14))

        btn_row = ctk.CTkFrame(self.card, fg_color="transparent")
        btn_row.pack(fill="x", padx=20, pady=(0, 18))

        self.cancel_btn = ctk.CTkButton(
            btn_row,
            text=cancel_text,
            height=40,
            width=110,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self.destroy,
        )
        self.cancel_btn.pack(side="left")
        apply_hover_border(self.cancel_btn, self.theme_manager)

        cta_bg = p.danger if danger else p.accent
        cta_hover = p.danger_hover if danger else p.accent_hover
        cta_fg = (p.surface if p.is_light else p.text_primary) if danger else p.accent_fg

        self.confirm_btn = ctk.CTkButton(
            btn_row,
            text=confirm_text,
            height=40,
            width=140,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=cta_bg,
            hover_color=cta_hover,
            text_color=cta_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._handle_confirm,
        )
        self.confirm_btn.pack(side="right")
        apply_hover_border(
            self.confirm_btn,
            self.theme_manager,
            border_token="danger" if danger else "border_focus",
        )

        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            self.grab_set()
            self.focus_force()
        except Exception:
            pass

    def _handle_confirm(self) -> None:
        cb = self._on_confirm
        self.destroy()
        if cb is not None:
            cb()


# ---------------------------------------------------------------------------
# OAuthSetupDialog
# ---------------------------------------------------------------------------

_OAUTH_SPECS: dict[str, dict[str, Any]] = {
    "twitch": {
        "title": "Twitch OAuth Kurulumu (.env)",
        "console_label": "Twitch Geliştirici Konsolunu Aç",
        "console_url": "https://dev.twitch.tv/console/apps",
        "id_key": "TWITCH_CLIENT_ID",
        "secret_key": "TWITCH_CLIENT_SECRET",
        "port_key": "TWITCH_REDIRECT_PORT",
        "default_port": 17563,
        "redirect_host": "localhost",
        "secret_required": False,
        "steps": (
            "1. dev.twitch.tv/console/apps adresinde 'Register Your Application' düğmesine tıklayın.\n"
            "2. OAuth Redirect URLs alanına aşağıdaki localhost adresini birebir yapıştırıp 'Add' deyin.\n"
            "3. Category olarak 'Application Integration' ve Client Type olarak 'Confidential' seçin.\n"
            "4. 'Manage' sayfasından Client ID ve 'New Secret' ile Client Secret alıp aşağıya girin.\n"
            "   (Not: Client Secret girilirse oturum otomatik yenilenir; boş bırakılırsa Implicit akış kullanılır.)"
        ),
    },
    "kick": {
        "title": "Kick OAuth 2.1 Kurulumu (.env)",
        "console_label": "Kick Geliştirici Ayarlarını Aç",
        "console_url": "https://kick.com/settings/developer",
        "id_key": "KICK_CLIENT_ID",
        "secret_key": "KICK_CLIENT_SECRET",
        "port_key": "KICK_REDIRECT_PORT",
        "default_port": 17564,
        "redirect_host": "127.0.0.1",
        "secret_required": True,
        "steps": (
            "1. Kick hesabınızda Settings > Developer sekmesinden yeni bir uygulama oluşturun.\n"
            "2. Redirect URI alanına aşağıdaki adresi birebir ekleyin.\n"
            "3. İzinlerden (Scopes) 'user:read' ve 'channel:read' kutularını işaretleyin.\n"
            "4. Client ID ve Client Secret değerlerini aşağıya yapıştırıp kaydedin."
        ),
    },
}


class OAuthSetupDialog(ctk.CTkToplevel):
    """Twitch ve Kick OAuth anahtarlarını uygulama içinden .env'ye kaydeden kurulum penceresi."""

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        provider_key: str = "twitch",
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self.provider_key = provider_key.strip().lower() if provider_key else "twitch"
        if self.provider_key not in _OAUTH_SPECS:
            self.provider_key = "twitch"
        self.spec = _OAUTH_SPECS[self.provider_key]
        self._on_saved = on_saved
        self._secret_visible = False

        self.title(self.spec["title"])
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 580, 620)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        container = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        container.pack(fill="both", expand=True, padx=16, pady=16)

        # Başlık satırı
        header = ctk.CTkFrame(container, fg_color="transparent")
        header.pack(fill="x", padx=22, pady=(18, 8))

        ctk.CTkLabel(
            header,
            text=self.spec["title"],
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=18, weight="bold"),
        ).pack(side="left")

        console_btn = ctk.CTkButton(
            header,
            text=self.spec["console_label"] + " ↗",
            height=36,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: webbrowser.open(self.spec["console_url"]),
        )
        console_btn.pack(side="right")
        apply_hover_border(console_btn, self.theme_manager)

        # Adım adım rehber kutusu
        guide_box = ctk.CTkFrame(
            container,
            fg_color=p.surface,
            border_color=p.border,
            border_width=1,
            corner_radius=10,
        )
        guide_box.pack(fill="x", padx=22, pady=(4, 12))

        ctk.CTkLabel(
            guide_box,
            text=self.spec["steps"],
            anchor="w",
            justify="left",
            wraplength=500,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=14, pady=12)

        # Redirect URI + Kopyala satırı
        ctk.CTkLabel(
            container,
            text="Yönlendirme Adresi (Redirect URI)",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(0, 4))

        uri_row = ctk.CTkFrame(container, fg_color="transparent")
        uri_row.pack(fill="x", padx=22, pady=(0, 10))
        uri_row.grid_columnconfigure(0, weight=1)

        current_port = get_env_int(self.spec["port_key"], int(self.spec["default_port"]))
        self._redirect_var = tk.StringVar(value=self._format_redirect_uri(current_port))

        self.uri_entry = ctk.CTkEntry(
            uri_row,
            textvariable=self._redirect_var,
            height=40,
            corner_radius=INPUT_RADIUS,
            state="readonly",
            fg_color=p.surface,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.uri_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.copy_btn = ctk.CTkButton(
            uri_row,
            text="Kopyala",
            width=96,
            height=40,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_redirect_uri,
        )
        self.copy_btn.grid(row=0, column=1)
        apply_hover_border(self.copy_btn, self.theme_manager)

        # CLIENT_ID
        ctk.CTkLabel(
            container,
            text=f"Client ID ({self.spec['id_key']})",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(2, 4))

        self.client_id_entry = ctk.CTkEntry(
            container,
            height=42,
            corner_radius=INPUT_RADIUS,
            placeholder_text="Uygulama Client ID değerini buraya yapıştırın",
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.client_id_entry.pack(fill="x", padx=22, pady=(0, 10))
        existing_id = get_env(self.spec["id_key"])
        if existing_id:
            self.client_id_entry.insert(0, existing_id)

        # CLIENT_SECRET + Port aynı hizada veya net etiketli
        form_grid = ctk.CTkFrame(container, fg_color="transparent")
        form_grid.pack(fill="x", padx=22, pady=(0, 8))
        form_grid.grid_columnconfigure(0, weight=1)

        secret_required = bool(self.spec.get("secret_required", False))
        secret_label = (
            f"Client Secret ({self.spec['secret_key']} — Zorunlu)"
            if secret_required
            else f"Client Secret ({self.spec['secret_key']} — İsteğe bağlı / Yenileme için önerilir)"
        )
        secret_placeholder = (
            "Google Cloud Console'daki Client Secret değerini yapıştırın"
            if secret_required
            else "Client Secret (varsa yapıştırın)"
        )

        ctk.CTkLabel(
            form_grid,
            text=secret_label,
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))

        self.client_secret_entry = ctk.CTkEntry(
            form_grid,
            height=42,
            corner_radius=INPUT_RADIUS,
            show="•",
            placeholder_text=secret_placeholder,
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.client_secret_entry.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        existing_secret = get_env(self.spec["secret_key"])
        if existing_secret:
            self.client_secret_entry.insert(0, existing_secret)

        self.toggle_secret_btn = ctk.CTkButton(
            form_grid,
            text="Göster",
            width=82,
            height=42,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
            command=self._toggle_secret,
        )
        self.toggle_secret_btn.grid(row=1, column=1)
        apply_hover_border(self.toggle_secret_btn, self.theme_manager)

        # Port + .env dosya yolu bilgisi
        port_row = ctk.CTkFrame(container, fg_color="transparent")
        port_row.pack(fill="x", padx=22, pady=(4, 6))
        port_row.grid_columnconfigure(1, weight=1)

        port_col = ctk.CTkFrame(port_row, fg_color="transparent")
        port_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            port_col,
            text=f"Port ({self.spec['port_key']})",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(anchor="w", pady=(0, 3))

        self.port_var = tk.StringVar(value=str(current_port))
        self.port_var.trace_add("write", self._on_port_changed)
        self.port_entry = ctk.CTkEntry(
            port_col,
            width=120,
            height=40,
            corner_radius=INPUT_RADIUS,
            textvariable=self.port_var,
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.port_entry.pack(anchor="w")

        ctk.CTkLabel(
            port_row,
            text=f"Hedef dosya:\n{ENV_PATH}",
            anchor="w",
            justify="left",
            wraplength=370,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        ).grid(row=0, column=1, sticky="sw", padx=(14, 0), pady=(0, 4))

        # Satır içi hata etiketi
        self.error_lbl = ctk.CTkLabel(
            container,
            text="",
            anchor="w",
            justify="left",
            wraplength=520,
            text_color=p.danger,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.error_lbl.pack(fill="x", padx=22, pady=(2, 4))

        # Alt buton çubuğu
        footer = ctk.CTkFrame(container, fg_color="transparent")
        footer.pack(fill="x", side="bottom", padx=22, pady=(6, 18))

        close_btn = ctk.CTkButton(
            footer,
            text="Kapat",
            width=110,
            height=42,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self.destroy,
        )
        close_btn.pack(side="left")
        apply_hover_border(close_btn, self.theme_manager)

        save_btn = ctk.CTkButton(
            footer,
            text="Kaydet ve Uygula",
            width=175,
            height=42,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._save,
        )
        save_btn.pack(side="right")
        apply_hover_border(save_btn, self.theme_manager)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.client_id_entry.bind("<Return>", lambda _e: self._save())
        self.client_secret_entry.bind("<Return>", lambda _e: self._save())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            self.grab_set()
            if self.client_id_entry.get().strip() and not self.client_secret_entry.get().strip():
                self.client_secret_entry.focus_set()
            else:
                self.client_id_entry.focus_set()
        except Exception:
            pass

    def _format_redirect_uri(self, port: int) -> str:
        host = self.spec["redirect_host"]
        return f"http://{host}:{port}/callback"

    def _on_port_changed(self, *_: Any) -> None:
        raw = self.port_var.get().strip()
        try:
            port = int(raw)
            if 1024 <= port <= 65535:
                self._redirect_var.set(self._format_redirect_uri(port))
        except ValueError:
            pass

    def _copy_redirect_uri(self) -> None:
        uri = self._redirect_var.get()
        try:
            self.clipboard_clear()
            self.clipboard_append(uri)
            self.copy_btn.configure(text="Kopyalandı ✓")
            self.after(1500, lambda: self.winfo_exists() and self.copy_btn.configure(text="Kopyala"))
        except Exception:
            pass

    def _toggle_secret(self) -> None:
        self._secret_visible = not self._secret_visible
        self.client_secret_entry.configure(show="" if self._secret_visible else "•")
        self.toggle_secret_btn.configure(text="Gizle" if self._secret_visible else "Göster")

    def _save(self) -> None:
        cid = self.client_id_entry.get().strip()
        csecret = self.client_secret_entry.get().strip()
        raw_port = self.port_var.get().strip()

        if not cid:
            self.error_lbl.configure(
                text=f"{self.spec['id_key']} boş bırakılamaz. Geliştirici konsolundan aldığınız Client ID'yi yapıştırın."
            )
            self.client_id_entry.focus_set()
            return

        if self.spec.get("secret_required") and not csecret:
            self.error_lbl.configure(
                text=f"{self.spec['secret_key']} boş bırakılamaz. Google Cloud Console'dan aldığınız Client Secret değerini yapıştırın."
            )
            self.client_secret_entry.focus_set()
            return

        try:
            port = int(raw_port)
            if not (1024 <= port <= 65535):
                raise ValueError
        except ValueError:
            self.error_lbl.configure(
                text="Port numarası 1024 ile 65535 arasında bir tam sayı olmalıdır."
            )
            self.port_entry.focus_set()
            return

        try:
            save_env_values(
                {
                    self.spec["id_key"]: cid,
                    self.spec["secret_key"]: csecret,
                    self.spec["port_key"]: str(port),
                }
            )
            load_env(override=True)
        except OSError as exc:
            self.error_lbl.configure(text=f".env dosyası yazılamadı: {exc}")
            return

        cb = self._on_saved
        self.destroy()
        if cb is not None:
            cb()


# ---------------------------------------------------------------------------
# ManualChannelDialog
# ---------------------------------------------------------------------------


class ManualChannelDialog(ctk.CTkToplevel):
    """Manuel kanal ekleme penceresi (Platform + Kanal adı veya URL)."""

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        platforms: Sequence[PlatformMeta],
        default_platform: str = "twitch",
        on_submit: Callable[[str, str], tuple[bool, str]] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._platforms = list(platforms)
        self._on_submit = on_submit

        self.title(t("dialog.add_channel.title"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 450, 364)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text=t("dialog.add_channel.heading"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(fill="x", padx=20, pady=(18, 12))

        ctk.CTkLabel(
            card,
            text=t("dialog.add_channel.platform"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=20, pady=(0, 4))

        self._name_to_id = {m.display_name: m.id for m in self._platforms}
        names = [m.display_name for m in self._platforms] or ["Twitch", "Kick"]
        initial_name = next(
            (m.display_name for m in self._platforms if m.id == default_platform),
            names[0],
        )
        self.plat_seg = ctk.CTkSegmentedButton(
            card,
            values=names,
            height=38,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface,
            selected_color=p.accent,
            selected_hover_color=p.accent_hover,
            unselected_color=p.surface,
            unselected_hover_color=p.card_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        self.plat_seg.pack(fill="x", padx=20, pady=(0, 12))
        self.plat_seg.set(initial_name)
        # CTkSegmentedButton uses text_color for selected; ensure unselected stays readable
        try:
            for btn in self.plat_seg._buttons_dict.values():
                if btn.cget("text") != initial_name:
                    btn.configure(text_color=p.text_primary)
                apply_hover_border(btn, self.theme_manager)
        except Exception:
            pass
        self.plat_seg.configure(command=self._refresh_seg_colors)

        ctk.CTkLabel(
            card,
            text=t("dialog.add_channel.name"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=20, pady=(0, 4))

        self.slug_entry = ctk.CTkEntry(
            card,
            height=42,
            corner_radius=INPUT_RADIUS,
            placeholder_text=t("dialog.add_channel.placeholder"),
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.slug_entry.pack(fill="x", padx=20, pady=(0, 6))

        self.error_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            text_color=p.danger,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.error_lbl.pack(fill="x", padx=20, pady=(0, 6))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", side="bottom", padx=20, pady=(4, 18))

        cancel_btn = ctk.CTkButton(
            btn_row,
            text=t("dialog.cancel"),
            width=105,
            height=40,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self.destroy,
        )
        cancel_btn.pack(side="left")
        apply_hover_border(cancel_btn, self.theme_manager)

        submit_btn = ctk.CTkButton(
            btn_row,
            text=t("dialog.add_channel.submit"),
            width=140,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._submit,
        )
        submit_btn.pack(side="right")
        apply_hover_border(submit_btn, self.theme_manager)

        self.slug_entry.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _refresh_seg_colors(self, selected: str) -> None:
        p = self.theme_manager.current
        try:
            for name, btn in self.plat_seg._buttons_dict.items():
                btn.configure(text_color=p.accent_fg if name == selected else p.text_primary)
        except Exception:
            pass

    def _focus_modal(self) -> None:
        try:
            self.grab_set()
            self.slug_entry.focus_set()
        except Exception:
            pass

    def _submit(self) -> None:
        raw = self.slug_entry.get().strip()
        if not raw:
            self.error_lbl.configure(text=t("error.channel_add_empty"))
            return
        selected_name = self.plat_seg.get()
        platform_id = self._name_to_id.get(selected_name, selected_name.lower())
        if self._on_submit is not None:
            ok, err = self._on_submit(platform_id, raw)
            if not ok:
                self.error_lbl.configure(text=err or t("error.channel_name_invalid"))
                return
        self.destroy()


# ---------------------------------------------------------------------------
# KickUsernameDialog
# ---------------------------------------------------------------------------


class KickUsernameDialog(ctk.CTkToplevel):
    """Kick OAuth yapılandırılmadığında kullanıcı adı ile bağlama veya OAuth kurulumuna geçiş penceresi."""

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        on_connect_username: Callable[[str], None],
        on_open_oauth_setup: Callable[[], None],
        show_oauth_setup: bool | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_connect = on_connect_username
        self._on_oauth_setup = on_open_oauth_setup
        self._show_oauth_setup = (
            (not is_public_release()) if show_oauth_setup is None else bool(show_oauth_setup)
        )

        self.title("Kick Hesabını Bağla")
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 490, 340)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=20, pady=(18, 6))
        ctk.CTkLabel(
            hdr,
            text="",
            image=get_platform_logo("kick", 28),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(
            hdr,
            text="Kick Hesabını Bağla",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(side="left")

        desc_text = (
            "Geliştirici API anahtarı olmadan doğrudan Kick kullanıcı adınızla bağlanabilir "
            "veya .env üzerinden Kick OAuth 2.1 anahtarlarınızı tanımlayabilirsiniz."
            if self._show_oauth_setup
            else "Doğrudan Kick kullanıcı adınızı veya kanal bağlantınızı girerek bağlanabilirsiniz."
        )
        ctk.CTkLabel(
            card,
            text=desc_text,
            anchor="w",
            justify="left",
            wraplength=415,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=20, pady=(0, 14))

        ctk.CTkLabel(
            card,
            text="Kick Kullanıcı Adı veya Kanal Bağlantısı",
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=20, pady=(0, 4))

        self.username_entry = ctk.CTkEntry(
            card,
            height=42,
            corner_radius=INPUT_RADIUS,
            placeholder_text="Örn: kullaniciadi veya https://kick.com/kullaniciadi",
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.username_entry.pack(fill="x", padx=20, pady=(0, 6))

        self.error_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            text_color=p.danger,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.error_lbl.pack(fill="x", padx=20, pady=(0, 6))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", side="bottom", padx=20, pady=(4, 18))

        if self._show_oauth_setup:
            oauth_btn = ctk.CTkButton(
                btn_row,
                text="OAuth (.env) Kur",
                height=40,
                width=145,
                corner_radius=BTN_RADIUS,
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                border_width=0,
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                command=self._open_oauth,
            )
            oauth_btn.pack(side="left")
            apply_hover_border(oauth_btn, self.theme_manager)

        connect_btn = ctk.CTkButton(
            btn_row,
            text="Kullanıcı Adı ile Bağla",
            height=40,
            width=175,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._submit,
        )
        connect_btn.pack(side="right")
        apply_hover_border(connect_btn, self.theme_manager)

        self.username_entry.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            self.grab_set()
            self.username_entry.focus_set()
        except Exception:
            pass

    def _open_oauth(self) -> None:
        cb = self._on_oauth_setup
        self.destroy()
        cb()

    def _submit(self) -> None:
        raw = self.username_entry.get().strip()
        if len(raw) < 2:
            self.error_lbl.configure(text="Lütfen geçerli bir Kick kullanıcı adı girin.")
            return
        cb = self._on_connect
        self.destroy()
        cb(raw)


# ---------------------------------------------------------------------------
# KickFollowImportDialog & Parser
# ---------------------------------------------------------------------------

_KICK_URL_SLUG_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?kick\.com/([A-Za-z0-9_-]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)

_SNIPPET_KEY_RE = re.compile(r"@@([a-z_.]+)@@")


def localize_snippet(snippet: str) -> str:
    """Konsol kodundaki @@anahtar@@ yerlerine seçili dildeki metni JS dizgesi olarak koyar."""
    return _SNIPPET_KEY_RE.sub(lambda m: json.dumps(t(m.group(1)), ensure_ascii=False), snippet)


_SCRIPT_MARKERS: tuple[str, ...] = (
    "document.cookie",
    "console.log",
    "console.error",
    "console.warn",
    "json.stringify",
    "navigator.clipboard",
    "session_token=",
    "auth-token=",
    "(async()",
    "(()=>{",
    "fetch(",
    "const ",
    "let ",
    "var ",
    "function(",
    "function ",
    "=>",
)


def looks_like_script_or_code(raw_text: str) -> bool:
    """Yapıştırılan metnin JSON/kanal listesi yerine JavaScript veya kod parçası olup olmadığını algılar."""
    text = (raw_text or "").strip()
    if not text:
        return False
    if text[0] in "{[":
        try:
            obj, _ = json.JSONDecoder().raw_decode(text)
            if isinstance(obj, (dict, list)):
                return False
        except json.JSONDecodeError:
            pass
    low = text.lower()
    if any(marker in low for marker in _SCRIPT_MARKERS):
        return True
    if ";" in text and any(ch in text for ch in ("(", "{", "=", "}")):
        return True
    return False


def parse_kick_follow_import(raw_text: str) -> tuple[list[dict[str, str]], str | None]:
    """Kick takip JSON çıktısını veya düz kanal listesini ayrıştırır; (kayıtlar, next_cursor) döner."""
    text = (raw_text or "").strip()
    if not text:
        return [], None

    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    next_cursor: str | None = None

    def _add(slug: str, display_name: str = "", avatar_url: str = "", *, min_len: int = 1) -> None:
        clean = slug.strip().lower()
        if not clean or clean in seen:
            return
        if not re.fullmatch(rf"[a-z0-9_-]{{{min_len},64}}", clean):
            return
        seen.add(clean)
        entries.append(
            {
                "slug": clean,
                "display_name": (display_name or slug).strip() or clean,
                "avatar_url": (avatar_url or "").strip(),
            }
        )

    def _walk_json(obj: Any) -> None:
        nonlocal next_cursor
        if isinstance(obj, dict):
            cur_val = obj.get("nextCursor") or obj.get("next_cursor") or obj.get("cursor")
            if isinstance(cur_val, (str, int)) and str(cur_val).strip():
                next_cursor = str(cur_val).strip()

            items = obj.get("channels") or obj.get("data")
            if isinstance(items, list):
                for item in items:
                    _walk_json(item)
                return

            slug = str(obj.get("channel_slug") or obj.get("slug") or "").strip()
            if slug:
                user_obj = obj.get("user") if isinstance(obj.get("user"), dict) else {}
                uname = str(
                    obj.get("user_username")
                    or user_obj.get("username")
                    or obj.get("username")
                    or obj.get("name")
                    or slug
                ).strip()
                pic = str(
                    obj.get("profile_picture")
                    or user_obj.get("profile_pic")
                    or user_obj.get("profile_picture")
                    or obj.get("profile_pic")
                    or ""
                ).strip()
                _add(slug, uname, pic)
        elif isinstance(obj, list):
            for item in obj:
                _walk_json(item)

    # 1. Birden fazla ardışık JSON bloğunu (sayfalanmış yapıştırmalar dahil) ayrıştırmayı dene
    decoder = json.JSONDecoder()
    idx = 0
    length = len(text)
    parsed_any_json = False
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        if text[idx] in "{[":
            try:
                obj, end_idx = decoder.raw_decode(text, idx)
                _walk_json(obj)
                parsed_any_json = True
                idx = end_idx
                continue
            except json.JSONDecodeError:
                break
        else:
            break

    if parsed_any_json:
        return entries, next_cursor if entries else None

    if looks_like_script_or_code(text):
        return [], None

    # 2. Düz metin kanal adları veya kick.com/<slug> bağlantıları
    for token in re.split(r"[\s,;]+", text):
        tok = token.strip().strip("\"'")
        if not tok:
            continue
        m = _KICK_URL_SLUG_RE.match(tok)
        slug = m.group(1) if m else tok.lstrip("@")
        _add(slug, slug, "", min_len=2)

    return entries, None


class KickFollowImportDialog(ctk.CTkToplevel):
    """Kick tarayıcı oturumundan güncel takip listesini içe aktarma penceresi."""

    FOLLOWED_URL = "https://kick.com/following"
    FOLLOWED_API_URL = "https://kick.com/api/v2/channels/followed"
    CONSOLE_EXPORT_SNIPPET = (
        "(async()=>{const m=document.cookie.match(/(?:^|;\\s*)session_token=([^;]+)/);"
        "const tok=m?decodeURIComponent(m[1]):'';"
        "const h={'Accept':'application/json'};"
        "if(tok)h['Authorization']='Bearer '+tok;"
        "let cur='',out=[],seen=new Set();"
        "for(let i=0;i<30;i++){"
        "const u='/api/v2/channels/followed'+(cur?'?cursor='+encodeURIComponent(cur):'');"
        "const r=await fetch(u,{headers:h,credentials:'include'});"
        "if(!r.ok){console.error('ZenLive: '+@@js.kick_not_signed_in@@.replace('{status}',r.status));return;}"
        "const d=await r.json();"
        "const list=Array.isArray(d)?d:(d.channels||d.data||[]);"
        "for(const c of list){"
        "const s=(c.channel_slug||c.slug||'').trim();"
        "if(s&&!seen.has(s)){seen.add(s);out.push({slug:s,user_username:(c.user_username||c.user?.username||c.username||s),profile_picture:(c.profile_picture||c.user?.profile_pic||'')});}"
        "}"
        "cur=d.nextCursor||d.next_cursor||'';"
        "if(!cur||list.length===0)break;"
        "}"
        "if(!out.length){console.warn('ZenLive: '+@@js.kick_none@@);return;}"
        "const payload=JSON.stringify({channels:out});"
        "try{if(typeof copy==='function'){copy(payload);}else{await navigator.clipboard.writeText(payload);}"
        "console.log('ZenLive: '+@@js.list_copied@@.replace('{count}',out.length));}"
        "catch(e){console.log(payload);console.warn('ZenLive: '+@@js.copy_failed@@);}"
        "})();"
    )

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        on_import: Callable[[list[dict[str, str]], bool], None],
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_import = on_import
        self._next_cursor: str | None = None

        self.title(t("import.title", platform="Kick"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 590, 600)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text=t("import.heading", platform="Kick"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(fill="x", padx=22, pady=(18, 4))

        ctk.CTkLabel(
            card,
            text=t("import.kick_intro"),
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=22, pady=(0, 12))

        step1_row = ctk.CTkFrame(card, fg_color="transparent")
        step1_row.pack(fill="x", padx=22, pady=(0, 12))

        step1_btn = ctk.CTkButton(
            step1_row,
            text=t("import.open_kick"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: webbrowser.open(self.FOLLOWED_URL),
        )
        step1_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        apply_hover_border(step1_btn, self.theme_manager)

        copy_code_btn = ctk.CTkButton(
            step1_row,
            text=t("import.copy_code"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_console_snippet,
        )
        copy_code_btn.pack(side="left", fill="x", expand=True)
        apply_hover_border(copy_code_btn, self.theme_manager)

        self.next_page_btn = ctk.CTkButton(
            step1_row,
            text=t("import.next_page"),
            height=40,
            width=145,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._open_next_page,
        )
        apply_hover_border(self.next_page_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("import.paste_label", example="cavs"),
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(0, 6))

        self.textbox = ctk.CTkTextbox(
            card,
            height=210,
            corner_radius=10,
            border_width=1,
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.textbox.pack(fill="both", expand=True, padx=22, pady=(0, 10))
        self.textbox.bind("<KeyRelease>", self._on_text_changed, add="+")

        self.replace_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text=t("import.replace", platform="Kick"),
            variable=self.replace_var,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            checkmark_color=p.accent_fg,
            border_color=p.border,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(anchor="w", padx=22, pady=(0, 8))

        self.status_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.status_lbl.pack(fill="x", padx=22, pady=(0, 8))

        footer = ctk.CTkFrame(card, fg_color="transparent")
        footer.pack(fill="x", padx=22, pady=(0, 18))

        close_btn = ctk.CTkButton(
            footer,
            text=t("common.close"),
            width=105,
            height=40,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        close_btn.pack(side="left")
        apply_hover_border(close_btn, self.theme_manager)

        import_btn = ctk.CTkButton(
            footer,
            text=t("import.submit"),
            width=210,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._submit,
        )
        import_btn.pack(side="right")
        apply_hover_border(import_btn, self.theme_manager)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.textbox.focus_set()
        except Exception:
            pass

    def _copy_console_snippet(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(localize_snippet(self.CONSOLE_EXPORT_SNIPPET))
            self.update()
        except Exception:
            pass
        self.status_lbl.configure(
            text=t("import.code_copied", site="kick.com/following"),
            text_color=self.theme_manager.current.accent,
        )

    def _open_next_page(self) -> None:
        if self._next_cursor:
            webbrowser.open(f"{self.FOLLOWED_API_URL}?cursor={self._next_cursor}")

    def _on_text_changed(self, _event: Any = None) -> None:
        raw = self.textbox.get("1.0", "end")
        entries, cursor = parse_kick_follow_import(raw)
        self._next_cursor = cursor
        p = self.theme_manager.current
        if entries:
            msg = t("import.detected", count=len(entries), platform="Kick")
            if cursor:
                msg += t("import.more_pages")
                self.next_page_btn.pack(side="left", padx=(8, 0))
            else:
                self.next_page_btn.pack_forget()
            self.status_lbl.configure(text=msg, text_color=p.success)
        else:
            self.next_page_btn.pack_forget()
            if looks_like_script_or_code(raw):
                self.status_lbl.configure(
                    text=t("import.is_code_kick"),
                    text_color=p.danger,
                )
            elif "unauthenticated" in raw.lower():
                self.status_lbl.configure(
                    text=t("import.unauthenticated"),
                    text_color=p.warning,
                )
            else:
                self.status_lbl.configure(text="", text_color=p.text_muted)

    def _submit(self) -> None:
        raw = self.textbox.get("1.0", "end")
        entries, _ = parse_kick_follow_import(raw)
        if not entries:
            if looks_like_script_or_code(raw):
                err_msg = t("import.code_rejected_kick")
            elif "unauthenticated" in raw.lower():
                err_msg = t("import.output_unauthenticated")
            else:
                err_msg = t("import.none_found", example="cavs")
            self.status_lbl.configure(
                text=err_msg,
                text_color=self.theme_manager.current.danger,
            )
            self.textbox.focus_set()
            return
        replace_existing = bool(self.replace_var.get())
        self.destroy()
        self._on_import(entries, replace_existing)


# ---------------------------------------------------------------------------
# KickSessionDialog
# ---------------------------------------------------------------------------


class KickSessionDialog(ctk.CTkToplevel):
    """Kick web session_token jetonunu bir kez doğrulayıp şifreli saklayan pencere."""

    KICK_URL = "https://kick.com"
    TOKEN_SNIPPET = (
        "(()=>{const m=document.cookie.match(/(?:^|;\\s*)session_token=([^;]+)/);"
        "const t=m?decodeURIComponent(m[1]):'';"
        "if(!t){console.error('ZenLive: '+@@js.kick_token_missing@@);return;}"
        "if(typeof copy==='function'){copy(t);}else if(navigator.clipboard){navigator.clipboard.writeText(t);}"
        "console.log('ZenLive: '+@@js.token_copied@@.replace('{start}',t.slice(0,8)));})();"
    )

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        on_validate: Callable[[str], tuple[bool, int, str]],
        on_save: Callable[[str], None],
        has_existing: bool = False,
        on_clear: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_validate = on_validate
        self._on_save = on_save
        self._on_clear = on_clear
        self._has_existing = bool(has_existing)
        self._validating = False
        self._token_visible = False

        self.title(t("session.title", platform="Kick"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 560, 455)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=22, pady=(18, 6))
        ctk.CTkLabel(
            hdr,
            text="",
            image=get_platform_logo("kick", 26),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(
            hdr,
            text=t("session.title", platform="Kick"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(side="left")

        guide_btn = ctk.CTkButton(
            hdr,
            text=t("guide.btn"),
            width=60,
            height=28,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: ConnectGuideDialog(self, self.theme_manager, "kick"),
        )
        guide_btn.pack(side="right")
        apply_hover_border(guide_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("session.intro", platform="Kick", token="session_token"),
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=22, pady=(0, 14))

        step_row = ctk.CTkFrame(card, fg_color="transparent")
        step_row.pack(fill="x", padx=22, pady=(0, 14))

        open_btn = ctk.CTkButton(
            step_row,
            text=t("session.open_site", site="kick.com"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: webbrowser.open(self.KICK_URL),
        )
        open_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        apply_hover_border(open_btn, self.theme_manager)

        copy_btn = ctk.CTkButton(
            step_row,
            text=t("session.copy_code"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_token_snippet,
        )
        copy_btn.pack(side="left", fill="x", expand=True)
        apply_hover_border(copy_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("session.token_label", token="session_token"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(0, 4))

        entry_row = ctk.CTkFrame(card, fg_color="transparent")
        entry_row.pack(fill="x", padx=22, pady=(0, 8))
        entry_row.grid_columnconfigure(0, weight=1)

        self.token_entry = ctk.CTkEntry(
            entry_row,
            height=42,
            corner_radius=INPUT_RADIUS,
            show="•",
            placeholder_text=t("session.placeholder", token="session_token"),
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.token_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.toggle_btn = ctk.CTkButton(
            entry_row,
            text=t("common.show"),
            width=78,
            height=42,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._toggle_visibility,
        )
        self.toggle_btn.grid(row=0, column=1)
        apply_hover_border(self.toggle_btn, self.theme_manager)

        initial_hint = (
            t("session.existing")
            if self._has_existing
            else t("session.steps_hint")
        )
        self.status_lbl = ctk.CTkLabel(
            card,
            text=initial_hint,
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.status_lbl.pack(fill="x", padx=22, pady=(2, 10))

        footer = ctk.CTkFrame(card, fg_color="transparent")
        footer.pack(fill="x", side="bottom", padx=22, pady=(4, 18))

        self.close_btn = ctk.CTkButton(
            footer,
            text=t("common.close"),
            width=92,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        self.close_btn.pack(side="left")
        apply_hover_border(self.close_btn, self.theme_manager)

        self.clear_btn: ctk.CTkButton | None = None
        if self._has_existing:
            self.clear_btn = ctk.CTkButton(
                footer,
                text=t("session.remove"),
                width=132,
                height=40,
                corner_radius=BTN_RADIUS,
                border_width=0,
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.danger,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                command=self._clear_session,
            )
            self.clear_btn.pack(side="left", padx=(8, 0))
            apply_hover_border(self.clear_btn, self.theme_manager, border_token="danger")

        self.save_btn = ctk.CTkButton(
            footer,
            text=t("session.submit"),
            width=176,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._submit,
        )
        self.save_btn.pack(side="right")
        apply_hover_border(self.save_btn, self.theme_manager)

        self.token_entry.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.token_entry.focus_set()
        except Exception:
            pass

    def _toggle_visibility(self) -> None:
        self._token_visible = not self._token_visible
        self.token_entry.configure(show="" if self._token_visible else "•")
        self.toggle_btn.configure(text=t("common.hide") if self._token_visible else t("common.show"))

    def _copy_token_snippet(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(localize_snippet(self.TOKEN_SNIPPET))
            self.update()
        except Exception:
            pass
        self.status_lbl.configure(
            text=t("session.code_copied", site="kick.com"),
            text_color=self.theme_manager.current.accent,
        )

    def _clear_session(self) -> None:
        if self._validating:
            return
        cb = self._on_clear
        self.destroy()
        if cb is not None:
            cb()

    def _set_busy(self, busy: bool) -> None:
        self._validating = busy
        state = "disabled" if busy else "normal"
        self.save_btn.configure(
            state=state,
            text=t("session.verifying") if busy else t("session.submit"),
        )
        self.token_entry.configure(state=state)
        if self.clear_btn is not None:
            self.clear_btn.configure(state=state)

    def _submit(self) -> None:
        if self._validating:
            return
        raw = self.token_entry.get().strip().strip('"').strip("'")
        if raw.startswith("session_token="):
            raw = raw[len("session_token="):].strip().strip('"').strip("'")

        p = self.theme_manager.current
        if not raw:
            self.status_lbl.configure(
                text=t("session.token_empty", site="kick.com", token="session_token"),
                text_color=p.danger,
            )
            self.token_entry.focus_set()
            return

        self._set_busy(True)
        self.status_lbl.configure(
            text=t("session.verifying_platform", platform="Kick"),
            text_color=p.text_secondary,
        )

        def _worker() -> None:
            ok = False
            count = 0
            err = ""
            try:
                res = self._on_validate(raw)
                if isinstance(res, tuple) and len(res) >= 3:
                    ok, count, err = bool(res[0]), int(res[1] or 0), str(res[2] or "")
                elif isinstance(res, tuple) and len(res) == 2:
                    ok, err = bool(res[0]), str(res[1] or "")
                else:
                    ok = bool(res)
            except Exception as exc:
                ok = False
                err = str(exc)

            def _done() -> None:
                if not self.winfo_exists():
                    return
                if ok:
                    cb = self._on_save
                    self.destroy()
                    cb(raw)
                    return
                self._set_busy(False)
                detail = f": {err}" if err else ""
                self.status_lbl.configure(
                    text=t("session.verify_failed_kick", detail=detail),
                    text_color=self.theme_manager.current.danger,
                )
                self.token_entry.focus_set()

            try:
                self.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="ZenKickSessionValidate").start()


# ---------------------------------------------------------------------------
# TwitchFollowImportDialog, Parser & TwitchSessionDialog
# ---------------------------------------------------------------------------

_TWITCH_URL_SLUG_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?twitch\.tv/([A-Za-z0-9_]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)


def parse_twitch_follow_import(raw_text: str) -> list[dict[str, str]]:
    """Twitch takip JSON çıktısını veya düz kanal listesini ayrıştırır."""
    text = (raw_text or "").strip()
    if not text:
        return []

    entries: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(slug: str, display_name: str = "", avatar_url: str = "", *, min_len: int = 1) -> None:
        clean = slug.strip().lower()
        if not clean or clean in seen:
            return
        if not re.fullmatch(rf"[a-z0-9_]{{{min_len},64}}", clean):
            return
        seen.add(clean)
        entries.append(
            {
                "slug": clean,
                "display_name": (display_name or slug).strip() or clean,
                "avatar_url": (avatar_url or "").strip(),
            }
        )

    def _walk_json(obj: Any) -> None:
        if isinstance(obj, dict):
            if isinstance(obj.get("node"), dict):
                _walk_json(obj["node"])
                return
            for container_key in ("channels", "data", "edges", "follows", "currentUser"):
                nested = obj.get(container_key)
                if isinstance(nested, (list, dict)):
                    _walk_json(nested)
                    if container_key in ("channels", "data", "edges", "currentUser"):
                        return

            slug = str(
                obj.get("channel_slug")
                or obj.get("slug")
                or obj.get("broadcaster_login")
                or obj.get("login")
                or ""
            ).strip()
            if slug:
                uname = str(
                    obj.get("display_name")
                    or obj.get("displayName")
                    or obj.get("broadcaster_name")
                    or obj.get("username")
                    or slug
                ).strip()
                pic = str(
                    obj.get("avatar_url")
                    or obj.get("profileImageURL")
                    or obj.get("profile_image_url")
                    or ""
                ).strip()
                _add(slug, uname, pic)
        elif isinstance(obj, list):
            for item in obj:
                _walk_json(item)

    decoder = json.JSONDecoder()
    idx = 0
    length = len(text)
    parsed_any_json = False
    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        if text[idx] in "{[":
            try:
                obj, end_idx = decoder.raw_decode(text, idx)
                _walk_json(obj)
                parsed_any_json = True
                idx = end_idx
                continue
            except json.JSONDecodeError:
                break
        else:
            break

    if parsed_any_json:
        return entries

    if looks_like_script_or_code(text):
        return []

    for token in re.split(r"[\s,;]+", text):
        tok = token.strip().strip("\"'")
        if not tok:
            continue
        m = _TWITCH_URL_SLUG_RE.match(tok)
        slug = m.group(1) if m else tok.lstrip("@")
        _add(slug, slug, "", min_len=2)

    return entries


class TwitchFollowImportDialog(ctk.CTkToplevel):
    """Twitch tarayıcı oturumundan güncel takip listesini içe aktarma penceresi."""

    FOLLOWED_URL = "https://www.twitch.tv/directory/following/channels"
    CONSOLE_EXPORT_SNIPPET = (
        "(async()=>{"
        "if(!location.pathname.includes('/directory/following')){"
        "console.error('ZenLive: '+@@js.twitch_open_page@@);return;}"
        "const res=new Set(['directory','videos','settings','subscriptions','inventory','drops','wallet','downloads',"
        "'turbo','jobs','p','u','popout','moderator','search','login','signup','following','friends','messages',"
        "'payments','store','prime','bits','clip','clips','schedule','about','activate','user','team','collections']);"
        "const root=document.querySelector('main')||document.body;"
        "const sc=[document.querySelector('[data-a-target=\"root-scroller\"]'),"
        "document.querySelector('.simplebar-scroll-content'),"
        "document.querySelector('main [style*=\"overflow\"]'),document.scrollingElement,document.documentElement]"
        ".find(el=>el&&el.scrollHeight>el.clientHeight+40)||document.scrollingElement;"
        "const seen=new Map();"
        "const grab=()=>{for(const a of root.querySelectorAll('a[href^=\"/\"]')){"
        "const href=a.getAttribute('href')||'';const m=/^\\/([a-zA-Z0-9_]{2,32})\\/?$/.exec(href);"
        "if(!m)continue;const s=m[1].toLowerCase();if(res.has(s)||seen.has(s))continue;"
        "const card=a.closest('[data-a-target*=\"card\"],[class*=\"card\"],article')||a.parentElement;"
        "let dn=s;if(card){const tEl=card.querySelector('h1,h2,h3,h4,strong,[title]');"
        "const cand=(tEl&&(tEl.getAttribute('title')||tEl.textContent)||a.textContent||'').trim();"
        "if(cand&&cand.length<=40&&!/\\s{2,}/.test(cand)&&!/takip|follow|canl|live|izle|view/i.test(cand))dn=cand;}"
        "const img=card?card.querySelector('img[src*=\"jtvnw.net\"]'):null;"
        "seen.set(s,{login:s,displayName:dn,profileImageURL:(img?img.src:'')});}};"
        "grab();let idle=0;"
        "for(let i=0;i<40&&idle<3;i++){"
        "const before=seen.size;"
        "sc.scrollBy?sc.scrollBy(0,Math.max(500,window.innerHeight)):(sc.scrollTop+=600);"
        "await new Promise(r=>setTimeout(r,350));grab();"
        "idle=(seen.size===before)?idle+1:0;}"
        "const out=[...seen.values()];"
        "if(!out.length){console.warn('ZenLive: '+@@js.twitch_none@@);return;}"
        "const payload=JSON.stringify({channels:out});"
        "try{if(typeof copy==='function'){copy(payload);}else{await navigator.clipboard.writeText(payload);}"
        "console.log('ZenLive: '+@@js.list_copied@@.replace('{count}',out.length));}"
        "catch(e){console.log(payload);console.warn('ZenLive: '+@@js.copy_failed@@);}"
        "})();"
    )

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        on_import: Callable[[list[dict[str, str]], bool], None],
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_import = on_import

        self.title(t("import.title", platform="Twitch"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 590, 590)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text=t("import.heading", platform="Twitch"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(fill="x", padx=22, pady=(18, 4))

        ctk.CTkLabel(
            card,
            text=t("import.twitch_intro"),
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=22, pady=(0, 12))

        step1_row = ctk.CTkFrame(card, fg_color="transparent")
        step1_row.pack(fill="x", padx=22, pady=(0, 12))

        step1_btn = ctk.CTkButton(
            step1_row,
            text=t("import.open_twitch"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: webbrowser.open(self.FOLLOWED_URL),
        )
        step1_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        apply_hover_border(step1_btn, self.theme_manager)

        copy_code_btn = ctk.CTkButton(
            step1_row,
            text=t("import.copy_code"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_console_snippet,
        )
        copy_code_btn.pack(side="left", fill="x", expand=True)
        apply_hover_border(copy_code_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("import.paste_label", example="elraenn"),
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(0, 6))

        self.textbox = ctk.CTkTextbox(
            card,
            height=210,
            corner_radius=10,
            border_width=1,
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family="Consolas", size=12),
        )
        self.textbox.pack(fill="both", expand=True, padx=22, pady=(0, 10))
        self.textbox.bind("<KeyRelease>", self._on_text_changed, add="+")

        self.replace_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card,
            text=t("import.replace", platform="Twitch"),
            variable=self.replace_var,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            checkmark_color=p.accent_fg,
            border_color=p.border,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(anchor="w", padx=22, pady=(0, 8))

        self.status_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            justify="left",
            wraplength=510,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.status_lbl.pack(fill="x", padx=22, pady=(0, 8))

        footer = ctk.CTkFrame(card, fg_color="transparent")
        footer.pack(fill="x", padx=22, pady=(0, 18))

        close_btn = ctk.CTkButton(
            footer,
            text=t("common.close"),
            width=105,
            height=40,
            corner_radius=BTN_RADIUS,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            border_width=0,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        close_btn.pack(side="left")
        apply_hover_border(close_btn, self.theme_manager)

        import_btn = ctk.CTkButton(
            footer,
            text=t("import.submit"),
            width=210,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._submit,
        )
        import_btn.pack(side="right")
        apply_hover_border(import_btn, self.theme_manager)

        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.textbox.focus_set()
        except Exception:
            pass

    def _copy_console_snippet(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(localize_snippet(self.CONSOLE_EXPORT_SNIPPET))
            self.update()
        except Exception:
            pass
        self.status_lbl.configure(
            text=t("import.code_copied", site="twitch.tv"),
            text_color=self.theme_manager.current.accent,
        )

    def _on_text_changed(self, _event: Any = None) -> None:
        raw = self.textbox.get("1.0", "end")
        entries = parse_twitch_follow_import(raw)
        p = self.theme_manager.current
        if entries:
            self.status_lbl.configure(
                text=t("import.detected", count=len(entries), platform="Twitch"),
                text_color=p.success,
            )
        elif looks_like_script_or_code(raw):
            self.status_lbl.configure(
                text=t("import.is_code_twitch"),
                text_color=p.danger,
            )
        else:
            self.status_lbl.configure(text="", text_color=p.text_muted)

    def _submit(self) -> None:
        raw = self.textbox.get("1.0", "end")
        entries = parse_twitch_follow_import(raw)
        if not entries:
            if looks_like_script_or_code(raw):
                err_msg = t("import.code_rejected_twitch")
            else:
                err_msg = t("import.none_found", example="elraenn")
            self.status_lbl.configure(
                text=err_msg,
                text_color=self.theme_manager.current.danger,
            )
            self.textbox.focus_set()
            return
        replace_existing = bool(self.replace_var.get())
        self.destroy()
        self._on_import(entries, replace_existing)


class TwitchSessionDialog(ctk.CTkToplevel):
    """Twitch web auth-token jetonunu bir kez doğrulayıp şifreli saklayan pencere."""

    TWITCH_URL = "https://www.twitch.tv"
    TOKEN_SNIPPET = (
        "(()=>{const m=document.cookie.match(/(?:^|;\\s*)auth-token=([^;]+)/);"
        "const t=m?decodeURIComponent(m[1]):'';"
        "if(!t){console.error('ZenLive: '+@@js.twitch_token_missing@@);return;}"
        "if(typeof copy==='function'){copy(t);}else if(navigator.clipboard){navigator.clipboard.writeText(t);}"
        "console.log('ZenLive: '+@@js.token_copied@@.replace('{start}',t.slice(0,8)));})();"
    )

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        on_validate: Callable[[str], tuple[bool, int, str]],
        on_save: Callable[[str], None],
        has_existing: bool = False,
        on_clear: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_validate = on_validate
        self._on_save = on_save
        self._on_clear = on_clear
        self._has_existing = bool(has_existing)
        self._validating = False
        self._token_visible = False

        self.title(t("session.title", platform="Twitch"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 560, 455)

        p = self.theme_manager.current
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            fg_color=p.card,
            border_color=p.border,
            border_width=1,
            corner_radius=14,
        )
        card.pack(fill="both", expand=True, padx=16, pady=16)

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=22, pady=(18, 6))
        ctk.CTkLabel(
            hdr,
            text="",
            image=get_platform_logo("twitch", 26),
        ).pack(side="left", padx=(0, 10))
        ctk.CTkLabel(
            hdr,
            text=t("session.title", platform="Twitch"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(side="left")

        guide_btn = ctk.CTkButton(
            hdr,
            text=t("guide.btn"),
            width=60,
            height=28,
            corner_radius=8,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=lambda: ConnectGuideDialog(self, self.theme_manager, "twitch"),
        )
        guide_btn.pack(side="right")
        apply_hover_border(guide_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("session.intro", platform="Twitch", token="auth-token"),
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=22, pady=(0, 14))

        step_row = ctk.CTkFrame(card, fg_color="transparent")
        step_row.pack(fill="x", padx=22, pady=(0, 14))

        open_btn = ctk.CTkButton(
            step_row,
            text=t("session.open_site", site="twitch.tv"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: webbrowser.open(self.TWITCH_URL),
        )
        open_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        apply_hover_border(open_btn, self.theme_manager)

        copy_btn = ctk.CTkButton(
            step_row,
            text=t("session.copy_code"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_token_snippet,
        )
        copy_btn.pack(side="left", fill="x", expand=True)
        apply_hover_border(copy_btn, self.theme_manager)

        ctk.CTkLabel(
            card,
            text=t("session.token_label", token="auth-token"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        ).pack(fill="x", padx=22, pady=(0, 4))

        entry_row = ctk.CTkFrame(card, fg_color="transparent")
        entry_row.pack(fill="x", padx=22, pady=(0, 8))
        entry_row.grid_columnconfigure(0, weight=1)

        self.token_entry = ctk.CTkEntry(
            entry_row,
            height=42,
            corner_radius=INPUT_RADIUS,
            show="•",
            placeholder_text=t("session.placeholder", token="auth-token"),
            fg_color=p.input_bg,
            border_color=p.border,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.token_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.toggle_btn = ctk.CTkButton(
            entry_row,
            text=t("common.show"),
            width=78,
            height=42,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._toggle_visibility,
        )
        self.toggle_btn.grid(row=0, column=1)
        apply_hover_border(self.toggle_btn, self.theme_manager)

        initial_hint = (
            t("session.existing")
            if self._has_existing
            else t("session.steps_hint")
        )
        self.status_lbl = ctk.CTkLabel(
            card,
            text=initial_hint,
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self.status_lbl.pack(fill="x", padx=22, pady=(2, 10))

        footer = ctk.CTkFrame(card, fg_color="transparent")
        footer.pack(fill="x", side="bottom", padx=22, pady=(4, 18))

        self.close_btn = ctk.CTkButton(
            footer,
            text=t("common.close"),
            width=92,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        self.close_btn.pack(side="left")
        apply_hover_border(self.close_btn, self.theme_manager)

        self.clear_btn: ctk.CTkButton | None = None
        if self._has_existing:
            self.clear_btn = ctk.CTkButton(
                footer,
                text=t("session.remove"),
                width=132,
                height=40,
                corner_radius=BTN_RADIUS,
                border_width=0,
                fg_color=p.surface_alt,
                hover_color=p.card_hover,
                text_color=p.danger,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
                command=self._clear_session,
            )
            self.clear_btn.pack(side="left", padx=(8, 0))
            apply_hover_border(self.clear_btn, self.theme_manager, border_token="danger")

        self.save_btn = ctk.CTkButton(
            footer,
            text=t("session.submit"),
            width=176,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=self._submit,
        )
        self.save_btn.pack(side="right")
        apply_hover_border(self.save_btn, self.theme_manager)

        self.token_entry.bind("<Return>", lambda _e: self._submit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(30, self._focus_modal)

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.token_entry.focus_set()
        except Exception:
            pass

    def _toggle_visibility(self) -> None:
        self._token_visible = not self._token_visible
        self.token_entry.configure(show="" if self._token_visible else "•")
        self.toggle_btn.configure(text=t("common.hide") if self._token_visible else t("common.show"))

    def _copy_token_snippet(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(localize_snippet(self.TOKEN_SNIPPET))
            self.update()
        except Exception:
            pass
        self.status_lbl.configure(
            text=t("session.code_copied", site="twitch.tv"),
            text_color=self.theme_manager.current.accent,
        )

    def _clear_session(self) -> None:
        if self._validating:
            return
        cb = self._on_clear
        self.destroy()
        if cb is not None:
            cb()

    def _set_busy(self, busy: bool) -> None:
        self._validating = busy
        state = "disabled" if busy else "normal"
        self.save_btn.configure(
            state=state,
            text=t("session.verifying") if busy else t("session.submit"),
        )
        self.token_entry.configure(state=state)
        if self.clear_btn is not None:
            self.clear_btn.configure(state=state)

    def _submit(self) -> None:
        if self._validating:
            return
        raw = self.token_entry.get().strip().strip('"').strip("'")
        low = raw.lower()
        for prefix in ("auth-token=", "oauth:", "oauth ", "bearer "):
            if low.startswith(prefix):
                raw = raw[len(prefix):].strip().strip('"').strip("'")
                low = raw.lower()

        p = self.theme_manager.current
        if not raw:
            self.status_lbl.configure(
                text=t("session.token_empty", site="twitch.tv", token="auth-token"),
                text_color=p.danger,
            )
            self.token_entry.focus_set()
            return
        if looks_like_script_or_code(raw):
            self.status_lbl.configure(
                text=(
                    t("session.token_is_code", token="auth-token")
                ),
                text_color=p.danger,
            )
            self.token_entry.focus_set()
            return

        self._set_busy(True)
        self.status_lbl.configure(
            text=t("session.verifying_platform", platform="Twitch"),
            text_color=p.text_secondary,
        )

        def _worker() -> None:
            ok = False
            err = ""
            try:
                res = self._on_validate(raw)
                if isinstance(res, tuple) and len(res) >= 3:
                    ok, err = bool(res[0]), res[2] or ""
                elif isinstance(res, tuple) and len(res) == 2:
                    ok, err = bool(res[0]), str(res[1] or "")
                else:
                    ok = bool(res)
            except Exception as exc:
                ok = False
                err = str(exc)

            def _done() -> None:
                if not self.winfo_exists():
                    return
                if ok:
                    cb = self._on_save
                    self.destroy()
                    cb(raw)
                    return
                self._set_busy(False)
                # Yeniden giriş önerisi yalnızca jeton gerçekten reddedildiyse işe yarar
                if err and not isinstance(err, TokenRejectedText):
                    err_text = err
                else:
                    err_text = t("session.rejected_twitch")
                self.status_lbl.configure(
                    text=err_text,
                    text_color=self.theme_manager.current.danger,
                )
                self.token_entry.focus_set()

            try:
                self.after(0, _done)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="ZenTwitchSessionValidate").start()


class ConnectGuideDialog(ctk.CTkToplevel):
    """Kick veya Twitch hesabını bağlamayı adım adım anlatan pencere."""

    PLATFORMS: dict[str, tuple[str, str, str]] = {
        "kick": ("Kick", "kick.com", "session_token"),
        "twitch": ("Twitch", "twitch.tv", "auth-token"),
    }
    _WIDTH = 580
    _WRAP = 440

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        platform: str = "kick",
        on_connect: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._on_connect = on_connect
        self.platform = platform if platform in self.PLATFORMS else "kick"

        self.withdraw()
        self.title(t("guide.title"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        p = theme_manager.current
        self.configure(fg_color=p.bg)
        theme_manager.apply_win11_titlebar(self)

        self._card = ctk.CTkFrame(self, fg_color=p.card, border_color=p.border, border_width=1, corner_radius=14)
        self._card.pack(fill="both", expand=True, padx=16, pady=16)
        ctk.CTkLabel(
            self._card,
            text=t("guide.title"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(fill="x", padx=22, pady=(18, 10))

        self.tabs = ctk.CTkSegmentedButton(
            self._card,
            values=[name for name, _site, _cookie in self.PLATFORMS.values()],
            height=34,
            corner_radius=INPUT_RADIUS,
            fg_color=p.surface_alt,
            unselected_color=p.surface_alt,
            unselected_hover_color=p.card_hover,
            selected_color=p.accent,
            selected_hover_color=p.accent_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda name: self.show_platform(name.lower()),
        )
        self.tabs.pack(fill="x", padx=22, pady=(0, 12))

        self.body = ctk.CTkFrame(self._card, fg_color="transparent")
        self.body.pack(fill="x", padx=22)

        footer = ctk.CTkFrame(self._card, fg_color="transparent")
        footer.pack(fill="x", side="bottom", padx=22, pady=(12, 18))
        close_btn = ctk.CTkButton(
            footer,
            text=t("common.close"),
            width=92,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        close_btn.pack(side="left")
        apply_hover_border(close_btn, theme_manager)
        self.connect_btn: ctk.CTkButton | None = None
        if on_connect is not None:
            self.connect_btn = ctk.CTkButton(
                footer,
                text="",
                width=176,
                height=40,
                corner_radius=BTN_RADIUS,
                border_width=0,
                fg_color=p.accent,
                hover_color=p.accent_hover,
                text_color=p.accent_fg,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
                command=self._connect,
            )
            self.connect_btn.pack(side="right")
            apply_hover_border(self.connect_btn, theme_manager)

        self.show_platform(self.platform)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.deiconify()
        self.after(30, self._focus_modal)

    def show_platform(self, platform: str) -> None:
        self.platform = platform
        name, site, cookie = self.PLATFORMS[platform]
        p = self.theme_manager.current
        self.tabs.set(name)
        for value, button in self.tabs._buttons_dict.items():
            button.configure(text_color=p.accent_fg if value == name else p.text_secondary)
        if self.connect_btn is not None:
            self.connect_btn.configure(text=t("guide.start", platform=name))
        for child in self.body.winfo_children():
            child.destroy()

        def _text(master: Any, key: str, color: str, *, wrap: int = self._WRAP, bold: bool = False) -> ctk.CTkLabel:
            return ctk.CTkLabel(
                master,
                text=t(key, platform=name, site=site, cookie=cookie),
                anchor="w",
                justify="left",
                wraplength=wrap,
                text_color=color,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold" if bold else "normal"),
            )

        _text(self.body, "guide.intro", p.text_secondary, wrap=self._WRAP + 40).pack(fill="x", pady=(0, 12))
        for number in range(1, 6):
            row = ctk.CTkFrame(self.body, fg_color="transparent")
            row.pack(fill="x", pady=(0, 8))
            ctk.CTkLabel(
                row,
                text=str(number),
                width=26,
                height=26,
                corner_radius=13,
                fg_color=p.surface_alt,
                text_color=p.text_primary,
                font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            ).pack(side="left", anchor="n", padx=(0, 12))
            _text(row, f"guide.step{number}", p.text_primary).pack(side="left", fill="x", expand=True)

        trouble = ctk.CTkFrame(self.body, fg_color=p.surface, corner_radius=10)
        trouble.pack(fill="x", pady=(4, 10))
        _text(trouble, "guide.trouble_title", p.text_primary, bold=True).pack(fill="x", padx=14, pady=(10, 4))
        _text(trouble, "guide.trouble1", p.text_secondary, wrap=self._WRAP + 10).pack(fill="x", padx=14, pady=(0, 6))
        _text(trouble, "guide.trouble2", p.text_secondary, wrap=self._WRAP + 10).pack(fill="x", padx=14, pady=(0, 10))
        _text(self.body, "guide.warning", p.warning, wrap=self._WRAP + 40).pack(fill="x")

        self.update_idletasks()
        height = int(round(self._card.winfo_reqheight() / get_window_scaling_factor(self))) + 32
        center_toplevel(self, self.master, self._WIDTH, height)

    def _connect(self) -> None:
        callback, platform = self._on_connect, self.platform
        self.destroy()
        if callback is not None:
            callback(platform)

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.focus_set()
        except tk.TclError:
            pass

    def destroy(self) -> None:
        parent = self.master
        super().destroy()
        # Rehber bir bağlama penceresinden açıldıysa klavye ve fare yeniden o pencereye döner
        if isinstance(parent, ctk.CTkToplevel) and parent.winfo_exists():
            parent.grab_set()
            parent.focus_set()


# ---------------------------------------------------------------------------
# DependencyDiagnosticDialog
# ---------------------------------------------------------------------------


class DependencyDiagnosticDialog(ctk.CTkToplevel):
    """Eksik streamlink veya libmpv-2.dll için açılış tanılama ve yönlendirme penceresi."""

    def __init__(
        self,
        master: Any,
        theme_manager: ThemeManager,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(master)
        self.theme_manager = theme_manager
        self._diag = dict(diagnostics or diagnose_runtime_dependencies())

        self.title(t("deps.title"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        center_toplevel(self, master, 560, 420)

        p = theme_manager.current
        self.configure(fg_color=p.bg)
        theme_manager.apply_win11_titlebar(self)

        card = ctk.CTkFrame(
            self,
            corner_radius=14,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        card.pack(fill="both", expand=True, padx=18, pady=18)

        ctk.CTkLabel(
            card,
            text=t("deps.heading"),
            anchor="w",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        ).pack(fill="x", padx=22, pady=(18, 4))

        ctk.CTkLabel(
            card,
            text=t("deps.intro"),
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x", padx=22, pady=(0, 12))

        status_box = ctk.CTkFrame(
            card,
            corner_radius=10,
            border_width=1,
            fg_color=p.surface,
            border_color=p.border,
        )
        status_box.pack(fill="x", padx=22, pady=(0, 12))

        self._sl_lbl = ctk.CTkLabel(
            status_box,
            text="",
            anchor="w",
            justify="left",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self._sl_lbl.pack(fill="x", padx=14, pady=(10, 4))

        self._mpv_lbl = ctk.CTkLabel(
            status_box,
            text="",
            anchor="w",
            justify="left",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
        )
        self._mpv_lbl.pack(fill="x", padx=14, pady=(0, 10))

        self._portable_lbl = ctk.CTkLabel(
            card,
            text="",
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11),
        )
        self._portable_lbl.pack(fill="x", padx=22, pady=(0, 6))

        self._feedback_lbl = ctk.CTkLabel(
            card,
            text=t("deps.command", cmd=WINGET_STREAMLINK_CMD),
            anchor="w",
            justify="left",
            wraplength=480,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family="Consolas", size=11),
        )
        self._feedback_lbl.pack(fill="x", padx=22, pady=(0, 14))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=22, pady=(0, 18))

        self.copy_winget_btn = ctk.CTkButton(
            btn_row,
            text=t("deps.copy_cmd"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent,
            hover_color=p.accent_hover,
            text_color=p.accent_fg,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._copy_winget_cmd,
        )
        self.copy_winget_btn.pack(side="left", padx=(0, 8))
        apply_hover_border(self.copy_winget_btn, self.theme_manager)

        self.pick_dir_btn = ctk.CTkButton(
            btn_row,
            text=t("deps.pick_folder"),
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._pick_portable_dir,
        )
        self.pick_dir_btn.pack(side="left", padx=(0, 8))
        apply_hover_border(self.pick_dir_btn, self.theme_manager)

        close_btn = ctk.CTkButton(
            btn_row,
            text=t("common.close"),
            height=40,
            width=84,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.surface_alt,
            hover_color=p.card_hover,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self.destroy,
        )
        close_btn.pack(side="right")
        apply_hover_border(close_btn, self.theme_manager)

        self._refresh_labels()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.after(20, self.lift)

    def _refresh_labels(self) -> None:
        p = self.theme_manager.current
        d = self._diag
        sl_ok = bool(d.get("streamlink_ok"))
        mpv_ok = bool(d.get("mpv_ok"))

        self._sl_lbl.configure(
            text=(
                f"✓ streamlink: {ellipsize(str(d.get('streamlink_path') or t("deps.found")), 54)}"
                if sl_ok
                else t("deps.streamlink_missing")
            ),
            text_color=p.success if sl_ok else p.danger,
        )
        self._mpv_lbl.configure(
            text=(
                f"✓ libmpv-2.dll: {ellipsize(str(d.get('mpv_path') or t("deps.found")), 54)}"
                if mpv_ok
                else t("deps.libmpv_missing")
            ),
            text_color=p.success if mpv_ok else p.danger,
        )
        port_dir = str(d.get("portable_dir") or "").strip()
        self._portable_lbl.configure(
            text=t("deps.folder", path=port_dir) if port_dir else t("deps.folder_none")
        )

    def _copy_winget_cmd(self) -> None:
        cmd = str(self._diag.get("winget_cmd") or WINGET_STREAMLINK_CMD)
        try:
            self.clipboard_clear()
            self.clipboard_append(cmd)
            self.update_idletasks()
            self._feedback_lbl.configure(
                text=t("deps.copied", cmd=cmd),
                text_color=self.theme_manager.current.success,
            )
        except Exception as exc:
            self._feedback_lbl.configure(
                text=t("deps.copy_failed", error=exc, cmd=cmd),
                text_color=self.theme_manager.current.warning,
            )

    def _pick_portable_dir(self) -> None:
        from tkinter import filedialog

        chosen = filedialog.askdirectory(
            parent=self,
            title=t("deps.pick_title"),
        )
        if not chosen:
            return
        set_portable_bin_dir(chosen)
        setup_libmpv()
        self._diag = diagnose_runtime_dependencies()
        self._refresh_labels()
        if not self._diag.get("missing"):
            self._feedback_lbl.configure(
                text=t("deps.all_ok"),
                text_color=self.theme_manager.current.success,
            )
        else:
            self._feedback_lbl.configure(
                text=t("deps.still_missing", items=', '.join(self._diag['missing'])),
                text_color=self.theme_manager.current.warning,
            )
