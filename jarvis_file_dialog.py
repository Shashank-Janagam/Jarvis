"""Native Windows #32770 File Open dialog resolver, clipboard/file copy-paste engine,
and WhatsApp call-banner filter.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import os
import pathlib
import re
import time

import pyautogui

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetWindow.restype = wt.HWND
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetDlgItem.argtypes = [wt.HWND, ctypes.c_int]
user32.GetDlgItem.restype = wt.HWND
user32.GetDlgCtrlID.argtypes = [wt.HWND]
user32.GetDlgCtrlID.restype = ctypes.c_int
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wt.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.IsClipboardFormatAvailable.restype = wt.BOOL
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL

_ENUM_CHILD_PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumChildWindows.argtypes = [wt.HWND, _ENUM_CHILD_PROC, wt.LPARAM]
user32.EnumChildWindows.restype = wt.BOOL

WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
GW_OWNER = 4
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
BM_CLICK = 0x00F5
VK_RETURN = 0x0D
CF_UNICODETEXT = 13
CF_HDROP = 15

_FILE_DIALOG_TITLE_HINTS = ("open", "select", "choose", "attach", "browse", "upload", "file", "insert")
_DIALOG_CONTROL_WORDS = frozenset({
    "open", "cancel", "close", "save", "help", "ok", "yes", "no", "select folder",
    "downloads", "documents", "desktop", "pictures", "videos", "music", "home",
    "quick access", "this pc", "onedrive", "gallery", "back", "forward", "up",
    "search", "refresh", "file name", "all files", "view", "new folder", "organize",
})
_SENSITIVE_FILE_EXTS = frozenset({".env", ".pem", ".key", ".pfx", ".p12", ".kdbx"})
_SENSITIVE_FILE_TOKENS = ("id_rsa", "id_ed25519", "credentials", "secret", ".env")
_SECRET_TEXT_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"),
    re.compile(r"\bgh[pousr]_[0-9A-Za-z]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{16,}\b"),
)
_WA_CALL_OR_SYSTEM_RE = re.compile(
    r"^(?:"
    r"in call(?:\s*[•·\-]\s*click to return)?|"
    r"click to return|"
    r"ringing\.{0,3}|"
    r"calling\.{0,3}|"
    r"missed\s+(?:voice|video)\s+call|"
    r"(?:voice|video)\s+call|"
    r"\d+\s*(?:sec(?:ond)?s?|min(?:ute)?s?|hrs?|hours?)(?:\s+(?:voice|video)\s+call)?"
    r")$",
    re.IGNORECASE,
)


def _is_wa_call_or_system_text(text: str) -> bool:
    """Return True for WhatsApp active/completed call banners so they never trigger auto-replies."""
    s = " ".join(str(text or "").strip().split())
    if not s:
        return True
    if _WA_CALL_OR_SYSTEM_RE.match(s):
        return True
    low = s.lower()
    if "click to return" in low or ("in call" in low and len(s) <= 45):
        return True
    if re.search(r"\b\d+\s*(?:seconds?|minutes?)\b", low) and any(k in low for k in ("voice call", "video call", "call")):
        return True
    return False


def _is_sensitive_path(p: pathlib.Path) -> bool:
    name_low = p.name.lower()
    if name_low.startswith("."):
        return True
    if p.suffix.lower() in _SENSITIVE_FILE_EXTS:
        return True
    return any(tok in name_low for tok in _SENSITIVE_FILE_TOKENS)


def _mask_secret_text(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_TEXT_PATTERNS:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


def _get_hwnd_class(hwnd) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(128)
    n = user32.GetClassNameW(hwnd, buf, 128)
    return buf.value[:n] if n > 0 else ""


def _get_hwnd_title(hwnd) -> str:
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(512)
    n = user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value[:n] if n > 0 else ""


def _is_file_open_dialog(hwnd=None) -> bool:
    """Return True when hwnd (default foreground) is a native Windows #32770 File Open/Select dialog."""
    target = hwnd if hwnd is not None else user32.GetForegroundWindow()
    if not target:
        return False
    if _get_hwnd_class(target) != "#32770":
        return False
    title_low = _get_hwnd_title(target).lower()
    if any(h in title_low for h in _FILE_DIALOG_TITLE_HINTS):
        return True
    # Also detect by presence of File name: edit control (ID 1148) or Open button (ID 1).
    edit_h, _open_h = _find_file_dialog_controls(target)
    return bool(edit_h)


