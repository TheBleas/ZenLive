"""Saf Python RFC 6455 TLS WebSocket istemcisi ve ortak sohbet oturum tanıtıcısı."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import select
import socket
import ssl
import struct
import threading
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

from core.config import USER_AGENT
from core.i18n import t

_log = logging.getLogger(__name__)
_MAX_HANDSHAKE_BYTES = 65_536
_MAX_MESSAGE_BYTES = 1_000_000
_MAX_FRAME_BYTES = _MAX_MESSAGE_BYTES
_WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class MiniWS:
    """Özel başlık, parçalı çerçeve, ping/pong ve temiz kapanış destekli RFC 6455 istemcisi."""

    def __init__(
        self,
        url: str,
        headers: Mapping[str, str] | None = None,
        origin: str = "https://kick.com",
        timeout: float = 60.0,
    ) -> None:
        parsed = urlsplit(url)
        use_tls = parsed.scheme.lower() != "ws"
        host = parsed.hostname or ""
        if not host:
            raise ValueError(f"Geçersiz WebSocket adresi: {url}")
        port = parsed.port or (443 if use_tls else 80)

        raw_sock = socket.create_connection((host, port), timeout=15.0)
        self._sock: socket.socket | ssl.SSLSocket | None = None
        self._send_lock = threading.Lock()
        self._buf = b""
        self._frag = b""
        self._closed = False

        try:
            if use_tls:
                ctx = ssl.create_default_context()
                self._sock = ctx.wrap_socket(raw_sock, server_hostname=host)
            else:
                self._sock = raw_sock

            path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")

            header_map: dict[str, str] = {
                "Host": host if parsed.port is None else f"{host}:{parsed.port}",
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Key": ws_key,
                "Sec-WebSocket-Version": "13",
                "Origin": origin,
                "User-Agent": USER_AGENT,
            }
            if headers:
                lower_keys = {k.lower(): k for k in header_map}
                for key, value in headers.items():
                    existing = lower_keys.get(key.lower())
                    if existing is not None:
                        del header_map[existing]
                    header_map[key] = value
                    lower_keys[key.lower()] = key

            request_lines = [f"GET {path} HTTP/1.1"]
            request_lines.extend(f"{k}: {v}" for k, v in header_map.items())
            request_bytes = ("\r\n".join(request_lines) + "\r\n\r\n").encode("utf-8")
            self._sock.sendall(request_bytes)

            response = b""
            while b"\r\n\r\n" not in response:
                chunk = self._sock.recv(2048)
                if not chunk:
                    raise ConnectionError("WebSocket el sıkışması başarısız oldu")
                response += chunk
                if len(response) > _MAX_HANDSHAKE_BYTES:
                    raise ConnectionError("WebSocket el sıkışma başlığı çok büyük")

            head, _, self._buf = response.partition(b"\r\n\r\n")
            head_lines = head.split(b"\r\n")
            status_line = head_lines[0] if head_lines else b""
            if b" 101 " not in status_line:
                detail = status_line.decode("utf-8", "replace")[:80]
                raise ConnectionError(f"WebSocket reddedildi: {detail}")

            resp_headers: dict[str, str] = {}
            for raw_hdr in head_lines[1:]:
                if b":" in raw_hdr:
                    hk, _, hv = raw_hdr.partition(b":")
                    resp_headers[hk.decode("latin-1").strip().lower()] = hv.decode("latin-1").strip()
            expected_accept = base64.b64encode(
                hashlib.sha1((ws_key + _WS_MAGIC_GUID).encode("ascii")).digest()
            ).decode("ascii")
            actual_accept = resp_headers.get("sec-websocket-accept", "")
            if not actual_accept or not hmac.compare_digest(actual_accept, expected_accept):
                raise ConnectionError("WebSocket Sec-WebSocket-Accept doğrulaması başarısız oldu")

            self._sock.settimeout(float(timeout))
        except Exception:
            self._closed = True
            target = self._sock or raw_sock
            try:
                target.close()
            except Exception as exc:
                _log.debug("WebSocket el sıkışma sonrası soket kapatma hatası: %s", exc)
            self._sock = None
            raise

    def _read_exact(self, count: int) -> bytes:
        sock = self._sock
        if sock is None or self._closed:
            raise ConnectionError("WebSocket bağlantısı kapalı")
        while len(self._buf) < count:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket bağlantısı kapandı")
            self._buf += chunk
        data, self._buf = self._buf[:count], self._buf[count:]
        return data

    def ready(self, timeout: float = 0.5) -> bool:
        """Okunabilir çerçeve verisi varsa True döner."""
        sock = self._sock
        if sock is None or self._closed:
            return False
        if self._buf:
            return True
        if isinstance(sock, ssl.SSLSocket):
            try:
                if sock.pending() > 0:
                    return True
            except Exception:
                return False
        try:
            readable, _, _ = select.select([sock], [], [], timeout)
            return bool(readable)
        except (OSError, ValueError):
            return False

    def send(self, payload: str | bytes = b"", opcode: int = 1) -> None:
        """İstemci maskeli RFC 6455 çerçevesi gönderir."""
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        length = len(data)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
        frame = bytes(header) + mask + masked

        with self._send_lock:
            sock = self._sock
            if sock is None or self._closed:
                raise ConnectionError("WebSocket bağlantısı kapalı")
            sock.sendall(frame)

    def recv(self) -> str:
        """Tek bir WebSocket mesajını okur; ping'e otomatik pong döner."""
        b1, b2 = self._read_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read_exact(8))[0]
        if length > _MAX_FRAME_BYTES:
            raise ConnectionError("WebSocket çerçevesi çok büyük")

        body = self._read_exact(length) if length else b""
        if opcode == 8:
            raise ConnectionError("Sunucu WebSocket bağlantısını kapattı")
        if opcode == 9:
            try:
                self.send(body, opcode=10)
            except Exception as exc:
                _log.debug("WebSocket pong gönderilemedi: %s", exc)
            return ""
        if opcode == 10:
            return ""

        if opcode in (1, 2):
            if len(body) > _MAX_MESSAGE_BYTES:
                raise ConnectionError("WebSocket mesajı çok büyük")
            self._frag = body
        elif opcode == 0:
            if len(self._frag) + len(body) > _MAX_MESSAGE_BYTES:
                raise ConnectionError("WebSocket parçalı mesajı çok büyük")
            self._frag += body
        else:
            return ""

        if not fin:
            return ""
        text = self._frag.decode("utf-8", "replace")
        self._frag = b""
        return text

    def close(self) -> None:
        """Soketi güvenli ve idempotent biçimde kapatır."""
        self._closed = True
        with self._send_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except Exception as exc:
                _log.debug("WebSocket soket kapatma hatası: %s", exc)

    def __enter__(self) -> "MiniWS":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class ChatHandle:
    """Canlı veya VOD sohbet iş parçacığını kontrol eden ortak tanıtıcı."""

    def __init__(
        self,
        stop_event: threading.Event,
        thread: threading.Thread | None = None,
        on_vod_time: Callable[[float], None] | None = None,
        on_send: Callable[[str], tuple[bool, str]] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self._stop_event = stop_event
        self._thread = thread
        self._on_vod_time = on_vod_time
        self._on_send = on_send
        self._on_stop = on_stop

    @property
    def is_running(self) -> bool:
        if self._stop_event.is_set():
            return False
        if self._thread is not None:
            return self._thread.is_alive()
        return False

    def update_vod_time(self, pos_sec: float) -> None:
        """VOD sohbet tekrarı için güncel oynatma konumunu saniye cinsinden bildirir."""
        if self._on_vod_time is not None:
            self._on_vod_time(float(pos_sec))

    def send_message(self, text: str) -> tuple[bool, str]:
        """Etkin sohbet bağlantısı üzerinden mesaj gönderir."""
        if self._on_send is None:
            return False, t("error.chat_send_disabled")
        return self._on_send(text)

    def stop(self) -> None:
        """Sohbet iş parçacığını ve varsa aktif soketi durdurur."""
        self._stop_event.set()
        if self._on_stop is not None:
            try:
                self._on_stop()
            except Exception as exc:
                _log.debug("Sohbet durdurma kancası hatası: %s", exc)
