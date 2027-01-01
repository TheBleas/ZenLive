"""OLED ayırıcı çizgileri ve ekranı kaplayan kiplerde sabit öğelerin gizlenmesi testleri."""

from __future__ import annotations

import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk
import pytest

from auth.auth_service import AuthService
from core.i18n import LanguageManager
from core.models import ChannelInfo, ChatNotice, PlatformMeta, UserPreferences
from themes.theme_manager import THEMES, ThemeManager
from ui.player.view import PlayerView


def _pinned(notice_id: str) -> dict[str, object]:
    return {
        "type": "pinned_update",
        "notice": ChatNotice(
            platform="kick",
            channel_slug="demo",
            notice_id=notice_id,
            kind="pinned",
            author="Demo",
            content="Sabit mesaj",
            pinned_by="Mod",
        ),
    }


@pytest.fixture()
def pv(db):
    root = ctk.CTk()
    root.geometry("1280x760+-2400+-2400")
    root.withdraw()
    provider = SimpleNamespace(
        platform_meta=PlatformMeta(
            id="kick",
            display_name="Kick",
            accent_color="#53FC18",
            hover_color="#41D80E",
            soft_bg_color="#0F1F0D",
            supports_chat=True,
        )
    )
    ws = AuthService(db).ensure_default_workspace()
    container = ctk.CTkFrame(root, corner_radius=0)
    container.pack(fill="both", expand=True)
    root.theme_manager = ThemeManager("oled_black")
    root.language_manager = LanguageManager("en")
    root.current_user = ws
    root.current_prefs = UserPreferences(user_id=ws.id, chat_open=True)
    root.channels = []
    root.linked_accounts = {}
    root.db = db
    root.registry = SimpleNamespace(all=lambda: [provider], get=lambda _pid: provider)
    root.view_container = container
    root.toast = SimpleNamespace(show=lambda *_a, **_kw: None)
    root.active_view_name = "player"
    root.is_app_fullscreen = False
    root.run_bg = lambda _fn, name="": None
    root.call_ui = lambda fn: fn()
    root.set_chrome_visible = lambda **_kw: None
    root.update_window_title = lambda **_kw: None
    root.get_kick_session_token = lambda: "tok"
    root.get_twitch_session_token = lambda: ""

    view = PlayerView(container, root)  # type: ignore[arg-type]
    view.grid(row=0, column=0, sticky="nsew")
    view._set_controls_overlay_visible = lambda *_a, **_kw: None  # type: ignore[method-assign]
    view._chat_target_channel = ChannelInfo(
        platform="kick", channel_slug="demo", display_name="Demo", is_live=True
    )
    view._sync_chat_composer_visibility()
    view._handle_chat_event(_pinned("p1"))
    view._chat_cards_hold_until = 0.0
    root.update_idletasks()
    try:
        yield view
    finally:
        from assets import logo_assets

        view.shutdown()
        logo_assets._ctk_image_cache.clear()
        root.destroy()


def _enter_fullscreen_with_chat(view: PlayerView) -> None:
    view._fs_helper.enter(view.app, keep_window=True)
    view._fs_chat_open = True
    view._apply_pane_visibility()


def _go_idle(view: PlayerView, seconds: float = 5.0) -> None:
    view._last_pointer_move_ts -= seconds
    view._fs_controls_visible = False
    view._sync_idle_chrome()


def test_only_oled_divider_matches_background() -> None:
    for palette in THEMES.values():
        expected = palette.bg if palette.id == "oled_black" else palette.border
        assert palette.divider == expected


def test_oled_panel_lines_and_tk_backgrounds_are_black(pv) -> None:
    for name in (
        "chat_left_border",
        "chat_input_border",
        "chat_hdr_border",
        "sb_right_border",
        "stream_tab_border",
    ):
        assert getattr(pv, name).cget("fg_color") == "#000000", name
    for name in ("chat_panel", "chat_body", "chat_input_bar", "center_stage", "stream_tab_bar"):
        assert tk.Frame.cget(getattr(pv, name), "background") == "#000000", name

    pv.theme_manager.set_theme("zen_dark")
    pv.apply_theme(pv.theme_manager.current)
    assert pv.chat_left_border.cget("fg_color") == THEMES["zen_dark"].border


