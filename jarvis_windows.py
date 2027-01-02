"""Extracted Windows matching, PWA focus, early launch, browser tabs, and local instant commands."""
from __future__ import annotations

def _window_class_and_exe(_dj, hwnd: int) -> tuple[str, str]:
    """Return (Win32 class name, executable filename lowercase) for a window handle."""
    cls_name = ""
    exe_name = ""
    if not hwnd:
        return cls_name, exe_name
    try:
        from ctypes import wintypes as wt

        u32 = _dj.ctypes.windll.user32
        k32 = _dj.ctypes.windll.kernel32
        u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, _dj.ctypes.c_int]
        u32.GetClassNameW.restype = _dj.ctypes.c_int
        u32.GetWindowThreadProcessId.argtypes = [wt.HWND, _dj.ctypes.POINTER(wt.DWORD)]
        u32.GetWindowThreadProcessId.restype = wt.DWORD
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, _dj.ctypes.POINTER(wt.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL

        cls_buf = _dj.ctypes.create_unicode_buffer(128)
        u32.GetClassNameW(hwnd, cls_buf, 128)
        cls_name = cls_buf.value
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, _dj.ctypes.byref(pid))
        if pid.value:
            hproc = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if hproc:
                try:
                    buf = _dj.ctypes.create_unicode_buffer(512)
                    sz = wt.DWORD(512)
                    if k32.QueryFullProcessImageNameW(hproc, 0, buf, _dj.ctypes.byref(sz)):
                        exe_name = buf.value.rsplit("\\", 1)[-1].lower()
                finally:
                    k32.CloseHandle(hproc)
    except Exception:
        pass
    return cls_name, exe_name


def _matching_windows(_dj, needle: str, exclude_browsers: bool = False) -> list:
    """Return visible open windows matching needle by title, File Explorer class, or executable name."""
    f_needle = _dj._fold_ascii(" ".join(needle.strip().split()))
    if not f_needle:
        return []
    compact_needle = "".join(ch for ch in f_needle if ch.isalnum()) if (" " not in f_needle and len(f_needle) >= 5) else ""
    alias_exes = _dj._APP_PROC_ALIASES.get(f_needle, ())
    wants_explorer = f_needle in ("file explorer", "explorer", "files", "this pc", "my computer")
    fg_hwnd = _dj.ctypes.windll.user32.GetForegroundWindow()
    hits = []
    for w in _dj.pyautogui.getAllWindows():
        try:
            if not w.title or not getattr(w, "visible", True):
                continue
            is_min = bool(getattr(w, "isMinimized", False))
            ww = int(getattr(w, "width", 0) or 0)
            wh = int(getattr(w, "height", 0) or 0)
        except Exception:
            continue
        if not is_min and (ww <= 4 or wh <= 4):
            continue
        f_title = _dj._fold_ascii(w.title.strip())
        if f_title in ("jarvis", "jarviscaption") and f_needle not in ("jarvis", "jarviscaption"):
            continue
        hwnd = int(getattr(w, "_hWnd", 0) or 0)
        cls_name, exe_name = _dj._window_class_and_exe(hwnd) if hwnd else ("", "")
        if cls_name in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            continue
        is_browser_win = any(b in f_title for b in ("chrome", "edge", "firefox", "brave", "coc coc")) or exe_name in (
            "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe"
        )
        if exclude_browsers and is_browser_win:
            continue

        title_match = f_needle in f_title or (
            compact_needle and compact_needle in "".join(ch for ch in f_title if ch.isalnum())
        )
        explorer_match = wants_explorer and cls_name in ("CabinetWClass", "ExploreWClass")
        exe_match = False
        if not title_match and exe_name:
            if alias_exes and exe_name in alias_exes:
                if exe_name == "explorer.exe":
                    exe_match = cls_name in ("CabinetWClass", "ExploreWClass")
                elif exe_name == "applicationframehost.exe":
                    exe_match = f_needle in f_title
                else:
                    exe_match = True
            elif len(f_needle) >= 4 and f_needle in exe_name.removesuffix(".exe"):
                exe_match = True

        if not (title_match or explorer_match or exe_match):
            continue
        query_is_browser = any(b in f_needle for b in ("chrome", "edge", "firefox", "brave", "coc coc", "cococ", "browser"))
        rank = (
            0 if (not query_is_browser and not is_browser_win) else 1,
            0 if title_match else (1 if explorer_match else 2),
            0 if (is_min or (ww > 80 and wh > 60)) else 1,
            0 if (hwnd and hwnd == fg_hwnd) else 1,
            -(max(0, ww) * max(0, wh)),
        )
        hits.append((rank, w))
    hits.sort(key=lambda item: item[0])
    return [w for _, w in hits]


def _activate_window(_dj, win) -> None:
    """Restore if minimized and reliably bring a PyGetWindow window to the Windows foreground."""
    try:
        if getattr(win, "isMinimized", False):
            win.restore()
    except Exception:
        pass
    try:
        win.activate()
    except Exception:
        pass
    hwnd = getattr(win, "_hWnd", None)
    if isinstance(hwnd, int) and hwnd > 0:
        try:
            u32 = _dj.ctypes.windll.user32
            if u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, 9)  # SW_RESTORE
            fg = u32.GetForegroundWindow()
            if fg and fg != hwnd:
                k32 = _dj.ctypes.windll.kernel32
                cur_tid = k32.GetCurrentThreadId()
                fg_tid = u32.GetWindowThreadProcessId(fg, None)
                if fg_tid and fg_tid != cur_tid:
                    u32.AttachThreadInput(fg_tid, cur_tid, True)
                    try:
                        u32.BringWindowToTop(hwnd)
                        u32.SetForegroundWindow(hwnd)
                    finally:
                        u32.AttachThreadInput(fg_tid, cur_tid, False)
                else:
                    u32.BringWindowToTop(hwnd)
                    u32.SetForegroundWindow(hwnd)
            else:
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
            if u32.GetForegroundWindow() != hwnd and hasattr(u32, "SwitchToThisWindow"):
                u32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass


