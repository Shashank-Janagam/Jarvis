"""Context-aware Tone Rewriter, Smart Dictation, and Clean Code/LeetCode Writer."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

import pyautogui
import uiautomation as auto

import jarvis_config
import llm_router

DEFAULT_GROQ_CODE_MODEL = "llama-3.3-70b-versatile"

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_GMEM_ZEROINIT = 0x0040

_EDITABLE_CONTROL_TYPES = frozenset({"EditControl", "RichEditBoxControl", "TextBoxControl"})
_EDITABLE_NAME_HINTS = (
    "message body",
    "compose",
    "editor content",
    "type a message",
    "write a message",
    "type message",
    "comment",
    "reply",
    "subject",
    "description",
    "code editor",
    "note",
    "draft",
    "text area",
    "textbox",
)
_DEDICATED_EDITOR_WIN_HINTS = (
    "notepad",
    "wordpad",
    "visual studio code",
    " - code",
    "pycharm",
    "intellij",
    "webstorm",
    "sublime text",
    "notepad++",
)
_EMAIL_WIN_HINTS = ("gmail", "outlook", "yahoo mail", "proton mail", "zoho mail", "thunderbird", "compose mail")
_LINKEDIN_WIN_HINTS = ("linkedin",)
_SLACK_WIN_HINTS = ("slack", "microsoft teams", "discord", "mattermost")
_CHAT_WIN_HINTS = ("whatsapp", "telegram", "instagram", "messages")
_CODE_WIN_HINTS = (
    "leetcode",
    "hackerrank",
    "codeforces",
    "codechef",
    "geeksforgeeks",
    "neetcode",
    "interviewbit",
    "atcoder",
    "codepen",
    "jsfiddle",
    "replit",
    "codesandbox",
    "stackblitz",
    "visual studio code",
    " - code",
    "pycharm",
    "intellij",
    "webstorm",
    "jupyter",
    "colab",
    "sublime text",
    "notepad++",
)

_CODE_INTENT_RE = re.compile(
    r"\b(?:leetcode|hackerrank|codeforces|codechef|neetcode|algorithm|binary search|two pointers|"
    r"dynamic programming|dp\b|linked list|tree traversal|graph|bfs|dfs|time complexity|space complexity|"
    r"python|java\b|c\+\+|cpp|javascript|typescript|golang|rust|sql\s+query|regex|boilerplate|"
    r"function|method|class solution|snippet|refactor|debug|fix\s+(?:the\s+)?(?:bug|tle|error|code)|"
    r"write\s+(?:me\s+)?(?:a\s+)?(?:code|script|program|solution))\b",
    re.IGNORECASE,
)
_REPLACE_INTENT_RE = re.compile(
    r"\b(?:rewrite|rephrase|polish|improve|refine|make\s+(?:it|this)|shorten|expand|fix|optimize|"
    r"refactor|clean\s+up|proofread|correct|translate|solve|replace)\b",
    re.IGNORECASE,
)
_INSERT_INTENT_RE = re.compile(
    r"\b(?:insert|append|add\s+(?:a|an|this|comment)|paste\s+(?:a|an|this)?\s*snippet|"
    r"write\s+a\s+helper)\b",
    re.IGNORECASE,
)
_FOCUSED_REF_RE = re.compile(
    r"\b(?:this\s+(?:e-?mail|draft|message|mail|box|code|file|editor|solution)|"
    r"what(?:'s| is)\s+(?:in\s+(?:this|the)\s+box|here|written))\b",
    re.IGNORECASE,
)
_SCREEN_CODE_INTENT_RE = re.compile(
    r"\b(?:this\s+(?:problem|leetcode|question|bug|code|error)|on\s+(?:my\s+)?screen|"
    r"solve\s+this|fix\s+this|from\s+(?:the\s+)?screen)\b",
    re.IGNORECASE,
)
_CLIPBOARD_SOURCE_RE = re.compile(
    r"\b(?:copied|clipboard|what\s+i\s+copied|from\s+clipboard)\b",
    re.IGNORECASE,
)
_BARE_REWRITE_RE = re.compile(
    r"^(?:rewrite|rephrase|polish|shorten|improve|fix\s+grammar|clean\s+up|make\s+(?:it|this)\s+\w+)(?:\s+(?:this|it|politely|formally|concisely|casually))?[.!]?$",
    re.IGNORECASE,
)
_CLIPBOARD_DEST_RE = re.compile(
    r"\b(?:to\s+(?:my\s+)?clipboard|on\s+(?:my\s+)?clipboard|copy\s+(?:it|only|to\s+clipboard)|"
    r"just\s+copy|clipboard\s+only)\b",
    re.IGNORECASE,
)
_DEDICATED_NATIVE_EDITOR_RE = re.compile(r"\b(?:notepad|wordpad|notepad\+\+|sublime)\b", re.IGNORECASE)
_QUOTE_SEP_RE = re.compile(
    r"(?:\r?\n){1,3}(?:On\s+[^\r\n]{6,140}\bwrote:\s*|---+\s*Original Message\s*---+|"
    r"_{5,}\s*\r?\n\s*From:\s+)",
    re.IGNORECASE,
)
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_+#.-]*\s*\r?\n(.*?)```", re.DOTALL)
_PREAMBLE_LINE_RE = re.compile(
    r"^(?:sure[!,.:\s]*|here(?:'s| is)\b[^:\n]{0,80}:|rewritten\b[^:\n]{0,60}:|"
    r"revised\b[^:\n]{0,60}:|polished\b[^:\n]{0,60}:|draft\b[^:\n]{0,60}:)\s*$",
    re.IGNORECASE,
)

_UIA_ARIA_ROLE_PROP_ID = 30101


def _win32_clip_funcs():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wt.HWND]
    user32.OpenClipboard.restype = wt.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wt.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wt.BOOL
    user32.GetClipboardData.argtypes = [wt.UINT]
    user32.GetClipboardData.restype = wt.HANDLE
    user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    user32.SetClipboardData.restype = wt.HANDLE
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wt.DWORD
    kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wt.HGLOBAL
    kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    kernel32.GlobalUnlock.restype = wt.BOOL
    kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    kernel32.GlobalFree.restype = wt.HGLOBAL
    return user32, kernel32


def _foreground_title_fallback() -> str:
    """Return active window title cleanly using Win32 when no callback is provided."""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        n = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        user32.GetWindowTextW(hwnd, buf, n + 2)
        return str(buf.value or "").strip()
    except Exception:
        return ""


def get_clipboard_text() -> str:
    """Read CF_UNICODETEXT from the Windows clipboard safely without raising."""
    user32, kernel32 = _win32_clip_funcs()
    for _ in range(8):
        if user32.OpenClipboard(None):
            try:
                handle = user32.GetClipboardData(_CF_UNICODETEXT)
                if not handle:
                    return ""
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return ""
                try:
                    return str(ctypes.wstring_at(ptr) or "")
                finally:
                    kernel32.GlobalUnlock(handle)
            except Exception:
                return ""
            finally:
                user32.CloseClipboard()
        time.sleep(0.025)
    return ""


def set_clipboard_text(text: str) -> bool:
    """Write Unicode text cleanly onto the Windows clipboard (CF_UNICODETEXT)."""
    user32, kernel32 = _win32_clip_funcs()
    clip_text = str(text or "").replace("\r\n", "\n").replace("\n", "\r\n")
    data = (clip_text + "\0").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE | _GMEM_ZEROINIT, len(data))
    if not hmem:
        return False
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return False
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(hmem)

    for _ in range(8):
        if user32.OpenClipboard(None):
            ok = False
            try:
                user32.EmptyClipboard()
                if user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                    ok = True
            finally:
                user32.CloseClipboard()
            if ok:
                return True
            break
        time.sleep(0.025)

    kernel32.GlobalFree(hmem)
    return False


def _ctrl_aria_role(ctrl: Any) -> str:
    try:
        raw_el = getattr(ctrl, "Element", None)
        if raw_el is not None:
            val = raw_el.GetCurrentPropertyValue(_UIA_ARIA_ROLE_PROP_ID)
            if isinstance(val, str):
                return val.strip().lower()
    except Exception:
        pass
    return ""


def _read_uia_control_text(ctrl: Any, *, allow_text_pattern: bool = True) -> str:
    """Read text directly from ValuePattern or TextPattern without keyboard shortcuts."""
    try:
        vp = ctrl.GetValuePattern()
        if vp is not None and isinstance(vp.Value, str):
            val = vp.Value.replace("\r\n", "\n")
            if val.strip():
                return val
    except Exception:
        pass
    if allow_text_pattern:
        try:
            tp = ctrl.GetTextPattern()
            if tp is not None and tp.DocumentRange is not None:
                raw_t = tp.DocumentRange.GetText(-1)
                if isinstance(raw_t, str):
                    # Filter Chrome UIA object replacement placeholders if rich editor uses embedded spans.
                    cleaned = raw_t.replace("\r\n", "\n").replace("\r", "\n")
                    if cleaned.strip() and "\ufffc" not in cleaned:
                        return cleaned
        except Exception:
            pass
    return ""


def _is_editable_focused_control(
    foc: Any,
    *,
    active_title: str,
    wv2_focused_ok: bool = False,
) -> tuple[bool, str, bool]:
    """Verify keyboard focus is inside an editable compose/code box. Returns (is_editable, role_hint, is_monaco)."""
    if wv2_focused_ok:
        return True, "webview2", False
    if foc is None:
        return False, "", False

    win_low = str(active_title or "").lower()
    if getattr(foc, "HasKeyboardFocus", None) is False:
        return False, "", False

    chain: list[Any] = [foc]
    try:
        walker = auto.TreeWalker.ControlViewWalker
        cur = foc
        for _ in range(2):
            par = walker.GetParentControl(cur)
            if par is None:
                break
            chain.append(par)
            cur = par
    except Exception:
        pass

    foc_type = str(getattr(foc, "ControlTypeName", "") or "")
    names_low = [str(getattr(c, "Name", "") or "").strip().lower() for c in chain]
    roles_low = [_ctrl_aria_role(c) for c in chain]
    joined_names = " | ".join(n for n in names_low if n)

    is_monaco = ("editor content" in joined_names) or ("monaco" in joined_names)
    if is_monaco:
        return True, "monaco", True
    if foc_type in _EDITABLE_CONTROL_TYPES:
        return True, foc_type, False
    if any(r in ("textbox", "searchbox") for r in roles_low):
        return True, "textbox", False
    if any(any(h in nm for h in _EDITABLE_NAME_HINTS) for nm in names_low if nm):
        return True, "compose_hint", False
    if any(h in win_low for h in _DEDICATED_EDITOR_WIN_HINTS) and foc_type == "DocumentControl":
        return True, "editor_doc", False
    return False, foc_type, False


def _read_focused_editor_text(
    *,
    active_title: str,
    wv2_focus_fn: Callable[[], bool] | None = None,
    save_clipboard: bool = True,
    allow_hotkey_copy: bool = True,
) -> dict[str, Any]:
    """Read full text (including scrolled lines) from an already-focused compose or code box."""
    foc = None
    wv2_ok = bool(wv2_focus_fn()) if callable(wv2_focus_fn) else False
    try:
        with auto.UIAutomationInitializerInThread():
            foc = auto.GetFocusedControl()
            editable, role_hint, is_monaco = _is_editable_focused_control(
                foc,
                active_title=active_title,
                wv2_focused_ok=wv2_ok,
            )
            if not editable:
                return {
                    "ok": False,
                    "editable": False,
                    "text": "",
                    "via": "",
                    "error": "No compose box or code editor currently has keyboard focus.",
                }

            win_low = str(active_title or "").lower()
            is_code_site = is_monaco or any(k in win_low for k in _CODE_WIN_HINTS)
            if not is_code_site or not allow_hotkey_copy:
                use_tp = bool(_DEDICATED_NATIVE_EDITOR_RE.search(win_low))
                uia_text = _read_uia_control_text(
                    foc,
                    allow_text_pattern=use_tp,
                )
                if uia_text.strip() or not allow_hotkey_copy:
                    return {
                        "ok": True,
                        "editable": True,
                        "text": uia_text if allow_hotkey_copy else "",
                        "via": "uia" if uia_text.strip() else "focus_check",
                    }
    except Exception:
        return {
            "ok": False,
            "editable": False,
            "text": "",
            "via": "",
            "error": "Could not inspect the focused text box via UI Automation.",
        }

    if not allow_hotkey_copy:
        return {"ok": True, "editable": True, "text": "", "via": "focus_check"}

    # Rich web editors (Gmail contenteditable, LinkedIn DMs, LeetCode Monaco) expose full scrolled
    # buffer reliably on Ctrl+A -> Ctrl+C when keyboard focus is verified inside the editor.
    prev_clip = get_clipboard_text() if save_clipboard else ""
    user32, _ = _win32_clip_funcs()
    seq_before = int(user32.GetClipboardSequenceNumber() or 0)

    pyautogui.hotkey("ctrl", "a")
    time.sleep(0.05)
    pyautogui.hotkey("ctrl", "c")

    copied_ok = False
    for _ in range(16):
        time.sleep(0.025)
        if int(user32.GetClipboardSequenceNumber() or 0) != seq_before:
            copied_ok = True
            break

    copied_text = get_clipboard_text().replace("\r\n", "\n") if copied_ok else ""
    if save_clipboard and not copied_ok and prev_clip:
        set_clipboard_text(prev_clip)

    return {
        "ok": True,
        "editable": True,
        "text": copied_text,
        "via": "clipboard_copy",
        "prev_clipboard": prev_clip,
    }


def _infer_app_context(active_title: str, instruction: str) -> str:
    """Classify writing medium from foreground window title and user instruction."""
    win_l = str(active_title or "").lower()
    inst_l = str(instruction or "").lower()
    if any(k in win_l for k in _CODE_WIN_HINTS) or _CODE_INTENT_RE.search(inst_l):
        return "code"
    if any(k in win_l for k in _EMAIL_WIN_HINTS) or re.search(r"\b(?:e-?mail|gmail|outlook|cover letter|leave request)\b", inst_l):
        return "email"
    if any(k in win_l for k in _LINKEDIN_WIN_HINTS) or re.search(r"\b(?:linkedin|recruiter|connection request|referral)\b", inst_l):
        return "linkedin"
    if any(k in win_l for k in _SLACK_WIN_HINTS) or re.search(r"\b(?:slack|teams|discord)\b", inst_l):
        return "slack"
    if any(k in win_l for k in _CHAT_WIN_HINTS) or re.search(r"\b(?:whatsapp|telegram|dm\b)\b", inst_l):
        return "chat"
    return "general"


def _infer_writing_mode(mode_arg: str, app_context: str, instruction: str, source_text: str) -> str:
    m = str(mode_arg or "auto").strip().lower()
    if m in ("prose", "code"):
        return m
    if app_context == "code" or _CODE_INTENT_RE.search(instruction or ""):
        return "code"
    if source_text and re.search(r"\b(?:def\s+\w+\s*\(|class\s+Solution\b|public\s+class\b|#include\s*<|function\s+\w+\s*\()", source_text):
        return "code"
    return "prose"


def _split_email_quoted_tail(raw_text: str, app_context: str) -> tuple[str, str]:
    """Keep trailing email reply history ('On ... wrote:') intact when rewriting only the top draft."""
    if app_context != "email" or not raw_text:
        return raw_text, ""
    m = _QUOTE_SEP_RE.search(raw_text)
    if not m or m.start() <= 0:
        return raw_text, ""
    head = raw_text[: m.start()].rstrip()
    tail = raw_text[m.start() :]
    return (head, tail) if head else (raw_text, "")


def _strip_think_tags(text: str) -> str:
    return _THINK_TAG_RE.sub("", str(text or "")).strip("\r\n")


def _clean_model_output(raw_text: str, writing_mode: str) -> str:
    """Return ready-to-paste raw prose or executable code with no LLM wrappers or fences."""
    cleaned = _strip_think_tags(raw_text)
    if not cleaned:
        return ""

    if writing_mode == "code":
        fenced = _CODE_FENCE_RE.findall(cleaned)
        if fenced:
            best = max(fenced, key=len)
            return best.strip("\r\n")
        return cleaned.strip("\r\n")

    fenced = _CODE_FENCE_RE.findall(cleaned)
    if fenced and cleaned.lstrip().startswith("```"):
        cleaned = max(fenced, key=len).strip()

    lines = cleaned.splitlines()
    while lines and _PREAMBLE_LINE_RE.match(lines[0].strip()):
        lines.pop(0)
    out = "\n".join(lines).strip()
    if len(out) >= 2 and ((out[0] == '"' and out[-1] == '"') or (out[0] == "'" and out[-1] == "'")):
        out = out[1:-1].strip()
    return out


def _resolve_code_groq_models() -> list[str]:
    """Resolve coding Groq models from .env GROQ_CODE_MODEL (default llama-3.3-70b-versatile)."""
    raw = jarvis_config.get_env_setting("GROQ_CODE_MODEL", DEFAULT_GROQ_CODE_MODEL)
    models = [m.strip() for m in str(raw or "").split(",") if m.strip()]
    return models or [DEFAULT_GROQ_CODE_MODEL]


def _build_prompts(
    *,
    writing_mode: str,
    app_context: str,
    instruction: str,
    source_text: str,
    tone: str,
    active_title: str,
    has_screen: bool,
) -> tuple[str, str]:
    if writing_mode == "code":
        sys_msg = (
            "You are a precision software engineer writing clean, bug-free, optimal code ready for direct IDE/LeetCode paste. "
            "RULES:\n"
            "1. Output ONLY raw executable code (no markdown ``` fences, no prose commentary before or after code unless comments inside code were requested).\n"
            "2. Preserve exact class/method starter signatures (such as LeetCode 'class Solution:') when present in existing code or visible on screen.\n"
            "3. Match the language requested or visible in the editor tab (default Python 3 if unspecified).\n"
            "4. Handle edge cases cleanly and optimize time and space complexity."
        )
        parts = [f"Active window: {active_title or 'Editor'}"]
        if instruction:
            parts.append(f"Task: {instruction}")
        if source_text.strip():
            parts.append(f"Existing code / starter stub:\n{source_text}")
        if has_screen:
            parts.append("Inspect the attached screenshot for the full problem statement, constraints, examples, language tab, and function signature.")
        parts.append("Return ONLY the final raw code:")
        return sys_msg, "\n\n".join(parts)

    medium_hints = {
        "email": "Email draft (concise, clear paragraphs, polite closing; include a 'Subject:' line ONLY if creating a brand new email and the user asked for or implies a new email).",
        "linkedin": "LinkedIn DM / recruiter message (warm, professional, scannable, human — avoid stiff robotic buzzwords).",
        "slack": "Slack / Teams workplace message (crisp, direct, easy to scan).",
        "chat": "Short chat message (natural, concise, human).",
        "general": "Polished general written message or note.",
    }
    sys_msg = (
        "You are Jarvis Smart Writer. Turn rough English/Tenglish thoughts or an existing draft into polished, natural writing.\n"
        f"Medium: {medium_hints.get(app_context, medium_hints['general'])}\n"
        "RULES:\n"
        "1. Output ONLY the final ready-to-paste text — zero intro like 'Here is your email:' and zero surrounding quotes.\n"
        "2. Understand Tenglish/Telugu phonetic thoughts naturally and write clean idiomatic English (unless the user explicitly asks for Telugu/Tenglish).\n"
        "3. Keep every factual detail, name, date, and intent accurate without inventing promises or fake metrics."
    )
    parts = [f"Active app/window: {active_title or app_context}"]
    if tone:
        parts.append(f"Requested tone: {tone}")
    if instruction:
        parts.append(f"Instruction: {instruction}")
    if source_text.strip():
        parts.append(f"Input notes / draft:\n{source_text}")
    parts.append("Final ready-to-paste text:")
    return sys_msg, "\n\n".join(parts)


def _call_gemini_text_or_vision(
    *,
    system_text: str,
    user_text: str,
    image_b64: str = "",
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    max_tokens: int = 1200,
    temperature: float = 0.2,
    timeout: float = 11.0,
    cancel_fn: Callable[[], bool] | None = None,
) -> tuple[str, str]:
    keys = [k for k in (gemini_keys or jarvis_config.load_gemini_keys()) if k]
    models = [m for m in (gemini_models or [jarvis_config.get_env_setting("DESKTOP_PLANNER_MODEL", "gemini-3.5-flash"), jarvis_config.get_env_setting("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")]) if m]
    models = list(dict.fromkeys(models))
    if not keys or not models:
        return "", ""

    parts: list[dict[str, Any]] = []
    if image_b64:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": image_b64}})
    parts.append({"text": user_text})

    body = json.dumps({
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": float(temperature), "maxOutputTokens": int(max_tokens)},
    }).encode("utf-8")

    bad_keys: set[str] = set()
    for model_name in models:
        for api_key in keys[:3]:
            if callable(cancel_fn) and cancel_fn():
                return "", ""
            if api_key in bad_keys:
                continue
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                cand0 = (data.get("candidates") or [{}])[0]
                c_parts = (cand0.get("content") or {}).get("parts") or []
                txt = "".join(str(p.get("text") or "") for p in c_parts).strip()
                if txt:
                    return txt, model_name
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    bad_keys.add(api_key)
                continue
            except Exception:
                continue
    return "", ""


def _synthesize_writing(
    *,
    writing_mode: str,
    system_text: str,
    user_text: str,
    image_b64: str = "",
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    cancel_fn: Callable[[], bool] | None = None,
) -> tuple[str, str, str]:
    """Route writing/coding through SMART_WRITER_PROVIDER ('auto' | 'groq' | 'gemini')."""
    mode, groq_keys = llm_router.route_config("SMART_WRITER_PROVIDER")
    max_tok = 2048 if writing_mode == "code" else 700
    temp = 0.15 if writing_mode == "code" else 0.35

    if mode in ("groq", "auto") and groq_keys:
        if image_b64:
            txt_g, mod_g = llm_router.call_groq_chat(
                feature_key="SMART_WRITER_PROVIDER",
                system_text=system_text,
                user_text="",
                content_parts=[
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    {"type": "text", "text": user_text},
                ],
                vision=True,
                temperature=temp,
                max_tokens=max_tok,
                timeout=11.0,
                api_keys=groq_keys,
            )
        else:
            code_models = _resolve_code_groq_models() if writing_mode == "code" else None
            txt_g, mod_g = llm_router.call_groq_chat(
                feature_key="SMART_WRITER_PROVIDER",
                system_text=system_text,
                user_text=user_text,
                vision=False,
                temperature=temp,
                max_tokens=max_tok,
                timeout=9.0 if writing_mode == "code" else 5.5,
                api_keys=groq_keys,
                models=code_models,
            )
        if txt_g:
            return txt_g, "groq", mod_g
        if mode == "groq":
            return "", "", ""

    if callable(cancel_fn) and cancel_fn():
        return "", "", ""

    txt_gm, mod_gm = _call_gemini_text_or_vision(
        system_text=system_text,
        user_text=user_text,
        image_b64=image_b64,
        gemini_keys=gemini_keys,
        gemini_models=gemini_models,
        max_tokens=max_tok,
        temperature=temp,
        timeout=12.0,
        cancel_fn=cancel_fn,
    )
    if txt_gm:
        return txt_gm, "gemini", mod_gm
    return "", "", ""


def smart_write(
    *,
    instruction: str = "",
    text: str = "",
    source: str = "auto",
    mode: str = "auto",
    tone: str = "",
    destination: str = "active",
    replace: bool | None = None,
    include_screen: bool = False,
    active_title_fn: Callable[[], str] | None = None,
    wv2_focus_fn: Callable[[], bool] | None = None,
    paste_text_fn: Callable[[str], None] | None = None,
    capture_screen_fn: Callable[[], str] | None = None,
    gemini_keys: list[str] | None = None,
    gemini_models: list[str] | None = None,
    status_cb: Callable[[str], None] | None = None,
    cancel_fn: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Generate/rewrite polished prose or clean code and paste atomically or copy to clipboard."""
    t0 = time.perf_counter()
    inst_s = str(instruction or "").strip()
    raw_text_arg = str(text or "").strip("\r\n")
    src_arg = str(source or "auto").strip().lower()
    dest_arg = str(destination or "active").strip().lower()
    if dest_arg not in ("active", "clipboard"):
        dest_arg = "clipboard" if _CLIPBOARD_DEST_RE.search(inst_s) else "active"
    if _CLIPBOARD_DEST_RE.search(inst_s):
        dest_arg = "clipboard"

    active_title = str(active_title_fn() if callable(active_title_fn) else _foreground_title_fallback() or "")
    app_context = _infer_app_context(active_title, inst_s)
    writing_mode = _infer_writing_mode(mode, app_context, inst_s, raw_text_arg)

    if not inst_s and not raw_text_arg and src_arg == "auto":
        inst_s = "Fix bugs and complete cleanly" if writing_mode == "code" else "Rewrite clearly, concisely, and politely"

    source_text = ""
    source_used = "notes"
    focused_editable = False
    saved_prev_clip = ""

    wants_hotkey_read = (
        src_arg in ("focused", "active")
        or (
            src_arg == "auto"
            and not raw_text_arg
            and not _INSERT_INTENT_RE.search(inst_s)
            and (
                bool(_REPLACE_INTENT_RE.search(inst_s))
                or bool(_FOCUSED_REF_RE.search(inst_s))
                or (writing_mode == "code" and bool(_SCREEN_CODE_INTENT_RE.search(inst_s)))
            )
        )
    )
    if src_arg in ("focused", "active") or (src_arg == "auto" and not raw_text_arg and dest_arg == "active") or wants_hotkey_read:
        rd_focus = _read_focused_editor_text(
            active_title=active_title,
            wv2_focus_fn=wv2_focus_fn,
            save_clipboard=True,
            allow_hotkey_copy=wants_hotkey_read,
        )
        focused_editable = bool(rd_focus.get("editable"))
        saved_prev_clip = str(rd_focus.get("prev_clipboard") or "")
        if rd_focus.get("ok") and str(rd_focus.get("text") or "").strip():
            source_text = str(rd_focus.get("text") or "")
            source_used = "focused"
        elif src_arg in ("focused", "active"):
            if not focused_editable and not (writing_mode == "code" and include_screen):
                if saved_prev_clip:
                    set_clipboard_text(saved_prev_clip)
                return {
                    "ok": False,
                    "error": str(rd_focus.get("error") or "Click inside a compose box or code editor first before rewriting it."),
                    "active_window": active_title,
                }
            if writing_mode != "code" and not inst_s:
                if saved_prev_clip:
                    set_clipboard_text(saved_prev_clip)
                return {
                    "ok": False,
                    "error": "The focused compose box is empty. Dictate your points or paste a rough draft first.",
                    "active_window": active_title,
                }
            source_used = "focused" if focused_editable else "screen"

    if raw_text_arg and not source_text:
        source_text = raw_text_arg
        source_used = "notes"

    wants_clip_auto = (
        src_arg == "clipboard"
        or (
            src_arg == "auto"
            and not include_screen
            and (bool(_CLIPBOARD_SOURCE_RE.search(inst_s)) or bool(_BARE_REWRITE_RE.match(inst_s)))
        )
    )
    if not source_text and wants_clip_auto:
        clip_now = get_clipboard_text().replace("\r\n", "\n")
        if clip_now.strip():
            source_text = clip_now
            source_used = "clipboard"

    # Decide whether to capture visible screen context (e.g., LeetCode problem statement or reply context).
    wants_screen = bool(include_screen) or (
        writing_mode == "code"
        and callable(capture_screen_fn)
        and (
            bool(_SCREEN_CODE_INTENT_RE.search(inst_s))
            or any(k in active_title.lower() for k in ("leetcode", "hackerrank", "codeforces", "codechef", "geeksforgeeks", "neetcode"))
            or not source_text.strip()
        )
    )
    if writing_mode == "prose" and bool(include_screen) and callable(capture_screen_fn):
        wants_screen = True

    screen_b64 = ""
    if wants_screen and callable(capture_screen_fn):
        try:
            screen_b64 = str(capture_screen_fn() or "")
            if screen_b64 and not source_text.strip():
                source_used = "screen"
        except Exception:
            screen_b64 = ""

    if not source_text.strip() and not inst_s and not screen_b64:
        return {
            "ok": False,
            "error": "Nothing to write or rewrite yet. Dictate your thoughts, click an open draft box, or copy text to clipboard first.",
            "active_window": active_title,
        }

    # Preserve Gmail/email quoted history tail when rewriting an in-place reply draft.
    draft_body, quoted_tail = _split_email_quoted_tail(source_text, app_context) if source_used == "focused" else (source_text, "")

    if replace is not None:
        do_replace = bool(replace)
    elif source_used == "focused":
        if _INSERT_INTENT_RE.search(inst_s):
            do_replace = False
        elif _REPLACE_INTENT_RE.search(inst_s) or bool(draft_body.strip()):
            do_replace = True
        else:
            do_replace = False
    else:
        do_replace = False

    if callable(status_cb):
        prov_hint, _ = llm_router.route_config("SMART_WRITER_PROVIDER")
        lbl = "Groq" if prov_hint in ("groq", "auto") else "Gemini"
        status_cb(f"{'Writing code' if writing_mode == 'code' else 'Polishing text'} ({lbl})...")

    sys_msg, usr_msg = _build_prompts(
        writing_mode=writing_mode,
        app_context=app_context,
        instruction=inst_s,
        source_text=draft_body,
        tone=str(tone or "").strip(),
        active_title=active_title,
        has_screen=bool(screen_b64),
    )

    raw_out, provider_used, model_used = _synthesize_writing(
        writing_mode=writing_mode,
        system_text=sys_msg,
        user_text=usr_msg,
        image_b64=screen_b64,
        gemini_keys=gemini_keys,
        gemini_models=gemini_models,
        cancel_fn=cancel_fn,
    )
    final_core = _clean_model_output(raw_out, writing_mode)
    if not final_core:
        if saved_prev_clip:
            set_clipboard_text(saved_prev_clip)
        return {
            "ok": False,
            "error": "Could not generate a rewrite right now (AI provider unreachable or quota exhausted).",
            "active_window": active_title,
        }

    final_text = f"{final_core}{quoted_tail}" if (quoted_tail and dest_arg == "active" and do_replace) else final_core

    dest_used = dest_arg
    did_paste = False
    copied_fallback = False

    if dest_arg == "active":
        # Verify an editable field actually holds focus before Ctrl+A/Ctrl+V so we never overwrite non-inputs.
        if not focused_editable:
            try:
                with auto.UIAutomationInitializerInThread():
                    foc_now = auto.GetFocusedControl()
                    wv2_now = bool(wv2_focus_fn()) if callable(wv2_focus_fn) else False
                    focused_editable, _, _ = _is_editable_focused_control(
                        foc_now,
                        active_title=active_title,
                        wv2_focused_ok=wv2_now,
                    )
            except Exception:
                focused_editable = False

        if focused_editable:
            if do_replace:
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.04)
            if callable(paste_text_fn):
                paste_text_fn(final_text)
                did_paste = True
            elif set_clipboard_text(final_text):
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.05)
                did_paste = True
        else:
            if set_clipboard_text(final_text):
                dest_used = "clipboard"
                copied_fallback = True
            else:
                return {
                    "ok": False,
                    "error": "No editable compose box was focused and clipboard write failed.",
                    "active_window": active_title,
                }
    else:
        if not set_clipboard_text(final_text):
            return {
                "ok": False,
                "error": "Failed to copy polished text to the Windows clipboard.",
                "active_window": active_title,
            }

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    if callable(status_cb):
        if did_paste:
            status_cb("Pasted code cleanly." if writing_mode == "code" else "Pasted polished text.")
        elif copied_fallback:
            status_cb("No box focused — copied to clipboard.")
        else:
            status_cb("Copied to clipboard.")

    preview = " ".join(final_core.splitlines())[:160]
    res: dict[str, Any] = {
        "ok": True,
        "mode": writing_mode,
        "context": app_context,
        "source_used": source_used,
        "destination_used": dest_used,
        "replaced": bool(do_replace and did_paste),
        "copied_fallback": copied_fallback,
        "provider": provider_used,
        "model": model_used,
        "elapsed_ms": elapsed_ms,
        "chars": len(final_text),
        "preview": preview,
        "text": final_text[:4000],
        "active_window": active_title,
    }
    if copied_fallback:
        res["note"] = "No editable compose box was focused, so the output was copied cleanly to your clipboard (press Ctrl+V after clicking your box)."
    return res
