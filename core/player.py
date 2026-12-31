"""libmpv tabanlı ZenLive video oynatıcı çekirdeği."""

from __future__ import annotations

import atexit
import ctypes
import locale
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.config import (
    MPV_LOG_PATH,
    find_shader_file,
    get_shader_cache_dir,
    resolve_upscale_profile,
    setup_libmpv,
)
from core.i18n import t

setup_libmpv()
_log = logging.getLogger(__name__)
try:
    locale.setlocale(locale.LC_NUMERIC, "C")
except locale.Error as exc:
    _log.debug("LC_NUMERIC yereli ayarlanamadı: %s", exc)

_MPV_IMPORT_ERROR: Exception | None = None
try:
    import mpv  # noqa: E402
except Exception as _exc:
    mpv = None  # type: ignore[assignment]
    _MPV_IMPORT_ERROR = _exc

MAX_LOG_BYTES: int = 2 * 1024 * 1024
_log_lock = threading.Lock()
_log_fh: Any = None
_log_fh_path: str = ""
_log_fh_size: int = 0
_SAFE_NAME_RE = re.compile(r"[^\w-]")
_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?#]+)\?[^\s\"'<>#]*")


def _redact_url_queries(text: str) -> str:
    """Günlük iletilerindeki imzalı URL sorgu parametrelerini (?...) gizler."""
    return _URL_QUERY_RE.sub(r"\1", text or "")


def close_mpv_log() -> None:
    """Açık tutulan mpv günlük dosyası tanıtıcısını güvenle kapatır."""
    global _log_fh, _log_fh_path, _log_fh_size
    with _log_lock:
        if _log_fh is not None:
            try:
                _log_fh.flush()
            except Exception:
                pass
            try:
                _log_fh.close()
            except Exception:
                pass
            _log_fh = None
        _log_fh_path = ""
        _log_fh_size = 0


atexit.register(close_mpv_log)


def _close_log_handle_unlocked() -> None:
    global _log_fh, _log_fh_path, _log_fh_size
    if _log_fh is not None:
        try:
            _log_fh.flush()
        except Exception:
            pass
        try:
            _log_fh.close()
        except Exception:
            pass
        _log_fh = None
    _log_fh_path = ""
    _log_fh_size = 0


try:
    _log_parent = os.path.dirname(os.path.abspath(MPV_LOG_PATH))
    if _log_parent:
        os.makedirs(_log_parent, exist_ok=True)
    if os.path.isfile(MPV_LOG_PATH) and os.path.getsize(MPV_LOG_PATH) > MAX_LOG_BYTES:
        os.replace(MPV_LOG_PATH, f"{MPV_LOG_PATH}.1")
except OSError as exc:
    _log.debug("mpv log döndürme hatası: %s", exc)


def write_mpv_log(line: str) -> None:
    """Thread-safe, açık dosya tanıtıcılı ve 2 MiB döner (rotating) mpv günlük yazıcısı."""
    global _log_fh, _log_fh_path, _log_fh_size
    try:
        clean_line = _redact_url_queries(str(line))
        now = time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 1000) % 1000:03d}"
        entry = f"{stamp} {clean_line}\n"
        entry_bytes = len(entry.encode("utf-8"))
        with _log_lock:
            target_path = os.path.abspath(MPV_LOG_PATH)
            if _log_fh is None or getattr(_log_fh, "closed", True) or _log_fh_path != target_path:
                _close_log_handle_unlocked()
                log_parent = os.path.dirname(target_path)
                if log_parent:
                    os.makedirs(log_parent, exist_ok=True)
                try:
                    _log_fh_size = os.path.getsize(target_path) if os.path.isfile(target_path) else 0
                except OSError:
                    _log_fh_size = 0
                if _log_fh_size > MAX_LOG_BYTES:
                    try:
                        os.replace(target_path, f"{target_path}.1")
                    except OSError:
                        pass
                    _log_fh_size = 0
                _log_fh = open(target_path, "a", encoding="utf-8", buffering=1)
                _log_fh_path = target_path
            elif _log_fh_size + entry_bytes > MAX_LOG_BYTES:
                _close_log_handle_unlocked()
                try:
                    os.replace(target_path, f"{target_path}.1")
                except OSError:
                    with open(target_path, "w", encoding="utf-8"):
                        pass
                _log_fh = open(target_path, "a", encoding="utf-8", buffering=1)
                _log_fh_path = target_path
                _log_fh_size = 0

            _log_fh.write(entry)
            _log_fh_size += entry_bytes
    except Exception as exc:
        _log.debug("mpv günlüğü yazılamadı: %s", exc)


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_uint32),
        ("dwMemoryLoad", ctypes.c_uint32),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _get_available_ram_bytes() -> int | None:
    """Windows üzerinde kullanılabilir fiziksel bellek miktarını bayt cinsinden döner."""
    if sys.platform != "win32":
        return None
    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullAvailPhys)
    except Exception as exc:
        _log.debug("Kullanılabilir RAM sorgulanamadı: %s", exc)
    return None


