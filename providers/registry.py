"""Kayıtlı yayın platformu sağlayıcılarını yöneten iş parçacığı güvenli kayıt defteri."""

from __future__ import annotations

import logging
import threading

from providers.base import BasePlatformProvider
from providers.kick_provider import KickProvider
from providers.twitch_provider import TwitchProvider

_log = logging.getLogger(__name__)


class ProviderRegistry:
    """Platform kimliğine göre sağlayıcı örneklerini saklar ve sunar."""

    def __init__(self, register_defaults: bool = True) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, BasePlatformProvider] = {}
        if register_defaults:
            self.register(TwitchProvider())
            self.register(KickProvider())

    def register(self, provider: BasePlatformProvider) -> None:
        """Yeni veya mevcut bir platform sağlayıcısını kaydeder."""
        platform_id = provider.platform_meta.id.strip().lower()
        if not platform_id:
            raise ValueError("Sağlayıcı platform kimliği boş olamaz.")
        with self._lock:
            self._providers[platform_id] = provider

    def get(self, platform_id: str) -> BasePlatformProvider | None:
        """Platform kimliğine karşılık gelen sağlayıcıyı döner."""
        key = (platform_id or "").strip().lower()
        with self._lock:
            return self._providers.get(key)

    def all(self) -> list[BasePlatformProvider]:
        """Kayıtlı tüm sağlayıcıların listesini döner."""
        with self._lock:
            return list(self._providers.values())

    def list_ids(self) -> list[str]:
        """Kayıtlı tüm platform kimliklerini döner."""
        with self._lock:
            return list(self._providers.keys())

    def close_all(self) -> None:
        """Kayıtlı tüm sağlayıcılarda varsa close() çağrısını çalıştırır."""
        for provider in self.all():
            closer = getattr(provider, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception as exc:
                    _log.debug("Sağlayıcı kapatma hatası (%s): %s", provider.platform_meta.id, exc)
