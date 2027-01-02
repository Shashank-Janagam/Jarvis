"""Live Screen X-Ray — background deal/price & product/repo lookup without tab switching."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from PIL import Image, ImageGrab

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

DEFAULT_GROQ_SEARCH_MODEL = "openai/gpt-oss-20b"
DEFAULT_GROQ_SEARCH_FALLBACK = "openai/gpt-oss-120b"
DEFAULT_GROQ_VISION_MODEL = "qwen/qwen3.8-27b"

_GENERIC_WINDOW_TITLES = frozenset({
    "",
    "new tab",
    "google chrome",
    "microsoft edge",
    "brave",
    "mozilla firefox",
    "cốc cốc",
    "task switching",
    "program manager",
    "jarvis",
    "jarvis-beta",
})

_VISUAL_IDENT_RE = re.compile(
    r"\b(?:what|which|who|identify|name)\s+(?:\w+\s+){0,3}"
    r"(?:is\s+(?:this|that|he|she|they)|are\s+these|"
    r"(?:laptop|phone|tablet|watch|headphones|earbuds|mouse|keyboard|monitor|camera|gpu|"
    r"shoe|shoes|sneakers|jacket|shirt|bag|car|bike|logo|icon|symbol|brand|product|device|"
    r"person|app|software|tool|font|song)\b)",
    re.IGNORECASE,
)

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_CITATION_RE = re.compile(r"\s*(?:【[^】]+】|\[(?:\d+|source|web)\])", re.IGNORECASE)

_STATE_LOCK = threading.Lock()
_LAST_XRAY_RESULT: dict[str, Any] = {}


def _get_env_setting(key: str, default: str = "") -> str:
    """Resolve an editable setting dynamically from .env / os.environ without caching old values."""
    try:
        import jarvis_config

        return jarvis_config.get_env_setting(key, default)
    except Exception:
        val = str(os.getenv(key) or "").strip().strip('"').strip("'")
        if val and not val.upper().startswith("PASTE_"):
            return val
        return default


def _load_groq_api_keys() -> list[str]:
    """Return all configured GROQ_API_KEY* values from live .env files and environment variables."""
    try:
        import jarvis_config

        keys = jarvis_config.load_groq_keys()
        if keys:
            return keys
    except Exception:
        pass
    out: list[str] = []
    for k in ("GROQ_API_KEY", "GROQ_API_KEY_2", "GROQ_API_KEY_3"):
        val = str(os.getenv(k) or "").strip().strip('"').strip("'")
        if val and not val.upper().startswith("PASTE_") and val not in out:
            out.append(val)
    return out


def _load_groq_api_key() -> str:
    """Resolve primary GROQ_API_KEY from environment or .env files."""
    keys = _load_groq_api_keys()
    return keys[0] if keys else ""


def _resolve_groq_search_models() -> list[str]:
    """Resolve ordered Groq search model(s) from GROQ_SEARCH_MODEL and optional fallback."""
    raw = _get_env_setting("GROQ_SEARCH_MODEL", DEFAULT_GROQ_SEARCH_MODEL)
    models = [m.strip() for m in raw.split(",") if m.strip()]
    extra_fb = _get_env_setting("GROQ_SEARCH_FALLBACK_MODEL", "")
    if extra_fb and extra_fb not in models:
        models.append(extra_fb)
    if not models:
        models = [DEFAULT_GROQ_SEARCH_MODEL]
    # Keep default 20b <-> 120b failover when using default search model(s) without forcing an unwanted override
    if len(models) == 1 and models[0] in (DEFAULT_GROQ_SEARCH_MODEL, DEFAULT_GROQ_SEARCH_FALLBACK):
        fb = DEFAULT_GROQ_SEARCH_FALLBACK if models[0] == DEFAULT_GROQ_SEARCH_MODEL else DEFAULT_GROQ_SEARCH_MODEL
        if fb not in models:
            models.append(fb)
    return models


def _resolve_groq_vision_model() -> str:
    return _get_env_setting("GROQ_VISION_MODEL", DEFAULT_GROQ_VISION_MODEL) or DEFAULT_GROQ_VISION_MODEL


def _resolve_groq_reasoning_effort() -> str:
    val = (_get_env_setting("GROQ_REASONING_EFFORT", "low") or "low").strip().lower()
    return val if val in ("low", "medium", "high") else "low"


def _resolve_provider_mode(explicit_provider: str = "") -> str:
    raw = (
        str(explicit_provider or "").strip()
        or _get_env_setting("SCREEN_XRAY_PROVIDER", "auto")
    ).lower()
    if raw in ("groq", "gemini", "auto"):
        return raw
    return "auto"


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Send a JSON POST request and return parsed response JSON cleanly."""
    body = json.dumps(payload).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Jarvis-Beta/1.0",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _image_to_jpeg_b64(img: Image.Image, *, max_dim: int = 1152, quality: int = 62) -> str:
    work = img.copy()
    work.thumbnail((max_dim, max_dim), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    work.convert("RGB").save(buf, format="JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _capture_screen_context(
    local_ocr_fn: Callable[[Image.Image], list[str]] | None = None,
    *,
    run_ocr: bool = True,
) -> dict[str, Any]:
    """Capture active window metadata, optional browser URL, live screenshot, and optional OCR lines without stealing focus."""
    window_title = ""
    page_url = ""
    try:
        import screen_recall

        hwnd, window_title = screen_recall._foreground_hwnd_and_title()
        page_url = screen_recall._read_foreground_browser_url(hwnd, window_title)
    except Exception:
        window_title = ""
        page_url = ""

    raw_img = ImageGrab.grab()
    ocr_lines: list[str] = []
    if run_ocr and callable(local_ocr_fn):
        ocr_lines = _run_ocr_on_image(raw_img, local_ocr_fn)

    return {
        "window_title": window_title,
        "page_url": page_url,
        "image": raw_img,
        "ocr_lines": ocr_lines,
        "ocr_text": "\n".join(ocr_lines)[:1800],
    }


def _run_ocr_on_image(raw_img: Image.Image, local_ocr_fn: Callable[[Image.Image], list[str]] | None) -> list[str]:
    ocr_lines: list[str] = []
    if not callable(local_ocr_fn):
        return ocr_lines
    try:
        raw_lines = local_ocr_fn(raw_img) or []
        seen: set[str] = set()
        for ln in raw_lines:
            clean = " ".join(str(ln or "").split())
            if len(clean) < 2:
                continue
            low = clean.lower()
            if low in seen:
                continue
            seen.add(low)
            ocr_lines.append(clean)
            if len(ocr_lines) >= 45:
                break
    except Exception:
        return []
    return ocr_lines


def _needs_vision_enrichment(query: str, window_title: str, page_url: str, ocr_lines: list[str]) -> bool:
    """Decide whether vision identification is needed before web search."""
    q = " ".join(str(query or "").split())
    title_low = " ".join(str(window_title or "").lower().split())
    meaningful_title = (
        title_low not in _GENERIC_WINDOW_TITLES
        and not title_low.startswith("jarvis")
        and len(title_low) >= 8
    )
    ocr_chars = sum(len(x) for x in (ocr_lines or []))
    if ocr_chars < 35 and not meaningful_title and not page_url:
        return True
    if _VISUAL_IDENT_RE.search(q) and ocr_chars < 140:
        return True
    return False


def _clean_hud_text(raw: str, max_chars: int = 240) -> str:
    """Normalize markdown/citation markup from model text into a compact 1-2 line verdict."""
    txt = str(raw or "").replace("\u202f", " ").replace("\xa0", " ").strip()
    if not txt:
        return ""
    txt = _MARKDOWN_LINK_RE.sub(r"\1", txt)
    txt = re.sub(r"\(\s*https?://[^)\s]+\s*\)", "", txt)
    txt = _URL_RE.sub("", txt)
    txt = _CITATION_RE.sub("", txt)
    txt = re.sub(r"\(\s*\)|\[\s*\]", "", txt)
    txt = re.sub(r"[*_`#>]+", "", txt)
    lines = [" ".join(ln.split()) for ln in txt.splitlines() if ln.strip()]
    joined = " | ".join(lines[:2]) if len(lines) > 1 else (lines[0] if lines else "")
    joined = " ".join(joined.split())
    if len(joined) > max_chars:
        joined = joined[: max_chars - 1].rstrip(" ,;:-") + "…"
    return joined


def _collect_urls_unique(candidates: list[tuple[str, str]], *, text: str = "") -> list[dict[str, str]]:
    merged = list(candidates)
    if text:
        for label, u in _MARKDOWN_LINK_RE.findall(text):
            merged.append((label, u))
        for u in _URL_RE.findall(text):
            merged.append(("", u))
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for title, url in merged:
        u = str(url or "").strip().rstrip(".,;)")
        if not u.startswith(("http://", "https://")):
            continue
        low = u.lower()
        if low in seen:
            continue
        seen.add(low)
        t = " ".join(str(title or "").split())[:90] or u.split("/")[2]
        out.append({"title": t, "url": u})
    return out[:6]


def _extract_groq_sources(choice_msg: dict[str, Any], raw_data: dict[str, Any]) -> list[dict[str, str]]:
    found: list[tuple[str, str]] = []

    for exec_tool in choice_msg.get("executed_tools") or raw_data.get("executed_tools") or []:
        if not isinstance(exec_tool, dict):
            continue
        sr = exec_tool.get("search_results") or {}
        for item in (sr.get("results") or []) if isinstance(sr, dict) else []:
            if isinstance(item, dict) and item.get("url"):
                found.append((str(item.get("title") or ""), str(item.get("url") or "")))

    for container in (choice_msg.get("citations"), raw_data.get("citations"), choice_msg.get("annotations")):
        if not isinstance(container, list):
            continue
        for c in container:
            if isinstance(c, str):
                found.append(("", c))
            elif isinstance(c, dict):
                uc = c.get("url_citation") if isinstance(c.get("url_citation"), dict) else c
                if uc.get("url"):
                    found.append((str(uc.get("title") or ""), str(uc.get("url") or "")))

    return _collect_urls_unique(found, text=str(choice_msg.get("content") or ""))


def _identify_screen_via_groq_vision(
    api_key: str,
    b64_img: str,
    *,
    query: str,
    window_title: str,
    page_url: str,
    ocr_text: str,
    timeout: float = 5.0,
) -> str:
    """Use Groq multimodal model to identify an unlabeled object, product, or repo visible on screen."""
    vis_model = _resolve_groq_vision_model()
    prompt = (
        "Identify the exact product model/price, open-source/GitHub repo, or main topic shown on this desktop screen "
        f"to answer: {query!r}.\n"
        f"Window title: {window_title or '(none)'}\n"
        f"URL: {page_url or '(none)'}\n"
        f"OCR snippet: {ocr_text[:400] or '(none)'}\n"
        "Reply in 1 concise sentence with the exact model/brand/repo/price text visible."
    )
    payload = {
        "model": vis_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                ],
            }
        ],
        "temperature": 0.1,
        "max_tokens": 120,
    }
    data = _post_json(
        GROQ_CHAT_URL,
        payload,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
    msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    return " ".join(str(msg.get("content") or "").split())


def _query_groq_xray(
    api_keys: str | list[str],
    *,
    query: str,
    focus: str,
    ctx: dict[str, Any],
    timeout: float = 16.0,
    deadline_mono: float | None = None,
    cancel_fn: Callable[[], bool] | None = None,
    local_ocr_fn: Callable[[Image.Image], list[str]] | None = None,
) -> dict[str, Any] | None:
    """Execute Screen X-Ray via Groq browser_search (using fast 0.6s Groq vision upfront when OCR isn't pre-populated)."""
    key_list = [api_keys] if isinstance(api_keys, str) else [k for k in api_keys if k]
    if not key_list:
        return None
    end_mono = deadline_mono if deadline_mono is not None else (time.monotonic() + max(10.0, timeout * 1.4))

    def _is_cancelled() -> bool:
        return bool(callable(cancel_fn) and cancel_fn())

    visual_subject = ""
    if not ctx.get("ocr_lines") or _needs_vision_enrichment(query, ctx["window_title"], ctx["page_url"], ctx["ocr_lines"]):
        b64_img = _image_to_jpeg_b64(ctx["image"], max_dim=1280, quality=68)
        for g_key in key_list[:3]:
            rem_v = end_mono - time.monotonic()
            if _is_cancelled() or rem_v < 3.0:
                break
            try:
                visual_subject = _identify_screen_via_groq_vision(
                    g_key,
                    b64_img,
                    query=query,
                    window_title=ctx["window_title"],
                    page_url=ctx["page_url"],
                    ocr_text=ctx["ocr_text"],
                    timeout=min(5.0, max(2.5, rem_v * 0.3)),
                )
                if visual_subject:
                    break
            except Exception:
                continue
        if not visual_subject and not ctx.get("ocr_lines") and callable(local_ocr_fn) and not _is_cancelled():
            lines_fb = _run_ocr_on_image(ctx["image"], local_ocr_fn)
            if lines_fb:
                ctx["ocr_lines"] = lines_fb
                ctx["ocr_text"] = "\n".join(lines_fb)[:1800]

    models = _resolve_groq_search_models()
    effort = _resolve_groq_reasoning_effort()

    system_msg = (
        "You are Screen X-Ray inside a desktop assistant. Use live web search to verify current prices, store "
        "comparisons (prefer Indian stores like Flipkart/Amazon.in and INR when Indian pricing/context appears), "
        "or GitHub repos/tools shown on screen. Only cite prices, discounts, specs, or URLs directly observed in "
        "search results—never invent deals. Always prioritize exact product model and visible price from 'Visual frame summary' "
        "if the voice query has typos. Keep the answer crisp and practical (max 2 short lines / ~35 words), "
        "and include direct verified URLs if relevant."
    )
    user_parts = [f"User request: {query}"]
    if focus:
        user_parts.append(f"Focus: {focus}")
    if ctx["window_title"]:
        user_parts.append(f"Active window title: {ctx['window_title']}")
    if ctx["page_url"]:
        user_parts.append(f"Active URL: {ctx['page_url']}")
    if visual_subject:
        user_parts.append(f"Visual frame summary: {visual_subject}")
    if ctx["ocr_text"]:
        user_parts.append(f"Visible screen text (OCR):\n{ctx['ocr_text']}")

    last_auth_err = ""
    last_rate_err = ""
    last_other_err = ""
    for g_key in key_list[:3]:
        for model_name in models:
            rem_s = end_mono - time.monotonic()
            if _is_cancelled() or rem_s < 4.0:
                break
            req_timeout = min(float(timeout), max(4.0, rem_s - 0.5))
            payload: dict[str, Any] = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": "\n\n".join(user_parts)},
                ],
                "tools": [{"type": "browser_search"}],
                "tool_choice": "auto",
                "temperature": 0.1,
                "max_completion_tokens": 260,
            }
            if "gpt-oss" in model_name.lower():
                payload["reasoning_effort"] = effort
            try:
                data = _post_json(
                    GROQ_CHAT_URL,
                    payload,
                    headers={"Authorization": f"Bearer {g_key}"},
                    timeout=req_timeout,
                )
                msg = ((data.get("choices") or [{}])[0]).get("message") or {}
                raw_content = str(msg.get("content") or "").strip()
                if not raw_content:
                    continue
                sources = _extract_groq_sources(msg, data)
                summary = _clean_hud_text(raw_content)
                return {
                    "ok": True,
                    "provider": "groq",
                    "model": model_name,
                    "summary": summary or raw_content[:240],
                    "raw_answer": raw_content,
                    "visual_subject": visual_subject,
                    "sources": sources,
                }
            except urllib.error.HTTPError as e:
                summary_err = _extract_http_error_summary(e, "Groq")
                if e.code in (401, 403):
                    last_auth_err = summary_err
                    break
                if e.code == 429:
                    last_rate_err = summary_err
                else:
                    last_other_err = summary_err
                continue
            except Exception as exc:
                last_other_err = f"Groq request failed ({type(exc).__name__})."
                continue
        if _is_cancelled() or (end_mono - time.monotonic()) < 4.0:
            break
    if last_rate_err:
        return {"ok": False, "rate_limited": True, "error": last_rate_err}
    if last_auth_err:
        return {"ok": False, "auth_error": True, "error": last_auth_err}
    if last_other_err:
        return {"ok": False, "error": last_other_err}
    return None


