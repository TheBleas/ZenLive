"""Çevrimdışı yayıncı VOD + yan yana canlı sohbet ve kapatılabilir sohbet anket/duyuru testleri."""

from __future__ import annotations

import threading
import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk

from auth.auth_service import AuthService
from core.i18n import LanguageManager
from core.models import ChannelInfo, ChatEmoteItem, ChatNotice, ChatPoll, ChatPollOption, PlatformMeta, UserPreferences, VodInfo
from providers.kick_provider import KickProvider, _parse_kick_emote_sets, _parse_kick_pinned_message, _parse_kick_poll
from providers.twitch_provider import TwitchProvider, _parse_gql_poll_and_pinned, _parse_irc_announcement, _parse_twitch_gql_emotes
from providers.ws_client import ChatHandle
from themes.theme_manager import ThemeManager
from ui.player.tabs import _StreamTab
from ui.player.view import PlayerView
from ui.vod_panel import ChannelVodPanel
from ui.widgets import bind_clickable_tree


def _find_buttons_with_text(widget: tk.Misc, text: str) -> list[ctk.CTkButton]:
    found: list[ctk.CTkButton] = []
    for child in widget.winfo_children():
        if isinstance(child, ctk.CTkButton) and str(child.cget("text")) == text:
            found.append(child)
        found.extend(_find_buttons_with_text(child, text))
    return found


def test_twitch_and_kick_non_oauth_overlay_parsers() -> None:
    # 1. Twitch IRC USERNOTICE announcement parser
    ann = _parse_irc_announcement(
        {
            "msg-id": "announcement",
            "msg-param-color": "BLUE",
            "badges": "moderator/1,subscriber/12",
            "display-name": "ModAli",
            "color": "#1E90FF",
            "id": "ann-1",
            "tmi-sent-ts": "1700000000000",
        },
        ["#testch", "Yeni video yayinda!"],
        "testch",
    )
    assert ann is not None
    assert ann.kind == "announcement"
    assert ann.author == "ModAli"
    assert ann.content == "Yeni video yayinda!"
    assert ann.accent_color == "#3B82F6"
    assert ann.badges == ("moderator", "subscriber:12")
    assert ann.notice_id == "ann-1"

    assert _parse_irc_announcement({"msg-id": "sub"}, ["#testch", "abone"], "testch") is None
    assert _parse_irc_announcement({"msg-id": "announcement"}, ["#testch", "   "], "testch") is None

    # 2. Twitch GQL public poll + pinned message parser
    gql_payload = {
        "data": {
            "user": {
                "id": "123",
                "viewablePoll": {
                    "id": "poll-99",
                    "title": "Siradaki oyun?",
                    "status": "ACTIVE",
                    "remainingDurationMilliseconds": 45000,
                    "durationSeconds": 60,
                    "totalVoters": 10,
                    "choices": [
                        {"id": "c1", "title": "CS2", "totalVoters": 7, "votes": {"total": 7}},
                        {"id": "c2", "title": "Valorant", "totalVoters": 3, "votes": {"total": 3}},
                    ],
                },
            },
            "channel": {
                "id": "123",
                "pinnedChatMessages": {
                    "edges": [
                        {
                            "node": {
                                "id": "pin-1",
                                "type": "MOD",
                                "pinnedBy": {"displayName": "ModVeli"},
                                "pinnedMessage": {
                                    "id": "m1",
                                    "sender": {"displayName": "Streamer", "chatColor": "#9146FF"},
                                    "content": {"text": "Discord linki !dc"},
                                },
                            }
                        }
                    ]
                },
            },
        }
    }
    poll, pinned = _parse_gql_poll_and_pinned(gql_payload, "testch")
    assert poll is not None
    assert poll.poll_id == "poll-99"
    assert poll.remaining_seconds == 45
    assert poll.is_ended is False
    assert poll.total_votes == 10
    assert [o.label for o in poll.options] == ["CS2", "Valorant"]
    assert pinned is not None
    assert pinned.kind == "pinned"
    assert pinned.notice_id == "pin-1"
    assert pinned.pinned_by == "ModVeli"
    assert pinned.content == "Discord linki !dc"

    gql_payload["data"]["user"]["viewablePoll"]["status"] = "COMPLETED"
    ended_poll, _ = _parse_gql_poll_and_pinned(gql_payload, "testch")
    assert ended_poll is not None and ended_poll.is_ended is True

    # 3. Kick poll + pinned message parser (REST + Pusher + deterministic fallback ID)
    kick_poll_rest = {
        "status": {"code": 200, "error": False},
        "data": {
            "poll": {
                "title": "Hangi harita?",
                "options": [
                    {"id": 1, "label": "Mirage", "votes": 12},
                    {"id": 2, "label": "Inferno", "votes": 8},
                ],
                "duration": 120,
                "remaining": 30,
                "has_ended": False,
                "created_at": "2026-12-30T10:00:00Z",
            }
        },
    }
    kp1 = _parse_kick_poll(kick_poll_rest, "xqc")
    kick_poll_rest["data"]["poll"]["options"][0]["votes"] = 15
    kp2 = _parse_kick_poll(kick_poll_rest, "xqc")
    assert kp1 is not None and kp2 is not None
    assert kp1.poll_id == kp2.poll_id  # Kimlik yoksa kararlı ID korunmalı
    assert kp1.total_votes == 20
    assert kp2.total_votes == 23
    assert kp1.is_ended is False

    kick_poll_rest["data"]["poll"]["has_ended"] = True
    kp_ended = _parse_kick_poll(kick_poll_rest, "xqc")
    assert kp_ended is not None and kp_ended.is_ended is True

    kick_pin = _parse_kick_pinned_message(
        {
            "message": {
                "id": "kpin-7",
                "content": "Yayin 21:00'da!",
                "created_at": "2026-12-30T10:05:00Z",
                "sender": {
                    "username": "KickStreamer",
                    "identity": {
                        "color": "#53FC18",
                        "badges": [{"type": "moderator", "count": 1}, {"type": "vip", "count": 1}],
                    },
                },
            },
            "pinned_by": {"username": "KickMod"},
        },
        "kickstreamer",
    )
    assert kick_pin is not None
    assert kick_pin.notice_id == "kpin-7"
    assert kick_pin.pinned_by == "KickMod"
    assert kick_pin.badges == ("moderator", "vip")
    assert kick_pin.content == "Yayin 21:00'da!"


