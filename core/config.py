"""ZenLive taşınabilir yol çözümü, çalışma ortamı ve .env yapılandırması."""

from __future__ import annotations

import ctypes.util
import logging
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.build_flags import PUBLIC_RELEASE as _BUILD_PUBLIC_RELEASE

APP_NAME: str = "ZenLive"
APP_VERSION: str = "1.0.1"
NO_WINDOW: int = 0x08000000 if sys.platform == "win32" else 0


def is_public_release() -> bool:
    """Paylaşım (public) derlemesi veya ZENLIVE_PUBLIC_RELEASE=1 ortamında True döner."""
    return bool(_BUILD_PUBLIC_RELEASE) or os.environ.get("ZENLIVE_PUBLIC_RELEASE") == "1"

SHADER_FILENAME: str = "FSRCNNX_x2_8-0-4-1.glsl"
LIBMPV_CANDIDATES: tuple[str, ...] = (
    "libmpv-2.dll",
    "mpv-2.dll",
    "libmpv.dll",
    "mpv-1.dll",
)

MONITOR_RESOLUTIONS: tuple[tuple[str, str], ...] = (
    ("1080p", "1080p (Full HD)"),
    ("1440p", "1440p (2K QHD)"),
    ("2160p", "4K (UHD)"),
)
MONITOR_PANELS: tuple[tuple[str, str], ...] = (
    ("ips_va", "IPS / VA / TN"),
    ("oled", "OLED / QD-OLED"),
)


@dataclass(frozen=True, slots=True)
class UpscaleProfileOption:
    """Monitör özelliklerine göre filtrelenen yapay zeka upscale ve görüntü iyileştirme profili."""

    id: str
    name: str
    short_label: str
    description: str
    shaders: tuple[str, ...]
    gpu_tier: str
    gpu_requirement: str
    recommended: bool = False
    badge_text: str = ""
    deband: bool = False
    deband_iterations: int = 2
    deband_threshold: int = 48
    deband_range: int = 16
    deband_grain: int = 20
    dither: str = "fruit"
    sigmoid: bool = True
    cas_sharpness: float | None = None

SCALERS: list[str] = ["ewa_lanczossharp", "ewa_lanczos", "spline36", "bilinear"]
QUALITY_PRESETS: dict[str, str] = {
    "En iyi": "best",
    "1080p60": "1080p60,1080p,best",
    "720p60": "720p60,720p,best",
    "480p": "480p,best",
}
BOOST_STEPS: tuple[int, ...] = (100, 150, 200)
PLAYBACK_SPEEDS: tuple[float, ...] = (1.0, 1.25, 1.5, 1.75, 2.0)
USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

ENV_DEFAULTS: dict[str, str] = {
    "TWITCH_CLIENT_ID": "",
    "TWITCH_CLIENT_SECRET": "",
    "TWITCH_REDIRECT_PORT": "17563",
    "KICK_CLIENT_ID": "",
    "KICK_CLIENT_SECRET": "",
    "KICK_REDIRECT_PORT": "17564",
    "PORTABLE_BIN_DIR": "",
}
ALLOWED_ENV_KEYS: frozenset[str] = frozenset(ENV_DEFAULTS.keys())

FROZEN: bool = bool(getattr(sys, "frozen", False))
if FROZEN:
    APP_DIR: str = os.path.dirname(os.path.abspath(sys.executable))
    _MEIPASS_DIR: str = os.path.abspath(getattr(sys, "_MEIPASS", APP_DIR))
    SEARCH_DIRS: list[str] = (
        [APP_DIR] if _MEIPASS_DIR == APP_DIR else [_MEIPASS_DIR, APP_DIR]
    )
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _MEIPASS_DIR = APP_DIR
    SEARCH_DIRS = [APP_DIR]

def _resolve_data_dir(frozen: bool, app_dir: str) -> str:
    """Kurulu/paketli sürümde yazılabilir kullanıcı veri dizinini (%LOCALAPPDATA%\\ZenLive) döner."""
    if not frozen:
        return app_dir
    base = (os.environ.get("LOCALAPPDATA") or "").strip() or os.path.expanduser("~")
    candidate = os.path.join(base, APP_NAME)
    try:
        os.makedirs(candidate, exist_ok=True)
        return candidate
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), APP_NAME)
        try:
            os.makedirs(fallback, exist_ok=True)
        except OSError:
            pass
        return fallback


