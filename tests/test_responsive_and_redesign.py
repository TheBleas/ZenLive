"""Yeniden tasarım regresyon testleri: auth temizliği, logolar, DPI/responsive, açılış canlılık kontrolü ve + kutusu."""

from __future__ import annotations

import importlib
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import customtkinter as ctk
import pytest
from PIL import Image

from assets.logo_assets import (
    get_avatar_placeholder,
    get_back_arrow_icon,
    get_close_x_icon,
    get_eye_icon,
    get_gear_icon,
    get_info_icon,
    get_plus_icon,
    get_stop_screen_icon,
)
from auth.auth_service import AuthService
from auth.security import protect_secret
from core.config import ASSETS_DIR
from core.display import compute_responsive_window_bounds, scaled_tk_font_px
from core.i18n import (
    _TRANSLATIONS,
    DEFAULT_LANGUAGE,
    LANGUAGE_TAB_TITLE,
    SUPPORTED_LANGUAGE_CODES,
    SUPPORTED_LANGUAGES,
    LanguageManager,
    get_language,
    set_language,
    t,
)
from core.models import ChannelInfo, PlatformMeta, UserPreferences
from core.poller import LivePoller
from providers.base import BasePlatformProvider, ProviderApiError, ProviderAuthError
from providers.twitch_provider import TwitchProvider
from themes.theme_manager import ThemeManager
from ui.home_view import HomeView
from ui.player.sidebar_list import _SidebarChannelList, _SidebarMixin
from ui.player.tabs import _StreamTab
from ui.player.view import PlayerView
from ui.settings_view import SettingsView
from ui.topbar import TopBar
from ui.widgets import (
    InfoIconButton,
    KickFollowImportDialog,
    TwitchFollowImportDialog,
    looks_like_script_or_code,
    parse_kick_follow_import,
    parse_twitch_follow_import,
)


def test_google_auth_and_profile_modules_removed() -> None:
    root_dir = Path(__file__).resolve().parent.parent
    assert not (root_dir / "auth" / "google_oauth.py").exists()
    assert not (root_dir / "ui" / "auth_view.py").exists()
    assert not (root_dir / "ui" / "profile_view.py").exists()

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("auth.google_oauth")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("ui.auth_view")


def test_window_logo_and_gear_plus_icons() -> None:
    png_path = os.path.join(ASSETS_DIR, "zenlive_logo.png")
    ico_path = os.path.join(ASSETS_DIR, "zenlive.ico")
    assert os.path.isfile(png_path)
    assert os.path.isfile(ico_path)

    with Image.open(png_path) as im:
        assert im.size == (256, 256)
        # Beyaz/gri fasetli elmas logosu doğrulanmalı (mavi kare değil)
        r, g, b, a = im.convert("RGBA").getpixel((128, 128))
        assert a > 200
        assert abs(r - b) < 20 and r >= 170

    with Image.open(ico_path) as ico:
        sizes = ico.info.get("sizes") or set()
        assert {(16, 16), (32, 32), (48, 48), (256, 256)}.issubset(sizes)

    gear = get_gear_icon("#D1D5DB", size=22)
    gear_glow = get_gear_icon("#FFFFFF", size=26, glow_color="#60A5FA", glow_alpha=1.0)
    assert gear.cget("size") == (22, 22)
    assert gear_glow.cget("size") == (26, 26)

    plus_idle = get_plus_icon("#FFFFFF", size=16, glow_alpha=0.0)
    plus_glow = get_plus_icon("#FFFFFF", size=20, glow_color="#60A5FA", glow_alpha=1.0)
    assert plus_idle.cget("size") == (16, 16)
    assert plus_glow.cget("size") == (20, 20)


@pytest.mark.parametrize(
    "work_w,work_h",
    [
        (1280, 672),   # 14" 1080p @ 150% DPI
        (1280, 752),   # 14" 2.8K @ 225% DPI
        (1097, 577),   # 14" 1080p @ 175% DPI
        (2560, 1400),  # 27" 2K @ 100% DPI
    ],
)
def test_responsive_window_bounds_fit_all_monitors(work_w: int, work_h: int) -> None:
    min_w, min_h, init_w, init_h = compute_responsive_window_bounds(work_w, work_h)
    assert min_w < work_w
    assert min_h < work_h
    assert min_w <= init_w <= work_w
    assert min_h <= init_h <= work_h


def test_poller_checks_live_status_before_slow_follow_sync(db) -> None:
    ws = AuthService(db).ensure_default_workspace()
    db.add_manual_channel(ws.id, "twitch", "livech", "LiveCh")
    db.upsert_linked_account(
        user_id=ws.id,
        platform="twitch",
        platform_user_id="1",
        platform_username="u",
        display_name="U",
        access_token="tok",
        link_method="oauth",
    )

    events: list[str] = []
    live_done = threading.Event()
    allow_follow_finish = threading.Event()

    class _MockProvider(BasePlatformProvider):
        @property
        def platform_meta(self) -> PlatformMeta:
            return PlatformMeta(
                id="twitch",
                display_name="Twitch",
                accent_color="#9146FF",
                hover_color="#772CE8",
                soft_bg_color="#1F1633",
            )

        def authenticate(self, **kwargs):
            raise NotImplementedError

        def get_followed_channels(self, linked_account=None, **_kwargs):
            events.append("follow_sync_start")
            allow_follow_finish.wait(timeout=2.0)
            events.append("follow_sync_end")
            return []

        def get_live_streams(self, channels, **_kwargs):
            events.append("live_check")
            out = []
            for ch in channels:
                out.append(
                    ChannelInfo(
                        platform=ch.platform,
                        channel_slug=ch.channel_slug,
                        display_name=ch.display_name,
                        is_live=True,
                        viewer_count=420,
                        category="Just Chatting",
                        last_checked_at=time.time(),
                    )
                )
            return out

        def get_stream_url(self, channel_slug: str, quality: str = "best"):
            raise NotImplementedError

        def get_vods(self, channel_slug: str, limit: int = 20):
            return []

        def connect_chat(self, channel, on_message, on_status=None):
            raise NotImplementedError

    registry = SimpleNamespace(get=lambda pid: _MockProvider() if pid == "twitch" else None)

    def _on_update(chs: list[ChannelInfo]) -> None:
        if any(c.is_live for c in chs):
            live_done.set()

    poller = LivePoller(db=db, registry=registry, poll_interval=30.0, on_update=_on_update)
    poller.set_user(ws.id)
    poller.start()
    try:
        poller.refresh_now(sync_follows=True)
        # Canlılık sonucu yavaş follow-sync bitmeden gelmiş olmalı
        assert live_done.wait(timeout=2.0)
        assert events[0] == "live_check"
    finally:
        allow_follow_finish.set()
        poller.stop(timeout=2.0)


