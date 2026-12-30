"""Bölüm 3 denetim düzeltmeleri (3.1 - 3.22) için çevrimdışı birim ve entegrasyon testleri."""

from __future__ import annotations

import base64
import hashlib
import http.client
import importlib
import io
import json
import os
import socket
import struct
import sys
import threading
import time
import tkinter as tk
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
import pytest
from PIL import Image

import core.config as cfg
import core.player as player_mod
import main as main_mod
from assets.media_cache import MediaCache
from auth.auth_service import AuthService
from auth.oauth_server import OAuthLoopbackServer
from auth.platform_oauth import KickOAuthManager, TwitchOAuthManager
from core.models import ChatMessage, User, UserPreferences, VodInfo
from core.player import ZenLivePlayer, _redact_url_queries
from core.proxy import (
    _HTTP_POOL_MAX_SIZE,
    _SHARED_SSL_CONTEXT,
    StreamlinkProxy,
    VodUrlBlockedError,
    _VodHTTPServer,
    _get_thread_http_pool,
    _put_thread_http_pool,
    parse_hls_master_qualities,
    run_streamlink,
)
from providers.kick_provider import KickProvider
from providers.twitch_provider import TwitchProvider
from providers.ws_client import ChatHandle, MiniWS
from themes.theme_manager import ThemeManager
from ui.player.chat_pane import _ChatPaneMixin, _KICK_EMOTE_RE, _resolve_sub_badge_url


# ---------------------------------------------------------------------------
# 3.1 Farklı hesap bağlanınca eski refresh_token sızmamalı
# ---------------------------------------------------------------------------


def test_upsert_linked_account_clears_refresh_token_when_user_changes(db) -> None:
    user = AuthService(db).ensure_default_workspace()
    db.upsert_linked_account(
        user_id=user.id,
        platform="twitch",
        platform_user_id="1001",
        platform_username="user_a",
        display_name="User A",
        access_token="tok_a",
        refresh_token="ref_a",
    )
    # Aynı kullanıcı boş refresh_token ile güncellenirse ref_a korunabilir
    same = db.upsert_linked_account(
        user_id=user.id,
        platform="twitch",
        platform_user_id="1001",
        platform_username="user_a",
        display_name="User A",
        access_token="tok_a2",
        refresh_token="",
    )
    assert same.refresh_token == "ref_a"

    # Farklı platform_user_id boş refresh_token ile gelirse eski ref_a kesinlikle silinmeli
    diff = db.upsert_linked_account(
        user_id=user.id,
        platform="twitch",
        platform_user_id="2002",
        platform_username="user_b",
        display_name="User B",
        access_token="tok_b",
        refresh_token="",
    )
    assert diff.refresh_token == ""


# ---------------------------------------------------------------------------
# 3.2 Eşzamanlı ikinci OAuth authorize çağrısı reddedilmeli
# ---------------------------------------------------------------------------


def test_oauth_authorize_rejects_concurrent_flow_for_twitch_and_kick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TWITCH_CLIENT_ID", "tw_cid")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "tw_sec")
    monkeypatch.setenv("KICK_CLIENT_ID", "k_cid")
    monkeypatch.setenv("KICK_CLIENT_SECRET", "k_sec")

    for mgr in (TwitchOAuthManager(redirect_port=0), KickOAuthManager(redirect_port=0)):
        started = threading.Event()
        release = threading.Event()

        class _BlockingSrv:
            def __init__(self, *a, **kw) -> None:
                self.redirect_uri = "http://localhost:17563/callback"

            def __enter__(self):
                started.set()
                return self

            def __exit__(self, *a):
                return None

            def wait(self, timeout=180.0):
                release.wait(timeout=3.0)
                return SimpleNamespace(
                    cancelled=True,
                    error="",
                    error_description="",
                    state="",
                    code="",
                    access_token="",
                    raw_params={},
                )

        with mock.patch("auth.platform_oauth.OAuthLoopbackServer", _BlockingSrv):
            box = []
            t = threading.Thread(
                target=lambda: box.append(mgr.authorize(timeout=2.0, open_browser=False)),
                daemon=True,
            )
            t.start()
            assert started.wait(timeout=2.0)

            res2 = mgr.authorize(timeout=1.0, open_browser=False)
            assert res2.ok is False
            assert "devam eden" in res2.error

            release.set()
            t.join(timeout=2.0)
            assert len(box) == 1 and box[0].ok is False


