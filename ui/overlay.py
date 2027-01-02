"""Floating cloud with compact session controls and expandable toolbar."""
import asyncio
import ctypes as ct
from ctypes import wintypes as wt
import math
import os
import sys
import threading
import time
import tkinter as tk
from functools import lru_cache
from pathlib import Path
from tkinter import messagebox

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

import jarvis_config
import jarvis_theme as theme
import jarvis_state
import layered_window
import jarvis_action_ring
import jarvis_caption
import jarvis_input
import jarvis_menu

WIDTH = 120
HEIGHT = 174
CONTROL_Y = 137
SESSION_PILL_W = 336
SESSION_PILL_H = 56
STOP_OFFSET = 140  # pill half (168) - 9 px margin - 19 px button radius
BUTTON_OFFSET = 204  # 168 px half-pill + 8 px gap + 28 px button radius
PILL_WIDTH = 2 * (BUTTON_OFFSET + 28)
PAD_X = 12
EXPANDED_WIDTH = PILL_WIDTH + 2 * PAD_X
PILL_CY = 66
CAPTION_MAX_W = 1035
SCALE = 4
MASCOT_SIZE = 115
MASCOT_PATH = jarvis_config.resource_path("cloud.png")


@lru_cache(maxsize=1)
def _mascot_4x():
    canvas = Image.new("RGBA", (WIDTH * SCALE, HEIGHT * SCALE))
    with Image.open(MASCOT_PATH) as src:
        icon = src.convert("RGBA").resize((114 * SCALE, 114 * SCALE), Image.Resampling.LANCZOS)
    canvas.alpha_composite(icon, (3 * SCALE, 9 * SCALE))
    return canvas


def _mascot_blink_premul(blink_q):
    return _mascot_4x().convert("RGBa")


@lru_cache(maxsize=1)
def _listening_cloud():
    with Image.open(jarvis_config.resource_path("cloud-listening.png")) as src:
        return src.convert("RGBA")


_WAVE_PATTERNS = (
    (3.2, 6.8, 3.2, 7.6),
    (4.6, 5.2, 6.4, 4.2),
    (7.2, 3.8, 5.2, 6.8),
    (4.0, 8.2, 4.0, 5.4),
    (6.2, 4.8, 7.8, 3.6),
    (3.2, 3.2, 3.2, 3.2),  # flat calm / muted
)


