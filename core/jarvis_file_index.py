"""Read-only, permission-scoped local file & document content indexer.

Supports searching by filename OR text content inside PDF, Word (.docx),
PowerPoint (.pptx), Excel (.xlsx), text/Markdown/CSV/JSON, and source code files
across explicitly allowed folders only. Never reads sensitive files or secrets.
"""
from __future__ import annotations

import difflib
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from typing import Callable

import jarvis_embeddings as _emb_mod
import jarvis_file_dialog as file_dlg

DOC_EXTS = frozenset({".pdf", ".docx", ".pptx", ".xlsx"})
IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv"})
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS
HUMAN_TEXT_EXTS = frozenset({".txt", ".md", ".markdown", ".rst", ".csv", ".tsv"})
CONFIG_DATA_EXTS = frozenset({".log", ".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg"})
TEXT_EXTS = HUMAN_TEXT_EXTS | CONFIG_DATA_EXTS
CODE_EXTS = frozenset({
    ".py", ".pyw", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs",
    ".php", ".rb", ".swift", ".scala", ".sql", ".html", ".htm", ".css",
    ".scss", ".sh", ".ps1", ".bat", ".r", ".dart",
})
# Index & vectorize ONLY human-readable documents, prose/CSV notes, and media (no source code, JSON, configs, or logs).
EMBED_EXTS = DOC_EXTS | HUMAN_TEXT_EXTS | IMAGE_EXTS
INDEXED_EXTS = DOC_EXTS | HUMAN_TEXT_EXTS | MEDIA_EXTS

IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "env", "dist", "build", "target", ".next", ".nuxt", "out", "bin", "obj",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".jarvis_deps",
    ".jarvis_chrome_profile", "site-packages", "coverage",
})

# Never execute binaries/scripts via os.startfile when asked to "open" a file.
BLOCKED_OPEN_EXTS = frozenset({
    ".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".wsf", ".wsh",
    ".msi", ".msp", ".scr", ".reg", ".pif", ".hta", ".jar", ".lnk", ".cpl",
})
EDITOR_OPEN_EXTS = CODE_EXTS | frozenset({".json", ".yaml", ".yml", ".toml", ".xml", ".ini", ".cfg", ".log"})

MAX_DOC_BYTES = 15 * 1024 * 1024
MAX_TEXT_BYTES = 512 * 1024
MAX_MEDIA_BYTES = 2 * 1024 * 1024 * 1024  # Videos indexed by filename only — zero file bytes read.
MAX_OCR_IMAGE_BYTES = 10 * 1024 * 1024
MAX_OCR_PDF_PAGES = 5
MAX_OCR_TEXT_CHARS = 24_000
MAX_OCR_DIM = 2000
MIN_OCR_DIM = 64
SCANNED_PDF_MIN_CHARS = 40
OCR_SCAN_PAUSE_S = 0.04
MAX_TEXT_CHARS = 120_000
MAX_PDF_PAGES = 60
MAX_XLSX_SHEETS = 10
MAX_XLSX_ROWS = 200
MAX_XLSX_COLS = 30
MAX_SCAN_FILES = 3000

_STOP_WORDS = frozenset({
    "the", "a", "an", "of", "in", "on", "to", "for", "with", "about", "from",
    "and", "or", "is", "are", "was", "my", "me", "find", "open", "share", "send",
    "file", "document", "doc", "pdf", "word", "ppt", "pptx", "excel", "xlsx",
    "image", "photo", "pic", "picture", "video", "clip", "media",
    "code", "script", "that", "this", "called", "named", "mentions", "mentioning",
    "containing", "contains", "has", "have", "year", "yr", "sem", "semester",
})
_SPOKEN_NUMS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "first": "1", "1st": "1", "second": "2", "2nd": "2", "third": "3", "3rd": "3",
    "fourth": "4", "4th": "4", "fifth": "5", "5th": "5", "sixth": "6", "6th": "6",
    "ii": "2", "iii": "3", "iv": "4",
}
_DEGREE_COMPACT_RE = re.compile(r"\b([bm])\s*\.?\s*tech\b", re.IGNORECASE)
_EXT_ALIASES = {
    "pdf": ".pdf", "pdfs": ".pdf",
    "word": ".docx", "doc": ".docx", "docs": ".docx", "docx": ".docx",
    "ppt": ".pptx", "pptx": ".pptx", "powerpoint": ".pptx", "slides": ".pptx",
    "excel": ".xlsx", "xlsx": ".xlsx", "sheet": ".xlsx", "spreadsheet": ".xlsx",
    "txt": ".txt", "text": ".txt", "note": ".txt", "notes": ".txt",
    "md": ".md", "markdown": ".md",
    "py": ".py", "python": ".py",
    "js": ".js", "javascript": ".js",
    "ts": ".ts", "typescript": ".ts",
    "json": ".json", "csv": ".csv", "sql": ".sql", "html": ".html", "css": ".css",
    "java": ".java", "cpp": ".cpp", "c": ".c", "go": ".go", "rs": ".rs", "rust": ".rs",
    "png": ".png", "jpg": ".jpg", "jpeg": ".jpeg", "webp": ".webp", "gif": ".gif", "bmp": ".bmp", "heic": ".heic",
    "mp4": ".mp4", "mov": ".mov", "mkv": ".mkv", "avi": ".avi", "webm": ".webm", "m4v": ".m4v", "wmv": ".wmv",
}
_EXT_GROUPS = {
    "image": IMAGE_EXTS, "images": IMAGE_EXTS, "photo": IMAGE_EXTS, "photos": IMAGE_EXTS,
    "pic": IMAGE_EXTS, "pics": IMAGE_EXTS, "picture": IMAGE_EXTS, "pictures": IMAGE_EXTS,
    "screenshot": IMAGE_EXTS, "screenshots": IMAGE_EXTS,
    "video": VIDEO_EXTS, "videos": VIDEO_EXTS, "clip": VIDEO_EXTS, "clips": VIDEO_EXTS,
    "movie": VIDEO_EXTS, "movies": VIDEO_EXTS,
    "media": MEDIA_EXTS,
}
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|api[_\-]?key|secret[_\-]?key|access[_\-]?token|auth[_\-]?token|client[_\-]?secret)"
    r"(\s*[:=]\s*['\"]?)([^\s'\",;]{4,})"
)
_OTP_CONTEXT_RE = re.compile(
    r"\b(?:otp|one[- ]time(?: password)?|verification code|security code|login code|auth code|passcode|pin)\b",
    re.I,
)
_OTP_CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")
_OCR_PDF_TAG_RE = re.compile(r"\[Page \d+ OCR\]")


def _mask_otp_lines(text: str) -> str:
    """Redact 4-8 digit codes only on lines containing OTP/verification/passcode/PIN keywords."""
    if not text or not _OTP_CONTEXT_RE.search(text):
        return text
    lines = text.splitlines(keepends=True)
    return "".join(
        _OTP_CODE_RE.sub("[REDACTED_CODE]", ln) if _OTP_CONTEXT_RE.search(ln) else ln
        for ln in lines
    )


def _resolve_time_bounds(time_filter: str) -> tuple[float | None, float | None]:
    """Return (min_mtime, max_mtime) epoch bounds for 'today', 'yesterday', 'recent', 'week', 'month'."""
    tf = " ".join(str(time_filter or "").strip().lower().split())
    if not tf:
        return None, None
    import datetime as _dt
    now = _dt.datetime.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if tf in ("today", "this day"):
        return today_start.timestamp(), None
    if tf == "yesterday":
        y_start = today_start - _dt.timedelta(days=1)
        return y_start.timestamp(), today_start.timestamp()
    if tf in ("recent", "recently", "latest", "last 24h", "24h"):
        return (now - _dt.timedelta(hours=24)).timestamp(), None
    if tf in ("week", "this week", "last week", "7d", "last 7 days"):
        return (now - _dt.timedelta(days=7)).timestamp(), None
    if tf in ("month", "this month", "last month", "30d", "last 30 days"):
        return (now - _dt.timedelta(days=30)).timestamp(), None
    return None, None


def mask_sensitive_text(text: str) -> str:
    """Mask known API keys, key=value secrets, and contextual OTP codes before caching/returning text."""
    out = file_dlg._mask_secret_text(text or "")
    out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
    return _mask_otp_lines(out)


def default_allowed_folders() -> list[str]:
    """Return deduplicated existing user Documents/Downloads/Desktop/Pictures/Videos folders (OneDrive-aware)."""
    candidates: list[pathlib.Path] = []
    for alias in ("documents", "downloads", "desktop", "pictures", "videos"):
        try:
            d = file_dlg._resolve_folder_alias(alias)
            if d is not None:
                candidates.append(d)
        except Exception:
            continue
    home = pathlib.Path.home()
    for sub in ("Documents", "Downloads", "Desktop", "Pictures", "Videos"):
        candidates.append(home / sub)
    seen: set[str] = set()
    out: list[str] = []
    for p in candidates:
        try:
            rp = p.resolve()
            if not rp.is_dir():
                continue
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                out.append(str(rp))
        except Exception:
            continue
    return out


def normalize_folder_list(folders: list[str] | tuple[str, ...] | None) -> list[str]:
    """Resolve and deduplicate folder paths while rejecting non-directory or root-drive entries."""
    if folders is None:
        return default_allowed_folders()
    seen: set[str] = set()
    out: list[str] = []
    for raw in folders:
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            rp = pathlib.Path(s).expanduser().resolve()
            # Never allow indexing an entire drive root (e.g. C:\) accidentally.
            if rp == rp.parent or not rp.is_dir():
                continue
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                out.append(str(rp))
        except Exception:
            continue
    return out


def _is_ignored_dir(name: str) -> bool:
    low = (name or "").strip().lower()
    return not low or low.startswith(".") or low in IGNORED_DIRS


