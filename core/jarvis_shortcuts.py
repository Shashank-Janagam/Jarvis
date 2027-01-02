"""Windows Start Menu launch shortcut (Ctrl+Alt+J) and Startup helper for Jarvis."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import sys

DEFAULT_LAUNCH_HOTKEY = "Ctrl+Alt+J"
_SHORTCUT_NAME = "Jarvis.lnk"
_ALLOWED_KEY_RE = re.compile(r"^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$")


def start_menu_shortcut_path() -> pathlib.Path:
    appdata = os.environ.get("APPDATA", "").strip()
    base = pathlib.Path(appdata) if appdata else (pathlib.Path.home() / "AppData" / "Roaming")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / _SHORTCUT_NAME


def startup_shortcut_path() -> pathlib.Path:
    appdata = os.environ.get("APPDATA", "").strip()
    base = pathlib.Path(appdata) if appdata else (pathlib.Path.home() / "AppData" / "Roaming")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / _SHORTCUT_NAME


def normalize_lnk_hotkey(spec: str) -> str:
    """Validate and normalize a Windows .lnk shortcut hotkey (must use Ctrl+Alt+<Key> or Ctrl+Shift+<Key>)."""
    parts = [p.strip().capitalize() for p in re.split(r"[+\-\s]+", str(spec or "").strip()) if p.strip()]
    if not parts:
        raise ValueError("Shortcut key cannot be empty.")
    mods: list[str] = []
    key = ""
    for p in parts:
        pl = p.lower()
        if pl in ("ctrl", "control"):
            if "Ctrl" not in mods:
                mods.append("Ctrl")
        elif pl == "alt":
            if "Alt" not in mods:
                mods.append("Alt")
        elif pl == "shift":
            if "Shift" not in mods:
                mods.append("Shift")
        elif not key:
            key = p.upper()
        else:
            raise ValueError(f"Unsupported hotkey token '{p}'.")
    if not key or not _ALLOWED_KEY_RE.match(key):
        raise ValueError(f"Shortcut key '{key or spec}' must be A-Z, 0-9, or F1-F12.")
    if "Ctrl" not in mods or not ("Alt" in mods or "Shift" in mods):
        raise ValueError(
            "Windows .lnk shortcuts require Ctrl+Alt+<Key> or Ctrl+Shift+<Key> (e.g. Ctrl+Alt+J). "
            "Plain Ctrl+J is not allowed by Windows."
        )
    ordered_mods = [m for m in ("Ctrl", "Alt", "Shift") if m in mods]
    return "+".join(ordered_mods + [key])


def resolve_launch_target(target_exe: str | pathlib.Path | None = None) -> tuple[str, str, str, str]:
    """Return (TargetPath, Arguments, WorkingDirectory, IconLocation) for launching Jarvis."""
    root = pathlib.Path(__file__).resolve().parent.parent
    if target_exe is not None:
        exe_p = pathlib.Path(target_exe).resolve()
        icon = str(exe_p)
        return str(exe_p), "", str(exe_p.parent), icon
    if getattr(sys, "frozen", False):
        exe_p = pathlib.Path(sys.executable).resolve()
        return str(exe_p), "", str(exe_p.parent), str(exe_p)
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    if not pyw.is_file():
        found = shutil.which("pythonw.exe")
        pyw = pathlib.Path(found) if found else pathlib.Path(sys.executable)
    entry = root / "Jarvis.pyw"
    icon_p = root / "assets" / "cloud.ico"
    if not icon_p.is_file():
        icon_p = root / "cloud.ico"
    icon = str(icon_p) if icon_p.is_file() else str(pyw)
    return str(pyw), f'"{entry}"', str(root), icon


def _open_wscript_shell():
    """Return a WScript.Shell COM object via win32com or comtypes."""
    try:
        import win32com.client  # type: ignore

        return win32com.client.Dispatch("WScript.Shell")
    except Exception:
        import comtypes.client  # type: ignore

        return comtypes.client.CreateObject("WScript.Shell", dynamic=True)


def _create_shortcut(
    lnk_path: pathlib.Path,
    *,
    hotkey: str = "",
    target_exe: str | pathlib.Path | None = None,
    description: str = "Desktop Jarvis",
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows shortcuts are only supported on Windows.")
    target, args, workdir, icon = resolve_launch_target(target_exe)
    if not pathlib.Path(target).is_file():
        raise FileNotFoundError(f"Launch target not found: {target}")
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    com_inited = False
    try:
        import pythoncom  # type: ignore

        pythoncom.CoInitialize()
        com_inited = True
    except Exception:
        pass
    try:
        shell = _open_wscript_shell()
        sc = shell.CreateShortcut(str(lnk_path))
        sc.TargetPath = target
        sc.Arguments = args
        sc.WorkingDirectory = workdir
        sc.IconLocation = icon
        sc.Description = description
        if hotkey:
            sc.Hotkey = hotkey
        sc.Save()
    finally:
        if com_inited:
            try:
                import pythoncom  # type: ignore

                pythoncom.CoUninitialize()
            except Exception:
                pass


def _read_shortcut_hotkey(lnk_path: pathlib.Path) -> str:
    if sys.platform != "win32" or not lnk_path.is_file():
        return ""
    com_inited = False
    try:
        import pythoncom  # type: ignore

        pythoncom.CoInitialize()
        com_inited = True
    except Exception:
        pass
    try:
        shell = _open_wscript_shell()
        sc = shell.CreateShortcut(str(lnk_path))
        return str(getattr(sc, "Hotkey", "") or "").strip()
    except Exception:
        return ""
    finally:
        if com_inited:
            try:
                import pythoncom  # type: ignore

                pythoncom.CoUninitialize()
            except Exception:
                pass


def get_shortcut_status() -> dict:
    launch_p = start_menu_shortcut_path()
    startup_p = startup_shortcut_path()
    launch_exists = launch_p.is_file()
    return {
        "launch_enabled": launch_exists,
        "hotkey": _read_shortcut_hotkey(launch_p) if launch_exists else "",
        "launch_path": str(launch_p),
        "startup_enabled": startup_p.is_file(),
        "startup_path": str(startup_p),
    }


def set_launch_shortcut(
    enabled: bool,
    hotkey: str = DEFAULT_LAUNCH_HOTKEY,
    target_exe: str | pathlib.Path | None = None,
) -> dict:
    """Create or remove the Start Menu Jarvis.lnk shortcut with a global Windows launch hotkey."""
    lnk_p = start_menu_shortcut_path()
    if not enabled:
        if lnk_p.is_file():
            lnk_p.unlink()
        return {"ok": True, "launch_enabled": False, "hotkey": "", "launch_path": str(lnk_p)}
    norm_hk = normalize_lnk_hotkey(hotkey)
    _create_shortcut(lnk_p, hotkey=norm_hk, target_exe=target_exe, description=f"Launch Jarvis ({norm_hk})")
    return {"ok": True, "launch_enabled": True, "hotkey": norm_hk, "launch_path": str(lnk_p)}


def set_startup_shortcut(enabled: bool, target_exe: str | pathlib.Path | None = None) -> dict:
    """Create or remove the Windows Startup folder shortcut for Jarvis."""
    lnk_p = startup_shortcut_path()
    if not enabled:
        if lnk_p.is_file():
            lnk_p.unlink()
        return {"ok": True, "startup_enabled": False, "startup_path": str(lnk_p)}
    _create_shortcut(lnk_p, hotkey="", target_exe=target_exe, description="Start Jarvis at sign-in")
    return {"ok": True, "startup_enabled": True, "startup_path": str(lnk_p)}
