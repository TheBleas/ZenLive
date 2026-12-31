"""VOD sekmeleri, tıklama yönlendirmesi, bildirim listesi, artımlı güncelleme ve geçiş testleri."""

from __future__ import annotations

import threading
import time
import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk
import pytest
from PIL import Image

import ui.motion as motion
from auth.auth_service import AuthService
from core.i18n import LanguageManager
from core.models import ChannelInfo, PlatformMeta, UserPreferences, VodInfo
from providers.ws_client import ChatHandle
from themes.theme_manager import THEMES, ThemeManager
from ui.app import ZenLiveApp
from ui.home_view import HomeView
from ui.player.chat_pane import _overlay_card_colors
from ui.player.tabs import _tab_bar_colors
from ui.player.view import PlayerView
from ui.settings_view import SettingsView
from ui.widgets import AnimatedToggleSwitch, _render_switch_frame


def _luminance(color: str) -> float:
    def _lin(v: int) -> float:
        c = v / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _channel(slug: str, *, platform: str = "kick", live: bool = False, viewers: int = 0) -> ChannelInfo:
    return ChannelInfo(
        platform=platform,
        channel_slug=slug,
        display_name=slug.capitalize(),
        is_live=live,
        viewer_count=viewers,
    )


def _provider(pid: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        platform_meta=PlatformMeta(
            id=pid,
            display_name=name,
            accent_color="#53FC18" if pid == "kick" else "#9146FF",
            hover_color="#FFFFFF",
            soft_bg_color="#111111",
        ),
        get_vods=lambda _slug, limit=24, **_kw: [],
        resolve_emote_channel_id=lambda _ch: "",
        connect_chat=lambda *_a, **_kw: ChatHandle(threading.Event()),
    )


def _clear_image_caches() -> None:
    """Yok edilmiş Tk köküne bağlı görselleri önbellekten atar."""
    from assets import logo_assets
    from assets.media_cache import get_media_cache

    logo_assets._ctk_image_cache.clear()
    media = get_media_cache()
    media._ctk_cache.clear()
    media._emote_photo_cache.clear()


@pytest.fixture()
def root():
    _clear_image_caches()
    win = ctk.CTk()
    win.withdraw()
    win.geometry("1280x760+-2400+-2400")
    try:
        yield win
    finally:
        _clear_image_caches()
        win.destroy()


@pytest.fixture()
def player(root, db):
    container = ctk.CTkFrame(root, corner_radius=0)
    container.pack(fill="both", expand=True)
    container.grid_rowconfigure(0, weight=1)
    container.grid_columnconfigure(0, weight=1)
    kick = _provider("kick", "Kick")
    root.theme_manager = ThemeManager("oled_black")
    root.language_manager = LanguageManager("en")
    root.current_user = AuthService(db).ensure_default_workspace()
    root.current_prefs = UserPreferences(user_id=root.current_user.id, chat_open=True)
    root.channels = []
    root.linked_accounts = {}
    root.db = db
    root.registry = SimpleNamespace(all=lambda: [kick], get=lambda pid: kick if pid == "kick" else None)
    root.view_container = container
    root.toast = SimpleNamespace(show=lambda *_a, **_kw: None)
    root.topbar = SimpleNamespace(set_navigation_state=lambda *_a, **_kw: None)
    root.active_view_name = "player"
    root.active_platform_id = "kick"
    root.run_bg = lambda _fn, name="": None
    root.call_ui = lambda fn: fn()
    root.set_chrome_visible = lambda **_kw: None
    root.update_window_title = lambda **_kw: None
    root.get_kick_session_token = lambda: ""
    root.get_twitch_session_token = lambda: ""
    root.save_user_preferences = lambda *_a, **_kw: None

    pv = PlayerView(container, root)
    pv.grid(row=0, column=0, sticky="nsew")
    pv._restored_tabs_for_user_id = root.current_user.id
    pv.started = []
    pv._start_tab_playback = lambda tab, **kw: pv.started.append((tab.tab_id, kw.get("is_active")))
    root.update_idletasks()
    return pv


