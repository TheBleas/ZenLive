"""Monitör özelliklerine duyarlı GPU upscale profilleri, shader zinciri ve sohbet gecikmesi testleri."""

from __future__ import annotations

import json
import os
import sqlite3
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
import pytest

from auth.auth_service import AuthService
from core.config import (
    APP_DIR,
    find_shader_file,
    get_upscale_options_for_monitor,
    resolve_upscale_profile,
)
from core.database import Database
from core.i18n import set_language
from core.models import User, UserPreferences
from core.player import ZenLivePlayer
from themes.theme_manager import ThemeManager
from ui.player.settings_popover import _PlayerSettingsPopover
from ui.settings_view import SettingsView


class _FakeMPVForUpscale:
    def __init__(self, **kwargs) -> None:
        self.init_kwargs: dict[str, object] = dict(kwargs)
        self.props: dict[str, object] = {}
        self.commands: list[tuple] = []
        self.pause: bool = False
        self.mute: bool = False
        self.volume: float = 100.0
        self.speed: float = 1.0

    def __setitem__(self, key: str, value: object) -> None:
        self.props[key] = value

    def __getitem__(self, key: str) -> object:
        return self.props.get(key)

    def property_observer(self, _name: str):
        return lambda fn: fn

    def event_callback(self, _name: str):
        return lambda fn: fn

    def command(self, *args) -> None:
        self.commands.append(args)

    def play(self, _url: str) -> None:
        return

    def terminate(self) -> None:
        return


def test_all_glsl_shaders_exist_and_have_valid_hooks() -> None:
    expected_shaders = (
        "FSRCNNX_x2_8-0-4-1.glsl",
        "FSRCNNX_x2_16-0-4-1.glsl",
        "ArtCNN_C4F16.glsl",
        "ArtCNN_C4F32.glsl",
        "ArtCNN_C4F32_DN.glsl",
        "CfL_Prediction.glsl",
        "CAS.glsl",
    )
    for name in expected_shaders:
        path = find_shader_file(name)
        assert path and os.path.isfile(path), f"Shader eksik: {name}"
        assert os.path.getsize(path) > 512, f"Shader çok küçük: {name}"
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        assert "//!HOOK" in text, f"Shader içinde //!HOOK bulunamadı: {name}"
    assert not find_shader_file("OLED_HUD_Dimmer.glsl")


def test_monitor_upscale_options_filter_and_adapt_correctly() -> None:
    # 1080p: 4 seçenek, cas_cfl_1080 önerilen
    opts_1080 = get_upscale_options_for_monitor("1080p", "ips_va")
    assert [o.id for o in opts_1080] == ["off", "cas_cfl_1080", "fsrcnnx8", "artcnn16_cfl"]
    assert next(o for o in opts_1080 if o.id == "cas_cfl_1080").recommended is True
    assert all(o.gpu_requirement for o in opts_1080)

    # 1440p OLED: artcnn32_dn_ultra önerilen, hafif CAS (0.22) ve 3x deband
    opts_2k_oled = get_upscale_options_for_monitor("1440p", "oled")
    assert len(opts_2k_oled) == 6
    ultra_oled = next(o for o in opts_2k_oled if o.id == "artcnn32_dn_ultra")
    assert ultra_oled.recommended is True
    assert "OLED" in ultra_oled.badge_text
    assert ultra_oled.cas_sharpness == pytest.approx(0.22)
    assert ultra_oled.deband_iterations == 3
    assert ultra_oled.deband_grain == 16
    assert ultra_oled.dither == "error-diffusion"

    # 1440p IPS: artcnn32_sharp önerilen, daha belirgin CAS ve 2x deband
    opts_2k_ips = get_upscale_options_for_monitor("1440p", "ips_va")
    sharp_ips = next(o for o in opts_2k_ips if o.id == "artcnn32_sharp")
    assert sharp_ips.recommended is True
    assert sharp_ips.cas_sharpness == pytest.approx(0.40)
    assert sharp_ips.deband_iterations == 2

    # 2160p (4K): gereksinimler 4K seviyesine çıkar ve artcnn32_dn_ultra önerilir
    opts_4k = get_upscale_options_for_monitor("2160p", "oled")
    ultra_4k = next(o for o in opts_4k if o.id == "artcnn32_dn_ultra")
    assert ultra_4k.recommended is True
    assert "16 GB" in ultra_4k.gpu_requirement

    # Eski 1080p profili (cas_cfl_1080) 1440p listesinde yoksa güvenli şekilde fallback yapmalı
    fallback = resolve_upscale_profile(
        "cas_cfl_1080",
        shader_enabled=True,
        resolution="1440p",
        panel="oled",
    )
    assert fallback.id in {o.id for o in opts_2k_oled}
    assert resolve_upscale_profile("artcnn32_dn_ultra", shader_enabled=False).id == "off"


