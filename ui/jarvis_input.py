"""Seamless borderless inline text entry seated inside Jarvis's 'Talk or type' pill."""
from __future__ import annotations

import tkinter as tk
from typing import Callable

PILL_BG = "#403f3f"
PILL_FG = "#f5f5f5"
PILL_PLACEHOLDER = "#d0d0d4"


class InlinePillInput:
    """Borderless tk.Entry positioned directly over the 'Talk or type' text area of the session pill."""

    def __init__(
        self,
        parent: tk.Misc,
        on_submit: Callable[[str], None],
        on_close: Callable[[], None] | None = None,
        on_change: Callable[[bool], None] | None = None,
    ) -> None:
        self.parent = parent
        self.on_submit = on_submit
        self.on_close = on_close
        self.on_change = on_change
        self._win: tk.Toplevel | None = None
        self._entry: tk.Entry | None = None
        self._placeholder_active = False
        self._has_text = False
        self._history: list[str] = []
        self._hist_idx = -1
        self._hist_draft = ""
        self._suppress_focus_out = False

    def is_open(self) -> bool:
        return self._win is not None

    def has_text(self) -> bool:
        return self._has_text

    def _raw_text(self) -> str:
        if self._entry is None or self._placeholder_active:
            return ""
        return self._entry.get().strip()

    def _notify_change(self) -> None:
        now_has = bool(self._raw_text())
        if now_has != self._has_text:
            self._has_text = now_has
            if callable(self.on_change):
                try:
                    self.on_change(now_has)
                except Exception:
                    pass

    def _show_placeholder(self) -> None:
        if self._entry is None:
            return
        self._placeholder_active = True
        self._entry.delete(0, "end")
        self._entry.insert(0, "Talk or type")
        self._entry.configure(fg=PILL_PLACEHOLDER)
        try:
            self._entry.icursor(0)
        except Exception:
            pass
        self._notify_change()

    def _clear_placeholder(self) -> None:
        if self._entry is None or not self._placeholder_active:
            return
        self._placeholder_active = False
        self._entry.delete(0, "end")
        self._entry.configure(fg=PILL_FG)

    def reposition(self, x: int, y: int, width: int, height: int) -> None:
        if self._win is None:
            return
        try:
            self._win.geometry(f"{int(width)}x{int(height)}+{int(x)}+{int(y)}")
            if self._entry is not None:
                self._entry.place(x=0, y=0, width=int(width), height=int(height))
        except Exception:
            pass

    def open(self, x: int, y: int, width: int, height: int) -> None:
        if self._win is not None:
            self.reposition(x, y, width, height)
            self.focus()
            return
        win = self._win = tk.Toplevel(self.parent)
        win.title("Jarvis Input")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=PILL_BG)
        win.geometry(f"{int(width)}x{int(height)}+{int(x)}+{int(y)}")

        entry = self._entry = tk.Entry(
            win,
            bg=PILL_BG,
            fg=PILL_FG,
            insertbackground="#ffffff",
            insertwidth=2,
            selectbackground="#63636b",
            selectforeground="#ffffff",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=("Segoe UI", -19),
        )
        entry.place(x=0, y=0, width=int(width), height=int(height))

        entry.bind("<FocusOut>", self._on_focus_out)
        entry.bind("<KeyPress>", self._on_key_press)
        entry.bind("<KeyRelease>", lambda e: self._notify_change())
        entry.bind("<<Paste>>", lambda e: (self._clear_placeholder(), self.parent.after(10, self._notify_change)))
        entry.bind("<Return>", lambda e: (self.submit(), "break")[1])
        entry.bind("<Escape>", lambda e: (self.close(), "break")[1])
        entry.bind("<Up>", lambda e: (self._history_step(-1), "break")[1])
        entry.bind("<Down>", lambda e: (self._history_step(1), "break")[1])
        win.bind("<Escape>", lambda e: self.close())

        self._show_placeholder()
        self.focus()

    def focus(self) -> None:
        if self._win is None or self._entry is None:
            return
        try:
            self._win.lift()
            self._win.focus_force()
            self._entry.focus_set()
        except Exception:
            pass

    def close(self) -> None:
        win = self._win
        self._win = None
        self._entry = None
        self._placeholder_active = False
        self._has_text = False
        self._hist_idx = -1
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        if callable(self.on_close):
            try:
                self.on_close()
            except Exception:
                pass

    def _on_focus_out(self, _event) -> None:
        if self._suppress_focus_out:
            return
        if not self._raw_text():
            self.parent.after(80, lambda: self.close() if (self._win is not None and not self._raw_text() and self._entry is not None and self._entry.focus_get() is not self._entry) else None)

    def _on_key_press(self, event) -> None:
        if event.keysym in ("Return", "Escape", "Up", "Down", "Tab", "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R"):
            return
        if self._placeholder_active and ((event.char and event.char.isprintable()) or event.keysym in ("BackSpace", "Delete")):
            self._clear_placeholder()

    def _history_step(self, delta: int) -> None:
        if not self._history or self._entry is None:
            return
        if self._hist_idx == -1:
            if delta >= 0:
                return
            self._hist_draft = self._raw_text()
            self._hist_idx = len(self._history) - 1
        else:
            nxt = self._hist_idx + delta
            if nxt >= len(self._history):
                self._hist_idx = -1
                self._clear_placeholder()
                self._entry.delete(0, "end")
                if self._hist_draft:
                    self._entry.insert(0, self._hist_draft)
                else:
                    self._show_placeholder()
                self._notify_change()
                return
            self._hist_idx = max(0, nxt)
        self._clear_placeholder()
        self._entry.delete(0, "end")
        self._entry.insert(0, self._history[self._hist_idx])
        self._entry.icursor("end")
        self._notify_change()

    def submit(self) -> bool:
        text = self._raw_text()
        if not text:
            self.focus()
            return False
        if not self._history or self._history[-1] != text:
            self._history.append(text)
            if len(self._history) > 30:
                del self._history[:-30]
        self._hist_idx = -1
        self._hist_draft = ""
        self._suppress_focus_out = True
        try:
            self.on_submit(text)
        finally:
            self._suppress_focus_out = False
        if self._entry is not None and self._win is not None:
            self._show_placeholder()
            self.focus()
        return True
