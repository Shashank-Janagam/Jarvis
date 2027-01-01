"""Lightweight rolling Visual Time-Machine buffer for recalling recent screen changes, window titles, and URLs."""

from __future__ import annotations

from collections import deque
import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import re
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

import numpy as np
from PIL import Image, ImageGrab

# Default configuration: 60-minute rolling window strictly capped at ~18 MB in RAM
DEFAULT_RETENTION_SECS = max(300.0, float(os.getenv("JARVIS_RECALL_RETENTION_SECS", "3600")))
DEFAULT_MAX_ENTRIES = max(20, int(os.getenv("JARVIS_RECALL_MAX_ENTRIES", "240")))
DEFAULT_MAX_RAM_BYTES = max(2 * 1024 * 1024, int(float(os.getenv("JARVIS_RECALL_MAX_RAM_MB", "18")) * 1024 * 1024))
DEFAULT_POLL_SECS = max(1.0, float(os.getenv("JARVIS_RECALL_POLL_SECS", "2.5")))
DEFAULT_MAX_DIM = max(640, int(os.getenv("JARVIS_RECALL_MAX_DIM", "1280")))
DEFAULT_JPEG_QUALITY = max(40, min(85, int(os.getenv("JARVIS_RECALL_JPEG_QUALITY", "62"))))

_MIN_STORE_INTERVAL_SECS = 3.2
_MIN_WINDOW_SWITCH_INTERVAL_SECS = 1.4
_MIN_THUMBS_PER_QUERY_OCR = 16

_PRIVACY_SKIP_HINTS = (
    "inprivate",
    "incognito",
    "private browsing",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "windows default lock screen",
    "lockapp",
)

_OVERLAY_TITLE_LOWS = frozenset({
    "jarvis",
    "jarviscaption",
    "jarvis-beta menu",
    "jarvis-beta chat",
    "jarvis-beta pill",
    "jarvis-beta input",
})

_BROWSER_SUFFIXES = (
    " - google chrome",
    " - microsoft edge",
    " - cốc cốc",
    " - coc coc",
    " - brave",
    " - mozilla firefox",
    " - opera",
)

_BROWSER_EXES = frozenset({
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "firefox.exe",
    "browser.exe",
    "opera.exe",
})

_RECALL_STOPWORDS = frozenset({
    "what", "was", "were", "which", "who", "where", "when", "that", "this", "those", "the",
    "a", "an", "i", "me", "my", "saw", "see", "seen", "looking", "look", "viewed", "open",
    "opened", "show", "pull", "back", "up", "bring", "recall", "remember", "find", "screen",
    "earlier", "before", "ago", "last", "past", "minute", "minutes", "min", "mins", "hour",
    "hours", "half", "around", "about", "approx", "approximately", "recently", "recent",
    "on", "in", "at", "from", "to", "for", "of", "and", "or", "is", "it", "did", "had",
    "have", "jarvis", "bro", "hey", "please", "can", "you", "tell", "check", "reopen",
})

_URL_BAR_NAME_HINTS = (
    "address and search bar",
    "address bar",
    "url bar",
    "search with google or enter address",
    "search or enter web address",
)

_LOCK = threading.Lock()
_BUFFER: deque[dict[str, Any]] = deque()
_TOTAL_BYTES = 0
_SEQ = 0
_LAST_CHECK_MONO = 0.0
_LAST_STORED_MONO = 0.0
_LAST_STORED_TITLE = ""
_LAST_REAL_TITLE = ""
_LAST_REAL_URL = ""
_LAST_STORED_THUMB: np.ndarray | None = None

_REC_THREAD: threading.Thread | None = None
_REC_STOP = threading.Event()
_EXTERNAL_EXIT_EVENT: threading.Event | None = None


def _foreground_hwnd_and_title() -> tuple[int, str]:
    """Read current foreground HWND and title via Win32 API in <0.05ms."""
    try:
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return 0, ""
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if length <= 0:
            return hwnd, ""
        buf = ctypes.create_unicode_buffer(min(length + 1, 512))
        user32.GetWindowTextW(hwnd, buf, len(buf))
        return hwnd, str(buf.value or "").strip()
    except Exception:
        return 0, ""


