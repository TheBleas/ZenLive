"""ZenLive masaüstü yayın ve FSRCNNX ölçekleme istemcisi ana giriş noktası (python main.py)."""

from __future__ import annotations

import ctypes
import logging
import os
import sys

# Başka bir çalışma dizininden çağrıldığında bile paket kökünün bulunmasını sağla
_ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)


def _enable_windows_dpi_and_appid() -> None:
    """Windows Per-Monitor v2/v1 DPI farkındalığını ve görev çubuğu AppUserModelID'sini etkinleştirir."""
    if sys.platform != "win32":
        return

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "ZenLive.Desktop.StreamingClient"
        )
    except Exception:
        pass

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        set_ctx = ctypes.windll.user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = ctypes.c_bool
        if set_ctx(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass

    for level in (2, 1):
        try:
            res = ctypes.windll.shcore.SetProcessDpiAwareness(level)
            if res in (0, -2147024891):  # S_OK veya E_ACCESSDENIED (zaten ayarlı)
                return
        except Exception:
            continue

    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _configure_logging() -> None:
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _acquire_single_instance_mutex(
    name: str = "Local\\ZenLive_SingleInstance_Mutex",
) -> tuple[int | None, bool]:
    """Aynı anda yalnızca tek ZenLive örneğinin çalışması için Windows Mutex alır."""
    if sys.platform != "win32":
        return None, False
    try:
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.GetLastError.argtypes = []
        k32.GetLastError.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        handle = k32.CreateMutexW(None, False, name)
        err = int(k32.GetLastError())
        if not handle:
            return None, False
        # ERROR_ALREADY_EXISTS = 183
        if err == 183:
            k32.CloseHandle(handle)
            return None, True
        return int(handle), False
    except Exception:
        return None, False


def _release_single_instance_mutex(handle: int | None) -> None:
    if sys.platform != "win32" or not handle:
        return
    try:
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        k32.CloseHandle(wintypes.HANDLE(handle))
    except Exception:
        pass


def main() -> int:
    _configure_logging()
    mutex_handle, already_running = _acquire_single_instance_mutex()
    if already_running:
        logging.getLogger(__name__).warning("ZenLive zaten çalışıyor; ikinci kopya kapatılıyor.")
        return 0
    try:
        _enable_windows_dpi_and_appid()

        # libmpv DLL kancası ve .env ortamı UI/mpv içe aktarımından ÖNCE hazırlanır
        from core.config import ASSETS_DIR, load_env, setup_libmpv

        setup_libmpv()
        load_env()

        try:
            from assets.logo_assets import ensure_app_icons

            ensure_app_icons(ASSETS_DIR)
        except Exception as exc:
            logging.getLogger(__name__).warning("Uygulama simgeleri oluşturulamadı: %s", exc)

        from ui.app import ZenLiveApp

        app = ZenLiveApp()
        app.mainloop()
        return 0
    finally:
        _release_single_instance_mutex(mutex_handle)


def _report_fatal_error(exc: BaseException) -> None:
    """pythonw.exe ile açılışta sessiz çökme olmaması için hatayı dosyaya yazar ve uyarı gösterir."""
    import tempfile
    import traceback

    try:
        from core.config import CRASH_LOG_PATH

        log_path = CRASH_LOG_PATH
    except Exception:
        base = (os.environ.get("LOCALAPPDATA") or "").strip() or tempfile.gettempdir()
        log_path = os.path.join(base, "ZenLive", "zenlive_crash.log")

    tb = traceback.format_exc()
    try:
        log_dir = os.path.dirname(os.path.abspath(log_path))
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(tb)
    except Exception:
        pass

    try:
        import tkinter as tk
        from tkinter import messagebox

        from core.i18n import t

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            t("startup.error_title"),
            t("startup.error_body", error=exc, path=log_path),
        )
        root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        _report_fatal_error(exc)
        raise SystemExit(1)
