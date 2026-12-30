"""Bölüm 2 denetim düzeltmeleri (2.1 - 2.9) için çevrimdışı birim ve entegrasyon testleri."""

from __future__ import annotations

import ctypes
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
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

from assets.media_cache import MediaCache, _decode_pil_safely
from core.config import load_env, save_env_values
from core.models import ChannelInfo, ChatMessage, User, UserPreferences
from core.proxy import (
    StreamlinkProxy,
    VodPayloadTooLargeError,
    VodPrefetchProxy,
    VodUrlBlockedError,
    _VodHTTPServer,
    _assign_process_to_job,
    _create_kill_on_close_job,
    _fetch_bytes,
    _validate_and_resolve_url,
)
from providers.third_party_emotes import _normalize_proto_url
from themes.theme_manager import ThemeManager
from ui.player.chat_pane import _ChatPaneMixin
from ui.player.tabs import _StreamTab, _TabsMixin


# ---------------------------------------------------------------------------
# 2.1 Windows Job Object + _dispose_tab proxy-önce sıralaması
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object yalnızca win32 üzerinde çalışır")
def test_windows_job_object_kills_child_and_grandchild_on_close(tmp_path: Path) -> None:
    job = _create_kill_on_close_job()
    assert job is not None

    pid_file = tmp_path / "grandchild.pid"
    grandchild_code = "import time; time.sleep(60)"
    child_code = (
        "import pathlib, subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', {grandchild_code!r}]); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8'); "
        "time.sleep(60)"
    )

    child = subprocess.Popen([sys.executable, "-c", child_code])
    grandchild_pid: int | None = None
    try:
        assert _assign_process_to_job(job, int(child._handle)) is True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if pid_file.exists():
                txt = pid_file.read_text(encoding="utf-8").strip()
                if txt.isdigit():
                    grandchild_pid = int(txt)
                    break
            time.sleep(0.05)
        assert grandchild_pid is not None

        # Job handle kapatılınca hem çocuk hem torun süreç anında sonlandırılmalı
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(job))
        job = None

        assert child.wait(timeout=4.0) is not None

        # Torun sürecin de kapandığını OpenProcess + GetExitCodeProcess ile doğrula
        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        gc_dead = False
        gc_deadline = time.monotonic() + 4.0
        while time.monotonic() < gc_deadline:
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, grandchild_pid)
            if not h:
                gc_dead = True
                break
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            if ok and code.value != STILL_ACTIVE:
                gc_dead = True
                break
            time.sleep(0.05)
        assert gc_dead is True
    finally:
        if job is not None:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(job))
        try:
            child.kill()
        except OSError:
            pass
        if grandchild_pid is not None:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(grandchild_pid), "/F"],
                    capture_output=True,
                    timeout=3.0,
                )
            except Exception:
                pass


def test_dispose_tab_stops_proxy_before_terminating_mpv() -> None:
    events: list[str] = []

    class _Tab(_TabsMixin):
        def __init__(self, prov) -> None:
            self._stream_tabs = []
            self.app = SimpleNamespace(
                registry=SimpleNamespace(get=lambda _pid: prov),
                run_bg=lambda fn, name="": fn(),
                call_ui=lambda fn: fn(),
            )

    class _Prov:
        def stop_stream_proxy(self, slug: str) -> None:
            events.append(f"stop_proxy:{slug}")

    class _HangingPlayer:
        def set_mute(self, _m: bool) -> None:
            events.append("mute")

        def terminate(self) -> None:
            events.append("terminate_mpv")
            raise RuntimeError("mpv takıldı")

    harness = _Tab(_Prov())
    tab = _StreamTab(
        tab_id="t1",
        platform="kick",
        channel=ChannelInfo(platform="kick", channel_slug="testch", display_name="Test"),
        vod=None,
        is_vod=False,
        title="Test",
        player=_HangingPlayer(),
    )
    harness._dispose_tab(tab, sync=False)
    assert events == ["mute", "stop_proxy:testch", "terminate_mpv"]

    events.clear()
    tab2 = _StreamTab(
        tab_id="t2",
        platform="kick",
        channel=ChannelInfo(platform="kick", channel_slug="testch2", display_name="Test2"),
        vod=None,
        is_vod=False,
        title="Test2",
        player=_HangingPlayer(),
    )
    harness._dispose_tab(tab2, sync=True)
    assert events == ["mute", "stop_proxy:testch2", "terminate_mpv"]


