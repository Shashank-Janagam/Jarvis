"""Modern rounded dark-glass layered popup context menu & quick-view dialogs for Jarvis."""
from __future__ import annotations

import os
import tkinter as tk
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import jarvis_theme as theme
import layered_window

_SCALE = 2  # Supersampling factor for crisp anti-aliased edges (fast even at high DPI).
_RADIUS = 18
_SHADOW_PAD = 16
_MENU_W = 336
_HEADER_H = 56
_ROW_H = 48
_SEP_H = 14
_PAD_Y = 12


def _detect_ui_scale(parent: tk.Misc | None = None) -> float:
    """Compute physical-pixel UI scale for crisp readability on 125%/150%/175%/200% HiDPI displays."""
    scale = 1.5
    try:
        import ctypes
        u32 = ctypes.windll.user32
        dpi = 0
        if parent is not None and hasattr(u32, "GetDpiForWindow"):
            try:
                dpi = int(u32.GetDpiForWindow(parent.winfo_id()) or 0)
            except Exception:
                dpi = 0
        if dpi <= 0 and hasattr(u32, "GetDpiForSystem"):
            dpi = int(u32.GetDpiForSystem() or 0)
        if dpi >= 96:
            scale = dpi / 96.0
        elif parent is not None:
            scale = float(parent.winfo_fpixels("1i")) / 96.0
    except Exception:
        scale = 1.5
    scale = max(1.25, min(2.25, scale))
    if parent is not None:
        try:
            sw = int(parent.winfo_screenwidth())
            sh = int(parent.winfo_screenheight())
            scale = min(scale, max(1.0, sw / 540.0), max(1.0, sh / 780.0))
        except Exception:
            pass
    return scale

_STATE_COLORS = {
    "Listening": "#4ade80",
    "Watching": "#38bdf8",
    "Working": "#facc15",
    "Speaking": "#818cf8",
    "Replying": "#818cf8",
    "Stopping": "#fb7185",
    "": "#94a3b8",
}


def _menu_font(px_size: int, bold: bool = False):
    candidates = ("segoeuib.ttf", "seguisb.ttf") if bold else ("seguisb.ttf", "segoeui.ttf")
    wdir = os.environ.get("WINDIR", r"C:\Windows")
    for name in candidates:
        p = os.path.join(wdir, "Fonts", name)
        if os.path.isfile(p):
            return ImageFont.truetype(p, px_size)
    return ImageFont.load_default()


def _draw_icon(draw: ImageDraw.ImageDraw, kind: str, cx: int, cy: int, color, s: int) -> None:
    """Crisp geometric vector icons drawn at 3x scale."""
    w = max(2, round(1.6 * s))
    if kind == "settings":
        r = 5 * s
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=w)
        r2 = 2 * s
        draw.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), outline=color, width=w)
    elif kind == "clipboard":
        draw.rounded_rectangle((cx - 5*s, cy - 5*s, cx + 5*s, cy + 6*s), 2*s, outline=color, width=w)
        draw.rounded_rectangle((cx - 3*s, cy - 7*s, cx + 3*s, cy - 4*s), s, fill=color)
    elif kind == "camera":
        draw.rounded_rectangle((cx - 6.5*s, cy - 3.5*s, cx + 6.5*s, cy + 5.5*s), 2*s, outline=color, width=w)
        draw.line((cx - 2.8*s, cy - 3.5*s, cx - 1.5*s, cy - 6*s, cx + 1.5*s, cy - 6*s, cx + 2.8*s, cy - 3.5*s), fill=color, width=w)
        r = 2.4 * s
        draw.ellipse((cx - r, cy + 1*s - r, cx + r, cy + 1*s + r), outline=color, width=w)
    elif kind == "bell":
        draw.arc((cx - 5*s, cy - 6*s, cx + 5*s, cy + 4*s), 180, 360, fill=color, width=w)
        draw.line((cx - 5*s, cy - 1*s, cx - 6*s, cy + 4*s, cx + 6*s, cy + 4*s, cx + 5*s, cy - 1*s), fill=color, width=w)
        draw.ellipse((cx - 1.5*s, cy + 4.5*s, cx + 1.5*s, cy + 7.5*s), fill=color)
    elif kind == "clock":
        r = 5.5 * s
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=w)
        draw.line((cx, cy - 3.2*s, cx, cy, cx + 2.6*s, cy + 1.5*s), fill=color, width=w)
    elif kind == "stop":
        r = 4.2 * s
        draw.rounded_rectangle((cx - r, cy - r, cx + r, cy + r), 1.5*s, fill=color)
    elif kind == "info":
        r = 5.5 * s
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=w)
        draw.line((cx, cy - 0.5*s, cx, cy + 3.2*s), fill=color, width=w)
        draw.ellipse((cx - s, cy - 3.5*s, cx + s, cy - 1.5*s), fill=color)
    elif kind == "key":
        r = 3.2 * s
        draw.ellipse((cx - 5.5*s, cy - r, cx - 5.5*s + 2*r, cy + r), outline=color, width=w)
        draw.line((cx + 0.5*s, cy, cx + 6*s, cy), fill=color, width=w)
        draw.line((cx + 4*s, cy, cx + 4*s, cy + 2.8*s), fill=color, width=w)
    elif kind == "quit":
        draw.arc((cx - 5*s, cy - 4*s, cx + 5*s, cy + 6*s), -55, 235, fill=color, width=w)
        draw.line((cx, cy - 6.5*s, cx, cy), fill=color, width=w)
    elif kind == "keyboard":
        draw.rounded_rectangle((cx - 7*s, cy - 4.2*s, cx + 7*s, cy + 4.8*s), 2*s, outline=color, width=w)
        for kx in (-4, -1.5, 1, 3.5):
            draw.ellipse((cx + kx*s - 0.8*s, cy - 1.8*s, cx + kx*s + 0.8*s, cy - 0.2*s), fill=color)
        draw.line((cx - 3.5*s, cy + 2*s, cx + 3.5*s, cy + 2*s), fill=color, width=max(1, round(1.3 * s)))