@lru_cache(maxsize=64)
def _session_pill(label, wave_idx: int = 0, send_mode: bool = False, blank_text: bool = False, conn_dot: str = ""):
    w_px, h_px = SESSION_PILL_W * SCALE, SESSION_PILL_H * SCALE
    pill = Image.new("RGBA", (w_px, h_px))
    pen = ImageDraw.Draw(pill)
    # Dark-gray capsule matching reference UI (#403f3f fill, subtle #343434 rim)
    pen.rounded_rectangle((0, 0, w_px - 1, h_px - 1), h_px // 2, fill="#403f3f", outline="#343434", width=6)

    # White circular action button on the right edge (38x38 px, 9 px margin)
    d_sz = 38 * SCALE
    bx2 = w_px - 9 * SCALE
    bx1 = bx2 - d_sz
    by1 = (h_px - d_sz) // 2
    by2 = by1 + d_sz
    pen.ellipse((bx1, by1, bx2, by2), fill="#ececee")
    bcx = (bx1 + bx2) // 2
    bcy = (by1 + by2) // 2
    ink = "#1f1f21"
    if send_mode:
        # Crisp upward Send arrow when user has typed text
        r = 7.5 * SCALE
        sw = round(2.4 * SCALE)
        pen.line((bcx, bcy + r, bcx, bcy - r), fill=ink, width=sw, joint="curve")
        pen.line((bcx - r * 0.8, bcy - r * 0.15, bcx, bcy - r, bcx + r * 0.8, bcy - r * 0.15), fill=ink, width=sw, joint="curve")
    else:
        sq = 6 * SCALE
        pen.rounded_rectangle((bcx - sq, bcy - sq, bcx + sq, bcy + sq), round(2.5 * SCALE), fill=ink)

    # Minimal 4-bar dot waveform right beside the white button (hidden while actively typing)
    if not blank_text and not send_mode:
        bars = _WAVE_PATTERNS[max(0, min(len(_WAVE_PATTERNS) - 1, int(wave_idx)))]
        bar_w = 2.6 * SCALE
        gap_w = 3.2 * SCALE
        total_bw = 4 * bar_w + 3 * gap_w
        wx = bx1 - 14 * SCALE - total_bw
        bar_color = "#a8a8ae" if wave_idx == 5 else "#ffffff"
        for bh in bars:
            hh = (bh * SCALE) / 2.0
            pen.rounded_rectangle(
                (wx, bcy - hh, wx + bar_w, bcy + hh),
                bar_w / 2.0,
                fill=bar_color,
            )
            wx += bar_w + gap_w

    # Left label ('Talk or type' or active status); omitted while inline tk.Entry sits on top
    if not blank_text and label:
        text_x = 20 * SCALE
        if conn_dot:
            dr = 4.2 * SCALE
            dcx = 18 * SCALE
            dcy = h_px // 2
            pen.ellipse((dcx - dr, dcy - dr, dcx + dr, dcy + dr), fill=conn_dot)
            text_x = 30 * SCALE
        max_tw = (bx1 - 14 * SCALE - 26 * SCALE - 18 * SCALE) - text_x
        wdir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        font_file = str(wdir / "segoeui.ttf") if (wdir / "segoeui.ttf").is_file() else "segoeui.ttf"
        for size in (19, 18, 17, 16, 15, 14, 13):
            font = ImageFont.truetype(font_file, size * SCALE)
            if font.getlength(label) <= max_tw:
                break
        while label and font.getlength(label) > max_tw:
            label = label[:-2] + "…" if len(label) > 1 else ""
        pen.text((text_x, h_px // 2 - round(0.5 * SCALE)), label, font=font, fill="#d0d0d4", anchor="lm")
    return pill.resize((SESSION_PILL_W, SESSION_PILL_H), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def _mascot_blink_2x_premul(blink_q: int) -> Image.Image:
    """Cached 2x premultiplied mascot canvas for ultra-fast subpixel bounce transforms."""
    return _mascot_blink_premul(blink_q).resize((WIDTH * 2, HEIGHT * 2), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def _mascot_static_1x(blink_q: int) -> Image.Image:
    """Cached 1x resting mascot image for the given blink step."""
    return _mascot_blink_premul(blink_q).resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS).convert("RGBA")


def _mascot_transformed_1x(blink_q: int, bounce_y: float) -> Image.Image:
    """Render subpixel-smooth bouncing & squash-stretch mascot at 1x via single-pass 2x->1x BICUBIC transform."""
    if abs(bounce_y) < 0.01:
        return _mascot_static_1x(blink_q)
    sy = max(0.93, min(1.07, 1.0 - 0.010 * bounce_y))
    sx = 1.0 / math.sqrt(sy)
    cx, cy = WIDTH * 0.5, PILL_CY
    s2 = 2.0
    matrix = (
        s2 / sx, 0.0, cx * s2 * (1.0 - 1.0 / sx),
        0.0, s2 / sy, cy * s2 - (s2 / sy) * (cy + bounce_y),
    )
    return _mascot_blink_2x_premul(blink_q).transform((WIDTH, HEIGHT), Image.Transform.AFFINE, matrix, resample=Image.Resampling.BICUBIC).convert("RGBA")


@lru_cache(maxsize=1)
def _skydive_icon_1x():
    """Crisp 1x Ultramarine mascot icon downsampled with premultiplied RGBa."""
    return _mascot_static_1x(0)


def skydive_icon():
    return _skydive_icon_1x()


@lru_cache(maxsize=24)
def _skydive_halo_1x(color_hex: str, active: bool, hovered: bool):
    """Solid 3D cast shadow + contour status aura hugging the Ultramarine mascot."""
    hi = (WIDTH * SCALE, HEIGHT * SCALE)
    mask = _mascot_4x().getchannel("A")
    rgb = tuple(int(color_hex[i:i+2], 16) for i in (1, 3, 5))

    shade = Image.new("RGBA", hi)
    cast_mask = mask.point(lambda p: round(p * 0.65))
    cast_img = Image.new("RGBA", hi, (0, 0, 0, 0))
    cast_img.putalpha(cast_mask)
    shade.alpha_composite(cast_img, (0, 2 * SCALE))

    halo_alpha = (95 if hovered else 75) if active else (65 if hovered else 40)
    halo_mask = mask.filter(ImageFilter.MaxFilter(5)).point(lambda p: round(p * (halo_alpha / 255.0)))
    glow = Image.new("RGBA", hi, (*rgb, 0))
    glow.putalpha(halo_mask)
    shade.alpha_composite(glow)

    blur_r = (3.4 if hovered else 2.9) * SCALE
    return shade.filter(ImageFilter.GaussianBlur(radius=blur_r)).convert("RGBa").resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS).convert("RGBA")


@lru_cache(maxsize=24)
def _halo_premul(color_hex: str, active: bool, hovered: bool):
    return _skydive_halo_1x(color_hex, active, hovered).convert("RGBa")


def _halo_transformed_1x(color_hex: str, active: bool, hovered: bool, bounce_y: float) -> Image.Image:
    if abs(bounce_y) < 0.01:
        return _skydive_halo_1x(color_hex, active, hovered)
    sy = max(0.93, min(1.07, 1.0 - 0.010 * bounce_y))
    sx = 1.0 / math.sqrt(sy)
    cx, cy = WIDTH * 0.5, PILL_CY
    matrix = (
        1.0 / sx, 0.0, cx * (1.0 - 1.0 / sx),
        0.0, 1.0 / sy, cy - (1.0 / sy) * (cy + bounce_y * 0.85),
    )
    return _halo_premul(color_hex, active, hovered).transform((WIDTH, HEIGHT), Image.Transform.AFFINE, matrix, resample=Image.Resampling.BILINEAR).convert("RGBA")


@lru_cache(maxsize=1)
def _implode_grid():
    """Precomputed polar/Cartesian mesh on the 1x mascot canvas for 3D spherical implosion."""
    cx, cy = WIDTH * 0.5, float(PILL_CY)
    ys, xs = np.mgrid[0:HEIGHT, 0:WIDTH].astype(np.float32)
    dx = xs - cx
    dy = ys - cy
    r = np.hypot(dx, dy)
    theta = np.arctan2(dy, dx)
    r0 = float(MASCOT_SIZE) * 0.53
    return cx, cy, dx, dy, r, theta, r0


@lru_cache(maxsize=16)
def _mascot_implode_src(blink_q: int) -> np.ndarray:
    """Premultiplied 2x float32 (2H, 2W, 4) mascot buffer for ultra-smooth spherical sampling."""
    arr = np.asarray(_mascot_blink_2x_premul(blink_q).convert("RGBA"), dtype=np.float32)
    a = arr[:, :, 3:4] / 255.0
    return np.concatenate([arr[:, :, :3] * a, arr[:, :, 3:4]], axis=2)


def _bilinear_sample(src: np.ndarray, sx: np.ndarray, sy: np.ndarray) -> np.ndarray:
    """Vectorized bilinear interpolation on premultiplied 2x RGBA float32 buffer."""
    h, w, _ = src.shape
    sx_c = np.clip(sx * 2.0, 0.0, w - 1.001)
    sy_c = np.clip(sy * 2.0, 0.0, h - 1.001)
    x0 = np.floor(sx_c).astype(np.int32)
    y0 = np.floor(sy_c).astype(np.int32)
    x1 = np.minimum(w - 1, x0 + 1)
    y1 = np.minimum(h - 1, y0 + 1)
    fx = (sx_c - x0)[:, :, None]
    fy = (sy_c - y0)[:, :, None]
    return (
        src[y0, x0] * (1.0 - fx) * (1.0 - fy)
        + src[y0, x1] * fx * (1.0 - fy)
        + src[y1, x0] * (1.0 - fx) * fy
        + src[y1, x1] * fx * fy
    )


_IMPLODE_STEPS = 45


def _render_implode_1x(blink_q: int, implode_u: float) -> Image.Image:
    """Compute one 3D spherical implosion frame (pure ultramarine, zero white flash)."""
    u = max(0.0, min(1.0, float(implode_u)))
    if u <= 0.0:
        return _mascot_static_1x(blink_q)
    if u >= 1.0:
        return Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))

    cx, cy, dx, dy, r, theta, r0 = _implode_grid()
    src = _mascot_implode_src(blink_q)

    # Single continuous C2-smooth quintic ease-in-out curve + smooth swell (zero kinks)
    ease = u * u * u * (10.0 + u * (-15.0 + 6.0 * u))
    swell = (0.03 * (math.sin(math.pi * (u / 0.30)) ** 2)) if u < 0.30 else 0.0
    r_cur = max(0.5, r0 * ((1.0 - ease) ** 1.12) * (1.0 + swell))

    rn = r / r_cur
    rn_in = np.minimum(1.0, rn)
    z = np.sqrt(np.maximum(0.0, 1.0 - rn_in * rn_in))

    # 3D spherical depth pull + subtle inward ribbon twist
    r_src = r0 * (rn_in ** (1.0 + 0.55 * ease)) * (1.0 - 0.14 * (1.0 - z) * ease)
    twist = -1.10 * (ease ** 1.35) * (1.0 - 0.30 * rn_in)
    ang = theta + twist
    sampled = _bilinear_sample(src, cx + r_src * np.cos(ang), cy + r_src * np.sin(ang))

    edge_t = np.clip((1.03 - rn) / 0.09, 0.0, 1.0)
    edge_aa = (0.5 - 0.5 * np.cos(math.pi * edge_t))[:, :, None]
    # Pure 3D depth shading (no white color added)
    shade = np.clip(0.68 + 0.32 * z - 0.35 * ease * (1.0 - z), 0.25, 1.0)[:, :, None]
    if u <= 0.55:
        fade = 1.0
    else:
        ft = (u - 0.55) / 0.45
        fade = 1.0 - ft * ft * ft * (10.0 + ft * (-15.0 + 6.0 * ft))

    rgb_p = sampled[:, :, :3] * shade * edge_aa * fade
    a_p = sampled[:, :, 3:4] * edge_aa * fade

    a_safe = np.maximum(a_p, 1e-4)
    rgb = np.where(a_p > 0.5, np.clip(rgb_p / (a_safe / 255.0), 0.0, 255.0), 0.0)
    out = np.concatenate([rgb, np.clip(a_p, 0.0, 255.0)], axis=2).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


@lru_cache(maxsize=64)
def _implode_cached_1x(blink_q: int, step_q: int) -> Image.Image:
    """Pre-baked 1x implosion frame for lag-free playback."""
    return _render_implode_1x(blink_q, step_q / float(_IMPLODE_STEPS))


def _implode_mascot_1x(blink_q: int, implode_u: float) -> Image.Image:
    u = max(0.0, min(1.0, float(implode_u)))
    step_q = max(0, min(_IMPLODE_STEPS, round(u * _IMPLODE_STEPS)))
    return _implode_cached_1x(blink_q, step_q)


@lru_cache(maxsize=32)
def _halo_faded_1x(color_hex: str, active: bool, fade_q: int) -> Image.Image:
    base = _skydive_halo_1x(color_hex, active, False)
    if fade_q >= 10:
        return base
    if fade_q <= 0:
        return Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    out = base.copy()
    scale = fade_q / 10.0
    out.putalpha(out.getchannel("A").point(lambda p: round(p * scale)))
    return out


@lru_cache(maxsize=16)
def _font(size, bold=False, scaled=True):
    name = "segoeuib.ttf" if bold else "SegUIVar.ttf"
    path = Path(os.environ["WINDIR"]) / "Fonts" / name
    if not path.is_file():
        path = Path(os.environ["WINDIR"]) / "Fonts" / ("segoeuib.ttf" if bold else "seguisb.ttf")
    px = round(size * (SCALE if scaled else 1))
    return ImageFont.truetype(str(path), px)


def _vgrad(width: int, height: int, stops: list[tuple[float, tuple[int, int, int, int]]]) -> Image.Image:
    """Build a smooth vertical gradient RGBA image of size (width, height)."""
    strip = bytearray(height * 4)
    for y in range(height):
        t = y / max(1, height - 1)
        s0, s1 = stops[0], stops[-1]
        for i in range(len(stops) - 1):
            if stops[i][0] <= t <= stops[i + 1][0]:
                s0, s1 = stops[i], stops[i + 1]
                break
        span = max(1e-6, s1[0] - s0[0])
        u = max(0.0, min(1.0, (t - s0[0]) / span))
        off = y * 4
        for c in range(4):
            strip[off + c] = round(s0[1][c] + (s1[1][c] - s0[1][c]) * u)
    return Image.frombytes("RGBA", (1, height), bytes(strip)).resize((width, height), Image.Resampling.NEAREST)


def _draw_bevel_pill(target: Image.Image, box, radius: int, stops, top_rim_alpha=125, bot_rim_alpha=18, rim_rgb=(220, 236, 255)):
    """Composite a solid 3D vertically shaded & rim-lit rounded pill onto target."""
    x1, y1, x2, y2 = (round(v) for v in box)
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    fill_img = _vgrad(bw, bh, stops)
    mask = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, bw - 1, bh - 1), radius, fill=255)
    body = Image.new("RGBA", (bw, bh))
    body.paste(fill_img, (0, 0), mask)

    # Top-bright -> bottom-subtle 3D specular rim highlight
    rim = Image.new("RGBA", (bw, bh))
    ImageDraw.Draw(rim).rounded_rectangle((0, 0, bw - 1, bh - 1), radius, outline=(*rim_rgb, 255), width=max(1, round(1.25 * SCALE)))
    rim_fade = _vgrad(bw, bh, [(0.0, (0, 0, 0, top_rim_alpha)), (0.45, (0, 0, 0, max(12, top_rim_alpha // 3))), (1.0, (0, 0, 0, bot_rim_alpha))])
    rim.putalpha(ImageChops.multiply(rim.getchannel("A"), rim_fade.getchannel("A")))
    body.alpha_composite(rim)
    target.alpha_composite(body, (x1, y1))


def _draw_bevel_disk(target: Image.Image, cx: float, cy: float, r: float, stops, top_rim_alpha=110, rim_rgb=(230, 240, 255)):
    """Composite a recessed dark socket + raised 3D metallic dome button onto target."""
    s = SCALE
    d = ImageDraw.Draw(target)
    # Recessed dark bezel groove + subtle underside drop shadow
    sr = (r + 1.6) * s
    d.ellipse((cx*s - sr, cy*s - sr, cx*s + sr, cy*s + sr + 1.2*s), fill=(16, 16, 18, 225))
    rr = round(r * s)
    bw = bh = rr * 2 + 1
    fill_img = _vgrad(bw, bh, stops)
    mask = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, bw - 1, bh - 1), fill=255)
    dome = Image.new("RGBA", (bw, bh))
    dome.paste(fill_img, (0, 0), mask)
    rim = Image.new("RGBA", (bw, bh))
    ImageDraw.Draw(rim).ellipse((0, 0, bw - 1, bh - 1), outline=(*rim_rgb, 255), width=round(1.15 * s))
    rim_fade = _vgrad(bw, bh, [(0.0, (0, 0, 0, top_rim_alpha)), (0.5, (0, 0, 0, max(10, top_rim_alpha // 4))), (1.0, (0, 0, 0, 12))])
    rim.putalpha(ImageChops.multiply(rim.getchannel("A"), rim_fade.getchannel("A")))
    dome.alpha_composite(rim)
    target.alpha_composite(dome, (round(cx*s) - rr, round(cy*s) - rr))


def _draw_hd_text(target: Image.Image, xy, text: str, font_spec, fill_rgb: tuple[int, int, int], anchor="lm", shadow=False):
    """Draw crisp 1x native-hinted L-mask text using Segoe UI Variable / Bold (no 4x blur or dark-fringe)."""
    x, y = xy
    size, bold = font_spec if isinstance(font_spec, tuple) else (15.0, False)
    font_1x = _font(round(size), bold=bold, scaled=False)
    tmask = Image.new("L", target.size, 0)
    ImageDraw.Draw(tmask).text((round(x), round(y)), text, font=font_1x, anchor=anchor, fill=255)
    fg = Image.new("RGBA", target.size, (*fill_rgb, 0))
    fg.putalpha(tmask)
    target.alpha_composite(fg)


def _layout_coords(layout="center", active=True):
    center = EXPANDED_WIDTH // 2
    offset = BUTTON_OFFSET if active else 32
    return dict(icon_x=center - WIDTH // 2, icon_cx=center,
                mic_x=center - offset, speaker_x=center + offset)


@lru_cache(maxsize=8)
def _audio_button(kind, muted, hovered):
    canvas = Image.new("RGBA", (56 * SCALE, 56 * SCALE))
    pen = ImageDraw.Draw(canvas)
    def box(*coords):
        return tuple(round(v * SCALE) for v in coords)
    pen.ellipse(box(0, 0, 55.75, 55.75), fill="#535353" if hovered else "#3f3f3f",
                outline="#343434", width=2 * SCALE)
    pen.ellipse(box(10, 10, 46, 46), fill="#a9c5e1" if hovered else "#ececef")
    ink = "#212123"
    def line(*points):
        pen.line(box(*points), fill=ink, width=2 * SCALE, joint="curve")
    if kind == "mic":
        pen.rounded_rectangle(box(24.5, 17, 31.5, 30), 3.5*SCALE, fill=ink)
        pen.arc(box(20.5, 19, 35.5, 34), 0, 180, fill=ink, width=2*SCALE)
        line(28, 34, 28, 38)
        line(24, 38, 32, 38)
    else:
        pen.polygon(box(17, 25, 22, 25, 28, 20, 28, 36, 22, 31, 17, 31), fill=ink)
        if not muted:
            for r in (6, 10):
                pen.arc(box(28-r, 28-r, 28+r, 28+r), -48, 48, fill=ink, width=2*SCALE)
        else:
            line(31, 25, 37, 31)
            line(31, 31, 37, 25)
    if muted and kind == "mic":
        pen.line(box(18, 18, 38, 38), fill="#a9c5e1" if hovered else "#ececef", width=4*SCALE)
        line(18, 18, 38, 38)
    return canvas.resize((56, 56), Image.Resampling.LANCZOS)


def render_frame(width, state, live, muted=True, mic_muted=False, hover_btn=None, progress=None, bounce_y=0.0, blink=0.0, implode=0.0, layout: str = "center", mode: str = "command", net_slow: bool = False, typing_open: bool = False, typing_has_text: bool = False, wave_idx: int = 0, conn_state: str = ""):
    if progress is None:
        progress = 1.0 if width > WIDTH else 0.0
    progress = max(0.0, min(1.08, float(progress)))

    frame = Image.new("RGBA", (width, HEIGHT))
    mid = width // 2
    active = bool(state)
    cfg = _layout_coords(layout, active)
    color = "#ffffff" if active else "#c8ccd4"
    shade_color = color if active else ("#d0d4dc" if progress > 0.1 else "#040406")

    icon_x = cfg["icon_x"] if width == EXPANDED_WIDTH else (mid - WIDTH // 2)
    if active and not implode:
        if state in ("Connecting", "Offline"):
            label = state
        elif net_slow:
            label = "Slow connection"
        elif mic_muted and state == "Listening":
            label = "Mic muted"
        elif state == "Listening":
            label = "Talk or type"
        else:
            label = state
        eff_conn = conn_state or (state if state in ("Connecting", "Offline") else "")
        conn_dot = "#f5a623" if eff_conn == "Connecting" else ("#898991" if eff_conn == "Offline" else ("#39c97c" if eff_conn == "Connected" else ""))
        pill_x = icon_x + WIDTH // 2 - SESSION_PILL_W // 2
        eff_wave = 5 if ((mic_muted and state == "Listening") or state == "Offline") else wave_idx
        frame.alpha_composite(
            _session_pill(label, wave_idx=eff_wave, send_mode=bool(typing_has_text), blank_text=bool(typing_open), conn_dot=conn_dot),
            (pill_x, CONTROL_Y - SESSION_PILL_H // 2),
        )
    if progress > 0 and not implode:
        for kind, off in (("mic", mic_muted), ("speaker", muted)):
            button = _audio_button(kind, off, hover_btn == kind)
            offset = cfg[kind + "_x"] - cfg["icon_cx"]
            x = icon_x + WIDTH // 2 + offset
            if progress < 1:
                button = button.copy()
                button.putalpha(button.getchannel("A").point(lambda v: round(v * progress)))
            frame.alpha_composite(button, (x - 28, CONTROL_Y - 28))

    blink_q = max(0, min(10, round(float(blink) * 10)))
    implode_u = max(0.0, min(1.0, float(implode)))
    if implode_u > 0.0:
        fade_q = max(0, min(10, round((1.0 - implode_u * 2.5) * 10)))
        if fade_q > 0:
            frame.alpha_composite(_halo_faded_1x(shade_color, active, fade_q), (icon_x, 0))
        frame.alpha_composite(_implode_mascot_1x(blink_q, implode_u), (icon_x, 0))
    else:
        if active:
            frame.alpha_composite(_listening_cloud(), (icon_x + 3, 9 + round(bounce_y)))
        else:
            frame.alpha_composite(_mascot_transformed_1x(0, bounce_y), (icon_x, 0))
    return frame


class _BMIHeader(ct.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


@lru_cache(maxsize=1)
def _gdi_text_apis():
    """Return 64-bit-safe typed WinDLL (user32, gdi32) handles for shaped caption rendering."""
    if os.name != "nt":
        return None, None
    user32 = ct.WinDLL("user32", use_last_error=True)
    gdi32 = ct.WinDLL("gdi32", use_last_error=True)
    user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ct.c_int, ct.POINTER(wt.RECT), wt.UINT]
    user32.DrawTextW.restype = ct.c_int
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateFontW.argtypes = [
        ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
        wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = wt.HFONT
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HANDLE]
    gdi32.SelectObject.restype = wt.HANDLE
    gdi32.CreateDIBSection.argtypes = [
        wt.HDC, ct.POINTER(_BMIHeader), wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wt.HBITMAP
    gdi32.PatBlt.argtypes = [wt.HDC, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.DWORD]
    gdi32.PatBlt.restype = wt.BOOL
    gdi32.SetBkMode.argtypes = [wt.HDC, ct.c_int]
    gdi32.SetBkMode.restype = ct.c_int
    gdi32.SetTextColor.argtypes = [wt.HDC, wt.DWORD]
    gdi32.SetTextColor.restype = wt.DWORD
    gdi32.DeleteObject.argtypes = [wt.HANDLE]
    gdi32.DeleteObject.restype = wt.BOOL
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.DeleteDC.restype = wt.BOOL
    return user32, gdi32


def _gdi_caption_mask(text: str, font_name: str = "Segoe UI Semibold", height_px: int = 37, weight: int = 600, max_width: int = 916, ss: int = 4) -> Image.Image:
    """Shape multilingual text (English/Telugu/Hindi) via 4x-supersampled GDI DrawTextW for silky-smooth AA."""
    user32, gdi32 = _gdi_text_apis()
    if not (user32 and gdi32):
        f = _font(height_px * 3, bold=False, scaled=False)
        box = f.getbbox(text) or (0, 0, 60, 60)
        hi_m = Image.new("L", (max(3, box[2] - box[0] + 18), max(3, box[3] - box[1] + 18)), 0)
        ImageDraw.Draw(hi_m).text((9, 9), text, font=f, fill=255)
        return hi_m.resize((max(1, hi_m.width // 3), max(1, hi_m.height // 3)), Image.Resampling.LANCZOS)

    flags = 0x0810  # DT_WORDBREAK | DT_LEFT | DT_NOPREFIX
    hdc = gdi32.CreateCompatibleDC(None)
    if not hdc:
        raise ct.WinError(ct.get_last_error())
    hfont = gdi32.CreateFontW(-(height_px * ss), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 4, 0, font_name)
    if not hfont:
        gdi32.DeleteDC(hdc)
        raise ct.WinError(ct.get_last_error())
    old_font = gdi32.SelectObject(hdc, hfont)
    hbmp = old_bmp = None
    try:
        rc = wt.RECT(0, 0, max_width * ss, 800 * ss)
        user32.DrawTextW(hdc, text, -1, ct.byref(rc), flags | 0x0400)
        tw = max(8, min(max_width, round((rc.right + 4 * ss) / ss)))
        th = max(8, round((rc.bottom + 2 * ss) / ss))
        w, h = tw * ss, th * ss
        rc = wt.RECT(0, 0, w, h)
        bmi = _BMIHeader(ct.sizeof(_BMIHeader), w, -h, 1, 32)
        bits = ct.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc, ct.byref(bmi), 0, ct.byref(bits), None, 0)
        if not hbmp or not bits.value:
            raise ct.WinError(ct.get_last_error())
        old_bmp = gdi32.SelectObject(hdc, hbmp)
        gdi32.PatBlt(hdc, 0, 0, w, h, 0x00000042)
        gdi32.SetBkMode(hdc, 1)
        gdi32.SetTextColor(hdc, 0x00FFFFFF)
        user32.DrawTextW(hdc, text, -1, ct.byref(rc), flags)
        buf = (ct.c_ubyte * (w * h * 4)).from_address(bits.value)
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4))
        m_hi = Image.fromarray(arr[:, :, 1].copy(), mode="L")
        return m_hi.resize((tw, th), Image.Resampling.LANCZOS)
    finally:
        if old_bmp:
            gdi32.SelectObject(hdc, old_bmp)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if old_font:
            gdi32.SelectObject(hdc, old_font)
        gdi32.DeleteObject(hfont)
        gdi32.DeleteDC(hdc)


_CAPTION_FEATHER = 36.0


def _extract_line_spans(m_arr: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Find (y0, y1, x0, x1) ink bands per wrapped line while keeping Indic diacritics unified."""
    if m_arr.size == 0:
        return []
    row_ink = m_arr.max(axis=1) > 8
    raw_bands = []
    in_band = False
    start = 0
    for y, has in enumerate(row_ink):
        if has and not in_band:
            start = y
            in_band = True
        elif not has and in_band:
            raw_bands.append([start, y])
            in_band = False
    if in_band:
        raw_bands.append([start, len(row_ink)])

    merged = []
    for y0, y1 in raw_bands:
        if merged and y0 - merged[-1][1] <= 4:
            merged[-1][1] = y1
        else:
            merged.append([y0, y1])

    spans = []
    for y0, y1 in merged:
        cols = np.flatnonzero(m_arr[y0:y1].max(axis=0) > 6)
        if cols.size:
            spans.append((y0, y1, int(cols[0]), int(cols[-1]) + 1))
    return spans


_CAPTION_INK = (0, 0, 0)


@lru_cache(maxsize=64)
def _caption_card_bg(card_w: int, card_h: int, margin: int = 12, dot: int = 34,
                     gap: int = 17, color: str = "white") -> Image.Image:
    """Shared antialiased floating card, shadow and optional detached right dot."""
    w, h = card_w + 2 * margin + gap + dot, card_h + 2 * margin
    scale = 3
    shape = Image.new("L", (w * scale, h * scale))
    draw = ImageDraw.Draw(shape)
    def box(x, y, width, height):
        return (x * scale, y * scale, (x + width) * scale - 1, (y + height) * scale - 1)
    draw.rounded_rectangle(box(margin, margin, card_w, card_h), min(40, card_h // 2) * scale, fill=255)
    if dot:
        dot_y = margin + card_h - min(61, (card_h + dot) // 2)
        draw.ellipse(box(margin + card_w + gap, dot_y, dot, dot), fill=255)
    shape = shape.resize((w, h), Image.Resampling.LANCZOS)
    shadow = Image.new("L", (w, h))
    shadow.paste(shape, (0, 3))
    card_bg = Image.new("RGBA", (w, h))
    card_bg.putalpha(shadow.filter(ImageFilter.GaussianBlur(5)).point(lambda v: round(v * .19)))
    surface = Image.new("RGBA", (w, h), color)
    surface.putalpha(shape)
    card_bg.alpha_composite(surface)
    return card_bg


@lru_cache(maxsize=24)
def _caption_parts(
    text: str,
    max_width: int = CAPTION_MAX_W,
    max_lines: int = 5,
    min_card_w: int = 0,
    min_card_h: int = 0,
):
    """Build and cache (card_bg, m_arr, text_xy, line_spans, reveal_end, full_card) for progressive reveal."""
    clean = " ".join(text.split())
    if not clean:
        blank = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        return blank, np.zeros((1, 1), dtype=np.uint8), (0, 0), [], 0.0, blank

    # At full size the white card is 960 px wide, with a separate 34 px dot.
    margin = 12
    pad_x, pad_y = 28, 25
    dot, gap = 34, 17
    max_card = max_width - 2 * margin - dot - gap
    max_text_w = max(48, max_card - 2 * pad_x)
    font_px = min(37, max(22, max_text_w // 16))
    # Bound work for long transcripts and break tokens that DrawTextW cannot wrap.
    if len(clean) > 700:
        clean = "\u2026 " + clean[-680:]
    longest = max(2, int(max_text_w / (font_px * 1.08)))
    if any(len(word) > longest for word in clean.split()):
        clean = " ".join(word[i:i + longest] for word in clean.split()
                         for i in range(0, len(word), longest))
    mask = _gdi_caption_mask(clean, height_px=font_px, max_width=max_text_w)
    bands = _extract_line_spans(np.asarray(mask))
    bands = bands[-max_lines:]
    if bands:
        # Preserve the font baseline and add airy leading between wrapped lines.
        leading = round(font_px * 0.19)
        top, bottom = bands[0][0], bands[-1][1]
        ink = Image.new("L", (mask.width, bottom - top + leading * (len(bands) - 1)))
        for i, (y0, y1, _, _) in enumerate(bands):
            ink.paste(mask.crop((0, y0, mask.width, y1)), (0, y0 - top + i * leading))
        mask = ink
    natural_w = min(max_card, max(92, mask.width + 2 * pad_x))
    if natural_w > max_card - 16:
        natural_w = max_card
    natural_h = max(82, mask.height + pad_y * 2)
    card_w = min(max_card, max(natural_w, int(min_card_w or 0)))
    card_h = max(natural_h, int(min_card_h or 0))
    card_bg = _caption_card_bg(card_w, card_h, margin=margin, dot=dot, gap=gap)

    tx = margin + pad_x
    ty = margin + (natural_h - mask.height) // 2 + 5
    full_card = card_bg.copy()
    full_card.paste((*_CAPTION_INK, 255), (tx, ty), mask)

    m_arr = np.asarray(mask, dtype=np.uint8)
    spans = _extract_line_spans(m_arr)
    reveal_end = float(sum(x1 - x0 for _, _, x0, x1 in spans)) + _CAPTION_FEATHER
    return card_bg, m_arr, (tx, ty), spans, reveal_end, full_card


def render_caption(
    text: str,
    reveal_px: float | None = None,
    max_width: int = CAPTION_MAX_W,
    max_lines: int = 5,
    min_card_w: int = 0,
    min_card_h: int = 0,
    *,
    dark: bool = False,
) -> Image.Image:
    """Render either caption palette using the same shaped text and reveal mask."""
    card_bg, m_arr, (tx, ty), spans, reveal_end, full_card = _caption_parts(
        text, max_width, max_lines, min_card_w, min_card_h
    )
    if not spans:
        return full_card
    ink = (*_CAPTION_INK, 255)
    if dark:
        card_bg = _caption_card_bg(card_bg.width - 75, card_bg.height - 24,
                                   color=jarvis_caption.DARK_CARD)
        ink = jarvis_caption.LIGHT_INK
    if reveal_px is None or reveal_px >= reveal_end:
        if not dark:
            return full_card
        out = card_bg.copy()
        out.paste(ink, (tx, ty), Image.fromarray(m_arr))
        return out

    rem = max(0.0, float(reveal_px))
    if rem <= 0.0:
        return card_bg

    vis_arr = np.zeros_like(m_arr)
    for y0, y1, x0, x1 in spans:
        if rem <= 0.0:
            break
        lw = x1 - x0
        if rem >= lw + _CAPTION_FEATHER:
            vis_arr[y0:y1, x0:x1] = m_arr[y0:y1, x0:x1]
        else:
            xs = np.arange(lw, dtype=np.float32)
            u = np.clip((rem - xs) / _CAPTION_FEATHER, 0.0, 1.0)
            ramp = u * u * (3.0 - 2.0 * u)
            vis_arr[y0:y1, x0:x1] = (m_arr[y0:y1, x0:x1].astype(np.float32) * ramp[None, :]).astype(np.uint8)
        rem -= lw

    out = card_bg.copy()
    out.paste(ink, (tx, ty), Image.fromarray(vis_arr, mode="L"))
    return out


@lru_cache(maxsize=1)
def _slow_conn_badge() -> Image.Image:
    """Compact pure-black 3D warning pill shown below the mascot when network is slow."""
    label = "Slow connection"
    font_1x = _font(15, bold=False, scaled=False)
    tb = font_1x.getbbox(label)
    tw = tb[2] - tb[0]
    card_w = 18 + 10 + 8 + tw + 18
    card_h = 34
    margin_x, margin_top, margin_bot = 6, 4, 8
    w, h = card_w + margin_x * 2, card_h + margin_top + margin_bot

    hi_w, hi_h = w * SCALE, h * SCALE
    layer = Image.new("RGBA", (hi_w, hi_h))
    shadow = Image.new("RGBA", (hi_w, hi_h))
    radius = (card_h // 2) * SCALE
    ImageDraw.Draw(shadow).rounded_rectangle(
        (margin_x * SCALE, (margin_top + 2) * SCALE, (w - margin_x) * SCALE, (h - margin_bot + 2) * SCALE),
        radius, fill=(0, 0, 0, 200),
    )
    layer.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=2.5 * SCALE)))
    ImageDraw.Draw(layer).rounded_rectangle(
        (margin_x * SCALE, margin_top * SCALE, (w - margin_x) * SCALE, (h - margin_bot) * SCALE),
        radius, fill=(0, 0, 0, 255),
    )
    _draw_bevel_pill(
        layer,
        ((margin_x + 1) * SCALE, (margin_top + 1) * SCALE, (w - margin_x - 1) * SCALE, (h - margin_bot - 1) * SCALE),
        max(4, radius - SCALE),
        stops=[(0.0, (12, 9, 4, 255)), (0.45, (3, 2, 1, 255)), (1.0, (0, 0, 0, 255))],
        top_rim_alpha=125, bot_rim_alpha=24, rim_rgb=(255, 196, 84),
    )
    cy = margin_top + card_h / 2.0
    dx = margin_x + 18
    draw = ImageDraw.Draw(layer)
    draw.ellipse(((dx - 4.4) * SCALE, (cy - 4.4) * SCALE, (dx + 4.4) * SCALE, (cy + 4.4) * SCALE), fill=(255, 196, 84, 255))
    out = layer.convert("RGBa").resize((w, h), Image.Resampling.LANCZOS).convert("RGBA")
    _draw_hd_text(out, (dx + 14, cy), label, (15.0, False), (255, 224, 150), anchor="lm")
    return out


class Overlay:
    def __init__(self, args, session_factory, run_session):
        self.args = args
        self.session_factory = session_factory
        self.run_session = run_session
        self.session = None
        self.worker = None
        self.closing = False
        self._restart_session = False
        self.live = True
        self.muted = not getattr(args, "replies", False)
        if jarvis_state.STATE.is_enabled():
            _prefs = jarvis_state.STATE.get_ui_prefs()
            if "muted" in _prefs and not getattr(args, "replies", False):
                self.muted = bool(_prefs["muted"])
        self.mic_muted = False
        self.typing_open = False
        self.typing_has_text = False
        self._wave_idx = 0
        self.expanded = False
        self.anim = 0.0
        self._anim_v = 0.0
        self._bounce_y = 0.0
        self._bounce_v = 0.0
        self._in_bar_prev = False
        self._implode_start = None
        self._implode_dur = 0.45
        self.width = EXPANDED_WIDTH
        self.vis_width = WIDTH
        self.mascot_x = 0
        self.layout = "center"
        self.left = 0
        self.top = 8
        self._drag_origin = None
        self._dragging = False
        self._drag_moved = False
        self._last_frame_img = None
        self._last_cap_card = None
        self.hover_btn = None
        self._leave_until = 0.0
        self._last_tick = time.monotonic()
        self.last_frame = None
        self._cap_anchor = None
        self._cap_layout = None
        self._cap_contrast = None
        self._cap_seq = 0
        self._cap_text = ""
        self._cap_done = True
        self._cap_alpha = 0.0
        self._slow_alpha = 0.0
        self._cap_reveal_px = 0.0
        self._cap_reveal_vel = 0.0
        self._cap_total_px = 0.0
        self._cap_turn_streaming = False
        self._cap_turn_min_w = 0
        self._cap_turn_min_h = 0
        self._cap_prev_lines = 0
        self._cap_hide_at = 0.0
        self._cap_last_draw = None
        self._blank_1x1 = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        layered_window.set_app_user_model_id("Jarvis.Beta.DesktopAssistant")
        root = self.root = tk.Tk()
        root.title("Jarvis")
        import hologram_host
        hologram_host.attach_overlay(self)
        self._icon_path = None
        try:
            ico = jarvis_config.resource_path("cloud.ico")
            if ico.is_file():
                self._icon_path = str(ico)
                root.iconbitmap(default=self._icon_path)
        except Exception:
            pass
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(cursor="hand2")
        init_mx = (self._screen_size()[0] - WIDTH) // 2
        init_top = 8
        if jarvis_state.STATE.is_enabled():
            _prefs = jarvis_state.STATE.get_ui_prefs()
            if isinstance(_prefs.get("mascot_x"), (int, float)) and isinstance(_prefs.get("top"), (int, float)):
                init_mx = int(_prefs["mascot_x"])
                init_top = int(_prefs["top"])
        self._set_mascot_pos(init_mx, init_top)
        root.geometry(f"{EXPANDED_WIDTH}x{HEIGHT}+{self.left}+{self.top}")
        # Independent click-through caption popup
        self._init_caption_window()
        # Pre-warm caches before first hover so initial open, bounce have zero stutter
        _mascot_static_1x(0)
        _mascot_blink_2x_premul(0)
        _implode_grid()
        _mascot_implode_src(0)
        for s in range(_IMPLODE_STEPS + 1):
            _implode_cached_1x(0, s)
        for fq in range(11):
            _halo_faded_1x("#040406", False, fq)
            _halo_faded_1x("#ffffff", True, fq)
        for hx, act in (("#040406", False), ("#d0d4dc", False), ("#ffffff", True)):
            _halo_premul(hx, act, False)
            _halo_premul(hx, act, True)
        self.hwnd = layered_window.enable(root, show_in_taskbar=True)
        if self._icon_path:
            layered_window.set_window_icon(self.hwnd, self._icon_path)
        self.caption_hwnd = layered_window.enable(self.caption_win, click_through=True)
        self.draw("")
        try:
            layered_window.add_taskbar_tab(self.hwnd)
        except Exception:
            pass
        cap_bx, cap_by = self._caption_pos(1, 1, alpha=1.0)
        layered_window.present(self.caption_hwnd, self._blank_1x1, cap_bx, cap_by)
        self._context_menu = jarvis_menu.FloatingContextMenu(root)
        self._input_bar = jarvis_input.InlinePillInput(
            root,
            on_submit=self._on_user_text_submit,
            on_close=self._on_input_closed,
            on_change=self._on_input_changed,
        )
        self._action_ring = jarvis_action_ring.ActionRingOverlay(root)
        root.bind("<Button-1>", self._on_press)
        root.bind("<B1-Motion>", self._on_drag)
        root.bind("<ButtonRelease-1>", self._on_release)
        root.bind("<Button-3>", self._on_right_click)
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def _on_right_click(self, event):
        if self.closing:
            return
        cur_state = ""
        if self.session:
            cur_state = "Stopping" if self.session.stop.is_set() else self.session.state
            cur_conn = self.session.get_connection_state() if hasattr(self.session, "get_connection_state") else "Connected"
            if cur_state != "Stopping" and cur_conn in ("Connecting", "Offline"):
                cur_state = cur_conn
            elif cur_state == "Listening" and hasattr(self.session, "is_watching") and self.session.is_watching():
                cur_state = "Watching"
        dj = sys.modules.get("desktop_jarvis")
        watch_cnt = 0
        rem_cnt = 0
        op_badge = ""
        goal_paused = False
        if dj is not None:
            if hasattr(dj, "active_watch_count"):
                watch_cnt = int(dj.active_watch_count())
            if hasattr(dj, "routines"):
                rem_cnt = len(dj.routines.SCHEDULER.list_reminders().get("reminders") or [])
            if hasattr(dj, "get_operating_mode") and hasattr(dj, "modes_mod"):
                op_m = dj.get_operating_mode()
                if op_m != "drive":
                    op_badge = dj.modes_mod.MODE_BADGES.get(op_m, op_m.upper())
            if hasattr(dj, "is_goal_paused"):
                goal_paused = bool(dj.is_goal_paused())
        if goal_paused:
            cur_state = "Paused"
        badge = "Goal paused" if goal_paused else (f"Watching · {watch_cnt}" if watch_cnt else (f"Connected · {cur_state}" if (self.session and cur_state not in ("Connecting", "Offline", "Stopping", "")) else (cur_state or "Idle")))
        if op_badge:
            badge = f"{op_badge} · {badge}"
        items = [
            {"label": "Type a command", "icon": "keyboard", "command": self._toggle_input_bar},
            {"label": "Take screenshot", "icon": "camera", "command": self._take_screenshot},
        ]
        if goal_paused:
            items.append({"label": "Resume task", "icon": "play", "command": self._resume_active_task})
        items += [
            {"label": "Stop task", "icon": "stop", "command": self._stop_active_task,
             "disabled": not self.session or cur_state == "Stopping"},
            {"separator": True},
            {"label": "Recent files", "icon": "folder", "command": self._open_recent_files},
            {"label": "Clipboard history", "icon": "clipboard", "command": self._open_clipboard_history},
            {"label": "Reminders & routines", "icon": "clock", "badge": str(rem_cnt) if rem_cnt else "", "command": self._open_reminders},
            {"label": "Notifications", "icon": "bell", "command": self._open_notifications},
            {"separator": True},
            {"label": "Settings", "icon": "settings", "command": self._open_settings},
            {"label": "API keys", "icon": "key", "command": self._open_key_setup},
            {"label": "About Jarvis", "icon": "info", "command": self._open_about},
            {"separator": True},
            {"label": "Quit Jarvis", "icon": "quit", "danger": True, "command": self.quit},
        ]
        self._context_menu.show(event.x_root, event.y_root, items, status_text=cur_state, badge_text=badge)

    def _open_recent_files(self):
        if not self.closing:
            import hologram_host
            hologram_host.show_hologram({}, dj=sys.modules.get("desktop_jarvis"))

    def _open_clipboard_history(self):
        if self.closing:
            return
        import jarvis_clipboard_history as ch
        res = ch.HISTORY.search(limit=25)
        lines = [f"#{it['id']} — {it['preview']}" for it in (res.get("items") or [])]
        jarvis_menu.open_text_list_dialog(
            self.root, "Clipboard History", "Recent Clipboard (secrets auto-skipped)",
            lines, on_clear=ch.HISTORY.clear,
        )

    def _open_reminders(self):
        if self.closing:
            return
        import jarvis_routines as rt
        rems = rt.SCHEDULER.list_reminders().get("reminders") or []
        routs = rt.SCHEDULER.list_routines().get("routines") or []
        lines = [f"Reminder #{r['id']} [{r['due_label']}]: {r['text']}" for r in rems]
        lines += [f"Routine #{r['id']} [{r['time_label']}] {r['name']}: {', '.join(r['steps'])}" for r in routs]
        jarvis_menu.open_text_list_dialog(
            self.root, "Reminders & Routines", "Active Reminders & Daily Routines", lines,
        )

    def _open_notifications(self):
        if self.closing:
            return
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "analyze_notifications_now"):
            res = dj.analyze_notifications_now(limit=20)
            lines = [res.get("summary", "")] + [
                f"[{n['priority'].upper()} · {n['app']}] {n['sender']}: {n['message']}"
                for n in (res.get("notifications") or [])
            ]
        else:
            lines = ["Notification analyzer unavailable."]
        jarvis_menu.open_text_list_dialog(
            self.root, "Notifications Summary", "Analyzed Notifications (OTPs redacted)", lines,
        )

    def _take_screenshot(self):
        if self.closing:
            return
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "_capture_and_share_screenshot"):
            res, _ = dj._capture_and_share_screenshot(mode="full")
            if self.session and hasattr(self.session, "set_caption"):
                msg = f"Saved {res['name']} & copied!" if res.get("ok") else str(res.get("error") or "Screenshot failed.")
                self.session.set_caption(msg, True)

    def _stop_active_task(self):
        if self.session and hasattr(self.session, "stop_active_task"):
            self.session.stop_active_task()

    def _resume_active_task(self):
        if self.session and hasattr(self.session, "resume_active_task"):
            self.session.resume_active_task()
        self.draw(self.session.state if self.session else "")

    def _input_rect(self) -> tuple[int, int, int, int]:
        """Screen-space (x, y, w, h) matching the exact interior text slot of the 'Talk or type' pill."""
        cfg = _layout_coords(self.layout, bool(self.session))
        pill_left = self.left + cfg["icon_cx"] - SESSION_PILL_W // 2
        return pill_left + 19, self.top + CONTROL_Y - 14, SESSION_PILL_W - 74, 28

    @staticmethod
    def _is_jarvis_window_hwnd(hwnd: int) -> bool:
        if not hwnd:
            return False
        try:
            u32 = ct.windll.user32
            root_h = u32.GetAncestor(hwnd, 3) or hwnd
            buf = ct.create_unicode_buffer(128)
            u32.GetWindowTextW(root_h, buf, 128)
            return buf.value.strip().lower() in ("jarvis", "jarviscaption", "jarvisactionring", "jarvis input")
        except Exception:
            return False

    def _top_external_hwnd(self) -> int:
        try:
            u32 = ct.windll.user32
            fg = u32.GetForegroundWindow()
            if fg and not self._is_jarvis_window_hwnd(fg):
                return int(fg)
            cur = fg or getattr(self, "hwnd", 0)
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            for _ in range(64):
                cur = u32.GetWindow(cur, 2)  # GW_HWNDNEXT
                if not cur:
                    break
                if not u32.IsWindowVisible(cur) or u32.IsIconic(cur):
                    continue
                if self._is_jarvis_window_hwnd(cur):
                    continue
                ex = u32.GetWindowLongW(cur, GWL_EXSTYLE)
                if ex & WS_EX_TOOLWINDOW:
                    continue
                buf = ct.create_unicode_buffer(160)
                u32.GetWindowTextW(cur, buf, 160)
                title = buf.value.strip()
                if not title or title.lower() in ("program manager", "windows input experience"):
                    continue
                return int(cur)
        except Exception:
            pass
        return 0

    def _restore_external_focus(self) -> None:
        prev = int(getattr(self, "_prev_fg_hwnd", 0) or 0)
        self._prev_fg_hwnd = 0
        if not prev:
            return
        try:
            u32 = ct.windll.user32
            cur_fg = u32.GetForegroundWindow()
            # Only return focus if Jarvis itself currently holds foreground (never steal from a newly clicked app).
            if cur_fg and not self._is_jarvis_window_hwnd(cur_fg):
                return
            if u32.IsWindow(prev) and u32.IsWindowVisible(prev) and not u32.IsIconic(prev):
                u32.SetForegroundWindow(prev)
        except Exception:
            pass

    def _toggle_input_bar(self):
        if self.closing:
            return
        bar = getattr(self, "_input_bar", None)
        if bar is None:
            return
        if not self.session or not (self.worker and self.worker.is_alive()):
            self.start()
        if bar.is_open():
            bar.close()
        else:
            self._prev_fg_hwnd = self._top_external_hwnd()
            self.typing_open = True
            self.typing_has_text = False
            self.last_frame = None
            self.draw(self.session.state if self.session else "")
            x, y, w, h = self._input_rect()
            bar.open(x, y, w, h)

    def _on_input_changed(self, has_text: bool):
        self.typing_has_text = bool(has_text)
        self.last_frame = None
        if not self.closing:
            try:
                self.draw(self.session.state if self.session else "")
            except Exception:
                pass

    def _on_input_closed(self):
        self.typing_open = False
        self.typing_has_text = False
        self.last_frame = None
        if not self.closing:
            try:
                self.draw(self.session.state if self.session else "")
            except Exception:
                pass
        self._restore_external_focus()

    def _on_user_text_submit(self, text: str):
        clean = " ".join(str(text or "").split())
        if not clean or self.closing:
            return
        if not self.session or not (self.worker and self.worker.is_alive()):
            self.start()
        if self.session and hasattr(self.session, "send_text"):
            self.session.send_text(clean)
        else:
            dj = sys.modules.get("desktop_jarvis")
            if dj is not None and hasattr(dj, "submit_user_text"):
                dj.submit_user_text(clean)
        bar = getattr(self, "_input_bar", None)
        if bar is not None and bar.is_open():
            bar.close()

    def _open_settings(self):
        if self.closing:
            return
        import jarvis_settings_ui
        jarvis_settings_ui.open_settings_window(parent=self.root, overlay=self)

    def _show_file_matches(self, payload: dict):
        if self.closing or not isinstance(payload, dict):
            return
        popup = getattr(self, "_file_matches_popup", None)
        if popup is None:
            import jarvis_file_matches_ui
            import jarvis_file_index
            popup = self._file_matches_popup = jarvis_file_matches_ui.FileMatchesPopup(
                parent=self.root,
                on_open_file=lambda p: jarvis_file_index.INDEX.open_file(p),
            )
        anchor = (self.left, self.top, EXPANDED_WIDTH if self.expanded else WIDTH, HEIGHT)
        popup.show(
            query=str(payload.get("query") or ""),
            matches=list(payload.get("matches") or []),
            total_matches=payload.get("total_matches"),
            anchor_rect=anchor,
        )

    def _open_about(self):
        if self.closing:
            return
        jarvis_config.show_about_dialog(parent=self.root)

    def _open_key_setup(self):
        if self.closing:
            return
        if jarvis_config.show_api_key_setup_dialog(parent=self.root, force=True):
            if self.worker and self.worker.is_alive() and self.session:
                self._restart_session = True
                self.session.stop.set()
            else:
                self.start()

    def _screen_size(self) -> tuple[int, int]:
        return max(EXPANDED_WIDTH, int(self.root.winfo_screenwidth())), max(HEIGHT, int(self.root.winfo_screenheight()))

    def _clamp_mascot_pos(self, mascot_x: int, top: int) -> tuple[int, int]:
        """Clamp mascot box inside visible screen bounds while staying clear of the (0, 0) failsafe corner."""
        sw, sh = self._screen_size()
        min_mx = (PILL_WIDTH - WIDTH) // 2 + 8
        max_mx = max(min_mx, sw - WIDTH - min_mx)
        min_top = 8
        max_top = max(min_top, sh - HEIGHT - 8)
        return max(min_mx, min(max_mx, round(mascot_x))), max(min_top, min(max_top, round(top)))

    def _set_mascot_pos(self, mascot_x: int, top: int) -> None:
        """Update clamped mascot position, centered controls, and derived window origin self.left."""
        mx, ty = self._clamp_mascot_pos(mascot_x, top)
        layout = "center"
        self.mascot_x = mx
        self.top = ty
        self.layout = layout
        self.left = mx - _layout_coords(layout)["icon_x"]

    def _visible_x_span(self) -> tuple[int, int]:
        """Return screen (left_x, right_x) of the currently visible pill/mascot."""
        cx = self.mascot_x + WIDTH // 2
        half = (PILL_WIDTH // 2 if self.expanded else SESSION_PILL_W // 2) if self.session else WIDTH // 2 + round(4 * self.anim)
        return cx - half, cx + half

    def _reply_position(self, size):
        left, right = self._visible_x_span()
        logo = (left - 8, self.top, right + 8, self.top + HEIGHT)
        reserved = None
        if self._cap_turn_streaming and self._cap_anchor is not None:
            work_h = self._cap_anchor.work[3] - self._cap_anchor.work[1] - 16
            res_h = max(size[1], min(58 * self._cap_anchor.lines + 52, work_h))
            reserved = (self._cap_anchor.width, res_h)
        return self._cap_layout.place(size, logo, reserved_size=reserved)

    def _present_reply(self, card, position=None):
        x, y, w, h = position or self._reply_position(card.size)
        if card.size != (w, h):
            card = card.resize((w, h), Image.Resampling.LANCZOS)
        layered_window.present(self.caption_hwnd, card, x, y)

    def _caption_pos(self, card_w: int, card_h: int, alpha: float | None = None) -> tuple[int, int]:
        """Position the connection badge by the mascot."""
        sw, sh = self._screen_size()
        center_x = self.mascot_x + WIDTH // 2
        cap_left = max(4, min(max(4, sw - card_w - 4), center_x - card_w // 2))
        a = self._cap_alpha if alpha is None else alpha
        slide = round((1.0 - a) * 5)
        below_y = self.top + HEIGHT + 8
        if below_y + card_h > sh - 48 and (self.top - card_h - 8) >= 4:
            cap_y = self.top - card_h - 8 - slide
        else:
            cap_y = min(max(4, sh - card_h - 4), below_y) + slide
        return cap_left, cap_y

    def _init_caption_window(self):
        """Create or recreate the click-through caption overlay window and native HWND."""
        old_win = getattr(self, "caption_win", None)
        if old_win is not None:
            try:
                old_win.destroy()
            except Exception:
                pass
        cap_win = self.caption_win = tk.Toplevel(self.root)
        cap_win.title("JarvisCaption")
        cap_win.overrideredirect(True)
        cap_win.attributes("-topmost", True)
        cap_win.protocol("WM_DELETE_WINDOW", lambda: None)
        cap_bx, cap_by = self._caption_pos(1, 1, alpha=1.0)
        cap_win.geometry(f"1x1+{cap_bx}+{cap_by}")
        self.caption_hwnd = layered_window.enable(cap_win, click_through=True)
        self._cap_last_draw = None

    def resize(self, expanded):
        self.expanded = expanded
        self.anim = 1.0 if expanded else 0.0
        self.vis_width = EXPANDED_WIDTH if expanded else WIDTH

    def start(self):
        try:
            session = self.session = self.session_factory(self.live, muted=self.muted, mic_muted=self.mic_muted)
        except TypeError:
            session = self.session = self.session_factory(self.live, muted=self.muted)
            if hasattr(session, "set_mic_muted"):
                session.set_mic_muted(self.mic_muted)

        def run():
            try:
                asyncio.run(self.run_session(session, self.args))
            except Exception as exc:
                session.error = str(exc) or type(exc).__name__

        self.worker = threading.Thread(target=run, name="Jarvis", daemon=True)
        self.worker.start()

    def toggle_pause(self):
        if self.closing:
            return
        if self.session:
            if not self.session.stop.is_set():
                self.session.stop.set()
                print("[HOTKEY] Paused Jarvis (Alt+Space).", flush=True)
        else:
            self.start()
            print("[HOTKEY] Resumed Jarvis (Alt+Space).", flush=True)

    def quit(self):
        if jarvis_state.STATE.is_enabled():
            jarvis_state.STATE.update_ui_prefs(mascot_x=self.mascot_x, top=self.top, muted=self.muted)
        bar = getattr(self, "_input_bar", None)
        if bar is not None and bar.is_open():
            bar.close()
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "clear_pending_user_text"):
            dj.clear_pending_user_text()
        self.closing = True
        if self.session:
            self.session.stop.set()

    def _hit_zone(self, lx, ly):
        cfg = _layout_coords(self.layout, bool(self.session))
        if self.session and (lx - cfg["icon_cx"] - STOP_OFFSET)**2 + (ly - CONTROL_Y)**2 <= 19**2:
            return "stop"
        if self.anim >= 0.85:
            for kind in ("mic", "speaker"):
                if (lx - cfg[kind + "_x"])**2 + (ly - CONTROL_Y)**2 <= 28**2:
                    return kind
        if self.session and (cfg["icon_cx"] - SESSION_PILL_W // 2) <= lx <= (cfg["icon_cx"] + STOP_OFFSET - 21) and abs(ly - CONTROL_Y) <= SESSION_PILL_H // 2:
            return "type"
        if abs(lx - cfg["icon_cx"]) <= WIDTH // 2 and 0 <= ly <= 120:
            return "cloud"
        return None

    def _activate_zone(self, zone):
        if zone == "stop":
            bar = getattr(self, "_input_bar", None)
            if bar is not None and bar.is_open() and bar.has_text():
                bar.submit()
                return
            if self.session:
                self.session.stop.set()
            return
        if zone == "mic":
            self.mic_muted = not self.mic_muted
            if self.session and hasattr(self.session, "set_mic_muted"):
                self.session.set_mic_muted(self.mic_muted)
            self.draw(self.session.state if self.session else "")
            return
        if zone == "speaker":
            self.muted = not self.muted
            if jarvis_state.STATE.is_enabled():
                jarvis_state.STATE.update_ui_prefs(muted=self.muted)
            if self.session:
                self.session.set_muted(self.muted)
            self.draw(self.session.state if self.session else "")
            return
        if zone == "type":
            self._toggle_input_bar()
            return
        if zone == "cloud":
            if self.session:
                self.session.stop.set()
            else:
                self.start()

    def click(self, event):
        if self.closing:
            return
        lx = event.x_root - self.left if getattr(event, "x_root", None) is not None else event.x
        ly = event.y_root - self.top if getattr(event, "y_root", None) is not None else event.y
        zone = self._hit_zone(lx, ly)
        if zone:
            self._activate_zone(zone)

    def _sync_window_pos(self, redraw: bool = False):
        """Sync Tk geometry plus main and caption layered windows to current (mascot_x, top, layout)."""
        try:
            self.root.geometry(f"+{self.left}+{self.top}")
        except Exception:
            pass
        if redraw:
            state = ""
            if self.session:
                state = "Stopping" if self.session.stop.is_set() else self.session.state
            self.draw(state, blink=0.0)
            self.last_frame = None
        elif self._last_frame_img is not None:
            try:
                layered_window.present(self.hwnd, self._last_frame_img, self.left, self.top)
            except Exception:
                pass
        if self._last_cap_card is not None and self._cap_alpha > 0.01 and self._cap_text and layered_window.is_valid(self.caption_hwnd):
            try:
                self._present_reply(self._last_cap_card)
            except Exception:
                pass
        bar = getattr(self, "_input_bar", None)
        if bar is not None and bar.is_open():
            x, y, w, h = self._input_rect()
            bar.reposition(x, y, w, h)

    def _on_press(self, event):
        if self.closing:
            return
        lx = event.x_root - self.left
        ly = event.y_root - self.top
        zone = self._hit_zone(lx, ly)
        in_pill = self.session and abs(lx - EXPANDED_WIDTH // 2) <= SESSION_PILL_W // 2 and abs(ly - CONTROL_Y) <= SESSION_PILL_H // 2
        if zone is None and not in_pill:
            self._drag_origin = None
            self._dragging = False
            self._drag_moved = False
            return
        self._drag_origin = (event.x_root, event.y_root, self.mascot_x, self.top, lx, ly)
        self._dragging = True
        self._drag_moved = False

    def _on_drag(self, event):
        if not self._dragging or self._drag_origin is None or self.closing:
            return
        sx, sy, s_mx, s_top, _, _ = self._drag_origin
        dx = event.x_root - sx
        dy = event.y_root - sy
        if not self._drag_moved:
            if dx * dx + dy * dy < 25:
                return
            self._drag_moved = True
            self.hover_btn = None
            self.expanded = False
            self._in_bar_prev = False
            try:
                self.root.configure(cursor="fleur")
            except Exception:
                pass
        old_layout = self.layout
        old_mx, old_top = self.mascot_x, self.top
        self._set_mascot_pos(s_mx + dx, s_top + dy)
        if self.mascot_x != old_mx or self.top != old_top or self.layout != old_layout:
            self._sync_window_pos(redraw=(self.layout != old_layout))

    def _on_release(self, event):
        was_moved = self._drag_moved
        origin = self._drag_origin
        self._dragging = False
        self._drag_moved = False
        self._drag_origin = None
        try:
            self.root.configure(cursor="hand2")
        except Exception:
            pass
        if self.closing or origin is None:
            return
        if was_moved:
            if jarvis_state.STATE.is_enabled():
                jarvis_state.STATE.update_ui_prefs(mascot_x=self.mascot_x, top=self.top)
            return
        lx = event.x_root - self.left
        ly = event.y_root - self.top
        zone = self._hit_zone(lx, ly) or self._hit_zone(origin[4], origin[5])
        if zone:
            self._activate_zone(zone)

    def draw(self, state, blink=0.0, implode=0.0):
        ease = max(0.0, min(1.08, self.anim))
        self.vis_width = round(WIDTH + (PILL_WIDTH - WIDTH) * min(1.0, ease))
        if self.vis_width % 2:
            self.vis_width += 1
        cur_mode = self.session.get_mode() if (self.session and hasattr(self.session, "get_mode")) else "command"
        cur_slow = self.session.is_network_slow() if (self.session and hasattr(self.session, "is_network_slow")) else False
        cur_conn = self.session.get_connection_state() if (self.session and hasattr(self.session, "get_connection_state")) else ""
        frame = render_frame(
            EXPANDED_WIDTH, state, self.live, self.muted, self.mic_muted,
            self.hover_btn, progress=ease, bounce_y=self._bounce_y, blink=blink, implode=implode, layout=self.layout,
            mode=cur_mode, net_slow=cur_slow,
            typing_open=bool(getattr(self, "typing_open", False)),
            typing_has_text=bool(getattr(self, "typing_has_text", False)),
            wave_idx=int(getattr(self, "_wave_idx", 0)),
            conn_state=cur_conn,
        )
        self._last_frame_img = frame
        layered_window.present(self.hwnd, frame, self.left, self.top)

    def tick(self):
        now = time.monotonic()
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None:
            open_ev = getattr(dj, "_OPEN_SETTINGS_EVENT", None)
            if open_ev is not None and open_ev.is_set():
                open_ev.clear()
                self._open_settings()
            pop_fm = getattr(dj, "_pop_latest_file_matches", None)
            if callable(pop_fm):
                try:
                    fm_payload = pop_fm(respect_delay=True)
                except TypeError:
                    fm_payload = pop_fm()
                if fm_payload is not None:
                    if fm_payload.get("close"):
                        fm_pop = getattr(self, "_file_matches_popup", None)
                        if fm_pop is not None:
                            fm_pop.close()
                    else:
                        self._show_file_matches(fm_payload)
        if self.session and dj is not None and getattr(dj, "APP_EXIT", None) is not None and dj.APP_EXIT.is_set():
            if self._implode_start is None:
                self._implode_start = now
            self.quit()
        if self.worker and not self.worker.is_alive():
            error = self.session.error
            self.worker = self.session = None
            if self._restart_session and not self.closing:
                self._restart_session = False
                self.start()
            elif error and not self.closing:
                if jarvis_config.is_api_key_error(error):
                    retry = messagebox.askyesno(
                        "Jarvis-Beta — API Key Issue",
                        f"{error}\n\nWould you like to update your Gemini API keys now?",
                        parent=self.root,
                    )
                    if retry and jarvis_config.show_api_key_setup_dialog(
                        parent=self.root, force=True, initial_error=error
                    ):
                        self.start()
                    else:
                        self.quit()
                else:
                    messagebox.showerror("Jarvis", error, parent=self.root)
        imploding = self._implode_start is not None
        implode_u = min(1.0, (now - self._implode_start) / self._implode_dur) if imploding else 0.0
        implode_done = (not imploding) or (implode_u >= 1.0)
        if self.closing and not self.worker and implode_done:
            fm_pop = getattr(self, "_file_matches_popup", None)
            if fm_pop is not None:
                fm_pop.close()
            ring = getattr(self, "_action_ring", None)
            if ring is not None:
                ring.destroy()
            try:
                layered_window.remove_taskbar_tab(self.hwnd)
            except Exception:
                pass
            layered_window.present(self.hwnd, self._blank_1x1, self.left, self.top)
            if layered_window.is_valid(self.caption_hwnd):
                cap_bx, cap_by = self._caption_pos(1, 1, alpha=1.0)
                layered_window.present(self.caption_hwnd, self._blank_1x1, cap_bx, cap_by)
            self.root.destroy()
            return

        dt = min(0.04, max(0.004, now - self._last_tick))
        self._last_tick = now

        x, y = self.root.winfo_pointerxy()
        vis_l, vis_r = self._visible_x_span()
        over_cloud = self.mascot_x <= x <= self.mascot_x + WIDTH and 0 <= y - self.top <= 120
        over_row = (self.session or self.expanded) and vis_l <= x <= vis_r and abs(y - self.top - CONTROL_Y) <= 28
        in_hit = not self._drag_moved and (over_cloud or over_row)
        if in_hit:
            self._leave_until = now + 0.14
            target_expanded = True
        else:
            target_expanded = (not self._drag_moved) and (now < self._leave_until)

        hover_enter = in_hit and not self._in_bar_prev and not self.expanded
        self._in_bar_prev = in_hit
        self.expanded = target_expanded

        if hover_enter:
            self._bounce_v = -128.0

        # Substepped plush damped spring for mascot hop + gentle squash/stretch
        if abs(self._bounce_y) >= 0.02 or abs(self._bounce_v) >= 0.4:
            sdt = dt / 4.0
            for _ in range(4):
                acc = -148.0 * self._bounce_y - 9.4 * self._bounce_v
                self._bounce_v += acc * sdt
                self._bounce_y += self._bounce_v * sdt
            if abs(self._bounce_y) < 0.03 and abs(self._bounce_v) < 0.6:
                self._bounce_y = 0.0
                self._bounce_v = 0.0

        # Smooth monotonic capsule open & close (collapses briskly during active drag so mascot sits neatly in corners)
        target = 1.0 if self.expanded else 0.0
        self._anim_v = 0.0
        if self.anim != target:
            rate = 26.0 if self._drag_moved else (15.0 if self.expanded else 13.5)
            self.anim += (target - self.anim) * (1.0 - math.exp(-rate * dt))
            if abs(target - self.anim) < 0.003:
                self.anim = target

        if imploding:
            self.expanded = False
            if self.anim > 0.0:
                self.anim += (0.0 - self.anim) * (1.0 - math.exp(-28.0 * dt))
                if self.anim < 0.005:
                    self.anim = 0.0
            step_q = max(0, min(_IMPLODE_STEPS, round(implode_u * _IMPLODE_STEPS)))
            frame_key = ("IMPLODE", step_q, round(self.anim, 2))
            if frame_key != self.last_frame:
                self.draw("", blink=0.0, implode=step_q / float(_IMPLODE_STEPS))
                self.last_frame = frame_key
        else:
            raw_hover = None if self._drag_moved else (self._hit_zone(x - self.left, y - self.top) if self.anim >= 0.85 else None)
            self.hover_btn = raw_hover if raw_hover in ("mic", "speaker") else None
            state = ""
            cur_mode = "command"
            cur_slow = False
            cur_conn = ""
            if self.session:
                state = "Stopping" if self.session.stop.is_set() else self.session.state
                if hasattr(self.session, "get_connection_state"):
                    cur_conn = self.session.get_connection_state()
                if state != "Stopping" and cur_conn in ("Connecting", "Offline"):
                    state = cur_conn
                elif state == "Listening" and hasattr(self.session, "is_watching") and self.session.is_watching():
                    state = "Watching"
                if hasattr(self.session, "get_mode"):
                    cur_mode = self.session.get_mode()
                if hasattr(self.session, "is_network_slow"):
                    cur_slow = self.session.is_network_slow()

            if state in ("Speaking", "Working", "Replying"):
                self._wave_idx = int(now * 6.5) % 5
            elif state == "Connecting":
                self._wave_idx = int(now * 3.0) % 3
            elif state in ("Listening", "Watching") and not self.mic_muted:
                self._wave_idx = 0 if (int(now * 1.4) % 4) in (0, 2) else (1 if (int(now * 1.4) % 4) == 1 else 2)
            else:
                self._wave_idx = 5

            frame_key = (state, self.live, self.layout, cur_mode, cur_slow, cur_conn, round(self.anim, 3), round(self._bounce_y, 2), self.muted, self.mic_muted, bool(getattr(self, "typing_open", False)), bool(getattr(self, "typing_has_text", False)), self._wave_idx, self.hover_btn)
            if frame_key != self.last_frame:
                self.draw(state)
                self.last_frame = frame_key

        # Keep a consistent anchor & monotonic box size throughout each streamed reply
        if self.session and hasattr(self.session, "get_caption"):
            seq, cap_txt, cap_done = self.session.get_caption()
            if seq != self._cap_seq:
                self._cap_seq = seq
                if cap_txt:
                    prev_norm = " ".join(self._cap_text.split()).lower()
                    curr_norm = " ".join(cap_txt.split()).lower()
                    if prev_norm and prev_norm == curr_norm and not self._cap_done:
                        self._cap_done = cap_done
                        hold = max(5.0, min(10.0, 2.8 + 0.055 * len(cap_txt))) if cap_done else 12.0
                        self._cap_hide_at = max(self._cap_hide_at, now + hold)
                    else:
                        same_stream = False
                        if prev_norm and not self._cap_done:
                            if curr_norm.startswith(prev_norm[:max(1, min(len(prev_norm), 12))]):
                                same_stream = True
                            elif len(prev_norm) >= 24 and len(curr_norm) >= 24 and prev_norm[12:36] in curr_norm:
                                same_stream = True
                            elif len(curr_norm) >= len(prev_norm) and len(prev_norm) >= 16:
                                pw = prev_norm.split()
                                cw = curr_norm.split()
                                if pw and cw and len(set(pw[:4]) & set(cw[:6])) >= min(2, len(pw)):
                                    same_stream = True
                        new_turn = (not self._cap_text) or self._cap_done or (not same_stream)
                        if new_turn or self._cap_anchor is None:
                            self._cap_reveal_px = 0.0
                            self._cap_reveal_vel = 0.0
                            self._cap_turn_streaming = not cap_done
                            self._cap_turn_min_w = 0
                            self._cap_turn_min_h = 0
                            self._cap_prev_lines = 0
                            recent = getattr(self.session, "last_action_point", None)
                            self._cap_anchor = jarvis_caption.capture(recent, self._screen_size())
                            self._cap_layout = jarvis_caption.ReplyLayout(self._cap_anchor)
                            self._cap_contrast = None
                            self._cap_last_draw = None
                        prev_total = self._cap_total_px
                        prev_lines = self._cap_prev_lines
                        self._cap_text = cap_txt
                        self._cap_done = cap_done
                        c_bg, _, _, c_spans, c_end, _ = _caption_parts(
                            cap_txt, self._cap_anchor.width, self._cap_anchor.lines,
                            self._cap_turn_min_w, self._cap_turn_min_h,
                        )
                        self._cap_size = c_bg.size
                        self._cap_turn_min_w = max(self._cap_turn_min_w, c_bg.width - 75)
                        self._cap_turn_min_h = max(self._cap_turn_min_h, c_bg.height - 24)
                        # If a top line scrolled off at max_lines, shift reveal offset instead of jumping/flashing.
                        if not new_turn and prev_lines >= self._cap_anchor.lines and c_end < prev_total:
                            self._cap_reveal_px = max(0.0, self._cap_reveal_px - (prev_total - c_end))
                        self._cap_prev_lines = len(c_spans)
                        self._cap_total_px = c_end
                        hold = max(5.0, min(10.0, 2.8 + 0.055 * len(cap_txt))) if cap_done else 12.0
                        self._cap_hide_at = now + hold
                else:
                    self._cap_done = True
                    self._cap_hide_at = 0.0

        pending = (self._cap_layout and not self._cap_layout.ready
                   and now < self._cap_layout.deadline)
        if not pending and self._cap_text and self._cap_reveal_px < self._cap_total_px:
            # Smooth feathered wipe tuned ~4x faster than before so replies glide in without dragging.
            gap = max(0.0, self._cap_total_px - self._cap_reveal_px)
            min_vel = 1150.0 if self._cap_done else 900.0
            target_vel = min(4800.0, max(min_vel, gap * 16.0))
            if self._cap_reveal_px == 0.0 and self._cap_reveal_vel == 0.0:
                self._cap_reveal_vel = min_vel
            accel = 28.0 if target_vel > self._cap_reveal_vel else 18.0
            self._cap_reveal_vel += (target_vel - self._cap_reveal_vel) * (1.0 - math.exp(-accel * dt))
            self._cap_reveal_px = min(self._cap_total_px, self._cap_reveal_px + self._cap_reveal_vel * dt)
            if self._cap_total_px - self._cap_reveal_px < 0.5:
                self._cap_reveal_px = self._cap_total_px
                self._cap_reveal_vel = 0.0
            if self._cap_done:
                self._cap_hide_at = max(self._cap_hide_at, now + 4.5)
        elif self._cap_reveal_px >= self._cap_total_px:
            self._cap_reveal_vel = 0.0

        cap_target = 1.0 if (self._cap_text and now < self._cap_hide_at and not self.closing) else 0.0
        if not pending and self._cap_alpha != cap_target:
            rate = 24.0 if cap_target > self._cap_alpha else 10.0
            self._cap_alpha += (cap_target - self._cap_alpha) * (1.0 - math.exp(-rate * dt))
            if abs(cap_target - self._cap_alpha) < 0.015:
                self._cap_alpha = cap_target
                if cap_target == 0.0:
                    self._cap_text = ""
                    self._cap_layout = None
                    self._cap_contrast = None
                    self._cap_reveal_px = 0.0
                    self._cap_reveal_vel = 0.0
                    self._cap_total_px = 0.0
                    self._cap_turn_streaming = False
                    self._cap_turn_min_w = 0
                    self._cap_turn_min_h = 0
                    self._cap_prev_lines = 0

        net_slow_now = self.session.is_network_slow() if (self.session and hasattr(self.session, "is_network_slow")) else False
        showing_reply = self._cap_alpha > 0.01 and bool(self._cap_text)
        slow_target = 1.0 if (net_slow_now and not showing_reply and not self.closing) else 0.0
        if self._slow_alpha != slow_target:
            s_rate = 14.0 if slow_target > self._slow_alpha else 10.0
            self._slow_alpha += (slow_target - self._slow_alpha) * (1.0 - math.exp(-s_rate * dt))
            if abs(slow_target - self._slow_alpha) < 0.015:
                self._slow_alpha = slow_target
        reveal_key = round(self._cap_reveal_px) if self._cap_reveal_px < self._cap_total_px else -1
        position = None
        dark = False
        if showing_reply and not pending:
            position = self._reply_position(self._cap_size)
            x, y, w, h = position
            # Exclude the detached dot from the main card's brightness sample.
            boxes = ((x, y, x + w - round(51 * w / self._cap_size[0]), y + h),)
            if self._cap_contrast is None:
                self._cap_contrast = jarvis_caption.CardContrast(boxes, edges_only=self._last_cap_card is not None)
            else:
                self._cap_contrast.refresh(boxes)
            dark = self._cap_contrast.dark[0]
        cap_key = (self._cap_text, round(self._cap_alpha, 2), round(self._slow_alpha, 2), reveal_key, self.left, self.top, dark)
        if not pending and cap_key != self._cap_last_draw:
            if not self.closing and not layered_window.is_valid(self.caption_hwnd):
                try:
                    self._init_caption_window()
                except Exception:
                    pass
            try:
                if (self._cap_alpha <= 0.01 or not self._cap_text) and self._slow_alpha > 0.01:
                    badge = _slow_conn_badge()
                    if self._slow_alpha < 0.99:
                        badge = badge.copy()
                        badge.putalpha(badge.getchannel("A").point(lambda p: round(p * self._slow_alpha)))
                    self._last_cap_card = badge
                    cap_left, cap_y = self._caption_pos(badge.width, badge.height, alpha=self._slow_alpha)
                    layered_window.present(self.caption_hwnd, badge, cap_left, cap_y)
                elif self._cap_alpha <= 0.01 or not self._cap_text:
                    self._last_cap_card = None
                    cap_bx, cap_by = self._caption_pos(1, 1, alpha=1.0)
                    layered_window.present(self.caption_hwnd, self._blank_1x1, cap_bx, cap_by)
                else:
                    card = render_caption(
                        self._cap_text, self._cap_reveal_px,
                        self._cap_anchor.width, self._cap_anchor.lines,
                        self._cap_turn_min_w, self._cap_turn_min_h,
                        dark=dark,
                    )
                    if self._cap_alpha < 0.99:
                        card = card.copy()
                        card.putalpha(card.getchannel("A").point(lambda p: round(p * self._cap_alpha)))
                    self._last_cap_card = card
                    self._present_reply(card, position)
                self._cap_last_draw = cap_key
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1400 and not self.closing:
                    try:
                        self._init_caption_window()
                    except Exception:
                        pass
                else:
                    print(f"[OVERLAY] caption draw skipped: {exc}", flush=True)
                    self._cap_last_draw = cap_key
            except Exception as exc:
                print(f"[OVERLAY] caption draw skipped: {exc}", flush=True)
                self._cap_last_draw = cap_key

        ring = getattr(self, "_action_ring", None)
        if ring is not None:
            ring.tick(now)
        animating = (
            imploding
            or (ring is not None and ring.is_animating())
            or self.anim not in (0.0, 1.0)
            or self._anim_v != 0.0
            or self._bounce_y != 0.0
            or self._bounce_v != 0.0
            or self._cap_alpha != cap_target
            or self._slow_alpha != slow_target
            or (bool(self._cap_text) and self._cap_reveal_px < self._cap_total_px)
        )
        spent_ms = (time.monotonic() - now) * 1000.0
        mascot_animating = (
            self.anim not in (0.0, 1.0)
            or self._anim_v != 0.0
            or self._bounce_y != 0.0
            or self._bounce_v != 0.0
        )
        target_ms = 6.0 if imploding else (14.0 if animating and not mascot_animating else 8.0)
        delay_ms = max(1, round(target_ms - spent_ms)) if animating else 24
        self.root.after(delay_ms, self.tick)

    def run(self):
        winmm = None
        if os.name == "nt":
            try:
                winmm = ct.WinDLL("winmm")
                winmm.timeBeginPeriod.argtypes = [wt.UINT]
                winmm.timeBeginPeriod.restype = wt.UINT
                winmm.timeEndPeriod.argtypes = [wt.UINT]
                winmm.timeEndPeriod.restype = wt.UINT
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None
        try:
            self.tick()
            self.root.mainloop()
        finally:
            if winmm:
                try:
                    winmm.timeEndPeriod(1)
                except Exception:
                    pass


class Session:
    """Thread-safe bridge between Overlay controls and desktop_jarvis.main."""

    def __init__(self, live: bool = True, muted: bool = True, mic_muted: bool = False):
        self.stop = threading.Event()
        self.muted = muted
        self.mic_muted = mic_muted
        self.state = "Connecting"
        self.error = None
        self._player = None
        self._cap_lock = threading.Lock()
        self.caption = ""
        self.caption_done = True
        self.last_action_point = None
        self.caption_seq = 0

    def set_muted(self, muted: bool):
        self.muted = muted
        if muted and self._player is not None:
            self._player.clear()

    def set_mic_muted(self, muted: bool):
        self.mic_muted = muted

    def send_text(self, text: str) -> bool:
        clean = " ".join(str(text or "").split())
        if not clean:
            return False
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "submit_user_text"):
            if self.state in ("Listening", "Connecting"):
                self.state = "Working"
            return bool(dj.submit_user_text(clean))
        return False

    def set_caption(self, text: str, done: bool = False):
        clean = " ".join(text.split())
        with self._cap_lock:
            self.caption = clean
            self.caption_done = done
            self.caption_seq += 1

    def get_caption(self):
        with self._cap_lock:
            return self.caption_seq, self.caption, self.caption_done

    def get_mode(self) -> str:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "get_mode"):
            return dj.get_mode()
        return "command"

    def stop_active_task(self) -> dict:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "stop_active_task"):
            return dj.stop_active_task()
        return {"ok": True, "stopped_goal": False, "stopped_watch": False}

    def resume_active_task(self) -> dict:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "resume_active_goal"):
            return dj.resume_active_goal()
        return {"ok": False, "resumed": False}

    def is_goal_paused(self) -> bool:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "is_goal_paused"):
            return bool(dj.is_goal_paused())
        return False

    def is_watching(self) -> bool:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and getattr(dj, "WATCH_ACTIVE", None) is not None:
            return dj.WATCH_ACTIVE.is_set()
        return False

    def is_network_slow(self) -> bool:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "is_network_slow"):
            return dj.is_network_slow()
        return False

    def get_connection_state(self) -> str:
        dj = sys.modules.get("desktop_jarvis")
        if dj is not None and hasattr(dj, "get_connection_state"):
            return str(dj.get_connection_state())
        return "Connecting" if self.state == "Connecting" else "Connected"


async def run_session(session: Session, args):
    """Run desktop_jarvis.main with overlay state, captions, speaker/mic mute, and stop hooks."""
    import desktop_jarvis
    desktop_jarvis.APP_EXIT.clear()

    orig_player_cls = desktop_jarvis.AudioPlayer
    orig_run_tool = desktop_jarvis.run_tool
    orig_early_focus = getattr(desktop_jarvis, "_early_focus", None)
    orig_input_stream = desktop_jarvis.sd.RawInputStream

    class OverlayAudioPlayer(orig_player_cls):
        def __init__(self, speed: float | None = None):
            try:
                super().__init__(speed=speed)
            except TypeError:
                super().__init__()
            session._player = self

        def push(self, pcm: bytes):
            if session.muted:
                return
            session.state = "Speaking"
            super().push(pcm)

    def handle_reply(text: str, done: bool):
        session.set_caption(text, done)
        if not session.stop.is_set():
            if not done:
                session.state = "Replying" if session.muted else "Speaking"
            elif session.muted:
                session.state = "Listening"

    def muted_raw_input_stream(*s_args, **s_kwargs):
        orig_cb = s_kwargs.get("callback")
        if orig_cb is not None:
            def wrapped_cb(indata, frames, time_info, status):
                if session.mic_muted:
                    orig_cb(b"\x00" * len(indata), frames, time_info, status)
                else:
                    orig_cb(indata, frames, time_info, status)
            s_kwargs["callback"] = wrapped_cb
        return orig_input_stream(*s_args, **s_kwargs)

    def wrapped_run_tool(name, tool_args):
        session.state = "Working"
        try:
            result = orig_run_tool(name, tool_args)
            point = jarvis_caption.action_point(result[0])
            if point:
                session.last_action_point = point
            return result
        finally:
            if not session.stop.is_set():
                session.state = "Listening"

    def wrapped_early_focus(app, original, stop, launch=False):
        session.state = "Working"
        try:
            return orig_early_focus(app, original, stop, launch)
        finally:
            if not session.stop.is_set():
                session.state = "Listening"

    desktop_jarvis.AudioPlayer = OverlayAudioPlayer
    desktop_jarvis.run_tool = wrapped_run_tool
    if orig_early_focus is not None:
        desktop_jarvis._early_focus = wrapped_early_focus
    desktop_jarvis.sd.RawInputStream = muted_raw_input_stream

    async def watch_stop(main_task: asyncio.Task):
        while not session.stop.is_set() and not desktop_jarvis.APP_EXIT.is_set():
            if session.state == "Connecting" and getattr(desktop_jarvis, "is_live_connected", lambda: False)():
                session.state = "Listening"
            elif session.state == "Speaking" and session._player is not None:
                with session._player._tlock:
                    empty = len(session._player._buf) == 0
                if empty:
                    session.state = "Listening"
            await asyncio.sleep(0.05)
        if desktop_jarvis.APP_EXIT.is_set():
            session.stop.set()
        main_task.cancel()

    async def run_main():
        import inspect
        kw = dict(live_screen=True, fps=args.fps, model=args.model)
        params = inspect.signature(desktop_jarvis.main).parameters.values()
        if any(p.name == "on_reply" or p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
            kw["on_reply"] = handle_reply
        kw["mic_muted"] = lambda: session.mic_muted
        await desktop_jarvis.main(**kw)

    try:
        main_task = asyncio.create_task(run_main())
        watcher = asyncio.create_task(watch_stop(main_task))
        try:
            await main_task
        except asyncio.CancelledError:
            pass
        finally:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
    finally:
        desktop_jarvis.AudioPlayer = orig_player_cls
        desktop_jarvis.run_tool = orig_run_tool
        if orig_early_focus is not None:
            desktop_jarvis._early_focus = orig_early_focus
        desktop_jarvis.sd.RawInputStream = orig_input_stream
        session._player = None