def test_zenlive_player_applies_ordered_shaders_deband_dither_and_opts() -> None:
    fake_mod = SimpleNamespace(MPV=_FakeMPVForUpscale)
    with mock.patch("core.player.mpv", fake_mod):
        player = ZenLivePlayer(wid=4242)

    raw: _FakeMPVForUpscale = player.mpv_instance
    assert raw.init_kwargs["gpu_api"] == "vulkan,d3d11"
    assert raw.init_kwargs["gpu_shader_cache"] is True
    cache_dir = str(raw.init_kwargs.get("gpu_shader_cache_dir") or "")
    assert cache_dir and os.path.isdir(cache_dir)
    assert raw.init_kwargs["d3d11_exclusive_fs"] is False
    assert raw.init_kwargs["video_sync"] == "audio"
    assert raw.init_kwargs["interpolation"] is False

    player.apply_video_settings(
        "ewa_lanczossharp",
        True,
        upscale_profile="artcnn32_dn_ultra",
        monitor_resolution="1440p",
        monitor_panel="oled",
    )

    assert raw.props.get("video-sync") != "display-resample"
    assert raw.props.get("interpolation") is not True
    assert "tscale" not in raw.props
    assert raw.props["deband"] is True
    assert raw.props["deband-iterations"] == 3
    assert raw.props["deband-grain"] == 16
    assert raw.props["dither"] == "error-diffusion"
    assert raw.props["error-diffusion"] == "burkes"
    assert raw.props["sigmoid-upscaling"] is True
    assert raw.props["correct-downscaling"] is True
    assert raw.props["linear-downscaling"] is True

    appended = [
        os.path.basename(cmd[3])
        for cmd in raw.commands
        if len(cmd) >= 4 and cmd[:3] == ("change-list", "glsl-shaders", "append")
    ]
    assert appended == [
        "ArtCNN_C4F32_DN.glsl",
        "CfL_Prediction.glsl",
        "CAS.glsl",
    ]
    opts_str = str(raw.props.get("glsl-shader-opts") or "")
    assert "Sharpness=0.22" in opts_str
    assert "oled_enabled" not in opts_str

    # Güç tasarruflu arka plana alındığında temizlenmeli, uyanınca tüm ayarlar geri yüklenmeli
    player.throttle_for_background(True, keep_playing=False)
    assert raw.props["deband"] is False
    assert raw.props["glsl-shader-opts"] == ""
    raw.commands.clear()
    player.throttle_for_background(False)
    restored = [
        os.path.basename(cmd[3])
        for cmd in raw.commands
        if len(cmd) >= 4 and cmd[:3] == ("change-list", "glsl-shaders", "append")
    ]
    assert restored == [
        "ArtCNN_C4F32_DN.glsl",
        "CfL_Prediction.glsl",
        "CAS.glsl",
    ]

    # Oynatma sırasında ayar değiştirme sorunsuz çalışmalı
    player.apply_video_settings("bilinear", False, upscale_profile="off")
    assert raw.props["scale"] == "bilinear"
    assert raw.props["deband"] is False
    player.apply_video_settings("ewa_lanczossharp", True, upscale_profile="fsrcnnx8")
    assert raw.props["scale"] == "ewa_lanczossharp"
    assert raw.props["deband"] is True