# ---------------------------------------------------------------------------
# 2.2 + 2.3 Sohbet emote toplu güncelleme, mesaj başına sınır ve Tk etiket temizliği
# ---------------------------------------------------------------------------


class _ChatHarness(_ChatPaneMixin):
    MAX_CHAT_MESSAGES = 30

    def __init__(self, root: ctk.CTk, media: MediaCache) -> None:
        self._root = root
        self._media = media
        self.theme_manager = ThemeManager("zen_dark")
        self.app = SimpleNamespace(
            current_prefs=UserPreferences(user_id=1, chat_delay_auto=False, chat_delay=0.0),
            call_ui=lambda fn: fn(),
        )
        self._is_vod_playing = False
        self.player = None
        self._chat_handle = None
        self._chat_queue = deque()
        self._chat_queue_lock = threading.Lock()
        self._chat_flush_scheduled = False
        self._chat_delay_after_id = None
        self._chat_status_text = "Hazır"
        self._chat_font_size = 11
        self._chat_auto_scroll = True
        self._chat_msg_count = 0
        self._chat_raw_colors: OrderedDict[str, str] = OrderedDict()
        self._chat_msg_authors: dict[str, str] = {}
        self._pending_emotes: dict[str, list[tuple[str, int, tuple[str, ...], int]]] = {}
        self._loaded_emote_batch: dict[str, object] = {}
        self._emote_batch_after_id = None
        self._emote_tag_seq = 0
        self._chat_photo_refs: OrderedDict[tuple[str, int], object] = OrderedDict()
        self._chat_line_tags: deque[tuple[str, ...]] = deque()
        self._chat_line_usr_tags: deque[tuple[str, ...]] = deque()
        self._chat_usr_tag_counts: dict[str, int] = {}
        self._pending_sub_badge_slots = []
        self._channel_sub_badges = {}
        self._channel_badges_loaded = True
        self._channel_third_party_emotes = {}

        self.chat_text = tk.Text(root, state="disabled")
        self.chat_text.pack()
        self.new_msgs_btn = ctk.CTkButton(root, text="Yeni")

    def winfo_exists(self) -> bool:
        return bool(self._root.winfo_exists())

    def after(self, ms: int, fn):
        return self._root.after(ms, fn)

    def after_cancel(self, aid):
        return self._root.after_cancel(aid)


def test_chat_emote_batching_and_per_message_cap(tmp_path: Path) -> None:
    root = ctk.CTk()
    root.geometry("400x300+-2600+-2600")
    mc = MediaCache(disk_dir=str(tmp_path / "mc"), auto_prune=False)
    try:
        harness = _ChatHarness(root, mc)
        # 1) Tek mesajda 100 farklı emote -> yalnızca MAX_EMOTES_PER_MESSAGE (30) bekleyen resim/etiket açılmalı
        emote_map = {f"em{i}": f"https://cdn.7tv.app/emote/{i}/2x.webp" for i in range(100)}
        harness._channel_third_party_emotes = emote_map
        content = " ".join(f"em{i}" for i in range(100))
        msg = ChatMessage(
            platform="twitch",
            channel_slug="test",
            author="spammer",
            content=content,
            timestamp=1700000000.0,
            message_id="m-spam",
            raw={"user_id": "u1"},
        )
        with mock.patch.object(mc, "fetch_pil_async") as fetch_mock:
            harness._chat_queue.append((time.monotonic(), msg))
            harness._flush_chat_messages_ui()
            assert fetch_mock.call_count == harness.MAX_EMOTES_PER_MESSAGE
            assert len(harness._pending_emotes) == harness.MAX_EMOTES_PER_MESSAGE

        # 2) 30 emote yüklendiğinde arayüz güncellemeleri biriktirilip tek seferde see("end") çağrılmalı
        pil_img = Image.new("RGBA", (32, 32), (255, 0, 0, 255))
        pending_urls = list(harness._pending_emotes.keys())
        with mock.patch.object(harness.chat_text, "see", wraps=harness.chat_text.see) as see_spy:
            for u in pending_urls:
                harness._apply_loaded_emote_ui(u, pil_img)
            assert see_spy.call_count == 0
            assert harness._emote_batch_after_id is not None

            # Zamanlayıcının çalışmasını bekle
            deadline = time.monotonic() + 1.5
            while harness._emote_batch_after_id is not None and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)

            assert see_spy.call_count == 1
            assert len(harness._pending_emotes) == 0
    finally:
        mc.close()
        root.destroy()


