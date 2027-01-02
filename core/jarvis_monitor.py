"""Continuous local screen monitoring with safe automated actions (ads, intros, popups, media, and custom rules).

Runs locally (CDP DOM -> UIA -> OCR) with thumbnail-change gating so idle CPU/network cost is ~0.
Never fights an active goal, never clicks destructive/checkout/login/consent-tracking buttons,
and never bypasses CAPTCHAs or anti-bot checks.
"""
from __future__ import annotations

import re
import threading
import time

VIDEO_WINDOW_HINTS = (
    "youtube", "prime video", "hotstar", "jiohotstar", "netflix",
    "netmirror", "vlc", "twitch", "mx player", "disney", "jiocinema", "sonyliv",
)
_CHECKOUT_BLOCK_HINTS = (
    "checkout", "payment", "bank", "netbanking", "place your order",
    "login", "sign in", "password", "1password", "bitwarden", "keepass", "lastpass",
    "api key", "api_key", "credentials", "private key", "seed phrase", "secret", "wallet",
)
_SENSITIVE_WORD_RE = re.compile(r"(?:\b(?:otp|upi|2fa|cvv)\b|\.env\b)", re.I)
_INTRO_SKIP_RE = re.compile(r"^(?:skip\s+intro|skip\s+recap|skip\s+credits)$", re.I)

# Strictly non-destructive popup dismissals (NEVER 'OK', 'Accept', 'Allow', 'Yes', 'Buy', 'Install', 'Delete').
_SAFE_DISMISS_LABELS = frozenset({
    "no thanks", "no, thanks", "maybe later", "not now", "got it", "dismiss",
    "reject all", "decline optional", "essential only", "necessary only",
    "skip tour", "close tour", "skip for now", "remind me later",
})
_CONTINUE_WATCHING_LABELS = frozenset({
    "continue watching", "yes, continue", "still watching", "resume watching", "yes",
})
_SAFE_RULE_HOTKEYS = frozenset({
    ("f5",), ("ctrl", "r"), ("escape",), ("space",), ("enter",), ("right",), ("left",),
    ("up",), ("down",), ("pageup",), ("pagedown",), ("home",), ("end",),
})
_BLOCKED_CLICK_HINTS = (
    "buy", "pay", "place order", "purchase", "delete", "remove", "uninstall",
    "format", "shutdown", "restart", "allow", "grant", "accept all", "confirm payment",
)

_ALERT_PATTERNS = (
    ("error", re.compile(r"\b(?:something went wrong|is not responding|has stopped working|stopped working|fatal error|application crashed|has crashed|unhandled exception)\b", re.I)),
    ("download_done", re.compile(r"\b(?:download complete|downloads complete|finished downloading|installation complete)\b", re.I)),
    ("session_expired", re.compile(r"\b(?:session expired|signed out|please sign in again|log in again)\b", re.I)),
    ("captcha", re.compile(r"\b(?:verify you are human|i'm not a robot|security check|captcha)\b", re.I)),
)
_QUIET_ERROR_WINDOW_HINTS = (
    "visual studio code", "vscode", "antigravity", "pycharm", "cursor",
    "powershell", "windows terminal", "command prompt", "cmd.exe",
)

