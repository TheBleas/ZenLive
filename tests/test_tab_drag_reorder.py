"""Chrome/Edge tarzı sekme sürükle-bırak animasyonu ve sekme yaşam döngüsü testleri."""

from __future__ import annotations

import json
import time
import tkinter as tk
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
import pytest

from core.models import ChannelInfo, User, UserPreferences
from core.player import PlayerState
from themes.theme_manager import ThemeManager
from ui.player.tabs import _StreamTab, _TabsMixin


class _FakePlayer:
    """libmpv olmadan sekme geçişi ve ses/video durum tutarlılığını izleyen sahte oynatıcı."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.throttled: bool = False
        self.muted: bool = False
        self.volume: int = 100
        self.speed: float = 1.0
        self.terminated: bool = False
        self.stopped: bool = False
        self.state = PlayerState(position=42.0, paused=False, is_vod=False, is_live_dvr=False)

    def throttle_for_background(self, val: bool, *, keep_playing: bool = False) -> None:
        self.throttled = bool(val)
        if val:
            self.muted = True

    def apply_video_settings(self, **_kwargs) -> None:
        return

    def set_volume(self, vol: int) -> None:
        self.volume = int(vol)

    def set_mute(self, muted: bool) -> None:
        self.muted = bool(muted)

    def set_speed(self, speed: float) -> None:
        self.speed = float(speed)

    def get_state(self) -> PlayerState:
        return self.state

    def stop(self) -> None:
        self.stopped = True

    def terminate(self) -> None:
        self.terminated = True


class _FakeDb:
    def __init__(self) -> None:
        self.state: dict[str, str] = {}

    def set_app_state(self, key: str, value: str) -> None:
        self.state[key] = value

    def get_app_state(self, key: str) -> str | None:
        return self.state.get(key)


class _TabBarHarness(_TabsMixin, ctk.CTkFrame):
    """PlayerView olmadan gerçek CTk widget ağacıyla _TabsMixin'i sınayan test düzeneği."""

    MAX_STREAM_TABS = 8

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, corner_radius=0)
        self.theme_manager = ThemeManager("zen_dark")
        self.db = _FakeDb()
        self.app = SimpleNamespace(
            current_user=User(id=1, username="tester", display_name="Tester"),
            current_prefs=UserPreferences(user_id=1, volume=80, boost=100, muted=False),
            channels=[],
            db=self.db,
            registry=SimpleNamespace(get=lambda _pid: None, all=lambda: []),
            run_bg=lambda fn, name="": fn(),
            call_ui=lambda fn: fn(),
            topbar=SimpleNamespace(set_navigation_state=lambda *_a, **_kw: None),
            toast=SimpleNamespace(show=lambda *_a, **_kw: None),
            update_window_title=lambda **_kw: None,
            active_platform_id="kick",
        )

        self.platform_id: str = "kick"
        self.active_channel: ChannelInfo | None = None
        self.active_vod = None
        self._is_vod_playing: bool = False
        self._user_stopped: bool = False
        self._vod_panel_open: bool = False
        self._current_quality: str = "En iyi"
        self._current_speed: float = 1.0
        self._scrubbing: bool = False
        self.player = None
        self._latest_state = PlayerState()
        self._state_lock = __import__("threading").Lock()
        self._player_ui_cache: dict[str, object] = {}

        self._stream_tabs: list[_StreamTab] = []
        self._active_tab_id: str | None = None
        self._restored_tabs_for_user_id: int | None = 1
        self._tab_widgets: list[ctk.CTkFrame] = []
        self._tab_pill_map: dict[str, ctk.CTkFrame] = {}
        self._tab_drag_tid: str | None = None
        self._tab_drag_start_x: int = 0
        self._tab_drag_moved: bool = False
        self._tab_drag_active: bool = False
        self._tab_drag_offset_x: float = 0.0
        self._tab_drag_cur_x: float = 0.0
        self._tab_drag_scale: float = 0.0
        self._tab_drop_tid: str | None = None
        self._tab_pill_widths: dict[str, int] = {}
        self._tab_pill_x: dict[str, float] = {}
        self._tab_pill_target_x: dict[str, float] = {}
        self._tab_pill_idle_bg: dict[str, str] = {}
        self._tab_anim_after_id: str | None = None

        self.stream_tab_bar = ctk.CTkFrame(self, height=40, width=860, corner_radius=0)
        self.stream_tab_bar.pack(fill="x", expand=False)
        self.stream_tab_bar.pack_propagate(False)

        self.stream_tabs_inner = ctk.CTkFrame(
            self.stream_tab_bar,
            height=39,
            width=840,
            fg_color="transparent",
            corner_radius=0,
        )
        self.stream_tabs_inner.pack(fill="both", expand=True, padx=8, pady=(0, 1))
        self.stream_tabs_inner.pack_propagate(False)

        self.video_holder = tk.Frame(self, width=200, height=120, bg="#000000")
        self.video_holder.pack(fill="both", expand=True)

        self.switched_to: list[str] = []
        self.stop_playback_calls: int = 0

    # _TabsMixin bağımlılık saplamaları
    def _apply_pane_visibility(self) -> None:
        return

    def _cancel_video_pointer_gesture(self, **_kwargs) -> None:
        return

    def _render_sidebar_channels(self, **_kwargs) -> None:
        return

    def _connect_chat_for(self, **_kwargs) -> None:
        return

    def _hide_overlay(self) -> None:
        return

    def _show_overlay(self, **_kwargs) -> None:
        return

    def _flush_player_state_ui(self) -> None:
        return

    def _update_header_for_tab(self, _tab: _StreamTab) -> None:
        return

    def _update_loading_ui_for_tab(self, _tab: _StreamTab) -> None:
        return

    def _update_status_header(self, **_kwargs) -> None:
        return

    def stop_playback_only(self, clear_tabs: bool = True) -> None:
        self.stop_playback_calls += 1
        self._cancel_tab_drag_anim()

    def make_live_tab(self, slug: str, title: str, *, active: bool = False) -> _StreamTab:
        ch = ChannelInfo(platform="kick", channel_slug=slug, display_name=title, is_live=True)
        surface = tk.Frame(self.video_holder, bg="#000000")
        surface.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
        player = _FakePlayer(slug)
        if not active:
            player.throttle_for_background(True)
        tab = _StreamTab(
            tab_id=f"live:kick:{slug}",
            platform="kick",
            channel=ch,
            vod=None,
            is_vod=False,
            title=title,
            surface=surface,
            player=player,  # type: ignore[arg-type]
            started=True,
        )
        self._stream_tabs.append(tab)
        if active:
            self._active_tab_id = tab.tab_id
            self.active_channel = ch
            self.player = player  # type: ignore[assignment]
        return tab


