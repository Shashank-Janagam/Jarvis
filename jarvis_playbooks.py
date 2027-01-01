"""Domain playbooks / site skills injected into the goal planner to prevent UI loops.

Loads built-in playbooks plus optional user overrides from %APPDATA%\\Jarvis-Beta\\playbooks.json.
Every playbook stays concise (a few actionable rules) so planner prompt latency remains low.
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any
from urllib.parse import urlparse

import jarvis_config

DEFAULT_PLAYBOOKS: list[dict[str, Any]] = [
    {
        "id": "bookmyshow",
        "domains": ["bookmyshow.com"],
        "keywords": ["bookmyshow", "bms", "movie ticket", "showtime", "seat layout"],
        "rules": [
            "On a movie details page, after clicking 'Book tickets', stay strictly inside the 'Select language and format' modal and click the format button (e.g. '2D') under the requested language (e.g. TELUGU) — NEVER click top-level '2D'/'Explore' header/filter links.",
            "On the showtimes page, filter/locate the exact requested theater name BEFORE clicking any showtime; verify the date pill matches the user's date.",
            "Seat layouts render on a canvas/grid — inspect the screenshot before selecting seats (never blind-click coordinates from old pages).",
            "Skip 'Grab a Bite!' / food & beverage upsell pages unless the user explicitly asked for snacks.",
            "HARD STOP before final payment submission, OTP entry, CVV/card number entry, or UPI PIN confirmation; apply requested card offers/coupons if visible, then report the summary and ask the user to complete payment.",
        ],
        "stop_before_payment": True,
    },
    {
        "id": "azure_portal",
        "domains": ["portal.azure.com"],
        "keywords": ["azure portal", "virtual machine", "paperbull", "deallocated"],
        "rules": [
            "Dismiss optional onboarding/promo popups (e.g. 'Continue without a code', 'Not now') before navigating.",
            "Use the top search bar ('Search resources, services, and docs') to jump straight to 'Virtual machines' or the exact resource name.",
            "Read VM power state from the 'Essentials' section ('Running' vs 'Stopped (deallocated)') — stop immediately once clearly visible.",
            "Ask confirmation before starting, stopping, restarting, or deleting any cloud resource.",
        ],
        "stop_before_payment": True,
    },
    {
        "id": "github",
        "domains": ["github.com"],
        "keywords": ["github", "pull request", "github actions", "repository"],
        "rules": [
            "Prefer pure DOM tools (cdp_click, cdp_read_page, cdp_read_tabs) over screenshots on code/PR/issue pages.",
            "Use upload_file for <input type='file'> attachments instead of OS clipboard paste.",
            "Never merge pull requests, delete branches/repos, or publish releases unless the user explicitly confirmed.",
        ],
        "stop_before_payment": False,
    },
    {
        "id": "youtube",
        "domains": ["youtube.com", "youtu.be"],
        "keywords": ["youtube", "video playback", "skip ad"],
        "rules": [
            "Prefer youtube_control for play/pause/seek/volume/fullscreen and direct search URLs for finding videos.",
            "Avoid clicking 'Sponsored' cards in search results; prefer organic video titles.",
        ],
        "stop_before_payment": False,
    },
    {
        "id": "google_gemini",
        "domains": ["gemini.google.com"],
        "keywords": ["google gemini", "gemini image", "download the generated image"],
        "rules": [
            "Generated-image hover buttons and 'More options' menus are transient and frequently close between scans — prefer cdp_click('Download full size image' / 'Download image' / 'Download') directly in DOM mode instead of repeating stale click_tag IDs.",
            "After clicking 'Download', check whether the image downloaded or a Save As dialog opened before retrying.",
        ],
        "stop_before_payment": False,
    },
    {
        "id": "ecommerce_in",
        "domains": ["amazon.in", "amazon.com", "flipkart.com", "myntra.com"],
        "keywords": ["amazon", "flipkart", "myntra", "buy ", "add to cart"],
        "rules": [
            "Skip [SPONSORED] listings unless explicitly requested; use sort/filter controls before opening product pages.",
            "Use cdp_read_tabs when comparing multiple already-open product tabs.",
            "HARD STOP before 'Place your order', payment confirmation, UPI/card entry, or final checkout.",
        ],
        "stop_before_payment": True,
    },
]


def user_playbooks_path() -> pathlib.Path:
    return jarvis_config.get_user_config_dir() / "playbooks.json"


def _normalize_playbook(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip().lower()
    domains = [str(d).strip().lower().removeprefix("www.") for d in (raw.get("domains") or []) if str(d).strip()]
    keywords = [str(k).strip().lower() for k in (raw.get("keywords") or []) if str(k).strip()]
    rules = [" ".join(str(r).strip().split())[:240] for r in (raw.get("rules") or []) if str(r).strip()][:8]
    if not pid or (not domains and not keywords) or not rules:
        return None
    return {
        "id": pid,
        "domains": domains,
        "keywords": keywords,
        "rules": rules,
        "stop_before_payment": bool(raw.get("stop_before_payment", False)),
    }


def load_playbooks(user_path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    """Return built-in playbooks merged with optional user overrides (same id overrides built-in)."""
    merged: dict[str, dict[str, Any]] = {}
    for p in DEFAULT_PLAYBOOKS:
        norm = _normalize_playbook(p)
        if norm:
            merged[norm["id"]] = norm
    u_path = user_path or user_playbooks_path()
    if u_path.is_file():
        try:
            loaded = json.loads(u_path.read_text(encoding="utf-8"))
            rows = loaded.get("playbooks", loaded) if isinstance(loaded, dict) else loaded
            if isinstance(rows, list):
                for raw in rows:
                    norm = _normalize_playbook(raw)
                    if norm:
                        merged[norm["id"]] = norm
        except Exception:
            pass
    return list(merged.values())


def save_user_playbook(playbook: dict[str, Any], user_path: pathlib.Path | None = None) -> dict[str, Any]:
    norm = _normalize_playbook(playbook)
    if norm is None:
        return {"ok": False, "error": "Playbook needs id, domains/keywords, and at least one rule."}
    u_path = user_path or user_playbooks_path()
    u_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = []
    if u_path.is_file():
        try:
            data = json.loads(u_path.read_text(encoding="utf-8"))
            rows = data.get("playbooks", data) if isinstance(data, dict) else data
            if isinstance(rows, list):
                existing = [r for r in rows if isinstance(r, dict) and str(r.get("id") or "").strip().lower() != norm["id"]]
        except Exception:
            existing = []
    existing.append(norm)
    u_path.write_text(json.dumps({"playbooks": existing}, indent=2), encoding="utf-8")
    return {"ok": True, "playbook": norm, "path": str(u_path)}


def _extract_host(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        return (urlparse(s).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def match_playbook(
    url: str = "",
    title: str = "",
    goal: str = "",
    *,
    user_path: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """Match the best site playbook by exact domain suffix first, then title/goal keywords."""
    playbooks = load_playbooks(user_path=user_path)
    host = _extract_host(url)
    if host:
        for pb in playbooks:
            for dom in pb["domains"]:
                if host == dom or host.endswith("." + dom):
                    return pb
    hay = f"{title} {goal}".lower()
    if hay.strip():
        for pb in playbooks:
            for dom in pb["domains"]:
                if dom in hay:
                    return pb
            for kw in pb["keywords"]:
                if kw and re.search(rf"(?<!\w){re.escape(kw)}(?!\w)" if kw.strip().isalnum() else re.escape(kw), hay):
                    return pb
    return None


def format_playbook_hint(playbook: dict[str, Any] | None) -> str:
    if not playbook:
        return ""
    lines = [f"SITE PLAYBOOK ({playbook['id']}):"]
    for idx, rule in enumerate(playbook.get("rules") or [], start=1):
        lines.append(f"{idx}. {rule}")
    return "\n".join(lines)
