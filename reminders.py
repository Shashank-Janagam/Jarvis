"""Standalone persistent Timers & Reminders (%APPDATA%\\Jarvis-Beta\\reminders.json).

Stores timed tasks/alarms locally on disk with exact clock timestamps (`due_at`),
optional active window/URL context snapshots, and a custom synthesized 2-note
soft chime played via winsound (SND_MEMORY | SND_ASYNC) with zero AI quota use.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import io
import json
import os
import pathlib
import re
import threading
import time
from typing import Any, Callable
import wave

import numpy as np

import jarvis_config

_STORE_LOCK = threading.RLock()
_CHIME_LOCK = threading.Lock()
_CHIME_WAV_BYTES: bytes | None = None

_MAX_HISTORY = 50
_DEFAULT_SNOOZE_SECS = 300.0
_CONTEXT_CUE_RE = re.compile(
    r"\b(?:this|here|current(?:ly)?|open\s+(?:tab|page|file|window|app|doc|report|video)|above)\b",
    re.IGNORECASE,
)

_WORD_NUM_MAP: dict[str, float] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "couple": 2, "few": 3, "three": 3,
    "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "forty-five": 45, "forty five": 45,
    "fifty": 50, "sixty": 60, "ninety": 90,
}

_UNIT_MULT = {
    "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
    "d": 86400.0, "day": 86400.0, "days": 86400.0,
}

_REL_UNIT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?|" + "|".join(sorted((re.escape(k) for k in _WORD_NUM_MAP), key=len, reverse=True)) + r")"
    r"(?:\s+of)?\s+"
    r"(?P<unit>seconds?|secs?|sec|s|minutes?|mins?|min|m|hours?|hrs?|hr|h|days?|day|d)\b",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(
    r"\b(?:(today|tomorrow)\s+(?:at\s+)?)?(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def get_reminders_path(custom_path: pathlib.Path | str | None = None) -> pathlib.Path:
    """Return persistent reminders store path (%APPDATA%\\Jarvis-Beta\\reminders.json)."""
    if custom_path:
        return pathlib.Path(custom_path)
    return jarvis_config.get_user_config_dir() / "reminders.json"


def _load_records(store_path: pathlib.Path) -> list[dict[str, Any]]:
    with _STORE_LOCK:
        if not store_path.is_file():
            return []
        try:
            data = json.loads(store_path.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = data.get("reminders") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        return [dict(x) for x in items if isinstance(x, dict) and x.get("task") and x.get("due_at")]


def _save_records(store_path: pathlib.Path, records: list[dict[str, Any]]) -> None:
    with _STORE_LOCK:
        store_path.parent.mkdir(parents=True, exist_ok=True)
        pending = [r for r in records if r.get("status") == "pending"]
        history = [r for r in records if r.get("status") != "pending"][-_MAX_HISTORY:]
        payload = {"version": 1, "reminders": pending + history}
        tmp = store_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, store_path)


def _next_id(records: list[dict[str, Any]]) -> str:
    used = {str(r.get("id") or "") for r in records}
    idx = 1
    while f"r{idx}" in used:
        idx += 1
    return f"r{idx}"


# ---------------------------------------------------------------------------
# Custom soft 2-note bell chime (no Windows MessageBeep dependency)
# ---------------------------------------------------------------------------


def _build_soft_chime_wav() -> bytes:
    """Synthesize a gentle 2-note chime (A5 -> E6) into an in-memory WAV buffer."""
    sr = 24000

    def _tone(freq: float, dur: float) -> np.ndarray:
        t = np.linspace(0.0, dur, int(sr * dur), endpoint=False)
        env = np.minimum(1.0, t / 0.012) * np.exp(-5.5 * t)
        return (0.35 * np.sin(2.0 * np.pi * freq * t) + 0.12 * np.sin(2.0 * np.pi * freq * 2.0 * t)) * env

    audio = np.concatenate([_tone(880.0, 0.22), _tone(1318.5, 0.55)])
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def _get_chime_wav() -> bytes:
    global _CHIME_WAV_BYTES
    with _CHIME_LOCK:
        if _CHIME_WAV_BYTES is None:
            _CHIME_WAV_BYTES = _build_soft_chime_wav()
        return _CHIME_WAV_BYTES


def play_chime(*, async_play: bool = True) -> bool:
    """Play Jarvis's custom soft 2-note reminder chime without blocking callers."""
    try:
        import winsound

        flags = winsound.SND_MEMORY | (winsound.SND_ASYNC if async_play else 0)
        winsound.PlaySound(_get_chime_wav(), flags)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Natural time & duration parsing
