"""Streamlink yerel HTTP vekil sunucusu ve paralel HLS VOD ön indirme proxy'si."""

from __future__ import annotations

import ctypes
import hmac
import http.client
import ipaddress
import json
import logging
import queue
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from core.config import NO_WINDOW, USER_AGENT, WINGET_STREAMLINK_CMD, find_streamlink
from core.error_text import StreamUnavailableText
from core.i18n import t

_log = logging.getLogger(__name__)

VOD_PREFETCH_COUNT: int = 6
VOD_CACHE_LIMIT: int = 24
VOD_MAX_SEGMENT_BYTES: int = 64 * 1024 * 1024
VOD_MAX_PLAYLIST_BYTES: int = 5 * 1024 * 1024
VOD_CACHE_MAX_BYTES: int = 100 * 1024 * 1024
_VOD_DEFAULT_REQUEST_TIMEOUT: float = 30.0
_LIVE_PREBUFFER_MAX_BYTES: int = 512 * 1024
_LIVE_MAX_AUTO_RESTARTS: int = 3
_MAX_REDIRECTS: int = 5
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fc00::/7"),
)


class VodUrlBlockedError(ValueError):
    """Engellenen şema, özel/loopback IP veya geçersiz hedef adres hatası."""


class VodPayloadTooLargeError(OSError):
    """Uzak sunucu yanıtının izin verilen boyut sınırını aşması hatası."""
_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")
_AD_PATH_RE = re.compile(r"/(?:segment|ads?|adbreak|bumper)/", re.IGNORECASE)
_QUALITY_RE = re.compile(r"(\d{3,4})p(\d+)?")
_RES_RE = re.compile(r"RESOLUTION=\d+x(\d+)", re.IGNORECASE)
_FPS_RE = re.compile(r"FRAME-RATE=([\d.]+)", re.IGNORECASE)
_BW_RE = re.compile(r"BANDWIDTH=(\d+)", re.IGNORECASE)
_URI_ATTR_RE = re.compile(r'(?<![A-Za-z0-9_-])URI=(?:"([^"]*)"|([^,\s]+))', re.IGNORECASE)
_AUDIO_ATTR_RE = re.compile(r'AUDIO="([^"]+)"')
_STRIP_ATTR_RE = re.compile(r',?(?:SUBTITLES|VIDEO)="[^"]*"')
_WH_RES_RE = re.compile(r"RESOLUTION=(\d+)x(\d+)", re.IGNORECASE)

_thread_local = threading.local()
_SHARED_SSL_CONTEXT = ssl.create_default_context()
_HTTP_POOL_MAX_SIZE = 8
_HTTP_POOL_TTL_SEC = 60.0
_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: set[subprocess.Popen[Any]] = set()
_STREAMLINK_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?#]+)\?[^\s\"'<>#]*")


def _redact_streamlink_line(line: str) -> str:
    return _STREAMLINK_URL_QUERY_RE.sub(r"\1", (line or "").strip())


def _log_streamlink_stderr_tail(
    context: str,
    lines: Sequence[str],
    *,
    max_lines: int = 12,
) -> list[str]:
    """Streamlink stderr son satırlarını sorgu dizelerini gizleyerek günlüğe yazar."""
    cleaned = [_redact_streamlink_line(ln) for ln in lines if (ln or "").strip()]
    tail = cleaned[-max(1, int(max_lines)):]
    if not tail:
        return []
    _log.warning("Streamlink (%s) son stderr satırları: %s", context, " | ".join(tail))
    try:
        from core.player import write_mpv_log

        for ln in tail:
            write_mpv_log(f"[streamlink] {context}: {ln}")
    except Exception:
        pass
    return tail


_JOB_LOCK = threading.Lock()
_CHILD_JOB_HANDLE: int | None = None


def terminate_all_streamlink_processes() -> None:
    """Uygulama kapanırken takip edilen tüm aktif streamlink süreçlerini sonlandırır."""
    with _ACTIVE_PROC_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        _terminate_process(proc)