def test_chat_prunes_user_tags_and_clears_all_dynamic_tags(tmp_path: Path) -> None:
    root = ctk.CTk()
    root.geometry("400x300+-2600+-2600")
    mc = MediaCache(disk_dir=str(tmp_path / "mc2"), auto_prune=False)
    try:
        harness = _ChatHarness(root, mc)
        # MAX_CHAT_MESSAGES = 30 iken 120 farklı kullanıcıdan mesaj gönder
        for i in range(120):
            msg = ChatMessage(
                platform="kick",
                channel_slug="test",
                author=f"user_{i}",
                content=f"selam {i}",
                timestamp=1700000000.0 + i,
                message_id=f"mid_{i}",
                raw={"user_id": f"uid_{i}"},
            )
            harness._chat_queue.append((time.monotonic(), msg))
        harness._flush_chat_messages_ui()

        usr_tags = [t for t in harness.chat_text.tag_names() if t.startswith("usr_")]
        # Her satırda uid_ + user_ olmak üzere en fazla 2*30=60 usr_ etiketi kalmalı (240 değil)
        assert len(usr_tags) <= harness.MAX_CHAT_MESSAGES * 2
        assert "usr_uid_0" not in usr_tags
        assert "usr_uid_119" in usr_tags

        # "*" ile temizleme hem etiketleri hem _chat_line_tags'i sıfırlamalı
        harness._handle_chat_delete("*")
        remaining_dyn = [
            t for t in harness.chat_text.tag_names() if t.startswith(("usr_", "mid_", "em_", "sb_", "col_"))
        ]
        assert remaining_dyn == []
        assert len(harness._chat_line_tags) == 0
        assert len(harness._chat_line_usr_tags) == 0
        assert len(harness._chat_usr_tag_counts) == 0

        # Kanal temizlemede (_clear_chat_display) de tüm dinamik etiketler silinmeli
        harness._chat_queue.append(
            (
                time.monotonic(),
                ChatMessage(
                    platform="kick",
                    channel_slug="test",
                    author="user_x",
                    content="merhaba",
                    timestamp=1700000200.0,
                    message_id="mid_x",
                    raw={"user_id": "uid_x"},
                ),
            )
        )
        harness._flush_chat_messages_ui()
        assert any(t.startswith("usr_") for t in harness.chat_text.tag_names())
        harness._clear_chat_display()
        remaining_after_clear = [
            t for t in harness.chat_text.tag_names() if t.startswith(("usr_", "mid_", "em_", "sb_", "col_"))
        ]
        assert remaining_after_clear == []
    finally:
        mc.close()
        root.destroy()


# ---------------------------------------------------------------------------
# 2.4 Uzaktan resim adreslerinde yerel/UNC yol ayrımı
# ---------------------------------------------------------------------------