def _settings_app(db, channels: list[ChannelInfo]) -> SimpleNamespace:
    tm = ThemeManager("oled_black")
    ws = AuthService(db).ensure_default_workspace()
    return SimpleNamespace(
        theme_manager=tm,
        language_manager=LanguageManager("en"),
        current_user=ws,
        current_prefs=UserPreferences(user_id=ws.id),
        linked_accounts={},
        db=db,
        registry=SimpleNamespace(all=lambda: [_provider("kick", "Kick"), _provider("twitch", "Twitch")]),
        channels=channels,
        open_platform=lambda _pid: None,
        open_kick_follow_import=lambda: None,
        open_twitch_follow_import=lambda: None,
        get_kick_session_token=lambda: "",
        get_twitch_session_token=lambda: "",
        save_user_preferences=lambda *_a, **_kw: None,
        reload_channels_from_db=lambda: [],
        trigger_refresh=lambda **_kw: None,
        set_user_theme=lambda tid: tm.set_theme(tid),
        set_ui_language=lambda _code: None,
        toast=SimpleNamespace(show=lambda *_a, **_kw: None),
    )


def _finish_rows(root, view: SettingsView) -> None:
    deadline = time.monotonic() + 10.0
    while view._notif_chunk_after_id is not None and time.monotonic() < deadline:
        root.update()
    assert view._notif_chunk_after_id is None


def _row_keys(view: SettingsView, platform: str) -> list[str]:
    rows = sorted(view._notif_rows[platform], key=lambda r: int(r["row"].place_info()["y"]))
    return [r["channel_key"] for r in rows]


# --------------------------------------------------------------------------- sekmeler


def test_left_click_replaces_active_tab_and_middle_click_opens_background_tab(player) -> None:
    pv = player
    live, other, offline = _channel("live", live=True), _channel("other", live=True), _channel("offline")

    pv.play_channel(live)
    assert [t.tab_id for t in pv._stream_tabs] == ["live:kick:live"]

    pv.open_channel_vods(offline)
    assert [t.tab_id for t in pv._stream_tabs] == ["vods:kick:offline"]
    assert pv._active_tab_id == "vods:kick:offline"
    assert pv._vod_panel_open is True

    pv.play_channel(live)
    assert [t.tab_id for t in pv._stream_tabs] == ["live:kick:live"]
    assert pv._vod_panel_open is False

    pv.open_channel_vods_in_new_tab(offline)
    pv.open_channel_in_new_tab(other)
    assert [t.tab_id for t in pv._stream_tabs] == ["live:kick:live", "vods:kick:offline", "live:kick:other"]
    assert pv._active_tab_id == "live:kick:live"
    assert pv._vod_panel_open is False


def test_left_click_on_already_open_channel_switches_without_duplicate(player) -> None:
    pv = player
    first, second = _channel("first", live=True), _channel("second", live=True)
    pv.play_channel(first)
    pv.open_channel_in_new_tab(second)
    next(t for t in pv._stream_tabs if t.tab_id == "live:kick:second").started = True

    pv.play_channel(second)

    assert [t.tab_id for t in pv._stream_tabs] == ["live:kick:first", "live:kick:second"]
    assert pv._active_tab_id == "live:kick:second"


def test_vod_list_tab_switches_closes_and_survives_restart(player, db) -> None:
    pv = player
    live, offline = _channel("live", live=True), _channel("offline")
    pv.play_channel(live)
    pv.open_channel_vods_in_new_tab(offline)

    pv.switch_stream_tab("vods:kick:offline")
    assert pv.vod_panel.winfo_manager() == "grid"
    pv.switch_stream_tab("live:kick:live")
    assert pv.vod_panel.winfo_manager() == ""

    pv._persist_stream_tabs(sync=True)
    pv._stream_tabs.clear()
    pv._active_tab_id = ""
    pv._restored_tabs_for_user_id = None
    pv._restore_saved_stream_tabs_if_needed()
    restored = {t.tab_id: t for t in pv._stream_tabs}
    assert restored["vods:kick:offline"].is_vod_list is True

    pv.close_stream_tab("vods:kick:offline")
    assert "vods:kick:offline" not in [t.tab_id for t in pv._stream_tabs]


