"""Twitch yayın platformu sağlayıcısı (Helix + GQL, Streamlink, reklam azaltma, IRC WebSocket)."""

from __future__ import annotations

import heapq
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime
from typing import Any

from auth.oauth_server import (
    get_shared_httpx_client,
    http_request_json,
    json_dumps_bytes,
    json_loads,
)
from auth.platform_oauth import TwitchOAuthManager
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

PUBLIC_GQL_CLIENT_ID: str = "kimne78kx3ncx6brgo4mv6wki5h1ko"
GQL_URL: str = "https://gql.twitch.tv/gql"
HELIX_BASE: str = "https://api.twitch.tv/helix"
IRC_WS_URL: str = "wss://irc-ws.chat.twitch.tv:443"

_MAX_VOD_PROXIES = 8
_GQL_VOD_COMMENTS_HASH = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"
_TWITCH_DURATION_RE = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)
_TWITCH_VOD_ID_RE = re.compile(r"(?:videos/|v)(\d+)|\b(\d{6,15})\b", re.IGNORECASE)
_ACTION_RE = re.compile(r"^\x01ACTION (.*)\x01$")
_IRC_PREFIX_USER_RE = re.compile(r"^:([^!@\s]+)")

_TWITCH_ANNOUNCEMENT_COLORS: dict[str, str] = {
    "PRIMARY": "#9146FF",
    "PURPLE": "#9146FF",
    "BLUE": "#3B82F6",
    "GREEN": "#22C55E",
    "ORANGE": "#F97316",
}

_GQL_CHANNEL_CHAT_STATE_QUERY = (
    "query($login: String!) {"
    "  user(login: $login) {"
    "    id"
    "    viewablePoll {"
    "      id title status remainingDurationMilliseconds durationSeconds startedAt endedAt totalVoters"
    "      choices { id title totalVoters votes { total } }"
    "    }"
    "  }"
    "  channel(name: $login) {"
    "    id"
    "    pinnedChatMessages {"
    "      edges {"
    "        node {"
    "          id type"
    "          pinnedBy { displayName }"
    "          pinnedMessage {"
    "            id"
    "            sender { displayName chatColor }"
    "            content { text }"
    "          }"
    "        }"
    "      }"
    "    }"
    "  }"
    "}"
)

_GQL_CHANNEL_EMOTES_QUERY = (
    "query($login: String!) {"
    "  user(login: $login) {"
    "    id"
    "    subscriptionProducts { id emotes { id token assetType } }"
    "    channel { localEmoteSets { id emotes { id token assetType } } }"
    "  }"
    "  emoteSet(id: \"0\") {"
    "    id"
    "    emotes { id token assetType }"
    "  }"
    "}"
)

_GQL_CHANNEL_QUERY = (
    "query($login: String!) {"
    "  user(login: $login) {"
    "    id login displayName profileImageURL(width: 150)"
    "    stream {"
    "      id title viewersCount createdAt type"
    "      previewImageURL(width: 640, height: 360)"
    "      game { name }"
    "    }"
    "  }"
    "}"
)
_GQL_VODS_QUERY = (
    "query($login: String!, $first: Int!) {"
    "  user(login: $login) {"
    "    displayName"
    "    profileImageURL(width: 70)"
    "    roles { isPartner }"
    "    videos(first: $first, type: ARCHIVE, sort: TIME) {"
    "      edges {"
    "        node {"
    "          id title lengthSeconds"
    "          previewThumbnailURL(width: 640, height: 360)"
    "          publishedAt viewCount"
    "          game { name boxArtURL(width: 72, height: 96) }"
    "        }"
    "      }"
    "    }"
    "  }"
    "}"
)
_GQL_LIVE_DVR_QUERY = (
    "query($login: String!) {"
    "  user(login: $login) {"
    "    stream {"
    "      id"
    "      createdAt"
    "      archiveVideo {"
    "        id"
    "        lengthSeconds"
    "        publishedAt"
    "        status"
    "      }"
    "    }"
    "    videos(first: 2, type: ARCHIVE, sort: TIME) {"
    "      edges {"
    "        node {"
    "          id"
    "          lengthSeconds"
    "          publishedAt"
    "          createdAt"
    "          status"
    "        }"
    "      }"
    "    }"
    "  }"
    "}"
)


# twitch.tv "Takip Edilenler" sayfasının kullandığı kayıtlı sorgu; el yazısı sorgu listeyi boş döndürebilir
_GQL_CHANNEL_FOLLOWS_HASH: str = "eecf815273d3d949e5cf0085cc5084cd8a1b5b7b6f7990cf43cb0beadf546907"

_GQL_FOLLOWED_QUERY = (
    "query($limit: Int!, $cursor: Cursor) {"
    "  currentUser {"
    "    id login"
    "    follows(first: $limit, after: $cursor) {"
    "      edges {"
    "        cursor"
    "        node {"
    "          id login displayName profileImageURL(width: 150)"
    "          stream {"
    "            id title viewersCount createdAt"
    "            previewImageURL(width: 640, height: 360)"
    "            game { name }"
    "          }"
    "        }"
    "      }"
    "      pageInfo { hasNextPage }"
    "    }"
    "  }"
    "}"
)


def _parse_twitch_gql_emotes(
    payload: Any,
    *,
    is_light: bool = False,
) -> dict[str, list[ChatEmoteItem]]:
    """Twitch GQL kanal ve genel emote yanıtını ayrıştırır."""
    out: dict[str, list[ChatEmoteItem]] = {"channel": [], "global": [], "emojis": []}
    if not isinstance(payload, dict):
        return out

    data_obj = payload.get("data") if isinstance(payload.get("data"), dict) else None
    user_obj = data_obj.get("user") if isinstance(data_obj, dict) else payload
    global_set = data_obj.get("emoteSet") if isinstance(data_obj, dict) else None
    if not isinstance(user_obj, dict) and not isinstance(global_set, dict):
        return out

    variant = "light" if is_light else "dark"
    seen_channel: set[tuple[str, str]] = set()
    seen_global: set[tuple[str, str]] = set()
    channel_items: list[ChatEmoteItem] = []
    global_items: list[ChatEmoteItem] = []

    def _collect(
        emote_list: Any,
        *,
        target: list[ChatEmoteItem],
        seen: set[tuple[str, str]],
        source: str,
        sub_only: bool,
    ) -> None:
        if not isinstance(emote_list, list):
            return
        for em in emote_list:
            if not isinstance(em, dict):
                continue
            eid = str(em.get("id") or "").strip()
            token = str(em.get("token") or "").strip()
            if not eid or not token:
                continue
            dedup_key = (eid, token)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            target.append(
                ChatEmoteItem(
                    name=token,
                    insert_text=token,
                    image_url=f"https://static-cdn.jtvnw.net/emoticons/v2/{eid}/default/{variant}/2.0",
                    source=source,
                    emote_id=eid,
                    subscribers_only=sub_only,
                )
            )

    if isinstance(user_obj, dict):
        ch_obj = user_obj.get("channel")
        if isinstance(ch_obj, dict):
            local_sets = ch_obj.get("localEmoteSets")
            if isinstance(local_sets, list):
                for lset in local_sets:
                    if isinstance(lset, dict):
                        _collect(
                            lset.get("emotes"),
                            target=channel_items,
                            seen=seen_channel,
                            source="channel",
                            sub_only=False,
                        )

        sub_products = user_obj.get("subscriptionProducts")
        if isinstance(sub_products, list):
            for prod in sub_products:
                if isinstance(prod, dict):
                    _collect(
                        prod.get("emotes"),
                        target=channel_items,
                        seen=seen_channel,
                        source="channel",
                        sub_only=True,
                    )

    if isinstance(global_set, dict):
        _collect(
            global_set.get("emotes"),
            target=global_items,
            seen=seen_global,
            source="global",
            sub_only=False,
        )

    out["channel"] = channel_items
    out["global"] = global_items
    return out


def _clean_twitch_auth_token(raw: str) -> str:
    """Twitch auth-token çerez/OAuth ön eklerini ve tırnakları temizler."""
    tok = (raw or "").strip().strip('"').strip("'")
    low = tok.lower()
    for prefix in ("auth-token=", "oauth:", "oauth ", "bearer "):
        if low.startswith(prefix):
            tok = tok[len(prefix):].strip().strip('"').strip("'")
            low = tok.lower()
    return tok


def _unescape_irc_tag(value: str) -> str:
    out: list[str] = []
    i = 0
    length = len(value)
    escapes = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}
    while i < length:
        ch = value[i]
        if ch == "\\" and i + 1 < length:
            out.append(escapes.get(value[i + 1], value[i + 1]))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_irc_line(line: str) -> tuple[dict[str, str], str, str, list[str]]:
    """IRCv3 satırını (tags, prefix, command, params) olarak ayrıştırır."""
    tags: dict[str, str] = {}
    rest = line
    if rest.startswith("@"):
        tag_part, _, rest = rest[1:].partition(" ")
        for item in tag_part.split(";"):
            if not item:
                continue
            key, eq, val = item.partition("=")
            tags[key] = _unescape_irc_tag(val) if eq else ""

    prefix = ""
    if rest.startswith(":"):
        prefix, _, rest = rest[1:].partition(" ")

    trailing = ""
    if " :" in rest:
        head, _, trailing = rest.partition(" :")
        parts = head.split()
        parts.append(trailing)
    else:
        parts = rest.split()

    if not parts:
        return tags, prefix, "", []
    return tags, prefix, parts[0].upper(), parts[1:]


def _parse_twitch_duration(raw: str) -> float:
    text = (raw or "").strip()
    if not text:
        return 0.0
    match = _TWITCH_DURATION_RE.fullmatch(text)
    if not match:
        return 0.0
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    return float(hours * 3600 + minutes * 60 + seconds)


