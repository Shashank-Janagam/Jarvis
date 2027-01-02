"""Show file matches as independent, clickable Jarvis captions."""
from __future__ import annotations

import ctypes
import os
import pathlib
import time
import tkinter as tk
from concurrent.futures import Future, ThreadPoolExecutor
from functools import lru_cache
from tkinter.font import Font
from typing import Callable

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import jarvis_caption
import jarvis_file_index
import layered_window
from overlay import CAPTION_MAX_W, _caption_card_bg, _gdi_caption_mask

_SS = 4
_MARGIN = 12
_DOT = 34
_GAP = 17
_ENTER_S = .28
_PREVIEW_S = .15
_preview_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="Jarvis thumbnail")


def _animations_enabled() -> bool:
    enabled = ctypes.c_int(1)
    # SPI_GETCLIENTAREAANIMATION follows Windows Accessibility > Animation effects.
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def _entry_delay(slot: int, count: int) -> float:
    # Keep the entire list under half a second, even on a tall display.
    return slot * min(.045, .19 / max(1, count - 1))


def _smoothstep(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def format_matches_text(matches: list[dict]) -> str:
    """Return matching file names, one per line."""
    names: list[str] = []
    for m in matches or []:
        name = str(m.get("name") or pathlib.Path(str(m.get("path") or "")).name).strip()
        if name:
            names.append(name)
    return "\n".join(names)


def _load_badge_font(pt_px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    windir = pathlib.Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for fname in ("segoeuib.ttf", "arialbd.ttf", "segoeui.ttf"):
        p = windir / fname
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), pt_px)
            except Exception:
                pass
    return ImageFont.load_default()