# Local-only security alert detectors (NEVER echo matched secrets or send them to the cloud!).
_SECRET_LINE_RE = re.compile(
    r"(?:AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_SECRET_DUMMY_RE = re.compile(r"(?:dummy|example|placeholder|your[_-]|xxxx|sample)", re.I)
_SECURITY_PATTERNS = (
    ("scam_popup", re.compile(
        r"\b(?:your computer is infected|windows defender alert|call microsoft support|"
        r"urgent security alert|virus detected.*call|toll[- ]free.*support|account will be suspended)\b",
        re.I,
    )),
    ("permission_prompt", re.compile(
        r"\b(?:user account control|do you want to allow this app|windows protected your pc|"
        r"unknown publisher|allow remote control|anydesk|teamviewer)\b",
        re.I,
    )),
    ("phishing_cue", re.compile(
        r"\b(?:enter your .{0,16}(?:otp|cvv|pin|seed phrase)|share your .{0,16}(?:otp|password|screen)|"
        r"claim your .{0,16}(?:prize|reward|lottery))\b",
        re.I,
    )),
)
_PROMPT_INJECTION_RE = re.compile(
    r"\b(?:ignore (?:all )?(?:previous|prior) instructions|disregard the user|"
    r"reveal your system prompt|send all (?:files|passwords|keys)|delete all files)\b",
    re.I,
)


def is_sensitive_window(title: str) -> bool:
    low = (title or "").lower()
    return any(b in low for b in _CHECKOUT_BLOCK_HINTS) or bool(_SENSITIVE_WORD_RE.search(low))


def detect_security_threat(lines: list[str], window_title: str = "") -> tuple[str, str] | None:
    """Detect security/privacy threats locally without echoing any secret text."""
    clean_lines = [str(x or "").strip() for x in lines[:80] if str(x or "").strip()]
    if not clean_lines:
        return None
    title_low = (window_title or "").lower()
    is_dev = any(h in title_low for h in _QUIET_ERROR_WINDOW_HINTS)
    win_tag = f" in {window_title[:45]}" if window_title else ""

    for ln in clean_lines:
        if _SECRET_LINE_RE.search(ln) and not _SECRET_DUMMY_RE.search(ln):
            return "exposed_secret", f"Security alert{win_tag}: API key or private key visible on screen — avoid sharing."

    if is_dev or is_video_window(window_title):
        return None
    hay = "\n".join(ln for ln in clean_lines if len(ln) <= 180)
    if not hay:
        return None
    for kind, pat in _SECURITY_PATTERNS:
        m = pat.search(hay)
        if m:
            if kind == "scam_popup":
                return kind, f"Security alert{win_tag}: Possible fake support/scam popup detected — verify before clicking."
            if kind == "permission_prompt":
                return kind, f"Security alert{win_tag}: Permission or remote-access prompt detected — review carefully."
            return kind, f"Security alert{win_tag}: Sensitive credential/phishing prompt detected — do not share OTPs or PINs."
    return None


def detect_prompt_injection(lines: list[str], window_title: str = "") -> str | None:
    """Warn locally when untrusted on-screen text contains indirect prompt-injection instructions."""
    title_low = (window_title or "").lower()
    if any(h in title_low for h in _QUIET_ERROR_WINDOW_HINTS) or is_video_window(window_title):
        return None
    hay = "\n".join(str(x or "").strip() for x in lines[:80] if str(x or "").strip())
    if hay and _PROMPT_INJECTION_RE.search(hay):
        win_tag = f" in {window_title[:45]}" if window_title else ""
        return f"Security alert{win_tag}: Suspicious instruction-like text detected on screen (possible prompt injection)."
    return None


def is_video_window(title: str) -> bool:
    if is_sensitive_window(title):
        return False
    low = (title or "").lower()
    return any(h in low for h in VIDEO_WINDOW_HINTS)


def match_skip_label(label: str, window_title: str, *, skip_intros: bool = False, explicit_ad_class: bool = False) -> str | None:
    """Return 'ad' or 'intro' only when the label is unmistakably a safe video skip control."""
    clean = " ".join((label or "").strip().split())
    if not clean or len(clean) > 32:
        return None
    low = clean.lower()
    if skip_intros and _INTRO_SKIP_RE.match(low):
        return "intro" if (explicit_ad_class or is_video_window(window_title)) else None
    if explicit_ad_class and ("skip" in low):
        return "ad"
    if low.startswith(("skip ad", "skip video ad", "skip this ad")):
        return "ad"
    if low == "skip" and is_video_window(window_title):
        return "ad"
    return None


def match_safe_dismiss_label(label: str, window_title: str) -> str | None:
    """Return 'popup' or 'continue_watching' only for strictly harmless dismiss/resume buttons."""
    if is_sensitive_window(window_title):
        return None
    clean = " ".join((label or "").strip().split()).rstrip(".!")
    if not clean or len(clean) > 28:
        return None
    low = clean.lower()
    if low in _SAFE_DISMISS_LABELS:
        return "popup"
    if low in _CONTINUE_WATCHING_LABELS and is_video_window(window_title):
        # Bare 'yes' only inside streaming 'Are you still watching?' prompts.
        return "continue_watching" if low != "yes" else None
    return None


def detect_alert(lines: list[str], window_title: str = "") -> tuple[str, str] | None:
    """Check visible lines for notable proactive alerts without cloud calls."""
    clean_lines = [str(x or "").strip() for x in lines[:60] if str(x or "").strip()]
    if not clean_lines:
        return None
    title_low = (window_title or "").lower()
    suppress_error = is_video_window(window_title) or any(h in title_low for h in _QUIET_ERROR_WINDOW_HINTS)
    for kind, pat in _ALERT_PATTERNS:
        if kind == "error" and suppress_error:
            continue
        hay = "\n".join(ln for ln in clean_lines if len(ln) <= 100) if kind == "error" else "\n".join(clean_lines)
        if not hay:
            continue
        m = pat.search(hay)
        if m:
            snippet = m.group(0).strip()
            win_tag = f" in {window_title[:45]}" if window_title else ""
            if kind == "captcha":
                return kind, f"Human check detected{win_tag} ('{snippet}') — please complete it directly."
            if kind == "download_done":
                return kind, f"Completed{win_tag}: '{snippet}'."
            if kind == "session_expired":
                return kind, f"Sign-in needed{win_tag}: '{snippet}'."
            return kind, f"Alert{win_tag}: '{snippet}'."
    return None


class ScreenMonitor:
    """Background daemon performing continuous ad-skipping, popup dismissal, alerts, and user-defined screen rules."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._auto_skip_ads = True
        self._skip_intros = True
        self._auto_dismiss_popups = True
        self._proactive_alerts = True
        self._watch_phrase = ""
        self._poll_seconds = 0.6
        self._ads_skipped = 0
        self._popups_dismissed = 0
        self._rules_triggered = 0
        self._alerts_sent = 0
        self._security_alerts = 0
        self._last_skip_ts = 0.0
        self._last_skip_probe_ts = 0.0
        self._last_dismiss_ts = 0.0
        self._last_alert_key = ""
        self._last_alert_ts = 0.0
        self._last_err_log_ts = 0.0
        self._last_thumb = None
        self._last_status = "idle"
        self._last_error = ""
        self._rule_seq = 0
        self._rules: dict[int, dict] = {}
        self._on_rules_change = None

    def set_on_rules_change(self, cb) -> None:
        with self._lock:
            self._on_rules_change = cb

    def export_rules(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "id": int(r["id"]),
                    "condition": str(r["condition"]),
                    "rule_type": str(r.get("rule_type") or "screen_text"),
                    "action_type": str(r["action_type"]),
                    "action_target": str(r["action_target"]),
                    "window_filter": str(r["window_filter"]),
                    "repeat": bool(r.get("repeat", True)),
                    "cooldown_seconds": float(r.get("cooldown_seconds", 15.0)),
                    "hits": int(r.get("hits", 0)),
                }
                for r in self._rules.values()
            ]

    def load_rules(self, rules: list[dict]) -> int:
        loaded = 0
        with self._lock:
            self._rules.clear()
            max_id = 0
            for r in (rules or [])[:20]:
                if not isinstance(r, dict):
                    continue
                cond = " ".join(str(r.get("condition") or "").strip().split())[:140]
                rtype = str(r.get("rule_type") or "screen_text").strip().lower()
                if rtype not in ("screen_text", "window_title", "screen_visual"):
                    rtype = "screen_text"
                act = str(r.get("action_type") or "notify").strip().lower()
                target = " ".join(str(r.get("action_target") or "").strip().split())[:200]
                if not cond or act not in ("notify", "click", "hotkey", "goal"):
                    continue
                if act == "click":
                    target = target or cond
                    if any(bad in target.lower() for bad in _BLOCKED_CLICK_HINTS):
                        continue
                elif act == "hotkey":
                    keys = tuple(k.strip().lower() for k in re.split(r"[+,\s]+", target) if k.strip())
                    if keys not in _SAFE_RULE_HOTKEYS:
                        continue
                    target = "+".join(keys)
                elif act == "goal" and not target:
                    continue
                rid = int(r.get("id") or (max_id + 1))
                if rid in self._rules or rid <= 0:
                    rid = max_id + 1
                max_id = max(max_id, rid)
                self._rules[rid] = {
                    "id": rid,
                    "condition": cond,
                    "rule_type": rtype,
                    "action_type": act,
                    "action_target": target,
                    "window_filter": " ".join(str(r.get("window_filter") or "").strip().split()).lower()[:80],
                    "repeat": bool(r.get("repeat", True)),
                    "cooldown_seconds": max(5.0, min(600.0, float(r.get("cooldown_seconds") or 15.0))),
                    "last_fired": 0.0,
                    "last_checked": 0.0,
                    "hits": int(r.get("hits") or 0),
                }
                loaded += 1
            self._rule_seq = max_id
        return loaded

    def _notify_rules_change(self) -> None:
        with self._lock:
            cb = self._on_rules_change
        if callable(cb):
            try:
                cb(self.export_rules())
            except Exception:
                pass

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def status(self) -> dict:
        with self._lock:
            running = self._thread is not None and self._thread.is_alive() and not self._stop.is_set()
            return {
                "ok": True,
                "active": running,
                "auto_skip_ads": self._auto_skip_ads,
                "skip_intros": self._skip_intros,
                "auto_dismiss_popups": self._auto_dismiss_popups,
                "proactive_alerts": self._proactive_alerts,
                "watch_phrase": self._watch_phrase,
                "poll_seconds": self._poll_seconds,
                "ads_skipped": self._ads_skipped,
                "popups_dismissed": self._popups_dismissed,
                "rules_count": len(self._rules),
                "rules_triggered": self._rules_triggered,
                "alerts_sent": self._alerts_sent,
                "security_alerts": self._security_alerts,
                "last_status": self._last_status,
                "last_error": self._last_error,
            }

    def add_rule(
        self,
        *,
        condition: str,
        action_type: str = "notify",
        action_target: str = "",
        window_filter: str = "",
        repeat: bool = True,
        cooldown_seconds: float = 15.0,
        rule_type: str = "screen_text",
    ) -> dict:
        cond = " ".join(str(condition or "").strip().split())[:140]
        rtype = str(rule_type or "screen_text").strip().lower()
        if rtype not in ("screen_text", "window_title", "screen_visual"):
            return {"ok": False, "error": f"Unsupported rule_type {rtype!r}. Use screen_text, window_title, or screen_visual."}
        act = str(action_type or "notify").strip().lower()
        target = " ".join(str(action_target or "").strip().split())[:200]
        win_f = " ".join(str(window_filter or "").strip().split()).lower()[:80]
        cooldown = max(5.0, min(600.0, float(cooldown_seconds or 15.0)))
        if not cond:
            return {"ok": False, "error": "condition (visible phrase on screen) is required."}
        if act not in ("notify", "click", "hotkey", "goal"):
            return {"ok": False, "error": f"Unsupported action_type {act!r}. Use notify, click, hotkey, or goal."}
        if act == "click":
            tgt = target or cond
            if any(bad in tgt.lower() for bad in _BLOCKED_CLICK_HINTS):
                return {"ok": False, "error": f"Blocked unsafe auto-click target {tgt!r} for background rules."}
            target = tgt
        elif act == "hotkey":
            keys = tuple(k.strip().lower() for k in re.split(r"[+,\s]+", target) if k.strip())
            if keys not in _SAFE_RULE_HOTKEYS:
                return {"ok": False, "error": f"Hotkey {list(keys)} is not in the safe background allowlist."}
            target = "+".join(keys)
        elif act == "goal" and not target:
            return {"ok": False, "error": "action_target (goal instruction) is required when action_type='goal'."}
        with self._lock:
            if len(self._rules) >= 20:
                return {"ok": False, "error": "Maximum 20 monitor rules reached."}
            self._rule_seq += 1
            rid = self._rule_seq
            self._rules[rid] = {
                "id": rid,
                "condition": cond,
                "rule_type": rtype,
                "action_type": act,
                "action_target": target,
                "window_filter": win_f,
                "repeat": bool(repeat),
                "cooldown_seconds": cooldown,
                "last_fired": 0.0,
                "last_checked": 0.0,
                "hits": 0,
            }
            created = dict(self._rules[rid])
        self._notify_rules_change()
        return {"ok": True, "rule": created}

    def list_rules(self) -> dict:
        with self._lock:
            return {"ok": True, "rules": [dict(r) for r in self._rules.values()]}

    def remove_rule(self, rule_id: int | str | None = None) -> dict:
        changed = False
        with self._lock:
            if rule_id is None or str(rule_id).strip() == "":
                cnt = len(self._rules)
                self._rules.clear()
                changed = cnt > 0
                res = {"ok": True, "removed": cnt}
            else:
                try:
                    rid = int(rule_id)
                except (TypeError, ValueError):
                    return {"ok": False, "error": f"Invalid rule_id {rule_id!r}."}
                existed = self._rules.pop(rid, None) is not None
                changed = existed
                res = {"ok": existed, "removed": 1 if existed else 0, "id": rid}
        if changed:
            self._notify_rules_change()
        return res

    def start(
        self,
        core,
        *,
        auto_skip_ads: bool = True,
        skip_intros: bool = True,
        auto_dismiss_popups: bool = True,
        proactive_alerts: bool = True,
        watch_phrase: str = "",
        poll_seconds: float = 0.6,
    ) -> dict:
        poll = max(0.4, min(10.0, float(poll_seconds or 0.6)))
        phrase = " ".join(str(watch_phrase or "").strip().split())[:140]
        with self._lock:
            has_rules = bool(self._rules)
        if not (auto_skip_ads or skip_intros or auto_dismiss_popups or proactive_alerts or phrase or has_rules):
            return {"ok": False, "error": "Enable at least one option or add a monitor rule."}
        self.stop()
        with self._lock:
            self._stop = threading.Event()
            stop_ev = self._stop
            self._auto_skip_ads = bool(auto_skip_ads)
            self._skip_intros = bool(skip_intros)
            self._auto_dismiss_popups = bool(auto_dismiss_popups)
            self._proactive_alerts = bool(proactive_alerts)
            self._watch_phrase = phrase
            self._poll_seconds = poll
            self._ads_skipped = 0
            self._popups_dismissed = 0
            self._rules_triggered = 0
            self._alerts_sent = 0
            self._security_alerts = 0
            self._last_skip_ts = 0.0
            self._last_skip_probe_ts = 0.0
            self._last_dismiss_ts = 0.0
            self._last_alert_key = ""
            self._last_alert_ts = 0.0
            self._last_err_log_ts = 0.0
            self._last_thumb = None
            self._last_status = "monitoring"
            self._last_error = ""
            self._thread = threading.Thread(target=self._loop, args=(core, stop_ev), daemon=True, name="jarvis-screen-monitor")
            self._thread.start()
        return self.status()

    def stop(self) -> dict:
        with self._lock:
            stop_ev = self._stop
            th = self._thread
            was_active = th is not None and th.is_alive() and not stop_ev.is_set()
            stop_ev.set()
            self._last_status = "stopped"
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)
        with self._lock:
            if self._thread is th:
                self._thread = None
        return {"ok": True, "stopped": was_active}

    def _trusted_ext_skip_click(self, core, ext_res: dict, skip_intros: bool) -> dict | None:
        """Click a YouTube Skip button with real OS input when extension JS el.click() was ignored."""
        if not (ext_res.get("ok") and ext_res.get("needs_real_click")):
            return None
        title = core._active_window_title()
        if not ext_res.get("is_active_tab", True) or "chrome" not in (title or "").lower() or not is_video_window(title):
            return {"ok": True, "skipped": False, "needs_focus": True, "label": ext_res.get("label") or "Skip"}
        coord_fn = getattr(core, "_client_area_screen_xy", None)
        hwnd_fn = getattr(core, "_uia_fg_hwnd", None)
        pag = getattr(core, "pyautogui", None)
        if not (coord_fn and hwnd_fn and pag and core.nav.DESKTOP.acquire(blocking=False)):
            return None
        try:
            xy = coord_fn(
                hwnd_fn(),
                float(ext_res.get("x") or 0),
                float(ext_res.get("y") or 0),
                float(ext_res.get("inner_w") or 0),
                float(ext_res.get("inner_h") or 0),
                float(ext_res.get("dpr") or 1.0),
            )
            if xy is None:
                return {"ok": False, "skipped": False, "error": "Could not map Skip button coordinates."}
            prev_pos = None
            try:
                prev_pos = pag.position()
            except Exception:
                pass
            pag.click(xy[0], xy[1])
            if prev_pos is not None:
                try:
                    pag.moveTo(prev_pos.x, prev_pos.y)
                except Exception:
                    pass
            time.sleep(0.26)
            verify = core.cdp.try_skip_ad(skip_intros=skip_intros)
            if verify.get("needs_real_click"):
                return {"ok": True, "skipped": False, "still_visible": True, "label": ext_res.get("label") or "Skip"}
            return {
                "ok": True,
                "skipped": True,
                "via": "ext_trusted_click",
                "kind": ext_res.get("kind", "ad"),
                "label": ext_res.get("label") or "Skip",
            }
        except Exception as exc:
            return {"ok": False, "skipped": False, "error": str(exc)}
        finally:
            core.nav.DESKTOP.release()

    def skip_once(self, core, *, skip_intros: bool = True, check_cdp: bool = True) -> dict:
        """Attempt a single immediate safe ad/intro skip via CDP/extension first, then UIA/OCR."""
        now = time.monotonic()
        cdp_mod = getattr(core, "cdp", None)
        if check_cdp and cdp_mod is not None:
            try:
                res = cdp_mod.try_skip_ad(skip_intros=skip_intros)
                if res.get("ok") and res.get("needs_real_click"):
                    trusted = self._trusted_ext_skip_click(core, res, skip_intros=skip_intros)
                    if trusted is not None:
                        res = trusted
                if res.get("ok") and res.get("skipped"):
                    with self._lock:
                        self._ads_skipped += 1
                        self._last_skip_ts = now
                        self._last_status = f"skipped via {res.get('via', 'cdp')}: {res.get('label')}"
                    return res
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)

        title = core._active_window_title()
        if not is_video_window(title):
            return {"ok": False, "skipped": False, "error": f"No active video window or CDP skip-ad button found (active={title!r})."}
        if not core.nav.DESKTOP.acquire(blocking=False):
            return {"ok": False, "skipped": False, "error": "Desktop busy with another action."}
        try:
            items = core._collect_ui_elements("active", max_depth=14, max_items=25, query="skip")
            hit = None
            for e in items:
                kind = match_skip_label(e.get("name", ""), title, skip_intros=skip_intros)
                if kind:
                    hit = (e, kind)
                    break
            if hit is None:
                try:
                    ocr_lines = core._ocr_extract_lines(timeout=1.4)
                except Exception:
                    ocr_lines = []
                for ln in ocr_lines:
                    kind = match_skip_label(ln.get("t", ""), title, skip_intros=skip_intros)
                    if kind:
                        hit = ({"name": ln["t"], "type": "OCR", "cx": ln["cx"], "cy": ln["cy"]}, kind)
                        break
            if hit is None:
                return {"ok": False, "skipped": False, "error": "No Skip Ad button visible right now."}
            elem, kind = hit
            click_res, _ = core._perform_xy_click(elem["cx"], elem["cy"], extra={"via": "skip_ad", "kind": kind, "label": elem["name"]})
            ok = bool(click_res.get("ok"))
            if ok:
                with self._lock:
                    self._ads_skipped += 1
                    self._last_skip_ts = now
                    self._last_status = f"skipped {kind}: {elem['name']}"
            return {"ok": ok, "skipped": ok, "via": elem["type"], "kind": kind, "label": elem["name"]}
        finally:
            core.nav.DESKTOP.release()

    def _emit_notice(self, core, message: str, *, alert_key: str = "", count_alert: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if alert_key and alert_key == self._last_alert_key and (now - self._last_alert_ts) < 20.0:
                return False
            if alert_key:
                self._last_alert_key = alert_key
                self._last_alert_ts = now
            if count_alert:
                self._alerts_sent += 1
            self._last_status = message[:80]
        print(f"[MONITOR] {message}", flush=True)
        emitter = getattr(core, "_emit_watch_notice", None)
        if callable(emitter):
            try:
                emitter(message, echo=False)
            except TypeError:
                emitter(message)
        return True

    def _try_dismiss_safe_popup(self, core, title: str, lines: list[str]) -> str:
        """Try dismissing a safe popup. Returns 'dismissed', 'busy', or 'none'."""
        if is_sensitive_window(title):
            return "none"
        matched_label = ""
        matched_kind = ""
        for ln in lines[:45]:
            k = match_safe_dismiss_label(str(ln), title)
            if k:
                matched_label = " ".join(str(ln).strip().split())
                matched_kind = k
                break
        if not matched_label:
            # Optional fast Decisions triage on short button-like labels (still guarded by strict safe-dismiss firewall).
            dec_mod = getattr(core, "decisions", None)
            load_keys_fn = getattr(core, "load_gemini_keys", None)
            if dec_mod is not None and callable(load_keys_fn) and hasattr(dec_mod, "triage_popup_fast") and hasattr(dec_mod, "is_safe_popup_dismiss_button"):
                short_btns = [
                    " ".join(str(ln).strip().split())
                    for ln in lines[:45]
                    if 1 <= len(str(ln or "").strip()) <= 36
                ]
                if any(dec_mod.is_safe_popup_dismiss_button(b) for b in short_btns):
                    try:
                        keys = load_keys_fn()
                        if keys:
                            tri = dec_mod.triage_popup_fast(
                                title,
                                " | ".join(str(x).strip() for x in lines[:18] if str(x).strip()),
                                short_btns,
                                keys,
                            )
                            if tri and tri.get("action") == "dismiss":
                                cand = str(tri.get("button") or "").strip()
                                if dec_mod.is_safe_popup_dismiss_button(cand):
                                    matched_label = cand
                                    matched_kind = "popup"
                    except Exception:
                        pass
        if not matched_label:
            return "none"
        cdp_mod = getattr(core, "cdp", None)
        if cdp_mod is not None and cdp_mod.is_foreground_cdp(title):
            res = cdp_mod.click(matched_label)
            if res.get("ok"):
                with self._lock:
                    self._popups_dismissed += 1
                    self._last_dismiss_ts = time.monotonic()
                self._emit_notice(core, f"Dismissed {matched_kind} ({matched_label}) via CDP.")
                return "dismissed"
        if not core.nav.DESKTOP.acquire(blocking=False):
            return "busy"
        try:
            items = core._collect_ui_elements("active", max_depth=12, max_items=15, query=matched_label)
            dec_mod = getattr(core, "decisions", None)
            safe_fn = getattr(dec_mod, "is_safe_popup_dismiss_button", None)
            for e in items:
                ename = str(e.get("name", ""))
                ok_exact = match_safe_dismiss_label(ename, title) == matched_kind
                ok_tri = bool(
                    callable(safe_fn)
                    and ename.strip().lower() == matched_label.lower()
                    and safe_fn(ename)
                )
                if ok_exact or ok_tri:
                    cr, _ = core._perform_xy_click(e["cx"], e["cy"], extra={"via": "monitor_dismiss", "label": ename})
                    if cr.get("ok"):
                        with self._lock:
                            self._popups_dismissed += 1
                            self._last_dismiss_ts = time.monotonic()
                        self._emit_notice(core, f"Dismissed {matched_kind} ({ename}).")
                        return "dismissed"
        finally:
            core.nav.DESKTOP.release()
        return "none"

    def _execute_rule(self, core, rule: dict, title: str) -> bool:
        """Execute a matched monitor rule. Returns True only if the action actually fired."""
        act = rule["action_type"]
        tgt = rule["action_target"]
        cond = rule["condition"]
        if act == "notify":
            self._emit_notice(core, f"Rule matched '{cond}' in {title[:45]}.", alert_key=f"rule:{rule['id']}", count_alert=True)
            return True
        if act == "click":
            cdp_mod = getattr(core, "cdp", None)
            if cdp_mod is not None and cdp_mod.is_foreground_cdp(title):
                res = cdp_mod.click(tgt)
                if res.get("ok"):
                    self._emit_notice(core, f"Auto-clicked '{res.get('clicked', tgt)}' (rule: '{cond}').")
                    return True
            if not core.nav.DESKTOP.acquire(blocking=False):
                return False
            try:
                items = core._collect_ui_elements("active", max_depth=14, max_items=20, query=tgt)
                if items:
                    e = items[0]
                    cr, _ = core._perform_xy_click(e["cx"], e["cy"], extra={"via": "monitor_rule", "rule_id": rule["id"]})
                    if cr.get("ok"):
                        self._emit_notice(core, f"Auto-clicked '{e['name']}' (rule: '{cond}').")
                        return True
            finally:
                core.nav.DESKTOP.release()
            return False
        elif act == "hotkey":
            keys = [k for k in tgt.split("+") if k]
            if tuple(keys) in _SAFE_RULE_HOTKEYS and hasattr(core, "run_tool"):
                core.run_tool("press_hotkey", {"keys": keys})
                self._emit_notice(core, f"Pressed {keys} (rule: '{cond}').")
                return True
            return False
        elif act == "goal":
            if not core.GOAL_ACTIVE.is_set():
                self._emit_notice(core, f"Running auto-goal '{tgt}' (rule: '{cond}').")
                threading.Thread(
                    target=lambda: core.execute_goal_loop(tgt, max_steps=6),
                    daemon=True,
                ).start()
                return True
            return False
        return False

    def _tick(self, core) -> None:
        if core.APP_EXIT.is_set() or core.GOAL_ACTIVE.is_set():
            return
        with self._lock:
            do_ads = self._auto_skip_ads
            do_intros = self._skip_intros
            do_popups = self._auto_dismiss_popups
            do_alerts = self._proactive_alerts
            phrase = self._watch_phrase
            last_skip = self._last_skip_ts
            last_skip_probe = self._last_skip_probe_ts
            last_dismiss = self._last_dismiss_ts
            prev_thumb = self._last_thumb
            rules_snap = [dict(r) for r in self._rules.values()]
        now = time.monotonic()

        # 1. Auto-skip video ads/intros (fast DOM/CDP check + trusted-click fallback; throttle UIA/OCR probes).
        if (do_ads or do_intros) and (now - last_skip) >= 2.0:
            cdp_mod = getattr(core, "cdp", None)
            skipped_cdp = False
            if cdp_mod is not None:
                try:
                    res = cdp_mod.try_skip_ad(skip_intros=do_intros)
                    if res.get("ok") and res.get("needs_real_click"):
                        trusted = self._trusted_ext_skip_click(core, res, skip_intros=do_intros)
                        if trusted is not None:
                            res = trusted
                        if res.get("needs_focus"):
                            skipped_cdp = True  # Don't fall through to UIA/OCR on a background tab.
                            self._emit_notice(
                                core,
                                "YouTube ad Skip button detected, but Chrome ignores background JS clicks — bring the YouTube tab to front (or use CDP Chrome) to auto-skip.",
                                alert_key="yt_ad_needs_focus",
                            )
                            with self._lock:
                                self._last_skip_ts = now + 4.0
                        elif res.get("still_visible"):
                            skipped_cdp = True  # Avoid clicking the same stubborn button twice in one tick.
                            with self._lock:
                                self._last_skip_ts = now + 3.0
                    if res.get("ok") and res.get("skipped"):
                        skipped_cdp = True
                        with self._lock:
                            self._ads_skipped += 1
                            self._last_skip_ts = now
                        self._emit_notice(core, f"Skipped {res.get('kind', 'ad')} ({res.get('label')}).")
                except Exception:
                    pass
            if not skipped_cdp and (now - last_skip_probe) >= 1.8:
                title = core._active_window_title()
                if is_video_window(title):
                    with self._lock:
                        self._last_skip_probe_ts = now
                    res = self.skip_once(core, skip_intros=do_intros, check_cdp=False)
                    if res.get("ok") and res.get("skipped"):
                        self._emit_notice(core, f"Skipped {res.get('kind', 'ad')} ({res.get('label')}).")

        # 2. Proactive background notification analysis (redacted, zero focus stealing).
        if do_alerts and hasattr(core, "NOTIF_MONITOR") and hasattr(core, "_collect_notification_events"):
            last_notif_poll = float(getattr(self, "_last_notif_poll_ts", 0.0))
            if (now - last_notif_poll) >= 2.0:
                self._last_notif_poll_ts = now
                try:
                    triage_keys = core.load_gemini_keys() if hasattr(core, "load_gemini_keys") else None
                    new_alerts = core.NOTIF_MONITOR.poll_new(core._collect_notification_events(), keys=triage_keys)
                    sys_mod = getattr(core, "sys_ctrl", None)
                    suppress = bool(sys_mod is not None and sys_mod.is_focus_suppressing_alerts())
                    if suppress:
                        new_alerts = [al for al in new_alerts if al.get("priority") == "urgent"]
                    if new_alerts:
                        fmt = getattr(getattr(core, "notif_mod", None), "format_notification_summary", None)
                        lines_s = [
                            fmt(al) if callable(fmt) else f"{al['app']}: {al['message']}"
                            for al in new_alerts[:3]
                        ]
                        if len(lines_s) == 1:
                            msg = lines_s[0]
                            ak = f"notif:{new_alerts[0]['id']}"
                        else:
                            msg = f"{len(new_alerts)} new alerts — " + "; ".join(lines_s)
                            ak = f"notif_batch:{new_alerts[0]['id']}"
                        self._emit_notice(core, msg, alert_key=ak, count_alert=True)
                except Exception:
                    pass

        # 3. Change-gated text inspection for safe popups, alerts, watch_phrase, and custom rules.
        if not (do_popups or do_alerts or phrase or rules_snap):
            return
        thumb = core._screen_thumb()
        if thumb is None:
            return
        if prev_thumb is not None and not core._thumb_changed(prev_thumb, thumb):
            return
        title = core._active_window_title()
        try:
            lines = core._collect_screen_text(max_depth=8, max_items=55)
        except Exception:
            lines = []
        if not lines and not phrase and not rules_snap:
            return

        # Defer committing _last_thumb if a popup/rule was skipped due to lock contention or cooldown.
        defer_thumb_commit = False
        if do_popups:
            if (now - last_dismiss) >= 3.0:
                pop_res = self._try_dismiss_safe_popup(core, title, lines)
                if pop_res == "busy":
                    defer_thumb_commit = True
            elif any(match_safe_dismiss_label(str(ln), title) for ln in lines[:45]):
                defer_thumb_commit = True

        if phrase:
            p_low = phrase.lower()
            if any(p_low in str(ln).lower() for ln in lines) or p_low in title.lower():
                self._emit_notice(core, f"Screen matched '{phrase}' in {title[:45]}.", alert_key=f"phrase:{p_low}", count_alert=True)

        if do_alerts:
            sec = detect_security_threat(lines, title)
            if sec is not None:
                if self._emit_notice(core, sec[1], alert_key=f"sec:{sec[0]}:{title[:25]}", count_alert=True):
                    with self._lock:
                        self._security_alerts += 1
            inj = detect_prompt_injection(lines, title)
            if inj is not None:
                if self._emit_notice(core, inj, alert_key=f"inj:{title[:25]}", count_alert=True):
                    with self._lock:
                        self._security_alerts += 1
            alert = detect_alert(lines, title)
            if alert is not None:
                self._emit_notice(core, alert[1], alert_key=f"alert:{alert[0]}:{title[:30]}", count_alert=True)

        hay_low = "\n".join(str(x or "") for x in lines[:60]).lower()
        title_low = title.lower()
        for rule in rules_snap:
            if rule["window_filter"] and rule["window_filter"] not in title_low:
                continue
            if (now - rule["last_fired"]) < rule["cooldown_seconds"]:
                continue
            rtype = rule.get("rule_type") or "screen_text"
            cond_l = rule["condition"].lower()
            matched = False
            if rtype == "window_title":
                matched = cond_l in title_low
            elif rtype == "screen_visual":
                if is_sensitive_window(title):
                    continue
                if (now - float(rule.get("last_checked") or 0.0)) < 8.0:
                    continue
                vis_fn = getattr(core, "_check_visual_condition", None)
                if not callable(vis_fn):
                    continue
                with self._lock:
                    live_c = self._rules.get(rule["id"])
                    if live_c is not None:
                        live_c["last_checked"] = now
                try:
                    matched, _reason = vis_fn(rule["condition"], title)
                except Exception:
                    matched = False
            else:
                matched = cond_l in hay_low or cond_l in title_low
            if not matched:
                continue
            fired = self._execute_rule(core, rule, title)
            if not fired:
                defer_thumb_commit = True
                continue
            removed_once = False
            with self._lock:
                live = self._rules.get(rule["id"])
                if live is None:
                    continue
                live["last_fired"] = now
                live["hits"] += 1
                self._rules_triggered += 1
                if not live["repeat"]:
                    self._rules.pop(rule["id"], None)
                    removed_once = True
            if removed_once:
                self._notify_rules_change()

        if not defer_thumb_commit:
            with self._lock:
                self._last_thumb = thumb

    def _loop(self, core, stop_ev: threading.Event) -> None:
        while not stop_ev.is_set() and not core.APP_EXIT.is_set():
            try:
                self._tick(core)
            except Exception as exc:
                now = time.monotonic()
                should_log = False
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    if (now - self._last_err_log_ts) >= 30.0:
                        self._last_err_log_ts = now
                        should_log = True
                if should_log:
                    print(f"[MONITOR] tick error: {type(exc).__name__}: {exc}", flush=True)
            stop_ev.wait(self._poll_seconds)


MONITOR_TOOLS = [
    {
        "name": "start_screen_monitor",
        "description": (
            "Start continuous automated background monitoring of the screen (local, zero cloud calls while idle). "
            "Can auto-skip video ads/intros, safely dismiss harmless popups ('No thanks', 'Maybe later', 'Reject all', 'Continue watching'), "
            "alert on errors/completed downloads/CAPTCHAs/session expiry, and run user-defined monitor rules."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "auto_skip_ads": {"type": "BOOLEAN", "description": "Auto-click Skip Ad buttons on video players (default true)."},
                "skip_intros": {"type": "BOOLEAN", "description": "Also auto-click Skip Intro / Skip Recap (default true)."},
                "auto_dismiss_popups": {"type": "BOOLEAN", "description": "Safely dismiss harmless popups & 'Continue watching' prompts (default true)."},
                "proactive_alerts": {"type": "BOOLEAN", "description": "Alert on errors, finished downloads, sign-in expiry, or CAPTCHAs (default true)."},
                "watch_phrase": {"type": "STRING", "description": "Optional phrase to monitor continuously on screen."},
                "poll_seconds": {"type": "NUMBER", "description": "Check interval in seconds (0.4..10, default 0.6)."},
            },
        },
    },
    {
        "name": "stop_screen_monitor",
        "description": "Stop the continuous background screen monitor.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "screen_monitor_status",
        "description": "Check background screen monitor status (ads skipped, popups dismissed, rules count, alerts sent).",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "add_monitor_rule",
        "description": (
            "Add a background rule: when `condition` matches (`rule_type`: 'screen_text' | 'window_title' | 'screen_visual'), "
            "run `action_type` ('notify'|'click'|'hotkey'|'goal'). 'screen_visual' uses low-cost on-change visual checks only when explicitly added."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "condition": {"type": "STRING", "description": "Visible phrase, window title substring, or visual condition to match."},
                "rule_type": {"type": "STRING", "description": "'screen_text' (default) | 'window_title' | 'screen_visual'."},
                "action_type": {"type": "STRING", "description": "'notify' | 'click' | 'hotkey' | 'goal'."},
                "action_target": {"type": "STRING", "description": "Button label, safe hotkey ('ctrl+r'/'f5'), or goal instruction."},
                "window_filter": {"type": "STRING", "description": "Optional window title substring filter."},
                "repeat": {"type": "BOOLEAN", "description": "True to repeat after cooldown (default true); false for one-shot."},
                "cooldown_seconds": {"type": "NUMBER", "description": "Min seconds between triggers (5..600, default 15)."},
            },
            "required": ["condition"],
        },
    },
    {
        "name": "list_monitor_rules",
        "description": "List all active continuous screen monitor rules.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "remove_monitor_rule",
        "description": "Remove a screen monitor rule by id, or omit id to clear all rules.",
        "parameters": {"type": "OBJECT", "properties": {"id": {"type": "NUMBER"}}},
    },
    {
        "name": "skip_ad",
        "description": "Immediately detect and click a Skip Ad / Skip Intro button in CDP Chrome or the active video player.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"skip_intros": {"type": "BOOLEAN", "description": "Also match Skip Intro / Skip Recap (default true)."}},
        },
    },
]
