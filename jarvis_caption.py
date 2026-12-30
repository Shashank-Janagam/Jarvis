"""Pick a stable, monitor-aware position for a single Jarvis reply."""
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
import time
import threading

import numpy as np
from PIL import Image, ImageGrab


class _GuiInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD)] + [
        (name, wt.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("rect", wt.RECT)]


class _MonitorInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("screen", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


_user = ct.WinDLL("user32", use_last_error=True)
_user.GetForegroundWindow.restype = wt.HWND
_user.MonitorFromPoint.argtypes = (wt.POINT, wt.DWORD)
_user.MonitorFromPoint.restype = wt.HANDLE
_user.GetMonitorInfoW.argtypes = (wt.HANDLE, ct.POINTER(_MonitorInfo))
_user.ClientToScreen.argtypes = (wt.HWND, ct.POINTER(wt.POINT))
_user.GetWindowRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))


def action_point(result):
    """Only use reported desktop pixels, never normalized or browser coordinates."""
    if not isinstance(result, dict):
        return None
    pt = result.get("clicked_px") or (result.get("xy") if result.get("clicked") else None)
    if isinstance(pt, (tuple, list)) and len(pt) == 2 and all(isinstance(n, int) for n in pt):
        return (time.monotonic(), _user.GetForegroundWindow(), tuple(pt))
    return None


def _attention(recent, pointer):
    hwnd = _user.GetForegroundWindow()
    if recent and recent[1] == hwnd and time.monotonic() - recent[0] < 4:
        return recent[2]
    info = _GuiInfo(ct.sizeof(_GuiInfo))
    if _user.GetGUIThreadInfo(0, ct.byref(info)) and info.caret:
        pos = wt.POINT(info.rect.left, info.rect.bottom)
        if _user.ClientToScreen(info.caret, ct.byref(pos)):
            return (pos.x, pos.y)
    # A pointer parked on another window is a weak cue for keyboard users.
    rect = wt.RECT()
    if hwnd and _user.GetWindowRect(hwnd, ct.byref(rect)):
        x, y = pointer
        if not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
            return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
    return pointer


def capture(recent, screen):
    x, y = screen[0] // 2, screen[1] // 2
    point = wt.POINT(x, y)
    _user.GetCursorPos(ct.byref(point))
    x, y = _attention(recent, (point.x, point.y))
    monitor = _user.MonitorFromPoint(wt.POINT(x, y), 2)
    info = _MonitorInfo(ct.sizeof(_MonitorInfo))
    if monitor and _user.GetMonitorInfoW(monitor, ct.byref(info)):
        r = info.work
        return Anchor(x, y, (r.left, r.top, r.right, r.bottom))
    return Anchor(x, y, (0, 0, *screen))


def _overlap(a, b):
    return (max(0, min(a[2], b[2]) - max(a[0], b[0]))
            * max(0, min(a[3], b[3]) - max(a[1], b[1])))


