"""Standalone per-application Windows Core Audio mixer using bundled comtypes."""

from __future__ import annotations

import contextlib
import ctypes
from ctypes import HRESULT, POINTER, c_float, c_int, c_void_p, c_wchar_p, wintypes as wt
import os
import re
from typing import Any

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown

_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_CLSID_MMDEVICE_ENUMERATOR = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")

_FRIENDLY_EXE_MAP: dict[str, str] = {
    "msedge": "Microsoft Edge",
    "chrome": "Google Chrome",
    "brave": "Brave",
    "firefox": "Mozilla Firefox",
    "spotify": "Spotify",
    "discord": "Discord",
    "vlc": "VLC",
    "whatsapp": "WhatsApp",
    "whatsapp.root": "WhatsApp",
    "telegram": "Telegram",
    "teams": "Microsoft Teams",
    "ms-teams": "Microsoft Teams",
    "zoom": "Zoom",
    "code": "VS Code",
}

_APP_MATCH_ALIASES: dict[str, tuple[str, ...]] = {
    "edge": ("msedge", "microsoft edge"),
    "microsoft edge": ("msedge", "edge"),
    "chrome": ("chrome", "google chrome"),
    "google chrome": ("chrome", "google chrome"),
    "whatsapp": ("whatsapp", "whatsapp.root"),
    "teams": ("teams", "ms-teams", "microsoft teams"),
    "vscode": ("code", "visual studio code"),
    "vs code": ("code", "visual studio code"),
}


class ISimpleAudioVolume(IUnknown):
    _iid_ = GUID("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "SetMasterVolume", (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "EventContext")),
        COMMETHOD([], HRESULT, "GetMasterVolume", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], HRESULT, "SetMute", (["in"], wt.BOOL, "bMute"), (["in"], POINTER(GUID), "EventContext")),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(wt.BOOL), "pbMute")),
    ]


class IAudioSessionControl(IUnknown):
    _iid_ = GUID("{F4B1A599-7266-4319-A8CA-E70ACB11E8CD}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_int), "pRetVal")),
        COMMETHOD([], HRESULT, "GetDisplayName", (["out"], POINTER(c_wchar_p), "pRetVal")),
        COMMETHOD([], HRESULT, "SetDisplayName", (["in"], wt.LPCWSTR, "Value"), (["in"], POINTER(GUID), "EventContext")),
        COMMETHOD([], HRESULT, "GetIconPath", (["out"], POINTER(c_wchar_p), "pRetVal")),
        COMMETHOD([], HRESULT, "SetIconPath", (["in"], wt.LPCWSTR, "Value"), (["in"], POINTER(GUID), "EventContext")),
        COMMETHOD([], HRESULT, "GetGroupingParam", (["out"], POINTER(GUID), "pRetVal")),
        COMMETHOD([], HRESULT, "SetGroupingParam", (["in"], POINTER(GUID), "Override"), (["in"], POINTER(GUID), "EventContext")),
        COMMETHOD([], HRESULT, "RegisterAudioSessionNotification", (["in"], c_void_p, "NewNotifications")),
        COMMETHOD([], HRESULT, "UnregisterAudioSessionNotification", (["in"], c_void_p, "NewNotifications")),
    ]


class IAudioSessionControl2(IAudioSessionControl):
    _iid_ = GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetSessionIdentifier", (["out"], POINTER(c_wchar_p), "pRetVal")),
        COMMETHOD([], HRESULT, "GetSessionInstanceIdentifier", (["out"], POINTER(c_wchar_p), "pRetVal")),
        COMMETHOD([], HRESULT, "GetProcessId", (["out"], POINTER(wt.DWORD), "pRetVal")),
        COMMETHOD([], HRESULT, "IsSystemSoundsSession"),
        COMMETHOD([], HRESULT, "SetDuckingPreference", (["in"], wt.BOOL, "optOut")),
    ]


class IAudioSessionEnumerator(IUnknown):
    _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_int), "SessionCount")),
        COMMETHOD([], HRESULT, "GetSession", (["in"], c_int, "SessionCount"), (["out"], POINTER(POINTER(IAudioSessionControl)), "Session")),
    ]


class IAudioSessionManager(IUnknown):
    _iid_ = GUID("{BFA971F1-4D5E-40BB-935E-967039BFBEE4}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "GetAudioSessionControl",
            (["in"], POINTER(GUID), "AudioSessionGuid"),
            (["in"], wt.DWORD, "StreamFlags"),
            (["out"], POINTER(POINTER(IAudioSessionControl)), "SessionControl"),
        ),
        COMMETHOD(
            [], HRESULT, "GetSimpleAudioVolume",
            (["in"], POINTER(GUID), "AudioSessionGuid"),
            (["in"], wt.DWORD, "StreamFlags"),
            (["out"], POINTER(POINTER(ISimpleAudioVolume)), "AudioVolume"),
        ),
    ]


