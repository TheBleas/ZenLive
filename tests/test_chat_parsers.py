"""Twitch/Kick sohbet ve 7TV/BTTV/FFZ emote ayrıştırıcı birim testleri."""

from __future__ import annotations

from providers.kick_provider import _extract_emotes, _format_badges
from providers.third_party_emotes import (
    _parse_7tv_emote_list,
    _parse_bttv_emote_list,
    _parse_ffz_set,
)
from providers.twitch_provider import (
    _parse_gql_vod_comment,
    _parse_irc_badges,
    _parse_irc_emotes,
    _parse_irc_line,
    _sanitize_irc_value,
)
from ui.player.chat_pane import _ordered_badge_kinds, _tokenize_chat_content


def test_twitch_irc_parsing_badges_emotes_and_crlf_sanitization():
    raw_line = (
        "@badge-info=subscriber/18;badges=broadcaster/1,subscriber/12;color=#9146FF;"
        "display-name=Alice;emotes=25:0-4;id=msg-1;user-id=42 "
        ":alice!alice@alice.tmi.twitch.tv PRIVMSG #testch :Kappa hello\\sworld"
    )
    tags, prefix, cmd, params = _parse_irc_line(raw_line)
    assert cmd == "PRIVMSG"
    assert prefix.startswith("alice!")
    assert params == ["#testch", "Kappa hello\\sworld"]
    assert _parse_irc_badges(tags["badges"]) == ("broadcaster", "subscriber:12")
    assert _parse_irc_emotes(tags["emotes"]) == ({"id": "25", "positions": ["0-4"]},)
    assert _sanitize_irc_value("PRIVMSG #a :hi\r\nPART #a") == "PRIVMSG #a :hiPART #a"

    vod_node = {
        "id": "vc-1",
        "contentOffsetSeconds": 42.5,
        "createdAt": "2026-01-01T12:00:00Z",
        "commenter": {"id": "99", "displayName": "Viewer1"},
        "message": {
            "userColor": "#FF5500",
            "userBadges": [{"setID": "moderator", "version": "1"}],
            "fragments": [
                {"text": "Pog", "emote": {"emoteID": "88"}},
                {"text": " selam", "emote": None},
            ],
        },
    }
    parsed = _parse_gql_vod_comment(vod_node, "testch")
    assert parsed is not None
    offset, chat_msg = parsed
    assert offset == 42.5
    assert chat_msg.content == "Pog selam"
    assert chat_msg.badges == ("moderator",)
    assert chat_msg.emotes == ({"id": "88", "positions": ["0-2"]},)


def test_kick_parsers_third_party_emotes_and_tokenization():
    kick_msg = "Harika [emote:1730762:KEKW] yayin!"
    assert _extract_emotes(kick_msg) == ({"id": "1730762", "name": "KEKW"},)
    assert _format_badges([{"type": "subscriber", "count": 6}, {"type": "vip", "count": 1}]) == (
        "subscriber:6",
        "vip",
    )
    assert _ordered_badge_kinds(["vip", "broadcaster", "lead_moderator"]) == [
        "broadcaster",
        "moderator",
        "vip",
    ]

    seven_tv = _parse_7tv_emote_list(
        [
            {
                "id": "01F6",
                "name": "catJAM",
                "data": {"host": {"url": "//cdn.7tv.app/emote/01F6", "files": [{"name": "2x.webp"}]}},
            }
        ]
    )
    bttv = _parse_bttv_emote_list([{"id": "abc1", "code": "PepeLaugh"}])
    ffz = _parse_ffz_set([{"name": "OMEGALUL", "urls": {"2": "//cdn.frankerfacez.com/emote/128/2"}}])

    combined = {**seven_tv, **bttv, **ffz}
    tokens = _tokenize_chat_content(
        "twitch",
        "selam catJAM catJAMx PepeLaugh OMEGALUL",
        emotes=[],
        is_light=False,
        third_party_emotes=combined,
    )
    emote_fbs = [fb for kind, _url, fb in tokens if kind == "emote"]
    text_vals = "".join(val for kind, val, _ in tokens if kind == "text")
    assert emote_fbs == ["catJAM", "PepeLaugh", "OMEGALUL"]
    # Kelime sınırı: catJAMx emote sayılmamalı
    assert "catJAMx" in text_vals
