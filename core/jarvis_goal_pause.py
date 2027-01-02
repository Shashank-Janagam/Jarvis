"""Automatic goal pause/resume when the user moves the mouse or interacts during Drive mode.

Prevents Jarvis from fighting the user's cursor/keyboard while letting the task resume cleanly
on request (voice 'resume'/'continue', Resume menu button, or resume_goal tool) with a fresh scan.
Double-tap Esc still cancels and forgets everything permanently.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import math
import os
import re
import threading
import time

GOAL_PAUSED = threading.Event()
GOAL_RESUME_EVENT = threading.Event()
GOAL_RESUME_EVENT.set()

_LOCK = threading.Lock()
_PAUSE_REASON = ""
_AGENT_GRACE_UNTIL = 0.0
_AGENT_LAST_TICK: int | None = None
_AGENT_CURSOR: tuple[int, int] | None = None

DEFAULT_CURSOR_THRESHOLD_PX = 28.0
DEFAULT_INPUT_GRACE_MS = 350

_RESUME_RE = re.compile(
    r"^(?:(?:please|ok|okay|hey|jarvis|now)\s+)*"
    r"(?:resume|continue|carry\s+on|go\s+ahead|proceed|keep\s+going)"
    r"(?:"
    r"(?:\s+(?:with|the|this|that|it|now|please|bro|mawa|task|goal|chey|cheyyi|cheyi|from\s+here))*\s*[.!?]*"
    r"|\s+(?:(?:with|the|this|that)\s+)*(?:task|goal)\b.*"
    r"|\s+(?:and|then)\b.*"
    r")$",
    re.IGNORECASE,
)
_RESUME_NEG_RE = re.compile(
    r"\b(?:don'?t|do\s+not|never|not|stop|cancel)\s+(?:resume|continue|proceed|keep\s+going)\b",
    re.IGNORECASE,
)
_RESUME_PREFIX_RE = re.compile(
    r"^(?:(?:please|ok|okay|hey|jarvis|now)\s+)*"
    r"(?:resume|continue|carry\s+on|go\s+ahead|proceed|keep\s+going)"
    r"(?:\s+(?:with|the|this|that|it|now|please|bro|mawa|task|goal|chey|cheyyi|cheyi|from\s+here|and|then))*\s*",
    re.IGNORECASE,
)


def is_resume_utterance(text: str) -> bool:
    s = " ".join(str(text or "").strip().split())
    if not s or len(s) > 140:
        return False
    if _RESUME_NEG_RE.search(s):
        return False
    return bool(_RESUME_RE.match(s))


def extract_resume_followup(text: str) -> str:
    """Return any extra instruction after a resume verb (e.g. 'continue the task select seats yourself')."""
    s = " ".join(str(text or "").strip().split())
    if not is_resume_utterance(s):
        return ""
    rest = _RESUME_PREFIX_RE.sub("", s).strip(" ,.;:-!?")
    return rest if len(re.sub(r"[^a-z0-9]+", "", rest.lower())) >= 3 else ""


def is_paused() -> bool:
    return GOAL_PAUSED.is_set()


def get_pause_reason() -> str:
    with _LOCK:
        return _PAUSE_REASON if GOAL_PAUSED.is_set() else ""


def _read_cursor_pos() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    try:
        pt = wt.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return None


def _read_last_input_tick() -> int | None:
    if os.name != "nt":
        return None
    try:
        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return int(info.dwTime) & 0xFFFFFFFF
    except Exception:
        pass
    return None


def snapshot_user_baseline() -> tuple[tuple[int, int] | None, int | None]:
    return (_read_cursor_pos(), _read_last_input_tick())


def mark_agent_input(grace_ms: int = DEFAULT_INPUT_GRACE_MS) -> tuple[tuple[int, int] | None, int | None]:
    """Record that Jarvis itself just injected mouse/keyboard input so it never self-pauses."""
    global _AGENT_GRACE_UNTIL, _AGENT_LAST_TICK, _AGENT_CURSOR
    cur = _read_cursor_pos()
    tick = _read_last_input_tick()
    with _LOCK:
        _AGENT_GRACE_UNTIL = time.monotonic() + max(0.05, float(grace_ms) / 1000.0)
        _AGENT_LAST_TICK = tick
        _AGENT_CURSOR = cur
    return (cur, tick)


def is_auto_pause_enabled() -> bool:
    return os.getenv("JARVIS_AUTO_PAUSE_ON_INPUT", "1").strip().lower() not in ("0", "false", "no", "off")


def detect_user_interference(
    base_cursor: tuple[int, int] | None,
    base_tick: int | None,
    *,
    threshold_px: float = DEFAULT_CURSOR_THRESHOLD_PX,
    grace_ms: int = DEFAULT_INPUT_GRACE_MS,
    now_mono: float | None = None,
    cur_cursor: tuple[int, int] | None = None,
    cur_tick: int | None = None,
) -> str:
    """Return a short human reason if the user moved the mouse or pressed input, else ''."""
    if not is_auto_pause_enabled():
        return ""
    now = time.monotonic() if now_mono is None else float(now_mono)
    with _LOCK:
        grace_until = _AGENT_GRACE_UNTIL
    if now < grace_until:
        return ""
    c_now = _read_cursor_pos() if cur_cursor is None else cur_cursor
    if base_cursor is not None and c_now is not None:
        dist = math.hypot(c_now[0] - base_cursor[0], c_now[1] - base_cursor[1])
        if dist >= float(threshold_px):
            return "you moved the mouse"
    t_now = _read_last_input_tick() if cur_tick is None else cur_tick
    if base_tick is not None and t_now is not None:
        delta_ms = (int(t_now) - int(base_tick)) & 0xFFFFFFFF
        # Ignore wraparound noise (> 24h) and tiny grace windows right after agent input.
        if int(grace_ms) < delta_ms < 86_400_000:
            return "you used the mouse or keyboard"
    return ""


def pause_goal(reason: str = "you disturbed the screen", *, emit_notice=None) -> dict:
    global _PAUSE_REASON
    clean_r = str(reason or "user input detected").strip()
    already = GOAL_PAUSED.is_set()
    with _LOCK:
        _PAUSE_REASON = clean_r
    GOAL_RESUME_EVENT.clear()
    GOAL_PAUSED.set()
    if not already:
        msg = f"Goal paused ({clean_r}). Say 'resume' to continue or Esc×2 to cancel."
        print(f"\n[GOAL PAUSED] {msg}", flush=True)
        if callable(emit_notice):
            try:
                emit_notice(msg)
            except Exception:
                pass
    return {"ok": True, "paused": True, "reason": clean_r}


def resume_goal(*, emit_notice=None) -> dict:
    global _PAUSE_REASON
    if not GOAL_PAUSED.is_set():
        return {"ok": False, "resumed": False, "error": "No paused goal to resume."}
    with _LOCK:
        _PAUSE_REASON = ""
    mark_agent_input(450)
    GOAL_PAUSED.clear()
    GOAL_RESUME_EVENT.set()
    msg = "Resuming task..."
    print(f"\n[GOAL RESUMED] Re-scanning screen and continuing task.", flush=True)
    if callable(emit_notice):
        try:
            emit_notice(msg)
        except Exception:
            pass
    return {"ok": True, "resumed": True}


def clear_pause_state() -> None:
    """Clear pause flag and wake any waiting planner thread (used on cancel/exit/goal completion)."""
    global _PAUSE_REASON
    with _LOCK:
        _PAUSE_REASON = ""
    GOAL_PAUSED.clear()
    GOAL_RESUME_EVENT.set()


def wait_while_paused(cancel_ev: threading.Event, exit_ev: threading.Event, poll_s: float = 0.25) -> bool:
    """Block until resumed (returns True) or cancelled/exiting (returns False)."""
    while GOAL_PAUSED.is_set():
        if cancel_ev.is_set() or exit_ev.is_set():
            clear_pause_state()
            return False
        GOAL_RESUME_EVENT.wait(timeout=max(0.05, float(poll_s)))
    return not (cancel_ev.is_set() or exit_ev.is_set())
