"""Çoklu bilgisayar, çoklu monitör, yüksek DPI, GPU yedekleme ve güvenlik testleri."""

from __future__ import annotations

import http.client
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import customtkinter as ctk
import pytest

from assets.media_cache import MediaCache, _validate_remote_media_url
from auth.oauth_server import OAuthLoopbackServer
from core.config import diagnose_runtime_dependencies, find_streamlink
from core.display import detect_primary_monitor_specs, get_monitor_physical_work_area
from core.player import ZenLivePlayer
from core.proxy import StreamlinkProxy
from themes.theme_manager import ThemeManager
from ui.player.settings_popover import _PlayerSettingsPopover
from ui.widgets import Tooltip, center_toplevel


@pytest.mark.parametrize(
    "blocked_url",
    [
        "",
        "file:///C:/Windows/win.ini",
        "ftp://example.com/avatar.png",
        "http://127.0.0.1:8080/avatar.png",
        "http://localhost/avatar.png",
        "http://169.254.169.254/latest/meta-data/",
        "https://192.168.1.50/secret.png",
        "https://example.com/a.png\r\nX-Test: 1",
    ],
)
def test_media_cache_blocks_ssrf_and_local_uris(tmp_path: Path, blocked_url: str) -> None:
    assert _validate_remote_media_url(blocked_url) is False
    mc = MediaCache(disk_dir=str(tmp_path / "mc"), auto_prune=False)
    try:
        assert mc._download_bytes(blocked_url) is None
    finally:
        mc.close()


def test_media_cache_blocks_redirect_to_loopback(tmp_path: Path) -> None:
    mc = MediaCache(disk_dir=str(tmp_path / "mc"), auto_prune=False)

    class _FakeResp:
        status_code = 302
        content = b""
        headers = {"location": "http://127.0.0.1:9000/secret.png"}

    class _FakeHttpx:
        def get(self, *_args, **_kwargs):
            return _FakeResp()

    try:
        with (
            patch("assets.media_cache.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
            patch.object(mc, "_get_httpx_client", return_value=_FakeHttpx()),
            patch("assets.media_cache._curl_cffi", None),
        ):
            assert mc._download_bytes("https://cdn.twitch.tv/avatar.png") is None
    finally:
        mc.close()


def test_oauth_loopback_rejects_forged_host_header() -> None:
    with OAuthLoopbackServer(port=0, expected_state="s123") as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3.0)
        try:
            conn.putrequest("GET", "/callback?code=abc&state=s123", skip_host=True)
            conn.putheader("Host", f"evil.example:{srv.port}")
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 403
        finally:
            conn.close()

        conn_ok = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3.0)
        try:
            conn_ok.request("GET", "/callback?code=abc&state=s123")
            resp_ok = conn_ok.getresponse()
            assert resp_ok.status == 200
        finally:
            conn_ok.close()


def test_streamlink_proxy_rejects_control_chars_in_extra_args() -> None:
    proxy = StreamlinkProxy()
    with patch("core.proxy.subprocess.Popen") as popen_mock, patch("core.proxy.run_streamlink") as run_mock:
        res_url, err = proxy.start("https://www.twitch.tv/test", "best", extra_args=["--arg\n--bad"])
        assert res_url is None and err is not None
        d_url, d_err = StreamlinkProxy.get_direct_url(
            "https://www.twitch.tv/test", "best", extra_args=["--arg\r\n"]
        )
        assert d_url is None and d_err is not None
        assert StreamlinkProxy.get_available_qualities("https://www.twitch.tv/test", extra_args=["x\x00y"]) == []
        popen_mock.assert_not_called()
        run_mock.assert_not_called()


def test_player_gpu_fallback_chain_to_software() -> None:
    calls: list[dict] = []

    class _FakeMPVInstance:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)
            if kwargs.get("vo") in ("gpu-next", "gpu"):
                raise RuntimeError(f"{kwargs.get('vo')} unsupported")
            self.props: dict[str, object] = {}
            self.commands: list[tuple] = []

        def property_observer(self, _name):
            return lambda fn: fn

        def event_callback(self, _name):
            return lambda fn: fn

        def __setitem__(self, key, value):
            self.props[key] = value

        def command(self, *args):
            self.commands.append(args)

        def terminate(self):
            return None

    fake_mod = SimpleNamespace(MPV=_FakeMPVInstance)
    with patch("core.player.mpv", fake_mod):
        player = ZenLivePlayer(wid=12345)
        try:
            assert [c.get("vo") for c in calls] == ["gpu-next", "gpu", "direct3d,sdl,gpu"]
            assert player._vo_backend == "software-fallback"
            assert player._supports_glsl_shaders is False
            player.apply_video_settings("bilinear", True, upscale_profile="fsrcnnx8")
            assert not any("glsl-shaders" in cmd for cmd in player._mpv.commands)
        finally:
            player.terminate()


