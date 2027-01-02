"""Opt-in live .env LLM router allowing helper features to toggle between Gemini and Groq cleanly."""

from __future__ import annotations

import json
import os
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

_ROUTER_LOCK = threading.Lock()
_GROQ_KEY_LATENCY: dict[str, float] = {}
_GROQ_BAD_UNTIL: dict[tuple[str, str], float] = {}


def resolve_provider(feature_env_key: str, default_mode: str = "gemini") -> str:
    """Resolve active provider ('gemini' | 'groq' | 'auto') for a helper from live .env settings."""
    feat = str(jarvis_config.get_env_setting(feature_env_key, "") or "").strip().lower()
    if feat in _VALID_MODES:
        return feat
    master = str(jarvis_config.get_env_setting("LLM_HELPER_PROVIDER", default_mode) or default_mode).strip().lower()
    if master in _VALID_MODES:
        return master
    return default_mode if default_mode in _VALID_MODES else "gemini"


def route_config(feature_env_key: str) -> tuple[str, list[str]]:
    """Return (provider_mode, groq_keys) without hitting Groq/reading keys unless enabled."""
    mode = resolve_provider(feature_env_key)
    if mode not in ("groq", "auto"):
        return mode, []
    return mode, jarvis_config.load_groq_keys()


def resolve_groq_models(*, vision: bool = False) -> list[str]:
    """Resolve ordered Groq model list dynamically from live .env settings."""
    if vision:
        raw = jarvis_config.get_env_setting("GROQ_VISION_MODEL", DEFAULT_GROQ_VISION_MODEL)
        models = [m.strip() for m in raw.split(",") if m.strip()]
        return models or [DEFAULT_GROQ_VISION_MODEL]
    raw = jarvis_config.get_env_setting("GROQ_FAST_MODEL", DEFAULT_GROQ_FAST_MODEL)
    models = [m.strip() for m in raw.split(",") if m.strip()]
    if not models:
        models = [DEFAULT_GROQ_FAST_MODEL]
    if len(models) == 1 and models[0] == DEFAULT_GROQ_FAST_MODEL and DEFAULT_GROQ_FAST_FALLBACK not in models:
        models.append(DEFAULT_GROQ_FAST_FALLBACK)
    return models


def extract_json_dict(raw_text: str) -> dict[str, Any] | None:
    """Extract a JSON object cleanly from raw text or fenced markdown output."""
    s = str(raw_text or "").strip()
    if not s:
        return None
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


def call_groq_chat(
    *,
    feature_key: str = "",
    system_text: str = "",
    user_text: str = "",
    content_parts: list[dict[str, Any]] | None = None,
    vision: bool = False,
    temperature: float = 0.1,
    max_tokens: int = 256,
    timeout: float = 5.0,
    api_keys: list[str] | None = None,
    models: list[str] | None = None,
) -> tuple[str, str]:
    """Execute a lightweight Groq text or vision chat completion. Returns (text, model_used) or ('', '')."""
    keys = list(api_keys) if api_keys is not None else jarvis_config.load_groq_keys()
    if not keys:
        return "", ""
    models = [str(m).strip() for m in models if str(m).strip()] if models else resolve_groq_models(vision=vision)

    messages: list[dict[str, Any]] = []
    if system_text:
        messages.append({"role": "system", "content": system_text})
    if content_parts is not None:
        messages.append({"role": "user", "content": content_parts})
    else:
        messages.append({"role": "user", "content": user_text})

    with _ROUTER_LOCK:
        lat_snap = dict(_GROQ_KEY_LATENCY)
        bad_snap = dict(_GROQ_BAD_UNTIL)

    ordered_keys = [
        k for _i, k in sorted(enumerate(keys[:3]), key=lambda kv: (lat_snap.get(kv[1], 10.0 + kv[0]), kv[0]))
    ]

    for api_key in ordered_keys:
        for model_name in models:
            if bad_snap.get((api_key, model_name), 0.0) > time.monotonic():
                continue
            payload = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            req = urllib.request.Request(
                GROQ_CHAT_URL,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "Jarvis-Beta/1.0",
                    "Authorization": f"Bearer {api_key}",
                },
                method="POST",
            )
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                msg = ((data.get("choices") or [{}])[0]).get("message") or {}
                txt = str(msg.get("content") or "").strip()
                if txt:
                    with _ROUTER_LOCK:
                        _GROQ_KEY_LATENCY[api_key] = time.perf_counter() - t0
                    return txt, model_name
            except urllib.error.HTTPError as e:
                cd = 300.0 if e.code in (401, 403) else (90.0 if e.code == 429 else 45.0)
                with _ROUTER_LOCK:
                    _GROQ_BAD_UNTIL[(api_key, model_name)] = time.monotonic() + cd
                if e.code in (401, 403):
                    break
                continue
            except Exception:
                with _ROUTER_LOCK:
                    _GROQ_BAD_UNTIL[(api_key, model_name)] = time.monotonic() + 20.0
                continue
    return "", ""