# ---------------------------------------------------------------------------
# 3.3 Twitch client_id doğrulama, beklenmeyen profil biçimi ve POST implicit
# ---------------------------------------------------------------------------


def test_oauth_validate_client_id_profile_shapes_and_post_implicit_flow() -> None:
    tw = TwitchOAuthManager(client_id="expected_cid", client_secret="")
    with mock.patch(
        "auth.platform_oauth.http_request_json",
        return_value=(200, {"user_id": "1", "client_id": "other_cid", "expires_in": 3600}, ""),
    ):
        assert tw.validate_token("tok") is None

    with mock.patch(
        "auth.platform_oauth.http_request_json",
        return_value=(200, {"user_id": "1", "client_id": "expected_cid", "expires_in": 3600}, ""),
    ):
        assert tw.validate_token("tok") is not None

    with mock.patch("auth.platform_oauth.http_request_json", return_value=(200, {"data": ["bad"]}, "")):
        with pytest.raises(RuntimeError):
            tw.fetch_current_user("tok")

    kick = KickOAuthManager(client_id="kid")
    with mock.patch("auth.platform_oauth.http_request_json", return_value=(200, {"unexpected": 1}, "")):
        with pytest.raises(RuntimeError):
            kick.fetch_current_user("tok")

    # Implicit akış GET sayfası token'ı query'ye taşımamalı, POST ile alabilmeli
    with OAuthLoopbackServer(port=0, expected_state="st123") as srv:
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3.0)
        try:
            c.request("GET", "/callback", headers={"Host": f"127.0.0.1:{srv.port}"})
            html = c.getresponse().read().decode("utf-8")
            assert "method:'POST'" in html
            assert "window.location.replace" not in html

            body = "access_token=tok_secret&state=st123&token_type=bearer"
            c.request(
                "POST",
                "/callback",
                body=body,
                headers={
                    "Host": f"127.0.0.1:{srv.port}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Content-Length": str(len(body)),
                },
            )
            resp = c.getresponse()
            assert resp.status == 200
            resp.read()
        finally:
            c.close()
        cb = srv.wait(timeout=2.0)
        assert cb.access_token == "tok_secret"
        assert cb.state == "st123"


# ---------------------------------------------------------------------------
# 3.4 Bozuk kanallar.json güvenli işlenmeli ve işaretlenmeli
# ---------------------------------------------------------------------------


def test_import_legacy_kanallar_isolates_corrupt_entries_and_marks_imported(db, tmp_path: Path) -> None:
    auth = AuthService(db)
    user = auth.ensure_default_workspace()
    bad_json = tmp_path / "kanallar.json"
    bad_json.write_text(
        json.dumps(
            {
                "kanallar": [{"bad": 1}, "ValidChan"],
                "vodlar": [{"id": "v1", "link": "https://kick.com/validchan/videos/v1", "ad": "Ok"}],
                "vod_konum": {"v1": {"k": "not_a_number", "s": float("nan")}},
                "ses": "bozuk",
                "chat_gecikme": "nan",
            }
        ),
        encoding="utf-8",
    )
    summary = auth.import_legacy_kanallar(user.id, path=str(bad_json))
    assert summary["channels"] == 1
    assert summary["vods"] == 1
    assert db.get_app_state(f"legacy_prefs_imported_{user.id}") == "1"

    # Tamamen geçersiz JSON bile işaretlenip çökmemeli
    user2 = db.create_user(username="u2", display_name="U2")
    broken_json = tmp_path / "broken.json"
    broken_json.write_text("{not_json", encoding="utf-8")
    assert auth.import_legacy_kanallar(user2.id, path=str(broken_json)) == {
        "channels": 0,
        "vods": 0,
        "preferences": 0,
    }
    assert db.get_app_state(f"legacy_prefs_imported_{user2.id}") == "1"


# ---------------------------------------------------------------------------
# 3.5 Eski kimlik verisi temizliği ve gerçek "Bağlantıyı kaldır"
# ---------------------------------------------------------------------------