def _extract_http_error_summary(exc: urllib.error.HTTPError, provider: str) -> str:
    """Parse concise non-secret error message from an HTTPError payload."""
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        msg = " ".join(str(((data.get("error") or {}).get("message") or "")).split())
    except Exception:
        msg = ""
    if exc.code == 429:
        wait_m = re.search(r"try again in\s+([0-9ms.]+)", msg, re.IGNORECASE)
        if wait_m:
            return f"{provider} rate limit reached (retry in {wait_m.group(1).rstrip('.')})."
        return f"{provider} API quota/rate limit reached (HTTP 429)."
    if exc.code in (401, 403):
        return f"{provider} API rejected key (HTTP {exc.code})."
    return f"{provider} API error (HTTP {exc.code})" + (f": {msg[:110]}" if msg else ".")


def _query_gemini_xray(
    keys: list[str],
    model_names: list[str],
    *,
    query: str,
    focus: str,
    ctx: dict[str, Any],
    timeout: float = 11.5,
) -> dict[str, Any] | None:
    """Single-pass Gemini Vision + Google Search grounding fallback for Screen X-Ray."""
    if not keys or not model_names:
        return None
    b64_img = _image_to_jpeg_b64(ctx["image"])
    prompt_parts = [
        f"User request: {query}",
        f"Focus: {focus or 'auto'}",
        f"Active window title: {ctx['window_title'] or '(none)'}",
        f"Active URL: {ctx['page_url'] or '(none)'}",
    ]
    if ctx["ocr_text"]:
        prompt_parts.append(f"Visible OCR snippet:\n{ctx['ocr_text'][:1000]}")
    prompt_parts.append(
        "Inspect the screenshot + screen text, run live Google Search for current prices (prefer Indian stores/INR when "
        "relevant) or the exact GitHub repo/tool shown, and reply in 1-2 short factual sentences (under 38 words) "
        "citing only prices/links actually verified in search results."
    )
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                    {"text": "\n".join(prompt_parts)},
                ],
            }
        ],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 260},
    }
    last_rate_err = ""
    last_auth_err = ""
    for api_key in keys[:2]:
        for model_name in model_names:
            if not model_name:
                continue
            url = f"{GEMINI_API_BASE}/{model_name}:generateContent?key={api_key}"
            try:
                data = _post_json(url, payload, timeout=timeout)
                cand = (data.get("candidates") or [{}])[0]
                parts = ((cand.get("content") or {}).get("parts") or [])
                raw_txt = "".join(str(p.get("text") or "") for p in parts).strip()
                if not raw_txt:
                    continue
                gm = cand.get("groundingMetadata") or {}
                found: list[tuple[str, str]] = []
                for chunk in gm.get("groundingChunks") or []:
                    web = chunk.get("web") if isinstance(chunk, dict) else None
                    if isinstance(web, dict) and web.get("uri"):
                        found.append((str(web.get("title") or ""), str(web.get("uri") or "")))
                sources = _collect_urls_unique(found, text=raw_txt)
                summary = _clean_hud_text(raw_txt)
                return {
                    "ok": True,
                    "provider": "gemini",
                    "model": model_name,
                    "summary": summary or raw_txt[:240],
                    "raw_answer": raw_txt,
                    "visual_subject": "",
                    "sources": sources,
                }
            except urllib.error.HTTPError as e:
                summary_err = _extract_http_error_summary(e, "Gemini")
                if e.code in (401, 403):
                    last_auth_err = summary_err
                    break
                if e.code == 429:
                    last_rate_err = summary_err
                continue
            except Exception:
                continue
    if last_rate_err:
        return {"ok": False, "rate_limited": True, "error": last_rate_err}
    if last_auth_err:
        return {"ok": False, "auth_error": True, "error": last_auth_err}
    return None


