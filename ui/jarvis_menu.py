"""Jarvis quick actions and compact desktop dialogs."""
from __future__ import annotations

import os
import tkinter as tk
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import jarvis_caption
import jarvis_config
import jarvis_theme as theme
import layered_window

_SHADOW_PAD = 12
_MENU_W = 232
_HEADER_H = 40
_ROW_H = 32
_SEP_H = 9
_PAD_Y = 5


@dataclass(frozen=True)
class _Colors:
    panel: str
    edge: str
    text: str
    secondary: str
    disabled: str
    hover: str
    danger: str
    danger_hover: str
    line: str


_DARK = _Colors("#222225", "#414145", "#f5f5f7", "#c0c1c9", "#898991",
                "#37373c", "#ff9893", "#492f33", "#39393e")
_LIGHT = _Colors("#fcfcfd", "#dcdce1", "#1e1e21", "#56575e", "#888990",
                 "#ebebef", "#b7262f", "#fce7e8", "#e8e8eb")

_STATE_COLORS = {
    "Listening": "#39c97c", "Connected": "#39c97c", "Watching": "#38bdf8",
    "Working": "#ecad33", "Connecting": "#f5a623", "Offline": "#898991",
    "Speaking": "#9297fc", "Replying": "#9297fc", "Stopping": "#f47577",
}

# Segoe Fluent Icons and its Windows 10 counterpart use the same code points.
_ICONS = {
    "folder": "\ue838",
    "keyboard": "\ue765", "camera": "\ue722", "stop": "\ue71a", "play": "\ue768",
    "clipboard": "\ue77f", "clock": "\ue823", "bell": "\uea8f",
    "settings": "\ue713", "key": "\ue8d7", "info": "\ue946", "quit": "\ue7e8",
}


def _system_colors() -> _Colors:
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
                if winreg.QueryValueEx(key, "AppsUseLightTheme")[0]:
                    return _LIGHT
        except OSError:
            pass
    return _DARK


def _detect_ui_scale(parent: tk.Misc) -> float:
    dpi = 0
    if os.name == "nt":
        import ctypes
        get_dpi = getattr(ctypes.windll.user32, "GetDpiForWindow", None)
        if get_dpi:
            dpi = get_dpi(parent.winfo_id())
    return max(1.0, (dpi or parent.winfo_fpixels("1i")) / 96)


@lru_cache(maxsize=24)
def _menu_font(size: int, style: str = "regular"):
    names = {
        "regular": ("segoeui.ttf",),
        "semibold": ("seguisb.ttf", "segoeuib.ttf"),
        "icon": ("SegoeIcons.ttf", "segmdl2.ttf"),
    }
    for name in names[style]:
        try:
            return ImageFont.truetype(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name), size)
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=6)
def _app_icon(size: int) -> Image.Image | None:
    try:
        with Image.open(jarvis_config.resource_path("cloud.png")) as source:
            return source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    except OSError:
        return None


def _compute_layout(items: list[dict], ui_scale: float = 1.0) -> tuple[int, int, list[tuple[int, int, dict]]]:
    k = ui_scale
    pad = round(_SHADOW_PAD * k)
    y = pad + round((_HEADER_H + _PAD_Y) * k)
    rows = []
    for item in items:
        end = y + round((_SEP_H if item.get("separator") else _ROW_H) * k)
        rows.append((y, end, item))
        y = end
    return round(_MENU_W * k) + 2 * pad, y + round(_PAD_Y * k) + pad, rows


@lru_cache(maxsize=12)
def _rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    mask = Image.new("L", (width * 2, height * 2))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * 2, fill=255)
    return mask.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=6)
