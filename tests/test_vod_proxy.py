"""_VodHTTPServer güvenlik (token, Host, SSRF/DNS rebinding) ve SSAI/HLS kalite testleri."""

from __future__ import annotations

import http.client
import socket
import threading
from unittest import mock

import pytest

from core.proxy import (
    _VodHTTPServer,
    _is_ssai_ad,
    parse_hls_master_qualities,
    parse_streamlink_json_qualities,
)


@pytest.fixture()
def vod_server():
    server = _VodHTTPServer(quality="best", referrer="https://kick.com/")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.closed = True
        server.shutdown()
        server.server_close()
        thread.join(timeout=1.5)


def test_vod_proxy_rejects_missing_or_invalid_token_and_bad_host(vod_server):
    port = vod_server.port
    tok = vod_server.secret_token

    # Geçersiz/eksik yol belirteci -> 403
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        conn.request("GET", "/wrong_token/m?u=https://example.com/a.m3u8", headers={"Host": f"127.0.0.1:{port}"})
        assert conn.getresponse().status == 403
    finally:
        conn.close()

    # Sahte Host başlığı (DNS rebinding koruması) -> 403
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        conn.request("GET", f"/{tok}/m?u=https://example.com/a.m3u8", headers={"Host": f"evil.com:{port}"})
        assert conn.getresponse().status == 403
    finally:
        conn.close()


def test_vod_proxy_blocks_non_https_and_private_ips_after_dns(vod_server):
    port = vod_server.port
    tok = vod_server.secret_token

    # http:// ve file:// engellenmeli -> 403
    for target in ("http://example.com/a.m3u8", "file:///C:/Windows/win.ini"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            conn.request("GET", f"/{tok}/m?u={target}", headers={"Host": f"127.0.0.1:{port}"})
            assert conn.getresponse().status == 403
        finally:
            conn.close()

    # DNS çözümlemesi özel IP'ye (10.0.0.5) dönen alan adı -> 403
    real_getaddrinfo = socket.getaddrinfo

    def _mock_getaddrinfo(host, p, *args, **kwargs):
        if host == "rebind.attacker.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", p or 443))]
        return real_getaddrinfo(host, p, *args, **kwargs)

    with mock.patch("core.proxy.socket.getaddrinfo", side_effect=_mock_getaddrinfo):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
        try:
            conn.request(
                "GET",
                f"/{tok}/m?u=https://rebind.attacker.test/a.m3u8",
                headers={"Host": f"127.0.0.1:{port}"},
            )
            assert conn.getresponse().status == 403
        finally:
            conn.close()


def test_ssai_ad_detection_and_playlist_stripping(vod_server):
    # Kısa süreksiz reklam bloğu ayıklanır, gerçek yayın blokları korunur
    ad_block = [
        (["#EXT-X-DATE-RANGE:CLASS=twitch-stitched-ad"], "#EXTINF:5.0,", "https://ads.cdn.test/adbreak/seg1.ts"),
        ([], "#EXTINF:5.0,", "https://ads.cdn.test/adbreak/seg2.ts"),
    ]
    assert _is_ssai_ad(ad_block, "video.cdn.test") is True

    lines = [
        "#EXTM3U",
        "#EXT-X-TARGETDURATION:10",
        "#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00Z",
        "#EXTINF:10.0,",
        "https://video.cdn.test/seg0.ts",
        "#EXT-X-DISCONTINUITY",
        "#EXTINF:5.0,",
        "https://ads.cdn.test/adbreak/seg1.ts",
        "#EXT-X-DISCONTINUITY",
        "#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:15Z",
        "#EXTINF:10.0,",
        "https://video.cdn.test/seg2.ts",
        "#EXT-X-ENDLIST",
    ]
    out = vod_server._build_media("https://video.cdn.test/index.m3u8", lines).decode("utf-8")
    assert "seg0.ts" in out
    assert "seg2.ts" in out
    assert "adbreak" not in out


def test_hls_and_streamlink_quality_parsers():
    manifest = "\n".join([
        "#EXTM3U",
        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Audio",URI="audio.m3u8"',
        '#EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=1920x1080,FRAME-RATE=60.0,AUDIO="aud"',
        "1080p60.m3u8",
        '#EXT-X-STREAM-INF:BANDWIDTH=4500000,RESOLUTION=1280x720,FRAME-RATE=60.0,AUDIO="aud"',
        "720p60.m3u8",
    ])
    assert [lbl for lbl, _ in parse_hls_master_qualities(manifest)] == [
        "En iyi",
        "1080p60",
        "720p60",
        "Sadece Ses",
    ]
    sl_payload = {"streams": {"best": {}, "worst": {}, "audio_only": {}, "480p": {}, "936p60": {}}}
    assert [lbl for lbl, _ in parse_streamlink_json_qualities(sl_payload)] == [
        "En iyi",
        "936p60",
        "480p",
        "Sadece Ses",
    ]
