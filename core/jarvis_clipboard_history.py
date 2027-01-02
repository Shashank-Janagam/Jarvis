"""Searchable local clipboard history with automatic secret detection and skipping.

Polls GetClipboardSequenceNumber() so idle CPU usage is near zero. Disabled on disk by default
so unit tests never touch the user's real %APPDATA% profile.
"""
from __future__ import annotations

import ctypes
import json
import os
import pathlib
import re
import threading
import time

import jarvis_config
import jarvis_file_dialog as file_dlg

MAX_HISTORY = 150
MAX_ENTRY_CHARS = 4000
_SECRET_SKIP_RE = re.compile(
    r"(?:\bAIza[0-9A-Za-z\-_]{20,}\b|\bsk-[0-9A-Za-z\-_]{16,}\b|"
    r"\bgh[pousr]_[0-9A-Za-z]{20,}\b|\bxox[baprs]-[0-9A-Za-z\-]{16,}\b|"
    r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:password|passcode|api[_ -]?key|secret[_ -]?key|access[_ -]?token|cvv)\s*[:=]\s*\S+)",
    re.I,
)


def default_history_path() -> pathlib.Path:
    override = os.getenv("JARVIS_CLIPBOARD_HISTORY_PATH", "").strip()
    if override:
        return pathlib.Path(override)
    return jarvis_config.get_user_config_dir() / "clipboard_history.json"


def _looks_like_secret(text: str) -> bool:
    if not text:
        return False
    if _SECRET_SKIP_RE.search(text):
        return True
    masked = file_dlg._mask_secret_text(text)
    return masked != text


def _get_seq_number() -> int:
    if os.name != "nt":
        return 0
    try:
        fn = ctypes.windll.user32.GetClipboardSequenceNumber
        fn.restype = ctypes.c_uint32
        return int(fn())
    except Exception:
        return 0


class ClipboardHistory:
    """Thread-safe capped clipboard history store."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._path: pathlib.Path | None = None
        self._items: list[dict] = []
        self._next_id = 1
        self._last_seq = -1
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def enable(self, path: pathlib.Path | str | None = None) -> None:
        target = pathlib.Path(path) if path is not None else default_history_path()
        with self._lock:
            self._path = target
            self._enabled = True
            self._load_locked()

    def disable(self) -> None:
        self.stop_monitor()
        with self._lock:
            self._enabled = False
            self._path = None
            self._items = []
            self._next_id = 1
            self._last_seq = -1

    def _load_locked(self) -> None:
        if not self._path or not self._path.is_file():
            self._items = []
            self._next_id = 1
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            self._items = []
            return
        if not isinstance(raw, list):
            self._items = []
            return
        kept: list[dict] = []
        max_id = 0
        for rec in raw[:MAX_HISTORY]:
            if not isinstance(rec, dict):
                continue
            txt = str(rec.get("text") or "")
            if not txt or _looks_like_secret(txt):
                continue
            rid = int(rec.get("id") or (max_id + 1))
            max_id = max(max_id, rid)
            kept.append({"id": rid, "text": txt[:MAX_ENTRY_CHARS], "ts": float(rec.get("ts") or time.time())})
        self._items = kept
        self._next_id = max_id + 1

    def _save_locked(self) -> None:
        if not self._enabled or not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._items[:MAX_HISTORY], ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except OSError:
            pass

    def record(self, text: str) -> dict:
        raw = str(text or "")
        stripped = raw.strip()
        if not stripped:
            return {"ok": False, "skipped": "empty"}
        if _looks_like_secret(raw):
            return {"ok": False, "skipped": "secret_redacted"}
        clipped = raw[:MAX_ENTRY_CHARS]
        with self._lock:
            self._items = [it for it in self._items if it.get("text") != clipped]
            entry = {"id": self._next_id, "text": clipped, "ts": round(time.time(), 2)}
            self._next_id += 1
            self._items.insert(0, entry)
            if len(self._items) > MAX_HISTORY:
                del self._items[MAX_HISTORY:]
            self._save_locked()
            return {"ok": True, "id": entry["id"], "length": len(clipped)}

    def search(self, query: str = "", limit: int = 15) -> dict:
        q = str(query or "").strip().lower()
        cap = max(1, min(50, int(limit or 15)))
        with self._lock:
            hits = []
            for it in self._items:
                txt = str(it.get("text") or "")
                if q and q not in txt.lower():
                    continue
                preview = " ".join(txt.split())[:140]
                hits.append({
                    "id": it["id"],
                    "preview": preview,
                    "length": len(txt),
                    "ts": it.get("ts", 0),
                })
                if len(hits) >= cap:
                    break
            return {"ok": True, "total": len(self._items), "items": hits}

    def get_item(self, item_ref: str | int) -> dict | None:
        raw = str(item_ref or "").strip()
        if not raw:
            return None
        with self._lock:
            if raw.lstrip("#").isdigit():
                want_id = int(raw.lstrip("#"))
                for it in self._items:
                    if int(it.get("id") or -1) == want_id:
                        return dict(it)
            low = raw.lower()
            for it in self._items:
                if low in str(it.get("text") or "").lower():
                    return dict(it)
        return None

    def paste_item(self, item_ref: str | int, press_paste: bool = True) -> dict:
        item = self.get_item(item_ref)
        if not item:
            return {"ok": False, "error": f"No clipboard history entry matched {item_ref!r}."}
        res = file_dlg.set_clipboard_text(item["text"])
        if not res.get("ok"):
            return res
        if press_paste:
            time.sleep(0.05)
            file_dlg.pyautogui.hotkey("ctrl", "v")
        return {
            "ok": True,
            "id": item["id"],
            "pasted": bool(press_paste),
            "preview": " ".join(item["text"].split())[:120],
        }

    def delete_item(self, item_id: int) -> dict:
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if int(it.get("id") or -1) != int(item_id)]
            removed = before - len(self._items)
            if removed:
                self._save_locked()
            return {"ok": True, "removed": removed}

    def clear(self) -> dict:
        with self._lock:
            cnt = len(self._items)
            self._items.clear()
            self._save_locked()
            return {"ok": True, "cleared": cnt}

    def poll_once(self) -> bool:
        seq = _get_seq_number()
        if seq == 0 or seq == self._last_seq:
            return False
        first_baseline = self._last_seq == -1
        self._last_seq = seq
        if first_baseline:
            return False
        got = file_dlg.get_clipboard_text(mask_secrets=False)
        if not got.get("ok") or got.get("empty"):
            return False
        raw = str(got.get("text") or "")
        if not raw or _looks_like_secret(raw):
            return False
        return bool(self.record(raw).get("ok"))

    def start_monitor(self, interval: float = 0.5) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._last_seq = _get_seq_number()
            t = threading.Thread(
                target=self._loop,
                args=(max(0.25, float(interval)),),
                name="JarvisClipboardHistory",
                daemon=True,
            )
            self._thread = t
        t.start()
        return True

    def stop_monitor(self) -> None:
        self._stop.set()

    def _loop(self, interval: float) -> None:
        while not self._stop.wait(interval):
            try:
                self.poll_once()
            except Exception:
                pass


HISTORY = ClipboardHistory()