_SKIP_SUBDIRS = frozenset({
    "node_modules", ".git", "__pycache__", "build", "dist", "venv", ".venv",
    ".jarvis_deps", ".jarvis_chrome_profile", "appdata", "$recycle.bin",
})
_FOLDER_NAV_ALIASES = frozenset({
    "downloads", "documents", "docs", "desktop", "pictures", "photos", "images",
    "videos", "music", "onedrive", "onedrive documents", "onedrive desktop", "onedrive pictures",
})


def _resolve_folder_alias(name: str) -> pathlib.Path | None:
    """Map common Windows/OneDrive folder labels (including OneDrive - * org folders) to existing dirs."""
    raw = " ".join(str(name or "").strip().split())
    if not raw:
        return None
    direct = pathlib.Path(raw)
    if direct.is_absolute() and direct.is_dir():
        return direct
    home = pathlib.Path.home()
    onedrives: list[pathlib.Path] = []
    for env_k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        val = os.environ.get(env_k, "").strip()
        if val:
            p = pathlib.Path(val)
            if p.is_dir() and p not in onedrives:
                onedrives.append(p)
    try:
        for ch in home.iterdir():
            if ch.is_dir() and "onedrive" in ch.name.lower() and ch not in onedrives:
                onedrives.append(ch)
    except OSError:
        pass
    if not onedrives:
        onedrives.append(home / "OneDrive")

    low = raw.lower().rstrip(":/\\")
    mapping = {
        "downloads": [home / "Downloads", *(od / "Downloads" for od in onedrives)],
        "documents": [*(od / "Documents" for od in onedrives), home / "Documents"],
        "docs": [*(od / "Documents" for od in onedrives), home / "Documents"],
        "desktop": [*(od / "Desktop" for od in onedrives), home / "Desktop"],
        "pictures": [*(od / "Pictures" for od in onedrives), home / "Pictures"],
        "photos": [*(od / "Pictures" for od in onedrives), home / "Pictures"],
        "images": [*(od / "Pictures" for od in onedrives), home / "Pictures"],
        "videos": [*(od / "Videos" for od in onedrives), home / "Videos"],
        "music": [*(od / "Music" for od in onedrives), home / "Music"],
        "onedrive": list(onedrives),
        "onedrive documents": [od / "Documents" for od in onedrives],
        "onedrive desktop": [od / "Desktop" for od in onedrives],
        "onedrive pictures": [od / "Pictures" for od in onedrives],
    }
    for cand in mapping.get(low, []):
        if cand.is_dir():
            return cand
    return None


def _read_dialog_address_dir(hwnd) -> pathlib.Path | None:
    """Read the active directory from a #32770 dialog's Address toolbar/control."""
    if not hwnd:
        return None
    found_texts: list[str] = []

    def _cb(ch, _lp):
        cls = _get_hwnd_class(ch)
        if cls in ("ToolbarWindow32", "Static", "Edit"):
            t = _get_hwnd_title(ch)
            if t and (t.lower().startswith("address:") or ":\\" in t):
                found_texts.append(t)
        return True

    try:
        user32.EnumChildWindows(hwnd, _ENUM_CHILD_PROC(_cb), 0)
    except Exception:
        pass
    for raw in found_texts:
        val = re.sub(r"^address:\s*", "", raw.strip(), flags=re.IGNORECASE).strip()
        resolved = _resolve_folder_alias(val)
        if resolved is not None:
            return resolved
    return None


def _get_open_explorer_dirs() -> list[pathlib.Path]:
    """Return folder paths currently open in File Explorer via Shell.Application COM."""
    dirs: list[pathlib.Path] = []
    seen: set[str] = set()
    try:
        import urllib.parse
        import win32com.client  # type: ignore

        shell = win32com.client.Dispatch("Shell.Application")
        for w in shell.Windows():
            try:
                loc = str(getattr(w, "LocationURL", "") or "").strip()
                if not loc.lower().startswith("file:///"):
                    continue
                path_str = urllib.parse.unquote(loc[8:]).replace("/", "\\")
                p = pathlib.Path(path_str)
                if p.is_dir():
                    key = str(p.resolve()).lower()
                    if key not in seen:
                        seen.add(key)
                        dirs.append(p)
            except Exception:
                continue
    except Exception:
        pass
    return dirs


