"""ZenLive asenkron görsel indirme, disk/RAM önbelleği ve Pillow avatar/VOD birleştiricileri."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import socket
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin, urlsplit

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageTk

from core.config import USER_AGENT
from core.proxy import _PinnedHTTPSConnection, _close_connection_quiet, _is_blocked_ip

try:
    from curl_cffi import requests as _curl_cffi
except Exception:
    _curl_cffi = None

try:
    import httpx as _httpx
except Exception:
    _httpx = None

__all__ = [
    "MediaCache",
    "get_media_cache",
    "prune_disk_cache",
    "DISK_CACHE_MAX_BYTES",
    "DISK_CACHE_MAX_AGE_DAYS",
]

_log = logging.getLogger(__name__)

_MAX_PIL_CACHE = 384
_MAX_CTK_CACHE = 768
_MAX_RENDERED_PIL_CACHE = 512
MAX_MEDIA_DOWNLOAD_BYTES: int = 8 * 1024 * 1024
MAX_IMAGE_PIXELS: int = 4_000_000
MAX_IMAGE_CACHE_DIM: int = 1024
MAX_PIL_CACHE_BYTES: int = 64 * 1024 * 1024
MAX_RENDERED_PIL_CACHE_BYTES: int = 36 * 1024 * 1024
DISK_CACHE_MAX_BYTES: int = 150 * 1024 * 1024
DISK_CACHE_MAX_AGE_DAYS: float = 14.0
FAILED_URL_TTL_SEC: float = 180.0
_MAX_MEDIA_REDIRECTS: int = 5


def _is_safe_https_url(url: str) -> bool:
    """Yalnızca uzak https:// medya adreslerini kabul eder; yerel/UNC yolları reddeder."""
    raw = (url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False
    if raw.startswith("\\\\") or raw.startswith("//") or "\\" in raw:
        return False
    parts = urlsplit(raw)
    return parts.scheme.lower() == "https" and bool((parts.hostname or "").strip())


def _resolve_safe_remote_media(url: str) -> tuple[str, int, tuple[str, ...]] | None:
    """Tek bir DNS çözümlemesi yaparak yalnızca herkese açık IP'li https:// hedeflerini döner."""
    raw = (url or "").strip()
    if not _is_safe_https_url(raw):
        return None
    parts = urlsplit(raw)
    hostname = (parts.hostname or "").strip()
    try:
        port = parts.port or 443
    except ValueError:
        return None

    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    if not addr_info:
        return None

    resolved_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if _is_blocked_ip(ip_str):
            return None
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)
    if not resolved_ips:
        return None
    return hostname, port, tuple(resolved_ips)


def _validate_remote_media_url(url: str) -> bool:
    """Yalnızca herkese açık IP'ye çözümlenen https:// medya URL'lerine izin verir."""
    return _resolve_safe_remote_media(url) is not None


def _pil_byte_size(img: Image.Image) -> int:
    return max(1, int(img.width) * int(img.height) * max(1, len(img.getbands())))


def _decode_pil_safely(
    source: Any,
    *,
    exif_transpose: bool = False,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_dim: int = MAX_IMAGE_CACHE_DIM,
) -> Image.Image | None:
    """Piksel bombasından korunarak görseli açar, gerekiyorsa önbellek boyutuna küçültür."""
    with Image.open(source) as im:
        w, h = im.size
        if w <= 0 or h <= 0 or (w * h) > max_pixels:
            _log.warning("Görsel piksel sınırını aşıyor (%dx%d > %d)", w, h, max_pixels)
            return None
        if getattr(im, "is_animated", False):
            try:
                im.seek(0)
            except Exception as exc:
                _log.debug("Animasyonlu görsel ilk kareye sarılamadı: %s", exc)
        work = ImageOps.exif_transpose(im) if exif_transpose else im
        out = work.convert("RGBA")
        if max_dim > 0 and max(out.size) > max_dim:
            out.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        return out


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    raw = (color or "#FFFFFF").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6:
        return (255, 255, 255, alpha)
    return (
        int(raw[0:2], 16),
        int(raw[2:4], 16),
        int(raw[4:6], 16),
        max(0, min(255, alpha)),
    )


