"""GitHub Releases üzerinden sürüm denetimi, doğrulanmış indirme ve kurulumu başlatma."""

from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.config import (
    ALLOWED_ENV_KEYS,
    APP_DIR,
    APP_NAME,
    APP_VERSION,
    DATA_DIR,
    FROZEN,
    is_public_release,
)

GITHUB_REPO: str = "TheBleas/ZenLive"
LATEST_API_URL: str = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
SETUP_ASSET_NAME: str = "ZenLive_Setup.exe"
UPDATES_DIR: str = os.path.join(DATA_DIR, "updates")

# installer/ZenLive.iss içindeki AppId ile aynı olmalıdır
_UNINSTALL_KEY: str = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{7D5E8B3A-4C91-4E2A-9B7F-3A61E2C49D10}_is1"
)
_TAG_RE = re.compile(r"^v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
_LEFTOVER_RE = re.compile(r"^ZenLive_Setup_\d+\.\d+\.\d+\.exe(\.part)?$")
_MAX_API_BYTES: int = 2 * 1024 * 1024
_MAX_SETUP_BYTES: int = 600 * 1024 * 1024
_CHUNK: int = 256 * 1024
# Yarıda kesilen yanıt (IncompleteRead) OSError değildir
_NETWORK_ERRORS = (OSError, ValueError, http.client.HTTPException)
_log = logging.getLogger(__name__)


class UpdateError(Exception):
    """Güncelleme adımının hatası; ``code`` arayüzdeki ``update.error_<code>`` metnini seçer."""

    def __init__(self, code: str, detail: object = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


class UpdateCancelled(Exception):
    """Kullanıcı indirmeyi iptal etti."""


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    """Doğrulanmış sürüm bilgisi. Adresler API yanıtından değil, sabit depo adından kurulur."""

    version: str
    sha256: str
    size: int

    @property
    def page_url(self) -> str:
        return f"https://github.com/{GITHUB_REPO}/releases/tag/v{self.version}"

    @property
    def download_url(self) -> str:
        return f"https://github.com/{GITHUB_REPO}/releases/download/v{self.version}/{SETUP_ASSET_NAME}"


def parse_version(text: str) -> tuple[int, int, int] | None:
    """``v1.2.3`` veya ``1.2.3`` biçimini sayılara çevirir; başka her biçimde ``None`` döner."""
    match = _TAG_RE.match((text or "").strip())
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def is_newer(candidate: str, current: str = APP_VERSION) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and old is not None and new > old


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not newurl.lower().startswith("https://"):
            raise UpdateError("download", "https olmayan yönlendirme")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, *, accept: str, timeout: float) -> Any:
    request = urllib.request.Request(
        url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}", "Accept": accept}
    )
    return urllib.request.build_opener(_HttpsOnlyRedirect).open(request, timeout=timeout)