DATA_DIR: str = _resolve_data_dir(FROZEN, APP_DIR)
DB_PATH: str = os.path.join(DATA_DIR, "zenlive.db")
ENV_PATH: str = os.path.join(DATA_DIR, ".env")
LEGACY_KANALLAR_PATH: str = os.path.join(DATA_DIR, "kanallar.json")
AVATARS_DIR: str = os.path.join(DATA_DIR, "avatars")
MPV_LOG_PATH: str = os.path.join(DATA_DIR, "mpv_log.txt")
CRASH_LOG_PATH: str = os.path.join(DATA_DIR, "zenlive_crash.log")

_bundled_assets = os.path.join(_MEIPASS_DIR, "assets")
_local_assets = os.path.join(APP_DIR, "assets")
ASSETS_DIR: str = (
    _bundled_assets
    if (FROZEN and os.path.isdir(_bundled_assets))
    else _local_assets
)

DLL_PATH: str | None = None
_DLL_DIR_HANDLES: list[object] = []
_ORIGINAL_FIND_LIBRARY = getattr(
    ctypes.util.find_library, "_zenlive_original", ctypes.util.find_library
)
_FIND_LIBRARY_HOOKED: bool = False

_ENV_LOCK = threading.RLock()
_ENV_LOADED: bool = False
_log = logging.getLogger(__name__)
WINGET_STREAMLINK_CMD: str = "winget install Streamlink.Streamlink"


def get_portable_bin_dir() -> str:
    """Kullanıcının seçtiği taşınabilir bağımlılık (libmpv/streamlink) klasörünü döner."""
    raw = get_env("PORTABLE_BIN_DIR", "").strip()
    return os.path.abspath(raw) if raw else ""


def set_portable_bin_dir(path: str, env_path: str | None = None) -> str:
    """Taşınabilir bağımlılık klasörünü .env'ye kaydeder ve yol çözümünü günceller."""
    clean = os.path.abspath(path.strip()) if (path or "").strip() else ""
    save_env_values({"PORTABLE_BIN_DIR": clean}, path=env_path)
    return clean


def _get_runtime_search_dirs(extra_dirs: Sequence[str] | None = None) -> list[str]:
    dirs: list[str] = []
    ordered_roots = (
        [*(_MEIPASS_DIR,), get_portable_bin_dir(), *SEARCH_DIRS]
        if FROZEN
        else [get_portable_bin_dir(), *SEARCH_DIRS]
    )
    for cand in [*(extra_dirs or ()), *ordered_roots]:
        clean = os.path.abspath(cand) if (cand or "").strip() else ""
        if clean and clean not in dirs:
            dirs.append(clean)
    return dirs


def find_shader_file(filename: str) -> str:
    """Verilen GLSL shader dosyasını arama dizinlerinde bulur; bulunamazsa '' döner."""
    clean = (filename or "").strip()
    if not clean:
        return ""
    for root in SEARCH_DIRS:
        candidates = (
            os.path.join(root, clean),
            os.path.join(root, "shaders", clean),
            os.path.join(os.path.dirname(root), "shaders", clean),
        )
        for path in candidates:
            if os.path.isfile(path):
                return path.replace("\\", "/")
    return ""


def _normalize_monitor_specs(
    resolution: str = "1080p",
    panel: str = "ips_va",
) -> tuple[str, str]:
    res = (resolution or "1080p").strip().lower()
    if res not in ("1080p", "1440p", "2160p"):
        res = "1080p"
    pan = (panel or "ips_va").strip().lower()
    if pan not in ("ips_va", "oled"):
        pan = "ips_va"
    return res, pan


def describe_monitor_tuning(
    resolution: str = "1080p",
    panel: str = "ips_va",
) -> str:
    """Seçilen monitör özelliklerine göre uygulanan otomatik ince ayar özetini döner."""
    from core.i18n import t

    res, pan = _normalize_monitor_specs(resolution, panel)
    res_lbl = dict(MONITOR_RESOLUTIONS).get(res, res)
    key = "settings.monitor.tuning_oled" if pan == "oled" else "settings.monitor.tuning_ips"
    return t(key, res=res_lbl)