# ---------------------------------------------------------------------------


def _parse_word_or_float(tok: str) -> float | None:
    s = str(tok or "").strip().lower()
    if s in _WORD_NUM_MAP:
        return float(_WORD_NUM_MAP[s])
    try:
        return float(s)
    except ValueError:
        return None


def format_remaining(seconds: float) -> str:
    sec = max(0, int(round(float(seconds))))
    if sec < 60:
        return f"{sec}s"
    mins, rem_s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m {rem_s}s" if rem_s else f"{mins}m"
    hrs, rem_m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}h {rem_m}m" if rem_m else f"{hrs}h"
    days, rem_h = divmod(hrs, 24)
    return f"{days}d {rem_h}h" if rem_h else f"{days}d"


def format_due_clock(due_ts: float, now_ts: float | None = None) -> str:
    now_dt = datetime.fromtimestamp(now_ts if now_ts is not None else time.time())
    due_dt = datetime.fromtimestamp(due_ts)
    t_str = due_dt.strftime("%I:%M %p").lstrip("0")
    if due_dt.date() == now_dt.date():
        return t_str
    if due_dt.date() == (now_dt.date() + timedelta(days=1)):
        return f"Tomorrow {t_str}"
    return f"{due_dt.strftime('%d %b')} {t_str}"


def parse_due_time(
    when_text: str = "",
    *,
    delay_seconds: float | None = None,
    now_ts: float | None = None,
) -> tuple[float | None, str]:
    """Resolve due timestamp from delay_seconds or natural time phrase ('in 5 min', 'at 5:30 PM')."""
    base_ts = float(now_ts if now_ts is not None else time.time())
    if delay_seconds is not None:
        try:
            d_s = float(delay_seconds)
            if d_s > 0:
                return base_ts + d_s, f"in {format_remaining(d_s)}"
        except (TypeError, ValueError):
            pass

    raw = " ".join(str(when_text or "").strip().split())
    if not raw:
        return None, ""
    low = raw.lower()

    if re.search(r"\bhalf\s+an?\s+hour\b", low):
        return base_ts + 1800.0, "in 30m"
    if re.search(r"\bquarter\s+(?:of\s+an?\s+)?hour\b", low):
        return base_ts + 900.0, "in 15m"

    # Relative intervals (supports compound forms like "1 hour 30 minutes")
    rel_matches = list(_REL_UNIT_RE.finditer(low))
    if rel_matches:
        total_secs = 0.0
        for m in rel_matches:
            num_val = _parse_word_or_float(m.group("num"))
            mult = _UNIT_MULT.get(m.group("unit").lower())
            if num_val is not None and mult is not None and num_val > 0:
                total_secs += num_val * mult
        if total_secs > 0:
            return base_ts + total_secs, f"in {format_remaining(total_secs)}"

    # ISO timestamp or YYYY-MM-DD HH:MM fallback
    for iso_fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            dt_iso = datetime.strptime(raw, iso_fmt)
            ts_iso = dt_iso.timestamp()
            if ts_iso > base_ts:
                return ts_iso, format_due_clock(ts_iso, base_ts)
        except ValueError:
            pass

    # Wall-clock expressions: "at 5:30 PM", "tomorrow at 9 am", "18:45"
    m_clk = _CLOCK_RE.search(low)
    if m_clk:
        day_kw = (m_clk.group(1) or "").lower()
        hr = int(m_clk.group(2))
        mn = int(m_clk.group(3) or 0)
        ampm = (m_clk.group(4) or "").lower()

        if mn < 60:
            if ampm in ("am", "pm") and 1 <= hr <= 12:
                if ampm == "am":
                    hr = 0 if hr == 12 else hr
                else:
                    hr = 12 if hr == 12 else hr + 12
            elif not ampm and not (0 <= hr <= 23 and m_clk.group(3) is not None):
                # Bare number without ':' or am/pm unless preceded by explicit "at"
                if "at " not in low and not day_kw:
                    return None, ""
                if not (0 <= hr <= 23):
                    return None, ""

            if 0 <= hr <= 23:
                now_dt = datetime.fromtimestamp(base_ts)
                target_dt = now_dt.replace(hour=hr, minute=mn, second=0, microsecond=0)
                if day_kw == "tomorrow":
                    target_dt += timedelta(days=1)
                elif target_dt.timestamp() <= base_ts:
                    if day_kw == "today":
                        return None, ""
                    # If no am/pm given and 1..11, try PM today first before jumping to tomorrow
                    if not ampm and 1 <= int(m_clk.group(2)) <= 11:
                        pm_dt = target_dt + timedelta(hours=12)
                        target_dt = pm_dt if pm_dt.timestamp() > base_ts else (target_dt + timedelta(days=1))
                    else:
                        target_dt += timedelta(days=1)
                ts_clk = target_dt.timestamp()
                return ts_clk, format_due_clock(ts_clk, base_ts)

    return None, ""