class IAudioSessionManager2(IAudioSessionManager):
    _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetSessionEnumerator", (["out"], POINTER(POINTER(IAudioSessionEnumerator)), "SessionEnum")),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD(
            [], HRESULT, "Activate",
            (["in"], POINTER(GUID), "iid"),
            (["in"], wt.DWORD, "dwClsCtx"),
            (["in"], c_void_p, "pActivationParams"),
            (["out"], POINTER(c_void_p), "ppInterface"),
        ),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], wt.UINT, "dataFlow"), (["in"], wt.DWORD, "dwStateMask"), (["out"], POINTER(c_void_p), "ppDevices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], wt.UINT, "dataFlow"), (["in"], wt.UINT, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
    ]


@contextlib.contextmanager
def _com_apartment():
    need_uninit = False
    try:
        comtypes.CoInitialize()
        need_uninit = True
    except OSError as exc:
        if getattr(exc, "winerror", None) != _RPC_E_CHANGED_MODE:
            raise
    try:
        yield
    finally:
        if need_uninit:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


def _process_exe_stem(pid: int) -> str:
    """Resolve process executable stem (e.g. 'spotify') for pid via Win32 QueryFullProcessImageNameW."""
    if os.name != "nt" or not pid:
        return ""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, POINTER(wt.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]

        hproc = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            sz = wt.DWORD(len(buf))
            if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                base = os.path.basename(buf.value)
                stem, _ = os.path.splitext(base)
                return stem
        finally:
            k32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def _window_titles_by_pid() -> dict[int, list[str]]:
    """Collect visible top-level window titles keyed by PID."""
    out: dict[int, list[str]] = {}
    if os.name != "nt":
        return out
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def _cb(hwnd, _lp):
            if not u32.IsWindowVisible(hwnd):
                return True
            ln = int(u32.GetWindowTextLengthW(hwnd))
            if ln <= 0:
                return True
            buf = ctypes.create_unicode_buffer(ln + 1)
            u32.GetWindowTextW(hwnd, buf, ln + 1)
            title = buf.value.strip()
            if not title:
                return True
            pid = wt.DWORD()
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                out.setdefault(int(pid.value), []).append(title)
            return True

        u32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return out


def _friendly_app_name(exe_stem: str, display_name: str, is_system: bool) -> str:
    if is_system:
        return "System Sounds"
    low = exe_stem.lower()
    if low in _FRIENDLY_EXE_MAP:
        return _FRIENDLY_EXE_MAP[low]
    if exe_stem:
        clean = re.sub(r"[_.\-]+", " ", exe_stem).strip()
        return clean.title() if clean.islower() else clean
    if display_name and not display_name.startswith("@"):
        return display_name
    return "Unknown App"


def _with_audio_sessions(handler):
    """Run handler(session_dicts) safely inside an active Core Audio COM apartment."""
    win_titles = _window_titles_by_pid()
    with _com_apartment():
        dev_enum = comtypes.CoCreateInstance(_CLSID_MMDEVICE_ENUMERATOR, IMMDeviceEnumerator, CLSCTX_ALL)
        dev = dev_enum.GetDefaultAudioEndpoint(0, 1)  # eRender=0, eMultimedia=1
        raw_ptr = dev.Activate(ctypes.byref(IAudioSessionManager2._iid_), CLSCTX_ALL, None)
        mgr = ctypes.cast(raw_ptr, POINTER(IAudioSessionManager2))
        se = mgr.GetSessionEnumerator()
        count = int(se.GetCount())

        sessions: list[dict[str, Any]] = []
        for idx in range(count):
            try:
                sc = se.GetSession(idx)
                sc2 = sc.QueryInterface(IAudioSessionControl2)
                vol = sc.QueryInterface(ISimpleAudioVolume)
                pid = int(sc2.GetProcessId())
                state = int(sc.GetState())  # 0=Inactive, 1=Active, 2=Expired
                if state == 2:
                    continue
                is_sys = (pid == 0)
                try:
                    is_sys = is_sys or (sc2.IsSystemSoundsSession() == 0)
                except Exception:
                    pass
                disp = ""
                try:
                    raw_d = sc.GetDisplayName()
                    disp = str(raw_d or "").strip()
                except Exception:
                    pass
                exe_stem = "" if is_sys else _process_exe_stem(pid)
                titles = [] if is_sys else win_titles.get(pid, [])
                app_label = _friendly_app_name(exe_stem, disp, is_sys)
                sessions.append({
                    "pid": pid,
                    "exe": exe_stem,
                    "app": app_label,
                    "display_name": disp,
                    "window_titles": titles,
                    "active": (state == 1),
                    "is_system": is_sys,
                    "volume_pct": int(round(float(vol.GetMasterVolume()) * 100.0)),
                    "muted": bool(vol.GetMute()),
                    "_vol": vol,
                })
            except Exception:
                continue
        return handler(sessions)


