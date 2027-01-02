"""Safe confirmation-gated Downloads organizer and fast WhatsApp file-request extractor."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import threading

import jarvis_file_dialog as file_dlg
import jarvis_file_index as file_index

DOWNLOAD_ORGANIZE_CATEGORIES: dict[str, frozenset[str]] = {
    "PDFs": frozenset({".pdf"}),
    "Images": frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".svg", ".ico", ".tif", ".tiff"}),
    "Archives": frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"}),
    "Documents": frozenset({".doc", ".docx", ".txt", ".rtf", ".odt", ".md", ".xls", ".xlsx", ".csv", ".ods", ".ppt", ".pptx", ".odp"}),
    "Videos": frozenset({".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v"}),
    "Audio": frozenset({".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg"}),
    "Installers": frozenset({".exe", ".msi", ".msix", ".appx"}),
}

_SKIP_TEMP_EXTENSIONS = frozenset({".tmp", ".crdownload", ".part", ".opdownload", ".download", ".lnk"})

_WA_SHARE_VERBS_RE = re.compile(
    r"\b(?:send|share|give|drop|forward|fwd|attach|pass|mail|bhej|bhejo|bhejna|pampu|pampinchu|pampava|pamputava|pettu)\b",
    re.IGNORECASE,
)
_WA_NEED_VERBS_RE = re.compile(
    r"\b(?:need|want|kavali|kavaali|chahiye|where\s+is|got)\b",
    re.IGNORECASE,
)
_WA_FILE_HINT_RE = re.compile(
    r"\b(?:pdf|doc|docx|word|ppt|pptx|slides|presentation|excel|xlsx|csv|txt|zip|rar|7z|archive|file|document|documentation|docs|manual|synopsis|thesis|brochure|certificate|marksheet|hallticket|offer|letter|resume|cv|report|notes|assignment|paper|jd|invoice|photo|pic|image|screenshot|video|clip|audio|song|code|script|notebook)\b",
    re.IGNORECASE,
)
_WA_STRONG_DOC_RE = re.compile(
    r"\b(?:pdf|docx?|pptx?|xlsx?|csv|documentation|resume|cv|report|slides|presentation|syllabus|manual|synopsis|thesis|certificate|marksheet|hallticket|invoice|jd)\b",
    re.IGNORECASE,
)
_WA_EXT_PATTERN = r"(?:pdf|docx?|pptx?|xlsx?|csv|txt|zip|rar|7z|png|jpe?g|webp|mp4|mp3|java|py|cpp|c|html)"
_WA_CHATTER_RE = re.compile(
    r"\b(?:is|was|are|were|am|nice|good|great|awesome|bad|cool|ok|okay|thanks|thank|read|saw|checked|got\s+it|received)\b",
    re.IGNORECASE,
)
_WA_EXT_MAP = {
    "pdf": "pdf", "doc": "docx", "docx": "docx", "word": "docx",
    "ppt": "pptx", "pptx": "pptx", "slides": "pptx", "presentation": "pptx",
    "xls": "xlsx", "xlsx": "xlsx", "excel": "xlsx", "csv": "csv",
    "txt": "txt", "zip": "zip", "rar": "rar", "7z": "7z",
    "png": "image", "jpg": "image", "jpeg": "image", "photo": "image", "pic": "image", "image": "image", "screenshot": "image",
    "mp4": "video", "video": "video", "clip": "video",
    "py": "py", "java": "java", "cpp": "cpp", "c": "c", "html": "html",
}
_WA_NOISE_WORDS = frozenset({
    "a", "an", "the", "my", "your", "our", "this", "that", "any", "some",
    "me", "him", "her", "them", "you", "it", "for", "of", "and", "or", "with", "to", "in", "on", "from",
    "send", "share", "give", "drop", "forward", "fwd", "attach", "pass", "mail", "upload",
    "ra", "bey", "bhai", "anna", "dude", "yaar", "bro", "plz", "pls", "please",
    "pampu", "pampinchu", "pampava", "pamputava", "bhej", "bhejo", "bhejna", "pettu",
    "chahiye", "kavali", "kavaali", "can", "could", "will", "would", "do", "need", "want",
    "have", "got", "where", "is", "are", "was", "quick", "fast", "now", "urgent", "urgently",
    "immediately", "asap", "naku", "naaku", "oka", "okati", "chei", "chey", "lo", "file", "files",
    "document", "documents", "pdf", "doc", "docx", "ppt", "pptx", "slides", "presentation",
    "sheet", "excel", "photo", "pic", "image", "video", "archive", "zip",
})

_ORG_LOCK = threading.Lock()
_PENDING_ORG_PLAN: dict | None = None


def _get_downloads_dir(explicit: str = "") -> pathlib.Path:
    if explicit and str(explicit).strip():
        return pathlib.Path(str(explicit).strip()).expanduser().resolve()
    resolved = file_dlg._resolve_folder_alias("downloads")
    if resolved is not None and resolved.is_dir():
        return resolved.resolve()
    return (pathlib.Path.home() / "Downloads").resolve()


def _get_undo_manifest_path() -> pathlib.Path:
    try:
        import jarvis_config
        return jarvis_config.get_user_config_dir() / "downloads_organize_undo.json"
    except Exception:
        appdata = os.environ.get("APPDATA", "").strip()
        base = pathlib.Path(appdata) / "Jarvis-Beta" if appdata else pathlib.Path.home() / ".jarvis-beta"
        return base / "downloads_organize_undo.json"


def _classify_download_ext(ext: str, allowed_categories: set[str] | None = None) -> str | None:
    el = ext.lower()
    for cat, exts in DOWNLOAD_ORGANIZE_CATEGORIES.items():
        if el in exts:
            if allowed_categories is not None and cat.lower() not in allowed_categories:
                return None
            return cat
    return None


def _unique_dest_path(target_dir: pathlib.Path, filename: str, reserved: set[str]) -> pathlib.Path:
    stem, ext = os.path.splitext(filename)
    cand = target_dir / filename
    idx = 1
    while str(cand).lower() in reserved or cand.exists():
        cand = target_dir / f"{stem} ({idx}){ext}"
        idx += 1
    reserved.add(str(cand).lower())
    return cand


def _build_downloads_plan(dl_dir: pathlib.Path, categories: list[str] | None = None) -> dict:
    allowed = {str(c).strip().lower() for c in categories if str(c).strip()} if categories else None
    moves: list[dict] = []
    by_category: dict[str, list[str]] = {}
    reserved: set[str] = set()

    if not dl_dir.is_dir():
        return {"ok": False, "error": f"Downloads folder not found: {dl_dir}", "moves": [], "by_category": {}}

    try:
        with os.scandir(str(dl_dir)) as it:
            for ent in it:
                try:
                    if not ent.is_file(follow_symlinks=False):
                        continue
                    nm = ent.name
                    if nm.startswith((".", "~$")) or nm.lower() in ("desktop.ini", "thumbs.db"):
                        continue
                    fp = pathlib.Path(ent.path)
                    if file_index.is_sensitive_file(fp):
                        continue
                    ext = fp.suffix.lower()
                    if not ext or ext in _SKIP_TEMP_EXTENSIONS:
                        continue
                    cat = _classify_download_ext(ext, allowed)
                    if not cat:
                        continue
                    dst_dir = dl_dir / cat
                    dst_path = _unique_dest_path(dst_dir, nm, reserved)
                    moves.append({
                        "src": str(fp),
                        "dst": str(dst_path),
                        "category": cat,
                        "name": nm,
                    })
                    by_category.setdefault(cat, []).append(nm)
                except OSError:
                    continue
    except OSError as exc:
        return {"ok": False, "error": str(exc), "moves": [], "by_category": {}}

    summary = {
        cat: {"count": len(names), "sample": names[:5]}
        for cat, names in sorted(by_category.items())
    }
    return {
        "ok": True,
        "downloads_dir": str(dl_dir),
        "total_files": len(moves),
        "summary": summary,
        "moves": moves,
    }


def organize_downloads(
    action: str = "preview",
    *,
    confirm: bool = False,
    categories: list[str] | None = None,
    downloads_dir: str = "",
) -> dict:
    """Preview, confirmation-gated apply, or undo organization of loose top-level Downloads files."""
    global _PENDING_ORG_PLAN
    act = str(action or "preview").strip().lower()
    dl_dir = _get_downloads_dir(downloads_dir)

    if act == "undo":
        manifest_path = _get_undo_manifest_path()
        if not manifest_path.exists():
            return {"ok": False, "error": "No recent Downloads organization run found to undo."}
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"Failed to read undo manifest: {exc}"}
        moved_back = 0
        skipped: list[str] = []
        created_dirs: set[str] = set()
        for entry in reversed(data.get("moves") or []):
            src = pathlib.Path(str(entry.get("src") or ""))
            dst = pathlib.Path(str(entry.get("dst") or ""))
            if not dst.exists():
                skipped.append(f"missing:{dst.name}")
                continue
            if src.exists():
                skipped.append(f"occupied:{src.name}")
                continue
            try:
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
                moved_back += 1
                created_dirs.add(str(dst.parent))
            except OSError as exc:
                skipped.append(f"error:{dst.name}:{exc}")
        for d in created_dirs:
            try:
                if os.path.isdir(d) and not os.listdir(d):
                    os.rmdir(d)
            except OSError:
                pass
        try:
            manifest_path.unlink(missing_ok=True)
        except OSError:
            pass
        if file_index.INDEX.is_enabled():
            file_index.INDEX.scan_async()
        return {"ok": True, "action": "undo", "moved_back": moved_back, "skipped": skipped}

    if act == "preview":
        plan = _build_downloads_plan(dl_dir, categories=categories)
        if not plan.get("ok"):
            return plan
        with _ORG_LOCK:
            _PENDING_ORG_PLAN = plan
        return {
            "ok": True,
            "action": "preview",
            "downloads_dir": plan["downloads_dir"],
            "total_files": plan["total_files"],
            "summary": plan["summary"],
            "note": (
                "No files moved yet. Ask the user for confirmation, then call "
                "organize_downloads(action='apply', confirm=True)."
                if plan["total_files"] > 0
                else "Downloads folder has no loose files to organize."
            ),
        }

    if act == "apply":
        if not confirm:
            return {
                "ok": False,
                "needs_confirmation": True,
                "error": "Call organize_downloads(action='preview') first, ask the user, then pass confirm=True.",
            }
        with _ORG_LOCK:
            plan = _PENDING_ORG_PLAN
            if plan is None or os.path.normcase(str(plan.get("downloads_dir") or "")) != os.path.normcase(str(dl_dir)):
                return {
                    "ok": False,
                    "needs_preview": True,
                    "error": "No matching preview plan exists yet. Call organize_downloads(action='preview') first and confirm with the user.",
                }
            _PENDING_ORG_PLAN = None

        applied: list[dict] = []
        errors: list[str] = []
        for mv in plan.get("moves") or []:
            src = pathlib.Path(mv["src"])
            dst = pathlib.Path(mv["dst"])
            if not src.is_file() or file_index.is_sensitive_file(src):
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                applied.append(mv)
            except OSError as exc:
                errors.append(f"{src.name}: {exc}")

        if applied:
            manifest_path = _get_undo_manifest_path()
            try:
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(
                    json.dumps({"downloads_dir": str(dl_dir), "moves": applied}, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass
            if file_index.INDEX.is_enabled():
                file_index.INDEX.scan_async()
        return {
            "ok": True,
            "action": "apply",
            "downloads_dir": str(dl_dir),
            "moved_count": len(applied),
            "errors": errors[:10],
            "can_undo": bool(applied),
        }

    return {"ok": False, "error": f"Unknown action '{action}'. Use 'preview', 'apply', or 'undo'."}


def extract_wa_file_request(message_text: str) -> dict | None:
    """Fast local regex detector for incoming WhatsApp file requests (English/Hindi/Tenglish)."""
    msg = " ".join(str(message_text or "").strip().split())
    if not msg or len(msg) < 3 or len(msg) > 280:
        return None
    has_send = bool(_WA_SHARE_VERBS_RE.search(msg))
    has_need = bool(_WA_NEED_VERBS_RE.search(msg))
    has_hint = bool(_WA_FILE_HINT_RE.search(msg))
    low = msg.lower()
    m_fn = re.search(rf"([a-z0-9][a-z0-9_\-\s]{{1,80}}?\.{_WA_EXT_PATTERN})\b", low)
    if m_fn:
        raw_fn = re.sub(
            r"^(?:(?:send|share|give|fwd|forward|attach|need|want|get|me|bro|ra|bhai|anna|plz|pls|please|that|the|my|your|our|a|file|option)\s+)+",
            "",
            m_fn.group(1).strip(),
        ).strip()
        if raw_fn:
            ext_found = os.path.splitext(raw_fn)[1].lstrip(".")
            ft = _WA_EXT_MAP.get(ext_found, ext_found)
            stem = os.path.splitext(raw_fn)[0].strip()
            return {"query": stem or raw_fn, "file_type": ft, "raw_filename": raw_fn}

    words = re.findall(r"[a-z0-9\u0c00-\u0c7f_-]+", low)
    bare_doc_req = (
        1 <= len(words) <= 5
        and bool(_WA_STRONG_DOC_RE.search(low))
        and not _WA_CHATTER_RE.search(low)
    )
    if not ((has_send or has_need) and has_hint) and not bare_doc_req:
        return None

    ft = ""
    for word, cat in _WA_EXT_MAP.items():
        if re.search(rf"\b{word}s?\b", low):
            ft = cat
            break

    topic_toks = [t for t in words if t not in _WA_NOISE_WORDS]
    topic_q = " ".join(topic_toks).strip()
    if not topic_q and not ft:
        return None
    return {"query": topic_q or ft, "file_type": ft, "raw_filename": ""}


def resolve_numbered_file_choice(incoming_text: str, options: list[str]) -> str | None:
    """Resolve a reply like '2', '2nd', 'second', or partial filename against pending numbered file options."""
    opts = [str(o).strip() for o in (options or []) if str(o).strip()]
    if not opts:
        return None
    clean = " ".join(str(incoming_text or "").strip().lower().split())
    if not clean:
        return None
    # Direct numeric / ordinal selection.
    m_num = re.fullmatch(r"(?:option|file|no\.?|number|#)?\s*([1-9])(?:st|nd|rd|th)?(?:\s+one)?\.?", clean)
    if m_num:
        idx = int(m_num.group(1)) - 1
        if 0 <= idx < len(opts):
            return opts[idx]
    word_map = {"first": 0, "one": 0, "second": 1, "two": 1, "third": 2, "three": 2, "last": len(opts) - 1}
    cleaned_w = re.sub(r"^(?:the\s+|send\s+|share\s+|give\s+)+", "", clean)
    cleaned_w = re.sub(r"\s+(?:one|file|pls|plz|please|bro|ra)$", "", cleaned_w).strip()
    if cleaned_w in word_map:
        idx = word_map[cleaned_w]
        if 0 <= idx < len(opts):
            return opts[idx]
    # Exact or unique token match against option filenames.
    for opt in opts:
        if clean == opt.lower() or clean == os.path.splitext(opt)[0].lower():
            return opt
    toks = [t for t in re.findall(r"[a-z0-9]+", clean) if t not in _WA_NOISE_WORDS and len(t) >= 2]
    if toks:
        scored = []
        for opt in opts:
            o_low = opt.lower()
            hits = sum(1 for t in toks if t in o_low)
            if hits == len(toks):
                scored.append(opt)
        if len(scored) == 1:
            return scored[0]
    return None


def parse_numbered_options_from_message(text: str) -> list[str]:
    """Extract filenames from a prior clarification message like '1) A.pdf, 2) B.docx, 3) C.pdf'."""
    if not text or "multiple files match" not in text.lower():
        return []
    found = re.findall(rf"\b[1-9]\)\s*([^,\n]+?\.{_WA_EXT_PATTERN})\b", text, re.IGNORECASE)
    return [x.strip() for x in found if x.strip()]


def extract_filename_from_reply_text(reply_text: str) -> str | None:
    """Intercept SEND_FILE:<q> or LLM replies that just pasted a filename instead of attaching the file."""
    txt = " ".join(str(reply_text or "").strip().split())
    if not txt:
        return None
    if txt.upper().startswith("SEND_FILE:"):
        q = txt.split(":", 1)[1].strip().strip("\"'")
        return q or None
    low = txt.lower()
    m_fn = re.search(rf"([a-z0-9][a-z0-9_\-\s]{{1,90}}?\.{_WA_EXT_PATTERN})\b", txt, re.IGNORECASE)
    if not m_fn:
        return None
    raw_fn = m_fn.group(1).strip()
    # Strip leading phrasing like 'Here is the file: Foo.pdf' or 'Here is the Stockifu documentation: Foo.pdf'
    if ":" in raw_fn:
        raw_fn = raw_fn.rsplit(":", 1)[-1].strip()
    raw_fn = re.sub(
        r"^(?:here\s+(?:is|'s)\s+(?:the\s+|your\s+)?(?:file|doc|document|pdf|resume)\s*[:\-]?\s*|"
        r"(?:sending|attached|sharing|sent)\s*[:\-]?\s*)",
        "",
        raw_fn,
        flags=re.IGNORECASE,
    ).strip()
    # Trigger only when the reply is clearly attempting to hand over a file (not just casually mentioning a file extension).
    is_handoff = bool(re.search(r"\b(?:here\s+is|here's|sending|attached|sharing|sent\s+(?:the|your))\b", low))
    is_bare = len(txt) <= len(raw_fn) + 6
    if (is_handoff or is_bare) and raw_fn:
        return raw_fn
    return None


DOWNLOAD_TOOLS = [
    {
        "name": "organize_downloads",
        "description": "Sort loose Downloads files into category folders (skips temp/secret files). Always preview first, ask user, then apply with confirm=True; supports undo.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "'preview' | 'apply' | 'undo'."},
                "confirm": {"type": "BOOLEAN", "description": "Required True when action='apply' after user confirms."},
                "categories": {"type": "STRING", "description": "Optional comma-separated categories (PDFs,Images,Archives,Documents,Videos,Audio,Installers)."},
            },
            "required": ["action"],
        },
    },
]