# ---------------------------------------------------------------------------
# Public reminder management & due evaluator
# ---------------------------------------------------------------------------


def set_reminder(
    *,
    task: str,
    when: str = "",
    delay_seconds: float | None = None,
    context_title: str = "",
    context_url: str = "",
    include_context: bool = False,
    custom_path: pathlib.Path | str | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Create and persist a timed reminder on disk."""
    clean_task = " ".join(str(task or "").strip().split())
    if not clean_task:
        return {"ok": False, "error": "Specify what work or task you want me to remind you about."}

    now_val = float(now_ts if now_ts is not None else time.time())
    due_ts, due_label = parse_due_time(when, delay_seconds=delay_seconds, now_ts=now_val)
    if due_ts is None:
        return {
            "ok": False,
            "error": "Could not determine when to remind you. Specify a delay (e.g. 'in 10 minutes') or time (e.g. 'at 5:30 PM').",
        }

    store_path = get_reminders_path(custom_path)
    with _STORE_LOCK:
        records = _load_records(store_path)
        rid = _next_id(records)
        attach_ctx = bool(include_context or _CONTEXT_CUE_RE.search(clean_task))
        entry: dict[str, Any] = {
            "id": rid,
            "task": clean_task[:240],
            "due_at": round(due_ts, 3),
            "due_clock": format_due_clock(due_ts, now_val),
            "created_at": round(now_val, 3),
            "status": "pending",
        }
        if attach_ctx and context_title:
            entry["context_title"] = " ".join(str(context_title).split())[:140]
        if attach_ctx and context_url:
            entry["context_url"] = str(context_url).strip()[:300]
        records.append(entry)
        _save_records(store_path, records)

    return {
        "ok": True,
        "action": "set",
        "reminder": entry,
        "id": rid,
        "task": entry["task"],
        "due_in": due_label or f"in {format_remaining(due_ts - now_val)}",
        "due_clock": entry["due_clock"],
        "storage_path": str(store_path),
    }


def list_reminders(
    *,
    include_history: bool = False,
    custom_path: pathlib.Path | str | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Return active pending reminders sorted by soonest due time."""
    now_val = float(now_ts if now_ts is not None else time.time())
    store_path = get_reminders_path(custom_path)
    with _STORE_LOCK:
        records = _load_records(store_path)

    pending = [dict(r) for r in records if r.get("status") == "pending"]
    pending.sort(key=lambda r: float(r.get("due_at", 0.0)))
    for item in pending:
        rem = float(item["due_at"]) - now_val
        item["remaining"] = f"in {format_remaining(rem)}" if rem > 0 else "due now"

    out: dict[str, Any] = {
        "ok": True,
        "action": "list",
        "count": len(pending),
        "reminders": pending,
    }
    if include_history:
        out["recent_history"] = [dict(r) for r in records if r.get("status") != "pending"][-8:]
    return out


def cancel_reminders(
    *,
    reminder_id: str = "",
    query: str = "",
    cancel_all: bool = False,
    custom_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Cancel one matching reminder or clear all pending reminders."""
    store_path = get_reminders_path(custom_path)
    rid_target = str(reminder_id or "").strip().lower()
    q_low = " ".join(str(query or "").strip().lower().split())

    with _STORE_LOCK:
        records = _load_records(store_path)
        pending = [r for r in records if r.get("status") == "pending"]
        if not pending:
            return {"ok": True, "action": "cancel", "cancelled_count": 0, "note": "No active reminders to cancel."}

        cancelled: list[dict[str, Any]] = []
        if cancel_all:
            for r in pending:
                r["status"] = "cancelled"
                cancelled.append(dict(r))
        elif rid_target:
            for r in pending:
                if str(r.get("id") or "").lower() == rid_target:
                    r["status"] = "cancelled"
                    cancelled.append(dict(r))
                    break
        elif q_low:
            q_words = [w for w in re.findall(r"[a-z0-9]+", q_low) if len(w) > 1]
            scored: list[tuple[int, dict[str, Any]]] = []
            for r in pending:
                hay = f"{r.get('task', '')} {r.get('context_title', '')}".lower()
                if q_low in hay:
                    scored.append((100, r))
                else:
                    hits = sum(1 for w in q_words if w in hay)
                    if hits:
                        scored.append((hits, r))
            if scored:
                scored.sort(key=lambda kv: (-kv[0], float(kv[1].get("due_at", 0.0))))
                best = scored[0][1]
                best["status"] = "cancelled"
                cancelled.append(dict(best))
        elif len(pending) == 1:
            pending[0]["status"] = "cancelled"
            cancelled.append(dict(pending[0]))
        else:
            return {
                "ok": False,
                "action": "cancel",
                "error": f"You have {len(pending)} active reminders; specify which one to cancel or cancel all.",
                "reminders": pending,
            }

        if cancelled:
            _save_records(store_path, records)

    return {
        "ok": bool(cancelled),
        "action": "cancel",
        "cancelled_count": len(cancelled),
        "cancelled": cancelled,
        "error": "" if cancelled else f"No matching active reminder found for '{query or reminder_id}'.",
    }


def snooze_reminder(
    *,
    when: str = "",
    delay_seconds: float | None = None,
    reminder_id: str = "",
    query: str = "",
    custom_path: pathlib.Path | str | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Push the most recently fired (or matching pending) reminder forward."""
    now_val = float(now_ts if now_ts is not None else time.time())
    due_ts, due_label = parse_due_time(when, delay_seconds=delay_seconds, now_ts=now_val)
    if due_ts is None:
        due_ts = now_val + _DEFAULT_SNOOZE_SECS
        due_label = f"in {format_remaining(_DEFAULT_SNOOZE_SECS)}"

    store_path = get_reminders_path(custom_path)
    rid_target = str(reminder_id or "").strip().lower()
    q_low = " ".join(str(query or "").strip().lower().split())

    with _STORE_LOCK:
        records = _load_records(store_path)
        target: dict[str, Any] | None = None
        if rid_target:
            for r in reversed(records):
                if str(r.get("id") or "").lower() == rid_target:
                    target = r
                    break
        elif q_low:
            for r in reversed(records):
                if r.get("status") in ("fired", "pending") and q_low in str(r.get("task") or "").lower():
                    target = r
                    break
        else:
            fired = [r for r in records if r.get("status") == "fired"]
            pending = [r for r in records if r.get("status") == "pending"]
            target = fired[-1] if fired else (min(pending, key=lambda r: float(r["due_at"])) if pending else None)

        if target is None:
            return {"ok": False, "action": "snooze", "error": "No recent or pending reminder found to snooze."}

        target["due_at"] = round(due_ts, 3)
        target["due_clock"] = format_due_clock(due_ts, now_val)
        target["status"] = "pending"
        target.pop("fired_at", None)
        _save_records(store_path, records)

    return {
        "ok": True,
        "action": "snooze",
        "reminder": dict(target),
        "id": target["id"],
        "task": target["task"],
        "due_in": due_label,
        "due_clock": target["due_clock"],
    }


def pop_due_reminders(
    *,
    play_sound: bool = True,
    custom_path: pathlib.Path | str | None = None,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Atomically return & mark due reminders as 'fired' and play the custom soft chime."""
    now_val = float(now_ts if now_ts is not None else time.time())
    store_path = get_reminders_path(custom_path)

    due_items: list[dict[str, Any]] = []
    with _STORE_LOCK:
        records = _load_records(store_path)
        for r in records:
            if r.get("status") != "pending":
                continue
            due_at = float(r.get("due_at", 0.0))
            if due_at <= now_val:
                overdue = max(0.0, now_val - due_at)
                r["status"] = "fired"
                r["fired_at"] = round(now_val, 3)
                item_copy = dict(r)
                item_copy["overdue_seconds"] = round(overdue, 1)
                if overdue > 90.0:
                    item_copy["missed_by"] = format_remaining(overdue)
                due_items.append(item_copy)
        if due_items:
            _save_records(store_path, records)

    if due_items and play_sound:
        play_chime(async_play=True)
    return due_items


def run_reminder_tool(
    args: dict[str, Any],
    *,
    context_title_fn: Callable[[], str] | None = None,
    context_url_fn: Callable[[], str] | None = None,
    status_cb: Callable[[str], None] | None = None,
    custom_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Tool dispatcher entrypoint for Jarvis `reminder` tool."""
    action = str((args or {}).get("action") or "set").strip().lower()
    if action in ("add", "create", "remind", "timer", "start"):
        action = "set"
    elif action in ("delete", "remove", "stop", "clear"):
        action = "cancel"

    if action == "set":
        task = str(args.get("task") or args.get("text") or args.get("query") or "").strip()
        when = str(args.get("when") or args.get("time") or "").strip()
        delay_raw = args.get("delay_seconds")
        delay_val: float | None = None
        if delay_raw is not None:
            try:
                delay_val = float(delay_raw)
            except (TypeError, ValueError):
                delay_val = None
        include_ctx = bool(args.get("include_context", False))
        ctx_title = ""
        ctx_url = ""
        if callable(context_title_fn):
            try:
                ctx_title = str(context_title_fn() or "")
            except Exception:
                pass
        if callable(context_url_fn) and (include_ctx or _CONTEXT_CUE_RE.search(task)):
            try:
                ctx_url = str(context_url_fn() or "")
            except Exception:
                pass
        res = set_reminder(
            task=task,
            when=when,
            delay_seconds=delay_val,
            context_title=ctx_title,
            context_url=ctx_url,
            include_context=include_ctx,
            custom_path=custom_path,
        )
        if res.get("ok") and callable(status_cb):
            try:
                status_cb(f"Reminder set ({res['due_in']}): {res['task']}")
            except Exception:
                pass
        return res

    if action == "list":
        return list_reminders(include_history=bool(args.get("include_history", False)), custom_path=custom_path)

    if action == "cancel":
        res = cancel_reminders(
            reminder_id=str(args.get("id") or ""),
            query=str(args.get("query") or args.get("task") or ""),
            cancel_all=bool(args.get("cancel_all", False)),
            custom_path=custom_path,
        )
        if res.get("ok") and res.get("cancelled_count", 0) > 0 and callable(status_cb):
            try:
                status_cb(f"Cancelled {res['cancelled_count']} reminder(s).")
            except Exception:
                pass
        return res

    if action == "snooze":
        delay_raw = args.get("delay_seconds")
        delay_val = None
        if delay_raw is not None:
            try:
                delay_val = float(delay_raw)
            except (TypeError, ValueError):
                delay_val = None
        res = snooze_reminder(
            when=str(args.get("when") or ""),
            delay_seconds=delay_val,
            reminder_id=str(args.get("id") or ""),
            query=str(args.get("query") or args.get("task") or ""),
            custom_path=custom_path,
        )
        if res.get("ok") and callable(status_cb):
            try:
                status_cb(f"Snoozed ({res['due_in']}): {res['task']}")
            except Exception:
                pass
        return res

    return {"ok": False, "error": f"Unknown reminder action '{action}'. Use 'set', 'list', 'cancel', or 'snooze'."}