def get_upscale_options_for_monitor(
    resolution: str = "1080p",
    panel: str = "ips_va",
) -> list[UpscaleProfileOption]:
    """Seçilen monitör özelliklerine uygun yapay zeka upscale ve görüntü profillerini döner."""
    res, pan = _normalize_monitor_specs(resolution, panel)
    is_oled = pan == "oled"
    grain = 16 if is_oled else 22
    deband_iters = 3 if is_oled else 2
    cas_gentle = 0.22 if is_oled else 0.34
    cas_mid = 0.26 if is_oled else 0.40
    dither_pref = "error-diffusion" if is_oled else "fruit"

    off_opt = UpscaleProfileOption(
        id="off",
        name="Kapalı (Doğal Görüntü)",
        short_label="Kapalı",
        description="Ek AI shader veya renk/keskinlik filtresi uygulanmaz; yalnızca seçili GPU ölçekleyici kullanılır.",
        shaders=(),
        gpu_tier="Çok Düşük",
        gpu_requirement="Tüm GPU'lar / Dahili Grafik (iGPU)",
        recommended=False,
        badge_text="",
        deband=False,
        dither="fruit",
        sigmoid=False,
    )

    if res == "1080p":
        return [
            off_opt,
            UpscaleProfileOption(
                id="cas_cfl_1080",
                name="Netlik & Renk (CfL + CAS + Deband)",
                short_label="CfL + CAS",
                description="1080p yayında 4:2:0 renkleri CfL ile keskinleştirir, şeritlenmeyi giderir ve ince dokuları netleştirir.",
                shaders=("CfL_Prediction.glsl", "CAS.glsl"),
                gpu_tier="Düşük",
                gpu_requirement="GTX 1650 / RX 580 / RX 6500 XT+ (4 GB VRAM)",
                recommended=True,
                badge_text="OLED İçin Önerilen" if is_oled else "1080p İçin Önerilen",
                deband=True,
                deband_iterations=deband_iters,
                deband_grain=grain,
                dither=dither_pref,
                cas_sharpness=cas_mid,
            ),
            UpscaleProfileOption(
                id="fsrcnnx8",
                name="Dengeli AI (FSRCNNX 8 + Deband)",
                short_label="FSRCNNX 8",
                description="720p/936p yayınları 1080p ekrana hafif yapay zeka ağıyla büyütür ve renk şeritlerini azaltır.",
                shaders=("FSRCNNX_x2_8-0-4-1.glsl",),
                gpu_tier="Orta",
                gpu_requirement="GTX 1660 / RTX 2060 / RX 5600 XT+ (6 GB VRAM)",
                deband=True,
                deband_iterations=deband_iters,
                deband_grain=grain,
                dither=dither_pref,
            ),
            UpscaleProfileOption(
                id="artcnn16_cfl",
                name="ArtCNN 16 + CfL (720p/936p Yayınlar İçin)",
                short_label="ArtCNN 16 + CfL",
                description="Düşük çözünürlüklü yayınlarda kenar ve yazıları yüksek kaliteli CNN + CfL zinciriyle yeniden oluşturur.",
                shaders=("ArtCNN_C4F16.glsl", "CfL_Prediction.glsl"),
                gpu_tier="Yüksek",
                gpu_requirement="RTX 3060 / RX 6650 XT / RX 7600+ (8 GB VRAM)",
                deband=True,
                deband_iterations=deband_iters,
                deband_grain=grain,
                dither="error-diffusion",
            ),
        ]

    is_4k = res == "2160p"
    req_fsrcnnx8 = (
        "GTX 1660 Super / RTX 2060 / RX 6600+ (6 GB VRAM)"
        if is_4k
        else "GTX 1660 / RTX 2060 / RX 5600 XT+ (6 GB VRAM)"
    )
    req_fsrcnnx16 = (
        "RTX 3060 Ti / RTX 4060 Ti / RX 6800+ (8–12 GB VRAM)"
        if is_4k
        else "RTX 3060 / RTX 4060 / RX 6700 XT+ (8 GB VRAM)"
    )
    req_artcnn16 = (
        "RTX 3070 / RTX 4070 / RX 7700 XT+ (12 GB VRAM)"
        if is_4k
        else "RTX 3060 Ti / RTX 4060 Ti / RX 7700 XT+ (8 GB VRAM)"
    )
    req_artcnn32 = (
        "RTX 4070 Ti / RX 7900 XT / RX 9070+ (12–16 GB VRAM)"
        if is_4k
        else "RTX 3080 / RTX 4070 / RX 7800 XT / RX 9070+ (12 GB VRAM)"
    )
    req_artcnn32_dn = (
        "RTX 4080 / RTX 5070 Ti / RX 7900 XTX / RX 9070 XT+ (16 GB VRAM)"
        if is_4k
        else "RTX 4070 Ti / RX 7900 XT / RX 9070 XT+ (12–16 GB VRAM)"
    )

    sharp_badge = "" if (is_oled or is_4k) else "2K İçin Önerilen"
    ultra_badge = ("4K OLED İçin Önerilen" if is_oled else "4K İçin Önerilen") if is_4k else ("2K OLED İçin Önerilen" if is_oled else "")

    return [
        off_opt,
        UpscaleProfileOption(
            id="fsrcnnx8",
            name="Dengeli AI (FSRCNNX 8 + Deband)",
            short_label="FSRCNNX 8",
            description="Hızlı ve düşük yükte AI büyütme + karanlık sahne şeritlenmesini azaltan temel deband filtresi.",
            shaders=("FSRCNNX_x2_8-0-4-1.glsl",),
            gpu_tier="Düşük",
            gpu_requirement=req_fsrcnnx8,
            deband=True,
            deband_iterations=deband_iters,
            deband_grain=grain,
            dither=dither_pref,
        ),
        UpscaleProfileOption(
            id="fsrcnnx16_cfl",
            name="Yüksek AI (FSRCNNX 16 + CfL + Deband)",
            short_label="FSRCNNX 16 + CfL",
            description="16 kanallı FSRCNNX büyütme ve CfL renk tahmini ile daha net dokular ve renkli oyun yazıları.",
            shaders=("FSRCNNX_x2_16-0-4-1.glsl", "CfL_Prediction.glsl"),
            gpu_tier="Orta",
            gpu_requirement=req_fsrcnnx16,
            deband=True,
            deband_iterations=deband_iters,
            deband_grain=grain,
            dither=dither_pref,
        ),
        UpscaleProfileOption(
            id="artcnn16_cfl",
            name="ArtCNN Dengeli (ArtCNN C4F16 + CfL + Deband)",
            short_label="ArtCNN 16 + CfL",
            description="Modern ArtCNN mimarisiyle FSRCNNX'e kıyasla daha temiz kenarlar, CfL renk ve error-diffusion.",
            shaders=("ArtCNN_C4F16.glsl", "CfL_Prediction.glsl"),
            gpu_tier="Orta-Yüksek",
            gpu_requirement=req_artcnn16,
            deband=True,
            deband_iterations=deband_iters,
            deband_grain=grain,
            dither="error-diffusion",
        ),
        UpscaleProfileOption(
            id="artcnn32_sharp",
            name="ArtCNN Keskin (ArtCNN C4F32 + CfL + CAS + Deband)",
            short_label="ArtCNN 32 + CAS",
            description="32 filtreli ArtCNN + CfL + AMD CAS keskinleştirme ile en yüksek kenar ve doku keskinliği.",
            shaders=("ArtCNN_C4F32.glsl", "CfL_Prediction.glsl", "CAS.glsl"),
            gpu_tier="Yüksek",
            gpu_requirement=req_artcnn32,
            recommended=(not is_oled and not is_4k),
            badge_text=sharp_badge,
            deband=True,
            deband_iterations=deband_iters,
            deband_grain=grain,
            dither="error-diffusion",
            cas_sharpness=cas_mid,
        ),
        UpscaleProfileOption(
            id="artcnn32_dn_ultra",
            name="Ultra Yayın Temizleme (ArtCNN C4F32 DN + CfL + CAS + Deband)",
            short_label="Ultra ArtCNN DN",
            description="Sıkıştırma bloklanmasını temizleyen ArtCNN DN + CfL + 3x near-black deband + hafif CAS zinciri.",
            shaders=("ArtCNN_C4F32_DN.glsl", "CfL_Prediction.glsl", "CAS.glsl"),
            gpu_tier="Ultra",
            gpu_requirement=req_artcnn32_dn,
            recommended=(is_oled or is_4k),
            badge_text=ultra_badge,
            deband=True,
            deband_iterations=3,
            deband_grain=grain,
            dither="error-diffusion",
            cas_sharpness=cas_gentle,
        ),
    ]


