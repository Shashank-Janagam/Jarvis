"""Deliver file browser commands to the Jarvis UI thread (or a standalone CLI window)."""
from __future__ import annotations

import threading
import tkinter as tk

from hologram_view import HologramFileView


class _HologramHost:
    def __init__(self):
        self.root = None
        self.overlay = None
        self.view = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread = None

    def attach(self, overlay):
        self.overlay = overlay
        self.root = overlay.root
        self._ready.set()

    def _standalone(self):
        try:
            root = tk.Tk()
            root.withdraw()
            self.root = root
            self._ready.set()
            root.mainloop()
        finally:
            self.root = self.view = None
            self._ready.set()

    def show(self, payload, dj):
        if self.root is None:
            with self._lock:
                if not self._thread or not self._thread.is_alive():
                    self._ready.clear()
                    self._thread = threading.Thread(target=self._standalone, daemon=True)
                    self._thread.start()
            if not self._ready.wait(4) or self.root is None:
                return False

        def present():
            if self.view is None:
                self.view = HologramFileView(self.root, self.overlay)
            self.view.dj = dj
            self.view.show_payload(payload)

        self.root.after(0, present)
        return True

    def navigate(self, action, **kwargs):
        if self.root is None or self.view is None or not self.view.visible:
            return False
        self.root.after(0, lambda: self.view.show_payload(dict(action=action, **kwargs)))
        return True


_HOST = _HologramHost()


def attach_overlay(overlay):
    _HOST.attach(overlay)


def show_hologram(payload, dj=None):
    return _HOST.show(payload, dj)


def step_hologram(delta):
    return _HOST.navigate("step", delta=delta)


def focus_hologram(index_1):
    return _HOST.navigate("focus", index=index_1)


def close_hologram():
    return _HOST.navigate("close")