def _local_instant_command(_dj, fragments: list[str], include_open: bool = False) -> tuple[str, dict, str] | None:
    """Match unambiguous, non-destructive commands for zero-LLM local execution."""
    text = _dj._normalize_early_text(" ".join(fragments))
    if "recent" in text or "hologram" in text or "latest" in text:
        from hologram_view import parse_recent_hologram_intent
        browse = parse_recent_hologram_intent(text, allow_nav=True)
        if browse:
            return "hologram_files", browse, _instant_action_key(_dj, "hologram_files", browse)
    m = _dj._re.match(
        r"^(?:(?:hey )?jarvis,? )?(?:(?:can|could|would) you )?(?:please )?"
        r"(volume up|increase volume|raise volume|turn up volume|louder|"
        r"volume down|decrease volume|lower volume|turn down volume|quieter|"
        r"mute|mute volume|unmute|unmute volume|"
        r"go back|previous page|refresh|refresh page|reload|reload page|"
        r"new tab|reopen tab|reopen previous tab|reopen closed tab|"
        r"scroll down|scroll up)[.!?]?$",
        text,
    )
    if m:
        phrase = m.group(1)
        if phrase in ("volume up", "increase volume", "raise volume", "turn up volume", "louder"):
            return "press_hotkey", {"keys": ["volumeup"], "repeat": 5}, "vol_up"
        if phrase in ("volume down", "decrease volume", "lower volume", "turn down volume", "quieter"):
            return "press_hotkey", {"keys": ["volumedown"], "repeat": 5}, "vol_down"
        if phrase in ("mute", "mute volume", "unmute", "unmute volume"):
            return "press_hotkey", {"keys": ["volumemute"]}, "vol_mute"
        if phrase in ("go back", "previous page"):
            return "press_hotkey", {"keys": ["alt", "left"]}, "go_back"
        if phrase in ("refresh", "refresh page", "reload", "reload page"):
            return "press_hotkey", {"keys": ["ctrl", "r"]}, "refresh"
        if phrase == "new tab":
            return "press_hotkey", {"keys": ["ctrl", "t"]}, "new_tab"
        if phrase in ("reopen tab", "reopen previous tab", "reopen closed tab"):
            return "press_hotkey", {"keys": ["ctrl", "shift", "t"]}, "reopen_tab"
        if phrase == "scroll down":
            return "scroll_screen", {"direction": "vertical", "amount": -240}, "scroll_down"
        if phrase == "scroll up":
            return "scroll_screen", {"direction": "vertical", "amount": 240}, "scroll_up"
    if include_open:
        m_extra = _dj._re.match(
            r"^(?:(?:hey )?jarvis,? )?(?:(?:can|could|would) you )?(?:please )?"
            r"(close tab|play|pause|resume|play pause|minimize window|maximize window)[.!?]?$",
            text,
        )
        if m_extra:
            ph = m_extra.group(1)
            if ph == "close tab":
                return "press_hotkey", {"keys": ["ctrl", "w"]}, "close_tab"
            if ph in ("play", "pause", "resume", "play pause"):
                return "press_hotkey", {"keys": ["playpause"]}, "play_pause"
            if ph == "minimize window":
                return "press_hotkey", {"keys": ["win", "down"]}, "win_min"
            if ph == "maximize window":
                return "press_hotkey", {"keys": ["win", "up"]}, "win_max"
        m_an = _dj._re.match(
            r"^(?:(?:hey )?jarvis,? )?(?:(turn on|enable|start|activate)|(turn off|disable|stop|deactivate))\s+"
            r"auto[\s-]*(?:next|scroll)(?:\s+(?:mode|on|for)?\s*(?:reels|shorts|instagram reels|youtube shorts|yt shorts))?[.!?]?$",
            text,
        )
        if m_an:
            en_an = bool(m_an.group(1))
            return "set_auto_next", {"enabled": en_an}, f"auto_next:{int(en_an)}"
        m_mode = _dj._re.match(
            r"^(?:(?:hey )?jarvis,? )?(?:(?:switch|change|set|go|back)\s+(?:to\s+)?)?"
            r"(background|drive)(?:\s+mode)?[.!?]?$",
            text,
        )
        if m_mode:
            raw_m = m_mode.group(1)
            return "set_operating_mode", {"mode": raw_m}, f"mode:{raw_m}"
        m_open = _dj._re.match(
            r"^(?:(?:hey )?jarvis,? )?(?:(?:can|could|would) you )?(?:please )?(?:open|launch|go to) "
            r"([a-z]+(?: [a-z]+){0,2})[.!?]?$",
            text,
        )
        if m_open:
            target = m_open.group(1)
            if target not in _dj._EARLY_SAFE_SHELLS and (target in _dj._APP_PROC_ALIASES or target in _dj._EARLY_SITES):
                return "open_app", {"name": target}, f"open:{target}"
    return None


def _instant_action_key(_dj, name: str, args: dict) -> str:
    if name == "hologram_files":
        return "hologram:" + str(args.get("action") or "show") + ":" + str(args.get("query") or "")
    if name == "press_hotkey":
        keys = tuple(_dj.KEY_ALIASES.get(str(k).lower().strip(), str(k).lower().strip()) for k in (args.get("keys") or []))
        if keys == ("volumeup",):
            return "vol_up"
        if keys == ("volumedown",):
            return "vol_down"
        if keys == ("volumemute",):
            return "vol_mute"
        if keys == ("alt", "left"):
            return "go_back"
        if keys == ("ctrl", "r"):
            return "refresh"
        if keys == ("ctrl", "t"):
            return "new_tab"
        if keys == ("ctrl", "w"):
            return "close_tab"
        if keys == ("playpause",):
            return "play_pause"
        if keys == ("win", "down"):
            return "win_min"
        if keys == ("win", "up"):
            return "win_max"
        if keys == ("ctrl", "shift", "t"):
            return "reopen_tab"
    elif name == "scroll_screen":
        amt = float(args.get("amount") or -120)
        return "scroll_down" if amt < 0 else "scroll_up"
    elif name == "open_app":
        raw = _dj._normalize_early_text(str(args.get("name") or ""))
        if raw in _dj._APP_PROC_ALIASES or raw in _dj._EARLY_SITES:
            return f"open:{raw}"
    return ""


