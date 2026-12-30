"""Aktif kullanıcının kanalları için arka plan canlı durum ve takip eşitleme döngüsü."""

from __future__ import annotations

import inspect
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from typing import Any

from auth.security import unprotect_secret
from core.database import Database
from core.models import ChannelInfo, LinkedAccount
from providers.base import BasePlatformProvider, ProviderApiError, ProviderAuthError
from providers.registry import ProviderRegistry

_log = logging.getLogger(__name__)


def _accepts_kwarg(fn: Callable[..., Any], kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg:
            return True
    return False


class LivePoller:
    """Tüm platformlarda canlı yayın durumunu ve OAuth takip listelerini periyodik yeniler."""

    def __init__(
        self,
        db: Database,
        registry: ProviderRegistry,
        poll_interval: float = 30.0,
        follow_sync_interval: float = 60.0,
        on_live_transition: Callable[[ChannelInfo], None] | None = None,
        on_update: Callable[[list[ChannelInfo]], None] | None = None,
        on_accounts_updated: Callable[[], None] | None = None,
        platform_timeout: float = 20.0,
    ) -> None:
        self.db = db
        self.registry = registry
        self.poll_interval = max(5.0, float(poll_interval))
        self.follow_sync_interval = max(15.0, float(follow_sync_interval))
        self._platform_timeout = max(0.5, float(platform_timeout))
        self._on_live_transition = on_live_transition
        self._on_update = on_update
        self._on_accounts_updated = on_accounts_updated

        self._lock = threading.Lock()
        self._user_id: int | None = None
        self._pending_sync: bool = False
        self._last_follow_sync: dict[tuple[int, str], float] = {}
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="ZenPoll",
        )

    def _get_executor(self) -> ThreadPoolExecutor | None:
        with self._lock:
            if self._stop_event.is_set():
                return None
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=4,
                    thread_name_prefix="ZenPoll",
                )
            return self._executor

    def set_user(self, user_id: int | None) -> None:
        """Yoklanacak aktif kullanıcı kimliğini günceller."""
        with self._lock:
            changed = user_id != self._user_id
            self._user_id = user_id
            if changed and user_id is not None:
                self._pending_sync = True
        if user_id is not None:
            self._wake_event.set()

    def refresh_now(self, sync_follows: bool = False) -> None:
        """Yoklama döngüsünü hemen tetikler."""
        if sync_follows:
            with self._lock:
                self._pending_sync = True
        self._wake_event.set()

    def start(self) -> None:
        """Arka plan yoklama iş parçacığını idempotent biçimde başlatır."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=4,
                    thread_name_prefix="ZenPoll",
                )
            if not self._pending_sync:
                self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="ZenLivePoller",
            )
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        """Yoklama iş parçacığını ve platform havuzunu güvenle durdurur."""
        self._stop_event.set()
        self._wake_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
            executor = self._executor
            self._executor = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:
                _log.debug("Poller havuzu kapatılamadı: %s", exc)

    def _maybe_refresh_token(
        self,
        user_id: int,
        provider: BasePlatformProvider,
        account: LinkedAccount,
        *,
        force: bool = False,
    ) -> tuple[LinkedAccount, bool]:
        if account.link_method != "oauth" or not account.refresh_token:
            return account, False
        if not force and (
            account.access_token
            and (account.expires_at is None or account.expires_at > (time.time() + 120.0))
        ):
            return account, False

        refresher = getattr(provider, "refresh_account", None)
        if not callable(refresher):
            return account, False
        try:
            res = refresher(account)
        except Exception as exc:
            _log.warning("%s OAuth token refresh failed: %s", account.platform, exc)
            return account, False
        if not getattr(res, "ok", False):
            err = getattr(res, "error", "") or "refresh rejected"
            _log.warning("%s OAuth token refresh failed: %s", account.platform, err)
            return account, False

        tokens = getattr(res, "tokens", {}) or {}
        new_access = str(tokens.get("access_token") or "").strip()
        if not new_access:
            return account, False
        new_refresh = str(tokens.get("refresh_token") or "").strip() or None
        exp_raw = tokens.get("expires_at")
        new_exp = float(exp_raw) if isinstance(exp_raw, (int, float)) else None
        updated = self.db.update_linked_account_tokens(
            user_id=user_id,
            platform=account.platform,
            access_token=new_access,
            refresh_token=new_refresh,
            expires_at=new_exp,
        )
        self.db.checkpoint()
        _log.info("%s OAuth token refreshed", account.platform)
        if self._on_accounts_updated is not None:
            try:
                self._on_accounts_updated()
            except Exception as exc:
                _log.debug("Hesap güncelleme callback hatası: %s", exc)
        return (updated or account), True

    def _fetch_followed_with_retry(
        self,
        user_id: int,
        provider: BasePlatformProvider,
        account: LinkedAccount,
        *,
        session_token: str = "",
    ) -> tuple[list[ChannelInfo] | None, LinkedAccount]:
        supports_raise = _accepts_kwarg(provider.get_followed_channels, "raise_on_error")
        supports_session = _accepts_kwarg(provider.get_followed_channels, "session_token")

        def _call_followed(target_account: LinkedAccount) -> list[ChannelInfo]:
            kwargs: dict[str, Any] = {}
            if supports_raise:
                kwargs["raise_on_error"] = True
            if supports_session and session_token:
                kwargs["session_token"] = session_token
            return provider.get_followed_channels(target_account, **kwargs)

        try:
            followed = _call_followed(account)
            return followed, account
        except ProviderAuthError as exc:
            _log.warning("%s follow sync auth error (%s); attempting silent refresh", account.platform, exc)
            refreshed, did_refresh = self._maybe_refresh_token(user_id, provider, account, force=True)
            if not did_refresh:
                return None, account
            try:
                followed = _call_followed(refreshed)
                return followed, refreshed
            except Exception as retry_exc:
                _log.warning("%s follow sync retry failed after refresh: %s", account.platform, retry_exc)
                return None, refreshed
        except ProviderApiError as exc:
            _log.warning("%s follow sync API error: %s", account.platform, exc)
            return None, account
        except Exception as exc:
            _log.warning("%s follow sync unexpected error: %s", account.platform, exc)
            return None, account

    def _sync_followed_accounts(
        self,
        user_id: int,
        linked_accounts: list[LinkedAccount],
        force_sync: bool,
    ) -> tuple[dict[str, LinkedAccount], bool]:
        active_accounts: dict[str, LinkedAccount] = {}
        synced_any = False
        now = time.time()

        for account in linked_accounts:
            provider = self.registry.get(account.platform)
            if provider is None:
                continue
            refreshed, _ = self._maybe_refresh_token(user_id, provider, account, force=False)
            active_accounts[account.platform] = refreshed

            sess_tok = ""
            if account.platform in ("kick", "twitch"):
                try:
                    raw_sess = self.db.get_app_state(f"{account.platform}_session_token_user_{user_id}") or ""
                    sess_tok = unprotect_secret(raw_sess).strip() if raw_sess else ""
                except Exception:
                    sess_tok = ""

            has_oauth = refreshed.link_method == "oauth" and bool(
                refreshed.access_token or refreshed.refresh_token
            )
            has_session = account.platform in ("kick", "twitch") and bool(sess_tok)
            if not has_oauth and not has_session:
                continue

            sync_key = (user_id, refreshed.platform)
            with self._lock:
                last_sync = self._last_follow_sync.get(sync_key, 0.0)
            due = force_sync or (now - last_sync) >= self.follow_sync_interval
            if not due:
                continue

            followed, latest_acc = self._fetch_followed_with_retry(
                user_id,
                provider,
                refreshed,
                session_token=sess_tok,
            )
            active_accounts[account.platform] = latest_acc
            if followed is None:
                # Geçici hata durumunda mevcut kanalları silme; kısa süre sonra tekrar dene
                with self._lock:
                    self._last_follow_sync[sync_key] = time.time() - self.follow_sync_interval + 15.0
                continue

            prune_stale = len(followed) > 0 if has_session else True
            self.db.upsert_oauth_channels(
                user_id=user_id,
                platform=latest_acc.platform,
                channels=followed,
                prune_stale_oauth=prune_stale,
            )
            self.db.checkpoint()
            with self._lock:
                self._last_follow_sync[sync_key] = time.time()
            synced_any = True

        # Bağlı hesap kaydı olmadan doğrudan Kick veya Twitch oturum jetonu kaydedilmişse yine de eşitle
        for plat in ("kick", "twitch"):
            if plat in active_accounts:
                continue
            prov = self.registry.get(plat)
            if prov is None:
                continue
            try:
                raw_sess = self.db.get_app_state(f"{plat}_session_token_user_{user_id}") or ""
                sess_tok = unprotect_secret(raw_sess).strip() if raw_sess else ""
            except Exception:
                sess_tok = ""
            if not sess_tok:
                continue
            sync_key = (user_id, plat)
            with self._lock:
                last_sync = self._last_follow_sync.get(sync_key, 0.0)
            due = force_sync or (now - last_sync) >= self.follow_sync_interval
            if not due:
                continue
            supports_raise = _accepts_kwarg(prov.get_followed_channels, "raise_on_error")
            supports_session = _accepts_kwarg(prov.get_followed_channels, "session_token")
            try:
                kw: dict[str, Any] = {}
                if supports_raise:
                    kw["raise_on_error"] = True
                if supports_session:
                    kw["session_token"] = sess_tok
                followed = prov.get_followed_channels(None, **kw)
                if followed is not None:
                    self.db.upsert_oauth_channels(
                        user_id=user_id,
                        platform=plat,
                        channels=followed,
                        prune_stale_oauth=len(followed) > 0,
                    )
                    self.db.checkpoint()
                    with self._lock:
                        self._last_follow_sync[sync_key] = time.time()
                    synced_any = True
            except Exception as exc:
                _log.warning("Standalone %s session follow sync error: %s", plat, exc)
                with self._lock:
                    self._last_follow_sync[sync_key] = (
                        time.time() - self.follow_sync_interval + 15.0
                    )

        return active_accounts, synced_any

    def _poll_channels_live_streaming(
        self,
        user_id: int,
        channels: list[ChannelInfo],
        accounts_by_platform: dict[str, LinkedAccount],
    ) -> None:
        """Kayıtlı kanalların canlılık durumunu platformlar arası paralel sorgular ve bittikçe UI'a yansıtır."""
        if not channels or self._stop_event.is_set():
            return

        prev_known_offline: dict[str, bool] = {
            ch.key: (ch.last_checked_at is not None and not ch.is_live)
            for ch in channels
        }
        grouped: dict[str, list[ChannelInfo]] = {}
        for ch in channels:
            grouped.setdefault(ch.platform, []).append(ch)

        executor = self._get_executor()
        if executor is None:
            return

        def _poll_platform(
            provider: BasePlatformProvider,
            group: list[ChannelInfo],
            account: LinkedAccount | None,
        ) -> list[ChannelInfo]:
            if self._stop_event.is_set():
                return []
            kwargs: dict[str, Any] = {}
            if account is not None and _accepts_kwarg(provider.get_live_streams, "linked_account"):
                kwargs["linked_account"] = account
            if _accepts_kwarg(provider.get_live_streams, "timeout"):
                kwargs["timeout"] = self._platform_timeout
            if _accepts_kwarg(provider.get_live_streams, "stop_event"):
                kwargs["stop_event"] = self._stop_event
            return provider.get_live_streams(group, **kwargs)

        futures: dict[Future[list[ChannelInfo]], str] = {}
        for platform_id, group in grouped.items():
            if self._stop_event.is_set():
                return
            provider = self.registry.get(platform_id)
            if provider is None:
                continue
            account = accounts_by_platform.get(platform_id)
            try:
                fut = executor.submit(_poll_platform, provider, group, account)
                futures[fut] = platform_id
            except RuntimeError:
                return

        if not futures:
            return

        try:
            for fut in as_completed(futures.keys(), timeout=self._platform_timeout):
                if self._stop_event.is_set():
                    break
                platform_id = futures[fut]
                try:
                    updated_list = fut.result()
                except Exception as exc:
                    _log.warning("%s live poll error: %s", platform_id, exc)
                    continue
                if not updated_list:
                    continue

                self.db.update_channels_live_state_batch(user_id, updated_list)

                with self._lock:
                    still_active = self._user_id == user_id
                if not still_active or self._stop_event.is_set():
                    return

                if self._on_live_transition is not None:
                    for info in updated_list:
                        if info.is_live and prev_known_offline.get(info.key, False):
                            try:
                                self._on_live_transition(info)
                            except Exception as exc:
                                _log.debug("Canlı geçiş bildirim callback hatası: %s", exc)

                if self._on_update is not None:
                    try:
                        self._on_update(self.db.list_channels(user_id))
                    except Exception as exc:
                        _log.debug("Poller güncelleme callback hatası: %s", exc)
        except FuturesTimeoutError:
            for fut, platform_id in futures.items():
                if not fut.done():
                    _log.warning(
                        "%s live poll timed out after %.1fs",
                        platform_id,
                        self._platform_timeout,
                    )
                    fut.cancel()

    def _poll_once(self, user_id: int, force_sync: bool) -> None:
        linked_accounts = self.db.list_linked_accounts(user_id)
        accounts_map = {acc.platform: acc for acc in linked_accounts}

        # 1. Önce mevcut kayıtlı kanalların canlılık durumunu bekletmeden arka planda kontrol et
        initial_channels = self.db.list_channels(user_id)
        polled_keys = {ch.key for ch in initial_channels}
        if initial_channels:
            self._poll_channels_live_streaming(user_id, initial_channels, accounts_map)

        if self._stop_event.is_set():
            return

        # 2. Bağlı hesap veya Kick oturumu varsa takip listelerini senkronize et
        accounts_by_platform, synced_any = self._sync_followed_accounts(
            user_id, linked_accounts, force_sync
        )

        if self._stop_event.is_set():
            return

        fresh_channels = self.db.list_channels(user_id)
        if not fresh_channels:
            with self._lock:
                still_active = self._user_id == user_id
            if still_active and not synced_any and self._on_update is not None:
                try:
                    self._on_update([])
                except Exception as exc:
                    _log.debug("Poller boş kanal callback hatası: %s", exc)
            return

        if synced_any:
            new_channels = [ch for ch in fresh_channels if ch.key not in polled_keys]
            if new_channels:
                self._poll_channels_live_streaming(user_id, new_channels, accounts_by_platform)
            elif self._on_update is not None:
                with self._lock:
                    still_active = self._user_id == user_id
                if still_active:
                    try:
                        self._on_update(fresh_channels)
                    except Exception as exc:
                        _log.debug("Poller eşitleme güncelleme callback hatası: %s", exc)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            with self._lock:
                user_id = self._user_id
                force_sync = self._pending_sync
                self._pending_sync = False

            if user_id is not None:
                try:
                    self._poll_once(user_id, force_sync)
                except Exception as exc:
                    _log.warning("Poller cycle error: %s", exc)

            elapsed = time.monotonic() - started
            wait_sec = max(1.0, self.poll_interval - elapsed)
            self._wake_event.wait(timeout=wait_sec)
            self._wake_event.clear()
            if not self._stop_event.is_set():
                min_gap = 1.0 - (time.monotonic() - started)
                if min_gap > 0:
                    self._stop_event.wait(min_gap)
