"""Offline in-memory image/PDF compressor, format converter, and page extractor for Jarvis."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Callable

from PIL import Image, ImageChops, ImageOps

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".ico", ".gif"})

_FORMAT_TO_EXT = {
    "jpg": "jpg",
    "jpeg": "jpg",
    "png": "png",
    "webp": "webp",
    "bmp": "bmp",
    "pdf": "pdf",
}

_EXT_TO_PIL = {
    "jpg": "JPEG",
    "png": "PNG",
    "webp": "WEBP",
    "bmp": "BMP",
    "pdf": "PDF",
}

_LOSSY_EXTS = frozenset({"jpg", "webp", "pdf"})
_OFFICE_WORD_EXTS = frozenset({".docx", ".doc", ".rtf", ".odt"})
_SCALE_STEPS = (1.0, 0.82, 0.66, 0.52, 0.38, 0.26)
_CACHE_TTL_SECS = 120.0
_RECENT_TRANSFORMS: dict[tuple, tuple[float, dict[str, Any]]] = {}

_WINRT_PDF_RENDER_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
[void][Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType = WindowsRuntime]
[void][Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod
})[0]
$asTaskAct = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and -not $_.IsGenericMethod
})[0]
function Await($op, $type) {
    $m = $asTaskGeneric.MakeGenericMethod($type)
    $t = $m.Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    return $t.Result
}
function AwaitAct($op) {
    $t = $asTaskAct.Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
}

$cfg = ConvertFrom-Json ([System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($env:JARVIS_PDF_CFG)))
$pdfPath = [string]$cfg.pdf_path
$outDir = [string]$cfg.out_dir
$reqIndices = @($cfg.indices)
$maxWidth = [int]$cfg.max_width
$minWidth = [int]$cfg.min_width

$sf = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($pdfPath)) ([Windows.Storage.StorageFile])
$pdf = Await ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($sf)) ([Windows.Data.Pdf.PdfDocument])
$total = [int]$pdf.PageCount

if ($reqIndices.Count -eq 0) {
    $limit = [Math]::Min($total, 30)
    $reqIndices = @(0..($limit - 1))
}

$written = @()
foreach ($idx in $reqIndices) {
    if ($idx -lt 0 -or $idx -ge $total) { continue }
    $pg = $pdf.GetPage([uint32]$idx)
    $mem = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    try {
        $opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
        $wTarget = [Math]::Min($maxWidth, [Math]::Max($minWidth, [int]([double]$pg.Size.Width * 2.2)))
        $opts.DestinationWidth = [uint32]$wTarget
        AwaitAct ($pg.RenderToStreamAsync($mem, $opts))
        $mem.Seek(0) | Out-Null
        $rStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($mem)
        $outFile = Join-Path $outDir ("page_{0:D4}.png" -f ($idx + 1))
        $fs = [System.IO.File]::Create($outFile)
        try {
            $rStream.CopyTo($fs)
        } finally {
            $fs.Dispose()
            $rStream.Dispose()
        }
        $written += $outFile
    } finally {
        try { $mem.Dispose() } catch {}
        try { $pg.Dispose() } catch {}
    }
}
Write-Output (@{ ok = $true; total_pages = $total; files = @($written) } | ConvertTo-Json -Compress)
"""


def normalize_target_format(fmt: str, fallback_ext: str = "jpg") -> str:
    """Normalize a format token like '.jpeg', 'JPG', 'pdf' -> canonical lowercase extension without dot."""
    s = str(fmt or "").strip().lower().lstrip(".")
    if not s:
        return fallback_ext
    if s not in _FORMAT_TO_EXT:
        raise ValueError(f"Unsupported output format '{fmt}'. Supported: jpg, png, webp, bmp, pdf.")
    return _FORMAT_TO_EXT[s]


