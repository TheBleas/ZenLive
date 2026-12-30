"""OAuthLoopbackServer state doğrulama ve meşgul port hata birim testleri."""

from __future__ import annotations

import http.client
import socket

import pytest

from auth.oauth_server import OAuthLoopbackServer, OAuthPortInUseError
from auth.platform_oauth import KickOAuthManager, TwitchOAuthManager


def test_oauth_loopback_rejects_bad_state_and_accepts_valid_state():
    with OAuthLoopbackServer(port=0, expected_state="expected-csrf-state") as srv:
        conn1 = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3.0)
        try:
            conn1.request("GET", "/callback?code=evil_code&state=wrong-state")
            resp1 = conn1.getresponse()
            assert resp1.status == 400
        finally:
            conn1.close()

        # Sunucu kapanmamış olmalı ve geçerli state kabul edilmeli
        conn2 = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3.0)
        try:
            conn2.request("GET", "/callback?code=real_code&state=expected-csrf-state")
            resp2 = conn2.getresponse()
            assert resp2.status == 200
        finally:
            conn2.close()

        result = srv.wait(timeout=2.0)
        assert result.code == "real_code"
        assert result.state == "expected-csrf-state"


def test_twitch_and_kick_raise_clear_error_when_port_in_use(monkeypatch):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    busy_port = sock.getsockname()[1]
    try:
        with pytest.raises(OAuthPortInUseError):
            OAuthLoopbackServer(port=busy_port, allow_random_fallback=False).start()

        monkeypatch.setenv("TWITCH_CLIENT_ID", "cid")
        monkeypatch.setenv("TWITCH_CLIENT_SECRET", "csec")
        monkeypatch.setenv("TWITCH_REDIRECT_PORT", str(busy_port))
        t_res = TwitchOAuthManager().authorize(timeout=1.0, open_browser=False)
        assert not t_res.ok
        assert f"Port {busy_port}" in t_res.error

        monkeypatch.setenv("KICK_CLIENT_ID", "kid")
        monkeypatch.setenv("KICK_CLIENT_SECRET", "ksec")
        monkeypatch.setenv("KICK_REDIRECT_PORT", str(busy_port))
        k_res = KickOAuthManager().authorize(timeout=1.0, open_browser=False)
        assert not k_res.ok
        assert f"Port {busy_port}" in k_res.error
    finally:
        sock.close()