def test_remote_media_rejects_unc_and_local_paths_without_isfile(tmp_path: Path) -> None:
    mc = MediaCache(disk_dir=str(tmp_path / "mc_unc"), auto_prune=False)
    try:
        local_png = tmp_path / "avatar.png"
        Image.new("RGBA", (32, 32), (10, 200, 30, 255)).save(local_png, format="PNG")

        bad_remote_inputs = [
            r"\\evil-server\share\avatar.png",
            "//evil-server/share/avatar.png",
            "http://example.com/avatar.png",
            "file:///C:/Windows/win.ini",
            str(local_png),
        ]

        with mock.patch("assets.media_cache.os.path.isfile", side_effect=AssertionError("os.path.isfile çağrılmamalı")):
            for bad in bad_remote_inputs:
                done_pil: list[object] = []
                mc.fetch_pil_async(bad, done_pil.append)
                assert done_pil == [None]

                img_sync, is_final = mc.get_avatar_sync_or_placeholder(bad, "AB", 32)
                assert img_sync is not None
                assert is_final is True

                ev = threading.Event()
                av_res: list[object] = []
                mc.fetch_avatar_async(
                    bad,
                    "AB",
                    32,
                    on_done=lambda im, _k: (av_res.append(im), ev.set()),
                )
                assert ev.wait(timeout=2.0)
                assert len(av_res) == 1

        # 3. parti emote normalize edicisi UNC ve http:// yollarını reddetmeli, //cdn.7tv.app'i https yapmalı
        assert _normalize_proto_url(r"\\attacker\share\e.png") == ""
        assert _normalize_proto_url("http://cdn.7tv.app/emote/1/2x.webp") == ""
        assert _normalize_proto_url("C:\\temp\\e.png") == ""
        assert _normalize_proto_url("//cdn.7tv.app/emote/1/2x.webp") == "https://cdn.7tv.app/emote/1/2x.webp"

        # Ayrı yerel yükleme yolu gerçek yerel dosyayı yüklemeli, UNC yolunu yine reddetmeli
        loaded, _key = mc.load_local_pil(str(local_png))
        assert loaded is not None
        unc_loaded, _ = mc.load_local_pil(r"\\evil-server\share\avatar.png")
        assert unc_loaded is None
        _local_img, ok_local = mc.get_local_avatar_sync_or_placeholder(str(local_png), "AB", 32)
        assert ok_local is True
    finally:
        mc.close()


# ---------------------------------------------------------------------------
# 2.5 İndirme boyut sınırı, piksel bombası koruması ve bayt bazlı önbellek
# ---------------------------------------------------------------------------


def test_media_cache_rejects_pixel_bomb_and_oversized_downloads_and_bounds_ram(tmp_path: Path) -> None:
    # 1) 4000x4000 (16 MP > 4 MP) sıkıştırılmış PNG piksel bombası reddedilmeli
    bomb_buf = io.BytesIO()
    Image.new("RGBA", (4000, 4000), (0, 0, 0, 0)).save(bomb_buf, format="PNG")
    bomb_buf.seek(0)
    assert _decode_pil_safely(bomb_buf) is None

    # 2) İndirme boyut sınırını aşan HTTP yanıtı reddedilmeli
    payload = b"X" * 4096

    class _LargeHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _LargeHandler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    mc = MediaCache(
        disk_dir=str(tmp_path / "mc_cap"),
        auto_prune=False,
        max_download_bytes=1024,
        max_pil_cache_bytes=5000,
    )
    try:
        test_port = int(srv.server_address[1])
        test_url = f"https://media.test:{test_port}/big.png"

        class _LocalMediaConn(http.client.HTTPConnection):
            def __init__(self, host: str, port: int, resolved_ip: str, timeout: float = 10.0) -> None:
                super().__init__("127.0.0.1", port=test_port, timeout=timeout)

        with (
            mock.patch("assets.media_cache._resolve_safe_remote_media", return_value=("media.test", test_port, ("127.0.0.1",))),
            mock.patch("assets.media_cache._PinnedHTTPSConnection", _LocalMediaConn),
            mock.patch("assets.media_cache._curl_cffi", None),
        ):
            assert mc._download_bytes(test_url) is None

        # 3) RAM önbelleği bayt sınırına göre LRU temizliği yapmalı (her 32x32 RGBA = 4096 bayt)
        for i in range(4):
            mc._store_pil_locked(f"https://cdn.example/{i}.png", Image.new("RGBA", (32, 32), (i, 0, 0, 255)))
        assert len(mc._pil_cache) == 1
        assert mc._pil_cache_bytes <= 5000
    finally:
        mc.close()
        srv.shutdown()
        srv.server_close()