def _foreground_exe_name(hwnd: int) -> str:
    """Resolve process executable basename for hwnd without blocking."""
    if not hwnd:
        return ""
    try:
        pid = wt.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        kernel32 = ctypes.windll.kernel32
        h_proc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h_proc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wt.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        pass
    return ""


def _looks_like_browser(hwnd: int, title: str) -> bool:
    tl = (title or "").strip().lower()
    if any(tl.endswith(sfx) for sfx in _BROWSER_SUFFIXES):
        return True
    exe = _foreground_exe_name(hwnd)
    return exe in _BROWSER_EXES


def _normalize_extracted_url(raw_val: str) -> str:
    """Normalize a browser address bar string into a clean URL or empty if just a search draft."""
    s = " ".join(str(raw_val or "").strip().split())
    if not s or " " in s:
        return ""
    low = s.lower()
    if low.startswith(("http://", "https://", "file://")):
        return s
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/\S*)?$", low):
        return f"https://{s}"
    return ""


def _read_foreground_browser_url(hwnd: int, title: str) -> str:
    """Read active browser URL lightly via UIA toolbar EditControl without touching focus or DOM."""
    if not hwnd or not _looks_like_browser(hwnd, title):
        return ""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if not root or not root.Exists(0, 0):
                return ""
            queue: deque[tuple[Any, int]] = deque([(root, 0)])
            deadline = time.monotonic() + 0.06
            scanned = 0
            while queue and scanned < 140 and time.monotonic() < deadline:
                ctrl, depth = queue.popleft()
                scanned += 1
                try:
                    ctype = ctrl.ControlTypeName
                    cname = (ctrl.Name or "").strip().lower()
                except Exception:
                    continue
                if ctype in ("DocumentControl", "CustomControl") and depth >= 3:
                    continue
                if ctype == "EditControl" and any(h in cname for h in _URL_BAR_NAME_HINTS):
                    try:
                        vp = ctrl.GetValuePattern()
                        url_norm = _normalize_extracted_url(getattr(vp, "Value", "") or "")
                        if url_norm:
                            return url_norm
                    except Exception:
                        pass
                if depth < 7:
                    try:
                        child = ctrl.GetFirstChildControl()
                        while child is not None and time.monotonic() < deadline:
                            queue.append((child, depth + 1))
                            child = child.GetNextSiblingControl()
                    except Exception:
                        pass
    except Exception:
        pass
    return ""


def _should_skip_privacy(title: str) -> bool:
    tl = (title or "").strip().lower()
    if not tl:
        return False
    return any(h in tl for h in _PRIVACY_SKIP_HINTS)


def _extract_app_label(title: str, url: str = "") -> str:
    """Derive a concise app or site label from a window title / URL."""
    t = (title or "").strip()
    if url:
        m = re.match(r"^https?://(?:www\.)?([^/:?#]+)", url.strip().lower())
        if m:
            return m.group(1)
    for sfx in _BROWSER_SUFFIXES:
        if t.lower().endswith(sfx):
            t_clean = t[: -len(sfx)].strip()
            parts = [p.strip() for p in re.split(r"\s[-|—·]\s", t_clean) if p.strip()]
            return parts[-1] if parts else sfx.strip(" -").title()
    parts = [p.strip() for p in re.split(r"\s[-—]\s", t) if p.strip()]
    if len(parts) >= 2:
        return parts[-1]
    return t or "Desktop"


def _prune_locked(now_mono: float) -> None:
    """Evict expired (>RETENTION) or over-budget entries from the front of _BUFFER (caller holds _LOCK)."""
    global _TOTAL_BYTES
    while _BUFFER:
        head = _BUFFER[0]
        expired = (now_mono - float(head["mono"])) > DEFAULT_RETENTION_SECS
        over_cnt = len(_BUFFER) > DEFAULT_MAX_ENTRIES
        over_mem = _TOTAL_BYTES > DEFAULT_MAX_RAM_BYTES and len(_BUFFER) > 1
        if expired or over_cnt or over_mem:
            ev = _BUFFER.popleft()
            _TOTAL_BYTES = max(0, _TOTAL_BYTES - int(ev.get("size_bytes", 0)))
        else:
            break