def _pump_until(root: tk.Misc, predicate, *, timeout_sec: float = 1.8) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        root.update()
        if predicate():
            return
        time.sleep(0.01)
    root.update()


def _find_close_button(pill: ctk.CTkFrame) -> ctk.CTkButton:
    for child in pill.winfo_children():
        if isinstance(child, ctk.CTkButton):
            return child
        for sub in child.winfo_children():
            if isinstance(sub, ctk.CTkButton):
                return sub
    raise AssertionError("close_btn bulunamadı")


def _find_title_label(pill: ctk.CTkFrame) -> ctk.CTkLabel:
    for child in pill.winfo_children():
        for sub in child.winfo_children():
            if isinstance(sub, ctk.CTkLabel) and str(sub.cget("text") or "").strip():
                return sub
    raise AssertionError("title_lbl bulunamadı")


@pytest.fixture(scope="module")
def tk_root():
    root = ctk.CTk()
    root.geometry("900x200+-2500+-2500")
    root.update()
    try:
        yield root
    finally:
        try:
            if root.winfo_exists():
                root.destroy()
        except tk.TclError:
            pass


@pytest.fixture()
def tk_harness(tk_root):
    harness = _TabBarHarness(tk_root)
    harness.pack(fill="both", expand=True)
    tk_root.update()
    try:
        yield tk_root, harness
    finally:
        harness._cancel_tab_drag_anim()
        try:
            if harness.winfo_exists():
                harness.destroy()
            tk_root.update()
        except tk.TclError:
            pass