class _TestPinnedHTTPConnection(http.client.HTTPConnection):
    """Yerel sahte sunuculara TLS olmadan _PinnedHTTPSConnection arayüzüyle bağlanır."""

    def __init__(self, host: str, port: int, resolved_ip: str, timeout: float = 20.0) -> None:
        super().__init__(resolved_ip, port=port, timeout=timeout)
        self._resolved_ip = resolved_ip


def test_vod_fetch_bytes_rejects_oversized_payload_and_vod_cache_evicts_by_bytes() -> None:
    big_chunk = b"A" * 2048

    class _StreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            for _ in range(5):
                self.wfile.write(big_chunk)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StreamHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = int(srv.server_address[1])

    try:
        with (
            mock.patch("core.proxy._PinnedHTTPSConnection", _TestPinnedHTTPConnection),
            mock.patch("core.proxy._validate_and_resolve_url", return_value=("cdn.test", port, ("127.0.0.1",))),
        ):
            with pytest.raises(VodPayloadTooLargeError):
                _fetch_bytes(f"https://cdn.test:{port}/seg.ts", retries=2, max_bytes=4096)

        # _VodHTTPServer LRU bayt sınırı kontrolü
        vod_srv = _VodHTTPServer(cache_max_bytes=2500)
        try:
            with mock.patch.object(vod_srv, "_fetch", return_value=b"Z" * 1500):
                vod_srv.get_segment("https://cdn.test/1.ts")
                vod_srv.get_segment("https://cdn.test/2.ts")
                assert len(vod_srv._cache) == 1
                assert vod_srv._cache_total_bytes <= 2500
        finally:
            vod_srv.server_close()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 2.6 Toplam zaman aşımı, iptal/stop soket kapatma ve ayrı proxy havuzu
# ---------------------------------------------------------------------------


def test_vod_proxy_total_timeout_stop_cancellation_and_isolated_pools() -> None:
    release_event = threading.Event()
    started_event = threading.Event()

    class _SlowTrickleHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            if self.path == "/fast":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"OK")
                return
            started_event.set()
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(30):
                    if release_event.is_set():
                        break
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    release_event.wait(0.2)
            except OSError:
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _SlowTrickleHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = int(srv.server_address[1])

    try:
        with (
            mock.patch("core.proxy._PinnedHTTPSConnection", _TestPinnedHTTPConnection),
            mock.patch("core.proxy._validate_and_resolve_url", return_value=("slow.test", port, ("127.0.0.1",))),
        ):
            # 1) Saniyede birkaç bayt gönderen sunucu toplam süre sınırında kesilmeli
            t0 = time.monotonic()
            with pytest.raises((TimeoutError, OSError)):
                _fetch_bytes(f"https://slow.test:{port}/trickle", retries=1, total_timeout=0.7)
            assert (time.monotonic() - t0) < 2.0

            # 2) Yavaş proxy başka bir proxy'yi kilitlememeli ve stop() açık soketleri iptal etmeli
            started_event.clear()
            slow_proxy = VodPrefetchProxy(request_timeout=20.0)
            fast_proxy = VodPrefetchProxy(request_timeout=5.0)
            try:
                slow_proxy.start()
                fast_proxy.start()
                assert slow_proxy._server is not None and fast_proxy._server is not None
                assert slow_proxy._server._pool is not fast_proxy._server._pool

                err_box: list[Exception] = []

                def _run_slow() -> None:
                    try:
                        slow_proxy._server.get_segment(f"https://slow.test:{port}/hang")
                    except Exception as exc:
                        err_box.append(exc)

                th = threading.Thread(target=_run_slow, daemon=True)
                th.start()
                assert started_event.wait(timeout=3.0)

                # İkinci proxy anında yanıt alabilmeli
                assert fast_proxy._server.get_segment(f"https://slow.test:{port}/fast") == b"OK"

                # slow_proxy.stop() açık bağlantıyı kapatıp thread'i hızla bitirmeli
                slow_proxy.stop()
                th.join(timeout=2.5)
                assert not th.is_alive()
                assert len(err_box) == 1
            finally:
                release_event.set()
                slow_proxy.stop()
                fast_proxy.stop()
    finally:
        release_event.set()
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 2.7 Çoklu DNS IP yedeklemesi + tüm IP'lerde güvenlik kontrolü
# ---------------------------------------------------------------------------