def resolve_upscale_profile(
    profile_id: str | None,
    *,
    shader_enabled: bool = True,
    resolution: str = "1080p",
    panel: str = "ips_va",
) -> UpscaleProfileOption:
    """Kullanıcının kayıtlı profil kimliğini monitörüne uygun geçerli UpscaleProfileOption'a çözümler."""
    options = get_upscale_options_for_monitor(resolution, panel)
    if not shader_enabled:
        return options[0]
    wanted = (profile_id or "").strip().lower()
    if wanted:
        for opt in options:
            if opt.id == wanted:
                return opt
    for opt in options:
        if opt.id == "fsrcnnx8":
            return opt
    for opt in options:
        if opt.recommended:
            return opt
    return options[0]


def find_shader() -> str:
    """FSRCNNX shader dosyasını arama dizinlerinde bulur, bulunamazsa '' döner."""
    return find_shader_file(SHADER_FILENAME)


SHADER_PATH: str = find_shader()


def get_shader_cache_dir() -> str:
    """Derlenmiş Vulkan/libplacebo GLSL shader önbellek dizinini döner."""
    primary = os.path.join(DATA_DIR, "shader_cache")
    try:
        os.makedirs(primary, exist_ok=True)
        return primary
    except OSError as exc:
        _log.debug("Birincil shader önbellek dizini oluşturulamadı (%s): %s", primary, exc)
    fallback = os.path.join(tempfile.gettempdir(), APP_NAME, "shader_cache")
    try:
        os.makedirs(fallback, exist_ok=True)
    except OSError as exc:
        _log.debug("Yedek shader önbellek dizini oluşturulamadı (%s): %s", fallback, exc)
    return fallback


