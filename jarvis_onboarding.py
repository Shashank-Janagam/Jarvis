"""First-run 3-step onboarding wizard for Desktop Jarvis (API Keys -> Folders -> Chrome Auto-Pair)."""
from __future__ import annotations

import os
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox

import jarvis_config
import jarvis_ext_bridge
import jarvis_file_index
import jarvis_native_host
import jarvis_state
import jarvis_theme as theme
from jarvis_theme import px

BG = theme.BG
FIELD = theme.FIELD
LINE = theme.LINE
TEXT = theme.TEXT
MUTED = theme.MUTED
BLUE = theme.BLUE
LINK = theme.LINK


def needs_onboarding() -> bool:
    prefs = jarvis_state.STATE.get_ui_prefs()
    return not bool(prefs.get("onboarding_done"))


def _btn(parent, text: str, cmd, primary: bool = False):
    bg = BLUE if primary else theme.HOVER
    fg = "#ffffff" if primary else TEXT
    return tk.Button(
        parent,
        text=text,
        command=cmd,
        bg=bg,
        fg=fg,
        activebackground="#6079d7" if primary else LINE,
        activeforeground=fg,
        relief="flat",
        bd=0,
        cursor="hand2",
        font=("Segoe UI Semibold", -px(12)),
        padx=px(14),
        pady=px(7),
    )


