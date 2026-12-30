"""Bölüm 4 performans iyileştirmeleri (4.1 - 4.5) için çevrimdışı testler."""

from __future__ import annotations

import ast
import builtins
import http.client
import queue
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
import pytest

import core.player as player_mod
from core.player import ZenLivePlayer, close_mpv_log, compute_mpv_cache_limits, write_mpv_log
from core.proxy import StreamlinkProxy, run_streamlink
from providers.kick_provider import KickProvider
from providers.twitch_provider import TwitchProvider
from ui.app import ZenLiveApp


class _FakeMPV:
    last_init_kwargs: dict = {}

    def __init__(self, **kwargs) -> None:
        _FakeMPV.last_init_kwargs = dict(kwargs)
        self.props: dict[str, object] = {}
        self.prop_handlers: dict[str, object] = {}
        self.event_handlers: dict[str, object] = {}
        self.pause = False
        self.mute = False
        self.volume = 100.0
        self.speed = 1.0

    def __setitem__(self, key: str, value: object) -> None:
        self.props[key] = value

    def __getitem__(self, key: str) -> object:
        return self.props[key]

    def property_observer(self, name: str):
        def _deco(fn):
            self.prop_handlers[name] = fn
            return fn

        return _deco

    def event_callback(self, name: str):
        def _deco(fn):
            self.event_handlers[name] = fn
            return fn

        return _deco

    def command(self, *_args) -> None:
        return

    def play(self, _url: str) -> None:
        return

    def seek(self, *_args) -> None:
        return

    def terminate(self) -> None:
        return


# ---------------------------------------------------------------------------
# 4.1 mpv demuxer önbelleğinin sekme sayısı ve boş RAM'e göre ölçeklenmesi
# ---------------------------------------------------------------------------


def test_mpv_cache_limits_scale_with_tab_count_and_available_ram() -> None:
    assert compute_mpv_cache_limits(1, avail_ram_bytes=16 * 1024**3) == ("128MiB", "64MiB")
    assert compute_mpv_cache_limits(2, avail_ram_bytes=16 * 1024**3) == ("96MiB", "48MiB")
    assert compute_mpv_cache_limits(3, avail_ram_bytes=16 * 1024**3) == ("64MiB", "32MiB")
    assert compute_mpv_cache_limits(1, avail_ram_bytes=700 * 1024**2) == ("32MiB", "16MiB")

    fake_mod = SimpleNamespace(MPV=_FakeMPV)
    with (
        mock.patch("core.player.mpv", fake_mod),
        mock.patch("core.player._get_available_ram_bytes", return_value=16 * 1024**3),
    ):
        player = ZenLivePlayer(wid=101, tab_count=3)
        assert _FakeMPV.last_init_kwargs["demuxer_max_bytes"] == "64MiB"
        assert _FakeMPV.last_init_kwargs["demuxer_max_back_bytes"] == "32MiB"

        player.set_cache_limits("96MiB", "48MiB")
        assert player.mpv_instance["demuxer-max-bytes"] == "96MiB"
        assert player.mpv_instance["demuxer-max-back-bytes"] == "48MiB"


# ---------------------------------------------------------------------------
# 4.2 Arka plan sekmesinde Streamlink sürecini duraklatma ve devam ettirme
# ---------------------------------------------------------------------------


class _FakePipeStream:
    def __init__(self, initial_chunks: list[bytes], *, stay_open: bool = True) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue()
        for ch in initial_chunks:
            self._q.put(ch)
        if not stay_open:
            self._q.put(None)
        self._closed = False

    def push(self, data: bytes) -> None:
        if not self._closed:
            self._q.put(data)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._q.put(None)

    def read1(self, _n: int = 65536) -> bytes:
        item = self._q.get()
        if item is None:
            return b""
        return item

    def read(self, n: int = 65536) -> bytes:
        return self.read1(n)

    def readline(self) -> bytes:
        return self.read1()


class _FakeStreamProc:
    def __init__(self, stdout_chunks: list[bytes], stderr_lines: list[bytes] | None = None, *, stay_open: bool = True) -> None:
        self.stdout = _FakePipeStream(stdout_chunks, stay_open=stay_open)
        self.stderr = _FakePipeStream(stderr_lines or [], stay_open=False)
        self.killed = False
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.stdout.close()
        self.stderr.close()

    def wait(self, timeout: float | None = None) -> int:
        return int(self.returncode)


