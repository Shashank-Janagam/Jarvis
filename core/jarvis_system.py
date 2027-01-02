"""Safe Windows system controls (volume, brightness, stats, lock, confirmed sleep) & named window layouts."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import json
import os
import pathlib
import shutil
import subprocess
import threading
import time

import jarvis_config

_DND_REG_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Notifications\Settings"
_DND_REG_NAME = "NOC_GLOBAL_SETTING_TOASTS_ENABLED"
_FOCUS_LOCK = threading.Lock()
_FOCUS_STATE: dict = {
    "active": False,
    "preset": "",
    "started_ts": 0.0,
    "ends_ts": 0.0,
    "prev_dnd": False,
    "suppress_alerts": False,
}
_FOCUS_DISTRACTIONS = ("instagram", "netflix", "prime video", "discord", "reddit", "twitter", "x.com")

VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9
SW_MAXIMIZE = 3


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wt.DWORD),
        ("BatteryFullLifeTime", wt.DWORD),
    ]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD),
        ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def get_system_status() -> dict:
    """Return battery %, charging, RAM, CPU %, and system drive disk space without external deps."""
    out: dict = {"ok": True}
    if os.name != "nt":
        return out
    k32 = ctypes.windll.kernel32
    ps = _SYSTEM_POWER_STATUS()
    if k32.GetSystemPowerStatus(ctypes.byref(ps)):
        pct = int(ps.BatteryLifePercent)
        out["battery_percent"] = None if pct == 255 else pct
        out["charging"] = ps.ACLineStatus == 1
    ms = _MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
    if k32.GlobalMemoryStatusEx(ctypes.byref(ms)):
        total_gb = round(ms.ullTotalPhys / (1024 ** 3), 1)
        avail_gb = round(ms.ullAvailPhys / (1024 ** 3), 1)
        out["ram_percent"] = int(ms.dwMemoryLoad)
        out["ram_total_gb"] = total_gb
        out["ram_free_gb"] = avail_gb
    try:
        idle1, kern1, user1 = _FILETIME(), _FILETIME(), _FILETIME()
        idle2, kern2, user2 = _FILETIME(), _FILETIME(), _FILETIME()
        if k32.GetSystemTimes(ctypes.byref(idle1), ctypes.byref(kern1), ctypes.byref(user1)):
            time.sleep(0.12)
            if k32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kern2), ctypes.byref(user2)):
                d_idle = _ft_to_int(idle2) - _ft_to_int(idle1)
                d_total = (_ft_to_int(kern2) - _ft_to_int(kern1)) + (_ft_to_int(user2) - _ft_to_int(user1))
                if d_total > 0:
                    out["cpu_percent"] = round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
    except Exception:
        pass
    try:
        du = shutil.disk_usage(os.environ.get("SystemDrive", "C:\\") + "\\")
        out["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
        out["disk_total_gb"] = round(du.total / (1024 ** 3), 1)
    except OSError:
        pass
    return out


def _tap_vk(vk: int, count: int = 1) -> None:
    u32 = ctypes.windll.user32
    for _ in range(max(1, min(50, int(count)))):
        u32.keybd_event(vk, 0, 0, 0)
        u32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def _volume_endpoint():
    """Optional pycaw Core Audio endpoint for exact volume percentage."""
    try:
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        dev = AudioUtilities.GetSpeakers()
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(iface, POINTER(IAudioEndpointVolume))
    except Exception:
        return None


def _get_brightness() -> int | None:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness"],
            capture_output=True, text=True, timeout=4, check=False,
        )
        val = (res.stdout or "").strip()
        return int(val) if val.isdigit() else None
    except Exception:
        return None


def _set_brightness(level: int) -> dict:
    lvl = max(5, min(100, int(level)))
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1) | Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={lvl}}}"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if res.returncode == 0:
            return {"ok": True, "brightness": lvl}
        return {"ok": False, "error": (res.stderr or "Brightness control unsupported on this display.").strip()[:200]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _ps_radio(kind: str, desired: str | None = None) -> dict:
    """Read or toggle Windows Wi-Fi / Bluetooth radio via WinRT Radio API (no admin required)."""
    if os.name != "nt":
        return {"ok": False, "error": "Radio control is only supported on Windows."}
    kind_norm = "WiFi" if kind.lower() in ("wifi", "wi-fi", "wi_fi") else "Bluetooth"
    if desired is None:
        action_ps = "Write-Output \"STATE|$($r.State)\""
    else:
        state_val = "On" if desired.lower() == "on" else "Off"
        action_ps = (
            f"$res = Await ($r.SetStateAsync([Windows.Devices.Radios.RadioState]::{state_val})) "
            f"([Windows.Devices.Radios.RadioAccessStatus]); "
            f"Write-Output \"$res|$($r.State)\""
        )
    script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
        "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
        "Function Await($op, $t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }; "
        "[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "$null = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]); "
        "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) "
        "([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]); "
        f"$r = $radios | Where-Object {{ $_.Kind -eq '{kind_norm}' }} | Select-Object -First 1; "
        "if (-not $r) { Write-Output 'NOT_FOUND|'; exit 0 }; "
        + action_ps
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=8, check=False,
        )
        out = (res.stdout or "").strip().splitlines()
        line = out[-1].strip() if out else ""
        if "|" not in line:
            return {"ok": False, "error": (res.stderr or line or f"Could not access {kind_norm} radio.").strip()[:200]}
        code, cur_state = line.split("|", 1)
        if code == "NOT_FOUND":
            return {"ok": False, "error": f"No {kind_norm} radio found on this device."}
        if desired is None:
            return {"ok": True, "radio": kind_norm.lower(), "state": cur_state.strip().lower()}
        ok = code.strip().lower() == "allowed"
        return {
            "ok": ok,
            "radio": kind_norm.lower(),
            "requested": desired.lower(),
            "state": cur_state.strip().lower(),
            **({} if ok else {"error": f"Windows returned '{code}' when changing {kind_norm}."}),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def get_wifi_status() -> dict:
    """Read current Wi-Fi radio state and connected SSID (if any)."""
    info = _ps_radio("WiFi", None)
    if os.name == "nt":
        try:
            r = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=4, check=False)
            for raw in (r.stdout or "").splitlines():
                line = raw.strip()
                if line.lower().startswith("ssid") and "bssid" not in line.lower():
                    ssid = line.split(":", 1)[-1].strip()
                    if ssid:
                        info["ssid"] = ssid
                        break
        except Exception:
            pass
    return info


def get_dnd_enabled() -> bool:
    """Return True when Windows global toast notifications are muted (DND ON)."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DND_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _DND_REG_NAME)
            return int(val) == 0
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_dnd_enabled(enabled: bool) -> dict:
    """Enable (mute toasts) or disable (allow toasts) Windows global Do Not Disturb without admin rights."""
    if os.name != "nt":
        return {"ok": False, "error": "Do Not Disturb control is only supported on Windows."}
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _DND_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _DND_REG_NAME, 0, winreg.REG_DWORD, 0 if enabled else 1)
        return {"ok": True, "dnd": bool(enabled), "toasts_enabled": not bool(enabled)}
    except Exception as exc:
        return {"ok": False, "error": f"Could not toggle Do Not Disturb: {exc}"}


