"""ZenLive procedural brand logos, platform marks, and UI icon renderer.

All icons are rendered via 4x+ supersampled Pillow geometry with rounded vector-style
stroke caps and cached as HiDPI-ready ``customtkinter.CTkImage`` objects for instant
dynamic theme switching.
"""

from __future__ import annotations

import math
import os
import tempfile
from collections import OrderedDict
from functools import lru_cache

import customtkinter as ctk
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

__all__ = [
    "draw_zenlive_diamond",
    "draw_zenlive_window_logo",
    "get_zenlive_logo_image",
    "ensure_app_icons",
    "get_platform_logo",
    "get_platform_wordmark",
    "get_text_glow",
    "get_home_icon",
    "get_menu_icon",
    "get_plus_icon",
    "get_speaker_icon",
    "get_live_dot_icon",
    "get_refresh_icon",
    "get_check_icon",
    "get_chevron_icon",
    "get_play_icon",
    "get_pause_icon",
    "get_lightning_icon",
    "get_gear_icon",
    "get_clip_icon",
    "get_camera_icon",
    "get_theater_icon",
    "get_fullscreen_icon",
    "get_chat_icon",
    "get_avatar_placeholder",
    "get_offline_eye_icon",
    "get_eye_icon",
    "get_back_arrow_icon",
    "get_stop_screen_icon",
    "get_twitch_verified_icon",
    "get_pin_icon",
    "get_poll_icon",
    "get_megaphone_icon",
    "get_smiley_icon",
]

_CTK_CACHE_MAX = 512
_ctk_image_cache: OrderedDict[tuple, ctk.CTkImage] = OrderedDict()


# ---------------------------------------------------------------------------
# Internal Color, Cache & Supersampled Geometry Helpers
# ---------------------------------------------------------------------------


def _hex_to_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    """Convert a hex color string (#RGB, #RRGGBB, or #RRGGBBAA) into an RGBA tuple."""
    raw = (color or "#FFFFFF").strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) == 8:
        r = int(raw[0:2], 16)
        g = int(raw[2:4], 16)
        b = int(raw[4:6], 16)
        a = int(raw[6:8], 16)
        return (r, g, b, max(0, min(255, int(a * (alpha / 255.0)))))
    if len(raw) != 6:
        return (255, 255, 255, max(0, min(255, alpha)))
    r = int(raw[0:2], 16)
    g = int(raw[2:4], 16)
    b = int(raw[4:6], 16)
    return (r, g, b, max(0, min(255, alpha)))


def _mix_rgb(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    """Linearly interpolate between two RGB tuples."""
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _get_cached_ctk_image(
    key: tuple,
    builder,
    display_size: tuple[int, int],
) -> ctk.CTkImage:
    """Return a cached CTkImage or build and store it in a bounded LRU cache."""
    cached = _ctk_image_cache.get(key)
    if cached is not None:
        _ctk_image_cache.move_to_end(key)
        return cached

    pil_img = builder()
    ctk_img = ctk.CTkImage(
        light_image=pil_img,
        dark_image=pil_img,
        size=display_size,
    )
    _ctk_image_cache[key] = ctk_img
    if len(_ctk_image_cache) > _CTK_CACHE_MAX:
        _ctk_image_cache.popitem(last=False)
    return ctk_img


def _target_hi_px(size: int) -> int:
    """2x physical pixel target so CTkImage stays sharp on 125%-200% DPI screens."""
    return max(int(size) * 2, 36)


def _draw_dot(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    fill: tuple[int, int, int, int],
) -> None:
    if radius <= 0.5:
        return
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=fill)


def _draw_capsule_polyline(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[float, float]],
    fill: tuple[int, int, int, int],
    width: int,
) -> None:
    """Draw a polyline with true round linecaps and round linejoins."""
    if len(points) < 2:
        return
    draw.line(points, fill=fill, width=width, joint="curve")
    r = width / 2.0
    for px, py in points:
        _draw_dot(draw, px, py, r, fill)


def _draw_rounded_arc(
    draw: ImageDraw.ImageDraw,
    bbox: tuple[float, float, float, float],
    start_deg: float,
    end_deg: float,
    fill: tuple[int, int, int, int],
    width: int,
) -> None:
    """Draw a circular arc with round endcaps aligned to Pillow's inward stroke."""
    draw.arc(bbox, start=start_deg, end=end_deg, fill=fill, width=width)
    x0, y0, x1, y1 = bbox
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    rx_mid = (x1 - x0) / 2.0 - width / 2.0
    ry_mid = (y1 - y0) / 2.0 - width / 2.0
    cap_r = width / 2.0
    for deg in (start_deg, end_deg):
        rad = math.radians(deg)
        px = cx + rx_mid * math.cos(rad)
        py = cy + ry_mid * math.sin(rad)
        _draw_dot(draw, px, py, cap_r, fill)