def _compute_thumb(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("L").resize((64, 36), Image.Resampling.BILINEAR), dtype=np.float32)


def _encode_jpeg_bytes(img: Image.Image) -> bytes:
    work = img.copy()
    work.thumbnail((DEFAULT_MAX_DIM, DEFAULT_MAX_DIM), Image.Resampling.BILINEAR)
    if work.mode != "RGB":
        work = work.convert("RGB")
    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=DEFAULT_JPEG_QUALITY)
    return buf.getvalue()


def maybe_record_frame(
    raw_img: Image.Image | None = None,
    thumb_arr: np.ndarray | None = None,
    *,
    title: str | None = None,
    url: str | None = None,
    force: bool = False,
) -> bool:
    """
    Record a deduped snapshot ONLY when the screen meaningfully changed or active window switched.
    Accepts an already-grabbed PIL Image + 64x36 thumb from live streaming to avoid duplicate grabs.
    """
    global _TOTAL_BYTES, _SEQ, _LAST_CHECK_MONO, _LAST_STORED_MONO, _LAST_STORED_TITLE
    global _LAST_REAL_TITLE, _LAST_REAL_URL, _LAST_STORED_THUMB

    now_mono = time.monotonic()
    with _LOCK:
        _LAST_CHECK_MONO = now_mono

    if raw_img is None:
        try:
            raw_img = ImageGrab.grab()
        except Exception:
            return False

    if thumb_arr is None:
        try:
            thumb_arr = _compute_thumb(raw_img)
        except Exception:
            return False

    hwnd, fg_title = (0, str(title or "").strip()) if title is not None else _foreground_hwnd_and_title()
    if _should_skip_privacy(fg_title):
        return False

    with _LOCK:
        is_overlay = fg_title.lower().strip() in _OVERLAY_TITLE_LOWS
        eff_title = _LAST_REAL_TITLE if (is_overlay and _LAST_REAL_TITLE) else fg_title
        prev_real_url = _LAST_REAL_URL
        prev_thumb = _LAST_STORED_THUMB
        prev_title = _LAST_STORED_TITLE
        elapsed_store = now_mono - _LAST_STORED_MONO if _LAST_STORED_MONO > 0.0 else 9999.0
        buf_empty = len(_BUFFER) == 0

    if not force and not buf_empty and prev_thumb is not None:
        diff = np.abs(thumb_arr - prev_thumb)
        mean_diff = float(diff.mean())
        big_px = int((diff > 12.0).sum())
        win_changed = bool(eff_title and eff_title != prev_title)
        if win_changed:
            if elapsed_store < _MIN_WINDOW_SWITCH_INTERVAL_SECS:
                with _LOCK:
                    _prune_locked(now_mono)
                return False
        else:
            if elapsed_store < _MIN_STORE_INTERVAL_SECS or (mean_diff < 2.2 and big_px < 32):
                with _LOCK:
                    _prune_locked(now_mono)
                return False

    if url is None:
        if is_overlay:
            eff_url = prev_real_url
        else:
            eff_url = _read_foreground_browser_url(hwnd, eff_title)
    else:
        eff_url = str(url).strip()

    try:
        jpeg_bytes = _encode_jpeg_bytes(raw_img)
    except Exception:
        return False

    thumb_u8 = np.clip(thumb_arr, 0, 255).astype(np.uint8).tobytes()
    now_wall = time.time()
    app_label = _extract_app_label(eff_title, eff_url)

    with _LOCK:
        _SEQ += 1
        entry: dict[str, Any] = {
            "id": _SEQ,
            "ts": now_wall,
            "mono": now_mono,
            "title": eff_title,
            "app": app_label,
            "url": eff_url,
            "jpeg": jpeg_bytes,
            "thumb": thumb_u8,
            "ocr_text": None,
            "size_bytes": len(jpeg_bytes) + len(thumb_u8),
        }
        _BUFFER.append(entry)
        _TOTAL_BYTES += entry["size_bytes"]
        _LAST_STORED_MONO = now_mono
        _LAST_STORED_TITLE = eff_title
        _LAST_STORED_THUMB = thumb_arr.copy()
        if not is_overlay and eff_title:
            _LAST_REAL_TITLE = eff_title
            _LAST_REAL_URL = eff_url
        _prune_locked(now_mono)
    return True


