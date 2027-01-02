"""Offline command router ([CHAT] fast parser) + optional zero-download Windows System.Speech bridge."""

from __future__ import annotations

import base64
import difflib
import json
import os
import pathlib
import queue
import re
import subprocess
import tarfile
import threading
import time
import urllib.request
from typing import Any, Callable

import numpy as np

import jarvis_config

_URL_OR_WEB_RE = re.compile(
    r"^(?:https?://|www\.)|\b[a-z0-9-]+\.(?:com|in|org|net|io|ai|dev|edu|gov|co)\b",
    re.IGNORECASE,
)
_LOCAL_FILE_EXT_RE = re.compile(
    r"\.(?:pdf|doc|docx|ppt|pptx|xls|xlsx|csv|txt|md|rtf|odt|ods|odp|png|jpg|jpeg|webp|gif|bmp|heic|svg|mp4|mkv|avi|mov|webm|mp3|wav|flac|aac|zip|rar|7z|tar|gz|py|js|ts|java|cpp|c|h|json|yaml|yml|xml|html|sql|exe|msi)\b",
    re.IGNORECASE,
)
_FILE_CUE_RE = re.compile(
    r"\b(?:resume|cv|pdf|doc|docx|ppt|pptx|slides|presentation|excel|xlsx|sheet|spreadsheet|csv|file|files|document|documents|notes|invoice|receipt|bill|report|assignment|letter|certificate|pan|aadhaar|aadhar|passport|license|licence|screenshot|photo|picture|image|pic|recent|latest|newest|downloaded|folder|archive|zip)\b",
    re.IGNORECASE,
)
_ORDINAL_PICK_RE = re.compile(
    r"^(?:[1-8]|first|second|third|fourth|fifth|sixth|seventh|eighth|1st|2nd|3rd|[4-8]th|last)(?:\s+(?:one|file|item|option|match))?$|^(?:number|no\.?|option|choice|item|file|#)\s*([1-8])$",
    re.IGNORECASE,
)
_QUIT_RE = re.compile(r"^(?:quit|exit|terminate|close\s+yourself|shut\s*down\s+jarvis|quit\s+jarvis)$", re.IGNORECASE)
_CLEAN_PHRASE_RE = re.compile(r"^[a-z0-9 ]{2,40}$")
_WORD_NUMS = {
    "zero": 0, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}

_STT_MODEL_DIRNAME = "sherpa-onnx-moonshine-tiny-en-int8"
_STT_VAD_FILENAME = "silero_vad.onnx"
_STT_MOONSHINE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-moonshine-tiny-en-int8.tar.bz2"
_STT_VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
_STT_REQUIRED_FILES = (
    "preprocess.onnx",
    "encode.int8.onnx",
    "uncached_decode.int8.onnx",
    "cached_decode.int8.onnx",
    "tokens.txt",
)


def _parse_num_token(tok: str) -> int | None:
    t = str(tok or "").strip().lower().rstrip("%")
    if t.isdigit():
        return int(t)
    return _WORD_NUMS.get(t)

_COMMON_APPS = (
    "notepad",
    "calculator",
    "paint",
    "spotify",
    "chrome",
    "google chrome",
    "edge",
    "firefox",
    "brave",
    "explorer",
    "file explorer",
    "downloads",
    "documents",
    "settings",
    "task manager",
    "cmd",
    "powershell",
    "terminal",
    "vs code",
    "visual studio code",
    "word",
    "excel",
    "powerpoint",
    "vlc",
    "discord",
    "whatsapp",
    "telegram",
    "obsidian",
)

_MEDIA_APP_WORDS = ("spotify", "chrome", "google chrome", "edge", "firefox", "brave", "discord", "vlc", "whatsapp", "telegram", "teams", "zoom")

_PS_SPEECH_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$cs = @"
using System;
using System.IO;
using System.Globalization;
using System.Speech.Recognition;
using System.Speech.AudioFormat;
using System.Threading;

public sealed class JarvisStdinPcmStream : Stream {
    private readonly Stream _inner;
    private long _pos;
    private volatile bool _eof;
    public JarvisStdinPcmStream(Stream inner) { _inner = inner; }
    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return false; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return long.MaxValue; } }
    public override long Position { get { return _pos; } set { } }
    public override void Flush() { }
    public override long Seek(long offset, SeekOrigin origin) { return _pos; }
    public override void SetLength(long value) { }
    public override void Write(byte[] buffer, int offset, int count) { }
    public override int Read(byte[] buffer, int offset, int count) {
        if (_eof) return 0;
        int total = 0;
        while (total < count) {
            int n = _inner.Read(buffer, offset + total, count - total);
            if (n <= 0) {
                _eof = true;
                break;
            }
            total += n;
            _pos += n;
        }
        return total;
    }
}