def test_short_click_switches_tab_without_reordering(tk_harness) -> None:
    root, h = tk_harness
    t1 = h.make_live_tab("alpha", "Alpha", active=True)
    t2 = h.make_live_tab("beta", "Beta")
    t3 = h.make_live_tab("gamma", "Gamma")
    h._render_stream_tabs()
    root.update()

    inner_root_x = h.stream_tabs_inner.winfo_rootx()
    t2_start_x = int(inner_root_x + h._tab_pill_x[t2.tab_id] + 20)

    with mock.patch.object(h, "switch_stream_tab", wraps=h.switch_stream_tab) as spy_switch:
        h._on_tab_press(SimpleNamespace(x_root=t2_start_x), t2.tab_id)
        # 5px hareket (< 7px eşik) -> sürükleme başlamamalı
        h._on_tab_drag(SimpleNamespace(x_root=t2_start_x + 5), t2.tab_id)
        assert h._tab_drag_active is False
        assert h._tab_drag_moved is False
        h._on_tab_release(SimpleNamespace(x_root=t2_start_x + 5), t2.tab_id)

        assert spy_switch.call_count == 1
        assert spy_switch.call_args[0] == (t2.tab_id,)

    assert [t.tab_id for t in h._stream_tabs] == [t1.tab_id, t2.tab_id, t3.tab_id]
    assert h._active_tab_id == t2.tab_id
    assert h.player is t2.player
    assert t1.player.throttled is True
    assert t2.player.throttled is False
    assert t2.player.muted is False