def _badge_kind(ext: str) -> str:
    e = (ext or "").lower()
    if e == ".pdf":
        return "pdf"
    if e in (".doc", ".docx", ".rtf", ".odt"):
        return "W"
    if e in (".ppt", ".pptx", ".odp"):
        return "P"
    if e in (".xls", ".xlsx", ".csv", ".ods"):
        return "X"
    if e in jarvis_file_index.IMAGE_EXTS:
        return "img"
    if e in (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv"):
        return "vid"
    return "doc"


def _thumbnail(raw_path: str, bounds: tuple[int, int]) -> Image.Image | None:
    """Decode the first frame of an allowed file, without changing the original."""
    try:
        path, _ = jarvis_file_index.INDEX.validate_path(raw_path)
        if path is None or path.suffix.lower() not in jarvis_file_index.IMAGE_EXTS:
            return None
        decoder = Image.open
        if path.suffix.lower() == ".heic":
            from pillow_heif import HeifImageFile
            decoder = HeifImageFile
        with decoder(path) as source:
            # Downsample before transposing so large camera photos stay inexpensive.
            rotated = source.getexif().get(274) in (5, 6, 7, 8)
            source.thumbnail(bounds[::-1] if rotated else bounds, Image.Resampling.LANCZOS)
            thumb = ImageOps.exif_transpose(source).convert("RGBA")
        w, h = thumb.size
        mask = Image.new("L", (w * _SS, h * _SS))
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, mask.width - 1, mask.height - 1), radius=min(mask.size) // 8, fill=255,
        )
        rounded = mask.resize(thumb.size, Image.Resampling.LANCZOS)
        thumb.putalpha(ImageChops.multiply(thumb.getchannel("A"), rounded))
        return thumb
    except (ImportError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def _pdf_ribbon(s: int) -> list[tuple[int, int]]:
    """Trace the three loops as cubic curves on a 100-unit grid."""
    x, y = 48, 37
    points = []
    for ax, ay, bx, by, cx, cy in (
        (40, 11, 57, 12, 51, 35),
        (47, 54, 31, 86, 22, 79),
        (13, 71, 60, 54, 76, 57),
        (92, 60, 72, 75, 48, 37),
    ):
        for i in range(25):
            t = i / 24
            u = 1 - t
            points.append((
                round((u**3*x + 3*u*u*t*ax + 3*u*t*t*bx + t**3*cx) * s / 100),
                round((u**3*y + 3*u*u*t*ay + 3*u*t*t*by + t**3*cy) * s / 100),
            ))
        x, y = cx, cy
    return points


@lru_cache(maxsize=16)
def _render_badge_pil(kind: str, size: int) -> Image.Image:
    """Draw full-color file icons locally, independent of installed file associations."""
    s = size * _SS
    img = Image.new("RGBA", (s, s))
    d = ImageDraw.Draw(img)
    office = {
        "W": ("#3899ef", "#2278db", "#1657b9", "#0b3987", "#1055bf"),
        "X": ("#35b783", "#209c68", "#177849", "#0d5032", "#107342"),
        "P": ("#ff9367", "#f76b42", "#df4925", "#af3016", "#c43d1e"),
    }
    if kind in office:
        light, upper, lower, dark, tile = office[kind]
        d.rounded_rectangle((.24*s, .05*s, s-1, .95*s), radius=.08*s, fill=light)
        d.rounded_rectangle((.24*s, .5*s, s-1, .95*s), radius=.08*s, fill=dark)
        d.rectangle((.24*s, .275*s, s-1, .5*s), fill=upper)
        d.rectangle((.24*s, .5*s, s-1, .725*s), fill=lower)
        d.rounded_rectangle((.24*s, .28*s, .56*s, .81*s), radius=.05*s, fill=dark)
        d.rounded_rectangle((0, .24*s, .53*s, .76*s), radius=.05*s, fill=tile)
        font = _load_badge_font(round(.39*s))
        d.text((.265*s, .49*s), kind, font=font, fill="white", anchor="mm")
    else:
        color = {"pdf": "#cc2b20", "img": "#168d9c", "vid": "#7955d8"}.get(kind, "#60748a")
        d.rounded_rectangle((1, 1, s-2, s-2), radius=.18*s, fill=color)
        sw = max(2, round(.05*s))
        if kind == "pdf":
            d.line(_pdf_ribbon(s), fill="white", width=sw, joint="curve")
        elif kind == "img":
            d.ellipse((.24*s, .23*s, .41*s, .4*s), fill="white")
            d.polygon([(.14*s, .75*s), (.38*s, .48*s), (.49*s, .6*s),
                       (.66*s, .36*s), (.87*s, .75*s)], fill="white")
        elif kind == "vid":
            d.polygon([(.36*s, .24*s), (.36*s, .76*s), (.76*s, .5*s)], fill="white")
        else:
            d.rounded_rectangle((.25*s, .16*s, .75*s, .84*s), radius=.05*s, fill="white")
            for y in (.36, .5, .64):
                d.line((.34*s, y*s, .66*s, y*s), fill=color, width=sw)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _fit_name(font: Font, name: str, width: int) -> str:
    """Keep both the start and the suffix visible when a name is too long."""
    if font.measure(name) <= width:
        return name

    def shortened(n: int) -> str:
        tail = (n + 1) // 2
        return name[:n - tail] + "…" + name[len(name) - tail:]

    lo, hi = 0, len(name)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if font.measure(shortened(mid)) <= width:
            lo = mid
        else:
            hi = mid
    return shortened(lo)


class FileMatchesPopup:
    """Transparent between cards, using the same rendering as spoken replies."""

    def __init__(self, parent: tk.Misc, on_open_file: Callable[[str], object] | None = None):
        self.parent = parent
        self._on_open_file = on_open_file
        self._win: tk.Toplevel | None = None
        self._hwnd = None
        self._matches: list[dict] = []
        self._rendered_names: list[str] = []
        self._masks: list[Image.Image] = []
        self._kinds: list[str] = []
        self._previews: dict[int, Image.Image | None] = {}
        self._pending_previews: dict[int, Future] = {}
        self._row_bounds: dict[int, tuple[int, int, int, int]] = {}
        self._selected_idx = self._hover_idx = -1
        self._first = 0
        self._wheel_delta = 0
        self._drag_origin = None
        self._contrast = None
        self._timer = None
        self._entered_at: float | None = None
        self._preview_fades: dict[int, float] = {}

    def is_open(self) -> bool:
        return self._win is not None and bool(self._win.winfo_exists())

    def _ensure_window(self) -> tk.Toplevel:
        if self.is_open():
            return self._win
        win = self._win = tk.Toplevel(self.parent)
        win.title("Jarvis")
        win.configure(cursor="hand2")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry("1x1+0+0")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Motion>", self._on_motion)
        win.bind("<Leave>", lambda _e: self._set_hover(-1))
        win.bind("<Button-1>", self._on_click)
        win.bind("<B1-Motion>", self._on_drag)
        win.bind("<Double-Button-1>", self._on_double_click)
        win.bind("<MouseWheel>", self._on_wheel)
        win.bind("<Escape>", lambda _e: self.close())
        win.bind("<Return>", lambda _e: self._open_selected())
        win.bind("<Up>", lambda _e: self._move_sel(-1))
        win.bind("<Down>", lambda _e: self._move_sel(1))
        self._hwnd = layered_window.enable(win, activatable=True)
        return win

    def show(self, query: str, matches: list[dict], *, total_matches: int | None = None,
             anchor_rect: tuple[int, int, int, int] | None = None) -> None:
        if not matches:
            self.close()
            return
        win = self._ensure_window()
        self._clear_previews()
        self._matches = [dict(m) for m in matches]
        self._selected_idx = self._hover_idx = -1
        self._first = self._wheel_delta = 0
        self._drag_origin = None
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        # Scale up to the standard caption font and width on high-DPI displays.
        self._font_px = min(37, max(22, round(win.winfo_fpixels("1i") * 23 / 96)))
        self._icon = round(self._font_px * 1.65)
        self._pad = round(self._font_px * .85)
        self._card_h = self._icon + round(self._font_px * 1.35)
        self._preview_size = (round(self._card_h * 1.2), round(self._card_h * .78))
        self._pitch = self._card_h + max(32, self._font_px)
        self._visible = min(len(matches), max(1, (sh - 100) // self._pitch))
        self._height = self._visible * self._pitch
        # Leave the usual caption text area available beside the file icon.
        self._width = min(CAPTION_MAX_W + self._icon + self._pad, sw - 32)
        self._max_card = self._width - _DOT - _GAP - 2 * _MARGIN
        self._padding = self._icon + 3 * self._pad
        font = Font(root=win, family="Segoe UI Semibold", size=-self._font_px)
        self._rendered_names = []
        self._masks = []
        self._kinds = []
        for idx, match in enumerate(self._matches):
            name = str(match.get("name") or pathlib.Path(str(match.get("path") or "")).name).strip()
            self._kinds.append(_badge_kind(str(match.get("ext") or pathlib.Path(name).suffix)))
            max_text = self._max_card - self._row_padding(idx)
            label = _fit_name(font, name, max_text - 12)
            # Measure with extra room so GDI never wraps a filename at a space.
            mask = _gdi_caption_mask(label, height_px=self._font_px, max_width=max_text * 2)
            if mask.width > max_text:
                label = _fit_name(font, name, int(font.measure(label) * max_text / mask.width) - 12)
                mask = _gdi_caption_mask(label, height_px=self._font_px, max_width=max_text * 2)
            self._rendered_names.append(label)
            self._masks.append(mask)
        widest = max(self._card_width(i) for i in range(len(self._matches)))
        self._width = widest + 2 * _MARGIN + _DOT + _GAP
        self._max_card = widest
        self._left = (sw - self._width) // 2
        self._top = (sh - self._height) // 2
        if anchor_rect:
            ax, ay, aw, ah = anchor_rect
            if ax + aw + self._width + 16 <= sw:
                self._left = ax + aw + 8
            elif ax >= self._width + 16:
                self._left = ax - self._width - 8
            else:
                ay = ay + ah if ay < sh // 2 else ay - self._height
            self._top = max(8, min(ay, sh - self._height - 72))
        win.geometry(f"{self._width}x{self._height}+{self._left}+{self._top}")
        win.lift()
        win.update_idletasks()
        self._contrast = jarvis_caption.CardContrast(self._sample_boxes(), edges_only=self._contrast is not None)
        if self._timer is not None:
            win.after_cancel(self._timer)
        self._animate = _animations_enabled()
        self._entered_at = time.monotonic() if self._animate else None
        self._redraw_rows()
        self._timer = win.after(12 if self._animate else 50, self._refresh)

    def _row_padding(self, idx: int) -> int:
        if self._kinds[idx] == "img":
            return self._preview_size[0] + 2 * self._pad
        return self._padding

    def _card_width(self, idx: int) -> int:
        return min(self._max_card, max(14 * self._font_px, self._masks[idx].width + self._row_padding(idx)))

    def _sample_boxes(self):
        """Screen coordinates including the clear strip above and below each file."""
        boxes = []
        for slot in range(self._visible):
            width = self._card_width(self._first + slot)
            x = self._left + _MARGIN + (self._max_card - width) // 2
            y = self._top + slot * self._pitch
            boxes.append((x, y, x + width, y + self._pitch))
        return tuple(boxes)

    def _clear_previews(self):
        for future in self._pending_previews.values():
            future.cancel()
        self._pending_previews.clear()
        self._previews.clear()
        self._preview_fades.clear()

    def _refresh(self):
        now = time.monotonic()
        changed = self._contrast.refresh(self._sample_boxes())
        for idx, future in list(self._pending_previews.items()):
            if future.done():
                del self._pending_previews[idx]
                # A failed codec must never stop the UI refresh loop.
                self._previews[idx] = None if future.exception() else future.result()
                if idx in self._row_bounds and self._previews[idx] is not None:
                    changed = True
                    if self._animate:
                        self._preview_fades[idx] = now
        if changed or self._entered_at is not None or self._preview_fades:
            self._redraw_rows()
        delay = 50 if self._pending_previews else 100
        if self._entered_at is not None or self._preview_fades:
            delay = max(1, 16 - round((time.monotonic() - now) * 1000))
        self._timer = self._win.after(delay, self._refresh)

    def _render_frame(self, now: float | None = None) -> Image.Image:
        now = time.monotonic() if now is None else now
        frame = Image.new("RGBA", (self._width, self._height))
        self._row_bounds.clear()
        self._close_center = None
        for slot in range(self._visible):
            opacity, rise = 1.0, 0
            if self._entered_at is not None:
                progress = (now - self._entered_at - _entry_delay(slot, self._visible)) / _ENTER_S
                opacity = _smoothstep(progress)
                if opacity < 1 / 255:
                    continue
                rise = round(min(14, self._font_px * .4) * (1 - min(progress, 1)) ** 3)
            dark = self._contrast.dark[slot]
            ink = jarvis_caption.LIGHT_INK if dark else "#0a0a0b"
            idx = self._first + slot
            mask = self._masks[idx]
            w = self._card_width(idx)
            h = self._card_h
            # Keep a clear, fully transparent strip between the shadows of adjacent files.
            x = _MARGIN + (self._max_card - w) // 2
            y = slot * self._pitch + (self._pitch - h) // 2 + rise
            self._row_bounds[idx] = (x, y, x + w, y + h)
            color = jarvis_caption.DARK_CARD if dark else "#ffffff"
            if idx == self._selected_idx:
                color = "#253b60" if dark else "#dceaff"
            elif idx == self._hover_idx:
                color = "#252730" if dark else "#f1f4f9"
            dot, gap = (_DOT, _GAP) if slot == 0 else (0, 0)
            card = _caption_card_bg(w, h, margin=_MARGIN, dot=dot, gap=gap, color=color).copy()
            kind = self._kinds[idx]
            icon = self._previews.get(idx) or _render_badge_pil(kind, self._icon)
            tx = _MARGIN + self._row_padding(idx) - self._pad
            if idx in self._preview_fades:
                blend = _smoothstep((now - self._preview_fades[idx]) / _PREVIEW_S)
                tile = Image.new("RGBA", self._preview_size, color)
                previous = tile.copy()
                badge = _render_badge_pil(kind, self._icon)
                previous.alpha_composite(badge, ((tile.width - badge.width) // 2, (tile.height - badge.height) // 2))
                tile.alpha_composite(icon, ((tile.width - icon.width) // 2, (tile.height - icon.height) // 2))
                icon = Image.blend(previous, tile, blend)
            card.alpha_composite(icon, ((_MARGIN + tx - icon.width) // 2, _MARGIN + (h - icon.height) // 2))
            ty = _MARGIN + (h - mask.height) // 2
            card.paste(ink, (tx, ty), mask)
            if dot:
                # The caption's detached dot doubles as a dismiss button.
                cx = _MARGIN + w + gap + dot // 2
                cy = _MARGIN + h - min(61, (h + dot) // 2) + dot // 2
                self._close_center = x + cx - _MARGIN, y + cy - _MARGIN
                draw = ImageDraw.Draw(card)
                for slope in (-1, 1):
                    draw.line((cx - 5, cy - 5 * slope, cx + 5, cy + 5 * slope), fill=ink, width=2)
            if opacity < 1:
                card.putalpha(card.getchannel("A").point(lambda a: round(a * opacity)))
            frame.paste(card, (x - _MARGIN, y - _MARGIN))
        return frame

    def _redraw_rows(self) -> None:
        if self._hwnd:
            for idx in range(self._first, self._first + self._visible):
                if self._kinds[idx] == "img" and idx not in self._previews and idx not in self._pending_previews:
                    path = str(self._matches[idx].get("path") or "")
                    self._pending_previews[idx] = _preview_workers.submit(_thumbnail, path, self._preview_size)
            now = time.monotonic()
            if self._entered_at is not None and now - self._entered_at >= _ENTER_S + _entry_delay(self._visible - 1, self._visible):
                self._entered_at = None
            self._preview_fades = {i: t for i, t in self._preview_fades.items() if now - t < _PREVIEW_S}
            layered_window.present(self._hwnd, self._render_frame(now), self._left, self._top)

    def _row_at(self, x: int, y: int) -> int | None:
        for idx, (left, top, right, bottom) in self._row_bounds.items():
            if left <= x < right and top <= y < bottom:
                return idx
        return None

    def _set_hover(self, idx: int) -> None:
        if self._hover_idx != idx:
            self._hover_idx = idx
            self._redraw_rows()

    def _on_motion(self, event) -> None:
        idx = self._row_at(event.x, event.y)
        self._set_hover(-1 if idx is None else idx)

    def _on_click(self, event) -> None:
        self._drag_origin = None
        if self._close_center is None:
            return
        cx, cy = self._close_center
        if (event.x - cx)**2 + (event.y - cy)**2 <= (_DOT // 2)**2:
            self.close()
            return
        idx = self._row_at(event.x, event.y)
        if idx is not None:
            self._win.focus_set()
            self._drag_origin = event.x_root - self._left, event.y_root - self._top
            self._selected_idx = idx
            self._redraw_rows()

    def _on_drag(self, event) -> None:
        if self._drag_origin is not None:
            dx, dy = self._drag_origin
            self._left, self._top = event.x_root - dx, event.y_root - dy
            self._win.geometry(f"+{self._left}+{self._top}")

    def _on_double_click(self, event) -> None:
        idx = self._row_at(event.x, event.y)
        if idx is not None:
            self._selected_idx = idx
            self._open_selected()

    def _on_wheel(self, event) -> None:
        self._wheel_delta += event.delta
        steps = int(self._wheel_delta / 120)
        self._wheel_delta -= steps * 120
        first = min(len(self._matches) - self._visible, max(0, self._first - steps))
        if first != self._first:
            self._entered_at = None
            self._first = first
            self._hover_idx = -1
            if not first <= self._selected_idx < first + self._visible:
                self._selected_idx = -1
            self._redraw_rows()

    def _move_sel(self, step: int) -> None:
        if not self._matches:
            return
        self._entered_at = None
        idx = self._first if self._selected_idx < 0 else self._selected_idx + step
        self._selected_idx = max(0, min(len(self._matches) - 1, idx))
        self._first = min(self._selected_idx, max(self._first, self._selected_idx - self._visible + 1))
        self._hover_idx = -1
        self._redraw_rows()

    def _open_selected(self) -> None:
        if 0 <= self._selected_idx < len(self._matches) and self._on_open_file:
            path = str(self._matches[self._selected_idx].get("path") or "")
            if path:
                result = self._on_open_file(path)
                if isinstance(result, dict) and result.get("ok"):
                    self.close()

    def close(self) -> None:
        win = self._win
        if self._timer is not None and win is not None:
            win.after_cancel(self._timer)
        self._timer = self._contrast = None
        self._entered_at = None
        self._clear_previews()
        self._win = self._hwnd = None
        self._row_bounds.clear()
        self._masks.clear()
        self._matches.clear()
        self._rendered_names.clear()
        if win is not None and win.winfo_exists():
            win.destroy()