public static class JarvisSpeechRunner {
    public static void Run(string[] phrases) {
        var installed = SpeechRecognitionEngine.InstalledRecognizers();
        if (installed == null || installed.Count == 0) {
            Console.Error.WriteLine("No Windows Speech recognizer installed.");
            return;
        }
        CultureInfo ci = new CultureInfo("en-US");
        bool hasEnUs = false;
        foreach (var ri in installed) {
            if (ri.Culture != null && string.Equals(ri.Culture.Name, "en-US", StringComparison.OrdinalIgnoreCase)) {
                hasEnUs = true;
                break;
            }
        }
        if (!hasEnUs && installed[0].Culture != null) {
            ci = installed[0].Culture;
        }
        var eng = new SpeechRecognitionEngine(ci);
        var choices = new Choices(phrases);
        var gbDirect = new GrammarBuilder(choices);
        gbDirect.Culture = ci;
        eng.LoadGrammar(new Grammar(gbDirect));

        var gbPref = new GrammarBuilder(new Choices(new string[] { "hey jarvis", "jarvis", "ok jarvis" }));
        gbPref.Culture = ci;
        gbPref.Append(choices);
        eng.LoadGrammar(new Grammar(gbPref));

        var fmt = new SpeechAudioFormatInfo(16000, AudioBitsPerSample.Sixteen, AudioChannel.Mono);
        var pcm = new JarvisStdinPcmStream(Console.OpenStandardInput());
        eng.SetInputToAudioStream(pcm, fmt);
        var done = new ManualResetEventSlim(false);
        eng.SpeechRecognized += (s, e) => {
            if (e.Result != null && !string.IsNullOrEmpty(e.Result.Text)) {
                string txt = e.Result.Text.Replace("\\", "\\\\").Replace("\"", "\\\"");
                Console.Out.WriteLine("{\"text\":\"" + txt + "\",\"confidence\":" + e.Result.Confidence.ToString("F3", CultureInfo.InvariantCulture) + "}");
                Console.Out.Flush();
            }
        };
        eng.RecognizeCompleted += (s, e) => {
            if (e.Error != null) {
                Console.Error.WriteLine("Recognize error: " + e.Error.Message);
            }
            done.Set();
        };
        eng.RecognizeAsync(RecognizeMode.Multiple);
        done.Wait();
        eng.Dispose();
    }
}
"@
Add-Type -TypeDefinition $cs -ReferencedAssemblies System.Speech
$phrasesRaw = [Environment]::GetEnvironmentVariable('JARVIS_OFFLINE_GRAMMAR')
$phrases = @()
if ($phrasesRaw) {
    $phrases = ($phrasesRaw -split '\|') | Where-Object { $_ -and $_.Trim().Length -ge 2 } | Select-Object -Unique
}
if (-not $phrases -or $phrases.Count -eq 0) {
    $phrases = @('turn on wifi', 'turn off wifi', 'turn on bluetooth', 'turn off bluetooth', 'volume up', 'volume down', 'mute', 'unmute', 'pause', 'play', 'open notepad', 'lock pc', 'quit jarvis')
}
[JarvisSpeechRunner]::Run([string[]]$phrases)
"""


def is_offline_voice_enabled() -> bool:
    """Return True unless OFFLINE_VOICE is explicitly turned off in .env."""
    raw = str(jarvis_config.get_env_setting("OFFLINE_VOICE", "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off", "disabled")


def _known_app_names_set() -> set[str]:
    names = {a.lower() for a in _COMMON_APPS}
    names.update({"ms word", "microsoft word", "ms excel", "microsoft excel", "microsoft powerpoint", "ms powerpoint", "power point", "windows explorer", "desktop", "pictures", "videos", "music"})
    return names


def _collect_start_app_names() -> list[str]:
    names: list[str] = list(_known_app_names_set())
    try:
        import jarvis_apps  # noqa: F401
    except Exception:
        pass
    try:
        import sys as _sys
        for mod_name in ("desktop_jarvis", "__main__", "jarvis_apps"):
            mod = _sys.modules.get(mod_name)
            fn = getattr(mod, "_get_start_apps", None) if mod is not None else None
            if callable(fn):
                for nm, _ in (fn() or ()):
                    s = str(nm or "").strip()
                    if s:
                        names.append(s)
                break
    except Exception:
        pass
    return list(dict.fromkeys(names))


def _is_known_local_app(target: str) -> bool:
    t = re.sub(r"\s+(?:app|application)$", "", str(target or "").strip().lower()).strip()
    if not t:
        return False
    return any(nm.lower() == t for nm in _collect_start_app_names())


def _match_voice_app_target(target: str) -> str | None:
    """Return exact or high-similarity known/Start Menu app name for spoken voice, or None for gibberish."""
    t = re.sub(r"\s+(?:app|application)$", "", str(target or "").strip().lower()).strip()
    if not t or len(t) < 2:
        return None
    all_apps = _collect_start_app_names()
    low_map: dict[str, str] = {}
    for nm in all_apps:
        low_map.setdefault(nm.lower(), nm)
    if t in low_map:
        return low_map[t]
    hits = difflib.get_close_matches(t, list(low_map.keys()), n=1, cutoff=0.78)
    return low_map[hits[0]] if hits else None


def _normalize_transcript(raw_text: str) -> str:
    txt = " ".join(str(raw_text or "").strip().split())
    if not txt:
        return ""
    # Normalize spaced acronyms / compound app names often output by neural STT
    txt = re.sub(r"\bp\.?\s*d\.?\s*f\.?(?=\b|\s|$)", "pdf", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bp\.?\s*p\.?\s*t\.?\s*x?\b", lambda m: "pptx" if "x" in m.group(0).lower() else "ppt", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bc\.?\s*v\.?(?=\b|\s|$)", "cv", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bv\.?\s*s\.?\s*code\b", "vs code", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bpower\s+point\b", "powerpoint", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\bwi\s*-\s*fi\b", "wifi", txt, flags=re.IGNORECASE)
    # Remove stray sentence commas without disturbing dots inside filenames/URLs
    txt = txt.replace(",", " ")
    return " ".join(txt.split())


def _clean_cmd(raw_text: str) -> str:
    txt = _normalize_transcript(raw_text)
    txt = re.sub(r"^(?:hey\s+|ok(?:ay)?\s+|please\s+)?jarvis[,:\s]+", "", txt, flags=re.IGNORECASE).strip()
    prev = None
    while prev != txt:
        prev = txt
        txt = re.sub(
            r"^(?:ok|okay|alright|hey|hi|hello|so|now|well|um+|uh+|ah+|please|just|actually|wait|listen|can\s+you|could\s+you|would\s+you)\b[,\s]*",
            "",
            txt,
            flags=re.IGNORECASE,
        ).strip()
    return txt.rstrip(".!?")


def _parse_offline_with_clauses(raw_text: str, *, allow_trailing_clause: bool = False) -> tuple[str, dict[str, Any], str] | None:
    """Parse full command, or fallback to trailing sentence/clause on noisy spoken segments."""
    direct = parse_offline_command(raw_text)
    if direct is not None or not allow_trailing_clause:
        return direct
    norm = _normalize_transcript(raw_text)
    # Split multi-sentence chunks (e.g. 'Yeah roughly. So these are common. Open PowerPoint')
    parts = [p.strip() for p in re.split(r"[.!?;]+", norm) if p.strip()]
    for part in reversed(parts):
        cand = parse_offline_command(part)
        if cand is not None:
            return cand
    # Also check trailing command clause after comma/transition words when ambient talk precedes command
    m_tail = re.search(
        r"\b((?:open|launch|start|close|focus|turn\s+(?:on|off)|switch\s+(?:on|off)|mute|unmute|pause|play|resume|volume\s+(?:up|down)|brightness\s+(?:up|down|to)|lock\s+(?:my\s+)?pc|quit\s+jarvis)\b.+)$",
        norm,
        flags=re.IGNORECASE,
    )
    if m_tail:
        return parse_offline_command(m_tail.group(1))
    return None


def parse_offline_command(raw_text: str) -> tuple[str, dict[str, Any], str] | None:
    """Parse a basic local command into (tool_name, args_dict, friendly_label), or None if online-only."""
    cmd = _clean_cmd(raw_text)
    if not cmd:
        return None
    low = cmd.lower()

    if _QUIT_RE.match(low):
        return "quit_jarvis", {}, "Closing Jarvis."

    if "recent" in low or "hologram" in low or "latest" in low:
        from hologram_view import parse_recent_hologram_intent
        browse = parse_recent_hologram_intent(low, allow_nav=True)
        if browse:
            return "hologram_files", browse, "Jarvis files"

    if _ORDINAL_PICK_RE.match(low):
        return "find_disk_files", {"query": low, "open_first": True}, f"Opening choice {low}"

    # 1. Radios & OS System Controls
    m_wifi = re.match(r"^(?:turn\s+|switch\s+)?(on|off|enable|disable|toggle)\s+(?:the\s+)?(?:wi-?fi|wifi)$|^(?:wi-?fi|wifi)\s+(on|off|enable|disable|toggle|status)$", low)
    if m_wifi:
        act = (m_wifi.group(1) or m_wifi.group(2) or "toggle").lower()
        mode = "on" if act in ("on", "enable") else ("off" if act in ("off", "disable") else act)
        return "system_control", {"action": "wifi", "mode": mode}, f"Wi-Fi {mode}"

    m_bt = re.match(r"^(?:turn\s+|switch\s+)?(on|off|enable|disable|toggle)\s+(?:the\s+)?bluetooth$|^bluetooth\s+(on|off|enable|disable|toggle|status)$", low)
    if m_bt:
        act = (m_bt.group(1) or m_bt.group(2) or "toggle").lower()
        mode = "on" if act in ("on", "enable") else ("off" if act in ("off", "disable") else act)
        return "system_control", {"action": "bluetooth", "mode": mode}, f"Bluetooth {mode}"

    m_dark = re.match(r"^(?:turn\s+|switch\s+)?(on|off|enable|disable|toggle)\s+(?:the\s+)?(dark|light)\s+mode$|^(dark|light)\s+mode\s+(on|off|enable|disable|toggle)$", low)
    if m_dark:
        if m_dark.group(1):
            act, kind = m_dark.group(1).lower(), m_dark.group(2).lower()
        else:
            kind, act = m_dark.group(3).lower(), m_dark.group(4).lower()
        if act == "toggle":
            mode = "toggle"
        else:
            want_on = act in ("on", "enable")
            mode = ("on" if want_on else "off") if kind == "dark" else ("off" if want_on else "on")
        return "system_control", {"action": "dark_mode", "mode": mode}, f"Dark mode {mode}"

    m_br_set = re.search(r"\b(?:set|change|put)?\s*(?:screen\s+)?brightness\s+(?:to\s+)?(\d{1,3}|zero|ten|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)\s*%?$", low)
    if m_br_set:
        parsed_v = _parse_num_token(m_br_set.group(1))
        if parsed_v is not None:
            val = max(0, min(100, parsed_v))
            return "system_control", {"action": "brightness", "mode": "set", "value": val}, f"Brightness {val}%"
    if re.search(r"\bbrightness\b", low):
        if any(w in low for w in ("up", "increase", "higher", "raise", "more")):
            return "system_control", {"action": "brightness", "mode": "up"}, "Brightness up"
        if any(w in low for w in ("down", "decrease", "lower", "dim", "less")):
            return "system_control", {"action": "brightness", "mode": "down"}, "Brightness down"
        if "max" in low or "full" in low:
            return "system_control", {"action": "brightness", "mode": "set", "value": 100}, "Brightness 100%"
        if "min" in low:
            return "system_control", {"action": "brightness", "mode": "set", "value": 10}, "Brightness 10%"
        return "system_control", {"action": "brightness", "mode": "get"}, "Checking brightness"

    if re.search(r"\b(?:what(?:'s| is)?\s+(?:the\s+)?(?:current\s+)?time(?:\s+is\s+it)?|current\s+time)\b|^time$", low):
        return "__offline_clock__", {"kind": "time"}, "Current time"
    if re.search(r"\b(?:what(?:'s| is)?\s+(?:today'?s?\s+|the\s+)?date|today'?s?\s+date)\b|^date$", low):
        return "__offline_clock__", {"kind": "date"}, "Today's date"

    if re.search(r"\bbattery\b", low):
        return "system_control", {"action": "battery"}, "Battery check"
    if re.search(r"\b(?:cpu|ram|memory\s+usage)\b", low):
        return "system_control", {"action": "cpu_ram"}, "CPU & RAM check"
    if re.match(r"^(?:get\s+)?system\s+status$", low):
        return "system_control", {"action": "get_status"}, "System status"
    if re.match(r"^lock\s+(?:my\s+|the\s+)?(?:pc|laptop|computer|screen)$", low):
        return "system_control", {"action": "lock_pc"}, "Locking PC"
    m_shot = re.match(r"^(?:take\s+(?:a\s+)?)?screenshot(?:\s+(?:to|in)\s+([a-z]+))?$", low)
    if m_shot:
        fld = m_shot.group(1) or "Pictures"
        return "system_control", {"action": "screenshot", "folder": fld}, "Screenshot saved"

    # 2. Per-App Audio Mixer & System Volume / Media
    m_duck = re.match(r"^duck\s+(?:other\s+apps\s+)?(?:for\s+)?(.+)$", low)
    if m_duck:
        app_t = m_duck.group(1).strip()
        return "app_audio", {"action": "duck_others", "app": app_t}, f"Ducking others for {app_t}"

    m_app_mute = re.match(r"^(unmute|mute|toggle\s+mute)\s+(.+)$", low)
    if m_app_mute:
        op, target = m_app_mute.group(1).strip(), m_app_mute.group(2).strip()
        if target in ("volume", "sound", "audio", "pc", "system", "laptop"):
            return "press_hotkey", {"keys": ["volumemute"]}, "Toggled mute"
        act_m = "unmute" if op == "unmute" else ("toggle_mute" if "toggle" in op else "mute")
        return "app_audio", {"action": act_m, "app": target}, f"{act_m.title()} {target}"

    m_app_vol = re.match(r"^(?:set|change)?\s*(.+?)\s+volume\s+(?:to\s+)?(\d{1,3})\s*%?$", low)
    if m_app_vol:
        app_t, val = m_app_vol.group(1).strip(), max(0, min(100, int(m_app_vol.group(2))))
        if app_t in ("system", "pc", "master", "my", "the"):
            return None
        return "app_audio", {"action": "set", "app": app_t, "value": val}, f"{app_t} volume {val}%"

    m_app_step = re.match(r"^(increase|raise|up|decrease|lower|down)\s+(.+?)\s+volume$", low)
    if m_app_step:
        dir_w, app_t = m_app_step.group(1), m_app_step.group(2).strip()
        if app_t not in ("the", "system", "pc", "master", "my"):
            act_s = "up" if dir_w in ("increase", "raise", "up") else "down"
            return "app_audio", {"action": act_s, "app": app_t}, f"{app_t} volume {act_s}"

    if re.match(r"^(?:list|show)\s+audio\s+apps$", low):
        return "app_audio", {"action": "list"}, "Listing audio sessions"

    if re.match(r"^(?:volume\s+up|increase\s+(?:the\s+)?volume|raise\s+(?:the\s+)?volume|louder)$", low):
        return "press_hotkey", {"keys": ["volumeup"], "repeat": 4}, "Volume up"
    if re.match(r"^(?:volume\s+down|decrease\s+(?:the\s+)?volume|lower\s+(?:the\s+)?volume|quieter)$", low):
        return "press_hotkey", {"keys": ["volumedown"], "repeat": 4}, "Volume down"
    if low in ("mute", "unmute", "mute volume", "unmute volume", "mute sound"):
        return "press_hotkey", {"keys": ["volumemute"]}, "Toggled mute"
    if low in ("pause", "pause song", "pause music", "pause video", "play", "resume", "play pause", "play music", "play song"):
        return "press_hotkey", {"keys": ["playpause"]}, "Toggled playback"
    if low in ("next", "next song", "next track", "skip song"):
        return "press_hotkey", {"keys": ["nexttrack"]}, "Next track"
    if low in ("previous", "previous song", "previous track", "prev track"):
        return "press_hotkey", {"keys": ["prevtrack"]}, "Previous track"

    # 3. Local Memory Graph (remember / recall / list / forget cleanly offline)
    if re.match(r"^(?:remember(?:\s+that)?|save\s+to\s+memory)\s+(.+)$", low):
        return "memory_vault", {"action": "save", "text": cmd}, "Memory saved"
    if re.search(r"\b(?:who\s+owes\s+me|what\s+do\s+you\s+remember|when\s+is\s+my\s+.+\s+due|upcoming\s+due)\b", low):
        return "memory_vault", {"action": "recall", "query": cmd}, "Memory recalled"
    if re.match(r"^(?:list|show)\s+(?:all\s+)?(?:my\s+)?memor(?:y|ies)$", low):
        return "memory_vault", {"action": "list"}, "Memories listed"
    m_fg = re.match(r"^forget\s+(?:my\s+|about\s+)?(.+)$", low)
    if m_fg and "all" not in low:
        return "memory_vault", {"action": "forget", "query": m_fg.group(1).strip()}, "Memory removed"

    # 4. Offline Disk Search, Downloads Preview & Smart Snip
    if re.match(r"^(?:preview\s+)?(?:clean\s*up|organize)\s+downloads$", low):
        return "organize_downloads", {"action": "preview"}, "Downloads preview"
    m_find = re.match(r"^(?:find|locate)\s+(?:my\s+)?(.+)$", low)
    if m_find:
        return "find_disk_files", {"query": m_find.group(1).strip(), "open_first": False}, "Disk search"
    if low in ("crop window", "snip window", "take snip", "crop popup", "snip popup"):
        mode_s = "popup" if "popup" in low else "window"
        return "smart_snip", {"mode": mode_s, "copy_clipboard": True}, f"Snipped {mode_s}"

    # 5. Offline Screen Recall (local OCR buffer)
    if re.search(r"\b(?:what\s+(?:was\s+on\s+my\s+screen|did\s+i\s+see))\b", low):
        return "recall_screen_history", {"query": cmd, "reopen": False}, "Screen recall"

    # 6. Apps & Windows (open / focus / close)
    m_foc = re.match(r"^(?:focus|switch\s+to|bring\s+up)\s+(.+)$", low)
    if m_foc:
        t = re.sub(r"\s+(?:window|app)$", "", m_foc.group(1).strip())
        return "focus_window", {"title": t}, f"Focused {t}"

    m_cls = re.match(r"^(?:close|shut\s+down)\s+(.+)$", low)
    if m_cls:
        t = re.sub(r"\s+(?:window|app)$", "", m_cls.group(1).strip())
        if t not in ("tab", "this tab", "active tab"):
            return "close_window", {"title": t}, f"Closed {t}"

    m_op = re.match(r"^(?:open|launch|start)\s+(.+)$", low)
    if m_op:
        raw_tgt = cmd.split(None, 1)[1].strip()
        tgt_low = raw_tgt.lower()
        if _ORDINAL_PICK_RE.match(tgt_low):
            return "find_disk_files", {"query": tgt_low, "open_first": True}, f"Opening choice {tgt_low}"
        if _URL_OR_WEB_RE.search(raw_tgt) and not _LOCAL_FILE_EXT_RE.search(raw_tgt):
            return "__offline_web__", {"target": raw_tgt}, raw_tgt
        looks_like_path_or_ext = bool(re.match(r"^[a-z]:[\\/]|^\\\\", raw_tgt, re.I) or _LOCAL_FILE_EXT_RE.search(raw_tgt))
        is_exact_known_app = (tgt_low in _known_app_names_set())
        if looks_like_path_or_ext or (not is_exact_known_app and _FILE_CUE_RE.search(tgt_low)):
            q_f = re.sub(r"^(?:my|the)\s+", "", raw_tgt, flags=re.IGNORECASE).strip()
            return "find_disk_files", {"query": q_f, "open_first": True}, f"Opening {q_f}"
        return "open_app", {"name": raw_tgt}, f"Opened {raw_tgt}"

    return None


def _format_offline_result(tool_name: str, args: dict[str, Any], label: str, res: dict[str, Any]) -> str:
    if not isinstance(res, dict) or not res.get("ok"):
        err = str((res or {}).get("error") or f"Could not run {label}.")
        return f"[OFFLINE] {err}"

    if tool_name == "system_control":
        act = args.get("action")
        if act == "battery":
            pct = res.get("percent")
            plug = "Plugged in" if res.get("plugged_in") else "On battery"
            return f"[OFFLINE] Battery {pct}% ({plug})."
        if act == "cpu_ram":
            return f"[OFFLINE] CPU {res.get('cpu_percent')}% · RAM {res.get('ram_used_gb')}/{res.get('ram_total_gb')} GB ({res.get('ram_percent')}%)."
        if act == "brightness":
            return f"[OFFLINE] Brightness {res.get('percent')}%."
        if act in ("wifi", "bluetooth"):
            lbl_r = "Wi-Fi" if act == "wifi" else "Bluetooth"
            return f"[OFFLINE] {lbl_r} -> {res.get('state') or args.get('mode')}."
        if act == "dark_mode":
            return f"[OFFLINE] Dark mode -> {res.get('state') or args.get('mode')}."
        if act == "screenshot":
            return f"[OFFLINE] Screenshot saved: {os.path.basename(str(res.get('path') or 'screenshot.png'))}."

    if tool_name == "memory_vault":
        act = res.get("action")
        if act == "recall":
            matches = res.get("matches") or []
            if not matches:
                return "[OFFLINE] No matching saved memories found."
            return "[OFFLINE] " + "; ".join(str(m.get("fact") or "") for m in matches[:2])
        if act == "list":
            mems = res.get("memories") or []
            if not mems:
                return "[OFFLINE] No saved memories yet."
            return f"[OFFLINE] {len(mems)} saved memories (top: {mems[0].get('fact')})."
        if act == "save":
            return f"[OFFLINE] Saved {res.get('saved_count', 1)} item(s) to memory."

    if tool_name in ("find_disk_files", "open_app"):
        if res.get("ambiguous") and res.get("matches"):
            hits = res["matches"]
            names = ", ".join(f"[{h.get('choice', i + 1)}] {h.get('name') or ''}" for i, h in enumerate(hits[:3]))
            return f"[OFFLINE] Multiple matches ({names}) — click one or say 'open 1'."
        opened_val = res.get("opened")
        file_meta = res.get("file") if isinstance(res.get("file"), dict) else None
        if opened_val or file_meta:
            name_str = opened_val if isinstance(opened_val, str) and opened_val.strip() else ""
            disp_nm = str((file_meta or {}).get("name") or name_str or args.get("name") or label)
            if disp_nm.lower().startswith("opened "):
                return f"[OFFLINE] {disp_nm[0].upper()}{disp_nm[1:]}."
            return f"[OFFLINE] Opened {disp_nm}."
        if tool_name == "find_disk_files":
            hits = res.get("matches") or []
            if not hits:
                return "[OFFLINE] No matching disk files found."
            names = ", ".join(str(h.get("name") or "") for h in hits[:3])
            return f"[OFFLINE] Found: {names}"

    return f"[OFFLINE] {label}."


def _resolve_non_app_disk_target(
    tool_name: str,
    args: dict[str, Any],
    label: str,
) -> tuple[str, dict[str, Any], str]:
    """If 'open <X>' isn't a known app and disk index has a match, route cleanly to find_disk_files."""
    if tool_name != "open_app":
        return tool_name, args, label
    raw_tgt = str(args.get("name") or "").strip()
    if not raw_tgt or _is_known_local_app(raw_tgt):
        return tool_name, args, label
    try:
        import disk_assistant
        q_f = re.sub(r"^(?:my|the)\s+", "", raw_tgt, flags=re.IGNORECASE).strip()
        hits = disk_assistant.search_files(query=q_f, limit=2, allow_semantic=False)
        if hits:
            return "find_disk_files", {"query": q_f, "open_first": True}, f"Opening {q_f}"
    except Exception:
        pass
    return tool_name, args, label


