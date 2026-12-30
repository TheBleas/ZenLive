"""OAuth 2.0/2.1 PKCE yardımcıları, yerel geri dönüş sunucusu ve ortak JSON HTTP istemcisi."""

from __future__ import annotations

import atexit
import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping

from core.config import APP_NAME, USER_AGENT

try:
    import orjson as _orjson
except Exception:
    _orjson = None

try:
    import httpx as _httpx
except Exception:
    _httpx = None

_log = logging.getLogger(__name__)
_httpx_lock = threading.Lock()
_httpx_client: Any = None


def json_loads(raw: bytes | bytearray | str) -> Any:
    """orjson varsa hızlı ayrıştırma yapar, yoksa stdlib json.loads kullanır."""
    if _orjson is not None:
        return _orjson.loads(raw)
    if isinstance(raw, (bytes, bytearray)):
        return json.loads(raw.decode("utf-8", errors="replace"))
    return json.loads(raw)


def json_dumps_bytes(payload: Any) -> bytes:
    """orjson varsa UTF-8 bytes üretir, yoksa stdlib json.dumps kullanır."""
    if _orjson is not None:
        return _orjson.dumps(payload)
    return json.dumps(payload).encode("utf-8")


def get_shared_httpx_client() -> Any:
    """Thread-safe paylaşılan HTTP/2 bağlantı havuzlu httpx.Client örneğini döner."""
    global _httpx_client
    if _httpx is None:
        return None
    if _httpx_client is not None:
        return _httpx_client
    with _httpx_lock:
        if _httpx_client is not None:
            return _httpx_client
        limits = _httpx.Limits(max_connections=32, max_keepalive_connections=16)
        timeout = _httpx.Timeout(15.0, connect=8.0)
        try:
            client = _httpx.Client(
                http2=True,
                timeout=timeout,
                limits=limits,
                follow_redirects=True,
            )
        except Exception:
            client = _httpx.Client(
                http2=False,
                timeout=timeout,
                limits=limits,
                follow_redirects=True,
            )
        _httpx_client = client
        atexit.register(_close_shared_httpx_client)
        return _httpx_client


def _close_shared_httpx_client() -> None:
    global _httpx_client
    with _httpx_lock:
        client = _httpx_client
        _httpx_client = None
    if client is not None:
        try:
            client.close()
        except Exception as exc:
            _log.debug("Paylaşılan httpx istemcisi kapatma hatası: %s", exc)