def test_multi_ip_dns_failover_and_security_validation() -> None:
    class _OkHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"PONG")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    live_port = int(srv.server_address[1])

    # Açılmamış ölü yerel port bul
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        dead_port = int(s.getsockname()[1])

    class _PerIpTestConn(http.client.HTTPConnection):
        def __init__(self, host: str, port: int, resolved_ip: str, timeout: float = 20.0) -> None:
            super().__init__("127.0.0.1", port=live_port, timeout=timeout)
            self._resolved_ip = resolved_ip

        def connect(self) -> None:
            if self._resolved_ip == "93.184.216.34":
                raise ConnectionRefusedError("İlk IP bağlantıyı reddetti")
            super().connect()

    try:
        # 1) İlk IP (93.184.216.34) kapalıysa ikinci IP (93.184.216.35) denenip başarılı olmalı
        real_getaddrinfo = socket.getaddrinfo
        fake_addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", live_port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", live_port)),
        ]

        def _selective_getaddrinfo(host, port, *args, **kwargs):
            if host == "multi.example":
                return fake_addrs
            return real_getaddrinfo(host, port, *args, **kwargs)

        with (
            mock.patch("core.proxy.socket.getaddrinfo", side_effect=_selective_getaddrinfo),
            mock.patch("core.proxy._PinnedHTTPSConnection", _PerIpTestConn),
        ):
            host, p, ips = _validate_and_resolve_url(f"https://multi.example:{live_port}/ok")
            assert host == "multi.example" and p == live_port
            assert ips == ("93.184.216.34", "93.184.216.35")
            assert _fetch_bytes(f"https://multi.example:{live_port}/ok", retries=1) == b"PONG"

        # 2) Listede tek bir özel IP bile varsa reddedilmeli
        mixed_addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]
        with mock.patch("core.proxy.socket.getaddrinfo", return_value=mixed_addrs):
            with pytest.raises(VodUrlBlockedError):
                _validate_and_resolve_url("https://mixed.example/seg.ts")
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 2.8 Korumalı, çok istemcili ve otomatik yeniden başlatmalı StreamlinkProxy
# ---------------------------------------------------------------------------


