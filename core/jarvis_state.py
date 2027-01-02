"""Persistent local state store for Jarvis (%APPDATA%\\Jarvis-Beta\\state.json).

Focused intentionally on useful continuity only (no raw chat transcript bloat):
  - recent_activity: meaningful actions/tasks from the last 24 hours only (auto-pruned)
  - behaviors: lightweight local usage habits (frequent apps/sites, workflows, active time-of-day)
  - memories: explicit lasting user preferences (preferred bank/browser/language/contact aliases)
  - operational state: monitor rules, cached navigation routes, 30-min watch continuity, UI prefs

Disabled on disk by default so unit tests never pollute the real user profile.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import time
import urllib.parse

import jarvis_config

SCHEMA_VERSION = 2
MAX_MEMORIES = 30
MAX_ACTIVITY = 24
ACTIVITY_TTL_SECONDS = 86400.0  # 24 hours
MAX_BEHAVIOR_KEYS = 25
MAX_WATCH_CONTACTS = 12
MAX_ROUTES = 32
WATCH_TTL_SECONDS = 1800.0

_SECRET_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{16,}\b"),
    re.compile(r"\b(?:password|passcode|otp|cvv|pin code|api key|secret key|card number|bearer\s+\S+)\b", re.I),
)
# Read-only / chatty tools that shouldn't clutter 24h activity or behavior counts.
_IGNORED_ACTIVITY_TOOLS = frozenset({
    "see_screen", "list_open_windows", "list_ui_elements", "list_watches",
    "list_monitor_rules", "list_memories", "screen_monitor_status",
    "cdp_snapshot", "wait_for_screen", "read_image_text", "type_text",
    "click_screen", "click_ui_element", "click_tag", "scroll_screen",
    "press_hotkey", "hover_screen", "cdp_click", "cdp_type", "cdp_select",
    "cdp_scroll", "remember_fact", "forget_fact", "clipboard_action",
})


def _contains_secret(text: str) -> bool:
    s = str(text or "")
    return any(p.search(s) for p in _SECRET_PATTERNS)


def _time_bucket(ts: float | None = None) -> str:
    hr = time.localtime(ts if ts is not None else time.time()).tm_hour
    if 5 <= hr < 12:
        return "morning"
    if 12 <= hr < 17:
        return "afternoon"
    if 17 <= hr < 22:
        return "evening"
    return "night"


def _extract_app_or_site(tool_name: str, args: dict) -> str:
    if tool_name == "open_app":
        raw = str(args.get("name") or "").strip().lower()
    elif tool_name == "cdp_navigate":
        raw = str(args.get("site") or args.get("url") or "").strip().lower()
    else:
        return ""
    if not raw:
        return ""
    if "://" in raw or raw.startswith("www."):
        u = raw if "://" in raw else f"https://{raw}"
        host = (urllib.parse.urlparse(u).hostname or "").lower()
        host = host.removeprefix("www.").removeprefix("m.")
        return host[:40]
    return raw[:40]


def _format_activity_entry(tool_name: str, args: dict, ok: bool) -> str:
    status = "done" if ok else "failed"
    if tool_name == "open_app":
        target = _extract_app_or_site(tool_name, args) or "app"
        return f"Opened {target}" if ok else f"Failed opening {target}"
    if tool_name == "cdp_navigate":
        target = _extract_app_or_site(tool_name, args) or "page"
        q = str(args.get("query") or "").strip()[:50]
        return f"Searched '{q}' on {target}" if q else f"Visited {target}"
    if tool_name == "execute_goal":
        g = " ".join(str(args.get("goal") or "").split())[:90]
        return f"Goal ({status}): {g}" if g else f"Goal ({status})"
    if tool_name == "send_chat_message":
        c = str(args.get("contact") or "").strip()[:40]
        return f"Messaged {c}" if (ok and c) else f"Chat message to {c or 'contact'} ({status})"
    if tool_name == "delete_chat_message":
        sc = str(args.get("scope") or "me").strip().lower()
        return f"Deleted chat message (for {sc})" if ok else f"Delete chat message ({status})"
    if tool_name == "watch_chat":
        c = str(args.get("contact") or "").strip()[:40]
        return f"Watched chat with {c}" if c else "Watched chat"
    if tool_name in ("add_monitor_rule", "start_screen_monitor", "stop_screen_monitor", "skip_ad", "watch_task", "watch_github_action"):
        return f"{tool_name} ({status})"
    return f"{tool_name} ({status})"


def default_state_path() -> pathlib.Path:
    override = os.getenv("JARVIS_STATE_PATH", "").strip()
    if override:
        return pathlib.Path(override)
    return jarvis_config.get_user_config_dir() / "state.json"


def _empty_data() -> dict:
    return {
        "version": SCHEMA_VERSION,
        "memories": [],
        "style_profile": {},
        "recent_activity": [],
        "behaviors": {"apps": {}, "actions": {}, "times": {}, "modes": {}},
        "monitor_rules": [],
        "monitor_prefs": {
            "enabled": True,
            "auto_skip_ads": True,
            "skip_intros": True,
            "auto_dismiss_popups": True,
            "proactive_alerts": True,
            "auto_next_reels": False,
        },
        "routes": [],
        "watch_memory": {},
        "ui_prefs": {},
        "allowed_folders": None,
        "form_profile": {},
    }


_STYLE_FIELDS = ("language", "slang", "tone", "freedom_level", "verbosity", "custom_notes")


def _clean_counter(raw_map, max_keys: int = MAX_BEHAVIOR_KEYS) -> dict[str, int]:
    if not isinstance(raw_map, dict):
        return {}
    out: dict[str, int] = {}
    for k, v in raw_map.items():
        name = str(k or "").strip().lower()[:48]
        if not name or _contains_secret(name):
            continue
        try:
            cnt = int(v)
        except (TypeError, ValueError):
            continue
        if cnt > 0:
            out[name] = min(9999, cnt)
    if len(out) > max_keys:
        out = dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True)[:max_keys])
    return out


class JarvisStateStore:
    """Thread-safe atomic JSON state store for 24h activity, behaviors, and preferences."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self._path: pathlib.Path | None = None
        self._data: dict = _empty_data()

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def path(self) -> pathlib.Path | None:
        with self._lock:
            return self._path

    def enable(self, path: pathlib.Path | str | None = None) -> dict:
        target = pathlib.Path(path) if path is not None else default_state_path()
        with self._lock:
            self._path = target
            self._enabled = True
            self._load_locked()
            return self.snapshot()

    def disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._path = None
            self._data = _empty_data()

    def _prune_activity_locked(self, now: float | None = None) -> list[dict]:
        cur = now if now is not None else time.time()
        kept = [
            e for e in (self._data.get("recent_activity") or [])
            if isinstance(e, dict)
            and str(e.get("text") or "").strip()
            and not _contains_secret(str(e.get("text") or ""))
            and (cur - float(e.get("ts") or 0.0)) < ACTIVITY_TTL_SECONDS
        ][-MAX_ACTIVITY:]
        self._data["recent_activity"] = kept
        return kept

    def _load_locked(self) -> None:
        if self._path is None or not self._path.is_file():
            self._data = _empty_data()
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"[STATE] Could not read {self._path}: {exc} (starting fresh).", flush=True)
            self._data = _empty_data()
            return
        if not isinstance(raw, dict):
            self._data = _empty_data()
            return
        data = _empty_data()
        if isinstance(raw.get("memories"), list):
            data["memories"] = [
                m for m in raw["memories"][-MAX_MEMORIES:]
                if isinstance(m, dict) and str(m.get("value") or "").strip() and not _contains_secret(str(m.get("value") or ""))
            ]
        sp = raw.get("style_profile")
        if isinstance(sp, dict):
            data["style_profile"] = {
                k: " ".join(str(sp[k] or "").strip().split())[:160]
                for k in _STYLE_FIELDS
                if k in sp and str(sp[k] or "").strip() and not _contains_secret(str(sp[k] or ""))
            }
        if isinstance(raw.get("recent_activity"), list):
            now = time.time()
            data["recent_activity"] = [
                {"text": str(e["text"])[:180], "ts": float(e.get("ts") or 0.0)}
                for e in raw["recent_activity"][-MAX_ACTIVITY:]
                if isinstance(e, dict)
                and str(e.get("text") or "").strip()
                and not _contains_secret(str(e.get("text") or ""))
                and (now - float(e.get("ts") or 0.0)) < ACTIVITY_TTL_SECONDS
            ]
        beh = raw.get("behaviors")
        if isinstance(beh, dict):
            data["behaviors"] = {
                "apps": _clean_counter(beh.get("apps")),
                "actions": _clean_counter(beh.get("actions")),
                "times": _clean_counter(beh.get("times"), max_keys=4),
                "modes": _clean_counter(beh.get("modes"), max_keys=4),
            }
        if isinstance(raw.get("monitor_rules"), list):
            data["monitor_rules"] = [r for r in raw["monitor_rules"][:20] if isinstance(r, dict)]
        mp = raw.get("monitor_prefs")
        if isinstance(mp, dict):
            defaults = _empty_data()["monitor_prefs"]
            data["monitor_prefs"] = {k: bool(mp.get(k, defaults[k])) for k in defaults}
        if isinstance(raw.get("routes"), list):
            data["routes"] = [r for r in raw["routes"][-MAX_ROUTES:] if isinstance(r, dict)]
        if isinstance(raw.get("watch_memory"), dict):
            now = time.time()
            kept: dict[str, dict] = {}
            for k, rec in list(raw["watch_memory"].items()):
                if isinstance(rec, dict) and now - float(rec.get("updated_ts") or 0.0) < WATCH_TTL_SECONDS:
                    kept[str(k)] = dict(rec)
            if len(kept) > MAX_WATCH_CONTACTS:
                kept = dict(sorted(kept.items(), key=lambda kv: float(kv[1].get("updated_ts") or 0.0))[-MAX_WATCH_CONTACTS:])
            data["watch_memory"] = kept
        if isinstance(raw.get("ui_prefs"), dict):
            allowed = ("mascot_x", "top", "mode", "muted", "live_fps", "spoken_speed", "voice", "custom_instructions")
            data["ui_prefs"] = {k: raw["ui_prefs"][k] for k in allowed if k in raw["ui_prefs"]}
        if isinstance(raw.get("allowed_folders"), list):
            data["allowed_folders"] = [
                str(p).strip() for p in raw["allowed_folders"][:30] if str(p or "").strip()
            ]
        if isinstance(raw.get("form_profile"), dict):
            import jarvis_forms
            ok_fp, _ = jarvis_forms.validate_profile_updates(raw["form_profile"])
            data["form_profile"] = ok_fp
        self._data = data

    def _save_locked(self) -> bool:
        if not self._enabled or self._path is None:
            return False
        tmp_path = self._path.with_name(f".{self._path.name}.tmp.{os.getpid()}")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(self._data, ensure_ascii=False, indent=2)
            with open(tmp_path, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._path)
            return True
        except OSError as exc:
            print(f"[STATE] Save failed: {exc}", flush=True)
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            return False

    def save_now(self) -> bool:
        with self._lock:
            self._prune_activity_locked()
            return self._save_locked()

    def snapshot(self) -> dict:
        with self._lock:
            self._prune_activity_locked()
            return json.loads(json.dumps(self._data, ensure_ascii=False))

    # --- Last-24h Activity & Behaviors ---
    def record_action(self, tool_name: str, args: dict | None = None, ok: bool = True, ts: float | None = None) -> None:
        """Record a meaningful tool action in the 24h activity log and update lightweight behavior counts."""
        name = str(tool_name or "").strip().lower()
        if not name or name in _IGNORED_ACTIVITY_TOOLS:
            return
        safe_args = args if isinstance(args, dict) else {}
        now = ts if ts is not None else time.time()
        entry_text = _format_activity_entry(name, safe_args, ok)
        if _contains_secret(entry_text):
            return
        app_or_site = _extract_app_or_site(name, safe_args)
        bucket = _time_bucket(now)
        with self._lock:
            act = self._prune_activity_locked(now)
            # Deduplicate back-to-back identical entries within 60s.
            if not (act and act[-1]["text"] == entry_text and (now - float(act[-1]["ts"])) < 60.0):
                act.append({"text": entry_text[:180], "ts": now})
                if len(act) > MAX_ACTIVITY:
                    del act[:-MAX_ACTIVITY]
                self._data["recent_activity"] = act
            beh = self._data.setdefault("behaviors", {"apps": {}, "actions": {}, "times": {}, "modes": {}})
            if ok and app_or_site and not _contains_secret(app_or_site):
                apps = beh.setdefault("apps", {})
                apps[app_or_site] = min(9999, int(apps.get(app_or_site, 0)) + 1)
                beh["apps"] = _clean_counter(apps)
            if ok:
                actions = beh.setdefault("actions", {})
                actions[name] = min(9999, int(actions.get(name, 0)) + 1)
                beh["actions"] = _clean_counter(actions)
            times = beh.setdefault("times", {})
            times[bucket] = min(9999, int(times.get(bucket, 0)) + 1)
            beh["times"] = _clean_counter(times, max_keys=4)
            self._save_locked()

    def record_mode_use(self, mode: str) -> None:
        norm = "goal" if str(mode or "").strip().lower().startswith("goal") else "command"
        with self._lock:
            beh = self._data.setdefault("behaviors", {"apps": {}, "actions": {}, "times": {}, "modes": {}})
            modes = beh.setdefault("modes", {})
            modes[norm] = min(9999, int(modes.get(norm, 0)) + 1)
            beh["modes"] = _clean_counter(modes, max_keys=4)
            prefs = dict(self._data.get("ui_prefs") or {})
            prefs["mode"] = norm
            self._data["ui_prefs"] = prefs
            self._save_locked()

    def get_recent_activity(self) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self._prune_activity_locked()]

    def get_behavior_summary(self) -> str:
        with self._lock:
            beh = self._data.get("behaviors") or {}
            apps = sorted((beh.get("apps") or {}).items(), key=lambda kv: kv[1], reverse=True)[:5]
            actions = sorted((beh.get("actions") or {}).items(), key=lambda kv: kv[1], reverse=True)[:4]
            times = sorted((beh.get("times") or {}).items(), key=lambda kv: kv[1], reverse=True)[:2]
            modes = sorted((beh.get("modes") or {}).items(), key=lambda kv: kv[1], reverse=True)
        parts: list[str] = []
        if apps:
            parts.append("Frequent apps/sites: " + ", ".join(f"{k} ({v}x)" for k, v in apps))
        if actions:
            parts.append("Common workflows: " + ", ".join(f"{k} ({v}x)" for k, v in actions))
        if times:
            parts.append("Most active: " + ", ".join(f"{k}" for k, _ in times))
        if modes:
            parts.append(f"Preferred mode: {modes[0][0]}")
        return "; ".join(parts)

    # --- Permanent Communication Style Profile ---
    def set_style_profile(self, **kwargs) -> dict:
        with self._lock:
            prof = dict(self._data.get("style_profile") or {})
            for k in _STYLE_FIELDS:
                if k not in kwargs or kwargs[k] is None:
                    continue
                val = " ".join(str(kwargs[k]).strip().split())[:160]
                if not val:
                    prof.pop(k, None)
                    continue
                if _contains_secret(val):
                    return {"ok": False, "error": f"Refusing to store sensitive content in '{k}'."}
                prof[k] = val
            self._data["style_profile"] = prof
            self._save_locked()
            return {"ok": True, "style_profile": dict(prof)}

    def get_style_profile(self) -> dict:
        with self._lock:
            return dict(self._data.get("style_profile") or {})

    # --- User Preferences ---
    def remember(self, value: str, key: str = "") -> dict:
        clean_val = " ".join(str(value or "").strip().split())[:240]
        clean_key = " ".join(str(key or "").strip().split())[:60].lower()
        if not clean_val:
            return {"ok": False, "error": "preference text is required."}
        if _contains_secret(clean_val) or _contains_secret(clean_key):
            return {"ok": False, "error": "Refusing to store secrets, passwords, OTPs, or API keys in memory."}
        with self._lock:
            mems: list[dict] = list(self._data.get("memories") or [])
            now = time.time()
            if clean_key:
                for m in mems:
                    if str(m.get("key") or "").lower() == clean_key:
                        m["value"] = clean_val
                        m["ts"] = now
                        self._data["memories"] = mems
                        self._save_locked()
                        return {"ok": True, "updated": True, "memory": dict(m), "count": len(mems)}
            else:
                norm_val = clean_val.casefold()
                for m in mems:
                    if str(m.get("value") or "").casefold() == norm_val:
                        m["ts"] = now
                        self._data["memories"] = mems
                        self._save_locked()
                        return {"ok": True, "updated": True, "memory": dict(m), "count": len(mems)}
            entry = {"key": clean_key, "value": clean_val, "ts": now}
            mems.append(entry)
            if len(mems) > MAX_MEMORIES:
                mems = mems[-MAX_MEMORIES:]
            self._data["memories"] = mems
            self._save_locked()
            return {"ok": True, "updated": False, "memory": dict(entry), "count": len(mems)}

    def list_memories(self) -> dict:
        with self._lock:
            return {
                "ok": True,
                "style_profile": dict(self._data.get("style_profile") or {}),
                "preferences": [dict(m) for m in (self._data.get("memories") or [])],
                "count": len(self._data.get("memories") or []),
                "recent_24h": [dict(e) for e in self._prune_activity_locked()],
                "behavior_summary": self.get_behavior_summary(),
            }

    def search_memories(self, query: str, keys: list[str] | None = None, limit: int = 8) -> dict:
        """Hybrid keyword + gemini-embedding-2 semantic search over saved preferences (caches vectors in RAM)."""
        raw_q = " ".join(str(query or "").strip().split())
        base = self.list_memories()
        if not raw_q:
            return base
        prefs = list(base.get("preferences") or [])
        if not prefs:
            base["query"] = raw_q
            base["matches"] = []
            base["semantic_used"] = False
            return base
        import hashlib
        q_low = raw_q.casefold()
        q_toks = [t for t in q_low.split() if len(t) >= 2]
        scored: dict[int, dict] = {}
        for idx, m in enumerate(prefs):
            txt = f"{m.get('key') or ''} {m.get('value') or ''}".strip()
            t_low = txt.casefold()
            sc = 0.0
            if q_low in t_low:
                sc = 90.0
            elif q_toks:
                hits = sum(1 for t in q_toks if t in t_low)
                if hits:
                    sc = 50.0 + (hits / len(q_toks)) * 35.0
            if sc > 0:
                entry = dict(m)
                entry["score"] = round(sc, 1)
                entry["matched_in"] = "keyword"
                scored[idx] = entry

        semantic_used = False
        if keys:
            try:
                import jarvis_embeddings as _emb
            except Exception:
                _emb = None
            if _emb is not None and _emb.is_enabled():
                cache: dict[str, list[float]] = getattr(self, "_mem_vec_cache", None)
                if cache is None:
                    cache = {}
                    self._mem_vec_cache = cache
                missing_idx: list[int] = []
                missing_txt: list[str] = []
                hashes: dict[int, str] = {}
                for idx, m in enumerate(prefs):
                    txt = f"{m.get('key') or ''}: {m.get('value') or ''}".strip(": ")
                    h = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16]
                    hashes[idx] = h
                    if h not in cache:
                        missing_idx.append(idx)
                        missing_txt.append(txt)
                if missing_txt:
                    vecs, _ = _emb.batch_embed_texts(missing_txt, keys, task_type="RETRIEVAL_DOCUMENT")
                    if vecs:
                        for idx, v in zip(missing_idx, vecs):
                            cache[hashes[idx]] = v
                q_vec, _ = _emb.embed_text(raw_q, keys, task_type="RETRIEVAL_QUERY")
                if q_vec:
                    semantic_used = True
                    for idx, m in enumerate(prefs):
                        d_vec = cache.get(hashes[idx])
                        if not d_vec:
                            continue
                        sim = _emb.cosine_similarity(q_vec, d_vec)
                        if sim < 0.62:
                            continue
                        sem_sc = min(92.0, 40.0 + (sim - 0.50) * 110.0)
                        if idx in scored:
                            scored[idx]["score"] = round(min(100.0, max(scored[idx]["score"], sem_sc) + 6.0), 1)
                            scored[idx]["matched_in"] = "keyword+semantic"
                            scored[idx]["similarity"] = round(sim, 3)
                        else:
                            entry = dict(m)
                            entry["score"] = round(sem_sc, 1)
                            entry["matched_in"] = "semantic"
                            entry["similarity"] = round(sim, 3)
                            scored[idx] = entry
        matches = sorted(scored.values(), key=lambda x: -float(x.get("score") or 0.0))[:max(1, min(20, int(limit or 8)))]
        base["query"] = raw_q
        base["matches"] = matches
        base["semantic_used"] = semantic_used
        return base

    def forget(self, query: str = "", clear_all: bool = False) -> dict:
        with self._lock:
            mems: list[dict] = list(self._data.get("memories") or [])
            if clear_all:
                removed = len(mems)
                self._data["memories"] = []
                self._data["style_profile"] = {}
                self._data["recent_activity"] = []
                self._data["behaviors"] = {"apps": {}, "actions": {}, "times": {}, "modes": {}}
                self._save_locked()
                return {"ok": True, "removed": removed, "count": 0}
            q = " ".join(str(query or "").strip().split()).casefold()
            if not q:
                return {"ok": False, "error": "Provide a keyword/key to forget, or pass clear_all=true."}
            kept = [
                m for m in mems
                if q not in str(m.get("key") or "").casefold() and q not in str(m.get("value") or "").casefold()
            ]
            removed = len(mems) - len(kept)
            self._data["memories"] = kept
            self._save_locked()
            return {"ok": removed > 0, "removed": removed, "count": len(kept)}

    def clear_recent_activity(self) -> int:
        with self._lock:
            n = len(self._data.get("recent_activity") or [])
            self._data["recent_activity"] = []
            self._save_locked()
            return n

    def clear_behaviors(self) -> None:
        with self._lock:
            self._data["behaviors"] = {"apps": {}, "actions": {}, "times": {}, "modes": {}}
            self._save_locked()

    def clear_preferences(self) -> int:
        with self._lock:
            n = len(self._data.get("memories") or [])
            self._data["memories"] = []
            self._save_locked()
            return n

    def reset_all(self) -> None:
        with self._lock:
            ui_prefs = dict(self._data.get("ui_prefs") or {})
            self._data = _empty_data()
            # Keep window position so the mascot doesn't jump unexpectedly; clear mode override.
            for k in ("mascot_x", "top", "muted"):
                if k in ui_prefs:
                    self._data["ui_prefs"][k] = ui_prefs[k]
            self._save_locked()

    # --- Allowed File Search Folders ---
    def get_allowed_folders(self) -> list[str] | None:
        with self._lock:
            val = self._data.get("allowed_folders")
            return list(val) if isinstance(val, list) else None

    def set_allowed_folders(self, folders: list[str] | None) -> list[str] | None:
        clean = (
            [str(p).strip() for p in folders[:30] if str(p or "").strip()]
            if folders is not None else None
        )
        with self._lock:
            self._data["allowed_folders"] = clean
            self._save_locked()
            return list(clean) if clean is not None else None

    # --- Monitor Rules ---
    def get_monitor_rules(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in (self._data.get("monitor_rules") or [])]

    def set_monitor_rules(self, rules: list[dict]) -> None:
        clean = [dict(r) for r in (rules or [])[:20] if isinstance(r, dict)]
        with self._lock:
            self._data["monitor_rules"] = clean
            self._save_locked()

    def get_monitor_prefs(self) -> dict[str, bool]:
        defaults = _empty_data()["monitor_prefs"]
        with self._lock:
            cur = self._data.get("monitor_prefs")
            if not isinstance(cur, dict):
                return dict(defaults)
            return {k: bool(cur.get(k, defaults[k])) for k in defaults}

    def set_monitor_prefs(
        self,
        *,
        enabled: bool | None = None,
        auto_skip_ads: bool | None = None,
        skip_intros: bool | None = None,
        auto_dismiss_popups: bool | None = None,
        proactive_alerts: bool | None = None,
        auto_next_reels: bool | None = None,
    ) -> dict[str, bool]:
        defaults = _empty_data()["monitor_prefs"]
        updates = {
            "enabled": enabled,
            "auto_skip_ads": auto_skip_ads,
            "skip_intros": skip_intros,
            "auto_dismiss_popups": auto_dismiss_popups,
            "proactive_alerts": proactive_alerts,
            "auto_next_reels": auto_next_reels,
        }
        with self._lock:
            cur = dict(self._data.get("monitor_prefs") or defaults)
            for k, v in updates.items():
                if v is not None:
                    cur[k] = bool(v)
            clean = {k: bool(cur.get(k, defaults[k])) for k in defaults}
            self._data["monitor_prefs"] = clean
            self._save_locked()
            return dict(clean)

    # --- Navigation Routes ---
    def get_routes(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in (self._data.get("routes") or [])]

    def set_routes(self, routes: list[dict]) -> None:
        clean = [dict(r) for r in (routes or [])[-MAX_ROUTES:] if isinstance(r, dict)]
        with self._lock:
            self._data["routes"] = clean
            self._save_locked()

    # --- Chat Watch Memory ---
    def get_watch_memory(self) -> dict[str, dict]:
        now = time.time()
        with self._lock:
            out: dict[str, dict] = {}
            for k, rec in (self._data.get("watch_memory") or {}).items():
                if isinstance(rec, dict) and (now - float(rec.get("updated_ts") or 0.0)) < WATCH_TTL_SECONDS:
                    out[str(k)] = dict(rec)
            return out

    def set_watch_memory(self, mem_map: dict[str, dict]) -> None:
        now = time.time()
        kept = {
            str(k): dict(v) for k, v in (mem_map or {}).items()
            if isinstance(v, dict) and (now - float(v.get("updated_ts") or 0.0)) < WATCH_TTL_SECONDS
        }
        if len(kept) > MAX_WATCH_CONTACTS:
            kept = dict(sorted(kept.items(), key=lambda kv: float(kv[1].get("updated_ts") or 0.0))[-MAX_WATCH_CONTACTS:])
        with self._lock:
            self._data["watch_memory"] = kept
            self._save_locked()

    # --- UI Prefs ---
    def get_ui_prefs(self) -> dict:
        with self._lock:
            return dict(self._data.get("ui_prefs") or {})

    def update_ui_prefs(self, **kwargs) -> None:
        allowed = {"mascot_x", "top", "mode", "operating_mode", "muted", "live_fps", "spoken_speed", "voice", "custom_instructions", "onboarding_done"}
        with self._lock:
            prefs = dict(self._data.get("ui_prefs") or {})
            changed = False
            for k, v in kwargs.items():
                if k not in allowed:
                    continue
                if prefs.get(k) != v:
                    prefs[k] = v
                    changed = True
            if changed:
                self._data["ui_prefs"] = prefs
                self._save_locked()

    def get_runtime_prefs(self) -> dict:
        valid_voices = {"Aoede", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Zephyr"}
        with self._lock:
            prefs = dict(self._data.get("ui_prefs") or {})
        try:
            fps = round(max(0.1, min(2.0, float(prefs.get("live_fps", 0.5)))), 2)
        except (TypeError, ValueError):
            fps = 0.5
        try:
            speed = round(max(0.75, min(1.50, float(prefs.get("spoken_speed", 1.0)))), 2)
        except (TypeError, ValueError):
            speed = 1.0
        raw_voice = str(prefs.get("voice") or "Aoede").strip()
        voice = raw_voice if raw_voice in valid_voices else "Aoede"
        custom = str(prefs.get("custom_instructions") or "").strip()[:2000]
        raw_op = str(prefs.get("operating_mode") or "drive").strip().lower()
        op_mode = raw_op if raw_op in ("drive", "background") else "drive"
        return {"live_fps": fps, "spoken_speed": speed, "voice": voice, "custom_instructions": custom, "operating_mode": op_mode}

    def set_runtime_prefs(
        self,
        *,
        live_fps: float | None = None,
        spoken_speed: float | None = None,
        voice: str | None = None,
        custom_instructions: str | None = None,
        operating_mode: str | None = None,
    ) -> dict:
        valid_voices = {"Aoede", "Puck", "Charon", "Kore", "Fenrir", "Leda", "Orus", "Zephyr"}
        updates: dict = {}
        if live_fps is not None:
            try:
                updates["live_fps"] = round(max(0.1, min(2.0, float(live_fps))), 2)
            except (TypeError, ValueError):
                pass
        if spoken_speed is not None:
            try:
                updates["spoken_speed"] = round(max(0.75, min(1.50, float(spoken_speed))), 2)
            except (TypeError, ValueError):
                pass
        if voice is not None:
            v = str(voice).strip()
            if v in valid_voices:
                updates["voice"] = v
        if custom_instructions is not None:
            updates["custom_instructions"] = str(custom_instructions).strip()[:2000]
        if operating_mode is not None:
            om = str(operating_mode).strip().lower()
            if om in ("drive", "background"):
                updates["operating_mode"] = om
        if updates:
            self.update_ui_prefs(**updates)
        return self.get_runtime_prefs()

    # --- Startup Context ---
    def build_startup_context(self, max_chars: int = 1800) -> str:
        with self._lock:
            sp = dict(self._data.get("style_profile") or {})
            mems = list(self._data.get("memories") or [])
            act = self._prune_activity_locked()
            beh_sum = self.get_behavior_summary()
            rules = list(self._data.get("monitor_rules") or [])
        if not (sp or mems or act or beh_sum or rules):
            return ""
        lines = [
            "[USER STYLE, PREFERENCES, BEHAVIOR & LAST-24H ACTIVITY]",
            "Apply the saved communication style ONLY to casual conversation and the final reply after a task finishes. During active multi-step tasks, tool execution, errors, or blockers, stay calm, respectful, and SILENT — NEVER roast, joke, scold, or narrate intermediate steps. Do NOT re-run old actions or assume previous apps/windows are still open — always check the live screen first.",
        ]
        if sp:
            labels = {
                "language": "Language",
                "slang": "Slang",
                "tone": "Tone",
                "freedom_level": "Freedom to talk level",
                "verbosity": "Reply length",
                "custom_notes": "Style notes",
            }
            lines.append("Permanent communication style:")
            for k in _STYLE_FIELDS:
                if sp.get(k):
                    lines.append(f"- {labels[k]}: {sp[k]}")
        if mems:
            lines.append("Preferences:")
            for m in mems[-20:]:
                key = str(m.get("key") or "").strip()
                val = str(m.get("value") or "").strip()
                lines.append(f"- {key}: {val}" if key else f"- {val}")
        if beh_sum:
            lines.append(f"Observed habits: {beh_sum}")
        if rules:
            lines.append(f"Active saved monitor rule(s): {len(rules)}.")
        if act:
            lines.append("Last 24h actions:")
            for e in act[-10:]:
                hhmm = time.strftime("%H:%M", time.localtime(float(e.get("ts") or 0.0)))
                lines.append(f"- [{hhmm}] {e['text']}")
        return "\n".join(lines)[:max_chars]

    def get_form_profile(self) -> dict[str, str]:
        with self._lock:
            return dict(self._data.get("form_profile") or {})

    def save_form_profile(self, updates: dict, clear_missing: bool = False) -> dict:
        import jarvis_forms
        accepted, rejected = jarvis_forms.validate_profile_updates(updates)
        with self._lock:
            cur = {} if clear_missing else dict(self._data.get("form_profile") or {})
            for k, v in accepted.items():
                cur[k] = v
            self._data["form_profile"] = cur
            self._save_locked()
            return {"ok": True, "profile": dict(cur), "saved_keys": list(accepted.keys()), "rejected_keys": rejected}

    def clear_form_profile(self) -> dict:
        with self._lock:
            self._data["form_profile"] = {}
            self._save_locked()
            return {"ok": True, "cleared": True}


STATE = JarvisStateStore()

MEMORY_TOOLS = [
    {
        "name": "remember_fact",
        "description": (
            "Save a lasting user preference or habit locally (e.g., preferred bank, language, browser, contact alias, reply style). "
            "Do NOT save random chatter, temporary facts, passwords, OTPs, card numbers, or API keys."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "value": {"type": "STRING", "description": "User preference to remember across restarts."},
                "key": {"type": "STRING", "description": "Optional short label (e.g. 'preferred_bank', 'language', 'reply_style') to update in place."},
            },
            "required": ["value"],
        },
    },
    {
        "name": "set_communication_style",
        "description": (
            "Permanently save how Jarvis should talk to this user across restarts: language (e.g. Telugu/Tenglish/English/Hindi), "
            "slang style, tone, freedom-to-talk level (e.g. high/medium/low, casual banter/jokes/roasting allowed), reply length, and custom style notes. "
            "Pass only the fields to update; pass an empty string '' to clear a field."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "language": {"type": "STRING", "description": "Preferred spoken/reply language(s), e.g. 'Tenglish (Telugu + English)'."},
                "slang": {"type": "STRING", "description": "Preferred slang style, e.g. 'casual Telugu slang', 'Hyderabadi', or 'none'."},
                "tone": {"type": "STRING", "description": "Tone/persona, e.g. 'friendly close buddy', 'playful', 'professional'."},
                "freedom_level": {"type": "STRING", "description": "How freely Jarvis can talk, e.g. 'high' (casual/jokes/frank), 'medium', or 'low' (formal)."},
                "verbosity": {"type": "STRING", "description": "Reply length, e.g. 'short and crisp', 'normal', 'detailed'."},
                "custom_notes": {"type": "STRING", "description": "Any other lasting communication instruction (e.g. 'call me bro')."},
            },
        },
    },
    {
        "name": "list_memories",
        "description": "View permanent communication style, saved user preferences, observed behavior summary, and meaningful actions from the last 24 hours. Pass optional `query` for semantic search across saved memories.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Optional concept or phrase to semantically search saved preferences."},
            },
        },
    },
    {
        "name": "forget_fact",
        "description": "Remove a saved preference matching `query`, or clear preferences, 24h activity, and behavior stats when `clear_all=true`.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Keyword or key of the saved preference to remove."},
                "clear_all": {"type": "BOOLEAN", "description": "True to erase saved preferences, 24h activity, and behavior stats."},
            },
        },
    },
]
