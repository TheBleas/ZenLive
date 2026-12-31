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
    find_shader_file,
    get_upscale_options_for_monitor,
    resolve_upscale_profile,
)
from core.database import Database
from core.i18n import set_language, translate_upscale_profile_name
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


def _eval_mpv_rpn(expr: str, variables: dict[str, float]) -> bool:
    """mpv //!WHEN RPN koşul ifadesini küçük bir yığın değerlendiricisiyle hesaplar."""
    stack: list[float] = []
    for token in expr.split():
        if token in variables:
            stack.append(float(variables[token]))
        elif token == "/":
            b, a = stack.pop(), stack.pop()
            stack.append(a / b)
        elif token == "*":
            b, a = stack.pop(), stack.pop()
            stack.append(a * b)
        elif token == "+":
            b, a = stack.pop(), stack.pop()
            stack.append(a + b)
        elif token == ">":
            b, a = stack.pop(), stack.pop()
            stack.append(1.0 if a > b else 0.0)
        elif token == "<":
            b, a = stack.pop(), stack.pop()
            stack.append(1.0 if a < b else 0.0)
        else:
            stack.append(float(token))
    assert len(stack) == 1, f"RPN ifadesi tek değer bırakmalı: {expr!r}"
    return stack[0] != 0.0


def test_ai_shader_when_guards_and_rpn_expression() -> None:
    expected_when = (
        "//!WHEN OUTPUT.w LUMA.w / 1.3 > OUTPUT.h LUMA.h / 1.3 > * "
        "OUTPUT.w LUMA.w / 0.9 > LUMA.h 1200 < * +"
    )
    anchor = find_shader_file("FSRCNNX_x2_8-0-4-1.glsl") or find_shader_file("ArtCNN_C4F32_DN.glsl")
    assert anchor and os.path.isfile(anchor), "Referans AI shader dosyası bulunamadı"

    shaders_dir = os.path.dirname(anchor)
    shader_names = sorted(
        name
        for name in os.listdir(shaders_dir)
        if name.endswith(".glsl") and (name.startswith("FSRCNNX") or name.startswith("ArtCNN"))
    )
    assert shader_names, "FSRCNNX veya ArtCNN shader dosyası bulunamadı"

    found_exprs: set[str] = set()
    total_when_lines = 0
    for name in shader_names:
        path = find_shader_file(name)
        assert path and os.path.isfile(path), f"Shader bulunamadı: {name}"
        with open(path, encoding="utf-8", errors="replace") as fh:
            when_lines = [
                raw_line.rstrip("\r\n")
                for raw_line in fh
                if raw_line.startswith("//!WHEN")
            ]
        assert when_lines, f"Shader içinde //!WHEN satırı bulunamadı: {name}"
        total_when_lines += len(when_lines)
        for line in when_lines:
            assert line == expected_when, f"Beklenmeyen //!WHEN satırı ({name}): {line}"
            found_exprs.add(line.removeprefix("//!WHEN").strip())

    assert total_when_lines > 0
    assert len(found_exprs) == 1
    expr = next(iter(found_exprs))

    cases: tuple[tuple[int, int, int, int, bool], ...] = (
        (1920, 1080, 1900, 1069, True),
        (1920, 1080, 2560, 1440, True),
        (1920, 1080, 1400, 788, False),
        (2560, 1440, 2560, 1440, False),
        (2560, 1440, 3840, 2160, True),
    )
    for luma_w, luma_h, out_w, out_h, expected in cases:
        result = _eval_mpv_rpn(
            expr,
            {
                "LUMA.w": float(luma_w),
                "LUMA.h": float(luma_h),
                "OUTPUT.w": float(out_w),
                "OUTPUT.h": float(out_h),
            },
        )
        assert result is expected, (
            f"WHEN ifadesi beklenmeyen sonuç verdi: "
            f"LUMA {luma_w}x{luma_h} -> OUTPUT {out_w}x{out_h} (beklenen={expected}, gelen={result})"
        )


