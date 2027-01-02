"""Operating modes for Jarvis: Drive (default) and Background (no cursor hijack).

Single code-enforced gate checked by desktop_jarvis.run_tool() and jarvis_planner._execute_goal().
- drive:      Full desktop control (default).
- background: Control target windows without stealing cursor/focus via Tier 1 CDP DOM,
              Tier 2 UIA patterns (Invoke/Toggle/Select/Value/Scroll + PrintWindow capture),
              or Tier 3 PostMessageW on safe classic Win32 windows. Refuses honestly when a
              window/action requires foreground Drive mode.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes as wt
import io
import os
import threading

MODES = ("drive", "background")

MODE_LABELS: dict[str, str] = {
    "drive": "Drive",
    "background": "Background",
}

MODE_BADGES: dict[str, str] = {
    "drive": "DRIVE",
    "background": "BG",
}

MODE_DESCRIPTIONS: dict[str, str] = {
    "drive": "Full control — clicks, types, and completes tasks normally.",
    "background": "No cursor hijack — uses Chrome DOM, UIA patterns, or Win32 PostMessage when supported.",
}

_MODE_ALIASES: dict[str, str] = {
    "drive": "drive",
    "normal": "drive",
    "full": "drive",
    "auto": "drive",
    "default": "drive",
    "drive mode": "drive",
    "full control": "drive",
    "background": "background",
    "bg": "background",
    "bg mode": "background",
    "background mode": "background",
    "no cursor": "background",
}

READ_ONLY_TOOLS = frozenset({
    "see_screen",
    "list_open_windows",
    "list_ui_elements",
    "read_image_text",
    "find_file",
    "read_file_snippet",
    "cdp_snapshot",
    "cdp_read_tabs",
    "list_watches",
    "list_monitor_rules",
    "screen_monitor_status",
    "list_memories",
    "get_site_playbook",
    "get_operating_mode",
    "whatsapp_digest",
    "analyze_notifications",
    "list_clipboard_history",
    "search_clipboard_history",
    "list_reminders",
    "list_routines",
    "system_status",
})

CONTROL_TOOLS = frozenset({
    "set_operating_mode",
    "annotate_screen",
    "clear_annotations",
    "stop_watching",
    "stop_watch",
    "quit_jarvis",
    "wait_for_screen",
    "remember_fact",
    "forget_fact",
    "set_communication_style",
    "pause_goal",
    "resume_goal",
    "set_auto_next",
    "start_screen_monitor",
    "stop_screen_monitor",
    "add_monitor_rule",
    "remove_monitor_rule",
    "execute_goal",
})

# Tier 1 background-safe browser DOM tools (execute inside Chrome without moving the cursor or stealing focus).
TIER1_CDP_TOOLS = frozenset({
    "cdp_open",
    "cdp_navigate",
    "cdp_click",
    "cdp_type",
    "cdp_select",
    "cdp_scroll",
    "cdp_snapshot",
    "cdp_read_tabs",
})

# Window classes known to ignore or drop Win32 PostMessageW input (Chromium, Electron, UWP, games, GPU surfaces).
_UNSAFE_POSTMSG_CLASS_TOKENS = (
    "chrome_widgetwin",
    "applicationframewindow",
    "mozilla",
    "sdl_app",
    "unitywndclass",
    "unrealwindow",
    "glfw",
    "windows.ui.core.corewindow",
    "xaml",
    "hwndeveloper",
    "qt6",
    "qt5",
)

_LOCK = threading.Lock()
_CURRENT_MODE = "drive"
_BG_TAB_ID = ""
_BG_TAB_URL = ""

# Win32 constants
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_MOUSEWHEEL = 0x020A
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_CHAR = 0x0102
_MK_LBUTTON = 0x0001
_MK_RBUTTON = 0x0002
_VK_RETURN = 0x0D
_PW_RENDERFULLCONTENT = 0x00000002


def normalize_mode(raw: str | None) -> str | None:
    s = " ".join(str(raw or "").strip().lower().replace("-", " ").replace("_", " ").split())
    if not s:
        return None
    if s in _MODE_ALIASES:
        return _MODE_ALIASES[s]
    s_under = s.replace(" ", "_")
    return s_under if s_under in MODES else None


def get_mode() -> str:
    with _LOCK:
        return _CURRENT_MODE


def set_mode(raw: str) -> dict:
    global _CURRENT_MODE
    norm = normalize_mode(raw)
    if norm is None:
        return {
            "ok": False,
            "error": f"Unknown operating mode '{raw}'. Choose one of: {', '.join(MODES)}.",
            "valid_modes": list(MODES),
        }
    with _LOCK:
        prev = _CURRENT_MODE
        _CURRENT_MODE = norm
        if norm != "background":
            global _BG_TAB_ID, _BG_TAB_URL
            _BG_TAB_ID = ""
            _BG_TAB_URL = ""
    return {
        "ok": True,
        "mode": norm,
        "previous": prev,
        "label": MODE_LABELS[norm],
        "badge": MODE_BADGES[norm],
        "description": MODE_DESCRIPTIONS[norm],
    }


def is_read_only_call(name: str, args: dict | None = None) -> bool:
    if name in READ_ONLY_TOOLS:
        return True
    if name == "clipboard_action":
        return str((args or {}).get("action") or "").strip().lower() in ("read", "get", "list", "search")
    if name == "system_control":
        return str((args or {}).get("action") or "").strip().lower() in ("status", "battery", "wifi_status", "info")
    if name == "focus_mode":
        return str((args or {}).get("action") or "").strip().lower() == "status"
    if name == "window_layout":
        return str((args or {}).get("action") or "").strip().lower() == "list"
    return False


def is_control_call(name: str) -> bool:
    return name in CONTROL_TOOLS


def get_bg_tab_id() -> str:
    with _LOCK:
        return _BG_TAB_ID


def get_bg_tab_url() -> str:
    with _LOCK:
        return _BG_TAB_URL


def set_bg_tab(tab_id: str | int, url: str = "") -> None:
    global _BG_TAB_ID, _BG_TAB_URL
    tid = str(tab_id or "").strip()
    if not tid:
        return
    with _LOCK:
        _BG_TAB_ID = tid
        if url:
            _BG_TAB_URL = str(url).strip()


def clear_bg_tab() -> None:
    global _BG_TAB_ID, _BG_TAB_URL
    with _LOCK:
        _BG_TAB_ID = ""
        _BG_TAB_URL = ""


def infer_goal_url(goal: str, site_home_urls: dict | None = None, site_search_urls: dict | None = None) -> str | None:
    """Infer a starting http(s) URL from a goal so Background mode can open a hidden Chrome tab."""
    import re
    from urllib.parse import quote_plus

    raw = str(goal or "").strip()
    if not raw:
        return None
    m_url = re.search(r"https?://[^\s'\"<>]+", raw, re.I)
    if m_url:
        return m_url.group(0).rstrip(".,;)")
    low = " ".join(re.findall(r"[a-z0-9.]+", raw.lower()))
    m_dom = re.search(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|in|org|io|net|co|ai|app))\b", low)
    if m_dom:
        return f"https://{m_dom.group(1)}"
    homes = dict(site_home_urls or {})
    # Check multi-word/longer aliases first so 'primevideo' matches before 'prime'.
    for key in sorted(homes.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key.lower())}\b", low):
            return homes[key]
    searches = dict(site_search_urls or {})
    for key in sorted(searches.keys(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(key.lower())}\b", low):
            m_q = re.search(r"\b(?:search(?:\s+for)?|find|buy|order|look up)\s+(.+?)(?:\s+on\s+|\s+in\s+|$)", raw, re.I)
            if m_q:
                q_val = m_q.group(1).strip()
                if q_val and q_val.lower() != key.lower():
                    return searches[key].format(q=quote_plus(q_val))
            tmpl = searches[key]
            from urllib.parse import urlparse
            p = urlparse(tmpl)
            return f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else tmpl
    return None


def mode_live_hint(mode: str) -> str:
    if mode == "background":
        return (
            "[OPERATING MODE: BACKGROUND] Do NOT take over the user's cursor or switch away from their active tab/app. "
            "You CAN open and drive websites inside an inactive hidden Chrome tab (`active: false`) via `execute_goal` or `cdp_*` tools, "
            "send WhatsApp Web messages silently via `send_chat_message(app='whatsapp', ...)`, "
            "AND monitor/auto-reply to WhatsApp Web chats silently via `watch_chat(contact, goal)`! "
            "If a step hits a canvas (seat map), CAPTCHA, QR login, payment, or desktop app needing focus, tell the user honestly to switch to that tab or Drive mode."
        )
    return "[OPERATING MODE: DRIVE] Full interactive desktop control is active."


def _get_window_class(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        ctypes.windll.user32.GetClassNameW(int(hwnd), buf, 128)
        return buf.value.strip()
    except Exception:
        return ""


def _get_window_title(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(int(hwnd), buf, 256)
        return buf.value.strip()
    except Exception:
        return ""


def is_postmessage_safe_window(hwnd: int) -> bool:
    """Return True only for classic Win32 windows likely to honor PostMessageW background input."""
    if os.name != "nt" or not hwnd:
        return False
    cls = _get_window_class(hwnd).lower()
    if not cls:
        return False
    return not any(tok in cls for tok in _UNSAFE_POSTMSG_CLASS_TOKENS)


def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _bg_resolve_child_and_client(hwnd: int, screen_x: int, screen_y: int) -> tuple[int, int, int]:
    """Map screen coordinates to the deepest visible child window + client (cx, cy) without activating."""
    u32 = ctypes.windll.user32
    cur = int(hwnd)
    for _ in range(6):
        pt = wt.POINT(int(screen_x), int(screen_y))
        u32.ScreenToClient(cur, ctypes.byref(pt))
        child = int(u32.ChildWindowFromPointEx(cur, pt, 0x0001 | 0x0002) or 0)  # skip invisible & disabled
        if not child or child == cur:
            break
        cur = child
    pt = wt.POINT(int(screen_x), int(screen_y))
    u32.ScreenToClient(cur, ctypes.byref(pt))
    return cur, int(pt.x), int(pt.y)


def _uia_find_in_hwnd(dj, hwnd: int, query: str, index: int = 1):
    """Find a matching UIA control inside hwnd without focusing it."""
    q_norm = " ".join(str(query or "").strip().lower().split())
    if not q_norm or not hwnd:
        return None
    auto = dj.auto
    with auto.UIAutomationInitializerInThread():
        root = auto.ControlFromHandle(int(hwnd))
        if root is None:
            return None
        exact = []
        partial = []
        stack = [(root, 0)]
        visited = 0
        while stack and visited < 500:
            ctrl, depth = stack.pop(0)
            visited += 1
            try:
                nm = " ".join(str(ctrl.Name or "").split()).strip()
                ctype = str(ctrl.ControlTypeName or "")
            except Exception:
                continue
            if nm:
                nm_low = nm.lower()
                if nm_low == q_norm and ctype not in ("WindowControl", "PaneControl"):
                    exact.append(ctrl)
                elif q_norm in nm_low and ctype in (
                    "ButtonControl", "MenuItemControl", "TabItemControl", "HyperlinkControl",
                    "CheckBoxControl", "RadioButtonControl", "ListItemControl", "EditControl",
                    "ComboBoxControl", "TreeItemControl", "DataItemControl",
                ):
                    partial.append(ctrl)
            if depth < 14:
                try:
                    for ch in ctrl.GetChildren() or []:
                        stack.append((ch, depth + 1))
                except Exception:
                    pass
        pool = exact or partial
        if not pool:
            return None
        pick = max(0, min(len(pool) - 1, int(index or 1) - 1))
        return pool[pick]


def _uia_try_activate_control(ctrl) -> str | None:
    """Invoke/Toggle/Select/Expand a UIA control with ZERO cursor movement and ZERO focus steal."""
    for pat_name, method_name in (
        ("GetInvokePattern", "Invoke"),
        ("GetSelectionItemPattern", "Select"),
        ("GetTogglePattern", "Toggle"),
        ("GetExpandCollapsePattern", "Expand"),
    ):
        getter = getattr(ctrl, pat_name, None)
        if not callable(getter):
            continue
        try:
            pat = getter()
            if pat is not None:
                getattr(pat, method_name)()
                return f"{pat_name}.{method_name}"
        except Exception:
            continue
    return None


def _is_password_control(ctrl) -> bool:
    try:
        if bool(getattr(ctrl, "IsPassword", False)):
            return True
    except Exception:
        pass
    try:
        nm = str(ctrl.Name or "").lower()
        return any(tok in nm for tok in ("password", "passcode", "pin", "otp", "cvv"))
    except Exception:
        return False


def _bg_blocked_result(name: str, win_title: str, reason: str = "") -> dict:
    extra = f" ({reason})" if reason else ""
    return {
        "ok": False,
        "background_blocked": True,
        "needs_foreground": True,
        "mode": "background",
        "active_window": win_title,
        "error": (
            f"Background mode cannot safely run '{name}' on '{win_title or 'active window'}'{extra} "
            "without taking over your cursor or focus. Switch to Drive mode to run it."
        ),
    }


def try_background_action(dj, name: str, args: dict | None, target_hwnd: int | None = None) -> tuple[dict, str | None] | None:
    """Handle tool execution in Background mode without stealing cursor or foreground focus.

    Returns:
        None            -> Tool is safe to run normally (read-only, control, or Tier 1 Chrome DOM/CDP).
        (result, image) -> Handled directly in background OR refused cleanly with needs_foreground=True.
    """
    a = args or {}
    if is_read_only_call(name, a) or is_control_call(name) or name in TIER1_CDP_TOOLS:
        return None
    if os.name != "nt":
        return _bg_blocked_result(name, "", "non-Windows platform"), None

    hwnd = int(target_hwnd or getattr(dj.nav.LOCAL, "observed", None) or dj._uia_fg_hwnd() or 0)
    win_title = _get_window_title(hwnd) if hwnd else ""

    # Tier 1: WhatsApp Web silent background chat monitoring (DOM polling + silent replies, zero cursor/focus steal).
    if name == "watch_chat":
        ext_b = getattr(dj, "EXT_BRIDGE", None)
        if ext_b is not None and ext_b.is_connected():
            return None  # Let start_watch_chat run; _watch_chat_worker enters hidden-tab WhatsApp Web mode automatically.
        return _bg_blocked_result(
            name, win_title,
            "Jarvis DOM Bridge Chrome extension is NOT connected — open Chrome and check the extension is ON",
        ), None

    # Tier 1: WhatsApp Web silent background send (never steals focus or cursor from YouTube/IDE).
    if name == "send_chat_message":
        app_low = str(a.get("app") or "whatsapp").strip().lower()
        if "whatsapp" not in app_low:
            return _bg_blocked_result(name, win_title, "background chat send supports WhatsApp Web only"), None
        ext_b = getattr(dj, "EXT_BRIDGE", None)
        if not (ext_b is not None and ext_b.is_connected()):
            return _bg_blocked_result(
                name, win_title,
                "Jarvis DOM Bridge Chrome extension is NOT connected — open Chrome and check the extension is ON",
            ), None
        contact = str(a.get("contact") or "").strip()
        message = str(a.get("message") or "")
        should_send = bool(a.get("send", True))
        wa_res = ext_b.send_whatsapp_web(contact, message, send=should_send)
        wa_res["mode"] = "background"
        if wa_res.get("tab_id"):
            set_bg_tab(wa_res["tab_id"], "https://web.whatsapp.com")
        return wa_res, None

    # Tier 1 shortcut: open URLs or known web sites in a HIDDEN background Chrome tab (active: false).
    if name == "open_app":
        raw_target = str(a.get("name") or "").strip()
        target_url = ""
        if raw_target.startswith(("http://", "https://")):
            target_url = raw_target
        else:
            low_t = raw_target.lower()
            homes = getattr(getattr(dj, "cdp", None), "cdp", None)
            home_map = getattr(homes, "SITE_HOME_URLS", {}) if homes is not None else {}
            if low_t in home_map:
                target_url = home_map[low_t]
            elif "." in low_t and " " not in low_t and getattr(dj, "cdp", None) is not None:
                target_url = f"https://{raw_target}"
        if target_url and getattr(dj, "EXT_BRIDGE", None) and dj.EXT_BRIDGE.is_connected():
            try:
                nav_res = dj.cdp.navigate(target_url, tab_id=get_bg_tab_id(), background=True)
                if nav_res.get("tab_id"):
                    set_bg_tab(nav_res["tab_id"], nav_res.get("url") or target_url)
                nav_res["mode"] = "background"
                nav_res["background_tab"] = True
                return nav_res, None
            except Exception as exc:
                return _bg_blocked_result(name, raw_target or win_title, f"background tab open failed: {exc}"), None
        return _bg_blocked_result(name, raw_target or win_title, "launching/focusing desktop apps requires Drive mode"), None

    # Tier 2: UIA Invoke / Select / Toggle / Expand pattern (zero mouse move, zero focus steal).
    if name == "click_ui_element":
        q = str(a.get("name") or "").strip()
        idx = int(a.get("index") or 1)
        if hwnd and q:
            try:
                ctrl = _uia_find_in_hwnd(dj, hwnd, q, index=idx)
                if ctrl is not None:
                    used = _uia_try_activate_control(ctrl)
                    if used:
                        return {
                            "ok": True,
                            "mode": "background",
                            "background_method": f"uia:{used}",
                            "clicked": str(ctrl.Name or q),
                            "active_window": win_title,
                        }, capture_window_printwindow_b64(hwnd)
            except Exception:
                pass
        return _bg_blocked_result(name, win_title, "no background UIA Invoke/Select/Toggle pattern found"), None

    # Tier 2/3: Text entry without focus steal (UIA ValuePattern first, then PostMessageW WM_CHAR on classic Win32).
    if name == "type_text":
        text = str(a.get("text") or "")
        press_enter = bool(a.get("press_enter", False))
        if not hwnd:
            return _bg_blocked_result(name, win_title, "no target window"), None
        # Tier 2: UIA ValuePattern on focused/first editable control inside hwnd.
        try:
            with dj.auto.UIAutomationInitializerInThread():
                root = dj.auto.ControlFromHandle(hwnd)
                foc = None
                try:
                    cand = dj.auto.GetFocusedControl()
                    if cand is not None and int(getattr(cand, "NativeWindowHandle", 0) or 0):
                        u32 = ctypes.windll.user32
                        if u32.GetAncestor(int(cand.NativeWindowHandle), 3) == u32.GetAncestor(hwnd, 3):
                            foc = cand
                except Exception:
                    foc = None
                if foc is None and root is not None:
                    stack = [(root, 0)]
                    seen = 0
                    while stack and seen < 220:
                        c, d = stack.pop(0)
                        seen += 1
                        if str(c.ControlTypeName or "") in ("EditControl", "DocumentControl"):
                            foc = c
                            break
                        if d < 10:
                            for ch in c.GetChildren() or []:
                                stack.append((ch, d + 1))
                if foc is not None and not _is_password_control(foc):
                    vp = foc.GetValuePattern()
                    if vp is not None:
                        vp.SetValue(text)
                        if press_enter and is_postmessage_safe_window(hwnd):
                            ch_h = int(getattr(foc, "NativeWindowHandle", 0) or hwnd)
                            u32 = ctypes.windll.user32
                            u32.PostMessageW(ch_h, _WM_KEYDOWN, _VK_RETURN, 0)
                            u32.PostMessageW(ch_h, _WM_KEYUP, _VK_RETURN, 0)
                        return {
                            "ok": True,
                            "mode": "background",
                            "background_method": "uia:ValuePattern.SetValue",
                            "typed_len": len(text),
                            "submitted": bool(press_enter and is_postmessage_safe_window(hwnd)),
                            "active_window": win_title,
                        }, capture_window_printwindow_b64(hwnd)
        except Exception:
            pass
        # Tier 3: PostMessageW WM_CHAR on classic Win32 windows.
        if is_postmessage_safe_window(hwnd):
            try:
                u32 = ctypes.windll.user32
                for ch in text:
                    u32.PostMessageW(hwnd, _WM_CHAR, ord(ch), 0)
                if press_enter:
                    u32.PostMessageW(hwnd, _WM_KEYDOWN, _VK_RETURN, 0)
                    u32.PostMessageW(hwnd, _WM_KEYUP, _VK_RETURN, 0)
                return {
                    "ok": True,
                    "mode": "background",
                    "background_method": "win32:PostMessageW(WM_CHAR)",
                    "typed_len": len(text),
                    "submitted": press_enter,
                    "active_window": win_title,
                }, capture_window_printwindow_b64(hwnd)
            except Exception as exc:
                return _bg_blocked_result(name, win_title, f"PostMessage failed: {exc}"), None
        return _bg_blocked_result(name, win_title, "window class ignores background WM_CHAR/SetValue"), None

    # Tier 3: PostMessageW click for classic Win32 windows only.
    if name == "click_screen":
        if not hwnd or not is_postmessage_safe_window(hwnd):
            return _bg_blocked_result(name, win_title, "Chromium/Electron/UWP windows drop background mouse messages"), None
        try:
            px, py, _, _ = dj._resolve_screen_xy(float(a["x"]), float(a["y"]))
            child_h, cx, cy = _bg_resolve_child_and_client(hwnd, px, py)
            lp = _make_lparam(cx, cy)
            btn = str(a.get("button") or "left").lower()
            u32 = ctypes.windll.user32
            if btn == "right":
                u32.PostMessageW(child_h, _WM_RBUTTONDOWN, _MK_RBUTTON, lp)
                u32.PostMessageW(child_h, _WM_RBUTTONUP, 0, lp)
            else:
                u32.PostMessageW(child_h, _WM_LBUTTONDOWN, _MK_LBUTTON, lp)
                u32.PostMessageW(child_h, _WM_LBUTTONUP, 0, lp)
            return {
                "ok": True,
                "mode": "background",
                "background_method": "win32:PostMessageW(click)",
                "clicked_px": [int(px), int(py)],
                "button": btn,
                "active_window": win_title,
            }, capture_window_printwindow_b64(hwnd)
        except Exception as exc:
            return _bg_blocked_result(name, win_title, str(exc)), None

    # Tier 3: Scroll via Win32 WM_MOUSEWHEEL on classic Win32 windows.
    if name == "scroll_screen":
        amt = int(float(a.get("amount") or -120))
        if hwnd and is_postmessage_safe_window(hwnd):
            try:
                u32 = ctypes.windll.user32
                wp = ((amt & 0xFFFF) << 16)
                u32.PostMessageW(hwnd, _WM_MOUSEWHEEL, wp, 0)
                return {
                    "ok": True,
                    "mode": "background",
                    "background_method": "win32:PostMessageW(WM_MOUSEWHEEL)",
                    "amount": amt,
                    "active_window": win_title,
                }, capture_window_printwindow_b64(hwnd)
            except Exception as exc:
                return _bg_blocked_result(name, win_title, str(exc)), None
        return _bg_blocked_result(name, win_title, "use cdp_scroll for Chrome tabs or Drive mode"), None

    # Everything else (press_hotkey, click_tag, share_file, upload_file, send_chat_message, drag, etc.)
    return _bg_blocked_result(name, win_title, "action requires foreground focus"), None


def capture_window_printwindow_b64(hwnd: int, max_dim: int = 1280, quality: int = 65) -> str | None:
    """Capture a specific window (even when occluded) via Win32 PrintWindow without changing focus."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    rect = wt.RECT()
    if not u32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
        return None
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w <= 10 or h <= 10:
        return None
    hdc_win = u32.GetWindowDC(int(hwnd))
    if not hdc_win:
        return None
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = g32.CreateCompatibleDC(hdc_win)
        hbmp = g32.CreateCompatibleBitmap(hdc_win, w, h)
        old_obj = g32.SelectObject(hdc_mem, hbmp)
        ok = u32.PrintWindow(int(hwnd), hdc_mem, _PW_RENDERFULLCONTENT)
        if not ok:
            ok = u32.PrintWindow(int(hwnd), hdc_mem, 0)
        if not ok:
            return None

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wt.DWORD),
                ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD),
                ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD),
            ]

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        rows = g32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        if rows != h:
            return None
        img = Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim))
        bio = io.BytesIO()
        img.save(bio, format="JPEG", quality=int(quality))
        return base64.b64encode(bio.getvalue()).decode("ascii")
    except Exception:
        return None
    finally:
        if old_obj and hdc_mem:
            g32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            g32.DeleteObject(hbmp)
        if hdc_mem:
            g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(int(hwnd), hdc_win)