def parse_page_spec(pages_spec: str, total_pages: int | None = None) -> list[int]:
    """Parse 1-based page ranges like '1-2', '1,3,5', or 'first 2' into sorted unique 0-based page indices."""
    s = " ".join(str(pages_spec or "").strip().lower().split())
    if not s:
        return []
    m_first = re.match(r"^(?:first|top)\s+(\d+)\s*(?:pages?)?$", s)
    if m_first:
        n = max(1, int(m_first.group(1)))
        s = f"1-{n}"
    else:
        s = re.sub(r"\bpages?\b", "", s).strip()

    indices: list[int] = []
    seen: set[int] = set()
    for part in re.split(r"[,;]+", s):
        tok = part.strip()
        if not tok:
            continue
        m_rng = re.fullmatch(r"(\d+)\s*[-–to]+\s*(\d+)", tok)
        if m_rng:
            a, b = int(m_rng.group(1)), int(m_rng.group(2))
            if a <= 0 or b <= 0 or b < a:
                raise ValueError(f"Invalid page range '{tok}'.")
            if total_pages is not None:
                a = min(a, total_pages)
                b = min(b, total_pages)
            for p in range(a, b + 1):
                idx = p - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
            continue
        if tok.isdigit():
            p = int(tok)
            if p <= 0:
                raise ValueError(f"Invalid page number '{tok}'.")
            if total_pages is None or p <= total_pages:
                idx = p - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
            continue
        raise ValueError(f"Unrecognized page specification '{tok}'. Use e.g. '1', '1-2', or '1,3'.")
    if total_pages is not None and not indices:
        raise ValueError(f"Requested pages '{pages_spec}' do not exist (PDF has {total_pages} page(s)).")
    return indices