def test_sidebar_clicks_are_routed_by_button_and_area(player) -> None:
    pv = player
    sidebar = pv.sb_channel_list
    calls: list[tuple[str, str]] = []
    for attr, label in (
        ("_on_play_channel", "play"),
        ("_on_open_vods", "vods"),
        ("_on_open_new_tab", "play_new"),
        ("_on_open_vods_new_tab", "vods_new"),
    ):
        assert hasattr(sidebar, attr), attr
        setattr(sidebar, attr, lambda ch, lb=label: calls.append((lb, ch.channel_slug)))
    sidebar._channels = [_channel("live", live=True), _channel("offline")]

    for idx, on_name in ((0, False), (0, True), (1, False)):
        sidebar._hit_test = lambda _x, _y, r=(idx, on_name, False): r
        event = SimpleNamespace(x=1, y=1, x_root=1, y_root=1)
        sidebar._on_left_click(event)
        sidebar._on_middle_click(event)

    assert calls == [
        ("play", "live"),
        ("play_new", "live"),
        ("vods", "live"),
        ("vods_new", "live"),
        ("vods", "offline"),
        ("vods_new", "offline"),
    ]


def test_vod_header_fits_its_content_and_has_no_url_box(player, root) -> None:
    pv = player
    pv.open_channel_vods(_channel("offline"))
    root.update_idletasks()
    panel = pv.vod_panel
    scale = max(1.0, panel._get_widget_scaling())

    needed = panel.ch_name_lbl.winfo_reqheight() + panel.ch_sub_lbl.winfo_reqheight()
    assert needed <= panel.header.winfo_reqheight() <= 96 * scale
    for removed in ("url_entry", "open_url_btn", "close_btn"):
        assert not hasattr(panel, removed)


# --------------------------------------------------------------------------- renkler


@pytest.mark.parametrize("theme_id", list(THEMES))
def test_tab_and_chat_card_colors_stay_readable_in_every_theme(theme_id: str) -> None:
    palette = THEMES[theme_id]
    tabs = _tab_bar_colors(palette)
    assert tabs["box"].upper() != "#000000"
    assert tabs["box"].upper() != palette.topbar.upper()
    active, idle = _contrast(tabs["active_text"], tabs["box"]), _contrast(tabs["idle_text"], tabs["box"])
    assert active >= 7.0
    assert idle >= 3.0
    assert active > idle * 1.5

    card = _overlay_card_colors(palette)
    assert _contrast(palette.text_primary, card["card_bg"]) >= 7.0
    assert card["card_bg"].upper() != palette.chat_bg.upper()
    assert card["card_border"].upper() != card["card_bg"].upper()


# --------------------------------------------------------------------------- bildirimler


def test_repeated_refresh_does_not_cut_off_kick_rows(root, db, monkeypatch) -> None:
    channels = [_channel(f"{plat}{i:03d}", platform=plat) for i in range(70) for plat in ("kick", "twitch")]
    view = SettingsView(root, _settings_app(db, channels))
    view.select_tab("notifications")
    # Aynı veriyle gelen ikinci çağrı, süren çizimi iptal edip listeyi yarım bırakmamalı
    for _ in range(3):
        view._rebuild_notifications_lists(channels)
        root.update_idletasks()
    _finish_rows(root, view)

    for plat in ("kick", "twitch"):
        first, last = view._notif_visible_range(plat)
        assert first == 0 and last >= 12
        assert _row_keys(view, plat) == [f"{plat}:{plat}{i:03d}" for i in range(last)]
        assert "70/70" in view._notif_col_refs[plat]["count_lbl"].cget("text")

    # Listenin sonuna kaydırınca oradaki satırlar kurulur, uzakta kalanlar bırakılır
    monkeypatch.setattr(view, "_notif_visible_range", lambda _plat: (58, 70))
    view._sync_notif_viewport()
    _finish_rows(root, view)
    for plat in ("kick", "twitch"):
        assert _row_keys(view, plat) == [f"{plat}:{plat}{i:03d}" for i in range(58, 70)]