def test_drag_reorder_equal_and_unequal_widths_animates_settles_and_persists(tk_harness) -> None:
    root, h = tk_harness
    # Farklı genişlikli sekmeler: dar, çok geniş, orta
    t1 = h.make_live_tab("a", "A", active=True)
    t2 = h.make_live_tab("verylongname", "VeryLongChannelName", active=False)
    t3 = h.make_live_tab("mid", "MidTab", active=False)
    h._render_stream_tabs()
    root.update()

    w1 = h._tab_pill_widths[t1.tab_id]
    w2 = h._tab_pill_widths[t2.tab_id]
    w3 = h._tab_pill_widths[t3.tab_id]
    assert w2 > w1  # Eşit olmayan genişlikler doğrulandı

    orig_players = {t.tab_id: t.player for t in h._stream_tabs}
    orig_surfaces = {t.tab_id: t.surface for t in h._stream_tabs}

    inner_root_x = h.stream_tabs_inner.winfo_rootx()
    scale_factor = h.stream_tabs_inner._get_widget_scaling()

    def _to_root_x(logical_x: float) -> int:
        return int(round(inner_root_x + logical_x * scale_factor))

    # 1) t1'i SAĞA sürükleyerek t2 ve t3'ün ötesine geçir
    start_logical_x = h._tab_pill_x[t1.tab_id] + 15.0
    h._on_tab_press(SimpleNamespace(x_root=_to_root_x(start_logical_x)), t1.tab_id)
    # >= 7px hareket ile sürüklemeyi aktive et
    h._on_tab_drag(SimpleNamespace(x_root=_to_root_x(start_logical_x) + 12), t1.tab_id)
    assert h._tab_drag_active is True
    assert h._tab_anim_after_id is not None

    # Sürüklenen sekme kardeşlerin üstüne yükselmiş (stacking order'da en sonda) olmalı
    children_order = root.tk.splitlist(root.tk.call("winfo", "children", str(h.stream_tabs_inner)))
    assert children_order[-1] == str(h._tab_pill_map[t1.tab_id])

    # Animasyon kareleri çalıştığında sürüklenen sekmenin genişlik ve yüksekliği büyümeli
    _pump_until(root, lambda: h._tab_drag_scale > 0.7)
    pill1 = h._tab_pill_map[t1.tab_id]
    cur_w, cur_h = getattr(pill1, "_zen_pill_wh")
    assert cur_w > w1
    assert cur_h > h._TAB_IDLE_H
    assert int(pill1.cget("border_width")) == 2

    # t1'i sağ uca sürükle -> sıra [t2, t3, t1] olmalı
    far_right_logical = h._tab_pill_x[t3.tab_id] + w3 + 20.0
    t2_x_before_slide = h._tab_pill_x[t2.tab_id]
    h._on_tab_drag(SimpleNamespace(x_root=_to_root_x(far_right_logical)), t1.tab_id)
    assert [t.tab_id for t in h._stream_tabs] == [t2.tab_id, t3.tab_id, t1.tab_id]

    # Yerinden oynayan kardeş (t2) anında zıplamak yerine after kareleriyle yumuşak kaymalı
    t2_target = h._tab_pill_target_x[t2.tab_id]
    assert t2_target < t2_x_before_slide
    h._tick_tab_drag_anim()
    t2_x_mid = h._tab_pill_x[t2.tab_id]
    assert t2_target < t2_x_mid < t2_x_before_slide

    # Bırak -> yumuşak yerleşim, boşta boyut/kenarlık geri yükleme ve DB kalıcılığı
    h._on_tab_release(SimpleNamespace(x_root=_to_root_x(far_right_logical)), t1.tab_id)
    assert h._tab_drag_active is False
    assert h._tab_drop_tid == t1.tab_id

    _pump_until(root, lambda: h._tab_drop_tid is None and h._tab_anim_after_id is None)
    assert h._tab_drop_tid is None
    assert h._tab_anim_after_id is None
    assert getattr(pill1, "_zen_pill_wh") == (w1, h._TAB_IDLE_H)
    assert int(pill1.cget("border_width")) == 0
    assert abs(h._tab_pill_x[t1.tab_id] - h._tab_pill_target_x[t1.tab_id]) <= 0.5

    # Kalıcılık kontrolü
    saved = json.loads(h.db.state["saved_stream_tabs_user_1"])
    assert [entry["tab_id"] for entry in saved["tabs"]] == [t2.tab_id, t3.tab_id, t1.tab_id]

    # player / surface / active_tab_id eşleşmesi birebir korunmalı
    assert h._active_tab_id == t1.tab_id
    for t in h._stream_tabs:
        assert t.player is orig_players[t.tab_id]
        assert t.surface is orig_surfaces[t.tab_id]

    # 2) Şimdi t1'i en sağdan SOLA doğru t3 ve t2'nin soluna geri sürükle -> [t1, t2, t3]
    start_right_logical = h._tab_pill_x[t1.tab_id] + 15.0
    h._on_tab_press(SimpleNamespace(x_root=_to_root_x(start_right_logical)), t1.tab_id)
    h._on_tab_drag(SimpleNamespace(x_root=_to_root_x(start_right_logical) - 12), t1.tab_id)
    assert h._tab_drag_active is True
    h._on_tab_drag(SimpleNamespace(x_root=_to_root_x(h._TAB_SLOT_START_X)), t1.tab_id)
    assert [t.tab_id for t in h._stream_tabs] == [t1.tab_id, t2.tab_id, t3.tab_id]
    h._on_tab_release(SimpleNamespace(x_root=_to_root_x(h._TAB_SLOT_START_X)), t1.tab_id)
    _pump_until(root, lambda: h._tab_drop_tid is None and h._tab_anim_after_id is None)
    assert h._tab_drop_tid is None
    assert int(pill1.cget("border_width")) == 0

    # 3) Eşit genişlikli sekmelerde sınır geçişi doğrulaması
    h._stream_tabs.clear()
    e1 = h.make_live_tab("eq1", "TabA", active=True)
    e2 = h.make_live_tab("eq2", "TabB", active=False)
    h._render_stream_tabs()
    root.update()
    h._tab_pill_widths[e1.tab_id] = 120
    h._tab_pill_widths[e2.tab_id] = 120
    h._tab_pill_x = h._compute_tab_slot_xs()
    h._tab_pill_target_x = dict(h._tab_pill_x)

    s_log = h._tab_pill_x[e1.tab_id] + 20.0
    h._on_tab_press(SimpleNamespace(x_root=_to_root_x(s_log)), e1.tab_id)
    # 120px genişlik + 6px boşluk -> 70px sağa kayınca orta nokta komşu sınırını geçer
    h._on_tab_drag(SimpleNamespace(x_root=_to_root_x(s_log + 75.0)), e1.tab_id)
    assert [t.tab_id for t in h._stream_tabs] == [e2.tab_id, e1.tab_id]
    h._on_tab_release(SimpleNamespace(x_root=_to_root_x(s_log + 75.0)), e1.tab_id)
    _pump_until(root, lambda: h._tab_drop_tid is None and h._tab_anim_after_id is None)

    # Sıralama sonrası sekme geçişi ses/player eşleşmesini bozmamalı
    h.switch_stream_tab(e2.tab_id)
    assert h._active_tab_id == e2.tab_id
    assert h.player is e2.player
    assert e1.player.throttled is True
    assert e2.player.throttled is False
    assert e2.player.muted is False


