"""Pytest ortak fikstürleri, odak koruması ve çalışma yolu yapılandırması."""

from __future__ import annotations

import ctypes
import gc
import os
import sys
import time
import tkinter as tk
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.database import Database


@pytest.fixture()
def db(tmp_path: Path):
    """Her test için izole geçici SQLite veritabanı döner."""
    database = Database(os.path.join(str(tmp_path), "zenlive_test.db"))
    try:
        yield database
    finally:
        database.close()


def _make_win_noactivate(win: tk.Misc) -> None:
    if sys.platform != "win32":
        return
    try:
        from ctypes import wintypes

        win.update_idletasks()
        raw_hwnd = int(win.winfo_id())
        if not raw_hwnd:
            return
        u32 = ctypes.windll.user32
        get_parent = u32.GetParent
        get_parent.argtypes = [wintypes.HWND]
        get_parent.restype = wintypes.HWND
        top_hwnd = int(get_parent(wintypes.HWND(raw_hwnd)) or 0) or raw_hwnd

        gwl_ex = -20
        ws_ex_toolwindow = 0x00000080
        ws_ex_appwindow = 0x00040000
        ws_ex_noactivate = 0x08000000

        get_lp = getattr(u32, "GetWindowLongPtrW", u32.GetWindowLongW)
        get_lp.argtypes = [wintypes.HWND, ctypes.c_int]
        get_lp.restype = ctypes.c_ssize_t
        set_lp = getattr(u32, "SetWindowLongPtrW", u32.SetWindowLongW)
        set_lp.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_lp.restype = ctypes.c_ssize_t

        cur_ex = int(get_lp(wintypes.HWND(top_hwnd), gwl_ex))
        new_ex = (cur_ex | ws_ex_toolwindow | ws_ex_noactivate) & ~ws_ex_appwindow
        if new_ex != cur_ex:
            set_lp(wintypes.HWND(top_hwnd), gwl_ex, new_ex)
            u32.SetWindowPos(
                wintypes.HWND(top_hwnd),
                wintypes.HWND(0),
                0,
                0,
                0,
                0,
                0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020,
            )
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def _suppress_tk_focus_stealing() -> Iterator[None]:
    """Test pencerelerinin arka planda açılıp kullanıcının aktif penceresini değiştirmesini önler."""
    if sys.platform != "win32":
        yield
        return

    orig_tk_init = tk.Tk.__init__
    orig_tk_destroy = tk.Tk.destroy
    orig_top_init = tk.Toplevel.__init__
    orig_deiconify = tk.Wm.deiconify
    orig_attrs = tk.Wm.attributes
    orig_focus_force = tk.Misc.focus_force
    orig_grab_set = tk.Misc.grab_set
    orig_grab_set_global = tk.Misc.grab_set_global

    def _safe_attributes(self: tk.Wm, *args: object, **kwargs: object) -> object:
        if len(args) >= 2 and args[0] == "-topmost":
            return None
        return orig_attrs(self, *args, **kwargs)

    def _safe_tk_init(self: tk.Tk, *args: object, **kwargs: object) -> None:
        gc.collect()
        for attempt in range(3):
            try:
                orig_tk_init(self, *args, **kwargs)
                break
            except tk.TclError as exc:
                msg = str(exc)
                if attempt < 2 and ("init.tcl" in msg or "tcl_findLibrary" in msg):
                    gc.collect()
                    time.sleep(0.05 * (attempt + 1))
                    continue
                raise
        try:
            orig_attrs(self, "-alpha", 0.0)
        except Exception:
            pass
        _make_win_noactivate(self)

    def _safe_tk_destroy(self: tk.Tk) -> None:
        try:
            orig_tk_destroy(self)
        finally:
            gc.collect()

    def _safe_top_init(self: tk.Toplevel, *args: object, **kwargs: object) -> None:
        orig_top_init(self, *args, **kwargs)
        try:
            orig_attrs(self, "-alpha", 0.0)
        except Exception:
            pass
        _make_win_noactivate(self)

    def _safe_deiconify(self: tk.Wm) -> None:
        if isinstance(self, tk.Misc):
            _make_win_noactivate(self)
        orig_deiconify(self)
        if isinstance(self, tk.Misc):
            _make_win_noactivate(self)

    tk.Wm.attributes = _safe_attributes  # type: ignore[method-assign]
    tk.Tk.__init__ = _safe_tk_init  # type: ignore[method-assign]
    tk.Tk.destroy = _safe_tk_destroy  # type: ignore[method-assign]
    tk.Toplevel.__init__ = _safe_top_init  # type: ignore[method-assign]
    tk.Wm.deiconify = _safe_deiconify  # type: ignore[method-assign]
    tk.Misc.focus_force = lambda _self: None  # type: ignore[method-assign]
    tk.Misc.grab_set = lambda _self: None  # type: ignore[method-assign]
    tk.Misc.grab_set_global = lambda _self: None  # type: ignore[method-assign]

    try:
        yield
    finally:
        tk.Wm.attributes = orig_attrs  # type: ignore[method-assign]
        tk.Tk.__init__ = orig_tk_init  # type: ignore[method-assign]
        tk.Tk.destroy = orig_tk_destroy  # type: ignore[method-assign]
        tk.Toplevel.__init__ = orig_top_init  # type: ignore[method-assign]
        tk.Wm.deiconify = orig_deiconify  # type: ignore[method-assign]
        tk.Misc.focus_force = orig_focus_force  # type: ignore[method-assign]
        tk.Misc.grab_set = orig_grab_set  # type: ignore[method-assign]
        tk.Misc.grab_set_global = orig_grab_set_global  # type: ignore[method-assign]