def test_offline_vod_shows_side_by_side_chat_and_dismissible_overlays(db) -> None:
    root = ctk.CTk()
    root.geometry("1280x760+-2400+-2400")
    root.withdraw()
    try:
        tm = ThemeManager("zen_dark")
        lm = LanguageManager("en")
        ws = AuthService(db).ensure_default_workspace()
        view_container = ctk.CTkFrame(root, corner_radius=0)
        view_container.pack(fill="both", expand=True)

        connect_calls: list[tuple[str, object]] = []
        sent_calls: list[tuple[str, str, str]] = []

        class _FakeProvider:
            platform_meta = PlatformMeta(
                id="kick",
                display_name="Kick",
                accent_color="#53FC18",
                hover_color="#41D80E",
                soft_bg_color="#0F1F0D",
                supports_chat=True,
            )

            def get_vods(self, _slug: str, limit: int = 24, **_kw):
                return []

            def resolve_emote_channel_id(self, _ch: ChannelInfo) -> str:
                return ""

            def send_chat_message_with_session(
                self,
                channel: ChannelInfo,
                message: str,
                session_token: str,
            ) -> tuple[bool, str]:
                sent_calls.append((channel.channel_slug, message, session_token))
                return True, ""

            def connect_chat(
                self,
                channel: ChannelInfo,
                on_message=None,
                on_status=None,
                on_delete=None,
                on_event=None,
                vod_info=None,
                **_kw,
            ) -> ChatHandle:
                connect_calls.append((channel.channel_slug, vod_info))
                ev = threading.Event()
                handle = ChatHandle(ev)
                handle._test_is_running = True  # type: ignore[attr-defined]
                if on_status:
                    on_status("Connected")
                return handle

        root.theme_manager = tm
        root.language_manager = lm
        root.current_user = ws
        root.current_prefs = UserPreferences(user_id=ws.id, chat_open=True)
        root.channels = []
        root.linked_accounts = {}
        root.db = db
        root.registry = SimpleNamespace(
            all=lambda: [_FakeProvider()],
            get=lambda pid: _FakeProvider() if pid == "kick" else None,
        )
        root.view_container = view_container
        root.toast = SimpleNamespace(show=lambda *_a, **_kw: None)
        root.topbar = SimpleNamespace(set_navigation_state=lambda *_a, **_kw: None)
        root.active_view_name = "player"
        root.active_platform_id = "kick"
        root.run_bg = lambda _fn, name="": None
        root.call_ui = lambda fn: fn()
        root.set_chrome_visible = lambda **_kw: None
        root.update_window_title = lambda **_kw: None
        root.get_kick_session_token = lambda: ""
        root.get_twitch_session_token = lambda: ""

        pv = PlayerView(view_container, root)  # type: ignore[arg-type]
        root.save_user_preferences = (
            lambda _p, sync_player=False: pv.sync_preferences_to_player() if sync_player else None
        )
        pv.grid(row=0, column=0, sticky="nsew")
        pv._restored_tabs_for_user_id = ws.id
        root.update_idletasks()

        offline_ch = ChannelInfo(
            platform="kick",
            channel_slug="offline_streamer",
            display_name="OfflineStreamer",
            is_live=False,
        )
        live_ch = ChannelInfo(
            platform="kick",
            channel_slug="live_streamer",
            display_name="LiveStreamer",
            is_live=True,
        )

        # 1) Çevrimdışı yayıncının VOD'ları açıldığında yanında canlı sohbet görünmeli
        pv.open_channel_vods(offline_ch)
        root.update_idletasks()

        assert pv._vod_panel_open is True
        assert pv.vod_panel.winfo_manager() == "grid"
        assert pv.chat_panel.winfo_manager() == "grid"
        vod_info = pv.vod_panel.grid_info()
        chat_info = pv.chat_panel.grid_info()
        assert int(vod_info["column"]) == 1
        assert int(vod_info["columnspan"]) == 1
        assert int(chat_info["column"]) == 2
        assert connect_calls == [("offline_streamer", None)]
        assert pv._get_effective_chat_delay() == 0.0
        assert pv.chat_channel_hdr.winfo_manager() == "grid"
        assert "OfflineStreamer" in str(pv.chat_hdr_title_lbl.cget("text"))
        assert not hasattr(pv, "chat_hdr_status_lbl")

        # 1b) LIVE düğmesi yayın süresinin hemen yanında (left_cluster), tam ekran en sağda olmalı
        for bar in (pv._docked_bar, pv._overlay_bar):
            assert bar.live_edge_btn.master is bar.time_lbl.master
            left_children = bar.time_lbl.master.pack_slaves()
            t_idx = left_children.index(bar.time_lbl)
            assert left_children[t_idx + 1] is bar.live_edge_btn
            right_children = bar.fs_btn.master.pack_slaves()
            assert right_children[-1] is bar.fs_btn

        # 2) Anket, sabitlenmiş mesaj (link + rozet) ve duyuru kartları gelince her biri ✕ ile kapatılabilmeli
        pv._handle_chat_event(
            {
                "type": "poll_update",
                "poll": ChatPoll(
                    platform="kick",
                    channel_slug="offline_streamer",
                    poll_id="p-1",
                    title="Yayin saati?",
                    options=(
                        ChatPollOption("o1", "20:00", 8),
                        ChatPollOption("o2", "21:00", 12),
                    ),
                    total_votes=20,
                    remaining_seconds=60,
                ),
            }
        )
        pv._handle_chat_event(
            {
                "type": "pinned_update",
                "notice": ChatNotice(
                    platform="kick",
                    channel_slug="offline_streamer",
                    notice_id="pin-1",
                    kind="pinned",
                    author="OfflineStreamer",
                    content="Instagram: https://www.instagram.com/example - Bekleriz",
                    pinned_by="Mod1",
                    badges=("moderator", "subscriber:6"),
                ),
            }
        )
        pv._handle_chat_event(
            {
                "type": "announcement",
                "notice": ChatNotice(
                    platform="kick",
                    channel_slug="offline_streamer",
                    notice_id="ann-1",
                    kind="announcement",
                    author="OfflineStreamer",
                    content="Yarin 19:00'da yayindayiz!",
                    badges=("broadcaster",),
                ),
            }
        )
        root.update_idletasks()

        # Farklı temalarda da sorunsuz yeniden çizilebilmeli
        for theme_id in ("oled_black", "soft_light", "zen_dark"):
            tm.set_theme(theme_id)
            root.update_idletasks()
            assert pv.chat_overlay_stack.winfo_manager() == "grid"

        assert pv.chat_overlay_stack.winfo_manager() == "grid"
        close_btns = _find_buttons_with_text(pv.chat_overlay_stack, "✕")
        assert len(close_btns) == 3

        # Tek tek çarpı butonlarına tıklayarak kapat
        close_btns[0].invoke()  # Anket kapat
        root.update_idletasks()
        assert pv._active_poll is None
        assert "p-1" in pv._dismissed_poll_ids

        # Aynı anket kimliği tekrar gelse bile kapalı kalmalı
        pv._handle_chat_event(
            {
                "type": "poll_update",
                "poll": ChatPoll(
                    platform="kick",
                    channel_slug="offline_streamer",
                    poll_id="p-1",
                    title="Yayin saati?",
                    options=(ChatPollOption("o1", "20:00", 10),),
                    total_votes=10,
                ),
            }
        )
        assert pv._active_poll is None

        # Yeni bir anket kimliği açılabilmeli
        pv._handle_chat_event(
            {
                "type": "poll_update",
                "poll": ChatPoll(
                    platform="kick",
                    channel_slug="offline_streamer",
                    poll_id="p-2",
                    title="Yeni anket",
                    options=(ChatPollOption("o1", "Evet", 1),),
                    total_votes=1,
                ),
            }
        )
        assert pv._active_poll is not None and pv._active_poll.poll_id == "p-2"
        root.update_idletasks()

        # Kalan tüm ✕ butonlarına basılınca overlay yığını tamamen gizlenmeli
        while True:
            btns = _find_buttons_with_text(pv.chat_overlay_stack, "✕")
            if not btns:
                break
            btns[0].invoke()
            root.update_idletasks()

        assert pv._active_poll is None
        assert pv._active_pinned is None
        assert pv._active_announcements == []
        assert pv.chat_overlay_stack.winfo_manager() == ""

        # 3) Aktif sekme varken VOD paneli kapatılınca sohbet aktif sekmeye geri dönmeli
        live_tab = _StreamTab(
            tab_id="live:kick:live_streamer",
            platform="kick",
            channel=live_ch,
            vod=None,
            is_vod=False,
            title="LiveStreamer",
            started=True,
        )
        pv._stream_tabs.append(live_tab)
        pv._active_tab_id = live_tab.tab_id
        pv.active_channel = live_ch

        pv.close_vod_panel(restore_chat=True)
        root.update_idletasks()
        assert pv._vod_panel_open is False
        assert pv.chat_channel_hdr.winfo_manager() == ""
        assert connect_calls[-1] == ("live_streamer", None)

        # 4) OAuth'suz sohbet yazma kutusu: oturum yoksa uyarı, oturum varsa giriş kutusu, ayardan kapalıysa gizli
        assert pv.chat_input_bar.winfo_manager() == "grid"
        assert pv.chat_session_prompt.winfo_manager() == "pack"
        assert pv.chat_composer_wrap.winfo_manager() == ""

        root.get_kick_session_token = lambda: "kick-sess-tok-123"
        pv.on_chat_session_token_changed("kick")
        root.update_idletasks()
        assert pv.chat_composer_wrap.winfo_manager() == "pack"
        assert pv.chat_session_prompt.winfo_manager() == ""

        root.run_bg = lambda fn, name="": fn()
        pv.chat_input_entry.insert(0, "selam chat")
        pv._submit_chat_input()
        root.update_idletasks()
        assert sent_calls == [("live_streamer", "selam chat", "kick-sess-tok-123")]
        assert pv.chat_input_entry.get() == ""

        # Ayarlar'dan kapatıldığında tamamen gizlenmeli
        root.current_prefs.extra["chat_input_enabled"] = False
        pv.sync_preferences_to_player()
        root.update_idletasks()
        assert pv.chat_input_bar.winfo_manager() == ""

        # VOD oynatma sırasında da gizli kalmalı
        root.current_prefs.extra["chat_input_enabled"] = True
        pv._is_vod_playing = True
        pv.sync_preferences_to_player()
        root.update_idletasks()
        assert pv.chat_input_bar.winfo_manager() == ""

        pv.shutdown()
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_session_token_chat_sending_helpers() -> None:
    kp = KickProvider()
    ch = ChannelInfo(platform="kick", channel_slug="testch", display_name="Test", chatroom_id="999")

    ok_empty, err_empty = kp.send_chat_message_with_session(ch, "hi", "")
    assert ok_empty is False and "oturum" in err_empty.lower()

    ok_long, err_long = kp.send_chat_message_with_session(ch, "a" * 501, "tok-1")
    assert ok_long is False and "500" in err_long

    # 419 CSRF yenileme + başarılı gönderim testi (sahte curl_cffi oturumu)
    class _Resp:
        def __init__(self, code: int, body: bytes = b"{}") -> None:
            self.status_code = code
            self.content = body
            self.text = body.decode("utf-8", "replace")

    class _FakeSess:
        def __init__(self) -> None:
            self.posts: list[dict] = []
            self.cookies = {"XSRF-TOKEN": "xsrf-abc"}

        def post(self, url, json=None, headers=None, timeout=10.0):
            self.posts.append({"url": url, "json": json, "headers": dict(headers or {})})
            if len(self.posts) == 1:
                return _Resp(419, b'{"message":"CSRF token mismatch"}')
            return _Resp(200, b'{"status":{"code":200}}')

        def get(self, url, headers=None, timeout=6.0):
            return _Resp(204, b"")

    fake_sess = _FakeSess()
    from unittest import mock

    with mock.patch("providers.kick_provider._get_curl_session", return_value=fake_sess):
        ok, err = kp.send_chat_message_with_session(ch, "merhaba", "session_token=abc123")
    assert ok is True and err == ""
    assert len(fake_sess.posts) == 2
    assert fake_sess.posts[1]["headers"]["X-XSRF-TOKEN"] == "xsrf-abc"
    assert fake_sess.posts[1]["json"] == {"content": "merhaba", "type": "message"}

    with mock.patch("providers.kick_provider._get_curl_session", return_value=SimpleNamespace(
        post=lambda *_a, **_kw: _Resp(401, b"{}")
    )):
        ok_401, err_401 = kp.send_chat_message_with_session(ch, "test", "badtok")
    assert ok_401 is False and "geçersiz" in err_401.lower()

    # Twitch auth-token doğrulama testi
    tp = TwitchProvider()
    with mock.patch.object(
        tp,
        "_validate_oauth_token",
        return_value=(200, {"login": "TestUser", "user_id": "42"}),
    ):
        ident = tp.resolve_session_identity("auth-token=tw_secret_123")
    assert ident == ("tw_secret_123", "42", "testuser")
    tp.close()
    kp.close()