def _candidate_file_dialog_dirs(hwnd=None) -> list[pathlib.Path]:
    """Ordered unique directories to search for a requested file inside a File Open dialog."""
    out: list[pathlib.Path] = []
    seen: set[str] = set()

    def _add(p: pathlib.Path | None) -> None:
        if p is None or not p.is_dir():
            return
        try:
            key = str(p.resolve()).lower()
        except OSError:
            key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)

    if hwnd:
        _add(_read_dialog_address_dir(hwnd))
    for exp_dir in _get_open_explorer_dirs():
        _add(exp_dir)
    home = pathlib.Path.home()
    onedrive = pathlib.Path(os.environ.get("OneDrive", "") or (home / "OneDrive"))
    for folder in ("Downloads", "Documents", "Desktop", "Pictures", "Videos", "Music"):
        _add(home / folder)
        _add(onedrive / folder)
    return out


def _norm_tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", str(text or "").lower()) if t]


def _find_matching_disk_file(query: str, dirs: list[pathlib.Path] | None = None, max_depth: int = 2) -> tuple[str, list[pathlib.Path]]:
    """Resolve a filename/stem/token query against candidate folders (and up to max_depth subfolders) without guessing on ties.

    Returns ('exact', [path]), ('ambiguous', [paths...]), or ('missing', []).
    """
    raw = str(query or "").strip().strip('"').strip("'")
    if not raw:
        return "missing", []
    direct = pathlib.Path(raw)
    if direct.is_absolute():
        if direct.is_file() and not _is_sensitive_path(direct):
            return "exact", [direct]
        return "missing", []

    search_dirs = dirs if dirs is not None else _candidate_file_dialog_dirs()
    q_low = raw.lower()
    q_stem = pathlib.Path(q_low).stem
    q_tokens = _norm_tokens(raw)

    exact_name: list[pathlib.Path] = []
    exact_stem: list[pathlib.Path] = []
    substr: list[pathlib.Path] = []
    all_tok: list[pathlib.Path] = []
    seen_files: set[str] = set()
    seen_dirs: set[str] = set()

    def _scan_dir(d: pathlib.Path, depth: int) -> None:
        if not d.is_dir():
            return
        try:
            dkey = str(d.resolve()).lower()
        except OSError:
            dkey = str(d).lower()
        if dkey in seen_dirs:
            return
        seen_dirs.add(dkey)
        try:
            entries = list(os.scandir(d))
        except OSError:
            return
        subdirs: list[pathlib.Path] = []
        for ent in entries:
            try:
                is_dir = ent.is_dir(follow_symlinks=False)
                is_file = not is_dir and ent.is_file(follow_symlinks=False)
            except OSError:
                continue
            p = pathlib.Path(ent.path)
            if is_dir:
                if depth < max_depth and not p.name.startswith(".") and p.name.lower() not in _SKIP_SUBDIRS:
                    subdirs.append(p)
                continue
            if not is_file or _is_sensitive_path(p):
                continue
            key = str(p).lower()
            if key in seen_files:
                continue
            seen_files.add(key)
            nm_low = p.name.lower()
            st_low = p.stem.lower()
            if nm_low == q_low:
                exact_name.append(p)
            elif st_low == q_low or (q_stem and st_low == q_stem):
                exact_stem.append(p)
            elif len(q_low) >= 3 and q_low in nm_low:
                substr.append(p)
            elif q_tokens and all(tok in _norm_tokens(nm_low) for tok in q_tokens):
                all_tok.append(p)
        for sub in subdirs:
            _scan_dir(sub, depth + 1)

    for root_d in search_dirs:
        _scan_dir(root_d, 0)
        # Short-circuit on a unique exact filename hit in a higher-priority dir (e.g. open Explorer window).
        if len(exact_name) == 1:
            return "exact", exact_name

    for bucket in (exact_name, exact_stem, substr, all_tok):
        if len(bucket) == 1:
            return "exact", bucket
        if len(bucket) > 1:
            return "ambiguous", bucket[:8]
    return "missing", []


