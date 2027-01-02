"""Shared Windows styling for the Jarvis desktop windows."""
import ctypes
import os
import tkinter as tk
from PIL import Image, ImageDraw, ImageTk

BG = "#191919"
SIDE = "#1e1e1e"
HOVER = "#282828"
SELECTED = "#303030"
FIELD = "#222222"
LINE = "#303030"
TEXT = "#f5f5f5"
MUTED = "#adadad"
BLUE = "#5068c5"
LINK = "#91aaff"
DANGER = "#ff776c"
RED = "#392322"


_scale = 1.0


def px(value):
    """Convert 96-DPI design units to pixels for the current Tk display."""
    return round(value * _scale)


def dark_window(win):
    global _scale
    _scale = max(1.0, min(win.winfo_fpixels("1i") / 96,
                          win.winfo_screenwidth() / 950, win.winfo_screenheight() / 680))

    win.configure(bg=BG)
    if os.name == "nt":
        def apply():
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
            enabled = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(enabled), 4)
        win.after_idle(apply)


def pill_image(parent, width, height, color, radius, knob=None):
    image = Image.new("RGBA", (width * 4, height * 4))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((0, 0, width * 4 - 1, height * 4 - 1), radius * 4, fill=color)
    if knob is not None:
        x = width - height if knob else 0
        pen.ellipse((4*x+px(8), px(8), 4*(x+height)-px(8)-1, 4*height-px(8)-1), fill="white")
    return ImageTk.PhotoImage(image.resize((width, height), Image.Resampling.LANCZOS), master=parent)


def switch(parent, text, variable, command=None):
    row = tk.Frame(parent, bg=BG)
    row.pack(fill="x")
    tk.Frame(row, height=1, bg=LINE).pack(fill="x")
    off = pill_image(row, px(32), px(20), "#494949", px(10), False)
    on = pill_image(row, px(32), px(20), BLUE, px(10), True)
    control = tk.Checkbutton(row, variable=variable, command=command, image=off, selectimage=on,
                             indicatoron=False, bg=BG, activebackground=BG, selectcolor=BG,
                             relief="flat", overrelief="flat", bd=0, highlightbackground=BG,
                             highlightcolor=LINK, cursor="hand2")
    control.images = off, on
    control.pack(side="right", pady=px(15), padx=2)
    label = tk.Label(row, text=text, bg=BG, fg=TEXT, font=("Segoe UI Semibold", -px(13)), cursor="hand2")
    label.pack(side="left")
    label.bind("<Button-1>", lambda e: control.invoke())
    return control

def rounded_action(button):
    """Keep native button focus and keyboard behavior with a rounded fill."""
    from tkinter.font import Font
    font = Font(root=button, font=button.cget("font"))
    width = font.measure(button.cget("text")) + 2 * button.winfo_pixels(button.cget("padx")) + 6
    height = max(px(32), font.metrics("linespace") + 2 * button.winfo_pixels(button.cget("pady")))
    base = button.master.cget("bg")
    normal, hover = [pill_image(button, width, height, button.cget(k), px(9))
                     for k in ("background", "activebackground")]
    button.images = normal, hover
    button.configure(image=normal, compound="center", bg=base, activebackground=base,
                     highlightbackground=base, highlightcolor=LINK, highlightthickness=1,
                     padx=0, pady=0, relief="flat", bd=0)
    button.bind("<Enter>", lambda e: button.configure(image=hover))
    button.bind("<Leave>", lambda e: button.configure(image=normal))
    return button