def setup_libmpv(extra_dirs: Sequence[str] | None = None) -> str | None:
    """libmpv DLL yolunu bulur, PATH/DLL dizinlerine ekler ve ctypes.util.find_library'i kancalar.

    `import mpv` çağrısından önce çalıştırılmalıdır.
    """
    global DLL_PATH, _FIND_LIBRARY_HOOKED

    search_dirs = _get_runtime_search_dirs(extra_dirs)
    found: str | None = None
    for root in search_dirs:
        for name in LIBMPV_CANDIDATES:
            candidate = os.path.join(root, name)
            if os.path.isfile(candidate):
                found = candidate
                break
        if found:
            break

    DLL_PATH = found

    existing_parts = os.environ.get("PATH", "").split(os.pathsep) if os.environ.get("PATH") else []
    prepend_dirs: list[str] = []
    for directory in search_dirs:
        if directory not in existing_parts and directory not in prepend_dirs:
            prepend_dirs.append(directory)
        if hasattr(os, "add_dll_directory") and os.path.isdir(directory):
            try:
                _DLL_DIR_HANDLES.append(os.add_dll_directory(directory))
            except OSError as exc:
                _log.debug("DLL arama dizini eklenemedi (%s): %s", directory, exc)
    if prepend_dirs:
        os.environ["PATH"] = os.pathsep.join(prepend_dirs + existing_parts)

    if not _FIND_LIBRARY_HOOKED:
        def _hooked_find_library(name: str) -> str | None:
            if DLL_PATH and "mpv" in str(name).lower():
                return DLL_PATH
            return _ORIGINAL_FIND_LIBRARY(name)

        _hooked_find_library._zenlive_original = _ORIGINAL_FIND_LIBRARY  # type: ignore[attr-defined]
        ctypes.util.find_library = _hooked_find_library  # type: ignore[assignment]
        _FIND_LIBRARY_HOOKED = True

    return DLL_PATH