def _menu_panel(w: int, h: int, k: float, colors: _Colors) -> Image.Image:
    """Cache the expensive soft shadow separately from live counts and labels."""
    pad = round(_SHADOW_PAD * k)
    size = (w - 2 * pad, h - 2 * pad)
    mask = _rounded_mask(*size, round(10*k))
    shadow = Image.new("L", (w, h))
    shadow.paste(mask, (pad, pad + round(2*k)))
    panel = Image.new("RGBA", (w, h))
    panel.putalpha(shadow.filter(ImageFilter.GaussianBlur(4*k)).point(lambda a: a * .28))
    body = Image.new("RGBA", size, colors.edge)
    body.paste(colors.panel, (1, 1, size[0]-1, size[1]-1), mask.resize((size[0]-2, size[1]-2)))
    body.putalpha(mask)
    panel.alpha_composite(body, (pad, pad))
    return panel


def _paint_item(image, row, colors, k, hover=False):
    y0, y1, item = row
    pad = round(_SHADOW_PAD * k)
    cy = (y0 + y1) // 2
    draw = ImageDraw.Draw(image)
    if item.get("separator"):
        edge = pad + round(11*k)
        draw.line((edge, cy, image.width-edge, cy), fill=colors.line)
        return
    disabled = item.get("disabled")
    danger = item.get("danger")
    if hover and not disabled:
        inset = pad + round(5*k)
        mask = _rounded_mask(image.width - 2 * inset, y1 - y0, round(5*k))
        image.paste(colors.danger_hover if danger else colors.hover, (inset, y0), mask)
    fg = colors.disabled if disabled else colors.danger if danger else colors.text
    icon_color = fg if disabled or danger or hover else colors.secondary
    icon = _ICONS.get(item.get("icon"), "")
    draw.text((pad + round(21*k), cy), icon, font=_menu_font(round(15*k), "icon"),
              fill=icon_color, anchor="mm")
    font = _menu_font(round(13.5*k))
    draw.text((pad + round(41*k), cy - round(.5*k)), item.get("label", ""), font=font,
              fill=fg, anchor="lm")
    if item.get("badge"):
        draw.text((image.width-pad-round(15*k), cy), str(item["badge"]),
                  font=_menu_font(round(12*k)), fill=colors.secondary, anchor="rm")