def _read_hwnd_text(hwnd) -> str:
    """Read text from a native Win32 control safely via WM_GETTEXTLENGTH/WM_GETTEXT."""
    if not hwnd:
        return ""
    length = int(user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, 0) or 0)
    cap = max(256, min(32768, length + 2))
    buf = ctypes.create_unicode_buffer(cap)
    copied = int(user32.SendMessageW(hwnd, WM_GETTEXT, cap, ctypes.addressof(buf)) or 0)
    if copied <= 0:
        return ""
    return buf.value


def _set_edit_text_verified(edit_hwnd, text: str) -> tuple[bool, str]:
    """Write text via a pinned UTF-16 buffer (preventing dangling-pointer garbage) and verify via WM_GETTEXT."""
    want = str(text)
    want_norm = want.strip().strip('"').lower()
    # Keep text_buf bound locally until SendMessageW returns so Python cannot GC/reuse it mid-call.
    text_buf = ctypes.create_unicode_buffer(want)
    got = ""
    for attempt in range(2):
        res = int(user32.SendMessageW(edit_hwnd, WM_SETTEXT, 0, ctypes.addressof(text_buf)) or 0)
        time.sleep(0.04 if attempt == 0 else 0.08)
        got = _read_hwnd_text(edit_hwnd)
        if res != 0 and got.strip().strip('"').lower() == want_norm:
            return True, got
    return False, got


def _read_owned_error_dialog(parent_hwnd) -> str | None:
    """Detect a Windows #32770 error modal (e.g. 'File not found') opened on top of parent_hwnd."""
    fg = user32.GetForegroundWindow()
    if not fg or int(fg) == int(parent_hwnd):
        return None
    if _get_hwnd_class(fg) != "#32770":
        return None
    owner = user32.GetWindow(fg, GW_OWNER)
    is_owned = bool(owner and int(owner) == int(parent_hwnd))
    texts: list[str] = []

    def _cb(ch, _lp):
        if _get_hwnd_class(ch).lower() == "static":
            t = _get_hwnd_title(ch).strip()
            if t:
                texts.append(t)
        return True

    try:
        user32.EnumChildWindows(fg, _ENUM_CHILD_PROC(_cb), 0)
    except Exception:
        pass
    joined = " ".join(texts).strip()
    low = joined.lower()
    err_hint = any(k in low for k in ("file not found", "check the file name", "path does not exist", "is not valid", "cannot find"))
    if is_owned or err_hint:
        return joined or _get_hwnd_title(fg) or "Dialog error"
    return None


def _navigate_dialog_to_folder(hwnd, folder_path: pathlib.Path | str) -> dict:
    """Navigate an open native #32770 File Open dialog straight to folder_path via Edit control 1148."""
    target_dir = str(pathlib.Path(folder_path))
    edit_hwnd, open_hwnd = _find_file_dialog_controls(hwnd)
    if not edit_hwnd:
        return {"ok": False, "error": "Could not locate 'File name:' edit control (ID 1148) to navigate folder."}
    ok_set, got_txt = _set_edit_text_verified(edit_hwnd, target_dir)
    if not ok_set:
        return {
            "ok": False,
            "via": "file_dialog_folder_nav",
            "error": f"Refused to navigate: dialog Edit box did not receive expected folder {target_dir!r} (got {got_txt!r}).",
        }
    time.sleep(0.06)
    if open_hwnd:
        user32.PostMessageW(open_hwnd, BM_CLICK, 0, 0)
    else:
        user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_RETURN, 0)
    time.sleep(0.32)
    cur_dir = _read_dialog_address_dir(hwnd)
    return {
        "ok": True,
        "via": "file_dialog_folder_nav",
        "navigated_folder": target_dir,
        "current_folder": str(cur_dir) if cur_dir else target_dir,
    }