def test_fullscreen_idle_hides_static_chat_parts_and_pointer_restores_them(pv) -> None:
    _enter_fullscreen_with_chat(pv)
    _go_idle(pv)
    assert pv.chat_panel.winfo_manager() == "grid"
    assert pv.chat_input_bar.winfo_manager() == ""
    assert pv.chat_overlay_stack.winfo_manager() == ""
    assert str(pv.chat_text.cget("cursor")) == "none"

    # Gizliyken gelen yenilemeler öğeleri geri getirmemeli
    pv._sync_chat_composer_visibility()
    pv._render_chat_overlays()
    assert pv.chat_input_bar.winfo_manager() == ""
    assert pv.chat_overlay_stack.winfo_manager() == ""

    pv._note_user_activity()
    assert pv.chat_input_bar.winfo_manager() == "grid"
    assert pv.chat_overlay_stack.winfo_manager() == "grid"
    assert str(pv.chat_text.cget("cursor")) == "arrow"


def test_new_pinned_card_is_shown_briefly_while_idle(pv) -> None:
    _enter_fullscreen_with_chat(pv)
    _go_idle(pv)
    pv._handle_chat_event(_pinned("p2"))
    assert pv.chat_overlay_stack.winfo_manager() == "grid"
    pv._chat_cards_hold_until = 0.0
    pv._sync_idle_chrome()
    assert pv.chat_overlay_stack.winfo_manager() == ""


def test_draft_keeps_input_open_then_hides_without_losing_text(pv) -> None:
    _enter_fullscreen_with_chat(pv)
    pv.chat_input_entry.insert(0, "taslak")
    _go_idle(pv, 5.0)
    assert pv.chat_input_bar.winfo_manager() == "grid"
    _go_idle(pv, 30.0)
    assert pv.chat_input_bar.winfo_manager() == ""
    assert pv.chat_input_entry.get() == "taslak"


def test_state_card_hides_after_long_idle_and_returns_for_new_state(pv) -> None:
    _enter_fullscreen_with_chat(pv)
    pv._state_card_since = 0.0
    _go_idle(pv, 31.0)
    assert pv.overlay_card.winfo_manager() == ""
    pv._show_overlay("Başlık", "Açıklama", show_retry=True)
    assert pv.overlay_card.winfo_manager() == "place"


def test_theater_keeps_tabs_in_window_but_not_when_covering_screen(pv) -> None:
    pv._theater_mode = True
    pv._apply_pane_visibility()
    _go_idle(pv)
    assert pv.stream_tab_bar.winfo_manager() == "grid"
    assert pv.chat_input_bar.winfo_manager() == "grid"

    pv.app.is_app_fullscreen = True
    pv._apply_pane_visibility()
    pv._sync_idle_chrome()
    assert pv.stream_tab_bar.winfo_manager() == ""
    assert pv.chat_input_bar.winfo_manager() == ""

    pv.app.is_app_fullscreen = False
    pv._apply_pane_visibility()
    pv._sync_idle_chrome()
    assert pv.stream_tab_bar.winfo_manager() == "grid"
    assert pv.chat_input_bar.winfo_manager() == "grid"


def test_pointer_on_other_monitor_does_not_wake_controls(pv) -> None:
    _enter_fullscreen_with_chat(pv)
    _go_idle(pv)
    pv._pointer_in_app = lambda _x, _y: False  # type: ignore[method-assign]
    pv.winfo_pointerxy = lambda: (4000, 400)  # type: ignore[method-assign]
    pv._poll_fullscreen_pointer()
    assert pv._fs_controls_visible is False

    pv._pointer_in_app = lambda _x, _y: True  # type: ignore[method-assign]
    pv.winfo_pointerxy = lambda: (4100, 400)  # type: ignore[method-assign]
    pv._poll_fullscreen_pointer()
    assert pv._fs_controls_visible is True
    pv._stop_pointer_watch()
