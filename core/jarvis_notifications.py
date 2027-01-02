"""Notification analyzer, secret/OTP redactor, and proactive priority tracker.

Read-only analysis over Windows toast events collected by desktop_jarvis._collect_notification_events().
Never exposes OTPs, verification codes, passwords, or API tokens.
"""
from __future__ import annotations

import re
import threading
import time

_SECRET_TOKEN_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{16,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b", re.I),
)
_OTP_CONTEXT_RE = re.compile(
    r"\b(?:otp|one[- ]time(?: password)?|verification code|security code|login code|auth code|passcode|pin)\b",
    re.I,
)
_OTP_CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")

_URGENT_RE = re.compile(
    r"\b(?:urgent|asap|emergency|immediately|critical|failed|crash(?:ed)?|error|exception|deadline|expired|suspended|unauthorized|blocked|missed call)\b",
    re.I,
)
_IMPORTANT_RE = re.compile(
    r"\b(?:meeting|calendar|reminder|interview|invoice|payment|delivered|shipped|downloaded|download complete|build|workflow|pull request|review|assigned|mentioned|voice call|video call|call me)\b",
    re.I,
)
_PROMO_RE = re.compile(
    r"\b(?:sale|discount|%\s*off|offer|coupon|cashback|subscribe|newsletter|promo(?:tion)?|deal of the day|limited time|trending now|watch now|new video)\b",
    re.I,
)
_GITHUB_RE = re.compile(r"\b(?:github|workflow|actions|pull request|commit|ci/cd|build (?:failed|passed|succeeded))\b", re.I)
_DOWNLOAD_RE = re.compile(r"\b(?:download(?:ed| complete)?|saved to|file ready|export complete)\b", re.I)
_MEETING_RE = re.compile(r"\b(?:meeting|calendar|zoom|teams call|google meet|starts? in|interview|appointment)\b", re.I)
_MSG_APPS = ("whatsapp", "telegram", "discord", "slack", "teams", "messages", "signal")
_EMAIL_APPS = ("outlook", "gmail", "mail", "thunderbird")
_ERROR_RE = re.compile(r"\b(?:error|failed|failure|crash|exception|timed out|unable to|stopped working|warning|alert|disk full|low battery)\b", re.I)
_REPLY_RE = re.compile(r"(?:\?|\b(?:call me|reply|respond|send me|can you|please send|are you|where are|asap|urgent|let me know)\b)", re.I)

_PRIORITY_RANK = {"urgent": 0, "important": 1, "normal": 2, "low": 3}


def redact_notification_text(text: str) -> str:
    """Mask API tokens and contextual OTP/verification codes before logging or speaking."""
    out = str(text or "")
    for pat in _SECRET_TOKEN_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    if _OTP_CONTEXT_RE.search(out):
        out = _OTP_CODE_RE.sub("[REDACTED_CODE]", out)
    return " ".join(out.split())


_KNOWN_APP_RE = re.compile(
    r"\b(whatsapp|telegram|discord|slack|teams|outlook|gmail|chrome|edge|firefox|github|codex|phone link|messages|signal)\b",
    re.I,
)
_TOAST_CHROME_RE = re.compile(
    r"^(?:new notification:?.*|settings for this notification|move this notification.*|"
    r"type a reply|reply|send|dismiss|close|mark as read|mute|more options|via phone link|"
    r"open notification|clear|snooze|notification center|notifications)$",
    re.I,
)


_APP_DISPLAY = {"whatsapp": "WhatsApp", "github": "GitHub", "phone link": "Phone Link"}


def _clean_app_name(raw_app: str, labels: list[str]) -> str:
    s = str(raw_app or "").strip()
    m = _KNOWN_APP_RE.search(s)
    if m:
        low = m.group(1).lower()
        return _APP_DISPLAY.get(low, m.group(1).title())
    for lbl in labels:
        m2 = _KNOWN_APP_RE.search(lbl)
        if m2:
            low = m2.group(1).lower()
            return _APP_DISPLAY.get(low, m2.group(1).title())
    s = re.sub(r"^new notification(?: from)?\s*", "", s, flags=re.I).strip(" ,:;-")
    return (s.split(",", 1)[0].strip() or "System")[:32]


