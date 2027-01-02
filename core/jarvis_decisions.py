"""Fast Gemini Decisions API client (gemini-decision-2 / gemini-decision-1).

Evaluates closed-set choices and yes/no checks with 0 output tokens and calibrated
confidence scores (~150-250ms warm latency on text/DOM inputs, 200 RPM / 10K RPD).
Falls back cleanly to generative models whenever confidence is low, an action needs
text/reasoning/coordinates, or the endpoint is unavailable.
"""
from __future__ import annotations

import os
import queue
import re
import threading
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter

DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"

_TLS = threading.local()
_SESSION_POOL: queue.LifoQueue[requests.Session] = queue.LifoQueue(maxsize=8)
_LOCK = threading.Lock()
_COOLDOWN: dict[tuple[str, str], float] = {}
_CURSOR = 0
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_ACTIONABLE_TAGS = frozenset({"button", "a", "summary"})
_ACTIONABLE_ROLES = frozenset({"button", "link", "tab", "menuitem", "option", "checkbox", "radio", "switch"})


def _parse_models(raw: str) -> list[str]:
    out: list[str] = []
    for part in str(raw or "").replace(";", ",").split(","):
        m = part.strip()
        if m and m not in out:
            out.append(m)
    return out


def is_enabled() -> bool:
    return os.getenv("DESKTOP_DECISION_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def get_decision_models() -> list[str]:
    return _parse_models(os.getenv("DESKTOP_DECISION_MODELS", "gemini-decision-2,gemini-decision-1"))


def _get_float_env(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return max(lo, min(hi, float(os.getenv(name, str(default)).strip() or default)))
    except ValueError:
        return default


def _new_session() -> requests.Session:
    sess = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    return sess


def _borrow_session() -> tuple[requests.Session, bool]:
    """Reuse a pre-warmed shared session when available (returns (session, pooled))."""
    tls_sess = getattr(_TLS, "session", None)
    if tls_sess is not None:
        return tls_sess, False
    try:
        return _SESSION_POOL.get_nowait(), True
    except queue.Empty:
        return _new_session(), True


def _return_session(sess: requests.Session, pooled: bool, broken: bool = False) -> None:
    if not pooled:
        return
    if broken:
        try:
            sess.close()
        except Exception:
            pass
        return
    try:
        _SESSION_POOL.put_nowait(sess)
    except queue.Full:
        try:
            sess.close()
        except Exception:
            pass


def prewarm(count: int = 1) -> int:
    """Open keep-alive TCP/TLS socket(s) to Gemini API host with zero billable quota."""
    if not is_enabled():
        return 0
    warmed = 0
    sessions: list[requests.Session] = []
    for _ in range(max(1, min(3, int(count)))):
        sess = _new_session()
        try:
            sess.head("https://generativelanguage.googleapis.com/", timeout=3.0)
            sessions.append(sess)
            warmed += 1
        except Exception:
            try:
                sess.close()
            except Exception:
                pass
    for sess in sessions:
        _return_session(sess, pooled=True)
    return warmed


def _route_key(api_key: str, model: str) -> tuple[str, str]:
    import hashlib
    return (hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12], model)


def _mark_cooldown(api_key: str, model: str, secs: float) -> None:
    with _LOCK:
        _COOLDOWN[_route_key(api_key, model)] = time.monotonic() + secs


def _post_decisions(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any] | None, str]:
    sess, pooled = _borrow_session()
    broken = False
    try:
        resp = sess.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout)
        if resp.status_code >= 400:
            return resp.status_code, None, (resp.text or resp.reason or "")[:180]
        return resp.status_code, resp.json(), ""
    except Exception:
        broken = True
        raise
    finally:
        _return_session(sess, pooled, broken=broken)