def test_close_button_and_middle_click_close_exact_tab_without_drag(tk_harness) -> None:
    root, h = tk_harness
    t1 = h.make_live_tab("one", "One", active=True)
    t2 = h.make_live_tab("two", "Two")
    t3 = h.make_live_tab("three", "Three")
    p2 = t2.player
    p3 = t3.player
    h._render_stream_tabs()
    root.update()

    # 1) t2'nin close_btn düğmesine tıkla -> sadece t2 kapanmalı, sürükleme başlamamalı
    close_btn_2 = _find_close_button(h._tab_pill_map[t2.tab_id])
    close_btn_2.invoke()
    root.update()

    assert [t.tab_id for t in h._stream_tabs] == [t1.tab_id, t3.tab_id]
    assert h._tab_drag_active is False
    assert h._tab_drag_tid is None
    assert p2.terminated is True
    assert t2.player is None
    assert h._active_tab_id == t1.tab_id

    # 2) t3'ün başlık etiketi üzerinde gerçek <Button-2> orta tık -> sadece t3 kapanmalı
    title_lbl_3 = _find_title_label(h._tab_pill_map[t3.tab_id])
    inner_lbl = getattr(title_lbl_3, "_label", title_lbl_3)
    inner_lbl.event_generate("<Button-2>", x=4, y=4, when="now")
    root.update()

    assert [t.tab_id for t in h._stream_tabs] == [t1.tab_id]
    assert p3.terminated is True
    assert t3.player is None
    assert h._tab_drag_active is False
    assert h._tab_anim_after_id is None


def test_hover_does_not_conflict_with_active_drag_or_settle(tk_harness) -> None:
    root, h = tk_harness
    t1 = h.make_live_tab("hover1", "Hover1", active=True)
    t2 = h.make_live_tab("hover2", "Hover2")
    h._render_stream_tabs()
    root.update()

    inner_root_x = h.stream_tabs_inner.winfo_rootx()
    pill1 = h._tab_pill_map[t1.tab_id]
    pill2 = h._tab_pill_map[t2.tab_id]

    # Sürükleme aktifken kardeş sekme üzerinde <Enter>/<Leave> kenarlık eklememeli
    h._on_tab_press(SimpleNamespace(x_root=inner_root_x + 20), t1.tab_id)
    h._on_tab_drag(SimpleNamespace(x_root=inner_root_x + 40), t1.tab_id)
    assert h._tab_drag_active is True
    assert int(pill1.cget("border_width")) == 2

    pill2._canvas.event_generate("<Enter>", x=4, y=4, when="now")
    pill2._canvas.event_generate("<Leave>", x=4, y=4, when="now")
    root.update()
    assert int(pill2.cget("border_width")) == 0
    assert int(pill1.cget("border_width")) == 2

    h._on_tab_release(SimpleNamespace(x_root=inner_root_x + 40), t1.tab_id)
    _pump_until(root, lambda: h._tab_drop_tid is None and h._tab_anim_after_id is None)
    assert int(pill1.cget("border_width")) == 0


