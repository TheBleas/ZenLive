"""ZenLive ortak hareket yardımcıları: yumuşatma eğrileri ve anlık görüntü tabanlı ekran geçişleri.

Geçişler, eski ekranın görüntüsünü taşıyan kenarlıksız bir pencereyi içeriğin üstüne koyar; asıl
arayüz onun altında tek seferde değişir. Böylece widget ağacı kare kare taşınmaz ve libmpv'nin
çizdiği video yüzeyine hiç dokunulmaz.
"""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import time
import tkinter as tk
from collections.abc import Callable
from typing import Any

from PIL import Image, ImageGrab, ImageTk

__all__ = [
    "VIEW_FADE_MS",
    "SUBTAB_FADE_MS",
    "THEME_WIPE_MS",
    "SECTION_SLIDE_MS",
    "animations_enabled",
    "ease_in_out",
    "ease_out",
    "DeferredThemeMixin",
    "ParkedViewMixin",
    "ScreenTransition",
    "park_widget",
    "unpark_widget",
]

_log = logging.getLogger(__name__)

VIEW_FADE_MS = 220
SUBTAB_FADE_MS = 160
THEME_WIPE_MS = 460
SECTION_SLIDE_MS = 220

_FRAME_MS = 8
_MAX_STEP_MS = 40.0
_CALM_FRAMES = 4
_MAX_SETTLE_MS = 900.0
_KEY_COLOR = "#010203"
_PARK_X = -30000

_SPI_GETCLIENTAREAANIMATION = 0x1042
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_TCL_WINDOW_EVENTS = 1 << 2
_TCL_DONT_WAIT = 1 << 1


def animations_enabled() -> bool:
    """Windows'un "Animasyon efektleri" ayarını döner; okunamazsa animasyonlar açık sayılır."""
    if sys.platform != "win32":
        return True
    try:
        value = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(value), 0
        )
        return bool(value.value) if ok else True
    except Exception:
        return True


def ease_out(t: float) -> float:
    """Hızlı başlayıp yumuşak duran eğri (cubic-bezier(0.22, 1, 0.36, 1) yaklaşığı)."""
    c = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - c) ** 4


def ease_in_out(t: float) -> float:
    """Büyük alan kaplayan yayılmalar için iki ucu yumuşak eğri."""
    c = max(0.0, min(1.0, float(t)))
    return 0.5 - 0.5 * math.cos(math.pi * c)


def _root_hwnd(widget: tk.Misc) -> int:
    from ctypes import wintypes

    get_ancestor = ctypes.windll.user32.GetAncestor
    get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    get_ancestor.restype = wintypes.HWND
    return int(get_ancestor(int(widget.winfo_id()), 2) or 0)


def _is_foreground(window: tk.Misc) -> bool:
    """Ekran görüntüsü ancak pencere en öndeyken pencerenin kendisini gösterir."""
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        get_fg = ctypes.windll.user32.GetForegroundWindow
        get_fg.restype = wintypes.HWND
        return int(get_fg() or 0) == _root_hwnd(window)
    except Exception:
        return False


def _grab_screen(x: int, y: int, w: int, h: int) -> Image.Image:
    """Ekranın yalnızca istenen bölgesini kopyalar; ImageGrab önce bütün monitörleri yakalar."""
    if sys.platform != "win32":
        return ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.BitBlt.argtypes = [wintypes.HDC, *[ctypes.c_int] * 4, wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT
    ]

    class _BitmapHeader(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, w, h)
    try:
        previous = gdi32.SelectObject(memory, bitmap)
        copied = gdi32.BitBlt(memory, 0, 0, w, h, screen, x, y, 0x00CC0020)
        gdi32.SelectObject(memory, previous)
        header = _BitmapHeader(ctypes.sizeof(_BitmapHeader), w, -h, 1, 32)
        pixels = ctypes.create_string_buffer(w * h * 4)
        rows = gdi32.GetDIBits(memory, bitmap, 0, h, pixels, ctypes.byref(header), 0)
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)
    if not copied or rows != h:
        raise OSError("ekran bölgesi kopyalanamadı")
    return Image.frombuffer("RGB", (w, h), pixels, "raw", "BGRX", 0, 1)


