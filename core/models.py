"""ZenLive katmanları arasında paylaşılan tipli veri modelleri."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


__all__ = [
    "PlatformMeta",
    "User",
    "LinkedAccount",
    "ChannelInfo",
    "LiveDvrInfo",
    "StreamResult",
    "VodInfo",
    "ChatMessage",
    "ChatPollOption",
    "ChatPoll",
    "ChatNotice",
    "ChatEmoteItem",
    "UserPreferences",
    "OAuthResult",
    "AuthResult",
]


@dataclass(frozen=True, slots=True)
class PlatformMeta:
    """Bir yayın platformunun görsel ve yetenek üst verileri."""

    id: str
    display_name: str
    accent_color: str
    hover_color: str
    soft_bg_color: str
    icon_glyph: str = ""
    supports_oauth: bool = True
    supports_username_link: bool = False
    supports_vods: bool = True
    supports_chat: bool = True
    base_url: str = ""


@dataclass(slots=True)
class User:
    """Yerel veya Google ile oluşturulmuş ZenLive kullanıcı profili."""

    id: int
    username: str
    display_name: str
    email: str | None = None
    avatar_url: str | None = None
    auth_provider: str = "local"
    theme_preference: str = "dark"
    created_at: str = ""
    last_login_at: str = ""


@dataclass(slots=True)
class LinkedAccount:
    """Kullanıcıya bağlı dış yayın platformu hesabı (OAuth veya kullanıcı adı)."""

    id: int
    user_id: int
    platform: str
    platform_user_id: str
    platform_username: str
    display_name: str
    avatar_url: str | None = None
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float | None = None
    scopes: tuple[str, ...] = ()
    link_method: str = "oauth"
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class ChannelInfo:
    """Takip edilen bir kanalın canlı yayın ve üst veri kaydı."""

    platform: str
    channel_slug: str
    display_name: str
    platform_channel_id: str | None = None
    chatroom_id: str | None = None
    avatar_url: str | None = None
    is_live: bool = False
    viewer_count: int = 0
    stream_title: str = ""
    category: str = ""
    thumbnail_url: str | None = None
    started_at: str | None = None
    source: str = "manual"
    last_checked_at: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Platform ve slug'dan oluşan benzersiz kanal anahtarını döner."""
        return f"{self.platform}:{self.channel_slug}"


@dataclass(slots=True)
class LiveDvrInfo:
    """Devam eden canlı yayının aktif VOD (DVR) kayıt üst verileri."""

    available: bool = False
    platform: str = ""
    channel_slug: str = ""
    vod_id: str = ""
    vod_url: str = ""
    started_at_epoch: float | None = None
    duration_seconds: float = 0.0
    fetched_at: float = field(default_factory=time.monotonic)
    reason: str = ""


@dataclass(slots=True)
class StreamResult:
    """Bir canlı yayın veya VOD akışı çözümleme sonucu."""

    ok: bool
    platform: str
    channel_slug: str
    url: str = ""
    quality: str = "best"
    title: str = ""
    is_vod: bool = False
    is_live_dvr: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    error: str = ""


@dataclass(slots=True)
class VodInfo:
    """Platform VOD kaydı ve kullanıcının kaldığı konum bilgisi."""

    platform: str
    vod_id: str
    channel_slug: str
    title: str
    url: str
    duration_seconds: float = 0.0
    thumbnail_url: str | None = None
    published_at: str = ""
    viewer_count: int = 0
    resume_position: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ChatMessage:
    """Tüm platform sohbet istemcileri için normalize edilmiş mesaj yapısı."""

    platform: str
    channel_slug: str
    message_id: str
    author: str
    content: str
    timestamp: float
    author_color: str = "#9BA4B5"
    badges: tuple[str, ...] = ()
    is_system: bool = False
    is_deleted: bool = False
    emotes: tuple[dict[str, Any], ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ChatPollOption:
    """Sohbet anketindeki tek bir seçenek ve oy sayısı."""

    option_id: str
    label: str
    votes: int = 0


@dataclass(frozen=True, slots=True)
class ChatPoll:
    """Platformdan bağımsız salt-okunur canlı sohbet anketi."""

    platform: str
    channel_slug: str
    poll_id: str
    title: str
    options: tuple[ChatPollOption, ...] = ()
    total_votes: int = 0
    duration_seconds: int = 0
    remaining_seconds: int | None = None
    is_ended: bool = False
    updated_at: float = field(default_factory=time.time)


@dataclass(frozen=True, slots=True)
class ChatNotice:
    """Sohbet üstünde gösterilen duyuru veya sabitlenmiş mesaj kartı."""

    platform: str
    channel_slug: str
    notice_id: str
    kind: str  # "announcement" | "pinned"
    author: str
    content: str
    author_color: str = ""
    accent_color: str = ""
    pinned_by: str = ""
    badges: tuple[str, ...] = ()
    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True, slots=True)
class ChatEmoteItem:
    """Sohbet emoji seçicisinde ve son kullanılanlar şeridinde gösterilen emote kaydı."""

    name: str
    insert_text: str
    image_url: str
    source: str = "channel"  # "channel" | "global" | "emoji" | "third_party"
    emote_id: str = ""
    subscribers_only: bool = False


@dataclass(slots=True)
class UserPreferences:
    """Kullanıcıya özel oynatıcı, sohbet ve pencere tercihleri."""

    user_id: int
    scaler: str = "ewa_lanczossharp"
    quality: str = "En iyi"
    shader_enabled: bool = True
    volume: int = 100
    boost: int = 100
    muted: bool = False
    playback_speed: float = 1.0
    chat_open: bool = True
    chat_delay_auto: bool = True
    chat_delay: float = 5.5
    notifications_enabled: bool = True
    open_last_channel: bool = False
    last_platform: str = "kick"
    last_channel: str = ""
    fullscreen: bool = False
    maximized: bool = True
    window_geometry: str = "1320x800"
    ui_mode: str = "Sade"
    active_filter: str = "all"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class OAuthResult:
    """Platform OAuth akışlarının ortak sonuç modeli."""

    ok: bool
    profile: dict[str, Any] = field(default_factory=dict)
    tokens: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    missing_config: bool = False
    setup_guide: str = ""


@dataclass(slots=True)
class AuthResult:
    """Kimlik doğrulama, kayıt veya oturum değiştirme sonucu."""

    ok: bool
    user: User | None = None
    session_token: str = ""
    error: str = ""
    missing_config: bool = False
    setup_guide: str = ""
    requires_reauth: str = ""
    pending_link_token: str = ""
    target_user: User | None = None