def _match_score(target: str, sess: dict[str, Any]) -> int:
    q = " ".join(str(target or "").strip().lower().split())
    if not q:
        return 0
    terms = (q, *_APP_MATCH_ALIASES.get(q, ()))
    app_l = str(sess.get("app") or "").lower()
    exe_l = str(sess.get("exe") or "").lower()
    titles_l = " | ".join(str(t).lower() for t in (sess.get("window_titles") or []))

    best = 0
    for term in terms:
        if term == exe_l or term == app_l:
            best = max(best, 100)
        elif exe_l and term in exe_l:
            best = max(best, 85)
        elif app_l and term in app_l:
            best = max(best, 80)
        elif titles_l and term in titles_l:
            best = max(best, 70)
    return best


def _find_running_window_match(target: str) -> str:
    """Return friendly app name when target has an open window even without a Core Audio session yet."""
    q = " ".join(str(target or "").strip().lower().split())
    if not q:
        return ""
    terms = (q, *_APP_MATCH_ALIASES.get(q, ()))
    for pid, titles in _window_titles_by_pid().items():
        exe = _process_exe_stem(pid)
        friendly = _friendly_app_name(exe, "", False)
        hay = " | ".join([exe.lower(), friendly.lower(), *(t.lower() for t in titles)])
        if any(t in hay for t in terms):
            return friendly if friendly != "Unknown App" else titles[0]
    return ""


def _missing_session_error(target: str, avail: list[dict[str, Any]]) -> dict[str, Any]:
    """Return structured error distinguishing an idle running window from an absent app."""
    running_hit = _find_running_window_match(target)
    if running_hit:
        return {
            "ok": False,
            "no_audio_session_yet": True,
            "app_running": running_hit,
            "available_apps": avail,
            "error": (
                f"'{running_hit}' is open, but Windows has not registered an audio session for it yet "
                "(Windows only registers an app in Volume Mixer after it starts audio playback). "
                "Play a track first or adjust the app's in-app Volume slider via click_ui_element({'name': 'Volume', 'adjust': ...}) — do NOT mute."
            ),
        }
    return {"ok": False, "error": f"No open audio session matched '{target}'.", "available_apps": avail}


def _summarize_sessions(sessions: list[dict[str, Any]], include_inactive: bool = False) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for s in sessions:
        if s["is_system"]:
            continue
        if not include_inactive and not s["active"] and s["volume_pct"] == 100 and not s["muted"] and not s["window_titles"]:
            pass
        k = (s["exe"] or s["app"]).lower()
        cur = grouped.get(k)
        if cur is None:
            grouped[k] = {
                "app": s["app"],
                "exe": s["exe"],
                "volume_pct": s["volume_pct"],
                "muted": s["muted"],
                "active": s["active"],
                "sessions_count": 1,
            }
        else:
            cur["active"] = cur["active"] or s["active"]
            cur["sessions_count"] += 1
            if s["active"]:
                cur["volume_pct"] = s["volume_pct"]
                cur["muted"] = s["muted"]
    items = list(grouped.values())
    items.sort(key=lambda it: (0 if it["active"] else 1, it["app"].lower()))
    return items