def call_decisions(
    input_payload: Any,
    questions: dict[str, dict[str, Any]],
    keys: list[str],
    *,
    models: list[str] | None = None,
    timeout: float | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Call Gemini Decisions API with key/model rotation. Returns (answers, model_used_or_err)."""
    global _CURSOR
    if not is_enabled():
        return None, "disabled"
    if not keys or not questions:
        return None, "missing_keys_or_questions"
    model_list = models if models is not None else get_decision_models()
    if not model_list:
        return None, "no_models"
    req_timeout = timeout if timeout is not None else _get_float_env("DESKTOP_DECISION_TIMEOUT", 4.0, 1.5, 12.0)

    with _LOCK:
        start = _CURSOR % len(keys)
        _CURSOR = (_CURSOR + 1) % len(keys)
    ordered_keys = keys[start:] + keys[:start]
    now = time.monotonic()

    bad_keys: set[str] = set()
    last_err = "no_healthy_route"
    for model_name in model_list:
        model_id = model_name if model_name.startswith("models/") else f"models/{model_name}"
        payload = {
            "model": model_id,
            "input": input_payload,
            "questions": questions,
        }
        for api_key in ordered_keys:
            if api_key in bad_keys:
                continue
            rk = _route_key(api_key, model_name)
            with _LOCK:
                if _COOLDOWN.get(rk, 0.0) > now:
                    continue
            url = f"{DECISIONS_URL}?key={api_key}"
            try:
                status, data, err_txt = _post_decisions(url, payload, timeout=req_timeout)
                if status == 200 and isinstance(data, dict) and isinstance(data.get("answers"), dict):
                    return data["answers"], model_name
                if status in (401, 403):
                    bad_keys.add(api_key)
                    _mark_cooldown(api_key, model_name, 300.0)
                    last_err = f"HTTP {status}"
                    continue
                if status in (404, 429, 500, 502, 503, 504):
                    _mark_cooldown(api_key, model_name, 60.0 if status in (429, 503) else 25.0)
                    last_err = f"HTTP {status}"
                    continue
                last_err = f"HTTP {status}: {err_txt[:80]}"
                return None, last_err
            except (requests.exceptions.Timeout, TimeoutError):
                _mark_cooldown(api_key, model_name, 30.0)
                last_err = "timeout"
                continue
            except Exception as exc:
                last_err = f"{type(exc).__name__}"
                continue
    return None, last_err


def _select_top_dom_items(goal: str, items: list[dict[str, Any]], max_items: int = 45) -> list[dict[str, Any]]:
    """Filter non-text actionable controls down to the top max_items while preserving DOM reading order."""
    candidates: list[tuple[int, int, dict[str, Any]]] = []
    goal_tokens = set(_TOKEN_RE.findall(str(goal or "").lower()))
    for idx, it in enumerate(items):
        raw_id = str(it.get("id") or "").strip()
        label = str(it.get("label") or "").strip()
        if not raw_id or not label or it.get("disabled"):
            continue
        role = str(it.get("role") or it.get("tag") or "").strip().lower()
        tag = str(it.get("tag") or "").strip().lower()
        if role in ("textbox", "searchbox", "textarea") or tag in ("input", "textarea", "select"):
            continue
        score = 0
        if goal_tokens:
            text_toks = set(_TOKEN_RE.findall(f"{label} {it.get('section', '')}".lower()))
            score += len(goal_tokens & text_toks) * 10
        if role in _ACTIONABLE_ROLES or tag in _ACTIONABLE_TAGS:
            score += 3
        if not it.get("sponsored"):
            score += 2
        candidates.append((score, idx, it))
    if len(candidates) <= max_items:
        return [c[2] for c in candidates]
    top = sorted(candidates, key=lambda c: (-c[0], c[1]))[:max_items]
    top.sort(key=lambda c: c[1])
    return [c[2] for c in top]


def pick_dom_step(
    goal: str,
    cdp_dom: dict[str, Any],
    history: list[dict[str, Any]],
    keys: list[str],
    *,
    min_confidence: float | None = None,
) -> dict[str, Any] | None:
    """Fast closed-set DOM step picker (~200ms). Returns a planner-compatible action dict or None to fall back."""
    if not is_enabled():
        return None
    if not isinstance(cdp_dom, dict) or cdp_dom.get("has_canvas") or cdp_dom.get("is_loading") or cdp_dom.get("needs_vision"):
        return None
    raw_items = list(cdp_dom.get("items") or [])
    if len(raw_items) < 2:
        return None
    items = _select_top_dom_items(goal, raw_items, max_items=45)
    if not items:
        return None

    # Skip Decision-only picking right when user needs to fill text fields unless modal/selection is active.
    min_conf = min_confidence if min_confidence is not None else _get_float_env("DESKTOP_DECISION_MIN_CONF", 0.75, 0.50, 0.99)
    scroll = cdp_dom.get("scroll") or {}
    criteria: dict[str, str] = {}
    id_to_item: dict[str, dict[str, Any]] = {}
    for it in items:
        raw_id = str(it.get("id") or "").strip()
        if not raw_id:
            continue
        label = str(it.get("label") or "").strip()[:80]
        if not label:
            continue
        role = str(it.get("role") or it.get("tag") or "").strip()
        if it.get("disabled"):
            continue
        if role in ("textbox", "searchbox", "textarea") or str(it.get("tag") or "") in ("input", "textarea", "select"):
            continue  # Let generative planner handle typing/selects cleanly.
        sp = " [SPONSORED]" if it.get("sponsored") else ""
        sec = f" [{it['section']}]" if it.get("section") else ""
        desc = f"{role}: {label}{sec}{sp}"
        criteria[f"click_{raw_id}"] = desc[:120]
        id_to_item[f"click_{raw_id}"] = it
    if len(criteria) < 1:
        return None
    if scroll.get("can_down") and not cdp_dom.get("modal_open"):
        criteria["scroll_down"] = "Scroll down to reveal more items/options below the fold."
    if scroll.get("can_up") and not cdp_dom.get("modal_open"):
        criteria["scroll_up"] = "Scroll up to see earlier items/options."
    criteria["need_text_or_complex"] = (
        "Must type text into an input/search/card field, choose from a <select> dropdown, "
        "navigate to a URL, compare/sort multiple products, handle ambiguity, or finish/verify the goal."
    )
    criteria["need_vision"] = "Need to inspect screenshot pixels (seat map, image text, visual layout, or captcha)."
    criteria["done"] = "The ENTIRE user goal is already visibly completed right now with positive evidence."
    criteria["failed"] = "Task is blocked, impossible, cancelled, or requires user input/payment/OTP."

    recent = []
    for h in (history or [])[-5:]:
        res = h.get("result") or {}
        recent.append(f"s{h.get('step')}: {h.get('action')}({h.get('args', '')}) -> ok={res.get('ok')} err={res.get('error', '')}")
    modal_note = "MODAL/POPUP OPEN — stay strictly inside modal controls.\n" if cdp_dom.get("modal_open") else ""
    state_text = (
        f"GOAL: {goal}\n"
        f"{modal_note}"
        f"URL: {str(cdp_dom.get('url') or '')[:160]}\n"
        f"TITLE: {str(cdp_dom.get('title') or '')[:120]}\n"
        f"TEXT: {str(cdp_dom.get('text_excerpt') or '')[:420]}\n"
        f"RECENT: {' | '.join(recent) if recent else 'none'}\n"
        "Pick the single best next action. Avoid sponsored items, avoid repeating failed clicks, and choose "
        "need_text_or_complex whenever typing, card/OTP entry, sorting, or final completion checking is required."
    )
    questions = {
        "next_action": {
            "type": "choice",
            "instructions": "Which single next action best advances GOAL from this exact DOM state?",
            "criteria": criteria,
        },
        "safe_direct_click": {
            "type": "noul",
            "instructions": (
                "Is performing this next step safe without asking the user first "
                "(NOT submitting final payment/purchase, NOT deleting data permanently, NOT entering password/OTP/card)?"
            ),
        },
    }
    answers, model_used = call_decisions(state_text, questions, keys)
    if not answers:
        return None
    pick = answers.get("next_action") or {}
    safety = answers.get("safe_direct_click") or {}
    choice = str(pick.get("choice") or "")
    conf = float(pick.get("confidence") or 0.0)
    safe_prob = float(safety.get("noul") if safety.get("noul") is not None else 0.0)

    if choice in ("need_text_or_complex", "done", "failed", "") or conf < min_conf:
        return None
    if choice == "need_vision":
        return {
            "action": "see_screen",
            "args": {},
            "thought": f"[{model_used} {conf:.0%}] Requesting screenshot for visual layout.",
            "_via_decision": True,
        }
    if safe_prob < 0.72:
        return None
    if choice == "scroll_down":
        return {
            "action": "cdp_scroll",
            "args": {"direction": "down", "amount": 650, "target": ""},
            "thought": f"[{model_used} {conf:.0%}] Scrolling down for target.",
            "_via_decision": True,
        }
    if choice == "scroll_up":
        return {
            "action": "cdp_scroll",
            "args": {"direction": "up", "amount": 650, "target": ""},
            "thought": f"[{model_used} {conf:.0%}] Scrolling up for target.",
            "_via_decision": True,
        }
    if choice in id_to_item:
        it = id_to_item[choice]
        raw_id = str(it.get("id"))
        lbl = str(it.get("label") or "").strip()[:70]
        return {
            "action": "cdp_click",
            "args": {"target": raw_id, "index": 1},
            "thought": f"[{model_used} {conf:.0%}] Click '{lbl}'",
            "_via_decision": True,
        }
    return None


def verify_completion_fast(
    goal: str,
    image_b64: str | None,
    payload_json: str,
    keys: list[str],
    *,
    min_confidence: float | None = None,
) -> dict[str, Any] | None:
    """Fast batched noul verifier (~200-800ms). Returns verdict dict only when highly certain, else None."""
    if not is_enabled():
        return None
    min_conf = min_confidence if min_confidence is not None else _get_float_env("DESKTOP_DECISION_VERIFY_CONF", 0.88, 0.70, 0.99)
    inp: Any
    if image_b64:
        inp = [
            {"type": "text", "text": f"GOAL: {goal}\nSTATE: {payload_json[:4000]}"},
            {"type": "image", "mime_type": "image/jpeg", "data": image_b64},
        ]
    else:
        inp = f"GOAL: {goal}\nSTATE: {payload_json[:4000]}"
    questions = {
        "all_complete": {
            "type": "noul",
            "instructions": "Is every single requested requirement in GOAL (including any user_corrections) visibly completed with positive evidence?",
        },
        "popup_open": {
            "type": "noul",
            "instructions": "Is a confirmation, selection, language, Terms & Conditions, or error popup/modal still open waiting to be resolved?",
        },
        "still_loading": {
            "type": "noul",
            "instructions": "Is the screen visibly still blank, loading, or showing skeleton placeholders?",
        },
        "wrong_selection": {
            "type": "noul",
            "instructions": "Is there clear evidence of a wrong item, wrong language, wrong theater/contact, or missing requested offer/filter?",
        },
    }
    answers, model_used = call_decisions(inp, questions, keys)
    if not answers:
        return None
    p_done = float((answers.get("all_complete") or {}).get("noul") or 0.0)
    p_popup = float((answers.get("popup_open") or {}).get("noul") or 0.0)
    p_load = float((answers.get("still_loading") or {}).get("noul") or 0.0)
    p_wrong = float((answers.get("wrong_selection") or {}).get("noul") or 0.0)

    if p_done >= min_conf and p_popup <= 0.15 and p_load <= 0.15 and p_wrong <= 0.15:
        return {
            "verified": True,
            "proof": f"Verified via {model_used} ({p_done:.0%} complete, no open popup/loading/mismatch).",
            "remaining_steps": [],
            "reason": "",
        }
    if p_popup >= 0.90:
        return {
            "verified": False,
            "proof": "",
            "remaining_steps": ["Resolve the open popup/modal before finishing."],
            "reason": f"{model_used}: popup/modal still open ({p_popup:.0%}).",
        }
    if p_load >= 0.90:
        return {
            "verified": False,
            "proof": "",
            "remaining_steps": ["Wait for the page to finish loading before verifying completion."],
            "reason": f"{model_used}: page still loading ({p_load:.0%}).",
        }
    return None


def verify_visual_condition_fast(
    condition: str,
    target: str,
    image_b64: str,
    keys: list[str],
    *,
    min_confidence: float = 0.85,
) -> tuple[bool, str] | None:
    """Fast noul check for background screen monitor conditions; returns None when uncertain."""
    if not is_enabled() or not image_b64 or not str(condition or "").strip():
        return None
    inp = [
        {"type": "text", "text": f"Window: {target or 'any'}\nCondition: {condition}"},
        {"type": "image", "mime_type": "image/jpeg", "data": image_b64},
    ]
    questions = {
        "matched": {
            "type": "noul",
            "instructions": "Is the stated monitor condition CURRENTLY TRUE on this screenshot?",
        }
    }
    answers, model_used = call_decisions(inp, questions, keys)
    if not answers:
        return None
    prob = float((answers.get("matched") or {}).get("noul") or 0.0)
    if prob >= min_confidence:
        return True, f"{model_used}: matched ({prob:.0%})"
    if prob <= (1.0 - min_confidence):
        return False, f"{model_used}: not matched ({prob:.0%})"
    return None


_UNSAFE_POPUP_BTN_RE = re.compile(
    r"\b(?:ok|okay|accept|allow|yes|agree|confirm|submit|continue|proceed|buy|pay|purchase|"
    r"order|checkout|delete|remove|uninstall|install|update|upgrade|restart|reboot|shutdown|"
    r"grant|enable|disable|sign\s*in|log\s*in|authorize|verify|trust|allow\s+all|send|share|format)\b",
    re.I,
)
_SAFE_POPUP_BTN_RE = re.compile(
    r"\b(?:dismiss|close|skip|later|not\s+now|no\s+thanks|no,?\s*thanks|maybe\s+later|"
    r"got\s+it|remind\s+me|decline|reject|essential\s+only|necessary\s+only|ignore|cancel|no,?\s*i['’]?m\s+fine)\b",
    re.I,
)


def is_safe_popup_dismiss_button(label: str) -> bool:
    """Hard local firewall: only clearly harmless dismiss/decline labels may ever be triaged for auto-click."""
    clean = " ".join(str(label or "").strip().split()).rstrip(".!")
    if not clean or len(clean) > 36:
        return False
    if _UNSAFE_POPUP_BTN_RE.search(clean):
        return False
    return bool(_SAFE_POPUP_BTN_RE.search(clean))


def triage_notification_fast(
    app: str,
    sender: str,
    message: str,
    keys: list[str],
    *,
    min_confidence: float = 0.72,
) -> dict[str, Any] | None:
    """Fast Decisions API notification priority & spam classifier (~180-250ms, 0 output tokens)."""
    if not is_enabled() or not keys:
        return None
    msg_clean = " ".join(str(message or "").strip().split())[:220]
    if not msg_clean:
        return None
    inp = f"APP: {str(app or 'System')[:40]}\nSENDER: {str(sender or '')[:60]}\nMESSAGE: {msg_clean}"
    questions = {
        "priority": {
            "type": "choice",
            "instructions": "Classify how urgent this desktop notification is for the user right now.",
            "criteria": {
                "urgent": "Time-sensitive alert, failed build/error, missed call, security warning, or explicit ASAP/emergency request.",
                "important": "Direct personal/work message asking a question or requesting action/file, meeting reminder, or invoice.",
                "normal": "FYI message, routine status update, download complete, or non-urgent notification.",
                "noise": "Promotional offer, coupon, sale, newsletter, marketing spam, or low-value social buzz.",
            },
        },
        "is_spam": {
            "type": "noul",
            "instructions": "Is this notification promotional marketing, spam, discount offer, or ignorable noise?",
        },
    }
    answers, model_used = call_decisions(inp, questions, keys)
    if not answers:
        return None
    p_ans = answers.get("priority") or {}
    choice = str(p_ans.get("choice") or "").strip().lower()
    conf = float(p_ans.get("confidence") or 0.0)
    spam_prob = float((answers.get("is_spam") or {}).get("noul") or 0.0)
    if choice not in ("urgent", "important", "normal", "noise") or conf < min_confidence:
        return None
    return {
        "priority": choice,
        "confidence": conf,
        "is_spam": spam_prob,
        "model": model_used,
    }


def triage_popup_fast(
    window_title: str,
    prompt: str,
    buttons: list[str],
    keys: list[str],
    *,
    min_confidence: float = 0.80,
) -> dict[str, Any] | None:
    """Ask Decisions API which harmless dismiss button (if any) safely closes a non-sensitive popup."""
    if not is_enabled() or not keys:
        return None
    safe_buttons: list[str] = []
    seen_low: set[str] = set()
    for b in buttons or []:
        clean = " ".join(str(b or "").strip().split())
        low = clean.lower()
        if low in seen_low or not is_safe_popup_dismiss_button(clean):
            continue
        seen_low.add(low)
        safe_buttons.append(clean)
        if len(safe_buttons) >= 6:
            break
    if not safe_buttons:
        return None
    criteria: dict[str, str] = {
        f"dismiss_{i}": f"Click harmless dismiss button '{lbl}'"
        for i, lbl in enumerate(safe_buttons)
    }
    criteria["leave_open"] = "Do NOT click anything; leave the popup open for the user to read/decide."
    inp = (
        f"WINDOW: {str(window_title or '')[:100]}\n"
        f"PROMPT: {str(prompt or '')[:420]}\n"
        f"ALL_BUTTONS: {', '.join(str(b)[:32] for b in (buttons or [])[:10])}\n"
        "Only dismiss harmless nags/tours/optional cookie banners/update reminders. Leave anything important open."
    )
    questions = {
        "action": {
            "type": "choice",
            "instructions": "Should Jarvis click one of the harmless dismiss buttons or leave this popup open?",
            "criteria": criteria,
        },
        "safe_to_dismiss": {
            "type": "noul",
            "instructions": "Is it completely harmless to dismiss this popup automatically without losing user work, consent choice, or important info?",
        },
    }
    answers, model_used = call_decisions(inp, questions, keys)
    if not answers:
        return None
    act = answers.get("action") or {}
    choice = str(act.get("choice") or "")
    conf = float(act.get("confidence") or 0.0)
    safe_prob = float((answers.get("safe_to_dismiss") or {}).get("noul") or 0.0)
    if conf < min_confidence:
        return None
    if choice == "leave_open":
        return {"action": "leave_open", "button": "", "confidence": conf, "model": model_used}
    if choice.startswith("dismiss_") and safe_prob >= 0.85:
        try:
            idx = int(choice.split("_", 1)[1])
            lbl = safe_buttons[idx]
        except (ValueError, IndexError):
            return None
        return {"action": "dismiss", "button": lbl, "confidence": conf, "model": model_used}
    return None