def classify_notification(event: dict) -> dict:
    """Classify a raw toast event dict into category, priority, sender, redacted summary, and hint."""
    raw_app = str(event.get("source") or "System").strip() or "System"
    raw_labels = [str(x).strip() for x in (event.get("labels") or []) if str(x).strip()]
    app = _clean_app_name(raw_app, raw_labels)
    app_low = app.lower()

    # Strip Windows UIA toast chrome and duplicated app/package identifiers.
    body_parts: list[str] = []
    seen_low: set[str] = {app_low}
    for lbl in raw_labels:
        ll = lbl.lower().strip(" ,:;-")
        if not ll or ll in seen_low or ("!" in lbl and app_low in ll):
            continue
        if _TOAST_CHROME_RE.match(lbl.strip()):
            continue
        if ll.startswith("new notification:") and app_low in ll:
            continue
        seen_low.add(ll)
        body_parts.append(lbl.strip())

    sender = ""
    if len(body_parts) >= 2:
        sender = redact_notification_text(body_parts[0])[:60]
        message_raw = " — ".join(body_parts[1:])
    elif len(body_parts) == 1:
        single = body_parts[0]
        message_raw = single
    else:
        message_raw = ""
    message_raw = re.sub(r"\s*[-—]?\s*via phone link\b.*$", "", message_raw, flags=re.I).strip(" —-")
    message = redact_notification_text(message_raw)[:140]
    if sender and message.lower() == sender.lower():
        sender = ""
    full_text = f"{app} {sender} {message_raw}"

    is_otp = bool(_OTP_CONTEXT_RE.search(full_text) and _OTP_CODE_RE.search(full_text))
    is_error = bool(_ERROR_RE.search(full_text))
    is_meeting = bool(_MEETING_RE.search(full_text))
    is_download = bool(_DOWNLOAD_RE.search(full_text))
    is_github = bool(_GITHUB_RE.search(full_text))
    is_msg_app = any(k in app_low for k in _MSG_APPS)
    is_email_app = any(k in app_low for k in _EMAIL_APPS)
    is_promo = bool(_PROMO_RE.search(full_text)) and not (is_otp or is_error or is_meeting)

    if is_otp:
        category = "security_otp"
        priority = "urgent"
        hint = "OTP/code redacted for safety — read and enter it manually."
        needs_reply = False
    elif is_error:
        category = "error_alert"
        priority = "urgent"
        hint = "Check the error or failed task."
        needs_reply = False
    elif is_meeting:
        category = "meeting_calendar"
        priority = "important"
        hint = "Review upcoming meeting or schedule."
        needs_reply = False
    elif is_github:
        category = "github_ci"
        priority = "important" if re.search(r"fail|error|review|assign", full_text, re.I) else "normal"
        hint = "Open GitHub workflow/PR to review."
        needs_reply = False
    elif is_download:
        category = "download_file"
        priority = "normal"
        hint = "Downloaded file is ready to open."
        needs_reply = False
    elif is_promo:
        category = "promo_noise"
        priority = "low"
        hint = "Low-priority promotional alert."
        needs_reply = False
    elif is_msg_app:
        category = "message"
        needs_reply = bool(_REPLY_RE.search(message_raw))
        priority = "urgent" if _URGENT_RE.search(message_raw) else ("important" if needs_reply else "normal")
        hint = "Reply to sender." if needs_reply else "Informational message."
    elif is_email_app:
        category = "email"
        needs_reply = bool(_REPLY_RE.search(message_raw))
        priority = "important" if (needs_reply or _IMPORTANT_RE.search(message_raw)) else "normal"
        hint = "Review email and reply if needed." if needs_reply else "Informational email."
    else:
        category = "general"
        needs_reply = False
        if _URGENT_RE.search(full_text):
            priority = "urgent"
            hint = "Check this alert promptly."
        elif _IMPORTANT_RE.search(full_text):
            priority = "important"
            hint = "Worth checking soon."
        else:
            priority = "normal"
            hint = "Informational notification."

    return {
        "id": str(event.get("id") or ""),
        "app": app[:40],
        "sender": sender,
        "message": message,
        "category": category,
        "priority": priority,
        "needs_reply": needs_reply,
        "action_hint": hint,
        "secret_redacted": is_otp or "[REDACTED_" in f"{sender} {message}",
    }


def format_notification_summary(item: dict) -> str:
    """Format a classified notification as a crisp one-line summary (no toast chrome)."""
    app = str(item.get("app") or "System").strip()
    sender = str(item.get("sender") or "").strip()
    msg = str(item.get("message") or "").strip()
    if sender and msg and sender.lower() != msg.lower():
        line = f"{app} — {sender}: {msg}"
    else:
        line = f"{app}: {msg or sender}"
    if item.get("category") == "security_otp":
        line += " (code hidden)"
    return line[:160]