def test_cleanup_legacy_credentials_and_disconnect_linked_account(db) -> None:
    u = db.create_user(username="legacy_u", display_name="Legacy", password_hash="h", password_salt="s")
    db.create_session(u.id, "tok1", "2099-01-01T00:00:00+00:00")
    db.upsert_linked_account(
        user_id=u.id,
        platform="twitch",
        platform_user_id="99",
        platform_username="tw99",
        display_name="TW99",
        access_token="acc_99",
    )

    auth = AuthService(db)
    auth.ensure_default_workspace()
    assert db.get_active_session("tok1") is None

    with mock.patch("auth.platform_oauth.TwitchOAuthManager.revoke_token", return_value=True) as rev_mock:
        assert auth.disconnect_linked_account(u.id, "twitch") is True
        rev_mock.assert_called_once_with("acc_99")
    assert db.get_linked_account(u.id, "twitch") is None


# ---------------------------------------------------------------------------
# 3.6 mpv günlüğündeki imzalı URL sorguları temizlenmeli
# ---------------------------------------------------------------------------


def test_mpv_log_redacts_signed_url_queries() -> None:
    sample = 'Opening https://cdn.example.com/live/master.m3u8?token=SECRET123&sig=ABC "ok"'
    redacted = _redact_url_queries(sample)
    assert "SECRET123" not in redacted
    assert "sig=ABC" not in redacted
    assert "https://cdn.example.com/live/master.m3u8" in redacted

    logged: list[str] = []
    fake_mod = SimpleNamespace(
        MPV=lambda **_kw: SimpleNamespace(
            property_observer=lambda _n: (lambda fn: fn),
            event_callback=lambda _n: (lambda fn: fn),
            terminate=lambda: None,
        )
    )
    with mock.patch("core.player.mpv", fake_mod), mock.patch("core.player.write_mpv_log"):
        p = ZenLivePlayer(wid=1, on_log=logged.append)
        p._mpv_log_handler("warn", "ffmpeg", "Failed https://secret.cdn/seg.ts?auth=TOPSECRET")
    assert any("https://secret.cdn/seg.ts" in line and "TOPSECRET" not in line for line in logged)


# ---------------------------------------------------------------------------
# 3.7 + 3.8 get_stream_url kapanış yarışı ve --no-config
# ---------------------------------------------------------------------------


def test_provider_get_stream_url_aborts_on_close_race() -> None:
    for prov_cls in (KickProvider, TwitchProvider):
        prov = prov_cls()
        prov.close()
        res = prov.get_stream_url("somechan")
        assert res.ok is False

        prov2 = prov_cls()
        fake_proxy = mock.MagicMock()

        def _start_and_close(*_a, **_kw):
            prov2._closed = True
            return "http://127.0.0.1:9999/tok/stream", None

        fake_proxy.start.side_effect = _start_and_close
        with mock.patch("providers.kick_provider.StreamlinkProxy", return_value=fake_proxy), mock.patch(
            "providers.twitch_provider.StreamlinkProxy", return_value=fake_proxy
        ):
            res2 = prov2.get_stream_url("somechan")
        assert res2.ok is False
        fake_proxy.stop.assert_called_once()


def test_streamlink_commands_always_include_no_config() -> None:
    cmd = StreamlinkProxy._build_stdout_cmd("https://twitch.tv/a", "best", [])
    assert "--no-config" in cmd

    captured: list[list[str]] = []

    class _FakeProc:
        _handle = 0
        returncode = 0

        def communicate(self, timeout=30.0):
            return "https://cdn.example/s.m3u8\n", ""

    def _fake_popen(args, **_kw):
        captured.append(list(args))
        return _FakeProc()

    with mock.patch("core.proxy.subprocess.Popen", side_effect=_fake_popen):
        run_streamlink(["--stream-url", "--", "https://twitch.tv/a", "best"])
    assert captured and "--no-config" in captured[0]


# ---------------------------------------------------------------------------
# 3.9 curl.exe tam System32 yoluyla çağrılmalı
# ---------------------------------------------------------------------------


def test_kick_public_channel_uses_full_system32_curl_path(monkeypatch: pytest.MonkeyPatch) -> None:
    mgr = KickOAuthManager()
    called_cmds: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        called_cmds.append(list(cmd))
        return SimpleNamespace(stdout='{"slug":"testch"}', returncode=0)

    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    with (
        mock.patch("auth.platform_oauth._curl_cffi", None),
        mock.patch("auth.platform_oauth.http_request_json", return_value=(403, {}, "")),
        mock.patch("os.path.isfile", return_value=True),
        mock.patch("auth.platform_oauth.subprocess.run", side_effect=_fake_run),
    ):
        status, data = mgr._fetch_public_channel("https://kick.com/api/v2/channels/testch")
    assert status == 200 and data["slug"] == "testch"
    assert called_cmds[0][0].lower().endswith(r"\system32\curl.exe")