@lru_cache(maxsize=32)
def _load_ui_font(px_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load a crisp bold UI font on Windows with cross-platform fallbacks."""
    candidates = [
        "segoeuib.ttf",
        "seguisb.ttf",
        "arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/seguisb.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for font_path in candidates:
        try:
            return ImageFont.truetype(font_path, px_size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px_size)
    except TypeError:
        return ImageFont.load_default()


# ---------------------------------------------------------------------------
# 1. ZenLive Faceted White Diamond Brand Mark & App Icons
# ---------------------------------------------------------------------------


_LOGO_SOURCE_NAME = "zenlive_logo_source.png"


@lru_cache(maxsize=1)
def _load_logo_source() -> Image.Image | None:
    """Load the brand diamond artwork (transparent PNG) shipped next to this module."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _LOGO_SOURCE_NAME)
    try:
        return Image.open(path).convert("RGBA")
    except (OSError, ValueError):
        return None


def _render_logo_from_source(
    size_px: int,
    color_norm: str,
    bg_norm: str | None,
) -> Image.Image | None:
    """Render the brand diamond artwork, tinted for non-white colours, optionally on a tile."""
    src = _load_logo_source()
    if src is None:
        return None

    ss = max(size_px * 4, 256)
    art = src
    if color_norm not in ("#FFFFFF", "#FFF"):
        base_rgb = _hex_to_rgba(color_norm)[:3]
        lum_base = (0.2126 * base_rgb[0] + 0.7152 * base_rgb[1] + 0.0722 * base_rgb[2]) / 255.0
        shade = _mix_rgb(base_rgb, (0, 0, 0), 0.45)
        light = base_rgb if lum_base >= 0.45 else _mix_rgb(base_rgb, (255, 255, 255), 0.38)
        gray = art.convert("L")
        tinted = ImageChops.multiply(Image.new("L", art.size, 255), gray)
        lut_r = [int(shade[0] + (light[0] - shade[0]) * v / 255) for v in range(256)]
        lut_g = [int(shade[1] + (light[1] - shade[1]) * v / 255) for v in range(256)]
        lut_b = [int(shade[2] + (light[2] - shade[2]) * v / 255) for v in range(256)]
        rgb = Image.merge(
            "RGB",
            (tinted.point(lut_r), tinted.point(lut_g), tinted.point(lut_b)),
        )
        art = rgb.convert("RGBA")
        art.putalpha(src.getchannel("A"))

    canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    scale = 0.94
    if bg_norm is not None:
        bg_rgb = _hex_to_rgba(bg_norm)[:3]
        bg_lum = (0.2126 * bg_rgb[0] + 0.7152 * bg_rgb[1] + 0.0722 * bg_rgb[2]) / 255.0
        border_rgb = (
            _mix_rgb(bg_rgb, (255, 255, 255), 0.14)
            if bg_lum < 0.5
            else _mix_rgb(bg_rgb, (0, 0, 0), 0.14)
        )
        pad = ss * 0.04
        ImageDraw.Draw(canvas).rounded_rectangle(
            (pad, pad, ss - pad, ss - pad),
            radius=int(ss * 0.22),
            fill=(*bg_rgb, 255),
            outline=(*border_rgb, 255),
            width=max(2, int(ss * 0.015)),
        )
        scale = 0.72

    target = max(1, int(ss * scale))
    art_scaled = art.resize((target, target), Image.Resampling.LANCZOS)
    off = (ss - target) // 2
    canvas.alpha_composite(art_scaled, (off, off))
    return canvas.resize((size_px, size_px), Image.Resampling.LANCZOS)


def _draw_four_point_sparkle(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    r: float,
    fill: tuple[int, int, int, int],
) -> None:
    """Draw a sharp concave 4-point star sparkle."""
    pts: list[tuple[float, float]] = []
    steps = 64
    for i in range(steps):
        t = (i / float(steps)) * 2.0 * math.pi
        ca = math.cos(t)
        sa = math.sin(t)
        sx = math.copysign(abs(ca) ** 3.8, ca) * r
        sy = math.copysign(abs(sa) ** 3.8, sa) * r
        pts.append((cx + sx, cy + sy))
    draw.polygon(pts, fill=fill)


def _render_procedural_diamond(
    size_px: int,
    color_norm: str,
    bg_norm: str | None,
) -> Image.Image:
    """Render the faceted diamond + 4 sparkles procedurally at 4x supersampling."""
    ss = max(size_px * 4, 512)
    canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    diamond_scale = 1.0
    if bg_norm is not None:
        bg_rgb = _hex_to_rgba(bg_norm)[:3]
        bg_lum = (0.2126 * bg_rgb[0] + 0.7152 * bg_rgb[1] + 0.0722 * bg_rgb[2]) / 255.0
        border_rgb = (
            _mix_rgb(bg_rgb, (255, 255, 255), 0.14)
            if bg_lum < 0.5
            else _mix_rgb(bg_rgb, (0, 0, 0), 0.14)
        )
        pad = ss * 0.04
        draw.rounded_rectangle(
            (pad, pad, ss - pad, ss - pad),
            radius=int(ss * 0.22),
            fill=(*bg_rgb, 255),
            outline=(*border_rgb, 255),
            width=max(2, int(ss * 0.015)),
        )
        diamond_scale = 0.74

    def _p(nx: float, ny: float) -> tuple[float, float]:
        sx = 0.5 + (nx - 0.5) * diamond_scale
        sy = 0.5 + (ny - 0.5) * diamond_scale
        return (sx * ss, sy * ss)

    base_rgb = _hex_to_rgba(color_norm)[:3]
    lum = (0.2126 * base_rgb[0] + 0.7152 * base_rgb[1] + 0.0722 * base_rgb[2]) / 255.0

    if color_norm in ("#FFFFFF", "#FFF"):
        c_hi = (255, 255, 255, 255)
        c_lt = (242, 243, 245, 255)
        c_ml = (229, 231, 235, 255)
        c_md = (205, 208, 214, 255)
        c_dk = (192, 196, 203, 255)
        c_edge = (156, 163, 175, 230)
        c_spark = (232, 234, 238, 255)
    elif lum >= 0.45:
        c_hi = (*_mix_rgb(base_rgb, (255, 255, 255), 0.35), 255)
        c_lt = (*_mix_rgb(base_rgb, (255, 255, 255), 0.16), 255)
        c_ml = (*base_rgb, 255)
        c_md = (*_mix_rgb(base_rgb, (0, 0, 0), 0.15), 255)
        c_dk = (*_mix_rgb(base_rgb, (0, 0, 0), 0.26), 255)
        c_edge = (*_mix_rgb(base_rgb, (0, 0, 0), 0.38), 220)
        c_spark = c_lt
    else:
        c_hi = (*_mix_rgb(base_rgb, (255, 255, 255), 0.34), 255)
        c_lt = (*_mix_rgb(base_rgb, (255, 255, 255), 0.22), 255)
        c_ml = (*_mix_rgb(base_rgb, (255, 255, 255), 0.10), 255)
        c_md = (*base_rgb, 255)
        c_dk = (*_mix_rgb(base_rgb, (0, 0, 0), 0.24), 255)
        c_edge = (*_mix_rgb(base_rgb, (0, 0, 0), 0.45), 220)
        c_spark = c_lt

    # Key coordinates matching the faceted diamond silhouette (symmetrical around x = 0.500)
    t0 = _p(0.275, 0.305)
    t1 = _p(0.500, 0.305)
    t2 = _p(0.725, 0.305)
    # Crown/girdle vertices (y=0.480) & pavilion/girdle vertices (y=0.525)
    g0_t, g1_t, g2_t, g3_t = _p(0.095, 0.480), _p(0.370, 0.480), _p(0.630, 0.480), _p(0.905, 0.480)
    b_l0, b_l1, b_l2, b_l3, b_l4, b_l5 = (
        _p(0.095, 0.525),
        _p(0.230, 0.525),
        _p(0.370, 0.525),
        _p(0.630, 0.525),
        _p(0.770, 0.525),
        _p(0.905, 0.525),
    )
    t_b0, t_b1, t_b2, t_b3, t_b4, t_b5 = (
        _p(0.095, 0.480),
        _p(0.230, 0.480),
        _p(0.370, 0.480),
        _p(0.630, 0.480),
        _p(0.770, 0.480),
        _p(0.905, 0.480),
    )
    p_bot = _p(0.500, 0.955)

    # Crown facets
    draw.polygon([g0_t, t0, g1_t], fill=c_lt)
    draw.polygon([t0, g1_t, t1], fill=c_ml)
    draw.polygon([g1_t, t1, g2_t], fill=c_dk)
    draw.polygon([t1, g2_t, t2], fill=c_lt)
    draw.polygon([g2_t, t2, g3_t], fill=c_ml)

    # Girdle band (5 segments)
    draw.polygon([t_b0, t_b1, b_l1, b_l0], fill=c_md)
    draw.polygon([t_b1, t_b2, b_l2, b_l1], fill=c_hi)
    draw.polygon([t_b2, t_b3, b_l3, b_l2], fill=c_lt)
    draw.polygon([t_b3, t_b4, b_l4, b_l3], fill=c_hi)
    draw.polygon([t_b4, t_b5, b_l5, b_l4], fill=c_md)

    # Pavilion facets
    draw.polygon([b_l0, b_l1, p_bot], fill=c_ml)
    draw.polygon([b_l1, b_l2, p_bot], fill=c_lt)
    draw.polygon([b_l2, b_l3, p_bot], fill=c_dk)
    draw.polygon([b_l3, b_l4, p_bot], fill=c_lt)
    draw.polygon([b_l4, b_l5, p_bot], fill=c_ml)

    # Facet ridges
    lw = max(2, int(round(ss * 0.0045)))
    for seg in (
        [t0, t2, g3_t, b_l5, p_bot, b_l0, g0_t, t0],
        [t0, g1_t, t1, g2_t, t2],
        [t_b0, t_b5],
        [b_l0, b_l5],
        [b_l1, p_bot],
        [b_l2, p_bot],
        [b_l3, p_bot],
        [b_l4, p_bot],
    ):
        draw.line(seg, fill=c_edge, width=lw)

    # 4 corner star sparkles
    for sx, sy, sr in (
        (0.290, 0.175, 0.042),
        (0.765, 0.105, 0.062),
        (0.955, 0.310, 0.040),
        (0.080, 0.745, 0.075),
    ):
        cx, cy = _p(sx, sy)
        _draw_four_point_sparkle(draw, cx, cy, sr * ss * diamond_scale, c_spark)

    return canvas.resize((size_px, size_px), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def _render_zenlive_diamond_cached(
    size_px: int,
    color_norm: str,
    bg_norm: str | None,
) -> Image.Image:
    from_source = _render_logo_from_source(size_px, color_norm, bg_norm)
    if from_source is not None:
        return from_source
    return _render_procedural_diamond(size_px, color_norm, bg_norm)


def draw_zenlive_window_logo(
    size_px: int = 256,
    bg: str | None = None,
) -> Image.Image:
    """Render the ZenLive faceted white diamond brand mark as a PIL RGBA image."""
    safe_size = max(8, int(size_px))
    bg_norm = bg.strip().upper() if bg else None
    return _render_zenlive_diamond_cached(safe_size, "#FFFFFF", bg_norm).copy()


def draw_zenlive_diamond(
    size_px: int = 256,
    color: str = "#FFFFFF",
    bg: str | None = None,
) -> Image.Image:
    """Render the faceted sharp-edged ZenLive diamond as a PIL RGBA image."""
    safe_size = max(8, int(size_px))
    color_norm = (color or "#FFFFFF").strip().upper()
    bg_norm = bg.strip().upper() if bg else None
    return _render_zenlive_diamond_cached(safe_size, color_norm, bg_norm).copy()


def _compose_icon_with_glow(
    fg_ss: Image.Image,
    target_hi: int,
    pad_hi: int,
    glow_color: str | None,
    glow_alpha: float,
    fg_alpha: float = 1.0,
) -> Image.Image:
    """Center a supersampled glyph on a padded canvas with optional glow and opacity."""
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    a_factor = max(0.0, min(1.0, float(fg_alpha)))
    if a_factor < 0.999:
        fg_out = fg_ss.copy()
        scaled_a = fg_out.getchannel("A").point(lambda a: int(round(a * a_factor)))
        fg_out.putalpha(scaled_a)
    else:
        fg_out = fg_ss

    safe_hi = max(4, int(target_hi))
    safe_pad = max(0, int(pad_hi))
    out_w = safe_hi + 2 * safe_pad
    if safe_pad == 0 and (g_alpha <= 0.0 or not glow_color):
        return fg_out.resize((safe_hi, safe_hi), Image.Resampling.LANCZOS)

    ss = max(fg_out.width, fg_out.height)
    pad_ss = int(round(ss * (safe_pad / float(safe_hi)))) if safe_pad > 0 else 0
    total_ss = ss + 2 * pad_ss
    canvas = Image.new("RGBA", (total_ss, total_ss), (0, 0, 0, 0))

    if g_alpha > 0.0 and glow_color:
        r, g, b, _ = _hex_to_rgba(glow_color)
        src_alpha = fg_ss.getchannel("A")
        base_halo = Image.new("RGBA", (total_ss, total_ss), (0, 0, 0, 0))
        inner_alpha = src_alpha.point(lambda a: min(255, int(round(a * 0.85 * g_alpha))))
        tint = Image.new("RGBA", fg_ss.size, (r, g, b, 255))
        tint.putalpha(inner_alpha)
        base_halo.paste(tint, (pad_ss, pad_ss))

        outer_blur = base_halo.filter(ImageFilter.GaussianBlur(radius=max(5.0, ss * 0.115)))
        inner_blur = base_halo.filter(ImageFilter.GaussianBlur(radius=max(2.5, ss * 0.052)))
        canvas = Image.alpha_composite(canvas, outer_blur)
        canvas = Image.alpha_composite(canvas, inner_blur)

    fg_layer = Image.new("RGBA", (total_ss, total_ss), (0, 0, 0, 0))
    fg_layer.paste(fg_out, (pad_ss, pad_ss))
    canvas = Image.alpha_composite(canvas, fg_layer)
    return canvas.resize((out_w, out_w), Image.Resampling.LANCZOS)


def get_zenlive_logo_image(
    size: int = 40,
    color: str = "#FFFFFF",
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
) -> ctk.CTkImage:
    """Return a cached HiDPI CTkImage of the ZenLive faceted diamond mark with optional glow."""
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    c_norm = (color or "#FFFFFF").strip().upper()
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("zenlive_logo", s, c_norm, g_norm, g_step, p_dp)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 2, 160) if (g_step > 0.0 or p_dp > 0) else hi
        fg = _render_zenlive_diamond_cached(ss, c_norm, None)
        return _compose_icon_with_glow(fg, hi, pad_hi, g_norm or None, g_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def ensure_app_icons(assets_dir: str, force: bool = False) -> tuple[str, str]:
    """Generate ``zenlive_logo.png`` (256x256) and multi-size ``zenlive.ico`` in ``assets_dir``.

    Falls back to a writable temp folder if ``assets_dir`` is read-only (e.g. frozen bundle).
    """
    src_path = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), _LOGO_SOURCE_NAME))
    png_path = os.path.abspath(os.path.join(assets_dir, "zenlive_logo.png"))
    ico_path = os.path.abspath(os.path.join(assets_dir, "zenlive.ico"))

    src_mtime = os.path.getmtime(src_path) if os.path.isfile(src_path) else 0.0
    has_png = os.path.isfile(png_path) and os.path.getsize(png_path) > 0 and os.path.getmtime(png_path) >= src_mtime
    has_ico = os.path.isfile(ico_path) and os.path.getsize(ico_path) > 0 and os.path.getmtime(ico_path) >= src_mtime
    if not force and has_png and has_ico:
        return (png_path, ico_path)

    target_dir = assets_dir
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError:
        target_dir = os.path.join(tempfile.gettempdir(), "ZenLive")
        os.makedirs(target_dir, exist_ok=True)

    def _save_to(dest_dir: str) -> tuple[str, str]:
        out_png = os.path.abspath(os.path.join(dest_dir, "zenlive_logo.png"))
        out_ico = os.path.abspath(os.path.join(dest_dir, "zenlive.ico"))
        need_png = force or not (
            os.path.isfile(out_png) and os.path.getsize(out_png) > 0 and os.path.getmtime(out_png) >= src_mtime
        )
        need_ico = force or not (
            os.path.isfile(out_ico) and os.path.getsize(out_ico) > 0 and os.path.getmtime(out_ico) >= src_mtime
        )
        if need_png:
            logo_png = draw_zenlive_window_logo(size_px=256, bg=None)
            logo_png.save(out_png, format="PNG")
        if need_ico:
            ico_master = draw_zenlive_window_logo(size_px=256, bg=None)
            ico_sizes = [
                (16, 16),
                (24, 24),
                (32, 32),
                (48, 48),
                (64, 64),
                (128, 128),
                (256, 256),
            ]
            ico_master.save(out_ico, format="ICO", sizes=ico_sizes)
        return (out_png, out_ico)

    try:
        return _save_to(target_dir)
    except OSError:
        fallback_dir = os.path.join(tempfile.gettempdir(), "ZenLive")
        os.makedirs(fallback_dir, exist_ok=True)
        return _save_to(fallback_dir)