def is_focus_suppressing_alerts() -> bool:
    """Check if an active Focus Mode (or expired auto-restore) is suppressing non-urgent Jarvis alerts."""
    auto_stop = False
    with _FOCUS_LOCK:
        if _FOCUS_STATE["active"] and _FOCUS_STATE["ends_ts"] > 0 and time.time() >= _FOCUS_STATE["ends_ts"]:
            auto_stop = True
        else:
            return bool(_FOCUS_STATE["active"] and _FOCUS_STATE["suppress_alerts"])
    if auto_stop:
        focus_mode("stop")
    return False


def _open_night_light_settings() -> dict:
    if os.name != "nt":
        return {"ok": False, "error": "Night Light settings are only available on Windows."}
    try:
        os.startfile("ms-settings:nightlight")  # type: ignore[attr-defined]
        return {
            "ok": True,
            "opened": "ms-settings:nightlight",
            "note": "Opened Windows Night Light settings (safe toggle without touching undocumented CloudStore registry bytes).",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def focus_mode(
    action: str = "status",
    preset: str = "study",
    minutes: float | None = None,
    layout: str = "",
    close_distractions: bool = False,
    core=None,
) -> dict:
    """Start, stop, or inspect Study / Coding / Meeting / Custom Focus Mode."""
    act = str(action or "status").strip().lower()
    if act == "status":
        is_focus_suppressing_alerts()  # Trigger auto-expiry if due.
        with _FOCUS_LOCK:
            st = dict(_FOCUS_STATE)
        rem_min = None
        if st["active"] and st["ends_ts"] > 0:
            rem_min = round(max(0.0, (st["ends_ts"] - time.time()) / 60.0), 1)
        return {
            "ok": True,
            "active": st["active"],
            "preset": st["preset"],
            "dnd": get_dnd_enabled(),
            "suppress_alerts": st["suppress_alerts"],
            "remaining_minutes": rem_min,
        }
    if act in ("stop", "off", "end", "disable"):
        with _FOCUS_LOCK:
            prev_dnd = bool(_FOCUS_STATE.get("prev_dnd", False))
            was_active = bool(_FOCUS_STATE.get("active", False))
            prev_preset = str(_FOCUS_STATE.get("preset") or "")
            _FOCUS_STATE.update({
                "active": False,
                "preset": "",
                "started_ts": 0.0,
                "ends_ts": 0.0,
                "prev_dnd": False,
                "suppress_alerts": False,
            })
        dnd_res = set_dnd_enabled(prev_dnd) if was_active else set_dnd_enabled(False)
        return {
            "ok": True,
            "active": False,
            "stopped_preset": prev_preset,
            "dnd_restored_to": bool(dnd_res.get("dnd")),
        }
    if act in ("start", "on", "enable"):
        pr = str(preset or "study").strip().lower()
        if pr not in ("study", "coding", "meeting", "custom"):
            pr = "custom"
        now = time.time()
        ends_ts = (now + max(1.0, min(480.0, float(minutes))) * 60.0) if minutes else 0.0
        with _FOCUS_LOCK:
            prev_dnd = _FOCUS_STATE["prev_dnd"] if _FOCUS_STATE["active"] else get_dnd_enabled()
            _FOCUS_STATE.update({
                "active": True,
                "preset": pr,
                "started_ts": now,
                "ends_ts": ends_ts,
                "prev_dnd": prev_dnd,
                "suppress_alerts": True,
            })
        dnd_res = set_dnd_enabled(True)
        layout_name = (layout or (pr if pr in ("study", "coding") else "")).strip()
        layout_res = None
        if layout_name:
            l_try = window_layout("apply", layout_name)
            if l_try.get("ok"):
                layout_res = l_try
        closed_apps: list[str] = []
        if close_distractions and core is not None and hasattr(core, "_dispatch_tool"):
            for app_name in _FOCUS_DISTRACTIONS:
                try:
                    c_res, _ = core._dispatch_tool("close_window", {"title": app_name})
                    if isinstance(c_res, dict) and c_res.get("ok"):
                        closed_apps.append(app_name)
                except Exception:
                    pass
        return {
            "ok": True,
            "active": True,
            "preset": pr,
            "dnd": bool(dnd_res.get("dnd", True)),
            "suppress_alerts": True,
            "duration_minutes": float(minutes) if minutes else None,
            "layout_applied": layout_res.get("applied") if isinstance(layout_res, dict) else None,
            "closed_distractions": closed_apps,
            "note": (
                f"Focus mode '{pr}' ON (Do Not Disturb enabled, non-urgent Jarvis alerts muted). "
                "Say 'stop focus mode' to restore notifications."
            ),
        }
    return {"ok": False, "error": f"Unsupported focus_mode action {action!r}. Use start, stop, or status."}


def system_control(action: str, value: float | None = None, confirmed: bool = False) -> dict:
    """Execute a safe, allowlisted Windows system action."""
    act = str(action or "").strip().lower().replace(" ", "_").replace("-", "_")
    if act == "status":
        st = get_system_status()
        st["dnd"] = get_dnd_enabled()
        st["focus_mode"] = focus_mode("status")
        return st
    if act in ("wifi_status", "get_wifi"):
        return get_wifi_status()
    if act == "wifi_on":
        return _ps_radio("WiFi", "on")
    if act == "wifi_off":
        if not confirmed:
            return {
                "ok": False,
                "needs_confirmation": True,
                "error": "Turning Wi-Fi OFF will disconnect Jarvis from the internet. Pass confirmed=true after user confirms.",
            }
        return _ps_radio("WiFi", "off")
    if act in ("bluetooth_status", "get_bluetooth"):
        return _ps_radio("Bluetooth", None)
    if act == "bluetooth_on":
        return _ps_radio("Bluetooth", "on")
    if act == "bluetooth_off":
        return _ps_radio("Bluetooth", "off")
    if act in ("dnd_status", "focus_assist_status"):
        return {"ok": True, "dnd": get_dnd_enabled()}
    if act in ("dnd_on", "do_not_disturb_on", "focus_assist_on"):
        return set_dnd_enabled(True)
    if act in ("dnd_off", "do_not_disturb_off", "focus_assist_off"):
        return set_dnd_enabled(False)
    if act in ("dnd_toggle", "do_not_disturb_toggle"):
        return set_dnd_enabled(not get_dnd_enabled())
    if act in ("night_light", "night_light_settings", "night_light_open"):
        return _open_night_light_settings()
    if act in ("focus_start", "study_mode", "coding_mode"):
        pr = "study" if act == "study_mode" else ("coding" if act == "coding_mode" else "study")
        return focus_mode("start", preset=pr, minutes=value)
    if act in ("focus_stop", "focus_off"):
        return focus_mode("stop")
    if act == "focus_status":
        return focus_mode("status")
    if act in ("volume_get", "get_volume"):
        ep = _volume_endpoint()
        if ep is not None:
            return {"ok": True, "volume": round(ep.GetMasterVolumeLevelScalar() * 100), "muted": bool(ep.GetMute())}
        return {"ok": False, "error": "Exact volume query requires pycaw; use volume_up/volume_down/volume_mute."}
    if act in ("volume_set", "set_volume"):
        if value is None:
            return {"ok": False, "error": "Provide value (0..100) for volume_set."}
        pct = max(0, min(100, int(value)))
        ep = _volume_endpoint()
        if ep is not None:
            ep.SetMasterVolumeLevelScalar(pct / 100.0, None)
            return {"ok": True, "volume": pct, "via": "core_audio"}
        # Key fallback: reset to 0 via 50 down-taps only if requested? No, step gently by explicit request.
        return {"ok": False, "error": "Exact volume percentage requires pycaw; use volume_up/volume_down/volume_mute."}
    if act in ("volume_up", "volume_down"):
        steps = max(1, min(20, int(round((value or 10) / 2))))
        _tap_vk(VK_VOLUME_UP if act == "volume_up" else VK_VOLUME_DOWN, steps)
        return {"ok": True, "action": act, "steps": steps, "via": "media_key"}
    if act in ("volume_mute", "mute", "unmute", "toggle_mute"):
        _tap_vk(VK_VOLUME_MUTE, 1)
        return {"ok": True, "action": "volume_mute", "via": "media_key"}
    if act in ("brightness_get", "get_brightness"):
        b = _get_brightness()
        if b is None:
            return {"ok": False, "error": "Brightness query not supported on this monitor."}
        return {"ok": True, "brightness": b}
    if act in ("brightness_set", "set_brightness"):
        if value is None:
            return {"ok": False, "error": "Provide value (5..100) for brightness_set."}
        return _set_brightness(int(value))
    if act in ("brightness_up", "brightness_down"):
        cur = _get_brightness()
        if cur is None:
            return {"ok": False, "error": "Brightness control not supported on this monitor."}
        delta = int(value or 15)
        return _set_brightness(cur + delta if act == "brightness_up" else cur - delta)
    if act == "lock":
        ok = bool(ctypes.windll.user32.LockWorkStation())
        return {"ok": ok, "action": "lock"}
    if act == "sleep":
        if not confirmed:
            return {
                "ok": False,
                "needs_confirmation": True,
                "error": "Putting the PC to sleep requires explicit confirmation (pass confirmed=true after user confirms).",
            }
        ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
        return {"ok": True, "action": "sleep"}
    return {
        "ok": False,
        "error": (
            f"Unsupported system_control action {action!r}. Use status, volume_up/down/mute/set/get, "
            "brightness_up/down/set/get, wifi_status/on/off, bluetooth_status/on/off, "
            "dnd_status/on/off/toggle, night_light_settings, focus_start/stop/status, lock, or sleep."
        ),
    }


def _layouts_path() -> pathlib.Path:
    override = os.getenv("JARVIS_LAYOUTS_PATH", "").strip()
    if override:
        return pathlib.Path(override)
    return jarvis_config.get_user_config_dir() / "window_layouts.json"


def _enum_visible_windows() -> list[dict]:
    if os.name != "nt":
        return []
    u32 = ctypes.windll.user32
    found: list[dict] = []
    enum_cb_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd, _lp):
        if not u32.IsWindowVisible(hwnd):
            return True
        length = u32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        u32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title.lower() in ("program manager", "jarvis", "jarviscaption", "settings"):
            return True
        rect = wt.RECT()
        if not u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return True
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w < 120 or h < 80:
            return True
        found.append({
            "hwnd": int(hwnd),
            "title": title[:120],
            "x": int(rect.left),
            "y": int(rect.top),
            "w": int(w),
            "h": int(h),
            "maximized": bool(u32.IsZoomed(hwnd)),
        })
        return True

    u32.EnumWindows(enum_cb_type(_cb), 0)
    return found