# ---------------------------------------------------------------------------
# 3.10 + 3.12 Arama sırası (_MEIPASS önce), .env izin listesi ve FALLBACK_SHADER_PATH
# ---------------------------------------------------------------------------


def test_frozen_search_order_and_env_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # FALLBACK_SHADER_PATH kaldırılmış olmalı
    assert not hasattr(cfg, "FALLBACK_SHADER_PATH")

    # .env bilinmeyen anahtarları os.environ'a enjekte edememeli
    env_p = tmp_path / ".env"
    env_p.write_text("EVIL_INJECTED_VAR=1\nTWITCH_CLIENT_ID=ok_id\n", encoding="utf-8")
    monkeypatch.delenv("EVIL_INJECTED_VAR", raising=False)
    monkeypatch.delenv("TWITCH_CLIENT_ID", raising=False)
    parsed = cfg.load_env(str(env_p))
    assert parsed == {"TWITCH_CLIENT_ID": "ok_id"}
    assert "EVIL_INJECTED_VAR" not in os.environ

    # FROZEN modda _MEIPASS APP_DIR'den önce gelmeli
    meipass_dir = tmp_path / "_meipass"
    app_dir = tmp_path / "app"
    meipass_dir.mkdir()
    app_dir.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass_dir), raising=False)
    monkeypatch.setattr(sys, "executable", str(app_dir / "ZenLive.exe"))
    try:
        reloaded = importlib.reload(cfg)
        assert reloaded.SEARCH_DIRS[0] == os.path.abspath(str(meipass_dir))
    finally:
        monkeypatch.delattr(sys, "frozen", raising=False)
        monkeypatch.delattr(sys, "_MEIPASS", raising=False)
        importlib.reload(cfg)


# ---------------------------------------------------------------------------
# 3.11 Windows tek kopya Mutex kontrolü
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Mutex testi")
def test_windows_single_instance_mutex_blocks_second_instance() -> None:
    name = f"Local\\ZenLive_TestMutex_{os.getpid()}_{time.time_ns()}"
    h1, dup1 = main_mod._acquire_single_instance_mutex(name)
    assert h1 is not None and dup1 is False
    try:
        h2, dup2 = main_mod._acquire_single_instance_mutex(name)
        assert h2 is None and dup2 is True
    finally:
        main_mod._release_single_instance_mutex(h1)


# ---------------------------------------------------------------------------
# 3.13 HLS URI ayrıştırma ve kontrol karakteri koruması
# ---------------------------------------------------------------------------


def test_vod_playlist_rejects_unquoted_local_uri_and_control_chars() -> None:
    srv = _VodHTTPServer()
    try:
        # Tırnaksız URI=http://127.0.0.1/... artık bypass edememeli, reddedilmeli
        with pytest.raises(VodUrlBlockedError):
            srv._rewrite_uris("https://cdn.example/pl.m3u8", "#EXT-X-KEY:METHOD=AES-128,URI=http://127.0.0.1/key")

        # Geçerli tırnaksız https URI bile zorunlu olarak yeniden yazılmalı
        rewritten = srv._rewrite_uris(
            "https://cdn.example/pl.m3u8",
            "#EXT-X-KEY:METHOD=AES-128,URI=https://keys.example/k.bin",
        )
        assert f"http://127.0.0.1:{srv.port}/{srv.secret_token}/" in rewritten
        assert 'URI="http://127.0.0.1:' in rewritten

        # NUL karakteri veya yerel hedef reddedilmeli
        with pytest.raises(VodUrlBlockedError):
            srv._build_media("https://cdn.example/pl.m3u8", ["#EXTM3U", "#EXTINF:5.0,", "seg\x00.ts"])
        with pytest.raises(VodUrlBlockedError):
            srv._build_media("https://cdn.example/pl.m3u8", ["#EXTM3U", "#EXTINF:5.0,", "http://127.0.0.1/seg.ts"])
    finally:
        srv.server_close()


# ---------------------------------------------------------------------------
# 3.14 Medya indirmede DNS rebinding koruması (tek çözümleme + IP sabitleme)
# ---------------------------------------------------------------------------


