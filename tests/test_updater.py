"""Güncelleme denetimi, doğrulanmış indirme, kurulum ve UpdateController testleri."""

from __future__ import annotations

import hashlib
import http.client
import os
import re
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from core import updater
from core.updater import ReleaseInfo, UpdateCancelled, UpdateError
from ui.updates import _CHECK_EVERY_MS, _TOAST_RETRY_MS, UpdateController

_ROOT_DIR = Path(__file__).resolve().parent.parent
_VALID_SHA = "a" * 64


def _payload(
    *,
    draft: bool = False,
    prerelease: bool = False,
    tag_name: str = "v1.2.3",
    assets: Any = ...,
    asset_name: str = updater.SETUP_ASSET_NAME,
    digest: Any = f"sha256:{_VALID_SHA}",
    size: Any = 1024,
    browser_download_url: str = "https://github.com/TheBleas/ZenLive/releases/download/v1.2.3/ZenLive_Setup.exe",
) -> dict[str, Any]:
    if assets is ...:
        asset: dict[str, Any] = {
            "name": asset_name,
            "size": size,
            "browser_download_url": browser_download_url,
        }
        if digest is not None:
            asset["digest"] = digest
        assets = [asset]
    return {
        "draft": draft,
        "prerelease": prerelease,
        "tag_name": tag_name,
        "assets": assets,
    }


class _FakeResponse:
    def __init__(self, chunks: list[bytes], *, error: BaseException | None = None) -> None:
        self._chunks = iter(chunks)
        self._error = error

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def read(self, _n: int = -1) -> bytes:
        try:
            return next(self._chunks)
        except StopIteration:
            if self._error is not None:
                raise self._error
            return b""


class _FakeDb:
    def __init__(self) -> None:
        self._state: dict[str, str] = {}

    def get_app_state(self, key: str) -> str:
        return self._state.get(key, "")

    def set_app_state(self, key: str, value: str) -> None:
        self._state[key] = value


class _FakeApp:
    def __init__(self) -> None:
        self.after_calls: list[tuple[int, Any]] = []
        self.db = _FakeDb()
        self.toast = SimpleNamespace(show=MagicMock())
        self.current_prefs = SimpleNamespace(extra={})
        self._player_view = None
        self.is_app_fullscreen = False

    def after(self, ms: int, callback: Any) -> str:
        self.after_calls.append((ms, callback))
        return f"job-{len(self.after_calls)}"

    def after_cancel(self, _job: str) -> None:
        pass

    def call_ui(self, fn: Any) -> None:
        fn()


@pytest.fixture()
def controller_env(monkeypatch: pytest.MonkeyPatch) -> tuple[UpdateController, _FakeApp]:
    monkeypatch.setattr(updater, "find_install_scope", lambda: None)
    app = _FakeApp()
    ctl = UpdateController(app)  # type: ignore[arg-type]
    monkeypatch.setattr(ctl, "_run", lambda work, _name: work())
    return ctl, app


# 1. parse_version / is_newer
def test_parse_version_and_is_newer() -> None:
    assert updater.parse_version("v1.0.10") == (1, 0, 10)
    assert updater.parse_version("1.0.9") == (1, 0, 9)
    assert updater.is_newer("v1.0.10", "1.0.9") is True
    assert updater.is_newer("1.0.9", "1.0.9") is False
    assert updater.is_newer("v1.0.9", "1.0.9") is False
    assert updater.is_newer("1.0.8", "1.0.9") is False


@pytest.mark.parametrize("bad_tag", ["", "v1.2", "1.0.5-beta", "latest", "1.0.5; calc"])
def test_invalid_version_tags_rejected(bad_tag: str) -> None:
    assert updater.parse_version(bad_tag) is None
    assert updater.is_newer(bad_tag, "1.0.0") is False
    assert updater.is_newer("2.0.0", bad_tag) is False


# 2. parse_release geçerli yanıt ve sabit depo adresleri
def test_parse_release_uses_constant_repo_urls() -> None:
    data = _payload(
        tag_name="v1.5.2",
        digest=f"sha256:{_VALID_SHA.upper()}",
        size=4096,
        browser_download_url="https://evil.example/ZenLive_Setup.exe",
    )
    info = updater.parse_release(data)
    assert info == ReleaseInfo(version="1.5.2", sha256=_VALID_SHA, size=4096)
    assert info.page_url == f"https://github.com/{updater.GITHUB_REPO}/releases/tag/v1.5.2"
    assert info.download_url == (
        f"https://github.com/{updater.GITHUB_REPO}/releases/download/v1.5.2/{updater.SETUP_ASSET_NAME}"
    )
    assert "evil.example" not in info.download_url
    assert "evil.example" not in info.page_url