def render_context_menu(
    items: list[dict], hover_idx: int = -1, status_text: str = "Idle", badge_text: str = "",
    ui_scale: float = 1.0, *, colors: _Colors = _DARK,
) -> Image.Image:
    k = ui_scale
    w, h, rows = _compute_layout(items, k)
    image = _menu_panel(w, h, k, colors).copy()
    draw = ImageDraw.Draw(image)
    pad = round(_SHADOW_PAD * k)
    mid = pad + round(_HEADER_H * k / 2)
    icon = _app_icon(round(22*k))
    if icon:
        image.alpha_composite(icon, (pad + round(10*k), mid - icon.height // 2))
    draw.text((pad + round((41 if icon else 14)*k), mid - round(.5*k)), "Jarvis",
              font=_menu_font(round(14*k), "semibold"), fill=colors.text, anchor="lm")
    state = badge_text or status_text or "Idle"
    font = _menu_font(round(12*k))
    right = w - pad - round(15*k)
    draw.text((right, mid - round(.5*k)), state, font=font, fill=colors.secondary, anchor="rm")
    cx = right - round(font.getlength(state) + 10*k)
    radius = round(3*k)
    dot = _rounded_mask(2 * radius, 2 * radius, radius)
    image.paste(_STATE_COLORS.get(status_text, "#93949e"), (cx-radius, mid-radius), dot)
    line_y = pad + round(_HEADER_H * k)
    draw.line((pad+1, line_y, w-pad-2, line_y), fill=colors.line)
    for i, row in enumerate(rows):
        _paint_item(image, row, colors, k, i == hover_idx)
    return image


class FloatingContextMenu:
    """Interactive borderless rounded context menu rendered via layered_window."""

    def __init__(self, parent: tk.Misc) -> None:
        self.parent = parent
        self._win: tk.Toplevel | None = None
        self._hwnd = 0
        self._rows: list[tuple[int, int, dict]] = []
        self._hover = -1
        self._left = 0
        self._top = 0
        self._w = 0
        self._h = 0
        self._colors = _DARK
        self._base: Image.Image | None = None
        self._ui_scale = 1.0

    def is_open(self) -> bool:
        return self._win is not None

    def close(self) -> None:
        win = self._win
        self._win = None
        self._hwnd = 0
        self._hover = -1
        self._base = None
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
        if lx < pad or lx >= self._w - pad:
            return -1
        for idx, (y0, y1, it) in enumerate(self._rows):
            if not it.get("separator") and not it.get("disabled") and y0 <= ly < y1:
                return idx
        return -1

    def _paint(self) -> None:
        if self._base is None or not layered_window.is_valid(self._hwnd):
            return
        img = self._base
        if self._hover >= 0:
            img = self._base.copy()
            _paint_item(img, self._rows[self._hover], self._colors, self._ui_scale, hover=True)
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
        self._colors = _system_colors()
        screen = self.parent.winfo_screenwidth(), self.parent.winfo_screenheight()
        left, top, right, bottom = jarvis_caption.work_area_at(x_root, y_root, screen)
        base_w, base_h, _ = _compute_layout(items)
        self._ui_scale = min(_detect_ui_scale(self.parent), (right-left-12)/base_w, (bottom-top-16)/base_h)
        self._w, self._h, self._rows = _compute_layout(items, ui_scale=self._ui_scale)
        self._base = render_context_menu(items, status_text=status_text, badge_text=badge_text,
                                         ui_scale=self._ui_scale, colors=self._colors)

        pad = round(_SHADOW_PAD * self._ui_scale)
        x = x_root - pad if x_root - pad + self._w <= right else x_root - self._w + pad
        y = y_root - pad if y_root - pad + self._h <= bottom else y_root - self._h + pad
        self._left = max(left, min(right - self._w, x))
        self._top = max(top, min(bottom - self._h, y))

        win = self._win = tk.Toplevel(self.parent)
        win.title("Jarvis")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"{self._w}x{self._h}+{self._left}+{self._top}")
        self._hwnd = layered_window.enable(win, activatable=True)
        self._paint()

        win.bind("<Motion>", self._on_motion)
        win.bind("<Leave>", self._on_leave)
        win.bind("<ButtonRelease-1>", self._on_click)
        win.bind("<Button-1>", self._on_button_down)
        win.bind("<Button-3>", self._on_button_down)
        win.bind("<Up>", lambda e: self._navigate(-1))
        win.bind("<Down>", lambda e: self._navigate(1))
        win.bind("<Home>", lambda e: self._navigate(1, reset=True))
        win.bind("<End>", lambda e: self._navigate(-1, reset=True))
        win.bind("<Return>", lambda e: self._invoke(self._hover))
        win.bind("<space>", lambda e: self._invoke(self._hover))
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<FocusOut>", lambda e: self.close())
        try:
            win.focus_force()
            win.grab_set()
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
        pad = round(_SHADOW_PAD * self._ui_scale)
        if not (pad <= event.x < self._w - pad and pad <= event.y < self._h - pad):
            self.close()

    def _on_click(self, event) -> None:
        if not (0 <= event.x < self._w and 0 <= event.y < self._h):
            self.close()
            return
        self._invoke(self._hit_row(event.x, event.y))

    def _navigate(self, step: int, reset: bool = False) -> None:
        choices = [i for i, (_, _, item) in enumerate(self._rows)
                   if not item.get("separator") and not item.get("disabled")]
        if not choices:
            return
        if reset or self._hover not in choices:
            self._hover = choices[0 if step > 0 else -1]
        else:
            self._hover = choices[(choices.index(self._hover) + step) % len(choices)]
        self._paint()

    def _invoke(self, idx: int) -> None:
        if not self.is_open() or not 0 <= idx < len(self._rows):
            return
        item = self._rows[idx][2]
        if item.get("separator") or item.get("disabled"):
            return
        cmd = item.get("command")
        self.close()
        if callable(cmd):
            self.parent.after_idle(cmd)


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