def test_streamlink_proxy_pause_and_resume_stops_subprocess_and_resumes_stream() -> None:
    spawned: list[_FakeStreamProc] = []

    def _fake_spawn(_cmd: list[str]) -> _FakeStreamProc:
        idx = len(spawned)
        chunk = b"FRAME-ONE-" if idx == 0 else b"FRAME-TWO-"
        proc = _FakeStreamProc([chunk], stay_open=True)
        spawned.append(proc)
        return proc

    proxy = StreamlinkProxy()
    conn: http.client.HTTPConnection | None = None
    try:
        with mock.patch.object(proxy, "_spawn_streamlink", side_effect=_fake_spawn):
            local_url, err = proxy.start("https://www.twitch.tv/testch", "720p60")
            assert err is None and local_url is not None
            assert len(spawned) == 1

            path = "/" + local_url.split("://", 1)[1].split("/", 1)[1]
            conn = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=3.0)
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{proxy.port}"})
            resp = conn.getresponse()
            assert resp.status == 200
            first_bytes = resp.read1(64)
            assert b"FRAME-ONE-" in first_bytes

            # Arka plan duraklatma: alt süreci sonlandırmalı, HTTP sunucusunu açık tutmalı
            assert proxy.pause() is True
            assert proxy.is_paused() is True
            assert spawned[0].killed is True
            assert proxy.pause() is False

            # Ön plana dönüşte aynı yerel sunucu üzerinde devam ettirmeli
            assert proxy.resume() is True
            assert proxy.is_paused() is False
            assert len(spawned) == 2
            second_bytes = resp.read1(64)
            assert b"FRAME-TWO-" in second_bytes
    finally:
        if conn is not None:
            conn.close()
        proxy.stop()

    # Sağlayıcı pause/resume delegasyonu
    for prov_cls in (KickProvider, TwitchProvider):
        prov = prov_cls()
        fake_p = SimpleNamespace(pause=mock.Mock(return_value=True), resume=mock.Mock(return_value=True), stop=mock.Mock())
        with prov._proxy_lock:
            prov._live_proxies["kanal"] = fake_p  # type: ignore[assignment]
        assert prov.pause_stream_proxy("kanal") is True
        assert prov.resume_stream_proxy("kanal") is True
        fake_p.pause.assert_called_once_with()
        fake_p.resume.assert_called_once_with()
        prov.close()


# ---------------------------------------------------------------------------
# 4.3 Olay tabanlı UI kuyruğu (boşta zamanlayıcı yok) ve 4-10 Hz time-pos kısıtlaması
# ---------------------------------------------------------------------------


def test_ui_queue_is_event_driven_with_no_idle_polling_and_time_pos_throttled() -> None:
    root = ctk.CTk()
    root.withdraw()
    try:
        root._closing = False  # type: ignore[attr-defined]
        root._ui_queue = queue.Queue()  # type: ignore[attr-defined]
        root._ui_wake_lock = threading.Lock()  # type: ignore[attr-defined]
        root._ui_wake_pending = False  # type: ignore[attr-defined]
        root._ui_main_thread_id = threading.get_ident()  # type: ignore[attr-defined]
        root._ui_wake_rchan = None  # type: ignore[attr-defined]
        root._ui_wake_wsock = None  # type: ignore[attr-defined]
        root._ui_wake_cmd = None  # type: ignore[attr-defined]
        root._ui_wake_fallback_poll = False  # type: ignore[attr-defined]
        root._ui_drain_after_id = None  # type: ignore[attr-defined]

        root._setup_ui_wakeup = types.MethodType(ZenLiveApp._setup_ui_wakeup, root)  # type: ignore[attr-defined]
        root._close_ui_wakeup = types.MethodType(ZenLiveApp._close_ui_wakeup, root)  # type: ignore[attr-defined]
        root._on_ui_wake_readable = types.MethodType(ZenLiveApp._on_ui_wake_readable, root)  # type: ignore[attr-defined]
        root.call_ui = types.MethodType(ZenLiveApp.call_ui, root)  # type: ignore[attr-defined]
        root._drain_ui_queue = types.MethodType(ZenLiveApp._drain_ui_queue, root)  # type: ignore[attr-defined]
        root._setup_ui_wakeup()  # type: ignore[attr-defined]

        assert root._ui_wake_wsock is not None  # type: ignore[attr-defined]
        assert root._ui_wake_fallback_poll is False  # type: ignore[attr-defined]

        results: list[int] = []
        done = threading.Event()

        def _worker() -> None:
            for i in range(5):
                root.call_ui(lambda val=i: results.append(val))  # type: ignore[attr-defined]
            root.call_ui(done.set)  # type: ignore[attr-defined]

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

        deadline = time.monotonic() + 2.5
        while not done.is_set() and time.monotonic() < deadline:
            root.update()
            time.sleep(0.005)
        root.update()

        assert results == [0, 1, 2, 3, 4]
        assert root._ui_drain_after_id is None  # type: ignore[attr-defined]
        assert root._ui_wake_pending is False  # type: ignore[attr-defined]
    finally:
        root._closing = True  # type: ignore[attr-defined]
        root._close_ui_wakeup()  # type: ignore[attr-defined]
        root.destroy()

    # time-pos güncellemeleri saniyede ~6-7 ile sınırlandırılmalı, büyük atlamalarda hemen bildirmeli
    states: list[float | None] = []
    fake_mod = SimpleNamespace(MPV=_FakeMPV)
    with (
        mock.patch("core.player.mpv", fake_mod),
        mock.patch("core.player.write_mpv_log"),
    ):
        player = ZenLivePlayer(wid=202, on_state=lambda st: states.append(st.position))
        handler = player.mpv_instance.prop_handlers["time-pos"]

        clock = [100.0]
        with mock.patch("core.player.time.monotonic", side_effect=lambda: clock[0]):
            handler("time-pos", 10.0)
            states.clear()
            for step in range(1, 31):
                clock[0] = 100.0 + step * 0.01  # toplam 0.30s -> en fazla 2-3 bildirim
                handler("time-pos", 10.0 + step * 0.016)
            assert len(states) <= 4
            assert player.get_state().position == pytest.approx(10.0 + 30 * 0.016)

            # Büyük sarma atlaması (>= 1.5s) gecikmeden bildirilmeli
            prev_len = len(states)
            clock[0] += 0.01
            handler("time-pos", 25.0)
            assert len(states) == prev_len + 1
            assert states[-1] == 25.0