# ---------------------------------------------------------------------------
# 2. Platform Logos (Twitch, Kick, Future Fallback) & Google "G" Mark
# ---------------------------------------------------------------------------


@lru_cache(maxsize=64)
def _render_platform_pil(
    platform_norm: str,
    target_px: int,
    color_norm: str | None = None,
) -> Image.Image:
    ss = max(target_px * 4, 256)
    canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    mono = _hex_to_rgba(color_norm) if color_norm else None

    def _p(nx: float, ny: float) -> tuple[float, float]:
        return (nx * (ss / 100.0), ny * (ss / 100.0))

    if platform_norm == "twitch":
        purple = mono if mono is not None else _hex_to_rgba("#9146FF")
        pad = ss * 0.08
        draw.rounded_rectangle(
            [pad, pad, ss - pad, ss - pad],
            radius=int(ss * 0.28),
            fill=purple,
        )
        # Original negative-space geometric "T" monogram
        mask = Image.new("L", (ss, ss), 255)
        m_draw = ImageDraw.Draw(mask)
        sw = max(5, int(round(ss * 0.125)))
        _draw_capsule_polyline(m_draw, [_p(29, 29), _p(71, 29)], 0, sw)
        _draw_capsule_polyline(m_draw, [_p(50, 29), _p(50, 73)], 0, sw)
        canvas.putalpha(ImageChops.multiply(canvas.getchannel("A"), mask))

    elif platform_norm == "kick":
        kick_fill = mono if mono is not None else _hex_to_rgba("#53FC18")
        pad = ss * 0.08
        draw.rounded_rectangle(
            [pad, pad, ss - pad, ss - pad],
            radius=int(ss * 0.28),
            fill=kick_fill,
        )
        # Original negative-space geometric chevron "K" monogram
        mask = Image.new("L", (ss, ss), 255)
        m_draw = ImageDraw.Draw(mask)
        sw = max(5, int(round(ss * 0.125)))
        _draw_capsule_polyline(m_draw, [_p(33, 27), _p(33, 73)], 0, sw)
        _draw_capsule_polyline(m_draw, [_p(67, 27), _p(39, 50), _p(67, 73)], 0, sw)
        canvas.putalpha(ImageChops.multiply(canvas.getchannel("A"), mask))

    else:
        # Fallback broadcast diamond + sharp play prism for future platforms
        outer_c = mono if mono is not None else _hex_to_rgba("#38BDF8")
        inner_c = (0, 0, 0, 0) if mono is not None else _hex_to_rgba("#0EA5E9", 65)
        tri_c = mono if mono is not None else (255, 255, 255, 255)

        diamond = [_p(50, 8), _p(92, 50), _p(50, 92), _p(8, 50)]
        draw.polygon(diamond, fill=inner_c)
        _draw_capsule_polyline(
            draw,
            [diamond[0], diamond[1], diamond[2], diamond[3], diamond[0]],
            outer_c,
            max(4, int(ss * 0.065)),
        )
        play_tri = [_p(43, 35), _p(66, 50), _p(43, 65)]
        draw.polygon(play_tri, fill=tri_c)

    return canvas.resize((target_px, target_px), Image.Resampling.LANCZOS)


