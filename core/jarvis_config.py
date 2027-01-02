"""Portable configuration, logging, resource paths, and first-run API key setup UI for Jarvis-Beta."""

from __future__ import annotations

import ctypes
import os
import pathlib
import re
import sys
import tkinter as tk
from tkinter import messagebox
import webbrowser
import jarvis_theme as theme
from jarvis_theme import px

APP_NAME = "Jarvis-Beta"
DESIGNER_NAME = "Saiteja Dasari"
PLACEHOLDER_KEY = "PASTE_YOUR_GEMINI_API_KEY_HERE"
AI_STUDIO_URL = "https://aistudio.google.com/apikey"


class ApiKeyAuthError(RuntimeError):
    """Raised when Gemini rejects all configured API keys."""


def is_frozen() -> bool:
    """Return True when running inside a packaged executable (PyInstaller/frozen)."""
    return bool(getattr(sys, "frozen", False))


def _repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent.parent


def resource_path(filename: str) -> pathlib.Path:
    """Resolve a bundled read-only asset path across source runs and PyInstaller builds."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        meipass = pathlib.Path(sys._MEIPASS)
        for cand in (meipass / "assets" / filename, meipass / filename):
            if cand.exists():
                return cand
    if is_frozen():
        exe_dir = pathlib.Path(sys.executable).resolve().parent
        for cand in (exe_dir / "assets" / filename, exe_dir / filename):
            if cand.exists():
                return cand
    root = _repo_root()
    for cand in (root / "assets" / filename, root / filename):
        if cand.exists():
            return cand
    return root / "assets" / filename


def get_user_config_dir() -> pathlib.Path:
    """Return the persistent per-user Windows config directory (%APPDATA%\\Jarvis-Beta)."""
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return pathlib.Path(appdata) / APP_NAME
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return pathlib.Path(local) / APP_NAME
    return pathlib.Path.home() / f".{APP_NAME.lower()}"


def get_user_env_path() -> pathlib.Path:
    """Return the persistent user .env path for storing API keys."""
    return get_user_config_dir() / ".env"


def get_save_env_path() -> pathlib.Path:
    """Choose the target .env path when saving keys from the setup UI."""
    if is_frozen():
        return get_user_env_path()
    repo_env = _repo_root() / ".env"
    try:
        repo_env.parent.mkdir(parents=True, exist_ok=True)
        if repo_env.exists() or os.access(repo_env.parent, os.W_OK):
            return repo_env
    except OSError:
        pass
    return get_user_env_path()


def get_env_search_paths() -> list[pathlib.Path]:
    """Return candidate .env paths ordered by priority."""
    paths: list[pathlib.Path] = []
    if is_frozen():
        paths.append(get_user_env_path())
        paths.append(pathlib.Path(sys.executable).resolve().parent / ".env")
    else:
        base_dir = _repo_root()
        paths.append(base_dir / ".env")
        paths.append(base_dir / "Aegis" / ".env")
        paths.append(get_user_env_path())
    unique: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for p in paths:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp not in seen:
            seen.add(rp)
            unique.append(p)
    return unique


def _clean_key(val: str) -> str:
    v = (val or "").strip().strip('"').strip("'").strip()
    if not v or v == PLACEHOLDER_KEY:
        return ""
    return v


def read_env_file(path: pathlib.Path) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file without modifying quotes inside values."""
    result: dict[str, str] = {}
    if not path.exists():
        return result
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return result
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k:
            result[k] = v.strip().strip('"').strip("'")
    return result


def apply_env_defaults() -> None:
    """Populate os.environ defaults from .env files (highest-priority .env wins; external env vars win)."""
    external_keys = set(os.environ)
    for env_path in get_env_search_paths():
        for k, v in read_env_file(env_path).items():
            if k not in external_keys and k not in os.environ and v and v != PLACEHOLDER_KEY:
                os.environ[k] = v