def test_monitor_upscale_options_filter_and_adapt_correctly() -> None:
    # 1080p: 4 seçenek (gereksiz 2x upscale yok), sharp önerilen
    opts_1080 = get_upscale_options_for_monitor("1080p", "ips_va")
    assert [o.id for o in opts_1080] == ["off", "enhance", "sharp", "sharp_plus"]
    assert all(not hasattr(o, "short_label") for o in opts_1080)
    for opt in opts_1080:
        for shader_name in opt.shaders:
            assert "FSRCNNX" not in shader_name and "ArtCNN" not in shader_name

    enh_1080 = next(o for o in opts_1080 if o.id == "enhance")
    assert enh_1080.shaders == ("CfL_Prediction.glsl",)
    assert enh_1080.deband is True
    assert enh_1080.cas_sharpness is None
    assert enh_1080.recommended is False

    sharp_1080 = next(o for o in opts_1080 if o.id == "sharp")
    assert sharp_1080.recommended is True
    assert sharp_1080.badge_text == "Önerilen"
    assert sharp_1080.shaders == ("CfL_Prediction.glsl", "CAS.glsl")
    assert sharp_1080.cas_sharpness == pytest.approx(0.55)
    assert sharp_1080.dither == "fruit"

    sharp_plus_1080 = next(o for o in opts_1080 if o.id == "sharp_plus")
    assert sharp_plus_1080.recommended is False
    assert sharp_plus_1080.shaders == ("CfL_Prediction.glsl", "CAS.glsl")
    assert sharp_plus_1080.cas_sharpness == pytest.approx(1.0)
    assert sharp_plus_1080.dither == "fruit"
    assert all(o.gpu_requirement for o in opts_1080)

    opts_1080_oled = get_upscale_options_for_monitor("1080p", "oled")
    sharp_1080_oled = next(o for o in opts_1080_oled if o.id == "sharp")
    assert sharp_1080_oled.cas_sharpness == pytest.approx(0.40)
    assert sharp_1080_oled.deband_iterations == 3
    assert sharp_1080_oled.deband_grain == 16
    assert sharp_1080_oled.dither == "error-diffusion"
    sharp_plus_1080_oled = next(o for o in opts_1080_oled if o.id == "sharp_plus")
    assert sharp_plus_1080_oled.cas_sharpness == pytest.approx(0.80)
    assert sharp_plus_1080_oled.dither == "error-diffusion"

    # 1440p OLED: 6 seçenek, ai önerilen; ai_ultra güçlü çift CAS (0.85) ve 3x deband kullanır
    opts_2k_oled = get_upscale_options_for_monitor("1440p", "oled")
    assert [o.id for o in opts_2k_oled] == ["off", "enhance", "sharp", "ai", "ai_sharp", "ai_ultra"]
    ai_oled = next(o for o in opts_2k_oled if o.id == "ai")
    assert ai_oled.recommended is True
    assert ai_oled.badge_text == "Önerilen"
    assert ai_oled.shaders == ("FSRCNNX_x2_8-0-4-1.glsl", "CfL_Prediction.glsl")
    assert ai_oled.cas_sharpness is None
    assert ai_oled.deband_iterations == 3
    assert ai_oled.deband_grain == 16
    assert ai_oled.dither == "error-diffusion"

    ai_sharp_oled = next(o for o in opts_2k_oled if o.id == "ai_sharp")
    assert ai_sharp_oled.recommended is False
    assert ai_sharp_oled.shaders == ("FSRCNNX_x2_16-0-4-1.glsl", "CfL_Prediction.glsl", "CAS.glsl", "CAS.glsl")
    assert ai_sharp_oled.cas_sharpness == pytest.approx(0.30)

    ultra_oled = next(o for o in opts_2k_oled if o.id == "ai_ultra")
    assert ultra_oled.recommended is False
    assert ultra_oled.shaders == ("ArtCNN_C4F32_DN.glsl", "CfL_Prediction.glsl", "CAS.glsl", "CAS.glsl")
    assert ultra_oled.cas_sharpness == pytest.approx(0.85)
    assert ultra_oled.deband_iterations == 3
    assert ultra_oled.deband_grain == 16
    assert ultra_oled.dither == "error-diffusion"

    # 1440p IPS: ai önerilen; ai_sharp daha belirgin çift CAS (0.45) ve 2x deband kullanır
    opts_2k_ips = get_upscale_options_for_monitor("1440p", "ips_va")
    assert [o.id for o in opts_2k_ips] == ["off", "enhance", "sharp", "ai", "ai_sharp", "ai_ultra"]
    ai_ips = next(o for o in opts_2k_ips if o.id == "ai")
    assert ai_ips.recommended is True
    assert ai_ips.deband_iterations == 2
    assert ai_ips.deband_grain == 22
    assert ai_ips.dither == "fruit"

    ai_sharp_ips = next(o for o in opts_2k_ips if o.id == "ai_sharp")
    assert ai_sharp_ips.recommended is False
    assert ai_sharp_ips.cas_sharpness == pytest.approx(0.45)
    assert ai_sharp_ips.deband_iterations == 2

    ultra_ips = next(o for o in opts_2k_ips if o.id == "ai_ultra")
    assert ultra_ips.recommended is False
    assert ultra_ips.cas_sharpness == pytest.approx(0.95)
    assert ultra_ips.deband_iterations == 3
    assert ultra_ips.dither == "error-diffusion"

    # 2160p (4K): 6 seçenek, ai önerilir ve ai_ultra gereksinimleri 4K seviyesine çıkar
    opts_4k = get_upscale_options_for_monitor("2160p", "oled")
    assert [o.id for o in opts_4k] == ["off", "enhance", "sharp", "ai", "ai_sharp", "ai_ultra"]
    ai_4k = next(o for o in opts_4k if o.id == "ai")
    assert ai_4k.recommended is True
    ultra_4k = next(o for o in opts_4k if o.id == "ai_ultra")
    assert ultra_4k.recommended is False
    assert "16 GB" in ultra_4k.gpu_requirement

    assert resolve_upscale_profile("ai_ultra", shader_enabled=False).id == "off"


