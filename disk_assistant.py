"""Lightweight adapter bridging folder_qa.py onto this repo's jarvis_file_index.INDEX."""
from __future__ import annotations

import os
import pathlib
from typing import Any, Callable

import jarvis_file_index


def get_downloads_dir() -> str:
    d = pathlib.Path.home() / "Downloads"
    return str(d) if d.is_dir() else str(pathlib.Path.home())


def open_file_on_disk(path: str | pathlib.Path) -> dict[str, Any]:
    return jarvis_file_index.INDEX.open_file(str(path))


def is_sensitive_file(path: str | pathlib.Path) -> bool:
    return bool(jarvis_file_index.is_sensitive_file(pathlib.Path(path)))


def _list_recent_indexed(
    *,
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
    limit: int = 10,
) -> list[dict[str, Any]]:
    import sqlite3

    db_p = getattr(jarvis_file_index.INDEX, "_db_path", None)
    if not db_p or not pathlib.Path(db_p).is_file():
        return []
    exts = jarvis_file_index._normalize_file_types(file_type) if file_type else set()
    t_min, t_max = jarvis_file_index._resolve_time_bounds(time_filter) if time_filter else (None, None)
    # Treat "recent" as newest-first without rejecting older files if none modified today.
    if str(time_filter or "").strip().lower() == "recent":
        t_min, t_max = None, None
    folder_low = str(folder or "").strip().lower()
    cap = max(1, min(30, int(limit or 10)))
    rows_out: list[dict[str, Any]] = []
    conn = sqlite3.connect(str(db_p), timeout=5.0)
    try:
        cur = conn.execute("SELECT path, name, ext, folder, size, mtime FROM files ORDER BY mtime DESC LIMIT 400")
        for fp, nm, ext, fld, sz, mt in cur:
            if not fp or is_sensitive_file(fp):
                continue
            ext_low = str(ext or "").lower()
            if exts and ext_low not in exts:
                continue
            fld_s = str(fld or "")
            if folder_low and folder_low not in fld_s.lower() and folder_low not in str(fp).lower():
                continue
            mt_f = float(mt or 0.0)
            if t_min is not None and mt_f < t_min:
                continue
            if t_max is not None and mt_f > t_max:
                continue
            if not os.path.isfile(fp):
                continue
            rows_out.append({
                "path": str(fp),
                "name": str(nm or os.path.basename(fp)),
                "ext": ext_low,
                "folder": fld_s,
                "size_bytes": int(sz or 0),
                "mtime": mt_f,
            })
            if len(rows_out) >= cap:
                break
    finally:
        conn.close()
    return rows_out


def search_files(
    query: str = "",
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
    limit: int = 10,
) -> list[dict[str, Any]]:
    raw_q = " ".join(str(query or "").strip().split())
    cap = max(1, min(30, int(limit or 10)))
    if not raw_q:
        return _list_recent_indexed(file_type=file_type, time_filter=time_filter, folder=folder, limit=cap)
    tf = "" if str(time_filter or "").strip().lower() == "recent" else str(time_filter or "")
    res = jarvis_file_index.INDEX.search(
        query=raw_q,
        file_types=str(file_type or "") or None,
        folder=str(folder or ""),
        time_filter=tf,
        limit=cap,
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