def compute_mpv_cache_limits(
    tab_count: int = 1,
    avail_ram_bytes: int | None = None,
) -> tuple[str, str]:
    """Açık sekme sayısı ve boş RAM'e göre makul mpv ileri/geri demuxer önbellek sınırlarını döner."""
    tabs = max(1, int(tab_count or 1))
    if tabs == 1:
        fwd, back = 128, 64
    elif tabs == 2:
        fwd, back = 96, 48
    else:
        fwd, back = 64, 32

    free_bytes = _get_available_ram_bytes() if avail_ram_bytes is None else avail_ram_bytes
    if free_bytes is not None:
        avail_mib = max(0, int(free_bytes) // (1024 * 1024))
        if avail_mib < 1024:
            fwd = min(fwd, 32)
            back = min(back, 16)
        elif avail_mib < 2048:
            fwd = min(fwd, 48)
            back = min(back, 24)
        per_tab_total = max(48, int((avail_mib * 0.12) // tabs))
        fwd = max(32, min(fwd, int(per_tab_total * 2 // 3)))
        back = max(16, min(back, fwd // 2, per_tab_total - fwd))

    return f"{fwd}MiB", f"{back}MiB"


def get_pictures_dir() -> str:
    """Windows Resimler/ZenLive klasörünü (yedekte ~/Pictures/ZenLive) döner."""
    try:
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("a", wintypes.DWORD),
                ("b", wintypes.WORD),
                ("c", wintypes.WORD),
                ("d", ctypes.c_ubyte * 8),
            ]

        pictures_guid = _GUID(
            0x33E28130,
            0x4E1E,
            0x4676,
            (ctypes.c_ubyte * 8)(0x83, 0x5A, 0x98, 0x39, 0x5C, 0x3B, 0xC3, 0xBB),
        )
        path_ptr = ctypes.c_wchar_p()
        try:
            ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(pictures_guid), 0, None, ctypes.byref(path_ptr)
            )
            if path_ptr.value:
                return os.path.join(path_ptr.value, "ZenLive")
        finally:
            if path_ptr:
                ctypes.windll.ole32.CoTaskMemFree(path_ptr)
    except Exception as exc:
        _log.debug("Windows Pictures klasörü çözümlenemedi: %s", exc)
    return os.path.join(os.path.expanduser("~"), "Pictures", "ZenLive")


@dataclass(slots=True)
class PlayerState:
    """mpv olay thread'inde önbelleğe alınan oynatıcı durumu."""

    position: float | None = None
    duration: float | None = None
    seekable_range: tuple[float, float] | None = None
    paused: bool = False
    eof: bool = False
    buffering: bool = False
    is_vod: bool = False
    is_live_dvr: bool = False
    speed: float = 1.0


class ZenLivePlayer:
    """Ana thread'i kilitlemeyen, gömülü HWND libmpv oynatıcı sarmalayıcısı."""

    _TIME_POS_MIN_INTERVAL_SEC: float = 0.15
    # Canlı uca dönerken bırakılan pay; daha azı tamponu hemen boşaltıp yeniden bekletir
    _LIVE_EDGE_GAP_SEC: float = 2.0
    # Sarma tamamlanana kadar mpv'nin bildirdiği eski konum en fazla bu kadar süre yok sayılır
    _SEEK_GUARD_SEC: float = 8.0

    def __init__(
        self,
        wid: int,
        on_state: Callable[[PlayerState], None] | None = None,
        on_end: Callable[[str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        tab_count: int = 1,
    ) -> None:
        if mpv is None:
            raise RuntimeError(
                t("error.libmpv_load", error=_MPV_IMPORT_ERROR)
            )

        self.wid = wid
        self.state = PlayerState()
        self._state_lock = threading.Lock()
        self._clip_lock = threading.Lock()
        self._clip_active = False
        self._terminated = False
        self._playing = False
        self._throttled = False
        self._last_range_ts = 0.0
        self._last_time_pos_notify_ts = 0.0
        self._label = "player"

        self._on_state = on_state
        self._on_end = on_end
        self._on_log = on_log

        self._last_scaler = "ewa_lanczossharp"
        self._last_shader_enabled = True
        self._last_upscale_profile: str = "off"
        self._last_monitor_res: str = "1080p"
        self._last_monitor_panel: str = "ips_va"
        self._active_cas_sharpness: float | None = None
        self._is_live_dvr: bool = False
        self._awaiting_start_file: bool = False
        self._file_loading: bool = False
        self._load_start_pos: float = 0.0
        self._pending_seek: float | None = None
        self._seek_guard: tuple[float, float, float] | None = None
        self._last_play_ts: float = 0.0
        self._bg_keep_playing: bool = False
        self._applied_video_sig: tuple[Any, ...] | None = None
        self._bg_paused_vod: bool = False
        self._bg_video_disabled: bool = False
        self._bg_was_paused_before_throttle: bool = False

        self._vo_backend: str = "gpu-next"
        self._supports_glsl_shaders: bool = True

        demuxer_max_bytes, demuxer_max_back_bytes = compute_mpv_cache_limits(tab_count=tab_count)
        common_kwargs: dict[str, Any] = {
            "log_handler": self._mpv_log_handler,
            "loglevel": "warn",
            "wid": str(wid),
            "background_color": "#000000",
            "volume_max": 200,
            "cache": True,
            "cache_pause": True,
            "cache_pause_wait": 2,
            "demuxer_lavf_o": "live_start_index=-2",
            "demuxer_max_bytes": demuxer_max_bytes,
            "demuxer_max_back_bytes": demuxer_max_back_bytes,
            "demuxer_readahead_secs": 20,
            "keep_open": True,
            "force_seekable": True,
            "cursor_autohide": 1500,
            "osc": False,
            "input_default_bindings": False,
            "input_vo_keyboard": True,
            "window_dragging": False,
            "input_doubleclick_time": 220,
            "ytdl": False,
            "video_sync": "audio",
            "interpolation": False,
        }
        shader_cache_dir = get_shader_cache_dir()
        vo_profiles: tuple[tuple[str, dict[str, Any], bool], ...] = (
            (
                "gpu-next",
                {
                    "vo": "gpu-next",
                    "gpu_api": "vulkan,d3d11",
                    "hwdec": "auto-safe",
                    "gpu_shader_cache": True,
                    "gpu_shader_cache_dir": shader_cache_dir,
                    "d3d11_exclusive_fs": False,
                    "swapchain_depth": 3,
                },
                True,
            ),
            (
                "gpu",
                {
                    "vo": "gpu",
                    "gpu_api": "d3d11,opengl",
                    "hwdec": "auto-safe",
                    "gpu_shader_cache": True,
                    "gpu_shader_cache_dir": shader_cache_dir,
                    "d3d11_exclusive_fs": False,
                },
                True,
            ),
            (
                "software-fallback",
                {
                    "vo": "direct3d,sdl,gpu",
                    "hwdec": "no",
                },
                False,
            ),
        )

        last_exc: Exception | None = None
        self._mpv = None
        for profile_name, extra_kwargs, supports_shaders in vo_profiles:
            try:
                self._mpv = mpv.MPV(**common_kwargs, **extra_kwargs)
                self._vo_backend = profile_name
                self._supports_glsl_shaders = supports_shaders
                if profile_name != "gpu-next":
                    _log.warning("mpv '%s' yedek video çıkış profiliyle başlatıldı.", profile_name)
                else:
                    _log.info("mpv 'gpu-next' video çıkış profiliyle başlatıldı.")
                break
            except Exception as exc:
                last_exc = exc
                _log.warning("mpv '%s' profili başlatılamadı: %s", profile_name, exc)

        if self._mpv is None:
            raise RuntimeError(t("error.mpv_output", error=last_exc))
        self._attach_observers()

    @property
    def mpv_instance(self) -> Any:
        """Gerekli ileri düzey çağrılar için ham mpv.MPV örneğini döner."""
        return self._mpv

    def get_state(self) -> PlayerState:
        """Oynatıcı durumunun iş parçacığı güvenli kopyasını döner."""
        with self._state_lock:
            s = self.state
            return PlayerState(
                position=s.position,
                duration=s.duration,
                seekable_range=s.seekable_range,
                paused=s.paused,
                eof=s.eof,
                buffering=s.buffering,
                is_vod=s.is_vod,
                is_live_dvr=s.is_live_dvr,
                speed=s.speed,
            )

    def _emit_log(self, line: str) -> None:
        write_mpv_log(line)
        if self._on_log is not None:
            try:
                self._on_log(line)
            except Exception as exc:
                _log.debug("mpv log callback hatası: %s", exc)

    def _mpv_log_handler(self, level: str, component: str, message: str) -> None:
        clean_msg = _redact_url_queries(str(message).strip())
        self._emit_log(f"[{level}] {component}: {clean_msg}")

    def _notify_state(self) -> None:
        if self._on_state is None:
            return
        try:
            self._on_state(self.get_state())
        except Exception as exc:
            _log.debug("mpv durum callback hatası: %s", exc)

    def _notify_end(self, reason: str) -> None:
        if self._on_end is None:
            return
        try:
            self._on_end(reason)
        except Exception as exc:
            _log.debug("mpv bitiş callback hatası: %s", exc)

    def _attach_observers(self) -> None:
        p = self._mpv

        def _on_time_pos(_name: str, value: Any) -> None:
            new_pos = float(value) if value is not None else None
            now = time.monotonic()
            with self._state_lock:
                guard = self._seek_guard
                if guard is not None:
                    target, tolerance, started = guard
                    arrived = new_pos is not None and abs(new_pos - target) <= tolerance
                    if not arrived and now - started < self._SEEK_GUARD_SEC:
                        return
                    self._seek_guard = None
                prev_pos = self.state.position
                self.state.position = new_pos
            should_notify = (
                new_pos is None
                or prev_pos is None
                or abs(new_pos - prev_pos) >= 1.5
                or (now - self._last_time_pos_notify_ts) >= self._TIME_POS_MIN_INTERVAL_SEC
            )
            if should_notify:
                self._last_time_pos_notify_ts = now
                self._notify_state()

        def _on_duration(_name: str, value: Any) -> None:
            with self._state_lock:
                self.state.duration = float(value) if value is not None else None
            self._notify_state()

        def _on_cache_state(_name: str, value: Any) -> None:
            now = time.monotonic()
            if now - self._last_range_ts < 0.35:
                return
            self._last_range_ts = now
            parsed_range: tuple[float, float] | None = None
            if isinstance(value, dict):
                ranges: list[tuple[float, float]] = []
                for item in value.get("seekable-ranges") or ():
                    if isinstance(item, dict) and "start" in item and "end" in item:
                        try:
                            ranges.append((float(item["start"]), float(item["end"])))
                        except (TypeError, ValueError):
                            continue
                if ranges:
                    parsed_range = (ranges[0][0], ranges[-1][1])
            with self._state_lock:
                self.state.seekable_range = parsed_range
            self._notify_state()

        def _on_pause(_name: str, value: Any) -> None:
            with self._state_lock:
                self.state.paused = bool(value)
            self._notify_state()

        def _on_buffering(_name: str, value: Any) -> None:
            with self._state_lock:
                self.state.buffering = bool(value)
            self._emit_log(f"[{self._label}] paused-for-cache = {value}")
            self._notify_state()

        def _on_eof(_name: str, value: Any) -> None:
            is_eof = value is True
            with self._state_lock:
                self.state.eof = is_eof
            self._notify_state()
            if is_eof and self._playing and not self._awaiting_start_file:
                self._notify_end("eof-reached")

        def _on_idle(_name: str, value: Any) -> None:
            if value is True and self._playing and not self._awaiting_start_file:
                self._notify_end("idle-active")

        def _on_log_prop(name: str, value: Any) -> None:
            self._emit_log(f"[{self._label}] {name} = {value}")

        def _on_video_params(_name: str, value: Any) -> None:
            if isinstance(value, dict) and value.get("w"):
                self._emit_log(
                    f"[{self._label}] video-params {value.get('w')}x{value.get('h')} "
                    f"{value.get('pixelformat')} {value.get('colormatrix')} {value.get('colorlevels')}"
                )

        def _on_drops(name: str, value: Any) -> None:
            if isinstance(value, int) and value and value % 10 == 0:
                self._emit_log(f"[{self._label}] {name} = {value}")

        def _on_start_file(_event: Any) -> None:
            self._awaiting_start_file = False

        def _on_file_loaded(_event: Any) -> None:
            self._awaiting_start_file = False
            with self._state_lock:
                self._file_loading = False
                pending, self._pending_seek = self._pending_seek, None
            if pending is not None:
                self._begin_seek(pending)
                try:
                    p.seek(pending, "absolute+keyframes")
                except Exception as exc:
                    _log.debug("Yükleme sırasında istenen konuma sarılamadı: %s", exc)

        def _on_playback_restart(_event: Any) -> None:
            # Oynatma yeni konumda başladı; hedefe tam varılamadıysa bile artık gerçek konum gösterilir.
            # Çok yeni bir sarma varsa bu olay bir öncekine aittir.
            with self._state_lock:
                guard = self._seek_guard
                if guard is not None and time.monotonic() - guard[2] > 0.3:
                    self._seek_guard = None

        def _on_end_file(event: Any) -> None:
            try:
                reason = str(event.as_dict().get("reason", "")).lower()
            except Exception:
                reason = ""
            if self._awaiting_start_file:
                return
            if "eof" in reason or "error" in reason or reason in ("0", "4"):
                if "eof" in reason or reason == "0":
                    with self._state_lock:
                        self.state.eof = True
                    self._notify_state()
                if self._playing:
                    self._notify_end(f"end-file {reason}")

        p.property_observer("time-pos")(_on_time_pos)
        p.property_observer("duration")(_on_duration)
        p.property_observer("demuxer-cache-state")(_on_cache_state)
        p.property_observer("pause")(_on_pause)
        p.property_observer("paused-for-cache")(_on_buffering)
        p.property_observer("eof-reached")(_on_eof)
        p.property_observer("idle-active")(_on_idle)
        for prop in ("core-idle", "seeking", "hwdec-current"):
            p.property_observer(prop)(_on_log_prop)
        p.property_observer("video-params")(_on_video_params)
        for prop in ("frame-drop-count", "decoder-frame-drop-count", "vo-delayed-frame-count"):
            p.property_observer(prop)(_on_drops)
        p.event_callback("start-file")(_on_start_file)
        p.event_callback("file-loaded")(_on_file_loaded)
        p.event_callback("playback-restart")(_on_playback_restart)
        p.event_callback("end-file")(_on_end_file)

    def bind_key(self, key: str, callback: Callable[[], None]) -> None:
        """mpv penceresi odaktayken klavye kısayolunu bağlar."""
        if self._terminated:
            return

        def _handler(*args: Any) -> None:
            if args and str(args[0])[:1] == "u":
                return
            callback()

        try:
            self._mpv.register_key_binding(key, _handler)
        except Exception as exc:
            _log.debug("mpv tuş bağlama hatası (%s): %s", key, exc)

    def bind_key_press_release(
        self,
        key: str,
        on_down: Callable[[], None],
        on_up: Callable[[], None],
    ) -> None:
        """mpv penceresi odaktayken basma (down) ve bırakma (up) olaylarını ayrı ayrı bağlar."""
        if self._terminated:
            return

        def _handler(*args: Any) -> None:
            state_ch = str(args[0])[:1] if args else ""
            if state_ch == "d":
                on_down()
            elif state_ch == "u":
                on_up()
            elif state_ch == "p":
                on_down()
                on_up()

        try:
            self._mpv.register_key_binding(key, _handler)
        except Exception as exc:
            _log.debug("mpv tuş bağlama hatası (%s): %s", key, exc)

    def _update_shader_opts(self) -> None:
        if self._terminated or (self._throttled and not self._bg_keep_playing):
            return
        opts = (
            f"Sharpness={float(self._active_cas_sharpness):.2f}"
            if self._active_cas_sharpness is not None
            else ""
        )
        try:
            self._mpv["glsl-shader-opts"] = opts
        except Exception as exc:
            _log.debug("GLSL shader opts ayarlanamadı: %s", exc)

    def apply_video_settings(
        self,
        scaler: str,
        shader_enabled: bool,
        oled_hud_dimmer: bool | None = None,
        *,
        upscale_profile: str | None = None,
        monitor_resolution: str | None = None,
        monitor_panel: str | None = None,
    ) -> None:
        """Ölçekleyici ve monitöre göre AI upscale profilini uygular."""
        if self._terminated:
            return
        _ = oled_hud_dimmer  # Geriye dönük uyumluluk için yoksayılır
        self._last_scaler = scaler
        self._last_shader_enabled = bool(shader_enabled)
        if upscale_profile is not None:
            self._last_upscale_profile = str(upscale_profile).strip().lower() or "off"
        if monitor_resolution is not None:
            self._last_monitor_res = str(monitor_resolution).strip().lower() or "1080p"
        if monitor_panel is not None:
            self._last_monitor_panel = str(monitor_panel).strip().lower() or "ips_va"

        if self._throttled and not self._bg_keep_playing:
            return

        opt = resolve_upscale_profile(
            self._last_upscale_profile,
            shader_enabled=self._last_shader_enabled,
            resolution=self._last_monitor_res,
            panel=self._last_monitor_panel,
        )

        sig = (
            self._last_scaler,
            self._last_shader_enabled,
            opt.id,
            self._last_monitor_res,
            self._last_monitor_panel,
        )
        if self._applied_video_sig == sig:
            return

        p = self._mpv
        for key, value in (
            ("scale", scaler),
            ("cscale", "catmull_rom"),
            ("dscale", "catmull_rom"),
            ("scale-antiring", 0.6),
            ("sigmoid-upscaling", bool(opt.sigmoid)),
            ("correct-downscaling", True),
            ("linear-downscaling", True),
            ("deband", bool(opt.deband)),
            ("dither-depth", "auto"),
            ("dither", opt.dither),
        ):
            try:
                p[key] = value
            except Exception as exc:
                _log.debug("mpv görüntü özelliği (%s) ayarlanamadı: %s", key, exc)

        if opt.deband:
            for key, value in (
                ("deband-iterations", int(opt.deband_iterations)),
                ("deband-threshold", int(opt.deband_threshold)),
                ("deband-range", int(opt.deband_range)),
                ("deband-grain", int(opt.deband_grain)),
            ):
                try:
                    p[key] = value
                except Exception as exc:
                    _log.debug("mpv deband özelliği (%s) ayarlanamadı: %s", key, exc)

        if opt.dither == "error-diffusion":
            try:
                p["error-diffusion"] = "burkes"
            except Exception as exc:
                _log.debug("mpv error-diffusion ayarlanamadı: %s", exc)

        if not self._supports_glsl_shaders:
            self._active_cas_sharpness = None
            self._applied_video_sig = sig
            return

        try:
            p.command("change-list", "glsl-shaders", "clr", "")
            cas_loaded = False
            for shader_name in opt.shaders:
                shader_path = find_shader_file(shader_name)
                if shader_path and os.path.isfile(shader_path):
                    p.command("change-list", "glsl-shaders", "append", shader_path)
                    if shader_name == "CAS.glsl":
                        cas_loaded = True

            self._active_cas_sharpness = opt.cas_sharpness if cas_loaded else None
            self._update_shader_opts()
            self._applied_video_sig = sig
        except Exception as exc:
            _log.debug("GLSL shader uygulanamadı: %s", exc)

    def play(
        self,
        url: str,
        is_vod: bool = False,
        start_pos: float = 0.0,
        referrer: str = "",
        label: str = "",
        is_live_dvr: bool = False,
    ) -> None:
        """Canlı yayın, aktif canlı DVR veya VOD akışını başlatır."""
        if self._terminated:
            return
        p = self._mpv
        dvr_mode = bool(is_live_dvr) and not bool(is_vod)
        self._is_live_dvr = dvr_mode
        is_full_seekable = bool(is_vod) or dvr_mode
        self._label = label or ("VOD" if is_vod else ("DVR" if dvr_mode else "live"))
        with self._state_lock:
            self.state.position = None
            self.state.duration = None
            self.state.seekable_range = None
            self.state.paused = False
            self.state.eof = False
            self.state.buffering = False
            self.state.is_vod = bool(is_vod)
            self.state.is_live_dvr = dvr_mode
            self._file_loading = True
            self._load_start_pos = max(0.0, float(start_pos)) if is_full_seekable else 0.0
            self._pending_seek = None
            self._seek_guard = None

        try:
            p["start"] = f"{start_pos:.1f}" if (is_full_seekable and start_pos > 0) else "none"
        except Exception as exc:
            _log.debug("mpv start konumu ayarlanamadı: %s", exc)

        for key, value in (
            ("demuxer-lavf-o", "live_start_index=0" if is_full_seekable else "live_start_index=-2"),
            ("cache-pause-wait", 6 if is_vod else (4 if dvr_mode else 2)),
            ("demuxer-readahead-secs", 120 if is_vod else (60 if dvr_mode else 20)),
            ("hr-seek", "yes" if is_full_seekable else "absolute"),
            ("referrer", referrer or ""),
        ):
            try:
                p[key] = value
            except Exception as exc:
                _log.debug("mpv oynatma özelliği (%s) ayarlanamadı: %s", key, exc)

        self._playing = True
        self._awaiting_start_file = True
        self._last_play_ts = time.monotonic()
        self._last_time_pos_notify_ts = 0.0
        p.play(url)
        if self._throttled:
            if self._bg_keep_playing:
                try:
                    p.mute = True
                except Exception as exc:
                    _log.debug("mpv mute=True hatası (keep_playing): %s", exc)
                try:
                    p["vid"] = "auto"
                except Exception as exc:
                    _log.debug("mpv vid=auto hatası (keep_playing): %s", exc)
                try:
                    p.pause = False
                except Exception as exc:
                    _log.debug("mpv pause=False hatası (keep_playing): %s", exc)
                self._bg_video_disabled = False
                self._bg_paused_vod = False
                self._bg_was_paused_before_throttle = False
            elif is_full_seekable:
                try:
                    p["vid"] = "auto"
                except Exception as exc:
                    _log.debug("mpv vid=auto hatası (VOD/DVR throttled): %s", exc)
                try:
                    p.pause = True
                except Exception as exc:
                    _log.debug("mpv duraklatma hatası (VOD/DVR throttled): %s", exc)
                with self._state_lock:
                    self.state.paused = True
                self._bg_paused_vod = True
                self._bg_video_disabled = False
                self._bg_was_paused_before_throttle = False
            else:
                try:
                    p["vid"] = "no"
                except Exception as exc:
                    _log.debug("mpv vid=no hatası (canlı throttled): %s", exc)
                try:
                    p.pause = False
                except Exception as exc:
                    _log.debug("mpv pause=False hatası (canlı throttled): %s", exc)
                self._bg_video_disabled = True
                self._bg_paused_vod = False
                self._bg_was_paused_before_throttle = False
        else:
            try:
                p["vid"] = "auto"
            except Exception as exc:
                _log.debug("mpv vid=auto hatası: %s", exc)
            try:
                p.pause = False
            except Exception as exc:
                _log.debug("mpv pause=False hatası: %s", exc)
            self._bg_video_disabled = False
            self._bg_paused_vod = False
            self._bg_was_paused_before_throttle = False

        try:
            active_shaders = p["glsl-shaders"]
        except Exception:
            active_shaders = None
        self._emit_log(
            f"oynat vod={is_vod} dvr={dvr_mode} shader_on={self._last_shader_enabled} "
            f"profil={self._last_upscale_profile} glsl={active_shaders} url={str(url)[:90]}"
        )
        self._notify_state()

    def toggle_pause(self) -> bool:
        """Oynat/duraklat durumunu tersine çevirir ve yeni paused değerini döner."""
        if self._terminated:
            return False
        try:
            new_state = not bool(self._mpv.pause)
            self._mpv.pause = new_state
            with self._state_lock:
                self.state.paused = new_state
            self._notify_state()
            return new_state
        except Exception:
            return self.get_state().paused

    def get_fresh_seekable_range(self) -> tuple[float, float] | None:
        """mpv demuxer-cache-state üzerinden güncel seekable_range değerini okur."""
        if self._terminated:
            return self.get_state().seekable_range
        parsed_range: tuple[float, float] | None = None
        try:
            cache_state = self._mpv.demuxer_cache_state
        except Exception:
            cache_state = None
        if isinstance(cache_state, dict):
            ranges: list[tuple[float, float]] = []
            for item in cache_state.get("seekable-ranges") or ():
                if isinstance(item, dict) and "start" in item and "end" in item:
                    try:
                        ranges.append((float(item["start"]), float(item["end"])))
                    except (TypeError, ValueError):
                        continue
            if ranges:
                parsed_range = (ranges[0][0], ranges[-1][1])
                with self._state_lock:
                    self.state.seekable_range = parsed_range
        if parsed_range is not None:
            return parsed_range
        return self.get_state().seekable_range

    def _begin_seek(self, target: float) -> None:
        """Hedefi hemen duruma yazar ve sarma bitene kadar eski konum bildirimlerini susturur."""
        with self._state_lock:
            prev = self.state.position
            distance = abs(target - prev) if prev not in (None, target) else 24.0
            self._seek_guard = (target, max(1.5, min(12.0, distance * 0.5)), time.monotonic())
            self.state.position = target

    def _queue_seek_while_loading(self, target: float) -> bool:
        """VOD/DVR dosyası açılırken mpv sarma kabul etmez; hedefi dosya hazır olunca uygulamak üzere saklar."""
        with self._state_lock:
            if not self._file_loading or not (self.state.is_vod or self.state.is_live_dvr):
                return False
            self._pending_seek = max(0.0, float(target))
        self._begin_seek(self._pending_seek)
        self._notify_state()
        return True

    def seek_relative(self, seconds: float = 5.0) -> None:
        """Göreli sarma yapar; canlı RAM modunda seekable_range içine sıkıştırılır, DVR modunda serbest sarılır."""
        if self._terminated:
            return
        try:
            snapshot = self.get_state()
            base = snapshot.position if snapshot.position is not None else self._load_start_pos
            if self._queue_seek_while_loading(base + seconds):
                return
            if snapshot.is_live_dvr:
                if snapshot.position is not None:
                    target = max(0.0, snapshot.position + seconds)
                    if snapshot.duration and snapshot.duration > 6.0:
                        target = min(target, snapshot.duration - 4.0)
                    self._begin_seek(target)
                    self._mpv.seek(target, "absolute+keyframes")
                    with self._state_lock:
                        self.state.eof = False
                    self._last_time_pos_notify_ts = 0.0
                    self._notify_state()
                    return
                self._mpv.seek(seconds)
                return
            if not snapshot.is_vod and not snapshot.is_live_dvr:
                fresh_range = self.get_fresh_seekable_range()
                if fresh_range and snapshot.position is not None:
                    start, end = fresh_range
                    safe_margin = min(6.0, max(1.0, (end - start) * 0.15))
                    min_safe = min(end - 0.5, start + safe_margin)
                    target = min(max(min_safe, snapshot.position + seconds), max(min_safe, end - 0.5))
                    self._begin_seek(target)
                    self._mpv.seek(target, "absolute+keyframes")
                    self._last_time_pos_notify_ts = 0.0
                    self._notify_state()
                    return
            self._mpv.seek(seconds)
        except Exception as exc:
            self._seek_guard = None
            _log.debug("mpv göreli sarma hatası: %s", exc)

    def seek_absolute(self, pos: float) -> None:
        """Belirtilen saniye konumuna atlar."""
        if self._terminated:
            return
        if self._queue_seek_while_loading(pos):
            return
        try:
            snapshot = self.get_state()
            is_full_seekable = bool(snapshot.is_vod or snapshot.is_live_dvr)
            target = max(0.0, float(pos))
            if snapshot.is_live_dvr and snapshot.duration and snapshot.duration > 6.0:
                target = min(target, snapshot.duration - 4.0)
            elif snapshot.is_vod and snapshot.duration and snapshot.duration > 0:
                target = min(target, snapshot.duration)
            elif not is_full_seekable:
                fresh_range = self.get_fresh_seekable_range()
                if fresh_range and (fresh_range[1] - fresh_range[0]) > 1.0:
                    start, end = fresh_range
                    safe_margin = min(6.0, max(1.0, (end - start) * 0.15))
                    min_safe = min(end - 0.5, start + safe_margin)
                    target = min(max(min_safe, target), max(min_safe, end - 0.5))
            self._begin_seek(target)
            self._mpv.seek(target, "absolute+keyframes")
            with self._state_lock:
                was_eof = self.state.eof
                if is_full_seekable and was_eof:
                    self.state.eof = False
            if is_full_seekable and was_eof:
                self._mpv.pause = False
            self._last_time_pos_notify_ts = 0.0
            self._notify_state()
        except Exception as exc:
            self._seek_guard = None
            _log.debug("mpv mutlak sarma hatası: %s", exc)

    def return_to_live(self, *, force_seek: bool = False) -> bool:
        """Canlı yayında tamponun en güncel ucuna atlar ve oynatmayı sürdürür."""
        if self._terminated:
            return False
        snapshot = self.get_state()
        if snapshot.is_vod:
            return False
        try:
            fresh_range = self.get_fresh_seekable_range()
            if fresh_range:
                start, end = fresh_range
                gap = min(self._LIVE_EDGE_GAP_SEC, max(0.3, (end - start) * 0.5))
                target = max(start, end - gap)
                if (
                    force_seek
                    or snapshot.position is None
                    or (end - snapshot.position) > gap + 0.6
                    or snapshot.paused
                ):
                    self._begin_seek(target)
                    self._mpv.seek(target, "absolute+keyframes")
            self._mpv.pause = False
            with self._state_lock:
                self.state.paused = False
            self._notify_state()
            return True
        except Exception:
            return False

    def set_volume(self, vol: int) -> None:
        """Ses düzeyini 0..200 aralığında ayarlar."""
        if self._terminated:
            return
        clamped = max(0, min(200, int(vol)))
        try:
            self._mpv.volume = float(clamped)
        except Exception as exc:
            _log.debug("mpv ses ayarı hatası: %s", exc)

    def set_mute(self, muted: bool) -> None:
        """Sessiz modunu ayarlar."""
        if self._terminated:
            return
        try:
            self._mpv.mute = bool(muted)
        except Exception as exc:
            _log.debug("mpv sessiz ayarı hatası: %s", exc)

    def set_speed(self, speed: float) -> None:
        """Oynatma hızını ayarlar."""
        if self._terminated:
            return
        clamped = max(0.25, min(4.0, float(speed)))
        try:
            self._mpv.speed = clamped
            with self._state_lock:
                self.state.speed = clamped
            self._notify_state()
        except Exception as exc:
            _log.debug("mpv hız ayarı hatası: %s", exc)

    def toggle_stats(self) -> None:
        """mpv teknik istatistik katmanını açar veya kapatır."""
        if self._terminated:
            return
        try:
            self._mpv.command("script-binding", "stats/display-stats-toggle")
        except Exception as exc:
            _log.debug("mpv istatistik katmanı hatası: %s", exc)

    def screenshot(self, channel: str) -> str | None:
        """Ölçeklenmiş/shader uygulanmış pencere görüntüsünü Pictures/ZenLive klasörüne kaydeder."""
        if self._terminated:
            return None
        safe_name = _SAFE_NAME_RE.sub("_", channel or "vod")
        filename = f"{safe_name}_{time.strftime('%Y-%m-%d_%H-%M-%S')}.png"
        try:
            folder = get_pictures_dir()
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, filename)
            self._mpv.command("screenshot-to-file", path, "window")
            return path if os.path.isfile(path) else None
        except Exception as exc:
            self._emit_log(f"screenshot hata: {exc!r}")
            return None

    def _compute_clip_range(self) -> tuple[float, float] | None:
        cache_state = self._mpv.demuxer_cache_state or {}
        ranges = [
            (float(item["start"]), float(item["end"]))
            for item in (cache_state.get("seekable-ranges") or [])
            if isinstance(item, dict) and "start" in item and "end" in item
        ]
        if not ranges:
            return None
        try:
            pos = self._mpv.time_pos
        except Exception:
            pos = None
        if pos is None:
            pos = ranges[-1][1]
        chosen = next(
            (r for r in ranges if r[0] - 0.5 <= pos <= r[1] + 0.5),
            ranges[-1],
        )
        end = min(max(float(pos), chosen[0]), chosen[1])
        start = max(chosen[0], end - 30.0)
        return (start, end) if (end - start) > 0.5 else None

    def save_clip_30s(self, channel: str) -> tuple[str | None, str | None]:
        """Demuxer önbelleğinin son <=30 saniyesini yeniden kodlamadan .mp4 olarak kaydeder."""
        if self._terminated:
            return None, t("error.player_closed")
        with self._clip_lock:
            if self._clip_active:
                return None, t("error.clip_busy")
            self._clip_active = True

        safe_name = _SAFE_NAME_RE.sub("_", channel or "vod")
        filename = f"{safe_name}_{time.strftime('%Y-%m-%d_%H-%M-%S')}.mp4"
        path: str | None = None
        try:
            clip_range = self._compute_clip_range()
            if clip_range is None:
                return None, t("error.clip_empty")
            folder = get_pictures_dir()
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, filename)
            self._mpv.command("dump-cache", f"{clip_range[0]:.3f}", f"{clip_range[1]:.3f}", path)

            prev_size = -1
            for _ in range(40):
                time.sleep(0.5)
                curr_size = os.path.getsize(path) if os.path.isfile(path) else 0
                if curr_size > 0 and curr_size == prev_size:
                    break
                prev_size = curr_size

            if not os.path.isfile(path) or os.path.getsize(path) == 0:
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError as rm_exc:
                    _log.debug("Boş klip dosyası silinemedi (%s): %s", path, rm_exc)
                return None, t("error.clip_failed")
            return path, None
        except Exception as exc:
            self._emit_log(f"klip hata: {exc!r}")
            if path and os.path.isfile(path) and os.path.getsize(path) == 0:
                try:
                    os.remove(path)
                except OSError as rm_exc:
                    _log.debug("Hatalı klip dosyası silinemedi (%s): %s", path, rm_exc)
            return None, str(exc)[:160]
        finally:
            with self._clip_lock:
                self._clip_active = False

    def throttle_for_background(self, throttle: bool, *, keep_playing: bool = False) -> None:
        """Arka plan sekmesini sessize alır; keep_playing=False ise decode/shader yükünü de durdurur."""
        want = bool(throttle)
        want_keep = bool(keep_playing) if want else False
        if self._terminated:
            return
        if want == self._throttled and (not want or want_keep == self._bg_keep_playing):
            return

        was_throttled = self._throttled
        self._throttled = want
        p = self._mpv
        if want:
            if not was_throttled:
                snapshot = self.get_state()
                self._bg_was_paused_before_throttle = bool(snapshot.paused)
            try:
                p.mute = True
            except Exception as exc:
                _log.debug("Arka plan sessize alma hatası: %s", exc)

            if want_keep:
                self._bg_keep_playing = True
                was_video_disabled = self._bg_video_disabled
                was_bg_paused = self._bg_paused_vod
                self._bg_video_disabled = False
                self._bg_paused_vod = False
                if was_video_disabled:
                    try:
                        p["vid"] = "auto"
                    except Exception as exc:
                        _log.debug("Arka plan sürekli video açma (vid=auto) hatası: %s", exc)
                self.apply_video_settings(
                    self._last_scaler,
                    self._last_shader_enabled,
                )
                if was_bg_paused:
                    try:
                        p.pause = False
                    except Exception as exc:
                        _log.debug("Arka plan sürekli devam ettirme hatası: %s", exc)
                    with self._state_lock:
                        self.state.paused = False
                    self._notify_state()
                return

            self._bg_keep_playing = False
            self._applied_video_sig = None
            try:
                p.command("change-list", "glsl-shaders", "clr", "")
            except Exception as exc:
                _log.debug("Arka plan shader temizleme hatası: %s", exc)
            for key, value in (
                ("scale", "bilinear"),
                ("cscale", "bilinear"),
                ("deband", False),
                ("dither", "fruit"),
                ("glsl-shader-opts", ""),
            ):
                try:
                    p[key] = value
                except Exception as exc:
                    _log.debug("Arka plan mpv özelliği (%s) ayarlanamadı: %s", key, exc)
            snapshot = self.get_state()
            if snapshot.is_vod or snapshot.is_live_dvr:
                try:
                    p.pause = True
                except Exception as exc:
                    _log.debug("Arka plan VOD/DVR duraklatma hatası: %s", exc)
                with self._state_lock:
                    self.state.paused = True
                self._bg_paused_vod = not self._bg_was_paused_before_throttle
                self._bg_video_disabled = False
                self._notify_state()
            else:
                try:
                    p["vid"] = "no"
                except Exception as exc:
                    _log.debug("Arka plan canlı video kapatma (vid=no) hatası: %s", exc)
                self._bg_video_disabled = True
                self._bg_paused_vod = False
        else:
            was_video_disabled = self._bg_video_disabled
            was_bg_paused_vod = self._bg_paused_vod
            was_paused_before = self._bg_was_paused_before_throttle
            self._bg_keep_playing = False
            self._bg_video_disabled = False
            self._bg_paused_vod = False
            self._bg_was_paused_before_throttle = False

            if was_video_disabled:
                try:
                    p["vid"] = "auto"
                except Exception as exc:
                    _log.debug("Ön plan video açma (vid=auto) hatası: %s", exc)

            self.apply_video_settings(
                self._last_scaler,
                self._last_shader_enabled,
            )

            snapshot = self.get_state()
            if snapshot.is_vod or snapshot.is_live_dvr:
                if was_bg_paused_vod:
                    try:
                        p.pause = False
                    except Exception as exc:
                        _log.debug("Ön plan VOD/DVR devam ettirme hatası: %s", exc)
                    with self._state_lock:
                        self.state.paused = False
                    self._notify_state()
            elif was_video_disabled and not was_paused_before:
                self.return_to_live(force_seek=True)

    def set_cache_limits(self, max_bytes: str, max_back_bytes: str) -> None:
        """Aktif mpv demuxer ileri/geri önbellek sınırlarını günceller."""
        if self._terminated:
            return
        for key, value in (
            ("demuxer-max-bytes", max_bytes),
            ("demuxer-max-back-bytes", max_back_bytes),
        ):
            try:
                self._mpv[key] = value
            except Exception as exc:
                _log.debug("mpv önbellek sınırı (%s) güncellenemedi: %s", key, exc)

    def stop(self) -> None:
        """Etkin akışı durdurur (mpv örneğini sonlandırmadan)."""
        self._playing = False
        self._is_live_dvr = False
        self._awaiting_start_file = False
        self._last_time_pos_notify_ts = 0.0
        self._bg_paused_vod = False
        self._bg_was_paused_before_throttle = False
        if not self._throttled:
            self._bg_video_disabled = False
        if self._terminated:
            return
        try:
            self._mpv.command("stop")
        except Exception as exc:
            _log.debug("mpv durdurma hatası: %s", exc)
        with self._state_lock:
            self.state.position = None
            self.state.duration = None
            self.state.seekable_range = None
            self.state.paused = False
            self.state.eof = False
            self.state.buffering = False
            self.state.is_live_dvr = False
        self._notify_state()

    def terminate(self) -> None:
        """mpv örneğini kalıcı ve idempotent biçimde kapatır."""
        self._playing = False
        self._awaiting_start_file = False
        if self._terminated:
            return
        self._terminated = True
        try:
            self._mpv.terminate()
        except Exception as exc:
            _log.debug("mpv sonlandırma hatası: %s", exc)