def _get_system_streamlink_candidates() -> list[str]:
    """Windows'ta standart Streamlink kurulum yollarını döner."""
    candidates: list[str] = []
    if sys.platform != "win32":
        return candidates
    for env_key, suffix in (
        ("ProgramFiles", os.path.join("Streamlink", "bin", "streamlink.exe")),
        ("ProgramFiles(x86)", os.path.join("Streamlink", "bin", "streamlink.exe")),
        ("LOCALAPPDATA", os.path.join("Programs", "Streamlink", "bin", "streamlink.exe")),
    ):
        base = (os.environ.get(env_key) or "").strip()
        if base:
            full = os.path.join(base, suffix)
            if full not in candidates:
                candidates.append(full)
    return candidates


def find_streamlink(extra_dirs: Sequence[str] | None = None) -> str:
    """Taşınabilir veya standart sistem yolundaki streamlink yürütülebilir dosyasını bulur."""
    rel_paths = (
        "streamlink.exe",
        os.path.join("streamlink", "streamlink.exe"),
        os.path.join("streamlink", "bin", "streamlink.exe"),
    )
    for root in _get_runtime_search_dirs(extra_dirs):
        for rel in rel_paths:
            candidate = os.path.join(root, rel)
            if os.path.isfile(candidate):
                return candidate
    which_sl = shutil.which("streamlink")
    if which_sl:
        return which_sl
    for cand in _get_system_streamlink_candidates():
        if os.path.isfile(cand):
            return cand
    return "streamlink"


def diagnose_runtime_dependencies(
    search_dirs: Sequence[str] | None = None,
    *,
    check_system_path: bool = True,
) -> dict[str, Any]:
    """Açılışta streamlink ve libmpv-2.dll bağımlılıklarının erişilebilirliğini denetler."""
    dirs = (
        [os.path.abspath(d) for d in search_dirs if (d or "").strip()]
        if search_dirs is not None
        else _get_runtime_search_dirs()
    )

    sl_rel_paths = (
        "streamlink.exe",
        os.path.join("streamlink", "streamlink.exe"),
        os.path.join("streamlink", "bin", "streamlink.exe"),
    )
    streamlink_path = ""
    for root in dirs:
        for rel in sl_rel_paths:
            cand = os.path.join(root, rel)
            if os.path.isfile(cand):
                streamlink_path = cand
                break
        if streamlink_path:
            break
    if not streamlink_path and check_system_path:
        which_sl = shutil.which("streamlink")
        if which_sl:
            streamlink_path = which_sl
        else:
            for cand in _get_system_streamlink_candidates():
                if os.path.isfile(cand):
                    streamlink_path = cand
                    break

    mpv_path = ""
    for root in dirs:
        for name in LIBMPV_CANDIDATES:
            cand = os.path.join(root, name)
            if os.path.isfile(cand):
                mpv_path = cand
                break
        if mpv_path:
            break
    if not mpv_path and check_system_path:
        for name in LIBMPV_CANDIDATES:
            which_dll = shutil.which(name)
            if which_dll:
                mpv_path = which_dll
                break
        if not mpv_path:
            lib_hit = _ORIGINAL_FIND_LIBRARY("mpv") or _ORIGINAL_FIND_LIBRARY("mpv-2")
            if lib_hit:
                mpv_path = str(lib_hit)

    missing: list[str] = []
    if not streamlink_path:
        missing.append("streamlink")
    if not mpv_path:
        missing.append("libmpv-2.dll")

    return {
        "streamlink_ok": bool(streamlink_path),
        "streamlink_path": streamlink_path,
        "mpv_ok": bool(mpv_path),
        "mpv_path": mpv_path,
        "portable_dir": get_portable_bin_dir(),
        "winget_cmd": WINGET_STREAMLINK_CMD,
        "missing": missing,
    }


def _parse_env_value(raw: str) -> str:
    """Tek satırlık .env değerini tırnak ve satır içi yorum kurallarına göre ayrıştırır."""
    value = raw.strip()
    if not value:
        return ""

    quote = value[0]
    if quote in ('"', "'"):
        out: list[str] = []
        i = 1
        while i < len(value):
            ch = value[i]
            if quote == '"' and ch == "\\" and i + 1 < len(value):
                nxt = value[i + 1]
                escape_map = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                out.append(escape_map.get(nxt, nxt))
                i += 2
                continue
            if ch == quote:
                return "".join(out)
            out.append(ch)
            i += 1
        return "".join(out)

    # Tırnaksız değerde " #" satır içi yorumunu ayır
    comment_idx = value.find(" #")
    if comment_idx != -1:
        value = value[:comment_idx]
    return value.strip()