def parse_release(data: Any) -> ReleaseInfo:
    """API yanıtını doğrular; eksik ya da beklenmeyen alan varsa ``UpdateError`` fırlatır."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        raise UpdateError("check", "yayımlanmış sürüm yok")
    version = parse_version(str(data.get("tag_name") or ""))
    if version is None:
        raise UpdateError("check", "sürüm etiketi okunamadı")
    assets = data.get("assets")
    for asset in assets if isinstance(assets, list) else ():
        if not isinstance(asset, dict) or asset.get("name") != SETUP_ASSET_NAME:
            continue
        digest = _DIGEST_RE.match(str(asset.get("digest") or "").lower())
        size = asset.get("size")
        if digest is None or not isinstance(size, int) or not 0 < size <= _MAX_SETUP_BYTES:
            break
        return ReleaseInfo(".".join(map(str, version)), digest[1], size)
    raise UpdateError("check", "kurulum dosyası veya özeti yok")


def fetch_latest_release(timeout: float = 12.0) -> ReleaseInfo:
    try:
        with _open(LATEST_API_URL, accept="application/vnd.github+json", timeout=timeout) as resp:
            raw = resp.read(_MAX_API_BYTES + 1)
        if len(raw) > _MAX_API_BYTES:
            raise UpdateError("check", "yanıt çok büyük")
        return parse_release(json.loads(raw))
    except UpdateError as exc:
        raise UpdateError("check", exc) from exc
    except _NETWORK_ERRORS as exc:
        raise UpdateError("check", exc) from exc


def _sha256_of(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def clean_leftovers() -> None:
    """Önceki güncellemeden kalan kurulum dosyalarını siler; kullanımda olanı atlar."""
    try:
        names = os.listdir(UPDATES_DIR)
    except OSError:
        return
    for name in names:
        if _LEFTOVER_RE.match(name):
            _remove(os.path.join(UPDATES_DIR, name))


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def download_release(
    release: ReleaseInfo,
    on_progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """Kurulum dosyasını indirir ve yalnızca boyutu ile SHA-256 özeti tutarsa yolunu döner."""
    target = os.path.join(UPDATES_DIR, f"ZenLive_Setup_{release.version}.exe")
    partial = f"{target}.part"
    try:
        os.makedirs(UPDATES_DIR, exist_ok=True)
        clean_leftovers()
        out = open(partial, "wb")
    except OSError as exc:
        raise UpdateError("disk", exc) from exc

    digest, done = hashlib.sha256(), 0
    try:
        with out:
            try:
                response = _open(release.download_url, accept="application/octet-stream", timeout=30.0)
            except _NETWORK_ERRORS as exc:
                raise UpdateError("download", exc) from exc
            with response:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateCancelled
                    try:
                        chunk = response.read(_CHUNK)
                    except _NETWORK_ERRORS as exc:
                        raise UpdateError("download", exc) from exc
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > release.size:
                        raise UpdateError("verify", "dosya beklenenden büyük")
                    digest.update(chunk)
                    try:
                        out.write(chunk)
                    except OSError as exc:
                        raise UpdateError("disk", exc) from exc
                    if on_progress is not None:
                        on_progress(done, release.size)
        if done < release.size:
            raise UpdateError("download", f"{done}/{release.size} bayt")
        if digest.hexdigest() != release.sha256:
            raise UpdateError("verify", "SHA-256 uyuşmuyor")
        try:
            os.replace(partial, target)
        except OSError as exc:
            raise UpdateError("disk", exc) from exc
        return target
    except OSError as exc:
        raise UpdateError("disk", exc) from exc
    finally:
        _remove(partial)


def is_managed_build() -> bool:
    """Herkese açık paketlenmiş sürümse True döner; kaynaktan çalışan kopya kendiliğinden denetim yapmaz."""
    return FROZEN and sys.platform == "win32" and is_public_release()


def find_install_scope() -> str | None:
    """Çalışan kopya kurulum sihirbazıyla kurulduysa aynı kipin Inno Setup anahtarını döner."""
    if not is_managed_build():
        return None
    import winreg

    here = os.path.normcase(os.path.abspath(APP_DIR))
    for hive, switch in (
        (winreg.HKEY_CURRENT_USER, "/CURRENTUSER"),
        (winreg.HKEY_LOCAL_MACHINE, "/ALLUSERS"),
    ):
        try:
            with winreg.OpenKey(hive, _UNINSTALL_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                location = str(winreg.QueryValueEx(key, "InstallLocation")[0])
        except OSError:
            continue
        if location and os.path.normcase(os.path.abspath(location)) == here:
            return switch
    return None


def _installer_environment() -> dict[str, str]:
    """Kurulumun ve yeniden açılan uygulamanın eski sürecin ortamını miras almasını önler.

    PyInstaller ve Tcl değişkenleri silinen dosyaları gösterebilir; .env sırları da alt sürece geçmemelidir.
    """
    app_root = os.path.normcase(os.path.abspath(APP_DIR))

    def _inside_app(part: str) -> bool:
        path = os.path.normcase(os.path.abspath(part))
        return path == app_root or path.startswith(app_root + os.sep)

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("_PYI_", "_MEI"))
        and key.upper() not in {"TCL_LIBRARY", "TK_LIBRARY", "ZENLIVE_PUBLIC_RELEASE"}
        and key not in ALLOWED_ENV_KEYS
    }
    env["PATH"] = os.pathsep.join(
        part
        for part in os.environ.get("PATH", "").split(os.pathsep)
        if part and not _inside_app(part)
    )
    return env


def launch_installer(path: str, release: ReleaseInfo, scope: str, *, turkish: bool = False) -> None:
    """Dosyayı yeniden doğrular ve sessiz kurulumu başlatır; kurulum uygulamanın kapanmasını bekler."""
    try:
        matches = _sha256_of(path) == release.sha256
    except OSError as exc:
        raise UpdateError("verify", exc) from exc
    if not matches:
        _remove(path)
        raise UpdateError("verify", "SHA-256 uyuşmuyor")
    args = [
        path,
        "/SP-",
        "/SILENT",
        "/NOCANCEL",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",
        scope,
        f"/LANG={'turkish' if turkish else 'english'}",
        f"/LOG={os.path.join(UPDATES_DIR, 'install.log')}",
        "/RELAUNCH=1",
    ]
    if FROZEN and sys.platform == "win32":
        # PyInstaller'ın DLL klasörü alt sürece geçerse kurulum eski dosyaları kilitleyebilir
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    try:
        subprocess.Popen(args, env=_installer_environment(), cwd=tempfile.gettempdir(), close_fds=True)
    except OSError as exc:
        raise UpdateError("launch", exc) from exc
    _log.info("Güncelleme kurulumu başlatıldı: %s", release.version)
