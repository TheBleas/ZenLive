"""Canlı yayın aktif VOD (DVR) sağlayıcı, oynatıcı, proxy ve zaman çizelgesi testleri."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

import pytest

from core.models import ChannelInfo, LiveDvrInfo, StreamResult, User, UserPreferences
from core.player import PlayerState, ZenLivePlayer, compute_mpv_cache_limits
from core.proxy import _VodHTTPServer
from providers.kick_provider import KickProvider
from providers.twitch_provider import TwitchProvider
from ui.player.live_dvr import _LiveDvrMixin
from ui.player.tabs import _StreamTab, _TabsMixin


# ---------------------------------------------------------------------------
# 1. KickProvider DVR Testleri
# ---------------------------------------------------------------------------


def test_kick_live_dvr_info_matches_is_live_id_and_start_time_and_resolves() -> None:
    prov = KickProvider()
    try:
        now_dt = datetime.now(timezone.utc)
        started_iso = (now_dt - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        near_iso = (now_dt - timedelta(minutes=29)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old_iso = (now_dt - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        uid_a = "11111111-2222-3333-4444-555555555555"
        uid_b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        uid_c = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"

        channel_payload = {
            "livestream": {
                "id": 98765,
                "is_live": True,
                "start_time": started_iso,
                "duration": 0,
            }
        }

        # Durum A: is_live=True eşleşmesi
        videos_is_live = [{"id": 1, "is_live": True, "video": {"uuid": uid_a}, "duration": 1800000}]
        with (
            mock.patch.object(prov, "_fetch_channel_data", return_value=channel_payload),
            mock.patch.object(prov, "_http_get_json", return_value=videos_is_live),
        ):
            info = prov.get_live_dvr_info("testslug")
        assert info.available is True
        assert info.vod_id == uid_a
        assert uid_a in info.vod_url
        assert info.duration_seconds >= 1790.0

        # Durum B: livestream.id eşleşmesi
        videos_id = [{"id": 98765, "is_live": False, "video": {"uuid": uid_b}, "duration": 1200000}]
        with (
            mock.patch.object(prov, "_fetch_channel_data", return_value=channel_payload),
            mock.patch.object(prov, "_http_get_json", return_value=videos_id),
        ):
            info_b = prov.get_live_dvr_info("testslug")
        assert info_b.available is True
        assert info_b.vod_id == uid_b

        # Durum C: start_time 180 saniye içi eşleşmesi
        videos_time = [
            {"id": 555, "is_live": False, "start_time": old_iso, "video": {"uuid": uid_a}},
            {"id": 556, "is_live": False, "start_time": near_iso, "video": {"uuid": uid_c}},
        ]
        with (
            mock.patch.object(prov, "_fetch_channel_data", return_value=channel_payload),
            mock.patch.object(prov, "_http_get_json", return_value=videos_time),
        ):
            info_c = prov.get_live_dvr_info("testslug")
        assert info_c.available is True
        assert info_c.vod_id == uid_c

        # resolve_live_dvr_url -> is_vod=False, is_live_dvr=True dönmeli
        fake_vod_res = StreamResult(
            ok=True,
            platform="kick",
            channel_slug="testslug",
            url="http://127.0.0.1:41234/tok/m?u=https%3A%2F%2Fstream.kick.com%2Fmaster.m3u8",
            quality="1080p60",
            is_vod=True,
            headers={"Referer": "https://kick.com/", "raw_url": "https://stream.kick.com/master.m3u8"},
        )
        with mock.patch.object(prov, "resolve_vod_url", return_value=fake_vod_res) as spy_vod:
            dvr_res = prov.resolve_live_dvr_url(info_c, quality="1080p60")
        assert spy_vod.call_count == 1
        assert dvr_res.ok is True
        assert dvr_res.is_vod is False
        assert dvr_res.is_live_dvr is True
        assert dvr_res.url == fake_vod_res.url
    finally:
        prov.close()


def test_kick_live_dvr_fallback_when_vods_disabled_or_offline() -> None:
    prov = KickProvider()
    try:
        # Çevrimdışı kanal
        with mock.patch.object(prov, "_fetch_channel_data", return_value={"livestream": None}):
            offline = prov.get_live_dvr_info("offlinech")
        assert offline.available is False

        # Canlı ama VOD'lar kapalı (video listesi boş veya yalnızca geçersiz sayısal id var)
        live_no_vod = {
            "livestream": {
                "id": 777,
                "is_live": True,
                "start_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        }
        with (
            mock.patch.object(prov, "_fetch_channel_data", return_value=live_no_vod),
            mock.patch.object(prov, "_http_get_json", return_value=[{"id": 777, "is_live": True}]),
        ):
            disabled = prov.get_live_dvr_info("novods")
        assert disabled.available is False

        # Kullanılamayan DVR bilgisiyle resolve_live_dvr_url ok=False, is_vod=False, is_live_dvr=True dönmeli
        res = prov.resolve_live_dvr_url(disabled)
        assert res.ok is False
        assert res.is_vod is False
        assert res.is_live_dvr is True
    finally:
        prov.close()


# ---------------------------------------------------------------------------
# 2. TwitchProvider DVR Testleri
# ---------------------------------------------------------------------------


def test_twitch_live_dvr_archive_video_recording_fallback_and_offline() -> None:
    prov = TwitchProvider()
    try:
        started_iso = (datetime.now(timezone.utc) - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Durum A: stream.archiveVideo mevcut
        gql_archive = [
            {
                "data": {
                    "user": {
                        "stream": {
                            "id": "s1",
                            "createdAt": started_iso,
                            "archiveVideo": {
                                "id": "2233445566",
                                "lengthSeconds": 1500,
                                "publishedAt": started_iso,
                                "status": "RECORDING",
                            },
                        },
                        "videos": {"edges": []},
                    }
                }
            }
        ]
        with mock.patch.object(prov, "_gql_batch", return_value=gql_archive):
            info_a = prov.get_live_dvr_info("streamer1")
        assert info_a.available is True
        assert info_a.vod_id == "2233445566"
        assert info_a.vod_url == "https://www.twitch.tv/videos/2233445566"

        # Durum B: archiveVideo None -> videos içindeki RECORDING yedek eşleşmesi
        gql_recording = [
            {
                "data": {
                    "user": {
                        "stream": {
                            "id": "s2",
                            "createdAt": started_iso,
                            "archiveVideo": None,
                        },
                        "videos": {
                            "edges": [
                                {
                                    "node": {
                                        "id": "9988776655",
                                        "lengthSeconds": 900,
                                        "createdAt": started_iso,
                                        "status": "RECORDING",
                                    }
                                }
                            ]
                        },
                    }
                }
            }
        ]
        with mock.patch.object(prov, "_gql_batch", return_value=gql_recording):
            info_b = prov.get_live_dvr_info("streamer2")
        assert info_b.available is True
        assert info_b.vod_id == "9988776655"

        # resolve_live_dvr_url -> is_vod=False, is_live_dvr=True
        fake_res = StreamResult(
            ok=True,
            platform="twitch",
            channel_slug="",
            url="http://127.0.0.1:45555/tok/m?u=https%3A%2F%2Fvod.twitch.tv%2Findex.m3u8",
            quality="best",
            is_vod=True,
            headers={"Referer": "https://www.twitch.tv/"},
        )
        with mock.patch.object(prov, "resolve_vod_url", return_value=fake_res):
            dvr_res = prov.resolve_live_dvr_url(info_b, quality="best")
        assert dvr_res.ok is True
        assert dvr_res.is_vod is False
        assert dvr_res.is_live_dvr is True
        assert dvr_res.channel_slug == "streamer2"

        # Durum C: VOD kapalı (archiveVideo None ve eşleşen kayıt yok)
        old_iso = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        gql_disabled = [
            {
                "data": {
                    "user": {
                        "stream": {"id": "s3", "createdAt": started_iso, "archiveVideo": None},
                        "videos": {
                            "edges": [
                                {
                                    "node": {
                                        "id": "11111111",
                                        "lengthSeconds": 3600,
                                        "createdAt": old_iso,
                                        "status": "RECORDED",
                                    }
                                }
                            ]
                        },
                    }
                }
            }
        ]
        with mock.patch.object(prov, "_gql_batch", return_value=gql_disabled):
            disabled = prov.get_live_dvr_info("streamer3")
        assert disabled.available is False

        # Durum D: Kanal çevrimdışı (stream=None)
        gql_offline = [{"data": {"user": {"stream": None, "videos": {"edges": []}}}}]
        with mock.patch.object(prov, "_gql_batch", return_value=gql_offline):
            offline = prov.get_live_dvr_info("streamer4")
        assert offline.available is False
    finally:
        prov.close()


# ---------------------------------------------------------------------------
# 3. ZenLivePlayer DVR ve Tampon Ayarları Testleri
# ---------------------------------------------------------------------------


class _FakeMPV:
    """ZenLivePlayer birim testleri için libmpv arayüz taklidi."""

    last_init_kwargs: dict = {}

    def __init__(self, **kwargs) -> None:
        _FakeMPV.last_init_kwargs = dict(kwargs)
        self.props: dict[str, object] = {}
        self.pause: bool = False
        self.mute: bool = False
        self.volume: float = 100.0
        self.speed: float = 1.0
        self.demuxer_cache_state: dict | None = None
        self.played_urls: list[str] = []
        self.seeks: list[tuple] = []
        self.commands: list[tuple] = []
        self.prop_handlers: dict[str, object] = {}
        self.event_handlers: dict[str, object] = {}

    def __setitem__(self, key: str, value: object) -> None:
        self.props[key] = value

    def __getitem__(self, key: str) -> object:
        return self.props.get(key)

    def property_observer(self, name: str):
        def _reg(fn):
            self.prop_handlers[name] = fn
            return fn

        return _reg

    def event_callback(self, name: str):
        def _reg(fn):
            self.event_handlers[name] = fn
            return fn

        return _reg

    def command(self, *args) -> None:
        self.commands.append(args)

    def play(self, url: str) -> None:
        self.played_urls.append(url)

    def seek(self, *args) -> None:
        self.seeks.append(args)

    def terminate(self) -> None:
        return


def test_zenlive_player_init_dvr_play_throttle_and_seek_clamping() -> None:
    fake_mpv_mod = SimpleNamespace(MPV=_FakeMPV)
    with mock.patch("core.player.mpv", fake_mpv_mod):
        player = ZenLivePlayer(wid=12345)

    raw_mpv: _FakeMPV = player.mpv_instance
    expected_fwd, expected_back = compute_mpv_cache_limits(1)

    # Başlangıç demuxer ve cache parametreleri (RAM ve sekme sayısına göre ölçekli)
    assert _FakeMPV.last_init_kwargs["demuxer_max_bytes"] == expected_fwd
    assert _FakeMPV.last_init_kwargs["demuxer_max_back_bytes"] == expected_back
    assert int(expected_fwd.rstrip("MiB")) <= 128
    assert int(expected_back.rstrip("MiB")) <= 64
    assert _FakeMPV.last_init_kwargs["cache"] is True
    assert _FakeMPV.last_init_kwargs["demuxer_lavf_o"] == "live_start_index=-2"

    # DVR modunda play() parametreleri
    player.play(
        "http://127.0.0.1:41111/tok/m?u=https%3A%2F%2Fcdn.test%2Findex.m3u8",
        is_vod=False,
        start_pos=245.5,
        referrer="https://kick.com/",
        label="dvr:test",
        is_live_dvr=True,
    )
    assert raw_mpv.props["demuxer-lavf-o"] == "live_start_index=0"
    assert raw_mpv.props["start"] == "245.5"
    assert raw_mpv.props["hr-seek"] == "yes"
    assert player.get_state().is_vod is False
    assert player.get_state().is_live_dvr is True

    # Arka plan kısma DVR modunda return_to_live yerine pause kullanmalı
    with mock.patch.object(player, "return_to_live", wraps=player.return_to_live) as spy_rtl:
        player.throttle_for_background(True)
        assert raw_mpv.pause is True
        assert player.get_state().paused is True
        assert raw_mpv.props.get("vid") != "no"

        player.throttle_for_background(False)
        assert raw_mpv.pause is False
        assert player.get_state().paused is False
        assert spy_rtl.call_count == 0

    # Kayıt henüz açılırken istenen sarma kaybolmamalı, dosya açılınca uygulanmalı
    raw_mpv.seeks.clear()
    player.seek_absolute(900.0)
    assert raw_mpv.seeks == []
    assert player.get_state().position == pytest.approx(900.0)
    raw_mpv.event_handlers["file-loaded"](None)
    assert raw_mpv.seeks[-1][0] == pytest.approx(900.0)

    # Sarma bitmeden gelen eski konum çubuğu geri sıçratmamalı
    raw_mpv.prop_handlers["time-pos"]("time-pos", 246.0)
    assert player.get_state().position == pytest.approx(900.0)
    raw_mpv.event_handlers["playback-restart"](None)

    # DVR modunda seek_relative RAM seekable_range içine sıkıştırmamalı
    with player._state_lock:
        player.state.position = 250.0
        player.state.duration = 3600.0
        player.state.seekable_range = (240.0, 260.0)
    raw_mpv.seeks.clear()
    player.seek_relative(-60.0)
    assert raw_mpv.seeks[-1] == (190.0, "absolute+keyframes")

    # Standart canlı modda seek_relative güncel seekable_range içine güvenli marjla sıkıştırmalı
    player.play("http://127.0.0.1:42222/", is_vod=False, is_live_dvr=False)
    assert raw_mpv.props["demuxer-lavf-o"] == "live_start_index=-2"
    raw_mpv.demuxer_cache_state = {"seekable-ranges": [{"start": 240.0, "end": 260.0}]}
    with player._state_lock:
        player.state.position = 250.0
        player.state.seekable_range = (240.0, 260.0)
    raw_mpv.seeks.clear()
    player.seek_relative(-60.0)
    # 20s tamponda safe_margin = 3.0 -> min_safe = 243.0
    assert raw_mpv.seeks[-1] == (pytest.approx(243.0), "absolute+keyframes")


def test_zenlive_player_suppresses_stale_end_events_and_keeps_bg_playing() -> None:
    end_reasons: list[str] = []
    fake_mpv_mod = SimpleNamespace(MPV=_FakeMPV)
    with mock.patch("core.player.mpv", fake_mpv_mod):
        player = ZenLivePlayer(wid=999, on_end=end_reasons.append)

    raw_mpv: _FakeMPV = player.mpv_instance
    player.apply_video_settings("ewa_lanczossharp", False)
    raw_mpv.commands.clear()

    # play() çağrıldığında yeni dosya açılana kadar eski akıştan gelen end-file/eof bastırılmalı
    player.play("http://127.0.0.1:41111/dvr.m3u8", is_vod=False, start_pos=100.0, is_live_dvr=True)
    raw_mpv.event_handlers["end-file"](SimpleNamespace(as_dict=lambda: {"reason": "eof"}))
    raw_mpv.prop_handlers["eof-reached"]("eof-reached", True)
    raw_mpv.prop_handlers["idle-active"]("idle-active", True)
    assert end_reasons == []

    # start-file geldikten sonra gerçek bitiş bildirilmeli
    raw_mpv.event_handlers["start-file"](SimpleNamespace(as_dict=lambda: {}))
    raw_mpv.event_handlers["end-file"](SimpleNamespace(as_dict=lambda: {"reason": "eof"}))
    assert end_reasons == ["end-file eof"]

    # keep_playing=True: sessize alınmalı ama vid=no veya pause yapılmamalı, dönüşte shader yeniden derlenmemeli
    player.play("http://127.0.0.1:42222/live.m3u8", is_vod=False, is_live_dvr=False)
    raw_mpv.commands.clear()
    raw_mpv.mute = False
    raw_mpv.pause = False
    player.throttle_for_background(True, keep_playing=True)
    assert raw_mpv.mute is True
    assert raw_mpv.pause is False
    assert raw_mpv.props.get("vid") != "no"
    assert not any(c[:3] == ("change-list", "glsl-shaders", "clr") for c in raw_mpv.commands)

    with mock.patch.object(player, "return_to_live", wraps=player.return_to_live) as spy_rtl:
        player.throttle_for_background(False)
        assert spy_rtl.call_count == 0
        assert not any(c[:3] == ("change-list", "glsl-shaders", "clr") for c in raw_mpv.commands)

    # keep_playing=False -> vid=no olur, ardından keep_playing=True'ya canlı geçiş vid=auto açar
    player.throttle_for_background(True, keep_playing=False)
    assert raw_mpv.props["vid"] == "no"
    player.throttle_for_background(True, keep_playing=True)
    assert raw_mpv.props["vid"] == "auto"
    assert raw_mpv.mute is True


# ---------------------------------------------------------------------------
# 4. _VodHTTPServer EVENT Playlist ve Sınırlı _next_map Testleri
# ---------------------------------------------------------------------------


def test_vod_http_server_preserves_event_playlist_and_bounds_next_map() -> None:
    server = _VodHTTPServer(quality="best", referrer="https://kick.com/")
    try:
        playlist_url = "https://video.cdn.test/live/index.m3u8"
        event_lines_1 = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            "#EXT-X-TARGETDURATION:6",
            "#EXT-X-PLAYLIST-TYPE:EVENT",
            "#EXTINF:6.0,",
            "seg0.ts",
            "#EXTINF:6.0,",
            "seg1.ts",
            "#EXTINF:6.0,",
            "seg2.ts",
        ]
        out1 = server._build_media(playlist_url, event_lines_1).decode("utf-8")
        assert "#EXT-X-PLAYLIST-TYPE:EVENT" in out1
        assert "#EXT-X-PLAYLIST-TYPE:VOD" not in out1
        assert "#EXT-X-ENDLIST" not in out1
        assert len(server._next_map) == 3

        # Kayan pencere yenilemesi: eski segmentler (seg0, seg1) _next_map'ten temizlenmeli
        event_lines_2 = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            "#EXT-X-TARGETDURATION:6",
            "#EXT-X-PLAYLIST-TYPE:EVENT",
            "#EXTINF:6.0,",
            "seg2.ts",
            "#EXTINF:6.0,",
            "seg3.ts",
            "#EXTINF:6.0,",
            "seg4.ts",
        ]
        server._build_media(playlist_url, event_lines_2)
        assert "https://video.cdn.test/live/seg0.ts" not in server._next_map
        assert "https://video.cdn.test/live/seg1.ts" not in server._next_map
        assert len(server._next_map) == 3

        # ENDLIST geldiğinde VOD'a dönüşmeli ve #EXT-X-ENDLIST eklenmeli
        vod_lines = [*event_lines_2, "#EXT-X-ENDLIST"]
        out_vod = server._build_media(playlist_url, vod_lines).decode("utf-8")
        assert "#EXT-X-PLAYLIST-TYPE:VOD" in out_vod
        assert "#EXT-X-ENDLIST" in out_vod

        # build_playlist fallback yolu (EXTINF ve STREAM-INF olmadan) NameError vermemeli
        raw_fallback = "#EXTM3U\nhttps://video.cdn.test/live/seg9.ts\n".encode("utf-8")
        with mock.patch.object(server, "_fetch", return_value=raw_fallback):
            fb_out = server.build_playlist("https://video.cdn.test/live/raw.m3u8").decode("utf-8")
        assert "seg9.ts" in fb_out
    finally:
        server.closed = True
        server.server_close()


# ---------------------------------------------------------------------------
# 5. _LiveDvrMixin Zaman Çizelgesi, Geçişler ve Proxy Temizliği Testleri
# ---------------------------------------------------------------------------


class _MockDvrPlayer:
    def __init__(self, state: PlayerState) -> None:
        self.state = state
        self.play_calls: list[dict] = []
        self.seek_abs_calls: list[float] = []
        self.seek_rel_calls: list[float] = []
        self.return_to_live_calls: list[bool] = []
        self.throttled: bool = False
        self.muted: bool = False
        self.volume: int = 100
        self.speed: float = 1.0

    def get_state(self) -> PlayerState:
        return self.state

    def play(self, url: str, **kwargs) -> None:
        self.play_calls.append({"url": url, **kwargs})
        self.state.is_vod = bool(kwargs.get("is_vod", False))
        self.state.is_live_dvr = bool(kwargs.get("is_live_dvr", False))
        if self.state.is_live_dvr:
            self.state.position = float(kwargs.get("start_pos", 0.0))

    def seek_absolute(self, target: float) -> None:
        self.seek_abs_calls.append(float(target))
        self.state.position = float(target)

    def seek_relative(self, delta: float) -> None:
        self.seek_rel_calls.append(float(delta))
        if self.state.position is not None:
            self.state.position = max(0.0, self.state.position + float(delta))

    def return_to_live(self, *, force_seek: bool = False) -> bool:
        self.return_to_live_calls.append(bool(force_seek))
        return True

    def throttle_for_background(self, val: bool, *, keep_playing: bool = False) -> None:
        self.throttled = bool(val)
        if val:
            self.muted = True

    def apply_video_settings(self, **_kwargs) -> None:
        return

    def set_volume(self, vol: int) -> None:
        self.volume = int(vol)

    def set_mute(self, muted: bool) -> None:
        self.muted = bool(muted)

    def set_speed(self, speed: float) -> None:
        self.speed = float(speed)


class _DvrHarness(_TabsMixin, _LiveDvrMixin):
    MAX_STREAM_TABS = 8

    def __init__(self, provider: SimpleNamespace) -> None:
        self.provider = provider
        self.toasts: list[tuple[str, str]] = []
        self.app = SimpleNamespace(
            current_user=User(id=1, username="u", display_name="U"),
            current_prefs=UserPreferences(user_id=1, volume=90, boost=100, muted=False),
            registry=SimpleNamespace(get=lambda _pid: provider, all=lambda: [provider]),
            run_bg=lambda fn, name="": fn(),
            call_ui=lambda fn: fn(),
            toast=SimpleNamespace(show=lambda msg, kind="info", **_kw: self.toasts.append((msg, kind))),
            db=SimpleNamespace(set_app_state=lambda *_a: None, get_app_state=lambda *_a: None),
            topbar=SimpleNamespace(set_navigation_state=lambda *_a: None),
            update_window_title=lambda **_kw: None,
            channels=[],
            active_platform_id="kick",
        )
        self.theme_manager = SimpleNamespace(current=SimpleNamespace(id="zen_dark", danger="#EF4444"))
        self.platform_id = "kick"
        self.active_channel: ChannelInfo | None = None
        self.active_vod = None
        self._is_vod_playing = False
        self._user_stopped = False
        self._vod_panel_open = False
        self._current_quality = "En iyi"
        self._current_speed = 1.0
        self._scrubbing = False
        self._stream_tabs: list[_StreamTab] = []
        self._active_tab_id: str | None = None
        self._restored_tabs_for_user_id: int | None = 1
        self._player_ui_cache: dict[str, object] = {}
        self._state_lock = threading.Lock()
        self._latest_state = PlayerState()
        self._reconnect_after_id = None
        self._reconnect_attempts = 0
        self.player: _MockDvrPlayer | None = None
        self.timers: list[tuple[int, object]] = []

    def after(self, delay_ms: int, callback: object = None, *_args: object) -> str:
        self.timers.append((delay_ms, callback))
        return f"after#{len(self.timers)}"

    def winfo_exists(self) -> bool:
        return True

    def _flush_player_state_ui(self) -> None:
        return

    def _render_stream_tabs(self) -> None:
        return

    def _apply_pane_visibility(self) -> None:
        return

    def _cancel_video_pointer_gesture(self, **_kwargs) -> None:
        return

    def _render_sidebar_channels(self, **_kwargs) -> None:
        return

    def _connect_chat_for(self, **_kwargs) -> None:
        return

    def _hide_overlay(self) -> None:
        return

    def _update_header_for_tab(self, _tab: _StreamTab) -> None:
        return

    def _update_loading_ui_for_tab(self, _tab: _StreamTab) -> None:
        return

    def _start_tab_playback(self, _tab: _StreamTab, **_kwargs) -> None:
        return


def _make_dvr_harness(*, dvr_ok: bool = True) -> tuple[_DvrHarness, _StreamTab, _MockDvrPlayer, dict]:
    stopped_vod_proxies: list[str] = []
    stopped_live_proxies: list[str] = []

    def _resolve_dvr(dvr_info: LiveDvrInfo, quality: str = "best") -> StreamResult:
        if not dvr_ok:
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug=dvr_info.channel_slug,
                quality=quality,
                is_vod=False,
                is_live_dvr=True,
                error="DVR çözümlenemedi",
            )
        return StreamResult(
            ok=True,
            platform="kick",
            channel_slug=dvr_info.channel_slug,
            url="http://127.0.0.1:49001/tok/m?u=https%3A%2F%2Fstream.kick.com%2Fdvr.m3u8",
            quality=quality,
            is_vod=False,
            is_live_dvr=True,
            headers={"Referer": "https://kick.com/", "raw_url": "https://stream.kick.com/dvr.m3u8"},
        )

    def _get_stream(slug: str, quality: str = "best") -> StreamResult:
        return StreamResult(
            ok=True,
            platform="kick",
            channel_slug=slug,
            url="http://127.0.0.1:49002/",
            quality=quality,
            is_vod=False,
        )

    prov = SimpleNamespace(
        resolve_live_dvr_url=_resolve_dvr,
        get_stream_url=_get_stream,
        stop_vod_proxy=stopped_vod_proxies.append,
        stop_stream_proxy=stopped_live_proxies.append,
    )
    h = _DvrHarness(prov)

    ch = ChannelInfo(platform="kick", channel_slug="xqc", display_name="xQc", is_live=True)
    # 3600sn süren canlı yayın; yerel RAM tamponu son 60 saniye (100.0..160.0)
    player = _MockDvrPlayer(PlayerState(position=159.0, seekable_range=(100.0, 160.0), is_vod=False, is_live_dvr=False))
    tab = _StreamTab(
        tab_id="live:kick:xqc",
        platform="kick",
        channel=ch,
        vod=None,
        is_vod=False,
        title="xQc",
        surface=SimpleNamespace(lift=lambda: None),  # type: ignore[arg-type]
        player=player,  # type: ignore[arg-type]
        started=True,
        dvr_info=LiveDvrInfo(
            available=True,
            platform="kick",
            channel_slug="xqc",
            vod_id="11111111-2222-3333-4444-555555555555",
            vod_url="https://kick.com/xqc/videos/11111111-2222-3333-4444-555555555555",
            duration_seconds=3600.0,
            fetched_at=time.monotonic(),
        ),
    )
    h._stream_tabs.append(tab)
    h._active_tab_id = tab.tab_id
    h.active_channel = ch
    h.player = player
    return h, tab, player, {"vod": stopped_vod_proxies, "live": stopped_live_proxies}


def test_live_dvr_timeline_math_local_seek_dvr_enter_and_live_exit_without_proxy_leak() -> None:
    h, tab, player, stopped = _make_dvr_harness(dvr_ok=True)

    # 1) Yerel tampon içi sarma (3570s >= 3600 - 60 = 3540s) -> düşük gecikmeli canlıda kalmalı
    h._seek_live_timeline_absolute(3570.0)
    assert tab.dvr_mode is False
    assert len(player.play_calls) == 0
    assert len(player.seek_abs_calls) == 1
    assert player.seek_abs_calls[-1] == pytest.approx(130.0, abs=0.6)

    # 2) Yerel tampon öncesi sarma (1200s < 3540s) -> tam konumda DVR moduna geçmeli
    h._seek_live_timeline_absolute(1200.0)
    assert tab.dvr_mode is True
    assert len(player.play_calls) == 1
    assert player.play_calls[-1]["is_live_dvr"] is True
    assert player.play_calls[-1]["is_vod"] is False
    assert player.play_calls[-1]["start_pos"] == pytest.approx(1200.0, abs=0.5)
    assert stopped["live"] == ["xqc"]
    dvr_proxy_url = tab.dvr_resolved_url
    assert dvr_proxy_url.startswith("http://127.0.0.1:")

    # 3) DVR sekmesinden başka sekmeye geçip geri dönünce DVR durumu ve ses açma korunmalı
    ch2 = ChannelInfo(platform="kick", channel_slug="other", display_name="Other", is_live=True)
    p2 = _MockDvrPlayer(PlayerState(position=50.0, is_vod=False, is_live_dvr=False))
    tab2 = _StreamTab(
        tab_id="live:kick:other",
        platform="kick",
        channel=ch2,
        vod=None,
        is_vod=False,
        title="Other",
        surface=SimpleNamespace(lift=lambda: None),  # type: ignore[arg-type]
        player=p2,  # type: ignore[arg-type]
        started=True,
    )
    h._stream_tabs.append(tab2)

    h.switch_stream_tab(tab2.tab_id)
    assert player.throttled is True
    assert tab.dvr_mode is True

    h.switch_stream_tab(tab.tab_id)
    assert tab.dvr_mode is True
    assert player.throttled is False
    assert player.muted is False

    # 4) LIVE düğmesine basınca düşük gecikmeli canlıya dönmeli ve eski DVR proxy'sini kapatmalı
    h._return_active_tab_to_live()
    assert tab.dvr_mode is False
    assert player.play_calls[-1]["is_live_dvr"] is False
    assert player.play_calls[-1]["is_vod"] is False
    assert dvr_proxy_url in stopped["vod"]
    assert tab.dvr_resolved_url == ""

    # 5) Tekrar DVR'a gir, sonra sürgüyü canlı uca (3596s) çek -> canlıya dönmeli ve proxy kapatmalı
    h._seek_live_timeline_absolute(500.0)
    assert tab.dvr_mode is True
    second_dvr_url = tab.dvr_resolved_url
    h._seek_live_timeline_absolute(3596.0)
    assert tab.dvr_mode is False
    assert second_dvr_url in stopped["vod"]


def test_live_dvr_resolve_failure_falls_back_gracefully_without_stopping_live() -> None:
    h, tab, player, stopped = _make_dvr_harness(dvr_ok=False)

    # DVR çözümleme başarısız olunca canlı yayın kesilmemeli, yerel tampon başına sarılmalı
    h._seek_live_timeline_absolute(600.0)
    assert tab.dvr_mode is False
    assert tab.dvr_info is not None and tab.dvr_info.available is False
    assert len(player.play_calls) == 0
    assert player.seek_abs_calls[-1] == pytest.approx(100.2, abs=0.1)
    assert stopped["live"] == []
    assert any(kind == "warning" for _, kind in h.toasts)


def test_quality_change_in_dvr_mode_resets_dvr_and_disposes_proxy() -> None:
    h, tab, _player, stopped = _make_dvr_harness(dvr_ok=True)
    h.app.save_user_preferences = lambda *_a, **_kw: None

    h._seek_live_timeline_absolute(900.0)
    assert tab.dvr_mode is True
    old_dvr_url = tab.dvr_resolved_url
    assert old_dvr_url

    h._on_quality_changed("720p60")
    assert tab.dvr_mode is False
    assert tab.dvr_resolved_url == ""
    assert old_dvr_url in stopped["vod"]


def test_live_dvr_relative_seek_past_local_buffer_and_orphan_proxy_cleanup() -> None:
    h, tab, player, stopped = _make_dvr_harness(dvr_ok=True)

    # Yerel tamponun (100..160) hemen başındayken (-10s) geri sarma DVR modunu tam zamanla başlatmalı
    player.state.position = 102.0  # canlı uçtan 58s geride -> timeline 3542s
    h._seek_live_timeline_relative(-10.0)
    assert tab.dvr_mode is True
    assert player.play_calls[-1]["is_live_dvr"] is True
    assert player.play_calls[-1]["start_pos"] == pytest.approx(3532.0, abs=1.0)

    # Eski (stale) bir DVR çözümlemesi gelirse yetim VOD proxy kapatılmalı
    stale_dvr_res = StreamResult(
        ok=True,
        platform="kick",
        channel_slug="xqc",
        url="http://127.0.0.1:49999/tok/m?u=https%3A%2F%2Fstream.kick.com%2Forphan.m3u8",
        quality="best",
        is_vod=False,
        is_live_dvr=True,
    )
    h._on_dvr_resolved_ui(tab.tab_id, tab.req_seq - 1, stale_dvr_res, "best")
    assert stale_dvr_res.url in stopped["vod"]

    # DVR içinde devam eden canlıya-dönüş (dvr_transitioning=True) varken tekrar geri sarılırsa
    # bekleyen dönüş iptal edilmeli ve gecikmeli gelen canlı sonuç yetim proxy'yi kapatmalı
    tab.dvr_transitioning = True
    stale_live_req = tab.req_seq
    h._seek_live_timeline_absolute(1500.0)
    assert tab.dvr_transitioning is False
    assert tab.req_seq > stale_live_req

    stale_live_res = StreamResult(
        ok=True,
        platform="kick",
        channel_slug="xqc",
        url="http://127.0.0.1:49998/",
        quality="best",
        is_vod=False,
    )
    stopped["live"].clear()
    h._on_live_restored_ui(tab.tab_id, stale_live_req, stale_live_res)
    assert tab.dvr_mode is True
    assert "xqc" in stopped["live"]


def test_live_dvr_prevents_premature_live_snap_and_recovers_from_eof_or_glitch() -> None:
    h, tab, player, _stopped = _make_dvr_harness(dvr_ok=True)
    h._live_delayed = False
    h._seek_min = 0.0
    h._seek_max = 3600.0
    h._control_bars = ()

    class _DummyWidget:
        def __init__(self) -> None:
            self.last_val = None

        def winfo_manager(self) -> bool:
            return True

        def pack(self, **_kw) -> None:
            return

        def configure(self, **_kw) -> None:
            return

        def set(self, v: float) -> None:
            self.last_val = float(v)

    bar = SimpleNamespace(
        live_edge_btn=_DummyWidget(),
        time_lbl=_DummyWidget(),
        seek_slider=_DummyWidget(),
    )
    h.live_edge_btn = bar.live_edge_btn
    h._control_bars = (bar,)
    h._seek_style_kwargs = lambda: {}

    # 1) Doğrusal tamponun başındaki (<12s marj) konuma sarma doğrudan DVR'a geçmeli
    # Tampon aralığı 3540..3600 -> 3545s (< 3540 + 12 = 3552) DVR açmalı
    h._seek_live_timeline_absolute(3545.0)
    assert tab.dvr_mode is True

    # 2) Asenkron DVR geçişi sürerken (dvr_mode=False, dvr_transitioning=True) slider canlıya zıplamamalı
    tab.dvr_mode = False
    tab.dvr_transitioning = True
    tab.dvr_target_pos = 1200.0
    stale_live_state = PlayerState(position=159.0, seekable_range=(100.0, 160.0), is_vod=False, is_live_dvr=False)
    assert h._flush_live_dvr_state_ui(stale_live_state, tab) is True
    assert bar.seek_slider.last_val == pytest.approx(1200.0, abs=1.0)
    assert h._live_delayed is True

    # 3) DVR kuyruk taşması nedeniyle erken EOF -> canlıya atmak yerine güvenli kuyruğa (dur - 6s) sarmalı
    tab.dvr_transitioning = False
    tab.dvr_mode = True
    tab.dvr_entered_at = time.monotonic()
    tab.dvr_target_pos = 3598.0
    tab.dvr_eof_recoveries = 0
    player.state.is_live_dvr = True
    player.state.duration = 3600.0
    player.state.position = 3599.5
    player.seek_abs_calls.clear()
    h._handle_dvr_stream_ended(tab, "end-file eof")
    assert tab.dvr_mode is True
    assert player.seek_abs_calls[-1] == pytest.approx(3594.0, abs=0.5)

    # 4) Geçmişte (1000s) izlerken geçici hata -> canlıya atmak yerine aynı konumdan DVR kurtarmalı
    tab.dvr_entered_at = time.monotonic() - 30.0
    tab.dvr_eof_recoveries = 0
    player.state.position = 1000.0
    player.play_calls.clear()
    h._handle_dvr_stream_ended(tab, "end-file error")
    assert tab.dvr_mode is True
    assert player.play_calls[-1]["is_live_dvr"] is True
    assert player.play_calls[-1]["start_pos"] == pytest.approx(1000.0, abs=0.5)

    # 5) Gerçekten canlı uca yetişince (age >= 5s, behind <= 45s) düşük gecikmeli canlıya dönmeli
    tab.dvr_entered_at = time.monotonic() - 60.0
    player.state.position = 3580.0
    h._handle_dvr_stream_ended(tab, "eof-reached")
    assert tab.dvr_mode is False


def test_keep_bg_streams_playing_mutes_background_and_avoids_pause() -> None:
    h, tab1, _p1, _ = _make_dvr_harness(dvr_ok=True)
    h.app.current_prefs.extra["keep_bg_streams_playing"] = True

    calls: list[tuple[bool, bool]] = []

    class _BgSpyPlayer(_MockDvrPlayer):
        def throttle_for_background(self, val: bool, *, keep_playing: bool = False) -> None:
            calls.append((bool(val), bool(keep_playing)))
            self.throttled = bool(val)
            if val:
                self.muted = True

    spy_p1 = _BgSpyPlayer(PlayerState(position=100.0, is_vod=False, is_live_dvr=False))
    tab1.player = spy_p1  # type: ignore[assignment]
    h.player = spy_p1  # type: ignore[assignment]

    ch2 = ChannelInfo(platform="kick", channel_slug="bgch", display_name="BgCh", is_live=True)
    spy_p2 = _BgSpyPlayer(PlayerState(position=50.0, is_vod=False, is_live_dvr=False))
    tab2 = _StreamTab(
        tab_id="live:kick:bgch",
        platform="kick",
        channel=ch2,
        vod=None,
        is_vod=False,
        title="BgCh",
        surface=SimpleNamespace(lift=lambda: None),  # type: ignore[arg-type]
        player=spy_p2,  # type: ignore[arg-type]
        started=True,
    )
    h._stream_tabs.append(tab2)

    h.switch_stream_tab(tab2.tab_id)
    assert calls[0] == (True, True)
    assert spy_p1.muted is True
    assert spy_p2.muted is False


def test_return_to_live_reuses_running_stream_and_expires_after_a_while() -> None:
    h, tab, player, stopped = _make_dvr_harness(dvr_ok=True)
    active = {"on": True}
    h.provider.is_stream_proxy_active = lambda _slug: active["on"]
    resolved: list[str] = []
    original = h.provider.get_stream_url
    h.provider.get_stream_url = lambda slug, quality="best": (resolved.append(slug), original(slug, quality))[1]
    tab.resolved_url = "http://127.0.0.1:49002/"

    # Kayda geçince canlı yayın kapanmaz; CANLI'ya basınca yeniden çözümlenmeden devam eder
    h._seek_live_timeline_absolute(1200.0)
    assert tab.dvr_mode is True
    assert stopped["live"] == []
    h._exit_live_dvr_to_live(tab)
    assert tab.dvr_mode is False
    assert resolved == []
    assert player.play_calls[-1]["url"] == "http://127.0.0.1:49002/"
    stale_expiry = h.timers[-1][1]

    # Proxy bu arada kapandıysa yayın baştan çözümlenir
    h._seek_live_timeline_absolute(1200.0)
    active["on"] = False
    h._exit_live_dvr_to_live(tab)
    assert resolved == ["xqc"]

    # Eski zamanlayıcı yeni oturumu etkilemez, süresi dolan yayın kapatılır
    tab.resolved_url = "http://127.0.0.1:49002/"
    stopped["live"].clear()
    h._seek_live_timeline_absolute(1200.0)
    assert callable(stale_expiry)
    stale_expiry()
    assert stopped["live"] == []
    h.timers[-1][1]()  # type: ignore[operator]
    assert stopped["live"] == ["xqc"]


def test_live_dvr_prefetch_is_shared_with_the_first_drag() -> None:
    h, tab, player, _stopped = _make_dvr_harness(dvr_ok=True)
    calls: list[str] = []
    original = h.provider.resolve_live_dvr_url
    h.provider.resolve_live_dvr_url = lambda info, quality="best": (calls.append(quality), original(info, quality))[1]
    jobs: list = []
    h.app.run_bg = lambda fn, name="": jobs.append(fn)

    # Fare çubuğun üzerine gelince adres çözülmeye başlar; sürükleme aynı işi bekler
    h._prefetch_live_dvr()
    h._prefetch_live_dvr()
    assert len(jobs) == 1
    h._seek_live_timeline_absolute(1200.0)
    assert len(jobs) == 1
    jobs.pop()()
    assert len(calls) == 1
    assert tab.dvr_mode is True
    assert player.play_calls[-1]["start_pos"] == pytest.approx(1200.0, abs=0.5)


def _missing_recording_harness(answers: list[bool]) -> tuple[_DvrHarness, _StreamTab, list[str]]:
    """Kaydı ilk sorgularda bulunamayan, ``answers`` sırasıyla yanıt veren bir canlı sekme kurar."""
    h, tab, _player, _ = _make_dvr_harness()
    asked: list[str] = []

    def _info(slug: str) -> LiveDvrInfo:
        found = answers[min(len(asked), len(answers) - 1)]
        asked.append(slug)
        return LiveDvrInfo(
            available=found, platform="kick", channel_slug=slug, started_at_epoch=time.time() - 3600.0
        )

    h.provider.get_live_dvr_info = _info
    tab.started = True
    tab.dvr_info = None
    h.timers.clear()
    return h, tab, asked


def test_missing_recording_is_asked_again_until_it_appears() -> None:
    h, tab, asked = _missing_recording_harness([False, False, True])
    h._probe_tab_live_dvr_async(tab)
    assert not h._has_live_dvr_timeline(tab)
    delays: list[int] = []
    while h.timers:
        delay, again = h.timers.pop(0)
        delays.append(delay)
        again()
    assert delays == [15000, 30000]
    assert len(asked) == 3
    assert h._has_live_dvr_timeline(tab), "kayıt sonradan açılınca zaman çizelgesi yayının tamamını kapsamalı"


def test_recording_retry_stops_for_closed_or_restarted_tab() -> None:
    h, tab, asked = _missing_recording_harness([False])
    h._probe_tab_live_dvr_async(tab)
    stale = h.timers.pop(0)[1]
    h._probe_tab_live_dvr_async(tab)
    stale()
    assert len(asked) == 2, "yeni sorgu başlayınca eski zamanlayıcı yok sayılmalı"
    h._stream_tabs.remove(tab)
    h.timers.pop(0)[1]()
    assert len(asked) == 2


def test_seeking_back_without_recording_asks_right_away_but_not_repeatedly() -> None:
    h, tab, asked = _missing_recording_harness([False, True])
    h._probe_tab_live_dvr_async(tab)
    h._seek_live_timeline_relative(-10.0)
    assert len(asked) == 1, "az önce sorulduysa yineleme"
    tab.dvr_probe_at -= 10.0
    h._seek_live_timeline_relative(10.0)
    assert len(asked) == 1
    h._seek_live_timeline_relative(-10.0)
    assert len(asked) == 2
    assert h._has_live_dvr_timeline(tab)


def test_recording_that_never_opens_is_not_retried_forever() -> None:
    h, tab, _player, _ = _make_dvr_harness(dvr_ok=False)
    tab.started = True
    h.provider.get_live_dvr_info = lambda slug: LiveDvrInfo(
        available=True, platform="kick", channel_slug=slug, started_at_epoch=time.time() - 3600.0
    )
    for _ in range(h._DVR_MAX_OPEN_FAILURES):
        h.timers.clear()
        h._enter_live_dvr_mode(tab, 100.0)
        for _delay, again in list(h.timers):
            again()
    assert tab.dvr_open_failures == h._DVR_MAX_OPEN_FAILURES
    assert tab.dvr_info is not None and tab.dvr_info.available is False
