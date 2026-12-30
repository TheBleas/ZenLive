"""Twitch ve Kick OAuth yöneticileri ile Kick kullanıcı adı bağlantısı."""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from typing import Any

from core.models import OAuthResult
from auth.oauth_server import (
    OAuthLoopbackServer,
    OAuthPortInUseError,
    generate_pkce,
    generate_state,
    http_request_json,
)
from core.config import ENV_PATH, NO_WINDOW, USER_AGENT, get_env, get_env_int

try:
    from curl_cffi import requests as _curl_cffi
except Exception:
    _curl_cffi = None

_log = logging.getLogger(__name__)

TWITCH_SETUP_GUIDE = f"""Twitch OAuth bağlantısı için .env yapılandırması gerekiyor:
1. https://dev.twitch.tv/console/apps adresinde yeni bir uygulama kaydedin.
2. OAuth Redirect URL alanına http://localhost:17563/callback ekleyin.
3. Kategori olarak "Application Integration" veya "Other" seçin.
4. Aşağıdaki satırları şu dosyaya ekleyin:
   {ENV_PATH}
   TWITCH_CLIENT_ID=BURAYA_CLIENT_ID
   TWITCH_CLIENT_SECRET=BURAYA_CLIENT_SECRET
   TWITCH_REDIRECT_PORT=17563
5. Kaydettikten sonra Twitch hesabınızı tekrar bağlayın."""

KICK_SETUP_GUIDE = f"""Kick OAuth 2.1 bağlantısı için .env yapılandırması gerekiyor:
1. Kick geliştirici portalından yeni bir OAuth uygulaması oluşturun.
2. Redirect URI alanına http://127.0.0.1:17564/callback ekleyin.
3. İzinler (scopes): user:read channel:read
4. Aşağıdaki satırları şu dosyaya ekleyin:
   {ENV_PATH}
   KICK_CLIENT_ID=BURAYA_CLIENT_ID
   KICK_CLIENT_SECRET=BURAYA_CLIENT_SECRET
   KICK_REDIRECT_PORT=17564
Not: Geliştirici uygulaması olmadan da "Kullanıcı adı ile bağlan" seçeneğini kullanabilirsiniz."""

_KICK_URL_RE = re.compile(r"kick\.com/([A-Za-z0-9_-]+)", re.IGNORECASE)
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{2,50}$")


def _compute_expires_at(tokens: dict[str, Any]) -> float | None:
    expires_in = tokens.get("expires_in")
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        return time.time() + float(expires_in)
    return None


def _normalize_kick_username(raw: str) -> str:
    text = raw.strip()
    match = _KICK_URL_RE.search(text)
    if match:
        return match.group(1).lower()
    text = text.lstrip("@").strip("/").lower()
    return text


