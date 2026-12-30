"""7TV v3, BetterTTV (BTTV) ve FrankerFaceZ (FFZ) üçüncü parti emote yöneticisi."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlsplit

from auth.oauth_server import http_request_json

__all__ = ["ThirdPartyEmoteManager"]

_log = logging.getLogger(__name__)

_GLOBAL_TTL_SEC = 1800.0
_CHANNEL_TTL_SEC = 900.0
_REQUEST_TIMEOUT_SEC = 6.0


def _normalize_proto_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or any(ch in clean for ch in ("\r", "\n", "\x00")) or "\\" in clean:
        return ""
    if clean.startswith("//"):
        if clean.startswith("///"):
            return ""
        clean = f"https:{clean}"
    parts = urlsplit(clean)
    if parts.scheme.lower() != "https" or not (parts.hostname or "").strip():
        return ""
    return clean


def _parse_7tv_emote_list(items: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        eid = str(item.get("id") or "").strip()
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        host = data.get("host") if isinstance(data.get("host"), dict) else {}
        host_url = _normalize_proto_url(str(host.get("url") or ""))
        files = host.get("files") if isinstance(host.get("files"), list) else []

        chosen_name = ""
        if files:
            names = {
                str(f.get("name") or "")
                for f in files
                if isinstance(f, dict) and f.get("name")
            }
            for cand in ("2x.png", "2x.webp", "1x.png", "1x.webp", "3x.png", "3x.webp"):
                if cand in names:
                    chosen_name = cand
                    break
            if not chosen_name:
                first = next((str(f.get("name") or "") for f in files if isinstance(f, dict) and f.get("name")), "")
                chosen_name = first

        if host_url and chosen_name:
            out[name] = f"{host_url.rstrip('/')}/{chosen_name}"
        elif eid:
            out[name] = f"https://cdn.7tv.app/emote/{eid}/2x.webp"
    return out


def _parse_bttv_emote_list(items: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        eid = str(item.get("id") or "").strip()
        code = str(item.get("code") or "").strip()
        if eid and code:
            out[code] = f"https://cdn.betterttv.net/emote/{eid}/2x"
    return out


def _parse_ffz_set(emoticons: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(emoticons, list):
        return out
    for item in emoticons:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        urls = item.get("urls") if isinstance(item.get("urls"), dict) else {}
        if not name or not urls:
            continue
        picked = urls.get("2") or urls.get("1") or urls.get("4") or next(iter(urls.values()), "")
        norm = _normalize_proto_url(str(picked or ""))
        if norm:
            out[name] = norm
    return out


class ThirdPartyEmoteManager:
    """7TV v3, BTTV ve FFZ global/kanal emote haritalarını paralel çeker ve önbelleğe alır."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._global_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._channel_cache: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ZenEmotes")

    @staticmethod
    def _get_json(url: str) -> dict[str, Any] | list[Any] | None:
        status, data, _ = http_request_json(url, method="GET", timeout=_REQUEST_TIMEOUT_SEC)
        if status != 200 or not data:
            return None
        if isinstance(data, dict) and list(data.keys()) == ["data"] and isinstance(data["data"], list):
            return data["data"]
        return data

    def _fetch_7tv_global(self) -> dict[str, str]:
        data = self._get_json("https://7tv.io/v3/emote-sets/global")
        if isinstance(data, dict):
            return _parse_7tv_emote_list(data.get("emotes"))
        return {}

    def _fetch_bttv_global(self) -> dict[str, str]:
        data = self._get_json("https://api.betterttv.net/3/cached/emotes/global")
        return _parse_bttv_emote_list(data)

    def _fetch_ffz_global(self) -> dict[str, str]:
        data = self._get_json("https://api.frankerfacez.com/v1/set/global")
        if not isinstance(data, dict):
            return {}
        sets = data.get("sets") if isinstance(data.get("sets"), dict) else {}
        default_sets = data.get("default_sets") if isinstance(data.get("default_sets"), list) else []
        out: dict[str, str] = {}
        target_ids = [str(sid) for sid in default_sets] if default_sets else list(sets.keys())
        for sid in target_ids:
            set_obj = sets.get(sid)
            if isinstance(set_obj, dict):
                out.update(_parse_ffz_set(set_obj.get("emoticons")))
        return out

    def get_global_emotes(self, platform: str) -> dict[str, str]:
        plat = (platform or "twitch").strip().lower()
        now = time.monotonic()
        with self._lock:
            cached = self._global_cache.get(plat)
            if cached is not None and (now - cached[0]) < _GLOBAL_TTL_SEC:
                return dict(cached[1])

        merged: dict[str, str] = {}
        if plat == "twitch":
            f_ffz = self._pool.submit(self._fetch_ffz_global)
            f_bttv = self._pool.submit(self._fetch_bttv_global)
            f_7tv = self._pool.submit(self._fetch_7tv_global)
            for fut in (f_ffz, f_bttv, f_7tv):
                try:
                    merged.update(fut.result(timeout=_REQUEST_TIMEOUT_SEC + 1.0))
                except Exception as exc:
                    _log.debug("Global emote getirme hatası (%s): %s", plat, exc)
        else:
            try:
                merged.update(self._fetch_7tv_global())
            except Exception as exc:
                _log.debug("Kick global 7TV emote hatası: %s", exc)

        with self._lock:
            self._global_cache[plat] = (time.monotonic(), merged)
        return dict(merged)

    def _fetch_7tv_channel(self, platform: str, user_id: str) -> dict[str, str]:
        if not user_id:
            return {}
        plat = "kick" if platform == "kick" else "twitch"
        data = self._get_json(f"https://7tv.io/v3/users/{plat}/{quote(user_id, safe='')}")
        if not isinstance(data, dict):
            return {}
        emote_set = data.get("emote_set") if isinstance(data.get("emote_set"), dict) else {}
        return _parse_7tv_emote_list(emote_set.get("emotes"))

    def _fetch_bttv_channel_twitch(self, user_id: str) -> dict[str, str]:
        if not user_id:
            return {}
        data = self._get_json(f"https://api.betterttv.net/3/cached/users/twitch/{quote(user_id, safe='')}")
        if not isinstance(data, dict):
            return {}
        out: dict[str, str] = {}
        out.update(_parse_bttv_emote_list(data.get("channelEmotes")))
        out.update(_parse_bttv_emote_list(data.get("sharedEmotes")))
        return out

    def _fetch_ffz_channel_twitch(self, user_id: str, slug: str) -> dict[str, str]:
        data: dict[str, Any] | list[Any] | None = None
        if user_id:
            data = self._get_json(f"https://api.frankerfacez.com/v1/room/id/{quote(user_id, safe='')}")
        if not isinstance(data, dict) and slug:
            data = self._get_json(f"https://api.frankerfacez.com/v1/room/{quote(slug, safe='')}")
        if not isinstance(data, dict):
            return {}
        sets = data.get("sets") if isinstance(data.get("sets"), dict) else {}
        out: dict[str, str] = {}
        for set_obj in sets.values():
            if isinstance(set_obj, dict):
                out.update(_parse_ffz_set(set_obj.get("emoticons")))
        return out

    def get_channel_emotes(
        self,
        platform: str,
        channel_slug: str,
        platform_user_id: str = "",
    ) -> dict[str, str]:
        """Kanal için birleşik (global + kanal) 7TV/BTTV/FFZ emote {ad: url} sözlüğünü döner."""
        plat = (platform or "twitch").strip().lower()
        slug = (channel_slug or "").strip().lower()
        uid = (platform_user_id or "").strip()
        cache_key = (plat, slug or uid)
        now = time.monotonic()

        with self._lock:
            cached = self._channel_cache.get(cache_key)
            if cached is not None and (now - cached[0]) < _CHANNEL_TTL_SEC:
                return dict(cached[1])

        merged = self.get_global_emotes(plat)
        if plat == "twitch":
            f_ffz = self._pool.submit(self._fetch_ffz_channel_twitch, uid, slug)
            f_bttv = self._pool.submit(self._fetch_bttv_channel_twitch, uid)
            f_7tv = self._pool.submit(self._fetch_7tv_channel, "twitch", uid)
            for fut in (f_ffz, f_bttv, f_7tv):
                try:
                    merged.update(fut.result(timeout=_REQUEST_TIMEOUT_SEC + 1.0))
                except Exception as exc:
                    _log.debug("Kanal emote getirme hatası (%s/%s): %s", plat, slug, exc)
        elif plat == "kick" and uid:
            try:
                merged.update(self._fetch_7tv_channel("kick", uid))
            except Exception as exc:
                _log.debug("Kick kanal 7TV emote hatası (%s): %s", slug, exc)

        with self._lock:
            self._channel_cache[cache_key] = (time.monotonic(), merged)
        return dict(merged)

    def clear_cache(self) -> None:
        with self._lock:
            self._global_cache.clear()
            self._channel_cache.clear()

    def close(self) -> None:
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            _log.debug("Emote havuzu kapatma hatası: %s", exc)