def test_upscale_profile_names_and_translations_match_resolution() -> None:
    languages: tuple[str, ...] = ("en", "tr", "es", "de", "fr", "pt", "ru", "ja", "ko", "zh")
    res_labels: tuple[tuple[str, str], ...] = (
        ("1080p", "1080p"),
        ("1440p", "1440p"),
        ("2160p", "4K"),
    )
    for resolution, expected_label in res_labels:
        for panel in ("ips_va", "oled"):
            options = get_upscale_options_for_monitor(resolution, panel)
            assert options, f"Profil listesi boş: {resolution}/{panel}"
            assert options[0].id == "off"
            assert options[0].shaders == ()
            for opt in options:
                assert opt.name.startswith(expected_label), (
                    f"Profil adı çözünürlük etiketiyle başlamıyor: {opt.name!r} ({resolution})"
                )
                assert "720p" not in opt.name.lower() and "936p" not in opt.name.lower(), (
                    f"Profil adında yasak çözünürlük etiketi var: {opt.name!r}"
                )
                for lang in languages:
                    translated = translate_upscale_profile_name(opt.id, opt.name, lang=lang)
                    assert translated.startswith(expected_label), (
                        f"Çeviri çözünürlük etiketiyle başlamıyor ({lang}): {translated!r}"
                    )
                    lowered = translated.lower()
                    assert "720p" not in lowered and "936p" not in lowered, (
                        f"Çeviride yasak çözünürlük etiketi var ({lang}): {translated!r}"
                    )


