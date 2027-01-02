"""Voice reminders, timers, and allowlisted daily routines scheduler.

Runs a lightweight 1s background tick (zero cloud cost when idle). Disabled on disk by default
so unit tests never touch the user's real %APPDATA% profile.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import threading
import time
from typing import Callable

import jarvis_config

ALLOWED_ROUTINE_ACTIONS = ("open_app", "notify", "summarize_notifications", "system_status", "apply_layout")
_DAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def default_routines_path() -> pathlib.Path:
    override = os.getenv("JARVIS_ROUTINES_PATH", "").strip()
    if override:
        return pathlib.Path(override)
    return jarvis_config.get_user_config_dir() / "routines.json"


def parse_reminder_when(when: str, now_ts: float | None = None) -> float | None:
    """Parse 'in 10m', 'in 30 seconds', '18:30', '6:30 pm', or ISO datetime into epoch seconds."""
    base_ts = time.time() if now_ts is None else float(now_ts)
    s = " ".join(str(when or "").strip().lower().split())
    if not s:
        return None
    m_rel = re.fullmatch(
        r"(?:in\s+)?(\d+(?:\.\d+)?)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)",
        s,
    )
    if m_rel:
        val = float(m_rel.group(1))
        unit = m_rel.group(2)[0]
        mult = 1.0 if unit == "s" else (60.0 if unit == "m" else 3600.0)
        return base_ts + max(1.0, val * mult)

    base_dt = dt.datetime.fromtimestamp(base_ts)
    m_time = re.fullmatch(r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", s)
    if m_time:
        hr = int(m_time.group(1))
        mn = int(m_time.group(2) or "0")
        ap = m_time.group(3)
        if mn > 59:
            return None
        if ap == "pm" and hr < 12:
            hr += 12
        elif ap == "am" and hr == 12:
            hr = 0
        if hr > 23:
            return None
        target = base_dt.replace(hour=hr, minute=mn, second=0, microsecond=0)
        if target.timestamp() <= base_ts + 1.0:
            target += dt.timedelta(days=1)
        return target.timestamp()

    try:
        parsed = dt.datetime.fromisoformat(s.replace("z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.timestamp()
        return parsed.timestamp()
    except ValueError:
        return None


def _parse_hhmm(raw: str) -> tuple[int, int] | None:
    s = str(raw or "").strip().lower()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*(am|pm)?", s)
    if not m:
        return None
    hr, mn, ap = int(m.group(1)), int(m.group(2)), m.group(3)
    if mn > 59:
        return None
    if ap == "pm" and hr < 12:
        hr += 12
    elif ap == "am" and hr == 12:
        hr = 0
    if hr > 23:
        return None
    return hr, mn


def _parse_days(raw: str | list[str] | None) -> list[int]:
    if not raw:
        return [0, 1, 2, 3, 4, 5, 6]
    tokens = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw).strip().lower())
    out: list[int] = []
    for tok in tokens:
        t = str(tok or "").strip().lower()[:3]
        if t in ("all", "eve", "dai"):
            return [0, 1, 2, 3, 4, 5, 6]
        if t == "wee":
            out.extend([0, 1, 2, 3, 4])
        elif t in _DAY_MAP and _DAY_MAP[t] not in out:
            out.append(_DAY_MAP[t])
    return sorted(out) or [0, 1, 2, 3, 4, 5, 6]


def _validate_steps(steps: list[str] | str) -> tuple[list[str], list[str]]:
    raw_list = steps if isinstance(steps, list) else [x.strip() for x in str(steps or "").split(";") if x.strip()]
    accepted: list[str] = []
    rejected: list[str] = []
    for st in raw_list[:8]:
        s = str(st or "").strip()
        if not s:
            continue
        verb = s.split(":", 1)[0].strip().lower()
        if verb in ALLOWED_ROUTINE_ACTIONS:
            accepted.append(s)
        else:
            rejected.append(s)
    return accepted, rejected


class RoutineScheduler:
    """Thread-safe persistent reminder & daily-routine scheduler."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._path: pathlib.Path | None = None
        self._reminders: list[dict] = []
        self._routines: list[dict] = []
        self._next_id = 1
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._on_reminder: Callable[[dict], None] | None = None
        self._on_routine: Callable[[dict], None] | None = None

    def set_callbacks(
        self,
        on_reminder: Callable[[dict], None] | None = None,
        on_routine: Callable[[dict], None] | None = None,
    ) -> None:
        with self._lock:
            self._on_reminder = on_reminder
            self._on_routine = on_routine

    def enable(self, path: pathlib.Path | str | None = None) -> None:
        target = pathlib.Path(path) if path is not None else default_routines_path()
        with self._lock:
            self._path = target
            self._enabled = True
            self._load_locked()

    def disable(self) -> None:
        self.stop()
        with self._lock:
            self._enabled = False
            self._path = None
            self._reminders = []
            self._routines = []
            self._next_id = 1

    def _load_locked(self) -> None:
        if not self._path or not self._path.is_file():
            self._reminders = []
            self._routines = []
            self._next_id = 1
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            self._reminders = []
            self._routines = []
            return
        if not isinstance(raw, dict):
            return
        self._reminders = [r for r in (raw.get("reminders") or []) if isinstance(r, dict)][:50]
        self._routines = [r for r in (raw.get("routines") or []) if isinstance(r, dict)][:30]
        max_id = max(
            [int(r.get("id") or 0) for r in self._reminders]
            + [int(r.get("id") or 0) for r in self._routines]
            + [0]
        )
        self._next_id = max_id + 1

    def _save_locked(self) -> None:
        if not self._enabled or not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"reminders": self._reminders, "routines": self._routines}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._path)
        except OSError:
            pass

    def add_reminder(self, text: str, when: str = "", delay_seconds: float | None = None) -> dict:
        msg = " ".join(str(text or "").strip().split())[:240]
        if not msg:
            return {"ok": False, "error": "Reminder message is required."}
        now_ts = time.time()
        due_ts = (now_ts + max(1.0, float(delay_seconds))) if delay_seconds is not None else parse_reminder_when(when, now_ts=now_ts)
        if due_ts is None:
            return {"ok": False, "error": f"Could not understand time {when!r}. Use e.g. 'in 10 minutes' or '18:30'."}
        with self._lock:
            if len(self._reminders) >= 50:
                self._reminders = [r for r in self._reminders if not r.get("done")][-40:]
            rec = {
                "id": self._next_id,
                "text": msg,
                "due_ts": round(due_ts, 2),
                "due_label": dt.datetime.fromtimestamp(due_ts).strftime("%Y-%m-%d %H:%M:%S"),
                "done": False,
                "created_ts": round(now_ts, 2),
            }
            self._next_id += 1
            self._reminders.append(rec)
            self._save_locked()
            return {"ok": True, "reminder": dict(rec)}

    def list_reminders(self, include_done: bool = False) -> dict:
        with self._lock:
            items = [dict(r) for r in self._reminders if include_done or not r.get("done")]
            items.sort(key=lambda r: float(r.get("due_ts") or 0.0))
            return {"ok": True, "reminders": items}

    def cancel_reminder(self, reminder_id: int | None = None) -> dict:
        with self._lock:
            before = len(self._reminders)
            if reminder_id is None:
                self._reminders = [r for r in self._reminders if r.get("done")]
            else:
                self._reminders = [r for r in self._reminders if int(r.get("id") or -1) != int(reminder_id)]
            removed = before - len(self._reminders)
            if removed:
                self._save_locked()
            return {"ok": True, "removed": removed}

    def add_routine(
        self,
        name: str,
        time_hhmm: str,
        steps: list[str] | str,
        days: str | list[str] | None = None,
    ) -> dict:
        nm = " ".join(str(name or "").strip().split())[:80]
        if not nm:
            return {"ok": False, "error": "Routine name is required."}
        hm = _parse_hhmm(time_hhmm)
        if hm is None:
            return {"ok": False, "error": f"Invalid time {time_hhmm!r}. Use HH:MM (e.g. '09:00' or '8:30 pm')."}
        accepted, rejected = _validate_steps(steps)
        if not accepted:
            return {
                "ok": False,
                "error": f"No valid safe actions provided. Allowed verbs: {', '.join(ALLOWED_ROUTINE_ACTIONS)}.",
                "rejected": rejected,
            }
        rec = {
            "id": 0,
            "name": nm,
            "hour": hm[0],
            "minute": hm[1],
            "time_label": f"{hm[0]:02d}:{hm[1]:02d}",
            "days": _parse_days(days),
            "steps": accepted,
            "enabled": True,
            "last_run_date": "",
        }
        with self._lock:
            rec["id"] = self._next_id
            self._next_id += 1
            self._routines.append(rec)
            self._save_locked()
        out = {"ok": True, "routine": dict(rec)}
        if rejected:
            out["rejected_steps"] = rejected
        return out

    def list_routines(self) -> dict:
        with self._lock:
            return {"ok": True, "routines": [dict(r) for r in self._routines]}

    def remove_routine(self, routine_ref: str | int) -> dict:
        raw = str(routine_ref or "").strip()
        with self._lock:
            before = len(self._routines)
            if raw.isdigit():
                self._routines = [r for r in self._routines if int(r.get("id") or -1) != int(raw)]
            else:
                low = raw.lower()
                self._routines = [r for r in self._routines if str(r.get("name") or "").lower() != low]
            removed = before - len(self._routines)
            if removed:
                self._save_locked()
            return {"ok": True, "removed": removed}

    def tick(self, now_ts: float | None = None) -> tuple[list[dict], list[dict]]:
        """Trigger due reminders and routines; safe to call directly from unit tests."""
        cur_ts = time.time() if now_ts is None else float(now_ts)
        now_dt = dt.datetime.fromtimestamp(cur_ts)
        today_str = now_dt.strftime("%Y-%m-%d")
        due_rem: list[dict] = []
        due_rt: list[dict] = []
        cb_rem = cb_rt = None
        dirty = False

        with self._lock:
            for r in self._reminders:
                if not r.get("done") and float(r.get("due_ts") or 0.0) <= cur_ts:
                    r["done"] = True
                    due_rem.append(dict(r))
                    dirty = True
            for rt in self._routines:
                if not rt.get("enabled", True):
                    continue
                if rt.get("last_run_date") == today_str:
                    continue
                if now_dt.weekday() not in (rt.get("days") or []):
                    continue
                if now_dt.hour == int(rt.get("hour", -1)) and now_dt.minute == int(rt.get("minute", -1)):
                    rt["last_run_date"] = today_str
                    due_rt.append(dict(rt))
                    dirty = True
            if dirty:
                self._save_locked()
            cb_rem = self._on_reminder
            cb_rt = self._on_routine

        for r in due_rem:
            if callable(cb_rem):
                try:
                    cb_rem(r)
                except Exception:
                    pass
        for rt in due_rt:
            if callable(cb_rt):
                try:
                    cb_rt(rt)
                except Exception:
                    pass
        return due_rem, due_rt

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            t = threading.Thread(target=self._loop, name="JarvisRoutines", daemon=True)
            self._thread = t
        t.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.tick()
            except Exception:
                pass


SCHEDULER = RoutineScheduler()
