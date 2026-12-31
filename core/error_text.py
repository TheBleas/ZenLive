"""Arayüze giden ama türü de anlam taşıyan hata metinleri; metin çevrilse de karar değişmez."""

from __future__ import annotations

__all__ = ["StreamUnavailableText", "TokenRejectedText"]


class StreamUnavailableText(str):
    """Yayının kapalı olması veya streamlink'in bulunmaması: yeniden denemek sonucu değiştirmez."""


class TokenRejectedText(str):
    """Platformun oturum jetonunu geçersiz sayması: kullanıcı yeniden giriş yapmalı."""