def _parse_irc_badges(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    badges: list[str] = []
    for entry in raw.split(","):
        name_part, _, ver_part = entry.partition("/")
        name = name_part.strip()
        ver = ver_part.strip()
        if not name:
            continue
        if name == "subscriber" and ver:
            badges.append(f"subscriber:{ver}")
        else:
            badges.append(name)
    return tuple(badges)


def _parse_irc_emotes(raw: str) -> tuple[dict[str, Any], ...]:
    if not raw:
        return ()
    emotes: list[dict[str, Any]] = []
    for entry in raw.split("/"):
        eid, sep, pos_str = entry.partition(":")
        if not sep or not eid:
            continue
        positions: list[str] = [p for p in pos_str.split(",") if p]
        emotes.append({"id": eid, "positions": positions})
    return tuple(emotes)


def _format_thumb(raw: str | None) -> str | None:
    if not raw:
        return None
    return (
        raw.replace("%{width}", "640")
        .replace("%{height}", "360")
        .replace("{width}", "640")
        .replace("{height}", "360")
    )


def _sanitize_irc_value(value: str) -> str:
    """IRC komut enjeksiyonunu önlemek için CR/LF karakterlerini temizler."""
    return (value or "").replace("\r", "").replace("\n", "")


def _send_irc(ws: MiniWS, line: str) -> None:
    """Satır sonu karakterlerinden arındırılmış tek bir IRC komutu gönderir."""
    cleaned = _sanitize_irc_value(line)
    if cleaned:
        ws.send(cleaned)


def _chunked(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def _iso_to_epoch(raw: Any) -> float | None:
    if not raw:
        return None
    try:
        text = str(raw).strip().replace("Z", "+00:00")
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return None


def _parse_irc_announcement(
    tags: dict[str, str],
    params: list[str],
    slug: str,
) -> ChatNotice | None:
    """Twitch IRC USERNOTICE satırından kanal duyurusunu (`msg-id=announcement`) ayrıştırır."""
    if tags.get("msg-id", "").strip().lower() != "announcement":
        return None
    content = (params[1] if len(params) >= 2 else "").strip() or tags.get("system-msg", "").strip()
    if not content:
        return None
    author = (tags.get("display-name") or tags.get("login") or "?").strip() or "?"
    author_color = (tags.get("color") or "#9146FF").strip() or "#9146FF"
    param_color = tags.get("msg-param-color", "PRIMARY").strip().upper()
    accent_color = _TWITCH_ANNOUNCEMENT_COLORS.get(param_color, "#9146FF")
    sent_ms = tags.get("tmi-sent-ts")
    try:
        ts = int(sent_ms) / 1000.0 if sent_ms else time.time()
    except ValueError:
        ts = time.time()
    notice_id = (tags.get("id") or "").strip() or f"tw_ann_{int(ts * 1000)}_{abs(hash((author, content)))}"
    return ChatNotice(
        platform="twitch",
        channel_slug=slug,
        notice_id=notice_id,
        kind="announcement",
        author=author,
        content=content,
        author_color=author_color,
        accent_color=accent_color,
        badges=_parse_irc_badges(tags.get("badges", "")),
        timestamp=ts,
    )


def _parse_gql_poll_and_pinned(
    payload: dict[str, Any],
    slug: str,
) -> tuple[ChatPoll | None, ChatNotice | None]:
    """Twitch public GQL yanıtından aktif anketi ve sabitlenmiş sohbet mesajını çıkarır."""
    if not isinstance(payload, dict):
        return None, None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None, None

    poll_result: ChatPoll | None = None
    user_obj = data.get("user") if isinstance(data.get("user"), dict) else None
    poll_obj = user_obj.get("viewablePoll") if isinstance(user_obj, dict) else None
    if isinstance(poll_obj, dict):
        title = str(poll_obj.get("title") or "").strip()
        if title:
            options: list[ChatPollOption] = []
            for idx, ch in enumerate(poll_obj.get("choices") or ()):
                if not isinstance(ch, dict):
                    continue
                label = str(ch.get("title") or "").strip()
                if not label:
                    continue
                votes_obj = ch.get("votes") if isinstance(ch.get("votes"), dict) else {}
                raw_votes = votes_obj.get("total")
                if raw_votes is None:
                    raw_votes = ch.get("totalVoters")
                try:
                    votes = max(0, int(raw_votes or 0))
                except (TypeError, ValueError):
                    votes = 0
                opt_id = str(ch.get("id") or idx)
                options.append(ChatPollOption(option_id=opt_id, label=label, votes=votes))

            try:
                raw_total = int(poll_obj.get("totalVoters") or 0)
            except (TypeError, ValueError):
                raw_total = 0
            total_votes = max(sum(o.votes for o in options), raw_total)

            rem_ms = poll_obj.get("remainingDurationMilliseconds")
            remaining_seconds: int | None = None
            if rem_ms is not None:
                try:
                    remaining_seconds = max(0, int(rem_ms) // 1000)
                except (TypeError, ValueError):
                    remaining_seconds = None

            try:
                duration_seconds = max(0, int(poll_obj.get("durationSeconds") or 0))
            except (TypeError, ValueError):
                duration_seconds = 0

            status = str(poll_obj.get("status") or "").strip().upper()
            is_ended = status in ("COMPLETED", "ARCHIVED", "TERMINATED") or (
                remaining_seconds is not None and remaining_seconds <= 0 and status != "ACTIVE"
            )
            poll_id = str(poll_obj.get("id") or "").strip() or f"tw_poll_{slug}_{title}"
            poll_result = ChatPoll(
                platform="twitch",
                channel_slug=slug,
                poll_id=poll_id,
                title=title,
                options=tuple(options),
                total_votes=total_votes,
                duration_seconds=duration_seconds,
                remaining_seconds=remaining_seconds,
                is_ended=is_ended,
            )

    pinned_result: ChatNotice | None = None
    ch_obj = data.get("channel") if isinstance(data.get("channel"), dict) else None
    pinned_conn = ch_obj.get("pinnedChatMessages") if isinstance(ch_obj, dict) else None
    edges = pinned_conn.get("edges") if isinstance(pinned_conn, dict) else None
    if isinstance(edges, list):
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            node = edge.get("node") if isinstance(edge.get("node"), dict) else None
            if not isinstance(node, dict):
                continue
            pmsg = node.get("pinnedMessage") if isinstance(node.get("pinnedMessage"), dict) else None
            if not isinstance(pmsg, dict):
                continue
            content_obj = pmsg.get("content") if isinstance(pmsg.get("content"), dict) else {}
            text = str(content_obj.get("text") or "").strip()
            if not text:
                continue
            sender = pmsg.get("sender") if isinstance(pmsg.get("sender"), dict) else {}
            pinned_by_obj = node.get("pinnedBy") if isinstance(node.get("pinnedBy"), dict) else {}
            author = str(sender.get("displayName") or "?").strip() or "?"
            author_color = str(sender.get("chatColor") or "#9146FF").strip() or "#9146FF"
            pinned_by = str(pinned_by_obj.get("displayName") or "").strip()
            notice_id = str(node.get("id") or pmsg.get("id") or f"tw_pin_{slug}_{abs(hash((author, text)))}")
            pinned_result = ChatNotice(
                platform="twitch",
                channel_slug=slug,
                notice_id=notice_id,
                kind="pinned",
                author=author,
                content=text,
                author_color=author_color,
                accent_color="#9146FF",
                pinned_by=pinned_by,
            )
            break

    return poll_result, pinned_result


def _parse_gql_vod_comment(
    node: dict[str, Any],
    channel_slug: str,
) -> tuple[float, ChatMessage] | None:
    raw_offset = node.get("contentOffsetSeconds")
    if raw_offset is None:
        return None
    try:
        offset_sec = max(0.0, float(raw_offset))
    except (TypeError, ValueError):
        return None

    msg_obj = node.get("message") if isinstance(node.get("message"), dict) else {}
    fragments = msg_obj.get("fragments") if isinstance(msg_obj.get("fragments"), list) else []
    parts: list[str] = []
    emote_spans: dict[str, list[str]] = {}
    cur_len = 0

    for frag in fragments:
        if not isinstance(frag, dict):
            continue
        text = str(frag.get("text") or "")
        if not text:
            continue
        start_idx = cur_len
        parts.append(text)
        cur_len += len(text)
        end_idx = cur_len - 1
        emote_obj = frag.get("emote") if isinstance(frag.get("emote"), dict) else None
        eid = str(emote_obj.get("emoteID") or "").strip() if emote_obj else ""
        if eid and end_idx >= start_idx:
            emote_spans.setdefault(eid, []).append(f"{start_idx}-{end_idx}")

    content = "".join(parts)
    if not content:
        return None

    emotes_tuple = tuple(
        {"id": eid, "positions": positions}
        for eid, positions in emote_spans.items()
    )

    badges: list[str] = []
    raw_badges = msg_obj.get("userBadges") if isinstance(msg_obj.get("userBadges"), list) else []
    for b in raw_badges:
        if not isinstance(b, dict):
            continue
        set_id = str(b.get("setID") or "").strip()
        ver = str(b.get("version") or "").strip()
        if not set_id:
            continue
        if set_id == "subscriber" and ver:
            badges.append(f"subscriber:{ver}")
        else:
            badges.append(set_id)

    commenter = node.get("commenter") if isinstance(node.get("commenter"), dict) else {}
    author = str(commenter.get("displayName") or commenter.get("login") or "?")
    uid = str(commenter.get("id") or "")
    color = str(msg_obj.get("userColor") or "#9146FF")
    ts = _iso_to_epoch(node.get("createdAt")) or time.time()

    return (
        offset_sec,
        ChatMessage(
            platform="twitch",
            channel_slug=channel_slug,
            message_id=str(node.get("id") or ""),
            author=author,
            content=content,
            timestamp=ts,
            author_color=color,
            badges=tuple(badges),
            emotes=emotes_tuple,
            raw={"user_id": uid, "vod": True, "offset": offset_sec},
        ),
    )


class TwitchProvider(BasePlatformProvider):
    """Twitch canlı yayın, VOD, Helix/GQL durum sorgusu ve IRC sohbet sağlayıcısı."""

    _META = PlatformMeta(
        id="twitch",
        display_name="Twitch",
        accent_color="#9146FF",
        hover_color="#772CE8",
        soft_bg_color="#23143D",
        icon_glyph="T",
        supports_oauth=True,
        supports_username_link=False,
        supports_vods=True,
        supports_chat=True,
        base_url="https://www.twitch.tv",
    )

    def __init__(self, oauth: TwitchOAuthManager | None = None) -> None:
        self._oauth = oauth or TwitchOAuthManager()
        self._proxy_lock = threading.Lock()
        self._live_proxies: dict[str, StreamlinkProxy] = {}
        self._vod_proxies: OrderedDict[str, VodPrefetchProxy] = OrderedDict()
        self._sub_badge_lock = threading.Lock()
        self._sub_badge_cache: dict[str, tuple[float, dict[str, str]]] = {}
        self._emote_cache_lock = threading.Lock()
        self._emote_cache: dict[tuple[str, bool], tuple[float, dict[str, list[ChatEmoteItem]]]] = {}
        self._session_id_lock = threading.Lock()
        self._session_id_cache: dict[str, tuple[float, str, str]] = {}
        self._pool_lock = threading.Lock()
        self._poll_pool: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=8,
            thread_name_prefix="ZenTwitchIO",
        )
        self._closed: bool = False

    def _get_poll_pool(self) -> ThreadPoolExecutor | None:
        with self._pool_lock:
            if self._closed:
                return None
            if self._poll_pool is None:
                self._poll_pool = ThreadPoolExecutor(
                    max_workers=8,
                    thread_name_prefix="ZenTwitchIO",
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
                    _log.debug("Twitch sınırlı havuz görevi hatası: %s", exc)

        return [completed[f] for f in futures if f in completed]

    @property
    def platform_meta(self) -> PlatformMeta:
        return self._META

    def _extract_auth(
        self,
        linked_account: LinkedAccount | None = None,
        token_data: dict[str, Any] | None = None,
    ) -> tuple[str, str, str, str, float | None]:
        """(access_token, user_id, username, client_id, expires_at) döner."""
        if linked_account is not None:
            return (
                linked_account.access_token.strip().removeprefix("oauth:"),
                linked_account.platform_user_id.strip(),
                linked_account.platform_username.strip().lower(),
                self._oauth.client_id,
                linked_account.expires_at,
            )
        if isinstance(token_data, dict):
            exp_raw = token_data.get("expires_at")
            expires_at = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
            return (
                str(token_data.get("access_token") or "").strip().removeprefix("oauth:"),
                str(token_data.get("user_id") or token_data.get("id") or "").strip(),
                str(token_data.get("username") or token_data.get("login") or "").strip().lower(),
                str(token_data.get("client_id") or self._oauth.client_id).strip(),
                expires_at,
            )
        return "", "", "", self._oauth.client_id, None

    def _helix_get(
        self,
        path: str,
        params: list[tuple[str, str]] | None,
        access_token: str,
        client_id: str,
        timeout: float = 12.0,
    ) -> tuple[int, dict[str, Any]]:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{HELIX_BASE}{path}{query}"
        status, data, _ = http_request_json(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Client-Id": client_id,
            },
            timeout=timeout,
        )
        return status, data

    def _gql_batch(self, operations: list[dict[str, Any]], timeout: float = 8.0) -> list[dict[str, Any]] | None:
        if not operations:
            return []
        body = json_dumps_bytes(operations)
        headers = {
            "Client-ID": PUBLIC_GQL_CLIENT_ID,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        client = get_shared_httpx_client()
        if client is not None:
            try:
                resp = client.post(GQL_URL, content=body, headers=headers, timeout=timeout)
                if resp.status_code != 200:
                    return None
                parsed = json_loads(resp.content)
                if isinstance(parsed, list):
                    return [item for item in parsed if isinstance(item, dict)]
                if isinstance(parsed, dict):
                    return [parsed]
                return None
            except Exception:
                return None

        req = urllib.request.Request(
            GQL_URL,
            data=body,
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            parsed = json_loads(raw)
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
            if isinstance(parsed, dict):
                return [parsed]
        except Exception:
            return None
        return None

    # ------------------------------------------------------------------ kimlik doğrulama
    def authenticate(self, **kwargs: Any) -> OAuthResult:
        return self._oauth.authorize(
            timeout=float(kwargs.get("timeout", 180.0)),
            open_browser=bool(kwargs.get("open_browser", True)),
            on_auth_url=kwargs.get("on_auth_url"),
        )

    def refresh_account(self, account: LinkedAccount) -> OAuthResult:
        """Mevcut Twitch yenileme belirteciyle yeni erişim belirteci ister."""
        return self._oauth.refresh_token(account.refresh_token)

    def _gql_post_auth(
        self,
        payload: dict[str, Any],
        auth_token: str,
        timeout: float = 10.0,
    ) -> tuple[int, dict[str, Any]]:
        tok = _clean_twitch_auth_token(auth_token)
        if not tok:
            return 0, {}
        body = json_dumps_bytes(payload)
        headers = {
            "Client-ID": PUBLIC_GQL_CLIENT_ID,
            "Authorization": f"OAuth {tok}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        client = get_shared_httpx_client()
        if client is not None:
            try:
                resp = client.post(GQL_URL, content=body, headers=headers, timeout=timeout)
                parsed = json_loads(resp.content) if resp.content else {}
                return int(resp.status_code), parsed if isinstance(parsed, dict) else {}
            except Exception as exc:
                _log.debug("Twitch auth GQL httpx error: %s", exc)
                return 0, {}

        req = urllib.request.Request(
            GQL_URL,
            data=body,
            method="POST",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                raw = resp.read()
            parsed = json_loads(raw) if raw else {}
            return status, parsed if isinstance(parsed, dict) else {}
        except urllib.error.HTTPError as exc:
            return int(exc.code), {}
        except Exception as exc:
            _log.debug("Twitch auth GQL urllib error: %s", exc)
            return 0, {}

    def _validate_oauth_token(self, token: str, timeout: float = 8.0) -> tuple[int, dict[str, Any]]:
        tok = _clean_twitch_auth_token(token)
        if not tok:
            return 0, {}
        status, data, _ = http_request_json(
            "https://id.twitch.tv/oauth2/validate",
            method="GET",
            headers={"Authorization": f"OAuth {tok}"},
            timeout=timeout,
        )
        return int(status), data if isinstance(data, dict) else {}

    def resolve_session_identity(self, session_token: str) -> tuple[str, str, str] | None:
        """Kayıtlı Twitch web `auth-token` için (temiz_token, user_id, login) üçlüsünü doğrular."""
        tok = _clean_twitch_auth_token(session_token)
        if not tok:
            return None
        now = time.time()
        with self._session_id_lock:
            cached = self._session_id_cache.get(tok)
            if cached is not None and (now - cached[0]) < 600.0:
                return tok, cached[1], cached[2]

        status, data = self._validate_oauth_token(tok, timeout=6.0)
        if status == 200 and isinstance(data, dict):
            login = str(data.get("login") or "").strip().lower()
            uid = str(data.get("user_id") or "").strip()
            if login:
                with self._session_id_lock:
                    self._session_id_cache[tok] = (time.time(), uid, login)
                return tok, uid, login
        return None

    # ------------------------------------------------------------------ takip edilenler
    def get_followed_channels_with_session(
        self,
        session_token: str,
        *,
        raise_on_error: bool = False,
    ) -> list[ChannelInfo]:
        """Twitch oturum jetonuyla resmi Helix API veya GQL üzerinden takip edilen kanalları çeker."""
        tok = _clean_twitch_auth_token(session_token)
        if not tok:
            return []

        # Yol 1: Resmi OAuth2 doğrulama + resmi Helix API (bütünlük doğrulaması gerektirmez)
        try:
            v_status, v_data = self._validate_oauth_token(tok, timeout=8.0)
        except Exception:
            v_status, v_data = 0, {}
        if v_status == 200 and isinstance(v_data, dict):
            v_cid = str(v_data.get("client_id") or "").strip()
            v_uid = str(v_data.get("user_id") or "").strip()
            if v_cid and v_uid:
                try:
                    return self.get_followed_channels(
                        token_data={
                            "access_token": tok,
                            "user_id": v_uid,
                            "client_id": v_cid,
                        },
                        raise_on_error=True,
                    )
                except (ProviderAuthError, ProviderApiError) as helix_exc:
                    _log.debug("Twitch Helix session follow fallback (%s)", helix_exc)

        # Yol 2: sitenin kendi kayıtlı sorgusu; Yol 3: açık GQL sorgusu
        failure: Exception | None = None
        for persisted in (True, False):
            try:
                return self._fetch_session_follows(tok, persisted=persisted)
            except ProviderAuthError as exc:
                failure = exc
                if v_status != 200:
                    break
            except ProviderApiError as exc:
                # Twitch'in bildirdiği ilk somut neden, sonraki genel hatadan daha açıklayıcıdır
                if failure is None or isinstance(failure, ProviderAuthError):
                    failure = exc
        _log.warning("Twitch oturumuyla takip listesi alınamadı: %s", failure)
        if raise_on_error and failure is not None:
            raise failure
        return []

    def _fetch_session_follows(self, tok: str, *, persisted: bool) -> list[ChannelInfo]:
        """Takip listesini GQL ile sayfa sayfa çeker; liste gelmezse nedenini taşıyan bir hata yükseltir."""
        results: list[ChannelInfo] = []
        seen: set[str] = set()
        seen_cursors: set[str] = set()
        cursor: str | None = None
        now = time.time()

        for _ in range(30):
            if persisted:
                variables: dict[str, Any] = {"limit": 100, "order": "ASC"}
                if cursor:
                    variables["cursor"] = cursor
                request: dict[str, Any] = {
                    "operationName": "ChannelFollows",
                    "variables": variables,
                    "extensions": {
                        "persistedQuery": {"version": 1, "sha256Hash": _GQL_CHANNEL_FOLLOWS_HASH}
                    },
                }
            else:
                request = {
                    "query": _GQL_FOLLOWED_QUERY,
                    "variables": {"limit": 100, "cursor": cursor},
                }
            status, payload = self._gql_post_auth(request, tok, timeout=10.0)
            if status in (401, 403):
                raise ProviderAuthError("Twitch auth-token geçersiz veya süresi dolmuş")
            if status == 0:
                raise ProviderApiError("Twitch'e bağlanılamadı. İnternet bağlantınızı kontrol edip tekrar deneyin.")
            if status != 200:
                raise ProviderApiError(f"Twitch takip listesi için HTTP {status} hatası döndürdü.")

            reason = ""
            for err in payload.get("errors") or ():
                if not isinstance(err, dict):
                    continue
                msg = str(err.get("message") or "").strip()
                ext = err.get("extensions") if isinstance(err.get("extensions"), dict) else {}
                code = str(ext.get("code") or "")
                if "integrity" in msg.lower() or "integrity" in code.lower():
                    raise ProviderApiError(
                        "Twitch güvenlik doğrulaması (Client-Integrity) takip listesi sorgusunu engelledi. "
                        "Listenizi 'Takip Listesini Aktar' ile ekleyebilirsiniz."
                    )
                reason = reason or msg

            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            viewer = data.get("user") or data.get("currentUser")
            if not isinstance(viewer, dict):
                if reason:
                    raise ProviderApiError(f"Twitch takip listesini vermedi ({reason[:80]}).")
                raise ProviderAuthError("Twitch auth-token geçersiz veya süresi dolmuş")

            follows = viewer.get("follows")
            if not isinstance(follows, dict):
                detail = f" ({reason[:80]})" if reason else ""
                raise ProviderApiError(
                    f"Jetonunuz geçerli, ancak Twitch takip listesini vermedi{detail}. "
                    "Listenizi 'Takip Listesini Aktar' ile ekleyebilirsiniz."
                )
            edges = follows.get("edges") if isinstance(follows.get("edges"), list) else []
            last_cursor = ""
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                if edge.get("cursor"):
                    last_cursor = str(edge.get("cursor")).strip()
                node = edge.get("node") if isinstance(edge.get("node"), dict) else None
                if not node:
                    continue
                slug = str(node.get("login") or "").strip().lower()
                if not slug or slug in seen:
                    continue
                seen.add(slug)

                stream = node.get("stream") if isinstance(node.get("stream"), dict) else None
                is_live = stream is not None
                game_obj = (stream.get("game") if stream and isinstance(stream.get("game"), dict) else None) or {}
                results.append(
                    ChannelInfo(
                        platform="twitch",
                        channel_slug=slug,
                        display_name=str(node.get("displayName") or slug),
                        platform_channel_id=str(node.get("id") or "") or None,
                        avatar_url=str(node.get("profileImageURL") or "") or None,
                        is_live=is_live,
                        viewer_count=int(stream.get("viewersCount") or 0) if stream else 0,
                        stream_title=str(stream.get("title") or "") if stream else "",
                        category=str(game_obj.get("name") or "") if stream else "",
                        thumbnail_url=_format_thumb(stream.get("previewImageURL")) if stream else None,
                        started_at=str(stream.get("createdAt") or "") or None if stream else None,
                        source="oauth",
                        last_checked_at=now,
                    )
                )

            page_info = follows.get("pageInfo") if isinstance(follows.get("pageInfo"), dict) else {}
            has_next = bool(page_info.get("hasNextPage"))
            if not has_next or not last_cursor or last_cursor in seen_cursors:
                break
            seen_cursors.add(last_cursor)
            cursor = last_cursor

        return results

    def validate_session_token(self, session_token: str) -> tuple[bool, int, str]:
        """Twitch web auth-token değerini doğrular; (geçerli_mi, kanal_sayısı, hata) döner."""
        tok = _clean_twitch_auth_token(session_token)
        if not tok:
            return False, 0, "Twitch auth-token boş"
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

        access_token, user_id, _, client_id, expires_at = self._extract_auth(
            linked_account, token_data
        )
        if not access_token or not client_id:
            return []
        if expires_at is not None and expires_at <= time.time():
            if raise_on_error:
                raise ProviderAuthError("Twitch token expired")
            return []

        if not user_id:
            status, user_data = self._helix_get("/users", None, access_token, client_id)
            if status == 401:
                _log.warning("Twitch /users returned 401 Unauthorized")
                if raise_on_error:
                    raise ProviderAuthError("Twitch /users 401 Unauthorized")
                return []
            items = user_data.get("data")
            if status != 200 or not isinstance(items, list) or not items:
                _log.warning("Twitch /users failed (status=%s)", status)
                if raise_on_error:
                    raise ProviderApiError(f"Twitch /users HTTP {status}")
                return []
            user_id = str(items[0].get("id") or "")
        if not user_id:
            return []

        followed_raw: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(20):
            params = [("user_id", user_id), ("first", "100")]
            if cursor:
                params.append(("after", cursor))
            status, data = self._helix_get("/channels/followed", params, access_token, client_id)
            if status == 401:
                _log.warning("Twitch /channels/followed returned 401 Unauthorized")
                if raise_on_error:
                    raise ProviderAuthError("Twitch /channels/followed 401 Unauthorized")
                return []
            if status != 200:
                _log.warning("Twitch /channels/followed failed (status=%s)", status)
                if raise_on_error:
                    raise ProviderApiError(f"Twitch /channels/followed HTTP {status}")
                return []
            batch = data.get("data")
            if isinstance(batch, list):
                followed_raw.extend(item for item in batch if isinstance(item, dict))
            pagination = data.get("pagination")
            cursor = str(pagination.get("cursor") or "") if isinstance(pagination, dict) else ""
            if not cursor:
                break

        if not followed_raw:
            return []

        live_map: dict[str, dict[str, Any]] = {}
        stream_cursor = ""
        for _ in range(10):
            params = [("user_id", user_id), ("first", "100")]
            if stream_cursor:
                params.append(("after", stream_cursor))
            status, sdata = self._helix_get("/streams/followed", params, access_token, client_id)
            if status != 200:
                break
            for item in sdata.get("data") or ():
                if isinstance(item, dict) and item.get("user_login"):
                    live_map[str(item["user_login"]).lower()] = item
            pagination = sdata.get("pagination")
            stream_cursor = str(pagination.get("cursor") or "") if isinstance(pagination, dict) else ""
            if not stream_cursor:
                break

        ids = [str(item["broadcaster_id"]) for item in followed_raw if item.get("broadcaster_id")]
        id_chunks = _chunked(ids, 100)
        avatars: dict[str, str] = {}
        if id_chunks:
            def _fetch_users_chunk(chunk: list[str]) -> tuple[int, dict[str, Any]]:
                return self._helix_get(
                    "/users",
                    [("id", uid) for uid in chunk],
                    access_token,
                    client_id,
                    timeout=8.0,
                )

            u_results = self._run_bounded(_fetch_users_chunk, id_chunks)

            for status, udata in u_results:
                if status != 200:
                    continue
                for user in udata.get("data") or ():
                    if isinstance(user, dict) and user.get("id") and user.get("profile_image_url"):
                        avatars[str(user["id"])] = str(user["profile_image_url"])

        now = time.time()
        results: list[ChannelInfo] = []
        seen: set[str] = set()
        for item in followed_raw:
            slug = str(item.get("broadcaster_login") or "").strip().lower()
            if not slug or slug in seen:
                continue
            seen.add(slug)
            bid = str(item.get("broadcaster_id") or "")
            stream = live_map.get(slug)
            is_live = stream is not None
            results.append(
                ChannelInfo(
                    platform="twitch",
                    channel_slug=slug,
                    display_name=str(item.get("broadcaster_name") or slug),
                    platform_channel_id=bid or None,
                    avatar_url=avatars.get(bid),
                    is_live=is_live,
                    viewer_count=int(stream.get("viewer_count") or 0) if stream else 0,
                    stream_title=str(stream.get("title") or "") if stream else "",
                    category=str(stream.get("game_name") or "") if stream else "",
                    thumbnail_url=_format_thumb(stream.get("thumbnail_url")) if stream else None,
                    started_at=str(stream.get("started_at") or "") or None if stream else None,
                    source="oauth",
                    last_checked_at=now,
                )
            )
        return results

    # ------------------------------------------------------------------ canlı yayın durumu
    def _poll_helix(
        self,
        channels: Sequence[ChannelInfo],
        access_token: str,
        client_id: str,
        *,
        deadline: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> list[ChannelInfo] | None:
        if self._closed or (stop_event is not None and stop_event.is_set()):
            return []
        slugs = [
            self.normalize_channel(ch.channel_slug) or ch.channel_slug.lower()
            for ch in channels
        ]
        unique_slugs = list(dict.fromkeys(slugs))
        chunks = _chunked(unique_slugs, 100)
        live_map: dict[str, dict[str, Any]] = {}
        user_map: dict[str, dict[str, Any]] = {}

        tasks: list[tuple[str, list[str]]] = []
        for chunk in chunks:
            tasks.append(("streams", chunk))
            tasks.append(("users", chunk))

        def _run_helix_task(task: tuple[str, list[str]]) -> tuple[str, int, dict[str, Any]]:
            kind, chunk = task
            if self._closed or (stop_event is not None and stop_event.is_set()):
                return kind, 0, {}
            req_to = 8.0
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.2:
                    return kind, 0, {}
                req_to = max(0.5, min(8.0, rem))
            if kind == "streams":
                status, data = self._helix_get(
                    "/streams",
                    [("user_login", login) for login in chunk],
                    access_token,
                    client_id,
                    timeout=req_to,
                )
            else:
                status, data = self._helix_get(
                    "/users",
                    [("login", login) for login in chunk],
                    access_token,
                    client_id,
                    timeout=req_to,
                )
            return kind, status, data

        helix_responses = self._run_bounded(
            _run_helix_task,
            tasks,
            deadline=deadline,
            stop_event=stop_event,
        )
        if not helix_responses:
            return None

        for kind, status, data in helix_responses:
            if kind == "streams":
                if status != 200:
                    return None
                for item in data.get("data") or ():
                    if isinstance(item, dict) and item.get("user_login"):
                        live_map[str(item["user_login"]).lower()] = item
            else:
                if status == 200:
                    for user in data.get("data") or ():
                        if isinstance(user, dict) and user.get("login"):
                            user_map[str(user["login"]).lower()] = user

        now = time.time()
        output: list[ChannelInfo] = []
        for ch, slug in zip(channels, slugs):
            stream = live_map.get(slug)
            user = user_map.get(slug)
            output.append(
                ChannelInfo(
                    platform="twitch",
                    channel_slug=slug,
                    display_name=str(
                        (user or {}).get("display_name")
                        or (stream or {}).get("user_name")
                        or ch.display_name
                    ),
                    platform_channel_id=str((user or {}).get("id") or ch.platform_channel_id or "") or None,
                    chatroom_id=ch.chatroom_id,
                    avatar_url=str((user or {}).get("profile_image_url") or ch.avatar_url or "") or None,
                    is_live=stream is not None,
                    viewer_count=int(stream.get("viewer_count") or 0) if stream else 0,
                    stream_title=str(stream.get("title") or "") if stream else "",
                    category=str(stream.get("game_name") or "") if stream else "",
                    thumbnail_url=_format_thumb(stream.get("thumbnail_url")) if stream else None,
                    started_at=str(stream.get("started_at") or "") or None if stream else None,
                    source=ch.source,
                    last_checked_at=now,
                    extra=dict(ch.extra),
                )
            )
        return output

    def _streamlink_live_fallback(self, ch: ChannelInfo, slug: str) -> ChannelInfo:
        is_live = False
        try:
            proc = run_streamlink(
                ["--json", "--", f"https://www.twitch.tv/{urllib.parse.quote(slug, safe='')}"],
                timeout=30.0,
            )
            if proc.returncode == 0:
                is_live = bool(json_loads(proc.stdout).get("streams"))
        except Exception as exc:
            _log.debug("Twitch streamlink canlı yedek sorgu hatası (%s): %s", slug, exc)
        return ChannelInfo(
            platform="twitch",
            channel_slug=slug,
            display_name=ch.display_name,
            platform_channel_id=ch.platform_channel_id,
            chatroom_id=ch.chatroom_id,
            avatar_url=ch.avatar_url,
            is_live=is_live,
            viewer_count=0,
            stream_title="",
            category="",
            thumbnail_url=None,
            started_at=None,
            source=ch.source,
            last_checked_at=time.time(),
            extra=dict(ch.extra),
        )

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
        access_token, _, _, client_id, expires_at = self._extract_auth(linked_account, token_data)
        if access_token and client_id and (expires_at is None or expires_at > time.time()):
            helix_result = self._poll_helix(
                channels,
                access_token,
                client_id,
                deadline=deadline,
                stop_event=stop_event,
            )
            if helix_result is not None:
                return helix_result

        if self._closed or (stop_event is not None and stop_event.is_set()):
            return []
        if deadline is not None and time.monotonic() >= deadline:
            return []

        slugs = [
            self.normalize_channel(ch.channel_slug) or ch.channel_slug.lower()
            for ch in channels
        ]
        unique_slugs = list(dict.fromkeys(slugs))
        gql_users: dict[str, dict[str, Any]] = {}
        gql_failed = False

        gql_chunks = _chunked(unique_slugs, 35)

        def _fetch_gql_chunk(chunk: list[str]) -> tuple[list[str], list[dict[str, Any]] | None]:
            if self._closed or (stop_event is not None and stop_event.is_set()):
                return chunk, None
            req_to = 8.0
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.2:
                    return chunk, None
                req_to = max(0.5, min(8.0, rem))
            ops = [
                {"query": _GQL_CHANNEL_QUERY, "variables": {"login": slug}}
                for slug in chunk
            ]
            return chunk, self._gql_batch(ops, timeout=req_to)

        chunk_results = self._run_bounded(
            _fetch_gql_chunk,
            gql_chunks,
            deadline=deadline,
            stop_event=stop_event,
        )

        for chunk, responses in chunk_results:
            if responses is None:
                gql_failed = True
                continue
            for slug, item in zip(chunk, responses):
                user = (item.get("data") or {}).get("user") if isinstance(item.get("data"), dict) else None
                if isinstance(user, dict):
                    gql_users[slug] = user

        now = time.time()
        results: list[ChannelInfo | None] = [None] * len(channels)
        fallback_items: list[tuple[int, ChannelInfo, str]] = []

        for idx, (ch, slug) in enumerate(zip(channels, slugs)):
            user = gql_users.get(slug)
            if user is not None:
                stream = user.get("stream") if isinstance(user.get("stream"), dict) else None
                is_live = stream is not None and str(stream.get("type") or "live").lower() == "live"
                game = stream.get("game") if (stream and isinstance(stream.get("game"), dict)) else {}
                results[idx] = ChannelInfo(
                    platform="twitch",
                    channel_slug=slug,
                    display_name=str(user.get("displayName") or ch.display_name),
                    platform_channel_id=str(user.get("id") or ch.platform_channel_id or "") or None,
                    chatroom_id=ch.chatroom_id,
                    avatar_url=str(user.get("profileImageURL") or ch.avatar_url or "") or None,
                    is_live=is_live,
                    viewer_count=int(stream.get("viewersCount") or 0) if (is_live and stream) else 0,
                    stream_title=str(stream.get("title") or "") if (is_live and stream) else "",
                    category=str(game.get("name") or "") if is_live else "",
                    thumbnail_url=str(stream.get("previewImageURL") or "") or None if (is_live and stream) else None,
                    started_at=str(stream.get("createdAt") or "") or None if (is_live and stream) else None,
                    source=ch.source,
                    last_checked_at=now,
                    extra=dict(ch.extra),
                )
            elif gql_failed:
                fallback_items.append((idx, ch, slug))
            else:
                results[idx] = ChannelInfo(
                    platform="twitch",
                    channel_slug=slug,
                    display_name=ch.display_name,
                    platform_channel_id=ch.platform_channel_id,
                    chatroom_id=ch.chatroom_id,
                    avatar_url=ch.avatar_url,
                    is_live=False,
                    viewer_count=0,
                    stream_title="",
                    category="",
                    thumbnail_url=None,
                    started_at=None,
                    source=ch.source,
                    last_checked_at=now,
                    extra=dict(ch.extra),
                )

        if fallback_items and not self._closed and not (stop_event is not None and stop_event.is_set()):
            if deadline is None or time.monotonic() < deadline:
                resolved = self._run_bounded(
                    lambda item: (item[0], self._streamlink_live_fallback(item[1], item[2])),
                    fallback_items,
                    deadline=deadline,
                    stop_event=stop_event,
                )
                for idx, info in resolved:
                    results[idx] = info

        return [item for item in results if item is not None]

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
                platform="twitch",
                channel_slug="",
                quality=quality,
                error="Uygulama kapanıyor.",
            )
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return StreamResult(
                ok=False,
                platform="twitch",
                channel_slug="",
                quality=quality,
                error="Geçersiz Twitch kanal adı.",
            )

        target_url = f"https://www.twitch.tv/{slug}"
        extra_args = ["--twitch-disable-ads"]

        if use_proxy:
            with self._proxy_lock:
                if self._closed:
                    return StreamResult(
                        ok=False,
                        platform="twitch",
                        channel_slug=slug,
                        quality=quality,
                        error="Uygulama kapanıyor.",
                    )
                proxy = self._live_proxies.get(slug)
                if proxy is None:
                    proxy = StreamlinkProxy()
                    self._live_proxies[slug] = proxy
            url, err = proxy.start(target_url, quality, extra_args=extra_args)
            if self._closed:
                with self._proxy_lock:
                    if self._live_proxies.get(slug) is proxy:
                        self._live_proxies.pop(slug, None)
                proxy.stop()
                return StreamResult(
                    ok=False,
                    platform="twitch",
                    channel_slug=slug,
                    quality=quality,
                    error="Uygulama kapanıyor.",
                )
            if url:
                return StreamResult(
                    ok=True,
                    platform="twitch",
                    channel_slug=slug,
                    url=url,
                    quality=quality,
                    is_vod=False,
                )
            if err and ("kapalı" in err or "bulunamadı" in err):
                return StreamResult(
                    ok=False,
                    platform="twitch",
                    channel_slug=slug,
                    quality=quality,
                    error=err,
                )

        if self._closed:
            return StreamResult(
                ok=False,
                platform="twitch",
                channel_slug=slug,
                quality=quality,
                error="Uygulama kapanıyor.",
            )
        direct_url, direct_err = StreamlinkProxy.get_direct_url(
            target_url,
            quality,
            extra_args=extra_args,
        )
        if direct_url:
            return StreamResult(
                ok=True,
                platform="twitch",
                channel_slug=slug,
                url=direct_url,
                quality=quality,
                is_vod=False,
                headers={"Referer": "https://www.twitch.tv/"},
            )
        return StreamResult(
            ok=False,
            platform="twitch",
            channel_slug=slug,
            quality=quality,
            error=direct_err or "Yayın açılamadı.",
        )

    def stop_stream_proxy(self, channel_slug: str | None = None) -> None:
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
        """Kanalın Twitch canlı proxy'si hâlâ veri akıtıyorsa True döner."""
        slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
        with self._proxy_lock:
            proxy = self._live_proxies.get(slug)
        return proxy is not None and proxy.is_streaming()

    def pause_stream_proxy(self, channel_slug: str | None = None) -> bool:
        """Arka plan Twitch sekmesinin Streamlink alt sürecini duraklatır."""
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
        """Duraklatılmış Twitch Streamlink alt sürecini yeniden başlatır."""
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
            hls_q = fetch_hls_master_qualities(raw, referrer="https://www.twitch.tv/")
            if hls_q:
                return hls_q

        target = ""
        vod_raw = (vod_url_or_id or "").strip()
        if vod_raw:
            if vod_raw.startswith("http") and "twitch.tv" in vod_raw.lower():
                target = vod_raw.split()[0]
            else:
                match = _TWITCH_VOD_ID_RE.search(vod_raw)
                vid = (match.group(1) or match.group(2)) if match else ""
                if vid:
                    target = f"https://www.twitch.tv/videos/{vid}"
        elif channel_slug:
            slug = self.normalize_channel(channel_slug)
            if slug:
                target = f"https://www.twitch.tv/{slug}"

        if not target:
            return []
        return StreamlinkProxy.get_available_qualities(
            target,
            extra_args=["--twitch-disable-ads"],
        )

    # ------------------------------------------------------------------ VOD
    def get_vods(
        self,
        channel_slug: str,
        limit: int = 20,
        linked_account: LinkedAccount | None = None,
        token_data: dict[str, Any] | None = None,
    ) -> list[VodInfo]:
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return []
        max_items = max(1, min(100, int(limit)))

        responses = self._gql_batch(
            [{"query": _GQL_VODS_QUERY, "variables": {"login": slug, "first": max_items}}]
        )
        if responses:
            user_obj = (responses[0].get("data") or {}).get("user") or {}
            edges = (user_obj.get("videos") or {}).get("edges") or []
            u_display = str(user_obj.get("displayName") or slug)
            u_avatar = str(user_obj.get("profileImageURL") or "")
            roles_obj = user_obj.get("roles") if isinstance(user_obj.get("roles"), dict) else {}
            is_partner = bool(roles_obj.get("isPartner"))
            vods: list[VodInfo] = []
            for edge in edges:
                node = edge.get("node") if isinstance(edge, dict) else None
                if not isinstance(node, dict) or not node.get("id"):
                    continue
                vid = str(node["id"])
                game_obj = node.get("game") if isinstance(node.get("game"), dict) else {}
                extra: dict[str, Any] = {
                    "display_name": u_display,
                    "is_partner": is_partner,
                }
                if u_avatar:
                    extra["avatar_url"] = u_avatar
                if game_obj.get("name"):
                    extra["category"] = str(game_obj["name"])
                if game_obj.get("boxArtURL"):
                    extra["box_art_url"] = str(game_obj["boxArtURL"])
                vods.append(
                    VodInfo(
                        platform="twitch",
                        vod_id=vid,
                        channel_slug=slug,
                        title=str(node.get("title") or vid),
                        url=f"https://www.twitch.tv/videos/{vid}",
                        duration_seconds=float(node.get("lengthSeconds") or 0.0),
                        thumbnail_url=str(node.get("previewThumbnailURL") or "") or None,
                        published_at=str(node.get("publishedAt") or ""),
                        viewer_count=int(node.get("viewCount") or 0),
                        extra=extra,
                    )
                )
            if vods:
                return vods

        access_token, _, _, client_id, expires_at = self._extract_auth(linked_account, token_data)
        if access_token and client_id and (expires_at is None or expires_at > time.time()):
            status_u, udata = self._helix_get("/users", [("login", slug)], access_token, client_id)
            items = udata.get("data")
            if status_u == 200 and isinstance(items, list) and items:
                uid = str(items[0].get("id") or "")
                u_disp = str(items[0].get("display_name") or slug)
                is_partner_helix = str(items[0].get("broadcaster_type") or "").lower() == "partner"
                if uid:
                    status_v, vdata = self._helix_get(
                        "/videos",
                        [("user_id", uid), ("type", "archive"), ("first", str(max_items))],
                        access_token,
                        client_id,
                    )
                    if status_v == 200 and isinstance(vdata.get("data"), list):
                        return [
                            VodInfo(
                                platform="twitch",
                                vod_id=str(v.get("id") or ""),
                                channel_slug=slug,
                                title=str(v.get("title") or v.get("id") or ""),
                                url=str(v.get("url") or f"https://www.twitch.tv/videos/{v.get('id')}"),
                                duration_seconds=_parse_twitch_duration(str(v.get("duration") or "")),
                                thumbnail_url=_format_thumb(v.get("thumbnail_url")),
                                published_at=str(v.get("published_at") or v.get("created_at") or ""),
                                viewer_count=int(v.get("view_count") or 0),
                                extra={"display_name": u_disp, "is_partner": is_partner_helix},
                            )
                            for v in vdata["data"]
                            if isinstance(v, dict) and v.get("id")
                        ]
        return []

    def _wrap_with_vod_proxy(self, raw_url: str, quality: str) -> str:
        parsed = urllib.parse.urlsplit(raw_url or "")
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme.lower() not in ("http", "https") or host in ("127.0.0.1", "localhost", "::1"):
            return raw_url
        proxy = VodPrefetchProxy(quality=quality, referrer="https://www.twitch.tv/")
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
        if raw_input.startswith("http") and ".m3u8" in raw_input:
            final_url = self._wrap_with_vod_proxy(raw_input, quality) if wrap_proxy else raw_input
            return StreamResult(
                ok=True,
                platform="twitch",
                channel_slug="",
                url=final_url,
                quality=quality,
                is_vod=True,
                headers={"Referer": "https://www.twitch.tv/", "raw_url": raw_input},
            )

        if raw_input.startswith("http") and "twitch.tv" in raw_input.lower():
            vod_url = raw_input.split()[0]
        else:
            match = _TWITCH_VOD_ID_RE.search(raw_input)
            vod_id = (match.group(1) or match.group(2)) if match else ""
            if not vod_id:
                return StreamResult(
                    ok=False,
                    platform="twitch",
                    channel_slug="",
                    quality=quality,
                    is_vod=True,
                    error="Geçerli bir Twitch VOD bağlantısı veya kimliği girin.",
                )
            vod_url = f"https://www.twitch.tv/videos/{vod_id}"

        direct_url, err = StreamlinkProxy.get_direct_url(
            vod_url,
            quality,
            extra_args=["--twitch-disable-ads"],
        )
        if not direct_url:
            return StreamResult(
                ok=False,
                platform="twitch",
                channel_slug="",
                quality=quality,
                is_vod=True,
                error=err or "Twitch VOD açılamadı.",
            )

        final_url = self._wrap_with_vod_proxy(direct_url, quality) if wrap_proxy else direct_url
        return StreamResult(
            ok=True,
            platform="twitch",
            channel_slug="",
            url=final_url,
            quality=quality,
            is_vod=True,
            headers={"Referer": "https://www.twitch.tv/", "raw_url": direct_url},
        )

    def get_live_dvr_info(self, channel_slug: str) -> LiveDvrInfo:
        """Twitch canlı yayınının aktif arşiv VOD (DVR) kaydını sorgular."""
        slug = self.normalize_channel(channel_slug)
        if not slug:
            return LiveDvrInfo(
                available=False,
                platform="twitch",
                channel_slug="",
                reason="Geçersiz Twitch kanal adı.",
            )

        responses = self._gql_batch(
            [{"query": _GQL_LIVE_DVR_QUERY, "variables": {"login": slug}}],
            timeout=8.0,
        )
        if not responses:
            return LiveDvrInfo(
                available=False,
                platform="twitch",
                channel_slug=slug,
                reason="Twitch DVR bilgisi alınamadı.",
            )

        data = responses[0].get("data") if isinstance(responses[0].get("data"), dict) else None
        user = data.get("user") if isinstance(data, dict) else None
        stream = user.get("stream") if isinstance(user, dict) else None
        if not isinstance(stream, dict):
            return LiveDvrInfo(
                available=False,
                platform="twitch",
                channel_slug=slug,
                reason="Kanal şu an canlı değil.",
            )

        started_at = _iso_to_epoch(stream.get("createdAt"))
        selected: dict[str, Any] | None = None
        archive = stream.get("archiveVideo")
        if isinstance(archive, dict) and archive.get("id"):
            selected = archive
        else:
            edges = ((user.get("videos") or {}).get("edges") or []) if isinstance(user, dict) else []
            for edge in edges:
                node = edge.get("node") if isinstance(edge, dict) else None
                if not isinstance(node, dict) or not node.get("id"):
                    continue
                node_started = _iso_to_epoch(node.get("createdAt") or node.get("publishedAt"))
                if (
                    str(node.get("status") or "").upper() == "RECORDING"
                    or (
                        started_at is not None
                        and node_started is not None
                        and abs(node_started - started_at) <= 180.0
                    )
                ):
                    selected = node
                    break

        if selected is not None:
            vid = str(selected["id"]).strip()
            elapsed = max(
                float(selected.get("lengthSeconds") or 0.0),
                (time.time() - started_at) if started_at else 0.0,
            )
            return LiveDvrInfo(
                available=True,
                platform="twitch",
                channel_slug=slug,
                vod_id=vid,
                vod_url=f"https://www.twitch.tv/videos/{vid}",
                started_at_epoch=started_at,
                duration_seconds=elapsed,
            )

        return LiveDvrInfo(
            available=False,
            platform="twitch",
            channel_slug=slug,
            started_at_epoch=started_at,
            reason="Yayıncı geçmiş yayın kaydını (VOD) kapatmış veya aktif kayıt henüz oluşmadı.",
        )

    def resolve_live_dvr_url(
        self,
        dvr_info: LiveDvrInfo,
        quality: str = "best",
    ) -> StreamResult:
        """Aktif Twitch canlı yayın VOD (DVR) kaydını yerel proxy üzerinden oynatılabilir URL'ye çözümler."""
        if not dvr_info.available or not (dvr_info.vod_url or dvr_info.vod_id):
            return StreamResult(
                ok=False,
                platform="twitch",
                channel_slug=dvr_info.channel_slug,
                quality=quality,
                is_vod=False,
                is_live_dvr=True,
                error=dvr_info.reason or "Aktif Twitch DVR kaydı bulunamadı.",
            )

        res = self.resolve_vod_url(
            dvr_info.vod_url or dvr_info.vod_id,
            quality=quality,
            wrap_proxy=True,
        )
        return StreamResult(
            ok=res.ok,
            platform="twitch",
            channel_slug=dvr_info.channel_slug,
            url=res.url,
            quality=quality,
            is_vod=False,
            is_live_dvr=True,
            headers=dict(res.headers),
            error=res.error,
        )

    # ------------------------------------------------------------------ sohbet (IRC WebSocket)
    def _emit_status(self, on_status: Callable[[str], None] | None, text: str) -> None:
        if on_status is not None:
            try:
                on_status(text)
            except Exception as exc:
                _log.debug("Twitch sohbet durum callback hatası: %s", exc)

    def _emit_delete(self, on_delete: Callable[[str], None] | None, target_id: str) -> None:
        if on_delete is not None and target_id:
            try:
                on_delete(target_id)
            except Exception as exc:
                _log.debug("Twitch sohbet silme callback hatası: %s", exc)

    def _emit_event(self, on_event: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
        if on_event is not None and event:
            try:
                on_event(event)
            except Exception as exc:
                _log.debug("Twitch sohbet olay callback hatası: %s", exc)

    def _chat_meta_poll_loop(
        self,
        slug: str,
        on_event: Callable[[dict[str, Any]], None],
        stop_event: threading.Event,
    ) -> None:
        last_poll_id = ""
        last_poll_sig: Any = None
        last_pinned_id = ""
        last_pinned_sig: Any = None

        if stop_event.wait(0.3):
            return

        while not stop_event.is_set():
            poll: ChatPoll | None = None
            pinned: ChatNotice | None = None
            had_response = False
            try:
                responses = self._gql_batch(
                    [{"query": _GQL_CHANNEL_CHAT_STATE_QUERY, "variables": {"login": slug}}],
                    timeout=8.0,
                )
                if responses:
                    had_response = True
                    poll, pinned = _parse_gql_poll_and_pinned(responses[0], slug)
            except Exception as exc:
                _log.debug("Twitch GQL anket/sabit mesaj sorgusu hatası (%s): %s", slug, exc)

            if had_response and not stop_event.is_set():
                if poll is not None:
                    sig = (
                        poll.poll_id,
                        poll.title,
                        poll.is_ended,
                        poll.total_votes,
                        tuple((o.option_id, o.votes) for o in poll.options),
                    )
                    if sig != last_poll_sig:
                        last_poll_id = poll.poll_id
                        last_poll_sig = sig
                        self._emit_event(on_event, {"type": "poll_update", "poll": poll})
                elif last_poll_id:
                    old_pid = last_poll_id
                    last_poll_id = ""
                    last_poll_sig = None
                    self._emit_event(on_event, {"type": "poll_delete", "poll_id": old_pid})

                if pinned is not None:
                    psig = (pinned.notice_id, pinned.content)
                    if psig != last_pinned_sig:
                        last_pinned_id = pinned.notice_id
                        last_pinned_sig = psig
                        self._emit_event(on_event, {"type": "pinned_update", "notice": pinned})
                elif last_pinned_id:
                    old_nid = last_pinned_id
                    last_pinned_id = ""
                    last_pinned_sig = None
                    self._emit_event(on_event, {"type": "pinned_delete", "notice_id": old_nid})

            wait_sec = 5.0 if (poll is not None and not poll.is_ended) else 15.0
            stop_event.wait(wait_sec)

    def _irc_chat_loop(
        self,
        slug: str,
        oauth_token: str,
        oauth_nick: str,
        on_message: Callable[[ChatMessage], None],
        on_delete: Callable[[str], None] | None,
        on_status: Callable[[str], None] | None,
        stop_event: threading.Event,
        ws_lock: threading.Lock | None = None,
        ws_box: list[MiniWS | None] | None = None,
        authed_box: list[bool] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        session_token: str = "",
        nick_box: list[str] | None = None,
        uid_box: list[str] | None = None,
    ) -> None:
        backoff = 2.0
        clean_token = _sanitize_irc_value(oauth_token)
        clean_nick = _sanitize_irc_value(oauth_nick).lower()
        clean_slug = _sanitize_irc_value(slug)
        if (not clean_token or not clean_nick) and session_token:
            resolved = self.resolve_session_identity(session_token)
            if resolved is not None:
                r_tok, r_uid, r_login = resolved
                clean_token = _sanitize_irc_value(r_tok)
                clean_nick = _sanitize_irc_value(r_login).lower()
                if ws_lock is not None:
                    with ws_lock:
                        if nick_box is not None:
                            nick_box[0] = clean_nick
                        if uid_box is not None:
                            uid_box[0] = r_uid
        use_oauth = bool(clean_token and clean_nick)

        while not stop_event.is_set():
            ws: MiniWS | None = None
            reason = "bağlantı koptu"
            try:
                self._emit_status(on_status, "Twitch sohbetine bağlanılıyor...")
                ws = MiniWS(IRC_WS_URL, origin="https://www.twitch.tv", timeout=60.0)
                _send_irc(ws, "CAP REQ :twitch.tv/tags twitch.tv/commands")
                if use_oauth:
                    _send_irc(ws, f"PASS oauth:{clean_token}")
                    _send_irc(ws, f"NICK {clean_nick}")
                else:
                    anon = f"justinfan{random.randint(10000, 99999)}"
                    _send_irc(ws, f"NICK {anon}")
                _send_irc(ws, f"JOIN #{clean_slug}")

                if ws_lock is not None and ws_box is not None:
                    with ws_lock:
                        ws_box[0] = ws
                        if authed_box is not None:
                            authed_box[0] = False

                last_rx = time.time()
                last_ping = last_rx

                while not stop_event.is_set():
                    if not ws.ready(0.5):
                        now = time.time()
                        if now - last_rx > 120.0:
                            raise ConnectionError("sessiz bağlantı")
                        if now - last_rx > 45.0 and now - last_ping > 45.0:
                            _send_irc(ws, "PING :zenlive")
                            last_ping = now
                        continue

                    raw_frame = ws.recv()
                    last_rx = time.time()
                    if not raw_frame:
                        continue

                    for raw_line in raw_frame.split("\r\n"):
                        line = raw_line.strip()
                        if not line:
                            continue
                        if line.startswith("PING"):
                            payload = _sanitize_irc_value(line[4:].lstrip())
                            _send_irc(ws, f"PONG {payload}" if payload else "PONG :tmi.twitch.tv")
                            continue

                        tags, prefix, command, params = _parse_irc_line(line)

                        if command in ("001", "GLOBALUSERSTATE", "ROOMSTATE"):
                            backoff = 2.0
                            if use_oauth and ws_lock is not None and authed_box is not None:
                                with ws_lock:
                                    authed_box[0] = True
                            self._emit_status(on_status, "Bağlandı")
                        elif command == "NOTICE":
                            notice_text = params[1] if len(params) >= 2 else ""
                            low = notice_text.lower()
                            if use_oauth and (
                                "login authentication failed" in low
                                or "improperly formatted auth" in low
                            ):
                                use_oauth = False
                                if ws_lock is not None and authed_box is not None:
                                    with ws_lock:
                                        authed_box[0] = False
                                raise ConnectionError("OAuth sohbet kimliği reddedildi, anonim deneniyor")
                        elif command == "RECONNECT":
                            raise ConnectionError("Sunucu yeniden bağlanma istedi")
                        elif command == "PRIVMSG" and len(params) >= 2:
                            content = params[1]
                            action_match = _ACTION_RE.match(content)
                            if action_match:
                                content = action_match.group(1)
                            prefix_match = _IRC_PREFIX_USER_RE.match(f":{prefix}") if prefix else None
                            fallback_nick = prefix_match.group(1) if prefix_match else "?"
                            author = tags.get("display-name") or fallback_nick
                            sent_ms = tags.get("tmi-sent-ts")
                            try:
                                ts = int(sent_ms) / 1000.0 if sent_ms else time.time()
                            except ValueError:
                                ts = time.time()
                            on_message(
                                ChatMessage(
                                    platform="twitch",
                                    channel_slug=slug,
                                    message_id=tags.get("id", ""),
                                    author=author,
                                    content=content,
                                    timestamp=ts,
                                    author_color=tags.get("color") or "#9146FF",
                                    badges=_parse_irc_badges(tags.get("badges", "")),
                                    emotes=_parse_irc_emotes(tags.get("emotes", "")),
                                    raw={
                                        "user_id": tags.get("user-id", ""),
                                        "is_action": bool(action_match),
                                    },
                                )
                            )
                        elif command == "USERNOTICE":
                            notice = _parse_irc_announcement(tags, params, slug)
                            if notice is not None:
                                self._emit_event(on_event, {"type": "announcement", "notice": notice})
                        elif command == "CLEARMSG":
                            target_id = tags.get("target-msg-id", "")
                            if target_id:
                                self._emit_delete(on_delete, target_id)
                        elif command == "CLEARCHAT":
                            if len(params) >= 2 and params[1].strip():
                                self._emit_delete(on_delete, f"user:{params[1].strip().lower()}")
                            else:
                                self._emit_delete(on_delete, "*")
            except Exception as exc:
                reason = (str(exc) or exc.__class__.__name__)[:80]
            finally:
                if ws_lock is not None:
                    with ws_lock:
                        if ws_box is not None:
                            ws_box[0] = None
                        if authed_box is not None:
                            authed_box[0] = False
                if ws is not None:
                    ws.close()

            if stop_event.is_set():
                break
            self._emit_status(on_status, f"Bağlantı koptu, yeniden deneniyor... ({reason})")
            stop_event.wait(backoff)
            backoff = min(backoff * 2.0, 30.0)

    def _fetch_vod_comments_page(
        self,
        vod_id: str,
        *,
        offset_seconds: float | None = None,
        cursor: str | None = None,
    ) -> tuple[list[tuple[float, ChatMessage]], str | None, bool] | None:
        variables: dict[str, Any] = {"videoID": str(vod_id)}
        if cursor:
            variables["cursor"] = cursor
        else:
            variables["contentOffsetSeconds"] = max(0, int(offset_seconds or 0))

        responses = self._gql_batch(
            [
                {
                    "operationName": "VideoCommentsByOffsetOrCursor",
                    "variables": variables,
                    "extensions": {
                        "persistedQuery": {
                            "version": 1,
                            "sha256Hash": _GQL_VOD_COMMENTS_HASH,
                        }
                    },
                }
            ],
            timeout=12.0,
        )
        if not responses:
            return None
        data = responses[0].get("data")
        video_obj = data.get("video") if isinstance(data, dict) else None
        comments_obj = video_obj.get("comments") if isinstance(video_obj, dict) else None
        if not isinstance(comments_obj, dict):
            return None

        edges = comments_obj.get("edges") if isinstance(comments_obj.get("edges"), list) else []
        parsed: list[tuple[float, ChatMessage]] = []
        last_cursor: str | None = None
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            c_str = edge.get("cursor")
            if isinstance(c_str, str) and c_str:
                last_cursor = c_str
            node = edge.get("node")
            if isinstance(node, dict):
                item = _parse_gql_vod_comment(node, "")
                if item is not None:
                    parsed.append(item)

        page_info = comments_obj.get("pageInfo") if isinstance(comments_obj.get("pageInfo"), dict) else {}
        has_next = bool(page_info.get("hasNextPage")) and bool(last_cursor)
        return parsed, last_cursor, has_next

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
        raw_id = (vod_info.vod_id or vod_info.url or "").strip()
        m = _TWITCH_VOD_ID_RE.search(raw_id)
        vod_id = (m.group(1) or m.group(2)) if m else raw_id
        if not vod_id or not vod_id.isdigit():
            self._emit_status(on_status, "Twitch VOD kimliği bulunamadı.")
            return

        self._emit_status(on_status, "VOD sohbet tekrarı aktif")
        seen: OrderedDict[str, None] = OrderedDict()
        heap: list[tuple[float, int, ChatMessage]] = []
        seq = 0
        last_target: float | None = None
        next_cursor: str | None = None
        has_more: bool = True
        fetched_until: float = 0.0

        while not stop_event.is_set():
            try:
                with pos_lock:
                    pos_sec = pos_box[0]
                if pos_sec is None:
                    stop_event.wait(0.5)
                    continue

                target = max(0.0, float(pos_sec))
                if last_target is None or target < (last_target - 1.0) or (target - last_target) > 30.0:
                    heap.clear()
                    seen.clear()
                    next_cursor = None
                    has_more = True
                    fetched_until = target
                    if last_target is not None:
                        on_message(
                            ChatMessage(
                                platform="twitch",
                                channel_slug=slug,
                                message_id="",
                                author="",
                                content="",
                                timestamp=target,
                                is_system=True,
                                raw={"event": "clear"},
                            )
                        )
                last_target = target

                for _ in range(6):
                    if stop_event.is_set() or not has_more or fetched_until >= target + 25.0:
                        break
                    page = self._fetch_vod_comments_page(
                        vod_id,
                        offset_seconds=None if next_cursor else target,
                        cursor=next_cursor,
                    )
                    if page is None:
                        stop_event.wait(2.5)
                        break
                    items, new_cursor, page_has_next = page
                    newest = fetched_until
                    for offset_sec, msg in items:
                        msg.channel_slug = slug
                        mid = msg.message_id or f"{offset_sec:.3f}:{msg.author}:{msg.content}"
                        if mid in seen:
                            continue
                        newest = max(newest, offset_sec)
                        seen[mid] = None
                        seq += 1
                        heapq.heappush(heap, (offset_sec, seq, msg))
                    fetched_until = newest if newest > fetched_until else fetched_until + 1.0
                    next_cursor = new_cursor
                    has_more = page_has_next and bool(new_cursor)

                if len(seen) > 5000:
                    for _ in range(2500):
                        seen.popitem(last=False)

                while heap and heap[0][0] <= target and not stop_event.is_set():
                    _, _, msg = heapq.heappop(heap)
                    on_message(msg)

                stop_event.wait(0.5)
            except Exception as exc:
                _log.warning("Twitch VOD sohbet döngüsü geçici hatası (%s): %s", slug, exc)
                stop_event.wait(3.0)

    def can_send_chat(self, linked_account: LinkedAccount | None) -> bool:
        """Twitch OAuth hesabı geçerli ve `chat:edit` iznine sahipse True döner."""
        if linked_account is None:
            return False
        if linked_account.link_method != "oauth":
            return False
        token = (linked_account.access_token or "").strip().removeprefix("oauth:")
        if not token:
            return False
        if linked_account.expires_at is not None and linked_account.expires_at <= time.time():
            return False
        scopes = {s.strip().lower() for s in linked_account.scopes}
        return "chat:edit" in scopes

    def resolve_emote_channel_id(self, channel: ChannelInfo) -> str:
        if channel.platform_channel_id and str(channel.platform_channel_id).strip().isdigit():
            return str(channel.platform_channel_id).strip()
        slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.strip().lower()
        if not slug:
            return ""
        responses = self._gql_batch([{"query": _GQL_CHANNEL_QUERY, "variables": {"login": slug}}])
        if responses:
            user_obj = (responses[0].get("data") or {}).get("user")
            if isinstance(user_obj, dict) and user_obj.get("id"):
                return str(user_obj["id"]).strip()
        return str(channel.platform_channel_id or "").strip()

    def send_chat_message(
        self,
        channel: ChannelInfo,  # noqa: ARG002
        message: str,
        linked_account: LinkedAccount | None = None,
        *,
        chat_handle: ChatHandle | None = None,
    ) -> tuple[bool, str]:
        """Etkin OAuth IRC bağlantısı üzerinden Twitch sohbetine mesaj gönderir."""
        if not self.can_send_chat(linked_account):
            return False, "Sohbete yazmak için Profil > Bağlı Hesaplar'dan hesabınızı OAuth ile bağlayın."

        clean = _sanitize_irc_value(message).strip()
        if not clean:
            return False, "Boş mesaj gönderilemez."
        if len(clean) > 500:
            return False, "Mesaj en fazla 500 karakter olabilir."
        if chat_handle is None:
            return False, "Sohbet bağlantısı henüz hazır değil."
        return chat_handle.send_message(clean)

    def connect_chat(
        self,
        channel: ChannelInfo,
        on_message: Callable[[ChatMessage], None],
        on_status: Callable[[str], None] | None = None,
        stop_event: threading.Event | None = None,
        on_delete: Callable[[str], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        vod_info: VodInfo | None = None,
        linked_account: LinkedAccount | None = None,
        token_data: dict[str, Any] | None = None,
        session_token: str = "",
    ) -> ChatHandle:
        ev = stop_event if stop_event is not None else threading.Event()
        if isinstance(channel, ChannelInfo):
            slug = self.normalize_channel(channel.channel_slug) or channel.channel_slug.lower()
        else:
            slug = self.normalize_channel(str(channel))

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
                name=f"ZenTwitchVodChat-{slug}",
            )
            thread.start()
            return ChatHandle(ev, thread, on_vod_time=_update_pos)

        if not slug:
            ev.set()
            self._emit_status(on_status, "Geçersiz kanal adı.")
            return ChatHandle(ev)

        access_token, uid, username, _, expires_at = self._extract_auth(linked_account, token_data)
        if expires_at is not None and expires_at <= time.time():
            access_token = ""
        clean_session_tok = _clean_twitch_auth_token(session_token) if not access_token else ""
        can_write = (
            self.can_send_chat(linked_account)
            if linked_account is not None
            else bool((access_token and username) or clean_session_tok)
        )
        disp_name = (linked_account.display_name if linked_account else "") or username

        ws_lock = threading.Lock()
        ws_box: list[MiniWS | None] = [None]
        authed_box: list[bool] = [False]
        nick_box: list[str] = [username]
        uid_box: list[str] = [uid]
        clean_slug = _sanitize_irc_value(slug)

        def _send_via_irc(text: str) -> tuple[bool, str]:
            clean_text = _sanitize_irc_value(text).strip()
            if not clean_text:
                return False, "Boş mesaj gönderilemez."
            if len(clean_text) > 500:
                return False, "Mesaj en fazla 500 karakter olabilir."
            if not can_write:
                return False, "Sohbete yazmak için Ayarlar'dan Twitch oturum anahtarınızı bağlayın."
            with ws_lock:
                ws = ws_box[0]
                is_authed = authed_box[0]
                active_nick = nick_box[0]
                active_uid = uid_box[0]
            if ws is None or not is_authed:
                return False, "Twitch sohbet bağlantısı henüz hazır değil (veya oturum doğrulanamadı)."
            try:
                _send_irc(ws, f"PRIVMSG #{clean_slug} :{clean_text}")
            except Exception as exc:
                return False, f"Mesaj gönderilemedi: {str(exc)[:80]}"
            on_message(
                ChatMessage(
                    platform="twitch",
                    channel_slug=slug,
                    message_id=f"local_{int(time.time() * 1000)}",
                    author=disp_name or active_nick or "?",
                    content=clean_text,
                    timestamp=time.time(),
                    author_color="#9146FF",
                    raw={"user_id": active_uid, "local_echo": True},
                )
            )
            return True, ""

        def _close_ws_on_stop() -> None:
            with ws_lock:
                ws = ws_box[0]
            if ws is not None:
                ws.close()

        thread = threading.Thread(
            target=self._irc_chat_loop,
            args=(
                slug,
                access_token,
                username,
                on_message,
                on_delete,
                on_status,
                ev,
                ws_lock,
                ws_box,
                authed_box,
                on_event,
                clean_session_tok,
                nick_box,
                uid_box,
            ),
            daemon=True,
            name=f"ZenTwitchChat-{slug}",
        )
        thread.start()
        if on_event is not None:
            meta_thread = threading.Thread(
                target=self._chat_meta_poll_loop,
                args=(slug, on_event, ev),
                daemon=True,
                name=f"ZenTwitchChatMeta-{slug}",
            )
            meta_thread.start()
        return ChatHandle(
            ev,
            thread,
            on_send=_send_via_irc if can_write else None,
            on_stop=_close_ws_on_stop,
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
        with self._sub_badge_lock:
            cached = self._sub_badge_cache.get(slug)
            if cached is not None and (now - cached[0]) < 600.0:
                return dict(cached[1])

        query = (
            "query($login: String!) {"
            "  user(login: $login) {"
            "    broadcastBadges { setID version imageURL(size: DOUBLE) }"
            "  }"
            "}"
        )
        responses = self._gql_batch([{"query": query, "variables": {"login": slug}}])
        badge_map: dict[str, str] = {}
        if isinstance(responses, list) and responses:
            user = (responses[0].get("data") or {}).get("user") if isinstance(responses[0].get("data"), dict) else None
            raw_badges = (user or {}).get("broadcastBadges") if isinstance(user, dict) else None
            if isinstance(raw_badges, list):
                for item in raw_badges:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("setID") or "").lower() != "subscriber":
                        continue
                    ver = str(item.get("version") or "").strip()
                    img_url = str(item.get("imageURL") or "").strip()
                    if ver and img_url:
                        badge_map[ver] = img_url

        with self._sub_badge_lock:
            self._sub_badge_cache[slug] = (time.time(), badge_map)
        return dict(badge_map)

    def get_channel_emotes(
        self,
        channel_slug: str,
        *,
        is_light: bool = False,
    ) -> dict[str, list[ChatEmoteItem]]:
        """Twitch kanalına ait yerel ve abone emojilerini genel GQL sorgusuyla çeker."""
        slug = self.normalize_channel(channel_slug) or channel_slug.strip().lower()
        if not slug:
            return {"channel": [], "global": [], "emojis": []}
        light_flag = bool(is_light)
        cache_key = (slug, light_flag)
        now = time.time()
        with self._emote_cache_lock:
            cached = self._emote_cache.get(cache_key)
            if cached is not None and (now - cached[0]) < 600.0:
                return {k: list(v) for k, v in cached[1].items()}

        responses = self._gql_batch(
            [{"query": _GQL_CHANNEL_EMOTES_QUERY, "variables": {"login": slug}}]
        )
        parsed = (
            _parse_twitch_gql_emotes(responses[0], is_light=light_flag)
            if isinstance(responses, list) and responses
            else {"channel": [], "global": [], "emojis": []}
        )
        if any(parsed.values()):
            with self._emote_cache_lock:
                self._emote_cache[cache_key] = (time.time(), parsed)
        return {k: list(v) for k, v in parsed.items()}

    def close(self) -> None:
        with self._pool_lock:
            self._closed = True
            pool = self._poll_pool
            self._poll_pool = None
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:
                _log.debug("Twitch havuzu kapatma hatası: %s", exc)
        self.stop_stream_proxy()
        self.stop_vod_proxy()