def get_last_xray_result() -> dict[str, Any]:
    """Return a copy of the most recent Screen X-Ray result (for quick follow-up URL actions)."""
    with _STATE_LOCK:
        return dict(_LAST_XRAY_RESULT)


def xray_screen(
    query: str = "",
    *,
    focus: str = "",
    provider: str = "",
    local_ocr_fn: Callable[[Image.Image], list[str]] | None = None,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    status_cb: Callable[..., None] | None = None,
    total_budget_secs: float = 23.0,
    cancel_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Inspect current screen context and perform live web lookup without interrupting active windows."""
    q_clean = " ".join(str(query or "").split()) or "Check the price, deal, or tool currently shown on screen."
    focus_clean = " ".join(str(focus or "").split())
    mode = _resolve_provider_mode(provider)
    deadline_mono = time.monotonic() + max(6.0, float(total_budget_secs or 23.0))

    def _is_cancelled() -> bool:
        return bool(callable(cancel_fn) and cancel_fn()) or (time.monotonic() >= deadline_mono)

    def _emit_status(msg: str) -> None:
        if callable(cancel_fn) and cancel_fn():
            return
        if callable(status_cb):
            try:
                status_cb(msg, persist=False)
            except Exception:
                pass

    groq_keys = _load_groq_api_keys()
    g_keys = list(gemini_keys or [])

    if mode == "groq" and not groq_keys:
        return {
            "ok": False,
            "error": "GROQ_API_KEY is not set in .env or environment variables.",
        }
    if mode == "gemini" and not g_keys:
        return {
            "ok": False,
            "error": "No Gemini API key available for Screen X-Ray.",
        }
    if not groq_keys and not g_keys:
        return {
            "ok": False,
            "error": "Neither GROQ_API_KEY nor GEMINI_API_KEY is configured in .env.",
        }

    # Skip slow synchronous local OCR upfront when Groq Vision is active (~0.6s vs ~1.4s OCR)
    use_eager_ocr = not (mode in ("auto", "groq") and groq_keys)
    ctx = _capture_screen_context(local_ocr_fn=local_ocr_fn, run_ocr=use_eager_ocr)
    res: dict[str, Any] | None = None
    groq_err = ""

    if mode in ("auto", "groq") and groq_keys and not _is_cancelled():
        _emit_status("Checking live web results (Groq)...")
        g_res = _query_groq_xray(
            groq_keys,
            query=q_clean,
            focus=focus_clean,
            ctx=ctx,
            timeout=min(16.0, max(5.0, deadline_mono - time.monotonic() - 1.0)),
            deadline_mono=deadline_mono - (4.0 if (mode == "auto" and g_keys) else 0.2),
            cancel_fn=cancel_fn,
            local_ocr_fn=local_ocr_fn,
        )
        if g_res and g_res.get("ok"):
            res = g_res
        elif g_res and g_res.get("error"):
            groq_err = str(g_res["error"])

    if res is None and mode in ("auto", "gemini") and g_keys and not _is_cancelled() and (deadline_mono - time.monotonic()) >= 3.5:
        _emit_status("Checking live web results (Gemini)...")
        if not ctx.get("ocr_lines") and callable(local_ocr_fn):
            lines_fb = _run_ocr_on_image(ctx["image"], local_ocr_fn)
            if lines_fb:
                ctx["ocr_lines"] = lines_fb
                ctx["ocr_text"] = "\n".join(lines_fb)[:1800]
        gem_res = _query_gemini_xray(
            g_keys,
            list(gemini_models or ["gemini-3.5-flash", "gemini-3.5-flash-lite"]),
            query=q_clean,
            focus=focus_clean,
            ctx=ctx,
            timeout=min(12.0, max(3.5, deadline_mono - time.monotonic() - 0.3)),
        )
        if gem_res and gem_res.get("ok"):
            res = gem_res
        elif gem_res and gem_res.get("error"):
            groq_err = f"{groq_err} {gem_res['error']}".strip() if groq_err else str(gem_res["error"])

    if res is None or not res.get("ok"):
        return {
            "ok": False,
            "rate_limited": ("429" in groq_err or "rate limit" in groq_err.lower() or "quota" in groq_err.lower()),
            "error": groq_err or "Live Screen X-Ray web lookup failed or timed out. Please try again.",
            "screen_title": ctx["window_title"],
        }

    sources = res.get("sources") or []
    top_url = sources[0]["url"] if sources else ""
    summary = str(res.get("summary") or "").strip()
    _emit_status(summary)

    final_res = {
        "ok": True,
        "action": "xray_screen",
        "query": q_clean,
        "provider": res["provider"],
        "model": res["model"],
        "summary": summary,
        "raw_answer": res.get("raw_answer", ""),
        "screen_title": ctx["window_title"],
        "screen_url": ctx["page_url"],
        "visual_subject": res.get("visual_subject", ""),
        "top_url": top_url,
        "sources": sources,
        "note": (
            "Speak or summarize the verified result in 1-2 short sentences using ONLY facts in 'summary'. "
            "If the user next asks to open the store deal or GitHub link, call open_app(name=url) using 'top_url' or 'sources'."
        ),
    }
    with _STATE_LOCK:
        _LAST_XRAY_RESULT.clear()
        _LAST_XRAY_RESULT.update({
            "query": q_clean,
            "summary": summary,
            "top_url": top_url,
            "sources": sources,
            "ts": time.time(),
        })
    return final_res
