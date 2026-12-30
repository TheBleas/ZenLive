"""Tüm yayın platformu sağlayıcılarının uyguladığı soyut temel sınıf."""

from __future__ import annotations

import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from core.models import (
    ChannelInfo,
    ChatMessage,
    LinkedAccount,
    LiveDvrInfo,
    OAuthResult,
    PlatformMeta,
    StreamResult,
    VodInfo,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_.-]+")


class ProviderAuthError(RuntimeError):
    """Platform API isteği yetkisiz (401) veya belirteç süresi dolmuş olduğunda fırlatılır."""


class ProviderApiError(RuntimeError):
    """Platform API isteği geçici veya beklenmedik bir hata döndürdüğünde fırlatılır."""


class BasePlatformProvider(ABC):
    """Kick, Twitch ve gelecekteki yayın platformları için ortak sağlayıcı arayüzü."""

    @property
    @abstractmethod
    def platform_meta(self) -> PlatformMeta:
        """Platform kimliği, vurgu rengi ve yetenek üst verilerini döner."""

    @abstractmethod
    def authenticate(self, **kwargs: Any) -> OAuthResult:
        """Platform kimlik doğrulama akışını (OAuth veya yedek yöntem) yürütür."""

    @abstractmethod
    def get_followed_channels(
        self,
        linked_account: LinkedAccount | None = None,
    ) -> list[ChannelInfo]:
        """Bağlı hesabın takip ettiği kanalları döner."""

    @abstractmethod
    def get_live_streams(
        self,
        channels: Sequence[ChannelInfo],
    ) -> list[ChannelInfo]:
        """Verilen kanalların güncel canlı yayın durumlarını sorgular."""

    @abstractmethod
    def get_stream_url(
        self,
        channel_slug: str,
        quality: str = "best",
    ) -> StreamResult:
        """Verilen kanal için oynatılabilir canlı yayın akış URL'sini çözümler."""

    @abstractmethod
    def connect_chat(
        self,
        channel: ChannelInfo,
        on_message: Callable[[ChatMessage], None],
        on_status: Callable[[str], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> Any:
        """Kanal sohbet bağlantısını başlatır ve yönetilebilir bir tanıtıcı döner."""

    @abstractmethod
    def get_vods(
        self,
        channel_slug: str,
        limit: int = 20,
    ) -> list[VodInfo]:
        """Kanalın geçmiş yayın (VOD) listesini döner."""

    def resolve_vod_url(
        self,
        vod_url_or_id: str,
        quality: str = "best",
    ) -> StreamResult:
        """Bir VOD bağlantısını veya kimliğini oynatılabilir akış URL'sine çözümler."""
        return StreamResult(
            ok=False,
            platform=self.platform_meta.id,
            channel_slug="",
            quality=quality,
            is_vod=True,
            error=f"{self.platform_meta.display_name} için VOD çözümleme henüz uygulanmadı.",
        )

    def get_live_dvr_info(self, channel_slug: str) -> LiveDvrInfo:
        """Devam eden canlı yayın için aktif VOD (DVR) bilgisini döner."""
        return LiveDvrInfo(
            available=False,
            platform=self.platform_meta.id,
            channel_slug=self.normalize_channel(channel_slug),
            reason="Bu platform canlı DVR desteklemiyor.",
        )

    def resolve_live_dvr_url(
        self,
        dvr_info: LiveDvrInfo,
        quality: str = "best",
    ) -> StreamResult:
        """Aktif canlı DVR/VOD bilgisini oynatılabilir akış URL'sine çözümler."""
        return StreamResult(
            ok=False,
            platform=self.platform_meta.id,
            channel_slug=dvr_info.channel_slug,
            quality=quality,
            is_vod=False,
            is_live_dvr=True,
            error=dvr_info.reason or "Bu platform canlı DVR desteklemiyor.",
        )

    def get_channel_subscriber_badges(
        self,
        channel_slug: str,
        linked_account: LinkedAccount | None = None,  # noqa: ARG002
    ) -> dict[str, str]:
        """Kanalın özel abonelik rozetlerini {seviye_veya_ay: gorsel_url} olarak döner."""
        return {}

    def can_send_chat(self, linked_account: LinkedAccount | None) -> bool:
        """Bağlı hesabın bu platformda sohbete yazma yetkisine sahip olup olmadığını döner."""
        return False

    def send_chat_message(
        self,
        channel: ChannelInfo,  # noqa: ARG002
        message: str,  # noqa: ARG002
        linked_account: LinkedAccount | None = None,  # noqa: ARG002
        *,
        chat_handle: Any = None,  # noqa: ARG002
    ) -> tuple[bool, str]:
        """Canlı sohbete mesaj gönderir; (basarili_mi, hata_mesaji) döner."""
        return False, f"{self.platform_meta.display_name} için sohbet gönderimi desteklenmiyor."

    def resolve_emote_channel_id(self, channel: ChannelInfo) -> str:
        """3. parti emote API'leri için kanalın platform sayısal kimliğini döner."""
        return str(channel.platform_channel_id or "").strip()

    def get_available_qualities(
        self,
        channel_slug: str = "",  # noqa: ARG002
        *,
        vod_url_or_id: str = "",  # noqa: ARG002
        raw_url: str = "",  # noqa: ARG002
    ) -> list[tuple[str, str]]:
        """Canlı yayın veya VOD için sunulan gerçek kalite seçeneklerini (etiket, spec) döner."""
        return []

    def normalize_channel(self, raw: str) -> str:
        """Ham kanal adını, @kullanici biçimini veya URL'yi küçük harf slug'a çevirir."""
        text = raw.strip()
        if not text:
            return ""
        if "://" in text or text.startswith(("kick.com/", "twitch.tv/", "www.")):
            candidate = text if "://" in text else f"https://{text}"
            path = urlsplit(candidate).path.strip("/")
            first_segment = path.split("/", 1)[0] if path else ""
            text = first_segment
        text = text.lstrip("@").strip("/").lower()
        return _SLUG_CLEAN_RE.sub("", text)