def test_vod_card_hover_never_sticks_and_child_leave_fires() -> None:
    root = ctk.CTk()
    root.geometry("960x640+-2400+-2400")
    try:
        # 1) bind_clickable_tree alt etiketten ayrılınca <Leave> tetiklemeli ve iç geçişlerde çift <Enter> üretmemeli
        events: list[str] = []
        box = ctk.CTkFrame(root, width=200, height=100)
        box.pack()
        lbl = ctk.CTkLabel(box, text="Kart etiketi")
        lbl.pack(padx=10, pady=10)
        bind_clickable_tree(
            box,
            on_enter=lambda: events.append("enter"),
            on_leave=lambda: events.append("leave"),
        )
        root.update()

        box.winfo_ismapped = lambda: True  # type: ignore[method-assign]
        box.winfo_rootx = lambda: 100  # type: ignore[method-assign]
        box.winfo_rooty = lambda: 100  # type: ignore[method-assign]
        box.winfo_width = lambda: 200  # type: ignore[method-assign]
        box.winfo_height = lambda: 100  # type: ignore[method-assign]
        box.winfo_containing = lambda _x, _y: lbl._label  # type: ignore[method-assign]

        # İçeri girildiğinde bir kez enter
        box.winfo_pointerxy = lambda: (150, 150)  # type: ignore[method-assign]
        box.event_generate("<Enter>", when="now")
        lbl._label.event_generate("<Enter>", when="now")
        root.update()
        assert events == ["enter"]

        # Kart içinde başka etikete geçerken leave tetiklenmemeli
        box.event_generate("<Leave>", when="now")
        root.update()
        assert events == ["enter"]

        # İmleç kart dışına çıkınca alt etiketten gelen <Leave> tetiklenmeli
        box.winfo_pointerxy = lambda: (50, 50)  # type: ignore[method-assign]
        lbl._label.event_generate("<Leave>", when="now")
        root.update()
        assert events == ["enter", "leave"]

        # 2) ChannelVodPanel tek aktif hover garantisi: 2. karta geçince 1. kartın yeşil kenarlığı temizlenmeli
        tm = ThemeManager("oled_black")
        lm = LanguageManager("en")
        dummy_app = SimpleNamespace(
            language_manager=lm,
            call_ui=lambda fn: fn(),
        )
        panel = ChannelVodPanel(
            root,
            app=dummy_app,  # type: ignore[arg-type]
            theme_manager=tm,
            on_select_vod=lambda _v: None,
            on_watch_live=lambda _c: None,
            on_open_url=lambda _u: None,
            on_close=lambda: None,
        )
        panel.pack(fill="both", expand=True)
        ch = ChannelInfo(platform="kick", channel_slug="tester", display_name="Tester", is_live=False)
        vods = [
            VodInfo(platform="kick", vod_id="v1", channel_slug="tester", title="VOD 1", url="https://kick.com/tester/videos/v1"),
            VodInfo(platform="kick", vod_id="v2", channel_slug="tester", title="VOD 2", url="https://kick.com/tester/videos/v2"),
        ]
        panel.set_vods(ch, vods)
        root.update_idletasks()

        assert len(panel._card_widgets) == 2
        tw0 = panel._card_widgets[0].winfo_children()[0]
        tw1 = panel._card_widgets[1].winfo_children()[0]
        assert isinstance(tw0, ctk.CTkFrame) and isinstance(tw1, ctk.CTkFrame)

        panel._set_hovered_thumb(tw0, "#53FC18")
        assert str(tw0.cget("border_color")) == "#53FC18"

        panel._set_hovered_thumb(tw1, "#53FC18")
        assert str(tw0.cget("border_color")) == tm.current.border
        assert str(tw1.cget("border_color")) == "#53FC18"

        panel._clear_hovered_thumb()
        assert str(tw1.cget("border_color")) == tm.current.border
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()


