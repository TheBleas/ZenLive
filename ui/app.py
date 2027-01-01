"""ZenLive ana masaüstü penceresi (ZenLiveApp), iş parçacığı güvenli UI kuyruğu ve görünüm yöneticisi."""

from __future__ import annotations

import copy
import logging
import os
import queue
import re
import socket
import threading
import time
import tkinter as tk
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import customtkinter as ctk

from assets.media_cache import get_media_cache
from auth.auth_service import AuthService
from auth.security import protect_secret, unprotect_secret
from core.config import (
    APP_NAME,
    LEGACY_KANALLAR_PATH,
    diagnose_runtime_dependencies,
    is_public_release,
)
from core.database import Database
from core.display import (
    compute_responsive_window_bounds,
    detect_primary_monitor_specs,
    get_monitor_logical_work_area,
    get_monitor_physical_work_area,
    get_window_scaling_factor,
)
from core.i18n import (
    DEFAULT_LANGUAGE,
    LanguageManager,
    normalize_language_code,
    t,
)
from core.models import ChannelInfo, LinkedAccount, OAuthResult, User, UserPreferences, VodInfo
from core.poller import LivePoller
from providers.registry import ProviderRegistry
from themes.theme_manager import DEFAULT_THEME_ID, THEMES, ThemeManager, ThemePalette
from ui.home_view import HomeView
from ui.motion import ScreenTransition
from ui.player_view import PlayerView, _Win32FullscreenState
from ui.settings_view import SettingsView
from ui.topbar import TopBar
from ui.tray import SystemTrayManager
from ui.updates import UpdateController
from ui.widgets import (
    DependencyDiagnosticDialog,
    KickFollowImportDialog,
    ManualChannelDialog,
    OAuthSetupDialog,
    ToastManager,
    TwitchFollowImportDialog,
    apply_window_icon,
    ellipsize,
    install_text_context_menu,
    send_windows_desktop_notification,
    TkBackgroundSync,
    sync_tk_backgrounds,
)

__all__ = ["ZenLiveApp"]

_GEOM_RE = re.compile(r"^(\d+)x(\d+)(?:([+-]\d+)([+-]\d+))?$")