def park_widget(widget: tk.Misc) -> None:
    """Widget'ı ekrandan kaldırmadan görünen alanın dışına taşır.

    Windows, kaldırılmış bir ağacı geri getirirken içindeki her pencereyi tek tek gösterir. Dışarıda
    bekleyen ağaç ise tek taşımayla döner. Boyutu sabit kalır; pencere büyürken yeniden yerleşmez.
    """
    tk.Place.place_configure(
        widget,  # type: ignore[arg-type]
        x=_PARK_X,
        y=0,
        relwidth=0,
        relheight=0,
        width=max(1, int(widget.winfo_width())),
        height=max(1, int(widget.winfo_height())),
    )


def unpark_widget(widget: tk.Misc, *, fill_height: bool = False) -> None:
    """Widget'ı üst öğesinin sol üstüne, tam genişlikte yerleştirir."""
    tk.Place.place_configure(
        widget,  # type: ignore[arg-type]
        x=0,
        y=0,
        relwidth=1,
        width="",
        relheight=1 if fill_height else "",
        height="",
    )


class DeferredThemeMixin:
    """Ekrandan kaldırılmış bir görünümün tema çizimini, görünüm yeniden açılana kadar erteler."""

    _theme_stale: bool = False
    is_parked: bool = False

    def _on_theme_changed(self, palette: Any) -> None:
        if self.is_parked or not self.winfo_manager():  # type: ignore[attr-defined]
            self._theme_stale = True
            return
        self._theme_stale = False
        self.apply_theme(palette)  # type: ignore[attr-defined]

    def sync_theme(self) -> None:
        """Gizliyken tema değiştiyse güncel paleti uygular."""
        if self._theme_stale:
            self._theme_stale = False
            self.apply_theme(self.theme_manager.current)  # type: ignore[attr-defined]


class ParkedViewMixin(DeferredThemeMixin):
    """Gizlenince kaldırılmak yerine dışarıda bekleyen görünüm; yeniden açılışı tek taşımadır."""

    def show_view(self) -> None:
        self.is_parked = False
        unpark_widget(self, fill_height=True)  # type: ignore[arg-type]

    def park_view(self) -> None:
        if self.is_parked:
            return
        self.is_parked = True
        try:
            focused = str(self.focus_get() or "")  # type: ignore[attr-defined]
            if focused.startswith(f"{self}."):
                self.winfo_toplevel().focus_set()  # type: ignore[attr-defined]
        except (KeyError, tk.TclError):
            pass
        park_widget(self)  # type: ignore[arg-type]