def test_streamlink_proxy_stdout_auth_multiclient_bad_headers_and_restart(tmp_path: Path) -> None:
    # Gerçek streamlink yerine stdout'a bayt basan hafif Python alt süreci kullan
    state_file = tmp_path / "run_count.txt"
    fake_script = tmp_path / "fake_streamlink.py"
    fake_script.write_text(
        "import pathlib, sys, time\n"
        f"p = pathlib.Path({str(state_file)!r})\n"
        "n = int(p.read_text()) + 1 if p.exists() else 1\n"
        "p.write_text(str(n))\n"
        "if n == 1:\n"
        "    sys.stdout.buffer.write(b'RUN1_CHUNK_')\n"
        "    sys.stdout.buffer.flush()\n"
        "    time.sleep(0.25)\n"
        "    sys.exit(1)\n"
        "sys.stdout.buffer.write(b'RUN2_ALIVE_')\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(10)\n",
        encoding="utf-8",
    )

    def _fake_build_cmd(clean_url: str, clean_quality: str, clean_extra: list[str]) -> list[str]:
        return [sys.executable, str(fake_script)]

    proxy = StreamlinkProxy()
    try:
        with mock.patch.object(StreamlinkProxy, "_build_stdout_cmd", side_effect=_fake_build_cmd):
            local_url, err = proxy.start("https://kick.com/testch", "best")
        assert err is None and local_url is not None

        # URL token içermeli: http://127.0.0.1:<port>/<token>/stream
        port = proxy.port
        assert port is not None
        path_part = local_url.split(f"127.0.0.1:{port}", 1)[1]
        assert path_part.endswith("/stream") and len(path_part) > 15

        # 1) Token veya Host yanlışsa 403 dönmeli
        c_bad = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            c_bad.request("GET", "/wrong/stream", headers={"Host": f"127.0.0.1:{port}"})
            assert c_bad.getresponse().status == 403
        finally:
            c_bad.close()

        c_host = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            c_host.request("GET", path_part, headers={"Host": f"evil.local:{port}"})
            assert c_host.getresponse().status == 403
        finally:
            c_host.close()

        # 2) 150 başlıklı bozuk istek reddedilmeli ama proxy/alt süreci öldürmemeli
        raw_sock = socket.create_connection(("127.0.0.1", port), timeout=3.0)
        try:
            hdrs = "".join(f"X-Hdr-{i}: val\r\n" for i in range(150))
            raw_sock.sendall(f"GET {path_part} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{hdrs}\r\n".encode("ascii"))
            resp_head = raw_sock.recv(1024)
            assert b"400" in resp_head or b"431" in resp_head or resp_head == b"" or b"200" not in resp_head
        finally:
            raw_sock.close()

        # 3) İki eşzamanlı yetkili istemci veri alabilmeli ve RUN1 çökünce RUN2 otomatik başlamalı
        c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
        try:
            c1.request("GET", path_part, headers={"Host": f"127.0.0.1:{port}"})
            c2.request("GET", path_part, headers={"Host": f"127.0.0.1:{port}"})
            r1 = c1.getresponse()
            r2 = c2.getresponse()
            assert r1.status == 200 and r2.status == 200

            got1 = b""
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                chunk = r1.read1(64)
                if not chunk:
                    break
                got1 += chunk
                if b"RUN2_ALIVE_" in got1:
                    break
            assert b"RUN2_ALIVE_" in got1
            assert r2.read1(64) != b""
        finally:
            c1.close()
            c2.close()
    finally:
        proxy.stop()


# ---------------------------------------------------------------------------
# 2.9 Bozuk .env dosyaları (cp1254, UTF-16, NUL) açılışı engellememeli
# ---------------------------------------------------------------------------


def test_corrupt_env_files_do_not_crash_load_or_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TWITCH_CLIENT_ID", raising=False)

    # 1) Türkçe karakterli cp1254 (ANSI) dosya
    cp1254_env = tmp_path / "cp1254.env"
    cp1254_env.write_bytes("TWITCH_CLIENT_ID=çğıöşü\n".encode("cp1254"))
    assert load_env(str(cp1254_env)) == {}

    # 2) UTF-16LE dosya
    utf16_env = tmp_path / "utf16.env"
    utf16_env.write_bytes("TWITCH_CLIENT_ID=merhaba\n".encode("utf-16-le"))
    assert load_env(str(utf16_env)) == {}

    # 3) NUL baytı içeren dosya
    nul_env = tmp_path / "nul.env"
    nul_env.write_bytes(b"TWITCH_CLIENT_ID=abc\x00def\n")
    assert load_env(str(nul_env)) == {}

    # save_env_values da bozuk dosyayı silip çökmeden yazabilmeli
    save_env_values({"TWITCH_CLIENT_ID": "clean_val"}, path=str(cp1254_env))
    assert os.environ.get("TWITCH_CLIENT_ID") == "clean_val"
    assert load_env(str(cp1254_env), override=True) == {"TWITCH_CLIENT_ID": "clean_val"}