def test_bulk_mute_covers_rows_that_are_not_rendered(root, db) -> None:
    channels = [_channel(f"c{i:03d}") for i in range(60)]
    app = _settings_app(db, channels)
    view = SettingsView(root, app)
    view.select_tab("notifications")
    _finish_rows(root, view)
    assert len(view._notif_rows["kick"]) < 60

    view._toggle_platform_notifications("kick")
    assert len(app.current_prefs.extra["muted_notif_channels"]) == 60
    assert not any(r["switch"].get() for r in view._notif_rows["kick"])


def test_notification_rows_follow_added_removed_and_live_channels(root, db) -> None:
    a, b, c = _channel("a"), _channel("b"), _channel("c")
    app = _settings_app(db, [a, b, c])
    app.current_prefs.extra["muted_notif_channels"] = ["kick:b"]
    view = SettingsView(root, app)
    view.select_tab("notifications")
    _finish_rows(root, view)
    before = {r["channel_key"]: r["row"] for r in view._notif_rows["kick"]}
    assert {r["channel_key"]: r["switch"].get() for r in view._notif_rows["kick"]} == {
        "kick:a": True,
        "kick:b": False,
        "kick:c": True,
    }

    view.select_tab("general")
    view.on_channels_updated([a, _channel("c", live=True), _channel("d")])
    _finish_rows(root, view)

    assert _row_keys(view, "kick") == ["kick:c", "kick:a", "kick:d"]
    after = {r["channel_key"]: r for r in view._notif_rows["kick"]}
    assert after["kick:a"]["row"] is before["kick:a"]
    assert after["kick:c"]["row"] is before["kick:c"]
    assert after["kick:c"]["row"].is_live is True
    assert after["kick:a"]["row"].is_live is False
    assert after["kick:d"]["row"].get_name() == "D"
    assert not before["kick:b"].winfo_exists()

    view.on_channels_updated([])
    assert view._notif_rows["kick"] == []
    assert view._notif_col_refs["kick"]["empty_lbl"].winfo_exists()


class _ChannelOwner:
    """ZenLiveApp'in kanal yöntemlerini pencere açmadan çalıştırır."""

    remove_channel = ZenLiveApp.remove_channel
    reload_channels_from_db = ZenLiveApp.reload_channels_from_db
    prune_muted_channels = ZenLiveApp.prune_muted_channels
    _muted_channel_keys = ZenLiveApp._muted_channel_keys
    _drop_muted_channels = ZenLiveApp._drop_muted_channels

    def __init__(self, db) -> None:
        self.db = db
        self.current_user = AuthService(db).ensure_default_workspace()
        self.current_prefs = db.get_or_create_preferences(self.current_user.id)
        self.channels: list[ChannelInfo] = []
        self._removed_channel_ts: dict[str, float] = {}
        self.broadcasts: list[list[str]] = []

    def save_user_preferences(self, prefs, sync_player: bool = True) -> None:
        assert sync_player is False
        self.db.save_preferences(prefs)

    def _broadcast_channels_updated(self, channels) -> None:
        self.broadcasts.append(sorted(c.key.lower() for c in channels))


def _add(owner: _ChannelOwner, platform: str, slug: str) -> None:
    owner.db.add_manual_channel(
        user_id=owner.current_user.id, platform=platform, channel_slug=slug, display_name=slug, source="manual"
    )


