"""Dağıtım güvenliği, yol izolasyonu ve argüman enjeksiyonu testleri."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from auth.oauth_server import OAuthLoopbackServer
from core.config import APP_NAME, _resolve_data_dir, is_public_release
from core.proxy import StreamlinkProxy


def test_resolve_data_dir_respects_frozen_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = str(tmp_path / "app")
    local_base = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local_base))

    assert _resolve_data_dir(False, app_dir) == app_dir
    frozen_dir = _resolve_data_dir(True, app_dir)
    assert frozen_dir == os.path.join(str(local_base), APP_NAME)
    assert os.path.isdir(frozen_dir)


def test_is_public_release_env_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZENLIVE_PUBLIC_RELEASE", raising=False)
    assert is_public_release() is False
    monkeypatch.setenv("ZENLIVE_PUBLIC_RELEASE", "1")
    assert is_public_release() is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "--player=cmd.exe",
        "-v",
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "https://twitch.tv/test\n--help",
        "https://",
    ],
)
def test_streamlink_proxy_rejects_malicious_urls(bad_url: str) -> None:
    proxy = StreamlinkProxy()
    with patch("core.proxy.subprocess.Popen") as popen_mock, patch("core.proxy.run_streamlink") as run_mock:
        url_res, err = proxy.start(bad_url, "best")
        assert url_res is None and err is not None
        direct_url, direct_err = StreamlinkProxy.get_direct_url(bad_url, "best")
        assert direct_url is None and direct_err is not None
        assert StreamlinkProxy.get_available_qualities(bad_url) == []
        popen_mock.assert_not_called()
        run_mock.assert_not_called()


@pytest.mark.parametrize("bad_quality", ["--help", "-Q", "best\n--version", "1080p;calc", "best arg"])
def test_streamlink_proxy_rejects_malicious_qualities(bad_quality: str) -> None:
    proxy = StreamlinkProxy()
    with patch("core.proxy.subprocess.Popen") as popen_mock, patch("core.proxy.run_streamlink") as run_mock:
        url_res, err = proxy.start("https://www.twitch.tv/test", bad_quality)
        assert url_res is None and err is not None
        direct_url, direct_err = StreamlinkProxy.get_direct_url("https://www.twitch.tv/test", bad_quality)
        assert direct_url is None and direct_err is not None
        popen_mock.assert_not_called()
        run_mock.assert_not_called()


def test_streamlink_proxy_inserts_double_dash_before_positional_args() -> None:
    recorded_args: list[str] = []

    def _fake_run(args: list[str], timeout: float = 30.0):
        recorded_args.extend(args)

        class _Proc:
            returncode = 0
            stdout = "https://cdn.example.com/stream.m3u8\n"
            stderr = ""

        return _Proc()

    with patch("core.proxy.run_streamlink", side_effect=_fake_run):
        res, err = StreamlinkProxy.get_direct_url("https://www.twitch.tv/channel", "1080p60,best")
    assert err is None
    assert res == "https://cdn.example.com/stream.m3u8"
    assert "--" in recorded_args
    dash_idx = recorded_args.index("--")
    assert recorded_args[dash_idx + 1 :] == ["https://www.twitch.tv/channel", "1080p60,best"]


def test_oauth_loopback_server_rejects_non_loopback_host() -> None:
    with pytest.raises(ValueError):
        OAuthLoopbackServer(host="0.0.0.0")
    with pytest.raises(ValueError):
        OAuthLoopbackServer(host="192.168.1.10")


def test_public_repo_hygiene_no_machine_paths_trademarks_or_shell_true() -> None:
    root = Path(__file__).resolve().parent.parent
    py_targets = [root / "main.py"]
    for sub in ("auth", "core", "providers", "themes", "ui", "assets"):
        py_targets.extend((root / sub).rglob("*.py"))

    for path in py_targets:
        text = path.read_text(encoding="utf-8")
        assert "shell=True" not in text, f"shell=True found in {path}"

    text_targets: list[Path] = [
        *py_targets,
        *(root / "tests").rglob("*.py"),
        *(root / "installer").rglob("*"),
        root / "README.md",
        root / "ZenLive.spec",
        root / "ZenLive.bat",
        root / "exe_olustur.bat",
        root / "setup_olustur.bat",
    ]
    self_path = Path(__file__).resolve()
    forbidden_paths = tuple(
        f"c:{sep}{seg}{sep}"
        for sep in ("\\", "/")
        for seg in ("users", "projeler")
    )
    for path in text_targets:
        if not path.is_file() or path.resolve() == self_path:
            continue
        if path.suffix.lower() in (".pyc", ".pyo", ".png", ".ico", ".exe", ".dll"):
            continue
        low = path.read_text(encoding="utf-8").lower()
        for pat in forbidden_paths:
            assert pat not in low, f"Machine-specific path ({pat}) found in {path}"

    assert not (root / "assets" / "kick_wordmark.png").exists()
    assert not (root / "assets" / "twitch_wordmark.png").exists()