def get_platform_logo(
    platform_id: str,
    size: int = 48,
    color: str | None = None,
    angle: float = 0.0,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached platform mark CTkImage ('twitch', 'kick', or broadcast fallback)."""
    pid = (platform_id or "default").strip().lower()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    c_norm = color.strip().upper() if color else None
    angle_step = int(round(float(angle))) % 360
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm or "#FFFFFF").strip().upper() if g_step > 0.0 else ""
    key = ("platform_logo", pid, s, c_norm, angle_step, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 3, 180) if (g_step > 0.0 or p_dp > 0 or a_step < 1.0) else hi
        img = _render_platform_pil(pid, ss, c_norm)
        if angle_step != 0:
            img = img.rotate(-angle_step, resample=Image.Resampling.BICUBIC, expand=False)
        return _compose_icon_with_glow(img, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


@lru_cache(maxsize=64)
def _render_wordmark_pil(
    platform_norm: str,
    hi_h: int,
    color_norm: str | None = None,
) -> Image.Image:
    """Render an original procedural emblem + typography wordmark without external trademark PNGs."""
    label = "Kick" if platform_norm == "kick" else ("Twitch" if platform_norm == "twitch" else platform_norm.title())
    if color_norm is not None:
        text_rgba = _hex_to_rgba(color_norm)
    elif platform_norm == "kick":
        text_rgba = _hex_to_rgba("#53FC18")
    elif platform_norm == "twitch":
        text_rgba = _hex_to_rgba("#9146FF")
    else:
        text_rgba = (255, 255, 255, 255)

    ss_h = max(hi_h * 4, 96)
    font = _load_ui_font(max(12, int(round(ss_h * 0.72))))
    probe = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    p_draw = ImageDraw.Draw(probe)
    bbox = p_draw.textbbox((0, 0), label, font=font)
    text_w = max(8, bbox[2] - bbox[0])
    text_h = max(8, bbox[3] - bbox[1])

    emblem_ss = int(round(ss_h * 0.92))
    gap = int(round(ss_h * 0.30))
    pad_x = int(round(ss_h * 0.08))
    ss_w = pad_x + emblem_ss + gap + text_w + pad_x

    canvas = Image.new("RGBA", (ss_w, ss_h), (0, 0, 0, 0))
    emblem = _render_platform_pil(platform_norm, emblem_ss, color_norm)
    em_y = (ss_h - emblem_ss) // 2
    canvas.alpha_composite(emblem, (pad_x, em_y))

    draw = ImageDraw.Draw(canvas)
    tx = pad_x + emblem_ss + gap - bbox[0]
    ty = ((ss_h - text_h) // 2) - bbox[1] - int(round(ss_h * 0.02))
    draw.text((tx, ty), label, font=font, fill=text_rgba)

    hi_w = max(4, int(round(hi_h * (ss_w / float(ss_h)))))
    return canvas.resize((hi_w, hi_h), Image.Resampling.LANCZOS)


def get_platform_wordmark(
    platform_id: str,
    height: int = 24,
    color: str | None = None,
) -> ctk.CTkImage:
    """Return a cached HiDPI CTkImage of an original procedural platform wordmark."""
    pid = (platform_id or "default").strip().lower()
    h = max(4, int(height))
    c_norm = color.strip().upper() if color else None
    key = ("platform_wordmark", pid, h, c_norm)

    hi_h = _target_hi_px(h)
    sample = _render_wordmark_pil(pid, hi_h, c_norm)
    disp_w = max(4, int(round(h * (sample.width / float(max(1, sample.height))))))

    return _get_cached_ctk_image(
        key,
        lambda: _render_wordmark_pil(pid, hi_h, c_norm),
        (disp_w, h),
    )


def get_text_glow(
    text: str,
    font_size: int,
    color: str,
    *,
    height: int = 22,
    pad: int = 7,
    strength: float = 1.0,
) -> ctk.CTkImage:
    """Return a soft blurred halo shaped like ``text``, meant to sit behind a live label."""
    fs = max(6, int(font_size))
    h = max(fs + 4, int(height))
    p_dp = max(0, int(pad))
    level = round(max(0.0, min(1.0, float(strength))), 2)
    c_norm = (color or "#FFFFFF").strip().upper()
    scale = 2
    font = _load_ui_font(fs * scale)
    try:
        text_w = float(font.getlength(text or " "))
    except AttributeError:
        text_w = len(text or " ") * fs * scale * 0.6
    disp_w = max(8, int(math.ceil(text_w / scale)) + 2 * p_dp)
    key = ("text_glow", text, fs, c_norm, h, p_dp, level)

    def _build() -> Image.Image:
        size = (disp_w * scale, h * scale)
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).text((size[0] / 2.0, size[1] / 2.0), text, fill=255, font=font, anchor="mm")
        wide = mask.filter(ImageFilter.GaussianBlur(4.2 * scale)).point(lambda v: min(255, int(v * 1.5)))
        near = mask.filter(ImageFilter.GaussianBlur(1.6 * scale)).point(lambda v: int(v * 0.60))
        halo = ImageChops.lighter(wide, near).point(lambda v: int(v * level))
        r, g, b, _ = _hex_to_rgba(c_norm)
        out = Image.new("RGBA", size, (r, g, b, 0))
        out.putalpha(halo)
        return out

    return _get_cached_ctk_image(key, _build, (disp_w, h))


def get_home_icon(
    color: str = "#FFFFFF",
    size: int = 22,
    angle: float = 0.0,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached solid modern house icon with optional soft glow."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    angle_step = int(round(float(angle))) % 360
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("home_icon", c_norm, s, angle_step, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Solid house silhouette with softly rounded eaves and base corners
        house_pts = [
            _p(50, 12),
            _p(88, 43),
            _p(84, 48),
            _p(84, 84),
            _p(16, 84),
            _p(16, 48),
            _p(12, 43),
        ]
        draw.polygon(house_pts, fill=rgba)
        _draw_capsule_polyline(
            draw,
            [_p(14, 44), _p(50, 14), _p(86, 44)],
            rgba,
            max(4, int(round(ss * 0.08))),
        )
        draw.rounded_rectangle(
            [_p(16, 44), _p(84, 86)],
            radius=max(3, int(round(ss * 0.08))),
            fill=rgba,
        )
        # Clean vertical doorway cutout at bottom center
        draw.rounded_rectangle(
            [_p(41, 56), _p(59, 87)],
            radius=max(2, int(round(ss * 0.05))),
            fill=(0, 0, 0, 0),
        )
        if angle_step != 0:
            img = img.rotate(-angle_step, resample=Image.Resampling.BICUBIC, expand=False)
        return _compose_icon_with_glow(img, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def get_menu_icon(
    color: str = "#FFFFFF",
    size: int = 22,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
) -> ctk.CTkImage:
    """Return a cached three-bar menu icon with optional soft glow."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    g_step = round(max(0.0, min(1.0, float(glow_alpha))) * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        bars = [[(ss * 0.25, ss * y), (ss * 0.75, ss * y)] for y in (0.32, 0.50, 0.68)]
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        if g_norm:
            glow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            g_draw = ImageDraw.Draw(glow)
            for bar in bars:
                _draw_capsule_polyline(g_draw, bar, _hex_to_rgba(g_norm, int(round(215 * g_step))), int(ss * 0.15))
            img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(radius=ss * 0.075)))
        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        for bar in bars:
            _draw_capsule_polyline(draw, bar, _hex_to_rgba(c_norm), int(ss * 0.085))
        return Image.alpha_composite(img, fg_layer).resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(("menu_icon", c_norm, s, g_norm, g_step), _build, (s, s))