def test_media_cache_download_pins_resolved_ip_against_dns_rebinding(tmp_path: Path) -> None:
    class _ImgHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_GET(self):
            buf = io.BytesIO()
            Image.new("RGBA", (16, 16), (0, 255, 0, 255)).save(buf, format="PNG")
            data = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ImgHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = int(srv.server_address[1])
    mc = MediaCache(disk_dir=str(tmp_path / "mc_rebind"), auto_prune=False)

    real_getaddrinfo = socket.getaddrinfo
    dns_calls = {"n": 0}

    def _rebind_getaddrinfo(host, p, *args, **kwargs):
        if host == "rebind.example":
            dns_calls["n"] += 1
            if dns_calls["n"] == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", p))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p))]
        return real_getaddrinfo(host, p, *args, **kwargs)

    seen_ips: list[str] = []

    class _PinnedLocalConn(http.client.HTTPConnection):
        def __init__(self, host: str, p: int, resolved_ip: str, timeout: float = 10.0) -> None:
            seen_ips.append(resolved_ip)
            super().__init__("127.0.0.1", port=port, timeout=timeout)

    try:
        with (
            mock.patch("assets.media_cache.socket.getaddrinfo", side_effect=_rebind_getaddrinfo),
            mock.patch("assets.media_cache._PinnedHTTPSConnection", _PinnedLocalConn),
            mock.patch("assets.media_cache._curl_cffi", None),
        ):
            data = mc._download_bytes(f"https://rebind.example:{port}/img.png")
        assert data is not None and len(data) > 0
        # Yalnızca 1 kez DNS çözümlenmiş ve ilk doğrulanmış IP'ye sabitlenilmiş olmalı
        assert dns_calls["n"] == 1
        assert seen_ips == ["93.184.216.34"]
    finally:
        mc.close()
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 3.15 _wrap_with_vod_proxy ayrıştırılmış host kontrolü
# ---------------------------------------------------------------------------


def test_wrap_with_vod_proxy_checks_parsed_hostname_not_substring() -> None:
    for prov_cls in (KickProvider, TwitchProvider):
        prov = prov_cls()
        try:
            # Yol içinde "127.0.0.1" geçen gerçek uzak CDN URL'si atlanmamalı
            with mock.patch("providers.kick_provider.VodPrefetchProxy") as kp, mock.patch(
                "providers.twitch_provider.VodPrefetchProxy"
            ) as tp:
                kp.return_value.wrap_url.return_value = "http://127.0.0.1:5000/t/m?u=x"
                tp.return_value.wrap_url.return_value = "http://127.0.0.1:5000/t/m?u=x"
                res = prov._wrap_with_vod_proxy("https://cdn.example.com/127.0.0.1/master.m3u8", "best")
                assert res.startswith("http://127.0.0.1:5000/")

            # Gerçek localhost adresi proxy'ye sarılmamalı
            assert prov._wrap_with_vod_proxy("http://127.0.0.1:8080/m.m3u8", "best") == "http://127.0.0.1:8080/m.m3u8"
        finally:
            prov.close()


# ---------------------------------------------------------------------------
# 3.16 Ortak SSLContext, HTTP bağlantı LRU sınırı ve güvenli FRAME-RATE (3.17)
# ---------------------------------------------------------------------------


def test_http_pool_lru_ttl_and_shared_ssl_context_and_framerate_parser() -> None:
    assert _SHARED_SSL_CONTEXT is not None
    pool = _get_thread_http_pool()
    pool.clear()
    closed_conns: list[object] = []

    class _FakeConn:
        sock = None

        def close(self):
            closed_conns.append(self)

    for i in range(_HTTP_POOL_MAX_SIZE + 3):
        _put_thread_http_pool(pool, ("h", 443, f"1.1.1.{i}"), _FakeConn())
    assert len(pool) == _HTTP_POOL_MAX_SIZE
    assert len(closed_conns) == 3
    pool.clear()

    # 3.17 Bozuk FRAME-RATE=1.2.3 ValueError üretmemeli
    manifest = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,FRAME-RATE=1.2.3\n1080p.m3u8\n"
    parsed = parse_hls_master_qualities(manifest)
    assert [lbl for lbl, _ in parsed] == ["En iyi", "1080p"]


# ---------------------------------------------------------------------------
# 3.18 MiniWS Accept doğrulama, parçalı 1MB sınırı ve ChatHandle.stop soket kapama
# ---------------------------------------------------------------------------