def analyze_notifications(
    events: list[dict],
    limit: int = 20,
    app: str = "",
    only_important: bool = False,
) -> dict:
    """Analyze, redact, deduplicate, prioritize, and summarize a list of raw notification events."""
    app_filter = (app or "").strip().lower()
    cap = max(1, min(50, int(limit or 20)))
    seen_keys: set[tuple[str, str, str]] = set()
    items: list[dict] = []

    for ev in events or []:
        c = classify_notification(ev)
        if app_filter and app_filter not in c["app"].lower() and app_filter not in c["sender"].lower():
            continue
        dedup_key = (c["app"].lower(), c["sender"].lower(), c["message"].lower()[:80])
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        if only_important and c["priority"] not in ("urgent", "important"):
            continue
        items.append(c)

    items.sort(key=lambda x: _PRIORITY_RANK.get(x["priority"], 9))
    by_priority: dict[str, int] = {"urgent": 0, "important": 0, "normal": 0, "low": 0}
    by_app: dict[str, int] = {}
    by_category: dict[str, int] = {}
    needs_reply_count = 0
    for it in items:
        by_priority[it["priority"]] = by_priority.get(it["priority"], 0) + 1
        by_app[it["app"]] = by_app.get(it["app"], 0) + 1
        by_category[it["category"]] = by_category.get(it["category"], 0) + 1
        if it["needs_reply"]:
            needs_reply_count += 1

    top_items = items[:cap]
    if not items:
        summary = "No matching notifications right now."
    else:
        parts = [f"{len(items)} notification(s)"]
        if by_priority["urgent"]:
            parts.append(f"{by_priority['urgent']} urgent")
        if by_priority["important"]:
            parts.append(f"{by_priority['important']} important")
        if needs_reply_count:
            parts.append(f"{needs_reply_count} may need a reply")
        top_apps = ", ".join(f"{k} ({v})" for k, v in sorted(by_app.items(), key=lambda kv: -kv[1])[:4])
        summary = f"{', '.join(parts)}. Top apps: {top_apps}."

    return {
        "ok": True,
        "total": len(items),
        "summary": summary,
        "counts_by_priority": by_priority,
        "counts_by_category": by_category,
        "counts_by_app": by_app,
        "needs_reply_count": needs_reply_count,
        "notifications": top_items,
    }


class NotificationMonitor:
    """Tracks seen toast IDs and flags newly arrived urgent/important notifications."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: set[str] = set()
        self._recent_sig_ts: dict[str, float] = {}
        self._baselined = False
        self._recent_alerts: list[dict] = []

    def poll_new(self, events: list[dict], keys: list[str] | None = None) -> list[dict]:
        new_important: list[dict] = []
        fresh_items: list[dict] = []
        now = time.time()
        with self._lock:
            cur_ids = {str(e.get("id") or "") for e in events if e.get("id")}
            if not self._baselined:
                self._seen = cur_ids
                self._baselined = True
                return []
            fresh = [e for e in events if e.get("id") and str(e.get("id")) not in self._seen]
            self._seen.update(cur_ids)
            if len(self._seen) > 1000:
                self._seen = set(list(self._seen)[-600:])
            # Prune expired dedup signatures (dedups Phone Link + WhatsApp Desktop + DB/UIA duplicates).
            self._recent_sig_ts = {k: v for k, v in self._recent_sig_ts.items() if now - v < 30.0}
            for ev in fresh:
                c = classify_notification(ev)
                sig_txt = " ".join(re.findall(r"\w+", f"{c['app']} {c['sender']} {c['message']}".lower()))[:100]
                if not c["message"] or (sig_txt and sig_txt in self._recent_sig_ts):
                    continue
                if sig_txt:
                    self._recent_sig_ts[sig_txt] = now
                c["ts"] = now
                fresh_items.append(c)

        # Optional fast Gemini Decisions triage outside lock (never sends unredacted OTPs/secrets).
        if keys and fresh_items:
            try:
                import jarvis_decisions as _dec
            except Exception:
                _dec = None
            if _dec is not None:
                for c in fresh_items:
                    if c.get("category") == "security_otp" or c.get("secret_redacted"):
                        continue
                    try:
                        tri = _dec.triage_notification_fast(c["app"], c["sender"], c["message"], keys)
                    except Exception:
                        tri = None
                    if not tri:
                        continue
                    c["triage_model"] = tri.get("model", "")
                    c["triage_confidence"] = round(float(tri.get("confidence") or 0.0), 3)
                    if float(tri.get("is_spam") or 0.0) >= 0.80 or tri.get("priority") == "noise":
                        c["priority"] = "low"
                    elif tri.get("priority") in ("urgent", "important", "normal"):
                        c["priority"] = tri["priority"]

        with self._lock:
            for c in fresh_items:
                if c["priority"] in ("urgent", "important"):
                    new_important.append(c)
                    self._recent_alerts.append(c)
            if len(self._recent_alerts) > 40:
                self._recent_alerts = self._recent_alerts[-40:]
        return new_important

    def recent_alerts(self, limit: int = 10) -> list[dict]:
        with self._lock:
            return list(reversed(self._recent_alerts[-max(1, limit):]))
