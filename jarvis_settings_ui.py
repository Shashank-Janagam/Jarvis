"""Dark-themed Settings, Style & Memory Control Center window for Desktop Jarvis.

Provides a single GUI window to edit permanent communication style, manage user
preferences, inspect/clear last-24h activity & behavior stats, toggle background
monitoring & automation rules, inspect bridge status, and reset saved state.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import jarvis_config
import jarvis_ext_bridge
import jarvis_file_index
import jarvis_native_host
import jarvis_state

import jarvis_theme as theme
from jarvis_theme import px

BG = SURFACE = theme.BG
INPUT_BG = theme.FIELD
BORDER = theme.LINE
TEXT = theme.TEXT
MUTED = theme.MUTED
ACCENT = SUCCESS = theme.BLUE
ACCENT_HOVER = "#6079d7"
SUCCESS_TEXT = theme.LINK
DANGER_BG = DANGER_BORDER = theme.RED
DANGER_TEXT = theme.DANGER
BTN_MUTED = theme.HOVER


_ACTIVE_WIN: "JarvisSettingsWindow | None" = None


def _get_dj():
    return sys.modules.get("desktop_jarvis")


def _notify_live_style_update() -> None:
    dj = _get_dj()
    if dj is None or not hasattr(dj, "push_live_hint"):
        return
    sp = jarvis_state.STATE.get_style_profile()
    if not sp:
        dj.push_live_hint("[STYLE UPDATE] User cleared custom communication style; use default helpful style.")
        return
    parts = [f"{k}={v}" for k, v in sp.items() if v]
    dj.push_live_hint("[STYLE UPDATE] Apply this permanent communication style immediately: " + "; ".join(parts))


def _apply_ttk_theme(root: tk.Misc) -> None:
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("Jarvis.Vertical.TScrollbar", background="#444444", troughcolor=BG,
                    bordercolor=BG, lightcolor=BG, darkcolor=BG, arrowcolor=MUTED, arrowsize=px(9))
    style.map("Jarvis.Vertical.TScrollbar",background=[("active","#575757")])
    root.option_add("*TCombobox*Listbox.background", INPUT_BG)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    style.configure(
        "Jarvis.TCombobox", padding=px(6),
        fieldbackground=INPUT_BG,
        background=BTN_MUTED,
        foreground=TEXT,
        arrowcolor=TEXT,
        bordercolor=BORDER,
        lightcolor=BORDER,
        darkcolor=BORDER,
        insertcolor=TEXT,
    )
    style.map(
        "Jarvis.TCombobox",
        fieldbackground=[("readonly", INPUT_BG)],
        foreground=[("readonly", TEXT)],
        selectbackground=[("readonly", ACCENT)],
        selectforeground=[("readonly", TEXT)],
    )


def _btn(parent, text: str, command, *, kind: str = "muted", padx: int = 14, pady: int = 7) -> tk.Button:
    if kind == "primary":
        bg, fg, abg, bd = ACCENT, "#ffffff", ACCENT_HOVER, ACCENT
    elif kind == "danger":
        bg, fg, abg, bd = DANGER_BG, DANGER_TEXT, "#3d1d20", DANGER_BORDER
    elif kind == "success":
        bg, fg, abg, bd = SUCCESS, "#ffffff", ACCENT_HOVER, SUCCESS
    else:
        bg, fg, abg, bd = BTN_MUTED, TEXT, theme.SELECTED, BORDER
    return theme.rounded_action(tk.Button(
        parent,
        text=text,
        command=command,
        bg=bg,
        fg=fg,
        activebackground=abg,
        activeforeground=fg,
        relief="flat",
        bd=0,
        highlightbackground=bd,
        highlightthickness=1,
        font=("Segoe UI Semibold", -px(13)),
        padx=px(padx),
        pady=px(pady),
        cursor="hand2",
    ))


def _entry(parent, width: int = 28) -> tk.Entry:
    return tk.Entry(
        parent,
        width=width,
        bg=INPUT_BG,
        fg=TEXT,
        insertbackground=TEXT,
        relief="flat",
        highlightbackground=BORDER,
        highlightcolor=ACCENT,
        highlightthickness=1,
        font=("Segoe UI", -px(14)),
    )


def _card(parent, title: str = "", subtitle: str = "") -> tk.Frame:
    tk.Frame(parent, bg=BORDER, height=1).pack(fill="x")
    outer = tk.Frame(parent, bg=BG, pady=px(15))
    outer.pack(fill="x", pady=(0, px(10)))
    if title:
        tk.Label(outer, text=title, bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(15)), anchor="w").pack(fill="x")
    if subtitle:
        tk.Label(outer, text=subtitle, bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w", wraplength=px(560), justify="left").pack(fill="x", pady=(px(2), px(10)))
    elif title:
        tk.Frame(outer, bg=SURFACE, height=8).pack()
    return outer


class JarvisSettingsWindow:
    """Singleton Settings & Memory Control Center window."""

    def __init__(self, parent: tk.Misc | None = None, overlay=None) -> None:
        if parent is None:
            jarvis_config._enable_dpi_awareness()
        self.parent = parent
        self.overlay = overlay
        self._owns_root = parent is None
        self.win = tk.Tk() if self._owns_root else tk.Toplevel(parent)
        self.win.title("Jarvis — Settings & Memory")
        theme.dark_window(self.win)
        self.win.geometry(f"{min(px(1180),self.win.winfo_screenwidth()-48)}x{min(px(750),self.win.winfo_screenheight()-100)}")
        self.win.minsize(px(910), px(520))
        _apply_ttk_theme(self.win)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        try:
            ico = jarvis_config.resource_path("cloud.ico")
            if ico.is_file():
                self.win.iconbitmap(str(ico))
        except Exception:
            pass
        if not jarvis_state.STATE.is_enabled():
            jarvis_state.STATE.enable()

        self._status_var = tk.StringVar(master=self.win, value="")
        self._active_tab = "style"
        self._nav_btns: dict[str, tk.Canvas] = {}
        self._pages: dict[str, tk.Frame] = {}

        self._build_shell()
        self._build_style_page()
        self._build_prefs_page()
        self._build_files_page()
        self._build_activity_page()
        self._build_monitor_page()
        self._build_general_page()
        self._select_tab("style")
        self._center()
        if os.name == "nt":
            self.win.state("zoomed")

    def _center(self) -> None:
        self.win.update_idletasks()
        w, h = self.win.winfo_width(), self.win.winfo_height()
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        x = max(20, (sw - w) // 2)
        y = max(20, (sh - h) // 2)
        self.win.geometry(f"{w}x{h}+{x}+{y}")

    def focus(self) -> None:
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            self._refresh_all()
        except tk.TclError:
            pass

    def close(self) -> None:
        global _ACTIVE_WIN
        if _ACTIVE_WIN is self:
            _ACTIVE_WIN = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def _set_status(self, msg: str, ok: bool = True) -> None:
        self._status_var.set(msg)
        self._status_lbl.configure(fg=SUCCESS_TEXT if ok else DANGER_TEXT)

    def _build_shell(self):
        side = tk.Frame(self.win, bg=theme.SIDE, width=px(260))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        tk.Button(side, text="←   Back to app", command=self.close, anchor="w",
                  bg=theme.SIDE, fg=TEXT, activebackground=theme.HOVER, activeforeground=TEXT,
                  font=("Segoe UI", -px(14)), bd=0, cursor="hand2").pack(fill="x", padx=px(14), pady=px(16))
        search = tk.Canvas(side, width=px(244), height=px(32), bg=theme.SIDE, highlightthickness=0)
        search.pack(pady=(0,px(18)))
        search.img = theme.pill_image(search,px(244),px(32),"#494949",px(16))
        search.inner = theme.pill_image(search,px(242),px(30),theme.SIDE,px(15))
        search.create_image(px(122),px(16),image=search.img)
        search.create_image(px(122),px(16),image=search.inner)
        search.create_text(px(21),px(16),text="\ue721",font=("Segoe MDL2 Assets",-px(14)),fill=MUTED)
        self.query = tk.StringVar(master=self.win)
        entry = tk.Entry(search,textvariable=self.query,bg=theme.SIDE,fg=TEXT,bd=0,
                         insertbackground=TEXT,font=("Segoe UI",-px(14)))
        search.create_window(px(132),px(16),window=entry,width=px(190))
        hint = tk.Label(entry,text="Search settings",font=("Segoe UI",-px(14)),bg=theme.SIDE,fg=MUTED)
        hint.bind("<Button-1>",lambda e: entry.focus_set())
        def placeholder(*_):
            hint.place_forget()
            if not self.query.get() and self.win.focus_get() != entry:
                hint.place(x=0,rely=.5,anchor="w")
        entry.bind("<FocusIn>",placeholder)
        entry.bind("<FocusOut>",placeholder)
        entry.bind("<Escape>",lambda e: self.query.set(""))
        self.win.bind("<Control-f>",lambda e: entry.focus_set())
        self.nav = tk.Frame(side,bg=theme.SIDE)
        self.nav.pack(anchor="w",padx=px(8))
        sections = [
            ("App", "general", "General", "\ue713", "mode audio keys data reset bridge"),
            ("App", "style", "Personalization", "\ue771", "voice style tone language slang replies"),
            ("App", "monitor", "Monitor and rules", "\ue7f4", "automation alerts screen ads"),
            ("Data and privacy", "prefs", "Preferences", "\ue8b7", "saved memory"),
            ("Data and privacy", "files", "Files and folders", "\ue838", "pdf word docx pptx code index search read share permissions"),
            ("Data and privacy", "activity", "Activity and habits", "\ue81c", "history 24h behavior"),
        ]
        self._nav_images = {c:theme.pill_image(side,px(236),px(31),c,px(10)) for c in (theme.SIDE,theme.HOVER,theme.SELECTED)}
        def tint(key, color):
            self._nav_btns[key].itemconfigure("tile", image=self._nav_images[color])
        self._tint = tint
        for group,key,label,glyph,terms in sections:
            item = tk.Canvas(self.nav,width=px(236),height=px(31),bg=theme.SIDE,highlightthickness=0,
                             cursor="hand2",takefocus=True)
            item.create_image(px(118),px(15.5),image=self._nav_images[theme.SIDE],tags="tile")
            item.create_text(px(16),px(15.5),text=glyph,font=("Segoe MDL2 Assets",-px(14)),fill=TEXT)
            item.create_text(px(32),px(15),text=label,font=("Segoe UI",-px(14)),fill=TEXT,anchor="w")
            self._nav_btns[key] = item
            for event in ("<Button-1>","<Return>","<space>"):
                item.bind(event,lambda e,k=key: self._select_tab(k))
            for event in ("<Enter>","<FocusIn>"):
                item.bind(event,lambda e,k=key: tint(k, theme.HOVER if k!=self._active_tab else theme.SELECTED))
            for event in ("<Leave>","<FocusOut>"):
                item.bind(event,lambda e,k=key: tint(k, theme.SIDE if k!=self._active_tab else theme.SELECTED))
        def heading(text):
            return tk.Label(self.nav,text=text,anchor="w",font=("Segoe UI Semibold",-px(14)),fg=MUTED,bg=theme.SIDE)
        groups = {g:heading(g) for g in dict.fromkeys(r[0] for r in sections)}
        empty = heading("No matching settings")
        self.matches = []
        def filter_nav(*_):
            placeholder()
            for widget in self.nav.winfo_children():
                widget.pack_forget()
            self.matches.clear()
            last = None
            for group,key,label,_,terms in sections:
                if self.query.get().strip().lower() not in (group+" "+label+" "+terms).lower():
                    continue
                if last != group:
                    groups[group].pack(fill="x",padx=px(10),pady=(px(14),px(8)))
                    last = group
                self._nav_btns[key].pack(pady=1)
                self.matches.append(key)
            if not self.matches:
                empty.pack(pady=px(12))
        self.query.trace_add("write",filter_nav)
        entry.bind("<Return>",lambda e: self._select_tab(self.matches[0]) if self.matches else None)
        filter_nav()
        tk.Frame(self.win,bg=BORDER,width=1).pack(side="left",fill="y")
        right = tk.Frame(self.win,bg=BG)
        right.pack(fill="both",expand=True)
        self._status_lbl = tk.Label(right,textvariable=self._status_var,bg=BG,fg=SUCCESS_TEXT,
                                    font=("Segoe UI",-px(14)),anchor="w",wraplength=px(560),justify="left")
        self._status_lbl.pack(side="bottom",fill="x",padx=px(32),pady=px(5))
        view = self.view = tk.Canvas(right,bg=BG,highlightthickness=0,yscrollincrement=1)
        scroll = ttk.Scrollbar(right,command=view.yview,style="Jarvis.Vertical.TScrollbar")
        scroll.pack(side="right",fill="y")
        view.configure(yscrollcommand=scroll.set)
        view.pack(fill="both",expand=True)
        self._content = tk.Frame(view,bg=BG,pady=px(32))
        window = view.create_window(0,0,anchor="n",window=self._content)
        def size(e):
            view.coords(window,e.width//2,0)
            view.itemconfigure(window,width=max(1,min(px(768),e.width-px(64))))
        view.bind("<Configure>",size)
        self._content.bind("<Configure>",lambda e: view.configure(scrollregion=(0,0,view.winfo_width(),e.height)))
        self._scroll_target = None
        self._scroll_cur = 0.0
        self._scroll_after_id = None

        def _scroll_bounds():
            sr = view.cget("scrollregion")
            if not sr:
                return 0.0, 0.0
            try:
                total_h = float(sr.split()[3]) - float(sr.split()[1])
            except (IndexError, ValueError):
                return 0.0, 0.0
            vis_h = float(max(1, view.winfo_height()))
            return total_h, max(0.0, total_h - vis_h)

        def _stop_smooth_scroll():
            aid = self._scroll_after_id
            self._scroll_after_id = None
            self._scroll_target = None
            if aid is not None:
                try:
                    self.win.after_cancel(aid)
                except Exception:
                    pass

        self._stop_smooth_scroll = _stop_smooth_scroll

        def _animate_scroll():
            self._scroll_after_id = None
            try:
                if not view.winfo_exists():
                    self._scroll_target = None
                    return
            except Exception:
                self._scroll_target = None
                return
            total_h, max_scroll = _scroll_bounds()
            if self._scroll_target is None or total_h <= 0 or max_scroll <= 0:
                self._scroll_target = None
                return
            target = max(0.0, min(max_scroll, self._scroll_target))
            self._scroll_target = target
            diff = target - self._scroll_cur
            if abs(diff) < 0.8:
                self._scroll_cur = target
                view.yview_moveto(target / total_h)
                self._scroll_target = None
                return
            self._scroll_cur += diff * 0.28
            view.yview_moveto(self._scroll_cur / total_h)
            self._scroll_after_id = self.win.after(16, _animate_scroll)

        def wheel(e):
            if isinstance(e.widget,(tk.Text,tk.Listbox,ttk.Combobox)):
                return
            total_h, max_scroll = _scroll_bounds()
            if total_h <= 0 or max_scroll <= 0:
                return
            delta = float(getattr(e, "delta", 0) or 0)
            if not delta:
                return
            step_px = -(delta / 120.0) * px(92)
            cur_px = view.yview()[0] * total_h
            if self._scroll_target is None or abs(cur_px - self._scroll_cur) > px(64):
                self._scroll_cur = cur_px
                self._scroll_target = cur_px
            self._scroll_target = max(0.0, min(max_scroll, self._scroll_target + step_px))
            if self._scroll_after_id is None:
                _animate_scroll()

        self.win.bind("<MouseWheel>",wheel)

    def _select_tab(self, key):
        self._active_tab = key
        for k,page in self._pages.items():
            if k == key:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
            self._tint(k,theme.SELECTED if k == key else theme.SIDE)
        self._status_var.set("")
        self._refresh_tab(key)
        if hasattr(self, "_stop_smooth_scroll"):
            self._stop_smooth_scroll()
        self.view.yview_moveto(0)

    def _refresh_tab(self, key: str) -> None:
        if key == "style":
            self._load_style()
        elif key == "prefs":
            self._load_prefs()
        elif key == "files":
            self._load_files()
        elif key == "activity":
            self._load_activity()
        elif key == "monitor":
            self._load_monitor()
        elif key == "general":
            self._load_general()

    def _refresh_all(self) -> None:
        self._refresh_tab(self._active_tab)

    # --- TAB 1: Style & Voice (Permanent) ---
    def _build_style_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["style"] = page
        tk.Label(page, text="Personalization", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(
            page,
            text="Choose how Jarvis speaks and responds. Saved changes apply immediately.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w",
        ).pack(fill="x", pady=(px(5), px(24)))

        card = _card(page, "Communication style")
        self._style_vars: dict[str, tk.StringVar] = {}
        fields = [
            ("language", "Language", ["English", "Tenglish (Telugu + English)", "Telugu", "Hindi", "Hinglish (Hindi + English)"]),
            ("slang", "Slang", ["none / clean", "casual Telugu slang", "Hyderabadi", "friendly casual"]),
            ("tone", "Tone", ["friendly close buddy", "playful", "calm & helpful", "professional", "respectful"]),
            ("freedom_level", "Conversation style", ["high (frank, jokes, very casual)", "medium (warm & relaxed)", "low (formal & polite)"]),
            ("verbosity", "Reply length", ["short and crisp", "normal", "detailed"]),
        ]
        grid = tk.Frame(card, bg=SURFACE)
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1)
        for row_idx, (key, label, choices) in enumerate(fields):
            tk.Label(grid, text=label, bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(13)), anchor="w", width=18).grid(
                row=row_idx*2, column=0, sticky="w", pady=px(12), padx=(0, px(12))
            )
            var = tk.StringVar()
            cb = ttk.Combobox(grid, textvariable=var, values=choices, style="Jarvis.TCombobox", font=("Segoe UI", -px(14)))
            cb.configure(width=30)
            cb.grid(row=row_idx*2, column=1, sticky="ew", pady=px(14))
            tk.Frame(grid, bg=BORDER, height=1).grid(row=row_idx*2+1,column=0,columnspan=2,sticky="ew")
            self._style_vars[key] = var

        tk.Label(card, text="Custom style notes", bg=SURFACE, fg=TEXT, font=("Segoe UI", -px(14)), anchor="w").pack(fill="x", pady=(px(10), px(4)))
        self._style_notes = tk.Text(
            card, height=3, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT, relief="flat",
            highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
            font=("Segoe UI", -px(14)), wrap="word", padx=px(8), pady=px(6),
        )
        self._style_notes.pack(fill="x")
        tk.Label(
            card,
            text="For example, mix Telugu and English and keep jokes light.",
            bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w",
        ).pack(fill="x", pady=(px(4), 0))

        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", pady=(px(4), px(12)))
        _btn(bar, "Save Style", self._save_style, kind="primary").pack(side="left")
        _btn(bar, "Reset Style to Default", self._reset_style, kind="danger").pack(side="left", padx=(px(10), 0))

        rt_card = _card(page, "Voice, speed & live vision", "Speed & FPS apply immediately; voice & custom instructions apply on next session/reconnect.")
        rt_grid = tk.Frame(rt_card, bg=SURFACE)
        rt_grid.pack(fill="x")
        rt_grid.columnconfigure(1, weight=1)

        self._rt_voice = tk.StringVar(value="Aoede")
        self._rt_speed = tk.DoubleVar(value=1.0)
        self._rt_fps = tk.DoubleVar(value=0.5)
        self._rt_op_mode = tk.StringVar(value="Drive")
        self._rt_speed_lbl = tk.Label(rt_grid, text="1.00x", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), width=7, anchor="e")
        self._rt_fps_lbl = tk.Label(rt_grid, text="0.5 FPS", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), width=7, anchor="e")
        self._rt_op_desc = tk.Label(rt_grid, text="Full control", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(12)), anchor="w")

        tk.Label(rt_grid, text="Voice", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(13)), anchor="w", width=18).grid(row=0, column=0, sticky="w", pady=px(8))
        voice_cb = ttk.Combobox(
            rt_grid, textvariable=self._rt_voice, state="readonly",
            values=["Aoede", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Zephyr"],
            style="Jarvis.TCombobox", font=("Segoe UI", -px(14)),
        )
        voice_cb.grid(row=0, column=1, columnspan=2, sticky="ew", pady=px(8))

        tk.Label(rt_grid, text="Spoken speed", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(13)), anchor="w", width=18).grid(row=1, column=0, sticky="w", pady=px(8))
        tk.Scale(
            rt_grid, from_=0.75, to=1.50, resolution=0.05, orient="horizontal",
            variable=self._rt_speed, showvalue=False, bg=SURFACE, fg=TEXT, troughcolor=INPUT_BG,
            highlightthickness=0, bd=0, activebackground=ACCENT,
            command=lambda v: self._rt_speed_lbl.configure(text=f"{float(v):.2f}x"),
        ).grid(row=1, column=1, sticky="ew", pady=px(8))
        self._rt_speed_lbl.grid(row=1, column=2, sticky="e", padx=(px(8), 0))

        tk.Label(rt_grid, text="Live screen FPS", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(13)), anchor="w", width=18).grid(row=2, column=0, sticky="w", pady=px(8))
        tk.Scale(
            rt_grid, from_=0.1, to=2.0, resolution=0.1, orient="horizontal",
            variable=self._rt_fps, showvalue=False, bg=SURFACE, fg=TEXT, troughcolor=INPUT_BG,
            highlightthickness=0, bd=0, activebackground=ACCENT,
            command=lambda v: self._rt_fps_lbl.configure(text=f"{float(v):.1f} FPS"),
        ).grid(row=2, column=1, sticky="ew", pady=px(8))
        self._rt_fps_lbl.grid(row=2, column=2, sticky="e", padx=(px(8), 0))

        tk.Label(rt_grid, text="Operating mode", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(13)), anchor="w", width=18).grid(row=3, column=0, sticky="w", pady=px(8))
        op_cb = ttk.Combobox(
            rt_grid, textvariable=self._rt_op_mode, state="readonly",
            values=["Drive", "Background"],
            style="Jarvis.TCombobox", font=("Segoe UI", -px(14)),
        )
        op_cb.grid(row=3, column=1, columnspan=2, sticky="ew", pady=px(8))
        op_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_op_mode_selected())
        self._rt_op_desc.grid(row=4, column=1, columnspan=2, sticky="w", pady=(0, px(4)))

        tk.Label(rt_card, text="Custom Gemini Live instructions", bg=SURFACE, fg=TEXT, font=("Segoe UI", -px(14)), anchor="w").pack(fill="x", pady=(px(10), px(4)))
        self._rt_custom = tk.Text(
            rt_card, height=3, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT, relief="flat",
            highlightbackground=BORDER, highlightcolor=ACCENT, highlightthickness=1,
            font=("Segoe UI", -px(14)), wrap="word", padx=px(8), pady=px(6),
        )
        self._rt_custom.pack(fill="x")
        rt_bar = tk.Frame(rt_card, bg=SURFACE)
        rt_bar.pack(fill="x", pady=(px(10), 0))
        _btn(rt_bar, "Save Voice & Speed", self._save_runtime_prefs, kind="primary").pack(side="left")

    def _load_style(self) -> None:
        sp = jarvis_state.STATE.get_style_profile()
        for k, var in self._style_vars.items():
            var.set(sp.get(k, ""))
        self._style_notes.delete("1.0", "end")
        if sp.get("custom_notes"):
            self._style_notes.insert("1.0", sp["custom_notes"])
        rt = jarvis_state.STATE.get_runtime_prefs()
        self._rt_voice.set(rt["voice"])
        self._rt_speed.set(rt["spoken_speed"])
        self._rt_speed_lbl.configure(text=f"{rt['spoken_speed']:.2f}x")
        self._rt_fps.set(rt["live_fps"])
        self._rt_fps_lbl.configure(text=f"{rt['live_fps']:.1f} FPS")
        op_map = {"drive": "Drive", "background": "Background"}
        op_key = rt.get("operating_mode", "drive")
        self._rt_op_mode.set(op_map.get(op_key, "Drive"))
        self._update_op_mode_desc(op_key)
        self._rt_custom.delete("1.0", "end")
        if rt["custom_instructions"]:
            self._rt_custom.insert("1.0", rt["custom_instructions"])

    def _update_op_mode_desc(self, mode_key: str) -> None:
        descs = {
            "drive": "Full control — clicks, types, and executes normally.",
            "background": "No cursor hijack — Chrome DOM, UIA patterns, or Win32 PostMessage.",
        }
        self._rt_op_desc.configure(text=descs.get(mode_key, descs["drive"]))

    def _on_op_mode_selected(self) -> None:
        inv = {"Drive": "drive", "Background": "background"}
        op_key = inv.get(self._rt_op_mode.get().strip(), "drive")
        self._update_op_mode_desc(op_key)
        jarvis_state.STATE.set_runtime_prefs(operating_mode=op_key)
        dj = _get_dj()
        if dj is not None and hasattr(dj, "set_operating_mode"):
            dj.set_operating_mode(op_key, persist=False)
        self._set_status(f"Operating mode set to {self._rt_op_mode.get()}.", ok=True)

    def _save_runtime_prefs(self) -> None:
        inv = {"Drive": "drive", "Background": "background"}
        op_key = inv.get(self._rt_op_mode.get().strip(), "drive")
        saved = jarvis_state.STATE.set_runtime_prefs(
            voice=self._rt_voice.get().strip(),
            spoken_speed=float(self._rt_speed.get()),
            live_fps=float(self._rt_fps.get()),
            custom_instructions=self._rt_custom.get("1.0", "end").strip(),
            operating_mode=op_key,
        )
        dj = _get_dj()
        if dj is not None:
            if hasattr(dj, "set_spoken_speed"):
                dj.set_spoken_speed(saved["spoken_speed"])
            if hasattr(dj, "set_live_fps"):
                dj.set_live_fps(saved["live_fps"])
            if hasattr(dj, "set_operating_mode"):
                dj.set_operating_mode(saved["operating_mode"], persist=False)
        self._set_status(
            f"Saved: voice={saved['voice']}, speed={saved['spoken_speed']:.2f}x, FPS={saved['live_fps']:.1f}, mode={self._rt_op_mode.get()}.",
            ok=True,
        )

    def _save_style(self) -> None:
        payload = {k: v.get().strip() for k, v in self._style_vars.items()}
        payload["custom_notes"] = " ".join(self._style_notes.get("1.0", "end").split())
        res = jarvis_state.STATE.set_style_profile(**payload)
        if not res.get("ok"):
            self._set_status(res.get("error") or "Failed to save style.", ok=False)
            return
        _notify_live_style_update()
        self._set_status("Saved permanent communication style.", ok=True)

    def _reset_style(self) -> None:
        if not messagebox.askyesno("Reset Style", "Clear your saved language, slang, tone, and freedom-to-talk settings?", parent=self.win):
            return
        jarvis_state.STATE.set_style_profile(
            language="", slang="", tone="", freedom_level="", verbosity="", custom_notes=""
        )
        self._load_style()
        _notify_live_style_update()
        self._set_status("Communication style reset to default.", ok=True)

    # --- TAB 2: Preferences ---
    def _build_prefs_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["prefs"] = page
        tk.Label(page, text="Preferences", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(
            page,
            text="Save preferences like your favorite browser or a contact nickname.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w",
        ).pack(fill="x", pady=(px(5), px(24)))

        add_card = _card(page, "Add / Update Preference")
        row = tk.Frame(add_card, bg=SURFACE)
        row.pack(fill="x")
        tk.Label(row, text="Key (optional)", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).pack(side="left")
        self._pref_key = _entry(row, width=13)
        self._pref_key.pack(side="left", padx=(px(6), px(12)), ipady=px(4))
        tk.Label(row, text="Value", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).pack(side="left")
        self._pref_val = _entry(row, width=10)
        self._pref_val.pack(side="left", fill="x", expand=True, padx=(px(6), px(10)), ipady=px(4))
        _btn(row, "Save", self._add_pref, kind="primary", padx=12, pady=5).pack(side="right")

        list_card = _card(page, "Saved Preferences")
        wrap = tk.Frame(list_card, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1)
        wrap.pack(fill="both", expand=True)
        self._pref_list = tk.Listbox(
            wrap, height=11, bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT, selectforeground="#ffffff",
            relief="flat", bd=0, font=("Segoe UI", -px(14)), activestyle="none", highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        sb = ttk.Scrollbar(wrap, style="Jarvis.Vertical.TScrollbar", command=self._pref_list.yview)
        self._pref_list.configure(yscrollcommand=sb.set)
        self._pref_list.pack(side="left", fill="both", expand=True, padx=px(6), pady=px(6))
        sb.pack(side="right", fill="y")

        actions = tk.Frame(list_card, bg=SURFACE)
        actions.pack(fill="x", pady=(px(10), 0))
        _btn(actions, "Remove Selected", self._remove_pref, kind="muted").pack(side="left")
        _btn(actions, "Clear All Preferences", self._clear_prefs, kind="danger").pack(side="right")
        self._pref_items: list[dict] = []

    def _load_prefs(self) -> None:
        self._pref_items = jarvis_state.STATE.list_memories()["preferences"]
        self._pref_list.delete(0, "end")
        if not self._pref_items:
            self._pref_list.insert("end", "  (No saved preferences yet)")
            return
        for m in self._pref_items:
            k = str(m.get("key") or "").strip()
            v = str(m.get("value") or "").strip()
            self._pref_list.insert("end", f"  {k}: {v}" if k else f"  {v}")

    def _add_pref(self) -> None:
        res = jarvis_state.STATE.remember(self._pref_val.get(), self._pref_key.get())
        if not res.get("ok"):
            self._set_status(res.get("error") or "Could not save preference.", ok=False)
            return
        self._pref_key.delete(0, "end")
        self._pref_val.delete(0, "end")
        self._load_prefs()
        self._set_status("Updated preference." if res.get("updated") else "Added preference.", ok=True)

    def _remove_pref(self) -> None:
        sel = self._pref_list.curselection()
        if not sel or sel[0] >= len(self._pref_items):
            self._set_status("Select a preference to remove.", ok=False)
            return
        item = self._pref_items[sel[0]]
        query = item.get("key") or item.get("value") or ""
        jarvis_state.STATE.forget(query)
        self._load_prefs()
        self._set_status(f"Removed '{query}'.", ok=True)

    def _clear_prefs(self) -> None:
        if not messagebox.askyesno("Clear Preferences", "Delete all saved preferences?", parent=self.win):
            return
        n = jarvis_state.STATE.clear_preferences()
        self._load_prefs()
        self._set_status(f"Cleared {n} preference(s).", ok=True)

    # --- TAB 3: Last 24h Activity & Habits ---
    def _build_activity_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["activity"] = page
        tk.Label(page, text="Activity and habits", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(
            page,
            text="Review recent actions and usage patterns. Actions expire after 24 hours.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w",
        ).pack(fill="x", pady=(px(5), px(24)))

        hab_card = _card(page, "Observed Behavior")
        self._behavior_lbl = tk.Label(
            hab_card, text="", bg=SURFACE, fg=TEXT, font=("Segoe UI", -px(14)),
            anchor="w", justify="left", wraplength=px(560),
        )
        self._behavior_lbl.pack(fill="x")
        hb = tk.Frame(hab_card, bg=SURFACE)
        hb.pack(fill="x", pady=(px(10), 0))
        _btn(hb, "Clear Behavior Stats", self._clear_behaviors, kind="danger").pack(side="right")

        act_card = _card(page, "Last 24 Hours Actions")
        wrap = tk.Frame(act_card, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1)
        wrap.pack(fill="both", expand=True)
        self._act_list = tk.Listbox(
            wrap, height=11, bg=INPUT_BG, fg=TEXT, selectbackground=theme.SELECTED, selectforeground=TEXT,
            relief="flat", bd=0, font=("Segoe UI", -px(13)), activestyle="none", highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        sb = ttk.Scrollbar(wrap, style="Jarvis.Vertical.TScrollbar", command=self._act_list.yview)
        self._act_list.configure(yscrollcommand=sb.set)
        self._act_list.pack(side="left", fill="both", expand=True, padx=px(6), pady=px(6))
        sb.pack(side="right", fill="y")

        ab = tk.Frame(act_card, bg=SURFACE)
        ab.pack(fill="x", pady=(px(10), 0))
        _btn(ab, "Refresh", self._load_activity, kind="muted").pack(side="left")
        _btn(ab, "Clear 24h Activity", self._clear_activity, kind="danger").pack(side="right")

    def _load_activity(self) -> None:
        summary = jarvis_state.STATE.get_behavior_summary()
        self._behavior_lbl.configure(text=summary or "(No usage habits recorded yet.)")
        acts = jarvis_state.STATE.get_recent_activity()
        self._act_list.delete(0, "end")
        if not acts:
            self._act_list.insert("end", "  (No actions recorded in the last 24 hours)")
            return
        for e in reversed(acts):
            hhmm = time.strftime("%H:%M", time.localtime(float(e.get("ts") or 0.0)))
            self._act_list.insert("end", f"  [{hhmm}] {e.get('text', '')}")

    def _clear_activity(self) -> None:
        n = jarvis_state.STATE.clear_recent_activity()
        self._load_activity()
        self._set_status(f"Cleared {n} recent activity item(s).", ok=True)

    def _clear_behaviors(self) -> None:
        jarvis_state.STATE.clear_behaviors()
        self._load_activity()
        self._set_status("Cleared observed behavior stats.", ok=True)

    # --- TAB 4: Monitor & Rules ---
    def _build_monitor_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["monitor"] = page
        tk.Label(page, text="Monitor and rules", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(
            page,
            text="Choose what Jarvis watches for and how it responds.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w",
        ).pack(fill="x", pady=(px(5), px(24)))

        mon_card = _card(page, "Background Screen Monitor")
        self._mon_status_lbl = tk.Label(mon_card, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w")
        self._mon_status_lbl.configure(wraplength=px(550), justify="left")
        self._mon_status_lbl.pack(fill="x", pady=(0, px(8)))

        self._mon_ads = tk.BooleanVar(value=True)
        self._mon_intros = tk.BooleanVar(value=True)
        self._mon_popups = tk.BooleanVar(value=True)
        self._mon_alerts = tk.BooleanVar(value=True)
        self._mon_auto_next = tk.BooleanVar(value=False)
        chk_row = tk.Frame(mon_card, bg=SURFACE)
        chk_row.pack(fill="x")
        for text, var in (
            ("Skip ads", self._mon_ads),
            ("Skip intros", self._mon_intros),
            ("Dismiss safe popups", self._mon_popups),
            ("Proactive alerts", self._mon_alerts),
            ("Auto-next Reels/Shorts", self._mon_auto_next),
        ):
            theme.switch(chk_row, text, var)

        mb = tk.Frame(mon_card, bg=SURFACE)
        mb.pack(fill="x", pady=(px(10), 0))
        _btn(mb, "Start / Apply", self._apply_monitor, kind="primary", padx=12, pady=5).pack(side="left")
        _btn(mb, "Stop Monitor", self._stop_monitor, kind="danger", padx=12, pady=5).pack(side="left", padx=(px(8), 0))

        rule_card = _card(page, "Saved Automation Rules")
        rform = tk.Frame(rule_card, bg=SURFACE)
        rform.pack(fill="x", pady=(0, px(8)))
        rform.columnconfigure(1, weight=1)
        rform.columnconfigure(3, weight=1)
        tk.Label(rform, text="When text appears", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).grid(row=0, column=0, sticky="w", pady=px(3), padx=(0, px(6)))
        self._rule_cond = _entry(rform, width=18)
        self._rule_cond.grid(row=0, column=1, sticky="ew", pady=px(3), padx=(0, px(10)), ipady=px(3))
        tk.Label(rform, text="Action", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).grid(row=0, column=2, sticky="w", pady=px(3), padx=(0, px(6)))
        self._rule_act = tk.StringVar(value="notify")
        ttk.Combobox(
            rform, textvariable=self._rule_act, values=["notify", "click", "hotkey", "goal"],
            state="readonly", font=("Segoe UI", -px(14)), style="Jarvis.TCombobox", width=10,
        ).grid(row=0, column=3, sticky="w", pady=px(3))
        tk.Label(rform, text="Target", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).grid(row=1, column=0, sticky="w", pady=px(3), padx=(0, px(6)))
        self._rule_target = _entry(rform, width=18)
        self._rule_target.grid(row=1, column=1, sticky="ew", pady=px(3), padx=(0, px(10)), ipady=px(3))
        tk.Label(rform, text="Window filter", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13))).grid(row=1, column=2, sticky="w", pady=px(3), padx=(0, px(6)))
        self._rule_win = _entry(rform, width=14)
        self._rule_win.grid(row=1, column=3, sticky="ew", pady=px(3), ipady=px(3))

        rf2 = tk.Frame(rule_card, bg=SURFACE)
        rf2.pack(fill="x", pady=(px(4), px(8)))
        self._rule_repeat = tk.BooleanVar(value=True)
        theme.switch(rf2, "Repeat after cooldown", self._rule_repeat)
        _btn(rf2, "Add Rule", self._add_rule, kind="success", padx=12, pady=4).pack(anchor="e")

        wrap = tk.Frame(rule_card, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1)
        wrap.pack(fill="x")
        self._rule_list = tk.Listbox(
            wrap, height=5, bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT, selectforeground="#ffffff",
            relief="flat", bd=0, font=("Segoe UI", -px(13)), activestyle="none", highlightbackground=BORDER, highlightcolor=ACCENT,
        )
        self._rule_list.pack(fill="x", padx=px(6), pady=px(6))

        rb = tk.Frame(rule_card, bg=SURFACE)
        rb.pack(fill="x", pady=(px(8), 0))
        _btn(rb, "Delete Selected", self._delete_rule, kind="muted", padx=12, pady=4).pack(side="left")
        _btn(rb, "Clear All Rules", self._clear_rules, kind="danger", padx=12, pady=4).pack(side="right")
        self._rule_items: list[dict] = []

    def _get_monitor(self):
        dj = _get_dj()
        return getattr(dj, "SCREEN_MONITOR", None) if dj is not None else None

    def _load_monitor(self) -> None:
        mon = self._get_monitor()
        if mon is not None:
            st = mon.status()
            state_txt = "ACTIVE" if st["active"] else "STOPPED"
            self._mon_status_lbl.configure(
                text=f"Status: {state_txt}  |  Ads skipped: {st['ads_skipped']}  |  Popups dismissed: {st['popups_dismissed']}  |  Alerts: {st['alerts_sent']}",
                fg=SUCCESS_TEXT if st["active"] else MUTED,
            )
            src = st if st["active"] else jarvis_state.STATE.get_monitor_prefs()
            self._mon_ads.set(bool(src["auto_skip_ads"]))
            self._mon_intros.set(bool(src["skip_intros"]))
            self._mon_popups.set(bool(src["auto_dismiss_popups"]))
            self._mon_alerts.set(bool(src["proactive_alerts"]))
            self._mon_auto_next.set(bool(jarvis_state.STATE.get_monitor_prefs().get("auto_next_reels", False)))
            self._rule_items = mon.list_rules()["rules"]
        else:
            prefs = jarvis_state.STATE.get_monitor_prefs()
            self._mon_ads.set(bool(prefs["auto_skip_ads"]))
            self._mon_intros.set(bool(prefs["skip_intros"]))
            self._mon_popups.set(bool(prefs["auto_dismiss_popups"]))
            self._mon_alerts.set(bool(prefs["proactive_alerts"]))
            self._mon_auto_next.set(bool(prefs.get("auto_next_reels", False)))
            state_txt = "ENABLED (on launch)" if prefs["enabled"] else "STOPPED"
            self._mon_status_lbl.configure(text=f"Saved: {state_txt} — start Jarvis to run live monitoring.", fg=MUTED)
            self._rule_items = jarvis_state.STATE.get_monitor_rules()

        self._rule_list.delete(0, "end")
        if not self._rule_items:
            self._rule_list.insert("end", "  (No saved automation rules)")
            return
        for r in self._rule_items:
            wf = f" [{r['window_filter']}]" if r.get("window_filter") else ""
            tgt = f" -> {r['action_target']}" if r.get("action_target") else ""
            rep = "repeat" if r.get("repeat", True) else "once"
            self._rule_list.insert("end", f"  #{r.get('id')} if '{r.get('condition')}'{wf}: {r.get('action_type')}{tgt} ({rep})")

    def _apply_monitor(self) -> None:
        saved = jarvis_state.STATE.set_monitor_prefs(
            enabled=True,
            auto_skip_ads=self._mon_ads.get(),
            skip_intros=self._mon_intros.get(),
            auto_dismiss_popups=self._mon_popups.get(),
            proactive_alerts=self._mon_alerts.get(),
            auto_next_reels=self._mon_auto_next.get(),
        )
        dj = _get_dj()
        if dj is not None and hasattr(dj, "set_auto_next_reels"):
            dj.set_auto_next_reels(saved["auto_next_reels"], persist=False)
        dj = _get_dj()
        mon = self._get_monitor()
        if dj is None or mon is None:
            self._load_monitor()
            self._set_status("Monitor settings saved for next launch.", ok=True)
            return
        res = mon.start(
            dj,
            auto_skip_ads=saved["auto_skip_ads"],
            skip_intros=saved["skip_intros"],
            auto_dismiss_popups=saved["auto_dismiss_popups"],
            proactive_alerts=saved["proactive_alerts"],
        )
        self._load_monitor()
        self._set_status("Monitor settings applied & saved." if res.get("ok") else res.get("error", "Error"), ok=bool(res.get("ok")))

    def _stop_monitor(self) -> None:
        jarvis_state.STATE.set_monitor_prefs(enabled=False)
        mon = self._get_monitor()
        if mon is None:
            self._load_monitor()
            self._set_status("Monitor disabled for next launch.", ok=True)
            return
        mon.stop()
        self._load_monitor()
        self._set_status("Background monitor stopped & saved.", ok=True)

    def _add_rule(self) -> None:
        mon = self._get_monitor()
        if mon is not None:
            res = mon.add_rule(
                condition=self._rule_cond.get(),
                action_type=self._rule_act.get(),
                action_target=self._rule_target.get(),
                window_filter=self._rule_win.get(),
                repeat=self._rule_repeat.get(),
            )
        else:
            import jarvis_monitor as jm
            tmp = jm.ScreenMonitor()
            tmp.load_rules(jarvis_state.STATE.get_monitor_rules())
            res = tmp.add_rule(
                condition=self._rule_cond.get(),
                action_type=self._rule_act.get(),
                action_target=self._rule_target.get(),
                window_filter=self._rule_win.get(),
                repeat=self._rule_repeat.get(),
            )
            if res.get("ok"):
                jarvis_state.STATE.set_monitor_rules(tmp.export_rules())
        if not res.get("ok"):
            self._set_status(res.get("error") or "Could not add rule.", ok=False)
            return
        self._rule_cond.delete(0, "end")
        self._rule_target.delete(0, "end")
        self._rule_win.delete(0, "end")
        self._load_monitor()
        self._set_status("Added monitor rule.", ok=True)

    def _delete_rule(self) -> None:
        sel = self._rule_list.curselection()
        if not sel or sel[0] >= len(self._rule_items):
            self._set_status("Select a rule to delete.", ok=False)
            return
        rid = self._rule_items[sel[0]].get("id")
        mon = self._get_monitor()
        if mon is not None:
            mon.remove_rule(rid)
        else:
            kept = [r for r in jarvis_state.STATE.get_monitor_rules() if r.get("id") != rid]
            jarvis_state.STATE.set_monitor_rules(kept)
        self._load_monitor()
        self._set_status(f"Deleted rule #{rid}.", ok=True)

    def _clear_rules(self) -> None:
        if not messagebox.askyesno("Clear Rules", "Delete all saved monitor rules?", parent=self.win):
            return
        mon = self._get_monitor()
        if mon is not None:
            mon.remove_rule(None)
        else:
            jarvis_state.STATE.set_monitor_rules([])
        self._load_monitor()
        self._set_status("Cleared all monitor rules.", ok=True)

    # --- TAB: Files & Folders (Read-only Search Permissions) ---
    def _build_files_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["files"] = page
        tk.Label(page, text="Files and folders", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(
            page,
            text="Read-only folders Jarvis may search (filenames + PDF, Word, PowerPoint, Excel, text, and code content). Sensitive files (.env, keys, credentials) are always blocked.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w", wraplength=px(640), justify="left",
        ).pack(fill="x", pady=(px(5), px(20)))

        card = _card(page, "Allowed Folders")
        self._files_list = tk.Listbox(
            card, bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT, selectforeground="#ffffff",
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            font=("Consolas", -px(13)), height=7,
        )
        self._files_list.pack(fill="x", pady=(0, px(10)))

        brow = tk.Frame(card, bg=SURFACE)
        brow.pack(fill="x", pady=(0, px(10)))
        _btn(brow, "Add Folder...", self._add_allowed_folder, kind="primary", padx=12, pady=5).pack(side="left")
        _btn(brow, "Remove Selected", self._remove_allowed_folder, kind="muted", padx=12, pady=5).pack(side="left", padx=(px(8), 0))
        _btn(brow, "Reset Defaults", self._reset_allowed_folders, kind="muted", padx=12, pady=5).pack(side="left", padx=(px(8), 0))

        self._files_status_lbl = tk.Label(card, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w", wraplength=px(600), justify="left")
        self._files_status_lbl.pack(fill="x", pady=(0, px(8)))

        irow = tk.Frame(card, bg=SURFACE)
        irow.pack(fill="x")
        _btn(irow, "Re-index Now", self._reindex_files, kind="muted", padx=12, pady=5).pack(side="left")
        _btn(irow, "Clear Index", self._clear_file_index, kind="danger", padx=12, pady=5).pack(side="left", padx=(px(8), 0))

    def _get_file_index(self):
        dj = _get_dj()
        if dj is not None and hasattr(dj, "file_index"):
            return dj.file_index.INDEX
        return jarvis_file_index.INDEX

    def _load_files(self) -> None:
        idx = self._get_file_index()
        saved = jarvis_state.STATE.get_allowed_folders()
        folders = idx.get_allowed_folders() if idx.is_enabled() else jarvis_file_index.normalize_folder_list(saved)
        self._files_list.delete(0, "end")
        for f in folders:
            self._files_list.insert("end", f)
        st = idx.status()
        if st.get("enabled"):
            watch_txt = "watching" if st.get("watching") else "idle"
            self._files_status_lbl.configure(
                text=f"Indexed {st.get('indexed_count', 0)} files across {len(folders)} folder(s) ({watch_txt}).",
                fg=SUCCESS_TEXT if st.get("indexed_count", 0) > 0 else MUTED,
            )
        else:
            self._files_status_lbl.configure(
                text=f"{len(folders)} folder(s) allowed. Start desktop_jarvis.py to build the live content index.",
                fg=MUTED,
            )

    def _save_allowed_folders(self, folders: list[str] | None) -> None:
        idx = self._get_file_index()
        normed = idx.set_allowed_folders(folders, notify=False) if idx.is_enabled() else jarvis_file_index.normalize_folder_list(folders)
        jarvis_state.STATE.set_allowed_folders(None if folders is None else normed)
        self._load_files()

    def _add_allowed_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self.win, title="Select folder Jarvis can read and search")
        if not chosen:
            return
        idx = self._get_file_index()
        if idx.is_enabled():
            res = idx.add_folder(chosen)
            if not res.get("ok"):
                self._set_status(str(res.get("error") or "Could not add folder."), ok=False)
                return
            jarvis_state.STATE.set_allowed_folders(res["allowed_folders"])
            idx.scan_async()
        else:
            cur = jarvis_file_index.normalize_folder_list(jarvis_state.STATE.get_allowed_folders())
            normed = jarvis_file_index.normalize_folder_list(cur + [chosen])
            jarvis_state.STATE.set_allowed_folders(normed)
        self._load_files()
        self._set_status(f"Added folder: {chosen}", ok=True)

    def _remove_allowed_folder(self) -> None:
        sel = self._files_list.curselection()
        if not sel:
            self._set_status("Select a folder to remove.", ok=False)
            return
        target = self._files_list.get(sel[0])
        idx = self._get_file_index()
        if idx.is_enabled():
            res = idx.remove_folder(target)
            jarvis_state.STATE.set_allowed_folders(res["allowed_folders"])
        else:
            cur = jarvis_file_index.normalize_folder_list(jarvis_state.STATE.get_allowed_folders())
            kept = [f for f in cur if os.path.normcase(f) != os.path.normcase(target)]
            jarvis_state.STATE.set_allowed_folders(kept)
        self._load_files()
        self._set_status(f"Removed folder: {target}", ok=True)

    def _reset_allowed_folders(self) -> None:
        self._save_allowed_folders(None)
        idx = self._get_file_index()
        if idx.is_enabled():
            idx.scan_async()
        self._set_status("Reset allowed folders to defaults (Documents, Downloads, Desktop).", ok=True)

    def _reindex_files(self) -> None:
        idx = self._get_file_index()
        if not idx.is_enabled():
            self._set_status("Start desktop_jarvis.py to run indexing.", ok=False)
            return
        idx.scan_async(force=True)
        self._set_status("Re-indexing allowed folders in background...", ok=True)

    def _clear_file_index(self) -> None:
        idx = self._get_file_index()
        if not idx.is_enabled():
            self._set_status("Index is not active.", ok=False)
            return
        removed = idx.clear_index()
        self._load_files()
        self._set_status(f"Cleared {removed} indexed file entry(ies).", ok=True)

    # --- TAB 5: General & Data ---
    def _build_general_page(self) -> None:
        page = tk.Frame(self._content, bg=BG)
        self._pages["general"] = page
        tk.Label(page, text="General", bg=BG, fg=TEXT, font=("Segoe UI", -px(24)), anchor="w").pack(fill="x")
        tk.Label(page, text="Task controls, connections, API keys, and full memory reset.", bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w").pack(fill="x", pady=(px(5), px(24)))

        gen_card = _card(page, "Controls & Status")
        mrow = tk.Frame(gen_card, bg=SURFACE)
        mrow.pack(fill="x", pady=(0, px(8)))
        self._task_status_lbl = tk.Label(
            mrow,
            text="Routing: Automatic (direct for simple tasks, Goal planner for multi-step)",
            bg=SURFACE, fg=TEXT, font=("Segoe UI", -px(13)), anchor="w",
        )
        self._task_status_lbl.pack(side="left", fill="x", expand=True)
        _btn(mrow, "Stop Active Task", self._stop_active_task, kind="muted", padx=12, pady=4).pack(side="right", padx=(px(10), 0))

        self._muted_var = tk.BooleanVar(value=True)
        theme.switch(gen_card, "Mute spoken replies and keep captions", self._muted_var, self._apply_muted)

        self._bridge_lbl = tk.Label(gen_card, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w")
        self._bridge_lbl.configure(wraplength=px(550), justify="left")
        self._bridge_lbl.pack(fill="x", pady=(0, px(8)))

        krow = tk.Frame(gen_card, bg=SURFACE)
        krow.pack(fill="x")
        _btn(krow, "Update API Keys...", self._open_keys, kind="muted").pack(side="left")
        _btn(krow, "Run Setup Wizard...", self._open_wizard, kind="muted").pack(side="left", padx=(px(10), 0))
        _btn(krow, "Open State Folder", self._open_state_folder, kind="muted").pack(side="left", padx=(px(10), 0))

        self._state_path_lbl = tk.Label(gen_card, text="", bg=SURFACE, fg=MUTED, font=("Consolas", -px(13)), anchor="w", wraplength=px(550), justify="left")
        self._state_path_lbl.pack(fill="x", pady=(px(8), 0))

        sc_card = _card(page, "Launch Shortcut & Startup")
        self._launch_sc_var = tk.BooleanVar(value=False)
        theme.switch(sc_card, "Launch Jarvis with global Windows shortcut (works when closed)", self._launch_sc_var, self._apply_launch_shortcut)
        sc_row = tk.Frame(sc_card, bg=SURFACE)
        sc_row.pack(fill="x", pady=(0, px(6)))
        tk.Label(sc_row, text="Shortcut key:", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(12))).pack(side="left")
        self._launch_hk_var = tk.StringVar(master=self.win, value="Ctrl+Alt+J")
        self._launch_hk_entry = _entry(sc_row, width=18)
        self._launch_hk_entry.configure(textvariable=self._launch_hk_var, font=("Consolas", -px(12)))
        self._launch_hk_entry.pack(side="left", padx=(px(8), px(8)), ipady=px(2))
        _btn(sc_row, "Apply Shortcut", self._apply_launch_shortcut_btn, kind="muted", padx=10, pady=3).pack(side="left")
        self._startup_sc_var = tk.BooleanVar(value=False)
        theme.switch(sc_card, "Start Jarvis automatically with Windows", self._startup_sc_var, self._apply_startup_shortcut)
        self._sc_status_lbl = tk.Label(
            sc_card, text="Windows requires Ctrl+Alt+<Key> or Ctrl+Shift+<Key> (default: Ctrl+Alt+J).",
            bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(11)), anchor="w", wraplength=px(550), justify="left",
        )
        self._sc_status_lbl.pack(fill="x", pady=(px(2), 0))

        ext_card = _card(page, "Chrome Extension Setup (Share / Pair)")
        self._ext_status_lbl = tk.Label(ext_card, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w")
        self._ext_status_lbl.pack(fill="x", pady=(0, px(6)))

        tk.Label(ext_card, text="Extension folder (load unpacked in Chrome):", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(12)), anchor="w").pack(fill="x")
        self._ext_path_lbl = tk.Label(ext_card, text="", bg=SURFACE, fg=MUTED, font=("Consolas", -px(12)), anchor="w", wraplength=px(550), justify="left")
        self._ext_path_lbl.pack(fill="x", pady=(px(2), px(6)))

        ep_row = tk.Frame(ext_card, bg=SURFACE)
        ep_row.pack(fill="x", pady=(0, px(10)))
        _btn(ep_row, "Copy Path", self._copy_ext_path, kind="muted", padx=10, pady=4).pack(side="left")
        _btn(ep_row, "Open Folder", self._open_ext_folder, kind="muted", padx=10, pady=4).pack(side="left", padx=(px(8), 0))
        _btn(ep_row, "Copy chrome://extensions", self._copy_chrome_ext_url, kind="muted", padx=10, pady=4).pack(side="left", padx=(px(8), 0))
        _btn(ep_row, "Refresh", self._load_general, kind="muted", padx=10, pady=4).pack(side="right")

        tk.Label(ext_card, text="Pairing token (paste once into the extension popup):", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(12)), anchor="w").pack(fill="x")
        self._ext_token_visible = False
        self._ext_tok_lbl = tk.Label(ext_card, text="••••••••••••", bg=SURFACE, fg=MUTED, font=("Consolas", -px(12)), anchor="w", wraplength=px(550), justify="left")
        self._ext_tok_lbl.pack(fill="x", pady=(px(2), px(6)))

        et_row = tk.Frame(ext_card, bg=SURFACE)
        et_row.pack(fill="x", pady=(0, px(10)))
        _btn(et_row, "Copy Token", self._copy_ext_token, kind="primary", padx=12, pady=4).pack(side="left")
        self._ext_tok_toggle_btn = _btn(et_row, "Show", self._toggle_ext_token, kind="muted", padx=10, pady=4)
        self._ext_tok_toggle_btn.pack(side="left", padx=(px(8), 0))
        _btn(et_row, "Regenerate", self._regenerate_ext_token, kind="muted", padx=10, pady=4).pack(side="left", padx=(px(8), 0))

        self._ext_tok_path_lbl = tk.Label(ext_card, text="", bg=SURFACE, fg=MUTED, font=("Consolas", -px(11)), anchor="w", wraplength=px(550), justify="left")
        self._ext_tok_path_lbl.pack(fill="x", pady=(0, px(8)))

        tk.Label(ext_card, text="Zero-copy auto-pair (Native Messaging — paste 32-char Extension ID once):", bg=SURFACE, fg=TEXT, font=("Segoe UI Semibold", -px(12)), anchor="w").pack(fill="x")
        np_row = tk.Frame(ext_card, bg=SURFACE)
        np_row.pack(fill="x", pady=(px(4), px(4)))
        self._ext_id_var = tk.StringVar(master=self.win, value="")
        self._ext_id_entry = _entry(np_row, width=36)
        self._ext_id_entry.configure(textvariable=self._ext_id_var, font=("Consolas", -px(12)))
        self._ext_id_entry.pack(side="left", fill="x", expand=True, ipady=px(3))
        _btn(np_row, "Install Auto-Pair", self._install_native_autopair, kind="primary", padx=12, pady=4).pack(side="left", padx=(px(8), 0))
        self._native_status_lbl = tk.Label(ext_card, text="", bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(11)), anchor="w", wraplength=px(550), justify="left")
        self._native_status_lbl.pack(fill="x", pady=(0, px(8)))

        tk.Label(
            ext_card,
            text=(
                "How to link:\n"
                "1. Open chrome://extensions in Chrome and turn on Developer mode (top-right).\n"
                "2. Click 'Load unpacked' and select the Extension folder above.\n"
                "3. Either paste the 32-char Extension ID above and click 'Install Auto-Pair' (zero-copy!), "
                "or click 'Copy Token', open the Jarvis DOM Bridge icon, paste, and click Save.\n"
                "4. Reload the extension — badge turns green ON. (Each friend gets their own unique token.)"
            ),
            bg=SURFACE, fg=MUTED, font=("Segoe UI", -px(12)), anchor="w", wraplength=px(550), justify="left",
        ).pack(fill="x")

        dz = _card(page)
        dz.pack(fill="x", pady=(px(6), 0))
        tk.Label(dz, text="Clear All Memory & Reset", bg=BG, fg=TEXT, font=("Segoe UI Semibold", -px(15)), anchor="w").pack(fill="x")
        tk.Label(
            dz,
            text="Erases saved communication style, preferences, 24h activity, behavior stats, monitor rules, cached routes, and chat-watch continuity. API keys (.env) are never touched.",
            bg=BG, fg=MUTED, font=("Segoe UI", -px(13)), anchor="w", wraplength=px(560), justify="left",
        ).pack(fill="x", pady=(px(4), px(10)))
        _btn(dz, "Clear All Memory & Reset State", self._reset_everything, kind="danger").pack(anchor="w")

    def _load_general(self) -> None:
        prefs = jarvis_state.STATE.get_ui_prefs()
        dj = _get_dj()
        if dj is not None and hasattr(dj, "get_mode"):
            active_goal = getattr(dj, "GOAL_ACTIVE", None)
            active_watch = getattr(dj, "WATCH_ACTIVE", None)
            if active_watch is not None and active_watch.is_set():
                status_txt = "Active task: Watching chat (auto-routing enabled)"
            elif active_goal is not None and active_goal.is_set():
                status_txt = "Active task: Running Goal planner (auto-routing enabled)"
            else:
                status_txt = "Routing: Automatic (direct for simple tasks, Goal planner for multi-step)"
            self._task_status_lbl.configure(text=status_txt)
        else:
            self._task_status_lbl.configure(text="Routing: Automatic (direct for simple tasks, Goal planner for multi-step)")
        if self.overlay is not None:
            self._muted_var.set(bool(self.overlay.muted))
        else:
            self._muted_var.set(bool(prefs.get("muted", True)))

        if dj is not None:
            ext = getattr(dj, "EXT_BRIDGE", None)
            if ext is not None and ext.is_connected():
                self._bridge_lbl.configure(text=f"Chrome DOM: Standard extension CONNECTED (127.0.0.1:{ext.port})", fg=SUCCESS_TEXT)
                self._ext_status_lbl.configure(text=f"Status: CONNECTED (127.0.0.1:{ext.port})", fg=SUCCESS_TEXT)
            else:
                self._bridge_lbl.configure(text="Chrome DOM: Extension not connected (see Chrome Extension Setup below)", fg=MUTED)
                self._ext_status_lbl.configure(text="Status: Waiting for pairing / not connected", fg=MUTED)
        else:
            self._bridge_lbl.configure(text="Chrome DOM: Live status shown when desktop_jarvis.py is running.", fg=MUTED)
            self._ext_status_lbl.configure(text="Status: Shown live when Jarvis is running.", fg=MUTED)
        ext_dir = jarvis_ext_bridge.resolve_extension_dir()
        tok, tok_path = jarvis_ext_bridge.get_or_create_bridge_token()
        self._ext_path_lbl.configure(text=str(ext_dir))
        self._ext_tok_path_lbl.configure(text=f"Token file: {tok_path}")
        if self._ext_token_visible:
            self._ext_tok_lbl.configure(text=tok, fg=TEXT)
        else:
            self._ext_tok_lbl.configure(text="•" * min(32, max(12, len(tok))), fg=MUTED)
        self._ext_tok_toggle_btn.configure(text="Hide" if self._ext_token_visible else "Show")
        nh = jarvis_native_host.get_native_host_status()
        if nh.get("installed"):
            eid = nh.get("extension_id") or ""
            if eid and not self._ext_id_var.get().strip():
                self._ext_id_var.set(eid)
            self._native_status_lbl.configure(text=f"Auto-pair installed for extension ID: {eid or 'Chrome'}", fg=SUCCESS_TEXT)
        else:
            self._native_status_lbl.configure(text="Auto-pair not installed yet (optional — eliminates manual token paste).", fg=MUTED)
        p = jarvis_state.STATE.path() or jarvis_state.default_state_path()
        self._state_path_lbl.configure(text=f"State file: {p}")
        try:
            import jarvis_shortcuts
            sc_st = jarvis_shortcuts.get_shortcut_status()
            self._launch_sc_var.set(bool(sc_st.get("launch_enabled")))
            if sc_st.get("hotkey"):
                self._launch_hk_var.set(sc_st["hotkey"])
            self._startup_sc_var.set(bool(sc_st.get("startup_enabled")))
            if sc_st.get("launch_enabled"):
                self._sc_status_lbl.configure(
                    text=f"Active Start Menu shortcut: {sc_st.get('hotkey') or 'Ctrl+Alt+J'} ({sc_st.get('launch_path')})",
                    fg=SUCCESS_TEXT,
                )
            else:
                self._sc_status_lbl.configure(
                    text="Shortcut off. Windows requires Ctrl+Alt+<Key> or Ctrl+Shift+<Key> (default: Ctrl+Alt+J).",
                    fg=MUTED,
                )
        except Exception as exc:
            self._sc_status_lbl.configure(text=f"Shortcut status unavailable: {exc}", fg=MUTED)

    def _apply_launch_shortcut_btn(self) -> None:
        self._launch_sc_var.set(True)
        self._apply_launch_shortcut()

    def _apply_launch_shortcut(self) -> None:
        try:
            import jarvis_shortcuts
            enabled = bool(self._launch_sc_var.get())
            hk = self._launch_hk_var.get().strip() or jarvis_shortcuts.DEFAULT_LAUNCH_HOTKEY
            res = jarvis_shortcuts.set_launch_shortcut(enabled, hk)
            if enabled:
                self._launch_hk_var.set(res["hotkey"])
                self._sc_status_lbl.configure(text=f"Active Start Menu shortcut: {res['hotkey']} ({res['launch_path']})", fg=SUCCESS_TEXT)
                self._set_status(f"Launch shortcut set to {res['hotkey']}.", ok=True)
            else:
                self._sc_status_lbl.configure(text="Shortcut off. Windows requires Ctrl+Alt+<Key> or Ctrl+Shift+<Key>.", fg=MUTED)
                self._set_status("Launch shortcut removed.", ok=True)
        except Exception as exc:
            self._launch_sc_var.set(False)
            self._sc_status_lbl.configure(text=str(exc), fg=DANGER_TEXT)
            self._set_status(str(exc), ok=False)

    def _apply_startup_shortcut(self) -> None:
        try:
            import jarvis_shortcuts
            enabled = bool(self._startup_sc_var.get())
            jarvis_shortcuts.set_startup_shortcut(enabled)
            self._set_status("Start with Windows enabled." if enabled else "Start with Windows disabled.", ok=True)
        except Exception as exc:
            self._startup_sc_var.set(False)
            self._set_status(str(exc), ok=False)

    def _copy_to_clipboard(self, text: str, ok_msg: str) -> None:
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text)
            self.win.update_idletasks()
            self._set_status(ok_msg, ok=True)
        except Exception as exc:
            self._set_status(f"Clipboard error: {exc}", ok=False)

    def _copy_ext_path(self) -> None:
        self._copy_to_clipboard(str(jarvis_ext_bridge.resolve_extension_dir()), "Extension folder path copied.")

    def _open_ext_folder(self) -> None:
        folder = jarvis_ext_bridge.resolve_extension_dir()
        if not folder.is_dir():
            self._set_status(f"Extension folder not found: {folder}", ok=False)
            return
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", str(folder)])

    def _copy_chrome_ext_url(self) -> None:
        self._copy_to_clipboard("chrome://extensions", "Copied chrome://extensions — paste into Chrome's address bar.")

    def _copy_ext_token(self) -> None:
        tok, _ = jarvis_ext_bridge.get_or_create_bridge_token()
        self._copy_to_clipboard(tok, "Pairing token copied — paste into Jarvis DOM Bridge popup and click Save.")

    def _toggle_ext_token(self) -> None:
        self._ext_token_visible = not self._ext_token_visible
        self._load_general()

    def _regenerate_ext_token(self) -> None:
        if not messagebox.askyesno(
            "Regenerate Pairing Token",
            "Generate a new Chrome extension pairing token? Any currently paired Chrome extension will disconnect until you paste the new token.",
            parent=self.win,
        ):
            return
        tok, _ = jarvis_ext_bridge.rotate_bridge_token()
        dj = _get_dj()
        ext = getattr(dj, "EXT_BRIDGE", None) if dj is not None else None
        if ext is not None and hasattr(ext, "set_token"):
            ext.set_token(tok)
        self._load_general()
        self._copy_to_clipboard(tok, "New pairing token generated & copied. Paste it into the extension popup and click Save.")

    def _install_native_autopair(self) -> None:
        res = jarvis_native_host.install_native_host(self._ext_id_var.get())
        if res.get("ok"):
            self._load_general()
            self._set_status("Zero-copy auto-pair installed! Reload Jarvis DOM Bridge in chrome://extensions.", ok=True)
        else:
            self._set_status(str(res.get("error") or "Failed to install auto-pair."), ok=False)

    def _open_wizard(self) -> None:
        import jarvis_onboarding
        jarvis_onboarding.show_onboarding_wizard(parent=self.win, on_finish=self._load_general)

    def _stop_active_task(self) -> None:
        dj = _get_dj()
        if dj is not None and hasattr(dj, "stop_active_task"):
            res = dj.stop_active_task()
            if res.get("stopped_goal") or res.get("stopped_watch"):
                self._set_status("Active task stopped.", ok=True)
            else:
                self._set_status("No active goal or chat watch running.", ok=True)
        else:
            self._set_status("No active task running.", ok=True)
        if self.overlay is not None:
            self.overlay.draw(self.overlay.session.state if self.overlay.session else "")
        self._load_general()

    def _apply_muted(self) -> None:
        muted = bool(self._muted_var.get())
        jarvis_state.STATE.update_ui_prefs(muted=muted)
        if self.overlay is not None:
            self.overlay.muted = muted
            if self.overlay.session:
                self.overlay.session.set_muted(muted)
            self.overlay.draw(self.overlay.session.state if self.overlay.session else "")
        self._set_status("Voice replies muted." if muted else "Voice replies unmuted.", ok=True)

    def _open_keys(self) -> None:
        if self.overlay is not None and hasattr(self.overlay, "_open_key_setup"):
            self.overlay._open_key_setup()
        else:
            jarvis_config.show_api_key_setup_dialog(parent=self.win, force=True)

    def _open_state_folder(self) -> None:
        folder = (jarvis_state.STATE.path() or jarvis_state.default_state_path()).parent
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", str(folder)])

    def _reset_everything(self) -> None:
        if not messagebox.askyesno(
            "Confirm Full Reset",
            "Erase ALL saved style settings, preferences, 24h activity, behavior stats, monitor rules, cached routes, and chat-watch memory?\n\nYour API keys will NOT be deleted.",
            parent=self.win,
        ):
            return
        jarvis_state.STATE.reset_all()
        mon = self._get_monitor()
        if mon is not None:
            mon.remove_rule(None)
        dj = _get_dj()
        if dj is not None:
            if hasattr(dj, "nav"):
                dj.nav.ROUTES.clear()
            if hasattr(dj, "_WATCH_MEMORY") and hasattr(dj, "_WATCH_LOCK"):
                with dj._WATCH_LOCK:
                    dj._WATCH_MEMORY.clear()
            if hasattr(dj, "stop_active_task"):
                dj.stop_active_task()
            jarvis_state.STATE.clear_behaviors()
        _notify_live_style_update()
        self._load_style()
        self._load_prefs()
        self._get_file_index().set_allowed_folders(None, notify=False)
        if self._get_file_index().is_enabled():
            self._get_file_index().clear_index()
        self._load_files()
        self._load_activity()
        self._load_monitor()
        self._load_general()
        self._set_status("All memory and saved state cleared.", ok=True)


def open_settings_window(parent: tk.Misc | None = None, overlay=None) -> JarvisSettingsWindow:
    """Open or focus the singleton Settings & Memory window."""
    global _ACTIVE_WIN
    if _ACTIVE_WIN is not None:
        try:
            if _ACTIVE_WIN.win.winfo_exists():
                _ACTIVE_WIN.overlay = overlay or _ACTIVE_WIN.overlay
                _ACTIVE_WIN.focus()
                return _ACTIVE_WIN
        except tk.TclError:
            _ACTIVE_WIN = None
    _ACTIVE_WIN = JarvisSettingsWindow(parent=parent, overlay=overlay)
    return _ACTIVE_WIN


if __name__ == "__main__":
    w = open_settings_window()
    w.win.mainloop()