def test_miniws_verifies_accept_bounds_fragmented_msg_and_closes_on_stop() -> None:
    # 1) Yanlış Sec-WebSocket-Accept reddedilmeli
    def _serve_ws(bad_accept: bool, send_oversized_frag: bool, hold_open: bool = False):
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        port = srv_sock.getsockname()[1]

        def _worker():
            conn, _ = srv_sock.accept()
            try:
                req = conn.recv(4096).decode("utf-8", "replace")
                key = ""
                for line in req.split("\r\n"):
                    if line.lower().startswith("sec-websocket-key:"):
                        key = line.split(":", 1)[1].strip()
                accept = (
                    "WRONG_ACCEPT"
                    if bad_accept
                    else base64.b64encode(
                        hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                    ).decode()
                )
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode()
                )
                if send_oversized_frag:
                    chunk = b"A" * 600_000
                    for fin_bit in (0x01, 0x80):
                        hdr = bytearray([fin_bit, 126])
                        hdr.extend(struct.pack(">H", 65000))
                        # Actually 127 length for 600_000
                        hdr = bytearray([fin_bit, 127])
                        hdr.extend(struct.pack(">Q", len(chunk)))
                        conn.sendall(bytes(hdr) + chunk)
                if hold_open:
                    time.sleep(2.0)
            except OSError:
                pass
            finally:
                conn.close()
                srv_sock.close()

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        return port, th

    p1, t1 = _serve_ws(bad_accept=True, send_oversized_frag=False)
    with pytest.raises(ConnectionError):
        MiniWS(f"ws://127.0.0.1:{p1}/ws")
    t1.join(timeout=1.0)

    # 2) Parçalı mesaj toplam > 1 MB olunca reddedilmeli
    p2, t2 = _serve_ws(bad_accept=False, send_oversized_frag=True)
    ws2 = MiniWS(f"ws://127.0.0.1:{p2}/ws", timeout=3.0)
    try:
        assert ws2.recv() == ""
        with pytest.raises(ConnectionError):
            ws2.recv()
    finally:
        ws2.close()
        t2.join(timeout=1.0)

    # 3) ChatHandle.stop() aktif MiniWS soketini hemen kapatmalı
    p3, t3 = _serve_ws(bad_accept=False, send_oversized_frag=False, hold_open=True)
    ws3 = MiniWS(f"ws://127.0.0.1:{p3}/ws", timeout=10.0)
    ev = threading.Event()
    handle = ChatHandle(ev, on_stop=ws3.close)
    handle.stop()
    assert ws3._closed is True
    assert ws3._sock is None


# ---------------------------------------------------------------------------
# 3.19 Kick canlı/VOD sohbet dayanıklılığı
# ---------------------------------------------------------------------------


def test_kick_live_chat_survives_bad_event_and_waits_on_key_error() -> None:
    prov = KickProvider()
    stop_ev = threading.Event()
    received: list[ChatMessage] = []
    waits: list[float] = []

    class _FakeWS:
        def __init__(self) -> None:
            self.frames = [
                json.dumps({"event": "pusher_internal:subscription_succeeded", "data": "{}"}),
                json.dumps({"event": "App\\Events\\ChatMessageEvent", "data": "{bad_json"}),
                json.dumps(
                    {
                        "event": "App\\Events\\ChatMessageEvent",
                        "data": json.dumps(
                            {"id": "m2", "content": "hayatta", "sender": {"id": 1, "username": "ali"}}
                        ),
                    }
                ),
                json.dumps({"event": "pusher:error", "data": {"code": 4001}}),
            ]
            self.sent: list[str] = []

        def ready(self, _t=0.5):
            return bool(self.frames)

        def recv(self):
            return self.frames.pop(0) if self.frames else ""

        def send(self, payload):
            self.sent.append(payload)

        def close(self):
            return None

    fake_ws = _FakeWS()
    orig_wait = stop_ev.wait

    def _rec_wait(sec: float = 0.0) -> bool:
        waits.append(sec)
        stop_ev.set()
        return orig_wait(0.01)

    stop_ev.wait = _rec_wait  # type: ignore[method-assign]
    with (
        mock.patch("providers.kick_provider.MiniWS", return_value=fake_ws),
        mock.patch.object(prov, "_refresh_pusher_config", return_value=True),
    ):
        prov._live_chat_loop("testch", "123", received.append, None, None, stop_ev)

    assert len(received) == 1 and received[0].content == "hayatta"
    # Pusher 4001 anahtar hatasında sıfır bekleme yerine backoff beklenmiş olmalı
    assert waits and waits[0] >= 2.0