def handle_offline_command(
    raw_text: str,
    *,
    run_tool_fn: Callable[[str, dict[str, Any]], tuple[dict[str, Any], str | None]],
    status_cb: Callable[..., None] | None = None,
    from_voice: bool = False,
) -> dict[str, Any]:
    """Parse and run a local offline command without internet, showing status cleanly."""
    parsed = _parse_offline_with_clauses(raw_text, allow_trailing_clause=from_voice)
    if parsed is None:
        msg = "[OFFLINE] Internet needed for complex/web requests — try open/close app, Wi-Fi, Bluetooth, brightness, volume, or saved memories."
        if callable(status_cb) and not from_voice:
            status_cb(msg, persist=False)
        return {"ok": False, "offline": True, "unsupported_offline": True, "message": msg}

    tool_name, args, label = _resolve_non_app_disk_target(*parsed)
    if from_voice and tool_name == "open_app":
        raw_app_t = str(args.get("name") or "").strip()
        matched_app = _match_voice_app_target(raw_app_t)
        if matched_app is None:
            msg = f"[OFFLINE VOICE] Ignored unrecognized target '{raw_app_t}'."
            print(msg, flush=True)
            return {"ok": False, "offline": True, "ignored_voice_noise": True, "message": msg}
        if matched_app.lower() != raw_app_t.lower():
            args = {**args, "name": matched_app}
            label = f"Opened {matched_app}"
    if tool_name == "__offline_web__":
        msg = f"[OFFLINE] Cannot open website '{args.get('target')}' while internet is disconnected."
        if callable(status_cb):
            status_cb(msg, persist=False)
        return {"ok": False, "offline": True, "unsupported_offline": True, "message": msg}

    if tool_name == "__offline_clock__":
        import datetime as _dt
        now_dt = _dt.datetime.now()
        msg = (
            f"[OFFLINE] Time is {now_dt.strftime('%I:%M %p').lstrip('0')}."
            if args.get("kind") == "time"
            else f"[OFFLINE] Today is {now_dt.strftime('%A, %B %d, %Y')}."
        )
        print(msg, flush=True)
        if callable(status_cb):
            status_cb(msg, persist=False)
        return {"ok": True, "offline": True, "tool": tool_name, "result": {"ok": True}, "message": msg}

    try:
        res, _ = run_tool_fn(tool_name, args)
    except Exception as exc:
        msg = f"[OFFLINE] Failed {label}: {exc}"
        if callable(status_cb):
            status_cb(msg, persist=False)
        return {"ok": False, "offline": True, "error": str(exc), "message": msg}

    msg = _format_offline_result(tool_name, args, label, res)
    print(msg, flush=True)
    if callable(status_cb):
        status_cb(msg, persist=False)
    return {"ok": bool(res.get("ok")), "offline": True, "tool": tool_name, "result": res, "message": msg}


