"""ZenLive tekil yerel çalışma alanı ve legacy kanallar.json içe aktarım servisi."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
from typing import Any

from core.config import LEGACY_KANALLAR_PATH, QUALITY_PRESETS, SCALERS
from core.database import Database
from core.models import User

_log = logging.getLogger(__name__)
ACTIVE_SESSION_KEY = "active_session_token"
_KICK_VOD_CHANNEL_RE = re.compile(r"kick\.com/([^/?#]+)/videos/", re.IGNORECASE)
_VALID_THEMES = frozenset(
    {
        "dark",
        "light",
        "oled_black",
        "zen_dark",
        "midnight_blue",
        "cyber_slate",
        "forest_night",
        "espresso",
        "plum_velvet",
        "soft_light",
        "sandstone",
    }
)


class AuthService:
    """Giriş/kayıt/profil ekranı olmadan tekil yerel çalışma alanını ve legacy göçünü yönetir."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.current_user: User | None = None

    def ensure_default_workspace(self) -> User:
        """Varsayılan yerel çalışma alanını döndürür; yoksa sıfır veriyle oluşturur."""
        if not self.db.get_app_state("legacy_credentials_cleaned_v1"):
            try:
                self.db.cleanup_legacy_credentials()
                self.db.set_app_state("legacy_credentials_cleaned_v1", "1")
            except Exception as exc:
                _log.debug("Eski kimlik bilgisi temizliği hatası: %s", exc)

        existing = self.db.list_users()
        if existing:
            # Mevcut veritabanında kayıtlı kanalları ve tercihleri koru
            chosen = max(existing, key=lambda u: (u.last_login_at or "", -u.id))
            try:
                self.db.update_user_last_login(chosen.id)
                chosen = self.db.get_user_by_id(chosen.id) or chosen
            except Exception:
                pass
            self.current_user = chosen
            return chosen

        try:
            user = self.db.create_user(
                username="local",
                display_name="ZenLive",
                email=None,
                password_hash=None,
                password_salt=None,
                auth_provider="local",
                theme_preference="oled_black",
            )
        except sqlite3.IntegrityError:
            user = self.db.get_user_by_username("local") or self.db.list_users()[0]

        self.db.get_or_create_preferences(user.id)
        self.db.checkpoint()
        self.current_user = user
        return user

    def update_user_theme(self, user_id: int, theme: str) -> User | None:
        """Kullanıcının tema tercihini (kayıtlı bir tema kimliği veya 'dark'/'light') kaydeder."""
        if theme not in _VALID_THEMES:
            return self.db.get_user_by_id(user_id)
        updated = self.db.update_user_theme(user_id, theme)
        if updated and self.current_user and self.current_user.id == user_id:
            self.current_user = updated
        return updated

    def disconnect_linked_account(self, user_id: int, platform: str) -> bool:
        """Bağlı platform hesabının belirtecini iptal etmeye çalışır ve veritabanından siler."""
        plat = (platform or "").strip().lower()
        if not plat:
            return False
        linked = self.db.get_linked_account(user_id, plat)
        if linked is not None and linked.access_token:
            try:
                if plat == "twitch":
                    from auth.platform_oauth import TwitchOAuthManager

                    TwitchOAuthManager().revoke_token(linked.access_token)
                elif plat == "kick":
                    from auth.platform_oauth import KickOAuthManager

                    KickOAuthManager().revoke_token(linked.access_token)
            except Exception as exc:
                _log.debug("Platform belirteci iptal edilemedi (%s): %s", plat, exc)
        return self.db.delete_linked_account(user_id, plat)

    @staticmethod
    def _safe_float(val: Any, default: float = 0.0) -> float:
        try:
            num = float(val if val is not None else default)
        except (ValueError, TypeError, OverflowError):
            return default
        return num if math.isfinite(num) else default

    def import_legacy_kanallar(
        self,
        user_id: int,
        path: str | None = None,
    ) -> dict[str, int]:
        """Eski kanallar.json verilerini salt okunur okuyarak çalışma alanına aktarır."""
        source_path = path or LEGACY_KANALLAR_PATH
        summary = {"channels": 0, "vods": 0, "preferences": 0}
        if not os.path.isfile(source_path):
            return summary

        prefs_flag = f"legacy_prefs_imported_{user_id}"
        try:
            with open(source_path, "r", encoding="utf-8-sig") as fh:
                data: Any = json.load(fh)
        except (OSError, json.JSONDecodeError, ValueError, TypeError, RecursionError) as exc:
            _log.warning("Eski kanallar.json okunamadı (%s): %s", source_path, exc)
            try:
                self.db.set_app_state(prefs_flag, "1")
            except Exception:
                pass
            return summary
        if not isinstance(data, dict):
            try:
                self.db.set_app_state(prefs_flag, "1")
            except Exception:
                pass
            return summary

        raw_names = data.get("kanal_adlari") if isinstance(data.get("kanal_adlari"), dict) else {}
        display_map: dict[str, str] = {}
        for k, v in raw_names.items():
            try:
                ks = str(k).strip().lower()
                if ks:
                    display_map[ks] = str(v).strip()
            except Exception:
                continue

        raw_chat_ids = data.get("chat_idleri") if isinstance(data.get("chat_idleri"), dict) else {}
        chat_map: dict[str, str] = {}
        for k, v in raw_chat_ids.items():
            try:
                ks = str(k).strip().lower()
                if ks and v is not None:
                    chat_map[ks] = str(v)
            except Exception:
                continue

        # Kanallar (kayıt bazlı hata izolasyonu)
        channels = data.get("kanallar")
        if isinstance(channels, list):
            for entry in channels:
                try:
                    if isinstance(entry, (dict, list)):
                        continue
                    raw_name = str(entry).strip()
                    slug = raw_name.lower()
                    if not slug:
                        continue
                    display_name = display_map.get(slug) or raw_name
                    chatroom_id = chat_map.get(slug)
                    self.db.add_manual_channel(
                        user_id=user_id,
                        platform="kick",
                        channel_slug=slug,
                        display_name=display_name,
                        chatroom_id=chatroom_id,
                        source="legacy",
                    )
                    summary["channels"] += 1
                except Exception as exc:
                    _log.debug("Legacy kanal kaydı atlandı: %s", exc)

        # VOD kayıtları ve konumları
        vod_positions = data.get("vod_konum") if isinstance(data.get("vod_konum"), dict) else {}
        imported_vod_ids: set[str] = set()
        vods = data.get("vodlar")
        if isinstance(vods, list):
            for item in vods:
                if not isinstance(item, dict):
                    continue
                try:
                    vod_id = str(item.get("id") or "").strip()
                    if not vod_id:
                        continue
                    url = str(item.get("link") or "").strip()
                    title = str(item.get("ad") or "").strip()
                    match = _KICK_VOD_CHANNEL_RE.search(url)
                    channel_slug = match.group(1).lower() if match else ""
                    pos_entry = vod_positions.get(vod_id) if isinstance(vod_positions.get(vod_id), dict) else {}
                    position = max(0.0, self._safe_float(pos_entry.get("k"), 0.0))
                    duration = max(0.0, self._safe_float(pos_entry.get("s"), 0.0))
                    self.db.upsert_vod_position(
                        user_id=user_id,
                        platform="kick",
                        vod_id=vod_id,
                        position_seconds=position,
                        duration_seconds=duration,
                        channel_slug=channel_slug,
                        title=title,
                        url=url,
                    )
                    imported_vod_ids.add(vod_id)
                    summary["vods"] += 1
                except Exception as exc:
                    _log.debug("Legacy VOD kaydı atlandı: %s", exc)

        for vod_id, pos_entry in vod_positions.items():
            try:
                vid = str(vod_id).strip()
                if not vid or vid in imported_vod_ids or not isinstance(pos_entry, dict):
                    continue
                position = max(0.0, self._safe_float(pos_entry.get("k"), 0.0))
                duration = max(0.0, self._safe_float(pos_entry.get("s"), 0.0))
                self.db.upsert_vod_position(
                    user_id=user_id,
                    platform="kick",
                    vod_id=vid,
                    position_seconds=position,
                    duration_seconds=duration,
                )
                summary["vods"] += 1
            except Exception as exc:
                _log.debug("Legacy VOD konum kaydı atlandı: %s", exc)

        # Kullanıcı tercihleri (yalnızca ilk aktarımda mevcut ayarları ezmeden)
        if not self.db.get_app_state(prefs_flag):
            try:
                prefs = self.db.get_or_create_preferences(user_id)
                scaler = str(data.get("olcekleyici") or prefs.scaler)
                if scaler in SCALERS:
                    prefs.scaler = scaler
                quality = str(data.get("kalite") or prefs.quality)
                if quality in QUALITY_PRESETS:
                    prefs.quality = quality
                if "shader" in data:
                    prefs.shader_enabled = bool(data["shader"])
                if "ses" in data and isinstance(data["ses"], (int, float)) and not isinstance(data["ses"], bool):
                    prefs.volume = int(max(0.0, min(100.0, self._safe_float(data["ses"], 100.0))))
                if "boost" in data and isinstance(data["boost"], (int, float)) and not isinstance(data["boost"], bool):
                    prefs.boost = int(self._safe_float(data["boost"], 100.0))
                if "sessiz" in data:
                    prefs.muted = bool(data["sessiz"])
                if "panel_acik" in data:
                    prefs.chat_open = bool(data["panel_acik"])
                if "chat_gecikme_oto" in data:
                    prefs.chat_delay_auto = bool(data["chat_gecikme_oto"])
                if "chat_gecikme" in data and isinstance(data["chat_gecikme"], (int, float)) and not isinstance(data["chat_gecikme"], bool):
                    prefs.chat_delay = max(0.0, min(60.0, self._safe_float(data["chat_gecikme"], 5.5)))
                if "bildirim" in data:
                    prefs.notifications_enabled = bool(data["bildirim"])
                if isinstance(data.get("son_kanal"), str):
                    prefs.last_channel = data["son_kanal"].strip()
                    prefs.last_platform = "kick"
                if "son_kanal_ac" in data:
                    prefs.open_last_channel = bool(data["son_kanal_ac"])
                if "tam_ekran" in data:
                    prefs.fullscreen = bool(data["tam_ekran"])
                if "buyuk" in data:
                    prefs.maximized = bool(data["buyuk"])
                if isinstance(data.get("pencere_geo"), str) and data["pencere_geo"].strip():
                    prefs.window_geometry = data["pencere_geo"].strip()
                if isinstance(data.get("arayuz"), str) and data["arayuz"].strip():
                    prefs.ui_mode = data["arayuz"].strip()
                if chat_map:
                    prefs.extra["legacy_chat_ids"] = chat_map
                self.db.save_preferences(prefs)
                summary["preferences"] = 1
            except Exception as exc:
                _log.debug("Legacy tercih aktarımı hatası: %s", exc)
            finally:
                try:
                    self.db.set_app_state(prefs_flag, "1")
                except Exception:
                    pass

        return summary