def _recorder_loop() -> None:
    """Whisper-light fallback sampler when live vision stream isn't feeding frames."""
    while not _REC_STOP.is_set():
        if _EXTERNAL_EXIT_EVENT is not None and _EXTERNAL_EXIT_EVENT.is_set():
            break
        _REC_STOP.wait(DEFAULT_POLL_SECS)
        if _REC_STOP.is_set() or (_EXTERNAL_EXIT_EVENT is not None and _EXTERNAL_EXIT_EVENT.is_set()):
            break
        with _LOCK:
            since_check = time.monotonic() - _LAST_CHECK_MONO
        if since_check >= (DEFAULT_POLL_SECS - 0.3):
            try:
                maybe_record_frame()
            except Exception:
                pass


def start_recorder(app_exit_event: threading.Event | None = None) -> None:
    """Start the idempotent background Visual Time-Machine sampler thread."""
    global _REC_THREAD, _EXTERNAL_EXIT_EVENT
    if app_exit_event is not None:
        _EXTERNAL_EXIT_EVENT = app_exit_event
    with _LOCK:
        if _REC_THREAD is not None and _REC_THREAD.is_alive():
            return
        _REC_STOP.clear()
        _REC_THREAD = threading.Thread(target=_recorder_loop, name="ScreenRecallRecorder", daemon=True)
        _REC_THREAD.start()


def stop_recorder() -> None:
    """Signal the background Visual Time-Machine sampler thread to stop cleanly."""
    global _REC_THREAD
    _REC_STOP.set()
    t = _REC_THREAD
    _REC_THREAD = None
    if t is not None and t.is_alive():
        t.join(timeout=1.2)


def get_buffer_stats() -> dict[str, Any]:
    """Return current entry count, memory footprint (MB), and retained time span in minutes."""
    now_mono = time.monotonic()
    with _LOCK:
        _prune_locked(now_mono)
        cnt = len(_BUFFER)
        mem_mb = round(_TOTAL_BYTES / (1024.0 * 1024.0), 2)
        span_min = round((now_mono - float(_BUFFER[0]["mono"])) / 60.0, 1) if cnt > 0 else 0.0
        return {"entries": cnt, "ram_mb": mem_mb, "span_minutes": span_min}


def clear_buffer() -> None:
    """Clear all captured timeline snapshots (useful for privacy or testing)."""
    global _TOTAL_BYTES, _LAST_STORED_MONO, _LAST_STORED_TITLE, _LAST_REAL_TITLE, _LAST_REAL_URL, _LAST_STORED_THUMB
    with _LOCK:
        _BUFFER.clear()
        _TOTAL_BYTES = 0
        _LAST_STORED_MONO = 0.0
        _LAST_STORED_TITLE = ""
        _LAST_REAL_TITLE = ""
        _LAST_REAL_URL = ""
        _LAST_STORED_THUMB = None


def _parse_relative_time_hint(text: str) -> tuple[float | None, float | None]:
    """Extract (time_ago_minutes, window_minutes) from natural user phrasing when not supplied explicitly."""
    low = " ".join(str(text or "").strip().lower().split())
    if not low:
        return None, None
    m_win = re.search(r"\b(?:last|past|within(?:\s+the)?)\s+(\d+(?:\.\d+)?)\s*(?:min(?:ute)?s?|hrs?|hours?)\b", low)
    if m_win:
        val = float(m_win.group(1))
        if "hour" in m_win.group(0) or "hr" in m_win.group(0):
            val *= 60.0
        return None, val
    m_ago = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:min(?:ute)?s?|mins?)\s*(?:ago|back|before)\b", low)
    if m_ago:
        return float(m_ago.group(1)), None
    m_hr = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hr|hrs|hour|hours)\s*(?:ago|back)\b", low)
    if m_hr:
        return float(m_hr.group(1)) * 60.0, None
    if re.search(r"\bhalf\s+(?:an\s+)?hour\s*(?:ago|back)?\b", low):
        return 30.0, None
    if re.search(r"\b(?:an|one)\s+hour\s*(?:ago|back)\b", low):
        return 60.0, None
    return None, None