def test_detect_primary_monitor_specs_and_high_dpi_positioning() -> None:
    res, ref = detect_primary_monitor_specs()
    assert res in ("1080p", "1440p", "2160p")
    assert ref in ("60", "144", "240")

    root = ctk.CTk()
    root.withdraw()
    root.geometry("1200x760+-2000+-2000")
    try:
        mx, my, mw, mh, sc = get_monitor_physical_work_area(root)
        assert mw >= 320 and mh >= 240 and sc >= 0.5

        # 1) center_toplevel: 150% DPI ölçeğinde ve negatif X yan monitörde fiziksel konum korumalı
        dlg = ctk.CTkToplevel(root)
        dlg.withdraw()
        try:
            with (
                patch("ui.widgets.get_monitor_physical_work_area", return_value=(-1920, 0, 1920, 1040, 1.5)),
                patch("ui.widgets.get_window_scaling_factor", return_value=1.5),
            ):
                root.winfo_rootx = lambda: -1600  # type: ignore[method-assign]
                root.winfo_rooty = lambda: 100  # type: ignore[method-assign]
                root.winfo_width = lambda: 1200  # type: ignore[method-assign]
                root.winfo_height = lambda: 760  # type: ignore[method-assign]
                center_toplevel(dlg, root, 560, 420)
                geom = dlg.geometry()
                # Fiziksel koordinatlar (-1920..0 aralığı) çift bölünmeden negatif yan monitörde kalmalı
                assert "+-" in geom or "-1" in geom
        finally:
            dlg.destroy()

        # 2) Tooltip: negatif X yan monitörde x < 0 olarak yerinde kalmalı (0'a atlamamalı)
        btn = ctk.CTkButton(root, text="Test", width=40, height=30)
        btn.pack()
        root.update()
        tip = Tooltip(btn, "Bilgi metni", ThemeManager("oled_black"))
        with patch("ui.widgets.get_monitor_physical_work_area", return_value=(-1920, 0, 1920, 1040, 1.5)):
            btn.winfo_ismapped = lambda: True  # type: ignore[method-assign]
            btn.winfo_rootx = lambda: -1000  # type: ignore[method-assign]
            btn.winfo_rooty = lambda: 300  # type: ignore[method-assign]
            btn.winfo_width = lambda: 40  # type: ignore[method-assign]
            btn.winfo_height = lambda: 30  # type: ignore[method-assign]
            tip.show()
            assert tip._tip_win is not None
            assert tip._tip_win.winfo_x() < 0
            tip.hide()

        # 3) _PlayerSettingsPopover: negatif X yan monitörde x < 0 konumlanmalı
        pop = _PlayerSettingsPopover(
            root,
            anchor_widget=btn,
            palette=ThemeManager("oled_black").current,
            current_quality="En iyi",
            current_speed=1.0,
            shader_enabled=False,
            current_scaler="bilinear",
            chat_font_size=11,
            chat_open=True,
            on_select_quality=lambda _q: None,
            on_select_speed=lambda _s: None,
            on_toggle_shader=lambda: None,
            on_select_scaler=lambda _sc: None,
            on_adjust_chat_font=lambda _d: None,
            on_toggle_chat=lambda: None,
            on_toggle_stats=lambda: None,
        )
        try:
            with patch("ui.player.settings_popover.get_monitor_physical_work_area", return_value=(-1920, 0, 1920, 1040, 1.5)):
                btn.winfo_rootx = lambda: -300  # type: ignore[method-assign]
                btn.winfo_rooty = lambda: 500  # type: ignore[method-assign]
                btn.winfo_width = lambda: 40  # type: ignore[method-assign]
                btn.winfo_height = lambda: 30  # type: ignore[method-assign]
                pop._reposition()
                pop.update_idletasks()
                assert "+-" in pop.geometry() or pop.winfo_x() < 0
        finally:
            if pop.winfo_exists():
                pop.destroy()
    finally:
        root.destroy()


def test_streamlink_discovery_checks_standard_dirs_only_when_allowed(tmp_path: Path, monkeypatch) -> None:
    empty_dir = tmp_path / "empty_app"
    empty_dir.mkdir()
    prog_files = tmp_path / "ProgramFiles"
    sl_exe = prog_files / "Streamlink" / "bin" / "streamlink.exe"
    sl_exe.parent.mkdir(parents=True)
    sl_exe.write_bytes(b"stub")

    monkeypatch.setenv("ProgramFiles", str(prog_files))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "PF86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalApp"))

    with patch("core.config.shutil.which", return_value=None):
        diag_no_sys = diagnose_runtime_dependencies([str(empty_dir)], check_system_path=False)
        assert diag_no_sys["streamlink_ok"] is False

        diag_with_sys = diagnose_runtime_dependencies([str(empty_dir)], check_system_path=True)
        assert diag_with_sys["streamlink_ok"] is True
        assert Path(diag_with_sys["streamlink_path"]) == sl_exe
        assert Path(find_streamlink([str(empty_dir)])) == sl_exe