def _flatten_alpha_to_white(img: Image.Image) -> Image.Image:
    """Composite transparent/palette images cleanly onto a solid white background for JPEG/PDF/BMP."""
    if img.mode == "P" and "transparency" in img.info:
        img = img.convert("RGBA")
    elif img.mode == "LA":
        img = img.convert("RGBA")
    if img.mode in ("RGBA", "PA"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _trim_uniform_margins(img: Image.Image, pad: int = 8, tol: int = 18) -> Image.Image:
    """Trim uniform outer borders (whitespace/black letterbox) gently without clipping content."""
    rgb = _flatten_alpha_to_white(img)
    bg_color = rgb.getpixel((0, 0))
    bg = Image.new("RGB", rgb.size, bg_color)
    diff = ImageChops.difference(rgb, bg)
    diff_l = diff.convert("L").point(lambda v: 255 if v > tol else 0)
    bbox = diff_l.getbbox()
    if not bbox:
        return img
    left = max(0, bbox[0] - pad)
    top = max(0, bbox[1] - pad)
    right = min(img.width, bbox[2] + pad)
    bottom = min(img.height, bbox[3] + pad)
    if (right - left) < 40 or (bottom - top) < 40:
        return img
    return img.crop((left, top, right, bottom))


def _resize_preserve_aspect(
    img: Image.Image,
    scale: float = 1.0,
    max_width: int | None = None,
    max_height: int | None = None,
) -> Image.Image:
    """Resize image smoothly with LANCZOS while applying optional explicit max dimensions and scale."""
    w, h = img.size
    ratio = 1.0
    if max_width and w > max_width:
        ratio = min(ratio, float(max_width) / float(w))
    if max_height and h > max_height:
        ratio = min(ratio, float(max_height) / float(h))
    ratio *= float(scale)
    if ratio >= 0.999:
        return img
    nw = max(1, int(round(w * ratio)))
    nh = max(1, int(round(h * ratio)))
    return img.resize((nw, nh), Image.Resampling.LANCZOS)


def _encode_pages_bytes(pages: list[Image.Image], target_ext: str, quality: int, quantize_png: bool = False) -> bytes:
    """Encode one image (or multiple images when target_ext == 'pdf') purely in memory."""
    pil_fmt = _EXT_TO_PIL[target_ext]
    buf = io.BytesIO()
    if target_ext == "pdf":
        opaque_pages = [_flatten_alpha_to_white(p) for p in pages]
        if len(opaque_pages) == 1:
            opaque_pages[0].save(buf, format="PDF", resolution=150.0, quality=quality, optimize=True)
        else:
            opaque_pages[0].save(
                buf,
                format="PDF",
                resolution=150.0,
                quality=quality,
                optimize=True,
                save_all=True,
                append_images=opaque_pages[1:],
            )
        return buf.getvalue()

    img = pages[0]
    if target_ext in ("jpg", "bmp"):
        img = _flatten_alpha_to_white(img)
    elif target_ext == "png":
        if quantize_png and img.mode in ("RGB", "RGBA"):
            img = img.quantize(colors=256, method=Image.Quantize.FASTOCTREE if img.mode == "RGBA" else Image.Quantize.MEDIANCUT)
    elif target_ext == "webp":
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")

    save_kw: dict[str, Any] = {"format": pil_fmt}
    if target_ext in ("jpg", "webp"):
        save_kw["quality"] = int(quality)
        save_kw["optimize"] = True
    elif target_ext == "png":
        save_kw["optimize"] = True
        save_kw["compress_level"] = 9
    img.save(buf, **save_kw)
    return buf.getvalue()


def _solve_under_budget(
    pages: list[Image.Image],
    target_ext: str,
    max_bytes: int | None,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Binary-search quality and scale cleanly to produce sharp output under max_bytes."""
    base_pages = [_resize_preserve_aspect(p, 1.0, max_width=max_width, max_height=max_height) for p in pages]

    if max_bytes is None:
        raw = _encode_pages_bytes(base_pages, target_ext, quality=88)
        return raw, {"quality": 88, "scale": 1.0, "final_size": base_pages[0].size}

    is_lossy = target_ext in _LOSSY_EXTS
    smallest_bytes: bytes | None = None
    smallest_meta: dict[str, Any] = {}

    def _track_smallest(data: bytes, q: int, sc: float, sz: tuple[int, int]) -> None:
        nonlocal smallest_bytes, smallest_meta
        if smallest_bytes is None or len(data) < len(smallest_bytes):
            smallest_bytes = data
            smallest_meta = {"quality": q, "scale": sc, "final_size": sz}

    target_skip_above: float | None = None

    for idx_sc, sc in enumerate(_SCALE_STEPS):
        if target_skip_above is not None and sc > target_skip_above:
            continue
        scaled = (
            base_pages
            if sc == 1.0
            else [_resize_preserve_aspect(p, scale=sc) for p in base_pages]
        )
        min_side = min(min(p.size) for p in scaled)
        if sc < 1.0 and min_side < 160:
            break

        if not is_lossy:
            variants = (False, True) if target_ext == "png" else (False,)
            for q_png in variants:
                cand = _encode_pages_bytes(scaled, target_ext, quality=100, quantize_png=q_png)
                _track_smallest(cand, 100 if not q_png else 256, sc, scaled[0].size)
                if len(cand) <= max_bytes:
                    return cand, {"quality": 100 if not q_png else "palette256", "scale": sc, "final_size": scaled[0].size}
            continue

        # Lossy (JPEG / WEBP / PDF): check lowest acceptable quality first at this scale when downscaling, or full range at sc==1.0
        hi_q, lo_q = 92, 38
        if sc == 1.0:
            hi_data = _encode_pages_bytes(scaled, target_ext, quality=hi_q)
            _track_smallest(hi_data, hi_q, sc, scaled[0].size)
            if len(hi_data) <= max_bytes:
                return hi_data, {"quality": hi_q, "scale": sc, "final_size": scaled[0].size}

        lo_data = _encode_pages_bytes(scaled, target_ext, quality=lo_q)
        _track_smallest(lo_data, lo_q, sc, scaled[0].size)
        if len(lo_data) <= max_bytes:
            if sc < 1.0:
                hi_data = _encode_pages_bytes(scaled, target_ext, quality=hi_q)
                _track_smallest(hi_data, hi_q, sc, scaled[0].size)
                if len(hi_data) <= max_bytes:
                    return hi_data, {"quality": hi_q, "scale": sc, "final_size": scaled[0].size}
            best_data, best_q = lo_data, lo_q
            l_q, h_q = lo_q + 1, hi_q - 1
            for _ in range(6):
                if l_q > h_q:
                    break
                mid_q = (l_q + h_q) // 2
                mid_data = _encode_pages_bytes(scaled, target_ext, quality=mid_q)
                _track_smallest(mid_data, mid_q, sc, scaled[0].size)
                if len(mid_data) <= max_bytes:
                    best_data, best_q = mid_data, mid_q
                    l_q = mid_q + 1
                else:
                    h_q = mid_q - 1
            return best_data, {"quality": best_q, "scale": sc, "final_size": scaled[0].size}
        elif len(lo_data) > max_bytes * 1.35 and idx_sc + 1 < len(_SCALE_STEPS):
            # Jump past intermediate scales that mathematically cannot fit under max_bytes
            est_next = sc * ((float(max_bytes) / float(len(lo_data))) ** 0.56)
            target_skip_above = max(_SCALE_STEPS[-1], est_next * 1.12)

    min_kb = round(len(smallest_bytes or b"") / 1024.0, 1)
    tgt_kb = round(max_bytes / 1024.0, 1)
    raise ValueError(
        f"Cannot compress output under {tgt_kb:g} KB without making it unreadable "
        f"(smallest readable {target_ext.upper()} achieved: {min_kb:g} KB)."
    )


def _render_pdf_pages_winrt(
    pdf_path: str,
    indices: list[int],
    *,
    max_width: int = 1550,
    min_width: int = 1050,
    timeout: float = 15.0,
) -> tuple[list[Image.Image], int]:
    """Render requested 0-based PDF pages cleanly using built-in Windows WinRT PdfDocument."""
    with tempfile.TemporaryDirectory(prefix="jarvis_pdf_") as tmp_dir:
        cfg_b64 = base64.b64encode(
            json.dumps({
                "pdf_path": os.path.abspath(pdf_path),
                "out_dir": tmp_dir,
                "indices": [int(i) for i in indices],
                "max_width": int(max_width),
                "min_width": int(min_width),
            }).encode("utf-8")
        ).decode("ascii")
        env = dict(os.environ)
        env["JARVIS_PDF_CFG"] = cfg_b64
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", _WINRT_PDF_RENDER_PS],
            capture_output=True,
            text=True,
            env=env,
            creationflags=flags,
            timeout=timeout,
        )
        if proc.returncode != 0:
            err_t = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"Windows PDF renderer failed: {err_t[:220]}")
        raw_out = (proc.stdout or "").strip().splitlines()
        if not raw_out:
            raise RuntimeError("Windows PDF renderer returned empty output.")
        payload = json.loads(raw_out[-1])
        total_pages = int(payload.get("total_pages") or 0)
        files = payload.get("files") or []
        if isinstance(files, str):
            files = [files]
        pages: list[Image.Image] = []
        for fp in files:
            if fp and os.path.isfile(fp):
                with Image.open(fp) as im:
                    pages.append(im.copy())
        if not pages:
            raise ValueError(f"Requested pages could not be rendered (PDF has {total_pages} page(s)).")
        return pages, total_pages


def _convert_word_to_pdf_com(src_path: str, dst_path: str) -> bool:
    """Convert DOCX/DOC/RTF/ODT to PDF via isolated Microsoft Word COM (pixel-perfect, offline)."""
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
    except Exception:
        return False
    in_abs = os.path.abspath(src_path)
    out_abs = os.path.abspath(dst_path)
    word = None
    doc = None
    com_inited = False
    try:
        pythoncom.CoInitialize()
        com_inited = True
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(
            in_abs,
            ConfirmConversions=False,
            ReadOnly=True,
            AddToRecentFiles=False,
            Visible=False,
        )
        doc.SaveAs2(out_abs, FileFormat=17)  # 17 = wdFormatPDF
        return os.path.isfile(out_abs) and os.path.getsize(out_abs) > 0
    except Exception:
        return False
    finally:
        if doc is not None:
            try:
                doc.Close(SaveChanges=False)
            except Exception:
                pass
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass
        if com_inited:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _convert_docx_to_pdf_reportlab(src_path: str, dst_path: str) -> bool:
    """Pure-Python fallback DOCX -> PDF converter using python-docx + reportlab."""
    if os.path.splitext(src_path)[1].lower() != ".docx":
        return False
    try:
        from xml.sax.saxutils import escape as _xml_esc
        import docx  # type: ignore
        from reportlab.lib import colors  # type: ignore
        from reportlab.lib.pagesizes import letter  # type: ignore
        from reportlab.lib.styles import getSampleStyleSheet  # type: ignore
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # type: ignore
    except Exception:
        return False
    try:
        d = docx.Document(src_path)
        styles = getSampleStyleSheet()
        story = []
        for p in d.paragraphs:
            txt = (p.text or "").strip()
            if not txt:
                story.append(Spacer(1, 6))
                continue
            st_name = (p.style.name or "").lower() if p.style else ""
            safe = _xml_esc(txt).replace("\n", "<br/>")
            if "heading 1" in st_name or st_name == "title":
                story.append(Paragraph(safe, styles["Heading1"]))
            elif "heading 2" in st_name:
                story.append(Paragraph(safe, styles["Heading2"]))
            elif "heading" in st_name:
                story.append(Paragraph(safe, styles["Heading3"]))
            else:
                story.append(Paragraph(safe, styles["BodyText"]))
            story.append(Spacer(1, 4))
        for tbl in d.tables:
            data = [[(c.text or "").strip() for c in row.cells] for row in tbl.rows]
            if not data:
                continue
            t_obj = Table(data, repeatRows=1)
            t_obj.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2ff")),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story.append(Spacer(1, 6))
            story.append(t_obj)
            story.append(Spacer(1, 8))
        if not story:
            story.append(Paragraph(" ", styles["BodyText"]))
        pdf = SimpleDocTemplate(dst_path, pagesize=letter, leftMargin=42, rightMargin=42, topMargin=42, bottomMargin=42)
        pdf.build(story)
        return os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0
    except Exception:
        return False


def _try_pypdf_extract(src_path: str, indices: list[int], max_bytes: int | None) -> tuple[bytes, int, int] | None:
    """If optional pypdf is installed, extract PDF pages cleanly while preserving vector text."""
    try:
        import pypdf  # type: ignore
    except Exception:
        return None
    try:
        reader = pypdf.PdfReader(src_path)
        total = len(reader.pages)
        use_idx = indices if indices else list(range(total))
        writer = pypdf.PdfWriter()
        for idx in use_idx:
            if 0 <= idx < total:
                page = reader.pages[idx]
                writer.add_page(page)
        if not writer.pages:
            return None
        out_pages = len(writer.pages)
        if max_bytes is not None:
            for page in writer.pages:
                try:
                    page.compress_content_streams()
                except Exception:
                    pass
        buf = io.BytesIO()
        writer.write(buf)
        data = buf.getvalue()
        if max_bytes is None or len(data) <= max_bytes:
            return data, out_pages, total
    except Exception:
        return None
    return None


def _make_output_path(
    src_path: str,
    target_ext: str,
    tag: str,
    output_dir: str = "",
) -> str:
    """Create a collision-free output path next to src_path (fallback Documents/Temp if read-only)."""
    src_dir = os.path.dirname(os.path.abspath(src_path))
    stem = os.path.splitext(os.path.basename(src_path))[0]
    clean_tag = re.sub(r"[^a-zA-Z0-9_-]+", "_", tag).strip("_")
    suffix = f"_{clean_tag}" if clean_tag else "_converted"
    target_dir = output_dir or src_dir
    if not os.path.isdir(target_dir) or not os.access(target_dir, os.W_OK):
        target_dir = os.path.join(os.path.expanduser("~"), "Documents")
        if not os.path.isdir(target_dir):
            target_dir = tempfile.gettempdir()

    cand = os.path.join(target_dir, f"{stem}{suffix}.{target_ext}")
    n = 1
    while os.path.exists(cand):
        cand = os.path.join(target_dir, f"{stem}{suffix}_{n}.{target_ext}")
        n += 1
    return cand


def transform_file(
    src_path: str,
    *,
    target_format: str = "",
    max_kb: float | None = None,
    pages: str = "",
    max_width: int | None = None,
    max_height: int | None = None,
    trim_margins: bool = False,
    output_dir: str = "",
    invalidate_index_fn: Callable[[str], Any] | None = None,
    status_cb: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """
    Transform a local image or PDF completely offline:
    convert formats (PNG <-> JPG <-> WEBP <-> BMP <-> PDF), compress under max_kb,
    extract PDF page ranges, resize dimensions, or trim outer borders.
    Never overwrites src_path.
    """
    t0 = time.monotonic()
    if not src_path or not os.path.isfile(src_path):
        return {"ok": False, "error": f"Source file not found: {src_path}"}

    ext_in = os.path.splitext(src_path)[1].lower()
    src_fmt = "jpg" if ext_in == ".jpeg" else ext_in.lstrip(".")
    orig_bytes = os.path.getsize(src_path)
    orig_kb = round(orig_bytes / 1024.0, 1)

    max_bytes = int(float(max_kb) * 1024) if (max_kb is not None and float(max_kb) > 0) else None

    if src_fmt == "pdf" or ext_in in _OFFICE_WORD_EXTS:
        default_out = "pdf"
    elif src_fmt in _FORMAT_TO_EXT:
        default_out = src_fmt
    else:
        default_out = "jpg"

    try:
        out_ext = normalize_target_format(target_format, fallback_ext=default_out)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    need_page_extract = bool(str(pages or "").strip())
    same_fmt = (out_ext == src_fmt)
    no_resize = (max_width is None and max_height is None and not trim_margins)
    under_limit = (max_bytes is None or orig_bytes <= max_bytes)
    if (ext_in not in _OFFICE_WORD_EXTS) and same_fmt and no_resize and not need_page_extract and under_limit:
        return {
            "ok": True,
            "already_satisfied": True,
            "source_path": src_path,
            "output_path": src_path,
            "output_paths": [src_path],
            "before_bytes": orig_bytes,
            "after_bytes": orig_bytes,
            "before_kb": orig_kb,
            "after_kb": orig_kb,
            "saved_percent": 0.0,
            "format": out_ext,
            "elapsed_sec": round(time.monotonic() - t0, 2),
        }

    try:
        src_stat = os.stat(src_path)
        cache_key = (
            os.path.normcase(os.path.abspath(src_path)),
            int(src_stat.st_mtime_ns),
            int(orig_bytes),
            out_ext,
            float(max_kb) if max_kb is not None else None,
            str(pages or "").strip(),
            max_width,
            max_height,
            bool(trim_margins),
            str(output_dir or ""),
        )
    except OSError:
        cache_key = None

    if cache_key is not None and cache_key in _RECENT_TRANSFORMS:
        cached_mono, cached_res = _RECENT_TRANSFORMS[cache_key]
        cached_out = str(cached_res.get("output_path") or "")
        if (time.monotonic() - cached_mono) <= _CACHE_TTL_SECS and cached_out and os.path.isfile(cached_out):
            return {
                **cached_res,
                "cached": True,
                "elapsed_sec": 0.0,
            }

    # Build human tag for derived file
    tags: list[str] = []
    if need_page_extract:
        tags.append(f"p{re.sub(r'[^0-9,-]+', '', pages)}")
    if max_kb is not None and max_kb > 0:
        tags.append(f"under{int(round(max_kb))}KB")
    elif not same_fmt:
        tags.append(out_ext)
    if trim_margins:
        tags.append("cropped")
    tag_str = "_".join(t for t in tags if t) or "converted"
    src_name = os.path.basename(src_path)

    def _emit_status(msg: str) -> None:
        if callable(status_cb) and msg:
            try:
                status_cb(msg)
            except Exception:
                pass

    def _work_caption() -> str:
        if max_kb is not None and max_kb > 0 and not same_fmt:
            return f"Converting {src_name} to {out_ext.upper()} under {int(round(max_kb))} KB..."
        if max_kb is not None and max_kb > 0:
            return f"Compressing {src_name} under {int(round(max_kb))} KB..."
        if not same_fmt:
            return f"Converting {src_name} to {out_ext.upper()}..."
        return f"Processing {src_name}..."

    try:
        if ext_in in _OFFICE_WORD_EXTS:
            _emit_status(f"Converting {src_name} to PDF...")
            if out_ext == "pdf" and not need_page_extract and no_resize and max_bytes is None:
                out_path = _make_output_path(src_path, "pdf", tag_str, output_dir=output_dir)
                via = ""
                if _convert_word_to_pdf_com(src_path, out_path):
                    via = "word_com"
                elif _convert_docx_to_pdf_reportlab(src_path, out_path):
                    via = "docx_reportlab"
                if not via:
                    return {"ok": False, "error": f"Could not convert '{src_name}' to PDF (Microsoft Word COM and reportlab fallback both failed)."}
                if callable(invalidate_index_fn):
                    invalidate_index_fn(os.path.dirname(out_path))
                after_bytes = os.path.getsize(out_path)
                res_doc = {
                    "ok": True,
                    "source_path": src_path,
                    "output_path": out_path,
                    "output_paths": [out_path],
                    "before_bytes": orig_bytes,
                    "after_bytes": after_bytes,
                    "before_kb": orig_kb,
                    "after_kb": round(after_bytes / 1024.0, 1),
                    "saved_percent": round(max(0.0, (orig_bytes - after_bytes) * 100.0 / max(1, orig_bytes)), 1),
                    "format": "pdf",
                    "via": via,
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                }
                if cache_key is not None:
                    _RECENT_TRANSFORMS[cache_key] = (time.monotonic(), dict(res_doc))
                return res_doc

            # If also extracting pages, resizing, compressing under max_kb, or converting to image -> convert to temp PDF first.
            with tempfile.TemporaryDirectory(prefix="jarvis_doc2pdf_") as td_doc:
                tmp_pdf = os.path.join(td_doc, "converted.pdf")
                via = ""
                if _convert_word_to_pdf_com(src_path, tmp_pdf):
                    via = "word_com"
                elif _convert_docx_to_pdf_reportlab(src_path, tmp_pdf):
                    via = "docx_reportlab"
                if not via:
                    return {"ok": False, "error": f"Could not convert '{src_name}' to PDF."}
                out_dir_eff = output_dir or os.path.dirname(src_path)
                sub_res = transform_file(
                    tmp_pdf,
                    target_format=out_ext,
                    max_kb=max_kb,
                    pages=pages,
                    max_width=max_width,
                    max_height=max_height,
                    trim_margins=trim_margins,
                    output_dir=out_dir_eff,
                    invalidate_index_fn=invalidate_index_fn,
                    status_cb=status_cb,
                )
                if sub_res.get("ok") and sub_res.get("output_path"):
                    # Rename derived output neatly using original source stem instead of 'converted'.
                    final_path = _make_output_path(src_path, out_ext, tag_str, output_dir=out_dir_eff)
                    try:
                        import shutil as _sh_ft
                        _sh_ft.move(sub_res["output_path"], final_path)
                        sub_res["output_path"] = final_path
                        sub_res["output_paths"] = [final_path]
                        sub_res.pop("already_satisfied", None)
                    except OSError:
                        pass
                    sub_res["source_path"] = src_path
                    sub_res["before_bytes"] = orig_bytes
                    sub_res["before_kb"] = orig_kb
                    sub_res["via"] = f"{via}+{sub_res.get('via') or out_ext}"
                return sub_res

        if ext_in == ".pdf":
            req_indices = parse_page_spec(pages, total_pages=None) if need_page_extract else []
            _emit_status(
                f"Extracting pages {pages} from {src_name}..."
                if need_page_extract
                else f"Reading {src_name}..."
            )
            # Fast vector path first when keeping PDF + optional pypdf installed
            if out_ext == "pdf" and no_resize:
                vec_res = _try_pypdf_extract(src_path, req_indices, max_bytes)
                if vec_res is not None:
                    vec_bytes, vec_pages, vec_total = vec_res
                    out_path = _make_output_path(src_path, "pdf", tag_str, output_dir=output_dir)
                    with open(out_path, "wb") as fh:
                        fh.write(vec_bytes)
                    if callable(invalidate_index_fn):
                        invalidate_index_fn(os.path.dirname(out_path))
                    after_kb = round(len(vec_bytes) / 1024.0, 1)
                    saved_pct = round(max(0.0, (orig_bytes - len(vec_bytes)) * 100.0 / max(1, orig_bytes)), 1)
                    res_vec = {
                        "ok": True,
                        "source_path": src_path,
                        "output_path": out_path,
                        "output_paths": [out_path],
                        "before_bytes": orig_bytes,
                        "after_bytes": len(vec_bytes),
                        "before_kb": orig_kb,
                        "after_kb": after_kb,
                        "saved_percent": saved_pct,
                        "pages_count": vec_pages,
                        "total_source_pages": vec_total,
                        "format": "pdf",
                        "via": "vector_pdf",
                        "elapsed_sec": round(time.monotonic() - t0, 2),
                    }
                    if cache_key is not None:
                        _RECENT_TRANSFORMS[cache_key] = (time.monotonic(), dict(res_vec))
                    return res_vec

            rendered_pages, total_pages = _render_pdf_pages_winrt(src_path, req_indices)
            _emit_status(_work_caption())
            if trim_margins:
                rendered_pages = [_trim_uniform_margins(p) for p in rendered_pages]

            if out_ext == "pdf":
                out_bytes, solve_meta = _solve_under_budget(
                    rendered_pages,
                    "pdf",
                    max_bytes,
                    max_width=max_width,
                    max_height=max_height,
                )
                out_path = _make_output_path(src_path, "pdf", tag_str, output_dir=output_dir)
                with open(out_path, "wb") as fh:
                    fh.write(out_bytes)
                if callable(invalidate_index_fn):
                    invalidate_index_fn(os.path.dirname(out_path))
                after_kb = round(len(out_bytes) / 1024.0, 1)
                saved_pct = round(max(0.0, (orig_bytes - len(out_bytes)) * 100.0 / max(1, orig_bytes)), 1)
                res_pdf = {
                    "ok": True,
                    "source_path": src_path,
                    "output_path": out_path,
                    "output_paths": [out_path],
                    "before_bytes": orig_bytes,
                    "after_bytes": len(out_bytes),
                    "before_kb": orig_kb,
                    "after_kb": after_kb,
                    "saved_percent": saved_pct,
                    "pages_count": len(rendered_pages),
                    "total_source_pages": total_pages,
                    "format": "pdf",
                    **solve_meta,
                    "elapsed_sec": round(time.monotonic() - t0, 2),
                }
                if cache_key is not None:
                    _RECENT_TRANSFORMS[cache_key] = (time.monotonic(), dict(res_pdf))
                return res_pdf

            # PDF -> image(s)
            per_page_paths: list[str] = []
            total_out_bytes = 0
            solve_meta = {}
            for p_idx, pg_img in enumerate(rendered_pages, start=1):
                p_bytes, p_meta = _solve_under_budget(
                    [pg_img],
                    out_ext,
                    max_bytes,
                    max_width=max_width,
                    max_height=max_height,
                )
                solve_meta = p_meta
                pg_tag = f"{tag_str}_p{p_idx}" if len(rendered_pages) > 1 else tag_str
                p_out = _make_output_path(src_path, out_ext, pg_tag, output_dir=output_dir)
                with open(p_out, "wb") as fh:
                    fh.write(p_bytes)
                per_page_paths.append(p_out)
                total_out_bytes += len(p_bytes)
            if callable(invalidate_index_fn) and per_page_paths:
                invalidate_index_fn(os.path.dirname(per_page_paths[0]))
            first_bytes = os.path.getsize(per_page_paths[0])
            saved_pct_im = round(max(0.0, (orig_bytes - first_bytes) * 100.0 / max(1, orig_bytes)), 1)
            res_pimg = {
                "ok": True,
                "source_path": src_path,
                "output_path": per_page_paths[0],
                "output_paths": per_page_paths,
                "before_bytes": orig_bytes,
                "after_bytes": first_bytes,
                "total_after_bytes": total_out_bytes,
                "before_kb": orig_kb,
                "after_kb": round(first_bytes / 1024.0, 1),
                "saved_percent": saved_pct_im,
                "format": out_ext,
                "pages_count": len(per_page_paths),
                "total_source_pages": total_pages,
                **solve_meta,
                "elapsed_sec": round(time.monotonic() - t0, 2),
            }
            if cache_key is not None:
                _RECENT_TRANSFORMS[cache_key] = (time.monotonic(), dict(res_pimg))
            return res_pimg

        if ext_in not in IMAGE_EXTENSIONS:
            return {"ok": False, "error": f"Unsupported source file type '{ext_in}'. Supported: PDF and common images."}

        _emit_status(_work_caption())
        with Image.open(src_path) as im_src:
            img_work = ImageOps.exif_transpose(im_src)
            img_work = img_work.copy()

        if trim_margins:
            img_work = _trim_uniform_margins(img_work)

        out_bytes, solve_meta = _solve_under_budget(
            [img_work],
            out_ext,
            max_bytes,
            max_width=max_width,
            max_height=max_height,
        )
        out_path = _make_output_path(src_path, out_ext, tag_str, output_dir=output_dir)
        with open(out_path, "wb") as fh:
            fh.write(out_bytes)
        if callable(invalidate_index_fn):
            invalidate_index_fn(os.path.dirname(out_path))
        after_kb = round(len(out_bytes) / 1024.0, 1)
        saved_pct = round(max(0.0, (orig_bytes - len(out_bytes)) * 100.0 / max(1, orig_bytes)), 1)
        res_img = {
            "ok": True,
            "source_path": src_path,
            "output_path": out_path,
            "output_paths": [out_path],
            "before_bytes": orig_bytes,
            "after_bytes": len(out_bytes),
            "before_kb": orig_kb,
            "after_kb": after_kb,
            "saved_percent": saved_pct,
            "format": out_ext,
            **solve_meta,
            "elapsed_sec": round(time.monotonic() - t0, 2),
        }
        if cache_key is not None:
            _RECENT_TRANSFORMS[cache_key] = (time.monotonic(), dict(res_img))
        return res_img
    except (ValueError, RuntimeError, OSError) as exc:
        return {"ok": False, "error": str(exc)}