def generate_pkce() -> tuple[str, str]:
    """RFC 7636 S256 PKCE çifti üretir: (code_verifier, code_challenge)."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def generate_state() -> str:
    """CSRF koruması için rastgele OAuth state parametresi üretir."""
    return secrets.token_urlsafe(24)


def http_request_json(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    form_data: Mapping[str, str] | None = None,
    json_data: Mapping[str, Any] | list[Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any], str]:
    """Paylaşılan HTTP/2 httpx havuzuyla (yoksa urllib ile) JSON HTTP isteği yürütür.

    Dönen değer: (http_durum_kodu, ayrıştırılmış_sözlük, ham_metin).
    Ağ hatalarında durum kodu 0 döner.
    """
    req_headers: dict[str, str] = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)

    body: bytes | None = None
    if form_data is not None:
        body = urllib.parse.urlencode(form_data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_data is not None:
        body = json_dumps_bytes(json_data)
        req_headers.setdefault("Content-Type", "application/json")

    upper_method = method.upper()
    raw_bytes: bytes = b""
    client = get_shared_httpx_client()
    if client is not None:
        try:
            resp = client.request(
                upper_method,
                url,
                headers=req_headers,
                content=body,
                timeout=timeout,
            )
            status = int(resp.status_code)
            raw_bytes = resp.content or b""
        except Exception as exc:
            return 0, {}, str(exc)
    else:
        req = urllib.request.Request(url, data=body, headers=req_headers, method=upper_method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(resp.getcode() or 200)
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            try:
                raw_bytes = exc.read()
            except Exception:
                raw_bytes = str(exc.reason or "").encode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return 0, {}, str(exc)

    raw = raw_bytes.decode("utf-8", errors="replace")
    parsed: dict[str, Any] = {}
    if raw_bytes:
        try:
            data = json_loads(raw_bytes)
            if isinstance(data, dict):
                parsed = data
            else:
                parsed = {"data": data}
        except (json.JSONDecodeError, ValueError):
            parsed = {}
    return status, parsed, raw


@dataclass(slots=True)
class OAuthCallbackData:
    """Yerel OAuth geri dönüş sunucusunun yakaladığı yanıt verileri."""

    code: str = ""
    state: str = ""
    error: str = ""
    error_description: str = ""
    access_token: str = ""
    raw_params: dict[str, str] = field(default_factory=dict)
    cancelled: bool = False


def _render_html_page(
    title: str,
    heading: str,
    message: str,
    *,
    accent: str = "#22C55E",
    extra_script: str = "",
) -> bytes:
    safe_title = html.escape(title)
    safe_heading = html.escape(heading)
    safe_message = html.escape(message)
    doc = f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title}</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    display: grid;
    place-items: center;
    background: #090B0E;
    color: #F1F5F9;
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    padding: 24px;
  }}
  .card {{
    width: min(440px, 100%);
    background: #11151B;
    border: 1px solid #1E2633;
    border-radius: 16px;
    padding: 32px 28px;
    text-align: center;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.5);
  }}
  .badge {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 48px;
    height: 48px;
    border-radius: 12px;
    background: {accent}22;
    border: 1px solid {accent}55;
    color: {accent};
    font-size: 22px;
    font-weight: 700;
    margin-bottom: 16px;
  }}
  h1 {{
    margin: 0 0 10px;
    font-size: 20px;
    font-weight: 600;
    letter-spacing: -0.01em;
  }}
  p {{
    margin: 0;
    font-size: 14px;
    line-height: 1.55;
    color: #94A3B8;
  }}
  .brand {{
    margin-top: 22px;
    font-size: 12px;
    color: #64748B;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }}
</style>
</head>
<body>
  <main class="card">
    <div class="badge" id="badge">●</div>
    <h1 id="heading">{safe_heading}</h1>
    <p id="message">{safe_message}</p>
    <div class="brand">{html.escape(APP_NAME)}</div>
  </main>
  {extra_script}
</body>
</html>"""
    return doc.encode("utf-8")


class OAuthPortInUseError(OSError):
    """İstenen yerel OAuth geri dönüş portu başka bir uygulama tarafından kullanıldığında fırlatılır."""

    def __init__(self, port: int, cause: OSError | None = None) -> None:
        self.port = int(port)
        self.cause = cause
        super().__init__(
            f"Port {self.port} başka bir uygulama tarafından kullanılıyor. "
            "Lütfen portu kullanan uygulamayı kapatın veya .env üzerinden farklı bir port belirleyin."
        )


class _StrictLoopbackHTTPServer(ThreadingHTTPServer):
    """Windows'ta meşgul portu güvenle tespit edebilmek için SO_REUSEADDR davranışını düzenler."""

    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