def test_kick_and_twitch_channel_emote_parsers() -> None:
    kick_payload = [
        {
            "id": 668,
            "name": None,
            "emotes": [
                {"id": 101, "channel_id": 668, "name": "subEmote", "subscribers_only": True},
                {"id": 102, "channel_id": 668, "name": "freeEmote", "subscribers_only": False},
                {"id": 102, "channel_id": 668, "name": "freeEmote", "subscribers_only": False},
            ],
        },
        {
            "id": "Global",
            "name": "Global",
            "emotes": [
                {"id": 201, "channel_id": None, "name": "globalWave", "subscribers_only": False},
            ],
        },
        {
            "id": "Emoji",
            "name": "Emojis",
            "emotes": [
                {"id": 301, "channel_id": None, "name": "emojiAngel", "subscribers_only": False},
            ],
        },
    ]
    k_sets = _parse_kick_emote_sets(kick_payload)
    assert [e.name for e in k_sets["channel"]] == ["freeEmote", "subEmote"]
    assert k_sets["channel"][0].insert_text == "[emote:102:freeEmote]"
    assert k_sets["channel"][0].image_url == "https://files.kick.com/emotes/102/fullsize"
    assert k_sets["global"][0].insert_text == "[emote:201:globalWave]"
    assert k_sets["emojis"][0].source == "emoji"

    twitch_payload = {
        "data": {
            "user": {
                "id": "99",
                "channel": {
                    "localEmoteSets": [
                        {
                            "id": "ls1",
                            "emotes": [
                                {"id": "tw1", "token": "lirikFR", "assetType": "STATIC"},
                            ],
                        }
                    ]
                },
                "subscriptionProducts": [
                    {
                        "id": "sp1",
                        "emotes": [
                            {"id": "tw2", "token": "lirikH", "assetType": "STATIC"},
                            {"id": "tw1", "token": "lirikFR", "assetType": "STATIC"},
                        ],
                    }
                ],
            },
            "emoteSet": {
                "id": "0",
                "emotes": [
                    {"id": "g1", "token": "Kappa", "assetType": "STATIC"},
                ],
            },
        }
    }
    tw_dark = _parse_twitch_gql_emotes(twitch_payload, is_light=False)
    assert [e.name for e in tw_dark["channel"]] == ["lirikFR", "lirikH"]
    assert tw_dark["channel"][0].subscribers_only is False
    assert tw_dark["channel"][1].subscribers_only is True
    assert tw_dark["channel"][0].insert_text == "lirikFR"
    assert tw_dark["channel"][0].image_url == "https://static-cdn.jtvnw.net/emoticons/v2/tw1/default/dark/2.0"
    assert [e.name for e in tw_dark["global"]] == ["Kappa"]
    assert tw_dark["global"][0].image_url == "https://static-cdn.jtvnw.net/emoticons/v2/g1/default/dark/2.0"

    tw_light = _parse_twitch_gql_emotes(twitch_payload, is_light=True)
    assert tw_light["channel"][0].image_url == "https://static-cdn.jtvnw.net/emoticons/v2/tw1/default/light/2.0"
    assert tw_light["global"][0].image_url == "https://static-cdn.jtvnw.net/emoticons/v2/g1/default/light/2.0"