@lru_cache(maxsize=32)
def _load_font(px: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    names = (
        ["segoeuib.ttf", "arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
        if bold
        else ["segoeui.ttf", "arial.ttf", "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
    )
    for path in names:
        try:
            return ImageFont.truetype(path, px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


def _cover_crop(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Resize and center-crop an image to exact target dimensions without distortion."""
    src_w, src_h = img.size
    if src_w <= 0 or src_h <= 0:
        return Image.new("RGBA", (target_w, target_h), (18, 18, 22, 255))
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = max(0, (new_w - target_w) // 2)
    top = max(0, (new_h - target_h) // 2)
    return resized.crop((left, top, left + target_w, top + target_h))


def prune_disk_cache(
    cache_dir: str,
    *,
    max_bytes: int = DISK_CACHE_MAX_BYTES,
    max_age_days: float = DISK_CACHE_MAX_AGE_DAYS,
    now: float | None = None,
) -> dict[str, int]:
    """Disk önbelleğindeki 14 günü aşan veya toplam 150 MB sınırını geçen eski dosyaları LRU ile temizler."""
    summary = {
        "scanned": 0,
        "removed_expired": 0,
        "removed_oversize": 0,
        "remaining_files": 0,
        "remaining_bytes": 0,
    }
    if not cache_dir or not os.path.isdir(cache_dir):
        return summary

    ref_now = float(time.time() if now is None else now)
    max_age_sec = max(0.0, float(max_age_days)) * 86400.0
    byte_limit = max(0, int(max_bytes))

    kept: list[tuple[float, int, str]] = []
    try:
        with os.scandir(cache_dir) as it:
            for entry in it:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    _log.debug("Önbellek dosyası okunamadı (%s): %s", entry.path, exc)
                    continue

                summary["scanned"] += 1
                size = int(st.st_size)
                last_used = max(float(st.st_mtime), float(st.st_atime))
                if max_age_sec > 0.0 and (ref_now - last_used) > max_age_sec:
                    try:
                        os.remove(entry.path)
                        summary["removed_expired"] += 1
                    except OSError as exc:
                        _log.debug("Süresi dolan önbellek dosyası silinemedi (%s): %s", entry.path, exc)
                    continue
                kept.append((last_used, size, entry.path))
    except OSError as exc:
        _log.debug("Disk önbellek dizini taranamadı (%s): %s", cache_dir, exc)
        return summary

    total_bytes = sum(item[1] for item in kept)
    if total_bytes > byte_limit:
        # En eski erişilen/güncellenenden en yeniye sırala (LRU)
        kept.sort(key=lambda item: item[0])
        surviving: list[tuple[float, int, str]] = []
        for last_used, size, path in kept:
            if total_bytes > byte_limit:
                try:
                    os.remove(path)
                    total_bytes -= size
                    summary["removed_oversize"] += 1
                    continue
                except OSError as exc:
                    _log.debug("Boyut sınırından dolayı dosya silinemedi (%s): %s", path, exc)
            surviving.append((last_used, size, path))
        kept = surviving

    summary["remaining_files"] = len(kept)
    summary["remaining_bytes"] = max(0, total_bytes)
    total_removed = summary["removed_expired"] + summary["removed_oversize"]
    if total_removed > 0:
        _log.info(
            "Disk görsel önbelleği temizlendi: %d eski, %d boyut limiti (%d dosya / %.1f MiB kaldı)",
            summary["removed_expired"],
            summary["removed_oversize"],
            summary["remaining_files"],
            summary["remaining_bytes"] / (1024 * 1024),
        )
    return summary


class MediaCache:
    """Thread-safe RAM + disk image cache and HiDPI CTkImage compositor."""

    def __init__(
        self,
        disk_dir: str | None = None,
        *,
        auto_prune: bool = True,
        max_pil_cache_bytes: int = MAX_PIL_CACHE_BYTES,
        max_rendered_pil_cache_bytes: int = MAX_RENDERED_PIL_CACHE_BYTES,
        max_download_bytes: int = MAX_MEDIA_DOWNLOAD_BYTES,
        failed_url_ttl_sec: float = FAILED_URL_TTL_SEC,
    ) -> None:
        self._lock = threading.RLock()
        self._prune_lock = threading.Lock()
        self._auto_prune = bool(auto_prune)
        self._max_pil_cache_bytes = max(1, int(max_pil_cache_bytes))
        self._max_rendered_pil_cache_bytes = max(1, int(max_rendered_pil_cache_bytes))
        self._max_download_bytes = max(1, int(max_download_bytes))
        self._failed_url_ttl_sec = max(0.0, float(failed_url_ttl_sec))
        self._pil_cache: OrderedDict[str, Image.Image] = OrderedDict()
        self._pil_cache_sizes: dict[str, int] = {}
        self._pil_cache_bytes: int = 0
        self._rendered_pil_cache: OrderedDict[tuple[Any, ...], Image.Image] = OrderedDict()
        self._rendered_pil_sizes: dict[tuple[Any, ...], int] = {}
        self._rendered_pil_cache_bytes: int = 0
        self._ctk_cache: OrderedDict[tuple[Any, ...], ctk.CTkImage] = OrderedDict()
        self._emote_photo_cache: OrderedDict[tuple[str, int], ImageTk.PhotoImage] = OrderedDict()
        self._failed_urls: OrderedDict[str, float] = OrderedDict()
        self._source_to_tag: OrderedDict[str, str] = OrderedDict()
        self._inflight: dict[str, list[Callable[[Image.Image | None], None]]] = {}
        self._httpx_client: Any = None
        self._closed: bool = False
        self._disk_dir = disk_dir or os.path.join(tempfile.gettempdir(), "ZenLive", "img_cache")
        try:
            os.makedirs(self._disk_dir, exist_ok=True)
        except OSError as exc:
            _log.debug("Disk önbellek dizini oluşturulamadı (%s): %s", self._disk_dir, exc)
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ZenImg")
        if self._auto_prune:
            self._schedule_disk_prune_async()

    def _get_httpx_client(self) -> Any:
        if _httpx is None:
            return None
        with self._lock:
            if self._httpx_client is not None:
                return self._httpx_client
            limits = _httpx.Limits(max_connections=32, max_keepalive_connections=16)
            timeout = _httpx.Timeout(10.0, connect=6.0)
            try:
                self._httpx_client = _httpx.Client(
                    http2=True,
                    timeout=timeout,
                    limits=limits,
                    follow_redirects=False,
                )
            except Exception:
                self._httpx_client = _httpx.Client(
                    http2=False,
                    timeout=timeout,
                    limits=limits,
                    follow_redirects=False,
                )
            return self._httpx_client

    def _disk_path(self, url: str) -> str:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return os.path.join(self._disk_dir, f"{digest}.png")

    def load_local_pil(self, path: str) -> tuple[Image.Image | None, str]:
        clean = (path or "").strip()
        if not clean or clean.startswith("\\\\") or clean.startswith("//"):
            return None, ""
        if not os.path.isfile(clean):
            return None, ""
        try:
            abs_p = os.path.abspath(clean)
            mtime = os.path.getmtime(abs_p)
            cache_key = f"file:{abs_p}:{mtime}"
            with self._lock:
                hit = self._pil_cache.get(cache_key)
                if hit is not None:
                    self._pil_cache.move_to_end(cache_key)
                    return hit, cache_key
            loaded = _decode_pil_safely(abs_p, exif_transpose=True)
            if loaded is None:
                return None, ""
            with self._lock:
                self._store_pil_locked(cache_key, loaded)
            return loaded, cache_key
        except Exception:
            return None, ""

    def get_cached_pil(self, url: str, check_disk: bool = True) -> Image.Image | None:
        clean = (url or "").strip()
        if not clean:
            return None
        with self._lock:
            hit = self._pil_cache.get(clean)
            if hit is not None:
                self._pil_cache.move_to_end(clean)
                return hit

        if not check_disk:
            return None

        disk_p = self._disk_path(clean)
        if os.path.isfile(disk_p):
            try:
                loaded = _decode_pil_safely(disk_p)
                if loaded is None:
                    return None
                try:
                    os.utime(disk_p, None)
                except OSError as exc:
                    _log.debug("Disk önbellek zaman damgası güncellenemedi (%s): %s", disk_p, exc)
                with self._lock:
                    self._store_pil_locked(clean, loaded)
                return loaded
            except Exception as exc:
                _log.debug("Disk önbellek görseli okunamadı (%s): %s", disk_p, exc)
        return None

    def prune_disk_cache(
        self,
        *,
        max_bytes: int = DISK_CACHE_MAX_BYTES,
        max_age_days: float = DISK_CACHE_MAX_AGE_DAYS,
        now: float | None = None,
    ) -> dict[str, int]:
        """Disk görsel önbelleğini boyut ve yaş sınırlarına göre LRU ile temizler."""
        with self._prune_lock:
            return prune_disk_cache(
                self._disk_dir,
                max_bytes=max_bytes,
                max_age_days=max_age_days,
                now=now,
            )

    def _schedule_disk_prune_async(self) -> None:
        try:
            threading.Thread(
                target=self.prune_disk_cache,
                daemon=True,
                name="ZenImgCachePrune",
            ).start()
        except Exception as exc:
            _log.debug("Disk önbellek temizleme iş parçacığı başlatılamadı: %s", exc)

    def _store_pil_locked(self, url: str, img: Image.Image) -> None:
        sz = _pil_byte_size(img)
        if url in self._pil_cache:
            self._pil_cache_bytes = max(0, self._pil_cache_bytes - self._pil_cache_sizes.pop(url, 0))
        self._pil_cache[url] = img
        self._pil_cache_sizes[url] = sz
        self._pil_cache_bytes += sz
        self._pil_cache.move_to_end(url)
        while len(self._pil_cache) > _MAX_PIL_CACHE or (
            self._pil_cache_bytes > self._max_pil_cache_bytes and len(self._pil_cache) > 1
        ):
            evicted_key, _ = self._pil_cache.popitem(last=False)
            self._pil_cache_bytes = max(
                0,
                self._pil_cache_bytes - self._pil_cache_sizes.pop(evicted_key, 0),
            )

    def _get_or_build_ctk(
        self,
        key: tuple[Any, ...],
        builder: Callable[[], Image.Image],
        display_size: tuple[int, int],
    ) -> ctk.CTkImage:
        with self._lock:
            cached = self._ctk_cache.get(key)
            if cached is not None:
                self._ctk_cache.move_to_end(key)
                return cached

        pil_out = builder()
        ctk_img = ctk.CTkImage(light_image=pil_out, dark_image=pil_out, size=display_size)
        with self._lock:
            self._ctk_cache[key] = ctk_img
            self._ctk_cache.move_to_end(key)
            while len(self._ctk_cache) > _MAX_CTK_CACHE:
                self._ctk_cache.popitem(last=False)
        return ctk_img

    def _is_failed_url_locked(self, url: str) -> bool:
        ts = self._failed_urls.get(url)
        if ts is None:
            return False
        if (time.monotonic() - ts) < self._failed_url_ttl_sec:
            return True
        self._failed_urls.pop(url, None)
        return False

    def _mark_failed_url_locked(self, url: str) -> None:
        self._failed_urls[url] = time.monotonic()
        self._failed_urls.move_to_end(url)
        while len(self._failed_urls) > 512:
            self._failed_urls.popitem(last=False)

    def _download_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes | None:
        resolved = _resolve_safe_remote_media(url)
        if resolved is None:
            return None

        byte_limit = max(1, int(max_bytes if max_bytes is not None else self._max_download_bytes))
        low = url.lower()
        is_kick = "kick" in low
        if "7tv.app" in low or "betterttv.net" in low or "frankerfacez.com" in low:
            headers = {"Accept": "image/webp,image/png,image/*,*/*;q=0.8"}
        elif "jsdelivr" in low or "twemoji" in low:
            headers = {"Accept": "image/*,*/*;q=0.8"}
        elif is_kick:
            headers = {"Referer": "https://kick.com/", "Accept": "image/*,*/*;q=0.8"}
        else:
            headers = {"Referer": "https://www.twitch.tv/", "Accept": "image/*,*/*;q=0.8"}

        def _check_content_length(hdrs: Mapping[str, Any]) -> bool:
            raw_cl = hdrs.get("Content-Length") or hdrs.get("content-length")
            if raw_cl is not None:
                try:
                    if int(raw_cl) > byte_limit:
                        return False
                except ValueError:
                    pass
            return True

        def _download_pinned(start_url: str, start_resolved: tuple[str, int, tuple[str, ...]]) -> bytes | None:
            cur_url = start_url
            cur_res = start_resolved
            for _ in range(_MAX_MEDIA_REDIRECTS + 1):
                hostname, port, ips = cur_res
                parts = urlsplit(cur_url)
                target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                req_hdrs = {"User-Agent": USER_AGENT, **headers}
                redirect_url: str | None = None

                for ip_str in ips:
                    conn = _PinnedHTTPSConnection(hostname, port, ip_str, timeout=10.0)
                    try:
                        conn.request("GET", target, headers=req_hdrs)
                        resp = conn.getresponse()
                        if resp.status == 200:
                            if not _check_content_length(resp.headers):
                                return None
                            chunks: list[bytes] = []
                            total = 0
                            read_fn = getattr(resp, "read1", resp.read)
                            while True:
                                chunk = read_fn(65536)
                                if not chunk:
                                    break
                                total += len(chunk)
                                if total > byte_limit:
                                    return None
                                chunks.append(chunk)
                            data = b"".join(chunks)
                            return data if data else None
                        if resp.status in (301, 302, 303, 307, 308):
                            loc = resp.getheader("Location")
                            if not loc:
                                return None
                            redirect_url = urljoin(cur_url, str(loc))
                            break
                        return None
                    except Exception as exc:
                        _log.debug("Sabitlenmiş medya indirme hatası (%s -> %s): %s", cur_url, ip_str, exc)
                    finally:
                        _close_connection_quiet(conn)

                if redirect_url is None:
                    return None
                next_res = _resolve_safe_remote_media(redirect_url)
                if next_res is None:
                    return None
                cur_url = redirect_url
                cur_res = next_res
            return None

        if is_kick and _curl_cffi is not None:
            try:
                cur = url
                for _ in range(_MAX_MEDIA_REDIRECTS + 1):
                    res = _resolve_safe_remote_media(cur)
                    if res is None:
                        break
                    host, port, ips = res
                    resp = _curl_cffi.get(
                        cur,
                        impersonate="chrome",
                        headers=headers,
                        timeout=10.0,
                        allow_redirects=False,
                        stream=True,
                        curl_options={10187: [f"{host}:{port}:{ips[0]}"]},
                    ) if hasattr(_curl_cffi, "CurlOpt") else _curl_cffi.get(
                        cur,
                        impersonate="chrome",
                        headers=headers,
                        timeout=10.0,
                        allow_redirects=False,
                        stream=True,
                    )
                    try:
                        if resp.status_code == 200:
                            if not _check_content_length(resp.headers):
                                return None
                            chunks: list[bytes] = []
                            total = 0
                            for chunk in resp.iter_content(chunk_size=65536):
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > byte_limit:
                                    return None
                                chunks.append(chunk)
                            data = b"".join(chunks)
                            if data:
                                return data
                            break
                        if resp.status_code in (301, 302, 303, 307, 308):
                            loc = resp.headers.get("Location") or resp.headers.get("location")
                            if not loc:
                                break
                            cur = urljoin(cur, str(loc))
                            continue
                        break
                    finally:
                        try:
                            resp.close()
                        except Exception:
                            pass
            except Exception as exc:
                _log.debug("Kick medya indirme hatası (curl_cffi, %s): %s", url, exc)

        return _download_pinned(url, resolved)

    def fetch_pil_async(
        self,
        url: str,
        on_done: Callable[[Image.Image | None], None],
    ) -> None:
        clean = (url or "").strip()
        if not _is_safe_https_url(clean):
            on_done(None)
            return

        with self._lock:
            if self._closed or self._is_failed_url_locked(clean):
                on_done(None)
                return

        cached = self.get_cached_pil(clean, check_disk=False)
        if cached is not None:
            on_done(cached)
            return

        with self._lock:
            waiters = self._inflight.get(clean)
            if waiters is not None:
                waiters.append(on_done)
                return
            self._inflight[clean] = [on_done]

        def _worker() -> None:
            result: Image.Image | None = self.get_cached_pil(clean, check_disk=True)
            if result is None:
                try:
                    raw = self._download_bytes(clean)
                    if raw:
                        result = _decode_pil_safely(io.BytesIO(raw))
                        if result is not None:
                            with self._lock:
                                self._store_pil_locked(clean, result)
                            try:
                                result.save(self._disk_path(clean), format="PNG")
                            except Exception as exc:
                                _log.debug("Disk önbelleğe görsel kaydedilemedi: %s", exc)
                except Exception as exc:
                    _log.debug("Görsel indirilemedi/çözümlenemedi (%s): %s", clean, exc)
                    result = None

            with self._lock:
                if result is None:
                    self._mark_failed_url_locked(clean)
                cbs = self._inflight.pop(clean, [])
            for cb in cbs:
                try:
                    cb(result)
                except Exception as exc:
                    _log.debug("Görsel indirme callback hatası: %s", exc)

        try:
            self._pool.submit(_worker)
        except RuntimeError:
            with self._lock:
                cbs = self._inflight.pop(clean, [])
            for cb in cbs:
                try:
                    cb(None)
                except Exception as exc:
                    _log.debug("Görsel iptal callback hatası: %s", exc)

    # ------------------------------------------------------------------
    # Emote / Emoji PhotoImage Cache (tk.Text inline rendering)
    # ------------------------------------------------------------------

    def render_emote_photo(
        self,
        pil_img: Image.Image,
        height_px: int,
        cache_tag: str = "",
    ) -> ImageTk.PhotoImage:
        h = max(14, int(height_px))
        tag = cache_tag or f"id:{id(pil_img)}"
        key = (tag, h)
        with self._lock:
            hit = self._emote_photo_cache.get(key)
            if hit is not None:
                self._emote_photo_cache.move_to_end(key)
                return hit

        src_w, src_h = pil_img.size
        target_w = min(h * 3, max(12, int(round(src_w * (h / max(1, src_h))))))
        resized = pil_img.resize((target_w, h), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(resized)
        with self._lock:
            self._emote_photo_cache[key] = photo
            self._emote_photo_cache.move_to_end(key)
            while len(self._emote_photo_cache) > _MAX_CTK_CACHE:
                self._emote_photo_cache.popitem(last=False)
        return photo

    def get_emote_photo_sync(
        self,
        url: str,
        height_px: int,
    ) -> tuple[ImageTk.PhotoImage | None, bool]:
        clean = (url or "").strip()
        if not clean:
            return None, True
        with self._lock:
            if self._is_failed_url_locked(clean):
                return None, True
        pil_hit = self.get_cached_pil(clean, check_disk=False)
        if pil_hit is not None:
            return self.render_emote_photo(pil_hit, height_px, clean), True
        return None, False

    # ------------------------------------------------------------------
    # Avatar Compositor
    # ------------------------------------------------------------------

    @staticmethod
    def _avatar_cache_key(
        cache_tag: str,
        size: int,
        initials: str,
        ring_color: str | None,
        grayscale: bool,
        dim: float,
        bg_color: str,
        fg_color: str,
    ) -> tuple[Any, ...]:
        s = max(12, int(size))
        r_norm = ring_color.strip().upper() if ring_color else ""
        tag = cache_tag or f"init:{initials}:{bg_color}:{fg_color}"
        return (
            "circ_av",
            tag,
            s,
            r_norm,
            bool(grayscale),
            round(float(dim), 2),
        )

    def _store_rendered_pil_locked(self, key: tuple[Any, ...], img: Image.Image) -> None:
        sz = _pil_byte_size(img)
        if key in self._rendered_pil_cache:
            self._rendered_pil_cache_bytes = max(
                0,
                self._rendered_pil_cache_bytes - self._rendered_pil_sizes.pop(key, 0),
            )
        self._rendered_pil_cache[key] = img
        self._rendered_pil_sizes[key] = sz
        self._rendered_pil_cache_bytes += sz
        self._rendered_pil_cache.move_to_end(key)
        while len(self._rendered_pil_cache) > _MAX_RENDERED_PIL_CACHE or (
            self._rendered_pil_cache_bytes > self._max_rendered_pil_cache_bytes
            and len(self._rendered_pil_cache) > 1
        ):
            evicted_key, _ = self._rendered_pil_cache.popitem(last=False)
            self._rendered_pil_cache_bytes = max(
                0,
                self._rendered_pil_cache_bytes - self._rendered_pil_sizes.pop(evicted_key, 0),
            )

    def _remember_source_tag_locked(self, source: str, tag: str) -> None:
        self._source_to_tag[source] = tag
        self._source_to_tag.move_to_end(source)
        while len(self._source_to_tag) > _MAX_RENDERED_PIL_CACHE:
            self._source_to_tag.popitem(last=False)

    def wrap_pil_ctk(
        self,
        cache_key: tuple[Any, ...],
        pil_img: Image.Image,
        display_size: tuple[int, int],
    ) -> ctk.CTkImage:
        """Önceden oluşturulmuş PIL görselini ana iş parçacığında hızlıca CTkImage'e sarar."""
        with self._lock:
            cached = self._ctk_cache.get(cache_key)
            if cached is not None:
                self._ctk_cache.move_to_end(cache_key)
                return cached
        ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=display_size)
        with self._lock:
            self._ctk_cache[cache_key] = ctk_img
            self._ctk_cache.move_to_end(cache_key)
            while len(self._ctk_cache) > _MAX_CTK_CACHE:
                self._ctk_cache.popitem(last=False)
        return ctk_img

    def render_circular_avatar_pil(
        self,
        pil_img: Image.Image | None,
        size: int,
        *,
        initials: str = "?",
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
        cache_tag: str = "",
    ) -> Image.Image:
        """Tamamen PIL kullanan iş parçacığı güvenli dairesel avatar birleştirici (LRU 512)."""
        s = max(12, int(size))
        r_norm = ring_color.strip().upper() if ring_color else ""
        resolved_tag = cache_tag or ("pil" if pil_img is not None else "")
        key = self._avatar_cache_key(
            resolved_tag, s, initials, ring_color, grayscale, dim, bg_color, fg_color
        )

        # Kaynaksız dinamik PIL nesnesi verildiyse önbellek çakışmasını önle
        use_cache = bool(cache_tag) or pil_img is None
        if use_cache:
            with self._lock:
                cached = self._rendered_pil_cache.get(key)
                if cached is not None:
                    self._rendered_pil_cache.move_to_end(key)
                    return cached

        hi = max(s * 2, 48)
        ss = hi * 2
        canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)

        if r_norm:
            ring_w = max(4, int(round(ss * 0.065)))
            gap_w = max(3, int(round(ss * 0.045)))
            inset = ring_w + gap_w
            draw.ellipse(
                (ring_w * 0.5, ring_w * 0.5, ss - ring_w * 0.5, ss - ring_w * 0.5),
                outline=_hex_to_rgba(r_norm),
                width=ring_w,
            )
        else:
            inset = max(2, int(round(ss * 0.02)))

        inner_d = max(8, ss - inset * 2)
        if pil_img is not None:
            avatar_sq = _cover_crop(pil_img, inner_d, inner_d)
            if grayscale:
                g = ImageOps.grayscale(avatar_sq).convert("RGB")
                if dim < 1.0:
                    g = ImageEnhance.Brightness(g).enhance(max(0.2, float(dim)))
                avatar_sq = g.convert("RGBA")
        else:
            avatar_sq = Image.new("RGBA", (inner_d, inner_d), _hex_to_rgba(bg_color))
            adraw = ImageDraw.Draw(avatar_sq)
            lbl = (initials or "?")[:2].upper()
            fnt = _load_font(max(10, int(inner_d * (0.42 if len(lbl) == 1 else 0.36))), bold=True)
            bbox = adraw.textbbox((0, 0), lbl, font=fnt)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            adraw.text(
                ((inner_d - tw) / 2.0 - bbox[0], (inner_d - th) / 2.0 - bbox[1]),
                lbl,
                font=fnt,
                fill=_hex_to_rgba(fg_color),
            )

        mask = Image.new("L", (inner_d, inner_d), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, inner_d - 1, inner_d - 1), fill=255)
        avatar_sq.putalpha(mask)
        canvas.alpha_composite(avatar_sq, (inset, inset))
        result = canvas.resize((hi, hi), Image.Resampling.LANCZOS)

        if use_cache:
            with self._lock:
                self._store_rendered_pil_locked(key, result)
        return result

    def render_circular_avatar(
        self,
        pil_img: Image.Image | None,
        size: int,
        *,
        initials: str = "?",
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
        cache_tag: str = "",
    ) -> ctk.CTkImage:
        s = max(12, int(size))
        resolved_tag = cache_tag or ("pil" if pil_img is not None else "")
        key = self._avatar_cache_key(
            resolved_tag, s, initials, ring_color, grayscale, dim, bg_color, fg_color
        )
        with self._lock:
            cached = self._ctk_cache.get(key)
            if cached is not None:
                self._ctk_cache.move_to_end(key)
                return cached

        pil_out = self.render_circular_avatar_pil(
            pil_img,
            s,
            initials=initials,
            ring_color=ring_color,
            grayscale=grayscale,
            dim=dim,
            bg_color=bg_color,
            fg_color=fg_color,
            cache_tag=cache_tag,
        )
        return self.wrap_pil_ctk(key, pil_out, (s, s))

    def get_cached_avatar_ctk(
        self,
        url: str | None,
        initials: str,
        size: int,
        *,
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
    ) -> ctk.CTkImage | None:
        """Yalnızca RAM üzerinde O(1) arama yapar; disk I/O veya Pillow boyutlandırması yapmaz."""
        s = max(12, int(size))
        clean = (url or "").strip()
        with self._lock:
            if clean:
                tag = self._source_to_tag.get(clean, clean)
                key = self._avatar_cache_key(
                    tag, s, initials, ring_color, grayscale, dim, bg_color, fg_color
                )
                ctk_hit = self._ctk_cache.get(key)
                if ctk_hit is not None:
                    self._ctk_cache.move_to_end(key)
                    return ctk_hit
                pil_hit = self._rendered_pil_cache.get(key)
                if pil_hit is not None:
                    self._rendered_pil_cache.move_to_end(key)
                    # Wrap outside lock below
                elif not self._is_failed_url_locked(clean):
                    return None
                else:
                    ph_key = self._avatar_cache_key(
                        "", s, initials, ring_color, grayscale, dim, bg_color, fg_color
                    )
                    ctk_ph = self._ctk_cache.get(ph_key)
                    if ctk_ph is not None:
                        self._ctk_cache.move_to_end(ph_key)
                        return ctk_ph
                    pil_hit = self._rendered_pil_cache.get(ph_key)
                    if pil_hit is None:
                        return None
                    self._rendered_pil_cache.move_to_end(ph_key)
                    key = ph_key
            else:
                key = self._avatar_cache_key(
                    "", s, initials, ring_color, grayscale, dim, bg_color, fg_color
                )
                ctk_hit = self._ctk_cache.get(key)
                if ctk_hit is not None:
                    self._ctk_cache.move_to_end(key)
                    return ctk_hit
                pil_hit = self._rendered_pil_cache.get(key)
                if pil_hit is None:
                    return None
                self._rendered_pil_cache.move_to_end(key)

        return self.wrap_pil_ctk(key, pil_hit, (s, s))

    def fetch_avatar_async(
        self,
        url: str | None,
        initials: str,
        size: int,
        *,
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
        on_done: Callable[[Image.Image, tuple[Any, ...]], None],
    ) -> None:
        """Disk/ağ indirmesini ve PIL avatar birleştirmesini tamamen worker havuzunda yürütür."""
        s = max(12, int(size))
        clean = (url or "").strip()

        def _render_and_deliver(raw_pil: Image.Image | None, tag: str) -> None:
            resolved_tag = tag if raw_pil is not None else ""
            rendered = self.render_circular_avatar_pil(
                raw_pil,
                s,
                initials=initials,
                ring_color=ring_color,
                grayscale=grayscale,
                dim=dim,
                bg_color=bg_color,
                fg_color=fg_color,
                cache_tag=resolved_tag,
            )
            key = self._avatar_cache_key(
                resolved_tag, s, initials, ring_color, grayscale, dim, bg_color, fg_color
            )
            try:
                on_done(rendered, key)
            except Exception as exc:
                _log.debug("Avatar teslim callback hatası: %s", exc)

        def _submit(fn: Callable[[], None]) -> bool:
            if self._closed:
                return False
            try:
                self._pool.submit(fn)
                return True
            except RuntimeError:
                return False

        def _notify_closed() -> None:
            try:
                on_done(None, ())  # type: ignore[arg-type]
            except Exception as exc:
                _log.debug("Kapalı MediaCache callback hatası: %s", exc)

        if not _is_safe_https_url(clean):
            if not _submit(lambda: _render_and_deliver(None, "")):
                _notify_closed()
            return

        with self._lock:
            if self._closed:
                _notify_closed()
                return
            if self._is_failed_url_locked(clean):
                if not _submit(lambda: _render_and_deliver(None, "")):
                    _notify_closed()
                return
            ram_hit = self._pil_cache.get(clean)
            if ram_hit is not None:
                self._pil_cache.move_to_end(clean)
                if not _submit(lambda img=ram_hit: _render_and_deliver(img, clean)):
                    _notify_closed()
                return
            waiters = self._inflight.get(clean)
            if waiters is not None:
                waiters.append(lambda img: _render_and_deliver(img, clean if img is not None else ""))
                return
            self._inflight[clean] = [
                lambda img: _render_and_deliver(img, clean if img is not None else "")
            ]

        def _remote_worker() -> None:
            result: Image.Image | None = self.get_cached_pil(clean, check_disk=True)
            if result is None:
                try:
                    raw = self._download_bytes(clean)
                    if raw:
                        result = _decode_pil_safely(io.BytesIO(raw))
                        if result is not None:
                            with self._lock:
                                self._store_pil_locked(clean, result)
                            try:
                                result.save(self._disk_path(clean), format="PNG")
                            except Exception as exc:
                                _log.debug("Avatar disk önbelleğine kaydedilemedi: %s", exc)
                except Exception as exc:
                    _log.debug("Avatar indirilemedi/çözümlenemedi (%s): %s", clean, exc)
                    result = None

            with self._lock:
                if result is None:
                    self._mark_failed_url_locked(clean)
                cbs = self._inflight.pop(clean, [])
            for cb in cbs:
                try:
                    cb(result)
                except Exception as exc:
                    _log.debug("Avatar callback hatası: %s", exc)

        if not _submit(_remote_worker):
            with self._lock:
                self._inflight.pop(clean, None)
            _notify_closed()

    def fetch_local_avatar_async(
        self,
        path: str | None,
        initials: str,
        size: int,
        *,
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
        on_done: Callable[[Image.Image, tuple[Any, ...]], None],
    ) -> None:
        """Yalnızca yerel disk avatar dosyası için ayrı yükleme yolu (UNC/ağ yollarını reddeder)."""
        s = max(12, int(size))
        clean = (path or "").strip()

        def _deliver(raw_pil: Image.Image | None, tag: str) -> None:
            resolved_tag = tag if raw_pil is not None else ""
            rendered = self.render_circular_avatar_pil(
                raw_pil,
                s,
                initials=initials,
                ring_color=ring_color,
                grayscale=grayscale,
                dim=dim,
                bg_color=bg_color,
                fg_color=fg_color,
                cache_tag=resolved_tag,
            )
            key = self._avatar_cache_key(
                resolved_tag, s, initials, ring_color, grayscale, dim, bg_color, fg_color
            )
            try:
                on_done(rendered, key)
            except Exception as exc:
                _log.debug("Yerel avatar teslim callback hatası: %s", exc)

        def _local_worker() -> None:
            loaded, local_key = self.load_local_pil(clean)
            if loaded is not None and local_key:
                with self._lock:
                    self._remember_source_tag_locked(clean, local_key)
            _deliver(loaded, local_key if loaded is not None else "")

        if self._closed:
            try:
                on_done(None, ())  # type: ignore[arg-type]
            except Exception:
                pass
            return
        try:
            self._pool.submit(_local_worker)
        except RuntimeError:
            try:
                on_done(None, ())  # type: ignore[arg-type]
            except Exception:
                pass

    def get_local_avatar_sync_or_placeholder(
        self,
        path: str | None,
        initials: str,
        size: int,
        *,
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
    ) -> tuple[ctk.CTkImage, bool]:
        """Yalnızca yerel disk avatar dosyası için senkron yükleme (UNC/ağ yollarını reddeder)."""
        clean = (path or "").strip()
        if clean:
            pil_hit, cache_key = self.load_local_pil(clean)
            if pil_hit is not None:
                img = self.render_circular_avatar(
                    pil_hit,
                    size,
                    initials=initials,
                    ring_color=ring_color,
                    grayscale=grayscale,
                    dim=dim,
                    bg_color=bg_color,
                    fg_color=fg_color,
                    cache_tag=cache_key,
                )
                return img, True
        placeholder = self.render_circular_avatar(
            None,
            size,
            initials=initials,
            ring_color=ring_color,
            grayscale=False,
            dim=1.0,
            bg_color=bg_color,
            fg_color=fg_color,
            cache_tag="",
        )
        return placeholder, not bool(clean)

    def get_avatar_sync_or_placeholder(
        self,
        url: str | None,
        initials: str,
        size: int,
        *,
        ring_color: str | None = None,
        grayscale: bool = False,
        dim: float = 1.0,
        bg_color: str = "#1A1A1E",
        fg_color: str = "#FFFFFF",
    ) -> tuple[ctk.CTkImage, bool]:
        clean = (url or "").strip()
        valid_remote = _is_safe_https_url(clean)
        if valid_remote:
            pil_hit = self.get_cached_pil(clean, check_disk=False)
            if pil_hit is not None:
                img = self.render_circular_avatar(
                    pil_hit,
                    size,
                    initials=initials,
                    ring_color=ring_color,
                    grayscale=grayscale,
                    dim=dim,
                    bg_color=bg_color,
                    fg_color=fg_color,
                    cache_tag=clean,
                )
                return img, True

        placeholder = self.render_circular_avatar(
            None,
            size,
            initials=initials,
            ring_color=ring_color,
            grayscale=False,
            dim=1.0,
            bg_color=bg_color,
            fg_color=fg_color,
            cache_tag="",
        )
        return placeholder, not valid_remote

    # ------------------------------------------------------------------
    # VOD Thumbnail & Box Art Compositors
    # ------------------------------------------------------------------

    def render_vod_thumbnail(
        self,
        pil_img: Image.Image | None,
        width: int,
        height: int,
        *,
        platform: str,
        duration_text: str,
        views_text: str,
        age_text: str,
        resume_ratio: float = 0.0,
        cache_tag: str = "",
        corner_radius: int = 0,
    ) -> ctk.CTkImage:
        w = max(80, int(width))
        h = max(45, int(height))
        plat = (platform or "kick").strip().lower()
        r_ratio = max(0.0, min(1.0, float(resume_ratio)))
        key = (
            "vod_thumb",
            cache_tag or "placeholder",
            w,
            h,
            plat,
            duration_text,
            views_text,
            age_text,
            round(r_ratio, 2),
            int(corner_radius),
        )

        def _build() -> Image.Image:
            hi_w = w * 2
            hi_h = h * 2

            if pil_img is not None:
                base = _cover_crop(pil_img, hi_w, hi_h)
            else:
                base = Image.new("RGBA", (hi_w, hi_h), (16, 16, 20, 255))
                bdraw = ImageDraw.Draw(base)
                q_font = _load_font(max(24, int(hi_h * 0.28)), bold=True)
                bbox = bdraw.textbbox((0, 0), "?", font=q_font)
                qw = bbox[2] - bbox[0]
                qh = bbox[3] - bbox[1]
                bdraw.text(
                    ((hi_w - qw) / 2.0 - bbox[0], (hi_h - qh) / 2.0 - bbox[1]),
                    "?",
                    font=q_font,
                    fill=(75, 75, 85, 255),
                )

            overlay = Image.new("RGBA", (hi_w, hi_h), (0, 0, 0, 0))
            odraw = ImageDraw.Draw(overlay)
            pill_bg = (8, 8, 10, 212)
            text_fg = (255, 255, 255, 255)
            pad_m = max(10, int(round(hi_h * 0.045)))
            font_px = max(18, int(round(hi_h * 0.072)))
            font = _load_font(font_px, bold=True)
            px_h = max(8, int(round(font_px * 0.55)))
            py_v = max(5, int(round(font_px * 0.28)))
            rad = max(4, int(round(font_px * 0.25)))

            def _draw_pill(x: int, y: int, text: str, align_right: bool = False, with_eye: bool = False) -> None:
                if not text:
                    return
                tb = odraw.textbbox((0, 0), text, font=font)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
                eye_w = int(round(font_px * 1.15)) if with_eye else 0
                eye_gap = int(round(font_px * 0.35)) if with_eye else 0
                box_w = tw + eye_w + eye_gap + px_h * 2
                box_h = th + py_v * 2
                bx0 = (x - box_w) if align_right else x
                by0 = y
                bx1 = bx0 + box_w
                by1 = by0 + box_h
                odraw.rounded_rectangle((bx0, by0, bx1, by1), radius=rad, fill=pill_bg)

                tx = bx0 + px_h
                if with_eye:
                    ecx = tx + eye_w * 0.5
                    ecy = by0 + box_h * 0.5
                    erx = eye_w * 0.44
                    ery = eye_w * 0.28
                    odraw.arc(
                        (ecx - erx, ecy - ery, ecx + erx, ecy + ery),
                        start=0,
                        end=360,
                        fill=text_fg,
                        width=max(2, int(round(font_px * 0.11))),
                    )
                    pr = max(2, int(round(eye_w * 0.14)))
                    odraw.ellipse((ecx - pr, ecy - pr, ecx + pr, ecy + pr), fill=text_fg)
                    tx += eye_w + eye_gap

                odraw.text(
                    (tx - tb[0], by0 + (box_h - th) / 2.0 - tb[1]),
                    text,
                    font=font,
                    fill=text_fg,
                )

            def _pill_height(text: str) -> int:
                tb = odraw.textbbox((0, 0), text or "0", font=font)
                return (tb[3] - tb[1]) + py_v * 2

            ph = _pill_height(duration_text or views_text or "0")

            if plat == "kick":
                if views_text:
                    _draw_pill(pad_m, pad_m, views_text, align_right=False, with_eye=True)
                if duration_text:
                    _draw_pill(hi_w - pad_m, hi_h - pad_m - ph, duration_text, align_right=True)
            else:
                if duration_text:
                    _draw_pill(pad_m, pad_m, duration_text, align_right=False)
                if views_text:
                    _draw_pill(pad_m, hi_h - pad_m - ph, views_text, align_right=False)
                if age_text:
                    _draw_pill(hi_w - pad_m, hi_h - pad_m - ph, age_text, align_right=True)

            if r_ratio > 0.02:
                bar_h = max(4, int(round(hi_h * 0.022)))
                bar_col = _hex_to_rgba("#53FC18" if plat == "kick" else "#9146FF")
                odraw.rectangle((0, hi_h - bar_h, hi_w, hi_h), fill=(255, 255, 255, 55))
                odraw.rectangle((0, hi_h - bar_h, int(hi_w * r_ratio), hi_h), fill=bar_col)

            composed = Image.alpha_composite(base, overlay)
            if corner_radius > 0:
                mask = Image.new("L", (hi_w * 2, hi_h * 2), 0)
                ImageDraw.Draw(mask).rounded_rectangle(
                    (0, 0, hi_w * 2 - 1, hi_h * 2 - 1),
                    radius=int(corner_radius) * 4,
                    fill=255,
                )
                composed.putalpha(mask.resize((hi_w, hi_h), Image.Resampling.LANCZOS))
            return composed

        return self._get_or_build_ctk(key, _build, (w, h))

    def render_box_art(
        self,
        pil_img: Image.Image | None,
        width: int = 38,
        height: int = 50,
        cache_tag: str = "",
    ) -> ctk.CTkImage:
        w = max(20, int(width))
        h = max(28, int(height))
        key = ("box_art", cache_tag or "placeholder", w, h)

        def _build() -> Image.Image:
            hi_w, hi_h = w * 2, h * 2
            if pil_img is not None:
                return _cover_crop(pil_img, hi_w, hi_h)
            return Image.new("RGBA", (hi_w, hi_h), (24, 24, 30, 255))

        return self._get_or_build_ctk(key, _build, (w, h))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            client = self._httpx_client
            self._httpx_client = None
            pending = list(self._inflight.values())
            self._inflight.clear()
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                _log.debug("MediaCache httpx istemcisi kapatma hatası: %s", exc)
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            _log.debug("MediaCache havuzu kapatma hatası: %s", exc)
        for cbs in pending:
            for cb in cbs:
                try:
                    cb(None)
                except Exception as exc:
                    _log.debug("MediaCache bekleyen callback iptal hatası: %s", exc)
        if self._auto_prune:
            self._schedule_disk_prune_async()


_MEDIA_CACHE: MediaCache | None = None
_CACHE_INIT_LOCK = threading.Lock()


def get_media_cache() -> MediaCache:
    """Paylaşılan tekil MediaCache örneğini döner."""
    global _MEDIA_CACHE
    if _MEDIA_CACHE is None:
        with _CACHE_INIT_LOCK:
            if _MEDIA_CACHE is None:
                _MEDIA_CACHE = MediaCache()
    return _MEDIA_CACHE