def get_env_setting(key: str, default: str = "") -> str:
    """Read a live setting from os.environ or .env files (via jarvis_groq's mtime-cached reader)."""
    try:
        import jarvis_groq
        return jarvis_groq.get_live_env(key, default)
    except Exception:
        val = os.environ.get(key)
        return val if val is not None else default


def load_groq_keys() -> list[str]:
    """Return configured Groq API keys via jarvis_groq's live .env reader."""
    try:
        import jarvis_groq
        return jarvis_groq.load_groq_keys()
    except Exception:
        return []


ACCENT_PRESETS: dict[str, dict[str, object]] = {
    "cyan": {"label": "Cyan", "swatch": (34, 211, 238)},
    "blue": {"label": "Blue", "swatch": (59, 130, 246)},
    "violet": {"label": "Violet", "swatch": (139, 92, 246)},
    "emerald": {"label": "Emerald", "swatch": (16, 185, 129)},
    "amber": {"label": "Amber", "swatch": (245, 158, 11)},
}


def load_ui_settings() -> dict[str, object]:
    """Minimal UI preset settings used by doc_maker.py accent theming."""
    return {"accent": str(get_env_setting("JARVIS_ACCENT", "blue") or "blue").strip().lower()}


def _env_key_sort_key(name: str) -> tuple[int, int, str]:
    up = name.upper()
    if up.startswith("GEMINI_API_KEY"):
        group = 0
        suffix = up[len("GEMINI_API_KEY"):]
    else:
        group = 1
        suffix = up[len("GOOGLE_API_KEY"):]
    suffix = suffix.lstrip("_-")
    if not suffix:
        return (group, 0, "")
    m = re.match(r"^(\d+)", suffix)
    if m:
        return (group, int(m.group(1)), suffix)
    return (group, 999999, suffix)


def load_gemini_keys(inline_key: str = "") -> list[str]:
    """Return unique configured Gemini/Google API keys in natural order from the highest-priority source."""
    keys: list[str] = []

    def _add(val: str) -> bool:
        raw = (val or "").strip()
        parts = re.split(r"[,;]+", raw) if ("," in raw or ";" in raw) else [raw]
        saw_valid = False
        for part in parts:
            v = _clean_key(part)
            if v:
                saw_valid = True
                if v not in keys:
                    keys.append(v)
        return saw_valid

    if inline_key:
        _add(inline_key)

    found_in_env_file = False
    for env_path in get_env_search_paths():
        env_map = read_env_file(env_path)
        matched_names = sorted(
            (k for k in env_map if k.upper().startswith(("GEMINI_API_KEY", "GOOGLE_API_KEY"))),
            key=_env_key_sort_key,
        )
        file_has_valid = False
        for k in matched_names:
            if _add(env_map[k]):
                file_has_valid = True
        if file_has_valid:
            found_in_env_file = True
            break

    if not found_in_env_file:
        env_names = sorted(
            (k for k in os.environ if k.upper().startswith(("GEMINI_API_KEY", "GOOGLE_API_KEY"))),
            key=_env_key_sort_key,
        )
        for env_var in env_names:
            val = os.getenv(env_var)
            if val:
                _add(val)

    return keys


def load_gemini_key_pair(inline_key: str = "") -> tuple[str, str]:
    """Return (primary_key, secondary_key) for pre-filling the setup UI."""
    primary = _clean_key(inline_key)
    secondary = ""
    for env_path in get_env_search_paths():
        env_map = read_env_file(env_path)
        if not primary:
            primary = _clean_key(env_map.get("GEMINI_API_KEY", "") or env_map.get("GOOGLE_API_KEY", ""))
        if not secondary:
            secondary = _clean_key(env_map.get("GEMINI_API_KEY_2", ""))
    if not primary:
        primary = _clean_key(os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""))
    if not secondary:
        secondary = _clean_key(os.getenv("GEMINI_API_KEY_2", ""))
    return primary, secondary