class OAuthLoopbackServer:
    """Tarayıcı tabanlı OAuth geri dönüşlerini 127.0.0.1 üzerinde yakalayan yerel sunucu."""

    def __init__(
        self,
        port: int = 0,
        host: str = "127.0.0.1",
        callback_path: str = "/callback",
        redirect_host: str | None = None,
        app_name: str = APP_NAME,
        expected_state: str | None = None,
        allow_random_fallback: bool = True,
    ) -> None:
        self._requested_port = max(0, int(port))
        clean_host = (host or "").strip()
        if clean_host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"OAuthLoopbackServer yalnızca loopback adreslerinde dinleyebilir: {host}")
        self._bind_host = clean_host
        self._redirect_host = redirect_host or host
        self._callback_path = callback_path if callback_path.startswith("/") else f"/{callback_path}"
        self._app_name = app_name
        self._expected_state = expected_state
        self._allow_random_fallback = bool(allow_random_fallback)

        self._server: _StrictLoopbackHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._result = OAuthCallbackData()
        self.port: int = 0

    @property
    def redirect_uri(self) -> str:
        """OAuth yetkilendirme isteğinde kullanılacak geri dönüş adresini döner."""
        return f"http://{self._redirect_host}:{self.port}{self._callback_path}"

    def start(self) -> str:
        """Sunucuyu başlatır; istenen port meşgulse rastgele boş porta geçer."""
        if self._server is not None:
            return self.redirect_uri

        owner = self

        class _CallbackHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_html(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def _is_allowed_host(self) -> bool:
                allowed_hosts = {
                    f"127.0.0.1:{owner.port}",
                    f"localhost:{owner.port}",
                    f"[::1]:{owner.port}",
                    "127.0.0.1",
                    "localhost",
                    "[::1]",
                }
                host_headers = self.headers.get_all("Host") or []
                return len(host_headers) == 1 and host_headers[0].strip().lower() in allowed_hosts

            def _reject_forbidden(self) -> None:
                self.send_response(403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", "9")
                self.end_headers()
                self.wfile.write(b"Forbidden")

            def _finalize_callback(self, flat: dict[str, str]) -> bool:
                if owner._expected_state is not None:
                    incoming_state = flat.get("state", "")
                    if not incoming_state or not hmac.compare_digest(
                        incoming_state, owner._expected_state
                    ):
                        body = _render_html_page(
                            f"{owner._app_name} — Güvenlik Hatası",
                            "Geçersiz güvenlik belirteci (state)",
                            "Bu istek beklenen oturumla eşleşmediği için yoksayıldı. Tarayıcıdan işlemi tamamlayın.",
                            accent="#EF4444",
                        )
                        self._send_html(400, body)
                        return False

                callback = OAuthCallbackData(
                    code=flat.get("code", ""),
                    state=flat.get("state", ""),
                    error=flat.get("error", ""),
                    error_description=flat.get("error_description", ""),
                    access_token=flat.get("access_token", ""),
                    raw_params=flat,
                )

                with owner._lock:
                    if not owner._event.is_set():
                        owner._result = callback
                        owner._event.set()

                if callback.error:
                    body = _render_html_page(
                        f"{owner._app_name} — Yetkilendirme İptal Edildi",
                        "Yetkilendirme tamamlanamadı",
                        callback.error_description or callback.error,
                        accent="#EF4444",
                    )
                else:
                    body = _render_html_page(
                        f"{owner._app_name} — Bağlandı",
                        "Bağlantı başarıyla tamamlandı",
                        "Bu tarayıcı sekmesini kapatıp ZenLive uygulamasına dönebilirsiniz.",
                        accent="#22C55E",
                    )
                self._send_html(200, body)
                return True

            def do_GET(self) -> None:  # noqa: N802
                if not self._is_allowed_host():
                    self._reject_forbidden()
                    return

                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return

                if parsed.path != owner._callback_path:
                    body = _render_html_page(
                        f"{owner._app_name} — OAuth",
                        "Geçersiz geri dönüş yolu",
                        "Bu pencereyi kapatıp uygulamaya dönebilirsiniz.",
                        accent="#F59E0B",
                    )
                    self._send_html(404, body)
                    return

                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
                flat = {k: v[0] for k, v in qs.items() if v}

                has_payload = any(k in flat for k in ("code", "error", "access_token"))
                if not has_payload:
                    # Implicit akışta (#access_token=...) token'ı URL sorgusuna taşımadan POST ile gönder
                    script = (
                        "<script>"
                        "(function(){"
                        "var h=window.location.hash||'';"
                        "if(h.length>1){"
                        "var payload=h.slice(1);"
                        "try{history.replaceState(null,'',window.location.pathname);}catch(e){}"
                        "fetch(window.location.pathname,{method:'POST',"
                        "headers:{'Content-Type':'application/x-www-form-urlencoded'},body:payload})"
                        ".then(function(r){"
                        "if(r.ok){"
                        "document.getElementById('heading').textContent='Bağlantı başarıyla tamamlandı';"
                        "document.getElementById('message').textContent='Bu tarayıcı sekmesini kapatıp ZenLive uygulamasına dönebilirsiniz.';"
                        "document.getElementById('badge').style.color='#22C55E';"
                        "}else{"
                        "document.getElementById('heading').textContent='Yetkilendirme doğrulanamadı';"
                        "document.getElementById('message').textContent='Uygulamadan tekrar deneyin.';"
                        "document.getElementById('badge').style.color='#EF4444';"
                        "}"
                        "}).catch(function(){"
                        "document.getElementById('heading').textContent='Yetkilendirme iletilemedi';"
                        "document.getElementById('badge').style.color='#EF4444';"
                        "});"
                        "}else{"
                        "document.getElementById('heading').textContent='Yetkilendirme bilgisi alınamadı';"
                        "document.getElementById('message').textContent='Bu sekmeyi kapatıp uygulamadan tekrar deneyin.';"
                        "document.getElementById('badge').style.color='#F59E0B';"
                        "}"
                        "})();"
                        "</script>"
                    )
                    body = _render_html_page(
                        f"{owner._app_name} — Bağlanıyor",
                        "Yetkilendirme işleniyor",
                        "Lütfen bekleyin, yanıt uygulamaya iletiliyor.",
                        accent="#38BDF8",
                        extra_script=script,
                    )
                    self._send_html(200, body)
                    return

                self._finalize_callback(flat)

            def do_POST(self) -> None:  # noqa: N802
                if not self._is_allowed_host():
                    self._reject_forbidden()
                    return

                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path != owner._callback_path:
                    self._send_html(404, b"Not Found")
                    return

                try:
                    raw_len = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_html(400, b"Invalid Content-Length")
                    return
                if raw_len <= 0 or raw_len > 16384:
                    self._send_html(400, b"Invalid body size")
                    return

                raw_body = self.rfile.read(raw_len).decode("utf-8", "replace")
                qs = urllib.parse.parse_qs(raw_body, keep_blank_values=False)
                flat = {k: v[0] for k, v in qs.items() if v}
                if not any(k in flat for k in ("code", "error", "access_token")):
                    self._send_html(400, b"Missing OAuth payload")
                    return
                self._finalize_callback(flat)

                if callback.error:
                    detail = callback.error_description or callback.error
                    body = _render_html_page(
                        f"{owner._app_name} — Yetkilendirme Hatası",
                        "Bağlantı tamamlanamadı",
                        f"Hata: {detail}. Bu pencereyi kapatıp tekrar deneyebilirsiniz.",
                        accent="#EF4444",
                    )
                    self._send_html(200, body)
                else:
                    body = _render_html_page(
                        f"{owner._app_name} — Bağlandı",
                        "Giriş başarılı",
                        f"Bu tarayıcı sekmesini kapatıp {owner._app_name} uygulamasına dönebilirsiniz.",
                        accent="#22C55E",
                    )
                    self._send_html(200, body)

        try:
            server = _StrictLoopbackHTTPServer(
                (self._bind_host, self._requested_port),
                _CallbackHandler,
            )
        except OSError as exc:
            if self._requested_port > 0 and not self._allow_random_fallback:
                raise OAuthPortInUseError(self._requested_port, exc) from exc
            server = _StrictLoopbackHTTPServer((self._bind_host, 0), _CallbackHandler)

        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.25},
            daemon=True,
            name="ZenLiveOAuthLoopback",
        )
        self._thread.start()
        return self.redirect_uri

    def wait(self, timeout: float = 180.0) -> OAuthCallbackData:
        """OAuth geri dönüşü gelene, iptal edilene veya süre dolana kadar bekler."""
        signaled = self._event.wait(timeout=timeout)
        with self._lock:
            if not signaled:
                return OAuthCallbackData(
                    error="timeout",
                    error_description="Yetkilendirme süresi doldu.",
                )
            return self._result

    def cancel(self) -> None:
        """Bekleyen yetkilendirme işlemini iptal eder."""
        with self._lock:
            if not self._event.is_set():
                self._result = OAuthCallbackData(
                    error="cancelled",
                    error_description="İşlem kullanıcı tarafından iptal edildi.",
                    cancelled=True,
                )
                self._event.set()
        self.close()

    def close(self) -> None:
        """Sunucuyu kapatır ve portu serbest bırakır."""
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception as exc:
                _log.debug("OAuth loopback sunucu shutdown hatası: %s", exc)
            try:
                server.server_close()
            except Exception as exc:
                _log.debug("OAuth loopback soket kapatma hatası: %s", exc)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def __enter__(self) -> "OAuthLoopbackServer":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
