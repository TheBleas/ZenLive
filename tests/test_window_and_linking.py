"""F11 uygulama tam ekranı, hesap bağlama rehberi, sağ tık menüsü ve ayar anahtarları testleri."""

from __future__ import annotations

import re
import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk
import pytest

from assets.logo_assets import get_menu_icon
from core.i18n import _TRANSLATIONS, get_language, set_language, t
from providers.base import ProviderApiError, ProviderAuthError
from providers.twitch_provider import TwitchProvider
from themes.theme_manager import ThemeManager
from ui.app import ZenLiveApp
from ui.player.fullscreen import _Win32FullscreenState
from ui.player.view import PlayerView
from ui.widgets import (
    AnimatedToggleSwitch,
    ConnectGuideDialog,
    attach_glow_hover,
    install_text_context_menu,
)


@pytest.fixture()
def root():
    window = ctk.CTk()
    window.geometry("320x200-0+0")
    window.update()
    lang = get_language()
    set_language("en")
    yield window
    set_language(lang)
    window.destroy()


def _fake_app(*, stream_fullscreen: bool = False, view: str = "player") -> SimpleNamespace:
    calls: list[str] = []
    helper = SimpleNamespace(active=False)
    helper.enter = lambda _w: (calls.append("enter"), setattr(helper, "active", True))
    helper.leave = lambda _w: (calls.append("leave"), setattr(helper, "active", False))
    player_view = SimpleNamespace(
        _fs_helper=SimpleNamespace(active=stream_fullscreen),
        exit_fullscreen=lambda: calls.append("stream_exit"),
        handle_keypress=lambda e: calls.append(f"player:{e.keysym}"),
    )
    app = SimpleNamespace(
        _closing=False,
        _player_view=player_view,
        _app_fs=helper,
        active_view_name=view,
        calls=calls,
        _persist_window_geometry=lambda: calls.append("save"),
    )
    type_ns = type("_App", (SimpleNamespace,), {"is_app_fullscreen": ZenLiveApp.is_app_fullscreen})
    app = type_ns(**vars(app))
    app.toggle_app_fullscreen = lambda: ZenLiveApp.toggle_app_fullscreen(app)
    return app


def _press(app: SimpleNamespace, keysym: str) -> None:
    ZenLiveApp._on_global_keypress(app, SimpleNamespace(keysym=keysym))


def test_f11_toggles_app_window_and_never_the_stream() -> None:
    app = _fake_app()
    _press(app, "F11")
    assert app.is_app_fullscreen is True
    assert app.calls == ["save", "enter"]
    _press(app, "F11")
    assert app.is_app_fullscreen is False
    assert app.calls == ["save", "enter", "leave"]

    # Diğer tuşlar oynatıcıya gider; F11 oynatıcıya hiç ulaşmaz
    _press(app, "f")
    assert app.calls[-1] == "player:f"

    # Yayın tam ekrandayken F11 yayını küçültür, uygulama penceresine dokunmaz
    app = _fake_app(stream_fullscreen=True)
    _press(app, "F11")
    assert app.calls == ["stream_exit"]

    # Oynatıcı dışındaki ekranlarda Esc uygulama tam ekranından çıkarır
    app = _fake_app(view="settings")
    _press(app, "Escape")
    assert app.calls == []
    _press(app, "F11")
    _press(app, "Escape")
    assert app.is_app_fullscreen is False

    source = PlayerView.handle_keypress.__code__
    assert "F11" not in source.co_consts


def test_stream_fullscreen_keeps_window_when_app_is_already_fullscreen() -> None:
    helper = _Win32FullscreenState()
    window = SimpleNamespace()  # Pencereye dokunulursa AttributeError verir
    helper.enter(window, keep_window=True)  # type: ignore[arg-type]
    assert helper.active is True
    helper.reapply_bounds(window)  # type: ignore[arg-type]
    helper.leave(window)  # type: ignore[arg-type]
    assert helper.active is False


def test_guide_texts_exist_in_every_language_with_same_placeholders() -> None:
    keys = [k for k in _TRANSLATIONS["en"] if k.startswith(("guide.", "menu."))]
    assert len(keys) == 17
    for lang, table in _TRANSLATIONS.items():
        for key in keys:
            assert table.get(key), (lang, key)
            fields = sorted(re.findall(r"{(\w+)}", table[key]))
            assert fields == sorted(re.findall(r"{(\w+)}", _TRANSLATIONS["en"][key])), (lang, key)


def test_connect_guide_switches_platform_and_starts_linking(root: ctk.CTk) -> None:
    started: list[str] = []
    dlg = ConnectGuideDialog(root, ThemeManager(), "kick", on_connect=started.append)
    try:

        def _texts(widget: tk.Misc) -> str:
            own = widget.cget("text") if isinstance(widget, ctk.CTkLabel) else ""
            return own + "".join(_texts(child) for child in widget.winfo_children())

        assert "session_token" in _texts(dlg.body)
        dlg.show_platform("twitch")
        text = _texts(dlg.body)
        assert "auth-token" in text and "session_token" not in text
        assert "{" not in text
        assert dlg.connect_btn is not None
        dlg.connect_btn.invoke()
        assert started == ["twitch"]
        assert not dlg.winfo_exists()
    finally:
        if dlg.winfo_exists():
            dlg.destroy()