def _find_file_dialog_controls(hwnd) -> tuple[int, int]:
    """Return (filename_edit_hwnd, open_button_hwnd) inside a native Windows #32770 dialog."""
    edit_hwnd = 0
    open_hwnd = 0
    direct_edit = user32.GetDlgItem(hwnd, 1148)
    if direct_edit:
        if _get_hwnd_class(direct_edit).lower() == "edit":
            edit_hwnd = int(direct_edit)
        else:
            def _find_edit(ch, _lp):
                nonlocal edit_hwnd
                if not edit_hwnd and _get_hwnd_class(ch).lower() == "edit":
                    edit_hwnd = int(ch)
                return True
            user32.EnumChildWindows(direct_edit, _ENUM_CHILD_PROC(_find_edit), 0)
    direct_open = user32.GetDlgItem(hwnd, 1)
    if direct_open and _get_hwnd_class(direct_open).lower() == "button":
        open_hwnd = int(direct_open)

    if not edit_hwnd or not open_hwnd:
        def _cb(ch, _lp):
            nonlocal edit_hwnd, open_hwnd
            cls = _get_hwnd_class(ch).lower()
            cid = user32.GetDlgCtrlID(ch)
            if not edit_hwnd and cls == "edit" and cid == 1148:
                edit_hwnd = int(ch)
            if not open_hwnd and cls == "button":
                txt = _get_hwnd_title(ch).replace("&", "").strip().lower()
                if cid == 1 or txt in ("open", "select", "choose", "attach"):
                    open_hwnd = int(ch)
            return True
        user32.EnumChildWindows(hwnd, _ENUM_CHILD_PROC(_cb), 0)
    return edit_hwnd, open_hwnd


def _submit_file_in_open_dialog(hwnd, file_path: pathlib.Path | str, timeout: float = 1.8) -> dict:
    """Write full verified path into Win32 Edit control 1148 via pinned WM_SETTEXT, verify via WM_GETTEXT, then trigger Open."""
    full_path = str(pathlib.Path(file_path))
    edit_hwnd, open_hwnd = _find_file_dialog_controls(hwnd)
    if not edit_hwnd:
        return {"ok": False, "error": "Could not locate 'File name:' edit control (ID 1148) in dialog."}
    ok_set, got_txt = _set_edit_text_verified(edit_hwnd, full_path)
    if not ok_set:
        return {
            "ok": False,
            "via": "file_dialog_direct",
            "file": full_path,
            "filename": pathlib.Path(full_path).name,
            "file_attached_preview": False,
            "error": f"Refused to click Open: dialog Edit box did not receive expected path {full_path!r} (got {got_txt!r}).",
        }
    time.sleep(0.06)
    if open_hwnd:
        user32.PostMessageW(open_hwnd, BM_CLICK, 0, 0)
    else:
        user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_RETURN, 0)

    def _dialog_closed() -> bool:
        return not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd)

    deadline = time.monotonic() + max(0.4, timeout)
    closed = False
    while time.monotonic() < deadline:
        err_msg = _read_owned_error_dialog(hwnd)
        if err_msg:
            return {
                "ok": False,
                "via": "file_dialog_direct",
                "file": full_path,
                "filename": pathlib.Path(full_path).name,
                "file_attached_preview": False,
                "error": f"Windows File Open dialog rejected '{full_path}': {err_msg}",
            }
        if _dialog_closed():
            closed = True
            break
        time.sleep(0.08)

    if not closed:
        user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_RETURN, 0)
        user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_RETURN, 0)
        deadline2 = time.monotonic() + 1.0
        while time.monotonic() < deadline2:
            err_msg = _read_owned_error_dialog(hwnd)
            if err_msg:
                return {
                    "ok": False,
                    "via": "file_dialog_direct",
                    "file": full_path,
                    "filename": pathlib.Path(full_path).name,
                    "file_attached_preview": False,
                    "error": f"Windows File Open dialog rejected '{full_path}': {err_msg}",
                }
            if _dialog_closed():
                closed = True
                break
            time.sleep(0.08)

    return {
        "ok": closed,
        "via": "file_dialog_direct",
        "file": full_path,
        "filename": pathlib.Path(full_path).name,
        "file_attached_preview": closed,
        **({} if closed else {"error": f"File Open dialog stayed open after submitting {full_path!r}."}),
    }