def _format_env_value(value: str) -> str:
    """Değeri .env dosyasına güvenle yazılabilecek biçime dönüştürür."""
    text = str(value)
    needs_quotes = (
        text != text.strip()
        or any(ch in text for ch in (" ", "\t", "#", '"', "'", "\n", "\r", "="))
    )
    if not needs_quotes:
        return text
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


def load_env(path: str | None = None, override: bool = False) -> dict[str, str]:
    """Harici bağımlılık olmadan .env dosyasını yükler ve os.environ'u günceller."""
    global _ENV_LOADED
    target = path or ENV_PATH
    parsed: dict[str, str] = {}

    with _ENV_LOCK:
        if os.path.isfile(target):
            try:
                with open(target, "r", encoding="utf-8-sig") as fh:
                    for raw_line in fh:
                        if "\x00" in raw_line:
                            raise ValueError("NUL karakteri")
                        line = raw_line.strip()
                        if not line or line.startswith("#"):
                            continue
                        if line.startswith("export "):
                            line = line[7:].strip()
                        if "=" not in line:
                            continue
                        key, raw_val = line.split("=", 1)
                        key = key.strip()
                        if not key or key not in ALLOWED_ENV_KEYS:
                            continue
                        val = _parse_env_value(raw_val)
                        if "\x00" in key or "\x00" in val:
                            continue
                        parsed[key] = val
                        if override or key not in os.environ:
                            os.environ[key] = val
            except (OSError, ValueError) as exc:
                _log.warning(".env dosyası okunamadı (%s): %s", target, exc)
        if target == ENV_PATH:
            _ENV_LOADED = True

    return parsed


def get_env(key: str, default: str = "") -> str:
    """Ortam değişkenini (.env lazy-load ederek) döner; boşsa default kullanılır."""
    if not _ENV_LOADED:
        load_env()
    val = os.environ.get(key)
    if val is None or val == "":
        return default if default != "" else ENV_DEFAULTS.get(key, "")
    return val


def get_env_int(key: str, default: int) -> int:
    """Ortam değişkenini tam sayı olarak okur; geçersizse varsayılan değeri döner."""
    raw = get_env(key, str(default)).strip()
    try:
        return int(raw)
    except ValueError:
        return default


def save_env_values(mapping: Mapping[str, str], path: str | None = None) -> None:
    """Verilen anahtar-değer çiftlerini yorum ve sırayı koruyarak .env dosyasına atomik yazar."""
    target = path or ENV_PATH
    updates = {
        str(k).replace("\x00", "").strip(): str(v).replace("\x00", "")
        for k, v in mapping.items()
        if str(k).replace("\x00", "").strip() in ALLOWED_ENV_KEYS
    }
    if not updates:
        return

    with _ENV_LOCK:
        existing_lines: list[str] = []
        if os.path.isfile(target):
            try:
                with open(target, "r", encoding="utf-8-sig") as fh:
                    raw_text = fh.read()
                if "\x00" in raw_text:
                    raise ValueError("NUL karakteri")
                existing_lines = raw_text.splitlines()
            except (OSError, ValueError) as exc:
                _log.warning("Mevcut .env dosyası okunamadı (%s): %s", target, exc)
                existing_lines = []

        written_keys: set[str] = set()
        new_lines: list[str] = []
        for line in existing_lines:
            stripped = line.strip()
            candidate = stripped[7:].strip() if stripped.startswith("export ") else stripped
            if candidate and not candidate.startswith("#") and "=" in candidate:
                key = candidate.split("=", 1)[0].strip()
                if key in updates:
                    new_lines.append(f"{key}={_format_env_value(updates[key])}")
                    written_keys.add(key)
                    continue
            new_lines.append(line)

        for key, value in updates.items():
            if key not in written_keys:
                new_lines.append(f"{key}={_format_env_value(value)}")

        parent = os.path.dirname(os.path.abspath(target))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{target}.tmp.{os.getpid()}"
        content = "\n".join(new_lines) + "\n"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, target)

        for key, value in updates.items():
            os.environ[key] = value