def _is_app_pwa_window(_dj, win, f_name: str, exe_name: str) -> bool:
    """Return True for a standalone Edge/Chrome/Brave/Firefox PWA window (e.g. title 'Netflix' on msedge.exe)."""
    if not f_name or _dj._browser_key_for_name(f_name):
        return False
    if exe_name not in ("msedge.exe", "chrome.exe", "brave.exe", "firefox.exe"):
        return False
    f_title = _dj._fold_ascii((getattr(win, "title", "") or "").strip())
    if not f_title:
        return False
    if any(b in f_title for b in ("google chrome", "microsoft edge", "mozilla firefox", "coc coc", " - brave", " - chrome", " - edge")):
        return False
    return f_title == f_name or bool(_dj._re.match(rf"^{_dj._re.escape(f_name)}\s*[\-–—|]\s*.+$", f_title))


def _early_candidates(_dj, app):
    """Verify executable identity, including apps hosted by ApplicationFrameHost and standalone PWAs."""
    accepted = _dj._APP_PROC_ALIASES[app]
    f_app = _dj._fold_ascii(" ".join(str(app or "").strip().split()))
    candidates = []
    for win in _dj._matching_windows(app):
        hwnd = getattr(win, "_hWnd", 0)
        cls, exe = _dj._window_class_and_exe(hwnd)
        if not hwnd:
            continue
        is_pwa = _dj._is_app_pwa_window(win, f_app, exe)
        if exe not in accepted and not is_pwa:
            continue
        if exe == "applicationframehost.exe":
            from ctypes import wintypes as wt
            children = set()

            @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            def collect(child, unused):
                children.add(_dj._window_class_and_exe(child)[1])
                return True

            _dj.ctypes.windll.user32.EnumChildWindows(hwnd, collect, 0)
            if not (children.intersection(accepted) - {"applicationframehost.exe", "msedgewebview2.exe"}):
                continue
        elif exe in ("msedgewebview2.exe", "wwahost.exe", "codex.exe"):
            continue
        if exe == "explorer.exe" and cls not in ("CabinetWClass", "ExploreWClass"):
            continue
        candidates.append(win)
    return candidates


def _early_launch(_dj, app, original, stop):
    """Start only known desktop apps, never a command line derived from speech."""
    if app in _dj._EARLY_SAFE_SHELLS:
        return 0
    system = _dj.pathlib.Path(_dj.os.environ["SystemRoot"]) / "System32"
    builtins = {
        "notepad": "notepad.exe",
        "paint": "mspaint.exe",
        "calculator": "calc.exe",
        "calc": "calc.exe",
        "task manager": "Taskmgr.exe",
        "taskmgr": "Taskmgr.exe",
    }
    packages = {
        "whatsapp": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App",
        "spotify": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
        "netflix": "4DF9E0F8.Netflix_mcm4njqhnhss8!Netflix.App",
        "prime video": "AmazonVideo.PrimeVideo_pwbj9vvecjh7j!PWA",
        "chatgpt": "OpenAI.Codex_2p2nqsd0c76g0!App",
        "discord": "com.squirrel.Discord.Discord",
    }
    use_settings_uri = False
    if app in builtins:
        exe = system / builtins[app]
        if not exe.is_file():
            exe = _dj.pathlib.Path(_dj.os.environ["LOCALAPPDATA"]) / "Microsoft" / "WindowsApps" / builtins[app]
        cmd = [str(exe)]
    elif app == "settings":
        use_settings_uri = True
        cmd = []
    elif app in packages:
        cmd = [str(system.parent / "explorer.exe"), "shell:AppsFolder\\" + packages[app]]
    elif app in _dj._EARLY_START_APP_ALLOWLIST:
        lookup_name = "visual studio code" if app in ("vscode", "code", "vs code", "visual studio code") else app
        found = _dj._find_start_app(lookup_name, strict_exact=True, native_only=True)
        if not found:
            return 0
        cmd = [str(system.parent / "explorer.exe"), "shell:AppsFolder\\" + found[1]]
    else:
        exe = _dj._find_browser_exe(_dj._browser_key_for_name(app))
        if not exe:
            return 0
        cmd = [exe]
    if stop.is_set() or _dj.APP_EXIT.is_set():
        return 0
    if use_settings_uri:
        _dj.os.startfile("ms-settings:")
    else:
        _dj.subprocess.Popen(cmd)
    _dj.nav.PREP.invalidate()
    accepted = set(_dj._APP_PROC_ALIASES.get(app) or ())
    if packages.get(app, "").startswith("OpenAI.Codex_") or (accepted and not (accepted - _dj._EARLY_NON_VERIFIABLE_EXES)):
        return 0
    deadline = _dj.time.monotonic() + 1.5
    tried = set()
    while not _dj.APP_EXIT.is_set() and _dj.time.monotonic() < deadline:
        candidates = _dj._early_candidates(app)
        if len(candidates) == 1:
            win = candidates[0]
            if (win._hWnd not in tried and _dj._uia_fg_hwnd() == original
                    and not stop.is_set() and _dj._desktop_idle_for_focus()):
                tried.add(win._hWnd)
                _dj._activate_window(win)
            if _dj._uia_fg_hwnd() == win._hWnd:
                return win._hWnd
        _dj.time.sleep(.08)
    return 0


