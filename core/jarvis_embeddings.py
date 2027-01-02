"""Compact Gemini Embedding 2 client for semantic local file & memory search.

Uses models/gemini-embedding-2 (100 RPM / 30K TPM / 1K RPD free tier) with 256-dim
L2-normalized float32 vectors (1 KB per item). Falls back cleanly to keyword search
whenever disabled, offline, rate-limited, or missing API keys.
"""
from __future__ import annotations

import hashlib
import math
import os
import queue
import struct
import threading
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter

EMBED_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_EMBED_DIM = 256
MAX_EMBED_CHARS = 1800
MAX_EMBED_IMAGE_BYTES = 20 * 1024 * 1024
DEFAULT_IMAGE_EMBED_DIM = 384
DEFAULT_IMAGE_EMBED_QUALITY = 70

_POOL: queue.LifoQueue[requests.Session] = queue.LifoQueue(maxsize=4)
_LOCK = threading.Lock()
_COOLDOWN: dict[tuple[str, str], float] = {}
_CURSOR = 0


def is_enabled() -> bool:
    return os.getenv("DESKTOP_EMBED_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def get_embed_models() -> list[str]:
    raw = os.getenv("DESKTOP_EMBED_MODELS") or os.getenv("DESKTOP_EMBED_MODEL") or "gemini-embedding-2,gemini-embedding-001"
    out: list[str] = []
    for part in str(raw).replace(";", ",").split(","):
        m = part.strip().removeprefix("models/")
        if m and m not in out:
            out.append(m)
    return out


def get_multimodal_embed_models() -> list[str]:
    """Return embedding models that support native image inlineData (defaults to gemini-embedding-2)."""
    raw = os.getenv("DESKTOP_IMAGE_EMBED_MODELS") or os.getenv("DESKTOP_EMBED_MODEL") or "gemini-embedding-2"
    out: list[str] = []
    for part in str(raw).replace(";", ",").split(","):
        m = part.strip().removeprefix("models/")
        if m and m not in out:
            out.append(m)
    return out or ["gemini-embedding-2"]


def image_to_embed_jpeg_b64(
    path: Any,
    *,
    max_dim: int = DEFAULT_IMAGE_EMBED_DIM,
    quality: int = DEFAULT_IMAGE_EMBED_QUALITY,
) -> str | None:
    """Safely load an image, resize to a compact JPEG thumbnail, and return base64 (or None if unreadable)."""
    import base64
    import io
    import pathlib

    try:
        p = pathlib.Path(path)
        if not p.is_file() or p.stat().st_size <= 0 or p.stat().st_size > MAX_EMBED_IMAGE_BYTES:
            return None
        from PIL import Image, ImageOps

        if p.suffix.lower() in (".heic", ".heif"):
            try:
                import pillow_heif

                pillow_heif.register_heif_opener()
            except Exception:
                pass
        with Image.open(p) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            else:
                img = img.convert("RGB")
            img.thumbnail((max(64, int(max_dim)), max(64, int(max_dim))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=max(35, min(90, int(quality))))
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def embed_image_multimodal(
    image_b64: str,
    text_hint: str,
    keys: list[str],
    *,
    dim: int = DEFAULT_EMBED_DIM,
    timeout: float = 8.0,
) -> tuple[list[float] | None, str]:
    """Embed a JPEG image (+ optional filename/folder hint) directly into the gemini-embedding-2 vector space."""
    if not is_enabled() or not keys or not str(image_b64 or "").strip():
        return None, "disabled_or_empty"
    parts: list[dict[str, Any]] = [
        {"inlineData": {"mimeType": "image/jpeg", "data": str(image_b64).strip()}},
    ]
    clean_hint = " ".join(str(text_hint or "").strip().split())[:400]
    if clean_hint:
        parts.append({"text": clean_hint})
    models = get_multimodal_embed_models()
    ordered_keys = _ordered_keys(keys)
    now = time.monotonic()
    last_err = "no_route"
    bad_keys: set[str] = set()
    for model in models:
        payload: dict[str, Any] = {
            "model": f"models/{model}",
            "content": {"parts": parts},
            "outputDimensionality": int(dim),
        }
        for api_key in ordered_keys:
            if api_key in bad_keys:
                continue
            rk = _route_key(api_key, model)
            with _LOCK:
                if _COOLDOWN.get(rk, 0.0) > now:
                    continue
            url = f"{EMBED_BASE_URL}/{model}:embedContent?key={api_key}"
            sess = _borrow_session()
            broken = False
            try:
                resp = sess.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout)
                if resp.status_code == 200:
                    vals = ((resp.json().get("embedding") or {}).get("values")) or []
                    if vals:
                        return normalize_vec(vals), model
                    last_err = "empty_embedding"
                    continue
                if resp.status_code in (401, 403):
                    bad_keys.add(api_key)
                    _mark_cooldown(api_key, model, 300.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code in (404, 429, 500, 502, 503, 504):
                    _mark_cooldown(api_key, model, 60.0 if resp.status_code in (429, 503) else 25.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                last_err = f"HTTP {resp.status_code}"
                return None, last_err
            except Exception as exc:
                broken = True
                _mark_cooldown(api_key, model, 20.0)
                last_err = type(exc).__name__
            finally:
                _return_session(sess, broken=broken)
    return None, last_err


def _borrow_session() -> requests.Session:
    try:
        return _POOL.get_nowait()
    except queue.Empty:
        sess = requests.Session()
        sess.mount("https://", HTTPAdapter(pool_connections=2, pool_maxsize=2))
        return sess


def _return_session(sess: requests.Session, broken: bool = False) -> None:
    if broken:
        try:
            sess.close()
        except Exception:
            pass
        return
    try:
        _POOL.put_nowait(sess)
    except queue.Full:
        try:
            sess.close()
        except Exception:
            pass


def _route_key(api_key: str, model: str) -> tuple[str, str]:
    return (hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12], model)


def _mark_cooldown(api_key: str, model: str, secs: float) -> None:
    with _LOCK:
        _COOLDOWN[_route_key(api_key, model)] = time.monotonic() + secs


def normalize_vec(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in values))
    if norm <= 1e-12:
        return [0.0 for _ in values]
    return [float(v) / norm for v in values]


def pack_vec(values: list[float]) -> bytes:
    vec = normalize_vec(values)
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack_vec(blob: bytes) -> list[float]:
    if not blob or (len(blob) % 4) != 0:
        return []
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob))


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def _ordered_keys(keys: list[str]) -> list[str]:
    global _CURSOR
    if not keys:
        return []
    with _LOCK:
        start = _CURSOR % len(keys)
        _CURSOR = (_CURSOR + 1) % len(keys)
    return keys[start:] + keys[:start]


