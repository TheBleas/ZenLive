"""Sol kanal ve VOD yan paneli bileşenleri (_SidebarChannelList ve _SidebarMixin)."""

from __future__ import annotations

import logging
import re
import time
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import customtkinter as ctk

from assets.logo_assets import (
    get_close_x_icon,
    get_live_dot_icon,
    get_offline_eye_icon,
    get_plus_icon,
    get_refresh_icon,
)
from core.display import get_widget_scaling_factor
from core.i18n import get_language, t
from core.models import ChannelInfo, VodInfo
from themes.theme_manager import ThemePalette
from ui.motion import animations_enabled
from ui.player.chat_pane import _supports_kwarg
from ui.widgets import (
    BTN_RADIUS,
    FONT_FAMILY,
    apply_hover_border,
    attach_tooltip,
    ellipsize,
    extract_initials,
    format_compact_viewers,
    looks_like_script_or_code,
    refresh_hover_border,
)

if TYPE_CHECKING:
    from ui.app import ZenLiveApp

__all__ = ["_SidebarChannelList", "_SidebarMixin"]

_log = logging.getLogger(__name__)


class _SidebarChannelList(ctk.CTkFrame):
    """Yüzlerce kanal satırını tek bir tk.Canvas üzerinde sanallaştırarak ve öğeleri koruyarak çizer."""

    _ROW_H = 46
    _ROW_GAP = 2
    _STRIDE = 48
    _PAD_X = 2
    _PAD_TOP = 1
    _RADIUS = 8

    def __init__(
        self,
        master: Any,
        *,
        app: "ZenLiveApp",
        theme_manager: Any,
        media: Any,
        on_play_channel: Any,
        on_open_vods: Any,
        on_open_new_tab: Any,
        on_open_vods_new_tab: Any = None,
        on_remove_channel: Any = None,
    ) -> None:
        palette = theme_manager.current
        super().__init__(master, fg_color=palette.sidebar, corner_radius=0)
        self._app = app
        self._theme_manager = theme_manager
        self._media = media
        self._on_play_channel = on_play_channel
        self._on_open_vods = on_open_vods
        self._on_open_new_tab = on_open_new_tab
        self._on_open_vods_new_tab = on_open_vods_new_tab
        self._on_remove_channel = on_remove_channel

        self._channels: list[ChannelInfo] = []
        self._platform_id: str = "kick"
        self._active_key: str = ""
        self._palette: ThemePalette = palette
        self._scroll_y: int = 0
        self._synced_scroll_y: int = 0
        self._hover_idx: int = -1
        self._hover_on_name: bool = False
        self._hover_on_delete: bool = False
        self._cursor: str = ""
        self._row_name_boxes: dict[int, tuple[float, float, float, float]] = {}
        self._row_del_boxes: dict[int, tuple[float, float, float, float]] = {}
        self._rendered_rows: dict[int, dict[str, Any]] = {}
        self._shared_photo_refs: dict[str, Any] = {}
        self._empty_text_id: int | None = None
        self._last_canvas_size: tuple[int, int] = (0, 0)
        self._last_sb_range: tuple[float, float] = (-1.0, -1.0)
        self._data_sig: Any = None
        self._pending_avatar_keys: set[tuple[Any, ...]] = set()
        self._render_gen: int = 0
        self._ctx_menu: tk.Menu | None = None

        self._font_scale_sig: float = 0.0
        self._fonts: dict[str, tkfont.Font] = {}
        self._ensure_scaled_fonts(self._scale())

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=0)

        self.canvas = tk.Canvas(
            self,
            bd=0,
            highlightthickness=0,
            relief="flat",
            bg=palette.sidebar,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")

        self.scrollbar = ctk.CTkScrollbar(
            self,
            orientation="vertical",
            width=10,
            command=self._on_scrollbar,
            button_color=palette.border,
            button_hover_color=palette.text_muted,
        )
        self.scrollbar.grid(row=0, column=1, sticky="ns")

        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_left_click)
        self.canvas.bind("<Button-2>", self._on_middle_click)
        self.canvas.bind("<Button-3>", self._on_right_click)
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _ensure_scaled_fonts(self, sc: float) -> bool:
        sig = round(float(sc), 3)
        if sig == self._font_scale_sig and self._fonts:
            return False
        self._font_scale_sig = sig
        px = lambda base: -max(10, int(round(base * sc)))
        if not self._fonts:
            self._fonts = {
                "name": tkfont.Font(family=FONT_FAMILY, size=px(13), weight="bold"),
                "name_hover": tkfont.Font(family=FONT_FAMILY, size=px(13), weight="bold", underline=True),
                "cat": tkfont.Font(family=FONT_FAMILY, size=px(11), weight="normal"),
                "status_kick": tkfont.Font(family=FONT_FAMILY, size=px(12), weight="bold"),
                "status_twitch": tkfont.Font(family=FONT_FAMILY, size=px(12), weight="normal"),
                "empty": tkfont.Font(family=FONT_FAMILY, size=px(12), weight="normal"),
            }
        else:
            self._fonts["name"].configure(size=px(13))
            self._fonts["name_hover"].configure(size=px(13))
            self._fonts["cat"].configure(size=px(11))
            self._fonts["status_kick"].configure(size=px(12))
            self._fonts["status_twitch"].configure(size=px(12))
            self._fonts["empty"].configure(size=px(12))
        return True

    def refresh_dpi_scaling(self) -> None:
        if self._ensure_scaled_fonts(self._scale()):
            self._shared_photo_refs.clear()
            self._sync_viewport(full_reset=True)

    def _on_right_click(self, event: tk.Event) -> None:
        if self._on_remove_channel is None:
            return
        idx, _on_name, _on_del = self._hit_test(float(event.x), float(event.y))
        if idx < 0 or idx >= len(self._channels):
            return
        ch = self._channels[idx]
        p = self._palette
        if self._ctx_menu is not None:
            try:
                self._ctx_menu.destroy()
            except Exception:
                pass
        menu = tk.Menu(
            self,
            tearoff=0,
            bg=p.card,
            fg=p.text_primary,
            activebackground=p.surface_alt,
            activeforeground=p.danger,
            bd=1,
        )
        menu.add_command(
            label=t("sidebar.remove_channel", slug=ch.channel_slug),
            command=lambda target=ch: self._on_remove_channel(target),
        )
        self._ctx_menu = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self or event.widget is getattr(self, "_canvas", None):
            self.dispose()

    def dispose(self) -> None:
        self._rendered_rows.clear()
        self._shared_photo_refs.clear()
        self._row_name_boxes.clear()
        self._row_del_boxes.clear()
        self._pending_avatar_keys.clear()
        self._empty_text_id = None

    def _scale(self) -> float:
        try:
            return max(0.75, float(self._get_widget_scaling()))
        except Exception:
            return 1.0

    def _metrics(self) -> tuple[float, int, int, int, int, int]:
        sc = self._scale()
        row_h = max(24, int(round(self._ROW_H * sc)))
        stride = max(26, int(round(self._STRIDE * sc)))
        pad_x = max(1, int(round(self._PAD_X * sc)))
        pad_top = max(1, int(round(self._PAD_TOP * sc)))
        radius = max(3, int(round(self._RADIUS * sc)))
        return sc, row_h, stride, pad_x, pad_top, radius

    def set_data(
        self,
        platform_id: str,
        channels: list[ChannelInfo],
        active_key: str,
        palette: ThemePalette,
        *,
        reset_scroll: bool = False,
    ) -> None:
        plat = (platform_id or "kick").strip().lower()
        new_sig = (
            plat,
            palette.id,
            get_language(),
            tuple(self._row_sig(c) for c in channels),
        )
        if not reset_scroll and new_sig == self._data_sig:
            if active_key != self._active_key:
                old_key = self._active_key
                self._active_key = active_key
                for idx, entry in self._rendered_rows.items():
                    ck = entry["ch"].key
                    if ck == old_key or ck == active_key:
                        self._apply_row_visual_state(idx)
            return

        plat_or_theme_changed = plat != self._platform_id or palette.id != self._palette.id
        same_look = self._data_sig is not None and self._data_sig[:3] == new_sig[:3]
        self._platform_id = plat
        self._channels = list(channels)
        self._active_key = active_key
        self._palette = palette
        self._data_sig = new_sig
        if plat_or_theme_changed:
            self._render_gen += 1
            self._pending_avatar_keys.clear()
        if reset_scroll:
            self._scroll_y = 0
            self._hover_idx = -1
            self._hover_on_name = False
            self._hover_on_delete = False
            self._set_cursor("")
        if reset_scroll or not same_look:
            self._sync_viewport(full_reset=True)
            return
        self._drop_changed_rows()
        self._sync_viewport(full_reset=False)

    @staticmethod
    def _row_sig(ch: ChannelInfo) -> tuple[Any, ...]:
        return (
            ch.key,
            bool(ch.is_live),
            int(ch.viewer_count or 0),
            ch.category,
            ch.display_name,
            ch.avatar_url or "",
        )

    def _drop_changed_rows(self) -> None:
        """Yeni veride farklılaşan satırları siler; değişmeyen satırların çizimi yerinde kalır."""
        for idx in list(self._rendered_rows):
            entry = self._rendered_rows[idx]
            if idx < len(self._channels) and self._row_sig(self._channels[idx]) == entry["sig"]:
                entry["ch"] = self._channels[idx]
                self._apply_row_visual_state(idx)
                continue
            self.canvas.delete(entry["tag"])
            del self._rendered_rows[idx]
            self._row_name_boxes.pop(idx, None)
            self._row_del_boxes.pop(idx, None)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._palette = palette
        self._render_gen += 1
        self._pending_avatar_keys.clear()
        self._data_sig = None
        self.configure(fg_color=palette.sidebar)
        self.canvas.configure(bg=palette.sidebar)
        self.scrollbar.configure(
            button_color=palette.border,
            button_hover_color=palette.text_muted,
        )
        self._sync_viewport(full_reset=True)

    def _on_canvas_configure(self, event: tk.Event) -> None:
        vw = max(1, int(getattr(event, "width", 1)))
        vh = max(1, int(getattr(event, "height", 1)))
        prev_w, prev_h = self._last_canvas_size
        if (vw, vh) == (prev_w, prev_h):
            return
        self._last_canvas_size = (vw, vh)
        self._sync_viewport(full_reset=(vw != prev_w))

    def _set_cursor(self, cursor: str) -> None:
        if cursor != self._cursor:
            self._cursor = cursor
            try:
                self.canvas.configure(cursor=cursor)
            except Exception:
                pass

    def _draw_rounded_rect(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        radius: float,
        fill: str,
        *,
        tags: tuple[str, ...] = (),
        state: str = "normal",
    ) -> int:
        r = min(radius, max(1.0, (x1 - x0) * 0.5), max(1.0, (y1 - y0) * 0.5))
        pts = (
            x0 + r, y0,
            x0 + r, y0,
            x1 - r, y0,
            x1 - r, y0,
            x1, y0,
            x1, y0 + r,
            x1, y0 + r,
            x1, y1 - r,
            x1, y1 - r,
            x1, y1,
            x1 - r, y1,
            x1 - r, y1,
            x0 + r, y1,
            x0 + r, y1,
            x0, y1,
            x0, y1 - r,
            x0, y1 - r,
            x0, y0 + r,
            x0, y0 + r,
            x0, y0,
        )
        return self.canvas.create_polygon(
            pts,
            smooth=True,
            splinesteps=12,
            fill=fill,
            outline="",
            tags=tags,
            state=state,
        )

    def _clamp_scroll(self, total_h: float, vh: float) -> int:
        max_scroll = max(0, int(round(total_h - vh)))
        self._scroll_y = max(0, min(max_scroll, int(round(self._scroll_y))))
        return max_scroll

    def _update_scrollbar(self, total_h: float, vh: float) -> None:
        if total_h <= vh or total_h <= 0.0:
            lo, hi = 0.0, 1.0
        else:
            lo = max(0.0, min(1.0, self._scroll_y / total_h))
            hi = max(lo, min(1.0, (self._scroll_y + vh) / total_h))
        key = (round(lo, 4), round(hi, 4))
        if key != self._last_sb_range:
            self._last_sb_range = key
            self.scrollbar.set(lo, hi)

    def _on_scrollbar(self, *args: Any) -> None:
        if not args or not self._channels:
            return
        sc, _row_h, stride, _pad_x, _pad_top, _radius = self._metrics()
        vh = float(max(1, self.canvas.winfo_height()))
        total_h = float(len(self._channels) * stride + int(round(4 * sc)))
        max_scroll = max(0, int(round(total_h - vh)))
        if args[0] == "moveto":
            try:
                frac = float(args[1])
            except (TypeError, ValueError):
                return
            self._scroll_y = max(0, min(max_scroll, int(round(frac * total_h))))
        elif args[0] == "scroll":
            try:
                amount = int(args[1])
            except (TypeError, ValueError):
                return
            unit = args[2] if len(args) > 2 else "units"
            step = float(stride if unit == "units" else max(stride, vh * 0.85))
            self._scroll_y = max(0, min(max_scroll, int(round(self._scroll_y + amount * step))))
        self._sync_viewport(full_reset=False)

    def _hit_test(self, x: float, y: float) -> tuple[int, bool, bool]:
        if not self._channels:
            return -1, False, False
        _sc, _row_h, stride, pad_x, pad_top, _radius = self._metrics()
        vw = self.canvas.winfo_width()
        if x < pad_x or x > max(pad_x, vw - pad_x):
            return -1, False, False
        rel_y = y + self._scroll_y - pad_top
        if rel_y < 0:
            return -1, False, False
        idx = int(rel_y // stride)
        if idx < 0 or idx >= len(self._channels):
            return -1, False, False
        dbox = self._row_del_boxes.get(idx)
        on_delete = bool(dbox and dbox[0] <= x <= dbox[2] and dbox[1] <= y <= dbox[3])
        if on_delete:
            return idx, False, True
        box = self._row_name_boxes.get(idx)
        on_name = bool(box and box[0] <= x <= box[2] and box[1] <= y <= box[3])
        return idx, on_name, False

    def _apply_row_visual_state(self, idx: int) -> None:
        entry = self._rendered_rows.get(idx)
        if entry is None:
            return
        p = self._palette
        is_sel = entry["ch"].key == self._active_key
        is_hov = idx == self._hover_idx
        bg_id = entry["bg_id"]
        if is_sel:
            self.canvas.itemconfigure(bg_id, state="normal", fill=p.surface_alt)
        elif is_hov:
            self.canvas.itemconfigure(bg_id, state="normal", fill=p.card_hover)
        else:
            self.canvas.itemconfigure(bg_id, state="hidden")

        is_kick = self._platform_id == "kick"
        accent_hover = "#53FC18" if is_kick else "#BF94FF"
        name_hov = bool(is_hov and self._hover_on_name and not self._hover_on_delete and entry["is_live"])
        self.canvas.itemconfigure(
            entry["name_id"],
            fill=accent_hover if name_hov else p.text_primary,
            font=self._fonts["name_hover"] if name_hov else self._fonts["name"],
        )

        del_id = entry.get("del_id")
        if del_id is not None:
            del_photo = (
                self._shared_photo_refs.get("del_hover")
                if (is_hov and self._hover_on_delete)
                else self._shared_photo_refs.get("del_idle")
            )
            if del_photo is not None:
                self.canvas.itemconfigure(del_id, image=del_photo)

    def _on_mousewheel(self, event: tk.Event) -> None:
        if not self._channels:
            return
        sc, _row_h, stride, _pad_x, _pad_top, _radius = self._metrics()
        vh = float(max(1, self.canvas.winfo_height()))
        total_h = float(len(self._channels) * stride + int(round(4 * sc)))
        if total_h <= vh:
            return
        delta_units = float(getattr(event, "delta", 0)) / 120.0
        self._scroll_y = int(round(self._scroll_y - delta_units * int(round(72 * sc))))
        self._clamp_scroll(total_h, vh)
        self._sync_viewport(full_reset=False)

        idx, on_name, on_delete = self._hit_test(float(event.x), float(event.y))
        self._set_cursor("hand2" if idx >= 0 else "")
        if (
            idx != self._hover_idx
            or on_name != self._hover_on_name
            or on_delete != self._hover_on_delete
        ):
            prev_idx = self._hover_idx
            self._hover_idx = idx
            self._hover_on_name = on_name
            self._hover_on_delete = on_delete
            if prev_idx >= 0 and prev_idx != idx:
                self._apply_row_visual_state(prev_idx)
            if idx >= 0:
                self._apply_row_visual_state(idx)

    def _on_motion(self, event: tk.Event) -> None:
        idx, on_name, on_delete = self._hit_test(float(event.x), float(event.y))
        self._set_cursor("hand2" if idx >= 0 else "")
        if (
            idx != self._hover_idx
            or on_name != self._hover_on_name
            or on_delete != self._hover_on_delete
        ):
            prev_idx = self._hover_idx
            self._hover_idx = idx
            self._hover_on_name = on_name
            self._hover_on_delete = on_delete
            if prev_idx >= 0 and prev_idx != idx:
                self._apply_row_visual_state(prev_idx)
            if idx >= 0:
                self._apply_row_visual_state(idx)

    def _on_leave(self, _event: tk.Event) -> None:
        self._set_cursor("")
        if self._hover_idx != -1 or self._hover_on_name or self._hover_on_delete:
            prev_idx = self._hover_idx
            self._hover_idx = -1
            self._hover_on_name = False
            self._hover_on_delete = False
            if prev_idx >= 0:
                self._apply_row_visual_state(prev_idx)

    def _on_left_click(self, event: tk.Event) -> None:
        idx, on_name, on_delete = self._hit_test(float(event.x), float(event.y))
        if idx < 0 or idx >= len(self._channels):
            return
        ch = self._channels[idx]
        if on_delete and self._on_remove_channel is not None:
            self._on_remove_channel(ch)
            return
        if on_name or not ch.is_live:
            self._on_open_vods(ch)
        else:
            self._on_play_channel(ch)

    def _on_middle_click(self, event: tk.Event) -> None:
        idx, on_name, on_delete = self._hit_test(float(event.x), float(event.y))
        if on_delete or idx < 0 or idx >= len(self._channels):
            return
        ch = self._channels[idx]
        if on_name or not ch.is_live:
            if self._on_open_vods_new_tab is not None:
                self._on_open_vods_new_tab(ch)
        else:
            self._on_open_new_tab(ch)

    def _create_row_items(
        self,
        idx: int,
        *,
        vw: int,
        sc: float,
        row_h: int,
        stride: int,
        pad_x: int,
        pad_top: int,
        radius: int,
        is_kick: bool,
        av_size: int,
        mode: str,
        accent_hover: str,
        right_x: float,
        av_cx: float,
        text_x: float,
        offline_w: int,
        live_dot_photo: Any,
        eye_photo: Any,
        del_cx: float | None,
        del_idle_photo: Any,
        del_hover_photo: Any,
        get_cached: Any,
        fetch_async: Any,
        wrap_ctk: Any,
        gen: int,
    ) -> None:
        ch = self._channels[idx]
        p = self._palette
        tag = f"sb_r_{idx}"
        y0 = pad_top + idx * stride - self._scroll_y
        y1 = y0 + row_h
        cy = (y0 + y1) * 0.5
        is_sel = ch.key == self._active_key
        is_hov = idx == self._hover_idx

        bg_fill = p.surface_alt if is_sel else p.card_hover
        bg_state = "normal" if (is_sel or is_hov) else "hidden"
        bg_id = self._draw_rounded_rect(
            pad_x,
            y0,
            vw - pad_x,
            y1,
            radius,
            bg_fill,
            tags=(tag,),
            state=bg_state,
        )

        ring = "#53FC18" if (is_kick and ch.is_live) else None
        gray = (not is_kick) and (not ch.is_live)
        dim = 0.80 if gray else 1.0
        initials = extract_initials(ch.display_name or ch.channel_slug)
        url = ch.avatar_url or ""

        av_ctk = None
        if callable(get_cached):
            av_ctk = get_cached(
                url or None,
                initials,
                av_size,
                ring_color=ring,
                grayscale=gray,
                dim=dim,
                bg_color=p.surface_alt,
                fg_color=p.text_primary,
            )

        fkey: tuple[Any, ...] | None = None
        if av_ctk is None:
            av_ctk = self._media.render_circular_avatar(
                None,
                av_size,
                initials=initials,
                ring_color=ring,
                grayscale=gray,
                dim=dim,
                bg_color=p.surface_alt,
                fg_color=p.text_primary,
            )
            if url and callable(fetch_async) and callable(wrap_ctk):
                fkey = (url, initials, av_size, ring or "", gray, round(dim, 2), p.id)
                if fkey not in self._pending_avatar_keys:
                    self._pending_avatar_keys.add(fkey)

                    def _on_done(
                        pil_img: Any,
                        cache_key: tuple[Any, ...],
                        g: int = gen,
                        fk: tuple[Any, ...] = fkey,
                        sz: int = av_size,
                    ) -> None:
                        def _apply() -> None:
                            self._pending_avatar_keys.discard(fk)
                            if pil_img is None or g != self._render_gen or not self.winfo_exists():
                                return
                            ctk_img = wrap_ctk(cache_key, pil_img, (sz, sz))
                            cur_sc = self._scale()
                            cur_mode = "light" if self._palette.is_light else "dark"
                            new_photo = ctk_img.create_scaled_photo_image(cur_sc, cur_mode)
                            for row_entry in self._rendered_rows.values():
                                if row_entry.get("fkey") == fk:
                                    row_entry["av_photo"] = new_photo
                                    self.canvas.itemconfigure(row_entry["av_id"], image=new_photo)

                        self._app.call_ui(_apply)

                    fetch_async(
                        url,
                        initials,
                        av_size,
                        ring_color=ring,
                        grayscale=gray,
                        dim=dim,
                        bg_color=p.surface_alt,
                        fg_color=p.text_primary,
                        on_done=_on_done,
                    )

        av_photo = av_ctk.create_scaled_photo_image(sc, mode)
        av_id = self.canvas.create_image(av_cx, cy, image=av_photo, anchor="center", tags=(tag,))

        if ch.is_live:
            v_txt = format_compact_viewers(ch.viewer_count) if ch.viewer_count > 0 else t("sidebar.live_fallback_cat")
            v_font = self._fonts["status_kick"] if is_kick else self._fonts["status_twitch"]
            self.canvas.create_text(
                right_x,
                cy,
                text=v_txt,
                anchor="e",
                fill=p.text_primary,
                font=v_font,
                tags=(tag,),
            )
            v_w = v_font.measure(v_txt)
            self.canvas.create_image(
                right_x - v_w - int(round(9 * sc)),
                cy,
                image=live_dot_photo,
                anchor="center",
                tags=(tag,),
            )
            right_edge = right_x - v_w - int(round(18 * sc))
        elif is_kick and eye_photo is not None:
            self.canvas.create_image(
                right_x,
                cy,
                image=eye_photo,
                anchor="e",
                tags=(tag,),
            )
            right_edge = right_x - int(round(22 * sc))
        else:
            self.canvas.create_text(
                right_x,
                cy,
                text=t("sidebar.offline"),
                anchor="e",
                fill=p.text_secondary,
                font=self._fonts["status_twitch"],
                tags=(tag,),
            )
            right_edge = right_x - offline_w - int(round(6 * sc))

        del_id: int | None = None
        if del_cx is not None and del_idle_photo is not None:
            del_hov = bool(is_hov and self._hover_on_delete)
            del_id = self.canvas.create_image(
                del_cx,
                cy,
                image=del_hover_photo if del_hov else del_idle_photo,
                anchor="center",
                tags=(tag,),
            )
            self._row_del_boxes[idx] = (
                del_cx - int(round(11 * sc)),
                y0 + int(round(5 * sc)),
                del_cx + int(round(11 * sc)),
                y1 - int(round(5 * sc)),
            )

        name_str = ellipsize(ch.display_name, 16 if ch.is_live else 18)
        name_hov = is_hov and self._hover_on_name and not self._hover_on_delete and ch.is_live
        name_font = self._fonts["name_hover"] if name_hov else self._fonts["name"]
        name_color = accent_hover if name_hov else p.text_primary

        if ch.is_live:
            name_y = y0 + int(round(15 * sc))
            cat_y = y0 + int(round(32 * sc))
            name_id = self.canvas.create_text(
                text_x,
                name_y,
                text=name_str,
                anchor="w",
                fill=name_color,
                font=name_font,
                tags=(tag,),
            )
            self.canvas.create_text(
                text_x,
                cat_y,
                text=ellipsize(ch.category or "Canlı", 19),
                anchor="w",
                fill=p.text_secondary,
                font=self._fonts["cat"],
                tags=(tag,),
            )
            name_w = name_font.measure(name_str)
            self._row_name_boxes[idx] = (
                text_x,
                y0 + int(round(4 * sc)),
                min(right_edge, text_x + name_w + int(round(4 * sc))),
                y0 + int(round(25 * sc)),
            )
        else:
            name_id = self.canvas.create_text(
                text_x,
                cy,
                text=name_str,
                anchor="w",
                fill=name_color,
                font=name_font,
                tags=(tag,),
            )
            name_w = name_font.measure(name_str)
            self._row_name_boxes[idx] = (
                text_x,
                y0 + int(round(10 * sc)),
                min(right_edge, text_x + name_w + int(round(4 * sc))),
                y1 - int(round(10 * sc)),
            )

        self._rendered_rows[idx] = {
            "tag": tag,
            "ch": ch,
            "sig": self._row_sig(ch),
            "bg_id": bg_id,
            "av_id": av_id,
            "name_id": name_id,
            "del_id": del_id,
            "is_live": bool(ch.is_live),
            "fkey": fkey,
            "av_photo": av_photo,
        }

    def _sync_viewport(self, *, full_reset: bool = False) -> None:
        if not self.winfo_exists():
            return
        vw = max(1, self.canvas.winfo_width())
        vh = max(1, self.canvas.winfo_height())
        sc, row_h, stride, pad_x, pad_top, radius = self._metrics()
        if self._ensure_scaled_fonts(sc):
            full_reset = True
        p = self._palette

        if full_reset:
            self.canvas.delete("all")
            self._rendered_rows.clear()
            self._row_name_boxes.clear()
            self._row_del_boxes.clear()
            self._shared_photo_refs.clear()
            self._empty_text_id = None
            self._synced_scroll_y = self._scroll_y

        if not self._channels:
            if self._rendered_rows:
                for entry in self._rendered_rows.values():
                    self.canvas.delete(entry["tag"])
                self._rendered_rows.clear()
                self._row_name_boxes.clear()
                self._row_del_boxes.clear()
            self._scroll_y = 0
            self._synced_scroll_y = 0
            self._update_scrollbar(0.0, float(vh))
            empty_x = vw * 0.5
            empty_y = int(round(36 * sc))
            empty_w = max(120, vw - int(round(24 * sc)))
            if self._empty_text_id is None:
                self._empty_text_id = self.canvas.create_text(
                    empty_x,
                    empty_y,
                    text=t("sidebar.empty"),
                    anchor="n",
                    justify="center",
                    width=empty_w,
                    fill=p.text_muted,
                    font=self._fonts["empty"],
                )
            else:
                self.canvas.coords(self._empty_text_id, empty_x, empty_y)
                self.canvas.itemconfigure(self._empty_text_id, text=t("sidebar.empty"), width=empty_w, fill=p.text_muted)
            return

        if self._empty_text_id is not None:
            self.canvas.delete(self._empty_text_id)
            self._empty_text_id = None

        total_h = float(len(self._channels) * stride + int(round(4 * sc)))
        self._clamp_scroll(total_h, float(vh))
        self._update_scrollbar(total_h, float(vh))

        dy = self._synced_scroll_y - self._scroll_y
        self._synced_scroll_y = self._scroll_y

        first_idx = max(0, int(self._scroll_y // stride) - 1)
        last_idx = min(len(self._channels), int((self._scroll_y + vh) // stride) + 2)

        for old_idx in [k for k in self._rendered_rows if k < first_idx or k >= last_idx]:
            entry = self._rendered_rows.pop(old_idx)
            self.canvas.delete(entry["tag"])
            self._row_name_boxes.pop(old_idx, None)
            self._row_del_boxes.pop(old_idx, None)

        if dy != 0 and self._rendered_rows:
            for keep_idx, entry in self._rendered_rows.items():
                self.canvas.move(entry["tag"], 0, dy)
                box = self._row_name_boxes.get(keep_idx)
                if box is not None:
                    self._row_name_boxes[keep_idx] = (box[0], box[1] + dy, box[2], box[3] + dy)
                dbox = self._row_del_boxes.get(keep_idx)
                if dbox is not None:
                    self._row_del_boxes[keep_idx] = (dbox[0], dbox[1] + dy, dbox[2], dbox[3] + dy)

        if not any(idx not in self._rendered_rows for idx in range(first_idx, last_idx)):
            return

        is_kick = self._platform_id == "kick"
        av_size = 34 if is_kick else 32
        mode = "light" if p.is_light else "dark"
        accent_hover = "#53FC18" if is_kick else "#BF94FF"
        live_dot_color = "#53FC18" if is_kick else "#EB0400"

        live_dot_photo = self._shared_photo_refs.get("live_dot")
        if live_dot_photo is None:
            live_dot_photo = get_live_dot_icon(live_dot_color, size=8).create_scaled_photo_image(sc, mode)
            self._shared_photo_refs["live_dot"] = live_dot_photo

        eye_photo = self._shared_photo_refs.get("eye")
        if is_kick and eye_photo is None:
            eye_photo = get_offline_eye_icon(p.text_muted, size=16).create_scaled_photo_image(sc, mode)
            self._shared_photo_refs["eye"] = eye_photo

        get_cached = getattr(self._media, "get_cached_avatar_ctk", None)
        fetch_async = getattr(self._media, "fetch_avatar_async", None)
        wrap_ctk = getattr(self._media, "wrap_pil_ctk", None)

        show_del = self._on_remove_channel is not None
        del_idle_photo = None
        del_hover_photo = None
        del_cx: float | None = None
        if show_del:
            del_idle_photo = self._shared_photo_refs.get("del_idle")
            if del_idle_photo is None:
                del_idle_photo = get_close_x_icon(
                    p.text_muted,
                    size=11,
                    alpha=0.50,
                ).create_scaled_photo_image(sc, mode)
                self._shared_photo_refs["del_idle"] = del_idle_photo
            del_hover_photo = self._shared_photo_refs.get("del_hover")
            if del_hover_photo is None:
                glow_col = p.accent if not p.is_light else p.border_focus
                del_hover_photo = get_close_x_icon(
                    p.text_primary,
                    size=13,
                    glow_color=glow_col,
                    glow_alpha=1.0,
                    alpha=1.0,
                ).create_scaled_photo_image(sc, mode)
                self._shared_photo_refs["del_hover"] = del_hover_photo
            del_cx = vw - pad_x - int(round(12 * sc))
            right_x = del_cx - int(round(13 * sc))
        else:
            right_x = vw - pad_x - int(round(8 * sc))

        gen = self._render_gen
        av_cx = pad_x + int(round((8 + av_size * 0.5) * sc))
        text_x = pad_x + int(round((8 + av_size + 9) * sc))
        offline_w = self._fonts["status_twitch"].measure("Çevrimdışı") if not is_kick else 0

        for idx in range(first_idx, last_idx):
            if idx in self._rendered_rows:
                continue
            self._create_row_items(
                idx,
                vw=vw,
                sc=sc,
                row_h=row_h,
                stride=stride,
                pad_x=pad_x,
                pad_top=pad_top,
                radius=radius,
                is_kick=is_kick,
                av_size=av_size,
                mode=mode,
                accent_hover=accent_hover,
                right_x=right_x,
                av_cx=av_cx,
                text_x=text_x,
                offline_w=offline_w,
                live_dot_photo=live_dot_photo,
                eye_photo=eye_photo,
                del_cx=del_cx,
                del_idle_photo=del_idle_photo,
                del_hover_photo=del_hover_photo,
                get_cached=get_cached,
                fetch_async=fetch_async,
                wrap_ctk=wrap_ctk,
                gen=gen,
            )


class _SidebarMixin:
    """PlayerView sol kanal/VOD yan paneli inşa ve etkileşim metotları."""

    _ADD_DRAWER_HEIGHT = 46
    _ADD_DRAWER_ERR_HEIGHT = 62
    _ADD_DRAWER_OPEN_MS = 260
    _ADD_DRAWER_CLOSE_MS = 150

    def _build_left_sidebar(self) -> None:
        self._add_drawer_open: bool = False
        self._add_drawer_p: float = 0.0  # 0: sol kenarın dışında, 1: tamamen açık
        self._add_drawer_anim_id: str | None = None
        self._add_btn_hovered: bool = False
        self._add_btn_hover_p: float = 0.0
        self._add_btn_anim_id: str | None = None
        self._refresh_btn_hovered: bool = False
        self._refresh_btn_hover_p: float = 0.0
        self._refresh_btn_anim_id: str | None = None
        self._add_outside_bind_id: str | None = None

        self.left_sidebar = ctk.CTkFrame(self, width=268, corner_radius=0, border_width=0)
        self.left_sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self.left_sidebar.grid_propagate(False)
        self.left_sidebar.grid_rowconfigure(3, weight=1)
        self.left_sidebar.grid_columnconfigure(0, weight=1)

        # Satır 0: Platform başlığı + (+) kanal ekle butonu + yenileme butonu
        sb_hdr = ctk.CTkFrame(self.left_sidebar, fg_color="transparent")
        sb_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        sb_hdr.grid_columnconfigure(1, weight=1)

        self.sb_plat_logo = ctk.CTkLabel(sb_hdr, text="")
        self.sb_plat_logo.grid(row=0, column=0, padx=(2, 8))

        self.sb_plat_title = ctk.CTkLabel(
            sb_hdr,
            text=t("sidebar.channels"),
            anchor="w",
            font=ctk.CTkFont(family=FONT_FAMILY, size=15, weight="bold"),
        )
        self.sb_plat_title.grid(row=0, column=1, sticky="w")

        self.sb_add_btn = ctk.CTkButton(
            sb_hdr,
            text="",
            width=32,
            height=32,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color="transparent",
            hover=False,
            command=self._toggle_add_drawer,
        )
        self.sb_add_btn.grid(row=0, column=2, sticky="e", padx=(4, 2))
        self.sb_add_btn.bind("<Enter>", lambda _e: self._on_add_btn_enter(), add="+")
        self.sb_add_btn.bind("<Leave>", lambda _e: self._on_add_btn_leave(), add="+")

        self.sb_refresh_btn = ctk.CTkButton(
            sb_hdr,
            text="",
            width=32,
            height=32,
            corner_radius=BTN_RADIUS,
            border_width=0,
            fg_color="transparent",
            hover=False,
            cursor="hand2",
            command=self._on_sidebar_refresh_click,
        )
        self.sb_refresh_btn.grid(row=0, column=3, sticky="e", padx=(2, 0))
        self.sb_refresh_btn.bind("<Enter>", lambda _e: self._on_refresh_btn_enter(), add="+")
        self.sb_refresh_btn.bind("<Leave>", lambda _e: self._on_refresh_btn_leave(), add="+")
        self._apply_refresh_btn_visual(0.0)
        attach_tooltip(self.sb_refresh_btn, lambda: t("sidebar.refresh_tooltip"), self.theme_manager)

        # Kanal ekleme kutusu: + düğmesinin altındaki sekme satırının üstüne soldan kayar, listeyi itmez
        self.sb_add_drawer = ctk.CTkFrame(
            self.left_sidebar,
            height=self._ADD_DRAWER_HEIGHT,
            corner_radius=0,
            fg_color="transparent",
        )
        self.sb_add_drawer.pack_propagate(False)

        self.sb_add_pill = ctk.CTkFrame(
            self.sb_add_drawer,
            corner_radius=12,
            border_width=1,
            height=38,
        )
        self.sb_add_pill.pack(fill="x", padx=12, pady=(0, 2))
        self.sb_add_pill.pack_propagate(False)

        self.sb_add_entry = ctk.CTkEntry(
            self.sb_add_pill,
            height=30,
            border_width=0,
            fg_color="transparent",
            placeholder_text=t("sidebar.add_placeholder"),
            font=ctk.CTkFont(family=FONT_FAMILY, size=12),
        )
        self.sb_add_entry.pack(side="left", fill="both", expand=True, padx=(10, 4), pady=3)
        self.sb_add_entry.bind("<Return>", lambda _e: self._submit_sidebar_add_channel())
        self.sb_add_entry.bind("<Escape>", lambda _e: self._close_add_drawer())

        self.sb_add_submit_btn = ctk.CTkButton(
            self.sb_add_pill,
            text=t("sidebar.add_btn"),
            width=48,
            height=28,
            corner_radius=9,
            border_width=0,
            font=ctk.CTkFont(family=FONT_FAMILY, size=11, weight="bold"),
            command=self._submit_sidebar_add_channel,
        )
        self.sb_add_submit_btn.pack(side="right", padx=(0, 5), pady=4)
        apply_hover_border(self.sb_add_submit_btn, self.theme_manager)

        self.sb_add_err_lbl = ctk.CTkLabel(
            self.sb_add_drawer,
            text="",
            anchor="w",
            height=16,
            font=ctk.CTkFont(family=FONT_FAMILY, size=10, weight="bold"),
        )

        # Satır 2: Sekme seçici: Canlı Kanallar / VOD'lar
        self.sb_tab_bar = ctk.CTkFrame(self.left_sidebar, corner_radius=9, height=38)
        self.sb_tab_bar.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        self.sb_tab_bar.grid_columnconfigure((0, 1), weight=1)

        self._sidebar_tab: str = "live"  # "live" | "vods"
        self.sb_tab_live_btn = ctk.CTkButton(
            self.sb_tab_bar,
            text=t("sidebar.tab_live"),
            height=30,
            corner_radius=7,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._switch_sidebar_tab("live"),
        )
        self.sb_tab_live_btn.grid(row=0, column=0, sticky="ew", padx=(4, 2), pady=4)

        self.sb_tab_vod_btn = ctk.CTkButton(
            self.sb_tab_bar,
            text=t("sidebar.tab_vods"),
            height=30,
            corner_radius=7,
            font=ctk.CTkFont(family=FONT_FAMILY, size=12, weight="bold"),
            command=lambda: self._switch_sidebar_tab("vods"),
        )
        self.sb_tab_vod_btn.grid(row=0, column=1, sticky="ew", padx=(2, 4), pady=4)

        # Sağ kenar 1px ayırıcı
        self.sb_right_border = ctk.CTkFrame(self.left_sidebar, width=1, corner_radius=0)
        self.sb_right_border.place(relx=1.0, rely=0.0, relheight=1.0, anchor="ne")

        # Satır 3: Kanal Listesi Bölmesi (her zaman görünür)
        self.sb_live_pane = ctk.CTkFrame(self.left_sidebar, fg_color="transparent")
        self.sb_live_pane.grid(row=3, column=0, sticky="nsew", padx=(0, 1))
        self.sb_live_pane.grid_rowconfigure(0, weight=1)
        self.sb_live_pane.grid_columnconfigure(0, weight=1)

        self.sb_channel_list = _SidebarChannelList(
            self.sb_live_pane,
            app=self.app,
            theme_manager=self.theme_manager,
            media=self._media,
            on_play_channel=self.play_channel,
            on_open_vods=self.open_channel_vods,
            on_open_new_tab=self.open_channel_in_new_tab,
            on_open_vods_new_tab=self.open_channel_vods_in_new_tab,
            on_remove_channel=self._remove_sidebar_channel,
        )
        self.sb_channel_list.grid(row=0, column=0, sticky="nsew", padx=4, pady=(2, 6))

    def _remove_sidebar_channel(self, channel: ChannelInfo) -> None:
        user = self.app.current_user
        if user is None:
            return
        self.app.remove_channel(channel)
        self.app.toast.show(f"@{channel.channel_slug} listeden kaldırıldı.", kind="info")

    def _apply_add_btn_visual(self, progress: float) -> None:
        if not hasattr(self, "sb_add_btn") or not self.sb_add_btn.winfo_exists():
            return
        p = self.theme_manager.current
        prog = max(0.0, min(1.0, float(progress)))
        self._add_btn_hover_p = prog
        active_or_hov = prog > 0.05 or self._add_drawer_open
        size_px = int(round(16 + 4 * prog))
        glow_col = p.accent if not p.is_light else p.border_focus
        icon_col = p.text_primary if active_or_hov else p.text_secondary
        self.sb_add_btn.configure(
            image=get_plus_icon(
                color=icon_col,
                size=size_px,
                glow_color=glow_col,
                glow_alpha=max(prog, 0.7 if self._add_drawer_open else 0.0),
            ),
            fg_color="transparent",
            border_width=0,
        )

    def _animate_add_btn_hover(self, target: float) -> None:
        if self._add_btn_anim_id:
            try:
                self.after_cancel(self._add_btn_anim_id)
            except Exception:
                pass
            self._add_btn_anim_id = None
        if not self.winfo_exists():
            return
        start_p = self._add_btn_hover_p
        delta = target - start_p
        if abs(delta) < 0.02:
            self._apply_add_btn_visual(target)
            return
        steps = 6
        step_ms = 18

        def _tick(step: int) -> None:
            self._add_btn_anim_id = None
            if not self.winfo_exists():
                return
            t = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t) ** 2
            cur_p = target if step >= steps else (start_p + delta * eased)
            self._apply_add_btn_visual(cur_p)
            if step < steps:
                self._add_btn_anim_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def _on_add_btn_enter(self) -> None:
        self._add_btn_hovered = True
        self._animate_add_btn_hover(1.0)

    def _on_add_btn_leave(self) -> None:
        try:
            mx, my = self.sb_add_btn.winfo_pointerxy()
            rx = self.sb_add_btn.winfo_rootx()
            ry = self.sb_add_btn.winfo_rooty()
            rw = self.sb_add_btn.winfo_width()
            rh = self.sb_add_btn.winfo_height()
            if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                return
        except Exception:
            pass
        self._add_btn_hovered = False
        self._animate_add_btn_hover(0.6 if self._add_drawer_open else 0.0)

    def _apply_refresh_btn_visual(self, progress: float) -> None:
        if not hasattr(self, "sb_refresh_btn") or not self.sb_refresh_btn.winfo_exists():
            return
        p = self.theme_manager.current
        prog = max(0.0, min(1.0, float(progress)))
        self._refresh_btn_hover_p = prog
        spinning = bool(getattr(self, "_sb_refresh_after_id", None) or getattr(self, "_sb_refresh_continuous", False))
        eff = max(prog, 0.45 if spinning else 0.0)
        lit = eff > 0.05
        glow_col = p.accent if not p.is_light else p.border_focus
        icon_col = p.text_primary if lit else p.text_secondary
        alpha = round(0.68 + 0.32 * min(1.0, eff / 0.45), 2) if eff > 0.0 else 0.68
        self.sb_refresh_btn.configure(
            image=get_refresh_icon(
                icon_col,
                angle=getattr(self, "_sb_refresh_angle", 0),
                size=16,
                glow_color=glow_col,
                glow_alpha=eff,
                pad=4,
                alpha=alpha,
            ),
            fg_color="transparent",
            border_width=0,
        )

    def _animate_refresh_btn_hover(self, target: float) -> None:
        if self._refresh_btn_anim_id:
            try:
                self.after_cancel(self._refresh_btn_anim_id)
            except Exception:
                pass
            self._refresh_btn_anim_id = None
        if not self.winfo_exists():
            return
        start_p = self._refresh_btn_hover_p
        delta = target - start_p
        if abs(delta) < 0.02:
            self._apply_refresh_btn_visual(target)
            return
        steps = 6
        step_ms = 18

        def _tick(step: int) -> None:
            self._refresh_btn_anim_id = None
            if not self.winfo_exists():
                return
            t_val = min(1.0, step / float(steps))
            eased = 1.0 - (1.0 - t_val) ** 2
            cur_p = target if step >= steps else (start_p + delta * eased)
            self._apply_refresh_btn_visual(cur_p)
            if step < steps:
                self._refresh_btn_anim_id = self.after(step_ms, lambda s=step + 1: _tick(s))

        _tick(1)

    def _on_refresh_btn_enter(self) -> None:
        self._refresh_btn_hovered = True
        self._animate_refresh_btn_hover(1.0)

    def _on_refresh_btn_leave(self) -> None:
        try:
            mx, my = self.sb_refresh_btn.winfo_pointerxy()
            rx = self.sb_refresh_btn.winfo_rootx()
            ry = self.sb_refresh_btn.winfo_rooty()
            rw = self.sb_refresh_btn.winfo_width()
            rh = self.sb_refresh_btn.winfo_height()
            if rx <= mx < (rx + rw) and ry <= my < (ry + rh):
                return
        except Exception:
            pass
        self._refresh_btn_hovered = False
        self._animate_refresh_btn_hover(0.0)

    def _bind_add_drawer_outside_click(self) -> None:
        self._unbind_add_drawer_outside_click()
        try:
            self._add_outside_bind_id = self.app.bind(
                "<Button-1>",
                self._on_app_click_outside_add_drawer,
                add="+",
            )
        except Exception:
            self._add_outside_bind_id = None

    def _unbind_add_drawer_outside_click(self) -> None:
        bid = getattr(self, "_add_outside_bind_id", None)
        if bid:
            try:
                self.app.unbind("<Button-1>", bid)
            except Exception:
                pass
            self._add_outside_bind_id = None

    def _is_in_widget_subtree(self, widget: Any, root_target: Any) -> bool:
        curr = widget
        while curr is not None:
            if curr is root_target:
                return True
            try:
                parent_name = curr.winfo_parent()
            except Exception:
                break
            if not parent_name:
                break
            try:
                curr = curr.nametowidget(parent_name)
            except Exception:
                break
        return False

    def _on_app_click_outside_add_drawer(self, event: tk.Event) -> None:
        if not self._add_drawer_open:
            self._unbind_add_drawer_outside_click()
            return
        w = getattr(event, "widget", None)
        if w is not None and (
            self._is_in_widget_subtree(w, self.sb_add_drawer)
            or self._is_in_widget_subtree(w, self.sb_add_btn)
        ):
            return
        self._close_add_drawer()

    def _toggle_add_drawer(self) -> None:
        if self._add_drawer_open:
            self._close_add_drawer()
        else:
            self._open_add_drawer()

    def _set_add_drawer_error(self, msg: str) -> None:
        p = self.theme_manager.current
        if msg:
            self.sb_add_err_lbl.configure(text=msg, text_color=p.danger)
            self.sb_add_err_lbl.pack(fill="x", padx=16, pady=(0, 2))
            self.sb_add_pill.configure(border_color=p.danger)
            target_h = self._ADD_DRAWER_ERR_HEIGHT
        else:
            self.sb_add_err_lbl.pack_forget()
            self.sb_add_err_lbl.configure(text="")
            self.sb_add_pill.configure(border_color=p.border_focus)
            target_h = self._ADD_DRAWER_HEIGHT
        self.sb_add_drawer.configure(height=target_h)
        if self.sb_add_drawer.winfo_manager():
            self._place_add_drawer()

    def _place_add_drawer(self) -> None:
        top = self.sb_tab_bar.winfo_y() / get_widget_scaling_factor(self.left_sidebar)
        self.sb_add_drawer.place(relx=self._add_drawer_p - 1.0, rely=0.0, y=top, anchor="nw", relwidth=1.0)

    def _cancel_add_drawer_anim(self) -> None:
        if self._add_drawer_anim_id:
            try:
                self.after_cancel(self._add_drawer_anim_id)
            except Exception:
                pass
            self._add_drawer_anim_id = None

    def _slide_add_drawer(self, target: float) -> None:
        """Kutuyu bulunduğu yerden hedefe kaydırır; kapanırken sonunda ekrandan kaldırır."""
        self._cancel_add_drawer_anim()
        start = self._add_drawer_p
        opening = target > start
        duration = float(self._ADD_DRAWER_OPEN_MS if opening else self._ADD_DRAWER_CLOSE_MS)
        if not animations_enabled():
            duration = 0.0
        last = time.perf_counter()
        elapsed = 0.0

        def _tick() -> None:
            nonlocal last, elapsed
            self._add_drawer_anim_id = None
            if not self.winfo_exists():
                return
            now = time.perf_counter()
            elapsed += min(16.0, (now - last) * 1000.0)  # Geciken kare hareketi sıçratmaz
            last = now
            t = 1.0 if duration <= 0 else min(1.0, elapsed / duration)
            self._add_drawer_p = start + (target - start) * (1.0 - (1.0 - t) ** 3 if opening else t * t)
            if t >= 1.0:
                self._add_drawer_p = target
                if target <= 0.0:
                    self.sb_add_drawer.place_forget()
                    return
            self._place_add_drawer()
            if t < 1.0:
                self._add_drawer_anim_id = self.after(10, _tick)

        _tick()

    def _open_add_drawer(self) -> None:
        self._add_drawer_open = True
        self._style_add_drawer(self.theme_manager.current)
        self._set_add_drawer_error("")
        self.sb_add_drawer.lift()
        self.sb_right_border.lift()
        self._slide_add_drawer(1.0)
        self._animate_add_btn_hover(1.0 if self._add_btn_hovered else 0.7)
        self._bind_add_drawer_outside_click()
        try:
            self.after(30, lambda: self.winfo_exists() and self._add_drawer_open and self.sb_add_entry.focus_set())
        except Exception:
            pass

    def _close_add_drawer(self, *, immediate: bool = False) -> None:
        was_open = self._add_drawer_open or bool(self.sb_add_drawer.winfo_manager())
        self._add_drawer_open = False
        self._unbind_add_drawer_outside_click()
        self._set_add_drawer_error("")
        self._animate_add_btn_hover(1.0 if self._add_btn_hovered else 0.0)
        if not was_open:
            return
        if immediate:
            self._cancel_add_drawer_anim()
            self._add_drawer_p = 0.0
            self.sb_add_drawer.place_forget()
            return
        self._slide_add_drawer(0.0)

    def _style_add_drawer(self, palette: ThemePalette) -> None:
        if not hasattr(self, "sb_add_pill"):
            return
        self.sb_add_drawer.configure(fg_color=self.left_sidebar.cget("fg_color"))
        self.sb_add_pill.configure(
            fg_color=palette.surface_alt if palette.id == "oled_black" else palette.surface,
            border_color=palette.border_focus,
        )
        self.sb_add_entry.configure(
            text_color=palette.text_primary,
            placeholder_text_color=palette.text_muted,
        )
        self.sb_add_submit_btn.configure(
            fg_color=palette.accent,
            hover_color=palette.accent_hover,
            text_color=palette.accent_fg,
        )
        refresh_hover_border(self.sb_add_submit_btn, palette)

    def _submit_sidebar_add_channel(self) -> None:
        user = self.app.current_user
        if user is None:
            return
        raw = self.sb_add_entry.get().strip()
        if not raw:
            self._set_add_drawer_error("Kanal adı veya bağlantısı girin.")
            return
        if looks_like_script_or_code(raw):
            self._set_add_drawer_error("Kod yerine kanal adı veya URL girin.")
            return

        provider = self.app.registry.get(self.platform_id)
        tokens = [t.strip() for t in re.split(r"[\s,;]+", raw) if t.strip()]
        added_slugs: list[str] = []
        for tok in tokens:
            slug = provider.normalize_channel(tok) if provider else tok.lower()
            if not slug or len(slug) < 2:
                continue
            self.app.db.add_manual_channel(
                user_id=user.id,
                platform=self.platform_id,
                channel_slug=slug,
                display_name=slug,
                source="manual",
            )
            added_slugs.append(slug)

        if not added_slugs:
            self._set_add_drawer_error("Geçerli bir kanal kullanıcı adı girin.")
            return

        self.app.db.checkpoint()
        self.sb_add_entry.delete(0, "end")
        self._close_add_drawer()
        self.app.reload_channels_from_db()
        self.app.poller.refresh_now(sync_follows=False)
        if len(added_slugs) == 1:
            self.app.toast.show(f"@{added_slugs[0]} takip listesine eklendi.", kind="success")
        else:
            self.app.toast.show(f"{len(added_slugs)} kanal takip listesine eklendi.", kind="success")

    def _switch_sidebar_tab(self, tab: str) -> None:
        if tab != "vods":
            self._leave_vod_list_tab()
            return
        if self._vod_panel_open:
            return
        target = (
            self.active_channel
            if (self.active_channel and self.active_channel.platform == self.platform_id)
            else next((c for c in self.app.channels if c.platform == self.platform_id), None)
        )
        if target is None:
            self.app.toast.show(
                "Önce soldan bir kanal seçin.",
                kind="warning",
            )
            return
        self.open_channel_vods(target)

    def _leave_vod_list_tab(self) -> None:
        """VOD listesi sekmesinden canlı yayına döner: önce sekmenin eski yayını, sonra kanalın kendisi."""
        tab = next((t for t in self._stream_tabs if t.tab_id == self._active_tab_id), None)
        if tab is None or not tab.is_vod_list:
            return
        by_key = {c.key: c for c in self.app.channels}
        for candidate in (tab.origin_channel, tab.channel):
            if candidate is None:
                continue
            fresh = by_key.get(candidate.key, candidate)
            if fresh.is_live:
                self.play_channel(fresh)
                return
        other = next((t for t in self._stream_tabs if not t.is_vod_list), None)
        if other is not None:
            self.switch_stream_tab(other.tab_id)
            return
        self.app.toast.show(
            f"{tab.channel.display_name if tab.channel else 'Kanal'} şu an canlı yayında değil.",
            kind="info",
            duration_ms=2400,
        )

    def open_channel_vods(self, channel: ChannelInfo) -> None:
        """Kanalın geçmiş yayınlarını etkin sekmede açar; liste başka bir sekmede açıksa o sekmeye geçer."""
        tab_id = self._make_tab_id(channel.platform, channel, None, vod_list=True)
        if not any(tb.tab_id == tab_id for tb in self._stream_tabs):
            if self._fs_helper.active:
                self.exit_fullscreen()
            prev = next((tb for tb in self._stream_tabs if tb.tab_id == self._active_tab_id), None)
            origin: ChannelInfo | None = None
            if prev is not None:
                origin = prev.origin_channel if prev.is_vod_list else (None if prev.is_vod else prev.channel)
            self._save_active_tab_state()
            self._cancel_video_pointer_gesture(restore_speed=True, immediate_hide=True)
            tab = self._upsert_stream_tab(
                channel.platform,
                channel=channel,
                vod=None,
                activate=False,
                replace_active=True,
                vod_list=True,
            )
            tab.origin_channel = origin
        self.switch_stream_tab(tab_id)

    def open_channel_vods_in_new_tab(self, channel: ChannelInfo) -> None:
        """Kanalın geçmiş yayınlarını etkin sekmeyi değiştirmeden arka planda yeni sekmede açar."""
        if self._active_tab_id is None:
            self.open_channel_vods(channel)
            return
        tab_id = self._make_tab_id(channel.platform, channel, None, vod_list=True)
        already_open = any(tb.tab_id == tab_id for tb in self._stream_tabs)
        if not already_open:
            tab = self._upsert_stream_tab(
                channel.platform,
                channel=channel,
                vod=None,
                activate=False,
                vod_list=True,
            )
            self._fetch_vod_list(tab)
        self.app.toast.show(
            f"{channel.display_name} VOD listesi zaten bir sekmede açık."
            if already_open
            else f"{channel.display_name} VOD listesi yeni sekmede açıldı.",
            kind="info",
            duration_ms=2400,
        )

    def _show_vod_list_tab(self, tab: Any) -> None:
        """Etkinleşen VOD listesi sekmesinin içeriğini ortak panele yükler."""
        if tab.channel is None:
            return
        if tab.vod_items is not None:
            self.vod_panel.set_vods(tab.channel, tab.vod_items)
            return
        self.vod_panel.show_loading(tab.channel)
        if not tab.vod_items_loading:
            self._fetch_vod_list(tab)

    def _fetch_vod_list(self, tab: Any) -> None:
        channel = tab.channel
        provider = self.app.registry.get(tab.platform)
        tab.vod_items_seq += 1
        seq = tab.vod_items_seq
        tab_id = tab.tab_id
        if provider is None or channel is None:
            self._on_vods_fetched_ui(tab_id, seq, [])
            return
        tab.vod_items_loading = True
        user = self.app.current_user
        linked = (
            self.app.db.get_linked_account(user.id, channel.platform)
            if user is not None
            else None
        )

        def _worker() -> None:
            vods: list[VodInfo] = []
            try:
                if linked is not None and _supports_kwarg(provider.get_vods, "linked_account"):
                    vods = provider.get_vods(channel.channel_slug, limit=24, linked_account=linked)
                else:
                    vods = provider.get_vods(channel.channel_slug, limit=24)
                if user is not None:
                    for v in vods:
                        v.resume_position = self.app.db.get_vod_position(user.id, v.platform, v.vod_id)
            except Exception as exc:
                _log.debug("VOD listesi alınamadı (%s): %s", channel.channel_slug, exc)
            self.app.call_ui(lambda items=vods: self._on_vods_fetched_ui(tab_id, seq, items))

        self.app.run_bg(_worker, name=f"ZenFetchVods-{channel.channel_slug}")

    def _on_vods_fetched_ui(self, tab_id: str, seq: int, vods: list[VodInfo]) -> None:
        if not self.winfo_exists():
            return
        tab = next((tb for tb in self._stream_tabs if tb.tab_id == tab_id), None)
        if tab is None or tab.vod_items_seq != seq:
            return
        tab.vod_items_loading = False
        tab.vod_items = list(vods)
        if tab.tab_id == self._active_tab_id and tab.channel is not None:
            self.vod_panel.set_vods(tab.channel, tab.vod_items)

    def refresh_channels(self, channels: Sequence[ChannelInfo] | None = None) -> None:
        if channels is not None:
            by_key = {c.key: c for c in channels}
            for tab in self._stream_tabs:
                if tab.channel is None or tab.channel.key not in by_key:
                    continue
                if tab.is_vod and not tab.is_vod_list:
                    continue
                was_live = bool(tab.channel.is_live)
                tab.channel = by_key[tab.channel.key]
                if tab.is_vod_list and tab.tab_id == self._active_tab_id:
                    self._vod_panel_channel = tab.channel
                    if was_live != bool(tab.channel.is_live):
                        self.vod_panel.update_channel(tab.channel)
            if self.active_channel is not None and self.active_channel.key in by_key:
                updated = by_key[self.active_channel.key]
                self.active_channel = updated
                if (
                    not self._is_vod_playing
                    and not self._vod_panel_open
                    and self.app.active_view_name == "player"
                ):
                    self.app.update_window_title(channel=updated)
            self._update_tab_live_dots()
        self._render_sidebar_channels(channels)

    def _render_sidebar_channels(
        self,
        channels: Sequence[ChannelInfo] | None = None,
        force: bool = False,
        *,
        reset_scroll: bool = False,
    ) -> None:
        all_ch = list(channels) if channels is not None else list(self.app.channels)
        plat_ch = [c for c in all_ch if c.platform == self.platform_id]
        plat_ch.sort(key=lambda c: (0 if c.is_live else 1, -int(c.viewer_count or 0), c.display_name.lower()))

        p = self.theme_manager.current
        if self._vod_panel_open and self._vod_panel_channel is not None:
            active_key = self._vod_panel_channel.key
        elif self.active_channel is not None:
            active_key = self.active_channel.key
        else:
            active_key = ""

        sig = (
            self.platform_id,
            p.id,
            get_language(),
            active_key,
            tuple(
                (c.channel_slug, bool(c.is_live), int(c.viewer_count or 0), c.category, c.display_name, c.avatar_url or "")
                for c in plat_ch
            ),
        )
        if not force and not reset_scroll and sig == self._sb_render_sig:
            return
        self._sb_render_sig = sig
        self.sb_channel_list.set_data(
            self.platform_id,
            plat_ch,
            active_key,
            p,
            reset_scroll=reset_scroll,
        )

    def toggle_sidebar(self) -> None:
        if self._fs_helper.active:
            return
        self._sidebar_open = not self._sidebar_open
        self._apply_pane_visibility()

    def _on_sidebar_refresh_click(self) -> None:
        self.start_refresh_spin(continuous=True)
        self.app.trigger_refresh(sync_follows=False)
        self.app.toast.show("Canlı yayın durumları kontrol ediliyor...", kind="info", duration_ms=2200)

    def start_refresh_spin(self, continuous: bool = False) -> None:
        self._sb_refresh_continuous = bool(continuous)
        if not self._sb_refresh_after_id:
            self._start_sidebar_refresh_spin(step=0)

    def stop_refresh_spin(self) -> None:
        self._sb_refresh_continuous = False

    def _start_sidebar_refresh_spin(self, step: int = 0) -> None:
        if self._sb_refresh_after_id:
            try:
                self.after_cancel(self._sb_refresh_after_id)
            except Exception as exc:
                _log.debug("Yenileme animasyonu zamanlayıcısı iptal hatası: %s", exc)
            self._sb_refresh_after_id = None
        if not self.winfo_exists():
            return
        if step >= 12 and not self._sb_refresh_continuous:
            self._sb_refresh_angle = 0
            self._apply_refresh_btn_visual(1.0 if self._refresh_btn_hovered else 0.0)
            return
        self._sb_refresh_angle = (step * 30) % 360
        self._apply_refresh_btn_visual(self._refresh_btn_hover_p)
        next_step = (step + 1) % 12 if self._sb_refresh_continuous else (step + 1)
        self._sb_refresh_after_id = self.after(
            30, lambda s=next_step: self._start_sidebar_refresh_spin(s)
        )

    def _style_sidebar_tabs(self, palette: ThemePalette) -> None:
        is_live = self._sidebar_tab == "live"
        self.sb_tab_live_btn.configure(
            fg_color=palette.accent if is_live else "transparent",
            hover_color=palette.accent_hover if is_live else palette.card_hover,
            text_color=palette.accent_fg if is_live else palette.text_secondary,
        )
        self.sb_tab_vod_btn.configure(
            fg_color=palette.accent if not is_live else "transparent",
            hover_color=palette.accent_hover if not is_live else palette.card_hover,
            text_color=palette.accent_fg if not is_live else palette.text_secondary,
        )
