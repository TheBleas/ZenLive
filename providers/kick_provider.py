"""Kick yayın platformu sağlayıcısı (3 katmanlı HTTP, Streamlink, reklamsız VOD, Pusher/VOD sohbet)."""

from __future__ import annotations

import heapq
import json
import logging
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

from auth.oauth_server import http_request_json, json_loads
from auth.platform_oauth import KickOAuthManager
from core.config import NO_WINDOW, USER_AGENT
from core.models import (
    ChannelInfo,
    ChatEmoteItem,
    ChatMessage,
    ChatNotice,
    ChatPoll,
    ChatPollOption,
    LinkedAccount,
    LiveDvrInfo,
    OAuthResult,
    PlatformMeta,
    StreamResult,
    VodInfo,
)
from core.proxy import (
    StreamlinkProxy,
    VodPrefetchProxy,
    fetch_hls_master_qualities,
    run_streamlink,
)
from providers.base import BasePlatformProvider, ProviderApiError, ProviderAuthError
from providers.ws_client import ChatHandle, MiniWS

_log = logging.getLogger(__name__)

try:
    from curl_cffi import requests as _curl_cffi
except Exception:
    _curl_cffi = None

_CHANNEL_404 = object()
_CHANNEL_CACHE_TTL: float = 25.0
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_VOD_CHANNEL_RE = re.compile(r"kick\.com/([\w-]+)/videos", re.IGNORECASE)
_EMOTE_RE = re.compile(r"\[emote:(\d{1,12}):([^\]\[]{1,64})\]")
_IVS_PATH_RE = re.compile(r"/(?:production-kick-vod|kick-vod)/(.+\.m3u8)")
_IVS_ALT_RE = re.compile(r"/([0-9a-f]{8,}/ivs/v\d+/.+\.m3u8)")
_MAX_VOD_PROXIES = 8

_cr_local = threading.local()


def _get_curl_session() -> Any:
    if _curl_cffi is None:
        return None
    session = getattr(_cr_local, "session", None)
    if session is None:
        session = _curl_cffi.Session(impersonate="chrome")
        _cr_local.session = session
    return session


class _PusherKeyError(ConnectionError):
    """Pusher 4001/4003 app_key veya cluster hatası."""


def _deep_find_str(obj: Any, target_key: str) -> str | None:
    if isinstance(obj, dict):
        val = obj.get(target_key)
        if isinstance(val, str) and val:
            return val
        for child in obj.values():
            found = _deep_find_str(child, target_key)
            if found:
                return found
    elif isinstance(obj, list):
        for child in obj:
            found = _deep_find_str(child, target_key)
            if found:
                return found
    return None


def _iso_to_epoch(raw: Any) -> float | None:
    if not raw:
        return None
    try:
        text = str(raw).strip().replace("Z", "+00:00").replace(" ", "T", 1)
        text = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], text)
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _epoch_to_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _extract_token(
    linked_account: LinkedAccount | None = None,
    token_data: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    """(access_token, user_id, username) üçlüsünü güvenli biçimde çıkarır."""
    if linked_account is not None:
        if linked_account.link_method == "username":
            return "", linked_account.platform_user_id, linked_account.platform_username
        return (
            linked_account.access_token.strip(),
            linked_account.platform_user_id.strip(),
            linked_account.platform_username.strip(),
        )
    if isinstance(token_data, dict):
        return (
            str(token_data.get("access_token") or "").strip(),
            str(token_data.get("user_id") or token_data.get("id") or "").strip(),
            str(token_data.get("username") or "").strip(),
        )
    return "", "", ""


def _parse_kick_duration(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw) / 1000.0)
    if isinstance(raw, str) and raw.strip():
        parts = raw.strip().split(":")
        try:
            if len(parts) == 3:
                return max(0.0, float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2]))
            if len(parts) == 2:
                return max(0.0, float(parts[0]) * 60 + float(parts[1]))
            return max(0.0, float(raw) / 1000.0)
        except ValueError:
            return 0.0
    return 0.0


def _extract_emotes(content: str) -> tuple[dict[str, Any], ...]:
    emotes: list[dict[str, Any]] = []
    for match in _EMOTE_RE.finditer(content or ""):
        emotes.append({"id": match.group(1), "name": match.group(2)})
    return tuple(emotes)