@pytest.fixture(scope="module")
def tk_upscale_root():
    import assets.logo_assets as _logo_assets

    _logo_assets._ctk_image_cache.clear()
    root = ctk.CTk()
    root.geometry("960x720+-2600+-2600")
    anchor = ctk.CTkButton(root, text="Ayarlar", width=32, height=32)
    anchor.pack()
    root.update()
    try:
        yield root, anchor
    finally:
        _logo_assets._ctk_image_cache.clear()
        root.destroy()


def test_popover_manual_chat_delay_and_upscale_submenu(tk_upscale_root) -> None:
    root, anchor = tk_upscale_root
    set_language("en")
    tm = ThemeManager("zen_dark")
    auto_events: list[bool] = []
    delay_events: list[float] = []
    upscale_events: list[str] = []

    pop = _PlayerSettingsPopover(
        root,
        anchor_widget=anchor,
        palette=tm.current,
        current_quality="En iyi",
        current_speed=1.0,
        shader_enabled=True,
        current_scaler="ewa_lanczossharp",
        chat_font_size=11,
        chat_open=True,
        on_select_quality=lambda _q: None,
        on_select_speed=lambda _s: None,
        on_toggle_shader=lambda: None,
        on_select_scaler=lambda _sc: None,
        on_adjust_chat_font=lambda _d: None,
        on_toggle_chat=lambda: None,
        on_toggle_stats=lambda: None,
        chat_delay_auto=True,
        chat_delay=5.5,
        on_toggle_chat_delay_auto=auto_events.append,
        on_adjust_chat_delay=delay_events.append,
        current_upscale_label="Ultra ArtCNN DN",
        upscale_options=[
            ("Kapalı (Çok Düşük)", "off", False),
            ("Ultra ArtCNN DN (Ultra)", "artcnn32_dn_ultra", True),
        ],
        on_select_upscale=upscale_events.append,
    )
    pop._on_focus_out = lambda _e=None: None
    try:
        assert not hasattr(pop, "_smooth_var")
        pop.update()
        # Otomatik moddayken bile - ve + düğmeleri tıklanabilir olmalı
        assert pop._delay_minus_btn.cget("state") == "normal"
        assert pop._delay_plus_btn.cget("state") == "normal"
        assert pop._delay_lbl.cget("text") == "Auto"

        # + tuşuna basınca otomatik mod kapanmalı ve gecikme 6.0 s olmalı
        pop._delay_plus_btn.invoke()
        pop.update()
        assert pop._chat_delay_auto_var.get() is False
        assert auto_events == [False]
        assert delay_events == [6.0]
        assert pop._delay_lbl.cget("text") == "6.0 s"

        # 30 sn sınırını aşarak 60 sn'ye kadar çıkabilmeli
        pop._chat_delay = 34.5
        pop._step_chat_delay(0.5)
        assert delay_events[-1] == 35.0

        # Görüntü Profili alt menüsü seçimi
        pop._show_upscale_sub()
        pop.update()
        labels: list[ctk.CTkLabel] = []

        def _collect(w):
            for c in w.winfo_children():
                if isinstance(c, ctk.CTkLabel):
                    labels.append(c)
                _collect(c)

        _collect(pop._body)
        off_lbl = next(l for l in labels if str(l.cget("text")).strip() == "Kapalı (Çok Düşük)")
        off_lbl._label.event_generate("<Button-1>", x=4, y=4, when="now")
        pop.update()
        assert upscale_events == ["off"]
        assert not pop.winfo_exists()
    finally:
        set_language("en")
        if pop.winfo_exists():
            pop.destroy()


