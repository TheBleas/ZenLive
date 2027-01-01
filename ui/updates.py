"""Uygulama içi güncelleme: arka plan denetimi, bildirim ve ilerlemeyi gösteren pencere."""

from __future__ import annotations

import logging
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from core import updater
from core.config import APP_VERSION
from core.display import get_window_scaling_factor
from core.i18n import get_language, t
from core.updater import ReleaseInfo, UpdateCancelled, UpdateError
from ui.widgets import (
    BTN_RADIUS,
    FONT_FAMILY,
    apply_hover_border,
    apply_window_icon,
    center_toplevel,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["UpdateController", "UpdateDialog"]

_FIRST_CHECK_MS = 8_000
_CHECK_EVERY_MS = 6 * 60 * 60 * 1000
_TOAST_RETRY_MS = 60_000
_CLOSE_DELAY_MS = 900
_PENDING_KEY = "pending_update_version"
_log = logging.getLogger(__name__)


class UpdateController:
    """Güncelleme durumunu tutar ve ana iş parçacığında dinleyicilere bildirir.

    ``status``: idle, checking, latest, available, downloading, installing veya error.
    """

    def __init__(self, app: "ZenLiveApp") -> None:
        self.app = app
        self.status: str = "idle"
        self.release: ReleaseInfo | None = None
        self.error_code: str = ""
        self.done_bytes: int = 0
        self.can_install: bool = updater.find_install_scope() is not None
        self._listeners: list[Callable[[], None]] = []
        self._cancel = threading.Event()
        self._timer: str | None = None
        self._toast_timer: str | None = None
        self._announced: str = ""
        self._dialog: UpdateDialog | None = None
        self._disposed: bool = False

    # ------------------------------------------------------------------
    # Yaşam döngüsü ve dinleyiciler
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Önceki güncellemenin sonucunu bildirir; paketli sürümde düzenli denetimi başlatır."""
        self._report_previous_update()
        if updater.is_managed_build():
            self._timer = self.app.after(_FIRST_CHECK_MS, self._auto_check)

    def dispose(self) -> None:
        self._disposed = True
        self._cancel.set()
        self._listeners.clear()
        for job in (self._timer, self._toast_timer):
            if job is not None:
                try:
                    self.app.after_cancel(job)
                except Exception:
                    pass
        self._timer = self._toast_timer = None

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(listener)

        def _unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _unsubscribe

    def _set_status(self, status: str, error_code: str = "") -> None:
        self.status = status
        self.error_code = error_code
        self._notify()

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except tk.TclError:
                continue

    def _run(self, work: Callable[[], None], name: str) -> None:
        # Ortak havuz kapanışta işin bitmesini bekletir; indirme uygulamanın kapanmasını geciktirmemeli
        threading.Thread(target=work, daemon=True, name=name).start()

    def _report_previous_update(self) -> None:
        pending = self.app.db.get_app_state(_PENDING_KEY)
        if not pending:
            return
        self.app.db.set_app_state(_PENDING_KEY, "")
        failed = updater.is_newer(pending)
        self.app.after(
            1200,
            lambda: None
            if self._disposed
            else self.app.toast.show(
                t("update.failed" if failed else "update.done", version=pending),
                kind="warning" if failed else "success",
                duration_ms=7000,
            ),
        )
        if not failed:
            self._run(updater.clean_leftovers, "ZenUpdateClean")

    # ------------------------------------------------------------------
    # Denetim
    # ------------------------------------------------------------------

    @property
    def has_update(self) -> bool:
        return self.release is not None

    @property
    def is_busy(self) -> bool:
        return self.status in ("checking", "downloading", "installing")

    def _auto_check(self) -> None:
        self._timer = self.app.after(_CHECK_EVERY_MS, self._auto_check)
        prefs = self.app.current_prefs
        if prefs is None or prefs.extra.get("auto_update_check", True):
            self.check(manual=False)

    def check(self, *, manual: bool = True) -> None:
        if self._disposed or self.is_busy:
            return
        self._set_status("checking")

        def _work() -> None:
            try:
                release, code = updater.fetch_latest_release(), ""
            except UpdateError as exc:
                _log.info("Güncelleme denetlenemedi: %s", exc)
                release, code = None, exc.code
            except Exception:
                # Yakalanmayan hata durumu "denetleniyor"da bırakır ve yeni denemeyi engeller
                _log.exception("Güncelleme denetiminde beklenmeyen hata")
                release, code = None, "check"
            self.app.call_ui(lambda: self._on_checked(release, code, manual))

        self._run(_work, "ZenUpdateCheck")

    def _on_checked(self, release: ReleaseInfo | None, code: str, manual: bool) -> None:
        if self._disposed:
            return
        if code:
            # Ağ yokken otomatik denetim sessiz kalır ve daha önce bulunan sürümü unutmaz
            if manual:
                self._set_status("error", code)
            else:
                self._set_status("available" if self.has_update else "idle")
            return
        if release is None or not updater.is_newer(release.version):
            self.release = None
            self._set_status("latest")
            return
        self.release = release
        self._set_status("available")
        if manual:
            self.open_dialog()
        else:
            self._announce()

    def _announce(self) -> None:
        """Her sürümü çalışma başına bir kez bildirir; tam ekran izlemeyi bölmez."""
        self._toast_timer = None
        release = self.release
        if self._disposed or release is None or release.version == self._announced or self._dialog_open():
            return
        player = self.app._player_view
        if self.app.is_app_fullscreen or (player is not None and player._fs_helper.active):
            self._toast_timer = self.app.after(_TOAST_RETRY_MS, self._announce)
            return
        self._announced = release.version
        self.app.toast.show(
            t("update.toast"),
            title=t("update.available", version=release.version),
            kind="info",
            duration_ms=12_000,
            on_click=self.open_dialog,
        )

    # ------------------------------------------------------------------
    # Pencere, indirme ve kurulum
    # ------------------------------------------------------------------

    def _dialog_open(self) -> bool:
        return self._dialog is not None and bool(self._dialog.winfo_exists())

    def open_dialog(self) -> None:
        if self._disposed or self.release is None:
            return
        if self._dialog_open():
            self._dialog.lift()
            self._dialog.focus_force()
            return
        self._dialog = UpdateDialog(self.app, self)

    def open_release_page(self) -> None:
        if self.release is not None:
            webbrowser.open(self.release.page_url)

    def install(self) -> None:
        release = self.release
        if self._disposed or release is None or self.is_busy:
            return
        self._cancel.clear()
        self.done_bytes = 0
        self._set_status("downloading")
        last_step = -1

        def _progress(done: int, total: int) -> None:
            nonlocal last_step
            step = done * 200 // total
            if step != last_step:
                last_step = step
                self.app.call_ui(lambda: self._on_progress(done))

        def _work() -> None:
            path, code = "", ""
            try:
                path = updater.download_release(release, _progress, self._cancel)
            except UpdateCancelled:
                code = "cancelled"
            except UpdateError as exc:
                _log.warning("Güncelleme indirilemedi: %s", exc)
                code = exc.code
            except Exception:
                _log.exception("Güncelleme indirilirken beklenmeyen hata")
                code = "download"
            self.app.call_ui(lambda: self._on_downloaded(release, path, code))

        self._run(_work, "ZenUpdateDownload")

    def cancel(self) -> None:
        if self.status == "downloading":
            self._cancel.set()

    def _on_progress(self, done: int) -> None:
        if self.status == "downloading":
            self.done_bytes = done
            self._notify()

    def _on_downloaded(self, release: ReleaseInfo, path: str, code: str) -> None:
        if self._disposed:
            return
        if code == "cancelled" or self._cancel.is_set():
            self._set_status("available")
            return
        if code:
            self._set_status("error", code)
            return
        self._set_status("installing")
        # Kapanış iletisi ekrana çizilsin diye kurulum kısa bir aradan sonra başlar
        self.app.after(_CLOSE_DELAY_MS, lambda: self._launch(release, path))

    def _launch(self, release: ReleaseInfo, path: str) -> None:
        if self._disposed:
            return
        scope = updater.find_install_scope()
        try:
            if scope is None:
                raise UpdateError("launch", "kurulum kaydı bulunamadı")
            self.app.db.set_app_state(_PENDING_KEY, release.version)
            updater.launch_installer(path, release, scope, turkish=get_language() == "tr")
        except UpdateError as exc:
            _log.warning("Güncelleme kurulumu başlatılamadı: %s", exc)
            self.app.db.set_app_state(_PENDING_KEY, "")
            self._set_status("error", exc.code)
            return
        self.app.on_close(force_quit=True)


class UpdateDialog(ctk.CTkToplevel):
    """Yeni sürümü tanıtır; indirmeyi başlatır, ilerlemeyi ve hatayı aynı pencerede gösterir."""

    _WIDTH = 480
    _WRAP = 400

    def __init__(self, master: Any, controller: UpdateController) -> None:
        super().__init__(master)
        self.controller = controller
        self.theme_manager = master.theme_manager
        p = self.theme_manager.current

        self.withdraw()
        self.title(t("update.title"))
        self.resizable(False, False)
        self.transient(master)
        apply_window_icon(self)
        self.configure(fg_color=p.bg)
        self.theme_manager.apply_win11_titlebar(self)

        self._card = ctk.CTkFrame(self, fg_color=p.card, border_color=p.border, border_width=1, corner_radius=14)
        self._card.pack(fill="both", expand=True, padx=16, pady=16)
        version = controller.release.version if controller.release else ""
        self.title_lbl = ctk.CTkLabel(
            self._card,
            text=t("update.available", version=version),
            anchor="w",
            justify="left",
            wraplength=self._WRAP,
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=17, weight="bold"),
        )
        self.title_lbl.pack(fill="x", padx=22, pady=(18, 6))
        self.body_lbl = ctk.CTkLabel(
            self._card,
            text=t("update.body" if controller.can_install else "update.body_manual", current=APP_VERSION),
            anchor="w",
            justify="left",
            wraplength=self._WRAP,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13),
        )
        self.body_lbl.pack(fill="x", padx=22, pady=(0, 12))

        # İlerleme alanının yeri baştan ayrılır; indirme başlayınca pencere zıplamaz
        self.progress_area = ctk.CTkFrame(self._card, fg_color="transparent", height=62)
        self.progress_area.pack(fill="x", padx=22)
        self.progress_area.pack_propagate(False)
        self.bar = ctk.CTkProgressBar(
            self.progress_area, height=6, corner_radius=3, fg_color=p.surface_alt, progress_color=p.accent
        )
        self.bar.set(0)
        self.status_lbl = ctk.CTkLabel(
            self.progress_area,
            text="",
            anchor="nw",
            justify="left",
            wraplength=self._WRAP,
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.status_lbl.pack(side="bottom", fill="both", expand=True)

        footer = ctk.CTkFrame(self._card, fg_color="transparent")
        footer.pack(fill="x", side="bottom", padx=22, pady=(8, 18))
        self.later_btn = self._button(footer, t("update.later"), self.close, width=104)
        self.later_btn.pack(side="left")
        self.notes_btn = self._button(footer, t("update.notes"), controller.open_release_page, width=104)
        self.notes_btn.pack(side="left", padx=(8, 0))
        self.main_btn = self._button(footer, "", self._on_main, width=150, primary=True)
        self.main_btn.pack(side="right")

        self._unsub = controller.subscribe(self.refresh)
        self.refresh()
        self.update_idletasks()
        height = int(round(self._card.winfo_reqheight() / get_window_scaling_factor(self))) + 32
        center_toplevel(self, master, self._WIDTH, height)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        self.deiconify()
        self.after(30, self._focus_modal)

    def _button(
        self, master: Any, text: str, command: Callable[[], None], *, width: int, primary: bool = False
    ) -> ctk.CTkButton:
        p = self.theme_manager.current
        button = ctk.CTkButton(
            master,
            text=text,
            width=width,
            height=40,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color=p.accent if primary else p.surface_alt,
            hover_color=p.accent_hover if primary else p.card_hover,
            text_color=p.accent_fg if primary else p.text_primary,
            text_color_disabled=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
            command=command,
        )
        apply_hover_border(button, self.theme_manager)
        return button

    @property
    def _needs_page(self) -> bool:
        ctl = self.controller
        return not ctl.can_install or (ctl.status == "error" and ctl.error_code == "launch")

    def refresh(self) -> None:
        """Denetleyicinin durumunu düğmelere, çubuğa ve durum satırına yansıtır."""
        if not self.winfo_exists():
            return
        ctl, p = self.controller, self.theme_manager.current
        busy = ctl.status in ("downloading", "installing")
        text, color = "", p.text_secondary
        if ctl.status == "downloading" and ctl.release is not None:
            mb = 1024 * 1024
            text = t("update.downloading", done=ctl.done_bytes // mb, total=round(ctl.release.size / mb))
            self.bar.set(ctl.done_bytes / ctl.release.size)
        elif ctl.status == "installing":
            text = t("update.installing")
            self.bar.set(1)
        elif ctl.status == "error":
            text, color = t(f"update.error_{ctl.error_code}"), p.danger
        self.status_lbl.configure(text=text, text_color=color)

        if busy and not self.bar.winfo_manager():
            self.bar.pack(side="top", fill="x", pady=(6, 6))
        elif not busy and self.bar.winfo_manager():
            self.bar.pack_forget()

        if self._needs_page:
            main_text = t("update.open_page")
        else:
            main_text = t("common.try_again" if ctl.status == "error" else "update.now")
        self.main_btn.configure(
            text=main_text,
            state="disabled" if busy else "normal",
            fg_color=p.surface_alt if busy else p.accent,
            text_color_disabled=p.text_muted,
        )
        self.later_btn.configure(
            text=t("common.cancel" if ctl.status == "downloading" else "update.later"),
            state="disabled" if ctl.status == "installing" else "normal",
        )

    def _on_main(self) -> None:
        if self._needs_page:
            self.controller.open_release_page()
            self.close()
        else:
            self.controller.install()

    def close(self) -> None:
        """Pencereyi kapatır; indirme sürüyorsa iptal eder. Kurulum başladıysa kapanmaz."""
        if self.controller.status == "installing":
            return
        self.controller.cancel()
        self.destroy()

    def destroy(self) -> None:
        unsub, self._unsub = getattr(self, "_unsub", None), None
        if unsub is not None:
            unsub()
        super().destroy()

    def _focus_modal(self) -> None:
        try:
            if self.winfo_exists():
                self.grab_set()
                self.main_btn.focus_set()
        except tk.TclError:
            pass
