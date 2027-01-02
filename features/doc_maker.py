"""Standalone Auto Slide & Document Maker (.pptx, .docx, .pdf, .xlsx).

Creates clean, styled, editable PowerPoint decks (python-pptx), Word reports
(python-docx), vector PDFs (fpdf2), and Excel workbooks with formulas & charts
(openpyxl) from spoken/typed topics, local files, multiple comparison docs,
clipboard text, or visible screen context via live .env hybrid routing
(DOC_MAKER_PROVIDER / DOC_MAKER_GEMINI_MODEL / DOC_MAKER_GROQ_MODEL).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable

import jarvis_config
import disk_assistant
import folder_qa
import llm_router

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

DEFAULT_DOC_PROVIDER = "auto"
DEFAULT_DOC_GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash")
DEFAULT_DOC_GROQ_MODELS = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")

_VALID_FORMATS = frozenset({"pptx", "docx", "pdf", "xlsx"})

_WEB_FRESHNESS_RE = re.compile(
    r"\b(?:latest|recent|current|today|2025|2026|2027|news|trend|trends|market\s+share|statistics|"
    r"stats|pricing|benchmark|benchmarks|regulation|regulations|compare\s+current)\b",
    re.IGNORECASE,
)
_DARK_THEME_RE = re.compile(r"\b(?:dark|night|slate|modern\s+pitch|startup\s+pitch|pitch\s+deck)\b", re.IGNORECASE)
_LIGHT_THEME_RE = re.compile(r"\b(?:light|white|clean\s+light|academic|corporate|formal|printable|print)\b", re.IGNORECASE)
_BOLD_SPAN_RE = re.compile(r"\*\*(.+?)\*\*")
_LEADING_BULLET_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s*")
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")

_REDRAFT_RE = re.compile(r"\b(?:another|second|fresh\s+copy|new\s+copy|regenerate|re-generate|redo|v2|again)\b", re.IGNORECASE)

_STATUS_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
_INFLIGHT_JOBS: dict[tuple[str, str, str, bool], threading.Event] = {}
_RECENT_JOBS: dict[tuple[str, str, str, bool], tuple[float, dict[str, Any]]] = {}
_RECENT_JOB_TTL_SECS = 25.0


# ---------------------------------------------------------------------------
# Live .env configuration helpers
# ---------------------------------------------------------------------------


def _emit(status_cb: Callable[..., None] | None, msg: str, *, persist: bool = False) -> None:
    if not callable(status_cb):
        return
    try:
        status_cb(str(msg or ""), persist=persist)
        return
    except TypeError:
        pass
    if msg:
        try:
            status_cb(str(msg))
        except Exception:
            pass


def _resolve_provider_mode() -> tuple[str, list[str]]:
    """Resolve DOC_MAKER_PROVIDER ('auto' | 'gemini' | 'groq') and live Groq keys."""
    raw = str(jarvis_config.get_env_setting("DOC_MAKER_PROVIDER", DEFAULT_DOC_PROVIDER) or "").strip().lower()
    if raw not in ("auto", "gemini", "groq"):
        raw, groq_keys = llm_router.route_config("DOC_MAKER_PROVIDER")
        return (raw if raw in ("auto", "gemini", "groq") else DEFAULT_DOC_PROVIDER), groq_keys
    if raw in ("auto", "groq"):
        return raw, jarvis_config.load_groq_keys()
    return raw, []


def _resolve_gemini_models(fallback_models: list[str] | None = None) -> list[str]:
    """Resolve ordered Gemini model candidates from live .env DOC_MAKER_GEMINI_MODEL."""
    raw = str(jarvis_config.get_env_setting("DOC_MAKER_GEMINI_MODEL", ",".join(DEFAULT_DOC_GEMINI_MODELS)) or "").strip()
    models = [m.strip() for m in raw.split(",") if m.strip()]
    if not models:
        models = list(DEFAULT_DOC_GEMINI_MODELS)
    for fb in (fallback_models or []):
        fb_c = str(fb or "").strip()
        if fb_c and fb_c not in models:
            models.append(fb_c)
    return list(dict.fromkeys(models))


def _resolve_groq_models() -> list[str]:
    """Resolve ordered Groq model candidates from live .env DOC_MAKER_GROQ_MODEL."""
    raw = str(jarvis_config.get_env_setting("DOC_MAKER_GROQ_MODEL", ",".join(DEFAULT_DOC_GROQ_MODELS)) or "").strip()
    models = [m.strip() for m in raw.split(",") if m.strip()]
    if not models:
        models = list(DEFAULT_DOC_GROQ_MODELS)
    return list(dict.fromkeys(models))


# ---------------------------------------------------------------------------
# Format, theme, and destination resolution
# ---------------------------------------------------------------------------


def infer_output_format(format_type: str, instruction: str) -> str:
    """Resolve requested output extension ('pptx' | 'docx' | 'pdf' | 'xlsx') cleanly."""
    fmt_raw = str(format_type or "").strip().lower().lstrip(".")
    alias = {
        "ppt": "pptx",
        "pptx": "pptx",
        "powerpoint": "pptx",
        "slide": "pptx",
        "slides": "pptx",
        "deck": "pptx",
        "presentation": "pptx",
        "doc": "docx",
        "docx": "docx",
        "word": "docx",
        "pdf": "pdf",
        "xls": "xlsx",
        "xlsx": "xlsx",
        "excel": "xlsx",
        "sheet": "xlsx",
        "sheets": "xlsx",
        "spreadsheet": "xlsx",
        "workbook": "xlsx",
    }
    if fmt_raw in alias:
        return alias[fmt_raw]

    inst = str(instruction or "").strip()

    def _scan_text(text: str) -> str:
        low = text.lower()
        if re.search(r"\b(?:pptx?|powerpoint|slides?|decks?|presentations?|pitch\s+deck)\b", low):
            return "pptx"
        if re.search(r"\b(?:xlsx?|excel|spreadsheets?|workbooks?|trackers?|budget\s+sheet|csv\s+sheet)\b", low):
            return "xlsx"
        if re.search(r"\b(?:pdf|handouts?|printable\s+report)\b", low):
            return "pdf"
        if re.search(r"\b(?:docx?|word(?:\s+(?:doc|document|file|report))?|essay|cover\s+letter|report|notes|summary\s+doc)\b", low):
            return "docx"
        return ""

    # 1. Explicit target conversion phrase ("turn X into a PDF", "export as Word", "convert to slides")
    m_conv = re.search(
        r"\b(?:into|as|to)\s+(?:a|an|the)?\s*(?:[a-z0-9_-]+\s+){0,2}"
        r"(pptx?|powerpoint|slides?|decks?|presentations?|xlsx?|excel|spreadsheets?|workbooks?|pdf|handouts?|docx?|word(?:\s+(?:doc|document|file|report))?)\b",
        inst,
        re.IGNORECASE,
    )
    if m_conv:
        hit_conv = _scan_text(m_conv.group(1))
        if hit_conv:
            return hit_conv

    # 2. Target creation clause before "from / using / based on <source>"
    target_part = re.sub(r"\b(?:from|using|based\s+on)\b.*$", "", inst, flags=re.IGNORECASE).strip() or inst
    hit = _scan_text(target_part)
    if hit:
        return hit
    hit_full = _scan_text(inst)
    return hit_full or "pptx"


def _resolve_theme_palette(theme: str = "auto", instruction: str = "", fmt: str = "pptx") -> dict[str, Any]:
    """Build cohesive light/dark RGB theme dictionary honoring user hints & Jarvis accents."""
    t_low = f"{theme or ''} {instruction or ''}".lower()

    accent_rgb = (37, 99, 235)  # Default Ultramarine accent
    try:
        ui_cfg = jarvis_config.load_ui_settings()
        preset_key = str(ui_cfg.get("accent") or "").strip().lower()
        if preset_key in jarvis_config.ACCENT_PRESETS:
            accent_rgb = tuple(jarvis_config.ACCENT_PRESETS[preset_key]["swatch"])  # type: ignore[assignment]
    except Exception:
        pass

    for name, preset in jarvis_config.ACCENT_PRESETS.items():
        if re.search(rf"\b{re.escape(name)}\b", t_low):
            accent_rgb = tuple(preset["swatch"])  # type: ignore[assignment]
            break

    if re.search(r"\b(?:green|teal)\b", t_low):
        accent_rgb = (16, 185, 129)
    elif re.search(r"\b(?:purple)\b", t_low):
        accent_rgb = (139, 92, 246)
    elif re.search(r"\b(?:red|crimson)\b", t_low):
        accent_rgb = (225, 29, 72)
    elif re.search(r"\b(?:orange|gold|amber)\b", t_low):
        accent_rgb = (217, 119, 6)

    if _LIGHT_THEME_RE.search(t_low):
        dark_bg = False
    elif _DARK_THEME_RE.search(t_low):
        dark_bg = True
    else:
        dark_bg = fmt == "pptx" and bool(re.search(r"\b(?:pitch|startup|tech|ai|demo|architecture)\b", t_low))

    r, g, b = accent_rgb
    if dark_bg:
        return {
            "mode": "dark",
            "bg": (15, 23, 42),
            "card": (30, 41, 59),
            "card_alt": (23, 33, 52),
            "border": (51, 65, 85),
            "fg_main": (248, 250, 252),
            "fg_body": (226, 232, 240),
            "fg_muted": (148, 163, 184),
            "accent": accent_rgb,
            "accent_soft": (max(18, r // 4), max(24, g // 4), max(38, b // 4)),
            "header_fg": (255, 255, 255),
            "chart_palette": [
                accent_rgb,
                (16, 185, 129),
                (245, 158, 11),
                (139, 92, 246),
                (236, 72, 153),
            ],
        }
    return {
        "mode": "light",
        "bg": (248, 250, 252),
        "card": (255, 255, 255),
        "card_alt": (241, 245, 249),
        "border": (203, 213, 225),
        "fg_main": (15, 23, 42),
        "fg_body": (30, 41, 59),
        "fg_muted": (100, 116, 139),
        "accent": accent_rgb,
        "accent_soft": (min(255, 230 + r // 10), min(255, 236 + g // 12), min(255, 248 + b // 20)),
        "header_fg": (255, 255, 255),
        "chart_palette": [
            accent_rgb,
            (5, 150, 105),
            (217, 119, 6),
            (124, 58, 237),
            (219, 39, 119),
        ],
    }


def _safe_filename(raw_title: str, fallback: str = "Jarvis_Document") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(raw_title or "")).strip()
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._-")
    if not cleaned:
        cleaned = fallback
    return cleaned[:64].rstrip("._-") or fallback


def _resolve_output_dir(output_dir: str = "", source_path: str = "", instruction: str = "") -> str:
    """Resolve destination directory cleanly (never touches system/temp roots)."""
    home = os.path.expanduser("~")
    low = f"{output_dir or ''} {instruction or ''}".lower()

    if output_dir and os.path.isdir(output_dir):
        return os.path.abspath(output_dir)
    if re.search(r"\bdownloads\b", low):
        dl = disk_assistant.get_downloads_dir()
        if dl:
            return dl
    if re.search(r"\bdesktop\b", low):
        desk = os.path.join(home, "Desktop")
        if os.path.isdir(desk):
            return desk
    if source_path and os.path.isfile(source_path) and re.search(r"\bsame\s+folder\b|\balongside\b", low):
        return os.path.dirname(os.path.abspath(source_path))

    docs = os.path.join(home, "Documents")
    if os.path.isdir(docs):
        out_sub = os.path.join(docs, "Jarvis Docs")
        os.makedirs(out_sub, exist_ok=True)
        return out_sub
    dl_fb = disk_assistant.get_downloads_dir()
    os.makedirs(dl_fb, exist_ok=True)
    return dl_fb


def _unique_output_path(dest_dir: str, title: str, ext: str) -> str:
    os.makedirs(dest_dir, exist_ok=True)
    base = _safe_filename(title, fallback=f"Jarvis_{ext.upper()}_{datetime.now().strftime('%Y%m%d_%H%M')}")
    ext_dot = f".{ext.lstrip('.').lower()}"
    cand = os.path.join(dest_dir, f"{base}{ext_dot}")
    if not os.path.exists(cand):
        return cand
    for idx in range(2, 500):
        cand_i = os.path.join(dest_dir, f"{base}_{idx}{ext_dot}")
        if not os.path.exists(cand_i):
            return cand_i
    return os.path.join(dest_dir, f"{base}_{int(time.time())}{ext_dot}")


# ---------------------------------------------------------------------------
# Source context & optional live web research
# ---------------------------------------------------------------------------


def _read_clipboard_plain() -> str:
    """Read plain Unicode clipboard text cleanly without importing GUI event loops."""
    try:
        import smart_writer
        return str(smart_writer._read_clipboard_text() or "").strip()
    except Exception:
        return ""


def _gather_source_context(
    *,
    instruction: str,
    source: str,
    source_query: str,
    source_path: str,
    files: list[str] | None,
    folder: str,
    time_filter: str,
    include_screen: bool,
    local_ocr_fn: Callable[[str], list[str]] | None,
    screen_ocr_fn: Callable[[], list[str]] | None,
    capture_screen_fn: Callable[[], str] | None,
) -> dict[str, Any]:
    """Collect input text/image context from file(s), clipboard, or active screen safely."""
    src_mode = str(source or "auto").strip().lower()
    out: dict[str, Any] = {
        "ok": True,
        "text": "",
        "image_b64": "",
        "source_label": "topic prompt",
        "source_paths": [],
        "scanned_pdf": False,
        "used_vision": False,
    }

    # 1. Explicit single source path
    if source_path and os.path.isfile(source_path):
        if disk_assistant.is_sensitive_file(source_path):
            return {"ok": False, "error": "Refused to read protected key or secret file."}
        rd = folder_qa.extract_document_text(source_path, question=instruction, max_chars=42000, local_ocr_fn=local_ocr_fn)
        if not rd.get("ok"):
            return {"ok": False, "error": str(rd.get("error") or f"Could not read {os.path.basename(source_path)}.")}
        out["text"] = str(rd.get("text") or "").strip()
        out["source_paths"] = [source_path]
        out["source_label"] = os.path.basename(source_path)
        out["scanned_pdf"] = rd.get("via") in ("gemini", "local_ocr")
        return out

    # 2. Explicit list of 2+ source files (e.g., comparison deck)
    clean_files = [str(f).strip() for f in (files or []) if str(f or "").strip()]
    if clean_files:
        resolved_paths: list[str] = []
        blocks: list[str] = []
        for fref in clean_files[:6]:
            fpath = fref if os.path.isfile(fref) else ""
            if not fpath:
                best, _hits = disk_assistant.find_best_file(query=fref, folder=folder, time_filter=time_filter)
                if best:
                    fpath = str(best.get("path") or "")
            if not fpath or not os.path.isfile(fpath):
                return {"ok": False, "error": f"Could not find source file '{fref}'."}
            if disk_assistant.is_sensitive_file(fpath):
                return {"ok": False, "error": f"Refused to read protected secret file '{os.path.basename(fpath)}'."}
            rd = folder_qa.extract_document_text(fpath, question=instruction, max_chars=18000, local_ocr_fn=local_ocr_fn)
            if rd.get("ok") and str(rd.get("text") or "").strip():
                resolved_paths.append(fpath)
                blocks.append(f"=== SOURCE FILE: {os.path.basename(fpath)} ===\n{str(rd['text'])[:15000]}")
        if not blocks:
            return {"ok": False, "error": "Could not extract readable text from the requested files."}
        out["text"] = "\n\n".join(blocks)
        out["source_paths"] = resolved_paths
        out["source_label"] = ", ".join(os.path.basename(p) for p in resolved_paths)
        return out

    # 3. Query-matched local file on disk
    want_file = src_mode in ("file", "files") or bool(source_query) or bool(folder) or bool(time_filter)
    if want_file and (source_query or folder or time_filter):
        best, all_hits = disk_assistant.find_best_file(
            query=source_query,
            time_filter=time_filter,
            folder=folder,
        )
        if best is None and not all_hits and folder:
            best, all_hits = disk_assistant.find_best_file(query=source_query, time_filter=time_filter, folder="")
        if best is None:
            if all_hits:
                return {
                    "ok": False,
                    "ambiguous": True,
                    "matches": all_hits,
                    "error": f"Multiple files matched '{source_query or folder}'; interactive chooser shown.",
                }
            return {"ok": False, "error": f"No matching local file found for '{source_query or folder}'."}
        fpath = str(best["path"])
        if disk_assistant.is_sensitive_file(fpath):
            return {"ok": False, "error": "Refused to read protected key or secret file."}
        rd = folder_qa.extract_document_text(fpath, question=instruction, max_chars=42000, local_ocr_fn=local_ocr_fn)
        if not rd.get("ok"):
            return {"ok": False, "error": str(rd.get("error") or f"Could not read {os.path.basename(fpath)}.")}
        out["text"] = str(rd.get("text") or "").strip()
        out["source_paths"] = [fpath]
        out["source_label"] = os.path.basename(fpath)
        out["scanned_pdf"] = rd.get("via") in ("gemini", "local_ocr")
        return out

    # 4. Clipboard source
    if src_mode == "clipboard" or (
        src_mode == "auto" and re.search(r"\b(?:from|using)\s+(?:my\s+)?clipboard\b", instruction, re.IGNORECASE)
    ):
        clip = _read_clipboard_plain()
        if not clip:
            return {"ok": False, "error": "Clipboard does not contain plain text to generate from."}
        out["text"] = clip[:30000]
        out["source_label"] = "clipboard"
        return out

    # 5. Active screen source (via OCR + optional screen frame for vision model)
    want_screen = (
        include_screen
        or src_mode == "screen"
        or (src_mode == "auto" and re.search(r"\b(?:from|of|on)\s+(?:this|the|my)\s+(?:screen|page|tab|article|report|window)\b", instruction, re.IGNORECASE))
    )
    if want_screen:
        ocr_text = ""
        if callable(screen_ocr_fn):
            try:
                lines = [str(ln).strip() for ln in (screen_ocr_fn() or []) if str(ln).strip()]
                ocr_text = "\n".join(lines)[:12000]
            except Exception:
                ocr_text = ""
        b64 = ""
        if callable(capture_screen_fn):
            try:
                b64 = str(capture_screen_fn() or "")
            except Exception:
                b64 = ""
        if ocr_text or b64:
            out["text"] = ocr_text
            out["image_b64"] = b64
            out["source_label"] = "active screen"
            out["used_vision"] = bool(b64 and len(ocr_text) < 250)
            return out

    return out


def _fetch_web_research(
    *,
    topic: str,
    provider_mode: str,
    groq_keys: list[str],
    gemini_keys: list[str],
    gemini_models: list[str],
    timeout: float = 10.0,
) -> tuple[str, list[str]]:
    """Optionally fetch verified current web facts before structuring slides/docs."""
    q = str(topic or "").strip()
    if not q:
        return "", []

    def _via_groq() -> tuple[str, list[str]]:
        if not groq_keys:
            return "", []
        search_model = jarvis_config.get_env_setting("GROQ_SEARCH_MODEL", "openai/gpt-oss-20b") or "openai/gpt-oss-20b"
        effort = jarvis_config.get_env_setting("GROQ_REASONING_EFFORT", "low") or "low"
        payload: dict[str, Any] = {
            "model": search_model,
            "messages": [
                {
                    "role": "system",
                    "content": "Search the web and return 6 concise, verified factual bullet points with concrete figures/dates and source domains for building a presentation/report.",
                },
                {"role": "user", "content": f"Topic: {q}"},
            ],
            "temperature": 0.1,
            "max_tokens": 550,
            "reasoning_effort": effort,
        }
        for key in groq_keys[:2]:
            req = urllib.request.Request(
                llm_router.GROQ_CHAT_URL,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {key}",
                    "User-Agent": "Jarvis-Beta/1.0",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                msg = ((data.get("choices") or [{}])[0]).get("message") or {}
                txt = str(msg.get("content") or "").strip()
                if txt:
                    urls = _URL_RE.findall(txt)[:5]
                    return txt[:3000], urls
            except Exception:
                continue
        return "", []

    def _via_gemini() -> tuple[str, list[str]]:
        if not gemini_keys:
            return "", []
        model_list = gemini_models or list(DEFAULT_DOC_GEMINI_MODELS)
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"Use Google Search to gather 6 concise, verified current facts, numbers, and dates "
                                f"for creating a presentation/document on: {q}. Return plain bullet points only."
                            )
                        }
                    ],
                }
            ],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 650},
        }
        for model_name in model_list[:2]:
            for api_key in gemini_keys[:2]:
                url = f"{_GEMINI_API_BASE}/{model_name}:generateContent?key={api_key}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    cand = (data.get("candidates") or [{}])[0]
                    parts = (cand.get("content") or {}).get("parts") or []
                    txt = "".join(str(p.get("text") or "") for p in parts).strip()
                    if not txt:
                        continue
                    gm = cand.get("groundingMetadata") or {}
                    urls = [
                        str((chunk.get("web") or {}).get("uri") or "")
                        for chunk in (gm.get("groundingChunks") or [])
                        if isinstance(chunk, dict) and isinstance(chunk.get("web"), dict) and (chunk.get("web") or {}).get("uri")
                    ]
                    return txt[:3000], urls[:5]
                except Exception:
                    continue
        return "", []

    if provider_mode == "gemini":
        return _via_gemini()
    if provider_mode == "groq":
        return _via_groq()
    # auto: prefer Gemini google_search, then Groq browser_search
    txt, urls = _via_gemini()
    if txt:
        return txt, urls
    return _via_groq()


# ---------------------------------------------------------------------------
# LLM Prompting & Hybrid Routing
# ---------------------------------------------------------------------------


def _build_prompts(
    *,
    fmt: str,
    instruction: str,
    title_hint: str,
    source_text: str,
    source_label: str,
    web_notes: str,
    slide_count: int | None,
    tone: str,
) -> tuple[str, str]:
    """Create strict JSON-schema system + user prompts per target format."""
    tone_note = f"Tone: {tone}. " if tone else ""

    if fmt == "pptx":
        target_slides = max(3, min(18, int(slide_count))) if slide_count else 8
        system_msg = (
            "You are an executive presentation architect. Output ONLY valid JSON (no markdown fences, no commentary). "
            f"Design a crisp, visually varied {target_slides}-slide deck. {tone_note}"
            "Rules:\n"
            "1. Keep slide bullets concise (max 14 words per bullet, 3 to 5 bullets per slide) using **Bold Lead**: detail style.\n"
            "2. Put deeper explanation, transitions, and full numbers in each slide's 'notes' field.\n"
            "3. Vary layouts across the deck: start with 'title', use 'metrics' for KPIs/stats, 'two_column' for comparisons/pros-cons, "
            "'timeline' for steps/roadmaps, 'table' for structured specs, 'chart' ONLY when concrete numeric data supports a visualization, "
            "'callout' for key insight, and 'bullets' for standard takeaways.\n"
            "4. If grounded in a source document, NEVER invent numbers not present or inferable from the source.\n"
            "Exact JSON Schema:\n"
            "{\n"
            '  "title": "Deck Title",\n'
            '  "subtitle": "Concise Subtitle",\n'
            '  "slides": [\n'
            '    {"layout": "title", "title": "...", "subtitle": "...", "notes": "..."},\n'
            '    {"layout": "metrics", "title": "...", "cards": [{"value": "...", "label": "...", "detail": "..."}], "bullets": ["..."], "notes": "..."},\n'
            '    {"layout": "two_column", "title": "...", "left_title": "...", "left_bullets": ["..."], "right_title": "...", "right_bullets": ["..."], "notes": "..."},\n'
            '    {"layout": "timeline", "title": "...", "steps": [{"step": "01", "heading": "...", "detail": "..."}], "notes": "..."},\n'
            '    {"layout": "table", "title": "...", "headers": ["Col1", "Col2"], "rows": [["v1", "v2"]], "notes": "..."},\n'
            '    {"layout": "chart", "title": "...", "chart_type": "column", "categories": ["A", "B"], "series": [{"name": "Series1", "values": [10, 20]}], "takeaway": "...", "notes": "..."},\n'
            '    {"layout": "callout", "title": "...", "quote": "...", "caption": "...", "notes": "..."},\n'
            '    {"layout": "bullets", "title": "...", "bullets": ["**Point**: explanation"], "notes": "..."}\n'
            "  ]\n"
            "}"
        )
    elif fmt in ("docx", "pdf"):
        system_msg = (
            "You are a senior technical & business writer. Output ONLY valid JSON (no markdown fences, no commentary). "
            f"Design a structured, well-organized document. {tone_note}"
            "Rules:\n"
            "1. Write thorough, clear prose paragraphs + concise **Bold Lead**: bullet lists + concrete tables where helpful.\n"
            "2. Include 4 to 8 meaningful sections suited to the topic/source.\n"
            "3. Never fabricate file metrics/citations when grounded in a source document.\n"
            "Exact JSON Schema:\n"
            "{\n"
            '  "title": "Document Title",\n'
            '  "subtitle": "Descriptive Subtitle",\n'
            '  "summary": "Executive summary paragraph (2-4 sentences)",\n'
            '  "sections": [\n'
            '    {\n'
            '      "heading": "Section Heading",\n'
            '      "paragraphs": ["Clear paragraph text..."],\n'
            '      "bullets": ["**Key Point**: explanation"],\n'
            '      "callout": "Optional highlighted insight (empty string if none)",\n'
            '      "table": {"headers": ["Col1", "Col2"], "rows": [["A", "B"]]}\n'
            "    }\n"
            "  ]\n"
            "}"
        )
    else:  # xlsx
        system_msg = (
            "You are a spreadsheet & financial data architect. Output ONLY valid JSON (no markdown fences, no commentary). "
            f"Design a clean, practical multi-sheet or single-sheet Excel workbook. {tone_note}"
            "Rules:\n"
            "1. Use raw numeric values (floats/ints, NO currency symbols inside numeric data cells) so Excel formulas calculate cleanly.\n"
            "2. Use standard Excel formulas starting with '=' (like '=SUM(B3:B10)', '=B3-C3', '=AVERAGE(D3:D10)') adjusting row indices carefully! "
            "Note row 1 is Sheet Banner, row 2 is Headers, so data starts at row 3!\n"
            "3. Provide 'summary_row' for totals/averages when numeric columns exist, and optional 'chart' for visual series.\n"
            "Exact JSON Schema:\n"
            "{\n"
            '  "title": "Workbook Title",\n'
            '  "sheets": [\n'
            '    {\n'
            '      "name": "Sheet1",\n'
            '      "title": "Sheet Banner Title",\n'
            '      "headers": ["Item", "Planned", "Actual", "Diff"],\n'
            '      "rows": [["Category A", 500, 450, "=B3-C3"]],\n'
            '      "summary_row": ["Total", "=SUM(B3:B3)", "=SUM(C3:C3)", "=SUM(D3:D3)"],\n'
            '      "number_formats": {"1": "#,##0", "2": "#,##0", "3": "#,##0"},\n'
            '      "chart": {"type": "column", "title": "Comparison", "label_col": 0, "value_cols": [1, 2]}\n'
            "    }\n"
            "  ]\n"
            "}"
        )

    parts = [f"User request: {instruction}"]
    if title_hint:
        parts.append(f"Preferred title: {title_hint}")
    if slide_count and fmt == "pptx":
        parts.append(f"Requested slide count: {int(slide_count)}")
    if source_text:
        clipped = source_text[:28000]
        parts.append(f"Source ({source_label}):\n{clipped}")
    if web_notes:
        parts.append(f"Verified recent web notes:\n{web_notes}")
    return system_msg, "\n\n".join(parts)


def _call_gemini_json(
    *,
    system_text: str,
    user_text: str,
    image_b64: str,
    gemini_keys: list[str],
    gemini_models: list[str],
    timeout: float = 13.0,
    cancel_fn: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    if not gemini_keys or not gemini_models:
        return None, ""
    parts: list[dict[str, Any]] = []
    if image_b64:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": image_b64}})
    parts.append({"text": user_text})

    body = json.dumps({
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.25,
            "maxOutputTokens": 4500,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")

    bad_keys: set[str] = set()
    for model_name in gemini_models:
        for api_key in gemini_keys[:2]:
            if callable(cancel_fn) and cancel_fn():
                return None, ""
            if api_key in bad_keys:
                continue
            url = f"{_GEMINI_API_BASE}/{model_name}:generateContent?key={api_key}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                cand = (data.get("candidates") or [{}])[0]
                c_parts = (cand.get("content") or {}).get("parts") or []
                raw = "".join(str(p.get("text") or "") for p in c_parts).strip()
                parsed = llm_router.extract_json_dict(raw)
                if isinstance(parsed, dict) and parsed:
                    return parsed, model_name
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    bad_keys.add(api_key)
                continue
            except Exception:
                continue
    return None, ""


def _call_groq_json(
    *,
    system_text: str,
    user_text: str,
    groq_keys: list[str],
    groq_models: list[str],
    timeout: float = 16.0,
) -> tuple[dict[str, Any] | None, str]:
    if not groq_keys or not groq_models:
        return None, ""
    raw_txt, mod_used = llm_router.call_groq_chat(
        feature_key="DOC_MAKER_PROVIDER",
        system_text=system_text,
        user_text=user_text[:18000],
        temperature=0.2,
        max_tokens=4096,
        timeout=timeout,
        api_keys=groq_keys,
        models=groq_models,
    )
    if not raw_txt:
        return None, ""
    parsed = llm_router.extract_json_dict(raw_txt)
    if isinstance(parsed, dict) and parsed:
        return parsed, mod_used
    return None, ""


def _validate_plan(plan: dict[str, Any] | None, fmt: str) -> bool:
    if not isinstance(plan, dict):
        return False
    if fmt == "pptx":
        slides = plan.get("slides")
        return isinstance(slides, list) and len(slides) >= 2
    if fmt in ("docx", "pdf"):
        secs = plan.get("sections")
        return isinstance(secs, list) and len(secs) >= 1
    sheets = plan.get("sheets")
    return isinstance(sheets, list) and len(sheets) >= 1


def _synthesize_doc_plan(
    *,
    fmt: str,
    instruction: str,
    title_hint: str,
    source_ctx: dict[str, Any],
    web_notes: str,
    slide_count: int | None,
    tone: str,
    gemini_keys: list[str] | None,
    gemini_models: list[str] | None,
    status_cb: Callable[[str], None] | None,
    cancel_fn: Callable[[], bool] | None,
) -> tuple[dict[str, Any] | None, str, str]:
    """Generate structured content plan respecting DOC_MAKER_PROVIDER ('auto'|'gemini'|'groq')."""
    mode, groq_keys = _resolve_provider_mode()
    g_keys = [k for k in (gemini_keys if gemini_keys is not None else jarvis_config.load_gemini_keys()) if k]
    g_models = _resolve_gemini_models(gemini_models)
    q_models = _resolve_groq_models()

    src_text = str(source_ctx.get("text") or "")
    img_b64 = str(source_ctx.get("image_b64") or "")

    sys_msg, usr_msg = _build_prompts(
        fmt=fmt,
        instruction=instruction,
        title_hint=title_hint,
        source_text=src_text,
        source_label=str(source_ctx.get("source_label") or "topic"),
        web_notes=web_notes,
        slide_count=slide_count,
        tone=tone,
    )

    prefer_gemini = bool(
        mode == "gemini"
        or (
            mode == "auto"
            and (
                len(src_text) > 15000
                or bool(source_ctx.get("used_vision"))
                or bool(source_ctx.get("scanned_pdf"))
                or not groq_keys
            )
        )
    )

    order = ["gemini", "groq"] if mode == "auto" and prefer_gemini else (["groq", "gemini"] if mode == "auto" else [mode])

    for prov in order:
        if callable(cancel_fn) and cancel_fn():
            return None, "", ""
        if prov == "groq" and groq_keys:
            _emit(status_cb, f"Drafting {fmt.upper()} content via Groq...", persist=True)
            plan, mod_used = _call_groq_json(
                system_text=sys_msg,
                user_text=usr_msg,
                groq_keys=groq_keys,
                groq_models=q_models,
            )
            if _validate_plan(plan, fmt):
                return plan, "groq", mod_used
        elif prov == "gemini" and g_keys:
            _emit(status_cb, f"Drafting {fmt.upper()} content via Gemini...", persist=True)
            plan, mod_used = _call_gemini_json(
                system_text=sys_msg,
                user_text=usr_msg,
                image_b64=img_b64,
                gemini_keys=g_keys,
                gemini_models=g_models,
                cancel_fn=cancel_fn,
            )
            if _validate_plan(plan, fmt):
                return plan, "gemini", mod_used

    return None, "", ""


# ---------------------------------------------------------------------------
# Text & formatting utilities
# ---------------------------------------------------------------------------


def _split_bold_segments(raw_line: str) -> list[tuple[str, bool]]:
    """Split text into [(segment, is_bold), ...] from **markdown** spans."""
    s = _LEADING_BULLET_RE.sub("", str(raw_line or "").strip())
    if not s:
        return []
    out: list[tuple[str, bool]] = []
    pos = 0
    for m in _BOLD_SPAN_RE.finditer(s):
        if m.start() > pos:
            out.append((s[pos:m.start()], False))
        if m.group(1):
            out.append((m.group(1), True))
        pos = m.end()
    if pos < len(s):
        out.append((s[pos:], False))
    return out or [(s, False)]


def _plain_text(raw_line: str) -> str:
    return "".join(seg for seg, _ in _split_bold_segments(raw_line))


def _coerce_number(val: Any) -> Any:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return val
    s = str(val or "").strip()
    if not s or s.startswith("="):
        return s
    cleaned = s.replace(",", "").replace("₹", "").replace("$", "").strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
        try:
            f = float(cleaned)
            return int(f) if f.is_integer() else f
        except Exception:
            return s
    return s


# ---------------------------------------------------------------------------
# Renderer 1: PowerPoint (.pptx) via python-pptx
# ---------------------------------------------------------------------------


def _pptx_rgb(rgb: tuple[int, int, int]):
    from pptx.dml.color import RGBColor
    return RGBColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))


def _pptx_set_bg(slide, palette: dict[str, Any]) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _pptx_rgb(palette["bg"])


def _pptx_add_chrome(slide, slide_num: int, total_slides: int, title_txt: str, palette: dict[str, Any], *, is_cover: bool = False) -> None:
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Inches, Pt

    top_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.08))
    top_bar.fill.solid()
    top_bar.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
    top_bar.line.fill.background()

    if not is_cover:
        # Header title
        tb = slide.shapes.add_textbox(Inches(0.7), Inches(0.35), Inches(11.9), Inches(0.85))
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = str(title_txt or "")[:95]
        r.font.name = "Segoe UI"
        r.font.size = Pt(28)
        r.font.bold = True
        r.font.color.rgb = _pptx_rgb(palette["fg_main"])

        rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.7), Inches(1.18), Inches(1.6), Inches(0.04))
        rule.fill.solid()
        rule.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
        rule.line.fill.background()

    ft = slide.shapes.add_textbox(Inches(11.5), Inches(7.02), Inches(1.2), Inches(0.35))
    fp = ft.text_frame.paragraphs[0]
    fp.alignment = PP_ALIGN.RIGHT
    fr = fp.add_run()
    fr.text = f"{slide_num:02d} / {total_slides:02d}"
    fr.font.name = "Segoe UI"
    fr.font.size = Pt(10)
    fr.font.color.rgb = _pptx_rgb(palette["fg_muted"])


def _pptx_fill_bullets(tf, items: list[str], palette: dict[str, Any], *, font_pt: int = 16, max_items: int = 6) -> list[str]:
    """Write formatted bullets cleanly and return any overflow items for Presenter Notes."""
    from pptx.util import Pt

    tf.word_wrap = True
    clean = [str(x).strip() for x in (items or []) if str(x or "").strip()]
    shown = clean[:max_items]
    spill = clean[max_items:]

    total_chars = sum(len(_plain_text(x)) for x in shown)
    adj_pt = font_pt
    if total_chars > 420:
        adj_pt = max(12, font_pt - 3)
    elif total_chars > 280:
        adj_pt = max(13, font_pt - 2)

    for idx, item in enumerate(shown):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(10 if len(shown) <= 4 else 7)
        lead = p.add_run()
        lead.text = "•  "
        lead.font.name = "Segoe UI"
        lead.font.size = Pt(adj_pt)
        lead.font.bold = True
        lead.font.color.rgb = _pptx_rgb(palette["accent"])
        for seg, is_bold in _split_bold_segments(item):
            run = p.add_run()
            run.text = seg
            run.font.name = "Segoe UI"
            run.font.size = Pt(adj_pt)
            run.font.bold = is_bold
            run.font.color.rgb = _pptx_rgb(palette["fg_main"] if is_bold else palette["fg_body"])
    return spill


def _pptx_add_card(slide, left, top, width, height, palette: dict[str, Any], *, alt: bool = False):
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Pt

    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
    card.adjustments[0] = 0.04
    card.fill.solid()
    card.fill.fore_color.rgb = _pptx_rgb(palette["card_alt"] if alt else palette["card"])
    card.line.color.rgb = _pptx_rgb(palette["border"])
    card.line.width = Pt(1)
    return card


def _pptx_style_table(slide, headers: list[str], rows: list[list[Any]], left, top, width, height, palette: dict[str, Any]) -> None:
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt

    clean_headers = [str(h or "")[:45] for h in (headers or []) if str(h or "").strip()]
    clean_rows = [list(r) for r in (rows or []) if isinstance(r, (list, tuple))]
    if not clean_headers and clean_rows:
        clean_headers = [f"Column {i + 1}" for i in range(len(clean_rows[0]))]
    if not clean_headers:
        return
    cols = min(6, len(clean_headers))
    clean_headers = clean_headers[:cols]
    max_rows = min(8, len(clean_rows))
    tbl_shape = slide.shapes.add_table(max_rows + 1, cols, left, top, width, height)
    tbl = tbl_shape.table

    for c_idx, h_txt in enumerate(clean_headers):
        cell = tbl.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
        p = cell.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.LEFT
        r = p.add_run()
        r.text = h_txt
        r.font.name = "Segoe UI"
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = _pptx_rgb(palette["header_fg"])

    for r_idx in range(max_rows):
        row_data = clean_rows[r_idx]
        bg_col = palette["card_alt"] if (r_idx % 2 == 1) else palette["card"]
        for c_idx in range(cols):
            val = row_data[c_idx] if c_idx < len(row_data) else ""
            cell = tbl.cell(r_idx + 1, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _pptx_rgb(bg_col)
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            r = p.add_run()
            r.text = _plain_text(str(val))[:90]
            r.font.name = "Segoe UI"
            r.font.size = Pt(12 if max_rows <= 6 else 11)
            r.font.color.rgb = _pptx_rgb(palette["fg_body"])


def _pptx_add_chart(slide, s_spec: dict[str, Any], left, top, width, height, palette: dict[str, Any]) -> bool:
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Pt

    cats = [str(c)[:28] for c in (s_spec.get("categories") or []) if str(c or "").strip()]
    series_list = s_spec.get("series") or []
    if not cats or not isinstance(series_list, list):
        return False

    valid_series: list[tuple[str, list[float]]] = []
    for ser in series_list[:4]:
        if not isinstance(ser, dict):
            continue
        vals_raw = ser.get("values") or []
        vals_f: list[float] = []
        for idx in range(len(cats)):
            v_item = _coerce_number(vals_raw[idx]) if idx < len(vals_raw) else 0.0
            if not isinstance(v_item, (int, float)):
                vals_f = []
                break
            vals_f.append(float(v_item))
        if len(vals_f) == len(cats):
            valid_series.append((str(ser.get("name") or "Value")[:28], vals_f))
    if not valid_series:
        return False

    ctype_raw = str(s_spec.get("chart_type") or "column").strip().lower()
    ctype = {
        "bar": XL_CHART_TYPE.BAR_CLUSTERED,
        "line": XL_CHART_TYPE.LINE,
        "pie": XL_CHART_TYPE.PIE,
        "donut": XL_CHART_TYPE.DOUGHNUT,
    }.get(ctype_raw, XL_CHART_TYPE.COLUMN_CLUSTERED)

    chart_data = CategoryChartData()
    chart_data.categories = cats
    if ctype in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT):
        s_name, s_vals = valid_series[0]
        chart_data.add_series(s_name, s_vals)
    else:
        for s_name, s_vals in valid_series:
            chart_data.add_series(s_name, s_vals)

    chart = slide.shapes.add_chart(ctype, left, top, width, height, chart_data).chart
    chart.has_legend = len(valid_series) > 1 or ctype in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT)
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        try:
            chart.legend.font.size = Pt(11)
            chart.legend.font.color.rgb = _pptx_rgb(palette["fg_body"])
        except Exception:
            pass

    try:
        chart_colors = palette["chart_palette"]
        plot = chart.plots[0]
        if ctype in (XL_CHART_TYPE.PIE, XL_CHART_TYPE.DOUGHNUT):
            for p_idx, point in enumerate(plot.series[0].points):
                point.format.fill.solid()
                point.format.fill.fore_color.rgb = _pptx_rgb(chart_colors[p_idx % len(chart_colors)])
        else:
            for s_idx, ser in enumerate(plot.series):
                ser.format.fill.solid()
                ser.format.fill.fore_color.rgb = _pptx_rgb(chart_colors[s_idx % len(chart_colors)])
                if ctype == XL_CHART_TYPE.LINE:
                    ser.format.line.color.rgb = _pptx_rgb(chart_colors[s_idx % len(chart_colors)])
                    ser.format.line.width = Pt(2.5)
            for ax in (getattr(chart, "category_axis", None), getattr(chart, "value_axis", None)):
                if ax is not None:
                    ax.tick_labels.font.size = Pt(11)
                    ax.tick_labels.font.color.rgb = _pptx_rgb(palette["fg_muted"])
    except Exception:
        pass
    return True


def _render_pptx(plan: dict[str, Any], out_path: str, palette: dict[str, Any], *, source_label: str) -> dict[str, Any]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    raw_slides = [s for s in (plan.get("slides") or []) if isinstance(s, dict)]
    if not raw_slides:
        raw_slides = [{"layout": "title", "title": plan.get("title", "Presentation"), "subtitle": plan.get("subtitle", "")}]
    total = len(raw_slides)

    for idx, spec in enumerate(raw_slides, start=1):
        slide = prs.slides.add_slide(blank)
        _pptx_set_bg(slide, palette)

        layout = str(spec.get("layout") or ("title" if idx == 1 else "bullets")).strip().lower()
        s_title = str(spec.get("title") or plan.get("title") or f"Slide {idx}").strip()
        is_cover = idx == 1 and layout in ("title", "cover")
        _pptx_add_chrome(slide, idx, total, s_title, palette, is_cover=is_cover)

        spill_notes: list[str] = []

        if is_cover or layout in ("title", "cover", "section"):
            # Decorative accent panel on cover
            glow = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(2.05), Inches(11.6), Inches(3.3))
            glow.adjustments[0] = 0.03
            glow.fill.solid()
            glow.fill.fore_color.rgb = _pptx_rgb(palette["card"])
            glow.line.color.rgb = _pptx_rgb(palette["border"])
            glow.line.width = Pt(1)

            bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.85), Inches(2.05), Inches(0.14), Inches(3.3))
            bar.fill.solid()
            bar.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
            bar.line.fill.background()

            tb = slide.shapes.add_textbox(Inches(1.35), Inches(2.35), Inches(10.6), Inches(2.7))
            tf = tb.text_frame
            tf.word_wrap = True
            p1 = tf.paragraphs[0]
            r1 = p1.add_run()
            r1.text = s_title[:100]
            r1.font.name = "Segoe UI"
            r1.font.size = Pt(38 if is_cover else 34)
            r1.font.bold = True
            r1.font.color.rgb = _pptx_rgb(palette["fg_main"])

            sub_txt = str(spec.get("subtitle") or plan.get("subtitle") or "").strip()
            if sub_txt:
                p2 = tf.add_paragraph()
                p2.space_before = Pt(14)
                r2 = p2.add_run()
                r2.text = sub_txt[:180]
                r2.font.name = "Segoe UI"
                r2.font.size = Pt(18)
                r2.font.color.rgb = _pptx_rgb(palette["fg_muted"])

            meta_tb = slide.shapes.add_textbox(Inches(1.35), Inches(5.65), Inches(10.5), Inches(0.5))
            mp = meta_tb.text_frame.paragraphs[0]
            mr = mp.add_run()
            mr.text = f"Generated {datetime.now().strftime('%d %b %Y')}  •  Source: {source_label}"
            mr.font.name = "Segoe UI"
            mr.font.size = Pt(12)
            mr.font.color.rgb = _pptx_rgb(palette["fg_muted"])

        elif layout == "metrics" and isinstance(spec.get("cards"), list) and spec["cards"]:
            cards = [c for c in spec["cards"] if isinstance(c, dict)][:4]
            n_c = max(1, len(cards))
            gap = 0.28
            total_w = 11.9
            card_w = (total_w - gap * (n_c - 1)) / n_c
            has_bullets = bool(spec.get("bullets"))
            card_h = 2.65 if has_bullets else 4.2
            for c_i, c_obj in enumerate(cards):
                cx = Inches(0.7 + c_i * (card_w + gap))
                cy = Inches(1.55)
                _pptx_add_card(slide, cx, cy, Inches(card_w), Inches(card_h), palette)
                ctb = slide.shapes.add_textbox(cx + Inches(0.22), cy + Inches(0.28), Inches(card_w - 0.44), Inches(card_h - 0.5))
                ctf = ctb.text_frame
                ctf.word_wrap = True
                vp = ctf.paragraphs[0]
                vr = vp.add_run()
                vr.text = str(c_obj.get("value") or "—")[:24]
                vr.font.name = "Segoe UI"
                vr.font.size = Pt(34 if n_c <= 3 else 28)
                vr.font.bold = True
                vr.font.color.rgb = _pptx_rgb(palette["accent"])

                lp = ctf.add_paragraph()
                lp.space_before = Pt(8)
                lr = lp.add_run()
                lr.text = str(c_obj.get("label") or "")[:50]
                lr.font.name = "Segoe UI"
                lr.font.size = Pt(15)
                lr.font.bold = True
                lr.font.color.rgb = _pptx_rgb(palette["fg_main"])

                det = str(c_obj.get("detail") or "").strip()
                if det:
                    dp = ctf.add_paragraph()
                    dp.space_before = Pt(6)
                    dr = dp.add_run()
                    dr.text = det[:120]
                    dr.font.name = "Segoe UI"
                    dr.font.size = Pt(12)
                    dr.font.color.rgb = _pptx_rgb(palette["fg_muted"])

            if has_bullets:
                _pptx_add_card(slide, Inches(0.7), Inches(4.48), Inches(11.9), Inches(2.2), palette, alt=True)
                btb = slide.shapes.add_textbox(Inches(0.98), Inches(4.68), Inches(11.3), Inches(1.85))
                spill_notes = _pptx_fill_bullets(btb.text_frame, list(spec.get("bullets") or []), palette, font_pt=14, max_items=3)

        elif layout == "two_column":
            left_b = list(spec.get("left_bullets") or [])
            right_b = list(spec.get("right_bullets") or [])
            if not left_b and not right_b and spec.get("bullets"):
                all_b = list(spec["bullets"])
                mid = (len(all_b) + 1) // 2
                left_b, right_b = all_b[:mid], all_b[mid:]
            col_specs = [
                (0.7, str(spec.get("left_title") or "Key Points"), left_b),
                (6.8, str(spec.get("right_title") or "Comparison / Details"), right_b),
            ]
            for cx_in, c_hdr, c_items in col_specs:
                _pptx_add_card(slide, Inches(cx_in), Inches(1.52), Inches(5.8), Inches(5.2), palette)
                htb = slide.shapes.add_textbox(Inches(cx_in + 0.28), Inches(1.75), Inches(5.24), Inches(0.5))
                hp = htb.text_frame.paragraphs[0]
                hr = hp.add_run()
                hr.text = c_hdr[:55]
                hr.font.name = "Segoe UI"
                hr.font.size = Pt(18)
                hr.font.bold = True
                hr.font.color.rgb = _pptx_rgb(palette["accent"])

                btb = slide.shapes.add_textbox(Inches(cx_in + 0.28), Inches(2.35), Inches(5.24), Inches(4.15))
                spill_notes.extend(_pptx_fill_bullets(btb.text_frame, c_items, palette, font_pt=15, max_items=5))

        elif layout == "timeline" and isinstance(spec.get("steps"), list) and spec["steps"]:
            steps = [st for st in spec["steps"] if isinstance(st, dict)][:5]
            n_s = max(1, len(steps))
            gap = 0.22
            box_w = (11.9 - gap * (n_s - 1)) / n_s
            for s_i, st in enumerate(steps):
                sx = Inches(0.7 + s_i * (box_w + gap))
                _pptx_add_card(slide, sx, Inches(1.85), Inches(box_w), Inches(4.45), palette)
                badge = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, sx + Inches(0.2), Inches(2.1), Inches(0.68), Inches(0.42))
                badge.adjustments[0] = 0.2
                badge.fill.solid()
                badge.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
                badge.line.fill.background()
                bp = badge.text_frame.paragraphs[0]
                bp.alignment = PP_ALIGN.CENTER
                br = bp.add_run()
                br.text = str(st.get("step") or f"{s_i + 1:02d}")[:6]
                br.font.name = "Segoe UI"
                br.font.size = Pt(13)
                br.font.bold = True
                br.font.color.rgb = _pptx_rgb(palette["header_fg"])

                stb = slide.shapes.add_textbox(sx + Inches(0.2), Inches(2.7), Inches(box_w - 0.4), Inches(3.3))
                stf = stb.text_frame
                stf.word_wrap = True
                p1 = stf.paragraphs[0]
                r1 = p1.add_run()
                r1.text = str(st.get("heading") or f"Step {s_i + 1}")[:48]
                r1.font.name = "Segoe UI"
                r1.font.size = Pt(16 if n_s <= 4 else 14)
                r1.font.bold = True
                r1.font.color.rgb = _pptx_rgb(palette["fg_main"])

                det = str(st.get("detail") or "").strip()
                if det:
                    p2 = stf.add_paragraph()
                    p2.space_before = Pt(10)
                    r2 = p2.add_run()
                    r2.text = det[:180]
                    r2.font.name = "Segoe UI"
                    r2.font.size = Pt(13 if n_s <= 4 else 12)
                    r2.font.color.rgb = _pptx_rgb(palette["fg_body"])

        elif layout == "table" and (spec.get("headers") or spec.get("rows")):
            _pptx_style_table(
                slide,
                list(spec.get("headers") or []),
                list(spec.get("rows") or []),
                Inches(0.7),
                Inches(1.55),
                Inches(11.9),
                Inches(5.05),
                palette,
            )

        elif layout == "chart" and _pptx_add_chart(slide, spec, Inches(0.7), Inches(1.55), Inches(8.1), Inches(5.05), palette):
            takeaway = str(spec.get("takeaway") or "").strip()
            bullets = list(spec.get("bullets") or ([takeaway] if takeaway else []))
            _pptx_add_card(slide, Inches(9.05), Inches(1.55), Inches(3.55), Inches(5.05), palette, alt=True)
            ctb = slide.shapes.add_textbox(Inches(9.28), Inches(1.85), Inches(3.1), Inches(4.4))
            if bullets:
                spill_notes = _pptx_fill_bullets(ctb.text_frame, bullets, palette, font_pt=14, max_items=4)
            else:
                cp = ctb.text_frame.paragraphs[0]
                cr = cp.add_run()
                cr.text = "Key figures visualized from the underlying data series."
                cr.font.name = "Segoe UI"
                cr.font.size = Pt(14)
                cr.font.color.rgb = _pptx_rgb(palette["fg_body"])

        elif layout == "callout":
            _pptx_add_card(slide, Inches(1.1), Inches(2.0), Inches(11.1), Inches(3.8), palette)
            q_bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1.1), Inches(2.0), Inches(0.15), Inches(3.8))
            q_bar.fill.solid()
            q_bar.fill.fore_color.rgb = _pptx_rgb(palette["accent"])
            q_bar.line.fill.background()

            tb = slide.shapes.add_textbox(Inches(1.65), Inches(2.45), Inches(10.1), Inches(2.95))
            tf = tb.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            qp = tf.paragraphs[0]
            qr = qp.add_run()
            qr.text = str(spec.get("quote") or spec.get("caption") or s_title)[:280]
            qr.font.name = "Segoe UI"
            qr.font.size = Pt(24)
            qr.font.bold = True
            qr.font.color.rgb = _pptx_rgb(palette["fg_main"])
            cap = str(spec.get("caption") or "").strip()
            if cap and cap != spec.get("quote"):
                cp = tf.add_paragraph()
                cp.space_before = Pt(14)
                cr = cp.add_run()
                cr.text = cap[:140]
                cr.font.name = "Segoe UI"
                cr.font.size = Pt(15)
                cr.font.color.rgb = _pptx_rgb(palette["fg_muted"])

        else:
            # Default crisp bullets (degrades cleanly if chart had non-numeric data)
            items = list(spec.get("bullets") or [])
            if not items and spec.get("takeaway"):
                items = [str(spec["takeaway"])]
            if not items and spec.get("rows"):
                _pptx_style_table(slide, list(spec.get("headers") or []), list(spec.get("rows") or []), Inches(0.7), Inches(1.55), Inches(11.9), Inches(5.05), palette)
            else:
                _pptx_add_card(slide, Inches(0.7), Inches(1.52), Inches(11.9), Inches(5.2), palette)
                tb = slide.shapes.add_textbox(Inches(1.05), Inches(1.85), Inches(11.2), Inches(4.55))
                spill_notes = _pptx_fill_bullets(tb.text_frame, items, palette, font_pt=17, max_items=6)

        notes_txt = str(spec.get("notes") or "").strip()
        if spill_notes:
            extra = "Additional points: " + " | ".join(_plain_text(x) for x in spill_notes)
            notes_txt = f"{notes_txt}\n\n{extra}".strip() if notes_txt else extra
        if notes_txt:
            try:
                slide.notes_slide.notes_text_frame.text = notes_txt
            except Exception:
                pass

    prs.save(out_path)
    return {"slide_count": total}


# ---------------------------------------------------------------------------
# Renderer 2: Word Document (.docx) via python-docx
# ---------------------------------------------------------------------------


def _hex_str(rgb: tuple[int, int, int]) -> str:
    return f"{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}"


def _render_docx(plan: dict[str, Any], out_path: str, palette: dict[str, Any], *, source_label: str) -> dict[str, Any]:
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()
    for sec in doc.sections:
        sec.top_margin = Inches(0.85)
        sec.bottom_margin = Inches(0.85)
        sec.left_margin = Inches(0.9)
        sec.right_margin = Inches(0.9)

    accent_hex = _hex_str(palette["accent"])
    accent_c = RGBColor(*palette["accent"])
    fg_main_c = RGBColor(15, 23, 42)
    fg_body_c = RGBColor(30, 41, 59)
    fg_muted_c = RGBColor(100, 116, 139)

    normal_st = doc.styles["Normal"]
    normal_st.font.name = "Calibri"
    normal_st.font.size = Pt(11)
    normal_st.font.color.rgb = fg_body_c

    # Title block with bottom accent border
    tp = doc.add_paragraph()
    tp.paragraph_format.space_before = Pt(0)
    tp.paragraph_format.space_after = Pt(4)
    tr = tp.add_run(str(plan.get("title") or "Generated Report"))
    tr.font.name = "Calibri"
    tr.font.size = Pt(24)
    tr.font.bold = True
    tr.font.color.rgb = fg_main_c
    tp._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="18" w:space="6" w:color="{accent_hex}"/></w:pBdr>')
    )

    sub = str(plan.get("subtitle") or "").strip()
    meta = f"{sub}  •  " if sub else ""
    mp = doc.add_paragraph()
    mp.paragraph_format.space_after = Pt(12)
    mr = mp.add_run(f"{meta}Generated {datetime.now().strftime('%d %b %Y')}  •  Source: {source_label}")
    mr.font.size = Pt(9.5)
    mr.font.color.rgb = fg_muted_c

    def _add_callout(text_val: str) -> None:
        tbl = doc.add_table(rows=1, cols=1)
        tbl.autofit = False
        cell = tbl.cell(0, 0)
        cell.width = Inches(6.7)
        tcPr = cell._tc.get_or_add_tcPr()
        tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="F1F5F9"/>'))
        tcPr.append(
            parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{accent_hex}"/>'
                '<w:top w:val="none"/><w:right w:val="none"/><w:bottom w:val="none"/>'
                "</w:tcBorders>"
            )
        )
        tcPr.append(
            parse_xml(
                f'<w:tcMar {nsdecls("w")}>'
                '<w:top w:w="120" w:type="dxa"/><w:bottom w:w="120" w:type="dxa"/>'
                '<w:left w:w="180" w:type="dxa"/><w:right w:w="150" w:type="dxa"/>'
                "</w:tcMar>"
            )
        )
        cp = cell.paragraphs[0]
        cp.paragraph_format.space_after = Pt(0)
        for seg, is_bold in _split_bold_segments(text_val):
            cr = cp.add_run(seg)
            cr.font.size = Pt(10.5)
            cr.font.bold = is_bold
            cr.font.color.rgb = fg_main_c if is_bold else fg_body_c
        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(4)

    summary = str(plan.get("summary") or "").strip()
    if summary:
        _add_callout(f"**Executive Summary:** {summary}")

    sections = [s for s in (plan.get("sections") or []) if isinstance(s, dict)]
    for sec_obj in sections:
        hdg = str(sec_obj.get("heading") or "").strip()
        if hdg:
            hp = doc.add_paragraph()
            hp.paragraph_format.space_before = Pt(12)
            hp.paragraph_format.space_after = Pt(4)
            hp.paragraph_format.keep_with_next = True
            hr = hp.add_run(hdg)
            hr.font.name = "Calibri"
            hr.font.size = Pt(15)
            hr.font.bold = True
            hr.font.color.rgb = accent_c

        for para_txt in (sec_obj.get("paragraphs") or []):
            clean_p = str(para_txt or "").strip()
            if not clean_p:
                continue
            pp = doc.add_paragraph()
            pp.paragraph_format.space_after = Pt(6)
            for seg, is_bold in _split_bold_segments(clean_p):
                pr = pp.add_run(seg)
                pr.font.bold = is_bold
                pr.font.color.rgb = fg_main_c if is_bold else fg_body_c

        for b_txt in (sec_obj.get("bullets") or []):
            segs = _split_bold_segments(str(b_txt or ""))
            if not segs:
                continue
            bp = doc.add_paragraph(style="List Bullet")
            bp.paragraph_format.space_after = Pt(3)
            for seg, is_bold in segs:
                br = bp.add_run(seg)
                br.font.bold = is_bold
                br.font.color.rgb = fg_main_c if is_bold else fg_body_c

        callout = str(sec_obj.get("callout") or "").strip()
        if callout:
            _add_callout(callout)

        tbl_spec = sec_obj.get("table")
        if isinstance(tbl_spec, dict) and (tbl_spec.get("headers") or tbl_spec.get("rows")):
            headers = [str(h or "") for h in (tbl_spec.get("headers") or []) if str(h or "").strip()]
            rows = [list(r) for r in (tbl_spec.get("rows") or []) if isinstance(r, (list, tuple))]
            if headers:
                cols = min(7, len(headers))
                t = doc.add_table(rows=len(rows) + 1, cols=cols)
                t.style = "Table Grid"
                for c_i, h_val in enumerate(headers[:cols]):
                    c = t.cell(0, c_i)
                    c._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{accent_hex}"/>'))
                    r_run = c.paragraphs[0].add_run(h_val)
                    r_run.font.bold = True
                    r_run.font.size = Pt(10)
                    r_run.font.color.rgb = RGBColor(255, 255, 255)
                for r_i, r_row in enumerate(rows[:30], start=1):
                    fill_hex = "F8FAFC" if (r_i % 2 == 0) else "FFFFFF"
                    for c_i in range(cols):
                        c = t.cell(r_i, c_i)
                        c._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))
                        val = _plain_text(str(r_row[c_i])) if c_i < len(r_row) else ""
                        r_run = c.paragraphs[0].add_run(val)
                        r_run.font.size = Pt(9.5)
                        r_run.font.color.rgb = fg_body_c
                sp = doc.add_paragraph()
                sp.paragraph_format.space_after = Pt(4)

    doc.save(out_path)
    return {"section_count": len(sections)}


# ---------------------------------------------------------------------------
# Renderer 3: Vector PDF (.pdf) via fpdf2
# ---------------------------------------------------------------------------


def _register_pdf_unicode_fonts(pdf) -> tuple[str, bool]:
    """Register Windows Segoe UI / Arial TrueType fonts so ₹, —, and bullets never fail."""
    candidates = [
        ("SegoeUI", "C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/segoeuii.ttf"),
        ("ArialUni", "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/ariali.ttf"),
        ("CalibriUni", "C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf", "C:/Windows/Fonts/calibrii.ttf"),
    ]
    for fam, reg_p, bold_p, ital_p in candidates:
        if os.path.isfile(reg_p):
            try:
                pdf.add_font(fam, "", reg_p)
                if os.path.isfile(bold_p):
                    pdf.add_font(fam, "B", bold_p)
                if os.path.isfile(ital_p):
                    pdf.add_font(fam, "I", ital_p)
                return fam, True
            except Exception:
                continue
    return "Helvetica", False


def _pdf_safe_str(text: str, unicode_ready: bool) -> str:
    s = str(text or "")
    if unicode_ready:
        return s
    repl = {"•": "-", "—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "₹": "INR ", "…": "..."}
    for k, v in repl.items():
        s = s.replace(k, v)
    return s.encode("latin-1", "replace").decode("latin-1")


def _render_pdf(plan: dict[str, Any], out_path: str, palette: dict[str, Any], *, source_label: str) -> dict[str, Any]:
    from fpdf import FPDF
    from fpdf.fonts import FontFace

    accent = palette["accent"]

    class _ReportPDF(FPDF):
        font_family_name = "Helvetica"
        unicode_ok = False

        def footer(self):
            self.set_y(-13)
            self.set_font(self.font_family_name, "", 8.5)
            self.set_text_color(110, 120, 135)
            self.cell(0, 8, _pdf_safe_str(f"Page {self.page_no()}/{{nb}}", self.unicode_ok), align="R")

    pdf = _ReportPDF(orientation="P", unit="mm", format="A4")
    fam, uni_ok = _register_pdf_unicode_fonts(pdf)
    pdf.font_family_name = fam
    pdf.unicode_ok = uni_ok
    pdf.alias_nb_pages()
    pdf.set_margins(16, 16, 16)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    # Accent header rule & Title
    pdf.set_fill_color(*accent)
    pdf.rect(16, 14, pdf.w - 32, 1.5, style="F")
    pdf.set_y(19)
    pdf.set_font(fam, "B", 20)
    pdf.set_text_color(15, 23, 42)
    pdf.multi_cell(0, 8.5, _pdf_safe_str(str(plan.get("title") or "Generated Report"), uni_ok))

    sub = str(plan.get("subtitle") or "").strip()
    meta = f"{sub}  •  " if sub else ""
    pdf.set_font(fam, "", 9.5)
    pdf.set_text_color(100, 116, 139)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(0, 5.5, _pdf_safe_str(f"{meta}Generated {datetime.now().strftime('%d %b %Y')}  •  Source: {source_label}", uni_ok))
    pdf.ln(3)

    def _pdf_callout(txt: str) -> None:
        pdf.set_fill_color(241, 245, 249)
        pdf.set_draw_color(*accent)
        pdf.set_text_color(30, 41, 59)
        pdf.set_font(fam, "", 10)
        y0 = pdf.get_y()
        pdf.set_x(pdf.l_margin + 3)
        pdf.multi_cell(pdf.w - 32 - 3, 5.4, _pdf_safe_str(_plain_text(txt), uni_ok), fill=True)
        y1 = pdf.get_y()
        pdf.rect(pdf.l_margin, y0, 1.4, max(4, y1 - y0), style="F")
        pdf.ln(4)

    summary = str(plan.get("summary") or "").strip()
    if summary:
        _pdf_callout(f"Executive Summary: {summary}")

    sections = [s for s in (plan.get("sections") or []) if isinstance(s, dict)]
    for sec_obj in sections:
        hdg = str(sec_obj.get("heading") or "").strip()
        if hdg:
            if pdf.get_y() > pdf.h - 40:
                pdf.add_page()
            pdf.ln(2)
            pdf.set_font(fam, "B", 13.5)
            pdf.set_text_color(*accent)
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(0, 7, _pdf_safe_str(hdg, uni_ok))
            pdf.set_draw_color(226, 232, 240)
            pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
            pdf.ln(2.5)

        pdf.set_text_color(30, 41, 59)
        for p_txt in (sec_obj.get("paragraphs") or []):
            clean_p = str(p_txt or "").strip()
            if not clean_p:
                continue
            pdf.set_font(fam, "", 10.5)
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(0, 5.6, _pdf_safe_str(_plain_text(clean_p), uni_ok))
            pdf.ln(2)

        for b_txt in (sec_obj.get("bullets") or []):
            plain_b = _plain_text(str(b_txt or ""))
            if not plain_b:
                continue
            pdf.set_font(fam, "", 10)
            pdf.set_x(pdf.l_margin + 4)
            pdf.multi_cell(pdf.w - 32 - 4, 5.3, _pdf_safe_str(f"•  {plain_b}", uni_ok))
            pdf.ln(1.2)

        callout = str(sec_obj.get("callout") or "").strip()
        if callout:
            pdf.ln(1.5)
            _pdf_callout(callout)

        tbl_spec = sec_obj.get("table")
        if isinstance(tbl_spec, dict) and (tbl_spec.get("headers") or tbl_spec.get("rows")):
            headers = [str(h or "") for h in (tbl_spec.get("headers") or []) if str(h or "").strip()]
            rows = [list(r) for r in (tbl_spec.get("rows") or []) if isinstance(r, (list, tuple))]
            if headers:
                cols = min(6, len(headers))
                pdf.ln(2)
                pdf.set_font(fam, "", 9.2)
                hdr_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=accent)
                with pdf.table(
                    headings_style=hdr_style,
                    borders_layout="HORIZONTAL_LINES",
                    cell_fill_color=(248, 250, 252),
                    cell_fill_mode="EVEN_ROWS",
                    line_height=5.5,
                    padding=2,
                ) as table:
                    hdr_row = table.row()
                    for h_val in headers[:cols]:
                        hdr_row.cell(_pdf_safe_str(h_val, uni_ok))
                    for r_data in rows[:30]:
                        t_row = table.row()
                        for c_i in range(cols):
                            val = _plain_text(str(r_data[c_i])) if c_i < len(r_data) else ""
                            t_row.cell(_pdf_safe_str(val, uni_ok))
                pdf.ln(4)

    import logging
    ft_log = logging.getLogger("fontTools.subset")
    prev_lvl = ft_log.level
    ft_log.setLevel(logging.ERROR)
    try:
        pdf.output(out_path)
    finally:
        ft_log.setLevel(prev_lvl)
    return {"section_count": len(sections), "page_count": len(pdf.pages)}


# ---------------------------------------------------------------------------
# Renderer 4: Excel Workbook (.xlsx) via openpyxl
# ---------------------------------------------------------------------------


def _safe_sheet_name(raw_name: str, existing: set[str], fallback_idx: int) -> str:
    cleaned = re.sub(r'[:\\/?*\[\]]', " ", str(raw_name or "")).strip() or f"Sheet{fallback_idx}"
    cleaned = cleaned[:31]
    cand = cleaned
    n = 2
    while cand.lower() in existing:
        suffix = f"_{n}"
        cand = cleaned[: max(1, 31 - len(suffix))] + suffix
        n += 1
    existing.add(cand.lower())
    return cand


def _render_xlsx(plan: dict[str, Any], out_path: str, palette: dict[str, Any], *, source_label: str) -> dict[str, Any]:
    import openpyxl
    from openpyxl.chart import BarChart, LineChart, PieChart, Reference
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    accent_hex = _hex_str(palette["accent"])
    thin_side = Side(style="thin", color="CBD5E1")
    grid_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    hdr_fill = PatternFill("solid", fgColor=accent_hex)
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    banner_fill = PatternFill("solid", fgColor="EFF6FF")
    total_fill = PatternFill("solid", fgColor="E2E8F0")

    used_names: set[str] = set()
    sheets_spec = [s for s in (plan.get("sheets") or []) if isinstance(s, dict)]
    if not sheets_spec:
        sheets_spec = [{"name": "Data", "title": plan.get("title", "Workbook"), "headers": ["Item", "Value"], "rows": []}]

    for s_idx, sh in enumerate(sheets_spec[:8], start=1):
        sname = _safe_sheet_name(str(sh.get("name") or f"Sheet{s_idx}"), used_names, s_idx)
        ws = wb.create_sheet(title=sname)
        ws.views.sheetView[0].showGridLines = True

        headers = [str(h or "") for h in (sh.get("headers") or []) if str(h or "").strip()]
        rows = [list(r) for r in (sh.get("rows") or []) if isinstance(r, (list, tuple))]
        cols = max(len(headers), max((len(r) for r in rows), default=0), 1)
        if not headers:
            headers = [f"Column {c + 1}" for c in range(cols)]

        # Row 1: Banner title
        banner_txt = str(sh.get("title") or plan.get("title") or sname)
        ws.cell(row=1, column=1, value=banner_txt)
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=cols)
        b_cell = ws.cell(row=1, column=1)
        b_cell.font = Font(name="Calibri", size=14, bold=True, color="0F172A")
        b_cell.fill = banner_fill
        b_cell.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[1].height = 28

        # Row 2: Headers
        ws.row_dimensions[2].height = 22
        for c_i, h_val in enumerate(headers, start=1):
            hc = ws.cell(row=2, column=c_i, value=h_val)
            hc.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
            hc.fill = hdr_fill
            hc.alignment = Alignment(horizontal="center", vertical="center")
            hc.border = grid_border

        ws.freeze_panes = "A3"
        num_fmts = sh.get("number_formats") if isinstance(sh.get("number_formats"), dict) else {}

        # Rows 3..N
        data_start = 3
        for r_off, r_data in enumerate(rows[:300]):
            r_num = data_start + r_off
            ws.row_dimensions[r_num].height = 20
            for c_i in range(1, cols + 1):
                raw_v = r_data[c_i - 1] if (c_i - 1) < len(r_data) else ""
                val = _coerce_number(raw_v)
                cell = ws.cell(row=r_num, column=c_i, value=val)
                cell.font = Font(name="Calibri", size=10.5, color="1E293B")
                cell.border = grid_border
                if r_off % 2 == 1:
                    cell.fill = zebra_fill
                fmt_key = str(c_i - 1)
                if fmt_key in num_fmts and isinstance(val, (int, float, str)):
                    cell.number_format = str(num_fmts[fmt_key])
        data_end = data_start + len(rows[:300]) - 1

        # Optional summary total row (kept outside chart data range)
        sum_row = sh.get("summary_row")
        if isinstance(sum_row, list) and sum_row:
            sr_num = (data_end + 1) if data_end >= data_start else data_start
            ws.row_dimensions[sr_num].height = 22
            for c_i in range(1, cols + 1):
                s_val = _coerce_number(sum_row[c_i - 1] if (c_i - 1) < len(sum_row) else "")
                sc = ws.cell(row=sr_num, column=c_i, value=s_val)
                sc.font = Font(name="Calibri", size=11, bold=True, color="0F172A")
                sc.fill = total_fill
                sc.border = grid_border
                fmt_key = str(c_i - 1)
                if fmt_key in num_fmts:
                    sc.number_format = str(num_fmts[fmt_key])

        # Auto column widths
        for c_i in range(1, cols + 1):
            col_ltr = get_column_letter(c_i)
            max_len = len(str(headers[c_i - 1] if c_i - 1 < len(headers) else ""))
            for r_row in range(data_start, max(data_start, data_end + 1)):
                v_str = str(ws.cell(row=r_row, column=c_i).value or "")
                if not v_str.startswith("="):
                    max_len = max(max_len, len(v_str))
            ws.column_dimensions[col_ltr].width = max(12, min(42, max_len + 5))

        # Optional OpenPyXL native chart
        chart_spec = sh.get("chart")
        if isinstance(chart_spec, dict) and data_end >= data_start and cols >= 2:
            try:
                ctype_s = str(chart_spec.get("type") or "column").strip().lower()
                if ctype_s == "line":
                    ch = LineChart()
                elif ctype_s == "pie":
                    ch = PieChart()
                else:
                    ch = BarChart()
                    ch.type = "bar" if ctype_s == "bar" else "col"
                ch.title = str(chart_spec.get("title") or banner_txt)[:50]
                ch.width = 16
                ch.height = 10
                lbl_col = int(chart_spec.get("label_col", 0)) + 1
                val_cols = [int(vc) + 1 for vc in (chart_spec.get("value_cols") or [1]) if 0 <= int(vc) < cols]
                if val_cols:
                    cats = Reference(ws, min_col=lbl_col, min_row=data_start, max_row=data_end)
                    min_vc, max_vc = min(val_cols), max(val_cols)
                    if val_cols == list(range(min_vc, max_vc + 1)):
                        data_ref = Reference(ws, min_col=min_vc, min_row=2, max_col=max_vc, max_row=data_end)
                        ch.add_data(data_ref, titles_from_data=True)
                    else:
                        for vc in val_cols:
                            data_ref = Reference(ws, min_col=vc, min_row=2, max_col=vc, max_row=data_end)
                            ch.add_data(data_ref, titles_from_data=True)
                    ch.set_categories(cats)
                    anchor = f"{get_column_letter(cols + 2)}2"
                    ws.add_chart(ch, anchor)
            except Exception:
                pass

    wb.save(out_path)
    return {"sheet_count": len(wb.sheetnames)}


# ---------------------------------------------------------------------------
# Public orchestrator entry point
# ---------------------------------------------------------------------------


def create_document(
    *,
    instruction: str,
    format_type: str = "auto",
    source: str = "auto",
    source_query: str = "",
    source_path: str = "",
    files: list[str] | None = None,
    folder: str = "",
    time_filter: str = "",
    include_screen: bool = False,
    use_web_search: bool = False,
    title: str = "",
    theme: str = "auto",
    slide_count: int | None = None,
    tone: str = "",
    output_dir: str = "",
    local_ocr_fn: Callable[[str], list[str]] | None = None,
    screen_ocr_fn: Callable[[], list[str]] | None = None,
    capture_screen_fn: Callable[[], str] | None = None,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    open_file: bool = True,
    status_cb: Callable[..., None] | None = None,
    cancel_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Generate a styled .pptx, .docx, .pdf, or .xlsx file cleanly and return metadata."""
    inst = str(instruction or "").strip()
    if not inst:
        return {"ok": False, "error": "Please specify what topic or file you want to turn into slides or a document."}

    def _is_cancelled() -> bool:
        return bool(callable(cancel_fn) and cancel_fn())

    fmt = infer_output_format(format_type, inst)
    if fmt not in _VALID_FORMATS:
        fmt = "pptx"

    src_key_hint = os.path.normcase(os.path.abspath(source_path)) if (source_path and os.path.isfile(source_path)) else (source_query.strip().lower() if source_query else "")
    job_key = (fmt, " ".join(inst.lower().split()), src_key_hint, bool(include_screen))
    force_new = bool(_REDRAFT_RE.search(inst))

    # Deduplicate rapid retries / parallel identical requests unless user asked for a fresh copy
    wait_ev: threading.Event | None = None
    own_ev: threading.Event | None = None
    if not force_new:
        while True:
            with _JOB_LOCK:
                now_m = time.monotonic()
                stale_keys = [k for k, (ts, _r) in _RECENT_JOBS.items() if (now_m - ts) > _RECENT_JOB_TTL_SECS]
                for sk in stale_keys:
                    _RECENT_JOBS.pop(sk, None)
                recent_hit = _RECENT_JOBS.get(job_key)
                if recent_hit is not None:
                    _ts, cached_res = recent_hit
                    c_path = str(cached_res.get("path") or "")
                    if c_path and os.path.isfile(c_path):
                        out_cached = dict(cached_res)
                        out_cached["reused_recent"] = True
                        if open_file:
                            try:
                                out_cached["opened"] = bool(disk_assistant.open_file_on_disk(c_path).get("ok"))
                            except Exception:
                                pass
                        _emit(status_cb, f"Ready: {os.path.basename(c_path)} ({out_cached.get('size_kb', '')} KB)", persist=False)
                        return out_cached
                wait_ev = _INFLIGHT_JOBS.get(job_key)
                if wait_ev is None:
                    own_ev = threading.Event()
                    _INFLIGHT_JOBS[job_key] = own_ev
                    break
            while not wait_ev.wait(timeout=0.2):
                if _is_cancelled():
                    _emit(status_cb, "", persist=False)
                    return {"ok": False, "cancelled": True, "error": "Document creation cancelled."}
            wait_ev = None

    try:
        _emit(status_cb, f"Gathering source material for {fmt.upper()}...", persist=True)
        src_ctx = _gather_source_context(
            instruction=inst,
            source=source,
            source_query=source_query,
            source_path=source_path,
            files=files,
            folder=folder,
            time_filter=time_filter,
            include_screen=include_screen,
            local_ocr_fn=local_ocr_fn,
            screen_ocr_fn=screen_ocr_fn,
            capture_screen_fn=capture_screen_fn,
        )
        if not src_ctx.get("ok"):
            _emit(status_cb, "", persist=False)
            return src_ctx
        if _is_cancelled():
            _emit(status_cb, "", persist=False)
            return {"ok": False, "cancelled": True, "error": "Document creation timed out or was stopped."}

        prov_mode, groq_keys = _resolve_provider_mode()
        g_keys = [k for k in (gemini_keys if gemini_keys is not None else jarvis_config.load_gemini_keys()) if k]
        g_models = _resolve_gemini_models(gemini_models)

        web_notes = ""
        web_urls: list[str] = []
        if use_web_search or (not src_ctx.get("text") and not src_ctx.get("image_b64") and _WEB_FRESHNESS_RE.search(inst)):
            _emit(status_cb, "Checking latest web facts...", persist=True)
            web_notes, web_urls = _fetch_web_research(
                topic=inst,
                provider_mode=prov_mode,
                groq_keys=groq_keys,
                gemini_keys=g_keys,
                gemini_models=g_models,
            )
            if _is_cancelled():
                _emit(status_cb, "", persist=False)
                return {"ok": False, "cancelled": True, "error": "Document creation timed out or was stopped."}

        plan, prov_used, mod_used = _synthesize_doc_plan(
            fmt=fmt,
            instruction=inst,
            title_hint=title,
            source_ctx=src_ctx,
            web_notes=web_notes,
            slide_count=slide_count,
            tone=tone,
            gemini_keys=g_keys,
            gemini_models=g_models,
            status_cb=status_cb,
            cancel_fn=cancel_fn,
        )
        if _is_cancelled():
            _emit(status_cb, "", persist=False)
            return {"ok": False, "cancelled": True, "error": "Document creation timed out or was stopped."}
        if not plan:
            _emit(status_cb, "", persist=False)
            return {
                "ok": False,
                "error": (
                    "Could not generate structured document content right now "
                    "(check active Gemini/Groq API keys or internet connectivity)."
                ),
            }

        final_title = str(title or plan.get("title") or "Jarvis_Document").strip()
        primary_src = (src_ctx.get("source_paths") or [""])[0]
        dest_dir = _resolve_output_dir(output_dir=output_dir, source_path=primary_src, instruction=inst)
        out_path = _unique_output_path(dest_dir, final_title, fmt)
        palette = _resolve_theme_palette(theme=theme, instruction=inst, fmt=fmt)

        _emit(status_cb, f"Building {os.path.basename(out_path)}...", persist=True)
        src_lbl = str(src_ctx.get("source_label") or "topic prompt")

        if _is_cancelled():
            _emit(status_cb, "", persist=False)
            return {"ok": False, "cancelled": True, "error": "Document creation timed out or was stopped."}

        try:
            if fmt == "pptx":
                render_meta = _render_pptx(plan, out_path, palette, source_label=src_lbl)
            elif fmt == "docx":
                render_meta = _render_docx(plan, out_path, palette, source_label=src_lbl)
            elif fmt == "pdf":
                render_meta = _render_pdf(plan, out_path, palette, source_label=src_lbl)
            else:
                render_meta = _render_xlsx(plan, out_path, palette, source_label=src_lbl)
        except Exception as exc:
            _emit(status_cb, "", persist=False)
            return {"ok": False, "error": f"Failed to render {fmt.upper()} file: {exc}"}

        if _is_cancelled():
            try:
                if os.path.isfile(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            _emit(status_cb, "", persist=False)
            return {"ok": False, "cancelled": True, "error": "Document creation timed out or was stopped."}

        opened = False
        if open_file:
            try:
                open_res = disk_assistant.open_file_on_disk(out_path)
                opened = bool(open_res.get("ok"))
            except Exception:
                opened = False

        size_kb = round(os.path.getsize(out_path) / 1024.0, 1) if os.path.isfile(out_path) else 0.0
        _emit(status_cb, f"Ready: {os.path.basename(out_path)} ({size_kb} KB)", persist=False)

        result = {
            "ok": True,
            "path": out_path,
            "filename": os.path.basename(out_path),
            "format": fmt,
            "title": final_title,
            "theme": palette["mode"],
            "size_kb": size_kb,
            "source": src_lbl,
            "provider": prov_used,
            "model": mod_used,
            "opened": opened,
            "web_sources": web_urls,
            **render_meta,
        }
        with _JOB_LOCK:
            _RECENT_JOBS[job_key] = (time.monotonic(), dict(result))
        return result
    finally:
        if own_ev is not None:
            with _JOB_LOCK:
                if _INFLIGHT_JOBS.get(job_key) is own_ev:
                    _INFLIGHT_JOBS.pop(job_key, None)
            own_ev.set()