class TwitchOAuthManager:
    """Twitch OAuth 2.0 (Authorization Code veya secretsiz Implicit) yöneticisi."""

    AUTH_ENDPOINT = "https://id.twitch.tv/oauth2/authorize"
    TOKEN_ENDPOINT = "https://id.twitch.tv/oauth2/token"
    VALIDATE_ENDPOINT = "https://id.twitch.tv/oauth2/validate"
    REVOKE_ENDPOINT = "https://id.twitch.tv/oauth2/revoke"
    USERS_ENDPOINT = "https://api.twitch.tv/helix/users"
    SCOPES: tuple[str, ...] = ("user:read:follows", "chat:read")

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_port: int | None = None,
    ) -> None:
        self._explicit_client_id = client_id
        self._explicit_client_secret = client_secret
        self._explicit_port = redirect_port
        self._lock = threading.Lock()
        self._active_server: OAuthLoopbackServer | None = None

    @property
    def client_id(self) -> str:
        return (
            self._explicit_client_id
            if self._explicit_client_id is not None
            else get_env("TWITCH_CLIENT_ID")
        ).strip()

    @property
    def client_secret(self) -> str:
        return (
            self._explicit_client_secret
            if self._explicit_client_secret is not None
            else get_env("TWITCH_CLIENT_SECRET")
        ).strip()

    @property
    def redirect_port(self) -> int:
        if self._explicit_port is not None:
            return self._explicit_port
        return get_env_int("TWITCH_REDIRECT_PORT", 17563)

    def is_configured(self) -> bool:
        """TWITCH_CLIENT_ID tanımlıysa True döner."""
        return bool(self.client_id)

    def cancel(self) -> None:
        """Etkin Twitch yetkilendirme beklemesini iptal eder."""
        with self._lock:
            server = self._active_server
        if server is not None:
            server.cancel()

    def build_auth_url(self, redirect_uri: str, state: str, *, response_type: str = "code") -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": response_type,
            "scope": " ".join(self.SCOPES),
            "state": state,
            "force_verify": "true",
        }
        return f"{self.AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"

    def exchange_code(self, code: str, redirect_uri: str) -> dict[str, Any]:
        payload = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        status, data, raw = http_request_json(
            self.TOKEN_ENDPOINT,
            method="POST",
            form_data=payload,
        )
        if status != 200 or "access_token" not in data:
            detail = data.get("message") or data.get("error") or raw or f"HTTP {status}"
            raise RuntimeError(f"Twitch belirteç değişimi başarısız: {detail}")
        return data

    def refresh_token(self, refresh_token: str) -> OAuthResult:
        """Mevcut Twitch yenileme belirteci ile yeni erişim belirteci alır."""
        if not self.client_id or not self.client_secret:
            return OAuthResult(
                ok=False,
                error="Twitch belirteci yenilemek için TWITCH_CLIENT_ID ve TWITCH_CLIENT_SECRET gerekli.",
                missing_config=True,
                setup_guide=TWITCH_SETUP_GUIDE,
            )
        if not refresh_token:
            return OAuthResult(ok=False, error="Twitch yenileme belirteci bulunamadı.")

        status, data, raw = http_request_json(
            self.TOKEN_ENDPOINT,
            method="POST",
            form_data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
        )
        if status != 200 or "access_token" not in data:
            detail = data.get("message") or data.get("error") or raw or f"HTTP {status}"
            return OAuthResult(ok=False, error=f"Twitch belirteci yenilenemedi: {detail}")
        data["expires_at"] = _compute_expires_at(data)
        return OAuthResult(ok=True, tokens=data)

    def validate_token(self, access_token: str) -> dict[str, Any] | None:
        """Twitch erişim belirtecini ve client_id eşleşmesini doğrular; geçersizse None döner."""
        if not access_token:
            return None
        status, data, _ = http_request_json(
            self.VALIDATE_ENDPOINT,
            method="GET",
            headers={"Authorization": f"OAuth {access_token}"},
        )
        if status != 200 or not isinstance(data, dict) or not data.get("user_id"):
            return None
        expected_cid = self.client_id
        if expected_cid:
            actual_cid = str(data.get("client_id") or "").strip()
            if not actual_cid or not hmac.compare_digest(actual_cid, expected_cid):
                return None
        return data

    def revoke_token(self, access_token: str) -> bool:
        """Twitch erişim belirtecini sunucuda iptal eder."""
        if not access_token or not self.client_id:
            return False
        status, _, _ = http_request_json(
            self.REVOKE_ENDPOINT,
            method="POST",
            form_data={"client_id": self.client_id, "token": access_token},
        )
        return status == 200

    def fetch_current_user(self, access_token: str) -> dict[str, Any]:
        """Twitch /helix/users uç noktasından bağlı kullanıcı profilini getirir."""
        status, data, raw = http_request_json(
            self.USERS_ENDPOINT,
            method="GET",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Client-Id": self.client_id,
            },
        )
        if status != 200 or not isinstance(data, dict):
            detail = (data.get("message") or data.get("error") if isinstance(data, dict) else "") or raw or f"HTTP {status}"
            raise RuntimeError(f"Twitch kullanıcı bilgisi alınamadı: {detail}")
        items = data.get("data")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            detail = data.get("message") or data.get("error") or raw or f"HTTP {status}"
            raise RuntimeError(f"Twitch kullanıcı bilgisi alınamadı: {detail}")
        user = items[0]
        uid = str(user.get("id", "")).strip()
        disp = str(user.get("display_name") or user.get("login") or uid).strip()
        uname = str(user.get("login") or disp or uid).strip()
        return {
            "id": uid or uname,
            "username": uname.lower(),
            "display_name": disp or uname,
            "avatar_url": user.get("profile_image_url"),
            "link_method": "oauth",
        }

    def authorize(
        self,
        timeout: float = 180.0,
        open_browser: bool = True,
        on_auth_url: Callable[[str], None] | None = None,
    ) -> OAuthResult:
        """Twitch OAuth geri dönüş akışını başlatır ve kullanıcı profiliyle belirteçleri döner."""
        if not self.is_configured():
            return OAuthResult(
                ok=False,
                error="Twitch OAuth yapılandırılmadı (TWITCH_CLIENT_ID eksik).",
                missing_config=True,
                setup_guide=TWITCH_SETUP_GUIDE,
            )

        use_code_flow = bool(self.client_secret)
        response_type = "code" if use_code_flow else "token"
        state = generate_state()
        server = OAuthLoopbackServer(
            port=self.redirect_port,
            host="127.0.0.1",
            callback_path="/callback",
            redirect_host="localhost",
            expected_state=state,
            allow_random_fallback=False,
        )
        with self._lock:
            if self._active_server is not None:
                return OAuthResult(ok=False, error="Zaten devam eden bir Twitch yetkilendirme akışı var.")
            self._active_server = server

        try:
            with server:
                auth_url = self.build_auth_url(
                    server.redirect_uri,
                    state,
                    response_type=response_type,
                )
                if on_auth_url:
                    on_auth_url(auth_url)
                if open_browser:
                    webbrowser.open(auth_url)
                callback = server.wait(timeout=timeout)
        except OAuthPortInUseError as exc:
            return OAuthResult(ok=False, error=str(exc))
        finally:
            with self._lock:
                if self._active_server is server:
                    self._active_server = None

        if callback.cancelled:
            return OAuthResult(ok=False, error="Twitch bağlantısı iptal edildi.")
        if callback.error:
            return OAuthResult(
                ok=False,
                error=callback.error_description or f"Twitch yetkilendirme hatası: {callback.error}",
            )
        if not hmac.compare_digest(callback.state, state):
            return OAuthResult(ok=False, error="OAuth güvenlik doğrulaması (state) başarısız oldu.")

        try:
            if use_code_flow:
                if not callback.code:
                    return OAuthResult(ok=False, error="Twitch yetkilendirme kodu alınamadı.")
                tokens = self.exchange_code(callback.code, server.redirect_uri)
                if not isinstance(tokens, dict) or not tokens.get("access_token"):
                    raise RuntimeError("Twitch belirteç yanıtı geçersiz.")
                tokens["expires_at"] = _compute_expires_at(tokens)
            else:
                if not callback.access_token:
                    return OAuthResult(ok=False, error="Twitch erişim belirteci alınamadı.")
                validated = self.validate_token(callback.access_token)
                if validated is None:
                    return OAuthResult(
                        ok=False,
                        error="Twitch erişim belirteci doğrulanamadı (client_id uyuşmuyor veya geçersiz).",
                    )
                tokens = {
                    "access_token": callback.access_token,
                    "refresh_token": "",
                    "scope": list(self.SCOPES),
                    "token_type": callback.raw_params.get("token_type", "bearer"),
                }
                if isinstance(validated.get("expires_in"), (int, float)):
                    tokens["expires_at"] = time.time() + float(validated["expires_in"])

            profile = self.fetch_current_user(str(tokens["access_token"]))
        except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
            return OAuthResult(ok=False, error=str(exc))

        return OAuthResult(ok=True, profile=profile, tokens=tokens)


