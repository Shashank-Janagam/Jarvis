"""Click-through, topmost, per-pixel-alpha on-screen annotation overlay (pure Win32).

Draws crisp boxes, circles, directional arrows, and pill labels over screen regions to guide
the user visually without stealing focus or blocking mouse clicks. Auto-fades cleanly.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import math
import os
import threading
import time

from PIL import Image, ImageDraw, ImageFont

import layered_window

_COLORS = {
    "blue": (86, 148, 255),
    "cyan": (56, 210, 235),
    "green": (62, 210, 126),
    "yellow": (255, 204, 68),
    "orange": (255, 146, 62),
    "red": (255, 92, 92),
    "white": (245, 245, 250),
}


def _parse_rgb(color: str) -> tuple[int, int, int]:
    s = str(color or "cyan").strip().lower()
    if s in _COLORS:
        return _COLORS[s]
    if s.startswith("#") and len(s) == 7:
        try:
            return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))
        except ValueError:
            pass
    return _COLORS["cyan"]


def _label_font(size: int = 16):
    for name in ("segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"):
        p = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)
        if os.path.isfile(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def render_annotations(items: list[dict], width: int, height: int, alpha_scale: float = 1.0) -> Image.Image:
    """Render annotation shapes (normalized 0..1000 coords) onto a transparent RGBA image."""
    w, h = max(1, int(width)), max(1, int(height))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font = _label_font(16)
    a_main = max(0, min(255, round(245 * alpha_scale)))
    a_glow = max(0, min(255, round(80 * alpha_scale)))
    a_fill = max(0, min(255, round(32 * alpha_scale)))

    for it in items:
        kind = str(it.get("kind") or "box").lower()
        rgb = _parse_rgb(str(it.get("color") or "cyan"))
        x1 = round(max(0.0, min(1000.0, float(it.get("x", 0)))) * w / 1000.0)
        y1 = round(max(0.0, min(1000.0, float(it.get("y", 0)))) * h / 1000.0)
        x2 = round(max(0.0, min(1000.0, float(it.get("x2", it.get("x", 0))))) * w / 1000.0)
        y2 = round(max(0.0, min(1000.0, float(it.get("y2", it.get("y", 0))))) * h / 1000.0)
        label = str(it.get("text") or "").strip()[:80]

        if kind == "box":
            if abs(x2 - x1) < 10:
                x1, x2 = max(0, x1 - 45), min(w - 1, x1 + 45)
            if abs(y2 - y1) < 10:
                y1, y2 = max(0, y1 - 24), min(h - 1, y1 + 24)
            lx, rx = min(x1, x2), max(x1, x2)
            ty, by = min(y1, y2), max(y1, y2)
            draw.rounded_rectangle((lx - 2, ty - 2, rx + 2, by + 2), 10, outline=(*rgb, a_glow), width=8)
            draw.rounded_rectangle((lx, ty, rx, by), 8, fill=(*rgb, a_fill), outline=(*rgb, a_main), width=3)
            anchor_xy = (lx, max(6, ty - 34))
        elif kind == "circle":
            rad = max(24, round(math.hypot(x2 - x1, y2 - y1) / 2) if (x2 != x1 or y2 != y1) else 36)
            cx = (x1 + x2) // 2 if (x2 != x1 or y2 != y1) else x1
            cy = (y1 + y2) // 2 if (x2 != x1 or y2 != y1) else y1
            draw.ellipse((cx - rad - 2, cy - rad - 2, cx + rad + 2, cy + rad + 2), outline=(*rgb, a_glow), width=8)
            draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(*rgb, a_fill), outline=(*rgb, a_main), width=3)
            anchor_xy = (max(6, cx - rad), max(6, cy - rad - 34))
        elif kind == "arrow":
            if x1 == x2 and y1 == y2:
                x1, y1 = max(0, x2 - 90), max(0, y2 - 70)
            draw.line((x1, y1, x2, y2), fill=(*rgb, a_glow), width=10)
            draw.line((x1, y1, x2, y2), fill=(*rgb, a_main), width=4)
            ang = math.atan2(y2 - y1, x2 - x1)
            head = 18
            p1 = (round(x2 - head * math.cos(ang - 0.5)), round(y2 - head * math.sin(ang - 0.5)))
            p2 = (round(x2 - head * math.cos(ang + 0.5)), round(y2 - head * math.sin(ang + 0.5)))
            draw.polygon([(x2, y2), p1, p2], fill=(*rgb, a_main))
            anchor_xy = (max(6, min(w - 180, x1)), max(6, y1 - 34))
        else:
            anchor_xy = (max(6, min(w - 200, x1)), max(6, min(h - 40, y1)))

        if label:
            tb = draw.textbbox((0, 0), label, font=font)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            px, py = anchor_xy
            px = max(6, min(w - tw - 26, px))
            py = max(6, min(h - th - 16, py))
            draw.rounded_rectangle((px, py, px + tw + 20, py + th + 12), 10, fill=(20, 22, 28, max(0, min(255, round(235 * alpha_scale)))), outline=(*rgb, a_main), width=2)
            draw.text((px + 10, py + 5), label, font=font, fill=(248, 249, 252, a_main))

    return canvas


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class ScreenAnnotator:
    """Thread-safe click-through Win32 layered overlay that auto-fades annotations."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[dict] = []
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._hwnd = 0

    def annotate(
        self,
        kind: str = "box",
        x: float = 500,
        y: float = 500,
        x2: float | None = None,
        y2: float | None = None,
        text: str = "",
        color: str = "cyan",
        duration_s: float = 5.0,
        clear_previous: bool = False,
    ) -> dict:
        dur = max(0.8, min(20.0, float(duration_s or 5.0)))
        now = time.monotonic()
        entry = {
            "kind": str(kind or "box").lower(),
            "x": float(x),
            "y": float(y),
            "x2": float(x if x2 is None else x2),
            "y2": float(y if y2 is None else y2),
            "text": str(text or "")[:80],
            "color": str(color or "cyan"),
            "expires": now + dur,
        }
        with self._lock:
            if clear_previous:
                self._items.clear()
            self._items.append(entry)
            if len(self._items) > 12:
                self._items = self._items[-12:]
            count = len(self._items)
        self._ensure_thread()
        self._wake.set()
        return {"ok": True, "kind": entry["kind"], "active_annotations": count, "duration_s": dur}

    def clear(self) -> dict:
        with self._lock:
            cleared = len(self._items)
            self._items.clear()
        self._wake.set()
        return {"ok": True, "cleared": cleared}

    def _ensure_thread(self) -> None:
        if os.name != "nt":
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            t = threading.Thread(target=self._loop, name="JarvisAnnotator", daemon=True)
            self._thread = t
        t.start()

    def _create_hwnd(self, w: int, h: int) -> int:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        hinst = k32.GetModuleHandleW(None)
        cls_name = "JarvisAnnotationOverlay"
        wndproc_t = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self._wndproc = wndproc_t(lambda hw, msg, wp, lp: u32.DefWindowProcW(hw, msg, wp, lp))
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        u32.RegisterClassExW(ctypes.byref(wc))
        ex = 0x00080000 | 0x00000020 | 0x00000008 | 0x08000000 | 0x00000080
        # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        hwnd = u32.CreateWindowExW(ex, cls_name, "JarvisAnnotate", 0x80000000, 0, 0, w, h, None, None, hinst, None)
        if hwnd:
            u32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        return int(hwnd or 0)

    def _loop(self) -> None:
        u32 = ctypes.windll.user32
        sw = int(u32.GetSystemMetrics(0) or 1920)
        sh = int(u32.GetSystemMetrics(1) or 1080)
        hwnd = self._create_hwnd(sw, sh)
        if not hwnd:
            return
        self._hwnd = hwnd
        blank = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        had_visible = False
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                with self._lock:
                    self._items = [it for it in self._items if it["expires"] > now]
                    snap = list(self._items)
                if not snap:
                    if had_visible:
                        layered_window.present(hwnd, blank, 0, 0)
                        had_visible = False
                    self._wake.wait(timeout=0.5)
                    self._wake.clear()
                    continue
                min_rem = min(it["expires"] - now for it in snap)
                alpha_scale = max(0.0, min(1.0, min_rem / 0.45)) if min_rem < 0.45 else 1.0
                frame = render_annotations(snap, sw, sh, alpha_scale=alpha_scale)
                layered_window.present(hwnd, frame, 0, 0)
                had_visible = True
                time.sleep(0.05 if min_rem < 0.5 else 0.12)
        finally:
            try:
                u32.DestroyWindow(hwnd)
            except Exception:
                pass
            self._hwnd = 0


ANNOTATOR = ScreenAnnotator()