def test_recent_emotes_strip_and_emote_picker_ui(tmp_path) -> None:
    from core.database import Database

    db = Database(str(tmp_path / "zen_emotes.db"))
    root = ctk.CTk()
    root.geometry("1100x700+-2400+-2400")
    try:
        tm = ThemeManager("oled_black")
        lm = LanguageManager("tr")
        ws = AuthService(db).ensure_default_workspace()
        view_container = ctk.CTkFrame(root, corner_radius=0)
        view_container.pack(fill="both", expand=True)

        emote_a = ChatEmoteItem(
            name="chanAlpha",
            insert_text="[emote:1001:chanAlpha]",
            image_url="https://files.kick.com/emotes/1001/fullsize",
            source="channel",
            emote_id="1001",
        )
        emote_b = ChatEmoteItem(
            name="chanBeta",
            insert_text="[emote:1002:chanBeta]",
            image_url="https://files.kick.com/emotes/1002/fullsize",
            source="channel",
            emote_id="1002",
        )
        emote_g = ChatEmoteItem(
            name="KEKW",
            insert_text="[emote:37226:KEKW]",
            image_url="https://files.kick.com/emotes/37226/fullsize",
            source="global",
            emote_id="37226",
        )
        many_emojis = [
            ChatEmoteItem(
                name=f"emoji_{i}",
                insert_text=f"[emote:{2000 + i}:emoji_{i}]",
                image_url=f"https://files.kick.com/emotes/{2000 + i}/fullsize",
                source="emoji",
                emote_id=str(2000 + i),
            )
            for i in range(70)
        ]

        class _FakeProvider:
            platform_meta = PlatformMeta(
                id="kick",
                display_name="Kick",
                accent_color="#53FC18",
                hover_color="#41D80E",
                soft_bg_color="#0F1F0D",
                supports_chat=True,
            )

            def resolve_emote_channel_id(self, _ch: ChannelInfo) -> str:
                return ""

            def get_channel_emotes(self, _slug: str) -> dict[str, list[ChatEmoteItem]]:
                return {"channel": [emote_a, emote_b], "global": [emote_g], "emojis": many_emojis}

            def connect_chat(self, channel, on_message=None, on_status=None, **_kw):
                return ChatHandle(threading.Event())

        root.theme_manager = tm
        root.language_manager = lm
        root.current_user = ws
        root.current_prefs = UserPreferences(user_id=ws.id, chat_open=True)
        root.channels = []
        root.linked_accounts = {}
        root.db = db
        root.registry = SimpleNamespace(
            all=lambda: [_FakeProvider()],
            get=lambda pid: _FakeProvider() if pid == "kick" else None,
        )
        root.view_container = view_container
        root.toast = SimpleNamespace(show=lambda *_a, **_kw: None)
        root.topbar = SimpleNamespace(set_navigation_state=lambda *_a, **_kw: None)
        root.active_view_name = "player"
        root.active_platform_id = "kick"
        root.run_bg = lambda fn, name="": fn()
        root.call_ui = lambda fn: fn()
        root.set_chrome_visible = lambda **_kw: None
        root.update_window_title = lambda **_kw: None
        root.get_kick_session_token = lambda: "kick-sess-tok"
        root.get_twitch_session_token = lambda: ""

        pv = PlayerView(view_container, root)  # type: ignore[arg-type]
        root.save_user_preferences = (
            lambda _p, sync_player=False: pv.sync_preferences_to_player() if sync_player else None
        )
        pv.grid(row=0, column=0, sticky="nsew")
        pv._restored_tabs_for_user_id = ws.id
        pv._media.fetch_pil_async = lambda *_a, **_kw: None
        pv._emote_manager.get_channel_emotes = lambda *_a, **_kw: {}

        ch = ChannelInfo(platform="kick", channel_slug="tester", display_name="Tester", is_live=True)
        pv._chat_target_channel = ch
        pv._connect_chat_for(ch, None)
        root.update_idletasks()

        assert not hasattr(pv, "chat_send_btn")
        assert hasattr(pv, "chat_emote_btn")
        assert pv.chat_composer_wrap.winfo_manager() == "pack"
        assert pv.chat_recent_emotes_row.winfo_manager() == "pack"
        # Son emojiler şeridi girdi kutusunun hemen üstünde yerleşmeli
        slaves = pv.chat_input_bar.pack_slaves()
        assert slaves.index(pv.chat_recent_emotes_row) < slaves.index(pv.chat_composer_wrap)

        # Önce emote_b sonra emote_a kullan -> en son kullanılan emote_a EN SOLDA (indeks 0) olmalı
        pv._insert_emote_into_input(emote_b)
        pv._insert_emote_into_input(emote_a)
        root.update_idletasks()

        assert [e.name for e in pv._recent_emotes] == ["chanAlpha", "chanBeta"]
        strip = pv._get_recent_strip_emotes()
        assert [e.name for e in strip[:3]] == ["chanAlpha", "chanBeta", "KEKW"]
        assert len(pv._emote_strip_widgets) == 9
        assert emote_b.insert_text in pv.chat_input_entry.get()
        assert emote_a.insert_text in pv.chat_input_entry.get()

        # Kalıcılık: yeni oturumda DB'den aynı sırada geri yüklenmeli
        reloaded = pv._load_recent_emotes("kick")
        assert [e.name for e in reloaded] == ["chanAlpha", "chanBeta"]

        # Emoji butonu kanal emoji seçicisini açabilmeli ve 70 emoji arasında KEKW gizlenmemeli
        pv.chat_emote_btn.invoke()
        root.update_idletasks()
        assert pv._emote_picker_open is True
        assert pv.chat_emote_picker.winfo_manager() == "place"

        def _collect_tk_label_texts(parent: tk.Misc) -> list[str]:
            out: list[str] = []
            for child in parent.winfo_children():
                if isinstance(child, tk.Label):
                    out.append(str(child.cget("text")))
                out.extend(_collect_tk_label_texts(child))
            return out

        assert "KEKW" in _collect_tk_label_texts(pv.chat_emote_scroll)

        # Genel sekmesine geçince de KEKW görüntülenmeli
        pv._select_emote_picker_tab("global")
        root.update_idletasks()
        assert "KEKW" in _collect_tk_label_texts(pv.chat_emote_scroll)

        # Aramada da KEKW bulunabilmeli
        pv.chat_emote_search_entry.insert(0, "kekw")
        pv._render_emote_picker_contents()
        root.update_idletasks()
        assert _collect_tk_label_texts(pv.chat_emote_scroll) == ["KEKW"]

        pv.chat_emote_btn.invoke()
        root.update_idletasks()
        assert pv._emote_picker_open is False
        assert pv.chat_emote_picker.winfo_manager() == ""

        # Oynatıcı ayarları menüsünden (popover) sohbete yazma aç/kapat çalışmalı
        pv._open_settings_popover()
        root.update_idletasks()
        assert pv._popover is not None
        pv._popover._chat_input_var.set(False)
        pv._popover._handle_chat_input_toggle()
        root.update_idletasks()
        assert root.current_prefs.extra["chat_input_enabled"] is False
        assert pv.chat_input_bar.winfo_manager() == ""

        pv._popover._chat_input_var.set(True)
        pv._popover._handle_chat_input_toggle()
        root.update_idletasks()
        assert root.current_prefs.extra["chat_input_enabled"] is True
        assert pv.chat_input_bar.winfo_manager() == "grid"
        pv._popover.destroy()
        pv._popover = None

        pv.shutdown()
    finally:
        from assets import logo_assets as _la

        _la._ctk_image_cache.clear()
        root.destroy()
        db.close()