class KickOAuthManager:
    """Kick OAuth 2.1 PKCE yöneticisi ve herkese açık kullanıcı adı bağlantı yedeği."""

    AUTH_ENDPOINT = "https://id.kick.com/oauth/authorize"
    TOKEN_ENDPOINT = "https://id.kick.com/oauth/token"
    REVOKE_ENDPOINT = "https://id.kick.com/oauth/revoke"
    USERS_ENDPOINT = "https://api.kick.com/public/v1/users"
    PUBLIC_CHANNEL_URL = "https://kick.com/api/v2/channels/{slug}"
    SCOPES: tuple[str, ...] = ("user:read", "channel:read")

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_port: int | None = None,
    ) -> None:
        self._explicit_client_id = client_id
        self._explicit_client_secret = client_secret
        self._explicit_port = redirect_port
        self._lock = threading.Lock()
        self._active_server: OAuthLoopbackServer | None = None

    @property
    def client_id(self) -> str:
        return (
            self._explicit_client_id
            if self._explicit_client_id is not None
            else get_env("KICK_CLIENT_ID")
        ).strip()

    @property
    def client_secret(self) -> str:
        return (
            self._explicit_client_secret
            if self._explicit_client_secret is not None
            else get_env("KICK_CLIENT_SECRET")
        ).strip()

    @property
    def redirect_port(self) -> int:
        if self._explicit_port is not None:
            return self._explicit_port
        return get_env_int("KICK_REDIRECT_PORT", 17564)

    def is_configured(self) -> bool:
        """KICK_CLIENT_ID tanımlıysa True döner."""
        return bool(self.client_id)

    def cancel(self) -> None:
        """Etkin Kick yetkilendirme beklemesini iptal eder."""
        with self._lock:
            server = self._active_server
        if server is not None:
            server.cancel()

    def build_auth_url(self, redirect_uri: str, code_challenge: str, state: str) -> str:
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.SCOPES),
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        return f"{self.AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"

    def exchange_code(
        self,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        payload: dict[str, str] = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret
        status, data, raw = http_request_json(
            self.TOKEN_ENDPOINT,
            method="POST",
            form_data=payload,
        )
        if status != 200 or "access_token" not in data:
            detail = data.get("error_description") or data.get("error") or raw or f"HTTP {status}"
            raise RuntimeError(f"Kick belirteç değişimi başarısız: {detail}")
        return data

    def refresh_token(self, refresh_token: str) -> OAuthResult:
        """Mevcut Kick yenileme belirteci ile yeni erişim belirteci alır."""
        if not self.client_id:
            return OAuthResult(
                ok=False,
                error="Kick belirteci yenilemek için KICK_CLIENT_ID gerekli.",
                missing_config=True,
                setup_guide=KICK_SETUP_GUIDE,
            )
        if not refresh_token:
            return OAuthResult(ok=False, error="Kick yenileme belirteci bulunamadı.")

        payload: dict[str, str] = {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "refresh_token": refresh_token,
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret
        status, data, raw = http_request_json(
            self.TOKEN_ENDPOINT,
            method="POST",
            form_data=payload,
        )
        if status != 200 or "access_token" not in data:
            detail = data.get("error_description") or data.get("error") or raw or f"HTTP {status}"
            return OAuthResult(ok=False, error=f"Kick belirteci yenilenemedi: {detail}")
        data["expires_at"] = _compute_expires_at(data)
        return OAuthResult(ok=True, tokens=data)

    def revoke_token(self, token: str, token_hint_type: str = "access_token") -> bool:
        """Kick belirtecini sunucuda iptal eder."""
        if not token:
            return False
        query = urllib.parse.urlencode({"token": token, "token_hint_type": token_hint_type})
        status, _, _ = http_request_json(f"{self.REVOKE_ENDPOINT}?{query}", method="POST")
        return status in (200, 204)

    def fetch_current_user(self, access_token: str) -> dict[str, Any]:
        """Kick public v1 users uç noktasından kullanıcı profilini döner."""
        status, data, raw = http_request_json(
            self.USERS_ENDPOINT,
            method="GET",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if status != 200 or not isinstance(data, dict):
            detail = (data.get("message") or data.get("error") if isinstance(data, dict) else "") or raw or f"HTTP {status}"
            raise RuntimeError(f"Kick kullanıcı bilgisi alınamadı: {detail}")

        payload = data.get("data")
        user: dict[str, Any]
        if isinstance(payload, list) and payload and isinstance(payload[0], dict):
            user = payload[0]
        elif isinstance(payload, dict):
            user = payload
        elif isinstance(data, dict) and any(k in data for k in ("user_id", "id", "name", "username", "slug")):
            user = data
        else:
            raise RuntimeError("Kick kullanıcı profili yanıt biçimi beklenmeyen yapıda.")

        uid = str(user.get("user_id") or user.get("id") or "").strip()
        raw_name = str(user.get("name") or user.get("username") or user.get("slug") or "").strip()
        if not raw_name:
            email = str(user.get("email") or "").strip()
            raw_name = email.split("@", 1)[0].strip() if "@" in email else (f"kick_{uid}" if uid else "kick_user")
        return {
            "id": uid or raw_name,
            "username": raw_name.lower(),
            "display_name": str(user.get("name") or raw_name),
            "avatar_url": user.get("profile_picture") or user.get("profile_pic"),
            "link_method": "oauth",
        }

    def authorize(
        self,
        timeout: float = 180.0,
        open_browser: bool = True,
        on_auth_url: Callable[[str], None] | None = None,
    ) -> OAuthResult:
        """Kick OAuth 2.1 PKCE geri dönüş akışını yürütür."""
        if not self.is_configured():
            return OAuthResult(
                ok=False,
                error="Kick OAuth yapılandırılmadı (KICK_CLIENT_ID eksik).",
                missing_config=True,
                setup_guide=KICK_SETUP_GUIDE,
            )

        verifier, challenge = generate_pkce()
        state = generate_state()
        server = OAuthLoopbackServer(
            port=self.redirect_port,
            host="127.0.0.1",
            callback_path="/callback",
            expected_state=state,
            allow_random_fallback=False,
        )
        with self._lock:
            if self._active_server is not None:
                return OAuthResult(ok=False, error="Zaten devam eden bir Kick yetkilendirme akışı var.")
            self._active_server = server

        try:
            with server:
                auth_url = self.build_auth_url(server.redirect_uri, challenge, state)
                if on_auth_url:
                    on_auth_url(auth_url)
                if open_browser:
                    webbrowser.open(auth_url)
                callback = server.wait(timeout=timeout)
        except OAuthPortInUseError as exc:
            return OAuthResult(ok=False, error=str(exc))
        finally:
            with self._lock:
                if self._active_server is server:
                    self._active_server = None

        if callback.cancelled:
            return OAuthResult(ok=False, error="Kick bağlantısı iptal edildi.")
        if callback.error:
            return OAuthResult(
                ok=False,
                error=callback.error_description or f"Kick yetkilendirme hatası: {callback.error}",
            )
        if not callback.code:
            return OAuthResult(ok=False, error="Kick yetkilendirme kodu alınamadı.")
        if not hmac.compare_digest(callback.state, state):
            return OAuthResult(ok=False, error="OAuth güvenlik doğrulaması (state) başarısız oldu.")

        try:
            tokens = self.exchange_code(callback.code, server.redirect_uri, verifier)
            if not isinstance(tokens, dict) or not tokens.get("access_token"):
                raise RuntimeError("Kick belirteç yanıtı geçersiz.")
            tokens["expires_at"] = _compute_expires_at(tokens)
            profile = self.fetch_current_user(str(tokens["access_token"]))
        except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
            return OAuthResult(ok=False, error=str(exc))

        return OAuthResult(ok=True, profile=profile, tokens=tokens)

    def _fetch_public_channel(self, url: str) -> tuple[int, dict[str, Any]]:
        """Cloudflare korumalı Kick v2 kanal API'sini 3 katmanlı (curl_cffi -> urllib -> curl.exe) sorgular."""
        headers = {"Accept": "application/json", "Referer": "https://kick.com/"}
        if _curl_cffi is not None:
            try:
                resp = _curl_cffi.get(url, impersonate="chrome", headers=headers, timeout=12.0)
                if resp.status_code == 200:
                    parsed = resp.json()
                    if isinstance(parsed, dict):
                        return 200, parsed
                if resp.status_code in (404, 410):
                    return int(resp.status_code), {}
            except Exception as exc:
                _log.debug("curl_cffi Kick kanal sorgusu hatası: %s", exc)

        status, data, _ = http_request_json(
            url,
            method="GET",
            headers={"Referer": "https://kick.com/"},
            timeout=12.0,
        )
        if status == 200 and data:
            return 200, data
        if status in (404, 410):
            return status, {}

        curl_exe = os.path.join(
            (os.environ.get("SystemRoot") or r"C:\Windows").strip(),
            "System32",
            "curl.exe",
        )
        if (
            url.startswith("https://")
            and not any(ch in url for ch in ("\r", "\n", "\x00"))
            and os.path.isfile(curl_exe)
        ):
            try:
                proc = subprocess.run(
                    [
                        curl_exe,
                        "-s",
                        "-L",
                        "--max-time",
                        "12",
                        "-A",
                        USER_AGENT,
                        "-H",
                        "Accept: application/json",
                        "-H",
                        "Referer: https://kick.com/",
                        "--",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15.0,
                    creationflags=NO_WINDOW,
                )
                text = proc.stdout.strip()
                if text[:1] == "{":
                    parsed = json.loads(text)
                    if isinstance(parsed, dict) and parsed.get("slug"):
                        return 200, parsed
            except Exception as exc:
                _log.debug("curl.exe Kick kanal sorgusu hatası: %s", exc)
        return status, data

    def connect_by_username(self, username: str) -> OAuthResult:
        """Geliştirici uygulaması olmadan herkese açık Kick v2 kanal API'siyle hesap bağlar."""
        slug = _normalize_kick_username(username)
        if not slug or not _SLUG_RE.match(slug):
            return OAuthResult(
                ok=False,
                error="Geçerli bir Kick kullanıcı adı veya kanal bağlantısı girin.",
            )

        url = self.PUBLIC_CHANNEL_URL.format(slug=urllib.parse.quote(slug, safe=""))
        status, data = self._fetch_public_channel(url)
        if status == 404:
            return OAuthResult(
                ok=False,
                error=f"'{slug}' adlı Kick kanalı bulunamadı.",
            )
        if status == 403:
            return OAuthResult(
                ok=False,
                error="Kick şu an bu isteği engelledi (403). Daha sonra tekrar deneyin veya OAuth kullanın.",
            )
        if status != 200 or not data:
            return OAuthResult(
                ok=False,
                error=f"Kick kanal bilgisi alınamadı (durum: {status or 'ağ hatası'}).",
            )

        user_obj = data.get("user") if isinstance(data.get("user"), dict) else {}
        chatroom_obj = data.get("chatroom") if isinstance(data.get("chatroom"), dict) else {}
        resolved_slug = str(data.get("slug") or slug).lower()
        display_name = str(user_obj.get("username") or data.get("slug") or slug)
        user_id = str(data.get("user_id") or user_obj.get("id") or data.get("id") or resolved_slug)

        profile = {
            "id": user_id,
            "channel_id": str(data.get("id") or ""),
            "chatroom_id": str(chatroom_obj.get("id") or ""),
            "username": resolved_slug,
            "display_name": display_name,
            "avatar_url": user_obj.get("profile_pic") or user_obj.get("profile_picture"),
            "link_method": "username",
        }
        return OAuthResult(ok=True, profile=profile, tokens={})