class OnboardingWizard:
    """Guided step-by-step setup so first-time users and friends can configure Jarvis in under 2 minutes."""

    def __init__(self, parent: tk.Misc | None = None, on_finish=None) -> None:
        self._owns_root = parent is None
        self.win = tk.Tk() if parent is None else tk.Toplevel(parent)
        self.win.title("Jarvis Setup Wizard")
        self.win.configure(bg=BG)
        self.win.geometry(f"{px(600)}x{px(470)}")
        self.win.resizable(False, False)
        self._on_finish = on_finish
        self._step = 0
        self._folders = list(jarvis_state.STATE.get_allowed_folders() or jarvis_file_index.default_allowed_folders())

        self._header = tk.Label(self.win, text="", bg=BG, fg=TEXT, font=("Segoe UI Semibold", -px(20)), anchor="w")
        self._header.pack(fill="x", padx=px(26), pady=(px(22), px(4)))
        self._sub = tk.Label(self.win, text="", bg=BG, fg=MUTED, font=("Segoe UI", -px(12)), anchor="w")
        self._sub.pack(fill="x", padx=px(26), pady=(0, px(16)))

        self._body = tk.Frame(self.win, bg=BG)
        self._body.pack(fill="both", expand=True, padx=px(26))

        self._status = tk.Label(self.win, text="", bg=BG, fg=LINK, font=("Segoe UI", -px(12)), anchor="w")
        self._status.pack(fill="x", padx=px(26), pady=(px(6), px(4)))

        nav = tk.Frame(self.win, bg=BG)
        nav.pack(fill="x", padx=px(26), pady=(px(8), px(20)))
        self._back_btn = _btn(nav, "Back", self._prev)
        self._back_btn.pack(side="left")
        _btn(nav, "Skip", self._finish).pack(side="left", padx=(px(8), 0))
        self._next_btn = _btn(nav, "Next", self._next, primary=True)
        self._next_btn.pack(side="right")

        self._render_step()

    def _clear_body(self) -> None:
        for child in self._body.winfo_children():
            child.destroy()

    def _render_step(self) -> None:
        self._clear_body()
        self._back_btn.configure(state="normal" if self._step > 0 else "disabled")
        self._next_btn.configure(text="Finish" if self._step == 2 else "Next")
        if self._step == 0:
            self._header.configure(text="Step 1 of 3 — Gemini API Keys")
            self._sub.configure(text="Add at least one Gemini API key so voice, planner, and Decisions work.")
            keys = jarvis_config.load_gemini_keys()
            msg = f"Detected {len(keys)} configured API key(s)." if keys else "No API key detected yet — click below to add one."
            tk.Label(self._body, text=msg, bg=BG, fg=TEXT, font=("Segoe UI", -px(13)), anchor="w").pack(fill="x", pady=(px(10), px(14)))
            _btn(self._body, "Configure API Keys...", self._open_keys, primary=True).pack(anchor="w")
            tk.Label(
                self._body,
                text="Tip: Separate-project keys reduce rate limits. Keys stay local in your .env file.",
                bg=BG, fg=MUTED, font=("Segoe UI", -px(12)), anchor="w", wraplength=px(540), justify="left",
            ).pack(fill="x", pady=(px(18), 0))
        elif self._step == 1:
            self._header.configure(text="Step 2 of 3 — Allowed File Folders")
            self._sub.configure(text="Jarvis only indexes and shares non-sensitive files inside folders you allow.")
            self._folder_list = tk.Listbox(
                self._body, bg=FIELD, fg=TEXT, selectbackground=BLUE, relief="flat", bd=0, height=7,
                font=("Consolas", -px(12)),
            )
            self._folder_list.pack(fill="x", pady=(px(4), px(10)))
            for f in self._folders:
                self._folder_list.insert("end", f)
            row = tk.Frame(self._body, bg=BG)
            row.pack(fill="x")
            _btn(row, "Add Folder...", self._add_folder).pack(side="left")
            _btn(row, "Remove Selected", self._remove_folder).pack(side="left", padx=(px(8), 0))
        else:
            self._header.configure(text="Step 3 of 3 — Link Chrome Extension")
            self._sub.configure(text="Install Jarvis DOM Bridge once for ultra-fast browser control & background ad-skip.")
            ext_dir = jarvis_ext_bridge.resolve_extension_dir()
            tk.Label(self._body, text="1. Extension folder (extracted automatically):", bg=BG, fg=TEXT, font=("Segoe UI Semibold", -px(12)), anchor="w").pack(fill="x")
            tk.Label(self._body, text=str(ext_dir), bg=BG, fg=MUTED, font=("Consolas", -px(11)), anchor="w", wraplength=px(540), justify="left").pack(fill="x", pady=(px(2), px(6)))
            r1 = tk.Frame(self._body, bg=BG)
            r1.pack(fill="x", pady=(0, px(12)))
            _btn(r1, "Open Folder", lambda: self._open_folder(ext_dir)).pack(side="left")
            _btn(r1, "Copy chrome://extensions", lambda: self._copy("chrome://extensions", "Copied chrome://extensions.")).pack(side="left", padx=(px(8), 0))
            _btn(r1, "Copy Token (Manual)", self._copy_token).pack(side="left", padx=(px(8), 0))

            tk.Label(
                self._body,
                text="2. After 'Load unpacked' in Chrome, paste the 32-char Extension ID below for zero-copy auto-pairing:",
                bg=BG, fg=TEXT, font=("Segoe UI Semibold", -px(12)), anchor="w", wraplength=px(540), justify="left",
            ).pack(fill="x", pady=(px(2), px(6)))
            r2 = tk.Frame(self._body, bg=BG)
            r2.pack(fill="x")
            st = jarvis_native_host.get_native_host_status()
            self._ext_id_var = tk.StringVar(value=st.get("extension_id") or "")
            tk.Entry(r2, textvariable=self._ext_id_var, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief="flat", font=("Consolas", -px(12))).pack(side="left", fill="x", expand=True, ipady=px(6))
            _btn(r2, "Install Auto-Pair", self._install_autopair, primary=True).pack(side="left", padx=(px(8), 0))
            if st.get("installed"):
                self._status.configure(text=f"Auto-pair already installed for {st.get('extension_id') or 'Chrome'}.", fg=LINK)

    def _open_keys(self) -> None:
        jarvis_config.show_api_key_setup_dialog(parent=self.win, force=True)
        self._render_step()

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self.win, title="Allow Folder for Jarvis")
        if chosen and chosen not in self._folders:
            self._folders.append(chosen)
            self._folder_list.insert("end", chosen)

    def _remove_folder(self) -> None:
        sel = self._folder_list.curselection()
        if not sel:
            return
        idx = sel[0]
        self._folder_list.delete(idx)
        del self._folders[idx]

    def _open_folder(self, folder) -> None:
        if not folder.is_dir():
            self._status.configure(text=f"Folder not found: {folder}", fg=theme.DANGER)
            return
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception:
            subprocess.Popen(["explorer", str(folder)])

    def _copy(self, text: str, ok_msg: str) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(text)
        self.win.update_idletasks()
        self._status.configure(text=ok_msg, fg=LINK)

    def _copy_token(self) -> None:
        tok, _ = jarvis_ext_bridge.get_or_create_bridge_token()
        self._copy(tok, "Pairing token copied — paste once in Jarvis DOM Bridge popup.")

    def _install_autopair(self) -> None:
        res = jarvis_native_host.install_native_host(self._ext_id_var.get())
        if res.get("ok"):
            self._status.configure(text="Zero-copy auto-pair installed! Reload the extension in Chrome to connect.", fg=LINK)
        else:
            messagebox.showerror("Auto-Pair Error", str(res.get("error") or "Failed"), parent=self.win)

    def _prev(self) -> None:
        if self._step > 0:
            self._step -= 1
            self._render_step()

    def _next(self) -> None:
        if self._step == 1:
            jarvis_state.STATE.set_allowed_folders(self._folders)
            if jarvis_file_index.INDEX.is_enabled():
                jarvis_file_index.INDEX.set_allowed_folders(self._folders)
        if self._step < 2:
            self._step += 1
            self._render_step()
        else:
            self._finish()

    def _finish(self) -> None:
        jarvis_state.STATE.update_ui_prefs(onboarding_done=True)
        cb = self._on_finish
        try:
            self.win.destroy()
        except Exception:
            pass
        if cb:
            cb()

    def run(self) -> None:
        if self._owns_root:
            self.win.mainloop()


def show_onboarding_wizard(parent: tk.Misc | None = None, on_finish=None) -> OnboardingWizard:
    wiz = OnboardingWizard(parent=parent, on_finish=on_finish)
    if parent is None:
        wiz.run()
    return wiz