def _early_open_site(_dj, site: str, original: int, stop: threading.Event) -> int:
    """Focus an existing app/tab for site, or open an allowlisted website key while speaking."""
    pass
    url = _dj.ALLOWED_URLS.get(site)
    if not url or stop.is_set() or _dj.APP_EXIT.is_set():
        return 0
    existing_app = _dj._find_desktop_app_window(site)
    if existing_app is not None and not stop.is_set() and _dj._desktop_idle_for_focus():
        _dj._activate_window(existing_app)
        return int(getattr(existing_app, "_hWnd", 0) or 0)
    if _dj.cdp.is_connected(timeout=0.12):
        hit = _dj.cdp.focus_tab(url=url, query=site)
        if hit.get("ok") and hit.get("focused_existing"):
            bwin = _dj._find_app_window("google chrome", exclude_browsers=False)
            if bwin is not None and not stop.is_set() and _dj._desktop_idle_for_focus():
                _dj._activate_window(bwin)
            _dj._EARLY_LAST_SITE = (site, _dj.time.monotonic())
            _dj.nav.PREP.invalidate()
            return int(getattr(bwin, "_hWnd", 0) or 0) if bwin is not None else 0
    browser_exe = ""
    target_hwnd = 0
    pref_win = _dj._find_target_browser_window()
    if pref_win is not None:
        target_hwnd = int(getattr(pref_win, "_hWnd", 0) or 0)
        _, exe_name = _dj._window_class_and_exe(target_hwnd) if target_hwnd else ("", "")
        b_key = _dj._browser_key_for_name(
            {"chrome.exe": "chrome", "msedge.exe": "edge", "brave.exe": "brave",
             "firefox.exe": "firefox", "browser.exe": "coc coc"}.get(exe_name, "")
        )
        if b_key:
            browser_exe = _dj._find_browser_exe(b_key) or ""
    if not browser_exe and _dj._PREFERRED_BROWSER:
        browser_exe = _dj._find_browser_exe(_dj._PREFERRED_BROWSER) or ""
    if not browser_exe:
        for _, canonical, _ in _dj._BROWSER_SPECS:
            cand = _dj._find_browser_exe(canonical)
            if cand:
                browser_exe = cand
                break
    if stop.is_set() or _dj.APP_EXIT.is_set() or original != _dj._uia_fg_hwnd() or not _dj._desktop_idle_for_focus():
        return 0
    if browser_exe:
        _dj.subprocess.Popen([browser_exe, url])
    else:
        _dj.os.startfile(url)
    _dj._EARLY_LAST_SITE = (site, _dj.time.monotonic())
    _dj.nav.PREP.invalidate()
    if pref_win is not None and target_hwnd and original != target_hwnd:
        _dj._activate_window(pref_win)
    return target_hwnd if target_hwnd and _dj._uia_fg_hwnd() == target_hwnd else 0


def _early_focus(_dj, app: str, original: int, stop: threading.Event, launch=False) -> int:
    """Focus a unique window, start a known app, or open an allowlisted site."""
    if not original or stop.is_set() or not _dj.nav.DESKTOP.acquire(blocking=False):
        return 0
    try:
        if _dj.GOAL_ACTIVE.is_set() or _dj.APP_EXIT.is_set() or not _dj._desktop_idle_for_focus():
            return 0
        if app in _dj._EARLY_SITES:
            if not launch or original != _dj._uia_fg_hwnd():
                return 0
            return _dj._early_open_site(app, original, stop)
        candidates = _dj._early_candidates(app)
        if (stop.is_set() or _dj.GOAL_ACTIVE.is_set() or _dj.APP_EXIT.is_set()
                or original != _dj._uia_fg_hwnd() or not _dj._desktop_idle_for_focus()):
            return 0
        if not candidates and launch:
            return _dj._early_launch(app, original, stop)
        if len(candidates) > 1 and (b_key := _dj._browser_key_for_name(app)):
            b_tokens = {
                "google chrome": ("google chrome", "chrome"),
                "microsoft edge": ("microsoft edge", "edge"),
                "brave": ("brave",),
                "mozilla firefox": ("mozilla firefox", "firefox"),
                "coc coc": ("coc coc",),
            }.get(b_key, ())
            titled = [
                w for w in candidates
                if isinstance(getattr(w, "title", None), str)
                and any(tok in _dj._fold_ascii(w.title) for tok in b_tokens)
            ]
            if titled:
                candidates = [titled[0]]
        if len(candidates) != 1:
            return 0
        target = candidates[0]
        if original != target._hWnd:
            _dj._activate_window(target)
            _dj.nav.PREP.invalidate()
            deadline = _dj.time.monotonic() + 0.15
            while _dj._uia_fg_hwnd() != target._hWnd and _dj.time.monotonic() < deadline and not stop.is_set():
                _dj.time.sleep(0.03)
        return target._hWnd if _dj._uia_fg_hwnd() == target._hWnd else 0
    except Exception:
        # Optional optimization. Leave the complete command to the normal path.
        return 0
    finally:
        _dj.nav.DESKTOP.release()