def build_offline_voice_phrases(app_names: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Build a bounded English command list for System.Speech GrammarBuilder."""
    phrases: list[str] = [
        "show my recent files", "show recent downloads", "open hologram view", "close hologram",
        "turn on wifi",
        "turn off wifi",
        "turn on bluetooth",
        "turn off bluetooth",
        "dark mode on",
        "dark mode off",
        "increase brightness",
        "decrease brightness",
        "brightness fifty",
        "check battery",
        "check cpu and ram",
        "what time is it",
        "what is the date",
        "wifi status",
        "bluetooth status",
        "lock pc",
        "lock my pc",
        "take a screenshot",
        "volume up",
        "volume down",
        "mute",
        "unmute",
        "pause",
        "play",
        "resume",
        "next track",
        "previous track",
        "who owes me money",
        "quit jarvis",
    ]
    for pct in (10, 20, 30, 40, 50, 60, 70, 80, 90, 100):
        phrases.append(f"set brightness to {pct}")
    for app_m in _MEDIA_APP_WORDS:
        phrases.append(f"mute {app_m}")
        phrases.append(f"unmute {app_m}")

    seen_apps: set[str] = set()
    cand_apps: list[str] = list(_COMMON_APPS)
    for a in app_names:
        norm = re.sub(r"[^a-z0-9 ]+", " ", str(a or "").lower()).strip()
        norm = " ".join(norm.split())
        if _CLEAN_PHRASE_RE.match(norm) and re.search(r"[a-z]{2}", norm) and norm not in seen_apps:
            seen_apps.add(norm)
            cand_apps.append(norm)
        if len(cand_apps) >= 75:
            break

    for app_nm in dict.fromkeys(cand_apps):
        phrases.append(f"open {app_nm}")
        phrases.append(f"close {app_nm}")
        phrases.append(f"focus {app_nm}")
    return list(dict.fromkeys(phrases))


def _get_stt_dir() -> pathlib.Path:
    return jarvis_config.get_user_config_dir() / "models" / "stt"


def _stt_model_paths() -> tuple[pathlib.Path, pathlib.Path] | None:
    """Return (moonshine_dir, silero_vad_path) when local ONNX speech models exist on disk."""
    base = _get_stt_dir()
    ms_dir = base / _STT_MODEL_DIRNAME
    vad_path = base / _STT_VAD_FILENAME
    if not vad_path.is_file() or not ms_dir.is_dir():
        return None
    if not all((ms_dir / fn).is_file() for fn in _STT_REQUIRED_FILES):
        return None
    return ms_dir, vad_path


def ensure_offline_stt_models(*, allow_download: bool = True) -> tuple[pathlib.Path, pathlib.Path] | None:
    """Locate (or download once while online) Silero VAD + Moonshine Tiny ONNX models into AppData."""
    found = _stt_model_paths()
    if found is not None or not allow_download:
        return found
    base = _get_stt_dir()
    base.mkdir(parents=True, exist_ok=True)
    vad_path = base / _STT_VAD_FILENAME
    ms_dir = base / _STT_MODEL_DIRNAME
    try:
        if not vad_path.is_file():
            tmp_vad = base / (_STT_VAD_FILENAME + ".part")
            urllib.request.urlretrieve(_STT_VAD_URL, tmp_vad)
            os.replace(tmp_vad, vad_path)
        if not ms_dir.is_dir() or not all((ms_dir / fn).is_file() for fn in _STT_REQUIRED_FILES):
            tmp_tar = base / "moonshine_tiny.tar.bz2.part"
            urllib.request.urlretrieve(_STT_MOONSHINE_URL, tmp_tar)
            with tarfile.open(tmp_tar, "r:bz2") as tf:
                tf.extractall(base)
            try:
                tmp_tar.unlink()
            except OSError:
                pass
    except Exception:
        return None
    return _stt_model_paths()


class OfflineVoiceBridge:
    """Offline voice command bridge: uses local sherpa-onnx Moonshine+VAD when installed, else Windows System.Speech."""

    def __init__(
        self,
        *,
        on_command: Callable[[str], None],
        app_names_fn: Callable[[], list[str]] | None = None,
        min_confidence: float = 0.65,
    ):
        self._on_command = on_command
        self._app_names_fn = app_names_fn
        self._min_confidence = float(min_confidence)
        self._proc: subprocess.Popen[bytes] | None = None
        self._pcm_q: queue.Queue[bytes | None] = queue.Queue(maxsize=220)
        self._stop_evt = threading.Event()
        self._last_cmd: tuple[str, float] = ("", 0.0)
        self._threads: list[threading.Thread] = []
        self.backend: str = "none"

    def start(self) -> bool:
        if self._proc is not None or self._threads:
            return False
        self._stop_evt.clear()
        if self._start_sherpa():
            return True
        if os.name == "nt" and self._start_sapi():
            return True
        return False

    def _start_sherpa(self) -> bool:
        paths = _stt_model_paths()
        if paths is None:
            return False
        try:
            import sherpa_onnx  # noqa: F401
        except Exception:
            return False
        self.backend = "sherpa"
        t_s = threading.Thread(target=self._sherpa_loop, args=(paths[0], paths[1]), daemon=True)
        self._threads = [t_s]
        t_s.start()
        return True

    def _emit_recognized_text(self, raw_txt: str) -> None:
        txt = _clean_cmd(raw_txt)
        if not txt or len(txt) < 2:
            return
        now = time.monotonic()
        if self._last_cmd[0] == txt.lower() and (now - self._last_cmd[1]) < 1.2:
            return
        self._last_cmd = (txt.lower(), now)
        try:
            self._on_command(txt)
        except Exception:
            pass

    def _sherpa_loop(self, ms_dir: pathlib.Path, vad_path: pathlib.Path) -> None:
        try:
            import sherpa_onnx

            rec = sherpa_onnx.OfflineRecognizer.from_moonshine(
                preprocessor=str(ms_dir / "preprocess.onnx"),
                encoder=str(ms_dir / "encode.int8.onnx"),
                uncached_decoder=str(ms_dir / "uncached_decode.int8.onnx"),
                cached_decoder=str(ms_dir / "cached_decode.int8.onnx"),
                tokens=str(ms_dir / "tokens.txt"),
                num_threads=2,
            )
            vc = sherpa_onnx.VadModelConfig()
            vc.silero_vad.model = str(vad_path)
            vc.silero_vad.threshold = 0.58
            vc.silero_vad.min_silence_duration = 0.38
            vc.silero_vad.min_speech_duration = 0.25
            vc.silero_vad.max_speech_duration = 8.0
            vc.sample_rate = 16000
            vad = sherpa_onnx.VoiceActivityDetector(vc, buffer_size_in_seconds=30)
            win = int(vc.silero_vad.window_size or 512)
            print("[OFFLINE VOICE] Neural STT ready (Moonshine Tiny ONNX).", flush=True)
        except Exception as exc:
            print(f"[OFFLINE VOICE] Sherpa-ONNX init failed: {exc}", flush=True)
            return

        def _decode_ready_segments() -> None:
            while not vad.empty():
                # Must copy samples BEFORE vad.pop() releases the C++ speech segment buffer.
                samples = np.asarray(vad.front.samples, dtype=np.float32).copy()
                vad.pop()
                if len(samples) < 3200:
                    continue
                rms = float(np.sqrt(np.mean(samples * samples)))
                if rms < 0.012:
                    continue
                st = rec.create_stream()
                st.accept_waveform(16000, samples)
                rec.decode_stream(st)
                self._emit_recognized_text(st.result.text)

        ring = np.empty(0, dtype=np.float32)
        last_audio_t = time.monotonic()
        flushed_idle = True
        while not self._stop_evt.is_set():
            try:
                item = self._pcm_q.get(timeout=0.15)
            except queue.Empty:
                if not flushed_idle and (time.monotonic() - last_audio_t) >= 0.75:
                    if len(ring) > 0:
                        pad = np.zeros(max(0, win - len(ring)), dtype=np.float32)
                        vad.accept_waveform(np.concatenate([ring, pad]))
                        ring = np.empty(0, dtype=np.float32)
                    vad.flush()
                    _decode_ready_segments()
                    flushed_idle = True
                continue
            if item is None:
                break
            if len(item) < 2:
                continue
            n_even = len(item) - (len(item) & 1)
            f32 = np.frombuffer(item[:n_even], dtype=np.int16).astype(np.float32) / 32768.0
            ring = np.concatenate([ring, f32]) if len(ring) else f32
            last_audio_t = time.monotonic()
            flushed_idle = False
            while len(ring) >= win:
                vad.accept_waveform(ring[:win])
                ring = ring[win:]
                _decode_ready_segments()

        if len(ring) > 0:
            pad = np.zeros(max(0, win - len(ring)), dtype=np.float32)
            vad.accept_waveform(np.concatenate([ring, pad]))
        vad.flush()
        _decode_ready_segments()

    def _start_sapi(self) -> bool:
        apps: list[str] = []
        if callable(self._app_names_fn):
            try:
                apps = list(self._app_names_fn() or [])
            except Exception:
                apps = []
        phrases = build_offline_voice_phrases(apps)
        env = os.environ.copy()
        env["JARVIS_OFFLINE_GRAMMAR"] = "|".join(phrases[:320])
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        enc_ps = base64.b64encode(_PS_SPEECH_SCRIPT.encode("utf-16-le")).decode("ascii")
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc_ps],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=flags,
            )
        except Exception:
            self._proc = None
            return False

        self.backend = "sapi"
        t_w = threading.Thread(target=self._writer_loop, daemon=True)
        t_r = threading.Thread(target=self._reader_loop, daemon=True)
        t_e = threading.Thread(target=self._stderr_loop, daemon=True)
        self._threads = [t_w, t_r, t_e]
        t_w.start()
        t_r.start()
        t_e.start()
        return True

    def _stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        in_clixml = False
        try:
            for raw_ln in iter(proc.stderr.readline, b""):
                if self._stop_evt.is_set():
                    break
                ln = raw_ln.decode("utf-8", errors="replace").strip()
                if not ln:
                    continue
                if ln.startswith("#< CLIXML"):
                    in_clixml = True
                    continue
                if in_clixml:
                    if ln.endswith("</Objs>"):
                        in_clixml = False
                    continue
                print(f"[OFFLINE VOICE] {ln}", flush=True)
        except Exception:
            pass

    def feed_pcm(self, chunk: bytes) -> None:
        if self._stop_evt.is_set() or self.backend == "none" or not chunk:
            return
        try:
            self._pcm_q.put_nowait(chunk)
        except queue.Full:
            pass

    def _writer_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        try:
            while not self._stop_evt.is_set():
                try:
                    item = self._pcm_q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is None:
                    break
                proc.stdin.write(item)
                proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    def _reader_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_ln in iter(proc.stdout.readline, b""):
                if self._stop_evt.is_set():
                    break
                ln = raw_ln.decode("utf-8", errors="replace").strip()
                if not ln.startswith("{"):
                    continue
                try:
                    obj = json.loads(ln)
                except Exception:
                    continue
                txt = str(obj.get("text") or "").strip()
                conf = float(obj.get("confidence") or 0.0)
                if not txt or conf < self._min_confidence:
                    continue
                self._emit_recognized_text(txt)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop_evt.set()
        self.backend = "none"
        try:
            self._pcm_q.put_nowait(None)
        except Exception:
            pass
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.6)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.5)
                except Exception:
                    pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            try:
                if proc.stderr:
                    proc.stderr.close()
            except Exception:
                pass
        for t in self._threads:
            t.join(timeout=1.5)
        self._threads = []