def test_topbar_settings_gear_and_sidebar_add_drawer(db) -> None:
    root = ctk.CTk()
    root.withdraw()
    root.geometry("1100x700+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        ws = AuthService(db).ensure_default_workspace()
        settings_calls: list[str] = []
        reloaded: list[bool] = []
        toasts: list[str] = []

        class _DummyProvider:
            platform_meta = PlatformMeta(
                id="twitch",
                display_name="Twitch",
                accent_color="#9146FF",
                hover_color="#772CE8",
                soft_bg_color="#1F1633",
            )

            @staticmethod
            def normalize_channel(raw: str) -> str:
                return raw.strip().lower().lstrip("@")

        dummy_app = SimpleNamespace(
            theme_manager=tm,
            registry=SimpleNamespace(
                all=lambda: [_DummyProvider()],
                get=lambda pid: _DummyProvider() if pid == "twitch" else None,
            ),
            current_user=ws,
            db=db,
            channels=[],
            show_home=lambda: None,
            show_settings=lambda tab=None: settings_calls.append(str(tab or "general")),
            open_platform=lambda _pid: None,
            reload_channels_from_db=lambda: reloaded.append(True),
            trigger_refresh=lambda **_kw: None,
            poller=SimpleNamespace(refresh_now=lambda **_kw: None),
            toast=SimpleNamespace(show=lambda msg, **_kw: toasts.append(msg)),
            get_kick_session_token=lambda: "",
            bind=root.bind,
            unbind=root.unbind,
        )

        # 1. TopBar sağda çerçevesiz Ayarlar dişli düğmesi olmalı
        tb = TopBar(root, dummy_app)  # type: ignore[arg-type]
        tb.pack(fill="x")
        tb.set_navigation_state("player", "twitch")
        assert int(tb.settings_btn.cget("border_width")) == 0
        tb._on_settings_hover(True)
        assert int(tb.settings_btn.cget("border_width")) == 0
        tb.settings_btn.invoke()
        assert settings_calls == ["general"]

        # 2. Sidebar'da + butonu yenilemenin solunda, çerçevesiz olmalı ve açılır kutuyu açıp kapatabilmeli
        refresh_calls: list[bool] = []
        dummy_app.trigger_refresh = lambda sync_follows=False, **_kw: refresh_calls.append(bool(sync_follows))

        class _DummySidebar(_SidebarMixin, ctk.CTkFrame):
            def __init__(self, master, app_obj):
                super().__init__(master)
                self.app = app_obj
                self.theme_manager = app_obj.theme_manager
                self._media = SimpleNamespace()
                self.platform_id = "twitch"
                self.active_channel = None
                self._vod_panel_open = False
                self._vod_panel_channel = None
                self._fetched_vods = []
                self._sb_refresh_angle = 0
                self._sb_refresh_after_id = None
                self._sb_refresh_continuous = False
                self.play_channel = lambda _ch: None
                self.open_channel_vods = lambda _ch: None
                self.open_channel_in_new_tab = lambda _ch: None
                self._build_left_sidebar()

        sb = _DummySidebar(root, dummy_app)
        sb.pack(fill="both", expand=True)
        root.update()

        add_col = int(sb.sb_add_btn.grid_info()["column"])
        ref_col = int(sb.sb_refresh_btn.grid_info()["column"])
        assert add_col < ref_col
        assert not sb._add_drawer_open
        assert int(sb.sb_add_btn.cget("border_width")) == 0

        # Sağdaki yenileme tuşu çerçevesiz/kutusuz olmalı, hover'da büyümeden parlamalı ve canlılık kontrolünü tetiklemeli
        ref_w_before = int(sb.sb_refresh_btn.cget("width"))
        ref_h_before = int(sb.sb_refresh_btn.cget("height"))
        ref_img_size_before = sb.sb_refresh_btn.cget("image").cget("size")
        assert int(sb.sb_refresh_btn.cget("border_width")) == 0
        assert sb.sb_refresh_btn.cget("fg_color") == "transparent"
        sb._on_refresh_btn_enter()
        sb._refresh_btn_hover_p = 1.0
        sb._apply_refresh_btn_visual(1.0)
        assert int(sb.sb_refresh_btn.cget("border_width")) == 0
        assert sb.sb_refresh_btn.cget("fg_color") == "transparent"
        assert int(sb.sb_refresh_btn.cget("width")) == ref_w_before
        assert int(sb.sb_refresh_btn.cget("height")) == ref_h_before
        assert sb.sb_refresh_btn.cget("image").cget("size") == ref_img_size_before
        sb.sb_refresh_btn.invoke()
        assert refresh_calls == [False]
        sb.stop_refresh_spin()

        # Tıklayınca kutu açılmalı ve çerçevesiz kalmalı
        sb.sb_add_btn.invoke()
        root.update()
        assert sb._add_drawer_open is True
        assert int(sb.sb_add_btn.cget("border_width")) == 0
        assert sb.sb_add_drawer.winfo_manager() == "place"

        # Kanal ekleyince DB'ye kaydedilmeli ve kutu kapanmalı
        sb.sb_add_entry.insert(0, "TestKanal")
        sb._submit_sidebar_add_channel()
        root.update()
        assert sb._add_drawer_open is False
        assert any(c.channel_slug == "testkanal" for c in db.list_channels(ws.id, platform="twitch"))
        assert reloaded

        # Tekrar açıp tekrar + tıklayarak kapatabilmeli
        sb.sb_add_btn.invoke()
        root.update()
        assert sb._add_drawer_open is True
        sb.sb_add_btn.invoke()
        root.update()
        assert sb._add_drawer_open is False

        # DPI font yardımcısı negatif piksel döndürmeli
        assert scaled_tk_font_px(sb, 13) <= -10
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_topbar_settings_gear_passive_opacity_matches_nav_icons() -> None:
    root = ctk.CTk()
    root.withdraw()
    root.geometry("1000x160+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")

        class _Prov:
            def __init__(self, pid: str, name: str) -> None:
                self.platform_meta = PlatformMeta(
                    id=pid,
                    display_name=name,
                    accent_color="#FFFFFF",
                    hover_color="#FFFFFF",
                    soft_bg_color="#111111",
                )

        dummy_app = SimpleNamespace(
            theme_manager=tm,
            registry=SimpleNamespace(all=lambda: [_Prov("kick", "Kick"), _Prov("twitch", "Twitch")]),
            show_home=lambda: None,
            show_settings=lambda *_a: None,
            open_platform=lambda _pid: None,
        )
        tb = TopBar(root, dummy_app)  # type: ignore[arg-type]
        tb.pack(fill="x")
        tb.set_navigation_state("player", "kick")
        root.update()

        # Pasif durumdaki ayarlar çark ikonu, pasif navigasyon ikonlarıyla (home, twitch) birebir aynı ton ve opaklıkta olmalı
        assert tb._last_settings_tone == tb._last_nav_tones["home"]
        assert tb._last_settings_tone == tb._last_nav_tones["twitch"]
        assert tb._last_settings_tone[1] == TopBar._PASSIVE_ICON_ALPHA

        # Hover durumunda opaklık 1.0'a çıkmalı ve boyut değişmeden parlama uygulanmalı
        idle_size = tb.settings_btn.cget("image").cget("size")
        tb._on_settings_hover(True)
        tb._settings_hover_p = 1.0
        tb._refresh_settings_btn(tm.current)
        assert tb._last_settings_tone == (tm.current.text_primary, 1.0)
        assert tb.settings_btn.cget("image").cget("size") == idle_size
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_mini_player_top_left_drag_clamp_and_seamless_return(db) -> None:
    import tkinter as tk

    root = ctk.CTk()
    root.withdraw()
    root.geometry("1080x684+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        ws = AuthService(db).ensure_default_workspace()
        returned_to: list[str] = []

        view_container = ctk.CTkFrame(root, corner_radius=0)
        view_container.pack(fill="both", expand=True)
        view_container.grid_rowconfigure(0, weight=1)
        view_container.grid_columnconfigure(0, weight=1)

        class _FakeMpv:
            def __init__(self) -> None:
                self.stopped = 0
                self.throttled: list[bool] = []

            def stop(self) -> None:
                self.stopped += 1

            def terminate(self) -> None:
                return

            def throttle_for_background(self, val: bool, **_kw) -> None:
                self.throttled.append(bool(val))

            def set_mute(self, _m: bool) -> None:
                return

            def set_speed(self, _s: float) -> None:
                return

            def set_volume(self, _v: int) -> None:
                return

            def apply_video_settings(self, **_kw) -> None:
                return

        class _Prov:
            platform_meta = PlatformMeta(
                id="kick",
                display_name="Kick",
                accent_color="#53FC18",
                hover_color="#41D80E",
                soft_bg_color="#0F1F0D",
            )

        root.theme_manager = tm
        root.current_user = ws
        root.current_prefs = UserPreferences(user_id=ws.id)
        root.channels = []
        root.db = db
        root.registry = SimpleNamespace(
            all=lambda: [_Prov()],
            get=lambda pid: _Prov() if pid == "kick" else None,
        )
        root.view_container = view_container
        root.toast = SimpleNamespace(show=lambda *_a, **_kw: None)
        root.active_view_name = "player"
        root.run_bg = lambda _fn, name="": None
        root.call_ui = lambda fn: fn()
        root.set_chrome_visible = lambda **_kw: None
        root.update_window_title = lambda **_kw: None
        root.get_kick_session_token = lambda: ""
        root.get_twitch_session_token = lambda: ""

        pv = PlayerView(view_container, root)  # type: ignore[arg-type]
        root.open_platform = lambda pid, **_kw: (
            pv.exit_mini_player(restore_grid=True, reset_pos=True),
            returned_to.append(pid),
        )
        pv.grid(row=0, column=0, sticky="nsew")
        root.update_idletasks()
        view_container.winfo_width = lambda: 1080  # type: ignore[method-assign]
        view_container.winfo_height = lambda: 620  # type: ignore[method-assign]

        fake_player = _FakeMpv()
        surface = tk.Frame(pv.video_holder, bg="#000000")
        surface.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
        ch = ChannelInfo(
            platform="kick",
            channel_slug="cavs",
            display_name="Cavs",
            is_live=True,
            viewer_count=1520,
        )
        tab = _StreamTab(
            tab_id="live:kick:cavs",
            platform="kick",
            channel=ch,
            vod=None,
            is_vod=False,
            title="Cavs",
            surface=surface,
            player=fake_player,  # type: ignore[arg-type]
            started=True,
        )
        pv._stream_tabs.append(tab)
        pv._active_tab_id = tab.tab_id
        pv._restored_tabs_for_user_id = ws.id
        pv._user_stopped = False
        pv.active_channel = ch
        pv.player = fake_player  # type: ignore[assignment]

        assert pv.has_active_playback() is True

        # 1. Sol üstte saf 16:9 mini oynatıcı açılmalı (kalıcı başlık çubuğu ve HUD olmadan)
        set_language("en")
        assert not hasattr(pv, "mini_bar")
        assert pv.enter_mini_player(reset_to_top_left=True) is True
        assert pv.is_mini_player_active is True
        assert pv.winfo_manager() == "place"
        assert pv._mini_pos == (float(pv._MINI_MARGIN), float(pv._MINI_MARGIN))
        mw, mh = pv._mini_size
        assert abs((mw / float(mh)) - (16.0 / 9.0)) < 0.05
        assert pv._mini_hud is not None
        assert pv._mini_hud.is_shown is False
        assert pv.left_sidebar.winfo_manager() == ""
        assert pv.chat_panel.winfo_manager() == ""
        assert tab.surface is surface
        assert fake_player.stopped == 0

        # 1b. Hover edildiğinde Discord tarzı yüzen HUD belirmeli (sol-üst <- Cavs, sağ-alt izleyici + ses + ayar + ekran kapat)
        pv._set_mini_hud_visible(True)
        root.update_idletasks()
        assert pv._mini_hud.is_shown is True
        assert "Cavs" in str(pv._mini_hud.channel_name_lbl.cget("text"))
        assert str(pv._mini_hud.viewer_lbl.cget("text")) == "1.5K"
        assert pv._mini_hud.mute_btn is not None
        assert pv._mini_hud.settings_btn is not None
        assert pv._mini_hud.close_btn is not None

        # Fare ayrılınca HUD gizlenip saf videoya dönmeli
        pv._set_mini_hud_visible(False)
        assert pv._mini_hud.is_shown is False

        # 2. Serbest sürükleme ve ekran dışına çıkmayan sınır kontrolü
        # Sürüklerken tuşlar gizlenmez, her adımda oynatıcıyla aynı yerde durur
        pv._set_mini_hud_visible(True)
        hud = pv._mini_hud
        pv._on_mini_drag_start(SimpleNamespace(x_root=100, y_root=100))
        for x_root, y_root in ((180, 150), (300, 220), (360, 280)):
            pv._on_mini_drag_motion(SimpleNamespace(x_root=x_root, y_root=y_root))
            assert hud.is_shown is True
            assert hud._last_geom[:2] == (pv.video_holder.winfo_rootx(), pv.video_holder.winfo_rooty())
        root.winfo_viewable = lambda: 1  # Test penceresi gizlidir; görünür sayılmazsa tuşlar haklı olarak kapanır
        pv._poll_mini_hover()
        assert hud.is_shown is True
        del root.winfo_viewable
        pv._on_mini_drag_end(SimpleNamespace())

        # Gizliyken yeri değişen oynatıcıda tuşlar açılmadan önce yeni yere konur
        hud.hide()
        placed: list[bool] = []
        original_sync = hud.sync_geometry
        hud.sync_geometry = lambda *a, **kw: (placed.append(hud.is_shown), original_sync(*a, **kw))[1]
        hud.show_for(pv.video_holder)
        assert placed[0] is False
        del hud.sync_geometry
        hud.hide()
        sc = pv._mini_scaling()
        expected_x = float(pv._MINI_MARGIN) + (260.0 / sc)
        expected_y = float(pv._MINI_MARGIN) + (180.0 / sc)
        assert abs(pv._mini_pos[0] - expected_x) < 1.5
        assert abs(pv._mini_pos[1] - expected_y) < 1.5

        # Aşırı sağ/alt veya negatif sürüklemede güvenli sınırda kalmalı
        pv._on_mini_drag_start(SimpleNamespace(x_root=0, y_root=0))
        pv._on_mini_drag_motion(SimpleNamespace(x_root=5000, y_root=5000))
        mw, mh = pv._mini_size
        assert pv._mini_pos[0] <= 1080 - mw
        assert pv._mini_pos[1] <= 620 - mh
        pv._on_mini_drag_motion(SimpleNamespace(x_root=-5000, y_root=-5000))
        assert pv._mini_pos[0] >= pv._MINI_EDGE_MARGIN
        assert pv._mini_pos[1] >= pv._MINI_EDGE_MARGIN
        pv._on_mini_drag_end(SimpleNamespace())

        # 3. 4 köşeden 16:9 kilitli akıcı boyutlandırma ve tercih kaydı
        assert isinstance(pv._mini_hud._canvas_bg, tk.Frame)
        assert not isinstance(pv._mini_hud._canvas_bg, ctk.CTkFrame)
        assert set(pv._mini_hud.resize_handles.keys()) == {"se", "sw", "ne", "nw"}
        pv.return_from_mini_player()
        assert pv.enter_mini_player(reset_to_top_left=True) is True
        start_x, start_y = pv._mini_pos
        start_w, start_h = pv._mini_size
        pv._on_mini_resize_start("se", SimpleNamespace(x_root=400, y_root=300))
        pv._on_mini_resize_motion(SimpleNamespace(x_root=400 + int(round(160 * sc)), y_root=300 + int(round(90 * sc))))
        assert pv._mini_resize_after_id is not None
        pv._tick_mini_resize()
        mid_w, mid_h = pv._mini_size
        assert start_w < mid_w <= pv._mini_resize_target[2]
        assert abs((mid_w / float(mid_h)) - (16.0 / 9.0)) < 0.03
        pv._on_mini_resize_end(SimpleNamespace())
        assert pv._mini_resize_after_id is None
        resized_w, resized_h = pv._mini_size
        assert resized_w > start_w
        assert abs((resized_w / float(resized_h)) - (16.0 / 9.0)) < 0.03
        assert abs(pv._mini_pos[0] - start_x) < 1.5
        assert abs(pv._mini_pos[1] - start_y) < 1.5
        assert pv._mini_custom_w == resized_w

        # Sol-alt köşeden küçültme: sağ kenar sabit kalmalı ve minimum boyuta kilitlenmeli
        right_edge = pv._mini_pos[0] + resized_w
        pv._on_mini_resize_start("sw", SimpleNamespace(x_root=400, y_root=300))
        pv._on_mini_resize_motion(SimpleNamespace(x_root=400 + int(round(2000 * sc)), y_root=300 - int(round(2000 * sc))))
        pv._on_mini_resize_end(SimpleNamespace())
        min_w, min_h = pv._mini_size
        assert min_w >= pv._MINI_MIN_W
        assert abs((min_w / float(min_h)) - (16.0 / 9.0)) < 0.03
        assert abs((pv._mini_pos[0] + min_w) - right_edge) < 1.5

        # Özel boyut tam oynatıcıya gidip dönünce de korunmalı
        pv._on_mini_resize_start("se", SimpleNamespace(x_root=200, y_root=200))
        pv._on_mini_resize_motion(SimpleNamespace(x_root=200 + int(round(140 * sc)), y_root=200))
        pv._on_mini_resize_end(SimpleNamespace())
        kept_w = pv._mini_size[0]
        pv.return_from_mini_player()
        assert pv.enter_mini_player(reset_to_top_left=True) is True
        assert pv._mini_size[0] == kept_w

        # 4. Oynatıcıya geri dönüş kesintisiz olmalı
        pv.return_from_mini_player()
        assert returned_to[-1] == "kick"
        assert pv.is_mini_player_active is False
        assert pv.winfo_manager() == "grid"
        assert pv._mini_hud.is_shown is False
        assert tab.surface is surface
        assert fake_player.stopped == 0

        # 5. Kapatma düğmesi yalnızca mini oynatıcıyı gizlemeli, yayını durdurmamalı
        assert pv.enter_mini_player(reset_to_top_left=True) is True
        pv._set_mini_hud_visible(True)
        pv.close_mini_player()
        assert pv.is_mini_player_active is False
        assert pv.is_mini_player_dismissed is True
        assert pv._mini_hud.is_shown is False
        assert pv.winfo_manager() == ""
        assert fake_player.stopped == 0
        assert pv.has_active_playback() is True
        assert pv.player is fake_player
        pv.reset_mini_player_dismissed()
        assert pv.is_mini_player_dismissed is False
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_settings_redesign_info_buttons_and_all_features_preserved(db) -> None:
    idle_i = get_info_icon("#71717A", size=15, pad=4, alpha=0.52)
    hover_i = get_info_icon("#FFFFFF", size=15, glow_color="#FFFFFF", glow_alpha=1.0, pad=4, alpha=1.0)
    assert idle_i.cget("size") == (23, 23)
    assert hover_i.cget("size") == (23, 23)

    root = ctk.CTk()
    root.withdraw()
    root.geometry("1080x760+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        ws = AuthService(db).ensure_default_workspace()
        prefs = UserPreferences(user_id=ws.id)

        class _Prov:
            def __init__(self, pid: str, name: str) -> None:
                self.platform_meta = PlatformMeta(
                    id=pid,
                    display_name=name,
                    accent_color="#53FC18" if pid == "kick" else "#9146FF",
                    hover_color="#FFFFFF",
                    soft_bg_color="#111111",
                    base_url=f"https://{pid}.com",
                )

        sv = SettingsView(
            root,
            SimpleNamespace(  # type: ignore[arg-type]
                theme_manager=tm,
                current_user=ws,
                current_prefs=prefs,
                registry=SimpleNamespace(all=lambda: [_Prov("kick", "Kick"), _Prov("twitch", "Twitch")]),
                channels=[
                    ChannelInfo(platform="kick", channel_slug="cavs", display_name="Cavs", is_live=True),
                    ChannelInfo(platform="twitch", channel_slug="elraenn", display_name="Elraenn", is_live=False),
                ],
                open_platform=lambda _pid: None,
                open_kick_follow_import=lambda: None,
                open_twitch_follow_import=lambda: None,
                get_kick_session_token=lambda: "",
                get_twitch_session_token=lambda: "",
                save_user_preferences=lambda *_a, **_kw: None,
                reload_channels_from_db=lambda: [],
                trigger_refresh=lambda **_kw: None,
                set_user_theme=lambda tid: tm.apply_theme(tid),
                toast=SimpleNamespace(show=lambda *_a, **_kw: None),
            ),
        )
        sv.pack(fill="both", expand=True)
        root.update()

        # Genel sekmesi yalnızca başlıklarla açılır; bölümler tıklanınca kurulur
        assert all(not s.is_open and s._clip.winfo_height() == 1 for s in sv._sections.values())
        sv.ensure_general_sections()
        root.update()

        # Tüm (i) bilgi düğmeleri başlangıçta soluk olmalı ve hover'da büyümeden parlamalı
        assert len(sv._info_buttons) >= 10
        first_info = sv._info_buttons[0]
        assert isinstance(first_info, InfoIconButton)
        assert first_info._hover_progress == 0.0
        assert first_info._tooltip.resolve_text()
        info_size_before = first_info.cget("image").cget("size")
        first_info._apply_visual(tm.current, 1.0)
        assert first_info._hover_progress == 1.0
        assert first_info.cget("image").cget("size") == info_size_before

        # Genel sekmesinde bütün kontroller ve özellikler mevcut olmalı
        assert set(sv._follow_cards.keys()) == {"kick", "twitch"}
        assert sv._follow_cards["kick"]["session_btn"] is not None
        assert sv._follow_cards["twitch"]["session_btn"] is not None
        assert sv.quality_menu is not None and sv.scaler_menu is not None and sv.boost_seg is not None
        assert sv.mon_res_menu is not None and sv.mon_panel_menu is not None
        assert not hasattr(sv, "mon_refresh_menu")
        assert len(sv._upscale_cards) >= 4
        for sw_attr in (
            "sw_reconnect",
            "sw_notif",
            "sw_open_last",
            "sw_minimize_to_tray",
            "sw_keep_bg_playing",
        ):
            assert hasattr(sv, sw_attr)
        assert not hasattr(sv, "sw_smooth")

        # Temalar sekmesi: bütün kayıtlı temalar korunmalı ve (i) ipucuna sahip olmalı
        sv.select_tab("themes")
        root.update()
        expected_themes = {t.id for t in tm.list_themes()}
        assert set(sv._theme_cards.keys()) == expected_themes
        assert all("info_btn" in refs for refs in sv._theme_cards.values())

        # Bildirimler sekmesi: master switch ve Kick/Twitch kanalları çalışmalı
        sv.select_tab("notifications")
        root.update()
        assert sv.notif_master_sw is not None
        assert set(sv._notif_col_refs.keys()) == {"kick", "twitch"}
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_kick_import_parser_rejects_js_snippet_and_accepts_json_or_slugs() -> None:
    snippet = KickFollowImportDialog.CONSOLE_EXPORT_SNIPPET
    assert looks_like_script_or_code(snippet) is True
    entries, cursor = parse_kick_follow_import(snippet)
    assert entries == []
    assert cursor is None

    # Geçerli JSON ve normal kanal adları kabul edilmeli
    assert looks_like_script_or_code('{"channels": [{"slug": "cavs"}]}') is False
    j_entries, _ = parse_kick_follow_import('{"channels": [{"slug": "cavs", "user_username": "Cavs"}]}')
    assert len(j_entries) == 1 and j_entries[0]["slug"] == "cavs"

    assert looks_like_script_or_code("elraenn, https://kick.com/cavs") is False
    t_entries, _ = parse_kick_follow_import("elraenn, https://kick.com/cavs")
    assert [e["slug"] for e in t_entries] == ["elraenn", "cavs"]


def test_poller_syncs_standalone_kick_session_token_without_linked_account(db) -> None:
    ws = AuthService(db).ensure_default_workspace()
    db.set_app_state(f"kick_session_token_user_{ws.id}", protect_secret("valid-kick-sess"))

    synced_ev = threading.Event()

    class _KickSessProvider(BasePlatformProvider):
        @property
        def platform_meta(self) -> PlatformMeta:
            return PlatformMeta(
                id="kick",
                display_name="Kick",
                accent_color="#53FC18",
                hover_color="#41D80E",
                soft_bg_color="#0F1F0D",
            )

        def authenticate(self, **kwargs):
            raise NotImplementedError

        def get_followed_channels(self, linked_account=None, **kwargs):
            if kwargs.get("session_token") == "valid-kick-sess":
                return [
                    ChannelInfo(
                        platform="kick",
                        channel_slug="cavs",
                        display_name="Cavs",
                        is_live=True,
                        viewer_count=5400,
                        source="oauth",
                    )
                ]
            return []

        def get_live_streams(self, channels, **_kwargs):
            return list(channels)

        def get_stream_url(self, channel_slug: str, quality: str = "best"):
            raise NotImplementedError

        def get_vods(self, channel_slug: str, limit: int = 20):
            return []

        def connect_chat(self, channel, on_message, on_status=None):
            raise NotImplementedError

    registry = SimpleNamespace(get=lambda pid: _KickSessProvider() if pid == "kick" else None)

    def _on_update(chs: list[ChannelInfo]) -> None:
        if any(c.channel_slug == "cavs" for c in chs):
            synced_ev.set()

    poller = LivePoller(db=db, registry=registry, poll_interval=30.0, on_update=_on_update)
    poller.set_user(ws.id)
    poller.start()
    try:
        poller.refresh_now(sync_follows=True)
        assert synced_ev.wait(timeout=2.0)
        stored = db.list_channels(ws.id, platform="kick")
        assert [c.channel_slug for c in stored] == ["cavs"]
    finally:
        poller.stop(timeout=2.0)


def test_sidebar_channel_delete_x_hover_and_click() -> None:
    idle_x = get_close_x_icon("#71717A", size=11, alpha=0.50)
    hover_x = get_close_x_icon("#FFFFFF", size=13, glow_color="#FFFFFF", glow_alpha=1.0, alpha=1.0)
    assert idle_x.cget("size") == (11, 11)
    assert hover_x.cget("size") == (13, 13)

    root = ctk.CTk()
    root.withdraw()
    root.geometry("268x360+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        played: list[str] = []
        vods_opened: list[str] = []
        removed: list[str] = []

        media_stub = SimpleNamespace(
            render_circular_avatar=lambda _url, size, initials="?", bg_color="#111", fg_color="#FFF", **_kw: (
                get_avatar_placeholder(initials, bg_color, fg_color, size=size)
            ),
        )
        dummy_app = SimpleNamespace(call_ui=lambda fn: fn())

        sb_list = _SidebarChannelList(
            root,
            app=dummy_app,  # type: ignore[arg-type]
            theme_manager=tm,
            media=media_stub,
            on_play_channel=lambda ch: played.append(ch.channel_slug),
            on_open_vods=lambda ch: vods_opened.append(ch.channel_slug),
            on_open_new_tab=lambda _ch: None,
            on_remove_channel=lambda ch: removed.append(ch.channel_slug),
        )
        sb_list.pack(fill="both", expand=True)
        root.update_idletasks()
        sb_list.canvas.winfo_width = lambda: 256  # type: ignore[method-assign]
        sb_list.canvas.winfo_height = lambda: 360  # type: ignore[method-assign]
        channels = [
            ChannelInfo(
                platform="kick",
                channel_slug="cavs",
                display_name="Cavs",
                is_live=True,
                viewer_count=5400,
                category="Just Chatting",
            ),
            ChannelInfo(
                platform="kick",
                channel_slug="elraenn",
                display_name="Elraenn",
                is_live=False,
                viewer_count=0,
            ),
        ]
        sb_list.set_data("kick", channels, "", tm.current, reset_scroll=True)
        root.update_idletasks()
        root.update()

        assert 0 in sb_list._rendered_rows and 1 in sb_list._rendered_rows
        row0 = sb_list._rendered_rows[0]
        assert row0["del_id"] is not None
        assert 0 in sb_list._row_del_boxes
        assert 0 in sb_list._row_name_boxes
        dbox = sb_list._row_del_boxes[0]
        nbox = sb_list._row_name_boxes[0]
        assert dbox[0] > nbox[2]

        cx = (dbox[0] + dbox[2]) * 0.5
        cy = (dbox[1] + dbox[3]) * 0.5

        sb_list._on_motion(SimpleNamespace(x=cx, y=cy))
        assert sb_list._hover_idx == 0
        assert sb_list._hover_on_delete is True
        assert sb_list.canvas.itemcget(row0["del_id"], "image") == str(sb_list._shared_photo_refs["del_hover"])

        sb_list._on_leave(SimpleNamespace())
        assert sb_list._hover_on_delete is False
        assert sb_list.canvas.itemcget(row0["del_id"], "image") == str(sb_list._shared_photo_refs["del_idle"])

        sb_list._on_left_click(SimpleNamespace(x=cx, y=cy))
        assert removed == ["cavs"]
        assert played == []
        assert vods_opened == []
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_twitch_session_follow_sync_and_import_parser(db) -> None:
    snippet = TwitchFollowImportDialog.CONSOLE_EXPORT_SNIPPET
    assert looks_like_script_or_code(snippet) is True
    assert parse_twitch_follow_import(snippet) == []
    assert "gql.twitch.tv" not in snippet
    assert "/directory/following" in snippet

    gql_json = (
        '{"data":{"currentUser":{"follows":{"edges":['
        '{"cursor":"c1","node":{"login":"elraenn","displayName":"Elraenn","profileImageURL":"https://img/e.png"}}'
        ']}}}}'
    )
    assert looks_like_script_or_code(gql_json) is False
    parsed_gql = parse_twitch_follow_import(gql_json)
    assert [e["slug"] for e in parsed_gql] == ["elraenn"]

    parsed_txt = parse_twitch_follow_import("cavs, https://www.twitch.tv/tenz")
    assert [e["slug"] for e in parsed_txt] == ["cavs", "tenz"]

    # TwitchProvider.get_followed_channels_with_session sayfalama ve geçersiz token kontrolü
    prov = TwitchProvider()
    calls: list[str | None] = []

    def _fake_gql(payload: dict, auth_token: str, timeout: float = 10.0):
        cur = (payload.get("variables") or {}).get("cursor")
        calls.append(cur)
        if auth_token == "bad-tok":
            return 200, {"data": {"currentUser": None}}
        if cur is None:
            return 200, {
                "data": {
                    "currentUser": {
                        "id": "10",
                        "login": "viewer",
                        "follows": {
                            "edges": [
                                {
                                    "cursor": "page2",
                                    "node": {
                                        "id": "1",
                                        "login": "elraenn",
                                        "displayName": "Elraenn",
                                        "profileImageURL": "https://img/1.png",
                                        "stream": {
                                            "id": "s1",
                                            "title": "Sohbet",
                                            "viewersCount": 12000,
                                            "createdAt": "2026-01-01T12:00:00Z",
                                            "previewImageURL": "https://img/{width}x{height}.jpg",
                                            "game": {"name": "Just Chatting"},
                                        },
                                    },
                                }
                            ],
                            "pageInfo": {"hasNextPage": True},
                        },
                    }
                }
            }
        return 200, {
            "data": {
                "currentUser": {
                    "id": "10",
                    "login": "viewer",
                    "follows": {
                        "edges": [
                            {
                                "cursor": "page2",
                                "node": {
                                    "id": "2",
                                    "login": "tenz",
                                    "displayName": "TenZ",
                                    "profileImageURL": "https://img/2.png",
                                    "stream": None,
                                },
                            }
                        ],
                        "pageInfo": {"hasNextPage": False},
                    },
                }
            }
        }

    prov._validate_oauth_token = lambda _t, timeout=8.0: (401, {})  # type: ignore[method-assign]
    prov._gql_post_auth = _fake_gql  # type: ignore[method-assign]
    ok, cnt, err = prov.validate_session_token("auth-token=good-tok")
    assert ok is True and cnt == 2 and err == ""
    assert calls == [None, "page2"]

    with pytest.raises(ProviderAuthError):
        prov.get_followed_channels_with_session("bad-tok", raise_on_error=True)

    # Client-Integrity engeli durumunda açık ve yönlendirici ProviderApiError dönmeli
    prov._gql_post_auth = lambda _p, _t, timeout=10.0: (  # type: ignore[method-assign]
        200,
        {
            "errors": [
                {"message": "failed integrity check", "extensions": {"code": "IntegrityCheckFailed"}}
            ],
            "data": {"currentUser": {"follows": None}},
        },
    )
    with pytest.raises(ProviderApiError) as int_exc:
        prov.get_followed_channels_with_session("good-tok", raise_on_error=True)
    assert "Client-Integrity" in str(int_exc.value)
    assert t("settings.follows.import") in str(int_exc.value)

    # Resmi oauth2/validate + Helix yolu geçerli client_id/user_id dönerse öncelikli kullanılmalı
    helix_calls: list[str] = []

    def _fake_helix(path: str, params, access_token: str, client_id: str, timeout: float = 12.0):
        helix_calls.append(f"{path}:{client_id}:{access_token}")
        if path == "/channels/followed":
            return 200, {
                "data": [{"broadcaster_id": "9", "broadcaster_login": "cavs", "broadcaster_name": "Cavs"}]
            }
        return 200, {"data": []}

    prov_helix = TwitchProvider()
    try:
        prov_helix._validate_oauth_token = lambda _t, timeout=8.0: (  # type: ignore[method-assign]
            200,
            {"client_id": "official_cid", "user_id": "77"},
        )
        prov_helix._helix_get = _fake_helix  # type: ignore[method-assign]
        h_chs = prov_helix.get_followed_channels_with_session("helix-tok", raise_on_error=True)
        assert [c.channel_slug for c in h_chs] == ["cavs"]
        assert any(c.startswith("/channels/followed:official_cid:helix-tok") for c in helix_calls)
    finally:
        prov_helix.close()

    # LivePoller standalone twitch_session_token_user_<id> eşitlemesi için GQL geri yükle
    prov._gql_post_auth = _fake_gql  # type: ignore[method-assign]

    # LivePoller standalone twitch_session_token_user_<id> eşitlemesi
    ws = AuthService(db).ensure_default_workspace()
    db.set_app_state(f"twitch_session_token_user_{ws.id}", protect_secret("good-tok"))
    synced_ev = threading.Event()
    prov.get_live_streams = lambda channels, **_kw: list(channels)  # type: ignore[method-assign]
    registry = SimpleNamespace(get=lambda pid: prov if pid == "twitch" else None, all=lambda: [prov])
    poller = LivePoller(
        db=db,
        registry=registry,
        poll_interval=30.0,
        on_update=lambda chs: synced_ev.set() if any(c.channel_slug == "elraenn" for c in chs) else None,
    )
    poller.set_user(ws.id)
    poller.start()
    try:
        poller.refresh_now(sync_follows=True)
        assert synced_ev.wait(timeout=2.0)
        stored = [c.channel_slug for c in db.list_channels(ws.id, platform="twitch")]
        assert stored == ["elraenn", "tenz"]
    finally:
        poller.stop(timeout=2.0)
        prov.close()

    # SettingsView Twitch takip kartında oturum & içe aktarma düğmeleri olmalı
    root = ctk.CTk()
    root.withdraw()
    root.geometry("960x680+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        fake_app = SimpleNamespace(
            theme_manager=tm,
            current_user=ws,
            current_prefs=None,
            registry=SimpleNamespace(all=lambda: [prov], get=lambda pid: prov if pid == "twitch" else None),
            channels=[],
            open_platform=lambda _pid: None,
            open_kick_follow_import=lambda: None,
            open_twitch_follow_import=lambda: None,
            get_kick_session_token=lambda: "",
            get_twitch_session_token=lambda: "good-tok",
            save_user_preferences=lambda *_a, **_kw: None,
            reload_channels_from_db=lambda: [],
            trigger_refresh=lambda **_kw: None,
            toast=SimpleNamespace(show=lambda *_a, **_kw: None),
        )
        sv = SettingsView(root, fake_app)  # type: ignore[arg-type]
        sv.pack(fill="both", expand=True)
        root.update()
        sv.ensure_general_sections()
        tw_refs = sv._follow_cards["twitch"]
        assert tw_refs["session_btn"] is not None
        assert tw_refs["import_btn"] is not None
        sv.refresh_linked_accounts()
        assert "Connected" in str(tw_refs["session_btn"].cget("text"))
        sv.language_manager.set_language("tr")
        root.update()
        assert "Bağlı" in str(tw_refs["session_btn"].cget("text"))
    finally:
        set_language("en")
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_topbar_frameless_glow_only_nav_and_fixed_size_gear() -> None:
    root = ctk.CTk()
    root.withdraw()
    root.geometry("1000x160+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")

        class _Prov:
            def __init__(self, pid: str, name: str) -> None:
                self.platform_meta = PlatformMeta(
                    id=pid,
                    display_name=name,
                    accent_color="#FFFFFF",
                    hover_color="#FFFFFF",
                    soft_bg_color="#111111",
                )

        dummy_app = SimpleNamespace(
            theme_manager=tm,
            registry=SimpleNamespace(all=lambda: [_Prov("kick", "Kick"), _Prov("twitch", "Twitch")]),
            show_home=lambda: None,
            show_settings=lambda *_a: None,
            open_platform=lambda _pid: None,
        )
        tb = TopBar(root, dummy_app)  # type: ignore[arg-type]
        tb.pack(fill="x")
        tb.set_navigation_state("player", "kick")
        root.update()

        # Ayarlar düğmesi: çerçevesiz, kutusuz ve hover'da büyümeden sabit boyutta kalmalı
        idle_gear_size = tb.settings_btn.cget("image").cget("size")
        tb._on_settings_hover(True)
        tb._animate_settings_hover(1.0)
        tb._settings_hover_p = 1.0
        tb._refresh_settings_btn(tm.current)
        hover_gear_img = tb.settings_btn.cget("image")
        assert int(tb.settings_btn.cget("border_width")) == 0
        assert tb.settings_btn.cget("fg_color") == "transparent"
        assert hover_gear_img.cget("size") == idle_gear_size

        # Tüm navigasyon düğmeleri (Ana Sayfa, Kick, Twitch): çerçevesiz, kutusuz ve büyümesiz olmalı
        for key, item in tb._nav_items.items():
            btn = item.btn
            assert int(btn.cget("border_width")) == 0
            assert btn.cget("fg_color") == "transparent"
            w_before = int(btn.cget("width"))
            h_before = int(btn.cget("height"))
            img_size_before = btn.cget("image").cget("size")

            tb._on_nav_hover(key, True)
            tb._nav_progress[key] = 1.0
            tb._refresh_nav_item_visual(key, tm.current)
            assert int(btn.cget("border_width")) == 0
            assert btn.cget("fg_color") == "transparent"
            assert int(btn.cget("width")) == w_before
            assert int(btn.cget("height")) == h_before
            assert btn.cget("image").cget("size") == img_size_before
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_i18n_default_english_all_popular_languages_and_fixed_language_heading(db) -> None:
    set_language(DEFAULT_LANGUAGE)
    assert DEFAULT_LANGUAGE == "en"
    assert get_language() == "en"
    assert len(SUPPORTED_LANGUAGES) >= 8

    # Mini oynatıcı yeni Discord HUD ikonları sorunsuz üretilmeli
    assert get_back_arrow_icon("#FFFFFF", size=16).cget("size") == (16, 16)
    assert get_eye_icon("#FFFFFF", size=15).cget("size") == (15, 15)
    assert get_stop_screen_icon("#FFFFFF", size=17).cget("size") == (17, 17)

    # Tüm dillerde eksiksiz anahtar ve {placeholder} eşleşmesi olmalı
    en_table = _TRANSLATIONS["en"]
    ph_re = re.compile(r"\{[a-zA-Z0-9_]+\}")
    for code in SUPPORTED_LANGUAGE_CODES:
        table = _TRANSLATIONS[code]
        assert set(table.keys()) == set(en_table.keys()), f"Key mismatch for {code}"
        for k, en_val in en_table.items():
            loc_val = table[k]
            assert loc_val.strip() != "", f"Empty translation {code}:{k}"
            assert set(ph_re.findall(loc_val)) == set(ph_re.findall(en_val)), (
                f"Placeholder mismatch {code}:{k}"
            )

    root = ctk.CTk()
    root.withdraw()
    root.geometry("1080x760+-2000+-2000")
    try:
        tm = ThemeManager("oled_black")
        lm = LanguageManager(DEFAULT_LANGUAGE)
        ws = AuthService(db).ensure_default_workspace()
        prefs = UserPreferences(user_id=ws.id)

        class _Prov:
            def __init__(self, pid: str, name: str) -> None:
                self.platform_meta = PlatformMeta(
                    id=pid,
                    display_name=name,
                    accent_color="#53FC18" if pid == "kick" else "#9146FF",
                    hover_color="#FFFFFF",
                    soft_bg_color="#111111",
                    base_url=f"https://{pid}.com",
                )

        channels = [
            ChannelInfo(platform="kick", channel_slug="cavs", display_name="Cavs", is_live=True, viewer_count=5400),
            ChannelInfo(platform="twitch", channel_slug="elraenn", display_name="Elraenn", is_live=False),
        ]
        fake_app = SimpleNamespace(
            theme_manager=tm,
            language_manager=lm,
            current_user=ws,
            current_prefs=prefs,
            linked_accounts={},
            db=db,
            registry=SimpleNamespace(all=lambda: [_Prov("kick", "Kick"), _Prov("twitch", "Twitch")]),
            channels=channels,
            open_platform=lambda _pid: None,
            open_kick_follow_import=lambda: None,
            open_twitch_follow_import=lambda: None,
            get_kick_session_token=lambda: "",
            get_twitch_session_token=lambda: "",
            save_user_preferences=lambda *_a, **_kw: None,
            reload_channels_from_db=lambda: [],
            trigger_refresh=lambda **_kw: None,
            set_user_theme=lambda tid: tm.apply_theme(tid),
            set_ui_language=lambda code: lm.set_language(code),
            toast=SimpleNamespace(show=lambda *_a, **_kw: None),
        )

        sv = SettingsView(root, fake_app)  # type: ignore[arg-type]
        hv = HomeView(root, fake_app)  # type: ignore[arg-type]
        hv.refresh_content(channels)
        root.update()

        # Varsayılan dil İngilizce olmalı ve sekme adı her zaman "Language" kalmalı
        assert sv.page_title_lbl.cget("text") == "Settings"
        assert sv.tab_general_btn.cget("text") == "General"
        assert sv.tab_themes_btn.cget("text") == "Themes"
        assert sv.tab_notifs_btn.cget("text") == "Notifications"
        assert sv.tab_language_btn.cget("text") == LANGUAGE_TAB_TITLE == "Language"

        sv.select_tab("language")
        root.update()
        assert set(sv._lang_cards.keys()) == set(SUPPORTED_LANGUAGE_CODES)
        assert sv.lang_hdr_lbl.cget("text") == "Language"

        # Tüm popüler diller canlı olarak çalışmalı, ancak "Language" sekmesi ve başlığı ASLA çevrilmemeli
        for code in SUPPORTED_LANGUAGE_CODES:
            sv._select_language(code)
            root.update()
            assert lm.current_code == code
            assert sv.page_title_lbl.cget("text") == t("settings.title", lang=code)
            assert sv.tab_general_btn.cget("text") == t("settings.tab.general", lang=code)
            assert sv.tab_themes_btn.cget("text") == t("settings.tab.themes", lang=code)
            assert sv.tab_notifs_btn.cget("text") == t("settings.tab.notifications", lang=code)
            assert sv.tab_language_btn.cget("text") == "Language"
            assert sv.lang_hdr_lbl.cget("text") == "Language"
            assert hv._hero_cards["kick"].live_lbl.cget("text") == t("home.live_count", lang=code, count=1)
    finally:
        set_language(DEFAULT_LANGUAGE)
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()