def _get_browser_tabs(_dj, win) -> list[dict]:
    """Read open browser TabItem elements via Windows UIA, identifying active vs inactive tabs."""
    tabs: list[dict] = []
    hwnd = getattr(win, "_hWnd", None)
    if not hwnd:
        return tabs
    page_title = win.title or ""
    for suffix in (" - Google Chrome", " - Cốc Cốc", " - Coc Coc", " - Microsoft Edge", " - Brave", " - Mozilla Firefox"):
        if _dj._fold_ascii(page_title).endswith(_dj._fold_ascii(suffix)):
            page_title = page_title[: -len(suffix)].strip()
            break
    f_page = _dj._fold_ascii(page_title)

    with _dj.auto.UIAutomationInitializerInThread():
        ctrl = _dj.auto.ControlFromHandle(hwnd)
        if not ctrl or not ctrl.Exists(0, 0):
            return tabs
        doc_bounds = None
        doc = _dj._browser_document_root(ctrl)
        if doc is not None:
            try:
                rc_doc = doc.BoundingRectangle
                if rc_doc and rc_doc.width() > 50 and rc_doc.height() > 50:
                    doc_bounds = (rc_doc.left, rc_doc.top, rc_doc.right, rc_doc.bottom)
            except Exception:
                pass
        raw_el = getattr(ctrl, "Element", None)
        if raw_el is None:
            return tabs
        try:
            import uiautomation.uiautomation as _u

            uia = _u._AutomationClient.instance().IUIAutomation
            cond = uia.CreatePropertyCondition(_u.PropertyId.ControlTypeProperty, _u.ControlType.TabItemControl)
            cr = uia.CreateCacheRequest()
            cr.AddProperty(_u.PropertyId.NameProperty)
            cr.AddProperty(_u.PropertyId.BoundingRectangleProperty)
            cr.AddProperty(_u.PropertyId.IsOffscreenProperty)
            cr.AddProperty(_u.PropertyId.SelectionItemIsSelectedProperty)
            arr = raw_el.FindAllBuildCache(4, cond, cr)
            if not arr:
                return tabs
            win_top = getattr(win, "top", 0) or 0
            seen = set()
            for i in range(arr.Length):
                el = arr.GetElement(i)
                if el.CachedIsOffscreen:
                    continue
                rc = el.CachedBoundingRectangle
                if not rc or (rc.right - rc.left) <= 12 or (rc.bottom - rc.top) <= 10:
                    continue
                cx = (rc.left + rc.right) // 2
                cy = (rc.top + rc.bottom) // 2
                if doc_bounds is not None:
                    dl, dt, dr, db = doc_bounds
                    if dl <= cx <= dr and dt <= cy <= db:
                        continue
                elif rc.top > win_top + 180:
                    continue
                title = (el.CachedName or "").strip() or f"Tab {len(tabs) + 1}"
                try:
                    is_sel = bool(el.GetCachedPropertyValue(_u.PropertyId.SelectionItemIsSelectedProperty))
                except Exception:
                    is_sel = False
                key = (cx // 6, cy // 6)
                if key not in seen:
                    seen.add(key)
                    tabs.append({"title": title, "active": is_sel, "cx": cx, "cy": cy})
        except Exception:
            return []

    if tabs and sum(1 for t in tabs if t["active"]) != 1 and f_page:
        for t in tabs:
            t["active"] = False
        matched = [t for t in tabs if _dj._fold_ascii(t["title"]) == f_page] or [
            t for t in tabs if _dj._fold_ascii(t["title"]).startswith(f_page[:24]) or f_page.startswith(_dj._fold_ascii(t["title"])[:24])
        ]
        if matched:
            matched[0]["active"] = True

    tabs.sort(key=lambda t: (t["cx"], t["cy"]))
    for idx, t in enumerate(tabs, 1):
        t["index"] = idx
    return tabs


def _run_manage_tabs(_dj, args: dict) -> tuple[dict, str | None]:
    """Handle list, switch, close, close_others, close_left, and close_right on browser tabs."""
    action = str(args.get("action") or "list").strip().lower()
    target = str(args.get("target") or "").strip()
    if action == "close" and any(w in target.lower() for w in ("inactive", "other", "rest", "background")):
        action = "close_others"
    win = _dj._find_target_browser_window()
    if win is None:
        return {"ok": False, "error": "No open browser window found."}, None
    if getattr(win, "isMinimized", False) or not getattr(win, "isActive", False):
        _dj._activate_window(win)
        _dj.time.sleep(0.08)

    tabs = _dj._get_browser_tabs(win)
    if not tabs:
        return {"ok": False, "error": f"Could not read tabs in '{win.title}'."}, None

    if action == "list":
        return {
            "ok": True,
            "window": win.title,
            "count": len(tabs),
            "tabs": [{"index": t["index"], "title": t["title"], "active": t["active"]} for t in tabs],
        }, None

    before_thumb = _dj._screen_thumb()
    if action == "switch":
        hit = _dj._match_tab_entry(tabs, target)
        if not hit:
            return {"ok": False, "error": f"No tab matching '{target}'.", "tabs": [t["title"] for t in tabs]}, None
        if hit["active"]:
            _dj._activate_window(win)
            return _dj._verify_after_action({"ok": True, "already_active": True, "switched_to": hit["title"]}, delay=0.08, before_thumb=before_thumb)
        _dj.pyautogui.moveTo(hit["cx"], hit["cy"], duration=0.02)
        _dj.pyautogui.click(hit["cx"], hit["cy"])
        return _dj._verify_after_action({"ok": True, "switched_to": hit["title"]}, delay=0.14, before_thumb=before_thumb)

    if action == "close":
        if target:
            hit = _dj._match_tab_entry(tabs, target)
            if not hit:
                return {"ok": False, "error": f"No tab matching '{target}'.", "tabs": [t["title"] for t in tabs]}, None
        else:
            actives = [t for t in tabs if t["active"]]
            hit = actives[0] if actives else tabs[-1]
        closed = _dj._close_browser_tab(win, hit, len(tabs))
        return _dj._verify_after_action(
            {"ok": closed, "closed_tab": hit["title"], "remaining_tabs": [t["title"] for t in _dj._get_browser_tabs(win)]},
            delay=0.10,
            before_thumb=before_thumb,
        )

    if action in ("close_others", "close_left", "close_right"):
        actives = [t for t in tabs if t["active"]]
        if len(actives) != 1:
            return {
                "ok": False,
                "error": "Could not safely identify which tab is active; refusing to close tabs blindly.",
                "tabs": [{"index": t["index"], "title": t["title"], "active": t["active"]} for t in tabs],
            }, _dj.capture_screen_jpeg_b64(grid=True)
        limit = max(1, int(float(args["count"]))) if args.get("count") else None
        closed_titles: list[str] = []
        max_iters = limit if limit is not None else max(1, len(tabs) - 1)
        for _ in range(max_iters):
            cur_tabs = _dj._get_browser_tabs(win)
            cur_actives = [t for t in cur_tabs if t["active"]]
            if len(cur_actives) != 1:
                break
            act = cur_actives[0]
            if action == "close_others":
                candidates = [t for t in cur_tabs if not t["active"]]
            elif action == "close_left":
                candidates = [t for t in cur_tabs if not t["active"] and t["cx"] < act["cx"]]
            else:
                candidates = [t for t in cur_tabs if not t["active"] and t["cx"] > act["cx"]]
            if not candidates:
                break
            pick = max(candidates, key=lambda t: t["cx"])
            if not _dj._close_browser_tab(win, pick, len(cur_tabs)):
                break
            closed_titles.append(pick["title"])
        remaining = [t["title"] for t in _dj._get_browser_tabs(win)]
        return _dj._verify_after_action(
            {
                "ok": True,
                "action": action,
                "kept_active": actives[0]["title"],
                "closed_count": len(closed_titles),
                "closed_tabs": closed_titles,
                "remaining_tabs": remaining,
            },
            delay=0.12,
            before_thumb=before_thumb,
        )

    return {"ok": False, "error": f"Unknown manage_tabs action '{action}'."}, None


_START_APPS_STAMP: tuple | None = None
_START_APPS_DISK_STAMP: tuple | None = None
_START_APPS_DISK_MAX_AGE = 43200.0  # 12h disk cache; refreshes immediately on install stamp change or async after 300s


def _current_apps_stamp(_dj) -> tuple:
    """Fast (<5ms) fingerprint of Windows Store Appx registry count/mtime and Start Menu/Desktop folders."""
    appx_sig = (0, 0)
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages",
        ) as key:
            n_sub, _n_val, mod_ns = winreg.QueryInfoKey(key)
            appx_sig = (int(n_sub), int(mod_ns))
    except Exception:
        pass
    dir_mtimes: list[int] = []
    for base_env, rel in (
        ("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
        ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
        ("USERPROFILE", "Desktop"),
        ("PUBLIC", "Desktop"),
    ):
        base = _dj.os.environ.get(base_env, "")
        if not base:
            dir_mtimes.append(0)
            continue
        try:
            p = _dj.pathlib.Path(base) / rel
            dir_mtimes.append(int(p.stat().st_mtime_ns) if p.exists() else 0)
        except Exception:
            dir_mtimes.append(0)
    return (appx_sig[0], appx_sig[1], *dir_mtimes)


def _start_apps_cache_path(_dj):
    return _dj.jarvis_config.get_user_config_dir() / "start_apps_cache.json"


def _load_start_apps_disk_cache(_dj) -> tuple[float, list[tuple[str, str]]] | None:
    global _START_APPS_DISK_STAMP
    try:
        cp = _start_apps_cache_path(_dj)
        if not cp.exists():
            _START_APPS_DISK_STAMP = None
            return None
        data = _dj.json.loads(cp.read_text(encoding="utf-8"))
        saved_at = float(data.get("ts") or 0.0)
        raw_items = data.get("items") or []
        if not saved_at or (_dj.time.time() - saved_at) > _START_APPS_DISK_MAX_AGE or not isinstance(raw_items, list):
            _START_APPS_DISK_STAMP = None
            return None
        parsed = [(str(n), str(pt)) for n, pt in raw_items if n and pt]
        if not parsed:
            _START_APPS_DISK_STAMP = None
            return None
        raw_stamp = data.get("stamp")
        _START_APPS_DISK_STAMP = tuple(int(v) for v in raw_stamp) if isinstance(raw_stamp, list) and raw_stamp else None
        return (saved_at, parsed)
    except Exception:
        _START_APPS_DISK_STAMP = None
        return None


def _save_start_apps_disk_cache(_dj, items: list[tuple[str, str]]) -> None:
    global _START_APPS_DISK_STAMP, _START_APPS_STAMP
    try:
        cp = _start_apps_cache_path(_dj)
        cp.parent.mkdir(parents=True, exist_ok=True)
        stamp = _current_apps_stamp(_dj)
        _START_APPS_DISK_STAMP = stamp
        _START_APPS_STAMP = stamp
        payload = {"ts": _dj.time.time(), "stamp": list(stamp), "items": [[n, pt] for n, pt in items]}
        cp.write_text(_dj.json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _get_start_apps(_dj, force_refresh: bool = False) -> list[tuple[str, str]]:
    """Enumerate installed Windows apps via shell:AppsFolder plus Start Menu/Desktop .lnk shortcuts (with stamp-checked disk cache)."""
    global _START_APPS_STAMP
    if not force_refresh:
        cur_stamp = _current_apps_stamp(_dj)
        with _dj._START_APPS_LOCK:
            if (
                _dj._START_APPS_CACHE is not None
                and (_dj.time.monotonic() - _dj._START_APPS_CACHE[0]) < 300.0
                and (_START_APPS_STAMP is None or not cur_stamp or _START_APPS_STAMP == cur_stamp)
            ):
                return _dj._START_APPS_CACHE[1]
        disk_hit = _load_start_apps_disk_cache(_dj)
        if disk_hit is not None:
            saved_at, disk_items = disk_hit
            disk_stamp = _START_APPS_DISK_STAMP
            stamp_changed = bool(disk_stamp and cur_stamp and disk_stamp != cur_stamp)
            legacy_stale = (disk_stamp is None) and ((_dj.time.time() - saved_at) > 5.0)
            if not stamp_changed and not legacy_stale:
                with _dj._START_APPS_LOCK:
                    _dj._START_APPS_CACHE = (_dj.time.monotonic(), disk_items)
                    _START_APPS_STAMP = disk_stamp or cur_stamp
                if (_dj.time.time() - saved_at) > 300.0:
                    _dj.threading.Thread(target=_get_start_apps, args=(_dj,), kwargs={"force_refresh": True}, daemon=True).start()
                return disk_items

    with _dj._START_APPS_FETCH_LOCK:
        cur_stamp_in_lock = _current_apps_stamp(_dj)
        with _dj._START_APPS_LOCK:
            if (
                not force_refresh
                and _dj._START_APPS_CACHE is not None
                and (_dj.time.monotonic() - _dj._START_APPS_CACHE[0]) < 300.0
                and (_START_APPS_STAMP is None or not cur_stamp_in_lock or _START_APPS_STAMP == cur_stamp_in_lock)
            ):
                return _dj._START_APPS_CACHE[1]

        items: list[tuple[str, str]] = []
        seen_names: set[str] = set()
        com_inited = False
        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            com_inited = True
            shell = comtypes.client.CreateObject("Shell.Application", dynamic=True)
            folder = shell.NameSpace("shell:AppsFolder")
            if folder is not None:
                for entry in folder.Items():
                    name = str(getattr(entry, "Name", "") or "").strip()
                    path = str(getattr(entry, "Path", "") or "").strip()
                    if name and path:
                        items.append((name, path))
                        seen_names.add(name.lower())
        except Exception:
            pass
        finally:
            if com_inited:
                try:
                    import comtypes
                    comtypes.CoUninitialize()
                except Exception:
                    pass

        lnk_roots = (
            _dj.pathlib.Path(_dj.os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            _dj.pathlib.Path(_dj.os.environ.get("ProgramData", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            _dj.pathlib.Path(_dj.os.environ.get("USERPROFILE", "")) / "Desktop",
            _dj.pathlib.Path(_dj.os.environ.get("USERPROFILE", "")) / "OneDrive" / "Desktop",
            _dj.pathlib.Path(_dj.os.environ.get("PUBLIC", "")) / "Desktop",
        )
        for root in lnk_roots:
            if not str(root) or not root.exists():
                continue
            try:
                for lnk in root.rglob("*.lnk"):
                    try:
                        st_attrs = int(getattr(lnk.stat(), "st_file_attributes", 0) or 0)
                        if st_attrs & 0x441000:  # Skip OneDrive cloud-only unhydrated placeholders
                            continue
                    except Exception:
                        continue
                    stem = lnk.stem.strip()
                    if stem and stem.lower() not in seen_names:
                        items.append((stem, str(lnk)))
                        seen_names.add(stem.lower())
            except Exception:
                continue

        if items:
            _save_start_apps_disk_cache(_dj, items)
        with _dj._START_APPS_LOCK:
            _dj._START_APPS_CACHE = (_dj.time.monotonic(), items)
            _START_APPS_STAMP = cur_stamp_in_lock
        return items


def _find_desktop_app_window(_dj, raw_name: str):
    """Find an already-running native desktop window matching raw_name, ignoring browsers and generic editors."""
    import re

    f_name = _dj._fold_ascii(" ".join(raw_name.strip().split()))
    if not f_name:
        return None
    alias_exes = _dj._APP_PROC_ALIASES.get(f_name, ())
    is_generic_req = f_name in ("notepad", "vscode", "vs code", "visual studio code", "code", "terminal", "windows terminal", "cmd", "command prompt", "powershell", "explorer", "file explorer", "files")
    for w in _dj._matching_windows(raw_name, exclude_browsers=True):
        hwnd = int(getattr(w, "_hWnd", 0) or 0)
        _, exe_name = _dj._window_class_and_exe(hwnd) if hwnd else ("", "")
        if not is_generic_req and exe_name in _dj._GENERIC_CONTAINER_EXES:
            continue
        f_title = _dj._fold_ascii((w.title or "").strip())
        if alias_exes and exe_name in alias_exes:
            if exe_name != "applicationframehost.exe" or f_name in f_title:
                return w
        if f_title == f_name or re.search(rf"(?:^|[\s\-–—|]){re.escape(f_name)}(?:$|[\s\-–—|])", f_title):
            return w
    if not _dj._browser_key_for_name(f_name):
        for w in _dj._matching_windows(raw_name, exclude_browsers=False):
            hwnd = int(getattr(w, "_hWnd", 0) or 0)
            _, exe_name = _dj._window_class_and_exe(hwnd) if hwnd else ("", "")
            if _dj._is_app_pwa_window(w, f_name, exe_name):
                return w
    return None


def _find_start_app(_dj, query: str, strict_exact: bool = False, native_only: bool = False) -> tuple[str, str] | None:
    """Find best matching installed Windows Start/AppsFolder application for a spoken name.

    When strict_exact=True, matches only exact app names (or '<name> desktop'/'<name> app') so
    'google' never hijacks 'Google Chrome' and 'github' never hijacks 'GitHub Desktop'.
    When native_only=True, ignores Chrome/Edge/Brave _crx_ PWA shortcuts and web .url files.
    """
    import re
    from difflib import SequenceMatcher

    q = " ".join(query.lower().split())
    if not q:
        return None
    q_alnum = re.sub(r"[^a-z0-9]+", "", q)
    q_tokens = re.findall(r"[a-z0-9]+", q)
    wants_help = any(w in q for w in ("help", "manual", "doc", "faq", "uninstall"))
    junk_exts = (".chm", ".url", ".html", ".htm", ".txt", ".pdf", ".hlp")
    junk_words = ("uninstall", "documentation", "release notes", "faq", "visit ", "manuals", "readme")
    browser_pwa_markers = ("_crx_", "chrome_proxy", "msedge_proxy", "brave_proxy")

    best_score = -1.0
    best_item: tuple[str, str] | None = None
    for name, target in _dj._get_start_apps():
        low = " ".join(name.lower().split())
        low_t = target.lower()
        if low.startswith("ms-resource:"):
            continue
        if native_only and any(m in low_t for m in browser_pwa_markers):
            continue
        if not wants_help and (
            low_t.startswith(("http://", "https://"))
            or low_t.endswith(junk_exts)
            or any(jw in low for jw in junk_words)
        ):
            continue

        low_alnum = re.sub(r"[^a-z0-9]+", "", low)
        if strict_exact:
            exact_forms = {q, f"{q} desktop", f"{q} app"}
            if low in exact_forms or (q_alnum and low_alnum in {q_alnum, f"{q_alnum}desktop", f"{q_alnum}app"}):
                base = 100.0 if low == q else 96.0
            else:
                continue
        elif low == q or (q_alnum and low_alnum == q_alnum):
            base = 100.0 if low == q else 95.0
        elif low.startswith(q):
            base = 85.0
        elif q in low or (len(q_alnum) >= 3 and q_alnum in low_alnum):
            base = 70.0
        elif len(q_tokens) >= 2 and all(t in low for t in q_tokens):
            base = 60.0
        elif len(q) >= 4:
            ratio = SequenceMatcher(None, q, low).ratio()
            if ratio < 0.80:
                continue
            base = 45.0 + ratio * 10.0
        else:
            continue

        bonus = 0.0
        if "_crx_" not in low_t:
            bonus += 5.0
        if low_t.endswith((".exe", ".lnk")) or "!app" in low_t or low_t.startswith("google."):
            bonus += 2.0
        bonus += 0.5 / max(1, len(low))
        score = base + bonus
        if score > best_score:
            best_score = score
            best_item = (name, target)
    return best_item


def _resolve_pwa_direct_cmd(_dj, app_name: str, target: str) -> list[str] | None:
    """Launch Chrome/Edge PWAs directly with --app-id, bypassing explorer.exe + chrome_proxy.exe hops."""
    t_low = str(target or "").strip().lower()
    if t_low.startswith("chrome._crx_"):
        br_key, subdirs = "google chrome", ("Chrome Apps",)
    elif t_low.startswith("msedge._crx_"):
        br_key, subdirs = "microsoft edge", ("Edge Apps", "Microsoft Edge Apps")
    else:
        return None
    br_exe = _dj._find_browser_exe(br_key)
    if not br_exe:
        return None
    appdata = _dj.pathlib.Path(_dj.os.environ.get("APPDATA", ""))
    progdata = _dj.pathlib.Path(_dj.os.environ.get("ProgramData", ""))
    name_norm = " ".join(str(app_name or "").strip().lower().split())
    prefix_token = t_low.split("_crx_", 1)[1][:10]
    cand_lnks: list[_dj.pathlib.Path] = []
    for base in (appdata, progdata):
        if not str(base):
            continue
        for sd in subdirs:
            d_pwa = base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / sd
            if d_pwa.is_dir():
                for lnk in d_pwa.glob("*.lnk"):
                    st_low = " ".join(lnk.stem.strip().lower().split())
                    if name_norm and (st_low == name_norm or name_norm in st_low or st_low in name_norm):
                        cand_lnks.insert(0, lnk)
                    else:
                        cand_lnks.append(lnk)
    seen_lnk: set[_dj.pathlib.Path] = set()
    for lnk in cand_lnks:
        if lnk in seen_lnk:
            continue
        seen_lnk.add(lnk)
        parsed = _dj._extract_pwa_args_from_lnk(lnk)
        if not parsed:
            continue
        prof, app_id = parsed
        st_low = " ".join(lnk.stem.strip().lower().split())
        if (prefix_token and app_id.startswith(prefix_token)) or (name_norm and st_low == name_norm):
            cmd = [br_exe]
            if prof:
                cmd.append(f"--profile-directory={prof}")
            cmd.append(f"--app-id={app_id}")
            return cmd
    return None


def _launch_start_app(_dj, app_name: str, target: str) -> tuple[dict, str | None]:
    """Launch an installed Start Menu / shell:AppsFolder app or PWA directly and focus its window."""
    before_title = _dj._active_window_title()
    before_thumb = _dj._screen_thumb()
    pwa_cmd = _dj._resolve_pwa_direct_cmd(app_name, target)
    if pwa_cmd:
        _dj.subprocess.Popen(pwa_cmd)
    elif ":\\" in target:
        _dj.os.startfile(target)
    else:
        _dj.subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"])

    needle = app_name.lower()
    words = needle.split()
    first_tok = words[0] if len(words) >= 2 and len(words[0]) >= 3 else ""
    deadline = _dj.time.monotonic() + 3.2
    while _dj.time.monotonic() < deadline:
        win = _dj._find_app_window(needle, exclude_browsers=True) or (
            _dj._find_app_window(first_tok, exclude_browsers=True) if first_tok else None
        )
        if win:
            _dj._activate_window(win)
            _dj._wait_for_active_ui_ready(timeout=1.2)
            return _dj._verify_after_action(
                {"ok": True, "opened": app_name, "window": win.title, "ui_ready": True, "via": "pwa_direct" if pwa_cmd else "windows_start_apps", "source": "windows_start_apps"},
                delay=0.08,
                before_thumb=before_thumb,
            )
        cur = _dj._active_window_title()
        if cur and cur != before_title and cur.lower() != "jarvis":
            return _dj._verify_after_action(
                {"ok": True, "opened": app_name, "window": cur, "ui_ready": True, "via": "pwa_direct" if pwa_cmd else "windows_start_apps", "source": "windows_start_apps"},
                delay=0.08,
                before_thumb=before_thumb,
            )
        _dj.time.sleep(0.08)
    # Don't run before_thumb diff on slow-starting apps so we don't emit a false failure warning.
    return _dj._verify_after_action(
        {
            "ok": True,
            "opened": app_name,
            "launching": True,
            "ui_ready": False,
            "still_opening": True,
            "source": "windows_start_apps",
            "note": (
                f"Launched {app_name}; its window is still initializing (foreground is still '{before_title}'). "
                "Call wait_for_screen(max_seconds=6) before clicking or typing — do NOT click inside the previous app or call open_app again."
            ),
        },
        delay=0.05,
    )


def _launch_spotify_desktop(_dj) -> tuple[dict, str | None] | None:
    """Focus or launch Spotify Desktop cleanly via exe, alias, Start shortcut, URI, or taskbar."""
    existing = _dj._find_app_window("spotify", exclude_browsers=True)
    if existing:
        try:
            if existing.isMinimized:
                existing.restore()
            existing.activate()
        except Exception:
            pass
        return _dj._verify_after_action({"ok": True, "focused": existing.title}, delay=0.14)

    appdata = _dj.os.environ.get("APPDATA", "")
    local = _dj.os.environ.get("LOCALAPPDATA", "")
    progdata = _dj.os.environ.get("ProgramData", "")
    launched = None
    candidates = [
        _dj.pathlib.Path(appdata) / "Spotify" / "Spotify.exe",
        _dj.pathlib.Path(local) / "Microsoft" / "WindowsApps" / "Spotify.exe",
        _dj.pathlib.Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Spotify.lnk",
        _dj.pathlib.Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Spotify.lnk",
    ]
    for cand in candidates:
        if _dj.os.path.lexists(str(cand)):
            try:
                if cand.suffix.lower() == ".lnk":
                    _dj.os.startfile(str(cand))
                else:
                    _dj.subprocess.Popen([str(cand)])
                launched = str(cand)
                break
            except Exception:
                continue

    if not launched:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "spotify"):
                _dj.os.startfile("spotify:")
                launched = "spotify:"
        except Exception:
            pass

    if not launched:
        tb_hits = _dj._find_ui_elements_by_name("spotify", scope="taskbar")
        if tb_hits:
            _dj.pyautogui.click(tb_hits[0]["cx"], tb_hits[0]["cy"])
            launched = "taskbar:spotify"

    if not launched:
        return None

    deadline = _dj.time.monotonic() + 2.2
    while _dj.time.monotonic() < deadline:
        win = _dj._find_app_window("spotify", exclude_browsers=True)
        if win:
            try:
                if win.isMinimized:
                    win.restore()
                win.activate()
            except Exception:
                pass
            _dj._wait_for_active_ui_ready(timeout=2.6)
            return _dj._verify_after_action({"ok": True, "opened": launched, "window": win.title}, delay=0.12)
        _dj.time.sleep(0.15)
    _dj._wait_for_active_ui_ready(timeout=1.6)
    return _dj._verify_after_action({"ok": True, "opened": launched}, delay=0.18)