class ScreenTransition:
    """Bir pencerede aynı anda tek geçiş çalıştıran anlık görüntü katmanı."""

    def __init__(self, window: Any) -> None:
        self._window = window
        self._overlay: tk.Toplevel | None = None
        self._canvas: tk.Canvas | None = None
        self._photo: Any = None
        self._shot: Image.Image | None = None
        self._after_id: str | None = None
        self._changing = False

    @property
    def is_running(self) -> bool:
        return self._overlay is not None

    def cancel(self) -> None:
        """Süren geçişi hemen bitirir ve katmanı kaldırır."""
        if self._after_id is not None:
            try:
                self._window.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        overlay, self._overlay = self._overlay, None
        self._canvas = None
        self._photo = None
        self._shot = None
        if overlay is not None:
            try:
                overlay.destroy()
            except Exception:
                pass

    def fade(self, region: tk.Misc, change: Callable[[], Any], duration_ms: int = VIEW_FADE_MS) -> Any:
        """``change`` uygulanırken eski görüntüyü yeni ekranın üzerinden yumuşakça siler."""
        return self._run(region, change, duration_ms, self._fade_frame, None)

    def wipe(
        self,
        region: tk.Misc,
        change: Callable[[], Any],
        origin: tuple[int, int] | None = None,
        duration_ms: int = THEME_WIPE_MS,
    ) -> Any:
        """Yeni görünümü ``origin`` ekran noktasından dışa doğru büyüyen bir daireyle açar."""
        return self._run(region, change, duration_ms, self._wipe_frame, origin)

    def slide(
        self,
        region: tk.Misc,
        change: Callable[[], Any],
        *,
        cut: int,
        distance: Callable[[], int],
        live: tk.Misc | None = None,
        duration_ms: int = SECTION_SLIDE_MS,
    ) -> Any:
        """``cut`` çizgisinin altındaki içeriği tek parça hâlinde aşağı ya da yukarı kaydırır.

        Açılan alan, altta çizimi bitmiş yeni ekranı gösterir. ``distance`` değişiklikten sonra okunur:
        pozitifse içerik açılır, negatifse kapanır. ``live`` widget'ı (mini oynatıcı) katmanın dışında kalır.
        """
        photos: list[Any] = []
        travel = 0

        def _start() -> None:
            nonlocal travel
            canvas, shot = self._canvas, self._shot
            if canvas is None or shot is None:
                return
            w, h = shot.size
            hole = self._cut_out(region, live, (w, h)) if live is not None else None
            if hole is not None:
                # Kayan parça, canlı kalan videonun eski karesini yanında sürüklemesin
                x0, y0, x1, y1 = hole
                shot.paste(shot.getpixel((2, max(0, min(h - 1, y0)))), (x0, y0, x1, y1))
            line = max(0, min(h - 1, int(cut)))
            travel = max(line - h, min(h - line, int(distance())))
            canvas.delete("all")
            top = line - min(0, travel)
            for name, start, end in (("old", line, top), ("lower", top, h)):
                if end > start:
                    photos.append(ImageTk.PhotoImage(shot.crop((0, start, w, end)), master=canvas))
                    canvas.create_image(0, start, image=photos[-1], anchor="nw", tags=name)

        def _frame(t: float, state: dict[str, Any]) -> None:
            if not state.get("ready"):
                state["ready"] = True
                _start()
            if self._canvas is not None:
                base = max(0, int(cut)) - min(0, travel)
                self._canvas.coords("lower", 0, base + int(round(travel * ease_out(t))))

        return self._run(region, change, duration_ms, _frame, None)

    def _cut_out(
        self, region: tk.Misc, live: tk.Misc, size: tuple[int, int]
    ) -> tuple[int, int, int, int] | None:
        """``live`` widget'ının kapladığı alanı katman penceresinden çıkarır; kesişme yoksa ``None``."""
        x0 = max(0, int(live.winfo_rootx() - region.winfo_rootx()))
        y0 = max(0, int(live.winfo_rooty() - region.winfo_rooty()))
        x1 = min(size[0], int(live.winfo_rootx() - region.winfo_rootx() + live.winfo_width()))
        y1 = min(size[1], int(live.winfo_rooty() - region.winfo_rooty() + live.winfo_height()))
        if self._overlay is None or x1 <= x0 or y1 <= y0:
            return None
        from ctypes import wintypes

        gdi32 = ctypes.WinDLL("gdi32")
        user32 = ctypes.WinDLL("user32")
        gdi32.CreateRectRgn.restype = wintypes.HRGN
        gdi32.CombineRgn.argtypes = [wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int]
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        whole = gdi32.CreateRectRgn(0, 0, *size)
        hole = gdi32.CreateRectRgn(x0, y0, x1, y1)
        gdi32.CombineRgn(whole, whole, hole, 4)  # RGN_DIFF
        gdi32.DeleteObject(hole)
        user32.SetWindowRgn(_root_hwnd(self._overlay), whole, True)  # Bölgenin sahibi artık pencere
        return x0, y0, x1, y1

    def _run(
        self,
        region: tk.Misc,
        change: Callable[[], Any],
        duration_ms: int,
        frame: Callable[[float, dict[str, Any]], None],
        origin: tuple[int, int] | None,
    ) -> Any:
        if self._changing:
            return change()
        self.cancel()
        geometry = self._show_overlay(region)
        self._changing = True
        try:
            result = change()
        except BaseException:
            self.cancel()
            raise
        finally:
            self._changing = False
        if geometry is None or self._overlay is None:
            return result

        x, y, w, h = geometry
        ox, oy = origin if origin is not None else (x + w // 2, y + h // 2)
        cx = float(max(0, min(w, ox - x)))
        cy = float(max(0, min(h, oy - y)))
        state = {
            "cx": cx,
            "cy": cy,
            "radius": max(math.hypot(dx, dy) for dx in (cx, w - cx) for dy in (cy, h - cy)) + 4.0,
            "last": None,
            "elapsed": 0.0,
            "waited": 0.0,
            "calm": 0,
        }
        # Yeni ekranın boşta (idle) çizimleri bitmeden ilk kareyi başlatma
        self._after_id = self._window.after_idle(
            lambda: self._schedule(lambda: self._tick(frame, state, max(1, int(duration_ms))))
        )
        return result

    def _schedule(self, fn: Callable[[], None]) -> None:
        if self._overlay is not None:
            self._after_id = self._window.after(_FRAME_MS, fn)

    def _tick(self, frame: Callable[[float, dict[str, Any]], None], state: dict[str, Any], duration_ms: int) -> None:
        self._after_id = None
        if self._overlay is None:
            return
        now = time.perf_counter()
        gap = (now - state["last"]) * 1000.0 if state["last"] is not None else 0.0
        state["last"] = now
        if state["calm"] < _CALM_FRAMES and state["waited"] < _MAX_SETTLE_MS:
            # Yeni ekranın yerleşimi eski görüntünün altında biter; geçiş ancak kareler akınca başlar
            state["waited"] += gap
            state["calm"] = state["calm"] + 1 if gap < _MAX_STEP_MS else 0
            self._schedule(lambda: self._tick(frame, state, duration_ms))
            return
        # Araya giren uzun bir kare geçişi sıçratmaz, kaldığı yerden sürdürür
        state["elapsed"] += min(_MAX_STEP_MS, gap)
        t = state["elapsed"] / duration_ms
        if t >= 1.0:
            self.cancel()
            return
        try:
            frame(t, state)
        except tk.TclError:
            self.cancel()
            return
        self._schedule(lambda: self._tick(frame, state, duration_ms))

    def _fade_frame(self, t: float, _state: dict[str, Any]) -> None:
        if self._overlay is not None:
            self._overlay.attributes("-alpha", max(0.0, 1.0 - ease_out(t)))

    def _wipe_frame(self, t: float, state: dict[str, Any]) -> None:
        if self._canvas is None:
            return
        r = state["radius"] * ease_in_out(t)
        self._canvas.coords("hole", state["cx"] - r, state["cy"] - r, state["cx"] + r, state["cy"] + r)

    def _show_overlay(self, region: tk.Misc) -> tuple[int, int, int, int] | None:
        window = self._window
        overlay: tk.Toplevel | None = None
        try:
            if not animations_enabled() or not region.winfo_viewable() or not _is_foreground(window):
                return None
            x, y = int(region.winfo_rootx()), int(region.winfo_rooty())
            w, h = int(region.winfo_width()), int(region.winfo_height())
            if w < 40 or h < 40:
                return None
            shot = _grab_screen(x, y, w, h)
            if shot.size != (w, h):
                return None

            overlay = tk.Toplevel(window)
            overlay.withdraw()
            overlay.overrideredirect(True)
            overlay.transient(window)
            overlay.configure(bg=_KEY_COLOR)
            overlay.attributes("-transparentcolor", _KEY_COLOR)
            overlay.geometry(f"{w}x{h}+{x}+{y}")
            canvas = tk.Canvas(overlay, width=w, height=h, bd=0, highlightthickness=0, bg=_KEY_COLOR)
            canvas.place(x=0, y=0, width=w, height=h)
            photo = ImageTk.PhotoImage(shot, master=overlay)
            canvas.create_image(0, 0, image=photo, anchor="nw")
            canvas.create_oval(-9, -9, -9, -9, fill=_KEY_COLOR, outline="", tags="hole")

            overlay.update_idletasks()
            self._make_click_through(overlay)
            overlay.deiconify()
            overlay.lift()
            overlay.update_idletasks()
            # Katman ekrana basılmadan içerik değişirse yarım çizilmiş arayüz görünür. Zamanlayıcıları
            # çalıştırmamak için yalnızca pencere olayları işlenir.
            for _ in range(60):
                if not window.tk.dooneevent(_TCL_WINDOW_EVENTS | _TCL_DONT_WAIT):
                    break
            overlay.update_idletasks()
        except Exception as exc:
            _log.debug("Geçiş katmanı kurulamadı, değişiklik animasyonsuz uygulanacak: %s", exc)
            if overlay is not None:
                try:
                    overlay.destroy()
                except Exception:
                    pass
            return None
        self._overlay = overlay
        self._canvas = canvas
        self._photo = photo
        self._shot = shot
        return x, y, w, h

    @staticmethod
    def _make_click_through(overlay: tk.Toplevel) -> None:
        """Katmanın odak çalmasını ve tıklamaları yutmasını engeller."""
        user32 = ctypes.windll.user32
        hwnd = _root_hwnd(overlay)
        style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd, _GWL_EXSTYLE, style | _WS_EX_TRANSPARENT | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        )