def _load_layouts(path: pathlib.Path | None = None) -> dict[str, list[dict]]:
    p = path or _layouts_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_layouts(layouts: dict[str, list[dict]], path: pathlib.Path | None = None) -> None:
    p = path or _layouts_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(layouts, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def window_layout(action: str, name: str = "", path: pathlib.Path | None = None) -> dict:
    """Save, list, apply, or delete named Windows desktop window layouts."""
    act = str(action or "").strip().lower()
    nm = " ".join(str(name or "").strip().split())[:48]
    layouts = _load_layouts(path)
    if act == "list":
        return {
            "ok": True,
            "layouts": {k: len(v) for k, v in layouts.items()},
        }
    if not nm:
        return {"ok": False, "error": "Layout name is required (e.g. 'coding', 'study')."}
    key = nm.lower()
    if act == "save":
        wins = _enum_visible_windows()
        if not wins:
            return {"ok": False, "error": "No visible windows found to save."}
        saved = [
            {
                "hint": (w["title"].split(" - ")[-1] if " - " in w["title"] else w["title"])[:60],
                "title": w["title"],
                "x": w["x"], "y": w["y"], "w": w["w"], "h": w["h"],
                "maximized": w["maximized"],
            }
            for w in wins[:15]
        ]
        layouts[key] = saved
        _save_layouts(layouts, path)
        return {"ok": True, "saved": nm, "windows": len(saved)}
    if act == "delete":
        removed = layouts.pop(key, None) is not None
        if removed:
            _save_layouts(layouts, path)
        return {"ok": True, "deleted": nm, "removed": removed}
    if act == "apply":
        spec = layouts.get(key)
        if not spec:
            return {"ok": False, "error": f"No saved layout named {nm!r}.", "available": list(layouts.keys())}
        live = _enum_visible_windows()
        u32 = ctypes.windll.user32
        moved: list[str] = []
        used_hwnds: set[int] = set()
        for entry in spec:
            hint = str(entry.get("hint") or "").lower()
            title_low = str(entry.get("title") or "").lower()
            match = next(
                (w for w in live if w["hwnd"] not in used_hwnds and (w["title"].lower() == title_low or (hint and hint in w["title"].lower()))),
                None,
            )
            if not match:
                continue
            used_hwnds.add(match["hwnd"])
            u32.ShowWindow(match["hwnd"], SW_RESTORE)
            if entry.get("maximized"):
                u32.ShowWindow(match["hwnd"], SW_MAXIMIZE)
            else:
                u32.SetWindowPos(
                    match["hwnd"], 0,
                    int(entry["x"]), int(entry["y"]),
                    max(200, int(entry["w"])), max(140, int(entry["h"])),
                    0x0004 | 0x0010,  # SWP_NOZORDER | SWP_NOACTIVATE
                )
            moved.append(match["title"])
        return {"ok": True, "applied": nm, "moved_windows": moved, "count": len(moved)}
    return {"ok": False, "error": f"Unsupported window_layout action {action!r}. Use save, apply, list, or delete."}