def _compute_layout(items: list[dict], ui_scale: float = 1.0) -> tuple[int, int, list[tuple[int, int, dict]]]:
    k = max(1.0, float(ui_scale or 1.0))
    pad = round(_SHADOW_PAD * k)
    header_h = round(_HEADER_H * k)
    row_h = round(_ROW_H * k)
    sep_h = round(_SEP_H * k)
    pad_y = round(_PAD_Y * k)
    menu_w = round(_MENU_W * k)
    y = pad + header_h + round(6 * k)
    rows: list[tuple[int, int, dict]] = []
    for it in items:
        if it.get("separator"):
            rows.append((y, y + sep_h, it))
            y += sep_h
        else:
            rows.append((y, y + row_h, it))
            y += row_h
    total_w = menu_w + pad * 2
    total_h = y + pad_y + pad
    return total_w, total_h, rows


def render_context_menu(
    items: list[dict],
    hover_idx: int = -1,
    status_text: str = "Idle",
    badge_text: str = "",
    ui_scale: float = 1.0,
) -> Image.Image:
    """Render a sleek rounded pure-black context menu RGBA image scaled for display DPI."""
    k = max(1.0, float(ui_scale or 1.0))
    s = _SCALE
    ks = k * s
    w, h, rows = _compute_layout(items, ui_scale=k)
    pad = round(_SHADOW_PAD * k)
    header_h = round(_HEADER_H * k)
    radius = round(_RADIUS * k)
    canvas = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    px1, py1 = pad * s, pad * s
    px2, py2 = (w - pad) * s - 1, (h - pad) * s - 1

    shadow = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        (px1, py1 + round(4 * ks), px2, py2 + round(6 * ks)),
        radius * s,
        fill=(0, 0, 0, 180),
    )
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(radius=7.0 * ks)))

    body = ImageDraw.Draw(canvas)
    body.rounded_rectangle(
        (px1, py1, px2, py2),
        radius * s,
        fill=(0, 0, 0, 252),
        outline=(255, 255, 255, 48),
        width=max(2, round(1.2 * ks)),
    )

    # Header strip with status dot
    hx_pad = round((_SHADOW_PAD + 18) * ks)
    hy_mid = round((pad + header_h // 2 + round(2 * k)) * s)
    dot_hex = _STATE_COLORS.get(status_text, "#94a3b8")
    dot_rgb = tuple(int(dot_hex[i:i+2], 16) for i in (1, 3, 5))
    dr = round(5.0 * ks)
    body.ellipse((hx_pad, hy_mid - dr, hx_pad + 2 * dr, hy_mid + dr), fill=(*dot_rgb, 255))
    f_head = _menu_font(round(15 * ks), bold=True)
    f_sub = _menu_font(round(13 * ks), bold=False)
    body.text((hx_pad + round(18 * ks), hy_mid), "Jarvis-Beta", font=f_head, fill=(252, 252, 254, 255), anchor="lm")
    right_lbl = badge_text or status_text or "Idle"
    body.text((px2 - round(18 * ks), hy_mid), right_lbl, font=f_sub, fill=(182, 182, 188, 240), anchor="rm")
    div_y = (pad + header_h + round(1 * k)) * s
    body.line((px1 + round(14 * ks), div_y, px2 - round(14 * ks), div_y), fill=(255, 255, 255, 30), width=max(1, round(ks)))

    f_item = _menu_font(round(16 * ks), bold=False)
    f_badge = _menu_font(round(13 * ks), bold=True)
    for idx, (y0, y1, it) in enumerate(rows):
        if it.get("separator"):
            sy = ((y0 + y1) // 2) * s
            body.line((px1 + round(16 * ks), sy, px2 - round(16 * ks), sy), fill=(255, 255, 255, 30), width=max(1, round(ks)))
            continue
        hovered = idx == hover_idx
        danger = bool(it.get("danger"))
        if hovered:
            fill_col = (96, 20, 24, 248) if danger else (30, 30, 34, 255)
            rim_col = (255, 110, 110, 95) if danger else (255, 255, 255, 58)
            body.rounded_rectangle(
                (px1 + round(8 * ks), (y0 + round(2 * k)) * s, px2 - round(8 * ks), (y1 - round(2 * k)) * s),
                round(10 * ks),
                fill=fill_col,
                outline=rim_col,
                width=max(1, round(0.9 * ks)),
            )
        fg = (255, 152, 148, 255) if (danger and hovered) else ((255, 128, 122, 248) if danger else (248, 248, 250, 255))
        ic_fg = fg if danger else ((255, 255, 255, 255) if hovered else (210, 210, 216, 248))
        cy = ((y0 + y1) // 2) * s
        _draw_icon(body, str(it.get("icon") or ""), round((_SHADOW_PAD + 28) * ks), cy, ic_fg, max(1, round(1.25 * ks)))
        body.text((round((_SHADOW_PAD + 50) * ks), cy), str(it.get("label") or ""), font=f_item, fill=fg, anchor="lm")
        rbadge = str(it.get("badge") or "")
        if rbadge:
            body.text((px2 - round(18 * ks), cy), rbadge, font=f_badge, fill=(240, 240, 245, 248), anchor="rm")

    return canvas.convert("RGBa").resize((w, h), Image.Resampling.LANCZOS).convert("RGBA")


class FloatingContextMenu:
    """Interactive borderless rounded context menu rendered via layered_window."""

    def __init__(self, parent: tk.Misc) -> None:
        self.parent = parent
        self._win: tk.Toplevel | None = None
        self._hwnd = 0
        self._items: list[dict] = []
        self._rows: list[tuple[int, int, dict]] = []
        self._hover = -1
        self._left = 0
        self._top = 0
        self._w = 0
        self._h = 0
        self._status = "Idle"
        self._badge = ""
        self._ui_scale = 1.5

    def is_open(self) -> bool:
        return self._win is not None

    def close(self) -> None:
        win = self._win
        self._win = None
        self._hwnd = 0
        self._hover = -1
        if win is not None:
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

    def _hit_row(self, lx: int, ly: int) -> int:
        pad = round(_SHADOW_PAD * self._ui_scale)
        if lx < pad or lx > self._w - pad:
            return -1
        for idx, (y0, y1, it) in enumerate(self._rows):
            if not it.get("separator") and y0 <= ly < y1:
                return idx
        return -1

    def _paint(self) -> None:
        if not self._hwnd or not layered_window.is_valid(self._hwnd):
            return
        img = render_context_menu(self._items, self._hover, self._status, self._badge, ui_scale=self._ui_scale)
        layered_window.present(self._hwnd, img, self._left, self._top)

    def show(
        self,
        x_root: int,
        y_root: int,
        items: list[dict],
        status_text: str = "Idle",
        badge_text: str = "",
    ) -> None:
        self.close()
        self._items = list(items)
        self._status = status_text or "Idle"
        self._badge = badge_text
        self._ui_scale = _detect_ui_scale(self.parent)
        self._w, self._h, self._rows = _compute_layout(self._items, ui_scale=self._ui_scale)

        pad = round(_SHADOW_PAD * self._ui_scale)
        sw = max(self._w, int(self.parent.winfo_screenwidth()))
        sh = max(self._h, int(self.parent.winfo_screenheight()))
        self._left = max(4, min(sw - self._w - 4, int(x_root) - pad))
        self._top = max(4, min(sh - self._h - 4, int(y_root) - pad))

        win = self._win = tk.Toplevel(self.parent)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"{self._w}x{self._h}+{self._left}+{self._top}")
        self._hwnd = layered_window.enable(win, click_through=False, show_in_taskbar=False)
        self._paint()

        win.bind("<Motion>", self._on_motion)
        win.bind("<Leave>", self._on_leave)
        win.bind("<ButtonRelease-1>", self._on_click)
        win.bind("<Button-1>", self._on_button_down)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<FocusOut>", lambda e: self.close())
        try:
            win.focus_force()
            win.grab_set_global()
        except Exception:
            pass

    def _on_motion(self, event) -> None:
        idx = self._hit_row(event.x, event.y)
        if idx != self._hover:
            self._hover = idx
            self._paint()

    def _on_leave(self, _event) -> None:
        if self._hover != -1:
            self._hover = -1
            self._paint()

    def _on_button_down(self, event) -> None:
        if event.x < 0 or event.y < 0 or event.x > self._w or event.y > self._h:
            self.close()

    def _on_click(self, event) -> None:
        if event.x < 0 or event.y < 0 or event.x > self._w or event.y > self._h:
            self.close()
            return
        idx = self._hit_row(event.x, event.y)
        if idx < 0 or idx >= len(self._rows):
            return
        cmd: Callable[[], None] | None = self._rows[idx][2].get("command")
        self.close()
        if callable(cmd):
            self.parent.after(10, cmd)


def open_text_list_dialog(
    parent: tk.Misc,
    title: str,
    header: str,
    lines: list[str],
    on_clear: Callable[[], None] | None = None,
) -> tk.Toplevel:
    """Compact dark-themed quick viewer for Clipboard History, Reminders, or Notifications."""
    win = tk.Toplevel(parent)
    win.title(title)
    win.attributes("-topmost", True)
    theme.dark_window(win)
    win.geometry(f"{theme.px(520)}x{theme.px(380)}")
    wrap = tk.Frame(win, bg=theme.BG, padx=theme.px(16), pady=theme.px(14))
    wrap.pack(fill="both", expand=True)
    tk.Label(wrap, text=header, bg=theme.BG, fg=theme.TEXT, font=("Segoe UI Semibold", -theme.px(14)), anchor="w").pack(fill="x", pady=(0, theme.px(8)))
    box = tk.Text(
        wrap,
        bg=theme.FIELD,
        fg=theme.TEXT,
        insertbackground=theme.TEXT,
        relief="flat",
        bd=0,
        wrap="word",
        font=("Segoe UI", -theme.px(12)),
        padx=theme.px(10),
        pady=theme.px(10),
    )
    box.pack(fill="both", expand=True)
    content = "\n\n".join(lines) if lines else "Nothing here yet."
    box.insert("1.0", content)
    box.configure(state="disabled")
    bar = tk.Frame(wrap, bg=theme.BG)
    bar.pack(fill="x", pady=(theme.px(10), 0))
    if callable(on_clear):
        clr = tk.Button(
            bar, text="Clear All", bg=theme.RED, fg=theme.DANGER,
            activebackground="#4c2b29", activeforeground=theme.DANGER,
            font=("Segoe UI Semibold", -theme.px(12)), padx=theme.px(12), pady=theme.px(5),
            command=lambda: (on_clear(), win.destroy()),
        )
        clr.pack(side="left")
        theme.rounded_action(clr)
    close = tk.Button(
        bar, text="Close", bg=theme.SELECTED, fg=theme.TEXT,
        activebackground=theme.HOVER, activeforeground=theme.TEXT,
        font=("Segoe UI Semibold", -theme.px(12)), padx=theme.px(14), pady=theme.px(5),
        command=win.destroy,
    )
    close.pack(side="right")
    theme.rounded_action(close)
    return win