def test_settings_view_monitor_selectors_filter_upscale_cards_and_persist(tk_upscale_root) -> None:
    root, _anchor = tk_upscale_root
    tm = ThemeManager("zen_dark")
    saved_prefs: list[UserPreferences] = []
    prefs = UserPreferences(user_id=1)

    fake_app = SimpleNamespace(
        theme_manager=tm,
        current_user=User(id=1, username="u", display_name="User"),
        current_prefs=prefs,
        registry=SimpleNamespace(all=lambda: []),
        channels=[],
        save_user_preferences=lambda p, **_kw: saved_prefs.append(p),
        open_oauth_setup=lambda *_a, **_kw: None,
        get_kick_session_token=lambda: "",
    )

    view = SettingsView(root, fake_app)  # type: ignore[arg-type]
    view.pack(fill="both", expand=True)
    try:
        view._load_preferences_into_controls()
        root.update()

        # Varsayılan 1080p iken 4 kart olmalı; 1080p önerilen profilini (cas_cfl_1080) seç
        assert set(view._upscale_cards.keys()) == {"off", "cas_cfl_1080", "fsrcnnx8", "artcnn16_cfl"}
        view._select_upscale_profile("cas_cfl_1080")
        assert prefs.extra["upscale_profile"] == "cas_cfl_1080"

        # 1440p + OLED seçildiğinde 6 kart çıkmalı ve cas_cfl_1080 yeni listede
        # olmadığından otomatik olarak artcnn32_dn_ultra önerilmeli
        view.mon_res_menu.set("1440p (2K QHD)")
        view.mon_panel_menu.set("OLED / QD-OLED")
        view._on_monitor_spec_changed()
        root.update()

        assert "artcnn32_dn_ultra" in view._upscale_cards
        assert len(view._upscale_cards) == 6
        assert prefs.extra["monitor_resolution"] == "1440p"
        assert prefs.extra["monitor_panel"] == "oled"
        assert "monitor_refresh" not in prefs.extra
        assert prefs.extra["upscale_profile"] == "artcnn32_dn_ultra"
        assert prefs.shader_enabled is True
        tuning_txt = str(view.mon_tuning_lbl.cget("text"))
        assert "tscale" not in tuning_txt.lower()
        assert "1440p" in tuning_txt and "OLED" in tuning_txt
        assert not hasattr(view, "sw_smooth")
        assert not hasattr(view, "mon_refresh_menu")
        assert len(saved_prefs) >= 1

        # Kart tıklayarak başka bir profil (artcnn32_sharp) seçilebilmeli
        view._select_upscale_profile("artcnn32_sharp")
        assert prefs.extra["upscale_profile"] == "artcnn32_sharp"

        # Temalar sekmesinde OLED HUD karartma kartı kaldırılmış olmalı
        view._ensure_themes_tab()
        assert not hasattr(view, "oled_hud_card")
    finally:
        view.destroy()
        root.update()


def test_legacy_db_and_kanallar_without_smooth_motion(tmp_path) -> None:
    db_path = tmp_path / "legacy_zenlive.db"
    db = Database(str(db_path))
    try:
        auth = AuthService(db)
        user = auth.ensure_default_workspace()

        # Eski 1.0.0 veritabanında smooth_motion=1 kayıtlı satırı simüle et
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "UPDATE user_preferences SET scaler = 'ewa_lanczos', smooth_motion = 1, "
                "updated_at = '2026-01-01T00:00:00Z' WHERE user_id = ?",
                (user.id,),
            )
            conn.commit()
            cols = {r[1] for r in conn.execute("PRAGMA table_info(user_preferences)").fetchall()}
        assert "smooth_motion" in cols

        prefs = db.get_or_create_preferences(user.id)
        assert not hasattr(prefs, "smooth_motion")
        assert prefs.scaler == "ewa_lanczos"

        # Yeni tercihi kaydetme smooth_motion sütununu silmeden ve hata vermeden çalışmalı
        prefs.scaler = "bilinear"
        db.save_preferences(prefs)
        reloaded = db.get_or_create_preferences(user.id)
        assert reloaded.scaler == "bilinear"

        with sqlite3.connect(str(db_path)) as conn:
            cols_after = {r[1] for r in conn.execute("PRAGMA table_info(user_preferences)").fetchall()}
        assert "smooth_motion" in cols_after

        # Eski kanallar.json içinde "akicilik" varsa hata vermeden yok sayılmalı
        legacy_json = tmp_path / "kanallar.json"
        legacy_json.write_text(
            json.dumps({"akicilik": True, "olcekleyici": "spline36", "kanallar": []}),
            encoding="utf-8",
        )
        with mock.patch("auth.auth_service.LEGACY_KANALLAR_PATH", str(legacy_json)):
            auth.import_legacy_kanallar(user.id)
        imported = db.get_or_create_preferences(user.id)
        assert imported.scaler == "spline36"
    finally:
        db.close()
