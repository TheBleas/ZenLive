"""ZenLive iş parçacığı güvenli SQLite veritabanı katmanı."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from auth.security import protect_secret, unprotect_secret
from core.config import DB_PATH
from core.models import ChannelInfo, LinkedAccount, User, UserPreferences, VodInfo

_log = logging.getLogger(__name__)


_VALID_THEMES: frozenset[str] = frozenset(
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso_utc(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (json.JSONDecodeError, TypeError):
        return default


class Database:
    """Kullanıcılar, oturumlar, bağlı hesaplar, kanallar, tercihler ve VOD geçmişini yönetir."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path: str = db_path or DB_PATH
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._closed: bool = False
        self._conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=15.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self._init_schema()

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _configure_connection(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.execute("PRAGMA busy_timeout = 5000;")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise RuntimeError("Database is closed")
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                if not self._closed:
                    try:
                        self._conn.rollback()
                    except sqlite3.Error as exc:
                        _log.debug("SQLite rollback hatası: %s", exc)
                raise

    def close(self) -> None:
        """Veritabanı bağlantısını güvenle kapatır."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except sqlite3.Error as exc:
                _log.debug("SQLite kapatma hatası: %s", exc)

    def checkpoint(self) -> None:
        """WAL günlüğünü ana veritabanı dosyasına güvenli biçimde işler."""
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
            except sqlite3.Error as exc:
                _log.debug("SQLite WAL checkpoint hatası: %s", exc)

    def _init_schema(self) -> None:
        with self._tx() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    display_name TEXT NOT NULL,
                    email TEXT UNIQUE COLLATE NOCASE,
                    password_hash TEXT,
                    password_salt TEXT,
                    avatar_url TEXT,
                    auth_provider TEXT NOT NULL DEFAULT 'local',
                    google_sub TEXT UNIQUE,
                    theme_preference TEXT NOT NULL DEFAULT 'dark',
                    created_at TEXT NOT NULL,
                    last_login_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);

                CREATE TABLE IF NOT EXISTS linked_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    platform_user_id TEXT NOT NULL,
                    platform_username TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    avatar_url TEXT,
                    access_token_enc TEXT NOT NULL DEFAULT '',
                    refresh_token_enc TEXT NOT NULL DEFAULT '',
                    expires_at REAL,
                    scopes_json TEXT NOT NULL DEFAULT '[]',
                    link_method TEXT NOT NULL DEFAULT 'oauth',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, platform)
                );

                CREATE TABLE IF NOT EXISTS followed_channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    channel_slug TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    platform_channel_id TEXT,
                    chatroom_id TEXT,
                    avatar_url TEXT,
                    is_live INTEGER NOT NULL DEFAULT 0,
                    viewer_count INTEGER NOT NULL DEFAULT 0,
                    stream_title TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    thumbnail_url TEXT,
                    started_at TEXT,
                    source TEXT NOT NULL DEFAULT 'manual',
                    last_checked_at REAL,
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, platform, channel_slug)
                );
                CREATE INDEX IF NOT EXISTS idx_followed_lookup
                    ON followed_channels(user_id, platform, is_live);

                CREATE TABLE IF NOT EXISTS user_preferences (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    scaler TEXT NOT NULL DEFAULT 'ewa_lanczossharp',
                    quality TEXT NOT NULL DEFAULT 'En iyi',
                    shader_enabled INTEGER NOT NULL DEFAULT 1,
                    smooth_motion INTEGER NOT NULL DEFAULT 1,
                    volume INTEGER NOT NULL DEFAULT 100,
                    boost INTEGER NOT NULL DEFAULT 100,
                    muted INTEGER NOT NULL DEFAULT 0,
                    playback_speed REAL NOT NULL DEFAULT 1.0,
                    chat_open INTEGER NOT NULL DEFAULT 1,
                    chat_delay_auto INTEGER NOT NULL DEFAULT 1,
                    chat_delay REAL NOT NULL DEFAULT 5.5,
                    notifications_enabled INTEGER NOT NULL DEFAULT 1,
                    open_last_channel INTEGER NOT NULL DEFAULT 0,
                    last_platform TEXT NOT NULL DEFAULT 'kick',
                    last_channel TEXT NOT NULL DEFAULT '',
                    fullscreen INTEGER NOT NULL DEFAULT 0,
                    maximized INTEGER NOT NULL DEFAULT 1,
                    window_geometry TEXT NOT NULL DEFAULT '1320x800',
                    ui_mode TEXT NOT NULL DEFAULT 'Sade',
                    active_filter TEXT NOT NULL DEFAULT 'all',
                    extra_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vod_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    vod_id TEXT NOT NULL,
                    channel_slug TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    position_seconds REAL NOT NULL DEFAULT 0.0,
                    duration_seconds REAL NOT NULL DEFAULT 0.0,
                    thumbnail_url TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, platform, vod_id)
                );
                CREATE INDEX IF NOT EXISTS idx_vod_history_user_updated
                    ON vod_history(user_id, updated_at DESC);

                CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------ satır dönüştürücüler
    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> User:
        return User(
            id=int(row["id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            email=row["email"],
            avatar_url=row["avatar_url"],
            auth_provider=str(row["auth_provider"]),
            theme_preference=str(row["theme_preference"]),
            created_at=str(row["created_at"]),
            last_login_at=str(row["last_login_at"]),
        )

    @staticmethod
    def _row_to_linked_account(row: sqlite3.Row) -> LinkedAccount:
        scopes_raw = _safe_json_loads(row["scopes_json"], [])
        return LinkedAccount(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            platform=str(row["platform"]),
            platform_user_id=str(row["platform_user_id"]),
            platform_username=str(row["platform_username"]),
            display_name=str(row["display_name"]),
            avatar_url=row["avatar_url"],
            access_token=unprotect_secret(str(row["access_token_enc"] or "")),
            refresh_token=unprotect_secret(str(row["refresh_token_enc"] or "")),
            expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
            scopes=tuple(str(s) for s in scopes_raw),
            link_method=str(row["link_method"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_channel(row: sqlite3.Row) -> ChannelInfo:
        return ChannelInfo(
            platform=str(row["platform"]),
            channel_slug=str(row["channel_slug"]),
            display_name=str(row["display_name"]),
            platform_channel_id=row["platform_channel_id"],
            chatroom_id=row["chatroom_id"],
            avatar_url=row["avatar_url"],
            is_live=bool(row["is_live"]),
            viewer_count=int(row["viewer_count"] or 0),
            stream_title=str(row["stream_title"] or ""),
            category=str(row["category"] or ""),
            thumbnail_url=row["thumbnail_url"],
            started_at=row["started_at"],
            source=str(row["source"]),
            last_checked_at=(
                float(row["last_checked_at"]) if row["last_checked_at"] is not None else None
            ),
            extra=_safe_json_loads(row["extra_json"], {}),
        )

    @staticmethod
    def _row_to_preferences(row: sqlite3.Row) -> UserPreferences:
        return UserPreferences(
            user_id=int(row["user_id"]),
            scaler=str(row["scaler"]),
            quality=str(row["quality"]),
            shader_enabled=bool(row["shader_enabled"]),
            volume=int(row["volume"]),
            boost=int(row["boost"]),
            muted=bool(row["muted"]),
            playback_speed=float(row["playback_speed"]),
            chat_open=bool(row["chat_open"]),
            chat_delay_auto=bool(row["chat_delay_auto"]),
            chat_delay=float(row["chat_delay"]),
            notifications_enabled=bool(row["notifications_enabled"]),
            open_last_channel=bool(row["open_last_channel"]),
            last_platform=str(row["last_platform"]),
            last_channel=str(row["last_channel"]),
            fullscreen=bool(row["fullscreen"]),
            maximized=bool(row["maximized"]),
            window_geometry=str(row["window_geometry"]),
            ui_mode=str(row["ui_mode"]),
            active_filter=str(row["active_filter"]),
            extra=_safe_json_loads(row["extra_json"], {}),
        )

    @staticmethod
    def _row_to_vod(row: sqlite3.Row) -> VodInfo:
        return VodInfo(
            platform=str(row["platform"]),
            vod_id=str(row["vod_id"]),
            channel_slug=str(row["channel_slug"]),
            title=str(row["title"]),
            url=str(row["url"]),
            duration_seconds=float(row["duration_seconds"] or 0.0),
            thumbnail_url=row["thumbnail_url"],
            published_at=str(row["updated_at"]),
            resume_position=float(row["position_seconds"] or 0.0),
        )

    # ------------------------------------------------------------------ kullanıcılar
    def create_user(
        self,
        username: str,
        display_name: str,
        email: str | None = None,
        password_hash: str | None = None,
        password_salt: str | None = None,
        avatar_url: str | None = None,
        auth_provider: str = "local",
        google_sub: str | None = None,
        theme_preference: str = "dark",
    ) -> User:
        """Yeni bir kullanıcı oluşturur ve varsayılan tercih satırını hazırlar."""
        now = _utc_now_iso()
        clean_email = email.strip() if email and email.strip() else None
        clean_theme = theme_preference if theme_preference in _VALID_THEMES else "dark"

        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO users (
                    username, display_name, email, password_hash, password_salt,
                    avatar_url, auth_provider, google_sub, theme_preference,
                    created_at, last_login_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    username.strip(),
                    display_name.strip() or username.strip(),
                    clean_email,
                    password_hash,
                    password_salt,
                    avatar_url,
                    auth_provider,
                    google_sub,
                    clean_theme,
                    now,
                    now,
                ),
            )
            user_id = int(cur.lastrowid)
            conn.execute(
                "INSERT OR IGNORE INTO user_preferences (user_id, updated_at) VALUES (?, ?)",
                (user_id, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row)

    def get_user_by_id(self, user_id: int) -> User | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_username(self, username: str) -> User | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_email(self, email: str) -> User | None:
        cleaned = email.strip()
        if not cleaned:
            return None
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM users WHERE email = ? COLLATE NOCASE",
                (cleaned,),
            ).fetchone()
        return self._row_to_user(row) if row else None

    def get_user_by_google_sub(self, google_sub: str) -> User | None:
        if not google_sub:
            return None
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM users WHERE google_sub = ?",
                (google_sub,),
            ).fetchone()
        return self._row_to_user(row) if row else None

    def get_user_credentials(
        self, username_or_email: str
    ) -> tuple[User, str | None, str | None] | None:
        """Kullanıcı adı veya e-posta ile kullanıcıyı ve parola özetini döner."""
        identifier = username_or_email.strip()
        if not identifier:
            return None
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                """
                SELECT * FROM users
                WHERE username = ? COLLATE NOCASE OR email = ? COLLATE NOCASE
                LIMIT 1
                """,
                (identifier, identifier),
            ).fetchone()
        if not row:
            return None
        return self._row_to_user(row), row["password_hash"], row["password_salt"]

    def get_user_credentials_by_id(
        self, user_id: int
    ) -> tuple[User, str | None, str | None, str | None] | None:
        """Kullanıcı kimliği ile kullanıcıyı, parola özetini ve Google sub bilgisini döner."""
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM users WHERE id = ? LIMIT 1",
                (user_id,),
            ).fetchone()
        if not row:
            return None
        return (
            self._row_to_user(row),
            row["password_hash"],
            row["password_salt"],
            row["google_sub"],
        )

    def get_user_credentials_by_email(
        self, email: str
    ) -> tuple[User, str | None, str | None, str | None] | None:
        """E-posta adresi ile kullanıcıyı, parola özetini ve Google sub bilgisini döner."""
        cleaned = email.strip()
        if not cleaned:
            return None
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM users WHERE email = ? COLLATE NOCASE LIMIT 1",
                (cleaned,),
            ).fetchone()
        if not row:
            return None
        return (
            self._row_to_user(row),
            row["password_hash"],
            row["password_salt"],
            row["google_sub"],
        )

    def list_users(self) -> list[User]:
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                "SELECT * FROM users ORDER BY last_login_at DESC, id ASC"
            ).fetchall()
        return [self._row_to_user(r) for r in rows]

    def update_user_last_login(self, user_id: int) -> None:
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET last_login_at = ? WHERE id = ?",
                    (_utc_now_iso(), user_id),
                )

    def update_user_theme(self, user_id: int, theme: str) -> User | None:
        clean_theme = theme if theme in _VALID_THEMES else "dark"
        with self._lock:
            if self._closed:
                return None
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET theme_preference = ? WHERE id = ?",
                    (clean_theme, user_id),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def update_user_profile(
        self,
        user_id: int,
        display_name: str | None = None,
        avatar_url: str | None = None,
        email: str | None = None,
        google_sub: str | None = None,
    ) -> User | None:
        updates: list[str] = []
        params: list[Any] = []
        if display_name is not None:
            updates.append("display_name = ?")
            params.append(display_name.strip())
        if avatar_url is not None:
            updates.append("avatar_url = ?")
            params.append(avatar_url)
        if email is not None:
            updates.append("email = ?")
            params.append(email.strip() or None)
        if google_sub is not None:
            updates.append("google_sub = ?")
            params.append(google_sub)
        if not updates:
            return self.get_user_by_id(user_id)

        params.append(user_id)
        with self._lock:
            if self._closed:
                return None
            with self._tx() as conn:
                conn.execute(
                    f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
                    tuple(params),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def update_user_avatar(self, user_id: int, avatar_url: str | None) -> User | None:
        clean = (avatar_url or "").strip() or None
        with self._lock:
            if self._closed:
                return None
            with self._tx() as conn:
                conn.execute(
                    "UPDATE users SET avatar_url = ? WHERE id = ?",
                    (clean, user_id),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._row_to_user(row) if row else None

    def update_user_password(
        self, user_id: int, password_hash: str, password_salt: str
    ) -> bool:
        """Kullanıcının parola özetini ve tuzunu günceller."""
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute(
                    "UPDATE users SET password_hash = ?, password_salt = ? WHERE id = ?",
                    (password_hash, password_salt, user_id),
                )
        return cur.rowcount > 0

    def delete_user_app_state(self, user_id: int) -> None:
        """Belirtilen kullanıcıya ait app_state kayıtlarını temizler."""
        keys = (
            f"session_token_user_{user_id}",
            f"quick_switch_allowed_user_{user_id}",
            f"kick_session_token_user_{user_id}",
            f"recent_emotes_kick_user_{user_id}",
            f"recent_emotes_twitch_user_{user_id}",
            f"theme_id_user_{user_id}",
            f"legacy_prefs_imported_{user_id}",
            f"auto_imported_kanallar_{user_id}",
            f"saved_stream_tabs_user_{user_id}",
        )
        placeholders = ",".join("?" for _ in keys)
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute(f"DELETE FROM app_state WHERE key IN ({placeholders})", keys)

    def delete_user(self, user_id: int) -> bool:
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------ oturumlar
    def create_session(self, user_id: int, token_hash: str, expires_at: str) -> int:
        now = _utc_now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO sessions (user_id, token_hash, created_at, expires_at, last_seen_at, revoked)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (user_id, token_hash, now, expires_at, now),
            )
            return int(cur.lastrowid)

    def get_active_session(self, token_hash: str) -> tuple[User, dict[str, Any]] | None:
        """Geçerli ve süresi dolmamış oturumu kullanıcı bilgisiyle döner."""
        if not token_hash:
            return None
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                """
                SELECT s.id AS session_id, s.token_hash, s.created_at AS s_created_at,
                       s.expires_at, s.last_seen_at, s.revoked,
                       u.*
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.revoked = 0
                LIMIT 1
                """,
                (token_hash,),
            ).fetchone()
        if not row:
            return None
        expires_dt = _parse_iso_utc(str(row["expires_at"]))
        if expires_dt is None or expires_dt <= datetime.now(timezone.utc):
            self.revoke_session(token_hash)
            return None
        session_info = {
            "id": int(row["session_id"]),
            "token_hash": str(row["token_hash"]),
            "created_at": str(row["s_created_at"]),
            "expires_at": str(row["expires_at"]),
            "last_seen_at": str(row["last_seen_at"]),
            "revoked": bool(row["revoked"]),
        }
        return self._row_to_user(row), session_info

    def touch_session(self, token_hash: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ? AND revoked = 0",
                    (_utc_now_iso(), token_hash),
                )

    def revoke_session(self, token_hash: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute(
                    "UPDATE sessions SET revoked = 1 WHERE token_hash = ?",
                    (token_hash,),
                )
        return cur.rowcount > 0

    def revoke_user_sessions(self, user_id: int) -> int:
        with self._lock:
            if self._closed:
                return 0
            with self._tx() as conn:
                cur = conn.execute(
                    "UPDATE sessions SET revoked = 1 WHERE user_id = ? AND revoked = 0",
                    (user_id,),
                )
        return cur.rowcount

    # ------------------------------------------------------------------ bağlı hesaplar
    def upsert_linked_account(
        self,
        user_id: int,
        platform: str,
        platform_user_id: str,
        platform_username: str,
        display_name: str,
        access_token: str = "",
        refresh_token: str = "",
        expires_at: float | None = None,
        scopes: Sequence[str] = (),
        avatar_url: str | None = None,
        link_method: str = "oauth",
    ) -> LinkedAccount:
        """Bağlı platform hesabını belirteçleri DPAPI ile şifreleyerek kaydeder/günceller."""
        now = _utc_now_iso()
        plat = platform.strip().lower()
        clean_uid = str(platform_user_id).strip()
        clean_username = (
            platform_username.strip()
            or display_name.strip()
            or clean_uid
            or plat
        )
        clean_display = display_name.strip() or clean_username
        access_enc = protect_secret(access_token) if access_token else ""
        refresh_enc = protect_secret(refresh_token) if refresh_token else ""
        scopes_json = json.dumps(list(scopes), ensure_ascii=False)

        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO linked_accounts (
                    user_id, platform, platform_user_id, platform_username,
                    display_name, avatar_url, access_token_enc, refresh_token_enc,
                    expires_at, scopes_json, link_method, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, platform) DO UPDATE SET
                    platform_user_id = excluded.platform_user_id,
                    platform_username = excluded.platform_username,
                    display_name = excluded.display_name,
                    avatar_url = COALESCE(excluded.avatar_url, linked_accounts.avatar_url),
                    access_token_enc = excluded.access_token_enc,
                    refresh_token_enc = CASE
                        WHEN excluded.refresh_token_enc != '' THEN excluded.refresh_token_enc
                        WHEN excluded.platform_user_id = linked_accounts.platform_user_id THEN linked_accounts.refresh_token_enc
                        ELSE ''
                    END,
                    expires_at = excluded.expires_at,
                    scopes_json = excluded.scopes_json,
                    link_method = excluded.link_method,
                    updated_at = excluded.updated_at
                """,
                (
                    user_id,
                    plat,
                    clean_uid or clean_username,
                    clean_username,
                    clean_display,
                    avatar_url,
                    access_enc,
                    refresh_enc,
                    expires_at,
                    scopes_json,
                    link_method,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM linked_accounts WHERE user_id = ? AND platform = ?",
                (user_id, plat),
            ).fetchone()
        return self._row_to_linked_account(row)

    def get_linked_account(self, user_id: int, platform: str) -> LinkedAccount | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                "SELECT * FROM linked_accounts WHERE user_id = ? AND platform = ?",
                (user_id, platform.strip().lower()),
            ).fetchone()
        return self._row_to_linked_account(row) if row else None

    def list_linked_accounts(self, user_id: int) -> list[LinkedAccount]:
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                "SELECT * FROM linked_accounts WHERE user_id = ? ORDER BY platform ASC",
                (user_id,),
            ).fetchall()
        return [self._row_to_linked_account(r) for r in rows]

    def update_linked_account_tokens(
        self,
        user_id: int,
        platform: str,
        access_token: str,
        refresh_token: str | None = None,
        expires_at: float | None = None,
        scopes: Sequence[str] | None = None,
    ) -> LinkedAccount | None:
        plat = platform.strip().lower()
        updates = ["access_token_enc = ?", "updated_at = ?"]
        params: list[Any] = [protect_secret(access_token), _utc_now_iso()]
        if refresh_token:
            updates.append("refresh_token_enc = ?")
            params.append(protect_secret(refresh_token))
        if expires_at is not None:
            updates.append("expires_at = ?")
            params.append(expires_at)
        if scopes is not None:
            updates.append("scopes_json = ?")
            params.append(json.dumps(list(scopes), ensure_ascii=False))
        params.extend([user_id, plat])

        with self._lock:
            if self._closed:
                return None
            with self._tx() as conn:
                conn.execute(
                    f"UPDATE linked_accounts SET {', '.join(updates)} WHERE user_id = ? AND platform = ?",
                    tuple(params),
                )
                row = conn.execute(
                    "SELECT * FROM linked_accounts WHERE user_id = ? AND platform = ?",
                    (user_id, plat),
                ).fetchone()
        return self._row_to_linked_account(row) if row else None

    def delete_linked_account(self, user_id: int, platform: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute(
                    "DELETE FROM linked_accounts WHERE user_id = ? AND platform = ?",
                    (user_id, platform.strip().lower()),
                )
        return cur.rowcount > 0

    def cleanup_legacy_credentials(self) -> dict[str, int]:
        """Kullanılmayan eski oturum ve parola kalıntılarını güvenli şekilde temizler."""
        with self._lock:
            if self._closed:
                return {"sessions_deleted": 0, "passwords_cleared": 0}
            with self._tx() as conn:
                s_cur = conn.execute("DELETE FROM sessions")
                p_cur = conn.execute(
                    "UPDATE users SET password_hash = NULL, password_salt = NULL "
                    "WHERE password_hash IS NOT NULL OR password_salt IS NOT NULL"
                )
        return {
            "sessions_deleted": int(s_cur.rowcount or 0),
            "passwords_cleared": int(p_cur.rowcount or 0),
        }

    # ------------------------------------------------------------------ takip edilen kanallar
    def upsert_oauth_channels(
        self,
        user_id: int,
        platform: str,
        channels: Sequence[ChannelInfo],
        prune_stale_oauth: bool = True,
    ) -> list[ChannelInfo]:
        """OAuth ile gelen kanalları eşitler; manuel ve legacy kanalları asla silmez."""
        now = _utc_now_iso()
        plat = platform.strip().lower()
        incoming_slugs: set[str] = set()

        with self._lock:
            if self._closed:
                return []
            with self._tx() as conn:
                for ch in channels:
                    slug = ch.channel_slug.strip().lower()
                    if not slug:
                        continue
                    incoming_slugs.add(slug)

                    existing = conn.execute(
                        """
                        SELECT source, extra_json, is_live, viewer_count, stream_title,
                               category, thumbnail_url, started_at, last_checked_at
                        FROM followed_channels
                        WHERE user_id = ? AND platform = ? AND channel_slug = ?
                        """,
                        (user_id, plat, slug),
                    ).fetchone()

                    merged_extra = _safe_json_loads(existing["extra_json"], {}) if existing else {}
                    if ch.extra:
                        merged_extra.update(ch.extra)
                    extra_json = json.dumps(merged_extra, ensure_ascii=False)

                    if existing:
                        update_live = ch.last_checked_at is not None or ch.is_live
                        conn.execute(
                            """
                            UPDATE followed_channels SET
                                display_name = ?,
                                platform_channel_id = COALESCE(?, platform_channel_id),
                                chatroom_id = COALESCE(?, chatroom_id),
                                avatar_url = COALESCE(?, avatar_url),
                                is_live = ?,
                                viewer_count = ?,
                                stream_title = ?,
                                category = ?,
                                thumbnail_url = ?,
                                started_at = ?,
                                last_checked_at = ?,
                                extra_json = ?,
                                updated_at = ?
                            WHERE user_id = ? AND platform = ? AND channel_slug = ?
                            """,
                            (
                                (ch.display_name or "").strip() or slug,
                                ch.platform_channel_id,
                                ch.chatroom_id,
                                ch.avatar_url,
                                int(ch.is_live) if update_live else int(existing["is_live"]),
                                int(ch.viewer_count) if update_live else int(existing["viewer_count"]),
                                ch.stream_title if update_live else str(existing["stream_title"]),
                                ch.category if update_live else str(existing["category"]),
                                ch.thumbnail_url if update_live else existing["thumbnail_url"],
                                ch.started_at if update_live else existing["started_at"],
                                ch.last_checked_at if update_live else existing["last_checked_at"],
                                extra_json,
                                now,
                                user_id,
                                plat,
                                slug,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO followed_channels (
                                user_id, platform, channel_slug, display_name,
                                platform_channel_id, chatroom_id, avatar_url,
                                is_live, viewer_count, stream_title, category,
                                thumbnail_url, started_at, source, last_checked_at,
                                extra_json, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'oauth', ?, ?, ?, ?)
                            """,
                            (
                                user_id,
                                plat,
                                slug,
                                (ch.display_name or "").strip() or slug,
                                ch.platform_channel_id,
                                ch.chatroom_id,
                                ch.avatar_url,
                                int(ch.is_live),
                                int(ch.viewer_count),
                                ch.stream_title,
                                ch.category,
                                ch.thumbnail_url,
                                ch.started_at,
                                ch.last_checked_at,
                                extra_json,
                                now,
                                now,
                            ),
                        )

                if prune_stale_oauth:
                    if incoming_slugs:
                        placeholders = ",".join("?" for _ in incoming_slugs)
                        conn.execute(
                            f"""
                            DELETE FROM followed_channels
                            WHERE user_id = ? AND platform = ? AND source = 'oauth'
                              AND channel_slug NOT IN ({placeholders})
                            """,
                            (user_id, plat, *incoming_slugs),
                        )
                    else:
                        conn.execute(
                            """
                            DELETE FROM followed_channels
                            WHERE user_id = ? AND platform = ? AND source = 'oauth'
                            """,
                            (user_id, plat),
                        )

        return self.list_channels(user_id, platform=plat)

    def add_manual_channel(
        self,
        user_id: int,
        platform: str,
        channel_slug: str,
        display_name: str | None = None,
        platform_channel_id: str | None = None,
        chatroom_id: str | None = None,
        avatar_url: str | None = None,
        source: str = "manual",
        extra: dict[str, Any] | None = None,
    ) -> ChannelInfo:
        """Manuel veya legacy bir kanalı ekler; varsa üst verisini koruyarak günceller."""
        now = _utc_now_iso()
        plat = platform.strip().lower()
        slug = channel_slug.strip().lower()
        clean_display = (display_name or channel_slug).strip() or slug
        clean_source = source if source in ("manual", "legacy", "oauth") else "manual"

        with self._tx() as conn:
            existing = conn.execute(
                """
                SELECT extra_json, display_name, source
                FROM followed_channels
                WHERE user_id = ? AND platform = ? AND channel_slug = ?
                """,
                (user_id, plat, slug),
            ).fetchone()

            if existing:
                merged_extra = _safe_json_loads(existing["extra_json"], {})
                if extra:
                    merged_extra.update(extra)
                # Kullanıcının açıkça manuel eklemesi source'u korur/manuel yapar
                next_source = existing["source"]
                if clean_source == "manual":
                    next_source = "manual"
                conn.execute(
                    """
                    UPDATE followed_channels SET
                        display_name = ?,
                        platform_channel_id = COALESCE(?, platform_channel_id),
                        chatroom_id = COALESCE(?, chatroom_id),
                        avatar_url = COALESCE(?, avatar_url),
                        source = ?,
                        extra_json = ?,
                        updated_at = ?
                    WHERE user_id = ? AND platform = ? AND channel_slug = ?
                    """,
                    (
                        (display_name or "").strip() or str(existing["display_name"]),
                        platform_channel_id,
                        chatroom_id,
                        avatar_url,
                        next_source,
                        json.dumps(merged_extra, ensure_ascii=False),
                        now,
                        user_id,
                        plat,
                        slug,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO followed_channels (
                        user_id, platform, channel_slug, display_name,
                        platform_channel_id, chatroom_id, avatar_url,
                        source, extra_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        plat,
                        slug,
                        clean_display,
                        platform_channel_id,
                        chatroom_id,
                        avatar_url,
                        clean_source,
                        json.dumps(extra or {}, ensure_ascii=False),
                        now,
                        now,
                    ),
                )

            row = conn.execute(
                """
                SELECT * FROM followed_channels
                WHERE user_id = ? AND platform = ? AND channel_slug = ?
                """,
                (user_id, plat, slug),
            ).fetchone()
        return self._row_to_channel(row)

    def remove_channel(self, user_id: int, platform: str, channel_slug: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute(
                    """
                    DELETE FROM followed_channels
                    WHERE user_id = ? AND platform = ? AND channel_slug = ?
                    """,
                    (user_id, platform.strip().lower(), channel_slug.strip().lower()),
                )
        return cur.rowcount > 0

    def clear_platform_channels(self, user_id: int, platform: str) -> int:
        """Belirtilen kullanıcının seçili platformdaki tüm kanallarını siler."""
        with self._lock:
            if self._closed:
                return 0
            with self._tx() as conn:
                cur = conn.execute(
                    """
                    DELETE FROM followed_channels
                    WHERE user_id = ? AND platform = ?
                    """,
                    (user_id, platform.strip().lower()),
                )
        return int(cur.rowcount)

    def get_channel(
        self, user_id: int, platform: str, channel_slug: str
    ) -> ChannelInfo | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                """
                SELECT * FROM followed_channels
                WHERE user_id = ? AND platform = ? AND channel_slug = ?
                """,
                (user_id, platform.strip().lower(), channel_slug.strip().lower()),
            ).fetchone()
        return self._row_to_channel(row) if row else None

    def update_channels_live_state_batch(
        self,
        user_id: int,
        channels: Sequence[ChannelInfo],
    ) -> None:
        """Tüm canlı durum güncellemelerini tek kilit ve tek SQLite işleminde yazar."""
        if not channels:
            return
        checked_at = time.time()
        now = _utc_now_iso()

        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                rows = conn.execute(
                    """
                    SELECT platform, channel_slug, extra_json FROM followed_channels
                    WHERE user_id = ?
                    """,
                    (user_id,),
                ).fetchall()
                if not rows:
                    return
                existing_extras: dict[tuple[str, str], str] = {
                    (str(r["platform"]), str(r["channel_slug"])): str(r["extra_json"] or "{}")
                    for r in rows
                }

                params_batch: list[tuple[Any, ...]] = []
                for ch in channels:
                    plat = ch.platform.strip().lower()
                    slug = ch.channel_slug.strip().lower()
                    key = (plat, slug)
                    raw_extra = existing_extras.get(key)
                    if raw_extra is None:
                        continue
                    if ch.extra:
                        merged_extra = _safe_json_loads(raw_extra, {})
                        merged_extra.update(ch.extra)
                        extra_json = json.dumps(merged_extra, ensure_ascii=False)
                        existing_extras[key] = extra_json
                    else:
                        extra_json = raw_extra

                    is_live = bool(ch.is_live)
                    params_batch.append(
                        (
                            int(is_live),
                            int(ch.viewer_count) if is_live else 0,
                            ch.stream_title if is_live else "",
                            ch.category if is_live else "",
                            ch.thumbnail_url if is_live else None,
                            ch.started_at if is_live else None,
                            ch.chatroom_id,
                            ch.avatar_url,
                            (ch.display_name or "").strip() or None,
                            checked_at,
                            extra_json,
                            now,
                            user_id,
                            plat,
                            slug,
                        )
                    )

                if not params_batch:
                    return
                conn.executemany(
                    """
                    UPDATE followed_channels SET
                        is_live = ?,
                        viewer_count = ?,
                        stream_title = ?,
                        category = ?,
                        thumbnail_url = ?,
                        started_at = ?,
                        chatroom_id = COALESCE(?, chatroom_id),
                        avatar_url = COALESCE(?, avatar_url),
                        display_name = COALESCE(?, display_name),
                        last_checked_at = ?,
                        extra_json = ?,
                        updated_at = ?
                    WHERE user_id = ? AND platform = ? AND channel_slug = ?
                    """,
                    params_batch,
                )

    def update_channel_live_state(
        self,
        user_id: int,
        platform: str,
        channel_slug: str,
        is_live: bool,
        viewer_count: int = 0,
        stream_title: str = "",
        category: str = "",
        thumbnail_url: str | None = None,
        started_at: str | None = None,
        chatroom_id: str | None = None,
        avatar_url: str | None = None,
        display_name: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        plat = platform.strip().lower()
        slug = channel_slug.strip().lower()
        checked_at = time.time()
        now = _utc_now_iso()

        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                existing = conn.execute(
                    """
                    SELECT extra_json FROM followed_channels
                    WHERE user_id = ? AND platform = ? AND channel_slug = ?
                    """,
                    (user_id, plat, slug),
                ).fetchone()
                if not existing:
                    return
                merged_extra = _safe_json_loads(existing["extra_json"], {})
                if extra:
                    merged_extra.update(extra)
                conn.execute(
                    """
                    UPDATE followed_channels SET
                        is_live = ?,
                        viewer_count = ?,
                        stream_title = ?,
                        category = ?,
                        thumbnail_url = ?,
                        started_at = ?,
                        chatroom_id = COALESCE(?, chatroom_id),
                        avatar_url = COALESCE(?, avatar_url),
                        display_name = COALESCE(?, display_name),
                        last_checked_at = ?,
                        extra_json = ?,
                        updated_at = ?
                    WHERE user_id = ? AND platform = ? AND channel_slug = ?
                    """,
                    (
                        int(is_live),
                        int(viewer_count) if is_live else 0,
                        stream_title if is_live else "",
                        category if is_live else "",
                        thumbnail_url if is_live else None,
                        started_at if is_live else None,
                        chatroom_id,
                        avatar_url,
                        (display_name or "").strip() or None,
                        checked_at,
                        json.dumps(merged_extra, ensure_ascii=False),
                        now,
                        user_id,
                        plat,
                        slug,
                    ),
                )

    def list_channels(
        self,
        user_id: int,
        platform: str | None = None,
        live_only: bool = False,
    ) -> list[ChannelInfo]:
        clauses = ["user_id = ?"]
        params: list[Any] = [user_id]
        if platform:
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        if live_only:
            clauses.append("is_live = 1")
        query = (
            f"SELECT * FROM followed_channels WHERE {' AND '.join(clauses)} "
            "ORDER BY is_live DESC, viewer_count DESC, LOWER(display_name) ASC"
        )
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(query, tuple(params)).fetchall()
        return [self._row_to_channel(r) for r in rows]

    # ------------------------------------------------------------------ kullanıcı tercihleri
    def get_or_create_preferences(self, user_id: int) -> UserPreferences:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM user_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                conn.execute(
                    "INSERT INTO user_preferences (user_id, updated_at) VALUES (?, ?)",
                    (user_id, _utc_now_iso()),
                )
                row = conn.execute(
                    "SELECT * FROM user_preferences WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
        return self._row_to_preferences(row)

    def save_preferences(self, prefs: UserPreferences) -> UserPreferences:
        now = _utc_now_iso()
        with self._lock:
            if self._closed:
                return prefs
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO user_preferences (
                        user_id, scaler, quality, shader_enabled,
                        volume, boost, muted, playback_speed, chat_open,
                        chat_delay_auto, chat_delay, notifications_enabled,
                        open_last_channel, last_platform, last_channel,
                        fullscreen, maximized, window_geometry, ui_mode,
                        active_filter, extra_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        scaler = excluded.scaler,
                        quality = excluded.quality,
                        shader_enabled = excluded.shader_enabled,
                        volume = excluded.volume,
                        boost = excluded.boost,
                        muted = excluded.muted,
                        playback_speed = excluded.playback_speed,
                        chat_open = excluded.chat_open,
                        chat_delay_auto = excluded.chat_delay_auto,
                        chat_delay = excluded.chat_delay,
                        notifications_enabled = excluded.notifications_enabled,
                        open_last_channel = excluded.open_last_channel,
                        last_platform = excluded.last_platform,
                        last_channel = excluded.last_channel,
                        fullscreen = excluded.fullscreen,
                        maximized = excluded.maximized,
                        window_geometry = excluded.window_geometry,
                        ui_mode = excluded.ui_mode,
                        active_filter = excluded.active_filter,
                        extra_json = excluded.extra_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        prefs.user_id,
                        prefs.scaler,
                        prefs.quality,
                        int(prefs.shader_enabled),
                        int(max(0, min(100, prefs.volume))),
                        int(prefs.boost),
                        int(prefs.muted),
                        float(prefs.playback_speed),
                        int(prefs.chat_open),
                        int(prefs.chat_delay_auto),
                        float(prefs.chat_delay),
                        int(prefs.notifications_enabled),
                        int(prefs.open_last_channel),
                        prefs.last_platform,
                        prefs.last_channel,
                        int(prefs.fullscreen),
                        int(prefs.maximized),
                        prefs.window_geometry,
                        prefs.ui_mode,
                        prefs.active_filter,
                        json.dumps(prefs.extra or {}, ensure_ascii=False),
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM user_preferences WHERE user_id = ?",
                    (prefs.user_id,),
                ).fetchone()
        return self._row_to_preferences(row)

    # ------------------------------------------------------------------ VOD geçmişi
    def upsert_vod_position(
        self,
        user_id: int,
        platform: str,
        vod_id: str,
        position_seconds: float,
        duration_seconds: float = 0.0,
        channel_slug: str = "",
        title: str = "",
        url: str = "",
        thumbnail_url: str | None = None,
    ) -> None:
        plat = platform.strip().lower()
        vid = str(vod_id).strip()
        if not vid:
            return
        now = _utc_now_iso()
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO vod_history (
                        user_id, platform, vod_id, channel_slug, title, url,
                        position_seconds, duration_seconds, thumbnail_url, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, platform, vod_id) DO UPDATE SET
                        channel_slug = CASE WHEN excluded.channel_slug != '' THEN excluded.channel_slug ELSE vod_history.channel_slug END,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE vod_history.title END,
                        url = CASE WHEN excluded.url != '' THEN excluded.url ELSE vod_history.url END,
                        position_seconds = excluded.position_seconds,
                        duration_seconds = CASE WHEN excluded.duration_seconds > 0 THEN excluded.duration_seconds ELSE vod_history.duration_seconds END,
                        thumbnail_url = COALESCE(excluded.thumbnail_url, vod_history.thumbnail_url),
                        updated_at = excluded.updated_at
                    """,
                    (
                        user_id,
                        plat,
                        vid,
                        channel_slug.strip().lower(),
                        title.strip(),
                        url.strip(),
                        max(0.0, float(position_seconds)),
                        max(0.0, float(duration_seconds)),
                        thumbnail_url,
                        now,
                    ),
                )

    def get_vod_position(self, user_id: int, platform: str, vod_id: str) -> float:
        with self._lock:
            if self._closed:
                return 0.0
            row = self._conn.execute(
                """
                SELECT position_seconds FROM vod_history
                WHERE user_id = ? AND platform = ? AND vod_id = ?
                """,
                (user_id, platform.strip().lower(), str(vod_id).strip()),
            ).fetchone()
        return float(row["position_seconds"]) if row else 0.0

    def list_vods(
        self,
        user_id: int,
        platform: str | None = None,
        limit: int = 50,
    ) -> list[VodInfo]:
        clauses = ["user_id = ?"]
        params: list[Any] = [user_id]
        if platform:
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        params.append(max(1, int(limit)))
        with self._lock:
            if self._closed:
                return []
            rows = self._conn.execute(
                f"""
                SELECT * FROM vod_history
                WHERE {' AND '.join(clauses)}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._row_to_vod(r) for r in rows]

    def delete_vod(self, user_id: int, platform: str, vod_id: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            with self._tx() as conn:
                cur = conn.execute(
                    "DELETE FROM vod_history WHERE user_id = ? AND platform = ? AND vod_id = ?",
                    (user_id, platform.strip().lower(), str(vod_id).strip()),
                )
        return cur.rowcount > 0

    # ------------------------------------------------------------------ uygulama durumu
    def get_app_state(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            if self._closed:
                return default
            row = self._conn.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else default

    def set_app_state(self, key: str, value: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO app_state (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, str(value), _utc_now_iso()),
                )

    def delete_app_state(self, key: str) -> None:
        with self._lock:
            if self._closed:
                return
            with self._tx() as conn:
                conn.execute("DELETE FROM app_state WHERE key = ?", (key,))
