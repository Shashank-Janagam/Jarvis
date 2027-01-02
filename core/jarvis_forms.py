"""Safe job & web form auto-fill draft helpers.

Stores ONLY non-sensitive profile fields (name, email, phone, education, links, skills).
Actively rejects passwords, OTPs, card numbers, CVVs, PAN/Aadhaar/SSN, API keys, and tokens.
Always stops before clicking Submit so the user stays in full control.
"""
from __future__ import annotations

import re

ALLOWED_PROFILE_FIELDS = frozenset({
    "full_name", "first_name", "last_name", "email", "phone",
    "city", "state", "country", "address", "pincode",
    "college", "university", "degree", "branch", "graduation_year", "cgpa",
    "linkedin", "github", "portfolio", "website",
    "current_company", "role", "experience_years", "skills", "summary",
})

_BLOCKED_KEY_RE = re.compile(
    r"(?:pass|pwd|otp|pin|cvv|cvc|card|iban|bank|account|routing|ssn|aadhaar|aadhar|pan|secret|token|api[_-]?key|auth|cookie)",
    re.I,
)
_SECRET_VALUE_RE = re.compile(
    r"(?:\bAIza[0-9A-Za-z\-_]{20,}\b|\bsk-[0-9A-Za-z\-_]{16,}\b|"
    r"\bgh[pousr]_[0-9A-Za-z]{20,}\b|\bxox[baprs]-[0-9A-Za-z\-]{16,}\b|"
    r"\b(?:\d[ -]?){13,19}\b)",
)


def validate_profile_updates(updates: dict) -> tuple[dict[str, str], list[str]]:
    """Validate incoming form-profile updates, returning (accepted, rejected_keys)."""
    accepted: dict[str, str] = {}
    rejected: list[str] = []
    if not isinstance(updates, dict):
        return accepted, ["<invalid>"]
    for raw_k, raw_v in updates.items():
        key = str(raw_k or "").strip().lower().replace(" ", "_").replace("-", "_")
        if not key or _BLOCKED_KEY_RE.search(key) or key not in ALLOWED_PROFILE_FIELDS:
            rejected.append(str(raw_k))
            continue
        val = " ".join(str(raw_v or "").strip().split())[:400]
        if not val:
            continue
        if _SECRET_VALUE_RE.search(val):
            rejected.append(key)
            continue
        accepted[key] = val
    return accepted, rejected


def normalize_profile_for_fill(profile: dict, only_fields: list[str] | None = None) -> dict[str, str]:
    """Build a safe field map (deriving first_name/last_name if only full_name is saved)."""
    clean: dict[str, str] = {}
    for k, v in (profile or {}).items():
        if k in ALLOWED_PROFILE_FIELDS and str(v or "").strip():
            clean[k] = str(v).strip()
    if clean.get("full_name"):
        parts = clean["full_name"].split()
        if parts and "first_name" not in clean:
            clean["first_name"] = parts[0]
        if len(parts) > 1 and "last_name" not in clean:
            clean["last_name"] = " ".join(parts[1:])
    if only_fields:
        allow = {str(f).strip().lower().replace(" ", "_").replace("-", "_") for f in only_fields if f}
        clean = {k: v for k, v in clean.items() if k in allow}
    return clean


def autofill_web_form(
    dom_facade,
    profile: dict,
    overwrite: bool = False,
    only_fields: list[str] | None = None,
) -> dict:
    """Fill matching non-sensitive form inputs via CDP or MV3 extension; NEVER submits."""
    safe_map = normalize_profile_for_fill(profile, only_fields=only_fields)
    if not safe_map:
        return {
            "ok": False,
            "error": "No saved form profile fields found. Call save_form_profile first (name, email, phone, college, links, skills).",
        }
    if not dom_facade.is_connected():
        return {
            "ok": False,
            "error": "Direct browser DOM bridge is not connected. Load chrome_extension/ in Chrome or open Fast Chrome first.",
        }
    res = dom_facade.fill_form(safe_map, overwrite=bool(overwrite))
    res.setdefault("paused_before_submit", True)
    res.setdefault("note", "Stopped safely before Submit — review filled fields before submitting.")
    return res