def test_removing_a_channel_clears_its_mute_entry_and_notifies_views(db) -> None:
    owner = _ChannelOwner(db)
    for slug in ("one", "two"):
        _add(owner, "kick", slug)
    owner.reload_channels_from_db()
    owner.current_prefs.extra["muted_notif_channels"] = ["kick:one", "kick:two"]

    owner.remove_channel(next(c for c in owner.channels if c.channel_slug == "one"))

    assert owner.broadcasts[-1] == ["kick:two"]
    saved = db.get_or_create_preferences(owner.current_user.id)
    assert saved.extra["muted_notif_channels"] == ["kick:two"]
    assert "kick:one" in owner._removed_channel_ts

    _add(owner, "kick", "one")
    owner.reload_channels_from_db()
    assert "kick:one" not in owner._removed_channel_ts


def test_prune_only_touches_the_cleared_platform(db) -> None:
    owner = _ChannelOwner(db)
    _add(owner, "kick", "kept")
    owner.reload_channels_from_db()
    owner.current_prefs.extra["muted_notif_channels"] = ["kick:kept", "kick:gone", "twitch:gone"]

    owner.prune_muted_channels("kick")

    assert owner.current_prefs.extra["muted_notif_channels"] == ["kick:kept", "twitch:gone"]


# --------------------------------------------------------------------------- artımlı güncelleme


def test_sidebar_poll_redraws_only_changed_rows(player, root) -> None:
    sidebar = player.sb_channel_list
    sidebar.canvas.winfo_width = lambda: 240
    sidebar.canvas.winfo_height = lambda: 600
    channels = [_channel(f"c{i}", live=True, viewers=100 - i) for i in range(5)]
    player.refresh_channels(channels)
    root.update_idletasks()
    assert len(sidebar._rendered_rows) == 5

    resets: list[bool] = []
    created: list[int] = []
    sync, create = sidebar._sync_viewport, sidebar._create_row_items
    sidebar._sync_viewport = lambda *, full_reset=False: (resets.append(full_reset), sync(full_reset=full_reset))

    def _spy(*args, **kwargs):
        created.append(args[0] if args else kwargs["idx"])
        return create(*args, **kwargs)

    sidebar._create_row_items = _spy
    updated = [_channel(f"c{i}", live=True, viewers=(7 if i == 2 else 100 - i)) for i in range(5)]
    sidebar.set_data(sidebar._platform_id, updated, "", sidebar._palette)

    assert resets == [False]
    assert len(created) == 1
    assert len(sidebar._rendered_rows) == 5


def test_home_card_shows_live_count_without_saved_total(root, db) -> None:
    channels = [_channel("x", live=True), _channel("y"), _channel("z")]
    home = HomeView(root, _settings_app(db, channels))
    home.refresh_content(channels)
    card = home._hero_cards["kick"]

    assert "1" in card.live_lbl.cget("text")
    assert "3" not in card.live_lbl.cget("text") + card.account_lbl.cget("text")
    assert card.account_lbl.winfo_manager() == ""
    assert int(card.live_pill.grid_info()["row"]) == 1

    def _tree(widget):
        yield widget
        for child in widget.winfo_children():
            yield from _tree(child)

    assert not any(isinstance(w, ctk.CTkButton) for w in _tree(card))

    restyled: list[str] = []
    card.apply_theme = lambda palette: restyled.append(palette.id)
    home.refresh_content([_channel("x", live=True), _channel("y", live=True), _channel("z")])
    assert "2" in card.live_lbl.cget("text")
    assert restyled == []


# --------------------------------------------------------------------------- anahtar ve geçişler


def test_switch_frame_is_antialiased_and_scales_with_dpi(root) -> None:
    frame = _render_switch_frame(66, 36, "#000000", "#FFFFFF", "#000000", 0.0, 0.0)
    assert frame.size == (66, 36)
    levels = {frame.getpixel((x, y))[0] for x in range(18) for y in range(18)}
    assert len([v for v in levels if 0 < v < 255]) >= 8

    plain = _render_switch_frame(66, 36, "#000000", "#202020", "#FFFFFF", 0.5, 0.0)
    squashed = _render_switch_frame(66, 36, "#000000", "#202020", "#FFFFFF", 0.5, 1.0)

    def _thumb_width(img) -> int:
        return sum(1 for x in range(66) if img.getpixel((x, 18))[0] > 140)

    assert _thumb_width(squashed) > _thumb_width(plain) + 4

    seen: list[bool] = []
    switch = AnimatedToggleSwitch(root, value=False, command=seen.append)
    switch.toggle()
    assert switch.get() is True and seen == [True]
    assert switch._progress == 1.0  # Görünmeyen anahtar animasyonsuz son konumuna gider


