"""Click-through expanding cyan ripple overlay showing where Jarvis acts (Skydive-style)."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from functools import lru_cache

from PIL import Image, ImageDraw

import layered_window

_RING_SIZE = 64
_DURATION = 0.42
_RING_STEPS = 12
_CLICK_QUEUE: queue.SimpleQueue = queue.SimpleQueue()
_ENABLED = True


def set_enabled(enabled: bool) -> None:
    global _ENABLED
    _ENABLED = bool(enabled)


def queue_click_ring(cx: int, cy: int, color: str = "#38bdf8") -> None:
    """Thread-safe: queue a brief click-through ring flash at physical screen (cx, cy)."""
    if not _ENABLED:
        return
    try:
        _CLICK_QUEUE.put((int(cx), int(cy), str(color or "#38bdf8"), time.monotonic()))
    except Exception:
        pass


def drain_click_rings() -> list[tuple[int, int, str, float]]:
    out: list[tuple[int, int, str, float]] = []
    while True:
        try:
            out.append(_CLICK_QUEUE.get_nowait())
        except queue.Empty:
            break
    return out


@lru_cache(maxsize=64)
def _render_ring_frame(step_q: int, color_hex: str) -> Image.Image:
    u = max(0.0, min(1.0, step_q / float(_RING_STEPS)))
    ease = 1.0 - (1.0 - u) ** 3
    alpha = round((1.0 - u) ** 1.35 * 225)
    s = 2
    sz = _RING_SIZE * s
    img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    if alpha <= 2:
        return img.resize((_RING_SIZE, _RING_SIZE), Image.Resampling.LANCZOS)
    hx = color_hex.lstrip("#")
    rgb = tuple(int(hx[i:i+2], 16) for i in (0, 2, 4)) if len(hx) == 6 else (56, 189, 248)
    d = ImageDraw.Draw(img)
    cx = cy = sz // 2
    r_outer = (9.0 + 18.0 * ease) * s
    d.ellipse(
        (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer),
        outline=(*rgb, alpha),
        width=max(2, round((3.2 - 1.4 * ease) * s)),
    )
    dot_a = round(max(0.0, 1.0 - u * 1.9) * 210)
    if dot_a > 4:
        r_dot = 3.2 * s
        d.ellipse((cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot), fill=(*rgb, dot_a))
    return img.resize((_RING_SIZE, _RING_SIZE), Image.Resampling.LANCZOS)


class ActionRingOverlay:
    """Single reusable click-through layered window driven on the Tk main thread."""

    def __init__(self, parent: tk.Misc) -> None:
        self.parent = parent
        self._win: tk.Toplevel | None = None
        self._hwnd = 0
        self._active: tuple[int, int, str, float] | None = None
        self._blank = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        self._last_step = -1

    def _ensure_window(self) -> bool:
        if self._win is not None and layered_window.is_valid(self._hwnd):
            return True
        try:
            win = self._win = tk.Toplevel(self.parent)
            win.title("JarvisActionRing")
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.geometry(f"{_RING_SIZE}x{_RING_SIZE}+0+0")
            self._hwnd = layered_window.enable(win, click_through=True, show_in_taskbar=False)
            return bool(self._hwnd)
        except Exception:
            return False

    def is_animating(self) -> bool:
        return self._active is not None

    def tick(self, now: float | None = None) -> None:
        t_now = time.monotonic() if now is None else now
        events = drain_click_rings()
        if events:
            # Always display the newest click immediately.
            self._active = events[-1]
            self._last_step = -1
        if self._active is None:
            return
        cx, cy, color, t0 = self._active
        elapsed = t_now - t0
        if not self._ensure_window():
            self._active = None
            return
        if elapsed >= _DURATION:
            try:
                layered_window.present(self._hwnd, self._blank, cx, cy)
            except Exception:
                pass
            self._active = None
            self._last_step = -1
            return
        step_q = max(0, min(_RING_STEPS, round((elapsed / _DURATION) * _RING_STEPS)))
        if step_q == self._last_step:
            return
        self._last_step = step_q
        frame = _render_ring_frame(step_q, color)
        try:
            layered_window.present(self._hwnd, frame, cx - _RING_SIZE // 2, cy - _RING_SIZE // 2)
        except Exception:
            self._active = None

    def destroy(self) -> None:
        self._active = None
        win = self._win
        self._win = None
        self._hwnd = 0
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