# ---------------------------------------------------------------------------
# 4.4 Paketlemenin onedir düzenine geçirilmiş olması
# ---------------------------------------------------------------------------


def test_packaging_uses_onedir_consistently() -> None:
    root = Path(__file__).resolve().parent.parent
    spec_src = (root / "ZenLive.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_src)

    exe_calls: list[ast.Call] = []
    collect_calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "EXE":
                exe_calls.append(node)
            elif node.func.id == "COLLECT":
                collect_calls.append(node)

    assert len(exe_calls) == 1
    exe_kw = {kw.arg: ast.literal_eval(kw.value) for kw in exe_calls[0].keywords if kw.arg == "exclude_binaries"}
    assert exe_kw.get("exclude_binaries") is True
    assert len(collect_calls) == 1

    iss_src = (root / "installer" / "ZenLive.iss").read_text(encoding="utf-8")
    assert r'Source: "..\release_build\dist\ZenLive\*"; DestDir: "{app}"' in iss_src

    setup_bat = (root / "build_installer.bat").read_text(encoding="utf-8")
    assert r"release_build\dist\ZenLive\ZenLive.exe" in setup_bat

    exe_bat = (root / "build_exe.bat").read_text(encoding="utf-8")
    assert r"dist\ZenLive\ZenLive.exe" in exe_bat


# ---------------------------------------------------------------------------
# 4.5 Günlük dosyasının açık tutulması ve Streamlink stderr kuyruğu kaydı
# ---------------------------------------------------------------------------


def test_mpv_log_keeps_file_handle_open_and_logs_streamlink_stderr_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "mpv_log.txt"
    monkeypatch.setattr(player_mod, "MPV_LOG_PATH", str(log_path))
    close_mpv_log()

    open_calls = 0
    real_open = builtins.open

    def _spy_open(file, *args, **kwargs):
        nonlocal open_calls
        if str(file) == str(log_path):
            open_calls += 1
        return real_open(file, *args, **kwargs)

    try:
        with mock.patch("builtins.open", side_effect=_spy_open):
            for i in range(20):
                write_mpv_log(f"satir-{i}")
        assert open_calls == 1
        lines = log_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 20

        # MAX_LOG_BYTES aşılınca güvenli döndürme yapmalı
        monkeypatch.setattr(player_mod, "MAX_LOG_BYTES", 80)
        write_mpv_log("x" * 120)
        assert (tmp_path / "mpv_log.txt.1").is_file()
        assert log_path.is_file()
    finally:
        close_mpv_log()

    # run_streamlink ve StreamlinkProxy başarısızlıklarında sorgu dizisi gizlenmiş stderr kaydedilmeli
    monkeypatch.setattr(player_mod, "MAX_LOG_BYTES", 2 * 1024 * 1024)
    log_path2 = tmp_path / "mpv_streamlink.txt"
    monkeypatch.setattr(player_mod, "MPV_LOG_PATH", str(log_path2))
    close_mpv_log()
    try:
        class _FailProc:
            returncode = 1
            stdout = None
            stderr = None
            _handle = None

            def communicate(self, timeout=None):
                return ("", "error: https://edge.cdn/live.m3u8?token=SECRET_TOK fails")

            def kill(self):
                return None

            def wait(self, timeout=None):
                return 1

        fail_proc = _FailProc()
        with (
            mock.patch("core.proxy.find_streamlink", return_value="streamlink.exe"),
            mock.patch("core.proxy.subprocess.Popen", return_value=fail_proc),
        ):
            res = run_streamlink(["--stream-url", "--", "https://twitch.tv/x", "best"])
            assert res.returncode == 1

        proxy = StreamlinkProxy()
        bad_proxy_proc = _FakeStreamProc(
            stdout_chunks=[],
            stderr_lines=[b"[cli][error] Opening failed for https://video.cdn/a?sig=TOPSECRET\n"],
            stay_open=False,
        )
        with mock.patch.object(proxy, "_spawn_streamlink", return_value=bad_proxy_proc):
            url, err = proxy.start("https://twitch.tv/x", "best")
            assert url is None and err is not None
        tail = proxy.get_last_stderr_tail()
        assert tail and "TOPSECRET" not in tail[0]
        assert "https://video.cdn/a" in tail[0]

        content = log_path2.read_text(encoding="utf-8")
        assert "SECRET_TOK" not in content
        assert "TOPSECRET" not in content
        assert "[streamlink] run_streamlink:" in content
        assert "[streamlink] StreamlinkProxy" in content
    finally:
        close_mpv_log()
