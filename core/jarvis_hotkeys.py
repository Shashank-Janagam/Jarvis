"""Global Windows summon / push-to-talk hotkey manager and optional offline wake-word matcher.

Uses Win32 RegisterHotKey on a dedicated daemon thread (zero third-party dependencies).
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import os
import re
import sys
import threading
import time

VK_ESCAPE = 0x1B
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTUP = 0x0010
_MOD_VKS = (0xA2, 0xA3, 0xA4, 0xA5, 0xA0, 0xA1, 0x5B, 0x5C, 0x11, 0x12, 0x10)


class DoubleTapDetector:
    """Pure timing state machine that fires on two distinct key taps within window_s."""

    def __init__(self, window_s: float = 0.55, debounce_s: float = 0.05, cooldown_s: float = 0.8) -> None:
        self.window_s = max(0.15, float(window_s))
        self.debounce_s = max(0.0, float(debounce_s))
        self.cooldown_s = max(0.1, float(cooldown_s))
        self._last_tap = -10.0
        self._last_fire = -10.0

    def record_press(self, now: float) -> bool:
        if (now - self._last_fire) < self.cooldown_s:
            return False
        gap = now - self._last_tap
        if 0.0 <= gap < self.debounce_s:
            return False
        if self.debounce_s <= gap <= self.window_s:
            self._last_tap = -10.0
            self._last_fire = now
            return True
        self._last_tap = now
        return False


def release_stuck_keys() -> list[int]:
    """Release any modifier keys or mouse buttons currently stuck down (Windows-only, safe no-op elsewhere)."""
    released: list[int] = []
    if sys.platform != "win32":
        return released
    try:
        u32 = ctypes.windll.user32
        for vk in _MOD_VKS:
            if u32.GetAsyncKeyState(vk) & 0x8000:
                u32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
                released.append(vk)
        if u32.GetAsyncKeyState(0x01) & 0x8000:
            u32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            released.append(0x01)
        if u32.GetAsyncKeyState(0x02) & 0x8000:
            u32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            released.append(0x02)
    except Exception:
        pass
    return released


class DoubleEscKillSwitch:
    """Non-blocking global double-tap Esc detector (never swallows normal single Esc presses)."""

    def __init__(self, on_trigger, *, window_s: float = 0.55, poll_s: float = 0.02) -> None:
        self._on_trigger = on_trigger
        self._detector = DoubleTapDetector(window_s=window_s)
        self._poll_s = max(0.01, min(0.1, float(poll_s)))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="jarvis-double-esc")
            self._thread.start()
        print("[KILL] Double-tap Esc emergency stop active.", flush=True)
        return True

    def stop(self) -> None:
        with self._lock:
            th = self._thread
            self._stop.set()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.0)
        with self._lock:
            if self._thread is th:
                self._thread = None

    def _run(self) -> None:
        u32 = ctypes.windll.user32
        was_down = bool(u32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
        while not self._stop.is_set():
            try:
                is_down = bool(u32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
                if is_down and not was_down:
                    if self._detector.record_press(time.monotonic()):
                        try:
                            self._on_trigger()
                        except Exception:
                            pass
                was_down = is_down
            except Exception:
                pass
            self._stop.wait(self._poll_s)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_VK_MAP = {
    "space": 0x20,
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
}


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse strings like 'Ctrl+Alt+J', 'Win+J', or 'Ctrl+Shift+Space' into (modifiers, vk)."""
    raw = str(spec or "").strip().lower()
    if not raw:
        return None
    parts = [p.strip() for p in re.split(r"[+\-\s]+", raw) if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p in ("win", "windows", "super", "meta"):
            mods |= MOD_WIN
        elif p in _VK_MAP and vk == 0:
            vk = _VK_MAP[p]
        else:
            return None
    if vk == 0 or mods == MOD_NOREPEAT:
        return None
    return mods, vk


def match_wake_word(text: str, wake_words: tuple[str, ...] = ("hey jarvis", "ok jarvis", "jarvis")) -> tuple[bool, str]:
    """Return (matched, trailing_command) when an offline Vosk partial transcript contains a wake word."""
    s = " ".join(str(text or "").strip().lower().split())
    if not s:
        return False, ""
    for w in wake_words:
        pat = rf"^(?:{re.escape(w)})[\s,.:!?-]*(.*)$"
        m = re.match(pat, s)
        if m:
            return True, m.group(1).strip()
        m_mid = re.search(rf"\b{re.escape(w)}\b[\s,.:!?-]*(.*)$", s)
        if m_mid:
            return True, m_mid.group(1).strip()
    return False, ""


def is_wake_word_enabled() -> bool:
    return os.getenv("JARVIS_WAKE_WORD", "0").strip().lower() in ("1", "true", "yes", "on")


class GlobalHotkeyManager:
    """Register global Windows hotkeys (e.g. toggle mic, summon input pill) without blocking UI."""

    def __init__(self, on_toggle_mic=None, on_summon_input=None, on_toggle_pause=None) -> None:
        self._on_toggle_mic = on_toggle_mic
        self._on_summon_input = on_summon_input
        self._on_toggle_pause = on_toggle_pause
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._lock = threading.Lock()
        self.registered: dict[str, str] = {}

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            ready = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True, name="jarvis-hotkeys")
            self._thread.start()
        return ready.wait(timeout=1.5)

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            tid = self._tid
            th = self._thread
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.0)

    def _run(self, ready: threading.Event) -> None:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        tid = int(k32.GetCurrentThreadId())
        with self._lock:
            self._tid = tid
        id_map: dict[int, tuple[str, object]] = {}
        try:
            mic_specs = [os.getenv("JARVIS_SUMMON_HOTKEY", "Ctrl+Space").strip(), "Ctrl+Alt+J", "Ctrl+Shift+J"]
            if self._on_toggle_mic is not None:
                for spec in mic_specs:
                    parsed = parse_hotkey(spec)
                    if parsed and u32.RegisterHotKey(None, 1, parsed[0], parsed[1]):
                        id_map[1] = (spec, self._on_toggle_mic)
                        self.registered["toggle_mic"] = spec
                        break
            inp_specs = [os.getenv("JARVIS_INPUT_HOTKEY", "Ctrl+Alt+Space").strip(), "Ctrl+Shift+Space"]
            if self._on_summon_input is not None:
                for spec in inp_specs:
                    parsed = parse_hotkey(spec)
                    if parsed and u32.RegisterHotKey(None, 2, parsed[0], parsed[1]):
                        id_map[2] = (spec, self._on_summon_input)
                        self.registered["summon_input"] = spec
                        break
            pause_specs = [os.getenv("JARVIS_PAUSE_HOTKEY", "Alt+Space").strip(), "Ctrl+Alt+P"]
            if self._on_toggle_pause is not None:
                for spec in pause_specs:
                    parsed = parse_hotkey(spec)
                    if parsed and u32.RegisterHotKey(None, 3, parsed[0], parsed[1]):
                        id_map[3] = (spec, self._on_toggle_pause)
                        self.registered["toggle_pause"] = spec
                        break
                else:
                    print(f"[HOTKEY] Could not register pause/resume hotkey ({', '.join(pause_specs)} — already in use?).", flush=True)
        finally:
            ready.set()

        if self.registered:
            desc = ", ".join(f"{k}={v}" for k, v in self.registered.items())
            print(f"[HOTKEY] Registered global hotkey(s): {desc}", flush=True)
        if not id_map:
            return
        msg = wt.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    entry = id_map.get(int(msg.wParam))
                    if entry is not None:
                        try:
                            entry[1]()
                        except Exception:
                            pass
        finally:
            for hk_id in list(id_map.keys()):
                try:
                    u32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            with self._lock:
                self._tid = 0
                self.registered.clear()