def get_plus_icon(
    color: str = "#FFFFFF",
    size: int = 16,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
) -> ctk.CTkImage:
    """Return a cached crisp rounded '+' icon with optional soft radial glow."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("plus_icon", c_norm, s, g_norm, g_step)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        stroke_w = max(5, int(round(ss * 0.115)))
        c_mid = ss * 0.50
        arm_lo = ss * 0.24
        arm_hi = ss * 0.76

        if g_step > 0.0 and g_norm:
            glow_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            g_draw = ImageDraw.Draw(glow_layer)
            glow_rgba = _hex_to_rgba(g_norm, int(round(215 * g_step)))
            glow_w = max(stroke_w + 4, int(round(ss * 0.21)))
            _draw_capsule_polyline(g_draw, [(c_mid, arm_lo), (c_mid, arm_hi)], glow_rgba, glow_w)
            _draw_capsule_polyline(g_draw, [(arm_lo, c_mid), (arm_hi, c_mid)], glow_rgba, glow_w)
            glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(4.0, ss * 0.085)))
            img = Image.alpha_composite(img, glow_layer)

        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        rgba = _hex_to_rgba(c_norm)
        _draw_capsule_polyline(draw, [(c_mid, arm_lo), (c_mid, arm_hi)], rgba, stroke_w)
        _draw_capsule_polyline(draw, [(arm_lo, c_mid), (arm_hi, c_mid)], rgba, stroke_w)
        img = Image.alpha_composite(img, fg_layer)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_close_x_icon(
    color: str = "#71717A",
    size: int = 12,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached crisp rounded 'x' delete icon with optional glow and opacity."""
    c_norm = (color or "#71717A").strip().upper()
    s = max(4, int(size))
    a_clamped = max(0.0, min(1.0, float(alpha)))
    a_step = round(a_clamped, 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("close_x_v1", c_norm, s, g_norm, g_step, a_step)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 160)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        stroke_w = max(3, int(round(ss * 0.11)))
        lo = ss * 0.24
        hi_pt = ss * 0.76

        if g_step > 0.0 and g_norm:
            glow_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            g_draw = ImageDraw.Draw(glow_layer)
            glow_rgba = _hex_to_rgba(g_norm, int(round(210 * g_step)))
            glow_w = max(stroke_w + 3, int(round(stroke_w * 1.45)))
            _draw_capsule_polyline(g_draw, [(lo, lo), (hi_pt, hi_pt)], glow_rgba, glow_w)
            _draw_capsule_polyline(g_draw, [(hi_pt, lo), (lo, hi_pt)], glow_rgba, glow_w)
            glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(4.0, ss * 0.095)))
            img = Image.alpha_composite(img, glow_layer)

        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        fg_rgba = _hex_to_rgba(c_norm, int(round(255 * a_step)))
        _draw_capsule_polyline(draw, [(lo, lo), (hi_pt, hi_pt)], fg_rgba, stroke_w)
        _draw_capsule_polyline(draw, [(hi_pt, lo), (lo, hi_pt)], fg_rgba, stroke_w)
        img = Image.alpha_composite(img, fg_layer)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_info_icon(
    color: str = "#A1A1AA",
    size: int = 15,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached circular '(i)' info icon with optional soft radial glow and opacity."""
    c_norm = (color or "#A1A1AA").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("info_icon_v1", c_norm, s, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 180)
        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        rgba = _hex_to_rgba(c_norm)

        ring_pad = ss * 0.09
        ring_w = max(3, int(round(ss * 0.085)))
        draw.ellipse(
            (ring_pad, ring_pad, ss - ring_pad, ss - ring_pad),
            outline=rgba,
            width=ring_w,
        )

        # Lowercase 'i' dot & vertical stem inside the circle
        cx = ss * 0.50
        _draw_dot(draw, cx, ss * 0.315, ss * 0.062, rgba)
        stem_w = max(3, int(round(ss * 0.095)))
        _draw_capsule_polyline(draw, [(cx, ss * 0.46), (cx, ss * 0.70)], rgba, stem_w)
        return _compose_icon_with_glow(fg_layer, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


# ---------------------------------------------------------------------------
# 3. Parameterized UI Icons (Cached & Theme-Reactive)
# ---------------------------------------------------------------------------


def _normalize_speaker_tier(level: int, muted: bool) -> int:
    """Map either discrete tiers (0, 1, 2) or percentage (0..100) into wave count 0..2."""
    if muted or level <= 0:
        return 0
    if level == 1 or (4 <= level < 50):
        return 1
    return 2


def get_speaker_icon(
    level: int,
    muted: bool,
    color: str,
    size: int = 20,
) -> ctk.CTkImage:
    """Return a cached speaker volume/mute icon."""
    tier = _normalize_speaker_tier(int(level), bool(muted))
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("speaker", tier, c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Speaker driver body + flare cone
        draw.rounded_rectangle(
            [_p(12, 37), _p(30, 63)],
            radius=int(ss * 0.045),
            fill=rgba,
        )
        cone = [_p(24, 37), _p(48, 18), _p(48, 82), _p(24, 63)]
        draw.polygon(cone, fill=rgba)
        _draw_capsule_polyline(
            draw,
            [cone[0], cone[1], cone[2], cone[3], cone[0]],
            rgba,
            max(3, int(ss * 0.045)),
        )

        stroke_w = max(4, int(round(ss * 0.082)))
        if tier == 0:
            # Crisp mute "X"
            _draw_capsule_polyline(draw, [_p(62, 38), _p(85, 62)], rgba, stroke_w)
            _draw_capsule_polyline(draw, [_p(85, 38), _p(62, 62)], rgba, stroke_w)
        else:
            # Inner sound wave
            _draw_rounded_arc(
                draw,
                (ss * 0.36, ss * 0.30, ss * 0.70, ss * 0.70),
                start_deg=-42,
                end_deg=42,
                fill=rgba,
                width=stroke_w,
            )
            if tier >= 2:
                # Outer sound wave
                _draw_rounded_arc(
                    draw,
                    (ss * 0.24, ss * 0.16, ss * 0.88, ss * 0.84),
                    start_deg=-45,
                    end_deg=45,
                    fill=rgba,
                    width=stroke_w,
                )

        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_live_dot_icon(color: str, size: int = 10) -> ctk.CTkImage:
    """Return a cached glowing broadcast live status dot icon."""
    c_norm = (color or "#EF4444").strip().upper()
    s = max(4, int(size))
    key = ("live_dot", c_norm, s)

    def _build() -> Image.Image:
        hi = max(s * 3, 32)
        ss = hi * 4
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        halo = _hex_to_rgba(c_norm, 72)
        core = _hex_to_rgba(c_norm, 255)
        cx = cy = ss / 2.0
        _draw_dot(draw, cx, cy, ss * 0.46, halo)
        _draw_dot(draw, cx, cy, ss * 0.31, core)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


@lru_cache(maxsize=32)
def _render_refresh_master(c_norm: str, ss: int) -> Image.Image:
    """Render unrotated supersampled refresh circular arrow master image."""
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    rgba = _hex_to_rgba(c_norm)

    pad = ss * 0.16
    stroke_w = max(4, int(round(ss * 0.095)))
    # 290-degree sweep ending at 335 deg (upper-right)
    _draw_rounded_arc(
        draw,
        (pad, pad, ss - pad, ss - pad),
        start_deg=45,
        end_deg=335,
        fill=rgba,
        width=stroke_w,
    )

    # Crisp arrowhead pointing clockwise at ~335 degrees
    def _p(nx: float, ny: float) -> tuple[float, float]:
        return (nx * ss / 100.0, ny * ss / 100.0)

    _draw_capsule_polyline(
        draw,
        [_p(62, 14), _p(82, 31), _p(61, 35)],
        rgba,
        max(4, int(round(ss * 0.088))),
    )
    return img


def get_refresh_icon(
    color: str,
    angle: float = 0.0,
    size: int = 18,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached circular refresh icon rotated smoothly by ``angle`` degrees."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    angle_step = int(round(float(angle))) % 360
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("refresh", c_norm, angle_step, s, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 200)
        master = _render_refresh_master(c_norm, ss)
        if angle_step != 0:
            # Negative angle in PIL rotates clockwise for intuitive UI spin
            master = master.rotate(
                -angle_step,
                resample=Image.Resampling.BICUBIC,
                expand=False,
            )
        return _compose_icon_with_glow(master, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def get_check_icon(color: str, size: int = 18) -> ctk.CTkImage:
    """Return a cached crisp geometric checkmark icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("check", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(4, int(round(ss * 0.11)))
        pts = [
            (ss * 0.18, ss * 0.53),
            (ss * 0.41, ss * 0.76),
            (ss * 0.83, ss * 0.26),
        ]
        _draw_capsule_polyline(draw, pts, rgba, stroke_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_chevron_icon(color: str, size: int = 14, angle: int = 0) -> ctk.CTkImage:
    """Aşağı bakan ok; ``angle`` derece döndürülmüş hâli de önbelleğe alınır (180: yukarı)."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    deg = int(angle) % 360
    key = ("chevron", c_norm, s, deg)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (*_hex_to_rgba(c_norm)[:3], 0))
        draw = ImageDraw.Draw(img)
        pts = [(ss * 0.18, ss * 0.36), (ss * 0.50, ss * 0.68), (ss * 0.82, ss * 0.36)]
        _draw_capsule_polyline(draw, pts, _hex_to_rgba(c_norm), max(4, int(round(ss * 0.10))))
        if deg:
            img = img.rotate(deg, resample=Image.Resampling.BICUBIC)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_play_icon(color: str = "#FFFFFF", size: int = 18) -> ctk.CTkImage:
    """Return a cached solid play triangle icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("play_icon", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        pts = [(ss * 0.28, ss * 0.18), (ss * 0.82, ss * 0.50), (ss * 0.28, ss * 0.82)]
        draw.polygon(pts, fill=rgba)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_pause_icon(color: str = "#FFFFFF", size: int = 18) -> ctk.CTkImage:
    """Return a cached solid two-bar pause icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("pause_icon", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        rad = max(2, int(round(ss * 0.05)))
        draw.rounded_rectangle([ss * 0.24, ss * 0.20, ss * 0.42, ss * 0.80], radius=rad, fill=rgba)
        draw.rounded_rectangle([ss * 0.58, ss * 0.20, ss * 0.76, ss * 0.80], radius=rad, fill=rgba)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_lightning_icon(boost_level: int = 100, size: int = 18) -> ctk.CTkImage:
    """Return a cached white lightning bolt icon with brightness tied to boost level (100/150/200)."""
    lvl = 200 if boost_level >= 200 else (150 if boost_level >= 150 else 100)
    s = max(4, int(size))
    key = ("lightning_icon", lvl, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        alpha = 95 if lvl == 100 else (180 if lvl == 150 else 255)
        bolt = [
            (ss * 0.56, ss * 0.10),
            (ss * 0.22, ss * 0.54),
            (ss * 0.48, ss * 0.54),
            (ss * 0.40, ss * 0.90),
            (ss * 0.78, ss * 0.44),
            (ss * 0.52, ss * 0.44),
        ]
        if lvl >= 200:
            draw.polygon(bolt, fill=(255, 255, 255, 55), outline=(255, 255, 255, 55))
            draw.line(bolt + [bolt[0]], fill=(255, 255, 255, 55), width=max(4, int(round(ss * 0.08))))
        draw.polygon(bolt, fill=(255, 255, 255, alpha))
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_gear_icon(
    color: str = "#FFFFFF",
    size: int = 18,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached solid 8-tooth settings gear icon styled to match navigation icons."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("gear_icon_v5", c_norm, s, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 200)
        rgba = _hex_to_rgba(c_norm)
        cx = cy = ss / 2.0
        r_outer = ss * 0.40
        r_inner = ss * 0.275
        tooth_w = ss * 0.155
        tooth_len = r_outer * 2.0
        tooth_r = max(2, int(round(ss * 0.042)))

        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        for i in range(4):
            layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
            ldraw = ImageDraw.Draw(layer)
            ldraw.rounded_rectangle(
                (cx - tooth_w * 0.5, cy - tooth_len * 0.5, cx + tooth_w * 0.5, cy + tooth_len * 0.5),
                radius=tooth_r,
                fill=rgba,
            )
            if i != 0:
                layer = layer.rotate(i * 45.0, resample=Image.Resampling.BICUBIC, expand=False)
            fg_layer = Image.alpha_composite(fg_layer, layer)
        fdraw = ImageDraw.Draw(fg_layer)
        fdraw.ellipse((cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner), fill=rgba)
        hole_r = ss * 0.165
        fdraw.ellipse((cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r), fill=(0, 0, 0, 0))
        return _compose_icon_with_glow(fg_layer, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def get_clip_icon(color: str = "#FFFFFF", accent: str = "#09090B", size: int = 18) -> ctk.CTkImage:
    """Return a cached solid clapperboard clip icon matching the reference bar."""
    c_norm = (color or "#FFFFFF").strip().upper()
    a_norm = (accent or "#09090B").strip().upper()
    s = max(4, int(size))
    key = ("clip_v2", c_norm, a_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        fg = _hex_to_rgba(c_norm)
        cutout = (0, 0, 0, 0)

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        draw.rounded_rectangle([_p(12, 36), _p(88, 86)], radius=int(ss * 0.08), fill=fg)
        draw.rounded_rectangle([_p(12, 16), _p(88, 32)], radius=int(ss * 0.06), fill=fg)
        stripe_w = max(3, int(round(ss * 0.065)))
        draw.line([_p(34, 15), _p(26, 33)], fill=cutout, width=stripe_w)
        draw.line([_p(58, 15), _p(50, 33)], fill=cutout, width=stripe_w)
        draw.line([_p(80, 15), _p(72, 33)], fill=cutout, width=stripe_w)
        draw.polygon([_p(43, 49), _p(64, 61), _p(43, 73)], fill=cutout)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_camera_icon(color: str, size: int = 18) -> ctk.CTkImage:
    """Return a cached screenshot camera icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("camera", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(3, int(round(ss * 0.082)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Main camera body
        draw.rounded_rectangle(
            [_p(12, 30), _p(88, 82)],
            radius=int(ss * 0.11),
            outline=rgba,
            width=stroke_w,
        )
        # Top prism hump
        _draw_capsule_polyline(
            draw,
            [_p(32, 30), _p(39, 18), _p(61, 18), _p(68, 30)],
            rgba,
            stroke_w,
        )
        # Center lens circle
        r_lens = ss * 0.155
        cx, cy = ss * 0.50, ss * 0.56
        draw.ellipse(
            (cx - r_lens, cy - r_lens, cx + r_lens, cy + r_lens),
            outline=rgba,
            width=stroke_w,
        )
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_theater_icon(color: str = "#FFFFFF", size: int = 18) -> ctk.CTkImage:
    """Return a cached solid theater mode icon matching the reference bar."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("theater_v2", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        cutout = (0, 0, 0, 0)

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        draw.rounded_rectangle([_p(14, 18), _p(86, 70)], radius=int(ss * 0.08), fill=rgba)
        aw = max(3, int(round(ss * 0.06)))
        draw.line([_p(30, 44), _p(70, 44)], fill=cutout, width=aw)
        draw.polygon([_p(26, 44), _p(38, 34), _p(38, 54)], fill=cutout)
        draw.polygon([_p(74, 44), _p(62, 34), _p(62, 54)], fill=cutout)
        draw.rounded_rectangle([_p(20, 78), _p(80, 86)], radius=int(ss * 0.04), fill=rgba)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_fullscreen_icon(color: str = "#FFFFFF", size: int = 18, exit_mode: bool = False) -> ctk.CTkImage:
    """Return a cached sharp YouTube-style 4-corner fullscreen brackets icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    ex = bool(exit_mode)
    key = ("fullscreen_yt", c_norm, s, ex)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(4, int(round(ss * 0.105)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        if ex:
            draw.line([_p(16, 36), _p(36, 36), _p(36, 16)], fill=rgba, width=stroke_w)
            draw.line([_p(64, 16), _p(64, 36), _p(84, 36)], fill=rgba, width=stroke_w)
            draw.line([_p(16, 64), _p(36, 64), _p(36, 84)], fill=rgba, width=stroke_w)
            draw.line([_p(64, 84), _p(64, 64), _p(84, 64)], fill=rgba, width=stroke_w)
        else:
            draw.line([_p(18, 40), _p(18, 18), _p(40, 18)], fill=rgba, width=stroke_w)
            draw.line([_p(60, 18), _p(82, 18), _p(82, 40)], fill=rgba, width=stroke_w)
            draw.line([_p(18, 60), _p(18, 82), _p(40, 82)], fill=rgba, width=stroke_w)
            draw.line([_p(60, 82), _p(82, 82), _p(82, 60)], fill=rgba, width=stroke_w)

        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_chat_icon(color: str, size: int = 18) -> ctk.CTkImage:
    """Return a cached clean speech-bubble live chat toggle icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("chat", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(3, int(round(ss * 0.085)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Rounded chat bubble path with integrated lower-left tail
        bubble_pts = [
            _p(22, 18),
            _p(78, 18),
            _p(86, 26),
            _p(86, 60),
            _p(78, 68),
            _p(44, 68),
            _p(24, 85),
            _p(26, 68),
            _p(22, 68),
            _p(14, 60),
            _p(14, 26),
            _p(22, 18),
        ]
        _draw_capsule_polyline(draw, bubble_pts, rgba, stroke_w)

        # Two crisp message lines inside bubble
        line_w = max(3, int(round(ss * 0.072)))
        _draw_capsule_polyline(draw, [_p(31, 37), _p(69, 37)], rgba, line_w)
        _draw_capsule_polyline(draw, [_p(31, 51), _p(56, 51)], rgba, line_w)

        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_avatar_placeholder(
    initials: str,
    bg_color: str,
    fg_color: str,
    size: int = 40,
) -> ctk.CTkImage:
    """Return a cached circular avatar badge with centered 1-2 letter initials."""
    clean = "".join(ch for ch in (initials or "").strip() if ch.isalnum())
    label = (clean[:2].upper() if clean else (initials or "?").strip()[:2].upper()) or "?"
    bg_norm = (bg_color or "#181B21").strip().upper()
    fg_norm = (fg_color or "#F9FAFB").strip().upper()
    s = max(4, int(size))
    key = ("avatar", label, bg_norm, fg_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        bg_rgba = _hex_to_rgba(bg_norm)
        fg_rgba = _hex_to_rgba(fg_norm)
        ring_rgb = _mix_rgb(bg_rgba[:3], fg_rgba[:3], 0.18)

        pad = ss * 0.03
        draw.ellipse(
            (pad, pad, ss - pad, ss - pad),
            fill=bg_rgba,
            outline=(*ring_rgb, 255),
            width=max(2, int(ss * 0.028)),
        )

        font_px = int(ss * (0.40 if len(label) == 1 else 0.35))
        font = _load_ui_font(font_px)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (ss - tw) / 2.0 - bbox[0]
        ty = (ss - th) / 2.0 - bbox[1]
        draw.text((tx, ty), label, font=font, fill=fg_rgba)

        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_offline_eye_icon(color: str = "#6B7280", size: int = 16) -> ctk.CTkImage:
    """Return a cached minimalist crossed-out eye icon for offline Kick channels."""
    c_norm = (color or "#6B7280").strip().upper()
    s = max(4, int(size))
    key = ("offline_eye", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(3, int(round(ss * 0.08)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Upper and lower eye arcs
        upper_pts = [_p(12, 50), _p(28, 32), _p(50, 26), _p(72, 32), _p(88, 50)]
        lower_pts = [_p(12, 50), _p(28, 68), _p(50, 74), _p(72, 68), _p(88, 50)]
        _draw_capsule_polyline(draw, upper_pts, rgba, stroke_w)
        _draw_capsule_polyline(draw, lower_pts, rgba, stroke_w)

        # Center pupil ring
        cx = ss * 0.50
        cy = ss * 0.50
        r = ss * 0.13
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=rgba, width=stroke_w)

        # Diagonal slash
        _draw_capsule_polyline(draw, [_p(18, 82), _p(82, 18)], rgba, stroke_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_eye_icon(color: str = "#FFFFFF", size: int = 16) -> ctk.CTkImage:
    """Return a cached minimalist open eye icon for live viewer counts."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("eye_icon_v1", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(3, int(round(ss * 0.092)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        upper_pts = [_p(10, 50), _p(28, 30), _p(50, 24), _p(72, 30), _p(90, 50)]
        lower_pts = [_p(10, 50), _p(28, 70), _p(50, 76), _p(72, 70), _p(90, 50)]
        _draw_capsule_polyline(draw, upper_pts, rgba, stroke_w)
        _draw_capsule_polyline(draw, lower_pts, rgba, stroke_w)

        cx = ss * 0.50
        cy = ss * 0.50
        r = ss * 0.145
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=rgba)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_back_arrow_icon(
    color: str = "#FFFFFF",
    size: int = 18,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached crisp left arrow icon ('<-') with optional glow."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("back_arrow_v1", c_norm, s, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 200)
        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(4, int(round(ss * 0.10)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        _draw_capsule_polyline(draw, [_p(80, 50), _p(22, 50)], rgba, stroke_w)
        _draw_capsule_polyline(draw, [_p(45, 26), _p(20, 50), _p(45, 74)], rgba, stroke_w)
        return _compose_icon_with_glow(fg_layer, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def get_stop_screen_icon(
    color: str = "#FFFFFF",
    size: int = 18,
    glow_color: str | None = None,
    glow_alpha: float = 0.0,
    pad: int = 0,
    alpha: float = 1.0,
) -> ctk.CTkImage:
    """Return a cached monitor-with-X icon matching Discord PiP stop/close stream button."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    p_dp = max(0, int(pad))
    a_step = round(max(0.0, min(1.0, float(alpha))), 2)
    g_alpha = max(0.0, min(1.0, float(glow_alpha)))
    g_step = round(g_alpha * 5.0) / 5.0
    g_norm = (glow_color or c_norm).strip().upper() if g_step > 0.0 else ""
    key = ("stop_screen_v1", c_norm, s, g_norm, g_step, p_dp, a_step)
    disp = s + 2 * p_dp

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        pad_hi = int(round(hi * (p_dp / float(s)))) if p_dp > 0 else 0
        ss = max(hi * 4, 200)
        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fg_layer)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(3, int(round(ss * 0.078)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Rounded monitor frame
        draw.rounded_rectangle(
            [_p(12, 16), _p(88, 70)],
            radius=int(ss * 0.12),
            fill=rgba,
        )
        # Cut out X inside the filled screen (clean negative-space X like Discord screenshot)
        cut_w = max(4, int(round(ss * 0.095)))
        _draw_capsule_polyline(draw, [_p(38, 32), _p(62, 54)], (0, 0, 0, 0), cut_w)
        _draw_capsule_polyline(draw, [_p(62, 32), _p(38, 54)], (0, 0, 0, 0), cut_w)
        # Punch alpha inside the cut lines properly by clearing pixels on an alpha mask
        mask = Image.new("L", (ss, ss), 255)
        m_draw = ImageDraw.Draw(mask)
        _draw_capsule_polyline(m_draw, [_p(38, 32), _p(62, 54)], 0, cut_w)
        _draw_capsule_polyline(m_draw, [_p(62, 32), _p(38, 54)], 0, cut_w)
        fg_alpha_ch = ImageChops.multiply(fg_layer.getchannel("A"), mask)
        fg_layer.putalpha(fg_alpha_ch)

        # Monitor neck + base stand
        _draw_capsule_polyline(draw, [_p(50, 70), _p(50, 84)], rgba, stroke_w)
        _draw_capsule_polyline(draw, [_p(34, 84), _p(66, 84)], rgba, stroke_w)

        return _compose_icon_with_glow(fg_layer, hi, pad_hi, g_norm or None, g_step, fg_alpha=a_step)

    return _get_cached_ctk_image(key, _build, (disp, disp))


def get_twitch_verified_icon(size: int = 13) -> ctk.CTkImage:
    """Return a cached purple Twitch verified checkmark badge."""
    s = max(4, int(size))
    key = ("twitch_verified", s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        purple = _hex_to_rgba("#9146FF")
        white = (255, 255, 255, 255)

        pad = ss * 0.08
        draw.ellipse((pad, pad, ss - pad, ss - pad), fill=purple)
        stroke_w = max(4, int(round(ss * 0.12)))
        pts = [
            (ss * 0.28, ss * 0.52),
            (ss * 0.44, ss * 0.68),
            (ss * 0.73, ss * 0.34),
        ]
        _draw_capsule_polyline(draw, pts, white, stroke_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_pin_icon(color: str = "#FFFFFF", size: int = 14) -> ctk.CTkImage:
    """Return a cached minimalist angled pushpin icon."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("pin_icon_v1", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(4, int(round(ss * 0.085)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Top angled cap bar
        _draw_capsule_polyline(draw, [_p(48, 16), _p(84, 52)], rgba, stroke_w)
        # Tapered pin body
        draw.polygon([_p(52, 22), _p(78, 48), _p(58, 66), _p(34, 42)], fill=rgba)
        # Base collar bar
        _draw_capsule_polyline(draw, [_p(28, 38), _p(62, 72)], rgba, stroke_w)
        # Needle
        _draw_capsule_polyline(draw, [_p(45, 55), _p(18, 82)], rgba, stroke_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_poll_icon(color: str = "#FFFFFF", size: int = 14) -> ctk.CTkImage:
    """Return a cached 3-bar chart icon for polls."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("poll_icon_v1", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        bar_w = max(5, int(round(ss * 0.14)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        _draw_capsule_polyline(draw, [_p(24, 80), _p(24, 48)], rgba, bar_w)
        _draw_capsule_polyline(draw, [_p(50, 80), _p(50, 20)], rgba, bar_w)
        _draw_capsule_polyline(draw, [_p(76, 80), _p(76, 36)], rgba, bar_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_megaphone_icon(color: str = "#FFFFFF", size: int = 14) -> ctk.CTkImage:
    """Return a cached minimalist megaphone icon for announcements."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("megaphone_icon_v1", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        rgba = _hex_to_rgba(c_norm)
        stroke_w = max(4, int(round(ss * 0.085)))

        def _p(nx: float, ny: float) -> tuple[float, float]:
            return (nx * ss / 100.0, ny * ss / 100.0)

        # Speaker cone body + mouth rim
        draw.polygon([_p(22, 42), _p(44, 40), _p(78, 22), _p(78, 72), _p(44, 54), _p(22, 52)], fill=rgba)
        _draw_capsule_polyline(draw, [_p(80, 20), _p(80, 74)], rgba, stroke_w)
        # Handle
        _draw_capsule_polyline(draw, [_p(34, 52), _p(40, 78)], rgba, stroke_w)
        return img.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))


def get_smiley_icon(color: str = "#FFFFFF", size: int = 18) -> ctk.CTkImage:
    """Return a cached solid filled smiley face icon with crisp negative-space eyes and smile."""
    c_norm = (color or "#FFFFFF").strip().upper()
    s = max(4, int(size))
    key = ("smiley_icon_v1", c_norm, s)

    def _build() -> Image.Image:
        hi = _target_hi_px(s)
        ss = max(hi * 4, 200)
        fg_layer = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
        fg_draw = ImageDraw.Draw(fg_layer)
        rgba = _hex_to_rgba(c_norm)

        pad = ss * 0.08
        fg_draw.ellipse((pad, pad, ss - pad, ss - pad), fill=rgba)

        # Negative-space mask: 255 keeps face fill, 0 cuts out eyes & smile cleanly
        mask = Image.new("L", (ss, ss), 255)
        m_draw = ImageDraw.Draw(mask)

        eye_r = ss * 0.075
        for ex in (0.36, 0.64):
            cx = ss * ex
            cy = ss * 0.41
            m_draw.ellipse((cx - eye_r, cy - eye_r, cx + eye_r, cy + eye_r), fill=0)

        # Smooth rounded-cap smile arc via capsule polyline sampled along ellipse [28..72, 35..75]
        arc_pts: list[tuple[float, float]] = []
        cx0 = ss * 0.50
        cy0 = ss * 0.53
        rx = ss * 0.22
        ry = ss * 0.19
        steps = 24
        a_start = math.radians(22.0)
        a_end = math.radians(158.0)
        for idx in range(steps + 1):
            ang = a_start + (a_end - a_start) * (idx / float(steps))
            arc_pts.append((cx0 + rx * math.cos(ang), cy0 + ry * math.sin(ang)))
        smile_w = max(4, int(round(ss * 0.085)))
        _draw_capsule_polyline(m_draw, arc_pts, 0, smile_w)

        fg_alpha_ch = ImageChops.multiply(fg_layer.getchannel("A"), mask)
        fg_layer.putalpha(fg_alpha_ch)
        return fg_layer.resize((hi, hi), Image.Resampling.LANCZOS)

    return _get_cached_ctk_image(key, _build, (s, s))