# ---------------------------------------------------------------------------
# 3.20 + 3.22 Sohbet rozet sürümü, geçersiz zaman damgası ve doğrusal regex
# ---------------------------------------------------------------------------


def test_chat_handles_superscript_badge_version_bad_timestamp_and_linear_regex(tmp_path: Path) -> None:
    # 3.20 Unicode üs karakteri "²" isdigit()==True ama int("²") ValueError verir -> çökmemeli
    assert _resolve_sub_badge_url("twitch", "²", {"0": "https://cdn.example/0.png"}) == "https://cdn.example/0.png"
    assert _resolve_sub_badge_url("kick", "1", {"²": "bad", "1": "https://cdn.example/1.png"}) == "https://cdn.example/1.png"

    # Bozuk zaman damgası aynı gruptaki sonraki mesajları kaybettirmemeli
    root = ctk.CTk()
    root.geometry("300x200+-2600+-2600")
    mc = MediaCache(disk_dir=str(tmp_path / "mc_ts"), auto_prune=False)
    try:
        class _H(_ChatPaneMixin):
            MAX_CHAT_MESSAGES = 50

            def __init__(self):
                self._media = mc
                self.theme_manager = ThemeManager("zen_dark")
                self.app = SimpleNamespace(
                    current_prefs=UserPreferences(user_id=1, chat_delay_auto=False, chat_delay=0.0),
                    call_ui=lambda fn: fn(),
                )
                self._is_vod_playing = False
                self.player = None
                self._chat_queue = deque()
                self._chat_queue_lock = threading.Lock()
                self._chat_flush_scheduled = False
                self._chat_delay_after_id = None
                self._chat_font_size = 11
                self._chat_auto_scroll = True
                self._chat_msg_count = 0
                self._chat_raw_colors = OrderedDict()
                self._chat_msg_authors = {}
                self._pending_emotes = {}
                self._emote_tag_seq = 0
                self._chat_photo_refs = OrderedDict()
                self._chat_line_tags = deque()
                self._pending_sub_badge_slots = []
                self._channel_sub_badges = {}
                self._channel_badges_loaded = True
                self._channel_third_party_emotes = {}
                self.chat_text = tk.Text(root, state="disabled")
                self.new_msgs_btn = ctk.CTkButton(root, text="Yeni")

            def winfo_exists(self):
                return True

        h = _H()
        bad_msg = ChatMessage(
            platform="kick",
            channel_slug="t",
            author="u1",
            content="bozuk zaman",
            timestamp=1e20,
            message_id="m1",
        )
        ok_msg = ChatMessage(
            platform="kick",
            channel_slug="t",
            author="u2",
            content="ikinci mesaj",
            timestamp=1700000000.0,
            message_id="m2",
        )
        h._chat_queue.append((time.monotonic(), bad_msg))
        h._chat_queue.append((time.monotonic(), ok_msg))
        h._flush_chat_messages_ui()
        txt = h.chat_text.get("1.0", "end")
        assert "ikinci mesaj" in txt
    finally:
        mc.close()
        root.destroy()

    # 3.22 Karesel yavaşlama yapmayan Kick emote regex'i
    t0 = time.monotonic()
    adversarial = "[emote:123:" * 5000
    assert _KICK_EMOTE_RE.findall(adversarial) == []
    assert (time.monotonic() - t0) < 0.1
    assert _KICK_EMOTE_RE.findall("[emote:1730762:KEKW]") == [("1730762", "KEKW")]


# ---------------------------------------------------------------------------
# 3.21 Başarısız resim kayıtları TTL sonrası yeniden denenebilmeli
# ---------------------------------------------------------------------------


def test_media_cache_failed_urls_expire_after_ttl(tmp_path: Path) -> None:
    mc = MediaCache(disk_dir=str(tmp_path / "mc_ttl"), auto_prune=False, failed_url_ttl_sec=0.08)
    try:
        u = "https://cdn.example.com/missing.png"
        with mc._lock:
            mc._mark_failed_url_locked(u)
            assert mc._is_failed_url_locked(u) is True
        time.sleep(0.12)
        with mc._lock:
            assert mc._is_failed_url_locked(u) is False
    finally:
        mc.close()
