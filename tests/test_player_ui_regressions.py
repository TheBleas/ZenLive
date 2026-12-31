"""Oynatıcı ayarlar menüsü geri tuşu ve salt-okunur sohbet regresyon testleri."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from unittest import mock

import customtkinter as ctk
import pytest

from auth.platform_oauth import KickOAuthManager, TwitchOAuthManager
from core.display import detect_primary_monitor_specs, get_monitor_physical_work_area
from core.i18n import set_language
from themes.theme_manager import ThemeManager
from ui.player.chat_pane import _ChatPaneMixin
from ui.player.fullscreen import _Win32FullscreenState
from ui.player.settings_popover import _PlayerSettingsPopover


def _find_labels(widget: tk.Misc) -> list[ctk.CTkLabel]:
    found: list[ctk.CTkLabel] = []
    for child in widget.winfo_children():
        if isinstance(child, ctk.CTkLabel):
            found.append(child)
        found.extend(_find_labels(child))
    return found


def _fire_left_click(tk_widget: tk.Misc) -> None:
    tk_widget.update_idletasks()
    # Gerçek <Button-1> olayını doğrudan iç etiket üzerinde tetikle
    tk_widget.event_generate("<Button-1>", x=4, y=4, when="now")
    tk_widget.update()


@pytest.fixture(scope="module")
def tk_root():
    root = ctk.CTk()
    root.geometry("120x80+-2000+-2000")
    anchor = ctk.CTkButton(root, text="Ayarlar", width=32, height=32)
    anchor.pack()
    root.update()
    try:
        yield root, anchor
    finally:
        root.destroy()


def test_settings_popover_back_button_clicks_from_label(tk_root) -> None:
    root, anchor = tk_root
    set_language("en")
    tm = ThemeManager("zen_dark")
    pop = _PlayerSettingsPopover(
        root,
        anchor_widget=anchor,
        palette=tm.current,
        current_quality="En iyi",
        current_speed=1.0,
        shader_enabled=False,
        current_scaler="Bilinear",
        chat_font_size=11,
        chat_open=True,
        on_select_quality=lambda _q: None,
        on_select_speed=lambda _s: None,
        on_toggle_shader=lambda: None,
        on_select_scaler=lambda _sc: None,
        on_adjust_chat_font=lambda _d: None,
        on_toggle_chat=lambda: None,
        on_toggle_stats=lambda: None,
        available_qualities=[("En iyi", "best"), ("1080p60", "1080p60,best"), ("720p60", "720p60,best")],
    )
    try:
        pop.update()
        submenu_cases = [
            ("_show_quality_sub", "Stream Quality"),
            ("_show_speed_sub", "Playback Speed"),
            ("_show_scaler_sub", "GPU Scaler"),
        ]
        with mock.patch.object(pop, "_show_main", wraps=pop._show_main) as spy_main:
            for opener_name, title in submenu_cases:
                spy_main.reset_mock()
                getattr(pop, opener_name)()
                pop.update()
                labels = _find_labels(pop._body)
                back_lbl = next(
                    lbl for lbl in labels if str(lbl.cget("text")).strip() == f"‹   {title}"
                )
                inner_lbl = getattr(back_lbl, "_label", None)
                assert inner_lbl is not None
                assert inner_lbl.winfo_ismapped() == 1

                _fire_left_click(inner_lbl)
                assert spy_main.call_count == 1
                assert pop.winfo_exists() == 1
                main_texts = {str(lbl.cget("text")).strip() for lbl in _find_labels(pop._body)}
                assert "Stream Quality" in main_texts
                assert "Playback Speed" in main_texts
                assert "GPU Scaler" in main_texts
    finally:
        set_language("en")
        if pop.winfo_exists():
            pop.destroy()


def test_settings_popover_option_label_click_selects_and_closes(tk_root) -> None:
    root, anchor = tk_root
    tm = ThemeManager("zen_dark")
    picked: list[str] = []
    pop = _PlayerSettingsPopover(
        root,
        anchor_widget=anchor,
        palette=tm.current,
        current_quality="En iyi",
        current_speed=1.0,
        shader_enabled=False,
        current_scaler="Bilinear",
        chat_font_size=11,
        chat_open=True,
        on_select_quality=picked.append,
        on_select_speed=lambda _s: None,
        on_toggle_shader=lambda: None,
        on_select_scaler=lambda _sc: None,
        on_adjust_chat_font=lambda _d: None,
        on_toggle_chat=lambda: None,
        on_toggle_stats=lambda: None,
        available_qualities=[("En iyi", "best"), ("1080p60", "1080p60,best"), ("720p60", "720p60,best")],
    )
    try:
        pop._show_quality_sub()
        pop.update()
        target_lbl = next(
            lbl for lbl in _find_labels(pop._body) if str(lbl.cget("text")).strip() == "1080p60"
        )
        _fire_left_click(target_lbl._label)
        assert picked == ["1080p60"]
        assert not pop.winfo_exists()
    finally:
        if pop.winfo_exists():
            pop.destroy()


def test_chat_sending_ui_and_write_scopes_removed() -> None:
    # OAuth yazma izinleri eklenmemiş olmalı; mesaj yazma yalnızca Ayarlar'daki oturum anahtarıyla çalışır
    assert hasattr(_ChatPaneMixin, "_submit_chat_input")
    assert hasattr(_ChatPaneMixin, "_is_chat_input_enabled")
    assert "chat:edit" not in TwitchOAuthManager.SCOPES
    assert "chat:write" not in KickOAuthManager.SCOPES


def test_win32_fullscreen_from_zoomed_after_display_calls() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows'a özgü tam ekran testi")
    from ctypes import wintypes

    root = ctk.CTk()
    fs = _Win32FullscreenState()
    try:
        root.geometry("900x600+80+80")
        root.update()
        # get_monitor_physical_work_area ve detect_primary_monitor_specs çağrıları
        # GetMonitorInfoW argtypes çakışması yaratmamalı
        for _ in range(2):
            get_monitor_physical_work_area(root)
            detect_primary_monitor_specs()

        root.state("zoomed")
        root.update()

        hwnd = fs._top_hwnd(root)
        assert fs._IsZoomed(hwnd)

        fs.enter(root)
        root.update()
        assert fs.active is True
        assert fs._used_tk_fallback is False
        assert not fs._IsZoomed(hwnd)

        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetClientRect.restype = wintypes.BOOL
        wr = wintypes.RECT()
        cr = wintypes.RECT()
        fs._GetWindowRect(hwnd, ctypes.byref(wr))
        u32.GetClientRect(hwnd, ctypes.byref(cr))
        assert (wr.right - wr.left) == (cr.right - cr.left)
        assert (wr.bottom - wr.top) == (cr.bottom - cr.top)

        fs.leave(root)
        root.update()
        assert fs.active is False
        assert fs._IsZoomed(hwnd)
    finally:
        try:
            fs.leave(root)
        except Exception:
            pass
        root.destroy()


def test_tk_fallback_fullscreen_clears_and_restores_zoomed() -> None:
    root = ctk.CTk()
    fs = _Win32FullscreenState()
    try:
        root.geometry("800x500+100+100")
        root.update()
        root.state("zoomed")
        root.update()

        fs._win32_ready = False
        with mock.patch.object(root, "attributes") as mock_attrs:
            fs.enter(root)
            assert fs.active is True
            assert fs._used_tk_fallback is True
            assert fs._tk_fallback_was_zoomed is True
            assert str(root.state()).lower() != "zoomed"
            mock_attrs.assert_called_with("-fullscreen", True)

            fs.leave(root)
            assert fs.active is False
            assert fs._used_tk_fallback is False
            mock_attrs.assert_called_with("-fullscreen", False)
            assert str(root.state()).lower() == "zoomed"
    finally:
        try:
            fs.leave(root)
        except Exception:
            pass
        root.destroy()