# 3. parse_release geçersiz yanıtlar
@pytest.mark.parametrize(
    "bad_payload",
    [
        pytest.param(_payload(draft=True), id="draft"),
        pytest.param(_payload(prerelease=True), id="prerelease"),
        pytest.param(_payload(tag_name="1.0.5-beta"), id="bad_tag"),
        pytest.param(_payload(assets=[]), id="no_assets"),
        pytest.param(_payload(assets=None), id="assets_none"),
        pytest.param(_payload(asset_name="Other_Setup.exe"), id="wrong_asset_name"),
        pytest.param(_payload(digest=None), id="missing_digest"),
        pytest.param(_payload(digest="md5:" + "a" * 32), id="md5_digest"),
        pytest.param(_payload(size=0), id="size_zero"),
        pytest.param(_payload(size=updater._MAX_SETUP_BYTES + 1), id="size_too_large"),
        pytest.param(["not", "a", "dict"], id="non_dict"),
    ],
)
def test_parse_release_rejects_invalid_payloads(bad_payload: Any) -> None:
    with pytest.raises(UpdateError) as exc_info:
        updater.parse_release(bad_payload)
    assert exc_info.value.code == "check"


# 4. fetch_latest_release hata dönüşümleri
@pytest.mark.parametrize("error", [OSError("ağ hatası"), http.client.IncompleteRead(b"")])
def test_fetch_latest_release_network_error_becomes_check_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def _fail(*_a: object, **_kw: object) -> Any:
        raise error

    monkeypatch.setattr(updater, "_open", _fail)
    with pytest.raises(UpdateError) as exc_info:
        updater.fetch_latest_release()
    assert exc_info.value.code == "check"


def test_fetch_latest_release_invalid_json_becomes_check_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "_open", lambda *_a, **_kw: _FakeResponse([b"{bozuk json"]))
    with pytest.raises(UpdateError) as exc_info:
        updater.fetch_latest_release()
    assert exc_info.value.code == "check"


# 5. download_release başarı ve hata durumları
def _assert_no_installer_artifacts(directory: Path) -> None:
    leftovers = [p.name for p in directory.iterdir() if p.name.endswith((".exe", ".part"))]
    assert leftovers == []


def test_download_release_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data = b"zenlive-installer-payload"
    digest = hashlib.sha256(data).hexdigest()
    release = ReleaseInfo(version="1.2.3", sha256=digest, size=len(data))
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    monkeypatch.setattr(updater, "_open", lambda *_a, **_kw: _FakeResponse([data[:10], data[10:]]))

    progress: list[tuple[int, int]] = []
    out_path = updater.download_release(release, on_progress=lambda done, total: progress.append((done, total)))

    assert Path(out_path) == tmp_path / "ZenLive_Setup_1.2.3.exe"
    assert Path(out_path).read_bytes() == data
    assert progress[-1] == (len(data), len(data))
    assert not (tmp_path / "ZenLive_Setup_1.2.3.exe.part").exists()


@pytest.mark.parametrize(
    ("chunks", "size_delta", "wrong_hash", "read_error", "expected_code"),
    [
        pytest.param([b"abcdef"], 0, True, None, "verify", id="wrong_hash"),
        pytest.param([b"abc", b"defg"], -1, False, None, "verify", id="longer_than_size"),
        pytest.param([b"abc"], 3, False, None, "download", id="shorter_than_size"),
        pytest.param([b"abc"], 3, False, OSError("bağlantı koptu"), "download", id="read_oserror"),
        pytest.param([b"abc"], 3, False, http.client.IncompleteRead(b""), "download", id="read_incomplete"),
    ],
)
def test_download_release_failures_clean_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    chunks: list[bytes],
    size_delta: int,
    wrong_hash: bool,
    read_error: BaseException | None,
    expected_code: str,
) -> None:
    raw = b"".join(chunks)
    sha = _VALID_SHA if wrong_hash else hashlib.sha256(raw).hexdigest()
    release = ReleaseInfo(version="1.2.3", sha256=sha, size=len(raw) + size_delta)
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    monkeypatch.setattr(updater, "_open", lambda *_a, **_kw: _FakeResponse(chunks, error=read_error))

    with pytest.raises(UpdateError) as exc_info:
        updater.download_release(release)

    assert exc_info.value.code == expected_code
    _assert_no_installer_artifacts(tmp_path)