@dataclass(frozen=True)
class Anchor:
    x: int
    y: int
    work: tuple

    @property
    def width(self):
        return min(1035, self.work[2] - self.work[0] - 16)

    @property
    def lines(self):
        # Leave room for the input area and the Jarvis controls on small screens.
        return max(1, min(5, (self.work[3] - self.work[1] - 300) // 120))

    def position(self, w, h, logo, slide=0):
        """Choose the side using reserved space so streaming words don't flip sides."""
        l, t, r, b = self.work
        l, t, r, b = l + 8, t + 8, r - 8, b - 8
        x, y = self.x, self.y
        width = max(w, self.width)
        height = max(h, min(58 * self.lines + 52, b - t))
        # Keep the line origin still as a streamed sentence grows.
        left = min(max(l, x - width // 3), r - width)
        gap = 38
        choices = [(left, y + gap, "below"), (left, y - gap - height, "above"),
                   (x - gap - width, y - height + 60, "left"),
                   (x + gap, y - height + 60, "right")]
        if y > (t + b) // 2:
            choices[0], choices[1] = choices[1], choices[0]
        target = (x - gap, y - gap, x + gap, y + gap)

        def score(choice):
            a, c, _ = choice
            rect = (a, c, a + width, c + height)
            outside = width * height - _overlap(rect, (l, t, r, b))
            return outside + _overlap(rect, logo) * 3 + _overlap(rect, target) * 20

        a, c, side = min(choices, key=score)
        if side == "left":
            a += width - w
        if side != "below":
            c += height - h
        if side in ("below", "above"):
            a = x - min(width // 3, 200)
        a = max(l, min(r - w, a))
        c = max(t, min(b - h, c + slide))

        def obstruction(pos):
            px, py = pos
            rect = (px, py, px + w, py + h)
            return _overlap(rect, target) * 20 + _overlap(rect, logo)

        if not obstruction((a, c)):
            return a, c
        # On small displays try the actual card size and a narrower gap.
        options = [(a, c)]
        for pad in (gap, 14):
            for px, py in ((a, y + pad), (a, y - h - pad), (x - w - pad, c),
                           (x + pad, c), (a, logo[3] + 6), (a, logo[1] - h - 6),
                           (logo[0] - w, c), (logo[2], c)):
                if l <= px <= r - w and t <= py <= b - h:
                    options.append((px, py))
        return min(options, key=obstruction)


class PlainSpace:
    """A summed-area table of visible detail. Discard the pixels after sampling."""
    def __init__(self, image):
        self.width, self.height = image.size
        # Average small patches first. This preserves fine lettering and discounts noise.
        size = (max(1, self.width // 4), max(1, self.height // 4))
        rgb = np.asarray(image.resize(size, Image.Resampling.BOX), dtype=np.int16)
        edges = np.zeros(rgb.shape[:2], dtype=np.int32)
        for axis in (0, 1):
            contrast = np.abs(np.diff(rgb, axis=axis)).max(axis=2)
            region = edges[1:, :] if axis == 0 else edges[:, 1:]
            region += (contrast >= 5).astype(np.int32) + (contrast >= 18)
        self.table = np.pad(edges.cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def choose(self, anchor, size, logo, previous=None):
        """Prefer clear space, then proximity. Never trade away target clearance."""
        l, t, r, b = anchor.work
        target = (anchor.x - 38, anchor.y - 38, anchor.x + 38, anchor.y + 38)
        # Keep the current size when possible. Try a smaller copy in a tight gap.
        best = None
        for scale in (1.0, .8):
            w, h = (round(n * scale) for n in size)
            initial = anchor.position(w, h, logo)
            limit_x, limit_y = r - w - 8, b - h - 8
            if limit_x < l+8 or limit_y < t+8:
                continue
            # Include the original position and edges even when off the regular grid.
            def samples(lo, hi, start, axis):
                values = [start, hi]
                if previous:
                    values.append(min(hi, max(lo, previous[axis])))
                return np.unique(np.r_[lo:hi:12, values])

            xs = samples(l+8, limit_x, initial[0], 0)[None, :]
            ys = samples(t+8, limit_y, initial[1], 1)[:, None]
            def clear(rect):
                x0, y0, x1, y1 = rect
                return (xs+w <= x0) | (ys+h <= y0) | (xs >= x1) | (ys >= y1)

            valid = clear(logo) & clear(target)
            if not valid.any():
                continue

            rows, cols = self.table.shape
            x0 = (xs-l) * (cols-1) // self.width
            y0 = (ys-t) * (rows-1) // self.height
            x1 = (xs+w-l) * (cols-1) // self.width
            y1 = (ys+h-t) * (rows-1) // self.height
            table = self.table
            detail = table[y1, x1] - table[y0, x1] - table[y1, x0] + table[y0, x0]
            # Even a single small button should lose to a completely empty margin.
            # Compare the amount of content hidden, not just the density.
            cost = detail * 16.0 / (size[0] * size[1]) + (detail > 0) * .015
            ref = previous or initial
            distance = abs(xs-ref[0]) / self.width + abs(ys-ref[1]) / self.height
            cost += .004 * distance + (.009 if scale < 1 else 0)
            cost[~valid] = np.inf
            i, j = np.unravel_index(cost.argmin(), cost.shape)
            if best is None or cost[i, j] < best[0]:
                best = cost[i, j], (int(xs[0,j]), int(ys[i,0]), w, h)
            if detail[i, j] == 0:
                break
        return best[1] if best else (*anchor.position(*size, logo), *size)


class ReplyLayout:
    """One asynchronous local sample per reply, independent of the video stream."""
    def __init__(self, anchor):
        self.anchor = anchor
        self.space = None
        self.ready = False
        self.deadline = time.monotonic() + .18
        self.last = self.key = None
        self._locked_pos = None
        self._locked_scale = 1.0
        self._locked_space = None
        threading.Thread(target=self._read, daemon=True, name="Caption placement").start()

    def _read(self):
        try:
            with ImageGrab.grab(bbox=self.anchor.work, all_screens=True,
                                include_layered_windows=False) as image:
                space = PlainSpace(image)
                # If the fallback is already visible, keep it still for this turn.
                if self.last is None:
                    self.space = space
        except Exception:
            # Capture may be unavailable on a locked desktop or during a display change.
            pass
        finally:
            self.ready = True

    def place(self, size, logo, reserved_size=None):
        l, t, r, b = self.anchor.work
        if self.space is None:
            if reserved_size is None:
                key = (size, logo, None)
                if key != self.key:
                    self.last = (*self.anchor.position(*size, logo), *size)
                    self.key = key
                return self.last
            if self._locked_pos is None:
                fit = (max(size[0], reserved_size[0]), max(size[1], reserved_size[1]))
                self._locked_pos = self.anchor.position(*fit, logo)
                self._locked_scale = 1.0
            x = max(l + 8, min(max(l + 8, r - 8 - size[0]), self._locked_pos[0]))
            y = max(t + 8, min(max(t + 8, b - 8 - size[1]), self._locked_pos[1]))
            self.last = (x, y, size[0], size[1])
            self.key = (size, self._locked_pos, None)
            return self.last

        if self._locked_space is not self.space or self._locked_pos is None:
            fit = (max(size[0], reserved_size[0]), max(size[1], reserved_size[1])) if reserved_size else size
            rx, ry, rw, _ = self.space.choose(self.anchor, fit, logo, self.last)
            self._locked_pos = (rx, ry)
            self._locked_scale = min(1.0, rw / max(1, fit[0]))
            self._locked_space = self.space

        sw = max(1, round(size[0] * self._locked_scale))
        sh = max(1, round(size[1] * self._locked_scale))
        x = max(l + 8, min(max(l + 8, r - 8 - sw), self._locked_pos[0]))
        y = max(t + 8, min(max(t + 8, b - 8 - sh), self._locked_pos[1]))
        self.last = (x, y, sw, sh)
        self.key = (size, self._locked_pos, self._locked_scale)
        return self.last