def wait_and_submit_file_open_dialog(file_path: pathlib.Path | str, timeout: float = 3.0) -> dict:
    """Wait for a native Windows #32770 File Open dialog (or use it if already open) and submit file_path."""
    deadline = time.monotonic() + max(0.05, float(timeout))
    while True:
        hwnd = user32.GetForegroundWindow()
        if _is_file_open_dialog(hwnd):
            res = _submit_file_in_open_dialog(hwnd, file_path)
            res["dialog_opened"] = True
            return res
        if time.monotonic() >= deadline:
            return {
                "ok": False,
                "dialog_opened": False,
                "via": "file_dialog_direct",
                "error": "Windows File Open dialog did not appear.",
            }
        time.sleep(0.06)


def _try_submit_file_open_dialog(target: str, verify_fn=None) -> tuple[dict, str | None] | None:
    """Intercept click_ui_element('<filename>' or '<folder>') inside a native Windows #32770 File Open dialog.

    Returns None when the foreground window is not a #32770 dialog, when target is a standard
    dialog button label, or when no matching disk file/folder exists (so normal UIA fallback runs).
    """
    hwnd = user32.GetForegroundWindow()
    if not _is_file_open_dialog(hwnd):
        return None
    raw = str(target or "").strip()
    low = raw.lower().rstrip(":")
    if not raw:
        return None
    if low in _FOLDER_NAV_ALIASES or (pathlib.Path(raw).is_absolute() and pathlib.Path(raw).is_dir()):
        folder = _resolve_folder_alias(raw)
        if folder is not None:
            res = _navigate_dialog_to_folder(hwnd, folder)
            if callable(verify_fn):
                return verify_fn(res)
            return res, None
        return None
    if low in _DIALOG_CONTROL_WORDS:
        return None
    dirs = _candidate_file_dialog_dirs(hwnd)
    status, matches = _find_matching_disk_file(raw, dirs=dirs)
    if status == "missing":
        return None
    if status == "ambiguous":
        return {
            "ok": False,
            "ambiguous": True,
            "via": "file_dialog_direct",
            "error": f"Multiple files match {raw!r}; specify the exact filename instead of guessing.",
            "matches": [str(m) for m in matches],
        }, None
    res = _submit_file_in_open_dialog(hwnd, matches[0])
    if callable(verify_fn):
        return verify_fn(res)
    return res, None


# --- Windows Clipboard & File Copy/Paste Helpers ---

def _open_clipboard(retries: int = 5) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def get_clipboard_text(mask_secrets: bool = True) -> dict:
    """Read Unicode text from the Windows clipboard safely."""
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return {"ok": True, "text": "", "empty": True}
    if not _open_clipboard():
        return {"ok": False, "error": "Clipboard is busy."}
    try:
        hmem = user32.GetClipboardData(CF_UNICODETEXT)
        if not hmem:
            return {"ok": True, "text": "", "empty": True}
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            return {"ok": False, "error": "Failed to read clipboard memory."}
        try:
            text = ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(hmem)
        safe = _mask_secret_text(text) if mask_secrets else text
        return {"ok": True, "text": safe[:4000], "length": len(text), "empty": not bool(text)}
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> dict:
    """Place Unicode text onto the Windows clipboard atomically (CF_UNICODETEXT)."""
    clip_text = str(text or "").replace("\r\n", "\n").replace("\n", "\r\n")
    data = (clip_text + "\0").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(0x0042, len(data))
    if not hmem:
        return {"ok": False, "error": "GlobalAlloc failed for clipboard text."}
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "GlobalLock failed for clipboard text."}
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(hmem)
    if not _open_clipboard():
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "Clipboard is busy."}
    ok = False
    try:
        user32.EmptyClipboard()
        ok = bool(user32.SetClipboardData(CF_UNICODETEXT, hmem))
    finally:
        user32.CloseClipboard()
    if not ok:
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "SetClipboardData failed."}
    return {"ok": True, "length": len(clip_text)}


def clear_clipboard() -> dict:
    if not _open_clipboard():
        return {"ok": False, "error": "Clipboard is busy."}
    try:
        user32.EmptyClipboard()
        return {"ok": True, "cleared": True}
    finally:
        user32.CloseClipboard()


class _DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wt.DWORD),
        ("pt_x", wt.LONG),
        ("pt_y", wt.LONG),
        ("fNC", wt.BOOL),
        ("fWide", wt.BOOL),
    ]