def test_rerender_and_destroy_during_active_drag_or_settle_no_tcl_error(tk_harness) -> None:
    root, h = tk_harness
    t1 = h.make_live_tab("first", "First", active=True)
    t2 = h.make_live_tab("second", "Second")
    h._render_stream_tabs()
    root.update()

    inner_root_x = h.stream_tabs_inner.winfo_rootx()

    # Aktif sürükleme sırasında _render_stream_tabs çağrısı zamanlayıcıyı temizlemeli
    h._on_tab_press(SimpleNamespace(x_root=inner_root_x + 20), t1.tab_id)
    h._on_tab_drag(SimpleNamespace(x_root=inner_root_x + 40), t1.tab_id)
    assert h._tab_drag_active is True
    assert h._tab_anim_after_id is not None

    h._render_stream_tabs()
    root.update()
    assert h._tab_drag_active is False
    assert h._tab_drag_tid is None
    assert h._tab_anim_after_id is None

    # Drop settle sırasında widget ağacını yok et -> sıfır TclError ve temiz iptal
    h._on_tab_press(SimpleNamespace(x_root=inner_root_x + 20), t1.tab_id)
    h._on_tab_drag(SimpleNamespace(x_root=inner_root_x + 150), t1.tab_id)
    h._on_tab_release(SimpleNamespace(x_root=inner_root_x + 150), t1.tab_id)
    assert h._tab_drop_tid == t1.tab_id
    assert h._tab_anim_after_id is not None

    h._cancel_tab_drag_anim()
    h.destroy()
    root.update()

    # Yok edildikten sonra _tick_tab_drag_anim doğrudan çağrılsa dahi TclError fırlatmamalı
    h._tick_tab_drag_anim()
    assert h._tab_anim_after_id is None
    assert h._tab_drag_active is False


def test_tab_pill_content_stays_inside_border_and_corners(tk_harness) -> None:
    root, h = tk_harness
    t1 = h.make_live_tab("rraenee", "RRaenee", active=True)
    t2 = h.make_live_tab("elraenn", "Elraenn", active=False)
    h._render_stream_tabs()
    root.update()

    def _assert_margins(pill: ctk.CTkFrame) -> None:
        contents = [c for c in pill.winfo_children() if isinstance(c, ctk.CTkFrame)]
        assert len(contents) == 1
        content = contents[0]
        pw, ph = pill.winfo_width(), pill.winfo_height()
        cx, cy = content.winfo_x(), content.winfo_y()
        cw, ch = content.winfo_width(), content.winfo_height()
        left_margin = cx
        right_margin = pw - (cx + cw)
        top_margin = cy
        bottom_margin = ph - (cy + ch)
        assert left_margin >= 6, f"Sol kenar boşluğu yetersiz: {left_margin}"
        assert right_margin >= 6, f"Sağ kenar boşluğu yetersiz: {right_margin}"
        assert top_margin >= 4, f"Üst kenar boşluğu yetersiz: {top_margin}"
        assert bottom_margin >= 4, f"Alt kenar boşluğu yetersiz: {bottom_margin}"

    for tab in (t1, t2):
        pill = h._tab_pill_map[tab.tab_id]
        _assert_margins(pill)
        # Hover kenarlığı etkinken (border_width=1)
        pill.configure(border_width=1, border_color=h.theme_manager.current.border_focus)
        root.update()
        _assert_margins(pill)

    # Sürükleme sırasında (border_width=2 ve ölçeklenmiş boyut)
    inner_root_x = h.stream_tabs_inner.winfo_rootx()
    h._on_tab_press(SimpleNamespace(x_root=inner_root_x + 20), t1.tab_id)
    h._on_tab_drag(SimpleNamespace(x_root=inner_root_x + 36), t1.tab_id)
    _pump_until(root, lambda: h._tab_drag_scale > 0.7)
    _assert_margins(h._tab_pill_map[t1.tab_id])
    h._on_tab_release(SimpleNamespace(x_root=inner_root_x + 36), t1.tab_id)
    _pump_until(root, lambda: h._tab_drop_tid is None and h._tab_anim_after_id is None)
