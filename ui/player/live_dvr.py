"""Canlı yayın aktif VOD (DVR) geri sarma yaşam döngüsü ve zaman çizelgesi yöneticisi."""

from __future__ import annotations

import logging
import re
import time
import tkinter as tk
from datetime import datetime, timezone
from typing import Any

from assets.logo_assets import get_live_dot_icon
from core.i18n import t
from core.models import LiveDvrInfo, StreamResult
from core.player import PlayerState
from ui.player.controls_bar import LIVE_DELAY_THRESHOLD_SEC
from ui.widgets import format_duration

__all__ = ["_LiveDvrMixin"]

_log = logging.getLogger(__name__)
_FRAC_SEC_RE = re.compile(r"\.(\d+)")


def _parse_iso_epoch(raw: str | None) -> float | None:
    """ISO 8601 tarih dizesini UTC epoch saniyesine çevirir."""
    if not raw:
        return None
    try:
        text = str(raw).strip().replace("Z", "+00:00").replace(" ", "T", 1)
        text = _FRAC_SEC_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], text)
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


class _LiveDvrMixin:
    """PlayerView için canlı yayın DVR sorgulama, geçiş, sarma ve zaman çizelgesi metotları."""

    _LOCAL_BUFFER_SAFE_MARGIN_SEC: float = 12.0
    _SEEK_HOLD_SEC: float = 1.6
    # Kayda geçince canlı akış bu süre açık kalır; CANLI düğmesi yeniden bağlanmayı beklemez
    _LIVE_WARM_SEC: float = 120.0
    # Platform, kaydı yayın başladıktan birkaç dakika sonra açabilir; bulunana kadar bu aralıklarla sorulur
    _DVR_REPROBE_SEC: tuple[float, ...] = (15.0, 30.0, 60.0, 60.0, 120.0, 300.0)
    _DVR_PROBE_MIN_GAP_SEC: float = 5.0
    _DVR_MAX_OPEN_FAILURES: int = 3

    def _get_active_live_tab(self) -> Any:
        if not self._active_tab_id:
            return None
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is None or getattr(tab, "is_vod", False) or getattr(tab, "channel", None) is None:
            return None
        return tab

    def _get_tab_live_elapsed(self, tab: Any, state: PlayerState | None = None) -> float:
        dvr_info: LiveDvrInfo | None = getattr(tab, "dvr_info", None)
        elapsed = 0.0
        if dvr_info is not None:
            if dvr_info.duration_seconds and dvr_info.duration_seconds > 0.0:
                elapsed = max(
                    elapsed,
                    float(dvr_info.duration_seconds) + max(0.0, time.monotonic() - float(dvr_info.fetched_at)),
                )
            elif dvr_info.started_at_epoch:
                elapsed = max(elapsed, max(0.0, time.time() - float(dvr_info.started_at_epoch)))
        else:
            ch = getattr(tab, "channel", None)
            ch_started = _parse_iso_epoch(getattr(ch, "started_at", None))
            if ch_started is not None:
                elapsed = max(elapsed, max(0.0, time.time() - ch_started))

        if state is not None and bool(getattr(tab, "dvr_mode", False)):
            if state.duration and state.duration > 0.0:
                elapsed = max(elapsed, float(state.duration))
            if state.position is not None and state.position > 0.0:
                elapsed = max(elapsed, float(state.position))
        return max(0.0, elapsed)

    def _has_live_dvr_timeline(self, tab: Any, state: PlayerState | None = None) -> bool:
        if tab is None or getattr(tab, "is_vod", False):
            return False
        dvr_info: LiveDvrInfo | None = getattr(tab, "dvr_info", None)
        if dvr_info is None or not dvr_info.available:
            return False
        return self._get_tab_live_elapsed(tab, state) > 15.0

    def _probe_tab_live_dvr_async(self, tab: Any, *, is_retry: bool = False) -> None:
        """Yayının platformdaki kaydını sorar; kayıt henüz yoksa sorguyu aralıklarla yineler."""
        if tab is None or getattr(tab, "is_vod", False) or getattr(tab, "channel", None) is None:
            return
        provider = self.app.registry.get(tab.platform)
        if provider is None:
            return

        seq = int(getattr(tab, "dvr_probe_seq", 0)) + 1
        tab.dvr_probe_seq = seq
        tab.dvr_probing = True
        tab.dvr_probe_at = time.monotonic()
        if not is_retry:
            tab.dvr_probe_tries = 0
            tab.dvr_open_failures = 0
        tab_id = tab.tab_id
        platform = tab.platform
        slug = tab.channel.channel_slug

        def _worker() -> None:
            try:
                info = provider.get_live_dvr_info(slug)
            except Exception as exc:
                _log.debug("Canlı DVR sorgusu başarısız (%s:%s): %s", platform, slug, exc)
                info = LiveDvrInfo(
                    available=False,
                    platform=platform,
                    channel_slug=slug,
                    reason=t("error.dvr_info", error=exc),
                )

            def _apply() -> None:
                try:
                    if not self.winfo_exists():
                        return
                except tk.TclError:
                    return
                target = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
                if (
                    target is None
                    or getattr(target, "is_vod", False)
                    or int(getattr(target, "dvr_probe_seq", 0)) != seq
                ):
                    return
                target.dvr_probing = False
                target.dvr_info = info
                if not info.available:
                    self._schedule_dvr_reprobe(target)
                if target.tab_id == self._active_tab_id:
                    self._player_ui_cache.pop("seek_bounds", None)
                    self._player_ui_cache.pop("time", None)
                    self._flush_player_state_ui()

            self.app.call_ui(_apply)

        self.app.run_bg(_worker, name=f"ZenDvrProbe-{slug[:12]}")

    def _schedule_dvr_reprobe(self, tab: Any) -> None:
        """Bulunamayan kaydı giderek seyrekleşen aralıklarla yeniden sorar."""
        if tab.dvr_open_failures >= self._DVR_MAX_OPEN_FAILURES:
            return
        delay = self._DVR_REPROBE_SEC[min(tab.dvr_probe_tries, len(self._DVR_REPROBE_SEC) - 1)]
        tab.dvr_probe_tries += 1
        seq = tab.dvr_probe_seq

        def _again() -> None:
            if tab.dvr_probe_seq == seq:
                self._reprobe_missing_dvr(tab)

        self.after(int(delay * 1000), _again)

    def _reprobe_missing_dvr(self, tab: Any) -> None:
        info = tab.dvr_info
        if (
            tab not in self._stream_tabs
            or tab.is_vod
            or not tab.started
            or tab.dvr_mode
            or tab.dvr_probing
            or info is None
            or info.available
        ):
            return
        self._probe_tab_live_dvr_async(tab, is_retry=True)

    def _request_dvr_probe_for_seek(self, tab: Any) -> None:
        """Kullanıcı kayıt yokken geri sarınca sıradaki denemeyi beklemeden kaydı yeniden sorar."""
        recent = time.monotonic() - tab.dvr_probe_at < self._DVR_PROBE_MIN_GAP_SEC
        if recent or tab.dvr_open_failures >= self._DVR_MAX_OPEN_FAILURES:
            return
        self._reprobe_missing_dvr(tab)

    def _stop_orphan_dvr_proxy(self, platform: str, dvr_url: str, *, sync: bool = False) -> None:
        if not dvr_url:
            return
        still_used = any(
            str(getattr(t, "dvr_resolved_url", "") or "") == dvr_url
            or (getattr(t, "is_vod", False) and getattr(t, "resolved_url", "") == dvr_url)
            for t in self._stream_tabs
        )
        if still_used:
            return
        prov = self.app.registry.get(platform)
        stop_fn = getattr(prov, "stop_vod_proxy", None)
        if not callable(stop_fn):
            return
        if sync:
            try:
                stop_fn(dvr_url)
            except Exception as exc:
                _log.debug("DVR proxy durdurma hatası (%s): %s", dvr_url, exc)
        else:
            self.app.run_bg(
                lambda fn=stop_fn, u=dvr_url: fn(u),
                name="ZenStopDvrProxy",
            )

    def _stop_orphan_live_proxy(self, platform: str, slug: str) -> None:
        if not slug:
            return
        still_used = any(
            not getattr(t, "is_vod", False)
            and not bool(getattr(t, "dvr_mode", False))
            and t.platform == platform
            and getattr(t, "channel", None) is not None
            and t.channel.channel_slug == slug
            for t in self._stream_tabs
        )
        if still_used:
            return
        prov = self.app.registry.get(platform)
        stop_fn = getattr(prov, "stop_stream_proxy", None)
        if callable(stop_fn):
            self.app.run_bg(
                lambda fn=stop_fn, s=slug: fn(s),
                name=f"ZenStopLive-{slug[:12]}",
            )

    def _dispose_tab_dvr_proxy(self, tab: Any, *, sync: bool = False) -> None:
        if tab is None:
            return
        dvr_url = str(getattr(tab, "dvr_resolved_url", "") or "")
        tab.dvr_resolved_url = ""
        tab.dvr_resolved_ref = ""
        tab.dvr_raw_url = ""
        tab.dvr_resolved_quality = ""
        if not dvr_url:
            return
        self._stop_orphan_dvr_proxy(tab.platform, dvr_url, sync=sync)

    def _stop_tab_live_stream_proxy(self, tab: Any) -> None:
        if tab is None or getattr(tab, "is_vod", False) or getattr(tab, "channel", None) is None:
            return
        slug = tab.channel.channel_slug
        still_used = any(
            t is not tab
            and not getattr(t, "is_vod", False)
            and not bool(getattr(t, "dvr_mode", False))
            and t.platform == tab.platform
            and getattr(t, "channel", None) is not None
            and t.channel.channel_slug == slug
            for t in self._stream_tabs
        )
        if still_used:
            return

        prov = self.app.registry.get(tab.platform)
        stop_fn = getattr(prov, "stop_stream_proxy", None)
        if callable(stop_fn):
            self.app.run_bg(
                lambda fn=stop_fn, s=slug: fn(s),
                name=f"ZenStopLive-{slug[:12]}",
            )

    def _keep_live_stream_warm(self, tab: Any) -> None:
        """Kayıttan izlerken canlı proxy'yi kısa süre açık tutar, süre dolunca kapatır."""
        tab.live_warm_seq += 1
        seq = tab.live_warm_seq
        if not str(tab.resolved_url or "").startswith("http://127.0.0.1"):
            self._stop_tab_live_stream_proxy(tab)
            return

        def _expire() -> None:
            if tab.live_warm_seq != seq or tab not in self._stream_tabs:
                return
            tab.live_warm_until = 0.0
            if bool(tab.dvr_mode):
                self._stop_tab_live_stream_proxy(tab)

        tab.live_warm_until = time.monotonic() + self._LIVE_WARM_SEC
        tab.live_warm_quality = self._resolve_quality_spec(tab, tab.quality)
        self.after(int(self._LIVE_WARM_SEC * 1000), _expire)

    def _take_warm_live_stream(self, tab: Any, quality_spec: str) -> StreamResult | None:
        """Hâlâ veri akıtan canlı proxy varsa adresini döner; yoksa None."""
        warm = time.monotonic() < float(tab.live_warm_until) and tab.live_warm_quality == quality_spec
        tab.live_warm_seq += 1
        tab.live_warm_until = 0.0
        if not warm or tab.channel is None:
            return None
        check = getattr(self.app.registry.get(tab.platform), "is_stream_proxy_active", None)
        if not callable(check) or not check(tab.channel.channel_slug):
            return None
        return StreamResult(
            ok=True,
            platform=tab.platform,
            channel_slug=tab.channel.channel_slug,
            url=tab.resolved_url,
            quality=quality_spec,
            is_vod=False,
            headers={"Referer": tab.resolved_ref, "raw_url": tab.raw_stream_url},
        )

    def _prefetch_live_dvr(self) -> None:
        """Etkin sekmenin kayıt adresini önceden çözer; adres hazırsa veya çözülüyorsa bir şey yapmaz."""
        tab = self._get_active_live_tab()
        if tab is None or tab.dvr_mode or tab.dvr_transitioning or tab.dvr_prefetch is not None:
            return
        info = tab.dvr_info
        provider = self.app.registry.get(tab.platform)
        if provider is None or info is None or not info.available:
            return
        quality = self._resolve_quality_spec(tab, tab.quality)
        if tab.dvr_resolved_url and tab.dvr_resolved_quality == quality:
            return
        job: dict[str, Any] = {"quality": quality, "waiter": None}
        tab.dvr_prefetch = job
        tab_id = tab.tab_id

        def _worker() -> None:
            try:
                res = provider.resolve_live_dvr_url(info, quality=quality)
            except Exception as exc:
                _log.debug("Canlı kayıt önceden çözülemedi (%s): %s", tab_id, exc)
                res = StreamResult(
                    ok=False,
                    platform=tab.platform,
                    channel_slug=info.channel_slug,
                    quality=quality,
                    is_vod=False,
                    is_live_dvr=True,
                    error=t("error.dvr_resolve", error=exc),
                )
            self.app.call_ui(lambda: _apply(res))

        def _apply(res: StreamResult) -> None:
            if tab.dvr_prefetch is job:
                tab.dvr_prefetch = None
            if job["waiter"] is not None:
                self._on_dvr_resolved_ui(tab_id, job["waiter"], res, quality)
                return
            if not res.ok or not res.url:
                return
            usable = (
                tab in self._stream_tabs
                and tab.dvr_info is info
                and not tab.dvr_mode
                and not tab.dvr_resolved_url
                and self._resolve_quality_spec(tab, tab.quality) == quality
            )
            if not usable:
                self._stop_orphan_dvr_proxy(res.platform, res.url)
                return
            tab.dvr_resolved_url = res.url
            tab.dvr_resolved_ref = str(res.headers.get("Referer", "") or "")
            tab.dvr_raw_url = str(res.headers.get("raw_url", "") or "")
            tab.dvr_resolved_quality = quality

        self.app.run_bg(_worker, name=f"ZenDvrPrefetch-{info.channel_slug[:12]}")

    def _fallback_to_local_buffer_start(self, tab: Any, message: str) -> None:
        player = getattr(tab, "player", None)
        if player is not None:
            st = player.get_state()
            if st.seekable_range:
                player.seek_absolute(st.seekable_range[0] + 0.2)
        if tab.tab_id == self._active_tab_id:
            self.app.toast.show(message, kind="warning", duration_ms=3200)

    def _enter_live_dvr_mode(self, tab: Any, target_pos: float) -> None:
        if tab is None or getattr(tab, "is_vod", False) or getattr(tab, "player", None) is None:
            return

        dvr_info: LiveDvrInfo | None = getattr(tab, "dvr_info", None)
        if dvr_info is None or not dvr_info.available:
            reason = dvr_info.reason if dvr_info is not None else ""
            self._fallback_to_local_buffer_start(
                tab,
                reason or t("error.dvr_unavailable"),
            )
            return

        target = max(0.0, float(target_pos))
        live_elapsed = self._get_tab_live_elapsed(tab, tab.player.get_state())
        if live_elapsed > 0.0:
            target = min(target, max(0.0, live_elapsed - 1.0))

        if bool(getattr(tab, "dvr_mode", False)):
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            tab.dvr_target_pos = target
            tab.player.seek_absolute(target)
            return

        cur_q = self._resolve_quality_spec(tab, tab.quality)
        cached_url = str(getattr(tab, "dvr_resolved_url", "") or "")
        cached_q = str(getattr(tab, "dvr_resolved_quality", "") or "")
        slug = tab.channel.channel_slug if getattr(tab, "channel", None) is not None else dvr_info.channel_slug

        if cached_url and cached_q == cur_q:
            ref = str(getattr(tab, "dvr_resolved_ref", "") or "")
            try:
                tab.player.play(
                    cached_url,
                    is_vod=False,
                    start_pos=target,
                    referrer=ref,
                    label=f"dvr:{slug}",
                    is_live_dvr=True,
                )
            except Exception as exc:
                _log.warning("Önbellekteki DVR akışı başlatılamadı (%s): %s", tab.tab_id, exc)
                self._dispose_tab_dvr_proxy(tab)
            else:
                tab.dvr_mode = True
                tab.dvr_transitioning = False
                tab.dvr_target_pos = target
                tab.dvr_entered_at = time.monotonic()
                tab.dvr_last_pos = target
                tab.dvr_eof_recoveries = 0
                tab.seek_hold_pos = target
                tab.seek_hold_until = time.monotonic() + 2.5
                self._keep_live_stream_warm(tab)
                if tab.tab_id == self._active_tab_id:
                    self._player_ui_cache.clear()
                    self._flush_player_state_ui()
                return

        if cached_url:
            self._dispose_tab_dvr_proxy(tab)

        if bool(getattr(tab, "dvr_transitioning", False)):
            tab.dvr_target_pos = target
            return

        provider = self.app.registry.get(tab.platform)
        if provider is None:
            self._fallback_to_local_buffer_start(tab, t("error.provider_missing"))
            return

        tab.req_seq += 1
        req_id = tab.req_seq
        tab.dvr_transitioning = True
        tab.dvr_target_pos = target
        tab_id = tab.tab_id

        if tab_id == self._active_tab_id:
            self.app.toast.show(t("toast.dvr_loading"), kind="info", duration_ms=1800)

        prefetch = getattr(tab, "dvr_prefetch", None)
        if prefetch is not None and prefetch["quality"] == cur_q:
            prefetch["waiter"] = req_id
            return

        def _worker() -> None:
            try:
                res = provider.resolve_live_dvr_url(dvr_info, quality=cur_q)
            except Exception as exc:
                _log.warning("Canlı DVR çözümleme hatası (%s): %s", tab_id, exc)
                res = StreamResult(
                    ok=False,
                    platform=tab.platform,
                    channel_slug=slug,
                    quality=cur_q,
                    is_vod=False,
                    is_live_dvr=True,
                    error=t("error.dvr_resolve", error=exc),
                )
            self.app.call_ui(
                lambda tid=tab_id, rid=req_id, r=res, q=cur_q: self._on_dvr_resolved_ui(
                    tid, rid, r, q
                )
            )

        self.app.run_bg(_worker, name=f"ZenDvrOpen-{slug[:12]}")

    def _on_dvr_resolved_ui(
        self,
        tab_id: str,
        req_id: int,
        result: StreamResult,
        quality_spec: str,
    ) -> None:
        try:
            exists = bool(self.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists or self.app.current_user is None:
            if result.ok and result.url:
                self._stop_orphan_dvr_proxy(result.platform, result.url)
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if (
            tab is None
            or req_id != tab.req_seq
            or getattr(tab, "is_vod", False)
            or getattr(tab, "player", None) is None
        ):
            if result.ok and result.url:
                self._stop_orphan_dvr_proxy(result.platform, result.url)
            return

        tab.dvr_transitioning = False
        is_active = tab.tab_id == self._active_tab_id
        if is_active and self._user_stopped:
            if result.ok and result.url:
                self._stop_orphan_dvr_proxy(result.platform, result.url)
            return

        if not result.ok or not result.url:
            dvr_info = getattr(tab, "dvr_info", None)
            if dvr_info is not None:
                dvr_info.available = False
                dvr_info.reason = result.error or dvr_info.reason
                tab.dvr_open_failures += 1
                self._schedule_dvr_reprobe(tab)
            self._fallback_to_local_buffer_start(
                tab,
                result.error or t("error.dvr_local_fallback"),
            )
            if is_active:
                self._player_ui_cache.pop("seek_bounds", None)
                self._flush_player_state_ui()
            return

        final_target = max(0.0, float(getattr(tab, "dvr_target_pos", 0.0) or 0.0))
        ref = str(result.headers.get("Referer", "") or "")
        raw_url = str(result.headers.get("raw_url", "") or "")
        slug = tab.channel.channel_slug if getattr(tab, "channel", None) is not None else result.channel_slug

        try:
            tab.player.play(
                result.url,
                is_vod=False,
                start_pos=final_target,
                referrer=ref,
                label=f"dvr:{slug}",
                is_live_dvr=True,
            )
        except Exception as exc:
            _log.warning("DVR akışı libmpv'de başlatılamadı (%s): %s", tab_id, exc)
            self._stop_orphan_dvr_proxy(result.platform, result.url)
            self._fallback_to_local_buffer_start(
                tab,
                t("error.dvr_play", error=exc),
            )
            return

        tab.dvr_resolved_url = result.url
        tab.dvr_resolved_ref = ref
        tab.dvr_raw_url = raw_url
        tab.dvr_resolved_quality = quality_spec
        tab.dvr_open_failures = 0
        tab.dvr_mode = True
        tab.dvr_entered_at = time.monotonic()
        tab.dvr_last_pos = final_target
        tab.dvr_eof_recoveries = 0
        tab.seek_hold_pos = final_target
        tab.seek_hold_until = time.monotonic() + 2.5
        self._keep_live_stream_warm(tab)

        if is_active:
            self._player_ui_cache.clear()
            self._flush_player_state_ui()
            if tab.surface is not None:
                try:
                    tab.surface.lift()
                except Exception:
                    pass

    def _exit_live_dvr_to_live(self, tab: Any) -> None:
        if tab is None or getattr(tab, "is_vod", False) or getattr(tab, "player", None) is None:
            return

        if not bool(getattr(tab, "dvr_mode", False)):
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            tab.player.return_to_live(force_seek=True)
            return

        if bool(getattr(tab, "dvr_transitioning", False)):
            return

        provider = self.app.registry.get(tab.platform)
        ch = getattr(tab, "channel", None)
        if provider is None or ch is None:
            if tab.tab_id == self._active_tab_id:
                self.app.toast.show(t("toast.live_return_failed"), kind="error", duration_ms=2600)
            return

        tab.req_seq += 1
        req_id = tab.req_seq
        tab.dvr_transitioning = True
        q_spec = self._resolve_quality_spec(tab, tab.quality)
        slug = ch.channel_slug
        tab_id = tab.tab_id

        warm = self._take_warm_live_stream(tab, q_spec)
        if warm is not None:
            self._on_live_restored_ui(tab_id, req_id, warm)
            return

        if tab_id == self._active_tab_id:
            self._flush_player_state_ui()
            self.app.toast.show(t("toast.returning_live"), kind="info", duration_ms=1600)

        def _worker() -> None:
            try:
                res = provider.get_stream_url(slug, quality=q_spec)
            except Exception as exc:
                _log.warning("Canlı uca dönüş akış hatası (%s): %s", tab_id, exc)
                res = StreamResult(
                    ok=False,
                    platform=tab.platform,
                    channel_slug=slug,
                    quality=q_spec,
                    is_vod=False,
                    error=t("error.live_reopen", error=exc),
                )
            self.app.call_ui(
                lambda tid=tab_id, rid=req_id, r=res: self._on_live_restored_ui(tid, rid, r)
            )

        self.app.run_bg(_worker, name=f"ZenDvrLive-{slug[:12]}")

    def _on_live_restored_ui(self, tab_id: str, req_id: int, result: StreamResult) -> None:
        try:
            exists = bool(self.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists or self.app.current_user is None:
            if result.ok and result.channel_slug:
                self._stop_orphan_live_proxy(result.platform, result.channel_slug)
            return
        tab = next((t for t in self._stream_tabs if t.tab_id == tab_id), None)
        if (
            tab is None
            or req_id != tab.req_seq
            or getattr(tab, "is_vod", False)
            or getattr(tab, "player", None) is None
        ):
            if result.ok and result.channel_slug:
                self._stop_orphan_live_proxy(result.platform, result.channel_slug)
            return

        tab.dvr_transitioning = False
        is_active = tab.tab_id == self._active_tab_id
        if is_active and self._user_stopped:
            if result.ok and result.channel_slug:
                self._stop_orphan_live_proxy(result.platform, result.channel_slug)
            return

        if not result.ok or not result.url:
            if is_active:
                self.app.toast.show(
                    result.error or t("error.live_reopen_keep_dvr"),
                    kind="warning",
                    duration_ms=3200,
                )
            return

        ref = str(result.headers.get("Referer", "") or "")
        raw_url = str(result.headers.get("raw_url", "") or "")
        slug = tab.channel.channel_slug if getattr(tab, "channel", None) is not None else result.channel_slug

        try:
            tab.player.play(
                result.url,
                is_vod=False,
                start_pos=0.0,
                referrer=ref,
                label=slug,
                is_live_dvr=False,
            )
        except Exception as exc:
            _log.warning("Canlı akış libmpv'de yeniden başlatılamadı (%s): %s", tab_id, exc)
            self._stop_orphan_live_proxy(result.platform, slug)
            if is_active:
                self.app.toast.show(
                    t("error.live_start_keep_dvr", error=exc),
                    kind="warning",
                    duration_ms=3200,
                )
            return

        tab.dvr_mode = False
        tab.dvr_entered_at = 0.0
        tab.dvr_last_pos = 0.0
        tab.dvr_eof_recoveries = 0
        tab.seek_hold_until = 0.0
        tab.seek_hold_pos = 0.0
        tab.resolved_url = result.url
        tab.resolved_ref = ref
        tab.raw_stream_url = raw_url
        self._dispose_tab_dvr_proxy(tab)

        if is_active:
            self._player_ui_cache.clear()
            self._flush_player_state_ui()
            if tab.surface is not None:
                try:
                    tab.surface.lift()
                except Exception:
                    pass

    def _seek_live_timeline_absolute(self, target: float) -> None:
        tab = self._get_active_live_tab()
        if tab is None or self.player is None:
            if self.player is not None:
                self.player.seek_absolute(target)
            return

        state = self.player.get_state()
        in_dvr = bool(getattr(tab, "dvr_mode", False))
        if not in_dvr and not self._has_live_dvr_timeline(tab, state):
            self.player.seek_absolute(target)
            self._request_dvr_probe_for_seek(tab)
            return

        live_elapsed = self._get_tab_live_elapsed(tab, state)
        clamped = max(0.0, float(target))
        if live_elapsed > 0.0:
            clamped = min(clamped, live_elapsed)

        if live_elapsed > 0.0 and clamped >= live_elapsed - LIVE_DELAY_THRESHOLD_SEC:
            tab.seek_hold_until = 0.0
            if in_dvr:
                self._exit_live_dvr_to_live(tab)
            else:
                if bool(getattr(tab, "dvr_transitioning", False)):
                    tab.req_seq += 1
                    tab.dvr_transitioning = False
                self.player.return_to_live(force_seek=True)
            return

        tab.dvr_eof_recoveries = 0
        tab.seek_hold_pos = clamped
        tab.seek_hold_until = time.monotonic() + self._SEEK_HOLD_SEC

        if in_dvr:
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            tab.dvr_target_pos = clamped
            tab.dvr_last_pos = clamped
            self.player.seek_absolute(clamped)
            return

        fresh_fn = getattr(self.player, "get_fresh_seekable_range", None)
        s_range = fresh_fn() if callable(fresh_fn) else state.seekable_range
        if s_range and (s_range[1] - s_range[0]) > 14.0:
            buf_start, buf_end = s_range
            buf_len = buf_end - buf_start
            live_buf_origin = max(0.0, live_elapsed - buf_len)
            if clamped >= live_buf_origin + self._LOCAL_BUFFER_SAFE_MARGIN_SEC:
                if bool(getattr(tab, "dvr_transitioning", False)):
                    tab.req_seq += 1
                    tab.dvr_transitioning = False
                local_target = max(
                    buf_start + 2.0,
                    min(buf_end - 0.3, buf_start + (clamped - live_buf_origin)),
                )
                self.player.seek_absolute(local_target)
                return

        self._enter_live_dvr_mode(tab, clamped)

    def _seek_live_timeline_relative(self, seconds: float) -> None:
        tab = self._get_active_live_tab()
        if tab is None or self.player is None:
            if self.player is not None:
                self.player.seek_relative(seconds)
            return

        delta = float(seconds)
        state = self.player.get_state()
        live_elapsed = self._get_tab_live_elapsed(tab, state)

        if bool(getattr(tab, "dvr_mode", False)):
            cur = (
                float(state.position)
                if state.position is not None
                else float(getattr(tab, "dvr_target_pos", 0.0) or 0.0)
            )
            if live_elapsed > 0.0 and delta > 0.0 and (cur + delta) >= live_elapsed - LIVE_DELAY_THRESHOLD_SEC:
                tab.seek_hold_until = 0.0
                self._exit_live_dvr_to_live(tab)
                return
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            new_target = max(0.0, cur + delta)
            tab.dvr_target_pos = new_target
            tab.dvr_last_pos = new_target
            tab.dvr_eof_recoveries = 0
            tab.seek_hold_pos = new_target
            tab.seek_hold_until = time.monotonic() + self._SEEK_HOLD_SEC
            self.player.seek_relative(delta)
            return

        if not self._has_live_dvr_timeline(tab, state):
            self.player.seek_relative(delta)
            if delta < 0.0:
                self._request_dvr_probe_for_seek(tab)
            return

        fresh_fn = getattr(self.player, "get_fresh_seekable_range", None)
        s_range = fresh_fn() if callable(fresh_fn) else state.seekable_range
        if s_range and state.position is not None:
            local_start, local_end = s_range
            desired_local = state.position + delta
            if delta < 0.0 and desired_local < local_start + 8.0:
                cur_behind = max(0.0, local_end - state.position)
                cur_timeline = max(0.0, live_elapsed - cur_behind)
                target_pos = max(0.0, cur_timeline + delta)
                tab.seek_hold_pos = target_pos
                tab.seek_hold_until = time.monotonic() + self._SEEK_HOLD_SEC
                self._enter_live_dvr_mode(tab, target_pos)
                return
            if delta > 0.0 and desired_local >= local_end - 0.5:
                if bool(getattr(tab, "dvr_transitioning", False)):
                    tab.req_seq += 1
                    tab.dvr_transitioning = False
                tab.seek_hold_until = 0.0
                self.player.return_to_live(force_seek=True)
                return
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            cur_behind = max(0.0, local_end - desired_local)
            hold_t = max(0.0, live_elapsed - cur_behind)
            tab.seek_hold_pos = hold_t
            tab.seek_hold_until = time.monotonic() + self._SEEK_HOLD_SEC
            self.player.seek_relative(delta)
            return

        if delta < 0.0:
            target_pos = max(0.0, live_elapsed + delta)
            tab.seek_hold_pos = target_pos
            tab.seek_hold_until = time.monotonic() + self._SEEK_HOLD_SEC
            self._enter_live_dvr_mode(tab, target_pos)
        else:
            if bool(getattr(tab, "dvr_transitioning", False)):
                tab.req_seq += 1
                tab.dvr_transitioning = False
            tab.seek_hold_until = 0.0
            self.player.return_to_live(force_seek=True)

    def _return_active_tab_to_live(self) -> None:
        tab = self._get_active_live_tab()
        if tab is not None:
            tab.seek_hold_until = 0.0
            if bool(getattr(tab, "dvr_mode", False)) or bool(getattr(tab, "dvr_transitioning", False)):
                self._exit_live_dvr_to_live(tab)
                return
        if self.player is not None:
            self.player.return_to_live()

    def _handle_dvr_stream_ended(self, tab: Any, reason: str) -> None:
        """DVR akışı sonlandığında zamanından önce canlıya atlamayı önler ve konumu kurtarır."""
        if tab is None or not bool(getattr(tab, "dvr_mode", False)):
            return
        if bool(getattr(tab, "dvr_transitioning", False)):
            return
        player = getattr(tab, "player", None)
        if player is None:
            return

        state = player.get_state()
        live_elapsed = self._get_tab_live_elapsed(tab, state)
        dur = float(state.duration or 0.0)
        last_pos = float(
            state.position
            if state.position is not None
            else (getattr(tab, "dvr_last_pos", 0.0) or getattr(tab, "dvr_target_pos", 0.0) or 0.0)
        )
        behind = max(0.0, live_elapsed - last_pos) if live_elapsed > 0.0 else 9999.0
        age = time.monotonic() - float(getattr(tab, "dvr_entered_at", 0.0) or 0.0)
        retries = int(getattr(tab, "dvr_eof_recoveries", 0) or 0)
        target_pos = float(getattr(tab, "dvr_target_pos", 0.0) or 0.0)

        # 1) İlk açılış/sarma anında manifest kuyruğunu aştığı için gelen erken EOF -> güvenli kuyruğa çek
        if dur > 10.0 and (age < 5.0 or target_pos >= dur - 4.0) and retries < 2:
            tab.dvr_eof_recoveries = retries + 1
            safe_tail = max(0.0, dur - 6.0)
            tab.dvr_target_pos = safe_tail
            tab.dvr_last_pos = safe_tail
            tab.seek_hold_pos = safe_tail
            tab.seek_hold_until = time.monotonic() + 2.0
            player.seek_absolute(safe_tail)
            return

        # 2) Gerçekten canlı uca kadar izlenip yetişilmişse düşük gecikmeli canlıya geç
        if "eof" in (reason or "").lower() and age >= 5.0 and behind <= 45.0:
            self._exit_live_dvr_to_live(tab)
            return

        # 3) Geçmişte izlerken oluşan geçici CDN/segment hatasında canlıya atmak yerine konumu yenile
        dvr_url = str(getattr(tab, "dvr_resolved_url", "") or "")
        if retries < 2 and dvr_url:
            tab.dvr_eof_recoveries = retries + 1
            ref = str(getattr(tab, "dvr_resolved_ref", "") or "")
            slug = tab.channel.channel_slug if getattr(tab, "channel", None) is not None else ""
            resume_at = max(0.0, last_pos)
            tab.dvr_entered_at = time.monotonic()
            tab.dvr_target_pos = resume_at
            tab.dvr_last_pos = resume_at
            tab.seek_hold_pos = resume_at
            tab.seek_hold_until = time.monotonic() + 2.5
            try:
                player.play(
                    dvr_url,
                    is_vod=False,
                    start_pos=resume_at,
                    referrer=ref,
                    label=f"dvr:{slug}",
                    is_live_dvr=True,
                )
                return
            except Exception as exc:
                _log.debug("DVR konum kurtarma hatası (%s): %s", tab.tab_id, exc)

        self._exit_live_dvr_to_live(tab)

    def _flush_live_dvr_state_ui(self, state: PlayerState, tab: Any) -> bool:
        if tab is None or getattr(tab, "is_vod", False):
            return False

        in_dvr = bool(getattr(tab, "dvr_mode", False))
        if not in_dvr and not self._has_live_dvr_timeline(tab, state):
            return False

        cache = self._player_ui_cache
        if cache.get("live_edge_vis") is not True or not self.live_edge_btn.winfo_manager():
            cache["live_edge_vis"] = True
            for bar in self._control_bars:
                if not bar.live_edge_btn.winfo_manager():
                    bar.live_edge_btn.pack(side="left", padx=(0, 4))

        live_elapsed = max(self._get_tab_live_elapsed(tab, state), 1.0)
        transitioning = bool(getattr(tab, "dvr_transitioning", False))
        if transitioning and not in_dvr:
            cur_pos = max(0.0, min(live_elapsed, float(getattr(tab, "dvr_target_pos", 0.0) or 0.0)))
            behind = max(0.0, live_elapsed - cur_pos)
            at_live = False
            slider_val = cur_pos
        elif transitioning:
            # Canlı akış yeniden açılırken çubuk ve CANLI düğmesi tıklamaya hemen yanıt verir
            cur_pos = slider_val = live_elapsed
            behind = 0.0
            at_live = True
        elif in_dvr:
            if state.position is not None and state.position >= 0.0:
                cur_pos = max(0.0, min(live_elapsed, float(state.position)))
            else:
                cur_pos = max(0.0, min(live_elapsed, float(getattr(tab, "dvr_target_pos", 0.0) or 0.0)))
            behind = max(0.0, live_elapsed - cur_pos)
            at_live = (behind <= LIVE_DELAY_THRESHOLD_SEC) and (not state.paused)
            slider_val = live_elapsed if at_live else cur_pos
        else:
            s_range = state.seekable_range
            if s_range and (s_range[1] - s_range[0]) > 0.1:
                end = s_range[1]
                cur = state.position if state.position is not None else end
                behind = max(0.0, end - cur)
            else:
                behind = 0.0
            cur_pos = max(0.0, live_elapsed - behind)
            at_live = (behind <= LIVE_DELAY_THRESHOLD_SEC) and (not state.paused)
            slider_val = live_elapsed if at_live else cur_pos

        hold_until = float(getattr(tab, "seek_hold_until", 0.0) or 0.0)
        if not (transitioning and not in_dvr) and time.monotonic() < hold_until:
            hold_pos = max(0.0, min(live_elapsed, float(getattr(tab, "seek_hold_pos", 0.0) or 0.0)))
            if abs(cur_pos - hold_pos) <= 8.0:
                tab.seek_hold_until = 0.0
            else:
                cur_pos = hold_pos
                behind = max(0.0, live_elapsed - cur_pos)
                at_live = (behind <= LIVE_DELAY_THRESHOLD_SEC) and (not state.paused)
                slider_val = live_elapsed if at_live else cur_pos

        if in_dvr and not transitioning and state.position is not None and state.position >= 0.0:
            tab.dvr_last_pos = cur_pos

        self._live_delayed = not at_live
        if at_live:
            t_key = (format_duration(cur_pos), "#FFFFFF")
            dot_color = "#EF4444"
        else:
            delay_txt = (
                t("player.behind_live", time=format_duration(behind))
                if behind > LIVE_DELAY_THRESHOLD_SEC
                else t("player.paused")
            )
            t_key = (delay_txt, "#F59E0B")
            dot_color = "#F59E0B"

        if cache.get("time") != t_key:
            cache["time"] = t_key
            for bar in self._control_bars:
                bar.time_lbl.configure(text=t_key[0], text_color=t_key[1])

        if not self._scrubbing:
            self._seek_min = 0.0
            self._seek_max = live_elapsed
            b_key = ("live_dvr", int(live_elapsed))
            if cache.get("seek_bounds") != b_key:
                cache["seek_bounds"] = b_key
                sk = self._seek_style_kwargs()
                for bar in self._control_bars:
                    bar.seek_slider.configure(from_=0.0, to=live_elapsed, **sk)
            clamped_val = max(0.0, min(live_elapsed, slider_val))
            for bar in self._control_bars:
                bar.seek_slider.set(clamped_val)

        if cache.get("live_dot") != dot_color:
            cache["live_dot"] = dot_color
            dot_icon = get_live_dot_icon(dot_color, size=8)
            for bar in self._control_bars:
                bar.live_edge_btn.configure(
                    state="normal",
                    text=f" {t('controls.live_btn')}",
                    image=dot_icon,
                    fg_color="transparent",
                    hover_color="#27272A",
                    border_width=0,
                    text_color="#FFFFFF",
                )

        return True
