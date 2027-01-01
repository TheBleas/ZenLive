"""ZenLive kanal bazlı VOD paneli: tema uyumlu Kick ve Twitch geçmiş yayın kartları."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import get_twitch_verified_icon
from assets.media_cache import get_media_cache
from core.display import get_window_scaling_factor
from core.i18n import t
from core.models import ChannelInfo, VodInfo
from themes.theme_manager import ThemeManager, ThemePalette
from ui.widgets import (
    BADGE_RADIUS,
    BTN_RADIUS,
    FONT_FAMILY,
    apply_hover_border,
    bind_clickable_tree,
    ellipsize,
    extract_initials,
    format_compact_viewers,
    format_relative_time_tr,
    format_vod_duration,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["ChannelVodPanel"]

_BOX_RADIUS = 14
_BOX_PAD = 6
_THUMB_RADIUS = 9


def _platform_accent(platform: str, palette: ThemePalette) -> str:
    """Platform rengini etkin tema zemininde okunur kalacak tonda döner."""
    if platform == "kick":
        return "#15803D" if palette.is_light else "#53FC18"
    return "#772CE8" if palette.is_light else "#A970FF"


class ChannelVodPanel(ctk.CTkFrame):
    """VOD listesi sekmesinin içeriği: kanal başlığı ve geçmiş yayın kartları."""

    def __init__(
        self,
        master: Any,
        app: "ZenLiveApp",
        theme_manager: ThemeManager,
        on_select_vod: Callable[[VodInfo], None],
        on_watch_live: Callable[[ChannelInfo], None],
        on_middle_click_vod: Callable[[VodInfo], None] | None = None,
        on_middle_click_live: Callable[[ChannelInfo], None] | None = None,
    ) -> None:
        super().__init__(master, corner_radius=0, border_width=0)
        self.app = app
        self.theme_manager = theme_manager
        self._on_select_vod = on_select_vod
        self._on_watch_live = on_watch_live
        self._on_middle_click_vod = on_middle_click_vod
        self._on_middle_click_live = on_middle_click_live

        self._media = get_media_cache()
        self._channel: ChannelInfo | None = None
        self._vods: list[VodInfo] = []
        self._loading: bool = False
        self._render_gen: int = 0
        self._render_sig: tuple[Any, ...] | None = None
        self._cols: int = 4
        self._resize_after_id: str | None = None
        self._card_widgets: list[ctk.CTkFrame] = []
        self._hovered_thumb: ctk.CTkFrame | None = None

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # ------------------------------------------------------------------
        # Üst Başlık Şeridi
        # ------------------------------------------------------------------
        # Yükseklik içerikten gelir; sabit yükseklik alt satırı (yayın sayısı) kırpıyordu.
        self.header = ctk.CTkFrame(self, height=10, corner_radius=0, border_width=0)
        self.header.grid(row=0, column=0, sticky="ew")
        self.header.grid_columnconfigure(1, weight=1)

        left_box = ctk.CTkFrame(self.header, fg_color="transparent")
        left_box.grid(row=0, column=0, padx=(18, 12), pady=(12, 13), sticky="w")

        self.ch_avatar_lbl = ctk.CTkLabel(left_box, text="")
        self.ch_avatar_lbl.pack(side="left", padx=(0, 10))

        title_col = ctk.CTkFrame(left_box, fg_color="transparent")
        title_col.pack(side="left")

        name_row = ctk.CTkFrame(title_col, fg_color="transparent")
        name_row.pack(anchor="w")

        self.ch_name_lbl = ctk.CTkLabel(
            name_row,
            text=t("vod.title"),
            height=24,
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=16, weight="bold"),
        )
        self.ch_name_lbl.pack(side="left", padx=(0, 8))

        self.plat_badge = ctk.CTkFrame(name_row, corner_radius=BADGE_RADIUS, border_width=1)
        self.plat_badge.pack(side="left")
        self.plat_badge_lbl = ctk.CTkLabel(
            self.plat_badge,
            text="VOD",
            height=16,
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
        )
        self.plat_badge_lbl.pack(padx=9, pady=2)

        self.ch_sub_lbl = ctk.CTkLabel(
            title_col,
            text="",
            height=20,
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.ch_sub_lbl.pack(anchor="w")

        # Düğme gizliyken boş çerçeve varsayılan 200 px yüksekliğe açılmasın.
        right_box = ctk.CTkFrame(self.header, width=1, height=1, fg_color="transparent")
        right_box.grid(row=0, column=2, padx=(12, 18), pady=(12, 13), sticky="e")

        self.watch_live_btn = ctk.CTkButton(
            right_box,
            text=t("vod.watch_live"),
            height=36,
            width=142,
            corner_radius=BTN_RADIUS,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=self._handle_watch_live,
        )
        self.watch_live_btn.bind("<Button-2>", lambda _e: self._handle_middle_click_live(), add="+")

        apply_hover_border(self.watch_live_btn, self.theme_manager)

        self.hdr_border = ctk.CTkFrame(self.header, height=1, corner_radius=0)
        self.hdr_border.place(relx=0.0, rely=1.0, relwidth=1.0, anchor="sw")

        # ------------------------------------------------------------------
        # Kaydırılabilir VOD Izgarası
        # ------------------------------------------------------------------
        self.scroll = ctk.CTkScrollableFrame(self, corner_radius=0)
        self.scroll.grid(row=1, column=0, sticky="nsew")
        self.scroll.grid_columnconfigure(0, weight=1)

        self.grid_wrap = ctk.CTkFrame(self.scroll, fg_color="transparent")
        self.grid_wrap.grid(row=0, column=0, sticky="nsew", padx=18, pady=18)

        self.scroll.bind("<Configure>", self._on_scroll_configure, add="+")
        self.scroll.bind("<Leave>", self._on_scroll_leave, add="+")
        self.grid_wrap.bind("<Leave>", self._on_scroll_leave, add="+")
        self.grid_wrap.bind("<Motion>", self._on_grid_motion, add="+")
        self._unsub = self.theme_manager.subscribe(self.apply_theme)
        self._lang_unsub = (
            self.app.language_manager.subscribe(self.apply_language)
            if getattr(self.app, "language_manager", None) is not None
            else None
        )
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.apply_theme(self.theme_manager.current)

    def apply_language(self, _code: str = "") -> None:
        if not self.winfo_exists():
            return
        self.watch_live_btn.configure(text=t("vod.watch_live"))
        if self._channel is None:
            return
        if self._loading:
            self.show_loading(self._channel)
        else:
            self._update_header(self._channel, self._subtitle())
            self._render_vods()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self or event.widget is getattr(self, "_canvas", None):
            if self._unsub:
                self._unsub()
                self._unsub = None
            if getattr(self, "_lang_unsub", None):
                self._lang_unsub()
                self._lang_unsub = None
            if self._resize_after_id:
                try:
                    self.after_cancel(self._resize_after_id)
                except Exception:
                    pass
                self._resize_after_id = None

    def _handle_watch_live(self) -> None:
        if self._channel is not None:
            self._on_watch_live(self._channel)

    def _handle_middle_click_live(self) -> None:
        if self._channel is not None and self._on_middle_click_live is not None:
            self._on_middle_click_live(self._channel)

    def _handle_middle_click_vod(self, vod: VodInfo) -> None:
        if self._on_middle_click_vod is not None:
            self._on_middle_click_vod(vod)

    def _compute_grid_metrics(self) -> tuple[int, int, int]:
        try:
            scale = get_window_scaling_factor(self.app)
            avail = max(320, int(round(self.scroll.winfo_width() / scale)) - 48)
        except Exception:
            avail = 960
        cols = max(1, min(5, avail // 265))
        gap = 14
        thumb_w = max(200, (avail - gap * (cols - 1)) // cols)
        thumb_h = max(112, int(round(thumb_w * 9.0 / 16.0)))
        return cols, thumb_w, thumb_h

    def _on_scroll_configure(self, _event: tk.Event) -> None:
        if self._resize_after_id:
            try:
                self.after_cancel(self._resize_after_id)
            except Exception:
                pass
        self._resize_after_id = self.after(140, self._check_relayout)

    def _check_relayout(self) -> None:
        self._resize_after_id = None
        if not self.winfo_exists():
            return
        if not self._vods or self._loading:
            return
        cols, _, _ = self._compute_grid_metrics()
        if cols != self._cols or self._render_sig != self._current_sig():
            self._render_vods()

    def _subtitle(self) -> str:
        return t("vod.count", count=len(self._vods)) if self._vods else t("vod.empty")

    def _current_sig(self) -> tuple[Any, ...]:
        """Kartların yeniden kurulmasını gerektiren her şeyin özeti."""
        p = self.theme_manager.current
        cols, thumb_w, _ = self._compute_grid_metrics()
        lang = getattr(getattr(self.app, "language_manager", None), "current_code", "")
        return (
            p.id,
            lang,
            cols,
            thumb_w,
            self._channel.key if self._channel is not None else "",
            tuple((v.vod_id, v.title, round(float(v.resume_position or 0.0))) for v in self._vods),
        )

    def show_loading(self, channel: ChannelInfo) -> None:
        self._channel = channel
        self._vods = []
        self._loading = True
        self._render_gen += 1
        self._render_sig = None
        self._update_header(channel, t("vod.loading"))
        self._clear_cards()

        p = self.theme_manager.current
        box = ctk.CTkFrame(self.grid_wrap, fg_color="transparent")
        box.grid(row=0, column=0, sticky="ew", pady=48)
        self.grid_wrap.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            box,
            text=t("vod.loading"),
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=14, weight="bold"),
        ).pack()
        self._card_widgets.append(box)

    def set_vods(self, channel: ChannelInfo, vods: Sequence[VodInfo]) -> None:
        self._channel = channel
        self._vods = list(vods)
        self._loading = False
        self._update_header(channel, self._subtitle())
        # Sekmeye geri dönüldüğünde aynı liste yeniden kurulmaz; kaydırma konumu da korunur.
        if self._render_sig is None or self._render_sig != self._current_sig():
            self._render_vods()

    def update_channel(self, channel: ChannelInfo) -> None:
        """Kanalın canlılık durumu değiştiğinde yalnızca başlığı günceller."""
        self._channel = channel
        self._update_header(channel, t("vod.loading") if self._loading else self._subtitle())

    def _update_header(self, channel: ChannelInfo, subtitle: str) -> None:
        p = self.theme_manager.current
        plat = channel.platform.lower()
        self.ch_name_lbl.configure(text=ellipsize(channel.display_name or channel.channel_slug, 24))
        self.ch_sub_lbl.configure(text=subtitle)

        self.plat_badge_lbl.configure(text="Kick VOD" if plat == "kick" else "Twitch VOD")
        self._style_badge(p)

        if channel.is_live:
            self.watch_live_btn.pack(side="left")
        else:
            self.watch_live_btn.pack_forget()

        ring = _platform_accent(plat, p) if channel.is_live else None
        av_img, is_final = self._media.get_avatar_sync_or_placeholder(
            channel.avatar_url,
            extract_initials(channel.display_name or channel.channel_slug),
            36,
            ring_color=ring,
            bg_color=p.surface_alt,
            fg_color=p.text_primary,
        )
        self.ch_avatar_lbl.configure(image=av_img)
        if not is_final and channel.avatar_url:
            url = channel.avatar_url

            def _on_av(pil_img: Any) -> None:
                if pil_img is None:
                    return
                self.app.call_ui(lambda: self._apply_header_avatar(url, pil_img, ring))

            self._media.fetch_pil_async(url, _on_av)

    def _style_badge(self, palette: ThemePalette) -> None:
        plat = self._channel.platform.lower() if self._channel is not None else ""
        self.plat_badge.configure(fg_color=palette.surface_alt, border_color=palette.border)
        self.plat_badge_lbl.configure(
            text_color=_platform_accent(plat, palette) if plat else palette.text_secondary
        )

    def _apply_header_avatar(self, url: str, pil_img: Any, ring: str | None) -> None:
        if self._channel is None or self._channel.avatar_url != url or not self.winfo_exists():
            return
        img = self._media.render_circular_avatar(
            pil_img,
            36,
            ring_color=ring,
            cache_tag=url,
        )
        self.ch_avatar_lbl.configure(image=img)

    def _clear_cards(self) -> None:
        self._hovered_thumb = None
        for w in self._card_widgets:
            w.destroy()
        self._card_widgets.clear()

    def _set_hovered_thumb(self, thumb_wrap: ctk.CTkFrame | None, hover_color: str = "") -> None:
        default_border = self.theme_manager.current.border
        prev = self._hovered_thumb
        if prev is not None and prev is not thumb_wrap:
            try:
                if prev.winfo_exists():
                    prev.configure(border_color=default_border)
            except Exception:
                pass
        self._hovered_thumb = thumb_wrap
        if thumb_wrap is not None and hover_color:
            try:
                if thumb_wrap.winfo_exists():
                    thumb_wrap.configure(border_color=hover_color)
            except Exception:
                pass

    def _clear_hovered_thumb(self, thumb_wrap: ctk.CTkFrame | None = None) -> None:
        default_border = self.theme_manager.current.border
        target = thumb_wrap if thumb_wrap is not None else self._hovered_thumb
        if target is not None:
            try:
                if target.winfo_exists():
                    target.configure(border_color=default_border)
            except Exception:
                pass
        if thumb_wrap is None or self._hovered_thumb is thumb_wrap:
            self._hovered_thumb = None

    def _on_scroll_leave(self, _event: tk.Event) -> None:
        try:
            mx, my = self.scroll.winfo_pointerxy()
            rx = self.scroll.winfo_rootx()
            ry = self.scroll.winfo_rooty()
            rw = self.scroll.winfo_width()
            rh = self.scroll.winfo_height()
            if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                return
        except Exception:
            pass
        self._clear_hovered_thumb()

    def _on_grid_motion(self, _event: tk.Event) -> None:
        tw = self._hovered_thumb
        if tw is None:
            return
        try:
            if not tw.winfo_exists():
                self._hovered_thumb = None
                return
            card = tw.master
            mx, my = card.winfo_pointerxy()
            rx = card.winfo_rootx()
            ry = card.winfo_rooty()
            rw = card.winfo_width()
            rh = card.winfo_height()
            if not (rx <= mx < (rx + rw) and ry <= my < (ry + rh)):
                self._clear_hovered_thumb(tw)
        except Exception:
            self._clear_hovered_thumb()

    def _render_vods(self) -> None:
        self._render_gen += 1
        gen = self._render_gen
        self._render_sig = self._current_sig()
        self._clear_cards()

        p = self.theme_manager.current
        if not self._vods:
            empty = ctk.CTkFrame(self.grid_wrap, fg_color="transparent")
            empty.grid(row=0, column=0, sticky="ew", pady=48)
            self.grid_wrap.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                empty,
                text=t("vod.empty"),
                justify="center",
                text_color=p.text_muted,
                font=ctk.CTkFont(family=FONT_FAMILY, size=13),
            ).pack()
            self._card_widgets.append(empty)
            return

        cols, thumb_w, thumb_h = self._compute_grid_metrics()
        self._cols = cols
        for c in range(cols):
            self.grid_wrap.grid_columnconfigure(c, weight=1, uniform="vod_col")
        for c in range(cols, 5):
            self.grid_wrap.grid_columnconfigure(c, weight=0, uniform="")

        for idx, vod in enumerate(self._vods):
            r, c = divmod(idx, cols)
            pad_r = 0 if cols == 1 else 14
            if vod.platform == "kick":
                card = self._build_kick_vod_card(vod, thumb_w, thumb_h, gen, p)
            else:
                card = self._build_twitch_vod_card(vod, thumb_w, thumb_h, gen, p)
            card.grid(row=r, column=c, sticky="new", padx=(0, pad_r), pady=(0, 14))
            self._card_widgets.append(card)

    # ------------------------------------------------------------------
    # Kick VOD Kartı
    # ------------------------------------------------------------------

    def _build_kick_vod_card(
        self,
        vod: VodInfo,
        thumb_w: int,
        thumb_h: int,
        gen: int,
        p: ThemePalette,
    ) -> ctk.CTkFrame:
        card = ctk.CTkFrame(self.grid_wrap, fg_color="transparent", corner_radius=0, width=thumb_w)

        dur_txt = format_vod_duration(vod.duration_seconds, pad_hours=True)
        views_txt = format_compact_viewers(vod.viewer_count)
        age_txt = format_relative_time_tr(vod.published_at, style="kick")
        resume_ratio = (
            min(1.0, vod.resume_position / vod.duration_seconds)
            if (vod.resume_position > 5.0 and vod.duration_seconds > 0)
            else 0.0
        )

        thumb_wrap = ctk.CTkFrame(
            card,
            corner_radius=_BOX_RADIUS,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        thumb_wrap.pack(fill="x")
        thumb_w, thumb_h = self._inner_thumb_size(thumb_w)

        cached_pil = self._media.get_cached_pil(vod.thumbnail_url or "") if vod.thumbnail_url else None
        thumb_img = self._media.render_vod_thumbnail(
            cached_pil,
            thumb_w,
            thumb_h,
            platform="kick",
            duration_text=dur_txt,
            views_text=views_txt,
            age_text="",
            resume_ratio=resume_ratio,
            cache_tag=vod.thumbnail_url or "",
            corner_radius=_THUMB_RADIUS,
        )
        thumb_lbl = ctk.CTkLabel(thumb_wrap, text="", image=thumb_img)
        thumb_lbl.pack(padx=_BOX_PAD, pady=(_BOX_PAD, 0))

        if cached_pil is None and vod.thumbnail_url:
            url = vod.thumbnail_url

            def _on_thumb(pil_im: Any) -> None:
                if pil_im is None:
                    return
                self.app.call_ui(
                    lambda: self._apply_thumb(
                        gen, thumb_lbl, pil_im, thumb_w, thumb_h, "kick", dur_txt, views_txt, "", resume_ratio, url
                    )
                )

            self._media.fetch_pil_async(url, _on_thumb)

        meta_box = ctk.CTkFrame(thumb_wrap, fg_color="transparent")
        meta_box.pack(fill="x", padx=12, pady=(7, 10))

        title_lbl = ctk.CTkLabel(
            meta_box,
            text=ellipsize(vod.title or vod.vod_id, 36),
            height=22,
            anchor="w",
            justify="left",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        title_lbl.pack(fill="x")

        cat = str(vod.extra.get("category") or "").strip()
        parts = [pt for pt in (cat, age_txt) if pt]
        sub_txt = " · ".join(parts) if parts else f"@{vod.channel_slug}"

        sub_lbl = ctk.CTkLabel(
            meta_box,
            text=ellipsize(sub_txt, 42),
            height=20,
            anchor="w",
            justify="left",
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        sub_lbl.pack(fill="x")

        bind_clickable_tree(
            card,
            on_click=lambda v=vod: self._on_select_vod(v),
            on_middle_click=lambda v=vod: self._handle_middle_click_vod(v),
            on_enter=lambda tw=thumb_wrap: self._set_hovered_thumb(tw, _platform_accent("kick", p)),
            on_leave=lambda tw=thumb_wrap: self._clear_hovered_thumb(tw),
        )
        return card

    # ------------------------------------------------------------------
    # Twitch VOD Kartı
    # ------------------------------------------------------------------

    def _build_twitch_vod_card(
        self,
        vod: VodInfo,
        thumb_w: int,
        thumb_h: int,
        gen: int,
        p: ThemePalette,
    ) -> ctk.CTkFrame:
        card = ctk.CTkFrame(self.grid_wrap, fg_color="transparent", corner_radius=0, width=thumb_w)

        dur_txt = format_vod_duration(vod.duration_seconds, pad_hours=False)
        views_txt = t("vod.views", count=format_compact_viewers(vod.viewer_count))
        age_txt = format_relative_time_tr(vod.published_at, style="twitch")
        resume_ratio = (
            min(1.0, vod.resume_position / vod.duration_seconds)
            if (vod.resume_position > 5.0 and vod.duration_seconds > 0)
            else 0.0
        )

        thumb_wrap = ctk.CTkFrame(
            card,
            corner_radius=_BOX_RADIUS,
            border_width=1,
            fg_color=p.card,
            border_color=p.border,
        )
        thumb_wrap.pack(fill="x")
        thumb_w, thumb_h = self._inner_thumb_size(thumb_w)

        cached_pil = self._media.get_cached_pil(vod.thumbnail_url or "") if vod.thumbnail_url else None
        thumb_img = self._media.render_vod_thumbnail(
            cached_pil,
            thumb_w,
            thumb_h,
            platform="twitch",
            duration_text=dur_txt,
            views_text=views_txt,
            age_text=age_txt,
            resume_ratio=resume_ratio,
            cache_tag=vod.thumbnail_url or "",
            corner_radius=_THUMB_RADIUS,
        )
        thumb_lbl = ctk.CTkLabel(thumb_wrap, text="", image=thumb_img)
        thumb_lbl.pack(padx=_BOX_PAD, pady=(_BOX_PAD, 0))

        if cached_pil is None and vod.thumbnail_url:
            url = vod.thumbnail_url

            def _on_thumb(pil_im: Any) -> None:
                if pil_im is None:
                    return
                self.app.call_ui(
                    lambda: self._apply_thumb(
                        gen, thumb_lbl, pil_im, thumb_w, thumb_h, "twitch", dur_txt, views_txt, age_txt, resume_ratio, url
                    )
                )

            self._media.fetch_pil_async(url, _on_thumb)

        # Alt 2 sütunlu meta: Sol box-art (38x50), Sağ başlık + kanal + kategori
        meta_row = ctk.CTkFrame(thumb_wrap, fg_color="transparent")
        meta_row.pack(fill="x", padx=10, pady=(8, 10))
        meta_row.grid_columnconfigure(1, weight=1)

        box_url = str(vod.extra.get("box_art_url") or "").strip()
        cached_box = self._media.get_cached_pil(box_url) if box_url else None
        box_img = self._media.render_box_art(cached_box, width=38, height=50, cache_tag=box_url)
        box_lbl = ctk.CTkLabel(meta_row, text="", image=box_img)
        box_lbl.grid(row=0, column=0, padx=(0, 10), sticky="nw")

        if cached_box is None and box_url:
            def _on_box(pil_im: Any) -> None:
                if pil_im is None:
                    return
                self.app.call_ui(lambda: self._apply_box_art(gen, box_lbl, pil_im, box_url))

            self._media.fetch_pil_async(box_url, _on_box)

        text_col = ctk.CTkFrame(meta_row, fg_color="transparent")
        text_col.grid(row=0, column=1, sticky="ew")

        title_lbl = ctk.CTkLabel(
            text_col,
            text=ellipsize(vod.title or vod.vod_id, 28),
            height=20,
            anchor="w",
            justify="left",
            text_color=p.text_primary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=13, weight="bold"),
        )
        title_lbl.pack(fill="x")

        ch_line = ctk.CTkFrame(text_col, fg_color="transparent")
        ch_line.pack(fill="x")

        disp_name = str(
            vod.extra.get("display_name")
            or (self._channel.display_name if self._channel else "")
            or vod.channel_slug
        )
        ctk.CTkLabel(
            ch_line,
            text=ellipsize(disp_name, 24),
            height=18,
            anchor="w",
            text_color=p.text_secondary,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(side="left", padx=(0, 5))

        if bool(vod.extra.get("is_partner", False)):
            ctk.CTkLabel(
                ch_line,
                text="",
                height=18,
                image=get_twitch_verified_icon(size=13),
            ).pack(side="left")

        cat = str(vod.extra.get("category") or "").strip()
        cat_txt = cat or "Twitch VOD"

        ctk.CTkLabel(
            text_col,
            text=ellipsize(cat_txt, 30),
            height=18,
            anchor="w",
            justify="left",
            text_color=p.text_muted,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        ).pack(fill="x")

        bind_clickable_tree(
            card,
            on_click=lambda v=vod: self._on_select_vod(v),
            on_middle_click=lambda v=vod: self._handle_middle_click_vod(v),
            on_enter=lambda tw=thumb_wrap: self._set_hovered_thumb(tw, _platform_accent("twitch", p)),
            on_leave=lambda tw=thumb_wrap: self._clear_hovered_thumb(tw),
        )
        return card

    @staticmethod
    def _inner_thumb_size(box_w: int) -> tuple[int, int]:
        """Kart iç boşluğu düşüldükten sonra kalan 16:9 görsel boyutu."""
        w = max(180, box_w - _BOX_PAD * 2 - 2)
        return w, int(round(w * 9.0 / 16.0))

    def _apply_thumb(
        self,
        gen: int,
        lbl: ctk.CTkLabel,
        pil_im: Any,
        w: int,
        h: int,
        plat: str,
        dur_txt: str,
        views_txt: str,
        age_txt: str,
        resume_ratio: float,
        url: str,
    ) -> None:
        if gen != self._render_gen or not lbl.winfo_exists():
            return
        img = self._media.render_vod_thumbnail(
            pil_im,
            w,
            h,
            platform=plat,
            duration_text=dur_txt,
            views_text=views_txt,
            age_text=age_txt,
            resume_ratio=resume_ratio,
            cache_tag=url,
            corner_radius=_THUMB_RADIUS,
        )
        lbl.configure(image=img)

    def _apply_box_art(self, gen: int, lbl: ctk.CTkLabel, pil_im: Any, url: str) -> None:
        if gen != self._render_gen or not lbl.winfo_exists():
            return
        lbl.configure(image=self._media.render_box_art(pil_im, width=38, height=50, cache_tag=url))

    def apply_theme(self, palette: ThemePalette) -> None:
        self.configure(fg_color=palette.bg)
        self.header.configure(fg_color=palette.surface)
        self.hdr_border.configure(fg_color=palette.divider)
        self.ch_name_lbl.configure(text_color=palette.text_primary)
        self.ch_sub_lbl.configure(text_color=palette.text_secondary)

        self._style_badge(palette)
        self.watch_live_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
        )

        self.scroll.configure(
            fg_color=palette.bg,
            scrollbar_button_color=palette.border,
            scrollbar_button_hover_color=palette.text_muted,
        )
        if self._channel is None or self._loading:
            return
        if self.winfo_viewable() or not self.winfo_ismapped():
            self._update_header(self._channel, self._subtitle())
            self._render_vods()
            return
        # Panel şu an başka bir ekranın arkasında: kartları geçiş animasyonunu bekletmeden sonra kur.
        if self._resize_after_id:
            self.after_cancel(self._resize_after_id)
        self._resize_after_id = self.after(450, self._rerender_after_theme)

    def _rerender_after_theme(self) -> None:
        self._resize_after_id = None
        if self.winfo_exists() and self._channel is not None and not self._loading:
            self._update_header(self._channel, self._subtitle())
            self._render_vods()