def run_app_audio(args: dict[str, Any] | None) -> dict[str, Any]:
    """Execute per-app audio control ('list', 'set', 'up', 'down', 'mute', 'unmute', 'toggle_mute', 'duck_others')."""
    if os.name != "nt":
        return {"ok": False, "error": "Per-app audio mixer is only supported on Windows."}

    raw = args if isinstance(args, dict) else {}
    action = str(raw.get("action") or "").strip().lower()
    target = str(raw.get("app") or raw.get("target") or "").strip()
    val_raw = raw.get("value")
    duck_raw = raw.get("duck_to")

    if not action:
        action = "set" if (val_raw is not None and target) else "list"

    def _run(sessions: list[dict[str, Any]]) -> dict[str, Any]:
        avail = _summarize_sessions(sessions, include_inactive=True)
        if action in ("list", "get", "status") and not target:
            return {"ok": True, "action": "list", "apps": avail, "count": len(avail)}

        if action == "duck_others":
            try:
                duck_pct = max(0, min(100, int(duck_raw if duck_raw is not None else 20)))
            except (TypeError, ValueError):
                duck_pct = 20
            scored = [(s, _match_score(target, s)) for s in sessions] if target else []
            keep_pids = {s["pid"] for s, sc in scored if sc > 0 and not s["is_system"]}
            keep_exes = {(s["exe"] or "").lower() for s, sc in scored if sc > 0 and not s["is_system"] and s["exe"]}
            if target and not keep_pids:
                return _missing_session_error(target, avail)
            lowered_apps: list[str] = []
            for s in sessions:
                if s["is_system"]:
                    continue
                is_kept = (s["pid"] in keep_pids) or ((s["exe"] or "").lower() in keep_exes if keep_exes else False)
                vol = s["_vol"]
                if is_kept:
                    if s["muted"]:
                        vol.SetMute(False, None)
                    if val_raw is not None:
                        try:
                            keep_pct = max(0, min(100, int(val_raw)))
                            vol.SetMasterVolume(float(keep_pct) / 100.0, None)
                        except (TypeError, ValueError):
                            pass
                else:
                    if s["active"] or s["volume_pct"] > duck_pct:
                        vol.SetMasterVolume(float(duck_pct) / 100.0, None)
                        if s["app"] not in lowered_apps:
                            lowered_apps.append(s["app"])
            return {
                "ok": True,
                "action": "duck_others",
                "kept_app": target or "",
                "ducked_to_pct": duck_pct,
                "ducked_apps": lowered_apps,
            }

        if not target:
            return {"ok": False, "error": f"Specify which app to {action} (e.g. 'Spotify', 'Chrome', 'Discord').", "available_apps": avail}

        scored = [(s, _match_score(target, s)) for s in sessions]
        best_sc = max((sc for _, sc in scored), default=0)
        if best_sc <= 0:
            return _missing_session_error(target, avail)

        matched = [s for s, sc in scored if sc == best_sc or (best_sc >= 80 and sc >= 80)]
        matched_names = list(dict.fromkeys(s["app"] for s in matched))

        if action in ("get", "status", "list"):
            cur_v = matched[0]["volume_pct"]
            cur_m = all(s["muted"] for s in matched)
            return {"ok": True, "action": "get", "app": matched_names[0], "volume_pct": cur_v, "muted": cur_m}

        new_vols: list[int] = []
        new_mutes: list[bool] = []
        for s in matched:
            vol = s["_vol"]
            cur_pct = s["volume_pct"]
            cur_mute = s["muted"]

            if action == "set":
                try:
                    tgt = max(0, min(100, int(val_raw if val_raw is not None else cur_pct)))
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Volume value must be 0..100."}
                vol.SetMasterVolume(float(tgt) / 100.0, None)
                if tgt > 0 and cur_mute:
                    vol.SetMute(False, None)
                    cur_mute = False
                new_vols.append(tgt)
                new_mutes.append(cur_mute)
            elif action in ("up", "down"):
                try:
                    step = abs(int(val_raw)) if val_raw is not None else 15
                except (TypeError, ValueError):
                    step = 15
                delta = step if action == "up" else -step
                tgt = max(0, min(100, cur_pct + delta))
                vol.SetMasterVolume(float(tgt) / 100.0, None)
                if action == "up" and tgt > 0 and cur_mute:
                    vol.SetMute(False, None)
                    cur_mute = False
                new_vols.append(tgt)
                new_mutes.append(cur_mute)
            elif action == "mute":
                vol.SetMute(True, None)
                new_vols.append(cur_pct)
                new_mutes.append(True)
            elif action == "unmute":
                vol.SetMute(False, None)
                if cur_pct == 0:
                    vol.SetMasterVolume(0.5, None)
                    cur_pct = 50
                new_vols.append(cur_pct)
                new_mutes.append(False)
            elif action == "toggle_mute":
                nxt = not cur_mute
                vol.SetMute(nxt, None)
                new_vols.append(cur_pct)
                new_mutes.append(nxt)
            else:
                return {
                    "ok": False,
                    "error": f"Unknown app_audio action '{action}'. Use 'list', 'set', 'up', 'down', 'mute', 'unmute', 'toggle_mute', or 'duck_others'.",
                }

        return {
            "ok": True,
            "action": action,
            "app": matched_names[0],
            "apps_updated": matched_names,
            "sessions_updated": len(matched),
            "volume_pct": new_vols[0] if new_vols else 0,
            "muted": new_mutes[0] if new_mutes else False,
        }

    try:
        return _with_audio_sessions(_run)
    except Exception as exc:
        return {"ok": False, "error": f"Audio session control failed: {type(exc).__name__}: {exc}"}