def _format_age(age_secs: float) -> str:
    s = max(0, int(round(age_secs)))
    if s < 60:
        return f"{s}s ago"
    mins = s / 60.0
    if mins < 60.0:
        return f"{mins:.0f} min ago" if mins >= 2 else f"{mins:.1f} min ago"
    return f"{mins / 60.0:.1f} hr ago"


def _diversify_candidates(entries: list[dict[str, Any]], pre_scores: dict[int, float], limit: int) -> list[dict[str, Any]]:
    """Select up to `limit` high-scoring frames while preserving visual & time-window diversity."""
    ranked = sorted(entries, key=lambda e: (-pre_scores.get(int(e["id"]), 0.0), -float(e["mono"])))
    picked: list[dict[str, Any]] = []
    picked_ids: set[int] = set()
    seen_thumbs: list[np.ndarray] = []

    for ent in ranked:
        if len(picked) >= limit:
            break
        th = np.frombuffer(ent["thumb"], dtype=np.uint8).astype(np.float32).reshape(36, 64)
        too_similar = any(float(np.abs(th - sth).mean()) < 3.0 and (ent["title"] == pe["title"]) for sth, pe in zip(seen_thumbs, picked))
        if too_similar and pre_scores.get(int(ent["id"]), 0.0) < 25.0:
            continue
        picked.append(ent)
        picked_ids.add(int(ent["id"]))
        seen_thumbs.append(th)

    if len(picked) < limit:
        for ent in ranked:
            if len(picked) >= limit:
                break
            eid = int(ent["id"])
            if eid not in picked_ids:
                picked.append(ent)
                picked_ids.add(eid)
    return picked