def test_legacy_and_empty_upscale_profile_ids_resolve_correctly() -> None:
    expected_1440p: dict[str, str] = {
        "fsrcnnx8": "ai",
        "fsrcnnx16_cfl": "ai_sharp",
        "artcnn16_cfl": "ai_sharp",
        "artcnn32_sharp": "ai_sharp",
        "artcnn32_dn_ultra": "ai_ultra",
        "cas_cfl_1080": "sharp",
        "cas_sharp_1080": "sharp",
    }
    for legacy_id, expected_id in expected_1440p.items():
        resolved = resolve_upscale_profile(legacy_id, shader_enabled=True, resolution="1440p")
        assert resolved.id == expected_id, f"1440p eşleme hatası: {legacy_id} -> {resolved.id}"

    expected_1080p: dict[str, str] = {
        "fsrcnnx8": "sharp",
        "artcnn16_cfl": "sharp_plus",
        "artcnn32_dn_ultra": "sharp_plus",
        "enhance_1080": "enhance",
    }
    for legacy_id, expected_id in expected_1080p.items():
        resolved = resolve_upscale_profile(legacy_id, shader_enabled=True, resolution="1080p")
        assert resolved.id == expected_id, f"1080p eşleme hatası: {legacy_id} -> {resolved.id}"

    # Boş veya None profil kimliği her iki çözünürlükte de "off" profiline çözümlenmeli
    for resolution in ("1080p", "1440p"):
        assert resolve_upscale_profile("", shader_enabled=True, resolution=resolution).id == "off"
        assert resolve_upscale_profile(None, shader_enabled=True, resolution=resolution).id == "off"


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
        upscale_profile="ai_ultra",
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
        "CAS.glsl",
    ]
    opts_str = str(raw.props.get("glsl-shader-opts") or "")
    assert "Sharpness=0.85" in opts_str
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
        "CAS.glsl",
    ]

    # Oynatma sırasında ayar değiştirme sorunsuz çalışmalı
    player.apply_video_settings("bilinear", False, upscale_profile="off")
    assert raw.props["scale"] == "bilinear"
    assert raw.props["deband"] is False

    raw.commands.clear()
    player.apply_video_settings(
        "ewa_lanczossharp",
        True,
        upscale_profile="enhance",
        monitor_resolution="1080p",
        monitor_panel="ips_va",
    )
    enh_shaders = [
        os.path.basename(cmd[3])
        for cmd in raw.commands
        if len(cmd) >= 4 and cmd[:3] == ("change-list", "glsl-shaders", "append")
    ]
    assert enh_shaders == ["CfL_Prediction.glsl"]
    assert raw.props["deband"] is True
    assert "Sharpness=" not in str(raw.props.get("glsl-shader-opts") or "")

    raw.commands.clear()
    player.apply_video_settings(
        "ewa_lanczossharp",
        True,
        upscale_profile="sharp_plus",
        monitor_resolution="1080p",
        monitor_panel="ips_va",
    )
    sharp_shaders = [
        os.path.basename(cmd[3])
        for cmd in raw.commands
        if len(cmd) >= 4 and cmd[:3] == ("change-list", "glsl-shaders", "append")
    ]
    assert sharp_shaders == ["CfL_Prediction.glsl", "CAS.glsl"]
    assert "Sharpness=1.00" in str(raw.props.get("glsl-shader-opts") or "")
    assert raw.props["dither"] == "fruit"

    raw.commands.clear()
    player.apply_video_settings(
        "ewa_lanczossharp",
        True,
        upscale_profile="sharp_plus",
        monitor_resolution="1080p",
        monitor_panel="oled",
    )
    sharp_oled_shaders = [
        os.path.basename(cmd[3])
        for cmd in raw.commands
        if len(cmd) >= 4 and cmd[:3] == ("change-list", "glsl-shaders", "append")
    ]
    assert sharp_oled_shaders == ["CfL_Prediction.glsl", "CAS.glsl"]
    assert "Sharpness=0.80" in str(raw.props.get("glsl-shader-opts") or "")
    assert raw.props["dither"] == "error-diffusion"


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
        current_upscale_label="1440p AI Ultra",
        upscale_options=[
            ("1440p Varsayılan (Çok Düşük)", "off", False),
            ("1440p AI Ultra (Ultra)", "ai_ultra", True),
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
        off_lbl = next(l for l in labels if str(l.cget("text")).strip() == "1440p Varsayılan (Çok Düşük)")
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
        view.ensure_general_sections()
        root.update()

        # Varsayılan 1080p iken 4 kart olmalı; 1080p önerilen profilini (sharp) seç
        assert list(view._upscale_cards.keys()) == ["off", "enhance", "sharp", "sharp_plus"]
        view._select_upscale_profile("sharp")
        assert prefs.extra["upscale_profile"] == "sharp"

        # 1440p + OLED seçildiğinde 6 kart çıkmalı; "sharp" yeni listede de bulunduğu
        # için seçim korunmalı (önerilen profile atlamamalı)
        view.mon_res_menu.set("1440p (2K QHD)")
        view.mon_panel_menu.set("OLED / QD-OLED")
        view._on_monitor_spec_changed()
        root.update()

        assert list(view._upscale_cards.keys()) == ["off", "enhance", "sharp", "ai", "ai_sharp", "ai_ultra"]
        assert len(view._upscale_cards) == 6
        assert prefs.extra["monitor_resolution"] == "1440p"
        assert prefs.extra["monitor_panel"] == "oled"
        assert "monitor_refresh" not in prefs.extra
        assert prefs.extra["upscale_profile"] == "sharp"
        assert prefs.shader_enabled is True
        tuning_txt = str(view.mon_tuning_lbl.cget("text"))
        assert "tscale" not in tuning_txt.lower()
        assert "1440p" in tuning_txt and "OLED" in tuning_txt
        assert not hasattr(view, "sw_smooth")
        assert not hasattr(view, "mon_refresh_menu")
        assert len(saved_prefs) >= 1

        # Kart tıklayarak başka bir profil (ai_sharp) seçilebilmeli
        view._select_upscale_profile("ai_sharp")
        assert prefs.extra["upscale_profile"] == "ai_sharp"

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