class ZenLiveApp(ctk.CTk):
    """ZenLive çoklu platform yayın ve gerçek zamanlı ölçekleme istemcisi ana penceresi."""

    def __init__(self) -> None:
        self.db = Database()
        initial_theme = self.db.get_app_state("global_theme_id") or DEFAULT_THEME_ID
        if initial_theme not in THEMES:
            initial_theme = DEFAULT_THEME_ID

        self.theme_manager = ThemeManager(initial_theme_id=initial_theme)
        initial_lang = normalize_language_code(
            self.db.get_app_state("ui_language") or DEFAULT_LANGUAGE
        )
        self.language_manager = LanguageManager(initial_code=initial_lang)
        super().__init__()

        self._closing: bool = False
        self._ui_queue: queue.Queue[Callable[[], Any]] = queue.Queue()
        self._ui_wake_lock = threading.Lock()
        self._ui_wake_pending: bool = False
        self._ui_main_thread_id: int = threading.get_ident()
        self._ui_wake_rchan: str | None = None
        self._ui_wake_wsock: socket.socket | None = None
        self._ui_wake_cmd: str | None = None
        self._ui_wake_fallback_poll: bool = False
        self._ui_drain_after_id: str | None = None
        self._bg_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ZenBg")

        self.auth_service = AuthService(self.db)
        self.registry = ProviderRegistry(register_defaults=True)
        self.current_prefs: UserPreferences | None = None
        self.channels: list[ChannelInfo] = []
        self.linked_accounts: dict[str, LinkedAccount] = {}

        self.active_view_name: str = ""
        self.active_platform_id: str | None = None
        self._active_user_id: int | None = None
        self._topbar_visible: bool = False
        self._last_tab_sync_ts: dict[str, float] = {}
        self._last_focus_sync_ts: float = 0.0
        self._last_home_refresh_sig: Any = None
        self._last_settings_refresh_sig: Any = None
        self._removed_channel_ts: dict[str, float] = {}
        self.transition = ScreenTransition(self)
        self._tk_background_sync = TkBackgroundSync(self, lambda: self.transition.is_running)
        self._tk_backgrounds_ready = False
        self._app_fs = _Win32FullscreenState()

        # Pencere başlığı, responsive boyut/DPI sınırları, simge ve Win11 DWM başlık çubuğu
        self.title(APP_NAME)
        phys_x, phys_y, phys_w, phys_h, _ = get_monitor_physical_work_area(self)
        ctk_scale = get_window_scaling_factor(self)
        work_w = max(320, int(round(phys_w / ctk_scale)))
        work_h = max(240, int(round(phys_h / ctk_scale)))
        min_w, min_h, init_w, init_h = compute_responsive_window_bounds(work_w, work_h)
        win_pw = int(round(init_w * ctk_scale))
        win_ph = int(round(init_h * ctk_scale))
        init_x = phys_x + max(0, (phys_w - win_pw) // 2)
        init_y = phys_y + max(0, (phys_h - win_ph) // 2)
        self.minsize(min_w, min_h)
        self.geometry(f"{init_w}x{init_h}+{init_x}+{init_y}")
        self._apply_window_icons()
        self.configure(fg_color=self.theme_manager.current.bg)
        self.theme_manager.apply_win11_titlebar(self)

        # Ana düzen: Üst çubuk (satır 0) + Görünüm konteyneri (satır 1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self.updates = UpdateController(self)
        self.topbar = TopBar(self, self)
        self.view_container = ctk.CTkFrame(
            self,
            corner_radius=0,
            fg_color=self.theme_manager.current.bg,
        )
        self.view_container.grid(row=1, column=0, sticky="nsew")
        self.view_container.grid_rowconfigure(0, weight=1)
        self.view_container.grid_columnconfigure(0, weight=1)
        self.view_container.bind("<Configure>", self._on_view_container_configure, add="+")

        # Görünümler (tembel / yönetilen örnekler)
        self._home_view: HomeView | None = None
        self._settings_view: SettingsView | None = None
        self._player_view: PlayerView | None = None

        # Bildirim yöneticisi, sistem tepsisi ve arka plan canlı durum yoklayıcısı
        self._tray_minimized: bool = False
        self._tray_hint_shown: bool = False
        self._tray = SystemTrayManager(
            on_open=self.restore_from_tray,
            on_watch_channel=self._tray_watch_channel,
            on_quit=lambda: self.on_close(force_quit=True),
            call_ui=self.call_ui,
        )
        self.toast = ToastManager(
            self,
            self.theme_manager,
            desktop_notifier=self._send_desktop_notification,
        )
        self.poller = LivePoller(
            db=self.db,
            registry=self.registry,
            poll_interval=30.0,
            follow_sync_interval=45.0,
            on_live_transition=lambda ch: self.call_ui(lambda c=ch: self._on_channel_went_live(c)),
            on_update=lambda chs: self.call_ui(lambda items=chs: self._on_poller_channels_updated(items)),
            on_accounts_updated=lambda: self.call_ui(self.reload_linked_accounts_from_db),
        )

        self._theme_unsub = self.theme_manager.subscribe(self._on_root_theme_changed)
        self.bind("<KeyPress>", self._on_global_keypress, add="+")
        self.bind("<FocusIn>", self._on_window_focus_in, add="+")
        install_text_context_menu(self, self.theme_manager)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self._setup_ui_wakeup()
        # UI kuyruğunu başlangıçta tek atımlık boşalt; sonrasında Tcl fileevent ile olay tabanlı uyandır
        self._ui_drain_after_id = self.after(0, self._drain_ui_queue)

        # Doğrudan çalışma alanını aç ve bağımlılık tanılama kontrolünü yap
        self._dep_dialog: DependencyDiagnosticDialog | None = None
        self.after(20, self._bootstrap_workspace)
        self.after(250, self._check_runtime_dependencies_on_startup)
        self.after(300, lambda: None if self._closing else self.updates.start())

    def _check_runtime_dependencies_on_startup(self) -> None:
        if self._closing:
            return
        diag = diagnose_runtime_dependencies()
        if diag.get("missing"):
            try:
                self._dep_dialog = DependencyDiagnosticDialog(self, self.theme_manager, diag)
            except Exception as exc:
                logging.getLogger(__name__).warning("Bağımlılık tanılama penceresi açılamadı: %s", exc)

    # ------------------------------------------------------------------
    # Temel Özellikler, DPI Değişimi & İş Parçacığı Güvenli UI Kuyruğu
    # ------------------------------------------------------------------

    @property
    def current_user(self) -> User | None:
        return self.auth_service.current_user

    def _set_scaling(self, new_widget_scaling: float, new_window_scaling: float) -> None:
        super()._set_scaling(new_widget_scaling, new_window_scaling)
        if getattr(self, "_closing", False):
            return
        try:
            _, _, work_w, work_h, _ = get_monitor_logical_work_area(self)
            min_w, min_h, _, _ = compute_responsive_window_bounds(work_w, work_h)
            self.minsize(min_w, min_h)
        except Exception:
            pass
        pv = getattr(self, "_player_view", None)
        if pv is not None and pv._fs_helper.active:
            def _reapply_fs() -> None:
                if not getattr(self, "_closing", False) and pv._fs_helper.active:
                    pv._fs_helper.reapply_bounds(self)

            try:
                self.after(20, _reapply_fs)
                self.after(1050, _reapply_fs)
            except Exception:
                pass
        if self.is_app_fullscreen:
            self.after(20, lambda: self._app_fs.reapply_bounds(self))
        for view in (
            getattr(self, "_home_view", None),
            getattr(self, "_settings_view", None),
            pv,
        ):
            hook = getattr(view, "on_dpi_or_resize_changed", None)
            if callable(hook):
                try:
                    self.after(25, hook)
                except Exception:
                    pass

    def _setup_ui_wakeup(self) -> None:
        """Arka plan thread'lerinin sıfır boşta zamanlayıcıyla uyandırabilmesi için özel Tcl fileevent kanalı kurar."""
        srv_chan: str | None = None
        w_sock: socket.socket | None = None
        accepted: list[tuple[str, str, int]] = []
        try:
            def _on_accept(chan: str, host: str, port: str) -> None:
                accepted.append((str(chan), str(host), int(port)))

            accept_cmd = self.register(_on_accept)
            srv_chan = str(self.tk.call("socket", "-server", accept_cmd, "-myaddr", "127.0.0.1", "0"))
            sockname = self.tk.splitlist(self.tk.call("fconfigure", srv_chan, "-sockname"))
            srv_port = int(sockname[-1])

            w_sock = socket.create_connection(("127.0.0.1", srv_port), timeout=2.0)
            try:
                w_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            w_sock.setblocking(False)
            expected_port = int(w_sock.getsockname()[1])

            matched_chan: str | None = None
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and matched_chan is None:
                self.update()
                for chan, host, peer_port in list(accepted):
                    if matched_chan is None and host == "127.0.0.1" and peer_port == expected_port:
                        matched_chan = chan
                    else:
                        try:
                            self.tk.call("close", chan)
                        except tk.TclError:
                            pass
                accepted.clear()
                if matched_chan is None:
                    time.sleep(0.002)

            if srv_chan is not None:
                try:
                    self.tk.call("close", srv_chan)
                except tk.TclError:
                    pass
                srv_chan = None

            if not matched_chan:
                raise RuntimeError("Tcl uyandırma döngüsü el sıkışması tamamlanamadı.")

            self.tk.call(
                "fconfigure",
                matched_chan,
                "-blocking",
                "0",
                "-buffering",
                "none",
                "-translation",
                "binary",
            )
            read_cmd = self.register(self._on_ui_wake_readable)
            self.tk.call("fileevent", matched_chan, "readable", read_cmd)
            self._ui_wake_rchan = matched_chan
            self._ui_wake_wsock = w_sock
            self._ui_wake_cmd = read_cmd
            self._ui_wake_fallback_poll = False
        except Exception as exc:
            logging.getLogger(__name__).debug("Olay tabanlı UI uyandırma kurulamadı, yedek zamanlayıcı kullanılacak: %s", exc)
            if srv_chan is not None:
                try:
                    self.tk.call("close", srv_chan)
                except tk.TclError:
                    pass
            for chan, _, _ in accepted:
                try:
                    self.tk.call("close", chan)
                except tk.TclError:
                    pass
            if w_sock is not None:
                try:
                    w_sock.close()
                except OSError:
                    pass
            self._ui_wake_rchan = None
            self._ui_wake_wsock = None
            self._ui_wake_cmd = None
            self._ui_wake_fallback_poll = True

    def _close_ui_wakeup(self) -> None:
        with self._ui_wake_lock:
            wsock = self._ui_wake_wsock
            self._ui_wake_wsock = None
            rchan = self._ui_wake_rchan
            self._ui_wake_rchan = None
            self._ui_wake_cmd = None
        if wsock is not None:
            try:
                wsock.close()
            except OSError:
                pass
        if rchan:
            try:
                self.tk.call("fileevent", rchan, "readable", "")
            except tk.TclError:
                pass
            try:
                self.tk.call("close", rchan)
            except tk.TclError:
                pass

    def _on_ui_wake_readable(self) -> None:
        rchan = self._ui_wake_rchan
        if rchan:
            try:
                self.tk.call("read", rchan)
            except tk.TclError:
                pass
            try:
                if bool(int(self.tk.call("eof", rchan))):
                    self.tk.call("fileevent", rchan, "readable", "")
            except Exception:
                pass
        self._drain_ui_queue()

    def call_ui(self, fn: Callable[[], Any]) -> None:
        """Arka plan iş parçacıklarından ana Tkinter iş parçacığına olay tabanlı güvenli çağrı iletir."""
        if self._closing or not callable(fn):
            return
        self._ui_queue.put(fn)
        with self._ui_wake_lock:
            if self._ui_wake_pending:
                return
            self._ui_wake_pending = True
            wsock = self._ui_wake_wsock

        if threading.get_ident() == self._ui_main_thread_id:
            try:
                self._ui_drain_after_id = self.after_idle(self._drain_ui_queue)
            except (tk.TclError, RuntimeError):
                with self._ui_wake_lock:
                    self._ui_wake_pending = False
        elif wsock is not None:
            try:
                wsock.send(b"\x01")
            except BlockingIOError:
                pass
            except OSError:
                with self._ui_wake_lock:
                    self._ui_wake_pending = False

    def run_bg(self, target: Callable[[], Any], name: str = "ZenWorker") -> Any:
        """Sınırlı arka plan iş parçacığı havuzuna görev gönderir."""
        if self._closing or not callable(target):
            return None
        try:
            return self._bg_pool.submit(target)
        except RuntimeError:
            return None

    def _drain_ui_queue(self) -> None:
        self._ui_drain_after_id = None
        if self._closing:
            with self._ui_wake_lock:
                self._ui_wake_pending = False
            return
        start = time.perf_counter()
        processed = 0
        while processed < 24 and (time.perf_counter() - start) < 0.008:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                fn()
            except tk.TclError:
                if self._closing:
                    with self._ui_wake_lock:
                        self._ui_wake_pending = False
                    return
            except Exception:
                logging.getLogger(__name__).exception("UI kuyruğu görev hatası")
                continue

        if self._closing:
            with self._ui_wake_lock:
                self._ui_wake_pending = False
            return

        with self._ui_wake_lock:
            if not self._ui_queue.empty():
                self._ui_wake_pending = True
                try:
                    self._ui_drain_after_id = self.after(10, self._drain_ui_queue)
                except Exception:
                    self._ui_wake_pending = False
            elif self._ui_wake_fallback_poll:
                self._ui_wake_pending = False
                try:
                    self._ui_drain_after_id = self.after(25, self._drain_ui_queue)
                except Exception:
                    pass
            else:
                self._ui_wake_pending = False
                if not self._ui_queue.empty():
                    self._ui_wake_pending = True
                    try:
                        self._ui_drain_after_id = self.after(0, self._drain_ui_queue)
                    except Exception:
                        self._ui_wake_pending = False

    def _apply_window_icons(self) -> None:
        apply_window_icon(self, is_root=True)

    def _on_root_theme_changed(self, palette: ThemePalette) -> None:
        if self._closing:
            return
        self.configure(fg_color=palette.bg)
        self.view_container.configure(fg_color=palette.bg)
        self.theme_manager.apply_win11_titlebar(self)
        if self._tk_backgrounds_ready:
            self.schedule_background_sync()
            return
        # Açılışta varsayılan gri zemin hiç görünmesin; diğer ekranlar renklerini aldıktan sonra çalışsın
        self._tk_backgrounds_ready = True
        self.after_idle(lambda: None if self._closing else sync_tk_backgrounds(self))

    def schedule_background_sync(self) -> None:
        """Ham Tk zeminlerini, süren ekran geçişi bittikten sonra parça parça yeni temaya eşitler."""
        if not self._closing:
            self._tk_background_sync.schedule()

    # ------------------------------------------------------------------
    # Doğrudan Başlangıç & Tercih Yönetimi
    # ------------------------------------------------------------------

    def _bootstrap_workspace(self) -> None:
        if self._closing:
            return
        self.theme_manager.apply_win11_titlebar(self)
        user = self.auth_service.ensure_default_workspace()
        self.on_workspace_ready(user, startup=True)

    def _resolve_user_theme_id(self, user: User, prefs: UserPreferences) -> str:
        candidates = [
            str(prefs.extra.get("theme_id") or "").strip(),
            str(self.db.get_app_state(f"theme_id_user_{user.id}") or "").strip(),
            str(user.theme_preference or "").strip(),
            "soft_light" if user.theme_preference == "light" else "",
            str(self.db.get_app_state("global_theme_id") or "").strip(),
            DEFAULT_THEME_ID,
        ]
        for tid in candidates:
            if tid in THEMES:
                return tid
        return DEFAULT_THEME_ID

    def on_workspace_ready(
        self,
        user: User,
        startup: bool = False,
    ) -> None:
        """Giriş ekranı olmadan doğrudan ana çalışma alanını ve arka plan canlı kontrolünü başlatır."""
        self._active_user_id = user.id
        self.current_prefs = self.db.get_or_create_preferences(user.id)
        if not isinstance(self.current_prefs.extra, dict):
            self.current_prefs.extra = {}
        if "monitor_resolution" not in self.current_prefs.extra:
            det_res, _ = detect_primary_monitor_specs()
            self.current_prefs.extra.setdefault("monitor_resolution", det_res)
            self.db.save_preferences(self.current_prefs)
        theme_id = self._resolve_user_theme_id(user, self.current_prefs)
        self.theme_manager.set_theme(theme_id)
        self.theme_manager.apply_win11_titlebar(self)

        if startup:
            self._restore_window_geometry(self.current_prefs)

        if (
            os.path.isfile(LEGACY_KANALLAR_PATH)
            and not self.db.list_channels(user.id, platform="kick")
            and not self.db.get_app_state(f"auto_imported_kanallar_{user.id}")
        ):
            summary = self.auth_service.import_legacy_kanallar(user.id)
            self.db.set_app_state(f"auto_imported_kanallar_{user.id}", "1")
            imported_cnt = int(summary.get("channels", 0))
            if imported_cnt > 0:
                self.after(
                    600,
                    lambda c=imported_cnt: None
                    if self._closing
                    else self.toast.show(
                        t("toast.legacy_imported", count=c),
                        kind="info",
                        duration_ms=4200,
                    ),
                )

        self.topbar.update_user(user)
        self.reload_linked_accounts_from_db()
        self.reload_channels_from_db()

        # Açılışta tüm kayıtlı kanalların canlılık kontrolünü non-blocking arka planda hemen başlat
        self.poller.set_user(user.id)
        self.poller.start()
        self.poller.refresh_now(sync_follows=True)
        self._sync_tray_state()

        if (
            startup
            and self.current_prefs.open_last_channel
            and self.current_prefs.last_channel
            and self.current_prefs.last_platform
        ):
            plat = self.current_prefs.last_platform
            slug = self.current_prefs.last_channel
            saved_ch = self.db.get_channel(user.id, plat, slug) or ChannelInfo(
                platform=plat,
                channel_slug=slug,
                display_name=slug,
            )
            self.open_platform(plat, channel=saved_ch)
            return

        self.show_home()

    def update_window_title(
        self,
        *,
        channel: ChannelInfo | None = None,
        vod: VodInfo | None = None,
    ) -> None:
        """Etkin görünüme veya izlenen içeriğe göre pencere başlığını günceller."""
        if vod is not None:
            vod_title = ellipsize(vod.title or vod.vod_id, 64)
            new_title = f"{vod_title} (VOD) • {APP_NAME}"
        elif channel is not None:
            streamer = (channel.display_name or channel.channel_slug).strip()
            category = (channel.category or "").strip()
            if category:
                new_title = f"{streamer} — {ellipsize(category, 42)} • {APP_NAME}"
            else:
                new_title = f"{streamer} • {APP_NAME}"
        else:
            new_title = APP_NAME
        try:
            if self.title() != new_title:
                self.title(new_title)
        except Exception:
            pass

    def set_user_theme(self, theme_id: str) -> ThemePalette:
        """Kayıtlı temalardan birini tıklanan noktadan yayılan geçişle uygular ve kalıcı olarak yazar."""
        def _persist(resolved_id: str) -> None:
            self.db.set_app_state("global_theme_id", resolved_id)
            user = self.current_user
            if user is not None:
                self.db.set_app_state(f"theme_id_user_{user.id}", resolved_id)
                self.auth_service.update_user_theme(user.id, resolved_id)
                if self.current_prefs is not None:
                    self.current_prefs.extra["theme_id"] = resolved_id
                    self.db.save_preferences(self.current_prefs)

        if theme_id == self.theme_manager.current_id:
            return self.theme_manager.set_theme(theme_id, persist_callback=_persist)
        return self.transition.wipe(
            self,
            lambda: self.theme_manager.set_theme(theme_id, persist_callback=_persist),
            origin=self.winfo_pointerxy(),
        )

    def set_ui_language(self, code: str) -> str:
        """Arayüz dilini anında tüm açık ekranlara uygular ve veritabanına kaydeder."""
        resolved = self.language_manager.set_language(code)
        self.db.set_app_state("ui_language", resolved)
        self.db.checkpoint()
        self._tray.update_channels(self.channels)
        self._last_home_refresh_sig = None
        self._last_settings_refresh_sig = None
        spec = self.language_manager.current_spec
        self.toast.show(
            self.language_manager.t("settings.language.changed_toast", lang=spec.native_name),
            kind="success",
            duration_ms=2200,
        )
        return resolved

    def reload_user_preferences(self) -> UserPreferences | None:
        user = self.current_user
        if user is None:
            return None
        self.current_prefs = self.db.get_or_create_preferences(user.id)
        if self._player_view is not None:
            self._player_view.sync_preferences_to_player()
        return self.current_prefs

    def save_user_preferences(
        self,
        prefs: UserPreferences,
        sync_player: bool = True,
        sync_db: bool = False,
    ) -> None:
        self.current_prefs = prefs
        if sync_player and self._player_view is not None:
            self._player_view.sync_preferences_to_player()
        self._sync_tray_state()
        if sync_db:
            self.current_prefs = self.db.save_preferences(prefs)
        else:
            snapshot = copy.deepcopy(prefs)
            self.run_bg(lambda p=snapshot: self.db.save_preferences(p), name="ZenSavePrefs")

    def _restore_window_geometry(self, prefs: UserPreferences) -> None:
        phys_x, phys_y, phys_w, phys_h, _ = get_monitor_physical_work_area(self)
        ctk_scale = get_window_scaling_factor(self)
        work_w = max(320, int(round(phys_w / ctk_scale)))
        work_h = max(240, int(round(phys_h / ctk_scale)))
        min_w, min_h, _, _ = compute_responsive_window_bounds(work_w, work_h)
        self.minsize(min_w, min_h)

        geo = (prefs.window_geometry or "").strip()
        m = _GEOM_RE.match(geo) if geo else None
        if m:
            try:
                raw_w = int(m.group(1))
                raw_h = int(m.group(2))
                clamped_w = max(min_w, min(work_w, raw_w))
                clamped_h = max(min_h, min(work_h, raw_h))
                win_pw = int(round(clamped_w * ctk_scale))
                win_ph = int(round(clamped_h * ctk_scale))
                cx = phys_x + max(0, (phys_w - win_pw) // 2)
                cy = phys_y + max(0, (phys_h - win_ph) // 2)
                self.geometry(f"{clamped_w}x{clamped_h}+{cx}+{cy}")
            except Exception:
                pass
        if prefs.maximized:
            try:
                def _maximize() -> None:
                    if self._closing:
                        return
                    self.update_idletasks()
                    self.state("zoomed")
                    self.theme_manager.apply_win11_titlebar(self)

                self.after(40, _maximize)
            except Exception:
                pass

    def _persist_window_geometry(self) -> None:
        if self.current_prefs is None:
            return
        if self._player_view is not None and self._player_view._fs_helper.active:
            return
        if self.is_app_fullscreen:
            return
        try:
            st = str(self.state()).lower()
            is_zoomed = st == "zoomed"
            self.current_prefs.maximized = is_zoomed
            if not is_zoomed and st == "normal":
                scale = get_window_scaling_factor(self)
                w = int(round(self.winfo_width() / scale))
                h = int(round(self.winfo_height() / scale))
                if w >= 480 and h >= 360:
                    self.current_prefs.window_geometry = f"{w}x{h}"
            self.db.save_preferences(self.current_prefs)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Ekran Gezinmesi (Home, Settings, Player)
    # ------------------------------------------------------------------

    @property
    def is_app_fullscreen(self) -> bool:
        """Uygulama penceresi (F11) ekranı kaplıyorsa True döner."""
        helper = getattr(self, "_app_fs", None)
        return helper is not None and helper.active

    def toggle_app_fullscreen(self) -> None:
        """F11: pencereyi olduğu gibi ekranı kaplatır veya eski boyutuna döndürür.

        Yayın tam ekrandaysa önce yalnızca yayın küçülür.
        """
        if self._closing:
            return
        pv = self._player_view
        if pv is not None and pv._fs_helper.active:
            pv.exit_fullscreen()
            return
        if self._app_fs.active:
            self._app_fs.leave(self)
        else:
            self._persist_window_geometry()
            self._app_fs.enter(self)
        if getattr(pv, "_theater_mode", False):
            pv._apply_pane_visibility()

    def set_chrome_visible(self, topbar_visible: bool) -> None:
        self._topbar_visible = bool(topbar_visible)
        if self._topbar_visible:
            self.topbar.grid(row=0, column=0, sticky="ew")
        else:
            self.topbar.grid_remove()
        self.view_container.grid_configure(row=1, column=0, sticky="nsew")

    def _linked_accounts_signature(self) -> tuple[Any, ...]:
        return tuple(
            (k, acc.platform_user_id, acc.platform_username, acc.display_name, acc.avatar_url, acc.link_method)
            for k, acc in sorted(self.linked_accounts.items())
        )

    def _home_state_signature(
        self, channels: list[ChannelInfo] | None = None
    ) -> tuple[Any, ...]:
        ch_list = self.channels if channels is None else channels
        live_counts: dict[str, int] = {}
        platforms_with_channels: set[str] = set()
        for ch in ch_list:
            plat = (ch.platform or "").strip().lower()
            platforms_with_channels.add(plat)
            if ch.is_live:
                live_counts[plat] = live_counts.get(plat, 0) + 1
        return (
            self.theme_manager.current.id,
            self.language_manager.current_code,
            self._linked_accounts_signature(),
            tuple(sorted(live_counts.items())),
            tuple(sorted(platforms_with_channels)),
        )

    def _settings_state_signature(self) -> tuple[Any, ...]:
        prefs = self.current_prefs
        prefs_sig = (
            (
                bool(prefs.notifications_enabled),
                prefs.quality,
                prefs.scaler,
                bool(prefs.shader_enabled),
                *(prefs.extra.get(key) for key in ("monitor_resolution", "monitor_panel", "upscale_profile")),
            )
            if prefs is not None
            else None
        )
        return (
            self.theme_manager.current.id,
            self.language_manager.current_code,
            prefs_sig,
            self._linked_accounts_signature(),
        )

    def _on_view_container_configure(self, _event: tk.Event) -> None:
        if self._closing:
            return
        pv = getattr(self, "_player_view", None)
        if pv is not None and pv.is_mini_player_active:
            pv.reposition_mini_player()

    def _sync_mini_player_for_view(self, target_view: str) -> None:
        pv = self._player_view
        if pv is None or target_view not in ("home", "settings"):
            return
        if pv.has_active_playback() and not pv.is_mini_player_dismissed:
            was_mini = pv.is_mini_player_active
            pv.enter_mini_player(reset_to_top_left=not was_mini)
            pv.sync_theme()
            pv.lift()
        else:
            if pv.is_mini_player_active:
                pv.exit_mini_player(restore_grid=False, reset_pos=True)
            pv.grid_remove()

    def _hide_all_views(self, next_view: str) -> None:
        keep_mini_surface = (
            next_view in ("home", "settings")
            and self._player_view is not None
            and self._player_view.has_active_playback()
            and not self._player_view.is_mini_player_dismissed
        )
        if self.active_view_name == "player" and next_view != "player" and self._player_view is not None:
            self._player_view.on_view_hidden()

        for view_name, view in (
            ("home", self._home_view),
            ("settings", self._settings_view),
            ("player", self._player_view),
        ):
            if view_name != next_view and view is not None:
                if view_name == "player" and keep_mini_surface:
                    continue
                if view_name == "settings":
                    view.park_view()
                else:
                    view.grid_remove()

    def _change_view(self, target_view: str, change: Callable[[], None]) -> None:
        """Ekranı değiştirir; pencere görünürken eski ekran yenisinin üzerinden yumuşakça silinir."""
        pv = self._player_view
        fullscreen = pv is not None and (pv._fs_helper.active or pv._theater_mode)
        if not self.active_view_name or self.active_view_name == target_view or fullscreen:
            change()
            return
        self.transition.fade(self.view_container, change)

    def show_home(self) -> None:
        self._change_view("home", self._show_home_now)

    def _show_home_now(self) -> None:
        if self.current_user is None:
            self.auth_service.ensure_default_workspace()
        self._hide_all_views("home")
        self.set_chrome_visible(True)
        if self._home_view is None:
            self._home_view = HomeView(self.view_container, self)
            self._home_view.grid(row=0, column=0, sticky="nsew")
            self._last_home_refresh_sig = None
        elif self._home_view.winfo_manager() != "grid" or not self._home_view.winfo_ismapped():
            self._home_view.grid(row=0, column=0, sticky="nsew")
        self._home_view.sync_theme()
        self._home_view.lift()

        self.active_view_name = "home"
        self.active_platform_id = None
        self.topbar.set_navigation_state("home", None)
        self.update_window_title()

        sig = self._home_state_signature()
        if sig != self._last_home_refresh_sig:
            self._last_home_refresh_sig = sig
            self._home_view.refresh_content(self.channels)
        self._sync_mini_player_for_view("home")

    def show_settings(self, tab: str | None = None) -> None:
        self._change_view("settings", lambda: self._show_settings_now(tab))

    def _show_settings_now(self, tab: str | None = None) -> None:
        if self.current_user is None:
            self.auth_service.ensure_default_workspace()
        self._hide_all_views("settings")
        self.set_chrome_visible(True)
        if self._settings_view is None:
            self._settings_view = SettingsView(self.view_container, self)
            self._last_settings_refresh_sig = None
        self._settings_view.show_view()
        self._settings_view.sync_theme()
        self._settings_view.lift()

        self.active_view_name = "settings"
        self.active_platform_id = None
        self.topbar.set_navigation_state("settings", None)
        self.update_window_title()

        sig = self._settings_state_signature()
        if sig != self._last_settings_refresh_sig:
            self._last_settings_refresh_sig = sig
            self._settings_view.refresh_content(self.channels)

        if tab:
            self._settings_view.select_tab(tab)
        self._sync_mini_player_for_view("settings")

    def open_platform(
        self,
        platform_id: str,
        channel: ChannelInfo | None = None,
        vod: VodInfo | None = None,
    ) -> None:
        self._change_view("player", lambda: self._open_platform_now(platform_id, channel=channel, vod=vod))

    def _open_platform_now(
        self,
        platform_id: str,
        channel: ChannelInfo | None = None,
        vod: VodInfo | None = None,
    ) -> None:
        if self.current_user is None:
            self.auth_service.ensure_default_workspace()
        pid = (platform_id or "kick").strip().lower()
        prev_view = self.active_view_name
        self._hide_all_views("player")
        self.set_chrome_visible(True)

        if self._player_view is None:
            self._player_view = PlayerView(self.view_container, self)
            self._player_view.grid(row=0, column=0, sticky="nsew")
        else:
            self._player_view.reset_mini_player_dismissed()
            if self._player_view.is_mini_player_active:
                self._player_view.exit_mini_player(restore_grid=True, reset_pos=True)
            if self._player_view.winfo_manager() != "grid" or not self._player_view.winfo_ismapped():
                self._player_view.grid(row=0, column=0, sticky="nsew")
        self._player_view.sync_theme()
        self._player_view.lift()

        self.active_view_name = "player"
        self.active_platform_id = pid
        self.topbar.set_navigation_state("player", pid)

        if prev_view != "player" or not self._player_view.winfo_ismapped():
            self.update_idletasks()
        self._player_view.set_platform(pid, channel=channel, vod=vod)

        now_m = time.monotonic()
        if (now_m - self._last_tab_sync_ts.get(pid, 0.0)) >= 5.0:
            self._last_tab_sync_ts[pid] = now_m
            self.after(
                60,
                lambda: None if self._closing else self.poller.refresh_now(sync_follows=True),
            )

    def watch_channel(self, channel: ChannelInfo) -> None:
        self.open_platform(channel.platform, channel=channel)

    # ------------------------------------------------------------------
    # Ortak Eylemler: Kanal Yenileme, Manuel Ekleme, OAuth Kurulumu
    # ------------------------------------------------------------------

    def reload_linked_accounts_from_db(self) -> dict[str, LinkedAccount]:
        user = self.current_user
        if user is None:
            self.linked_accounts = {}
        else:
            rows = self.db.list_linked_accounts(user.id)
            self.linked_accounts = {acc.platform.strip().lower(): acc for acc in rows}

        if self._settings_view is not None:
            self._settings_view.refresh_linked_accounts()
        if self._home_view is not None:
            if self.active_view_name == "home":
                sig = self._home_state_signature()
                if sig != self._last_home_refresh_sig:
                    self._last_home_refresh_sig = sig
                    self._home_view.refresh_content(self.channels)
            else:
                self._last_home_refresh_sig = None
        return self.linked_accounts

    def save_linked_account_from_oauth(
        self,
        user_id: int,
        platform_id: str,
        res: OAuthResult,
    ) -> LinkedAccount:
        plat = (platform_id or "").strip().lower()
        prof = res.profile or {}
        tokens = res.tokens or {}
        raw_scopes = tokens.get("scope") or ()
        if isinstance(raw_scopes, str):
            scopes_seq = [s for s in raw_scopes.split() if s]
        elif isinstance(raw_scopes, (list, tuple)):
            scopes_seq = [str(s) for s in raw_scopes]
        else:
            scopes_seq = []

        exp_raw = tokens.get("expires_at")
        expires_at = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
        link_method = str(
            prof.get("link_method") or ("oauth" if tokens.get("access_token") else "username")
        )
        p_uid = str(prof.get("id") or "").strip()
        p_username = str(prof.get("username") or "").strip()
        p_disp = str(prof.get("display_name") or "").strip()
        if not p_username:
            p_username = p_disp or p_uid or plat
        if not p_disp:
            p_disp = p_username

        linked = self.db.upsert_linked_account(
            user_id=user_id,
            platform=plat,
            platform_user_id=p_uid or p_username,
            platform_username=p_username,
            display_name=p_disp,
            access_token=str(tokens.get("access_token") or ""),
            refresh_token=str(tokens.get("refresh_token") or ""),
            expires_at=expires_at,
            scopes=scopes_seq,
            avatar_url=prof.get("avatar_url"),
            link_method=link_method,
        )
        self.db.checkpoint()
        return linked

    def reload_channels_from_db(self) -> list[ChannelInfo]:
        user = self.current_user
        if user is None:
            self.channels = []
        else:
            self.channels = self.db.list_channels(user.id)
            for ch in self.channels:
                self._removed_channel_ts.pop(ch.key.lower(), None)
        self._broadcast_channels_updated(self.channels)
        return self.channels

    def remove_channel(self, channel: ChannelInfo) -> None:
        """Kanalı takip listesinden siler; bildirim tercihi de silinir ve açık listeler hemen güncellenir."""
        user = self.current_user
        if user is None:
            return
        self.db.remove_channel(user.id, channel.platform, channel.channel_slug)
        self.db.checkpoint()
        key = channel.key.lower()
        self._removed_channel_ts[key] = time.monotonic()
        self._drop_muted_channels({key})
        self.reload_channels_from_db()

    def prune_muted_channels(self, platform: str) -> None:
        """Kullanıcının listesini temizlediği platformda artık bulunmayan kanalların tercihlerini siler."""
        prefix = f"{(platform or '').strip().lower()}:"
        known = {ch.key.lower() for ch in self.channels}
        self._drop_muted_channels(
            {key for key in self._muted_channel_keys() if key.startswith(prefix) and key not in known}
        )

    def _muted_channel_keys(self) -> set[str]:
        if self.current_prefs is None:
            return set()
        raw = self.current_prefs.extra.get("muted_notif_channels") or ()
        return {str(k).strip().lower() for k in raw if str(k).strip()}

    def _drop_muted_channels(self, keys: set[str]) -> None:
        muted = self._muted_channel_keys()
        if self.current_prefs is None or not (muted & keys):
            return
        self.current_prefs.extra["muted_notif_channels"] = sorted(muted - keys)
        self.save_user_preferences(self.current_prefs, sync_player=False)

    def trigger_refresh(self, sync_follows: bool = False) -> None:
        if self.current_user is None:
            return
        self.topbar.animate_refresh()
        self.poller.refresh_now(sync_follows=sync_follows)

    def _on_poller_channels_updated(self, channels: list[ChannelInfo]) -> None:
        if self._closing or self.current_user is None:
            return
        # Silme anında yolda olan bir canlılık sonucu, az önce kaldırılan kanalı geri getirmemeli.
        now = time.monotonic()
        self._removed_channel_ts = {k: ts for k, ts in self._removed_channel_ts.items() if now - ts < 8.0}
        self.channels = [ch for ch in channels if ch.key.lower() not in self._removed_channel_ts]
        if self._player_view is not None:
            try:
                self._player_view.stop_refresh_spin()
            except Exception:
                pass
        self._broadcast_channels_updated(self.channels)

    def _broadcast_channels_updated(self, channels: list[ChannelInfo]) -> None:
        """Yeni kanal verisini dağıtır; her bileşen yalnızca kendisinde değişen parçayı çizer."""
        self.topbar.update_channels(channels)
        self._tray.update_channels(channels)
        if self._home_view is not None and self.active_view_name == "home":
            home_sig = self._home_state_signature(channels)
            if home_sig != self._last_home_refresh_sig:
                self._last_home_refresh_sig = home_sig
                self._home_view.refresh_content(channels)
        if self._settings_view is not None:
            self._settings_view.on_channels_updated(channels)
        if self._player_view is not None:
            self._player_view.refresh_channels(channels)

    def _on_channel_went_live(self, channel: ChannelInfo) -> None:
        if self._closing or self.current_user is None:
            return
        if self.current_prefs is not None:
            if not self.current_prefs.notifications_enabled:
                return
            if channel.key.lower() in self._muted_channel_keys():
                return
        prov = self.registry.get(channel.platform)
        plat_name = prov.platform_meta.display_name if prov else channel.platform.capitalize()
        sub_parts = [plat_name]
        if channel.category:
            sub_parts.append(ellipsize(channel.category, 26))
        self.toast.show(
            " • ".join(sub_parts),
            kind="live",
            title=ellipsize(channel.display_name, 22),
            duration_ms=5200,
            platform=channel.platform,
            on_click=lambda ch=channel: self.watch_channel(ch),
        )

    def prompt_add_manual_channel(self, default_platform: str | None = None) -> None:
        if self.current_user is None:
            return
        metas = [p.platform_meta for p in self.registry.all()]
        def_plat = default_platform or self.active_platform_id or (metas[0].id if metas else "twitch")

        def _handle_submit(platform_id: str, raw_input: str) -> tuple[bool, str]:
            user = self.current_user
            if user is None:
                return False, t("error.no_workspace")
            provider = self.registry.get(platform_id)
            slug = provider.normalize_channel(raw_input) if provider else raw_input.strip().lower()
            if not slug or len(slug) < 2:
                return False, t("error.channel_invalid")

            added = self.db.add_manual_channel(
                user_id=user.id,
                platform=platform_id,
                channel_slug=slug,
                display_name=slug,
                source="manual",
            )
            self.reload_channels_from_db()
            self.trigger_refresh(sync_follows=False)
            self.toast.show(f"@{added.channel_slug} — {t('toast.channel_added', name=added.channel_slug)}", kind="success")
            return True, ""

        ManualChannelDialog(
            self,
            theme_manager=self.theme_manager,
            platforms=metas,
            default_platform=def_plat,
            on_submit=_handle_submit,
        )

    def get_kick_session_token(self) -> str:
        """Aktif çalışma alanı için şifreli Kick oturum jetonunu (session_token) çözer."""
        if self.current_user is None:
            return ""
        raw = self.db.get_app_state(f"kick_session_token_user_{self.current_user.id}")
        if not raw:
            return ""
        try:
            return (unprotect_secret(raw) or "").strip()
        except Exception:
            return ""

    def save_kick_session_token(self, token: str) -> None:
        """Aktif çalışma alanı için Kick oturum jetonunu şifreleyerek veritabanına kaydeder."""
        if self.current_user is None:
            return
        tok = (token or "").strip().strip('"').strip("'")
        if tok.startswith("session_token="):
            tok = tok[len("session_token=") :].strip()
        if not tok:
            self.clear_kick_session_token()
            return
        self.db.set_app_state(
            f"kick_session_token_user_{self.current_user.id}",
            protect_secret(tok),
        )
        self.db.checkpoint()
        if self._player_view is not None:
            self._player_view.on_chat_session_token_changed("kick")

    def clear_kick_session_token(self) -> None:
        """Kayıtlı Kick oturum jetonunu siler."""
        if self.current_user is None:
            return
        self.db.delete_app_state(f"kick_session_token_user_{self.current_user.id}")
        self.db.checkpoint()
        if self._player_view is not None:
            self._player_view.on_chat_session_token_changed("kick")

    def open_kick_follow_import(self) -> None:
        """Kick takip listesini tarayıcı üzerinden içe aktarma penceresini açar."""
        if self.current_user is None:
            return
        KickFollowImportDialog(
            self,
            theme_manager=self.theme_manager,
            on_import=self._apply_kick_follow_import,
        )

    def _apply_kick_follow_import(
        self,
        entries: list[dict[str, str]],
        replace_existing: bool,
    ) -> None:
        user = self.current_user
        if user is None or not entries:
            return
        if replace_existing:
            self.db.clear_platform_channels(user.id, "kick")

        for item in entries:
            self.db.add_manual_channel(
                user_id=user.id,
                platform="kick",
                channel_slug=item["slug"],
                display_name=item.get("display_name") or item["slug"],
                avatar_url=item.get("avatar_url") or None,
                source="manual",
            )

        self.db.checkpoint()
        self.reload_channels_from_db()
        if replace_existing:
            self.prune_muted_channels("kick")
        self.trigger_refresh(sync_follows=True)
        self.toast.show(
            t("toast.imported", count=len(entries), platform="Kick"),
            kind="success",
            duration_ms=4200,
        )

    def get_twitch_session_token(self) -> str:
        """Aktif çalışma alanı için şifreli Twitch oturum jetonunu (auth-token) çözer."""
        if self.current_user is None:
            return ""
        raw = self.db.get_app_state(f"twitch_session_token_user_{self.current_user.id}")
        if not raw:
            return ""
        try:
            return (unprotect_secret(raw) or "").strip()
        except Exception:
            return ""

    def save_twitch_session_token(self, token: str) -> None:
        """Aktif çalışma alanı için Twitch oturum jetonunu şifreleyerek veritabanına kaydeder."""
        if self.current_user is None:
            return
        tok = (token or "").strip().strip('"').strip("'")
        low = tok.lower()
        for prefix in ("auth-token=", "oauth:", "oauth ", "bearer "):
            if low.startswith(prefix):
                tok = tok[len(prefix):].strip().strip('"').strip("'")
                low = tok.lower()
        if not tok:
            self.clear_twitch_session_token()
            return
        self.db.set_app_state(
            f"twitch_session_token_user_{self.current_user.id}",
            protect_secret(tok),
        )
        self.db.checkpoint()
        if self._player_view is not None:
            self._player_view.on_chat_session_token_changed("twitch")

    def clear_twitch_session_token(self) -> None:
        """Kayıtlı Twitch oturum jetonunu siler."""
        if self.current_user is None:
            return
        self.db.delete_app_state(f"twitch_session_token_user_{self.current_user.id}")
        self.db.checkpoint()
        if self._player_view is not None:
            self._player_view.on_chat_session_token_changed("twitch")

    def disconnect_platform_account(self, platform: str) -> bool:
        """Platforma ait oturum jetonunu ve varsa OAuth bağlı hesap kaydını kaldırır."""
        plat = (platform or "").strip().lower()
        if self.current_user is None or not plat:
            return False
        if plat == "kick":
            self.clear_kick_session_token()
        elif plat == "twitch":
            self.clear_twitch_session_token()
        removed = self.auth_service.disconnect_linked_account(self.current_user.id, plat)
        self.linked_accounts.pop(plat, None)
        self.db.checkpoint()
        if self._player_view is not None:
            self._player_view.on_chat_session_token_changed(plat)
        return removed

    def open_twitch_follow_import(self) -> None:
        """Twitch takip listesini tarayıcı üzerinden içe aktarma penceresini açar."""
        if self.current_user is None:
            return
        TwitchFollowImportDialog(
            self,
            theme_manager=self.theme_manager,
            on_import=self._apply_twitch_follow_import,
        )

    def _apply_twitch_follow_import(
        self,
        entries: list[dict[str, str]],
        replace_existing: bool,
    ) -> None:
        user = self.current_user
        if user is None or not entries:
            return
        if replace_existing:
            self.db.clear_platform_channels(user.id, "twitch")

        for item in entries:
            self.db.add_manual_channel(
                user_id=user.id,
                platform="twitch",
                channel_slug=item["slug"],
                display_name=item.get("display_name") or item["slug"],
                avatar_url=item.get("avatar_url") or None,
                source="manual",
            )

        self.db.checkpoint()
        self.reload_channels_from_db()
        if replace_existing:
            self.prune_muted_channels("twitch")
        self.trigger_refresh(sync_follows=True)
        self.toast.show(
            t("toast.imported", count=len(entries), platform="Twitch"),
            kind="success",
            duration_ms=4200,
        )

    def open_oauth_setup(
        self,
        provider_key: str,
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        if is_public_release():
            self.toast.show(
                t("toast.oauth_disabled"),
                kind="info",
            )
            return

        def _after_saved() -> None:
            self.toast.show(t("toast.oauth_saved"), kind="success")
            if on_saved is not None:
                on_saved()

        OAuthSetupDialog(
            self,
            theme_manager=self.theme_manager,
            provider_key=provider_key,
            on_saved=_after_saved,
        )

    def _on_global_keypress(self, event: tk.Event) -> None:
        if event.keysym == "F11":
            self.toggle_app_fullscreen()
            return
        if event.keysym == "Escape" and self.active_view_name != "player" and self.is_app_fullscreen:
            self.toggle_app_fullscreen()
            return
        if self.active_view_name == "player" and self._player_view is not None:
            self._player_view.handle_keypress(event)

    def _on_window_focus_in(self, event: tk.Event) -> None:
        if event.widget is not self or self._closing or self.current_user is None:
            return
        now_m = time.monotonic()
        if (now_m - self._last_focus_sync_ts) >= 20.0:
            self._last_focus_sync_ts = now_m
            self.poller.refresh_now(sync_follows=True)

    # ------------------------------------------------------------------
    # Sistem Tepsisi, Yerel Masaüstü Bildirimleri & Güvenli Kapanış
    # ------------------------------------------------------------------

    def is_minimize_to_tray_enabled(self) -> bool:
        prefs = self.current_prefs
        return bool(prefs is not None and prefs.extra.get("minimize_to_tray", False))

    def _sync_tray_state(self) -> None:
        if self._closing:
            return
        if self.current_user is not None and (self.is_minimize_to_tray_enabled() or self._tray_minimized):
            self._tray.update_channels(self.channels)
            self._tray.start()
        elif not self._tray_minimized:
            self._tray.stop()

    def _send_desktop_notification(self, title: str, message: str, kind: str = "info") -> bool:
        if self._tray.is_running:
            if self._tray.notify(title, message, kind=kind):
                return True
        return send_windows_desktop_notification(title, message, kind=kind)

    def minimize_to_tray(self) -> None:
        """Pencereyi kapatmadan sistem tepsisine küçültür."""
        if self._closing:
            return
        self._persist_window_geometry()
        if self._player_view is not None:
            self._player_view.on_view_hidden()
            if self._player_view.player is not None:
                try:
                    self._player_view.player.throttle_for_background(True)
                except Exception:
                    pass
            if not self._player_view._keep_bg_streams_playing():
                active_tab = next(
                    (
                        t
                        for t in self._player_view._stream_tabs
                        if t.tab_id == self._player_view._active_tab_id
                    ),
                    None,
                )
                if active_tab is not None:
                    self._player_view._pause_live_tab_proxy(active_tab)
        try:
            self.toast.clear_all()
        except Exception:
            pass
        self._tray.update_channels(self.channels)
        if not self._tray.start():
            try:
                self.iconify()
            except Exception:
                pass
            return
        self._tray_minimized = True
        try:
            self.withdraw()
        except Exception:
            pass
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self._tray.notify(
                APP_NAME,
                t("tray.background_hint"),
            )

    def restore_from_tray(self) -> None:
        """Sistem tepsisinden ana pencereyi geri yükler ve etkinleştirir."""
        if self._closing:
            return
        self._tray_minimized = False
        try:
            self.deiconify()
            if str(self.state()).lower() in ("iconic", "withdrawn"):
                self.state("normal")
            self.lift()
            self.focus_force()
            self.theme_manager.apply_win11_titlebar(self)
            self._app_fs.reapply_bounds(self)
        except Exception:
            pass
        if (
            self.active_view_name == "player"
            and self._player_view is not None
            and self._player_view.player is not None
        ):
            active_tab = next(
                (
                    t
                    for t in self._player_view._stream_tabs
                    if t.tab_id == self._player_view._active_tab_id
                ),
                None,
            )
            if active_tab is not None:
                self._player_view._resume_live_tab_proxy(active_tab)
            try:
                self._player_view.player.throttle_for_background(False)
                if self.current_prefs is not None:
                    self._player_view.player.set_mute(self.current_prefs.muted)
            except Exception:
                pass
        if not self.is_minimize_to_tray_enabled():
            self._tray.stop()

    def _tray_watch_channel(self, channel: ChannelInfo) -> None:
        self.restore_from_tray()
        self.watch_channel(channel)

    def on_close(self, force_quit: bool = False) -> None:
        """Pencere boyutunu ve VOD konumunu kaydeder; tepsi etkinse küçültür veya tamamen kapatır."""
        if self._closing:
            return
        if not force_quit and self.current_user is not None and self.is_minimize_to_tray_enabled():
            self.minimize_to_tray()
            return
        self._closing = True
        self._tk_background_sync.cancel()
        self.updates.dispose()
        self._tray_minimized = False
        try:
            self._tray.stop()
        except Exception:
            pass

        if self._ui_drain_after_id:
            try:
                self.after_cancel(self._ui_drain_after_id)
            except Exception:
                pass
            self._ui_drain_after_id = None

        if self._theme_unsub:
            try:
                self._theme_unsub()
            except Exception:
                pass
            self._theme_unsub = None

        self._persist_window_geometry()

        try:
            self.toast.dispose()
        except Exception:
            pass

        try:
            self._bg_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

        try:
            self.poller.stop(timeout=2.0)
        except Exception:
            pass

        if self._player_view is not None:
            try:
                self._player_view.shutdown()
            except Exception:
                pass

        try:
            self.registry.close_all()
        except Exception:
            pass

        try:
            from core.proxy import terminate_all_streamlink_processes

            terminate_all_streamlink_processes()
        except Exception:
            pass

        try:
            from core.player import close_mpv_log

            close_mpv_log()
        except Exception:
            pass

        try:
            get_media_cache().close()
        except Exception:
            pass

        try:
            self.db.close()
        except Exception:
            pass

        try:
            self._close_ui_wakeup()
        except Exception:
            pass

        try:
            self.destroy()
        except Exception:
            pass