def _build_ocr_snippet(ocr_text: str, q_toks: list[str], wants_error: bool, wants_price: bool, wants_repo: bool) -> str:
    """Return concise relevant lines from cached OCR text for fallback inspection."""
    lines = [ln.strip() for ln in (ocr_text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    matched: list[str] = []
    for ln in lines:
        low = ln.lower()
        hit = any(t in low for t in q_toks)
        if not hit and wants_error and re.search(r"(?:error|exception|traceback|failed|errno|fatal)", low):
            hit = True
        if not hit and wants_price and re.search(r"(?:[₹$€£]\s*[\d,]+|\b(?:rs\.?|inr|usd)\s*[\d,]+)", low):
            hit = True
        if not hit and wants_repo and ("github.com/" in low or re.search(r"\b[\w.-]+/[\w.-]+\b", low)):
            hit = True
        if hit:
            matched.append(ln)
        if len(matched) >= 8:
            break
    chosen = matched if matched else lines[:6]
    return "\n".join(chosen)[:900]


def _query_gemini_recall(
    query: str,
    candidates: list[dict[str, Any]],
    now_wall: float,
    keys: list[str],
    models: list[str],
    timeout: float = 6.5,
) -> dict[str, Any] | None:
    """Inspect top candidate frames together in one single multimodal Gemini or Groq request."""
    if not candidates:
        return None
    parts: list[dict[str, Any]] = []
    frame_meta: list[str] = []
    for idx, ent in enumerate(candidates):
        age_str = _format_age(now_wall - float(ent["ts"]))
        url_str = f" | url={ent['url']}" if ent.get("url") else ""
        frame_meta.append(f"Frame #{idx}: [{age_str}] title={ent.get('title') or 'Unknown'}{url_str}")
        b64 = base64.b64encode(ent["jpeg"]).decode("ascii")
        parts.append({"text": f"--- {frame_meta[-1]} ---"})
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})

    prompt = (
        f"User recall request: {query}\n\n"
        "You are inspecting screenshots from the user's recent screen history.\n"
        "Pick the ONE frame index (0-based) that directly answers the user's question and extract the exact answer verbatim "
        "(exact error text/traceback, exact product & price, exact GitHub owner/repo & URL, or exact detail requested).\n"
        "Return strict JSON only:\n"
        '{"found": true/false, "best_index": 0, "answer": "concise direct answer", '
        '"extracted_text": "verbatim snippet/price/error/repo", "reopen_url": "https://... if applicable else empty string"}'
    )
    parts.append({"text": prompt})

    try:
        import llm_router

        mode_sr, groq_keys_sr = llm_router.route_config("SCREEN_RECALL_PROVIDER")
        if mode_sr in ("groq", "auto"):
            if groq_keys_sr:
                g_parts: list[dict[str, Any]] = []
                for p_it in parts:
                    if "text" in p_it:
                        g_parts.append({"type": "text", "text": p_it["text"]})
                    elif "inlineData" in p_it:
                        inl = p_it["inlineData"]
                        g_parts.append({
                            "type": "image_url",
                            "image_url": {"url": f"data:{inl.get('mimeType', 'image/jpeg')};base64,{inl.get('data', '')}"},
                        })
                raw_g, _ = llm_router.call_groq_chat(
                    feature_key="SCREEN_RECALL_PROVIDER",
                    content_parts=g_parts,
                    vision=True,
                    temperature=0.0,
                    max_tokens=512,
                    timeout=timeout,
                    api_keys=groq_keys_sr,
                )
                parsed_g = llm_router.extract_json_dict(raw_g)
                if parsed_g is not None:
                    parsed_g["_provider"] = "groq"
                    return parsed_g
            if mode_sr == "groq":
                return None
    except Exception:
        pass

    if not keys:
        return None
    body = json.dumps({
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 512,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")

    bad_keys: set[str] = set()
    for model_name in models:
        if not model_name:
            continue
        for api_key in keys[:3]:
            if api_key in bad_keys:
                continue
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                cands = data.get("candidates") or []
                if not cands:
                    continue
                raw = "".join(str(p.get("text") or "") for p in ((cands[0].get("content") or {}).get("parts") or []) if isinstance(p, dict)).strip()
                if not raw:
                    continue
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    bad_keys.add(api_key)
                    continue
                continue
            except Exception:
                continue
    return None


def recall_screen_history(
    query: str,
    *,
    time_ago_minutes: float | None = None,
    window_minutes: float | None = None,
    app_filter: str = "",
    reopen: bool = False,
    max_ocr_frames: int = _MIN_THUMBS_PER_QUERY_OCR,
    max_vision_frames: int = 4,
    local_ocr_fn: Callable[[Image.Image], list[str]] | None = None,
    gemini_keys: list[str] | None = None,
    model_names: list[str] | None = None,
    open_url_fn: Callable[[str], dict] | None = None,
    focus_window_fn: Callable[[str], dict] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Search recent deduped screen snapshots to recall an error/price/repo/page and optionally reopen it."""
    now_mono = time.monotonic()
    now_wall = time.time()
    q_clean = " ".join(str(query or "").strip().split())

    parsed_ago, parsed_win = _parse_relative_time_hint(q_clean)
    if time_ago_minutes is None:
        time_ago_minutes = parsed_ago
    if window_minutes is None:
        window_minutes = parsed_win

    with _LOCK:
        _prune_locked(now_mono)
        snap = list(_BUFFER)
        span_min = round((now_mono - float(snap[0]["mono"])) / 60.0, 1) if snap else 0.0

    if not snap:
        return {
            "ok": False,
            "found": False,
            "buffer_entries": 0,
            "history_span_minutes": 0.0,
            "error": "Visual Time-Machine buffer is empty right now — keep Jarvis running while working and it will retain the last 60 minutes of screen changes.",
        }, None

    # Narrow to explicit window_minutes first (falling back to full buffer if none within strict window)
    pool = snap
    strict_window_missed = False
    if window_minutes is not None and window_minutes > 0:
        w_pool = [e for e in snap if (now_wall - float(e["ts"])) <= (window_minutes * 60.0 + 120.0)]
        if w_pool:
            pool = w_pool
        else:
            strict_window_missed = True

    q_toks = [
        t for t in re.findall(r"[a-z0-9\u0c00-\u0c7f._/-]+", q_clean.lower())
        if len(t) >= 2 and t not in _RECALL_STOPWORDS
    ]
    app_low = " ".join(str(app_filter or "").strip().lower().split())
    q_low = q_clean.lower()
    wants_error = bool(re.search(r"\b(?:error|errors|exception|traceback|crash|bug|failed|warning|errno|stack)\b", q_low))
    wants_price = bool(re.search(r"\b(?:price|cost|amount|rate|rupees|rs|inr|usd|offer|discount|total|cheap|expensive)\b", q_low))
    wants_repo = bool(re.search(r"\b(?:github|repo|repository|url|link|website|page|site|commit|issue|pr)\b", q_low))

    target_wall = (now_wall - float(time_ago_minutes) * 60.0) if (time_ago_minutes is not None and time_ago_minutes >= 0) else None

    def _score_entry(ent: dict[str, Any], use_ocr: bool = False) -> float:
        score = 0.0
        title_l = str(ent.get("title") or "").lower()
        url_l = str(ent.get("url") or "").lower()
        app_l = str(ent.get("app") or "").lower()
        meta_hay = f"{title_l} {url_l} {app_l}"

        if app_low and app_low in meta_hay:
            score += 40.0
        for tk in q_toks:
            if tk in meta_hay:
                score += 24.0
        if wants_repo and ("github" in meta_hay or "http" in url_l):
            score += 28.0 if "github" in meta_hay else 10.0
        if wants_error and any(k in meta_hay for k in ("terminal", "powershell", "cmd", "code", "py", "console", "traceback")):
            score += 14.0
        if wants_price and url_l:
            score += 6.0

        if target_wall is not None:
            dist_min = abs(float(ent["ts"]) - target_wall) / 60.0
            score += max(-15.0, 30.0 - dist_min * 1.8)
        else:
            age_min = max(0.0, (now_wall - float(ent["ts"])) / 60.0)
            score += max(0.0, 8.0 - age_min * 0.15)

        if use_ocr:
            ocr_l = str(ent.get("ocr_text") or "").lower()
            if ocr_l:
                for tk in q_toks:
                    if tk in ocr_l:
                        score += 18.0
                if wants_error and re.search(r"(?:error|exception|traceback|failed|syntaxerror|typeerror|nameerror|unboundlocalerror|errno|fatal)", ocr_l):
                    score += 36.0
                if wants_price and re.search(r"(?:[₹$€£]\s*[\d,]+|\b(?:rs\.?|inr|usd)\s*[\d,]+)", ocr_l):
                    score += 36.0
                if wants_repo and ("github.com/" in ocr_l or re.search(r"\b[a-z0-9_.-]+/[a-z0-9_.-]+\b", ocr_l)):
                    score += 28.0
        return score

    pre_scores = {int(e["id"]): _score_entry(e, use_ocr=False) for e in pool}
    ocr_candidates = _diversify_candidates(pool, pre_scores, max(1, int(max_ocr_frames)))

    if callable(local_ocr_fn):
        for ent in ocr_candidates:
            if ent.get("ocr_text") is not None:
                continue
            try:
                with Image.open(io.BytesIO(ent["jpeg"])) as im:
                    lines = local_ocr_fn(im.copy()) or []
                ocr_joined = "\n".join(str(ln).strip() for ln in lines if str(ln).strip())
            except Exception:
                ocr_joined = ""
            ent["ocr_text"] = ocr_joined

    full_scores = {int(e["id"]): _score_entry(e, use_ocr=True) for e in ocr_candidates}
    vision_candidates = _diversify_candidates(ocr_candidates, full_scores, max(1, int(max_vision_frames)))

    best_ent = vision_candidates[0]
    vision_res = _query_gemini_recall(
        q_clean,
        vision_candidates,
        now_wall,
        keys=list(gemini_keys or []),
        models=list(model_names or []),
    )

    answer = ""
    extracted_text = ""
    reopen_url = ""
    found = True
    via = "local_ocr_metadata"

    if isinstance(vision_res, dict):
        via = "groq_vision_recall" if vision_res.get("_provider") == "groq" else "gemini_vision_recall"
        found = bool(vision_res.get("found", True))
        try:
            idx_v = int(vision_res.get("best_index", 0))
        except (TypeError, ValueError):
            idx_v = 0
        if 0 <= idx_v < len(vision_candidates):
            best_ent = vision_candidates[idx_v]
        answer = str(vision_res.get("answer") or "").strip()
        extracted_text = str(vision_res.get("extracted_text") or "").strip()
        reopen_url = _normalize_extracted_url(str(vision_res.get("reopen_url") or "").strip())

    ocr_snippet = _build_ocr_snippet(str(best_ent.get("ocr_text") or ""), q_toks, wants_error, wants_price, wants_repo)
    best_url = reopen_url or str(best_ent.get("url") or "").strip()
    if not best_url and ocr_snippet:
        m_u = re.search(r"https?://[^\s<>\"']+", ocr_snippet)
        if m_u:
            best_url = m_u.group(0)
        elif wants_repo:
            m_gh = re.search(r"\bgithub\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", ocr_snippet)
            if m_gh:
                best_url = f"https://github.com/{m_gh.group(1)}"

    age_secs = max(0.0, now_wall - float(best_ent["ts"]))
    age_label = _format_age(age_secs)
    captured_clock = time.strftime("%I:%M:%S %p", time.localtime(float(best_ent["ts"]))).lstrip("0")

    reopened = False
    reopened_target = ""
    reopen_detail: dict[str, Any] | None = None
    if reopen and found:
        if best_url and callable(open_url_fn):
            reopen_detail = open_url_fn(best_url)
            reopened = bool((reopen_detail or {}).get("ok"))
            reopened_target = best_url
        elif (best_ent.get("title") or best_ent.get("app")) and callable(focus_window_fn):
            win_tgt = str(best_ent.get("title") or best_ent.get("app") or "").strip()
            reopen_detail = focus_window_fn(win_tgt)
            reopened = bool((reopen_detail or {}).get("ok"))
            reopened_target = win_tgt
            if not reopened and best_ent.get("app") and str(best_ent.get("app")).strip().lower() != win_tgt.lower():
                reopen_detail2 = focus_window_fn(str(best_ent["app"]).strip())
                if (reopen_detail2 or {}).get("ok"):
                    reopen_detail = reopen_detail2
                    reopened = True
                    reopened_target = str(best_ent["app"]).strip()

    best_score = round(float(full_scores.get(int(best_ent["id"]), 0.0)), 1)
    best_b64 = base64.b64encode(best_ent["jpeg"]).decode("ascii")
    result: dict[str, Any] = {
        "ok": True,
        "found": found,
        "via": via,
        "best_score": best_score,
        "answer": answer or ocr_snippet or f"Found snapshot from {age_label} in '{best_ent.get('title') or best_ent.get('app')}'.",
        "extracted_text": extracted_text or ocr_snippet,
        "title": str(best_ent.get("title") or ""),
        "app": str(best_ent.get("app") or ""),
        "url": best_url,
        "time_ago": age_label,
        "captured_at": captured_clock,
        "history_span_minutes": span_min,
        "buffer_entries": len(snap),
        "reopened": reopened,
        "reopened_target": reopened_target,
    }
    if strict_window_missed and window_minutes is not None:
        result["note"] = f"No snapshots strictly inside the last {window_minutes:.0f}m; searched all {span_min}m available in memory."
    if reopen_detail is not None and not reopened:
        result["reopen_error"] = str(reopen_detail.get("error") or "Could not reopen target window/URL.")
    return result, best_b64