def _create_kill_on_close_job() -> int | None:
    """Windows'ta Job handle kapanınca bağlı alt süreçleri sonlandıran Job Object oluşturur."""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000, JobObjectExtendedLimitInformation = 9
        info.BasicLimitInformation.LimitFlags = 0x2000
        ok = k32.SetInformationJobObject(
            job,
            9,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            k32.CloseHandle(job)
            return None
        return int(job)
    except Exception as exc:
        _log.debug("Windows Job Object oluşturulamadı: %s", exc)
        return None


def _assign_process_to_job(job_handle: int | None, proc_handle: int | None) -> bool:
    """Verilen alt süreç tanıtıcısını Windows Job Object içine atar."""
    if sys.platform != "win32" or not job_handle or not proc_handle:
        return False
    try:
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        return bool(k32.AssignProcessToJobObject(wintypes.HANDLE(job_handle), wintypes.HANDLE(proc_handle)))
    except Exception as exc:
        _log.debug("Süreç Job Object'e atanamadı: %s", exc)
        return False


def _get_child_job_handle() -> int | None:
    """Uygulama boyunca açık tutulan ortak Streamlink Job Object tanıtıcısını döner."""
    global _CHILD_JOB_HANDLE
    if sys.platform != "win32":
        return None
    if _CHILD_JOB_HANDLE is not None:
        return _CHILD_JOB_HANDLE
    with _JOB_LOCK:
        if _CHILD_JOB_HANDLE is None:
            _CHILD_JOB_HANDLE = _create_kill_on_close_job()
        return _CHILD_JOB_HANDLE


def _assign_to_child_job(proc: Any) -> bool:
    """Popen nesnesinin sürecini uygulama-ömrü Job Object'ine ekler."""
    handle = getattr(proc, "_handle", None)
    if not handle:
        return False
    job = _get_child_job_handle()
    return _assign_process_to_job(job, int(handle))


def _terminate_process(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    try:
        proc.kill()
    except OSError as exc:
        _log.debug("Alt süreç sonlandırma (kill) hatası: %s", exc)
    for pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
        if pipe is not None:
            try:
                pipe.close()
            except OSError as exc:
                _log.debug("Alt süreç pipe kapatma hatası: %s", exc)
    try:
        proc.wait(timeout=2.0)
    except (subprocess.TimeoutExpired, OSError) as exc:
        _log.debug("Alt süreç bekleme hatası: %s", exc)


_STREAM_QUALITY_RE = re.compile(r"^[A-Za-z0-9_,+.-]+$")


def _validate_stream_url(url: str) -> str:
    """Streamlink'e iletilecek yayın adresinin şema, sunucu adı ve kontrol karakteri güvenliğini doğrular."""
    cleaned = (url or "").strip()
    if not cleaned or cleaned.startswith("-") or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("Geçersiz yayın adresi.")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() not in ("http", "https") or not (parts.hostname or "").strip():
        raise ValueError("Yalnızca http:// veya https:// yayın adreslerine izin verilir.")
    return cleaned


def _validate_stream_quality(quality: str) -> str:
    """Streamlink kalite dizesini argüman enjeksiyonuna karşı doğrular."""
    cleaned = (quality or "").strip() or "best"
    if cleaned.startswith("-") or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("Geçersiz kalite parametresi.")
    if not _STREAM_QUALITY_RE.fullmatch(cleaned):
        raise ValueError("Geçersiz kalite parametresi.")
    return cleaned


def _validate_extra_args(extra_args: list[str] | None) -> list[str]:
    """Streamlink ek argümanlarında kontrol karakteri bulunmadığını doğrular."""
    if not extra_args:
        return []
    cleaned: list[str] = []
    for raw in extra_args:
        arg = str(raw)
        if any(ch in arg for ch in ("\r", "\n", "\x00")):
            raise ValueError("Geçersiz Streamlink parametresi.")
        cleaned.append(arg)
    return cleaned


def run_streamlink(args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    """Taşınabilir streamlink yürütülebilir dosyasını gizli pencerede, --no-config ve Job Object içinde çalıştırır."""
    cmd = [find_streamlink(), "--no-config", *args]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
    )
    with _ACTIVE_PROC_LOCK:
        _ACTIVE_PROCS.add(proc)
    _assign_to_child_job(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_process(proc)
        raise subprocess.TimeoutExpired(cmd, timeout)
    finally:
        with _ACTIVE_PROC_LOCK:
            _ACTIVE_PROCS.discard(proc)
    if int(proc.returncode or 0) != 0 and (stderr or "").strip():
        _log_streamlink_stderr_tail("run_streamlink", (stderr or "").splitlines())
    return subprocess.CompletedProcess(
        args=cmd,
        returncode=int(proc.returncode or 0),
        stdout=stdout or "",
        stderr=stderr or "",
    )


class _LiveStreamRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15.0
    server: "_LiveStreamHTTPServer"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_error_response(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        expected_host = f"127.0.0.1:{self.server.port}"
        host_headers = self.headers.get_all("Host") or []
        if len(host_headers) != 1 or host_headers[0].strip() != expected_host:
            self._send_error_response(403, b"Forbidden")
            return

        path, _, _query = self.path.partition("?")
        if not path.startswith("/"):
            self._send_error_response(403, b"Forbidden")
            return
        segments = path[1:].split("/")
        if (
            len(segments) != 2
            or not hmac.compare_digest(segments[0], self.server.secret_token)
            or segments[1] != "stream"
        ):
            self._send_error_response(403, b"Forbidden")
            return

        sub_q = self.server.proxy.subscribe()
        if sub_q is None:
            self._send_error_response(503, b"Stream unavailable")
            return

        self.close_connection = True
        try:
            if self.connection is not None:
                self.connection.settimeout(None)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            while not self.server.proxy.is_stopped():
                try:
                    chunk = sub_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if chunk is None:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.proxy.unsubscribe(sub_q)


class _LiveStreamHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, proxy: "StreamlinkProxy") -> None:
        super().__init__(("127.0.0.1", 0), _LiveStreamRequestHandler)
        self.port: int = int(self.server_address[1])
        self.secret_token: str = secrets.token_urlsafe(24)
        self.proxy = proxy


class StreamlinkProxy:
    """Streamlink --stdout sürecini token korumalı çok istemcili yerel HTTP proxy üzerinden yönetir."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._server: _LiveStreamHTTPServer | None = None
        self._stop_event = threading.Event()
        self._gen: int = 0
        self._port: int | None = None
        self._paused: bool = False
        self._last_start_spec: tuple[str, str, list[str]] | None = None
        self._last_stderr_tail: list[str] = []
        self._subscribers: set[queue.Queue[bytes | None]] = set()
        self._prebuffer: deque[bytes] = deque()
        self._prebuffer_bytes: int = 0

    @property
    def port(self) -> int | None:
        with self._lock:
            return self._port

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def is_streaming(self) -> bool:
        """Alt süreç çalışıyor ve yerel adres yeni bir izleyiciyi hemen besleyebiliyorsa True döner."""
        with self._lock:
            return (
                not self._stop_event.is_set()
                and not self._paused
                and self._server is not None
                and self._proc is not None
                and self._proc.poll() is None
            )

    def get_last_stderr_tail(self) -> list[str]:
        with self._lock:
            return list(self._last_stderr_tail)

    def subscribe(self) -> queue.Queue[bytes | None] | None:
        with self._lock:
            if self._stop_event.is_set() or self._server is None:
                return None
            q: queue.Queue[bytes | None] = queue.Queue(maxsize=128)
            for chunk in self._prebuffer:
                try:
                    q.put_nowait(chunk)
                except queue.Full:
                    break
            self._subscribers.add(q)
            return q

    def unsubscribe(self, q: queue.Queue[bytes | None]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast_chunk(self, chunk: bytes | None) -> None:
        with self._lock:
            if chunk is not None:
                self._prebuffer.append(chunk)
                self._prebuffer_bytes += len(chunk)
                while self._prebuffer_bytes > _LIVE_PREBUFFER_MAX_BYTES and len(self._prebuffer) > 1:
                    evicted = self._prebuffer.popleft()
                    self._prebuffer_bytes -= len(evicted)
            subs = list(self._subscribers)

        for q in subs:
            if chunk is None:
                while True:
                    try:
                        q.put_nowait(None)
                        break
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                continue
            try:
                q.put_nowait(chunk)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(chunk)
                except Exception:
                    pass

    @staticmethod
    def _build_stdout_cmd(
        clean_url: str,
        clean_quality: str,
        clean_extra: list[str],
    ) -> list[str]:
        return [
            find_streamlink(),
            "--no-config",
            "--loglevel",
            "info",
            "--stdout",
            "--stream-segment-threads",
            "4",
            "--ringbuffer-size",
            "64M",
            *clean_extra,
            "--",
            clean_url,
            clean_quality,
        ]

    @staticmethod
    def _spawn_streamlink(cmd: list[str]) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=NO_WINDOW,
        )
        _assign_to_child_job(proc)
        return proc

    def _start_pump_for_proc(
        self,
        proc: subprocess.Popen[bytes],
        cmd: list[str],
        gen: int,
        *,
        stderr_buf: deque[str],
        stderr_lock: threading.Lock,
        ready_event: threading.Event,
        startup_state: dict[str, bool],
    ) -> None:
        def _drain_stderr(p_err: Any) -> None:
            if p_err is None:
                return
            try:
                for raw in iter(p_err.readline, b""):
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        with stderr_lock:
                            stderr_buf.append(line)
            except Exception as exc:
                _log.debug("Streamlink stderr okuma sonlandı: %s", exc)
            finally:
                try:
                    p_err.close()
                except Exception:
                    pass

        err_thread = threading.Thread(
            target=_drain_stderr,
            args=(proc.stderr,),
            daemon=True,
            name="ZenStreamlinkErr",
        )
        err_thread.start()

        def _pump_stdout() -> None:
            cur_proc = proc
            cur_err_thread = err_thread
            restarts = 0
            should_broadcast_eof = True
            try:
                while not self._stop_event.is_set():
                    with self._lock:
                        if gen != self._gen or self._paused:
                            should_broadcast_eof = False
                            return
                    run_started = time.monotonic()
                    stdout = getattr(cur_proc, "stdout", None)
                    if stdout is not None:
                        read_fn = getattr(stdout, "read1", stdout.read)
                        try:
                            while not self._stop_event.is_set():
                                with self._lock:
                                    if gen != self._gen or self._paused:
                                        should_broadcast_eof = False
                                        return
                                chunk = read_fn(65536)
                                if not chunk:
                                    break
                                if not startup_state["got_bytes"]:
                                    startup_state["got_bytes"] = True
                                    ready_event.set()
                                self._broadcast_chunk(chunk)
                        except Exception as exc:
                            _log.debug("Streamlink stdout okuma sonlandı: %s", exc)

                    cur_err_thread.join(timeout=0.2)
                    _terminate_process(cur_proc)

                    if self._stop_event.is_set():
                        ready_event.set()
                        break
                    with self._lock:
                        if gen != self._gen or self._paused:
                            should_broadcast_eof = False
                            ready_event.set()
                            return
                    with stderr_lock:
                        tail_snapshot = list(stderr_buf)
                    if tail_snapshot:
                        logged_tail = _log_streamlink_stderr_tail("StreamlinkProxy", tail_snapshot)
                        with self._lock:
                            self._last_stderr_tail = logged_tail
                    ready_event.set()
                    if not startup_state["got_bytes"]:
                        break
                    if (time.monotonic() - run_started) >= 30.0:
                        restarts = 0
                    if restarts >= _LIVE_MAX_AUTO_RESTARTS:
                        _log.warning("Streamlink beklenmedik kapanma yeniden başlatma limiti doldu.")
                        break
                    restarts += 1
                    _log.info(
                        "Streamlink beklenmedik şekilde kapandı; yeniden başlatılıyor (%d/%d)...",
                        restarts,
                        _LIVE_MAX_AUTO_RESTARTS,
                    )
                    if self._stop_event.wait(0.35):
                        break
                    with self._lock:
                        if gen != self._gen or self._paused or self._stop_event.is_set():
                            should_broadcast_eof = False
                            return
                    try:
                        cur_proc = self._spawn_streamlink(cmd)
                    except Exception as exc:
                        _log.warning("Streamlink yeniden başlatılamadı: %s", exc)
                        break
                    with self._lock:
                        if gen != self._gen or self._paused or self._stop_event.is_set():
                            _terminate_process(cur_proc)
                            should_broadcast_eof = False
                            return
                        self._proc = cur_proc
                    cur_err_thread = threading.Thread(
                        target=_drain_stderr,
                        args=(cur_proc.stderr,),
                        daemon=True,
                        name="ZenStreamlinkErr",
                    )
                    cur_err_thread.start()
            finally:
                ready_event.set()
                if should_broadcast_eof:
                    self._broadcast_chunk(None)

        threading.Thread(
            target=_pump_stdout,
            daemon=True,
            name="ZenStreamlinkPump",
        ).start()

    def start(
        self,
        url: str,
        quality: str = "best",
        extra_args: list[str] | None = None,
    ) -> tuple[str | None, str | None]:
        """Yerel token korumalı HTTP proxy başlatır; (yerel_url, hata_mesaji) döner."""
        try:
            clean_url = _validate_stream_url(url)
            clean_quality = _validate_stream_quality(quality)
            clean_extra = _validate_extra_args(extra_args)
        except ValueError:
            return None, t("error.stream_address")

        self.stop()
        with self._lock:
            self._gen += 1
            gen = self._gen
            self._stop_event.clear()
            self._paused = False
            self._last_start_spec = (clean_url, clean_quality, list(clean_extra))
            self._last_stderr_tail = []
            self._prebuffer.clear()
            self._prebuffer_bytes = 0
            self._subscribers.clear()

        cmd = self._build_stdout_cmd(clean_url, clean_quality, clean_extra)
        try:
            proc = self._spawn_streamlink(cmd)
        except FileNotFoundError:
            return None, StreamUnavailableText(t("error.streamlink_missing", cmd=WINGET_STREAMLINK_CMD))
        except Exception as exc:
            return None, str(exc)[:200]

        stderr_lines: deque[str] = deque(maxlen=30)
        stderr_lock = threading.Lock()
        ready_event = threading.Event()
        startup_state = {"got_bytes": False}

        with self._lock:
            if gen != self._gen:
                _terminate_process(proc)
                return None, None
            self._proc = proc

        self._start_pump_for_proc(
            proc,
            cmd,
            gen,
            stderr_buf=stderr_lines,
            stderr_lock=stderr_lock,
            ready_event=ready_event,
            startup_state=startup_state,
        )

        if not ready_event.wait(timeout=25.0):
            with stderr_lock:
                tail_snapshot = list(stderr_lines)
            if tail_snapshot:
                logged_tail = _log_streamlink_stderr_tail("StreamlinkProxy.timeout", tail_snapshot)
                with self._lock:
                    self._last_stderr_tail = logged_tail
            self.stop()
            return None, t("error.stream_open")

        with self._lock:
            superseded = gen != self._gen or self._stop_event.is_set()

        if superseded:
            return None, None

        if not startup_state["got_bytes"]:
            with stderr_lock:
                tail_snapshot = list(stderr_lines)
                joined = " ".join(tail_snapshot)
            if tail_snapshot:
                logged_tail = _log_streamlink_stderr_tail("StreamlinkProxy.start", tail_snapshot)
                with self._lock:
                    self._last_stderr_tail = logged_tail
            self.stop()
            if "No playable streams" in joined or "No streams" in joined:
                return None, StreamUnavailableText(t("error.stream_offline"))
            return None, joined[-300:] or t("error.stream_open")

        try:
            server = _LiveStreamHTTPServer(self)
        except Exception as exc:
            self.stop()
            return None, str(exc)[:200]

        with self._lock:
            if gen != self._gen or self._stop_event.is_set():
                server.server_close()
                return None, None
            self._server = server
            self._port = server.port

        threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.25},
            daemon=True,
            name="ZenLiveProxyServer",
        ).start()
        return f"http://127.0.0.1:{server.port}/{server.secret_token}/stream", None

    def pause(self) -> bool:
        """Arka plan sekmesinde indirmeyi durdurmak için Streamlink alt sürecini kapatır (HTTP sunucusunu korur)."""
        with self._lock:
            if self._stop_event.is_set() or self._server is None or self._paused:
                return False
            self._paused = True
            self._gen += 1
            proc = self._proc
            self._proc = None
            self._prebuffer.clear()
            self._prebuffer_bytes = 0
        _terminate_process(proc)
        return True

    def resume(self) -> bool:
        """Duraklatılmış arka plan Streamlink alt sürecini mevcut yerel HTTP sunucusu üzerinde yeniden başlatır."""
        with self._lock:
            if (
                self._stop_event.is_set()
                or self._server is None
                or not self._paused
                or self._last_start_spec is None
            ):
                return False
            clean_url, clean_quality, clean_extra = self._last_start_spec
            self._paused = False
            self._gen += 1
            gen = self._gen

        cmd = self._build_stdout_cmd(clean_url, clean_quality, clean_extra)
        try:
            proc = self._spawn_streamlink(cmd)
        except Exception as exc:
            _log.warning("Streamlink devam ettirme başlatılamadı: %s", exc)
            with self._lock:
                self._paused = True
            return False

        with self._lock:
            if gen != self._gen or self._stop_event.is_set() or self._paused:
                _terminate_process(proc)
                return False
            self._proc = proc

        self._start_pump_for_proc(
            proc,
            cmd,
            gen,
            stderr_buf=deque(maxlen=30),
            stderr_lock=threading.Lock(),
            ready_event=threading.Event(),
            startup_state={"got_bytes": True},
        )
        return True

    @staticmethod
    def get_direct_url(
        url: str,
        quality: str = "best",
        extra_args: list[str] | None = None,
    ) -> tuple[str | None, str | None]:
        """streamlink --stream-url ile doğrudan oynatılabilir akış adresini döner."""
        try:
            clean_url = _validate_stream_url(url)
            clean_quality = _validate_stream_quality(quality)
            clean_extra = _validate_extra_args(extra_args)
        except ValueError:
            return None, t("error.stream_address")

        try:
            proc = run_streamlink(
                ["--stream-url", *clean_extra, "--", clean_url, clean_quality],
                timeout=30.0,
            )
        except FileNotFoundError:
            return None, StreamUnavailableText(t("error.streamlink_missing", cmd=WINGET_STREAMLINK_CMD))
        except subprocess.TimeoutExpired:
            return None, t("error.timeout")
        except Exception as exc:
            return None, str(exc)[:200]

        stdout_lines = proc.stdout.strip().splitlines()
        stream_url = stdout_lines[-1].strip() if stdout_lines else ""
        if proc.returncode != 0 or not stream_url.startswith("http"):
            err = (proc.stderr or proc.stdout or "").strip()
            if "No playable streams" in err or "No streams" in err:
                return None, StreamUnavailableText(t("error.stream_offline"))
            return None, err[-300:] or t("error.stream_open")
        return stream_url, None

    @staticmethod
    def get_available_qualities(
        url: str,
        extra_args: list[str] | None = None,
        timeout: float = 12.0,
    ) -> list[tuple[str, str]]:
        """streamlink --json üzerinden akışın sunduğu gerçek kalite listesini döner."""
        try:
            clean_url = _validate_stream_url(url)
            clean_extra = _validate_extra_args(extra_args)
        except ValueError:
            return []
        try:
            proc = run_streamlink(
                ["--json", *clean_extra, "--", clean_url],
                timeout=timeout,
            )
        except Exception:
            return []
        if proc.returncode != 0 or not proc.stdout:
            return []
        try:
            payload = json.loads(proc.stdout)
        except Exception:
            return []
        if not isinstance(payload, dict):
            return []
        return parse_streamlink_json_qualities(payload)

    def stop(self) -> None:
        """Çalışan streamlink proxy sürecini ve yerel HTTP sunucusunu sonlandırır."""
        with self._lock:
            self._gen += 1
            self._stop_event.set()
            self._paused = False
            self._last_start_spec = None
            proc = self._proc
            server = self._server
            self._proc = None
            self._server = None
            self._port = None
            self._prebuffer.clear()
            self._prebuffer_bytes = 0
        self._broadcast_chunk(None)
        _terminate_process(proc)
        if server is not None:
            try:
                server.shutdown()
            except Exception as exc:
                _log.debug("Canlı proxy HTTP shutdown hatası: %s", exc)
            try:
                server.server_close()
            except Exception as exc:
                _log.debug("Canlı proxy soket kapatma hatası: %s", exc)


def _is_blocked_ip(ip_str: str) -> bool:
    """IP adresinin loopback, link-local veya özel ağ aralığında olup olmadığını denetler."""
    cleaned = (ip_str or "").strip()
    if not cleaned or "%" in cleaned:
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if any(ip in net for net in _BLOCKED_NETWORKS):
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
    )


def _validate_and_resolve_url(url: str) -> tuple[str, int, tuple[str, ...]]:
    """Yalnızca https:// URL'lerine izin verir; DNS çözümlemesiyle özel ağ IP'lerini engeller."""
    raw = (url or "").strip()
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise VodUrlBlockedError("Yalnızca https:// adreslerine izin verilir.")
    hostname = (parts.hostname or "").strip()
    if not hostname:
        raise VodUrlBlockedError("Geçerli bir hedef sunucu adı gereklidir.")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise VodUrlBlockedError("Geçersiz hedef port.") from exc

    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise VodUrlBlockedError(f"Hedef sunucu çözümlenemedi: {exc}") from exc
    if not addr_info:
        raise VodUrlBlockedError("Hedef sunucu için IP adresi bulunamadı.")

    resolved_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        if _is_blocked_ip(ip_str):
            raise VodUrlBlockedError(f"Engellenen ağ adresi: {ip_str}")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)

    if not resolved_ips:
        raise VodUrlBlockedError("Geçerli bir dış IP adresi bulunamadı.")
    return hostname, port, tuple(resolved_ips)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """DNS yeniden bağlama (rebinding) saldırılarına karşı çözümlenen IP'ye sabitlenen HTTPS bağlantısı."""

    def __init__(self, host: str, port: int, resolved_ip: str, timeout: float = 20.0) -> None:
        super().__init__(host, port=port, timeout=timeout, context=_SHARED_SSL_CONTEXT)
        self._resolved_ip = resolved_ip

    def connect(self) -> None:
        sock = socket.create_connection(
            (self._resolved_ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


def _close_connection_quiet(conn: Any) -> None:
    if conn is None:
        return
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    try:
        conn.close()
    except Exception as exc:
        _log.debug("Pinned HTTPS bağlantı kapatma hatası: %s", exc)


def _get_thread_http_pool() -> OrderedDict[tuple[str, int, str], tuple[Any, float]]:
    pool = getattr(_thread_local, "http_pool", None)
    if not isinstance(pool, OrderedDict):
        pool = OrderedDict()
        _thread_local.http_pool = pool
    now = time.monotonic()
    for k in list(pool.keys()):
        conn, ts = pool[k]
        if (now - ts) > _HTTP_POOL_TTL_SEC:
            pool.pop(k, None)
            _close_connection_quiet(conn)
    return pool


def _put_thread_http_pool(
    pool: OrderedDict[tuple[str, int, str], tuple[Any, float]],
    key: tuple[str, int, str],
    conn: Any,
) -> None:
    old = pool.pop(key, None)
    if old is not None and old[0] is not conn:
        _close_connection_quiet(old[0])
    pool[key] = (conn, time.monotonic())
    pool.move_to_end(key)
    while len(pool) > _HTTP_POOL_MAX_SIZE:
        _, (evicted, _) = pool.popitem(last=False)
        _close_connection_quiet(evicted)


def _fetch_bytes(
    url: str,
    retries: int = 4,
    headers: Mapping[str, str] | None = None,
    referrer: str = "https://kick.com/",
    *,
    max_bytes: int = VOD_MAX_SEGMENT_BYTES,
    total_timeout: float = _VOD_DEFAULT_REQUEST_TIMEOUT,
    cancel_event: threading.Event | None = None,
    active_conns: set[Any] | None = None,
    active_conns_lock: threading.Lock | None = None,
) -> bytes:
    """Thread-local keep-alive LRU, boyut/süre sınırlı ve çoklu IP yedeklemeli HTTPS indirici."""
    last_err: str | None = None
    pool = _get_thread_http_pool()

    req_headers = {
        "User-Agent": USER_AGENT,
        "Referer": referrer,
        "Accept": "*/*",
    }
    if headers:
        req_headers.update(headers)

    byte_limit = max(1, int(max_bytes))
    deadline = time.monotonic() + max(0.05, float(total_timeout))
    current_url = url
    redirects = 0
    attempt = 0
    max_attempts = max(1, retries)
    while attempt < max_attempts:
        if cancel_event is not None and cancel_event.is_set():
            raise OSError("İstek iptal edildi")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("İstek toplam zaman aşımına uğradı")

        hostname, port, resolved_ips = _validate_and_resolve_url(current_url)
        parts = urlsplit(current_url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        redirected = False

        for resolved_ip in resolved_ips:
            if cancel_event is not None and cancel_event.is_set():
                raise OSError("İstek iptal edildi")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("İstek toplam zaman aşımına uğradı")

            key = (hostname, port, resolved_ip)
            entry = pool.pop(key, None)
            conn = entry[0] if entry is not None else None
            registered = False
            try:
                if conn is None:
                    conn = _PinnedHTTPSConnection(
                        hostname,
                        port,
                        resolved_ip,
                        timeout=min(10.0, max(0.05, rem)),
                    )
                else:
                    conn.timeout = min(10.0, max(0.05, rem))
                    if conn.sock is not None:
                        conn.sock.settimeout(conn.timeout)

                if active_conns is not None:
                    if active_conns_lock is not None:
                        with active_conns_lock:
                            active_conns.add(conn)
                    else:
                        active_conns.add(conn)
                    registered = True

                conn.request("GET", target, headers=req_headers)
                resp = conn.getresponse()

                raw_cl = resp.getheader("Content-Length")
                if raw_cl is not None:
                    try:
                        if int(raw_cl) > byte_limit:
                            raise VodPayloadTooLargeError(
                                f"Yanıt boyutu sınırı aşıyor ({raw_cl} > {byte_limit})"
                            )
                    except ValueError:
                        pass

                chunks: list[bytes] = []
                total_read = 0
                read_fn = getattr(resp, "read1", resp.read)
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise OSError("İstek iptal edildi")
                    rem_read = deadline - time.monotonic()
                    if rem_read <= 0:
                        raise TimeoutError("İstek toplam zaman aşımına uğradı")
                    if conn.sock is not None:
                        try:
                            conn.sock.settimeout(min(10.0, max(0.05, rem_read)))
                        except OSError:
                            pass
                    chunk = read_fn(65536)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > byte_limit:
                        raise VodPayloadTooLargeError(
                            f"Yanıt boyutu sınırı aştı ({total_read} > {byte_limit})"
                        )
                    chunks.append(chunk)

                body = b"".join(chunks)
                if resp.status == 200:
                    _put_thread_http_pool(pool, key, conn)
                    return body
                location = resp.getheader("Location")
                if resp.status in (301, 302, 303, 307, 308) and location:
                    _put_thread_http_pool(pool, key, conn)
                    redirects += 1
                    if redirects > _MAX_REDIRECTS:
                        raise OSError("Çok fazla yönlendirme")
                    current_url = urljoin(current_url, location)
                    redirected = True
                    break
                last_err = f"HTTP {resp.status}"
            except (VodUrlBlockedError, VodPayloadTooLargeError):
                _close_connection_quiet(conn)
                raise
            except Exception as exc:
                last_err = repr(exc)
            finally:
                if registered and active_conns is not None:
                    if active_conns_lock is not None:
                        with active_conns_lock:
                            active_conns.discard(conn)
                    else:
                        active_conns.discard(conn)

            _close_connection_quiet(conn)
            if cancel_event is not None and cancel_event.is_set():
                raise OSError("İstek iptal edildi")
            if (deadline - time.monotonic()) <= 0:
                raise TimeoutError("İstek toplam zaman aşımına uğradı")

        if redirected:
            continue

        attempt += 1
        if attempt < max_attempts:
            rem_wait = deadline - time.monotonic()
            if rem_wait <= 0:
                break
            wait_sec = min(0.4 * attempt, rem_wait)
            if cancel_event is not None:
                if cancel_event.wait(wait_sec):
                    raise OSError("İstek iptal edildi")
            else:
                time.sleep(wait_sec)

    raise OSError(last_err or "indirilemedi")


def format_quality_label(height: int, fps: float | int | None = None) -> str:
    """Çözünürlük ve kare hızından okunabilir kalite etiketi üretir (ör. '1080p60', '480p')."""
    h = max(1, int(height))
    rate = float(fps or 0.0)
    if rate >= 45.0:
        return f"{h}p{int(round(rate))}"
    return f"{h}p"


def parse_hls_master_qualities(manifest_text: str) -> list[tuple[str, str]]:
    """HLS master manifest (#EXT-X-STREAM-INF) içindeki mevcut kaliteleri sıralı döner."""
    lines = (manifest_text or "").splitlines()
    variants: dict[str, tuple[int, int, int, str]] = {}
    has_audio_only = False

    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        idx += 1
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in line.upper():
            if _URI_ATTR_RE.search(line):
                has_audio_only = True
            continue
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue

        # Bir sonraki yorum olmayan satır varyant URL'sidir (boş veya eksikse atla)
        has_url = False
        while idx < len(lines):
            nxt = lines[idx].strip()
            idx += 1
            if not nxt:
                continue
            if not nxt.startswith("#"):
                has_url = True
            else:
                idx -= 1
            break
        if not has_url:
            continue

        res_m = _WH_RES_RE.search(line)
        bw_m = _BW_RE.search(line)
        fps_m = _FPS_RE.search(line)
        bw = int(bw_m.group(1)) if bw_m else 0

        if not res_m:
            # Çözünürlüğü olmayan varyant genellikle audio-only akıştır
            codecs_m = re.search(r'CODECS="([^"]+)"', line, re.IGNORECASE)
            codecs = (codecs_m.group(1) if codecs_m else "").lower()
            if "mp4a" in codecs or "opus" in codecs or "audio" in line.lower() or not codecs:
                has_audio_only = True
            continue

        w = int(res_m.group(1))
        h = int(res_m.group(2))
        if h <= 0 or w <= 0:
            continue
        try:
            fps = float(fps_m.group(1)) if fps_m else 0.0
        except ValueError:
            fps = 0.0
        label = format_quality_label(h, fps)
        fps_key = int(round(fps)) if fps >= 45.0 else 0
        spec = f"{label},{h}p,best" if fps_key else f"{label},best"

        prev = variants.get(label)
        if prev is None or bw > prev[2]:
            variants[label] = (h, fps_key, bw, spec)

    if not variants and not has_audio_only:
        return []

    sorted_items = sorted(
        variants.items(),
        key=lambda kv: (kv[1][0], kv[1][1], kv[1][2]),
        reverse=True,
    )
    out: list[tuple[str, str]] = [("En iyi", "best")]
    for label, (_h, _f, _bw, spec) in sorted_items:
        out.append((label, spec))
    if has_audio_only:
        out.append(("Sadece Ses", "audio_only"))
    return out


def parse_streamlink_json_qualities(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """streamlink --json çıktısındaki 'streams' haritasından kalite listesi çıkarır."""
    streams = payload.get("streams")
    if not isinstance(streams, Mapping) or not streams:
        return []

    raw_keys = [str(k).strip() for k in streams.keys() if str(k).strip()]
    primary_set = {k for k in raw_keys if not k.endswith("_alt")}

    parsed: list[tuple[int, int, str, str]] = []
    seen_labels: set[str] = set()
    audio_spec = ""

    for key in raw_keys:
        low = key.lower()
        if low in ("best", "worst"):
            continue
        if low.endswith("_alt") and key[:-4] in primary_set:
            continue
        if low in ("audio_only", "audio"):
            if not audio_spec or low == "audio_only":
                audio_spec = key
            continue
        m = _QUALITY_RE.fullmatch(low.replace("_alt", ""))
        if not m:
            m = _QUALITY_RE.search(low)
        if not m:
            continue
        h = int(m.group(1))
        fps = int(m.group(2)) if m.group(2) else 0
        label = format_quality_label(h, fps)
        if label in seen_labels:
            continue
        seen_labels.add(label)
        spec = f"{key},{h}p,best" if fps else f"{key},best"
        parsed.append((h, fps, label, spec))

    if not parsed and not audio_spec:
        return []

    parsed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    out: list[tuple[str, str]] = [("En iyi", "best")]
    for _h, _f, label, spec in parsed:
        out.append((label, spec))
    if audio_spec:
        out.append(("Sadece Ses", audio_spec))
    return out


def fetch_hls_master_qualities(
    url: str,
    referrer: str = "https://kick.com/",
) -> list[tuple[str, str]]:
    """HTTPS HLS master manifest dosyasını güvenle indirip mevcut kaliteleri ayrıştırır."""
    raw_url = (url or "").strip()
    if not raw_url.lower().startswith("https://"):
        return []
    try:
        body = _fetch_bytes(
            raw_url,
            retries=2,
            referrer=referrer,
            max_bytes=VOD_MAX_PLAYLIST_BYTES,
        )
    except Exception:
        return []
    return parse_hls_master_qualities(body.decode("utf-8", "replace"))


def _select_variant(
    variants: list[tuple[str, str]],
    quality: str,
) -> tuple[str, str] | None:
    """#EXT-X-STREAM-INF varyantları arasından istenen kaliteye en uygun olanı seçer."""
    if not variants:
        return None
    if len(variants) == 1:
        return variants[0]

    q_low = str(quality or "best").strip().lower()

    def props(variant: tuple[str, str]) -> tuple[int, float, int]:
        inf = variant[0]
        res = _RES_RE.search(inf)
        fps = _FPS_RE.search(inf)
        bw = _BW_RE.search(inf)
        height = int(res.group(1)) if res else 0
        try:
            rate = float(fps.group(1)) if fps else 0.0
        except ValueError:
            rate = 0.0
        bandwidth = int(bw.group(1)) if bw else 0
        return height, rate, bandwidth

    if q_low in ("audio_only", "audio", "sadece ses"):
        audio_only_vars = [v for v in variants if _RES_RE.search(v[0]) is None]
        if audio_only_vars:
            return max(audio_only_vars, key=props)
        return min(variants, key=lambda v: (props(v)[0] or 99999, props(v)[2] or 999999999))

    target_h: int | None = None
    target_fps: int | None = None
    for part in q_low.split(","):
        match = _QUALITY_RE.search(part.strip())
        if match:
            target_h = int(match.group(1))
            target_fps = int(match.group(2)) if match.group(2) else None
            break

    if not target_h:
        return max(variants, key=props)

    def score(variant: tuple[str, str]) -> tuple[int, int, float, int]:
        height, rate, bandwidth = props(variant)
        over = 1 if height > target_h else 0
        h_diff = abs(height - target_h)
        fps_diff = abs(rate - target_fps) if (target_fps and rate) else 0.0
        return (over, h_diff, fps_diff, -bandwidth)

    return min(variants, key=score)


def _is_ssai_ad(
    block: list[tuple[list[str], str, str]],
    majority_host: str,
) -> bool:
    """MediaTailor SSAI blokunun reklam (pre-roll / mid-roll) olup olmadığını belirler."""
    if not block:
        return False
    block_duration = 0.0
    ad_segments = 0
    for tags, extinf, seg_url in block:
        match = re.search(r"#EXTINF:([\d.]+)", extinf or "")
        if match:
            try:
                block_duration += float(match.group(1))
            except ValueError as exc:
                _log.debug("EXTINF süresi ayrıştırılamadı: %s", exc)
        parsed = urlsplit(seg_url)
        if _AD_PATH_RE.search(parsed.path):
            ad_segments += 1
        elif majority_host and parsed.netloc != majority_host:
            if not any(tag.startswith("#EXT-X-PROGRAM-DATE-TIME") for tag in tags):
                ad_segments += 1
    if block_duration > 300.0:
        return False
    return ad_segments == len(block)


class _VodRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15.0
    server: "_VodHTTPServer"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _write_response(
        self,
        code: int,
        content_type: str,
        body: bytes,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        expected_host = f"127.0.0.1:{self.server.port}"
        host_headers = self.headers.get_all("Host") or []
        if len(host_headers) != 1 or host_headers[0].strip() != expected_host:
            self._write_response(403, "text/plain", b"Forbidden")
            return

        path, _, query = self.path.partition("?")
        if not path.startswith("/"):
            self._write_response(403, "text/plain", b"Forbidden")
            return
        segments = path[1:].split("/")
        if (
            len(segments) != 2
            or not hmac.compare_digest(segments[0], self.server.secret_token)
            or segments[1] not in ("m", "s")
        ):
            self._write_response(403, "text/plain", b"Forbidden")
            return

        kind = segments[1]
        target = parse_qs(query).get("u", [""])[0]
        try:
            _validate_and_resolve_url(target)
            if kind == "m":
                playlist = self.server.build_playlist(target)
                self._write_response(200, "application/vnd.apple.mpegurl", playlist)
                return
            body = self.server.get_segment(target)
            range_header = self.headers.get("Range") or ""
            match = _RANGE_RE.match(range_header)
            if match:
                total = len(body)
                start = int(match.group(1))
                end = min(int(match.group(2)) if match.group(2) else total - 1, total - 1)
                if total == 0 or start > end or start >= total:
                    self._write_response(
                        416,
                        "text/plain",
                        b"",
                        {"Content-Range": f"bytes */{total}"},
                    )
                    return
                self._write_response(
                    206,
                    "video/mp2t",
                    body[start : end + 1],
                    {"Content-Range": f"bytes {start}-{end}/{total}"},
                )
                return
            self._write_response(200, "video/mp2t", body)
        except VodUrlBlockedError:
            self._write_response(403, "text/plain", b"Forbidden")
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            _log.debug("VOD proxy isteği işlenemedi (%s): %s", target, exc)
            self.close_connection = True
            try:
                self._write_response(502, "text/plain", b"")
            except Exception as write_exc:
                _log.debug("VOD proxy 502 yanıtı yazılamadı: %s", write_exc)


class _VodHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def __init__(
        self,
        quality: str = "best",
        referrer: str = "https://kick.com/",
        log_fn: Callable[[str], None] | None = None,
        *,
        request_timeout: float = _VOD_DEFAULT_REQUEST_TIMEOUT,
        cache_max_bytes: int = VOD_CACHE_MAX_BYTES,
        max_segment_bytes: int = VOD_MAX_SEGMENT_BYTES,
        max_playlist_bytes: int = VOD_MAX_PLAYLIST_BYTES,
    ) -> None:
        super().__init__(("127.0.0.1", 0), _VodRequestHandler)
        self.port: int = int(self.server_address[1])
        self.secret_token: str = secrets.token_urlsafe(24)
        self.quality: str = quality or "best"
        self.referrer: str = referrer or "https://kick.com/"
        self.log_fn = log_fn
        self.closed: bool = False
        self._request_timeout = max(0.1, float(request_timeout))
        self._cache_max_bytes = max(1, int(cache_max_bytes))
        self._max_segment_bytes = max(1, int(max_segment_bytes))
        self._max_playlist_bytes = max(1, int(max_playlist_bytes))
        self._lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._active_conns: set[Any] = set()
        self._pool = ThreadPoolExecutor(max_workers=VOD_PREFETCH_COUNT, thread_name_prefix="ZenVodPrefetch")
        self._cache: OrderedDict[str, Future[bytes]] = OrderedDict()
        self._cache_sizes: dict[str, int] = {}
        self._cache_total_bytes: int = 0
        self._next_map: dict[str, list[str]] = {}
        self._playlist_segments: dict[str, list[str]] = {}

    def _log(self, message: str) -> None:
        if self.log_fn is not None:
            try:
                self.log_fn(message)
            except Exception as exc:
                _log.debug("VOD proxy log callback hatası: %s", exc)

    def _fetch(self, url: str, *, max_bytes: int | None = None) -> bytes:
        if self.closed or self._cancel_event.is_set():
            raise OSError("VOD proxy kapalı")
        return _fetch_bytes(
            url,
            referrer=self.referrer,
            max_bytes=max_bytes if max_bytes is not None else self._max_segment_bytes,
            total_timeout=self._request_timeout,
            cancel_event=self._cancel_event,
            active_conns=self._active_conns,
            active_conns_lock=self._conn_lock,
        )

    def close_resources(self) -> None:
        self.closed = True
        self._cancel_event.set()
        with self._conn_lock:
            conns = list(self._active_conns)
            self._active_conns.clear()
        for conn in conns:
            _close_connection_quiet(conn)
        self.clear_cache()
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            _log.debug("VOD proxy havuz kapatma hatası: %s", exc)

    def server_close(self) -> None:
        self.close_resources()
        super().server_close()

    def local_url(self, url: str, kind: str = "m") -> str:
        return f"http://127.0.0.1:{self.port}/{self.secret_token}/{kind}?u={quote(url, safe='')}"

    @staticmethod
    def _reject_ctrl_chars(text: str) -> str:
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            raise VodUrlBlockedError("Oynatma listesi kontrol karakteri içeriyor.")
        return text

    def _safe_https_target(self, base_url: str, raw_target: str) -> str:
        cleaned = self._reject_ctrl_chars((raw_target or "").strip())
        if not cleaned:
            raise VodUrlBlockedError("Boş URI.")
        absolute = urljoin(base_url, cleaned)
        parts = urlsplit(absolute)
        if parts.scheme.lower() != "https" or not (parts.hostname or "").strip():
            raise VodUrlBlockedError("Oynatma listesi yalnızca https:// URI içerebilir.")
        return absolute

    def _rewrite_uris(self, base_url: str, line: str) -> str:
        self._reject_ctrl_chars(line)

        def replace(match: re.Match[str]) -> str:
            raw_uri = match.group(1) if match.group(1) is not None else (match.group(2) or "")
            absolute = self._safe_https_target(base_url, raw_uri)
            kind = "m" if ".m3u8" in urlsplit(absolute).path.lower() else "s"
            return f'URI="{self.local_url(absolute, kind)}"'

        rewritten = _URI_ATTR_RE.sub(replace, line)
        prefix = f"http://127.0.0.1:{self.port}/{self.secret_token}/"
        for m in _URI_ATTR_RE.finditer(rewritten):
            val = m.group(1) if m.group(1) is not None else (m.group(2) or "")
            if not val.startswith(prefix):
                raise VodUrlBlockedError("Yeniden yazılmamış URI tespit edildi.")
        return rewritten

    def _build_master(self, url: str, lines: list[str]) -> bytes | None:
        headers: list[str] = []
        audio_media: list[str] = []
        variants: list[tuple[str, str]] = []
        idx = 0
        while idx < len(lines):
            line = self._reject_ctrl_chars(lines[idx]).strip()
            idx += 1
            if not line:
                continue
            if line.startswith("#EXT-X-STREAM-INF"):
                if idx < len(lines):
                    next_line = self._reject_ctrl_chars(lines[idx]).strip()
                    idx += 1
                    if next_line and not next_line.startswith("#"):
                        variants.append((line, self._safe_https_target(url, next_line)))
                continue
            if line.startswith("#EXT-X-I-FRAME-STREAM-INF"):
                continue
            if line.startswith("#EXT-X-MEDIA:"):
                if "TYPE=AUDIO" in line:
                    audio_media.append(line)
                continue
            if (
                line.startswith("#EXTM3U")
                or line.startswith("#EXT-X-VERSION")
                or line.startswith("#EXT-X-INDEPENDENT-SEGMENTS")
            ):
                headers.append(line)

        q_low = (self.quality or "best").strip().lower()
        if q_low in ("audio_only", "audio", "sadece ses"):
            has_nores_variant = any(_RES_RE.search(v[0]) is None for v in variants)
            if not has_nores_variant:
                for media_line in audio_media:
                    uri_m = _URI_ATTR_RE.search(media_line)
                    if uri_m:
                        raw_uri = uri_m.group(1) if uri_m.group(1) is not None else (uri_m.group(2) or "")
                        audio_abs = self._safe_https_target(url, raw_uri)
                        if audio_abs != url:
                            return self.build_playlist(audio_abs)

        chosen = _select_variant(variants, self.quality)
        if chosen is None:
            return None

        inf, absolute = chosen
        audio_match = _AUDIO_ATTR_RE.search(inf)
        audio_group = audio_match.group(1) if audio_match else None

        output = list(headers) if headers else ["#EXTM3U"]
        for media_line in audio_media:
            if audio_group and f'GROUP-ID="{audio_group}"' in media_line:
                output.append(self._rewrite_uris(url, media_line))

        clean_inf = _STRIP_ATTR_RE.sub("", inf)
        clean_inf = re.sub(r":,", ":", clean_inf).rstrip(",")
        output.append(clean_inf)
        output.append(self.local_url(absolute, "m"))
        return ("\n".join(output) + "\n").encode("utf-8")

    def _update_next_map(self, url: str, segments: list[str], endlist: bool) -> None:
        with self._lock:
            if not endlist:
                prev_segs = self._playlist_segments.get(url, ())
                new_seg_set = set(segments)
                for old_seg in prev_segs:
                    if old_seg not in new_seg_set:
                        self._next_map.pop(old_seg, None)
                self._playlist_segments[url] = list(segments)
            else:
                prev_segs = self._playlist_segments.pop(url, ())
                new_seg_set = set(segments)
                for old_seg in prev_segs:
                    if old_seg not in new_seg_set:
                        self._next_map.pop(old_seg, None)
            for i, seg_url in enumerate(segments):
                self._next_map[seg_url] = segments[i + 1 : i + 1 + VOD_PREFETCH_COUNT]

    def _build_media(self, url: str, lines: list[str]) -> bytes:
        headers: list[str] = []
        blocks: list[list[tuple[list[str], str, str]]] = [[]]
        pending_tags: list[str] = []
        extinf: str | None = None
        endlist = False
        body_started = False

        for raw in lines:
            line = self._reject_ctrl_chars(raw).strip()
            if not line:
                continue
            if line == "#EXT-X-ENDLIST":
                endlist = True
                continue
            if line.startswith("#EXT-X-DISCONTINUITY-SEQUENCE"):
                continue
            if line == "#EXT-X-DISCONTINUITY":
                body_started = True
                if blocks[-1]:
                    blocks.append([])
                pending_tags.clear()
                continue
            if (
                not body_started
                and line.startswith("#")
                and not line.startswith("#EXTINF")
                and not line.startswith("#EXT-X-PROGRAM-DATE-TIME")
                and not line.startswith("#EXT-X-KEY")
                and not line.startswith("#EXT-X-MAP")
            ):
                headers.append(self._rewrite_uris(url, line) if "URI=" in line.upper() else line)
                continue
            if line.startswith("#EXTINF"):
                body_started = True
                extinf = line
                continue
            if line.startswith("#"):
                body_started = True
                pending_tags.append(self._rewrite_uris(url, line))
                continue
            body_started = True
            absolute = self._safe_https_target(url, line)
            blocks[-1].append((list(pending_tags), extinf or "#EXTINF:10.0,", absolute))
            pending_tags.clear()
            extinf = None

        blocks = [block for block in blocks if block]
        ads_stripped = False
        playlist_host = urlsplit(url).netloc.lower()
        if len(blocks) > 1 and not playlist_host.endswith("stream.kick.com"):
            host_counts: dict[str, int] = {}
            for block in blocks:
                for _, _, seg_url in block:
                    parsed = urlsplit(seg_url)
                    if not _AD_PATH_RE.search(parsed.path):
                        host_counts[parsed.netloc] = host_counts.get(parsed.netloc, 0) + 1
            majority_host = max(host_counts, key=host_counts.get) if host_counts else ""
            cleaned_blocks = [b for b in blocks if not _is_ssai_ad(b, majority_host)]
            if cleaned_blocks and len(cleaned_blocks) < len(blocks):
                dropped = sum(len(b) for b in blocks) - sum(len(b) for b in cleaned_blocks)
                self._log(
                    f"vod reklam temizlendi: {len(blocks) - len(cleaned_blocks)} blok / {dropped} parça atıldı"
                )
                blocks = cleaned_blocks
                ads_stripped = True

        if endlist:
            headers = [
                "#EXT-X-PLAYLIST-TYPE:VOD"
                if item.startswith("#EXT-X-PLAYLIST-TYPE:EVENT")
                else item
                for item in headers
            ]

        output = list(headers)
        segments: list[str] = []
        for idx, block in enumerate(blocks):
            if idx > 0 and not ads_stripped:
                output.append("#EXT-X-DISCONTINUITY")
            for tags, seg_extinf, absolute in block:
                output.extend(tags)
                output.append(seg_extinf)
                segments.append(absolute)
                output.append(self.local_url(absolute, "s"))
        if endlist:
            output.append("#EXT-X-ENDLIST")

        self._update_next_map(url, segments, endlist)
        return ("\n".join(output) + "\n").encode("utf-8")

    def build_playlist(self, url: str) -> bytes:
        text = self._fetch(url, max_bytes=self._max_playlist_bytes).decode("utf-8", "replace")
        lines = text.splitlines()
        if any(line.strip().startswith("#EXT-X-STREAM-INF") for line in lines):
            master = self._build_master(url, lines)
            if master is not None:
                return master
        if any(line.strip().startswith("#EXTINF") for line in lines):
            return self._build_media(url, lines)

        endlist = any(raw.strip() == "#EXT-X-ENDLIST" for raw in lines)
        segments: list[str] = []
        output: list[str] = []
        for raw in lines:
            line = self._reject_ctrl_chars(raw).strip()
            if not line:
                continue
            if line.startswith("#"):
                output.append(self._rewrite_uris(url, line))
                continue
            absolute = self._safe_https_target(url, line)
            if ".m3u8" in urlsplit(absolute).path.lower():
                output.append(self.local_url(absolute, "m"))
            else:
                segments.append(absolute)
                output.append(self.local_url(absolute, "s"))

        self._update_next_map(url, segments, endlist)
        return ("\n".join(output) + "\n").encode("utf-8")

    def _evict_cache_locked(self) -> None:
        while len(self._cache) > VOD_CACHE_LIMIT or (
            self._cache_total_bytes > self._cache_max_bytes and len(self._cache) > 0
        ):
            evicted_url, _ = self._cache.popitem(last=False)
            self._cache_total_bytes = max(
                0,
                self._cache_total_bytes - self._cache_sizes.pop(evicted_url, 0),
            )

    def _record_future_size(self, url: str, future: Future[bytes]) -> None:
        if future.cancelled() or future.exception() is not None:
            return
        try:
            size = len(future.result())
        except Exception:
            return
        with self._lock:
            if self._cache.get(url) is not future:
                return
            prev_size = self._cache_sizes.get(url, 0)
            self._cache_sizes[url] = size
            self._cache_total_bytes = max(0, self._cache_total_bytes - prev_size + size)
            self._evict_cache_locked()

    def _put_cache_locked(self, url: str, future: Future[bytes]) -> None:
        prev_future = self._cache.pop(url, None)
        if prev_future is not None:
            self._cache_total_bytes = max(
                0,
                self._cache_total_bytes - self._cache_sizes.pop(url, 0),
            )
        self._cache[url] = future
        self._cache.move_to_end(url)
        future.add_done_callback(lambda fut, u=url: self._record_future_size(u, fut))
        self._evict_cache_locked()

    def _prefetch(self, url: str) -> None:
        if self.closed or self._cancel_event.is_set():
            return
        with self._lock:
            if url in self._cache or self.closed or self._cancel_event.is_set():
                return
            try:
                fut = self._pool.submit(self._fetch, url)
            except RuntimeError:
                return
            self._put_cache_locked(url, fut)

    def get_segment(self, url: str) -> bytes:
        if self.closed or self._cancel_event.is_set():
            raise OSError("VOD proxy kapalı")
        with self._lock:
            upcoming = list(self._next_map.get(url, ()))
            future = self._cache.get(url)
            if future is not None:
                self._cache.move_to_end(url)
            needs_fetch = future is None or (future.done() and future.exception() is not None)
            if needs_fetch:
                future = Future()
                self._put_cache_locked(url, future)

        for next_url in upcoming:
            self._prefetch(next_url)

        if needs_fetch:
            try:
                future.set_result(self._fetch(url))
            except Exception as exc:
                future.set_exception(exc)

        return future.result(timeout=self._request_timeout + 5.0)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._cache_sizes.clear()
            self._cache_total_bytes = 0
            self._next_map.clear()
            self._playlist_segments.clear()


class VodPrefetchProxy:
    """6 segment paralel ön indirmeli ve SSAI reklam temizlemeli yerel VOD proxy'si."""

    def __init__(
        self,
        quality: str = "best",
        referrer: str = "https://kick.com/",
        log_fn: Callable[[str], None] | None = None,
        *,
        request_timeout: float = _VOD_DEFAULT_REQUEST_TIMEOUT,
        cache_max_bytes: int = VOD_CACHE_MAX_BYTES,
    ) -> None:
        self.quality = quality or "best"
        self.referrer = referrer or "https://kick.com/"
        self._log_fn = log_fn
        self._request_timeout = max(0.1, float(request_timeout))
        self._cache_max_bytes = max(1, int(cache_max_bytes))
        self._lock = threading.Lock()
        self._server: _VodHTTPServer | None = None

    @property
    def port(self) -> int | None:
        with self._lock:
            return self._server.port if self._server is not None else None

    @property
    def secret_token(self) -> str | None:
        with self._lock:
            return self._server.secret_token if self._server is not None else None

    def start(self) -> int:
        """Yerel HTTP sunucusunu başlatır ve dinlenen portu döner."""
        with self._lock:
            if self._server is not None and not self._server.closed:
                return self._server.port
            server = _VodHTTPServer(
                quality=self.quality,
                referrer=self.referrer,
                log_fn=self._log_fn,
                request_timeout=self._request_timeout,
                cache_max_bytes=self._cache_max_bytes,
            )
            self._server = server
            threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.25},
                daemon=True,
                name="ZenVodProxyServer",
            ).start()
            return server.port

    def wrap_url(self, url: str, kind: str = "m") -> str:
        """Verilen HLS URL'sini yerel ön indirme proxy adresine sarar."""
        self.start()
        with self._lock:
            server = self._server
        if server is None:
            raise OSError("VOD proxy başlatılamadı")
        return server.local_url(url, kind)

    def stop(self) -> None:
        """Proxy sunucusunu kapatır, bekleyen istekleri iptal eder ve LRU önbelleğini temizler."""
        with self._lock:
            server = self._server
            self._server = None
        if server is None:
            return
        server.close_resources()

        def _shutdown() -> None:
            try:
                server.shutdown()
            except Exception as exc:
                _log.debug("VOD proxy HTTP shutdown hatası: %s", exc)
            try:
                server.server_close()
            except Exception as exc:
                _log.debug("VOD proxy soket kapatma hatası: %s", exc)

        threading.Thread(target=_shutdown, daemon=True, name="ZenVodProxyStop").start()

    def __enter__(self) -> "VodPrefetchProxy":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
