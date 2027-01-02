"""Opt-in live .env Groq fallback router for fast JSON planning and helper calls."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

import jarvis_config

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

DEFAULT_GROQ_FAST_MODEL = "llama-3.1-8b-instant"
DEFAULT_GROQ_FAST_FALLBACK = "llama-3.3-70b-versatile"
DEFAULT_GROQ_VISION_MODEL = "qwen/qwen3.8-27b"

_VALID_MODES = frozenset({"gemini", "groq", "auto"})
_PLACEHOLDER_PREFIXES = ("PASTE_YOUR_", "YOUR_GROQ_", "<")

_ROUTER_LOCK = threading.Lock()
_ENV_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, str]]] = {}
_GROQ_KEY_LATENCY: dict[str, float] = {}
_GROQ_BAD_UNTIL: dict[tuple[str, str], float] = {}
_TLS = threading.local()


def _key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def _clean_secret(val: str) -> str:
    v = str(val or "").strip().strip('"').strip("'").strip()
    if not v:
        return ""
    up = v.upper()
    if any(up.startswith(p) for p in _PLACEHOLDER_PREFIXES):
        return ""
    return v


def _read_env_cached(path: pathlib.Path) -> dict[str, str]:
    key = str(path)
    try:
        st = path.stat()
        sig: tuple[int, int] | None = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        sig = None
    with _ROUTER_LOCK:
        cached = _ENV_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    parsed = jarvis_config.read_env_file(path) if sig is not None else {}
    with _ROUTER_LOCK:
        _ENV_CACHE[key] = (sig, parsed)
    return parsed


def _live_env_merged() -> dict[str, str]:
    merged: dict[str, str] = {}
    for env_path in jarvis_config.get_env_search_paths():
        data = _read_env_cached(env_path)
        for k, v in data.items():
            if k not in merged and str(v).strip():
                merged[k] = str(v).strip()
    return merged


def get_live_env(key: str, default: str = "") -> str:
    """Read a setting live from .env (mtime-cached), falling back to os.environ then default."""
    live = _live_env_merged()
    val = live.get(key)
    if val is not None and val.strip():
        return val.strip()
    env_val = os.environ.get(key)
    if env_val is not None and env_val.strip():
        return env_val.strip()
    return default


def _groq_key_sort_key(name: str) -> tuple[int, str]:
    suffix = name.upper()[len("GROQ_API_KEY"):].lstrip("_-")
    if not suffix:
        return (0, "")
    m = re.match(r"^(\d+)", suffix)
    if m:
        return (int(m.group(1)), suffix)
    return (999999, suffix)


def load_groq_keys() -> list[str]:
    """Return unique configured Groq API keys from live .env and os.environ (never logs values)."""
    found: dict[str, str] = {}
    for env_path in jarvis_config.get_env_search_paths():
        for k, v in _read_env_cached(env_path).items():
            if k.upper().startswith("GROQ_API_KEY") and k not in found:
                cleaned = _clean_secret(v)
                if cleaned:
                    found[k] = cleaned
    for k, v in os.environ.items():
        if k.upper().startswith("GROQ_API_KEY") and k not in found:
            cleaned = _clean_secret(v)
            if cleaned:
                found[k] = cleaned
    ordered_names = sorted(found.keys(), key=_groq_key_sort_key)
    keys: list[str] = []
    seen: set[str] = set()
    for name in ordered_names:
        val = found[name]
        if val and val not in seen:
            seen.add(val)
            keys.append(val)
    return keys


def has_groq_key() -> bool:
    return bool(load_groq_keys())


def resolve_provider(default: str = "auto") -> str:
    """Resolve active helper provider: 'auto', 'gemini', or 'groq'."""
    raw = get_live_env("LLM_HELPER_PROVIDER", default).lower()
    if raw in _VALID_MODES:
        return raw
    return default if default in _VALID_MODES else "auto"


def planner_groq_fallback_enabled() -> bool:
    raw = get_live_env("DESKTOP_PLANNER_GROQ_FALLBACK", "1").lower()
    return raw not in ("0", "false", "no", "off")


def resolve_groq_models(*, vision: bool = False) -> list[str]:
    """Resolve ordered Groq model list dynamically from live .env settings."""
    if vision:
        raw = get_live_env("GROQ_VISION_MODEL", DEFAULT_GROQ_VISION_MODEL)
        models = [m.strip() for m in raw.split(",") if m.strip()]
        return models or [DEFAULT_GROQ_VISION_MODEL]
    raw = get_live_env("GROQ_FAST_MODEL", DEFAULT_GROQ_FAST_MODEL)
    models = [m.strip() for m in raw.split(",") if m.strip()]
    if not models:
        models = [DEFAULT_GROQ_FAST_MODEL]
    if (
        len(models) == 1
        and models[0] == DEFAULT_GROQ_FAST_MODEL
        and DEFAULT_GROQ_FAST_FALLBACK not in models
    ):
        models.append(DEFAULT_GROQ_FAST_FALLBACK)
    return models


def extract_json_dict(raw_text: str) -> dict[str, Any] | None:
    """Extract a JSON object cleanly from raw text or fenced markdown output."""
    s = str(raw_text or "").strip()
    if not s:
        return None
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _post_groq_request(payload: dict[str, Any], api_key: str, timeout: float) -> tuple[int, dict[str, Any] | None]:
    """Send POST to Groq Chat Completions using keep-alive requests Session when available."""
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Jarvis-Beta/1.0",
        "Authorization": f"Bearer {api_key}",
    }
    try:
        import requests
    except ImportError:
        requests = None

    if requests is not None:
        sess = getattr(_TLS, "session", None)
        if sess is None:
            sess = requests.Session()
            _TLS.session = sess
        try:
            resp = sess.post(GROQ_CHAT_URL, data=body, headers=headers, timeout=timeout)
        except Exception:
            try:
                sess.close()
            except Exception:
                pass
            _TLS.session = None
            raise
        if resp.status_code >= 400:
            return int(resp.status_code), None
        return int(resp.status_code), resp.json()

    req = urllib.request.Request(GROQ_CHAT_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200)), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), None


def call_groq_json(
    system_prompt: str,
    img_b64: str | None,
    prompt_text: str,
    *,
    temperature: float = 0.1,
    max_tokens: int = 384,
    timeout: float = 6.0,
    api_keys: list[str] | None = None,
    models: list[str] | None = None,
    cancel_event=None,
    exit_event=None,
    return_meta: bool = False,
) -> dict[str, Any] | tuple[dict[str, Any] | None, str] | None:
    """Call Groq text or vision chat completions and parse a JSON dict. Zero-impact if no key."""
    keys = list(api_keys) if api_keys is not None else load_groq_keys()
    if not keys:
        return (None, "") if return_meta else None

    vision = bool(img_b64)
    model_list = [str(m).strip() for m in models if str(m).strip()] if models else resolve_groq_models(vision=vision)

    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    if vision:
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
            ],
        })
    else:
        messages.append({"role": "user", "content": prompt_text})

    with _ROUTER_LOCK:
        lat_snap = dict(_GROQ_KEY_LATENCY)
        bad_snap = dict(_GROQ_BAD_UNTIL)

    ordered_keys = [
        k for _i, k in sorted(enumerate(keys[:3]), key=lambda kv: (lat_snap.get(_key_hash(kv[1]), 10.0 + kv[0]), kv[0]))
    ]

    for api_key in ordered_keys:
        kh = _key_hash(api_key)
        for model_name in model_list:
            if (cancel_event is not None and cancel_event.is_set()) or (exit_event is not None and exit_event.is_set()):
                raise InterruptedError("Goal cancelled")
            if bad_snap.get((kh, model_name), 0.0) > time.monotonic():
                continue
            payload = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            t0 = time.perf_counter()
            try:
                status, data = _post_groq_request(payload, api_key, timeout)
            except InterruptedError:
                raise
            except Exception:
                with _ROUTER_LOCK:
                    _GROQ_BAD_UNTIL[(kh, model_name)] = time.monotonic() + 20.0
                continue
            if status >= 400 or not isinstance(data, dict):
                cd = 300.0 if status in (401, 403) else (90.0 if status == 429 else 45.0)
                with _ROUTER_LOCK:
                    _GROQ_BAD_UNTIL[(kh, model_name)] = time.monotonic() + cd
                if status in (401, 403):
                    break
                continue
            msg = ((data.get("choices") or [{}])[0]).get("message") or {}
            txt = str(msg.get("content") or "").strip()
            parsed = extract_json_dict(txt)
            if parsed is not None:
                with _ROUTER_LOCK:
                    _GROQ_KEY_LATENCY[kh] = time.perf_counter() - t0
                return (parsed, model_name) if return_meta else parsed
            with _ROUTER_LOCK:
                _GROQ_BAD_UNTIL[(kh, model_name)] = time.monotonic() + 30.0
    return (None, "") if return_meta else None