def copy_file_to_clipboard(file_query: str) -> dict:
    """Resolve a real non-sensitive file on disk and place it on the Windows clipboard as CF_HDROP."""
    status, matches = _find_matching_disk_file(file_query)
    if status == "missing":
        return {"ok": False, "error": f"No matching non-sensitive file found for {file_query!r}."}
    if status == "ambiguous":
        return {"ok": False, "ambiguous": True, "error": f"Multiple files match {file_query!r}.", "matches": [str(m) for m in matches]}
    file_path = str(matches[0])
    header = _DROPFILES(ctypes.sizeof(_DROPFILES), 0, 0, False, True)
    path_bytes = (file_path + "\0\0").encode("utf-16-le")
    payload = bytes(header) + path_bytes
    hmem = kernel32.GlobalAlloc(0x0042, len(payload))
    if not hmem:
        return {"ok": False, "error": "GlobalAlloc failed for CF_HDROP."}
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "GlobalLock failed for CF_HDROP."}
    ctypes.memmove(ptr, payload, len(payload))
    kernel32.GlobalUnlock(hmem)
    if not _open_clipboard():
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "Clipboard is busy."}
    ok = False
    try:
        user32.EmptyClipboard()
        ok = bool(user32.SetClipboardData(CF_HDROP, hmem))
    finally:
        user32.CloseClipboard()
    if not ok:
        kernel32.GlobalFree(hmem)
        return {"ok": False, "error": "SetClipboardData(CF_HDROP) failed."}
    return {"ok": True, "file": file_path, "filename": pathlib.Path(file_path).name, "format": "CF_HDROP"}


def run_clipboard_action(action: str, text: str = "", file_query: str = "") -> dict:
    """Execute copy/cut/paste/read/clear clipboard actions safely."""
    act = str(action or "").strip().lower()
    if act == "read":
        return get_clipboard_text(mask_secrets=True)
    if act == "clear":
        return clear_clipboard()
    if act == "copy_text":
        if not text:
            return {"ok": False, "error": "'text' is required for copy_text."}
        res = set_clipboard_text(text)
        res["action"] = "copy_text"
        return res
    if act == "copy_file":
        if not file_query:
            return {"ok": False, "error": "'file' is required for copy_file."}
        res = copy_file_to_clipboard(file_query)
        res["action"] = "copy_file"
        return res
    if act in ("copy_selection", "cut_selection"):
        pyautogui.hotkey("ctrl", "x" if act == "cut_selection" else "c")
        time.sleep(0.14)
        res = get_clipboard_text(mask_secrets=True)
        res["action"] = act
        return res
    if act == "paste":
        if file_query:
            c_res = copy_file_to_clipboard(file_query)
            if not c_res.get("ok"):
                return c_res
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.14)
            c_res["action"] = "paste_file"
            c_res["pasted"] = True
            return c_res
        if text:
            s_res = set_clipboard_text(text)
            if not s_res.get("ok"):
                return s_res
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.10)
            s_res["action"] = "paste_text"
            s_res["pasted"] = True
            return s_res
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.10)
        return {"ok": True, "action": "paste", "pasted": True}
    return {
        "ok": False,
        "error": f"Unknown clipboard action {act!r}. Use copy_text, copy_selection, cut_selection, copy_file, paste, read, or clear.",
    }


CLIPBOARD_TOOLS = [
    {
        "name": "clipboard_action",
        "description": (
            "Copy, cut, paste, read, or clear the Windows clipboard — works for BOTH text (including Telugu/Hindi/emoji/multi-line) "
            "AND real files (CF_HDROP, e.g. copy a file from Downloads and paste it directly into WhatsApp, Gmail, or File Explorer)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "'copy_text' | 'copy_selection' | 'cut_selection' | 'copy_file' | 'paste' | 'read' | 'clear'.",
                },
                "text": {"type": "STRING", "description": "Text to copy (for copy_text) or copy+paste immediately (for paste)."},
                "file": {"type": "STRING", "description": "Filename, stem, or absolute path to copy as CF_HDROP (for copy_file or paste)."},
            },
            "required": ["action"],
        },
    }
]