def test_transition_runs_change_once_and_skips_overlay_when_disabled(root, monkeypatch) -> None:
    monkeypatch.setattr(motion, "animations_enabled", lambda: False)
    transition = motion.ScreenTransition(root)
    calls: list[str] = []

    assert transition.fade(root, lambda: calls.append("fade") or "ok") == "ok"
    transition.wipe(root, lambda: calls.append("wipe"), origin=(5, 5))

    assert calls == ["fade", "wipe"]
    assert transition.is_running is False


def test_transition_overlay_is_removed_when_change_fails(root, monkeypatch) -> None:
    transition = motion.ScreenTransition(root)

    def _fake_overlay(_region):
        transition._overlay = tk.Toplevel(root)
        transition._overlay.withdraw()
        return 0, 0, 100, 100

    monkeypatch.setattr(transition, "_show_overlay", _fake_overlay)
    with pytest.raises(RuntimeError):
        transition.fade(root, lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert transition.is_running is False

    # İç içe geçiş tek katman kullanır ve sonunda katman kalkar
    order: list[str] = []
    transition.fade(root, lambda: transition.fade(root, lambda: order.append("inner")), duration_ms=30)
    assert order == ["inner"] and transition.is_running
    deadline = time.monotonic() + 3.0
    while transition.is_running and time.monotonic() < deadline:
        root.update()
    assert transition.is_running is False


@pytest.mark.parametrize("ease", [motion.ease_out, motion.ease_in_out])
def test_easing_is_monotonic_and_bounded(ease) -> None:
    values = [ease(i / 20) for i in range(-2, 23)]
    assert values[0] == 0.0 and values[-1] == pytest.approx(1.0)
    assert values == sorted(values)


def test_hidden_view_applies_theme_when_shown_again(root, db) -> None:
    app = _settings_app(db, [])
    home = HomeView(root, app)
    home.grid(row=0, column=0)
    home.grid_remove()

    app.theme_manager.set_theme("soft_light")
    assert home.cget("fg_color") != THEMES["soft_light"].bg
    home.sync_theme()
    assert home.cget("fg_color") == THEMES["soft_light"].bg

    view = SettingsView(root, app)
    view.select_tab("notifications")
    view.grid(row=0, column=0)
    app.theme_manager.set_theme("forest_night")
    assert view.follows_card.cget("fg_color") != THEMES["forest_night"].card
    view.select_tab("general")
    assert view.follows_card.cget("fg_color") == THEMES["forest_night"].card


@pytest.mark.parametrize("theme_id", ["soft_light", "sandstone"])
def test_light_theme_switch_never_hides_the_window(root, monkeypatch, theme_id: str) -> None:
    manager = ThemeManager("oled_black")
    root.deiconify()
    root.update()
    hidden: list[str] = []
    monkeypatch.setattr(tk.Wm, "wm_withdraw", lambda self: hidden.append(str(self)))
    monkeypatch.setattr(tk.Wm, "withdraw", lambda self: hidden.append(str(self)))

    manager.set_theme(theme_id)
    assert ctk.get_appearance_mode() == "Light"
    manager.set_theme("oled_black")

    assert ctk.get_appearance_mode() == "Dark"
    assert hidden == []
    assert root.state() == "normal"
    assert ctk.CTk._deactivate_windows_window_header_manipulation is False


def _pump_until(root, done, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not done() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.002)
    assert done()


def test_general_sections_start_closed_and_open_under_their_header(root, db) -> None:
    app = _settings_app(db, [])
    app.current_prefs.boost = 150
    app.current_prefs.extra["upscale_profile"] = "sharp"
    view = SettingsView(root, app)
    view.pack(fill="both", expand=True)
    root.deiconify()
    _pump_until(root, lambda: view._last_layout_mode != "" and view._resize_after_id is None)

    sections = view._sections
    assert list(sections) == ["follows", "player", "monitor", "prefs"]
    assert all(not s.is_open and s.content_height == 1 for s in sections.values())

    # Hiç açılmamış bölüm, başka bir tercih yazılırken kayıtlı değerini kaybetmez
    view._persist_settings_from_controls()
    assert app.current_prefs.boost == 150
    assert app.current_prefs.extra["upscale_profile"] == "sharp"

    # Bölüm tek adımda, bütün denetimleri kurulmuş olarak açılır; hareketi ekran görüntüsü katmanı verir
    slides: list[dict] = []

    class _Transition:
        is_running = False

        def slide(self, region, change, **kwargs):
            closed_h = player.winfo_height()
            change()
            root.update()
            slides.append({"cut": kwargs["cut"], "distance": kwargs["distance"](), "closed_h": closed_h})

    app.transition = _Transition()
    app._player_view = None
    player = sections["player"]
    closed_h = player.winfo_height()
    player.toggle()
    assert player.is_open and player.is_built and view.boost_seg.get() == "150%"
    assert player._clip.winfo_height() == player.content_height == player.body.winfo_reqheight() > 50
    assert not sections["prefs"].is_open

    player.toggle()
    assert player._clip.winfo_height() == 1 and player.winfo_height() == closed_h
    opened, closed = slides
    assert opened["distance"] == -closed["distance"] > 50
    # Kesme çizgisi iki yönde de aynı yerdedir: kapalı kartın alt köşelerinin başladığı satır
    assert opened["cut"] == closed["cut"]
    top = player.winfo_rooty() - view.scroll._parent_canvas.winfo_rooty()
    assert top < opened["cut"] < top + closed_h


@pytest.mark.parametrize(("distance", "first", "last"), [(120, 80, 200), (-120, 200, 80), (900, 80, 300)])
def test_section_slide_moves_only_the_content_below_the_cut(root, monkeypatch, distance, first, last) -> None:
    transition = motion.ScreenTransition(root)

    def _fake_overlay(_region):
        overlay = tk.Toplevel(root)
        overlay.withdraw()
        transition._overlay = overlay
        transition._canvas = tk.Canvas(overlay, width=400, height=300)
        transition._shot = Image.new("RGB", (400, 300), "#112233")
        return 0, 0, 400, 300

    monkeypatch.setattr(transition, "_show_overlay", _fake_overlay)
    changed: list[bool] = []
    transition.slide(root, lambda: changed.append(True), cut=80, distance=lambda: distance, duration_ms=60)
    assert changed == [True]

    positions: list[float] = []
    deadline = time.monotonic() + 3.0
    while transition.is_running and time.monotonic() < deadline:
        root.update()
        canvas = transition._canvas
        if canvas is not None and canvas.coords("lower"):
            positions.append(canvas.coords("lower")[1])
    assert transition.is_running is False
    assert positions == sorted(positions, reverse=distance < 0)
    assert abs(positions[0] - first) < abs(last - first)
    assert min(first, last) <= min(positions) and max(positions) <= max(first, last)


def test_hidden_tabs_wait_outside_and_page_height_follows_the_visible_one(root, db) -> None:
    view = SettingsView(root, _settings_app(db, []))
    view.pack(fill="both", expand=True)
    root.update()

    view.select_tab("themes")
    root.update()
    assert view.themes_pane.winfo_x() == 0 and view.general_pane.winfo_x() < -1000
    assert view.tab_holder.winfo_height() == view.themes_pane.winfo_reqheight()
    view.select_tab("general")
    root.update()
    assert view.general_pane.winfo_x() == 0 and view.themes_pane.winfo_x() < -1000
    assert view.themes_pane.winfo_manager() == "place"
    assert view.tab_holder.winfo_height() == view.general_pane.winfo_reqheight()


def test_warm_up_builds_closed_parts_without_opening_them(root, db, monkeypatch) -> None:
    monkeypatch.setattr(SettingsView, "_WARM_UP_DELAY_MS", 1)
    monkeypatch.setattr(SettingsView, "_WARM_UP_STEP_MS", 1)
    view = SettingsView(root, _settings_app(db, []))
    view.pack(fill="both", expand=True)
    root.deiconify()
    _pump_until(root, lambda: view._themes_built and view._language_built, timeout=15.0)

    assert all(s.is_built and not s.is_open for s in view._sections.values())
    assert view._active_tab == "general"
    assert set(view._theme_cards) == set(THEMES)


def test_parked_settings_view_defers_theme_until_shown(root, db) -> None:
    app = _settings_app(db, [])
    view = SettingsView(root, app)
    view.show_view()
    root.update()
    view.park_view()
    root.update()
    assert view.is_parked and view.winfo_x() < -1000

    app.theme_manager.set_theme("sandstone")
    assert view.cget("fg_color") != THEMES["sandstone"].bg
    view.show_view()
    view.sync_theme()
    root.update()
    assert view.winfo_x() == 0 and view.winfo_width() == root.winfo_width()
    assert view.cget("fg_color") == THEMES["sandstone"].bg


def test_emote_picker_background_follows_every_theme(player, root) -> None:
    for theme_id, palette in THEMES.items():
        root.theme_manager.set_theme(theme_id)
        player._apply_chat_composer_theme(palette)
        card_bg = _overlay_card_colors(palette)["card_bg"]
        assert str(player.chat_emote_scroll._parent_canvas.cget("bg")).lower() == card_bg.lower()
        assert str(tk.Frame.cget(player.chat_emote_scroll, "bg")).lower() == card_bg.lower()


def test_add_channel_box_slides_in_from_the_left_under_the_add_button(player, root, monkeypatch) -> None:
    monkeypatch.setattr("ui.player.sidebar_list.animations_enabled", lambda: True)
    root.deiconify()
    root.update()
    offsets: list[float] = []
    place = player.sb_add_drawer.place
    monkeypatch.setattr(player.sb_add_drawer, "place", lambda **kw: (offsets.append(kw["relx"]), place(**kw)))
    list_y = player.sb_live_pane.winfo_y()

    player.sb_add_btn.invoke()
    _pump_until(root, lambda: player._add_drawer_p == 1.0)
    root.update()
    drawer = player.sb_add_drawer
    assert offsets[0] < offsets[-1] == 0.0 and offsets == sorted(offsets)
    # Kutu + düğmesinin hemen altındaki sekme satırını örter; kanal listesi yerinden oynamaz
    button_bottom = player.sb_add_btn.winfo_rooty() + player.sb_add_btn.winfo_height()
    assert 0 <= drawer.winfo_rooty() - button_bottom <= 16
    assert abs(drawer.winfo_y() - player.sb_tab_bar.winfo_y()) <= 1
    assert drawer.winfo_y() + drawer.winfo_height() >= player.sb_tab_bar.winfo_y() + player.sb_tab_bar.winfo_height()
    assert player.sb_live_pane.winfo_y() == list_y

    player.sb_add_btn.invoke()
    _pump_until(root, lambda: drawer.winfo_manager() == "")


def test_vod_result_for_replaced_tab_is_ignored(player) -> None:
    pv = player
    pv.open_channel_vods(_channel("offline"))
    tab = pv._stream_tabs[0]
    stale_seq = tab.vod_items_seq
    pv.open_channel_vods(_channel("another"))
    vod = VodInfo(platform="kick", vod_id="1", channel_slug="offline", title="Old", url="x")

    pv._on_vods_fetched_ui("vods:kick:offline", stale_seq, [vod])

    assert pv._stream_tabs[0].tab_id == "vods:kick:another"
    assert pv._stream_tabs[0].vod_items != [vod]