def embed_text(
    text: str,
    keys: list[str],
    *,
    task_type: str = "RETRIEVAL_QUERY",
    dim: int = DEFAULT_EMBED_DIM,
    timeout: float = 5.0,
) -> tuple[list[float] | None, str]:
    """Embed a single text string. Returns (normalized_vector_or_None, model_or_error)."""
    clean = " ".join(str(text or "").strip().split())[:MAX_EMBED_CHARS]
    if not is_enabled() or not keys or not clean:
        return None, "disabled_or_empty"
    models = get_embed_models()
    ordered_keys = _ordered_keys(keys)
    now = time.monotonic()
    last_err = "no_route"
    bad_keys: set[str] = set()
    for model in models:
        payload: dict[str, Any] = {
            "model": f"models/{model}",
            "content": {"parts": [{"text": clean}]},
            "outputDimensionality": int(dim),
        }
        if task_type:
            payload["taskType"] = task_type
        for api_key in ordered_keys:
            if api_key in bad_keys:
                continue
            rk = _route_key(api_key, model)
            with _LOCK:
                if _COOLDOWN.get(rk, 0.0) > now:
                    continue
            url = f"{EMBED_BASE_URL}/{model}:embedContent?key={api_key}"
            sess = _borrow_session()
            broken = False
            try:
                resp = sess.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout)
                if resp.status_code == 200:
                    vals = ((resp.json().get("embedding") or {}).get("values")) or []
                    if vals:
                        return normalize_vec(vals), model
                    last_err = "empty_embedding"
                    continue
                if resp.status_code in (401, 403):
                    bad_keys.add(api_key)
                    _mark_cooldown(api_key, model, 300.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code in (404, 429, 500, 502, 503, 504):
                    _mark_cooldown(api_key, model, 60.0 if resp.status_code in (429, 503) else 25.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                last_err = f"HTTP {resp.status_code}"
                return None, last_err
            except Exception as exc:
                broken = True
                _mark_cooldown(api_key, model, 20.0)
                last_err = type(exc).__name__
            finally:
                _return_session(sess, broken=broken)
    return None, last_err


def batch_embed_texts(
    texts: list[str],
    keys: list[str],
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    dim: int = DEFAULT_EMBED_DIM,
    timeout: float = 10.0,
) -> tuple[list[list[float]] | None, str]:
    """Embed up to 50 texts in a single batchEmbedContents request to preserve RPM quota."""
    cleaned = [" ".join(str(t or "").strip().split())[:MAX_EMBED_CHARS] or " " for t in texts[:50]]
    if not is_enabled() or not keys or not cleaned:
        return None, "disabled_or_empty"
    models = get_embed_models()
    ordered_keys = _ordered_keys(keys)
    now = time.monotonic()
    last_err = "no_route"
    bad_keys: set[str] = set()
    for model in models:
        reqs = []
        for txt in cleaned:
            item: dict[str, Any] = {
                "model": f"models/{model}",
                "content": {"parts": [{"text": txt}]},
                "outputDimensionality": int(dim),
            }
            if task_type:
                item["taskType"] = task_type
            reqs.append(item)
        payload = {"requests": reqs}
        for api_key in ordered_keys:
            if api_key in bad_keys:
                continue
            rk = _route_key(api_key, model)
            with _LOCK:
                if _COOLDOWN.get(rk, 0.0) > now:
                    continue
            url = f"{EMBED_BASE_URL}/{model}:batchEmbedContents?key={api_key}"
            sess = _borrow_session()
            broken = False
            try:
                resp = sess.post(url, json=payload, headers={"Content-Type": "application/json"}, timeout=timeout)
                if resp.status_code == 200:
                    raw_embs = resp.json().get("embeddings") or []
                    if len(raw_embs) == len(cleaned):
                        vecs = [normalize_vec(e.get("values") or []) for e in raw_embs]
                        if all(vecs):
                            return vecs, model
                    last_err = "batch_size_mismatch"
                    continue
                if resp.status_code in (401, 403):
                    bad_keys.add(api_key)
                    _mark_cooldown(api_key, model, 300.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if resp.status_code in (404, 429, 500, 502, 503, 504):
                    _mark_cooldown(api_key, model, 60.0 if resp.status_code in (429, 503) else 25.0)
                    last_err = f"HTTP {resp.status_code}"
                    continue
                last_err = f"HTTP {resp.status_code}"
                return None, last_err
            except Exception as exc:
                broken = True
                _mark_cooldown(api_key, model, 20.0)
                last_err = type(exc).__name__
            finally:
                _return_session(sess, broken=broken)
    return None, last_err