def _has_ignored_ancestor(path: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        rel_parts = path.resolve().relative_to(root.resolve()).parts[:-1]
    except Exception:
        return False
    return any(_is_ignored_dir(part) for part in rel_parts)


def is_path_within_roots(path: pathlib.Path, roots: list[str]) -> bool:
    try:
        rp = path.resolve()
    except Exception:
        return False
    rp_norm = os.path.normcase(str(rp))
    for root in roots:
        try:
            rr = pathlib.Path(root).resolve()
            rr_norm = os.path.normcase(str(rr))
            if rp_norm == rr_norm or rp_norm.startswith(rr_norm.rstrip("\\/") + os.sep):
                return True
        except Exception:
            continue
    return False


def is_sensitive_file(path: pathlib.Path) -> bool:
    if file_dlg._is_sensitive_path(path):
        return True
    name_low = path.name.lower()
    return any(tok in name_low for tok in ("token", "private_key", "passwords", "keystore"))


_SPELLING_GROUPS = (
    ("license", "licence"),
    ("aadhar", "aadhaar", "adhar"),
    ("color", "colour"),
    ("favor", "favour"),
    ("favorite", "favourite"),
    ("center", "centre"),
    ("program", "programme"),
    ("catalog", "catalogue"),
    ("defense", "defence"),
    ("organization", "organisation"),
    ("analyze", "analyse"),
    ("authorize", "authorise"),
    ("recognize", "recognise"),
    ("cheque", "check"),
)
_SPELLING_VARIANTS: dict[str, tuple[str, ...]] = {
    word: group for group in _SPELLING_GROUPS for word in group
}


def _token_variants(tok: str) -> tuple[str, ...]:
    return _SPELLING_VARIANTS.get(tok, (tok,))


def _norm_text(text: str) -> str:
    s = _DEGREE_COMPACT_RE.sub(r"\1tech", (text or "").casefold())
    raw = re.sub(r"[^a-z0-9]+", " ", s).strip()
    if not raw:
        return ""
    tokens = [_SPOKEN_NUMS.get(t, t) for t in raw.split()]
    # Only convert Roman 'i' -> '1' when paired with a year/degree token (avoid touching pronoun 'i').
    if any(t in ("btech", "mtech", "2", "3", "4", "course") for t in tokens):
        tokens = ["1" if t == "i" else t for t in tokens]
    return " ".join(tokens)


def _compact_norm(text: str) -> str:
    return _norm_text(text).replace(" ", "")


def _normalize_file_types(file_types: list[str] | str | None) -> set[str]:
    if not file_types:
        return set()
    if isinstance(file_types, str):
        items = re.split(r"[,;\s]+", file_types)
    else:
        items = list(file_types)
    out: set[str] = set()
    for it in items:
        s = str(it or "").strip().lower()
        if not s:
            continue
        if s in _EXT_GROUPS:
            out.update(_EXT_GROUPS[s])
        elif s in _EXT_ALIASES:
            out.add(_EXT_ALIASES[s])
        elif s.startswith(".") and s in INDEXED_EXTS:
            out.add(s)
        elif ("." + s) in INDEXED_EXTS:
            out.add("." + s)
    return out


def _prepare_ocr_image(img):
    """Normalize, reject tiny icons, downscale large images, and apply light autocontrast for local OCR."""
    from PIL import Image, ImageOps

    w, h = img.size
    if min(w, h) < MIN_OCR_DIM:
        return None
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        img = bg
    elif img.mode != "RGB" and img.mode != "L":
        img = img.convert("RGB")
    if max(w, h) > MAX_OCR_DIM:
        scale = MAX_OCR_DIM / float(max(w, h))
        new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
        img = img.resize(new_size, resample)
    gray = img.convert("L")
    return ImageOps.autocontrast(gray, cutoff=1)


def _run_ocr_on_image(img, ocr_fn: Callable[[object], str | None]) -> str | None:
    """Run injected local OCR callback on a prepared PIL image. Returns None on transient error."""
    prepared = _prepare_ocr_image(img)
    if prepared is None:
        return ""
    try:
        res = ocr_fn(prepared)
    except Exception:
        return None
    if res is None:
        return None
    return str(res).strip()


def _ocr_image_file(path: pathlib.Path, ocr_fn: Callable[[object], str | None] | None) -> tuple[str, bool]:
    """Extract bounded OCR text from an image file. Returns (text, ocr_done)."""
    if ocr_fn is None:
        return "", False
    try:
        st = path.stat()
    except OSError:
        return "", False
    if st.st_size <= 0 or st.st_size > MAX_OCR_IMAGE_BYTES:
        return "", True
    try:
        from PIL import Image
        with Image.open(str(path)) as im:
            raw = _run_ocr_on_image(im, ocr_fn)
    except Exception:
        return "", True
    if raw is None:
        return "", False
    return raw[:MAX_OCR_TEXT_CHARS], True


def _extract_pdf(path: pathlib.Path, ocr_fn: Callable[[object], str | None] | None = None) -> tuple[str, bool]:
    chunks: list[str] = []
    total = 0
    fitz_ok = False
    try:
        import fitz  # PyMuPDF
        try:
            fitz.TOOLS.mupdf_display_errors(False)
        except Exception:
            pass
        with fitz.open(str(path)) as doc:
            for idx, page in enumerate(doc):
                if idx >= MAX_PDF_PAGES or total >= MAX_TEXT_CHARS:
                    break
                txt = page.get_text("text") or ""
                if txt.strip():
                    piece = f"[Page {idx + 1}] {txt.strip()}"
                    chunks.append(piece)
                    total += len(piece)
        fitz_ok = True
    except Exception:
        pass

    native_text = "\n".join(chunks)[:MAX_TEXT_CHARS]
    if not fitz_ok:
        chunks = []
        total = 0
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            for idx, page in enumerate(reader.pages):
                if idx >= MAX_PDF_PAGES or total >= MAX_TEXT_CHARS:
                    break
                txt = page.extract_text() or ""
                if txt.strip():
                    piece = f"[Page {idx + 1}] {txt.strip()}"
                    chunks.append(piece)
                    total += len(piece)
            native_text = "\n".join(chunks)[:MAX_TEXT_CHARS]
        except Exception:
            return "", True

    if len("".join(native_text.split())) >= SCANNED_PDF_MIN_CHARS:
        return native_text, True
    if ocr_fn is None:
        return native_text, False

    ocr_chunks: list[str] = []
    ocr_total = 0
    ocr_succeeded_any = False
    ocr_attempted = 0
    try:
        import fitz
        from PIL import Image
        try:
            fitz.TOOLS.mupdf_display_errors(False)
        except Exception:
            pass
        with fitz.open(str(path)) as doc:
            for idx, page in enumerate(doc):
                if idx >= MAX_OCR_PDF_PAGES or ocr_total >= MAX_OCR_TEXT_CHARS:
                    break
                pix = page.get_pixmap(dpi=150, alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                ocr_attempted += 1
                page_txt = _run_ocr_on_image(img, ocr_fn)
                if page_txt is None:
                    continue
                ocr_succeeded_any = True
                if page_txt:
                    piece = f"[Page {idx + 1} OCR] {page_txt}"
                    ocr_chunks.append(piece)
                    ocr_total += len(piece)
    except Exception:
        return native_text, True
    if ocr_attempted > 0 and not ocr_succeeded_any:
        return native_text, False
    combined = "\n".join(ocr_chunks)[:MAX_OCR_TEXT_CHARS]
    return (combined or native_text), True


def _extract_docx(path: pathlib.Path) -> str:
    import docx
    d = docx.Document(str(path))
    chunks: list[str] = []
    total = 0
    for para in d.paragraphs:
        t = (para.text or "").strip()
        if t:
            chunks.append(t)
            total += len(t)
            if total >= MAX_TEXT_CHARS:
                break
    if total < MAX_TEXT_CHARS:
        for table in d.tables:
            for row in table.rows:
                vals = [" ".join((c.text or "").split()) for c in row.cells]
                line = " | ".join(v for v in vals if v)
                if line:
                    chunks.append(line)
                    total += len(line)
                    if total >= MAX_TEXT_CHARS:
                        break
            if total >= MAX_TEXT_CHARS:
                break
    return "\n".join(chunks)[:MAX_TEXT_CHARS]


def _extract_pptx(path: pathlib.Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(path))
    chunks: list[str] = []
    total = 0
    for s_idx, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                t = (shape.text_frame.text or "").strip()
                if t:
                    parts.append(t)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    vals = [" ".join((c.text or "").split()) for c in row.cells]
                    line = " | ".join(v for v in vals if v)
                    if line:
                        parts.append(line)
        if parts:
            piece = f"[Slide {s_idx}] " + " ".join(parts)
            chunks.append(piece)
            total += len(piece)
            if total >= MAX_TEXT_CHARS:
                break
    return "\n".join(chunks)[:MAX_TEXT_CHARS]


def _extract_xlsx(path: pathlib.Path) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    chunks: list[str] = []
    total = 0
    try:
        for s_idx, name in enumerate(wb.sheetnames):
            if s_idx >= MAX_XLSX_SHEETS or total >= MAX_TEXT_CHARS:
                break
            ws = wb[name]
            rows_txt: list[str] = []
            for r_idx, row in enumerate(ws.iter_rows(max_row=MAX_XLSX_ROWS, max_col=MAX_XLSX_COLS, values_only=True)):
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if vals:
                    rows_txt.append(" | ".join(vals))
            if rows_txt:
                piece = f"[Sheet: {name}] " + "\n".join(rows_txt)
                chunks.append(piece)
                total += len(piece)
    finally:
        wb.close()
    return "\n".join(chunks)[:MAX_TEXT_CHARS]


def _extract_plain(path: pathlib.Path) -> str:
    with open(path, "rb") as fh:
        raw = fh.read(MAX_TEXT_BYTES)
    if b"\x00" in raw[:4096]:
        return ""  # Skip binary files masquerading as text/code.
    return raw.decode("utf-8", errors="replace")[:MAX_TEXT_CHARS]


def _extract_text_ex(
    path: pathlib.Path,
    ocr_fn: Callable[[object], str | None] | None = None,
    ocr_enabled: bool = True,
) -> tuple[str, bool, bool]:
    """Extract bounded, secret-masked text. Returns (masked_text, ocr_done, ran_ocr)."""
    if is_sensitive_file(path):
        return "", True, False
    ext = path.suffix.lower()
    if ext in VIDEO_EXTS:
        return "", True, False
    if ext in IMAGE_EXTS:
        if not ocr_enabled or ocr_fn is None:
            return "", False, False
        raw, done = _ocr_image_file(path, ocr_fn)
        return mask_sensitive_text(raw)[:MAX_OCR_TEXT_CHARS], done, True
    try:
        st = path.stat()
    except OSError:
        return "", False, False
    limit = MAX_DOC_BYTES if ext in DOC_EXTS else MAX_TEXT_BYTES
    if st.st_size <= 0 or st.st_size > limit:
        return "", True, False
    try:
        if ext == ".pdf":
            active_ocr = ocr_fn if ocr_enabled else None
            text, ocr_done = _extract_pdf(path, ocr_fn=active_ocr)
            ran_ocr = bool(active_ocr is not None and _OCR_PDF_TAG_RE.search(text))
            return mask_sensitive_text(text)[:MAX_TEXT_CHARS], ocr_done, ran_ocr
        elif ext == ".docx":
            text = _extract_docx(path)
        elif ext == ".pptx":
            text = _extract_pptx(path)
        elif ext == ".xlsx":
            text = _extract_xlsx(path)
        elif ext in TEXT_EXTS or ext in CODE_EXTS:
            text = _extract_plain(path)
        else:
            return "", True, False
    except Exception:
        return "", True, False
    return mask_sensitive_text(text)[:MAX_TEXT_CHARS], True, False


def extract_text(
    path: pathlib.Path,
    ocr_fn: Callable[[object], str | None] | None = None,
    ocr_enabled: bool = True,
) -> str:
    """Safely extract bounded, secret-masked text from a supported document, code file, or OCR image."""
    text, _, _ = _extract_text_ex(path, ocr_fn=ocr_fn, ocr_enabled=ocr_enabled)
    return text


def _extract_snippet(text: str, query: str, tokens: list[str], max_chars: int = 260) -> str:
    clean = " ".join((text or "").split())
    if not clean:
        return ""
    low = clean.casefold()
    idx = -1
    q_clean = " ".join((query or "").casefold().split())
    if q_clean and q_clean in low:
        idx = low.find(q_clean)
    else:
        for tok in sorted(tokens, key=len, reverse=True):
            if len(tok) >= 2:
                pos = low.find(tok)
                if pos != -1:
                    idx = pos
                    break
    if idx == -1:
        return mask_sensitive_text(clean[:max_chars])
    half = max(60, max_chars // 2)
    start = max(0, idx - half)
    end = min(len(clean), idx + half)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return mask_sensitive_text(prefix + clean[start:end].strip() + suffix)


def _format_code_lines_snippet(text: str, query: str, tokens: list[str], max_chars: int = 1200) -> str:
    lines = (text or "").splitlines()
    if not lines:
        return ""
    q_low = (query or "").casefold().strip()
    hit_idx = -1
    if q_low:
        for i, line in enumerate(lines):
            if q_low in line.casefold():
                hit_idx = i
                break
    if hit_idx == -1 and tokens:
        best_hits = 0
        for i, line in enumerate(lines):
            ll = line.casefold()
            hits = sum(1 for t in tokens if len(t) >= 2 and t in ll)
            if hits > best_hits:
                best_hits = hits
                hit_idx = i
    if hit_idx == -1:
        chunk = [f"L{i + 1}: {ln}" for i, ln in enumerate(lines[:40])]
        return mask_sensitive_text("\n".join(chunk)[:max_chars])
    start = max(0, hit_idx - 4)
    end = min(len(lines), hit_idx + 12)
    chunk = [f"L{i + 1}: {lines[i]}" for i in range(start, end)]
    return mask_sensitive_text("\n".join(chunk)[:max_chars])


class FileIndex:
    """Thread-safe local SQLite index of allowed folders (read-only over user files)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._db_write_lock = threading.RLock()
        self._db_path: pathlib.Path | None = None
        self._allowed: list[str] = []
        self._on_folders_change: Callable[[list[str]], None] | None = None
        self._enabled = False
        self._scanning = False
        self._last_scan_ts = 0.0
        self._observer = None
        self._watch_timer: threading.Timer | None = None
        self._pending_paths: set[str] = set()
        self._pending_lock = threading.Lock()
        self._ocr_fn: Callable[[object], str | None] | None = None
        self._ocr_enabled: bool = os.getenv("JARVIS_FILE_INDEX_OCR", "1").strip() != "0"

    def set_ocr_fn(self, fn: Callable[[object], str | None] | None) -> None:
        with self._lock:
            self._ocr_fn = fn

    def set_ocr_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._ocr_enabled = bool(enabled)
            return self._ocr_enabled

    def is_ocr_enabled(self) -> bool:
        with self._lock:
            return self._ocr_enabled

    def enable(
        self,
        db_path: pathlib.Path | str | None = None,
        allowed_folders: list[str] | None = None,
        on_folders_change: Callable[[list[str]], None] | None = None,
    ) -> dict:
        with self._lock:
            self._allowed = normalize_folder_list(allowed_folders)
            self._on_folders_change = on_folders_change
            if db_path is not None:
                self._db_path = pathlib.Path(db_path)
            else:
                import jarvis_config
                self._db_path = jarvis_config.get_user_config_dir() / "file_index.db"
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._enabled = True
            self._init_db_locked()
        return self.status()

    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def _connect(self, set_wal: bool = False) -> sqlite3.Connection:
        assert self._db_path is not None
        conn = sqlite3.connect(str(self._db_path), timeout=15.0)
        conn.execute("PRAGMA busy_timeout=15000;")
        if set_wal:
            conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _run_db_write(self, conn: sqlite3.Connection, write_fn: Callable[[], object], retries: int = 4):
        """Serialize SQLite writes in-process and retry transient locked/busy errors."""
        last_exc: sqlite3.OperationalError | None = None
        for attempt in range(retries + 1):
            with self._db_write_lock:
                try:
                    res = write_fn()
                    conn.commit()
                    return res
                except sqlite3.OperationalError as exc:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    msg = str(exc).lower()
                    if ("locked" in msg or "busy" in msg) and attempt < retries:
                        last_exc = exc
                    else:
                        raise
            time.sleep(0.25 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
        return None

    def _init_db_locked(self) -> None:
        with self._db_write_lock:
            conn = self._connect(set_wal=True)
            try:
                self._init_db_schema(conn)
            finally:
                conn.close()

    def _init_db_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_contents (
                path TEXT PRIMARY KEY,
                content_text TEXT NOT NULL,
                content_norm TEXT NOT NULL,
                ocr_done INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_embeddings (
                path TEXT PRIMARY KEY,
                model TEXT NOT NULL,
                mtime REAL NOT NULL,
                vec BLOB NOT NULL,
                vec_kind TEXT NOT NULL DEFAULT 'text'
            )
            """
        )
        fe_cols = [r[1] for r in conn.execute("PRAGMA table_info(file_embeddings)").fetchall()]
        if fe_cols and "vec_kind" not in fe_cols:
            conn.execute("ALTER TABLE file_embeddings ADD COLUMN vec_kind TEXT NOT NULL DEFAULT 'text'")
        fc_cols = [r[1] for r in conn.execute("PRAGMA table_info(file_contents)").fetchall()]
        if fc_cols and "ocr_done" not in fc_cols:
            conn.execute("ALTER TABLE file_contents ADD COLUMN ocr_done INTEGER NOT NULL DEFAULT 0")
        cols = [r[1] for r in conn.execute("PRAGMA table_info(files)").fetchall()]
        if not cols:
            conn.execute(
                """
                CREATE TABLE files (
                    path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    stem TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    name_norm TEXT NOT NULL,
                    indexed_at REAL NOT NULL
                )
                """
            )
        elif "content_text" in cols or "content_norm" in cols:
            # One-time safe migration: move heavy text blobs into file_contents so filename scans stay <50ms.
            conn.execute(
                """
                INSERT OR REPLACE INTO file_contents (path, content_text, content_norm)
                SELECT path, content_text, content_norm FROM files
                """
            )
            conn.execute(
                """
                CREATE TABLE files_new (
                    path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    stem TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    name_norm TEXT NOT NULL,
                    indexed_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                INSERT INTO files_new (path, name, stem, ext, folder, size, mtime, name_norm, indexed_at)
                SELECT path, name, stem, ext, folder, size, mtime, name_norm, indexed_at FROM files
                """
            )
            conn.execute("DROP TABLE files")
            conn.execute("ALTER TABLE files_new RENAME TO files")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext)")
        conn.commit()

    def set_allowed_folders(self, folders: list[str] | None, notify: bool = True) -> list[str]:
        normed = normalize_folder_list(folders)
        with self._lock:
            self._allowed = normed
            cb = self._on_folders_change if notify else None
            enabled = self._enabled
        if cb is not None:
            try:
                cb(list(normed))
            except Exception:
                pass
        if enabled:
            self._prune_disallowed()
            self.restart_watcher()
        return list(normed)

    def get_allowed_folders(self) -> list[str]:
        with self._lock:
            if not self._enabled and not self._allowed:
                return default_allowed_folders()
            return list(self._allowed)

    def add_folder(self, folder: str) -> dict:
        s = str(folder or "").strip()
        if not s:
            return {"ok": False, "error": "Folder path is empty."}
        try:
            rp = pathlib.Path(s).expanduser().resolve()
        except Exception:
            return {"ok": False, "error": f"Invalid folder path: {folder}"}
        if not rp.is_dir():
            return {"ok": False, "error": f"Folder does not exist: {rp}"}
        if rp == rp.parent:
            return {"ok": False, "error": "Refusing to index an entire drive root. Choose a specific subfolder."}
        current = self.get_allowed_folders()
        if os.path.normcase(str(rp)) not in {os.path.normcase(x) for x in current}:
            current.append(str(rp))
        updated = self.set_allowed_folders(current)
        return {"ok": True, "added": str(rp), "allowed_folders": updated}

    def remove_folder(self, folder: str) -> dict:
        target_key = os.path.normcase(str(pathlib.Path(folder).resolve())) if folder else ""
        current = self.get_allowed_folders()
        updated = [f for f in current if os.path.normcase(f) != target_key]
        self.set_allowed_folders(updated)
        return {"ok": True, "removed": str(folder), "allowed_folders": updated}

    def _prune_disallowed(self) -> int:
        with self._lock:
            if not self._enabled:
                return 0
            roots = list(self._allowed)
            conn = self._connect()
            try:
                rows = conn.execute("SELECT path FROM files").fetchall()
                to_del = []
                for (p_str,) in rows:
                    p = pathlib.Path(p_str)
                    if is_sensitive_file(p) or not p.is_file() or not is_path_within_roots(p, roots):
                        to_del.append((p_str,))
                if to_del:
                    def _del():
                        conn.executemany("DELETE FROM files WHERE path = ?", to_del)
                        conn.executemany("DELETE FROM file_contents WHERE path = ?", to_del)
                    self._run_db_write(conn, _del)
                return len(to_del)
            finally:
                conn.close()

    def clear_index(self) -> int:
        with self._lock:
            if not self._enabled:
                return 0
            conn = self._connect()
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                def _clear():
                    conn.execute("DELETE FROM files")
                    conn.execute("DELETE FROM file_contents")
                self._run_db_write(conn, _clear)
                return int(cnt)
            finally:
                conn.close()

    def _index_single_file(
        self,
        conn: sqlite3.Connection,
        path: pathlib.Path,
        roots: list[str],
        existing: dict[str, tuple[int, float, int]],
        ocr_fn: Callable[[object], str | None] | None = None,
        ocr_enabled: bool = True,
    ) -> tuple[str, bool]:
        ext = path.suffix.lower()
        if ext not in INDEXED_EXTS or is_sensitive_file(path):
            return "skipped", False
        try:
            st = path.stat()
        except OSError:
            return "skipped", False
        size_limit = MAX_MEDIA_BYTES if ext in MEDIA_EXTS else (MAX_DOC_BYTES if ext in DOC_EXTS else MAX_TEXT_BYTES)
        if st.st_size <= 0 or st.st_size > size_limit:
            return "skipped", False
        key = str(path.resolve())
        prev = existing.get(key)
        needs_ocr_retry = bool(
            ocr_enabled
            and ocr_fn is not None
            and (ext in IMAGE_EXTS or ext == ".pdf")
            and (prev is None or prev[2] == 0)
        )
        if prev is not None and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 0.001 and not needs_ocr_retry:
            return "unchanged", False
        content, ocr_done, ran_ocr = _extract_text_ex(path, ocr_fn=ocr_fn, ocr_enabled=ocr_enabled)
        name_norm = _norm_text(f"{path.stem} {path.name} {path.parent.name}")
        content_norm = _norm_text(content)
        now_ts = time.time()

        def _upsert():
            conn.execute(
                """
                INSERT INTO files (path, name, stem, ext, folder, size, mtime, name_norm, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name,
                    stem=excluded.stem,
                    ext=excluded.ext,
                    folder=excluded.folder,
                    size=excluded.size,
                    mtime=excluded.mtime,
                    name_norm=excluded.name_norm,
                    indexed_at=excluded.indexed_at
                """,
                (
                    key, path.name, path.stem, ext, str(path.parent),
                    int(st.st_size), float(st.st_mtime),
                    name_norm, now_ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO file_contents (path, content_text, content_norm, ocr_done)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    content_text=excluded.content_text,
                    content_norm=excluded.content_norm,
                    ocr_done=excluded.ocr_done
                """,
                (key, content, content_norm, 1 if ocr_done else 0),
            )

        # Commit immediately inside the write lock so no SQLite transaction stays open during OCR or I/O.
        self._run_db_write(conn, _upsert)
        return "indexed", ran_ocr

    def scan(self, force: bool = False, max_files: int = MAX_SCAN_FILES) -> dict:
        with self._lock:
            if not self._enabled:
                return {"ok": False, "error": "File index is not enabled."}
            if self._scanning:
                return {"ok": True, "busy": True, "note": "Scan already running."}
            self._scanning = True
            roots = list(self._allowed)
            ocr_fn = self._ocr_fn
            ocr_enabled = self._ocr_enabled
        t0 = time.monotonic()
        indexed = 0
        unchanged = 0
        removed = 0
        ocr_count = 0
        seen_paths: set[str] = set()
        try:
            conn = self._connect()
            try:
                existing = {} if force else {
                    r[0]: (int(r[1]), float(r[2]), int(r[3] or 0))
                    for r in conn.execute(
                        "SELECT f.path, f.size, f.mtime, COALESCE(c.ocr_done, 0) "
                        "FROM files f LEFT JOIN file_contents c ON c.path = f.path"
                    ).fetchall()
                }
                count_seen = 0
                for root_str in roots:
                    root = pathlib.Path(root_str)
                    if not root.is_dir():
                        continue
                    for cur_dir, dirs, filenames in os.walk(root):
                        dirs[:] = [d for d in dirs if not _is_ignored_dir(d)]
                        if count_seen >= max_files:
                            break
                        cur_p = pathlib.Path(cur_dir)
                        for fname in filenames:
                            if count_seen >= max_files:
                                break
                            fp = cur_p / fname
                            ext = fp.suffix.lower()
                            if ext not in INDEXED_EXTS or is_sensitive_file(fp):
                                continue
                            count_seen += 1
                            try:
                                rkey = str(fp.resolve())
                            except Exception:
                                continue
                            seen_paths.add(rkey)
                            try:
                                outcome, ran_ocr = self._index_single_file(
                                    conn, fp, roots, existing, ocr_fn=ocr_fn, ocr_enabled=ocr_enabled
                                )
                            except sqlite3.OperationalError as exc:
                                print(f"[FILE_INDEX] SQLite busy while indexing '{fp.name}': {exc}", flush=True)
                                continue
                            if outcome == "indexed":
                                indexed += 1
                                if ran_ocr:
                                    ocr_count += 1
                                    if OCR_SCAN_PAUSE_S > 0:
                                        time.sleep(OCR_SCAN_PAUSE_S)
                            elif outcome == "unchanged":
                                unchanged += 1
                # Delete rows that no longer exist, became sensitive, or left allowed roots.
                all_rows = [r[0] for r in conn.execute("SELECT path FROM files").fetchall()]
                stale = [(p,) for p in all_rows if p not in seen_paths]
                if stale:
                    def _delete_stale():
                        conn.executemany("DELETE FROM files WHERE path = ?", stale)
                        conn.executemany("DELETE FROM file_contents WHERE path = ?", stale)
                        conn.executemany("DELETE FROM file_embeddings WHERE path = ?", stale)
                        conn.executemany("DELETE FROM file_contents WHERE path = ?", stale)
                    try:
                        self._run_db_write(conn, _delete_stale)
                        removed = len(stale)
                    except sqlite3.OperationalError as exc:
                        print(f"[FILE_INDEX] SQLite busy while pruning stale rows: {exc}", flush=True)
                total = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            finally:
                conn.close()
            self._last_scan_ts = time.time()
            return {
                "ok": True,
                "indexed": indexed,
                "ocr_indexed": ocr_count,
                "unchanged": unchanged,
                "removed": removed,
                "total": total,
                "folders": len(roots),
                "elapsed_s": round(time.monotonic() - t0, 2),
            }
        finally:
            with self._lock:
                self._scanning = False

    def scan_async(self, force: bool = False) -> None:
        threading.Thread(target=self.scan, kwargs={"force": force}, name="JarvisFileIndexScan", daemon=True).start()

    def _flush_pending(self) -> None:
        with self._pending_lock:
            paths = list(self._pending_paths)
            self._pending_paths.clear()
            self._watch_timer = None
        if not paths:
            return
        with self._lock:
            if not self._enabled:
                return
            roots = list(self._allowed)
            ocr_fn = self._ocr_fn
            ocr_enabled = self._ocr_enabled
        try:
            conn = self._connect()
            try:
                for p_str in paths:
                    p = pathlib.Path(p_str)
                    try:
                        rp = p.resolve()
                    except Exception:
                        continue
                    key = str(rp)
                    if not rp.is_file() or is_sensitive_file(rp) or not is_path_within_roots(rp, roots):
                        def _del_one(k=key):
                            conn.execute("DELETE FROM files WHERE path = ?", (k,))
                            conn.execute("DELETE FROM file_contents WHERE path = ?", (k,))
                            conn.execute("DELETE FROM file_embeddings WHERE path = ?", (k,))
                        self._run_db_write(conn, _del_one)
                        continue
                    if _has_ignored_ancestor(rp, next(pathlib.Path(r) for r in roots if is_path_within_roots(rp, [r]))):
                        continue
                    self._index_single_file(conn, rp, roots, {}, ocr_fn=ocr_fn, ocr_enabled=ocr_enabled)
            finally:
                conn.close()
        except Exception:
            pass

    def _queue_watch_path(self, raw_path: str) -> None:
        if not raw_path:
            return
        p = pathlib.Path(raw_path)
        if p.suffix.lower() not in INDEXED_EXTS:
            return
        with self._pending_lock:
            self._pending_paths.add(raw_path)
            if self._watch_timer is not None:
                self._watch_timer.cancel()
            t = threading.Timer(1.0, self._flush_pending)
            t.daemon = True
            t.start()
            self._watch_timer = t

    def start_watcher(self) -> bool:
        with self._lock:
            if not self._enabled or self._observer is not None:
                return False
            roots = [r for r in self._allowed if pathlib.Path(r).is_dir()]
        if not roots:
            return False
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer

            index_self = self

            class _Handler(FileSystemEventHandler):
                def on_created(self, event):
                    if not event.is_directory:
                        index_self._queue_watch_path(str(event.src_path))

                def on_modified(self, event):
                    if not event.is_directory:
                        index_self._queue_watch_path(str(event.src_path))

                def on_deleted(self, event):
                    if not event.is_directory:
                        index_self._queue_watch_path(str(event.src_path))

                def on_moved(self, event):
                    if not event.is_directory:
                        index_self._queue_watch_path(str(event.src_path))
                        index_self._queue_watch_path(str(event.dest_path))

            observer = Observer()
            handler = _Handler()
            for r in roots:
                try:
                    observer.schedule(handler, r, recursive=True)
                except Exception:
                    continue
            observer.daemon = True
            observer.start()
            with self._lock:
                self._observer = observer
            return True
        except Exception:
            return False

    def stop_watcher(self) -> None:
        with self._pending_lock:
            if self._watch_timer is not None:
                self._watch_timer.cancel()
                self._watch_timer = None
            self._pending_paths.clear()
        with self._lock:
            obs = self._observer
            self._observer = None
        if obs is not None:
            try:
                obs.stop()
                obs.join(timeout=2.0)
            except Exception:
                pass

    def restart_watcher(self) -> None:
        self.stop_watcher()
        self.start_watcher()

    def status(self) -> dict:
        with self._lock:
            enabled = self._enabled
            roots = list(self._allowed)
            scanning = self._scanning
            last_scan = self._last_scan_ts
            watching = self._observer is not None
            ocr_enabled = self._ocr_enabled
            ocr_available = self._ocr_fn is not None
            count = 0
            if enabled:
                try:
                    conn = self._connect()
                    try:
                        count = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
                    finally:
                        conn.close()
                except Exception:
                    count = 0
        return {
            "ok": True,
            "enabled": enabled,
            "indexed_count": count,
            "allowed_folders": roots,
            "scanning": scanning,
            "watching": watching,
            "ocr_enabled": ocr_enabled,
            "ocr_available": ocr_available,
            "last_scan_ts": last_scan,
        }

    def validate_path(self, raw_path: str) -> tuple[pathlib.Path | None, str]:
        s = str(raw_path or "").strip()
        if not s:
            return None, "File path is required."
        try:
            p = pathlib.Path(s).expanduser().resolve()
        except Exception:
            return None, f"Invalid file path: {raw_path}"
        if is_sensitive_file(p):
            return None, f"Access blocked: '{p.name}' is treated as a sensitive/private file."
        roots = self.get_allowed_folders()
        if not is_path_within_roots(p, roots):
            return None, f"Access blocked: '{p}' is outside your allowed folders. Add its folder in Settings -> Files & Folders."
        if not p.is_file():
            return None, f"File not found: {p}"
        return p, ""

    @staticmethod
    def _score_filename(q_norm: str, q_compact: str, tokens: list[str], name: str, stem: str, name_norm: str) -> float:
        stem_norm = _norm_text(stem)
        stem_compact = stem_norm.replace(" ", "")
        name_tokens = set(name_norm.split())
        tok_in_name = sum(1 for t in tokens if t in name_norm) if tokens else 0
        name_score = 0.0
        if q_norm and (q_norm == stem_norm or q_norm == _norm_text(name)):
            name_score = 100.0
        elif q_compact and len(q_compact) >= 3 and q_compact == stem_compact:
            name_score = 95.0
        elif q_compact and len(q_compact) >= 4 and q_compact in stem_compact:
            name_score = 88.0
        elif tokens and tok_in_name == len(tokens):
            name_score = 82.0 + min(8.0, len(tokens) * 1.5)
        elif q_norm and len(q_norm) >= 4 and q_norm in name_norm:
            name_score = 80.0
        elif tokens and tok_in_name > 0:
            ratio = tok_in_name / len(tokens)
            if ratio >= 0.5:
                name_score = 52.0 + ratio * 22.0
        if q_compact and stem_compact and name_score < 88.0:
            fuzz = difflib.SequenceMatcher(None, q_compact, stem_compact).ratio()
            # High whole-stem similarity (e.g. 1-letter typo 'SDE-Intern-Jd' -> 'SRE-Intern-JD')
            # must beat partial token hits even when name_score >= 60.
            if fuzz >= 0.82:
                name_score = max(name_score, 50.0 + fuzz * 40.0)
            elif name_score < 60.0:
                if fuzz >= 0.72:
                    name_score = max(name_score, 50.0 + fuzz * 30.0)
                else:
                    best_tok = max((difflib.SequenceMatcher(None, q_compact, nt).ratio() for nt in name_tokens), default=0.0)
                    if best_tok >= 0.80:
                        name_score = max(name_score, 48.0 + best_tok * 24.0)
        return name_score

    def _live_filename_scan(
        self,
        roots: list[str],
        exts: set[str],
        folder_filter: str,
        seen_keys: set[str],
        q_norm: str,
        q_compact: str,
        tokens: list[str],
    ) -> list[dict]:
        """Fast metadata-only disk scan used while background content indexing is still running."""
        hits: list[dict] = []
        seen_count = 0
        for root_str in roots:
            root = pathlib.Path(root_str)
            if not root.is_dir():
                continue
            for cur_dir, dirs, filenames in os.walk(root):
                dirs[:] = [d for d in dirs if not _is_ignored_dir(d)]
                if seen_count >= MAX_SCAN_FILES:
                    break
                cur_p = pathlib.Path(cur_dir)
                fold_str = str(cur_p)
                if folder_filter and folder_filter not in fold_str.casefold():
                    continue
                for fname in filenames:
                    if seen_count >= MAX_SCAN_FILES:
                        break
                    fp = cur_p / fname
                    ext = fp.suffix.lower()
                    if ext not in INDEXED_EXTS or (exts and ext not in exts) or is_sensitive_file(fp):
                        continue
                    seen_count += 1
                    try:
                        rp = fp.resolve()
                    except Exception:
                        continue
                    rkey = os.path.normcase(str(rp))
                    if rkey in seen_keys:
                        continue
                    name_norm = _norm_text(f"{fp.stem} {fp.name} {cur_p.name}")
                    name_score = self._score_filename(q_norm, q_compact, tokens, fp.name, fp.stem, name_norm)
                    if name_score <= 0:
                        continue
                    if not exts and ext in DOC_EXTS:
                        name_score = min(100.0, name_score + 5.0)
                    try:
                        st = fp.stat()
                    except OSError:
                        continue
                    hits.append({
                        "path": str(rp),
                        "name": fp.name,
                        "ext": ext,
                        "folder": fold_str,
                        "size": int(st.st_size),
                        "mtime": round(float(st.st_mtime), 1),
                        "score": round(name_score, 1),
                        "matched_in": "filename (live)",
                        "snippet": "",
                    })
        return hits

    def set_embedding_keys_fn(self, keys_fn: Callable[[], list[str]] | None) -> None:
        with self._lock:
            self._embed_keys_fn = keys_fn

    def index_embeddings(self, keys: list[str] | None = None, max_items: int = 60, batch_size: int = 20) -> dict:
        """Compute & cache 256-dim Gemini Embedding 2 vectors for newly added/updated non-sensitive files."""
        if not _emb_mod.is_enabled():
            return {"ok": False, "error": "Semantic embeddings disabled.", "embedded": 0}
        with self._lock:
            if not self._enabled:
                return {"ok": False, "error": "File index is not enabled.", "embedded": 0}
            roots = list(self._allowed)
            k_fn = getattr(self, "_embed_keys_fn", None)
        eff_keys = list(keys) if keys is not None else (k_fn() if callable(k_fn) else [])
        if not eff_keys:
            return {"ok": False, "error": "No Gemini API keys available for embeddings.", "embedded": 0}
        cap = max(1, min(300, int(max_items or 60)))
        bsize = max(1, min(50, int(batch_size or 20)))
        conn = self._connect()
        embedded = 0
        model_used = ""
        try:
            # Remove any previously vectorized non-human-readable rows (code, JSON, configs, videos) before querying.
            embed_ph = ",".join("?" for _ in EMBED_EXTS)
            embed_list = tuple(sorted(EMBED_EXTS))
            doc_ph = ",".join("?" for _ in DOC_EXTS)
            doc_list = tuple(sorted(DOC_EXTS))
            rows = conn.execute(
                f"""
                SELECT f.path, f.name, f.ext, f.folder, f.mtime, COALESCE(c.content_text, '')
                FROM files f
                LEFT JOIN file_contents c ON c.path = f.path
                LEFT JOIN file_embeddings e ON e.path = f.path
                WHERE LOWER(f.ext) IN ({embed_ph})
                  AND (e.path IS NULL OR ABS(e.mtime - f.mtime) > 0.01)
                ORDER BY CASE WHEN LOWER(f.ext) IN ({doc_ph}) THEN 0 ELSE 1 END, f.mtime DESC
                LIMIT ?
                """,
                (*embed_list, *doc_list, cap),
            ).fetchall()
            text_todo: list[tuple[str, float, str]] = []
            image_todo: list[tuple[str, float, str, pathlib.Path]] = []
            for p_str, name, ext, fold, mtime, ctext in rows:
                fp = pathlib.Path(p_str)
                ext_low = str(ext or fp.suffix).lower()
                if ext_low not in EMBED_EXTS or is_sensitive_file(fp) or not is_path_within_roots(fp, roots):
                    continue
                raw_txt = str(ctext or "").strip()
                hint_txt = f"FILE: {name}\nFOLDER: {pathlib.Path(fold).name}"
                # Use native multimodal image embedding for non-textual photos/graphics (sparse/empty OCR).
                if ext_low in IMAGE_EXTS and len(raw_txt) < 40:
                    image_todo.append((p_str, float(mtime), hint_txt, fp))
                else:
                    safe_txt = mask_sensitive_text(raw_txt[:1500])
                    text_todo.append((p_str, float(mtime), f"{hint_txt}\n{safe_txt}".strip()))

            for i in range(0, len(text_todo), bsize):
                chunk = text_todo[i:i + bsize]
                vecs, m_name = _emb_mod.batch_embed_texts(
                    [c[2] for c in chunk],
                    eff_keys,
                    task_type="RETRIEVAL_DOCUMENT",
                )
                if not vecs:
                    break
                model_used = m_name
                upserts = [
                    (p_str, m_name, mtime, _emb_mod.pack_vec(vec), "text")
                    for (p_str, mtime, _), vec in zip(chunk, vecs)
                ]
                def _write_batch(u=upserts):
                    conn.executemany(
                        "INSERT OR REPLACE INTO file_embeddings(path, model, mtime, vec, vec_kind) VALUES (?, ?, ?, ?, ?)",
                        u,
                    )
                self._run_db_write(conn, _write_batch)
                embedded += len(upserts)

            img_embedded = 0
            for p_str, mtime, hint_txt, fp in image_todo:
                img_b64 = _emb_mod.image_to_embed_jpeg_b64(fp)
                if not img_b64:
                    continue
                vec, m_name = _emb_mod.embed_image_multimodal(img_b64, hint_txt, eff_keys)
                if not vec:
                    break
                model_used = m_name
                row_u = (p_str, m_name, mtime, _emb_mod.pack_vec(vec), "image")
                def _write_img(r=row_u):
                    conn.execute(
                        "INSERT OR REPLACE INTO file_embeddings(path, model, mtime, vec, vec_kind) VALUES (?, ?, ?, ?, ?)",
                        r,
                    )
                self._run_db_write(conn, _write_img)
                embedded += 1
                img_embedded += 1
        finally:
            conn.close()
        return {"ok": True, "embedded": embedded, "images_embedded": img_embedded, "model": model_used}

    def index_embeddings_async(self, keys: list[str] | None = None, max_items: int = 60) -> None:
        threading.Thread(
            target=self.index_embeddings,
            kwargs={"keys": keys, "max_items": max_items},
            name="JarvisFileEmbeddings",
            daemon=True,
        ).start()

    def search(
        self,
        query: str,
        file_types: list[str] | str | None = None,
        folder: str = "",
        limit: int = 8,
        time_filter: str = "",
        semantic: bool = True,
        keys: list[str] | None = None,
    ) -> dict:
        raw_q = " ".join(str(query or "").strip().split())
        if not raw_q:
            return {"ok": False, "error": "Provide a file name or content phrase to search for."}
        with self._lock:
            if not self._enabled:
                return {"ok": False, "error": "File index is not initialized yet."}
            roots = list(self._allowed)
            scanning = self._scanning
        exts = _normalize_file_types(file_types)
        q_norm = _norm_text(raw_q)
        q_compact = q_norm.replace(" ", "")
        all_tokens = q_norm.split()
        tokens = [t for t in all_tokens if t not in _STOP_WORDS] or all_tokens
        folder_filter = (folder or "").strip().casefold()
        min_mtime, max_mtime = _resolve_time_bounds(time_filter)
        limit = max(1, min(15, int(limit or 8)))
        prefer_docs = not exts

        where_parts: list[str] = []
        base_params: list = []
        if exts:
            placeholders = ",".join("?" for _ in exts)
            where_parts.append(f"ext IN ({placeholders})")
            base_params.extend(sorted(exts))
        if min_mtime is not None:
            where_parts.append("mtime >= ?")
            base_params.append(min_mtime)
        if max_mtime is not None:
            where_parts.append("mtime < ?")
            base_params.append(max_mtime)
        base_where = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""

        content_tokens = [t for t in tokens if len(t) >= 2]
        content_candidates: dict[str, tuple] = {}
        conn = self._connect()
        try:
            total_indexed = int(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            meta_rows = conn.execute(
                f"SELECT path, name, stem, ext, folder, size, mtime, name_norm FROM files{base_where}",
                base_params,
            ).fetchall()

            scored_map: dict[str, dict] = {}
            seen_keys: set[str] = set()
            for p_str, name, stem, ext, fold, size, mtime, _stored_name_norm in meta_rows:
                seen_keys.add(os.path.normcase(p_str))
                if folder_filter and folder_filter not in fold.casefold():
                    continue
                fp = pathlib.Path(p_str)
                if is_sensitive_file(fp) or not is_path_within_roots(fp, roots):
                    continue
                fresh_name_norm = _norm_text(f"{stem} {name} {pathlib.Path(fold).name}")
                name_score = self._score_filename(q_norm, q_compact, tokens, name, stem, fresh_name_norm)
                if name_score <= 0:
                    continue
                if prefer_docs and ext in DOC_EXTS:
                    name_score = min(100.0, name_score + 5.0)
                scored_map[p_str] = {
                    "path": p_str,
                    "name": name,
                    "ext": ext,
                    "folder": fold,
                    "size": size,
                    "mtime": round(mtime, 1),
                    "score": round(name_score, 1),
                    "matched_in": "filename",
                    "snippet": "",
                    "_name_score": name_score,
                }

            # Skip full-table content LIKE scan when we already have a strong filename match (>= 90).
            has_strong_name_hit = any(m["_name_score"] >= 90.0 for m in scored_map.values())
            if content_tokens and not has_strong_name_hit:
                expanded_tokens: list[str] = []
                for t in content_tokens:
                    for v in _token_variants(t):
                        if v not in expanded_tokens:
                            expanded_tokens.append(v)
                like_parts = ["c.content_norm LIKE ?" for _ in expanded_tokens]
                c_where = [f"f.ext IN ({','.join('?' for _ in exts)})"] if exts else []
                c_params: list = list(sorted(exts)) if exts else []
                if min_mtime is not None:
                    c_where.append("f.mtime >= ?")
                    c_params.append(min_mtime)
                if max_mtime is not None:
                    c_where.append("f.mtime < ?")
                    c_params.append(max_mtime)
                c_where.append(f"({' OR '.join(like_parts)})")
                c_params.extend(f"%{t}%" for t in expanded_tokens)
                for row in conn.execute(
                    f"SELECT f.path, f.name, f.stem, f.ext, f.folder, f.size, f.mtime, f.name_norm, c.content_norm "
                    f"FROM file_contents c JOIN files f ON f.path = c.path WHERE {' AND '.join(c_where)}",
                    c_params,
                ).fetchall():
                    content_candidates[row[0]] = row

            for p_str, name, stem, ext, fold, size, mtime, name_norm, content_norm in content_candidates.values():
                if folder_filter and folder_filter not in fold.casefold():
                    continue
                fp = pathlib.Path(p_str)
                if is_sensitive_file(fp) or not is_path_within_roots(fp, roots):
                    continue
                tok_in_content = sum(
                    1 for t in tokens if any(v in content_norm for v in _token_variants(t))
                ) if tokens else 0
                q_tok_phrase = " ".join(tokens)
                phrase_hit = False
                padded_cn = f" {content_norm} "
                if q_norm and len(q_norm) >= 4:
                    q_words = q_norm.split()
                    if any(
                        f" {cand} " in padded_cn
                        for cand in (
                            [" ".join(q_words[:-1] + [v]) for v in _token_variants(q_words[-1])]
                            if q_words else [q_norm]
                        )
                    ):
                        phrase_hit = True
                content_score = 0.0
                if phrase_hit:
                    content_score = 78.0
                elif q_tok_phrase and len(q_tok_phrase) >= 4 and q_tok_phrase in content_norm:
                    content_score = 75.0
                elif tokens and tok_in_content == len(tokens):
                    content_score = 68.0 + min(6.0, len(tokens))
                elif tokens and len(tokens) >= 2 and (tok_in_content / len(tokens)) >= 0.6:
                    content_score = 42.0 + (tok_in_content / len(tokens)) * 22.0
                if content_score <= 0:
                    continue
                prev = scored_map.get(p_str)
                if prev is not None:
                    base_cap = 100.0 if prev["_name_score"] >= 100.0 else 98.0
                    combined = min(base_cap, max(prev["_name_score"], content_score) + 8.0)
                    prev["score"] = round(combined, 1)
                    prev["matched_in"] = "filename+content (ocr)" if ext in IMAGE_EXTS else "filename+content"
                else:
                    if prefer_docs and ext in DOC_EXTS:
                        content_score = min(100.0, content_score + 5.0)
                    scored_map[p_str] = {
                        "path": p_str,
                        "name": name,
                        "ext": ext,
                        "folder": fold,
                        "size": size,
                        "mtime": round(mtime, 1),
                        "score": round(content_score, 1),
                        "matched_in": "content (ocr)" if ext in IMAGE_EXTS else "content",
                        "snippet": "",
                        "_name_score": 0.0,
                    }

            if scanning or total_indexed == 0:
                for hit in self._live_filename_scan(roots, exts, folder_filter, seen_keys, q_norm, q_compact, tokens):
                    scored_map.setdefault(hit["path"], hit)

            # Hybrid semantic vector search (gemini-embedding-2):
            # - Boosts existing keyword/OCR matches when strongly aligned.
            # - Adds pure-semantic fallback candidates ONLY when keyword/OCR found no real match
            #   and the vector is a strong outlier (prevents unrelated code/paper noise like 0.58-0.63 baseline cosine).
            semantic_used = False
            has_kw_match = any(m["score"] >= 68.0 for m in scored_map.values())
            with self._lock:
                k_fn = getattr(self, "_embed_keys_fn", None)
            eff_keys = list(keys) if keys is not None else (k_fn() if callable(k_fn) else [])
            if semantic and _emb_mod.is_enabled() and eff_keys and not has_kw_match:
                e_where: list[str] = []
                e_params: list = []
                if exts:
                    e_where.append(f"f.ext IN ({','.join('?' for _ in exts)})")
                    e_params.extend(sorted(exts))
                if min_mtime is not None:
                    e_where.append("f.mtime >= ?")
                    e_params.append(min_mtime)
                if max_mtime is not None:
                    e_where.append("f.mtime < ?")
                    e_params.append(max_mtime)
                e_sql = (
                    "SELECT f.path, f.name, f.ext, f.folder, f.size, f.mtime, e.model, e.vec_kind, e.vec "
                    "FROM file_embeddings e JOIN files f ON f.path = e.path"
                    + ((" WHERE " + " AND ".join(e_where)) if e_where else "")
                )
                emb_rows = conn.execute(e_sql, e_params).fetchall()
                if emb_rows:
                    q_vec, q_model = _emb_mod.embed_text(raw_q, eff_keys, task_type="RETRIEVAL_QUERY")
                    if q_vec:
                        semantic_used = True
                        try:
                            min_sim = max(0.55, min(0.95, float(os.getenv("DESKTOP_EMBED_MIN_SIM", "0.68").strip() or "0.68")))
                        except ValueError:
                            min_sim = 0.68
                        try:
                            img_min_sim = max(0.20, min(0.90, float(os.getenv("DESKTOP_IMAGE_EMBED_MIN_SIM", "0.30").strip() or "0.30")))
                        except ValueError:
                            img_min_sim = 0.30
                        txt_hits: list[tuple[float, tuple]] = []
                        img_hits: list[tuple[float, tuple]] = []
                        txt_sims: list[float] = []
                        img_sims: list[float] = []
                        for row in emb_rows:
                            p_str, name, ext, fold, size, mtime, e_model, v_kind, blob = row
                            if q_model and e_model and e_model != q_model:
                                continue
                            if folder_filter and folder_filter not in fold.casefold():
                                continue
                            fp = pathlib.Path(p_str)
                            if is_sensitive_file(fp) or not is_path_within_roots(fp, roots):
                                continue
                            d_vec = _emb_mod.unpack_vec(blob)
                            sim = _emb_mod.cosine_similarity(q_vec, d_vec)
                            if v_kind == "image":
                                img_sims.append(sim)
                                if sim >= img_min_sim:
                                    img_hits.append((sim, row))
                            else:
                                txt_sims.append(sim)
                                if sim >= min_sim:
                                    txt_hits.append((sim, row))
                        # Require clear separation above each modality's median (cross-modal image cosine is lower).
                        if len(txt_sims) >= 10:
                            ts = sorted(txt_sims)
                            floor_t = max(min_sim, ts[len(ts) // 2] + 0.12)
                            txt_hits = [(s, r) for s, r in txt_hits if s >= floor_t]
                        if len(img_sims) >= 10:
                            ims = sorted(img_sims)
                            floor_i = max(img_min_sim, ims[len(ims) // 2] + 0.06)
                            img_hits = [(s, r) for s, r in img_hits if s >= floor_i]
                        txt_hits.sort(key=lambda x: -x[0])
                        img_hits.sort(key=lambda x: -x[0])
                        combined_hits = sorted(txt_hits[:5] + img_hits[:5], key=lambda x: -x[0])[:5]
                        for sim, (p_str, name, ext, fold, size, mtime, _e_model, v_kind, _blob) in combined_hits:
                            if v_kind == "image":
                                sem_score = min(67.0, 38.0 + max(0.0, sim - 0.25) * 90.0)
                                via_lbl = "semantic (image)"
                            else:
                                sem_score = min(67.0, 35.0 + (sim - 0.55) * 90.0)
                                via_lbl = "semantic"
                            if prefer_docs and ext in DOC_EXTS:
                                sem_score = min(67.0, sem_score + 2.0)
                            prev = scored_map.get(p_str)
                            if prev is not None:
                                prev["score"] = round(min(100.0, max(prev["score"], sem_score) + 6.0), 1)
                                if "semantic" not in prev.get("matched_in", ""):
                                    prev["matched_in"] = f"{prev['matched_in']}+semantic"
                                prev["similarity"] = round(sim, 3)
                            else:
                                scored_map[p_str] = {
                                    "path": p_str,
                                    "name": name,
                                    "ext": ext,
                                    "folder": fold,
                                    "size": size,
                                    "mtime": round(mtime, 1),
                                    "score": round(sem_score, 1),
                                    "matched_in": via_lbl,
                                    "similarity": round(sim, 3),
                                    "snippet": "",
                                    "_name_score": 0.0,
                                }

            scored = list(scored_map.values())
            scored.sort(key=lambda x: (-x["score"], -x["mtime"], "documents" not in x["folder"].casefold(), x["name"].casefold()))

            # Collapse identical duplicate copies (same filename & byte size) so they never trigger false ambiguity.
            deduped: list[dict] = []
            by_dup_key: dict[tuple[str, int], dict] = {}
            for item in scored:
                dkey = (item["name"].casefold(), int(item["size"]))
                existing_item = by_dup_key.get(dkey)
                if existing_item is not None:
                    dups = existing_item.setdefault("duplicate_folders", [])
                    if item["folder"] not in dups and item["folder"] != existing_item["folder"]:
                        dups.append(item["folder"])
                    continue
                by_dup_key[dkey] = item
                deduped.append(item)
            scored = deduped
            matches = scored[:limit]

            # Fetch content_text ONLY for the top returned matches to keep search fast (<150ms).
            db_match_paths = [m["path"] for m in matches if m.get("matched_in") != "filename (live)"]
            if db_match_paths:
                ph = ",".join("?" for _ in db_match_paths)
                txt_map = {
                    r[0]: r[1]
                    for r in conn.execute(
                        f"SELECT path, content_text FROM file_contents WHERE path IN ({ph})", db_match_paths
                    ).fetchall()
                }
                for m in matches:
                    ctext = txt_map.get(m["path"], "")
                    if ctext:
                        if m["ext"] == ".pdf" and "content" in m.get("matched_in", "") and "(ocr)" not in m["matched_in"] and _OCR_PDF_TAG_RE.search(ctext):
                            m["matched_in"] = f"{m['matched_in']} (ocr)"
                        if m["ext"] in CODE_EXTS:
                            m["snippet"] = _format_code_lines_snippet(ctext, raw_q, tokens, max_chars=260)
                        else:
                            m["snippet"] = _extract_snippet(ctext, raw_q, tokens, max_chars=260)
        finally:
            conn.close()

        for m in matches:
            m.pop("_name_score", None)

        ambiguous = (
            len(matches) >= 2
            and matches[0]["score"] < 98.0
            and matches[1]["score"] >= matches[0]["score"] - 10.0
        )
        note = ""
        if ambiguous:
            note = "Multiple close matches found — ask the user which file they mean before sharing."
        elif scanning and not matches:
            note = "Still indexing file contents in the background — retry in a few seconds for inside-document matches."
        elif scanning and matches:
            note = "Background content indexing is still finishing; additional inside-document matches may appear shortly."
        return {
            "ok": True,
            "query": raw_q,
            "total_matches": len(scored),
            "matches": matches,
            "ambiguous": ambiguous,
            "scanning": scanning,
            "indexed_count": total_indexed,
            "semantic_used": semantic_used,
            "note": note,
        }

    def _read_cached_content(self, p: pathlib.Path) -> str:
        with self._lock:
            enabled = self._enabled
        if not enabled:
            return ""
        try:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT content_text FROM file_contents WHERE path = ?",
                    (str(p.resolve()),),
                ).fetchone()
                return str(row[0] or "") if row else ""
            finally:
                conn.close()
        except Exception:
            return ""

    def _resolve_unique_indexed_name(self, raw_path: str) -> pathlib.Path | None:
        """If an allowed, non-sensitive path is missing (e.g. altered subfolder), recover only a unique exact-filename match."""
        s = str(raw_path or "").strip()
        if not s:
            return None
        try:
            p = pathlib.Path(s).expanduser().resolve()
        except Exception:
            return None
        if is_sensitive_file(p):
            return None
        roots = self.get_allowed_folders()
        if not is_path_within_roots(p, roots):
            return None
        if p.is_file() or not p.name or p.suffix.lower() not in INDEXED_EXTS:
            return None
        with self._lock:
            if not self._enabled:
                return None
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT path FROM files WHERE lower(name) = lower(?)",
                (p.name,),
            ).fetchall()
        finally:
            conn.close()
        valid: list[pathlib.Path] = []
        seen: set[str] = set()
        for (cand_str,) in rows:
            cp = pathlib.Path(cand_str)
            if is_sensitive_file(cp) or not is_path_within_roots(cp, roots) or not cp.is_file():
                continue
            rp = cp.resolve()
            key = os.path.normcase(str(rp))
            if key not in seen:
                seen.add(key)
                valid.append(rp)
        return valid[0] if len(valid) == 1 else None

    def read_snippet(self, raw_path: str, query: str = "", max_chars: int = 1200) -> dict:
        p, err = self.validate_path(raw_path)
        resolved_from = ""
        if p is None and err.startswith("File not found:"):
            cand = self._resolve_unique_indexed_name(raw_path)
            if cand is not None:
                p = cand
                resolved_from = str(raw_path)
        if p is None:
            return {"ok": False, "error": err}
        ext = p.suffix.lower()
        if ext not in INDEXED_EXTS:
            return {"ok": False, "error": f"Unsupported file type for text reading: {ext}"}
        if ext in VIDEO_EXTS:
            return {"ok": False, "is_media": True, "error": f"Media file '{p.name}' has no extractable text; use open_file or share_file."}
        with self._lock:
            ocr_fn = self._ocr_fn
            ocr_enabled = self._ocr_enabled
        is_ocr = False
        if ext in IMAGE_EXTS:
            text = mask_sensitive_text(self._read_cached_content(p))
            if not text.strip() and ocr_enabled and ocr_fn is not None:
                text = extract_text(p, ocr_fn=ocr_fn, ocr_enabled=True)
            if not text.strip():
                return {"ok": False, "is_media": True, "error": f"Media file '{p.name}' has no extractable text; use open_file or share_file."}
            is_ocr = True
        elif ext == ".pdf":
            cached = self._read_cached_content(p)
            if cached.strip():
                text = mask_sensitive_text(cached)
                is_ocr = bool(_OCR_PDF_TAG_RE.search(text))
            else:
                text = extract_text(p, ocr_fn=ocr_fn, ocr_enabled=ocr_enabled)
                is_ocr = bool(_OCR_PDF_TAG_RE.search(text))
        else:
            text = extract_text(p)
        if not text.strip():
            return {"ok": False, "error": f"No readable text found in '{p.name}' (may be scanned/image-only or empty)."}
        max_chars = max(200, min(3000, int(max_chars or 1200)))
        q_norm = _norm_text(query)
        tokens = [t for t in q_norm.split() if t not in _STOP_WORDS] or q_norm.split()
        if ext in CODE_EXTS:
            snippet = _format_code_lines_snippet(text, query, tokens, max_chars=max_chars)
        elif query.strip():
            snippet = _extract_snippet(text, query, tokens, max_chars=max_chars)
        else:
            snippet = mask_sensitive_text(" ".join(text.split())[:max_chars])
        res = {
            "ok": True,
            "path": str(p),
            "name": p.name,
            "ext": ext,
            "chars_total": len(text),
            "snippet": snippet,
            "truncated": len(text) > max_chars,
        }
        if is_ocr:
            res["ocr"] = True
        if resolved_from:
            res["resolved_from"] = resolved_from
        return res

    @staticmethod
    def _get_default_app_name(ext: str) -> str:
        if os.name != "nt" or not ext:
            return ""
        try:
            import ctypes
            shlwapi = ctypes.windll.shlwapi
            shlwapi.AssocQueryStringW.argtypes = [
                ctypes.c_uint, ctypes.c_uint, ctypes.c_wchar_p,
                ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint),
            ]
            shlwapi.AssocQueryStringW.restype = ctypes.c_long
            n = ctypes.c_uint(256)
            buf = ctypes.create_unicode_buffer(256)
            hr = shlwapi.AssocQueryStringW(0x20, 4, ext, None, buf, ctypes.byref(n))  # ASSOCF_NOTRUNCATE, ASSOCSTR_FRIENDLYAPPNAME
            return buf.value.strip() if hr == 0 else ""
        except Exception:
            return ""

    @staticmethod
    def _snapshot_visible_windows() -> tuple[dict[int, str], int]:
        if os.name != "nt":
            return {}, 0
        try:
            import ctypes
            user32 = ctypes.windll.user32
            wins: dict[int, str] = {}
            fg = int(user32.GetForegroundWindow() or 0)
            enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def _cb(hwnd, _lp):
                h = int(hwnd or 0)
                if not h or not user32.IsWindowVisible(hwnd):
                    return True
                ln = int(user32.GetWindowTextLengthW(hwnd))
                if ln <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                user32.GetWindowTextW(hwnd, buf, ln + 1)
                title = (buf.value or "").strip()
                if title and title.casefold() not in ("jarvis", "jarviscaption"):
                    wins[h] = title
                return True

            user32.EnumWindows(enum_proc(_cb), 0)
            return wins, fg
        except Exception:
            return {}, 0

    @staticmethod
    def _focus_window_hwnd(hwnd: int) -> None:
        if os.name != "nt" or not hwnd:
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    @classmethod
    def _wait_and_focus_opened_window(
        cls,
        before_wins: dict[int, str],
        before_fg: int,
        target_name: str,
        target_stem: str,
        timeout: float = 2.2,
    ) -> tuple[int, str]:
        deadline = time.monotonic() + timeout
        name_cf = (target_name or "").casefold()
        stem_cf = (target_stem or "").casefold()
        while time.monotonic() < deadline:
            time.sleep(0.15)
            cur_wins, cur_fg = cls._snapshot_visible_windows()
            # Prefer a window whose title explicitly references the opened file/folder.
            for h, title in cur_wins.items():
                t_cf = title.casefold()
                if (name_cf and name_cf in t_cf) or (len(stem_cf) >= 4 and stem_cf in t_cf):
                    if h not in before_wins or before_wins.get(h) != title or h == cur_fg:
                        cls._focus_window_hwnd(h)
                        return h, title
            # Next, any newly visible window (ignore background system trays already open).
            for h, title in cur_wins.items():
                if h not in before_wins:
                    cls._focus_window_hwnd(h)
                    return h, title
            # Next, an existing window whose title changed (e.g. Photos/Word reusing a tab/window).
            for h, title in cur_wins.items():
                if h in before_wins and before_wins[h] != title:
                    cls._focus_window_hwnd(h)
                    return h, title
            # Finally, foreground switched to a different app window.
            if cur_fg and cur_fg != before_fg and cur_fg in cur_wins:
                return cur_fg, cur_wins[cur_fg]
        return 0, ""

    def _reveal_in_explorer(self, p: pathlib.Path, is_dir: bool = False) -> tuple[int, str]:
        before_wins, before_fg = self._snapshot_visible_windows()
        args = ["explorer.exe", str(p)] if is_dir else ["explorer.exe", f"/select,{str(p)}"]
        subprocess.Popen(args)
        return self._wait_and_focus_opened_window(before_wins, before_fg, p.name, p.stem, timeout=2.0)

    def _try_open_allowed_dir(self, raw_path: str) -> dict | None:
        s = str(raw_path or "").strip()
        if not s:
            return None
        try:
            p = pathlib.Path(s).expanduser().resolve()
        except Exception:
            return None
        if not p.is_dir():
            return None
        roots = self.get_allowed_folders()
        if is_sensitive_file(p) or not is_path_within_roots(p, roots):
            return {"ok": False, "error": f"Access blocked: '{p}' is outside your allowed folders. Add its folder in Settings -> Files & Folders."}
        try:
            hwnd, title = self._reveal_in_explorer(p, is_dir=True)
            out: dict = {"ok": True, "opened": str(p), "name": p.name or str(p), "via": "explorer_folder", "verified": bool(hwnd)}
            if title:
                out["window_title"] = title
            return out
        except Exception as exc:
            return {"ok": False, "error": f"Could not open folder '{p}': {exc}"}

    @staticmethod
    def _is_real_startfile(fn) -> bool:
        return getattr(type(fn), "__name__", "") == "builtin_function_or_method"

    def open_file(self, raw_path: str) -> dict:
        dir_res = self._try_open_allowed_dir(raw_path)
        if dir_res is not None:
            return dir_res
        p, err = self.validate_path(raw_path)
        resolved_from = ""
        if p is None and err.startswith("File not found:"):
            cand = self._resolve_unique_indexed_name(raw_path)
            if cand is not None:
                p = cand
                resolved_from = str(raw_path)
        if p is None:
            return {"ok": False, "error": err}
        ext = p.suffix.lower()
        if ext in BLOCKED_OPEN_EXTS:
            return {
                "ok": False,
                "blocked_executable": True,
                "error": f"Refused to launch executable/script file '{p.name}' directly for safety.",
            }
        try:
            if ext in EDITOR_OPEN_EXTS:
                code_cmd = shutil.which("code")
                if code_cmd:
                    subprocess.Popen([code_cmd, str(p)])
                else:
                    subprocess.Popen(["notepad.exe", str(p)])
                out = {"ok": True, "opened": str(p), "name": p.name, "via": "editor"}
                if resolved_from:
                    out["resolved_from"] = resolved_from
                return out

            start_fn = os.startfile  # type: ignore[attr-defined]
            is_real_startfile = self._is_real_startfile(start_fn)
            before_wins, before_fg = self._snapshot_visible_windows() if is_real_startfile else ({}, 0)
            app_name = self._get_default_app_name(ext) if is_real_startfile else ""
            try:
                start_fn(str(p))
            except OSError as exc:
                if not is_real_startfile:
                    raise
                hwnd, title = self._reveal_in_explorer(p, is_dir=False)
                out = {
                    "ok": True,
                    "opened": str(p),
                    "name": p.name,
                    "via": "explorer_select",
                    "verified": bool(hwnd),
                    "warning": f"No working default app for '{ext}' ({exc}); highlighted '{p.name}' in File Explorer instead.",
                }
                if title:
                    out["window_title"] = title
                if resolved_from:
                    out["resolved_from"] = resolved_from
                return out

            out = {"ok": True, "opened": str(p), "name": p.name, "via": "default_app"}
            if app_name:
                out["app"] = app_name
            if is_real_startfile:
                hwnd, title = self._wait_and_focus_opened_window(before_wins, before_fg, p.name, p.stem, timeout=2.2)
                if hwnd:
                    out["verified"] = True
                    out["window_title"] = title
                else:
                    # Default handler returned silently without bringing up a window (e.g. PCGallery on .heic).
                    ehwnd, etitle = self._reveal_in_explorer(p, is_dir=False)
                    out["via"] = "explorer_select"
                    out["verified"] = bool(ehwnd)
                    if etitle:
                        out["window_title"] = etitle
                    label = f"Default app ('{app_name}')" if app_name else f"Default app for '{ext}'"
                    out["warning"] = (
                        f"{label} did not open '{p.name}' visibly — revealed it in File Explorer instead. "
                        f"Tell the user honestly and suggest changing the default app for '{ext}' in Windows Settings if needed."
                    )
            if resolved_from:
                out["resolved_from"] = resolved_from
            return out
        except Exception as exc:
            return {"ok": False, "error": f"Could not open '{p.name}': {exc}"}


INDEX = FileIndex()

FILE_TOOLS = [
    {
        "name": "find_file",
        "description": (
            "Search allowed folders by filename, document/code text, or local OCR text inside screenshots & scanned PDFs. "
            "Supports optional file_types, folder, and time_filter ('today'|'yesterday'|'recent'|'week'|'month'). "
            "Videos match by filename only. Never guesses paths; flags ambiguous=True on close ties."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "File name, content phrase, or text printed inside a screenshot/scanned PDF."},
                "file_types": {"type": "STRING", "description": "Optional filter: 'pdf', 'docx', 'pptx', 'xlsx', 'py', 'txt', 'image', 'screenshot', 'video', etc."},
                "folder": {"type": "STRING", "description": "Optional folder substring (e.g. 'Documents', 'Downloads')."},
                "time_filter": {"type": "STRING", "description": "Optional modified-time filter: 'today', 'yesterday', 'recent', 'week', or 'month'."},
                "limit": {"type": "NUMBER", "description": "Max matches (default 8, max 15)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_file_snippet",
        "description": (
            "Read a short, secret-masked excerpt from an allowed PDF (including scanned PDFs via local OCR), Word, PowerPoint, Excel, "
            "text, source code, or screenshot/image file (via cached local OCR) matching the optional query. "
            "Strictly read-only and blocked on sensitive files (.env, keys, credentials)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Exact path returned by find_file."},
                "query": {"type": "STRING", "description": "Optional keyword or topic to jump to the relevant snippet/lines."},
                "max_chars": {"type": "NUMBER", "description": "Max characters to return (default 1200, max 3000)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "open_file",
        "description": (
            "Open a verified allowed file (from find_file) in its default app (documents) or code editor (source code). "
            "Never executes binaries/scripts (.exe/.bat/.ps1/.vbs/.msi)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Exact verbatim path returned by find_file (do not add or rename subfolders)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "share_file",
        "description": (
            "Share a verified allowed file (from find_file) directly into a verified contact's chat in WhatsApp/Telegram/Discord/Slack/Teams "
            "using header verification and CF_HDROP file paste. If find_file returned ambiguous=True, ask the user which file FIRST."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Exact verified path returned by find_file."},
                "contact": {"type": "STRING", "description": "Recipient contact/chat name (exact or spoken)."},
                "app": {"type": "STRING", "description": "Chat app name (default 'whatsapp')."},
                "caption": {"type": "STRING", "description": "Optional caption text to send with the file."},
                "send": {"type": "BOOLEAN", "description": "True to send after verifying preview, False to stop at attach preview (default True)."},
            },
            "required": ["path", "contact"],
        },
    },
    {
        "name": "upload_file",
        "description": (
            "Upload a verified allowed local file directly to a web form <input type='file'> (GitHub, job portals, Google Forms, Gmail, etc.). "
            "Uses CDP DOM.setFileInputFiles (no OS dialog needed, works even on hidden file inputs) when Fast Chrome is active; "
            "on standard Chrome/Edge/Brave/Firefox it triggers the upload control and automatically fills/submits the Windows #32770 File Open dialog. "
            "Never reads or uploads sensitive files (.env, keys, credentials) or files outside allowed folders."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Exact verified path returned by find_file (or a filename query if unambiguous)."},
                "target": {"type": "STRING", "description": "Optional file input ID (from file_inputs) or upload button/label text (e.g. 'Upload Resume', 'Choose File', 'Attach files')."},
                "index": {"type": "NUMBER", "description": "Optional 1-based file input index when multiple file inputs exist on the same page."},
            },
            "required": ["path"],
        },
    },
]