def test_text_box_right_click_menu_offers_copy_and_paste(root: ctk.CTk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda *_a, **_kw: None)
    install_text_context_menu(root, ThemeManager())
    entry = ctk.CTkEntry(root)
    entry.pack()
    root.update()

    def _menu(widget: tk.Misc) -> dict[str, str]:
        widget.event_generate("<Button-3>", x=2, y=2)
        menu = root._text_context_menu  # type: ignore[attr-defined]
        return {menu.entrycget(i, "label"): str(menu.entrycget(i, "state")) for i in range(menu.index("end") + 1)}

    monkeypatch.setattr(tk.Entry, "clipboard_get", lambda *_a, **_kw: "xqc")
    assert _menu(entry._entry) == {"Cut": "disabled", "Copy": "disabled", "Paste": "normal", "Select all": "disabled"}

    entry.insert(0, "elraenn")
    entry._entry.selection_range(0, "end")
    states = _menu(entry._entry)
    assert states["Copy"] == states["Cut"] == states["Select all"] == "normal"

    # Gizli yazılan jeton panoya kopyalanamaz
    entry.configure(show="•")
    states = _menu(entry._entry)
    assert states["Copy"] == states["Cut"] == "disabled"
    assert states["Paste"] == "normal"


def test_menu_button_glows_without_a_frame(root: ctk.CTk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ui.widgets.animations_enabled", lambda: False)
    assert get_menu_icon("#FFFFFF", 22) is get_menu_icon("#FFFFFF", 22)
    assert get_menu_icon("#FFFFFF", 22, "#00FF00", 1.0) is not get_menu_icon("#FFFFFF", 22)
    drawn: list[float] = []
    button = ctk.CTkButton(root, text="")
    button.pack()
    root.update()
    redraw = attach_glow_hover(button, drawn.append)
    button._canvas.event_generate("<Enter>")
    assert drawn == [1.0]
    redraw()
    assert drawn == [1.0, 1.0]


def test_twitch_follow_query_prefers_persisted_operation_and_reports_reason() -> None:
    prov = TwitchProvider()
    prov._validate_oauth_token = lambda _t, timeout=8.0: (401, {})  # type: ignore[method-assign]
    node = {"id": "1", "login": "elraenn", "displayName": "Elraenn", "stream": None}
    follows = {"edges": [{"cursor": "c", "node": node}], "pageInfo": {"hasNextPage": False}}
    sent: list[bool] = []

    def _gql(persisted_ok: bool, inline_ok: bool):
        def _post(payload: dict, _token: str, timeout: float = 10.0):
            persisted = "query" not in payload
            sent.append(persisted)
            good = persisted_ok if persisted else inline_ok
            return 200, {"data": {"user" if persisted else "currentUser": {"id": "9", "follows": follows if good else None}}}

        return _post

    # Kalıcı sorgu yanıt verirse elle yazılmış sorguya gerek kalmaz
    prov._gql_post_auth = _gql(True, False)  # type: ignore[method-assign]
    channels = prov.get_followed_channels_with_session("tok", raise_on_error=True)
    assert [c.channel_slug for c in channels] == ["elraenn"]
    assert sent == [True]

    sent.clear()
    prov._gql_post_auth = _gql(False, True)  # type: ignore[method-assign]
    channels = prov.get_followed_channels_with_session("tok", raise_on_error=True)
    assert [c.channel_slug for c in channels] == ["elraenn"]
    assert sent == [True, False]

    # İkisi de boş dönerse jeton suçlanmaz, içe aktarma düğmesi önerilir
    prov._gql_post_auth = _gql(False, False)  # type: ignore[method-assign]
    with pytest.raises(ProviderApiError) as exc:
        prov.get_followed_channels_with_session("tok", raise_on_error=True)
    assert t("settings.follows.import") in str(exc.value)
    assert not isinstance(exc.value, ProviderAuthError)


def test_behavior_switch_type_is_shared_with_notifications() -> None:
    import inspect

    from ui.settings_view import SettingsView

    source = inspect.getsource(SettingsView._build_prefs_section)
    assert AnimatedToggleSwitch.__name__ in source
    assert "CTkSwitch" not in source


def test_player_labels_follow_the_interface_language():
    """Oynatıcı rozeti, yükleme yazısı ve klip düğmesi seçili arayüz dilini kullanır."""
    import re
    from pathlib import Path

    from core.i18n import LanguageManager

    manager = LanguageManager(initial_code="en")
    assert manager.t("controls.clip_label") == "Clip"
    assert manager.t("player.overlay.failed_title") == "Couldn't Open the Stream"
    manager.set_language("tr")
    assert manager.t("controls.clip_label") == "Klip"

    player_dir = Path(__file__).resolve().parents[1] / "ui" / "player"
    for name in ("tabs.py", "controls_bar.py", "view.py"):
        source = (player_dir / name).read_text(encoding="utf-8")
        assert not re.search(r'(?:badge|text)=f?"[^"{]*[A-Za-zÇĞİÖŞÜçğıöşü]{3}', source), name