def _format_badges(raw_badges: Any) -> tuple[str, ...]:
    result: list[str] = []
    if not isinstance(raw_badges, list):
        return ()
    for item in raw_badges:
        if not isinstance(item, dict):
            continue
        btype = item.get("type")
        if not isinstance(btype, str) or not btype:
            continue
        try:
            count = int(item.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        if btype == "sub_gifter":
            tier = 0 if count < 25 else 1 if count < 50 else 2 if count < 100 else 3 if count < 200 else 4
            result.append(f"gifter:{tier}")
        elif btype == "subscriber":
            result.append(f"subscriber:{max(1, count)}")
        else:
            result.append(btype)
    return tuple(result)


def _parse_kick_poll(payload: Any, slug: str) -> ChatPoll | None:
    """Kick REST /polls veya Pusher PollUpdateEvent yanıtından salt-okunur anket çıkarır."""
    if not isinstance(payload, dict):
        return None
    obj: dict[str, Any] = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    poll: dict[str, Any] | None = None
    if isinstance(obj.get("poll"), dict):
        poll = obj["poll"]
    elif ("title" in obj or "prompt" in obj) and "options" in obj:
        poll = obj
    if not isinstance(poll, dict):
        return None

    title = str(poll.get("title") or poll.get("prompt") or "").strip()
    if not title:
        return None

    options: list[ChatPollOption] = []
    for idx, opt in enumerate(poll.get("options") or ()):
        if not isinstance(opt, dict):
            continue
        label = str(opt.get("label") or opt.get("title") or opt.get("text") or "").strip()
        if not label:
            continue
        try:
            votes = max(0, int(opt.get("votes") or 0))
        except (TypeError, ValueError):
            votes = 0
        raw_oid = opt.get("id")
        opt_id = str(raw_oid if raw_oid is not None else idx)
        options.append(ChatPollOption(option_id=opt_id, label=label, votes=votes))

    total_votes = sum(o.votes for o in options)
    try:
        duration_seconds = max(0, int(poll.get("duration") or 0))
    except (TypeError, ValueError):
        duration_seconds = 0

    rem_raw = poll.get("remaining")
    remaining_seconds: int | None = None
    if rem_raw is not None:
        try:
            remaining_seconds = max(0, int(rem_raw))
        except (TypeError, ValueError):
            remaining_seconds = None

    is_ended = bool(
        poll.get("has_ended")
        or poll.get("completed")
        or poll.get("result_displayed")
        or (remaining_seconds is not None and remaining_seconds <= 0)
    )
    raw_id = str(poll.get("id") or "").strip()
    poll_id = raw_id or f"kick_poll_{slug}_{str(poll.get('created_at') or title).strip()}"
    return ChatPoll(
        platform="kick",
        channel_slug=slug,
        poll_id=poll_id,
        title=title,
        options=tuple(options),
        total_votes=total_votes,
        duration_seconds=duration_seconds,
        remaining_seconds=remaining_seconds,
        is_ended=is_ended,
    )


def _parse_kick_pinned_message(payload: Any, slug: str) -> ChatNotice | None:
    """Kick PinnedMessageCreatedEvent veya /messages pinned_message verisini ayrıştırır."""
    if not isinstance(payload, dict):
        return None
    obj: dict[str, Any] = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    pinned: dict[str, Any] | None = (
        obj.get("pinned_message") if isinstance(obj.get("pinned_message"), dict) else obj
    )
    if not isinstance(pinned, dict):
        return None
    msg_obj = pinned.get("message") if isinstance(pinned.get("message"), dict) else pinned
    content = str(msg_obj.get("content") or "").strip()
    if not content:
        return None

    sender = msg_obj.get("sender") if isinstance(msg_obj.get("sender"), dict) else {}
    identity = sender.get("identity") if isinstance(sender.get("identity"), dict) else {}
    author = str(sender.get("username") or "?").strip() or "?"
    author_color = str(identity.get("color") or sender.get("color") or "#53FC18").strip() or "#53FC18"
    pinned_by_obj = pinned.get("pinned_by") if isinstance(pinned.get("pinned_by"), dict) else {}
    pinned_by = str(pinned_by_obj.get("username") or "").strip()
    raw_badges = identity.get("badges") if identity.get("badges") is not None else sender.get("badges")
    notice_id = str(msg_obj.get("id") or "").strip() or f"kick_pin_{slug}_{abs(hash((author, content)))}"
    ts = _iso_to_epoch(msg_obj.get("created_at")) or time.time()
    return ChatNotice(
        platform="kick",
        channel_slug=slug,
        notice_id=notice_id,
        kind="pinned",
        author=author,
        content=content,
        author_color=author_color,
        accent_color="#53FC18",
        pinned_by=pinned_by,
        badges=_format_badges(raw_badges),
        timestamp=ts,
    )


def _parse_kick_emote_sets(payload: Any) -> dict[str, list[ChatEmoteItem]]:
    """Kick /emotes/{slug} yanıtını kanal, genel ve emoji kategorilerine ayrıştırır."""
    out: dict[str, list[ChatEmoteItem]] = {"channel": [], "global": [], "emojis": []}
    if not isinstance(payload, list):
        return out

    seen: set[tuple[str, str]] = set()
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id") or "").strip().lower()
        raw_name = str(entry.get("name") or "").strip().lower()
        if raw_id == "emoji" or raw_name in ("emoji", "emojis"):
            bucket = "emojis"
            item_source = "emoji"
        elif raw_id == "global" or raw_name == "global":
            bucket = "global"
            item_source = "global"
        else:
            bucket = "channel"
            item_source = "channel"

        raw_emotes = entry.get("emotes")
        if not isinstance(raw_emotes, list):
            continue
        for em in raw_emotes:
            if not isinstance(em, dict):
                continue
            eid = str(em.get("id") or "").strip()
            ename = str(em.get("name") or "").strip()
            if not eid or not ename:
                continue
            dedup_key = (bucket, eid)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            sub_only = bool(em.get("subscribers_only", False))
            out[bucket].append(
                ChatEmoteItem(
                    name=ename,
                    insert_text=f"[emote:{eid}:{ename}]",
                    image_url=f"https://files.kick.com/emotes/{eid}/fullsize",
                    source=item_source,
                    emote_id=eid,
                    subscribers_only=sub_only,
                )
            )

    out["channel"].sort(key=lambda item: bool(item.subscribers_only))
    return out


class KickProvider(BasePlatformProvider):
    """Kick canlı yayın, VOD, takip listesi ve Pusher/VOD sohbet sağlayıcısı."""

    _META = PlatformMeta(
        id="kick",
        display_name="Kick",
        accent_color="#53FC18",
        hover_color="#46D414",
        soft_bg_color="#162E10",
        icon_glyph="K",
        supports_oauth=True,
        supports_username_link=True,
        supports_vods=True,
        supports_chat=True,
        base_url="https://kick.com",
    )

    def __init__(self, oauth: KickOAuthManager | None = None) -> None:
        self._oauth = oauth or KickOAuthManager()
        self._cache_lock = threading.Lock()
        self._channel_cache: dict[str, tuple[float, Any]] = {}
        self._sub_badge_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._emote_cache_lock = threading.Lock()
        self._emote_cache: dict[str, tuple[float, dict[str, list[ChatEmoteItem]]]] = {}
        self._pusher_lock = threading.Lock()
        self._pusher: dict[str, str] = {"key": "34bf7a0ff419a2a775b9", "cluster": "us2"}
        self._proxy_lock = threading.Lock()
        self._live_proxies: dict[str, StreamlinkProxy] = {}
        self._vod_proxies: OrderedDict[str, VodPrefetchProxy] = OrderedDict()
        self._pool_lock = threading.Lock()
        self._poll_pool: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=8,
            thread_name_prefix="ZenKickIO",
        )
        self._closed: bool = False

    def _get_poll_pool(self) -> ThreadPoolExecutor | None:
        with self._pool_lock:
            if self._closed:
                return None
            if self._poll_pool is None:
                self._poll_pool = ThreadPoolExecutor(
                    max_workers=8,
                    thread_name_prefix="ZenKickIO",
                )
            return self._poll_pool

    def _run_bounded(
        self,
        fn: Callable[[Any], Any],
        items: Sequence[Any],
        *,
        deadline: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> list[Any]:
        if not items or self._closed:
            return []
        if stop_event is not None and stop_event.is_set():
            return []
        if len(items) == 1:
            if deadline is not None and time.monotonic() >= deadline:
                return []
            try:
                return [fn(items[0])]
            except Exception:
                return []

        pool = self._get_poll_pool()
        if pool is None:
            return []

        futures: list[Future[Any]] = []
        for item in items:
            if self._closed or (stop_event is not None and stop_event.is_set()):
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            try:
                futures.append(pool.submit(fn, item))
            except RuntimeError:
                break

        if not futures:
            return []

        pending: set[Future[Any]] = set(futures)
        completed: dict[Future[Any], Any] = {}
        while pending:
            if self._closed or (stop_event is not None and stop_event.is_set()):
                for f in pending:
                    f.cancel()
                break
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    for f in pending:
                        f.cancel()
                    break
                step = min(0.25, rem)
            else:
                step = 0.25
            done, pending = wait(pending, timeout=step)
            for f in done:
                try:
                    completed[f] = f.result()
                except Exception as exc:
                    _log.debug("Kick sınırlı havuz görevi hatası: %s", exc)

        return [completed[f] for f in futures if f in completed]

    @property
    def platform_meta(self) -> PlatformMeta:
        return self._META

    # ------------------------------------------------------------------ 3 katmanlı HTTP
    def _http_get_json(
        self,
        url: str,
        timeout: float = 8.0,
        status_out: list[int] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        req_headers = {"Accept": "application/json", "Referer": "https://kick.com/"}
        if headers:
            req_headers.update(headers)
        deadline = time.monotonic() + max(1.0, float(timeout))

        session = _get_curl_session()
        if session is not None:
            rem = deadline - time.monotonic()
            if rem > 0.2:
                try:
                    cf_headers = {"Accept": "application/json"}
                    if headers:
                        cf_headers.update(headers)
                    resp = session.get(url, timeout=rem, headers=cf_headers)
                    if resp.status_code == 200:
                        return json_loads(resp.content)
                    if resp.status_code in (404, 410):
                        if status_out is not None:
                            status_out.append(int(resp.status_code))
                        return None
                except Exception as exc:
                    _log.debug("Kick curl_cffi GET JSON hatası (%s): %s", url, exc)

        rem = deadline - time.monotonic()
        if rem > 0.2:
            try:
                urllib_headers = {
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Referer": "https://kick.com/",
                }
                if headers:
                    urllib_headers.update(headers)
                req = urllib.request.Request(url, headers=urllib_headers)
                with urllib.request.urlopen(req, timeout=rem) as resp:
                    return json_loads(resp.read())
            except urllib.error.HTTPError as exc:
                if exc.code in (404, 410):
                    if status_out is not None:
                        status_out.append(int(exc.code))
                    return None
                _log.debug("Kick urllib GET HTTP %s (%s)", exc.code, url)
            except Exception as exc:
                _log.debug("Kick urllib GET JSON hatası (%s): %s", url, exc)

        rem = deadline - time.monotonic()
        if (
            rem >= 0.5
            and url.startswith("https://")
            and not any(ch in url for ch in ("\r", "\n", "\x00"))
        ):
            try:
                curl_timeout = max(1, int(rem))
                curl_cmd = [
                    "curl.exe",
                    "-s",
                    "-L",
                    "--max-time",
                    str(curl_timeout),
                    "-A",
                    USER_AGENT,
                ]
                for key, value in req_headers.items():
                    curl_cmd.extend(["-H", f"{key}: {value}"])
                curl_cmd.extend(["--", url])
                proc = subprocess.run(
                    curl_cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=curl_timeout + 1.5,
                    creationflags=NO_WINDOW,
                )
                text = proc.stdout.strip()
                if text[:1] in ("{", "["):
                    return json_loads(text)
            except Exception as exc:
                _log.debug("Kick curl.exe GET JSON hatası (%s): %s", url, exc)
        return None

    def _http_post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        timeout: float = 12.0,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        body = json.dumps(payload)
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://kick.com",
            "Referer": "https://kick.com/",
        }
        if headers:
            req_headers.update(headers)

        session = _get_curl_session()
        if session is not None:
            try:
                resp = session.post(url, data=body, timeout=timeout, headers=req_headers)
                if resp.status_code in (200, 201):
                    return json_loads(resp.content)
            except Exception as exc:
                _log.debug("Kick curl_cffi POST JSON hatası (%s): %s", url, exc)

        try:
            req = urllib.request.Request(
                url,
                data=body.encode("utf-8"),
                method="POST",
                headers={**req_headers, "User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json_loads(resp.read())
        except Exception as exc:
            _log.debug("Kick urllib POST JSON hatası (%s): %s", url, exc)

        if url.startswith("https://") and not any(ch in url for ch in ("\r", "\n", "\x00")):
            try:
                curl_cmd = [
                    "curl.exe",
                    "-s",
                    "-L",
                    "--max-time",
                    str(int(timeout)),
                    "-A",
                    USER_AGENT,
                    "-X",
                    "POST",
                ]
                for key, value in req_headers.items():
                    curl_cmd.extend(["-H", f"{key}: {value}"])
                curl_cmd.extend(["-d", "@-", "--", url])
                proc = subprocess.run(
                    curl_cmd,
                    input=body,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout + 3.0,
                    creationflags=NO_WINDOW,
                )
                text = proc.stdout.strip()
                if text[:1] in ("{", "["):
                    return json_loads(text)
            except Exception as exc:
                _log.debug("Kick curl.exe POST JSON hatası (%s): %s", url, exc)
        return None

    def _http_get_bytes(self, url: str, timeout: float = 8.0) -> bytes | None:
        session = _get_curl_session()
        if session is not None:
            try:
                resp = session.get(url, timeout=timeout)
                if resp.status_code == 200 and resp.content:
                    return bytes(resp.content)
            except Exception as exc:
                _log.debug("Kick curl_cffi GET bytes hatası (%s): %s", url, exc)
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Referer": "https://kick.com/"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception:
            return None

    def _fetch_channel_data(self, slug: str, timeout: float = 8.0) -> dict[str, Any] | None:
        if not slug:
            return None
        key = slug.lower()
        now = time.time()
        with self._cache_lock:
            cached = self._channel_cache.get(key)
            if cached is not None and (now - cached[0]) < _CHANNEL_CACHE_TTL:
                return None if cached[1] is _CHANNEL_404 else cached[1]

        statuses: list[int] = []
        data = self._http_get_json(
            f"https://kick.com/api/v2/channels/{quote(key, safe='')}",
            timeout=timeout,
            status_out=statuses,
        )
        if isinstance(data, dict):
            with self._cache_lock:
                self._channel_cache[key] = (time.time(), data)
            return data
        if statuses and statuses[0] in (404, 410):
            with self._cache_lock:
                self._channel_cache[key] = (time.time(), _CHANNEL_404)
        return None

    def _is_channel_404(self, slug: str) -> bool:
        key = slug.lower()
        with self._cache_lock:
            cached = self._channel_cache.get(key)
            return (
                cached is not None
                and cached[1] is _CHANNEL_404
                and (time.time() - cached[0]) < _CHANNEL_CACHE_TTL
            )

    def get_channel_subscriber_badges(
        self,
        channel_slug: str,
        linked_account: LinkedAccount | None = None,  # noqa: ARG002
    ) -> dict[str, str]:
        slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
        if not slug:
            return {}
        now = time.time()
        with self._cache_lock:
            cached = self._sub_badge_cache.get(slug)
            if cached is not None and (now - cached[0]) < 600.0:
                return dict(cached[1])

        data = self._fetch_channel_data(slug)
        if not isinstance(data, dict):
            return {}

        badge_map: dict[str, str] = {}
        raw_list = data.get("subscriber_badges")
        if isinstance(raw_list, list):
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                months_raw = item.get("months")
                try:
                    months = int(months_raw)
                except (TypeError, ValueError):
                    continue
                img_obj = item.get("badge_image")
                src = ""
                if isinstance(img_obj, dict):
                    src = str(img_obj.get("src") or "").strip()
                    if not src:
                        srcset = str(img_obj.get("srcset") or "").strip()
                        if srcset:
                            src = srcset.split(",", 1)[0].strip().split(" ", 1)[0].strip()
                elif isinstance(img_obj, str):
                    src = img_obj.strip()
                if src:
                    badge_map[str(months)] = src

        with self._cache_lock:
            self._sub_badge_cache[slug] = (time.time(), badge_map)
        return dict(badge_map)

    def get_channel_emotes(self, channel_slug: str) -> dict[str, list[ChatEmoteItem]]:
        """Kick kanalına ait yerel, genel ve emoji ifadelerini OAuth olmadan çeker."""
        slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
        if not slug:
            return {"channel": [], "global": [], "emojis": []}
        now = time.time()
        with self._emote_cache_lock:
            cached = self._emote_cache.get(slug)
            if cached is not None and (now - cached[0]) < 600.0:
                return {k: list(v) for k, v in cached[1].items()}

        data = self._http_get_json(
            f"https://kick.com/emotes/{quote(slug, safe='')}",
            timeout=8.0,
        )
        parsed = _parse_kick_emote_sets(data)
        if any(parsed.values()):
            with self._emote_cache_lock:
                self._emote_cache[slug] = (time.time(), parsed)
        return {k: list(v) for k, v in parsed.items()}

    # ------------------------------------------------------------------ kimlik doğrulama
    def authenticate(self, **kwargs: Any) -> OAuthResult:
        username = kwargs.get("username")
        method = str(kwargs.get("method") or "").lower()
        if method == "username" or (isinstance(username, str) and username.strip()):
            return self._oauth.connect_by_username(str(username or ""))
        return self._oauth.authorize(
            timeout=float(kwargs.get("timeout", 180.0)),
            open_browser=bool(kwargs.get("open_browser", True)),
            on_auth_url=kwargs.get("on_auth_url"),
        )

    def refresh_account(self, account: LinkedAccount) -> OAuthResult:
        """Mevcut Kick yenileme belirteciyle yeni erişim belirteci ister."""
        return self._oauth.refresh_token(account.refresh_token)

    # ------------------------------------------------------------------ takip edilenler & canlı durum
    def get_followed_channels_with_session(
        self,
        session_token: str,
        *,
        raise_on_error: bool = False,
    ) -> list[ChannelInfo]:
        """Kick web session_token ile takip edilen kanalları v2 API'den sayfalayarak çeker."""
        tok = (session_token or "").strip().strip('"').strip("'")
        if tok.startswith("session_token="):
            tok = tok[len("session_token="):].strip().strip('"').strip("'")
        if not tok:
            return []

        bearer_tok = unquote(tok)
        cookie_tok = tok
        headers = {
            "Accept": "application/json",
            "Referer": "https://kick.com/",
            "Authorization": f"Bearer {bearer_tok}",
            "Cookie": f"session_token={cookie_tok}",
        }

        session = _get_curl_session()
        items: list[dict[str, Any]] = []
        cursor = ""
        seen_cursors: set[str] = set()

        for _ in range(30):
            url = "https://kick.com/api/v2/channels/followed"
            if cursor:
                url = f"{url}?{urlencode({'cursor': cursor})}"

            status = 0
            data: Any = None
            try:
                if session is not None:
                    resp = session.get(url, timeout=8.0, headers=headers)
                    status = int(resp.status_code)
                    if status == 200:
                        data = json_loads(resp.content)
                else:
                    status, data, _ = http_request_json(
                        url,
                        method="GET",
                        headers=headers,
                        timeout=8.0,
                    )
            except Exception as exc:
                _log.warning("Kick v2 /channels/followed request failed: %s", exc)
                if raise_on_error:
                    raise ProviderApiError(f"Kick followed isteği başarısız: {exc}") from exc
                return []

            if status in (401, 403):
                _log.warning("Kick v2 /channels/followed returned HTTP %s", status)
                if raise_on_error:
                    raise ProviderAuthError("Kick session_token geçersiz veya süresi dolmuş")
                return []
            if status != 200:
                _log.warning("Kick v2 /channels/followed failed (status=%s)", status)
                if raise_on_error:
                    raise ProviderApiError(f"Kick followed HTTP {status}")
                return []

            if isinstance(data, dict):
                candidate = data.get("channels") or data.get("data")
                if isinstance(candidate, list):
                    items.extend(x for x in candidate if isinstance(x, dict))
                pag = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
                next_cur = (
                    data.get("nextCursor")
                    or data.get("next_cursor")
                    or pag.get("nextCursor")
                    or pag.get("next_cursor")
                    or pag.get("cursor")
                    or ""
                )
                cursor = str(next_cur).strip()
            elif isinstance(data, list):
                items.extend(x for x in data if isinstance(x, dict))
                cursor = ""
            else:
                cursor = ""

            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)

        results: list[ChannelInfo] = []
        seen: set[str] = set()
        now = time.time()
        for entry in items:
            raw_slug = str(entry.get("slug") or entry.get("channel_slug") or "").strip().lower()
            if not raw_slug or raw_slug in seen:
                continue
            seen.add(raw_slug)

            user_obj = entry.get("user") if isinstance(entry.get("user"), dict) else {}
            chatroom_obj = entry.get("chatroom") if isinstance(entry.get("chatroom"), dict) else {}
            livestream = entry.get("livestream") if isinstance(entry.get("livestream"), dict) else None

            if "is_live" in entry:
                is_live = bool(entry.get("is_live"))
            elif livestream is not None:
                is_live = bool(livestream.get("is_live", True))
            else:
                is_live = False

            display_name = str(
                entry.get("user_username")
                or user_obj.get("username")
                or entry.get("username")
                or entry.get("broadcaster_user_name")
                or entry.get("name")
                or raw_slug
            )
            avatar = (
                entry.get("profile_picture")
                or user_obj.get("profile_pic")
                or user_obj.get("profile_picture")
            )

            viewers = 0
            title = ""
            category = ""
            thumb: str | None = None
            started_at = None
            if is_live:
                raw_viewers = entry.get("viewer_count")
                if raw_viewers is None and livestream is not None:
                    raw_viewers = livestream.get("viewer_count")
                try:
                    viewers = int(raw_viewers or 0)
                except (TypeError, ValueError):
                    viewers = 0

                title = str(
                    entry.get("session_title")
                    or (livestream.get("session_title") if livestream is not None else "")
                    or (livestream.get("title") if livestream is not None else "")
                    or entry.get("title")
                    or ""
                )

                raw_cat = entry.get("category")
                if isinstance(raw_cat, dict):
                    category = str(raw_cat.get("name") or "")
                elif isinstance(raw_cat, str) and raw_cat.strip():
                    category = raw_cat.strip()
                elif entry.get("category_name"):
                    category = str(entry.get("category_name") or "")
                elif livestream is not None:
                    cats = livestream.get("categories")
                    if isinstance(cats, list) and cats and isinstance(cats[0], dict):
                        category = str(cats[0].get("name") or "")

                raw_thumb = entry.get("thumbnail")
                if raw_thumb is None and livestream is not None:
                    raw_thumb = livestream.get("thumbnail")
                if isinstance(raw_thumb, dict):
                    t_val = raw_thumb.get("url") or raw_thumb.get("src")
                    thumb = str(t_val) if t_val else None
                elif isinstance(raw_thumb, str) and raw_thumb.strip():
                    thumb = raw_thumb.strip()

                started_at = (
                    entry.get("start_time")
                    or entry.get("started_at")
                    or (livestream.get("start_time") if livestream is not None else None)
                    or (livestream.get("created_at") if livestream is not None else None)
                )

            results.append(
                ChannelInfo(
                    platform="kick",
                    channel_slug=raw_slug,
                    display_name=display_name,
                    platform_channel_id=(
                        str(entry.get("channel_id") or entry.get("id") or entry.get("broadcaster_user_id") or "")
                        or None
                    ),
                    chatroom_id=str(entry.get("chatroom_id") or chatroom_obj.get("id") or "") or None,
                    avatar_url=str(avatar) if avatar else None,
                    is_live=is_live,
                    viewer_count=viewers,
                    stream_title=title,
                    category=category,
                    thumbnail_url=thumb,
                    started_at=str(started_at) if started_at else None,
                    source="oauth",
                    last_checked_at=now,
                )
            )
        return results

    def validate_session_token(self, session_token: str) -> tuple[bool, int, str]:
        """Kick web session_token değerini doğrular; (geçerli_mi, kanal_sayısı, hata) döner."""
        tok = (session_token or "").strip().strip('"').strip("'")
        if tok.startswith("session_token="):
            tok = tok[len("session_token="):].strip().strip('"').strip("'")
        if not tok:
            return False, 0, "Kick session_token boş"
        try:
            channels = self.get_followed_channels_with_session(tok, raise_on_error=True)
            return True, len(channels), ""
        except Exception as exc:
            return False, 0, str(exc)

    def get_followed_channels(
        self,
        linked_account: LinkedAccount | None = None,
        token_data: dict[str, Any] | None = None,
        *,
        session_token: str = "",
        raise_on_error: bool = False,
    ) -> list[ChannelInfo]:
        sess = (session_token or "").strip()
        if not sess and isinstance(token_data, dict):
            sess = str(token_data.get("session_token") or "").strip()
        if sess:
            return self.get_followed_channels_with_session(sess, raise_on_error=raise_on_error)

        access_token, _, _ = _extract_token(linked_account, token_data)
        if not access_token:
            return []
        if linked_account and linked_account.expires_at and linked_account.expires_at <= time.time():
            if raise_on_error:
                raise ProviderAuthError("Kick token expired")
            return []

        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        items: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(20):
            url = "https://api.kick.com/public/v1/channels/followed"
            if cursor:
                url = f"{url}?{urlencode({'cursor': cursor})}"
            status, data, _ = http_request_json(
                url,
                method="GET",
                headers=headers,
                timeout=8.0,
            )
            if status == 401:
                _log.warning("Kick /channels/followed returned 401 Unauthorized")
                if raise_on_error:
                    raise ProviderAuthError("Kick /channels/followed 401 Unauthorized")
                return []
            if status != 200:
                _log.warning("Kick /channels/followed failed (status=%s)", status)
                if raise_on_error:
                    raise ProviderApiError(f"Kick /channels/followed HTTP {status}")
                return []

            if isinstance(data, dict):
                candidate = data.get("channels") or data.get("data")
                if isinstance(candidate, list):
                    items.extend(x for x in candidate if isinstance(x, dict))
                pag = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
                next_cur = (
                    data.get("nextCursor")
                    or data.get("next_cursor")
                    or pag.get("next_cursor")
                    or pag.get("cursor")
                    or ""
                )
                cursor = str(next_cur).strip()
            elif isinstance(data, list):
                items.extend(x for x in data if isinstance(x, dict))
                cursor = ""
            else:
                cursor = ""
            if not cursor:
                break

        results: list[ChannelInfo] = []
        seen: set[str] = set()
        now = time.time()
        for entry in items:
            raw_slug = str(entry.get("slug") or entry.get("channel_slug") or "").strip().lower()
            if not raw_slug or raw_slug in seen:
                continue
            seen.add(raw_slug)
            user_obj = entry.get("user") if isinstance(entry.get("user"), dict) else {}
            chatroom_obj = entry.get("chatroom") if isinstance(entry.get("chatroom"), dict) else {}
            livestream = entry.get("livestream") if isinstance(entry.get("livestream"), dict) else None
            is_live = bool(livestream and livestream.get("is_live", True))
            viewers = 0
            title = ""
            category = ""
            thumb = None
            started_at = None
            if is_live and livestream is not None:
                try:
                    viewers = int(livestream.get("viewer_count") or 0)
                except (TypeError, ValueError):
                    viewers = 0
                title = str(livestream.get("session_title") or livestream.get("title") or "")
                cats = livestream.get("categories")
                if isinstance(cats, list) and cats and isinstance(cats[0], dict):
                    category = str(cats[0].get("name") or "")
                raw_thumb = livestream.get("thumbnail")
                if isinstance(raw_thumb, dict):
                    thumb = raw_thumb.get("url") or raw_thumb.get("src")
                elif isinstance(raw_thumb, str):
                    thumb = raw_thumb
                started_at = livestream.get("start_time") or livestream.get("created_at")

            results.append(
                ChannelInfo(
                    platform="kick",
                    channel_slug=raw_slug,
                    display_name=str(
                        user_obj.get("username")
                        or entry.get("broadcaster_user_name")
                        or entry.get("name")
                        or raw_slug
                    ),
                    platform_channel_id=str(entry.get("id") or entry.get("broadcaster_user_id") or "") or None,
                    chatroom_id=str(chatroom_obj.get("id") or "") or None,
                    avatar_url=user_obj.get("profile_pic") or user_obj.get("profile_picture") or entry.get("profile_picture"),
                    is_live=is_live,
                    viewer_count=viewers,
                    stream_title=title,
                    category=category,
                    thumbnail_url=str(thumb) if thumb else None,
                    started_at=str(started_at) if started_at else None,
                    source="oauth",
                    last_checked_at=now,
                )
            )
        return results

    def _check_channel_live(
        self,
        channel: ChannelInfo,
        *,
        allow_streamlink_fallback: bool = False,
        deadline: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> ChannelInfo:
        slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.strip().lower()
        checked_at = time.time()
        updated = ChannelInfo(
            platform="kick",
            channel_slug=slug,
            display_name=channel.display_name,
            platform_channel_id=channel.platform_channel_id,
            chatroom_id=channel.chatroom_id,
            avatar_url=channel.avatar_url,
            is_live=False,
            viewer_count=0,
            stream_title="",
            category="",
            thumbnail_url=None,
            started_at=None,
            source=channel.source,
            last_checked_at=checked_at,
            extra=dict(channel.extra),
        )

        if self._closed or (stop_event is not None and stop_event.is_set()):
            return updated
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0.2:
                return updated
            req_timeout = max(0.5, min(8.0, rem))
        else:
            req_timeout = 8.0

        data = self._fetch_channel_data(slug, timeout=req_timeout)
        if data is None:
            if self._is_channel_404(slug) or self._closed or (stop_event is not None and stop_event.is_set()):
                return updated
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.2:
                    return updated
                req_timeout = max(0.5, min(8.0, rem))
            data = self._http_get_json(
                f"https://kick.com/api/v1/channels/{quote(slug, safe='')}",
                timeout=req_timeout,
            )

        if isinstance(data, dict) and "livestream" in data:
            user_obj = data.get("user") if isinstance(data.get("user"), dict) else {}
            chatroom_obj = data.get("chatroom") if isinstance(data.get("chatroom"), dict) else {}
            avatar = user_obj.get("profile_pic") or user_obj.get("profilepic") or user_obj.get("profile_picture")
            if avatar:
                updated.avatar_url = str(avatar)
            if user_obj.get("username"):
                updated.display_name = str(user_obj["username"])
            if data.get("id") is not None:
                updated.platform_channel_id = str(data["id"])
            if chatroom_obj.get("id") is not None:
                updated.chatroom_id = str(chatroom_obj["id"])

            ls = data.get("livestream")
            if isinstance(ls, dict) and ls.get("is_live", True):
                updated.is_live = True
                try:
                    updated.viewer_count = int(ls.get("viewer_count") or 0)
                except (TypeError, ValueError):
                    updated.viewer_count = 0
                updated.stream_title = str(ls.get("session_title") or ls.get("title") or "")
                cats = ls.get("categories")
                if isinstance(cats, list) and cats and isinstance(cats[0], dict):
                    updated.category = str(cats[0].get("name") or "")
                raw_thumb = ls.get("thumbnail")
                if isinstance(raw_thumb, dict):
                    thumb = raw_thumb.get("url") or raw_thumb.get("src")
                    updated.thumbnail_url = str(thumb) if thumb else None
                elif isinstance(raw_thumb, str) and raw_thumb:
                    updated.thumbnail_url = raw_thumb
                started = ls.get("start_time") or ls.get("created_at")
                updated.started_at = str(started) if started else None
            return updated

        if allow_streamlink_fallback:
            try:
                proc = run_streamlink(
                    ["--json", "--", f"https://kick.com/{quote(slug, safe='')}"],
                    timeout=12.0,
                )
                if proc.returncode == 0:
                    payload = json_loads(proc.stdout)
                    updated.is_live = bool(payload.get("streams"))
            except Exception as exc:
                _log.debug("Kick streamlink canlı fallback hatası (%s): %s", slug, exc)
        return updated

    def _poll_official_channels(
        self,
        channels: Sequence[ChannelInfo],
        access_token: str,
        *,
        deadline: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, ChannelInfo]:
        """Kick resmi Public API (/public/v1/channels?slug=...) ile toplu canlı durum çeker."""
        if not access_token or not channels or self._closed:
            return {}
        if stop_event is not None and stop_event.is_set():
            return {}

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        by_slug: dict[str, ChannelInfo] = {}
        for ch in channels:
            slug = self.normalize_channel(ch.channel_slug) or ch.channel_slug.strip().lower()
            if slug:
                by_slug[slug] = ch

        slugs = list(by_slug.keys())
        if not slugs:
            return {}

        batches = [slugs[i : i + 25] for i in range(0, len(slugs), 25)]

        def _fetch_channels_batch(batch: list[str]) -> tuple[int, dict[str, Any]]:
            if self._closed or (stop_event is not None and stop_event.is_set()):
                return 0, {}
            req_to = 8.0
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.2:
                    return 0, {}
                req_to = max(0.5, min(8.0, rem))
            query = urlencode([("slug", s) for s in batch])
            status, data, _ = http_request_json(
                f"https://api.kick.com/public/v1/channels?{query}",
                method="GET",
                headers=headers,
                timeout=req_to,
            )
            return status, data

        batch_results = self._run_bounded(
            _fetch_channels_batch,
            batches,
            deadline=deadline,
            stop_event=stop_event,
        )

        resolved: dict[str, ChannelInfo] = {}
        missing_avatar_uids: list[str] = []
        checked_at = time.time()

        for status, data in batch_results:
            if status == 401:
                _log.warning("Kick /public/v1/channels returned 401 Unauthorized")
                return {}
            if status != 200 or not isinstance(data, dict):
                continue
            items = data.get("data")
            if not isinstance(items, list):
                continue

            for entry in items:
                if not isinstance(entry, dict):
                    continue
                raw_slug = str(entry.get("slug") or "").strip().lower()
                if not raw_slug:
                    continue
                orig = by_slug.get(raw_slug) or by_slug.get(raw_slug.replace("_", "-"))
                if orig is None:
                    continue

                uid = entry.get("broadcaster_user_id")
                uid_str = str(uid) if uid is not None else orig.platform_channel_id
                stream = entry.get("stream") if isinstance(entry.get("stream"), dict) else {}
                is_live = bool(stream.get("is_live"))

                viewers = 0
                if is_live:
                    try:
                        viewers = int(stream.get("viewer_count") or 0)
                    except (TypeError, ValueError):
                        viewers = 0

                cat_obj = entry.get("category") if isinstance(entry.get("category"), dict) else {}
                category = str(cat_obj.get("name") or "") if is_live else ""

                thumb: str | None = None
                if is_live:
                    raw_thumb = stream.get("thumbnail")
                    if isinstance(raw_thumb, dict):
                        t_val = raw_thumb.get("url") or raw_thumb.get("src")
                        thumb = str(t_val) if t_val else None
                    elif isinstance(raw_thumb, str) and raw_thumb:
                        thumb = raw_thumb
                    if not thumb and entry.get("banner_picture"):
                        thumb = str(entry["banner_picture"])

                started_at = str(stream.get("start_time") or "") if (is_live and stream.get("start_time")) else None
                title = str(entry.get("stream_title") or "") if is_live else ""

                updated = ChannelInfo(
                    platform="kick",
                    channel_slug=orig.channel_slug,
                    display_name=orig.display_name or raw_slug,
                    platform_channel_id=uid_str,
                    chatroom_id=orig.chatroom_id,
                    avatar_url=orig.avatar_url,
                    is_live=is_live,
                    viewer_count=viewers,
                    stream_title=title,
                    category=category,
                    thumbnail_url=thumb,
                    started_at=started_at,
                    source=orig.source,
                    last_checked_at=checked_at,
                    extra=dict(orig.extra),
                )
                resolved[orig.channel_slug.lower()] = updated
                if not updated.avatar_url and uid_str:
                    missing_avatar_uids.append(uid_str)

        if missing_avatar_uids:
            unique_uids = list(dict.fromkeys(missing_avatar_uids))
            u_batches = [unique_uids[i : i + 50] for i in range(0, len(unique_uids), 50)]

            def _fetch_users_batch(u_batch: list[str]) -> tuple[int, dict[str, Any]]:
                if self._closed or (stop_event is not None and stop_event.is_set()):
                    return 0, {}
                req_to = 8.0
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 0.2:
                        return 0, {}
                    req_to = max(0.5, min(8.0, rem))
                u_query = urlencode([("id", uid) for uid in u_batch])
                u_status, u_data, _ = http_request_json(
                    f"https://api.kick.com/public/v1/users?{u_query}",
                    method="GET",
                    headers=headers,
                    timeout=req_to,
                )
                return u_status, u_data

            u_results = self._run_bounded(
                _fetch_users_batch,
                u_batches,
                deadline=deadline,
                stop_event=stop_event,
            )

            avatar_map: dict[str, str] = {}
            name_map: dict[str, str] = {}
            for u_status, u_data in u_results:
                if u_status == 200 and isinstance(u_data, dict):
                    u_items = u_data.get("data")
                    if isinstance(u_items, list):
                        for u_entry in u_items:
                            if not isinstance(u_entry, dict):
                                continue
                            u_id = str(u_entry.get("user_id") or u_entry.get("id") or "")
                            pic = u_entry.get("profile_picture") or u_entry.get("profile_pic")
                            uname = u_entry.get("name") or u_entry.get("username")
                            if u_id and pic:
                                avatar_map[u_id] = str(pic)
                            if u_id and uname:
                                name_map[u_id] = str(uname)
            for ch in resolved.values():
                if ch.platform_channel_id:
                    if not ch.avatar_url and ch.platform_channel_id in avatar_map:
                        ch.avatar_url = avatar_map[ch.platform_channel_id]
                    if ch.platform_channel_id in name_map and ch.display_name == ch.channel_slug:
                        ch.display_name = name_map[ch.platform_channel_id]

        return resolved

    def get_live_streams(
        self,
        channels: Sequence[ChannelInfo],
        linked_account: LinkedAccount | None = None,
        token_data: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> list[ChannelInfo]:
        if not channels or self._closed:
            return []
        if stop_event is not None and stop_event.is_set():
            return []

        deadline = (time.monotonic() + max(0.5, float(timeout))) if timeout is not None else None
        access_token, _, _ = _extract_token(linked_account, token_data)
        token_valid = bool(
            access_token
            and not (linked_account and linked_account.expires_at and linked_account.expires_at <= time.time())
        )
        official_map = (
            self._poll_official_channels(
                channels,
                access_token,
                deadline=deadline,
                stop_event=stop_event,
            )
            if token_valid
            else {}
        )

        missing = [ch for ch in channels if ch.channel_slug.lower() not in official_map]
        fallback_map: dict[str, ChannelInfo] = {}
        if missing and not (stop_event is not None and stop_event.is_set()):
            checked = self._run_bounded(
                lambda ch: self._check_channel_live(
                    ch,
                    allow_streamlink_fallback=False,
                    deadline=deadline,
                    stop_event=stop_event,
                ),
                missing,
                deadline=deadline,
                stop_event=stop_event,
            )
            for res in checked:
                fallback_map[res.channel_slug.lower()] = res

        ordered: list[ChannelInfo] = []
        for ch in channels:
            key = ch.channel_slug.lower()
            ordered.append(official_map.get(key) or fallback_map.get(key) or ch)
        return ordered

    # ------------------------------------------------------------------ canlı akış
    def get_stream_url(
        self,
        channel_slug: str,
        quality: str = "best",
        use_proxy: bool = True,
    ) -> StreamResult:
        if self._closed:
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug="",
                quality=quality,
                error="Uygulama kapanıyor.",
            )
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug="",
                quality=quality,
                error="Geçersiz Kick kanal adı.",
            )

        target_url = f"https://kick.com/{slug}"
        if use_proxy:
            with self._proxy_lock:
                if self._closed:
                    return StreamResult(
                        ok=False,
                        platform="kick",
                        channel_slug=slug,
                        quality=quality,
                        error="Uygulama kapanıyor.",
                    )
                proxy = self._live_proxies.get(slug)
                if proxy is None:
                    proxy = StreamlinkProxy()
                    self._live_proxies[slug] = proxy
            url, err = proxy.start(target_url, quality)
            if self._closed:
                with self._proxy_lock:
                    if self._live_proxies.get(slug) is proxy:
                        self._live_proxies.pop(slug, None)
                proxy.stop()
                return StreamResult(
                    ok=False,
                    platform="kick",
                    channel_slug=slug,
                    quality=quality,
                    error="Uygulama kapanıyor.",
                )
            if url:
                return StreamResult(
                    ok=True,
                    platform="kick",
                    channel_slug=slug,
                    url=url,
                    quality=quality,
                    is_vod=False,
                )
            if err and ("kapalı" in err or "bulunamadı" in err):
                return StreamResult(
                    ok=False,
                    platform="kick",
                    channel_slug=slug,
                    quality=quality,
                    error=err,
                )

        if self._closed:
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug=slug,
                quality=quality,
                error="Uygulama kapanıyor.",
            )
        direct_url, direct_err = StreamlinkProxy.get_direct_url(target_url, quality)
        if direct_url:
            return StreamResult(
                ok=True,
                platform="kick",
                channel_slug=slug,
                url=direct_url,
                quality=quality,
                is_vod=False,
                headers={"Referer": "https://kick.com/"},
            )
        return StreamResult(
            ok=False,
            platform="kick",
            channel_slug=slug,
            quality=quality,
            error=direct_err or "Yayın açılamadı.",
        )

    def stop_stream_proxy(self, channel_slug: str | None = None) -> None:
        """Belirli kanalın veya tüm Kick canlı Streamlink proxy'lerinin çalışmasını durdurur."""
        with self._proxy_lock:
            if channel_slug is None:
                proxies = list(self._live_proxies.values())
                self._live_proxies.clear()
            else:
                slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
                proxy = self._live_proxies.pop(slug, None)
                proxies = [proxy] if proxy is not None else []
        for proxy in proxies:
            proxy.stop()

    def is_stream_proxy_active(self, channel_slug: str) -> bool:
        """Kanalın Kick canlı proxy'si hâlâ veri akıtıyorsa True döner."""
        slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
        with self._proxy_lock:
            proxy = self._live_proxies.get(slug)
        return proxy is not None and proxy.is_streaming()

    def pause_stream_proxy(self, channel_slug: str | None = None) -> bool:
        """Arka plan Kick sekmesinin Streamlink alt sürecini duraklatır."""
        with self._proxy_lock:
            if channel_slug is None:
                proxies = list(self._live_proxies.values())
            else:
                slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
                proxy = self._live_proxies.get(slug)
                proxies = [proxy] if proxy is not None else []
        changed = False
        for proxy in proxies:
            if proxy.pause():
                changed = True
        return changed

    def resume_stream_proxy(self, channel_slug: str | None = None) -> bool:
        """Duraklatılmış Kick Streamlink alt sürecini yeniden başlatır."""
        with self._proxy_lock:
            if channel_slug is None:
                proxies = list(self._live_proxies.values())
            else:
                slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
                proxy = self._live_proxies.get(slug)
                proxies = [proxy] if proxy is not None else []
        changed = False
        for proxy in proxies:
            if proxy.resume():
                changed = True
        return changed

    def get_available_qualities(
        self,
        channel_slug: str = "",
        *,
        vod_url_or_id: str = "",
        raw_url: str = "",
    ) -> list[tuple[str, str]]:
        raw = (raw_url or "").strip()
        if raw.lower().startswith("https://") and ".m3u8" in raw.lower():
            hls_q = fetch_hls_master_qualities(raw, referrer="https://kick.com/")
            if hls_q:
                return hls_q

        slug = self.normalize_channel(channel_slug)
        if vod_url_or_id and not slug:
            ch_match = _VOD_CHANNEL_RE.search(vod_url_or_id)
            slug = ch_match.group(1).lower() if ch_match else ""

        if vod_url_or_id:
            target = (
                vod_url_or_id.split()[0]
                if vod_url_or_id.startswith("http")
                else f"https://kick.com/video/{vod_url_or_id.strip()}"
            )
            q_list = StreamlinkProxy.get_available_qualities(target)
            if q_list:
                return q_list

        if slug:
            q_list = StreamlinkProxy.get_available_qualities(f"https://kick.com/{slug}")
            if q_list:
                return q_list
            data = self._get_channel_v2(slug)
            if isinstance(data, dict):
                pb = str(data.get("playback_url") or "").strip()
                if pb.lower().startswith("https://"):
                    hls_q = fetch_hls_master_qualities(pb, referrer="https://kick.com/")
                    if hls_q:
                        return hls_q
        return []

    # ------------------------------------------------------------------ VOD
    def get_vods(
        self,
        channel_slug: str,
        limit: int = 20,
        linked_account: LinkedAccount | None = None,  # noqa: ARG002
        token_data: dict[str, Any] | None = None,  # noqa: ARG002
    ) -> list[VodInfo]:
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return []
        max_items = max(1, int(limit))
        data = self._http_get_json(f"https://kick.com/api/v2/channels/{quote(slug, safe='')}/videos")
        raw_list: list[Any]
        if isinstance(data, list):
            raw_list = data
        elif isinstance(data, dict) and isinstance(data.get("data"), list):
            raw_list = data["data"]
        else:
            return []

        vods: list[VodInfo] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            video_obj = item.get("video") if isinstance(item.get("video"), dict) else {}
            vod_uuid = str(video_obj.get("uuid") or item.get("uuid") or item.get("id") or "").strip()
            if not vod_uuid:
                continue
            raw_source = str(item.get("source") or video_obj.get("source") or "")
            url = (
                f"https://kick.com/{slug}/videos/{vod_uuid}"
                if _UUID_RE.fullmatch(vod_uuid)
                else (raw_source or f"https://kick.com/{slug}/videos/{vod_uuid}")
            )
            thumb_raw = item.get("thumbnail")
            if isinstance(thumb_raw, dict):
                thumb = thumb_raw.get("src") or thumb_raw.get("url")
            elif isinstance(thumb_raw, str):
                thumb = thumb_raw
            else:
                thumb = None
            try:
                views = int(item.get("views") or video_obj.get("views") or 0)
            except (TypeError, ValueError):
                views = 0

            cat_name = ""
            cats = item.get("categories") or video_obj.get("categories")
            if isinstance(cats, list) and cats and isinstance(cats[0], dict):
                cat_name = str(cats[0].get("name") or "").strip()
            elif isinstance(item.get("category"), dict):
                cat_name = str(item["category"].get("name") or "").strip()
            elif isinstance(item.get("category"), str):
                cat_name = item["category"].strip()

            extra: dict[str, Any] = {}
            if raw_source:
                extra["source"] = raw_source
            if cat_name:
                extra["category"] = cat_name

            vods.append(
                VodInfo(
                    platform="kick",
                    vod_id=vod_uuid,
                    channel_slug=slug,
                    title=str(item.get("session_title") or item.get("title") or vod_uuid),
                    url=url,
                    duration_seconds=_parse_kick_duration(item.get("duration") or video_obj.get("duration")),
                    thumbnail_url=str(thumb) if thumb else None,
                    published_at=str(item.get("created_at") or item.get("start_time") or ""),
                    viewer_count=views,
                    extra=extra,
                )
            )
            if len(vods) >= max_items:
                break
        return vods

    def _is_valid_m3u8(self, url: str) -> bool:
        body = self._http_get_bytes(url, timeout=8.0)
        return bool(body and body.lstrip().startswith(b"#EXTM3U"))

    def _find_direct_ivs(self, manifest_url: str) -> str | None:
        path = urlsplit(manifest_url or "").path
        match = _IVS_PATH_RE.search(path) or _IVS_ALT_RE.search(path)
        if not match:
            return None
        tail = match.group(1)
        candidates = [f"https://stream.kick.com/{tail}"]
        if tail.endswith("/kick-master.m3u8"):
            candidates.append("https://stream.kick.com/" + tail[:-16] + "master.m3u8")
        elif tail.endswith("/master.m3u8"):
            candidates.append("https://stream.kick.com/" + tail[:-11] + "kick-master.m3u8")
        for candidate in candidates:
            if self._is_valid_m3u8(candidate):
                return candidate
        return None

    def _wrap_with_vod_proxy(self, raw_url: str, quality: str) -> str:
        parsed = urlsplit(raw_url or "")
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme.lower() not in ("http", "https") or host in ("127.0.0.1", "localhost", "::1"):
            return raw_url
        proxy = VodPrefetchProxy(quality=quality, referrer="https://kick.com/")
        wrapped = proxy.wrap_url(raw_url, kind="m")
        evicted: list[VodPrefetchProxy] = []
        with self._proxy_lock:
            self._vod_proxies[wrapped] = proxy
            self._vod_proxies.move_to_end(wrapped)
            while len(self._vod_proxies) > _MAX_VOD_PROXIES:
                _, old_proxy = self._vod_proxies.popitem(last=False)
                evicted.append(old_proxy)
        for old_proxy in evicted:
            old_proxy.stop()
        return wrapped

    def stop_vod_proxy(self, wrapped_url: str | None = None) -> None:
        """Belirli VOD proxy'sini veya tüm VOD proxy'lerini kapatır."""
        with self._proxy_lock:
            if wrapped_url is None:
                proxies = list(self._vod_proxies.values())
                self._vod_proxies.clear()
            else:
                proxy = self._vod_proxies.pop(wrapped_url, None)
                proxies = [proxy] if proxy is not None else []
        for proxy in proxies:
            proxy.stop()

    def resolve_vod_url(
        self,
        vod_url_or_id: str,
        quality: str = "best",
        *,
        wrap_proxy: bool = True,
    ) -> StreamResult:
        raw_input = (vod_url_or_id or "").strip()
        ch_match = _VOD_CHANNEL_RE.search(raw_input)
        slug = ch_match.group(1).lower() if ch_match else ""

        if raw_input.startswith("http") and ".m3u8" in raw_input:
            final_url = self._wrap_with_vod_proxy(raw_input, quality) if wrap_proxy else raw_input
            return StreamResult(
                ok=True,
                platform="kick",
                channel_slug=slug,
                url=final_url,
                quality=quality,
                is_vod=True,
                headers={"Referer": "https://kick.com/", "raw_url": raw_input},
            )

        uuid_match = _UUID_RE.search(raw_input)
        if not uuid_match:
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug=slug,
                quality=quality,
                is_vod=True,
                error="Geçerli bir Kick VOD bağlantısı veya UUID girin.",
            )

        uid = uuid_match.group(0)
        canonical_url = f"https://kick.com/video/{uid}"
        playback_url = f"https://web.kick.com/api/v1/stream/{uid}/playback"
        payload = {
            "video_player": {
                "player": {
                    "player_name": "web",
                    "player_version": "web",
                    "player_software": "IVS Player",
                    "player_software_version": "1.56.1",
                },
                "mux_sdk": {"sdk_available": False},
                "pal_sdk": {"sdk_available": False, "nonce": ""},
                "datazoom_sdk": {"sdk_available": False},
                "google_ads_sdk": {"sdk_available": False},
            },
            "video_session": {
                "page_type": "video",
                "player_remote_played": False,
                "enable_sampling": False,
                "url_path": slug,
                "autoplay_behaviour": "auto",
                "play_muted": False,
                "viewer_connection_type": "",
            },
            "user_session": {
                "session_id": str(uuid.uuid4()),
                "player_device_id": str(uuid.uuid4()),
                "browser_lang": "en",
                "non_personalised_ads": False,
            },
        }

        resolved: str | None = None
        last_playback_info = "-"

        for page_type in ("video", "channel"):
            payload["video_session"]["page_type"] = page_type
            data: Any = None
            session = _get_curl_session()
            if session is not None:
                try:
                    resp = session.post(
                        playback_url,
                        json=payload,
                        timeout=12.0,
                        headers={
                            "Accept": "application/json",
                            "Origin": "https://kick.com",
                            "Referer": "https://kick.com/",
                            "x-app-platform": "web",
                        },
                    )
                    last_playback_info = f"{resp.status_code} {resp.text[:150]}"
                    if resp.status_code in (200, 201):
                        data = json_loads(resp.content)
                except Exception as exc:
                    last_playback_info = repr(exc)[:100]
            else:
                data = self._http_post_json(
                    playback_url,
                    payload,
                    timeout=12.0,
                    headers={"x-app-platform": "web"},
                )

            pb_map = data.get("playback_url") if isinstance(data, dict) else None
            if not isinstance(pb_map, dict):
                continue

            thumb = pb_map.get("thumbnail")
            if isinstance(thumb, str) and "/media/thumbnails/" in thumb:
                base = thumb.split("/media/thumbnails/", 1)[0]
                for manifest_name in ("master.m3u8", "kick-master.m3u8"):
                    candidate = f"{base}/media/hls/{manifest_name}"
                    if self._is_valid_m3u8(candidate):
                        resolved = candidate
                        break
            if resolved:
                break

            vod_session = pb_map.get("vod_session")
            if isinstance(vod_session, str) and vod_session.startswith("http"):
                session_data = self._http_get_json(vod_session, timeout=12.0)
                manifest = session_data.get("manifestUrl") if isinstance(session_data, dict) else None
                if isinstance(manifest, str) and manifest.startswith("http"):
                    direct = self._find_direct_ivs(manifest)
                    resolved = direct or manifest
                    break

            direct_vod = pb_map.get("vod") or pb_map.get("dvr")
            if isinstance(direct_vod, str) and direct_vod.startswith("http"):
                resolved = direct_vod
                break

        if not resolved:
            for endpoint in (
                f"https://kick.com/api/v1/video/{uid}",
                f"https://kick.com/api/v2/video/{uid}",
            ):
                data = self._http_get_json(endpoint, timeout=12.0)
                if isinstance(data, dict):
                    src = (
                        data.get("source")
                        or (data.get("livestream") or {}).get("source")
                        or (data.get("video") or {}).get("source")
                    )
                    if isinstance(src, str) and src.startswith("http"):
                        resolved = src
                        break

        errors: list[str] = []
        if not resolved:
            candidates = []
            if raw_input.startswith("http"):
                candidates.append(raw_input.split()[0])
            elif "kick.com/" in raw_input:
                candidates.append(f"https://{raw_input.split()[0]}")
            candidates.append(canonical_url)

            for candidate in candidates:
                url, err = StreamlinkProxy.get_direct_url(candidate, quality)
                if url:
                    resolved = url
                    break
                errors.append(f"{candidate} -> {(err or '')[-90:]}")

        if not resolved:
            detail = " | ".join(errors) or last_playback_info
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug=slug,
                quality=quality,
                is_vod=True,
                error=f"Kick VOD çözümlenemedi. Playback: {last_playback_info}. {detail[-300:]}",
            )

        final_url = self._wrap_with_vod_proxy(resolved, quality) if wrap_proxy else resolved
        return StreamResult(
            ok=True,
            platform="kick",
            channel_slug=slug,
            url=final_url,
            quality=quality,
            is_vod=True,
            headers={"Referer": "https://kick.com/", "raw_url": resolved},
        )

    def get_live_dvr_info(self, channel_slug: str) -> LiveDvrInfo:
        """Kick canlı yayınının aktif VOD (DVR) kaydını sorgular."""
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return LiveDvrInfo(
                available=False,
                platform="kick",
                channel_slug="",
                reason="Geçersiz Kick kanal adı.",
            )

        data = self._fetch_channel_data(slug, timeout=8.0)
        ls = data.get("livestream") if isinstance(data, dict) else None
        if not isinstance(ls, dict) or not ls.get("is_live", True):
            return LiveDvrInfo(
                available=False,
                platform="kick",
                channel_slug=slug,
                reason="Kanal şu an canlı değil.",
            )

        ls_id = ls.get("id")
        started_at = _iso_to_epoch(ls.get("start_time") or ls.get("created_at"))
        ls_video = ls.get("video") if isinstance(ls.get("video"), dict) else {}
        vod_uuid = str(ls_video.get("uuid") or "").strip()
        raw_source = str(ls.get("source") or ls_video.get("source") or "").strip()
        item_duration = _parse_kick_duration(ls.get("duration") or ls_video.get("duration"))

        videos_data = self._http_get_json(
            f"https://kick.com/api/v2/channels/{quote(slug, safe='')}/videos",
            timeout=8.0,
        )
        raw_list: list[Any]
        if isinstance(videos_data, list):
            raw_list = videos_data
        elif isinstance(videos_data, dict) and isinstance(videos_data.get("data"), list):
            raw_list = videos_data["data"]
        else:
            raw_list = []

        for item in raw_list[:3]:
            if not isinstance(item, dict):
                continue
            item_started = _iso_to_epoch(item.get("start_time") or item.get("created_at"))
            item_id = item.get("id")
            matched = (
                bool(item.get("is_live"))
                or (ls_id is not None and item_id is not None and str(item_id) == str(ls_id))
                or (
                    started_at is not None
                    and item_started is not None
                    and abs(item_started - started_at) <= 180.0
                )
            )
            if not matched:
                continue
            video_obj = item.get("video") if isinstance(item.get("video"), dict) else {}
            cand_uuid = str(video_obj.get("uuid") or item.get("uuid") or "").strip()
            if cand_uuid:
                vod_uuid = cand_uuid
            raw_source = str(item.get("source") or video_obj.get("source") or raw_source).strip()
            item_duration = max(
                item_duration,
                _parse_kick_duration(item.get("duration") or video_obj.get("duration")),
            )
            break

        elapsed = max(item_duration, (time.time() - started_at) if started_at else 0.0)
        has_valid_source = raw_source.startswith("http") and ".m3u8" in raw_source
        has_valid_uuid = bool(_UUID_RE.search(vod_uuid))
        if not has_valid_uuid and not has_valid_source:
            return LiveDvrInfo(
                available=False,
                platform="kick",
                channel_slug=slug,
                started_at_epoch=started_at,
                reason="Yayıncı geçmiş yayın kaydını (VOD) kapatmış veya aktif kayıt henüz oluşmadı.",
            )

        vod_url = raw_source if has_valid_source else f"https://kick.com/{slug}/videos/{vod_uuid}"
        return LiveDvrInfo(
            available=True,
            platform="kick",
            channel_slug=slug,
            vod_id=vod_uuid,
            vod_url=vod_url,
            started_at_epoch=started_at,
            duration_seconds=elapsed,
        )

    def resolve_live_dvr_url(
        self,
        dvr_info: LiveDvrInfo,
        quality: str = "best",
    ) -> StreamResult:
        """Aktif Kick canlı yayın VOD (DVR) kaydını yerel proxy üzerinden oynatılabilir URL'ye çözümler."""
        if not dvr_info.available or not (dvr_info.vod_url or dvr_info.vod_id):
            return StreamResult(
                ok=False,
                platform="kick",
                channel_slug=dvr_info.channel_slug,
                quality=quality,
                is_vod=False,
                is_live_dvr=True,
                error=dvr_info.reason or "Aktif Kick DVR kaydı bulunamadı.",
            )

        target = (dvr_info.vod_url or dvr_info.vod_id).strip()
        if target.startswith("http") and ".m3u8" in target:
            direct = self._find_direct_ivs(target)
            target = direct or target

        res = self.resolve_vod_url(target, quality=quality, wrap_proxy=True)
        if res.ok:
            return StreamResult(
                ok=True,
                platform="kick",
                channel_slug=dvr_info.channel_slug,
                url=res.url,
                quality=quality,
                is_vod=False,
                is_live_dvr=True,
                headers=dict(res.headers),
            )
        return StreamResult(
            ok=False,
            platform="kick",
            channel_slug=dvr_info.channel_slug,
            quality=quality,
            is_vod=False,
            is_live_dvr=True,
            error=res.error,
        )

    # ------------------------------------------------------------------ sohbet (Pusher canlı + VOD)
    def _get_pusher_url(self) -> str:
        with self._pusher_lock:
            cluster = self._pusher["cluster"]
            key = self._pusher["key"]
        return (
            f"wss://ws-{cluster}.pusher.com/app/{key}"
            "?protocol=7&client=pusher-js&version=8.4.0&flash=false"
        )

    def _refresh_pusher_config(self) -> bool:
        data = self._http_post_json(
            "https://web.kick.com/api/v1/realtime/connection",
            {
                "client": {"id": str(uuid.uuid4()), "type": "web"},
                "capabilities": {"accepted_providers": [{"provider": "pusher"}]},
            },
            timeout=12.0,
        )
        new_key = _deep_find_str(data, "app_key")
        new_cluster = _deep_find_str(data, "cluster")
        if not new_key:
            return False
        with self._pusher_lock:
            changed = new_key != self._pusher["key"] or bool(
                new_cluster and new_cluster != self._pusher["cluster"]
            )
            self._pusher["key"] = new_key
            if new_cluster:
                self._pusher["cluster"] = new_cluster
        return changed

    def _resolve_chatroom_id(self, slug: str, hint: str | None = None) -> int | None:
        if hint:
            try:
                val = int(hint)
                if val > 0:
                    return val
            except (TypeError, ValueError) as exc:
                _log.debug("Geçersiz chatroom hint değeri (%r): %s", hint, exc)
        data = self._fetch_channel_data(slug)
        if isinstance(data, dict):
            cid = (data.get("chatroom") or {}).get("id")
            try:
                if cid:
                    return int(cid)
            except (TypeError, ValueError) as exc:
                _log.debug("Geçersiz chatroom id (%r): %s", cid, exc)
        for endpoint in (
            f"https://kick.com/api/v2/channels/{quote(slug, safe='')}/chatroom",
            f"https://kick.com/api/v1/channels/{quote(slug, safe='')}",
        ):
            data = self._http_get_json(endpoint, timeout=12.0)
            if not isinstance(data, dict):
                continue
            cid = (data.get("chatroom") or {}).get("id") or (
                data.get("id") if endpoint.endswith("/chatroom") else None
            )
            try:
                if cid:
                    return int(cid)
            except (TypeError, ValueError):
                continue
        return None

    def _emit_status(self, on_status: Callable[[str], None] | None, text: str) -> None:
        if on_status is not None:
            try:
                on_status(text)
            except Exception as exc:
                _log.debug("Kick sohbet durum callback hatası: %s", exc)

    def _emit_delete(self, on_delete: Callable[[str], None] | None, target_id: str) -> None:
        if on_delete is not None and target_id:
            try:
                on_delete(target_id)
            except Exception as exc:
                _log.debug("Kick sohbet silme callback hatası: %s", exc)

    def _emit_event(self, on_event: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
        if on_event is not None and event:
            try:
                on_event(event)
            except Exception as exc:
                _log.debug("Kick sohbet olay callback hatası: %s", exc)

    def _fetch_initial_chat_overlays(
        self,
        slug: str,
        on_event: Callable[[dict[str, Any]], None],
        stop_event: threading.Event,
    ) -> None:
        if stop_event.is_set():
            return
        try:
            poll_data = self._http_get_json(
                f"https://kick.com/api/v2/channels/{quote(slug, safe='')}/polls",
                timeout=6.0,
            )
            poll = _parse_kick_poll(poll_data, slug)
            if poll is not None and not stop_event.is_set():
                self._emit_event(on_event, {"type": "poll_update", "poll": poll})
        except Exception as exc:
            _log.debug("Kick ilk anket sorgusu hatası (%s): %s", slug, exc)

        if stop_event.is_set():
            return
        try:
            ch_data = self._fetch_channel_data(slug, timeout=6.0)
            ch_id = ch_data.get("id") if isinstance(ch_data, dict) else None
            if ch_id and not stop_event.is_set():
                msgs_data = self._http_get_json(
                    f"https://kick.com/api/v2/channels/{ch_id}/messages",
                    timeout=6.0,
                )
                if isinstance(msgs_data, dict):
                    pinned_notice = _parse_kick_pinned_message(msgs_data, slug)
                    if pinned_notice is not None and not stop_event.is_set():
                        self._emit_event(on_event, {"type": "pinned_update", "notice": pinned_notice})
        except Exception as exc:
            _log.debug("Kick ilk sabit mesaj sorgusu hatası (%s): %s", slug, exc)

    def _live_chat_loop(
        self,
        slug: str,
        chatroom_hint: str | None,
        on_message: Callable[[ChatMessage], None],
        on_delete: Callable[[str], None] | None,
        on_status: Callable[[str], None] | None,
        stop_event: threading.Event,
        ws_lock: threading.Lock | None = None,
        ws_box: list[MiniWS | None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        backoff = 2.0
        cid: int | None = None
        initial_fetched = False

        while not stop_event.is_set():
            ws: MiniWS | None = None
            reason = "bağlantı koptu"
            key_error = False
            connected_since: float | None = None
            try:
                if cid is None:
                    self._emit_status(on_status, "Sohbet kimliği alınıyor...")
                    cid = self._resolve_chatroom_id(slug, chatroom_hint)
                if cid is None:
                    self._emit_status(
                        on_status,
                        "Sohbet kimliği alınamadı (Kick API erişimi engelli olabilir).",
                    )
                    stop_event.wait(60.0)
                    continue

                ws = MiniWS(self._get_pusher_url(), origin="https://kick.com", timeout=60.0)
                if ws_box is not None:
                    if ws_lock is not None:
                        with ws_lock:
                            ws_box[0] = ws
                    else:
                        ws_box[0] = ws
                last_rx = time.time()
                last_ping = last_rx

                while not stop_event.is_set():
                    if connected_since is not None and (time.monotonic() - connected_since) >= 60.0:
                        backoff = 2.0
                        connected_since = None

                    if not ws.ready(0.5):
                        now = time.time()
                        if now - last_rx > 100.0:
                            raise ConnectionError("sessiz bağlantı")
                        if now - last_rx > 30.0 and now - last_ping > 30.0:
                            ws.send(json.dumps({"event": "pusher:ping", "data": {}}))
                            last_ping = now
                        continue

                    raw_frame = ws.recv()
                    last_rx = time.time()
                    if not raw_frame:
                        continue

                    try:
                        msg = json_loads(raw_frame)
                        if not isinstance(msg, dict):
                            continue
                        event_name = str(msg.get("event") or "")
                    except Exception as exc:
                        _log.debug("Kick sohbet çerçevesi ayrıştırılamadı: %s", exc)
                        continue

                    if event_name == "pusher:connection_established":
                        ws.send(
                            json.dumps(
                                {
                                    "event": "pusher:subscribe",
                                    "data": {"auth": "", "channel": f"chatrooms.{cid}.v2"},
                                }
                            )
                        )
                    elif event_name == "pusher:error":
                        err_data = msg.get("data")
                        if isinstance(err_data, str):
                            try:
                                err_data = json_loads(err_data)
                            except Exception:
                                err_data = {}
                        code = err_data.get("code") if isinstance(err_data, dict) else None
                        if code in (4001, 4003):
                            raise _PusherKeyError(f"Pusher {code}")
                        raise ConnectionError(f"Pusher: {str(msg.get('data'))[:80]}")
                    elif event_name == "pusher:ping":
                        ws.send(json.dumps({"event": "pusher:pong", "data": {}}))
                    elif event_name == "pusher_internal:subscription_succeeded":
                        connected_since = time.monotonic()
                        self._emit_status(on_status, "Bağlandı")
                        if on_event is not None and not initial_fetched:
                            initial_fetched = True
                            threading.Thread(
                                target=self._fetch_initial_chat_overlays,
                                args=(slug, on_event, stop_event),
                                daemon=True,
                                name=f"ZenKickChatMeta-{slug}",
                            ).start()
                    elif event_name.endswith("ChatMessageEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            if not isinstance(body, dict):
                                continue
                            sender = body.get("sender") if isinstance(body.get("sender"), dict) else {}
                            identity = (
                                sender.get("identity") if isinstance(sender.get("identity"), dict) else {}
                            )
                            content = str(body.get("content") or "")
                            author = str(sender.get("username") or "?")
                            author_color = str(identity.get("color") or "#9BA4B5")
                            on_message(
                                ChatMessage(
                                    platform="kick",
                                    channel_slug=slug,
                                    message_id=str(body.get("id") or ""),
                                    author=author,
                                    content=content,
                                    timestamp=time.time(),
                                    author_color=author_color,
                                    badges=_format_badges(identity.get("badges")),
                                    emotes=_extract_emotes(content),
                                    raw={"user_id": str(sender.get("id") or ""), "event": event_name},
                                )
                            )
                            if (
                                on_event is not None
                                and str(body.get("type") or "").strip().lower() == "announcement"
                                and content.strip()
                            ):
                                ann_id = str(body.get("id") or "").strip() or f"kick_ann_{int(time.time() * 1000)}_{abs(hash((author, content)))}"
                                self._emit_event(
                                    on_event,
                                    {
                                        "type": "announcement",
                                        "notice": ChatNotice(
                                            platform="kick",
                                            channel_slug=slug,
                                            notice_id=ann_id,
                                            kind="announcement",
                                            author=author,
                                            content=content.strip(),
                                            author_color=author_color,
                                            accent_color="#53FC18",
                                            badges=_format_badges(identity.get("badges")),
                                            timestamp=time.time(),
                                        ),
                                    },
                                )
                        except Exception as exc:
                            _log.debug("Kick sohbet mesajı işlenemedi: %s", exc)
                    elif event_name.endswith("PollUpdateEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            poll = _parse_kick_poll(body, slug)
                            if poll is not None:
                                self._emit_event(on_event, {"type": "poll_update", "poll": poll})
                        except Exception as exc:
                            _log.debug("Kick anket olayı işlenemedi: %s", exc)
                    elif event_name.endswith("PollDeleteEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            pid = ""
                            if isinstance(body, dict):
                                pid = str(
                                    body.get("poll_id")
                                    or (body.get("poll") or {}).get("id")
                                    or ""
                                ).strip()
                            self._emit_event(on_event, {"type": "poll_delete", "poll_id": pid})
                        except Exception as exc:
                            _log.debug("Kick anket silme olayı işlenemedi: %s", exc)
                    elif event_name.endswith("PinnedMessageCreatedEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            pinned = _parse_kick_pinned_message(body, slug)
                            if pinned is not None:
                                self._emit_event(on_event, {"type": "pinned_update", "notice": pinned})
                        except Exception as exc:
                            _log.debug("Kick sabit mesaj olayı işlenemedi: %s", exc)
                    elif event_name.endswith("PinnedMessageDeletedEvent"):
                        self._emit_event(on_event, {"type": "pinned_delete", "notice_id": ""})
                    elif event_name.endswith("MessageDeletedEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            if isinstance(body, dict):
                                mid = (body.get("message") or {}).get("id")
                                if mid:
                                    self._emit_delete(on_delete, str(mid))
                        except Exception as exc:
                            _log.debug("Kick silme olayı işlenemedi: %s", exc)
                    elif event_name.endswith("UserBannedEvent"):
                        try:
                            body = json_loads(msg.get("data") or "{}")
                            if isinstance(body, dict):
                                uid = (body.get("user") or {}).get("id")
                                if uid is not None:
                                    self._emit_delete(on_delete, f"user:{uid}")
                        except Exception as exc:
                            _log.debug("Kick yasaklama olayı işlenemedi: %s", exc)
            except _PusherKeyError as exc:
                reason = str(exc)[:80]
                key_error = True
            except Exception as exc:
                reason = (str(exc) or exc.__class__.__name__)[:80]
            finally:
                if ws_box is not None:
                    if ws_lock is not None:
                        with ws_lock:
                            ws_box[0] = None
                    else:
                        ws_box[0] = None
                if ws is not None:
                    ws.close()

            if stop_event.is_set():
                break
            if key_error:
                self._emit_status(on_status, "Pusher anahtarı yenileniyor...")
                self._refresh_pusher_config()
            else:
                self._emit_status(on_status, f"Bağlantı koptu, yeniden deneniyor... ({reason})")
            stop_event.wait(backoff)
            backoff = min(backoff * 2.0, 30.0)

    def _vod_chat_loop(
        self,
        slug: str,
        vod_info: VodInfo,
        pos_box: list[float | None],
        pos_lock: threading.Lock,
        on_message: Callable[[ChatMessage], None],
        on_status: Callable[[str], None] | None,
        stop_event: threading.Event,
    ) -> None:
        uid_match = _UUID_RE.search(vod_info.vod_id or vod_info.url)
        uid = uid_match.group(0) if uid_match else (vod_info.vod_id or "").strip()
        if not uid:
            self._emit_status(on_status, "VOD kimliği bulunamadı.")
            return

        video_data: dict[str, Any] = {}
        for endpoint in (
            f"https://kick.com/api/v1/video/{uid}",
            f"https://kick.com/api/v2/video/{uid}",
        ):
            fetched = self._http_get_json(endpoint, timeout=12.0)
            if isinstance(fetched, dict) and fetched:
                video_data = fetched
                break

        ls = video_data.get("livestream") if isinstance(video_data.get("livestream"), dict) else {}
        start_epoch: float | None = None
        for candidate in (ls.get("start_time"), ls.get("created_at"), video_data.get("created_at")):
            start_epoch = _iso_to_epoch(candidate)
            if start_epoch:
                break
        if not start_epoch:
            try:
                ms = int(uid.replace("-", "")[:12], 16) / 1000.0
                if 1577836800.0 < ms < 4102444800.0:
                    start_epoch = ms
            except Exception:
                start_epoch = None

        resolved_slug = slug or str((ls.get("channel") or {}).get("slug") or "").lower()
        cid = ls.get("channel_id") or (ls.get("channel") or {}).get("id")
        if not cid and resolved_slug:
            ch_data = self._fetch_channel_data(resolved_slug)
            if isinstance(ch_data, dict):
                cid = ch_data.get("id")

        if not start_epoch or not cid:
            self._emit_status(on_status, "Bu VOD için sohbet geçmişi alınamadı.")
            return

        self._emit_status(on_status, "VOD sohbet tekrarı aktif")
        seen: OrderedDict[str, None] = OrderedDict()
        heap: list[tuple[float, int, dict[str, Any]]] = []
        seq = 0
        fetched_until: float | None = None
        last_target: float | None = None

        while not stop_event.is_set():
            try:
                with pos_lock:
                    pos_sec = pos_box[0]
                if pos_sec is None:
                    stop_event.wait(0.5)
                    continue

                target = start_epoch + float(pos_sec)
                if last_target is None or target < (last_target - 1.0) or (target - last_target) > 30.0:
                    heap.clear()
                    seen.clear()
                    fetched_until = target
                    if last_target is not None:
                        on_message(
                            ChatMessage(
                                platform="kick",
                                channel_slug=resolved_slug,
                                message_id="",
                                author="",
                                content="",
                                timestamp=target,
                                is_system=True,
                                raw={"event": "clear"},
                            )
                        )
                last_target = target

                assert fetched_until is not None
                for _ in range(6):
                    if fetched_until >= target + 20.0 or stop_event.is_set():
                        break
                    iso_ts = quote(_epoch_to_iso(fetched_until), safe="")
                    data = self._http_get_json(
                        f"https://kick.com/api/v2/channels/{cid}/messages?start_time={iso_ts}",
                        timeout=12.0,
                    )
                    if data is None:
                        stop_event.wait(3.0)
                        break
                    body = data.get("data", data) if isinstance(data, dict) else {}
                    msgs = body.get("messages") if isinstance(body, dict) else None
                    newest = fetched_until
                    for raw_msg in msgs or ():
                        if not isinstance(raw_msg, dict):
                            continue
                        msg_ts = _iso_to_epoch(raw_msg.get("created_at"))
                        mid = str(raw_msg.get("id") or "")
                        if msg_ts is None or mid in seen:
                            continue
                        newest = max(newest, msg_ts)
                        seen[mid] = None
                        seq += 1
                        heapq.heappush(heap, (msg_ts, seq, raw_msg))
                    fetched_until = newest + 0.001 if newest > fetched_until else fetched_until + 2.0

                if len(seen) > 5000:
                    for _ in range(2500):
                        seen.popitem(last=False)

                while heap and heap[0][0] <= target and not stop_event.is_set():
                    msg_ts, _, raw_msg = heapq.heappop(heap)
                    content = str(raw_msg.get("content") or "")
                    if not content:
                        continue
                    sender = raw_msg.get("sender") if isinstance(raw_msg.get("sender"), dict) else {}
                    identity = sender.get("identity") if isinstance(sender.get("identity"), dict) else {}
                    on_message(
                        ChatMessage(
                            platform="kick",
                            channel_slug=resolved_slug,
                            message_id=str(raw_msg.get("id") or ""),
                            author=str(sender.get("username") or "?"),
                            content=content,
                            timestamp=msg_ts,
                            author_color=str(identity.get("color") or "#9BA4B5"),
                            badges=_format_badges(identity.get("badges")),
                            emotes=_extract_emotes(content),
                            raw={"user_id": str(sender.get("id") or ""), "vod": True},
                        )
                    )

                stop_event.wait(0.5)
            except Exception as exc:
                _log.warning("Kick VOD sohbet döngüsü geçici hatası (%s): %s", resolved_slug, exc)
                stop_event.wait(3.0)

    def connect_chat(
        self,
        channel: ChannelInfo,
        on_message: Callable[[ChatMessage], None],
        on_status: Callable[[str], None] | None = None,
        stop_event: threading.Event | None = None,
        on_delete: Callable[[str], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        vod_info: VodInfo | None = None,
        token_data: dict[str, Any] | None = None,  # noqa: ARG002
    ) -> ChatHandle:
        ev = stop_event if stop_event is not None else threading.Event()
        if isinstance(channel, ChannelInfo):
            slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.lower()
            chatroom_hint = channel.chatroom_id
        else:
            slug = self.normalize_channel(str(channel))
            chatroom_hint = None

        if vod_info is not None:
            pos_lock = threading.Lock()
            pos_box: list[float | None] = [None]

            def _update_pos(pos_sec: float) -> None:
                with pos_lock:
                    pos_box[0] = max(0.0, float(pos_sec))

            thread = threading.Thread(
                target=self._vod_chat_loop,
                args=(slug, vod_info, pos_box, pos_lock, on_message, on_status, ev),
                daemon=True,
                name=f"ZenKickVodChat-{slug}",
            )
            thread.start()
            return ChatHandle(ev, thread, on_vod_time=_update_pos)

        if not slug:
            ev.set()
            self._emit_status(on_status, "Geçersiz kanal adı.")
            return ChatHandle(ev)

        ws_lock = threading.Lock()
        ws_box: list[MiniWS | None] = [None]

        def _close_ws_on_stop() -> None:
            with ws_lock:
                ws = ws_box[0]
            if ws is not None:
                ws.close()

        thread = threading.Thread(
            target=self._live_chat_loop,
            args=(slug, chatroom_hint, on_message, on_delete, on_status, ev, ws_lock, ws_box, on_event),
            daemon=True,
            name=f"ZenKickChat-{slug}",
        )
        thread.start()
        return ChatHandle(ev, thread, on_stop=_close_ws_on_stop)

    def can_send_chat(self, linked_account: LinkedAccount | None) -> bool:
        """Kick OAuth hesabı geçerli ve `chat:write` iznine sahipse True döner."""
        if linked_account is None:
            return False
        if linked_account.link_method != "oauth":
            return False
        token = (linked_account.access_token or "").strip()
        if not token:
            return False
        if linked_account.expires_at is not None and linked_account.expires_at <= time.time():
            return False
        scopes = {s.strip().lower() for s in linked_account.scopes}
        return "chat:write" in scopes

    def resolve_broadcaster_user_id(
        self,
        channel: ChannelInfo,
        access_token: str = "",
    ) -> int | None:
        """Kick kanalının yayıncı (broadcaster) kullanıcı kimliğini çözümler."""
        for key in ("broadcaster_user_id", "user_id"):
            raw = channel.extra.get(key)
            if raw:
                try:
                    val = int(raw)
                    if val > 0:
                        return val
                except (TypeError, ValueError) as exc:
                    _log.debug("Geçersiz channel.extra.%s (%r): %s", key, raw, exc)

        slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.strip().lower()
        if slug:
            data = self._fetch_channel_data(slug)
            if isinstance(data, dict):
                user_obj = data.get("user") if isinstance(data.get("user"), dict) else {}
                for candidate in (data.get("user_id"), user_obj.get("id")):
                    try:
                        if candidate:
                            val = int(candidate)
                            if val > 0:
                                return val
                    except (TypeError, ValueError) as exc:
                        _log.debug("Kick v2 user_id ayrıştırılamadı: %s", exc)

        if access_token and slug:
            status, payload, _ = http_request_json(
                f"https://api.kick.com/public/v1/channels?slug={quote(slug, safe='')}",
                method="GET",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=8.0,
            )
            if status == 200 and isinstance(payload, dict):
                items = payload.get("data")
                first = items[0] if isinstance(items, list) and items else (items if isinstance(items, dict) else {})
                if isinstance(first, dict):
                    try:
                        val = int(first.get("broadcaster_user_id") or first.get("user_id") or 0)
                        if val > 0:
                            return val
                    except (TypeError, ValueError) as exc:
                        _log.debug("Kick broadcaster_user_id ayrıştırılamadı: %s", exc)
        return None

    def resolve_emote_channel_id(self, channel: ChannelInfo) -> str:
        uid = self.resolve_broadcaster_user_id(channel)
        return str(uid) if uid else str(channel.platform_channel_id or "").strip()

    def send_chat_message(
        self,
        channel: ChannelInfo,
        message: str,
        linked_account: LinkedAccount | None = None,
        *,
        chat_handle: Any = None,  # noqa: ARG002
    ) -> tuple[bool, str]:
        """Kick resmi Public API (/public/v1/chat) üzerinden sohbete mesaj gönderir."""
        if not self.can_send_chat(linked_account):
            return False, "Sohbete yazmak için Profil > Bağlı Hesaplar'dan hesabınızı OAuth ile bağlayın."

        clean = (message or "").replace("\r", " ").replace("\n", " ").strip()
        if not clean:
            return False, "Boş mesaj gönderilemez."
        if len(clean) > 500:
            return False, "Mesaj en fazla 500 karakter olabilir."

        assert linked_account is not None
        token = linked_account.access_token.strip()
        broadcaster_id = self.resolve_broadcaster_user_id(channel, access_token=token)
        if broadcaster_id is None:
            return False, "Kick yayıncı kimliği alınamadı."

        status, resp_data, raw = http_request_json(
            "https://api.kick.com/public/v1/chat",
            method="POST",
            headers={"Authorization": f"Bearer {token}"},
            json_data={
                "broadcaster_user_id": broadcaster_id,
                "content": clean,
                "type": "user",
            },
            timeout=10.0,
        )
        if status in (200, 201, 204):
            return True, ""
        if status == 401:
            return False, "Kick OAuth oturumunuzun süresi dolmuş. Lütfen hesabınızı yeniden bağlayın."
        if status == 403:
            return False, "Kick sohbet yazma izni (chat:write) reddedildi."
        detail = ""
        if isinstance(resp_data, dict):
            detail = str(resp_data.get("message") or resp_data.get("error") or "").strip()
        return False, detail or (raw[:120] if raw else f"Kick mesaj gönderilemedi (HTTP {status}).")

    def send_chat_message_with_session(
        self,
        channel: ChannelInfo,
        message: str,
        session_token: str,
    ) -> tuple[bool, str]:
        """OAuth olmadan kayıtlı Kick web `session_token` çerezi ile sohbete mesaj gönderir."""
        tok = (session_token or "").strip().strip('"').strip("'")
        if tok.startswith("session_token="):
            tok = tok[len("session_token="):].strip().strip('"').strip("'")
        if not tok:
            return False, "Kick oturum anahtarı bağlı değil. Ayarlar'dan bağlayın."

        clean = (message or "").replace("\r", " ").replace("\n", " ").strip()
        if not clean:
            return False, "Boş mesaj gönderilemez."
        if len(clean) > 500:
            return False, "Mesaj en fazla 500 karakter olabilir."

        slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.strip().lower()
        chatroom_id = self._resolve_chatroom_id(slug, channel.chatroom_id)
        if chatroom_id is None:
            return False, "Kick sohbet odası kimliği alınamadı."

        bearer_tok = unquote(tok)
        cookie_tok = tok
        url = f"https://kick.com/api/v2/messages/send/{chatroom_id}"
        payload = {"content": clean, "type": "message"}
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://kick.com",
            "Referer": "https://kick.com/",
            "Authorization": f"Bearer {bearer_tok}",
            "Cookie": f"session_token={cookie_tok}",
        }

        status = 0
        resp_data: Any = None
        raw = ""
        session = _get_curl_session()
        if session is not None:
            try:
                resp = session.post(url, json=payload, headers=headers, timeout=10.0)
                status = int(resp.status_code)
                if status == 419:
                    csrf_resp = session.get(
                        "https://kick.com/sanctum/csrf-cookie",
                        headers={"Referer": "https://kick.com/", "Cookie": f"session_token={cookie_tok}"},
                        timeout=6.0,
                    )
                    _ = csrf_resp.status_code
                    xsrf = str(session.cookies.get("XSRF-TOKEN") or "").strip()
                    retry_headers = dict(headers)
                    if xsrf:
                        retry_headers["X-XSRF-TOKEN"] = unquote(xsrf)
                        retry_headers["Cookie"] = f"session_token={cookie_tok}; XSRF-TOKEN={xsrf}"
                    resp = session.post(url, json=payload, headers=retry_headers, timeout=10.0)
                    status = int(resp.status_code)
                raw = resp.text or ""
                if resp.content:
                    try:
                        resp_data = json_loads(resp.content)
                    except Exception:
                        resp_data = None
            except Exception as exc:
                _log.debug("Kick session chat POST hatası (%s): %s", slug, exc)
                return False, f"Mesaj gönderilemedi: {str(exc)[:80]}"
        else:
            status, resp_data, raw = http_request_json(
                url,
                method="POST",
                headers=headers,
                json_data=payload,
                timeout=10.0,
            )

        if status in (200, 201, 204):
            return True, ""
        if status in (401, 403):
            return False, "Kick oturum anahtarınız geçersiz veya süresi dolmuş. Ayarlar'dan güncelleyin."
        if status == 429:
            return False, "Çok hızlı mesaj gönderiyorsunuz, lütfen biraz bekleyin."
        detail = ""
        if isinstance(resp_data, dict):
            detail = str(resp_data.get("message") or resp_data.get("error") or "").strip()
        return False, detail or (raw[:120] if raw else f"Kick mesaj gönderilemedi (HTTP {status}).")

    def close(self) -> None:
        """Sağlayıcıya bağlı tüm canlı ve VOD proxy süreçleri ile iş parçacığı havuzunu temizler."""
        with self._pool_lock:
            self._closed = True
            pool = self._poll_pool
            self._poll_pool = None
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:
                _log.debug("Kick havuzu kapatma hatası: %s", exc)
        self.stop_stream_proxy()
        self.stop_vod_proxy()
