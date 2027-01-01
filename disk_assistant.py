"""Lightweight adapter bridging folder_qa.py onto this repo's jarvis_file_index.INDEX."""
from __future__ import annotations

import os
import pathlib
from typing import Any, Callable

import jarvis_file_index


def is_sensitive_file(path: str | pathlib.Path) -> bool:
    return bool(jarvis_file_index.is_sensitive_file(pathlib.Path(path)))


def search_files(
    query: str = "",
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
    limit: int = 10,
) -> list[dict[str, Any]]:
    res = jarvis_file_index.INDEX.search(
        query=str(query or ""),
        file_types=str(file_type or "") or None,
        folder=str(folder or "") or None,
        time_filter=str(time_filter or "") or None,
        max_results=max(1, min(30, int(limit or 10))),
    )
    hits = res.get("matches") or [] if isinstance(res, dict) else []
    return [h for h in hits if isinstance(h, dict) and h.get("path") and not is_sensitive_file(h["path"])]


def find_best_file(
    query: str = "",
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    hits = search_files(query=query, file_type=file_type, time_filter=time_filter, folder=folder, limit=10)
    if not hits:
        return None, []
    return hits[0], hits


def read_file_content(
    path: str,
    *,
    question: str = "",
    max_chars: int = 12000,
    local_ocr_fn: Callable[[Any], str] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    p = pathlib.Path(path)
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {path}"}
    if is_sensitive_file(p):
        return {"ok": False, "error": "Refused to read protected sensitive/secret file."}
    res = jarvis_file_index.INDEX.read_snippet(
        raw_path=str(p),
        query=str(question or ""),
        max_chars=max(400, int(max_chars or 12000)),
    )
    if isinstance(res, dict) and res.get("ok"):
        txt = str(res.get("snippet") or res.get("content") or res.get("text") or "")
        return {
            "ok": True,
            "path": str(p),
            "name": os.path.basename(str(p)),
            "via": "jarvis_file_index",
            "pages": res.get("pages"),
            "content": txt,
            "truncated": bool(res.get("truncated", False)),
        }
    extracted = jarvis_file_index.extract_text(p, ocr_fn=local_ocr_fn)
    content = extracted[0] if isinstance(extracted, tuple) else str(extracted or "")
    if not content:
        return {"ok": False, "error": (res or {}).get("error") or f"Could not extract text from {p.name}."}
    cap = max(400, int(max_chars or 12000))
    return {
        "ok": True,
        "path": str(p),
        "name": p.name,
        "via": "extract_text",
        "pages": None,
        "content": content[:cap],
        "truncated": len(content) > cap,
    }