def test_download_release_cancelled_cleans_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data = b"payload"
    release = ReleaseInfo(version="1.2.3", sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    monkeypatch.setattr(updater, "_open", lambda *_a, **_kw: _FakeResponse([data]))

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(UpdateCancelled):
        updater.download_release(release, cancel=cancel)

    _assert_no_installer_artifacts(tmp_path)


# 6. clean_leftovers
def test_clean_leftovers_removes_only_setup_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    for name in (
        "ZenLive_Setup_1.0.5.exe",
        "ZenLive_Setup_1.0.5.exe.part",
        "notes.txt",
        "install.log",
    ):
        (tmp_path / name).write_bytes(b"x")

    updater.clean_leftovers()

    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert remaining == ["install.log", "notes.txt"]


# 7. launch_installer
def test_launch_installer_rejects_tampered_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    installer = tmp_path / "ZenLive_Setup_1.2.3.exe"
    installer.write_bytes(b"original")
    release = ReleaseInfo(version="1.2.3", sha256=hashlib.sha256(b"original").hexdigest(), size=8)
    installer.write_bytes(b"tampered")

    popen = MagicMock()
    monkeypatch.setattr(updater.subprocess, "Popen", popen)

    with pytest.raises(UpdateError) as exc_info:
        updater.launch_installer(str(installer), release, "/CURRENTUSER")

    assert exc_info.value.code == "verify"
    popen.assert_not_called()
    assert not installer.exists()


def test_launch_installer_args_and_sanitized_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data = b"verified-installer"
    installer = tmp_path / "ZenLive_Setup_1.2.3.exe"
    installer.write_bytes(data)
    release = ReleaseInfo(version="1.2.3", sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    app_dir = tmp_path / "app"
    inside_sub = app_dir / "bin"
    outside_dir = tmp_path / "system_tools"
    monkeypatch.setattr(updater, "APP_DIR", str(app_dir))
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "dummy.pkg")
    monkeypatch.setenv("TCL_LIBRARY", "dummy_tcl")
    monkeypatch.setenv("TWITCH_CLIENT_SECRET", "dummy_secret")
    monkeypatch.setenv("PATH", os.pathsep.join([str(app_dir), str(inside_sub), str(outside_dir)]))

    popen = MagicMock()
    monkeypatch.setattr(updater.subprocess, "Popen", popen)

    updater.launch_installer(str(installer), release, "/CURRENTUSER", turkish=True)

    popen.assert_called_once()
    args = popen.call_args.args[0]
    kwargs = popen.call_args.kwargs
    assert isinstance(args, list)
    assert not kwargs.get("shell")
    assert args[0] == str(installer)
    for flag in ("/CURRENTUSER", "/SILENT", "/RELAUNCH=1", "/LANG=turkish"):
        assert flag in args

    env = kwargs["env"]
    for forbidden in ("_PYI_ARCHIVE_FILE", "TCL_LIBRARY", "TWITCH_CLIENT_SECRET"):
        assert forbidden not in env
    path_entries = env["PATH"].split(os.pathsep)
    assert str(app_dir) not in path_entries
    assert str(inside_sub) not in path_entries
    assert str(outside_dir) in path_entries


def test_launch_installer_popen_oserror_becomes_launch_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data = b"verified-installer"
    installer = tmp_path / "ZenLive_Setup_1.2.3.exe"
    installer.write_bytes(data)
    release = ReleaseInfo(version="1.2.3", sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    monkeypatch.setattr(updater.subprocess, "Popen", MagicMock(side_effect=OSError("başlatılamadı")))

    with pytest.raises(UpdateError) as exc_info:
        updater.launch_installer(str(installer), release, "/ALLUSERS")
    assert exc_info.value.code == "launch"


# 8. _HttpsOnlyRedirect
def test_https_only_redirect_blocks_http() -> None:
    handler = updater._HttpsOnlyRedirect()
    req = urllib.request.Request("https://github.com/TheBleas/ZenLive/releases/latest")
    with pytest.raises(UpdateError) as exc_info:
        handler.redirect_request(req, None, 302, "Found", {}, "http://example.com/ZenLive_Setup.exe")
    assert exc_info.value.code == "download"


# 9. Kurulum betiği tutarlılığı
def test_installer_script_matches_updater_and_main() -> None:
    iss_text = (_ROOT_DIR / "installer" / "ZenLive.iss").read_text(encoding="utf-8")
    main_text = (_ROOT_DIR / "main.py").read_text(encoding="utf-8")

    appid_match = re.search(r"AppId=\{\{([0-9A-Fa-f-]+)\}", iss_text)
    assert appid_match is not None
    assert f"{{{appid_match[1]}}}" in updater._UNINSTALL_KEY

    assert "{param:RELAUNCH|0}" in iss_text

    mutex_match = re.search(r'#define\s+MyAppMutex\s+"([^"]+)"', iss_text)
    assert mutex_match is not None
    assert mutex_match[1] in main_text


# 10. UpdateController hata davranışı (otomatik sessiz, elle hata)
def test_controller_check_failure_silent_when_auto_and_error_when_manual(
    controller_env: tuple[UpdateController, _FakeApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl, app = controller_env
    monkeypatch.setattr(
        updater, "fetch_latest_release", MagicMock(side_effect=UpdateError("check", "çevrimdışı"))
    )

    ctl.check(manual=False)
    assert ctl.status != "error"
    app.toast.show.assert_not_called()

    ctl.check(manual=True)
    assert ctl.status == "error"
    assert ctl.error_code == "check"


def test_controller_recovers_from_unexpected_errors(
    controller_env: tuple[UpdateController, _FakeApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl, _app = controller_env
    monkeypatch.setattr(updater, "fetch_latest_release", MagicMock(side_effect=RuntimeError("beklenmeyen")))
    ctl.check(manual=True)
    assert (ctl.status, ctl.error_code, ctl.is_busy) == ("error", "check", False)

    ctl.release = ReleaseInfo(version="9.9.9", sha256=_VALID_SHA, size=1024)
    monkeypatch.setattr(updater, "download_release", MagicMock(side_effect=RuntimeError("beklenmeyen")))
    ctl.install()
    assert (ctl.status, ctl.error_code, ctl.is_busy) == ("error", "download", False)


# 11. UpdateController yeni sürüm bildirimi ve tam ekran ertelemesi
def test_controller_announces_new_version_once(
    controller_env: tuple[UpdateController, _FakeApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl, app = controller_env
    release = ReleaseInfo(version="9.9.9", sha256=_VALID_SHA, size=1024)
    monkeypatch.setattr(updater, "fetch_latest_release", lambda: release)

    ctl.check(manual=False)
    ctl.check(manual=False)

    assert ctl.status == "available"
    assert app.toast.show.call_count == 1


def test_controller_defers_toast_while_app_fullscreen(
    controller_env: tuple[UpdateController, _FakeApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl, app = controller_env
    app.is_app_fullscreen = True
    release = ReleaseInfo(version="9.9.9", sha256=_VALID_SHA, size=1024)
    monkeypatch.setattr(updater, "fetch_latest_release", lambda: release)

    ctl.check(manual=False)
    app.toast.show.assert_not_called()
    assert app.after_calls == [(_TOAST_RETRY_MS, ctl._announce)]

    # Tam ekrandan çıkıldığında zamanlanan yeniden deneme bildirimi göstermeli
    app.is_app_fullscreen = False
    app.after_calls[0][1]()
    assert app.toast.show.call_count == 1


# 12. _auto_check kullanıcı tercihine uyar
def test_controller_auto_check_respects_disabled_preference(
    controller_env: tuple[UpdateController, _FakeApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctl, app = controller_env
    app.current_prefs.extra["auto_update_check"] = False
    check_spy = MagicMock()
    monkeypatch.setattr(ctl, "check", check_spy)

    ctl._auto_check()

    check_spy.assert_not_called()
    assert app.after_calls == [(_CHECK_EVERY_MS, ctl._auto_check)]