def save_gemini_keys(primary_key: str, secondary_key: str = "", target_path: pathlib.Path | None = None) -> pathlib.Path:
    """Persist GEMINI_API_KEY and optional GEMINI_API_KEY_2 to .env and sync os.environ."""
    k1 = _clean_key(primary_key)
    k2 = _clean_key(secondary_key)
    if not k1:
        raise ValueError("Primary Gemini API key cannot be empty.")

    dest = target_path or get_save_env_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    existing_lines: list[str] = []
    if dest.exists():
        try:
            existing_lines = dest.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            existing_lines = []

    kept_lines: list[str] = []
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key_name = stripped.split("=", 1)[0].strip()
            if key_name in ("GEMINI_API_KEY", "GEMINI_API_KEY_2"):
                continue
        kept_lines.append(raw_line)

    new_lines = [f"GEMINI_API_KEY={k1}"]
    if k2:
        new_lines.append(f"GEMINI_API_KEY_2={k2}")
    new_lines.extend(kept_lines)

    dest.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")

    os.environ["GEMINI_API_KEY"] = k1
    if k2:
        os.environ["GEMINI_API_KEY_2"] = k2
    else:
        os.environ.pop("GEMINI_API_KEY_2", None)
    return dest


def setup_windowless_logging() -> pathlib.Path | None:
    """Redirect stdout/stderr to a UTF-8 log file when launched without a console window."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    log_dir = get_user_config_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "jarvis.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            backup = log_dir / "jarvis.log.old"
            try:
                if backup.exists():
                    backup.unlink()
                log_path.replace(backup)
            except OSError:
                log_path.write_text("", encoding="utf-8")
        stream = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
        return log_path
    except OSError:
        null_stream = open(os.devnull, "w", encoding="utf-8", errors="replace")
        if sys.stdout is None:
            sys.stdout = null_stream
        if sys.stderr is None:
            sys.stderr = null_stream
        return None


def is_api_key_error(err: object) -> bool:
    """Return True when an error string/exception indicates missing or rejected Gemini API keys."""
    if isinstance(err, ApiKeyAuthError):
        return True
    msg = str(err or "").lower()
    markers = (
        "no gemini api key",
        "api_key_invalid",
        "api key not valid",
        "invalid api key",
        "rejected by gemini",
        "permission_denied",
        "http 401",
        "http 403",
        "status code 401",
        "status code 403",
        "400 bad request",
    )
    return any(m in msg for m in markers)


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _apply_win32_hd_icon(win: tk.Misc, ico_path: pathlib.Path) -> None:
    """Set native high-DPI ICON_BIG and ICON_SMALL via Win32 WM_SETICON so taskbar icons stay crisp."""
    if os.name != "nt" or not ico_path.exists():
        return
    try:
        from ctypes import wintypes as wt

        u32 = ctypes.windll.user32
        u32.GetParent.argtypes = [wt.HWND]
        u32.GetParent.restype = wt.HWND
        u32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        u32.LoadImageW.restype = wt.HANDLE
        u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.SendMessageW.restype = wt.LPARAM

        win.update_idletasks()
        hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
        big_sz = max(48, int(u32.GetSystemMetrics(11)))
        small_sz = max(16, int(u32.GetSystemMetrics(49)))
        h_big = u32.LoadImageW(None, str(ico_path), 1, big_sz, big_sz, 0x0010)
        h_small = u32.LoadImageW(None, str(ico_path), 1, small_sz, small_sz, 0x0010)
        if h_big:
            u32.SendMessageW(hwnd, 0x0080, 1, h_big)
        if h_small:
            u32.SendMessageW(hwnd, 0x0080, 0, h_small)
        win._win32_hicons = (h_big, h_small)
    except Exception:
        pass


def _load_dialog_icon(size: int = 44):
    """Load an optional mascot ImageTk icon for the setup window."""
    try:
        from PIL import Image, ImageTk
    except Exception:
        return None
    ico_path = resource_path("cloud.ico")
    if ico_path.exists():
        try:
            with Image.open(ico_path) as img:
                thumb = img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(thumb)
        except Exception:
            pass
    png_path = resource_path("cloud.png")
    if png_path.exists():
        try:
            with Image.open(png_path) as img:
                thumb = img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(thumb)
        except Exception:
            pass
    return None


def show_api_key_setup_dialog(
    parent: tk.Misc | None = None,
    force: bool = False,
    initial_error: str = "",
) -> bool:
    """Display a compact first-run UI asking for the two Gemini API keys.

    Returns True when valid keys are saved or already configured; False if cancelled.
    """
    existing_keys = load_gemini_keys()
    if not force and existing_keys:
        return True

    _enable_dpi_awareness()
    owns_root = parent is None
    win = tk.Tk() if owns_root else tk.Toplevel(parent)
    win.title(f"{APP_NAME} — API Key Setup")
    theme.dark_window(win)
    win.resizable(False, False)

    icon_photo = _load_dialog_icon(px(44))
    ico_path = resource_path("cloud.ico")
    if os.name == "nt" and ico_path.exists():
        try:
            win.iconbitmap(default=str(ico_path))
        except Exception:
            if icon_photo is not None:
                try:
                    win.iconphoto(True, icon_photo)
                except Exception:
                    pass
    elif icon_photo is not None:
        try:
            win.iconphoto(True, icon_photo)
        except Exception:
            pass

    k1_init, k2_init = load_gemini_key_pair()
    k1_var = tk.StringVar(value=k1_init)
    k2_var = tk.StringVar(value=k2_init)
    status_var = tk.StringVar(value="")
    saved = False

    bg = theme.BG
    card_bg = theme.SIDE
    input_bg = theme.FIELD
    border_fg = theme.LINE
    fg_main = theme.TEXT
    fg_muted = theme.MUTED
    accent = theme.BLUE
    accent_hover = "#6079d7"
    btn_muted = theme.HOVER

    container = tk.Frame(win, bg=bg, padx=px(24), pady=px(20))
    container.pack(fill="both", expand=True)

    # Header
    hdr = tk.Frame(container, bg=bg)
    hdr.pack(fill="x", pady=(0, px(14)))
    if icon_photo is not None:
        icon_lbl = tk.Label(hdr, image=icon_photo, bg=bg)
        icon_lbl.image = icon_photo
        icon_lbl.pack(side="left", padx=(0, px(12)))
    title_col = tk.Frame(hdr, bg=bg)
    title_col.pack(side="left", fill="x", expand=True)
    tk.Label(
        title_col,
        text="Gemini API keys",
        bg=bg,
        fg=fg_main,
        font=("Segoe UI", -px(23)),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        title_col,
        text="Enter your two Gemini API keys to enable voice, vision, and planning.",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
        wraplength=px(460),
        justify="left",
    ).pack(fill="x", pady=(px(2), 0))

    # Prominent one-time setup notice so users immediately see it only asks once
    notice = tk.Frame(container, bg=theme.SIDE, highlightbackground=theme.LINE, highlightthickness=1, padx=px(14), pady=px(10))
    notice.pack(fill="x", pady=(0, px(12)))
    tk.Label(
        notice,
        text="Local storage",
        bg=theme.SIDE,
        fg=theme.TEXT,
        font=("Segoe UI Semibold", -px(14)),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        notice,
        text="Jarvis saves your keys on this PC. You can update them from the cloud menu.",
        bg=theme.SIDE,
        fg=theme.MUTED,
        font=("Segoe UI", -px(13)),
        anchor="w",
        wraplength=px(480),
        justify="left",
    ).pack(fill="x", pady=(px(2), 0))

    if initial_error:
        alert = tk.Frame(container, bg=theme.RED, highlightbackground=theme.RED, highlightthickness=1, padx=px(10), pady=px(8))
        alert.pack(fill="x", pady=(0, px(12)))
        tk.Label(
            alert,
            text=initial_error,
            bg=theme.RED,
            fg=theme.DANGER,
            font=("Segoe UI", -px(13)),
            anchor="w",
            justify="left",
            wraplength=px(500),
        ).pack(fill="x")

    # Card with both API key fields
    card = tk.Frame(container, bg=card_bg, highlightbackground=border_fg, highlightthickness=1, padx=px(16), pady=px(14))
    card.pack(fill="x")

    def _add_key_field(label_text: str, hint_text: str, var: tk.StringVar, top_pad: int = 0) -> tk.Entry:
        tk.Label(
            card,
            text=label_text,
            bg=card_bg,
            fg=fg_main,
            font=("Segoe UI Semibold", -px(14)),
            anchor="w",
        ).pack(fill="x", pady=(top_pad, 1))
        tk.Label(
            card,
            text=hint_text,
            bg=card_bg,
            fg=fg_muted,
            font=("Segoe UI", -px(13)),
            anchor="w",
        ).pack(fill="x", pady=(0, px(5)))

        row = tk.Frame(card, bg=input_bg, highlightbackground=border_fg, highlightthickness=1)
        row.pack(fill="x")
        entry = tk.Entry(
            row,
            textvariable=var,
            show="•",
            bg=input_bg,
            fg=fg_main,
            insertbackground=fg_main,
            relief="flat",
            font=("Consolas", -px(14)),
            width=38,
        )
        entry.pack(side="left", fill="x", expand=True, padx=(px(8), px(4)), pady=px(7))

        visible = {"on": False}

        def _toggle():
            visible["on"] = not visible["on"]
            entry.configure(show="" if visible["on"] else "•")
            toggle_btn.configure(text="Hide" if visible["on"] else "Show")

        toggle_btn = tk.Button(
            row,
            text="Show",
            command=_toggle,
            takefocus=0,
            bg=btn_muted,
            fg=fg_muted,
            activebackground=theme.LINE,
            activeforeground=fg_main,
            relief="flat",
            bd=0,
            padx=px(9),
            pady=px(4),
            font=("Segoe UI", -px(13)),
            cursor="hand2",
        )
        toggle_btn.pack(side="right", padx=(0, px(4)), pady=px(3))
        return entry

    e1 = _add_key_field(
        "Gemini API Key 1 (Primary)",
        "Used for Gemini Live real-time voice & screen vision",
        k1_var,
        top_pad=0,
    )
    e2 = _add_key_field(
        "Gemini API Key 2 (Backup & Planner)",
        "Used for automatic Live failover and multi-step goal planning",
        k2_var,
        top_pad=12,
    )

    # Link to Google AI Studio
    link_row = tk.Frame(container, bg=bg)
    link_row.pack(fill="x", pady=(px(10), px(4)))
    link_lbl = tk.Label(
        link_row,
        text="Get API keys at Google AI Studio (aistudio.google.com/apikey) ↗",
        bg=bg,
        fg=theme.LINK,
        font=("Segoe UI", -px(13), "underline"),
        cursor="hand2",
        anchor="w",
    )
    link_lbl.pack(side="left")
    link_lbl.bind("<Button-1>", lambda _e: webbrowser.open(AI_STUDIO_URL))

    save_target = get_save_env_path()
    tk.Label(
        container,
        text=f"Saved locally to: {save_target}",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
        wraplength=px(520),
        justify="left",
    ).pack(fill="x", pady=(px(2), 0))

    status_lbl = tk.Label(
        container,
        textvariable=status_var,
        bg=bg,
        fg=theme.DANGER,
        font=("Segoe UI", -px(13)),
        anchor="w",
        wraplength=px(520),
        justify="left",
    )
    status_lbl.pack(fill="x", pady=(px(6), 0))

    def _on_save(_event=None):
        nonlocal saved
        k1 = _clean_key(k1_var.get())
        k2 = _clean_key(k2_var.get())
        if not k1:
            status_var.set("Please enter Gemini API Key 1 (Primary) to continue.")
            e1.focus_set()
            return
        if not k2:
            proceed = messagebox.askyesno(
                "Second Gemini Key Empty",
                "Gemini API Key 2 (Backup & Planner) is blank.\n\n"
                "Providing two keys gives you automatic failover and dedicated planner quota.\n"
                "Continue with only one key?",
                parent=win,
            )
            if not proceed:
                e2.focus_set()
                return
        elif k1 == k2:
            proceed = messagebox.askyesno(
                "Duplicate Keys Entered",
                "Key 1 and Key 2 are identical.\n\n"
                "Using two separate keys enables real failover & quota separation.\n"
                "Save anyway?",
                parent=win,
            )
            if not proceed:
                e2.focus_set()
                return

        try:
            save_gemini_keys(k1, k2, target_path=save_target)
        except Exception as exc:
            status_var.set(f"Could not save keys: {exc}")
            return
        saved = True
        win.destroy()

    def _on_cancel(_event=None):
        nonlocal saved
        saved = False
        win.destroy()

    # Action buttons + designer credit
    btn_row = tk.Frame(container, bg=bg)
    btn_row.pack(fill="x", pady=(px(10), 0))

    tk.Label(
        btn_row,
        text=f"Designed by {DESIGNER_NAME}",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
    ).pack(side="left")

    cancel_btn = tk.Button(
        btn_row,
        text="Cancel",
        command=_on_cancel,
        bg=btn_muted,
        fg=fg_main,
        activebackground=theme.LINE,
        activeforeground=fg_main,
        relief="flat",
        bd=0,
        padx=px(16),
        pady=px(7),
        font=("Segoe UI", -px(13)),
        cursor="hand2",
    )
    theme.rounded_action(cancel_btn).pack(side="right", padx=(px(8), 0))

    save_btn = tk.Button(
        btn_row,
        text="Save & Start Jarvis",
        command=_on_save,
        bg=accent,
        fg="#ffffff",
        activebackground=accent_hover,
        activeforeground="#ffffff",
        relief="flat",
        bd=0,
        padx=px(18),
        pady=px(7),
        font=("Segoe UI Semibold", -px(14)),
        cursor="hand2",
    )
    theme.rounded_action(save_btn).pack(side="right")

    win.bind("<Return>", _on_save)
    win.bind("<Escape>", _on_cancel)
    win.protocol("WM_DELETE_WINDOW", _on_cancel)

    # Center cleanly on primary monitor after layout
    win.update_idletasks()
    if os.name == "nt" and ico_path.exists():
        _apply_win32_hd_icon(win, ico_path)
    req_w = max(460, win.winfo_reqwidth())
    req_h = win.winfo_reqheight()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    pos_x = max(20, (sw - req_w) // 2)
    pos_y = max(20, (sh - req_h) // 2)
    win.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")

    if not owns_root:
        win.grab_set()
    win.attributes("-topmost", True)
    win.lift()
    win.focus_force()
    win.after(150, lambda: win.winfo_exists() and win.attributes("-topmost", False))
    if not k1_var.get().strip():
        e1.focus_set()
    elif not k2_var.get().strip():
        e2.focus_set()
    else:
        save_btn.focus_set()

    if owns_root:
        win.mainloop()
    else:
        win.wait_window()
    return saved


def ensure_api_keys(force: bool = False, inline_key: str = "") -> bool:
    """Ensure at least one Gemini API key is configured, showing the first-run setup UI if needed."""
    if not force and load_gemini_keys(inline_key=inline_key):
        return True
    return show_api_key_setup_dialog(force=True)


def show_about_dialog(parent: tk.Misc | None = None) -> None:
    """Show a compact dark About dialog crediting the designer."""
    _enable_dpi_awareness()
    owns_root = parent is None
    win = tk.Tk() if owns_root else tk.Toplevel(parent)
    win.title(f"About {APP_NAME}")
    theme.dark_window(win)
    win.resizable(False, False)

    ico_path = resource_path("cloud.ico")
    if os.name == "nt" and ico_path.exists():
        try:
            win.iconbitmap(default=str(ico_path))
        except Exception:
            pass

    bg = theme.BG
    card_bg = theme.SIDE
    border_fg = theme.LINE
    fg_main = theme.TEXT
    fg_muted = theme.MUTED

    container = tk.Frame(win, bg=bg, padx=px(24), pady=px(20))
    container.pack(fill="both", expand=True)

    hdr = tk.Frame(container, bg=bg)
    hdr.pack(fill="x", pady=(0, px(14)))
    icon_photo = _load_dialog_icon(px(48))
    if icon_photo is not None:
        lbl = tk.Label(hdr, image=icon_photo, bg=bg)
        lbl.image = icon_photo
        lbl.pack(side="left", padx=(0, px(12)))
    tcol = tk.Frame(hdr, bg=bg)
    tcol.pack(side="left", fill="x", expand=True)
    tk.Label(tcol, text=APP_NAME, bg=bg, fg=fg_main, font=("Segoe UI", -px(23)), anchor="w").pack(fill="x")
    tk.Label(
        tcol,
        text="Desktop Gemini Live Voice & Vision Assistant",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
    ).pack(fill="x", pady=(px(2), 0))

    card = tk.Frame(container, bg=card_bg, highlightbackground=border_fg, highlightthickness=1, padx=px(16), pady=px(12))
    card.pack(fill="x")

    info_rows = [
        ("Voice & Vision", "Real-time Gemini Live voice assistant with live screen vision."),
        ("Windows Control", "UI Automation, built-in Windows OCR, and Set-of-Marks targeting."),
        ("Quick Controls", "Hover over the cloud for audio controls. Drag to move it or right-click for settings and Quit."),
        ("Safety Exit", "Slam mouse to the top-left corner or say 'Quit Jarvis' anytime."),
    ]
    for idx, (heading, desc) in enumerate(info_rows):
        tk.Label(
            card,
            text=heading,
            bg=card_bg,
            fg=fg_main,
            font=("Segoe UI Semibold", -px(14)),
            anchor="w",
        ).pack(fill="x", pady=(0 if idx == 0 else 8, 1))
        tk.Label(
            card,
            text=desc,
            bg=card_bg,
            fg=fg_muted,
            font=("Segoe UI", -px(13)),
            anchor="w",
            wraplength=px(420),
            justify="left",
        ).pack(fill="x")

    tk.Label(
        container,
        text=f"Config: {get_save_env_path()}",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
        wraplength=px(440),
        justify="left",
    ).pack(fill="x", pady=(px(10), 0))

    btn_row = tk.Frame(container, bg=bg)
    btn_row.pack(fill="x", pady=(px(12), 0))
    tk.Label(
        btn_row,
        text=f"Designed by {DESIGNER_NAME}",
        bg=bg,
        fg=fg_muted,
        font=("Segoe UI", -px(13)),
        anchor="w",
    ).pack(side="left")
    close_btn = tk.Button(
        btn_row,
        text="Close",
        command=win.destroy,
        bg=theme.BLUE,
        fg="#ffffff",
        activebackground="#6079d7",
        activeforeground="#ffffff",
        relief="flat",
        bd=0,
        padx=px(18),
        pady=px(6),
        font=("Segoe UI Semibold", -px(14)),
        cursor="hand2",
    )
    theme.rounded_action(close_btn).pack(side="right")

    win.bind("<Return>", lambda _e: win.destroy())
    win.bind("<Escape>", lambda _e: win.destroy())
    win.protocol("WM_DELETE_WINDOW", win.destroy)

    win.update_idletasks()
    if os.name == "nt" and ico_path.exists():
        _apply_win32_hd_icon(win, ico_path)
    req_w = max(380, win.winfo_reqwidth())
    req_h = win.winfo_reqheight()
    pos_x = max(20, (win.winfo_screenwidth() - req_w) // 2)
    pos_y = max(20, (win.winfo_screenheight() - req_h) // 2)
    win.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")

    if not owns_root:
        win.grab_set()
    win.attributes("-topmost", True)
    win.lift()
    win.focus_force()
    win.after(150, lambda: win.winfo_exists() and win.attributes("-topmost", False))
    close_btn.focus_set()

    if owns_root:
        win.mainloop()
    else:
        win.wait_window()
