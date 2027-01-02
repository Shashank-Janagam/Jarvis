"""Standalone smart region, modal/QR card, and active-window auto-cropper + clipboard sharer."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes as wt
import datetime
import io
import os
import pathlib
import re
import struct
from typing import Any, Callable
import unicodedata

import numpy as np
from PIL import Image, ImageGrab

_BROWSER_TITLE_MARKERS = (
    "google chrome",
    "microsoft edge",
    "brave",
    "mozilla firefox",
    "opera",
    "cốc cốc",
    "coc coc",
)

_MODE_ALIASES = {
    "thumb": "thumbnail",
    "img": "thumbnail",
    "image": "thumbnail",
    "photo": "thumbnail",
    "picture": "thumbnail",
    "pic": "thumbnail",
    "poster": "thumbnail",
    "cover": "thumbnail",
    "avatar": "thumbnail",
    "banner": "thumbnail",
    "dialog": "popup",
    "modal": "popup",
    "region": "auto",
    "custom": "auto",
}

_TARGET_FLUFF_WORDS = frozenset({
    "the", "a", "an", "this", "that", "of", "on", "in", "from", "with", "only",
    "thumbnail", "thumb", "image", "img", "photo", "picture", "pic", "poster",
    "card", "video", "clip", "reel", "cover", "banner", "preview", "chart",
    "crop", "snip", "cut", "screenshot", "capture", "part", "section", "area",
})


def _get_work_area(sw: int, sh: int) -> tuple[int, int, int, int]:
    """Return taskbar-safe desktop bounds (left, top, right, bottom)."""
    if os.name == "nt":
        try:
            rc = wt.RECT()
            if ctypes.WinDLL("user32", use_last_error=True).SystemParametersInfoW(48, 0, ctypes.byref(rc), 0):
                return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
        except Exception:
            pass
    return 0, 0, sw, max(200, sh - 48)


def _foreground_window_info(sw: int, sh: int) -> tuple[tuple[int, int, int, int], str]:
    """Return (clamped (x1, y1, x2, y2), title) for the foreground window using DWM extended bounds."""
    wa = _get_work_area(sw, sh)
    if os.name != "nt":
        return wa, ""
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = int(u32.GetForegroundWindow() or 0)
        if not hwnd:
            return wa, ""
        ln = int(u32.GetWindowTextLengthW(hwnd))
        title = ""
        if ln > 0:
            buf = ctypes.create_unicode_buffer(ln + 1)
            u32.GetWindowTextW(hwnd, buf, ln + 1)
            title = buf.value.strip()

        rc = wt.RECT()
        got_rc = False
        try:
            dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
            hr = dwm.DwmGetWindowAttribute(wt.HWND(hwnd), wt.DWORD(9), ctypes.byref(rc), ctypes.sizeof(rc))
            got_rc = (hr == 0)
        except Exception:
            got_rc = False
        if not got_rc:
            got_rc = bool(u32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rc)))
        if not got_rc:
            return wa, title

        x1 = max(0, min(sw - 1, int(rc.left)))
        y1 = max(0, min(sh - 1, int(rc.top)))
        x2 = max(x1 + 2, min(sw, int(rc.right)))
        y2 = max(y1 + 2, min(sh, int(rc.bottom)))
        if (x2 - x1) < 120 or (y2 - y1) < 100 or "jarvis" in title.lower():
            return wa, title
        return (x1, y1, x2, y2), title
    except Exception:
        return wa, ""


def _resolve_snip_dir(folder: str = "") -> pathlib.Path:
    low = str(folder or "").strip().lower()
    home = pathlib.Path.home()
    if low == "desktop":
        return home / "Desktop"
    if low == "downloads":
        return home / "Downloads"
    if low == "documents":
        return home / "Documents"
    if low in ("screenshots",):
        return home / "Pictures" / "Screenshots"
    return home / "Pictures" / "Snips"


def _copy_image_and_path_to_clipboard(file_path: str, img: Image.Image) -> bool:
    """Copy both CF_HDROP (file paste) and CF_DIB (raw image paste) cleanly into Windows clipboard."""
    if os.name != "nt":
        return False
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        u32.OpenClipboard.argtypes = [wt.HWND]
        u32.OpenClipboard.restype = wt.BOOL
        u32.EmptyClipboard.restype = wt.BOOL
        u32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
        u32.SetClipboardData.restype = wt.HANDLE
        u32.CloseClipboard.restype = wt.BOOL

        k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
        k32.GlobalAlloc.restype = wt.HGLOBAL
        k32.GlobalLock.argtypes = [wt.HGLOBAL]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [wt.HGLOBAL]
        k32.GlobalFree.argtypes = [wt.HGLOBAL]

        # Build DROPFILES payload (CF_HDROP = 15)
        abs_p = os.path.abspath(file_path)
        files_u16 = (abs_p + "\0\0").encode("utf-16-le")
        drop_hdr = struct.pack("IIIII", 20, 0, 0, 0, 1)  # pFiles=20, fWide=1
        hdrop_bytes = drop_hdr + files_u16

        # Build DIB payload (CF_DIB = 8): BMP bytes minus 14-byte BITMAPFILEHEADER
        bmp_buf = io.BytesIO()
        img.convert("RGB").save(bmp_buf, format="BMP")
        dib_bytes = bmp_buf.getvalue()[14:]

        if not u32.OpenClipboard(0):
            return False
        try:
            u32.EmptyClipboard()
            ok_any = False
            for fmt, payload in ((15, hdrop_bytes), (8, dib_bytes)):
                hg = k32.GlobalAlloc(0x0002 | 0x0040, len(payload))  # GMEM_MOVEABLE | GMEM_ZEROINIT
                if not hg:
                    continue
                ptr = k32.GlobalLock(hg)
                if not ptr:
                    k32.GlobalFree(hg)
                    continue
                ctypes.memmove(ptr, payload, len(payload))
                k32.GlobalUnlock(hg)
                if u32.SetClipboardData(fmt, hg):
                    ok_any = True
                else:
                    k32.GlobalFree(hg)
            return ok_any
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


def _content_box_for_mode(win_box: tuple[int, int, int, int], title: str, wa: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Return client content bounds excluding taskbar, top floating mascot strip, and browser top chrome."""
    x1, y1, x2, y2 = win_box
    cx1 = max(wa[0], x1)
    cy1 = max(wa[1], y1)
    cx2 = min(wa[2], x2)
    cy2 = min(wa[3], y2)
    if cy1 < wa[1] + 64:
        cy1 = min(cy2 - 120, wa[1] + 64)
    low_t = str(title or "").lower()
    if any(b in low_t for b in _BROWSER_TITLE_MARKERS):
        top_chrome = max(y1 + 92, min(cy2 - 120, y1 + int((y2 - y1) * 0.11)))
        cy1 = max(cy1, top_chrome)
    return cx1, cy1, max(cx1 + 100, cx2), max(cy1 + 100, cy2)


def _trim_uniform_margin(sub: np.ndarray, pad: int = 8) -> tuple[int, int, int, int]:
    """Trim outer near-uniform background strips inside an RGB crop, returning local (dx1, dy1, dx2, dy2)."""
    h, w, _ = sub.shape
    if h < 40 or w < 40:
        return 0, 0, w, h
    bg = np.median(
        np.concatenate([sub[0, :], sub[-1, :], sub[:, 0], sub[:, -1]], axis=0),
        axis=0,
    )
    diff = np.abs(sub.astype(np.int16) - bg.astype(np.int16)).max(axis=2)
    fg = diff >= 14
    ys, xs = np.where(fg)
    if ys.size < max(40, int(h * w * 0.01)):
        return 0, 0, w, h
    x1 = max(0, int(xs.min()) - pad)
    y1 = max(0, int(ys.min()) - pad)
    x2 = min(w, int(xs.max()) + 1 + pad)
    y2 = min(h, int(ys.max()) + 1 + pad)
    if (x2 - x1) < 64 or (y2 - y1) < 64:
        return 0, 0, w, h
    return x1, y1, x2, y2


def _detect_modal_box(arr: np.ndarray, box: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Detect a floating popup/dialog/card surrounded by a dimmed or uniform backdrop."""
    x1, y1, x2, y2 = box
    sub = arr[y1:y2, x1:x2]
    h, w, _ = sub.shape
    if h < 180 or w < 200:
        return None

    step = 4
    ds = sub[::step, ::step].astype(np.int16)
    dh, dw, _ = ds.shape
    if dh < 24 or dw < 24:
        return None

    border_px = np.concatenate([ds[0, :], ds[-1, :], ds[:, 0], ds[:, -1]], axis=0)
    bg_rgb = np.median(border_px, axis=0)
    bg_spread = float(np.median(np.abs(border_px - bg_rgb).max(axis=1)))
    if bg_spread > 26.0:
        return None

    diff = np.abs(ds - bg_rgb).max(axis=2)
    fg = diff >= 26
    row_dens = fg.mean(axis=1)
    col_dens = fg.mean(axis=0)
    # Require margins around edges to look like backdrop rather than full-bleed content
    if row_dens[:2].max() > 0.25 or row_dens[-2:].max() > 0.25 or col_dens[:2].max() > 0.25 or col_dens[-2:].max() > 0.25:
        return None

    ys, xs = np.where(fg)
    if ys.size < 40:
        return None
    lx1, lx2 = int(xs.min()) * step, min(w, (int(xs.max()) + 1) * step)
    ly1, ly2 = int(ys.min()) * step, min(h, (int(ys.max()) + 1) * step)
    bw, bh = lx2 - lx1, ly2 - ly1
    if bw < 140 or bh < 120 or bw > int(w * 0.90) or bh > int(h * 0.92):
        return None

    # Validate internal fill density so scattered small badges don't pretend to be a dialog card
    if float(fg[int(ys.min()):int(ys.max()) + 1, int(xs.min()):int(xs.max()) + 1].mean()) < 0.30:
        return None

    pad = 12
    rx1 = max(x1, x1 + lx1 - pad)
    ry1 = max(y1, y1 + ly1 - pad)
    rx2 = min(x2, x1 + lx2 + pad)
    ry2 = min(y2, y1 + ly2 + pad)
    return rx1, ry1, rx2, ry2


def _detect_qr_box(arr: np.ndarray, box: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Locate a high-contrast square QR / matrix code block inside box using 4x block contrast."""
    x1, y1, x2, y2 = box
    sub = arr[y1:y2, x1:x2]
    h, w, _ = sub.shape
    if h < 80 or w < 80:
        return None

    b = 4
    bh, bw = h // b, w // b
    if bh < 16 or bw < 16:
        return None
    crop = sub[:bh * b, :bw * b]
    blocks = crop.reshape(bh, b, bw, b, 3)
    luma = blocks.mean(axis=(1, 3)).mean(axis=2)
    # Local pixel range across each 4x4 block detects crisp black/white QR module edges
    blk_max = crop.reshape(bh, b, bw, b, 3).max(axis=(1, 3))
    blk_min = crop.reshape(bh, b, bw, b, 3).min(axis=(1, 3))
    contrast = (blk_max.astype(np.int16) - blk_min.astype(np.int16)).max(axis=2)
    sat = (crop.max(axis=2).astype(np.int16) - crop.min(axis=2).astype(np.int16)).reshape(bh, b, bw, b).mean(axis=(1, 3))

    # Candidate QR cells have crisp sharp monochrome transitions AND light/mid average nearby
    qr_cell = (contrast >= 135) & (sat <= 45) & (luma >= 25) & (luma <= 245)
    if int(qr_cell.sum()) < 45:
        return None

    # Find connected runs of QR cells in 2D via simple BFS on sparse True coordinates
    pts_y, pts_x = np.where(qr_cell)
    grid = np.zeros((bh, bw), dtype=bool)
    grid[pts_y, pts_x] = True

    visited = np.zeros((bh, bw), dtype=bool)
    best_comp: tuple[float, int, int, int, int] | None = None
    for sy, sx in zip(pts_y.tolist(), pts_x.tolist()):
        if visited[sy, sx]:
            continue
        stack = [(sy, sx)]
        visited[sy, sx] = True
        min_x = max_x = sx
        min_y = max_y = sy
        cnt = 0
        while stack:
            cy, cx = stack.pop()
            cnt += 1
            if cx < min_x:
                min_x = cx
            if cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            if cy > max_y:
                max_y = cy
            for ny in range(max(0, cy - 3), min(bh, cy + 4)):
                for nx in range(max(0, cx - 3), min(bw, cx + 4)):
                    if grid[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
        cw_px = (max_x - min_x + 1) * b
        ch_px = (max_y - min_y + 1) * b
        if cw_px < 68 or ch_px < 68:
            continue
        ratio = cw_px / max(1.0, float(ch_px))
        if not (0.62 <= ratio <= 1.62):
            continue
        area_cells = (max_x - min_x + 1) * (max_y - min_y + 1)
        fill_density = cnt / max(1.0, float(area_cells))
        if fill_density < 0.16:
            continue
        # Score high density + squareness + moderate size
        sq_bonus = 1.0 - min(0.5, abs(1.0 - ratio))
        score = cnt * fill_density * sq_bonus
        if best_comp is None or score > best_comp[0]:
            best_comp = (score, min_x * b, min_y * b, (max_x + 1) * b, (max_y + 1) * b)

    if best_comp is None:
        return None
    _, lx1, ly1, lx2, ly2 = best_comp
    pad = 18
    return (
        max(x1, x1 + lx1 - pad),
        max(y1, y1 + ly1 - pad),
        min(x2, x1 + lx2 + pad),
        min(y2, y1 + ly2 + pad),
    )


def _detect_content_card_box(arr: np.ndarray, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Detect the cleanest visual card/panel region inside content bounds using edge/fill contrast."""
    x1, y1, x2, y2 = box
    sub = arr[y1:y2, x1:x2]
    h, w, _ = sub.shape
    if h < 140 or w < 160:
        return box

    # Try trimming outer blank margins cleanly first
    dx1, dy1, dx2, dy2 = _trim_uniform_margin(sub, pad=10)
    trimmed = sub[dy1:dy2, dx1:dx2]
    tw, th = dx2 - dx1, dy2 - dy1
    if tw >= 160 and th >= 120 and (tw * th) < int(w * h * 0.85):
        return x1 + dx1, y1 + dy1, x1 + dx2, y1 + dy2

    # Edge-projection energy on 4x downscale for bright/dense panels surrounded by whitespace
    ds = trimmed[::4, ::4].astype(np.int16)
    if ds.shape[0] >= 16 and ds.shape[1] >= 16:
        gx = np.abs(np.diff(ds, axis=1, prepend=ds[:, :1])).max(axis=2)
        gy = np.abs(np.diff(ds, axis=0, prepend=ds[:1, :])).max(axis=2)
        edges = (gx + gy) >= 20
        eys, exs = np.where(edges)
        if eys.size >= 40:
            ex1 = x1 + dx1 + max(0, int(exs.min()) * 4 - 12)
            ey1 = y1 + dy1 + max(0, int(eys.min()) * 4 - 12)
            ex2 = min(x2, x1 + dx1 + (int(exs.max()) + 1) * 4 + 12)
            ey2 = min(y2, y1 + dy1 + (int(eys.max()) + 1) * 4 + 12)
            if (ex2 - ex1) >= 160 and (ey2 - ey1) >= 120:
                return ex1, ey1, ex2, ey2
    return x1 + dx1, y1 + dy1, x1 + dx2, y1 + dy2


def _fold_text(s: str) -> str:
    txt = unicodedata.normalize("NFKD", str(s or ""))
    txt = "".join(ch for ch in txt if not unicodedata.combining(ch))
    return " ".join(txt.lower().split())


def _strip_target_fluff(target: str) -> str:
    raw = _fold_text(target)
    if not raw:
        return ""
    toks = re.findall(r"[a-z0-9$€£₹\u0c00-\u0c7f]+", raw)
    core = [tk for tk in toks if tk not in _TARGET_FLUFF_WORDS]
    if core:
        return " ".join(core)
    return ""


def _resolve_norm_box(
    box: Any,
    sw: int,
    sh: int,
) -> tuple[int, int, int, int] | None:
    """Convert normalized [x1, y1, x2, y2] (0..1000 or 0..1) into clamped integer pixel bounds."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    try:
        vals = [float(v) for v in box]
    except (TypeError, ValueError):
        return None
    if max(abs(v) for v in vals) <= 1.05:
        vals = [vals[0] * sw, vals[1] * sh, vals[2] * sw, vals[3] * sh]
    else:
        vals = [vals[0] * sw / 1000.0, vals[1] * sh / 1000.0, vals[2] * sw / 1000.0, vals[3] * sh / 1000.0]
    x1 = max(0, min(sw - 2, int(round(min(vals[0], vals[2])))))
    y1 = max(0, min(sh - 2, int(round(min(vals[1], vals[3])))))
    x2 = max(x1 + 2, min(sw, int(round(max(vals[0], vals[2])))))
    y2 = max(y1 + 2, min(sh, int(round(max(vals[1], vals[3])))))
    if (x2 - x1) < 20 or (y2 - y1) < 20:
        return None
    return x1, y1, x2, y2


def _box_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = float((ix2 - ix1) * (iy2 - iy1))
    ua = float(max(1, (a[2] - a[0]) * (a[3] - a[1]))) + float(max(1, (b[2] - b[0]) * (b[3] - b[1]))) - inter
    return inter / max(1.0, ua)


def _estimate_local_bg(sub: np.ndarray) -> np.ndarray:
    """Estimate dominant solid/flat background RGB color via mode clustering of low-gradient pixels."""
    ds = sub[::2, ::2].astype(np.int16)
    if ds.size == 0:
        return np.array([0, 0, 0], dtype=np.int16)
    gx = np.abs(np.diff(ds, axis=1, prepend=ds[:, :1])).max(axis=2)
    gy = np.abs(np.diff(ds, axis=0, prepend=ds[:1, :])).max(axis=2)
    flat = ds[(gx + gy) <= 8]
    if len(flat) < 20:
        return np.median(ds.reshape(-1, 3), axis=0).astype(np.int16)
    bins = np.clip(flat // 16, 0, 15)
    keys = bins[:, 0] * 256 + bins[:, 1] * 16 + bins[:, 2]
    vals, cnts = np.unique(keys, return_counts=True)
    best_k = vals[int(np.argmax(cnts))]
    return np.median(flat[keys == best_k], axis=0).astype(np.int16)


def _tighten_edge_margin(
    arr: np.ndarray,
    bg_rgb: np.ndarray,
    box: tuple[int, int, int, int],
    *,
    min_frac: float = 0.22,
    max_trim: int = 12,
    diff_thr: int = 16,
) -> tuple[int, int, int, int]:
    """Trim outer rows/columns that are mostly background halo while keeping rounded corners intact."""
    x1, y1, x2, y2 = box
    if (x2 - x1) < 56 or (y2 - y1) < 48:
        return box
    sub = arr[y1:y2, x1:x2]
    fg = np.abs(sub.astype(np.int16) - bg_rgb).max(axis=2) >= max(8, int(diff_thr))
    row_d = fg.mean(axis=1)
    col_d = fg.mean(axis=0)
    ty1 = 0
    while ty1 < min(max_trim, len(row_d) - 42) and row_d[ty1] < min_frac:
        ty1 += 1
    ty2 = len(row_d)
    while ty2 > ty1 + 42 and (len(row_d) - ty2) < max_trim and row_d[ty2 - 1] < min_frac:
        ty2 -= 1
    tx1 = 0
    while tx1 < min(max_trim, len(col_d) - 52) and col_d[tx1] < min_frac:
        tx1 += 1
    tx2 = len(col_d)
    while tx2 > tx1 + 52 and (len(col_d) - tx2) < max_trim and col_d[tx2 - 1] < min_frac:
        tx2 -= 1
    return x1 + tx1, y1 + ty1, x1 + tx2, y1 + ty2


def _find_dense_visuals(
    arr: np.ndarray,
    region: tuple[int, int, int, int],
    bg_rgb: np.ndarray,
    *,
    max_w: int,
    max_h: int,
    bg_diff_thr: int = 16,
    edge_thr: int = 24,
    min_w: int = 60,
    min_h: int = 42,
    min_fill: float = 0.46,
) -> list[tuple[int, int, int, int, float]]:
    """Find dense rectangular visual components (thumbnails, charts, photos) via connected-component BFS."""
    rx1, ry1, rx2, ry2 = region
    sub = arr[ry1:ry2, rx1:rx2]
    h, w, _ = sub.shape
    if h < min_h or w < min_w:
        return []
    b = 2 if (h * w) <= 750_000 else 4
    ds = sub[::b, ::b].astype(np.int16)
    dh, dw, _ = ds.shape
    if dh < 12 or dw < 12:
        return []
    gx = np.abs(np.diff(ds, axis=1, prepend=ds[:, :1])).max(axis=2)
    gy = np.abs(np.diff(ds, axis=0, prepend=ds[:1, :])).max(axis=2)
    fg = (np.abs(ds - bg_rgb).max(axis=2) >= int(bg_diff_thr)) | ((gx + gy) >= int(edge_thr))
    visited = np.zeros((dh, dw), dtype=bool)
    ys, xs = np.where(fg)
    out: list[tuple[int, int, int, int, float]] = []
    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if visited[sy, sx]:
            continue
        stack = [(sy, sx)]
        visited[sy, sx] = True
        mx1 = mx2 = sx
        my1 = my2 = sy
        cnt = 0
        while stack:
            cy, cx = stack.pop()
            cnt += 1
            if cx < mx1:
                mx1 = cx
            if cx > mx2:
                mx2 = cx
            if cy < my1:
                my1 = cy
            if cy > my2:
                my2 = cy
            for ny in range(max(0, cy - 1), min(dh, cy + 2)):
                for nx in range(max(0, cx - 1), min(dw, cx + 2)):
                    if fg[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
        bx1 = rx1 + mx1 * b
        by1 = ry1 + my1 * b
        bx2 = min(rx2, rx1 + (mx2 + 1) * b)
        by2 = min(ry2, ry1 + (my2 + 1) * b)
        bw, bh = bx2 - bx1, by2 - by1
        if bw < min_w or bh < min_h or bw > max_w or bh > max_h:
            continue
        fill = cnt / max(1, (mx2 - mx1 + 1) * (my2 - my1 + 1))
        ratio = bw / max(1.0, float(bh))
        if fill < min_fill or not (0.38 <= ratio <= 3.2):
            continue
        tx1, ty1, tx2, ty2 = _tighten_edge_margin(
            arr, bg_rgb, (bx1, by1, bx2, by2), diff_thr=max(9, bg_diff_thr - 2)
        )
        out.append((tx1, ty1, tx2, ty2, fill))
    return out


def _match_target_anchors(
    core_q: str,
    uia_boxes: list[dict] | None,
    ocr_lines: list[dict] | None,
    bounds: tuple[int, int, int, int],
) -> tuple[list[dict], list[dict]]:
    """Return (ranked_anchors, uia_visual_boxes) inside bounds matching core_q."""
    bx1, by1, bx2, by2 = bounds
    bw, bh = max(1, bx2 - bx1), max(1, by2 - by1)
    q_toks = [t for t in re.findall(r"[a-z0-9\u0c00-\u0c7f]+", core_q) if len(t) >= 2]
    q_toks = q_toks or re.findall(r"[a-z0-9\u0c00-\u0c7f]+", core_q)
    anchors: list[tuple[tuple[int, int, int, int], dict]] = []
    uia_visuals: list[dict] = []
    seen_a: set[tuple[int, int, int, int]] = set()
    seen_v: set[tuple[int, int, int, int]] = set()

    def _in_bounds(rc: tuple[int, int, int, int]) -> bool:
        x1, y1, x2, y2 = rc
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        return bx1 - 12 <= cx <= bx2 + 12 and by1 - 12 <= cy <= by2 + 12

    def _score_text(text: str) -> int | None:
        ft = _fold_text(text)
        if not ft or not q_toks:
            return None
        if ft == core_q:
            return 0
        if core_q in ft:
            return 1
        words_set = set(re.findall(r"[a-z0-9\u0c00-\u0c7f]+", ft))
        if all((t in words_set or t in ft) for t in q_toks):
            return 2
        if len(q_toks) >= 2:
            hits = sum(1 for t in q_toks if (t in words_set or t in ft))
            if hits >= max(1, len(q_toks) - 1):
                return 3
        return None

    for item in (uia_boxes or ()):
        rc = item.get("box")
        if not isinstance(rc, (list, tuple)) or len(rc) != 4:
            continue
        x1, y1, x2, y2 = int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3])
        if (x2 - x1) < 8 or (y2 - y1) < 8 or not _in_bounds((x1, y1, x2, y2)):
            continue
        ew, eh = x2 - x1, y2 - y1
        if ew >= int(bw * 0.88) and eh >= int(bh * 0.88):
            continue
        ctype = str(item.get("type") or "")
        nm = str(item.get("name") or "").strip()
        is_vis_img = ctype == "Image" and 52 <= ew <= int(bw * 0.92) and 40 <= eh <= int(bh * 0.90)
        is_vis_wrap = ctype in ("Hyperlink", "Group", "Custom") and ew >= 108 and eh >= 64 and ew <= int(bw * 0.88) and eh <= int(bh * 0.85)
        if (is_vis_img or is_vis_wrap) and 0.38 <= (ew / max(1.0, eh)) <= 3.2:
            kv = (x1 // 4, y1 // 4, x2 // 4, y2 // 4)
            if kv not in seen_v:
                seen_v.add(kv)
                uia_visuals.append({"name": nm, "type": ctype, "box": (x1, y1, x2, y2)})
        if not nm:
            continue
        tier = _score_text(nm)
        if tier is None:
            continue
        ka = (x1 // 4, y1 // 4, x2 // 4, y2 // 4)
        if ka in seen_a:
            continue
        seen_a.add(ka)
        hdr_pen = 1 if y1 < by1 + 68 else 0
        anchors.append(((tier, hdr_pen, ew * eh, y1, x1), {"name": nm, "type": ctype, "box": (x1, y1, x2, y2), "tier": tier}))

    for ln in (ocr_lines or ()):
        lx = int(ln.get("x", 0))
        ly = int(ln.get("y", 0))
        lw = int(ln.get("w", 0))
        lh = int(ln.get("h", 0))
        lbox = (lx, ly, lx + lw, ly + lh)
        if lw < 4 or lh < 4 or not _in_bounds(lbox):
            continue
        words = ln.get("words") or []
        n_w = len(q_toks)
        matched_span = False
        if words and 1 <= n_w <= 4:
            for sp_len in range(n_w, min(len(words), n_w + 1) + 1):
                for idx_w in range(len(words) - sp_len + 1):
                    chunk = words[idx_w : idx_w + sp_len]
                    span_txt = " ".join(str(w.get("t") or "") for w in chunk)
                    sc_w = _score_text(span_txt)
                    if sc_w is not None and sc_w <= 2:
                        wx1 = min(int(w.get("x", 0)) for w in chunk)
                        wy1 = min(int(w.get("y", 0)) for w in chunk)
                        wx2 = max(int(w.get("x", 0)) + int(w.get("w", 0)) for w in chunk)
                        wy2 = max(int(w.get("y", 0)) + int(w.get("h", 0)) for w in chunk)
                        ka = (wx1 // 4, wy1 // 4, wx2 // 4, wy2 // 4)
                        if ka not in seen_a:
                            seen_a.add(ka)
                            hdr_pen = 1 if wy1 < by1 + 68 else 0
                            anchors.append(((sc_w, hdr_pen, (wx2 - wx1) * (wy2 - wy1), wy1, wx1), {"name": span_txt, "type": "OCR", "box": (wx1, wy1, wx2, wy2), "tier": sc_w}))
                        matched_span = True
        if not matched_span:
            lt = str(ln.get("t") or "").strip()
            sc_l = _score_text(lt)
            if sc_l is not None:
                ka = (lbox[0] // 4, lbox[1] // 4, lbox[2] // 4, lbox[3] // 4)
                if ka not in seen_a:
                    seen_a.add(ka)
                    hdr_pen = 1 if lbox[1] < by1 + 68 else 0
                    anchors.append(((sc_l, hdr_pen, lw * lh, lbox[1], lbox[0]), {"name": lt, "type": "OCR", "box": lbox, "tier": sc_l}))

    anchors.sort(key=lambda item: item[0])
    return [a for _, a in anchors[:10]], uia_visuals


def _wants_small_icon(target: str) -> bool:
    return bool(re.search(r"\b(?:avatar|profile\s*(?:pic|photo|image)|dp|icon|logo|badge)\b", str(target or "").lower()))


def _orient_box_for_anchors(
    raw_box: Any,
    sw: int,
    sh: int,
    anchors: list[dict],
) -> tuple[int, int, int, int] | None:
    """Resolve [x1,y1,x2,y2] (or swapped [ymin,xmin,ymax,xmax] if only that aligns with anchors), or None if stale."""
    b_xy = _resolve_norm_box(raw_box, sw, sh)
    if b_xy is None or not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
        return b_xy
    if not anchors:
        return b_xy
    b_yx = _resolve_norm_box([raw_box[1], raw_box[0], raw_box[3], raw_box[2]], sw, sh)

    def _anchor_dist(bx: tuple[int, int, int, int] | None) -> float:
        if bx is None:
            return 1e9
        best = 1e9
        for a in anchors[:4]:
            ax1, ay1, ax2, ay2 = a["box"]
            dx = max(0, ax1 - bx[2], bx[0] - ax2)
            dy = max(0, ay1 - bx[3], bx[1] - ay2)
            d = float(dx + dy)
            if d < best:
                best = d
        return best

    d_xy = _anchor_dist(b_xy)
    d_yx = _anchor_dist(b_yx)
    if d_yx <= 260 and d_yx + 120 < d_xy:
        return b_yx
    if d_xy <= 340:
        return b_xy
    if d_yx <= 340:
        return b_yx
    return None


def _pick_thumbnail_for_anchor(
    arr: np.ndarray,
    bounds: tuple[int, int, int, int],
    anchor: dict,
    uia_visuals: list[dict],
    box_hint: tuple[int, int, int, int] | None = None,
    *,
    require_hero: bool = False,
) -> tuple[tuple[int, int, int, int] | None, np.ndarray]:
    """Find the best thumbnail/image box paired with an anchor rect via visual components and UIA images."""
    bx1, by1, bx2, by2 = bounds
    bw_tot, bh_tot = max(1, bx2 - bx1), max(1, by2 - by1)
    ax1, ay1, ax2, ay2 = anchor["box"]
    ax_mid, ay_mid = (ax1 + ax2) // 2, (ay1 + ay2) // 2

    rx1 = max(bx1, ax1 - max(640, int(bw_tot * 0.58)))
    rx2 = min(bx2, ax2 + max(380, int(bw_tot * 0.40)))
    ry1 = max(by1, ay1 - max(420, int(bh_tot * 0.65)))
    ry2 = min(by2, ay2 + max(340, int(bh_tot * 0.50)))
    if box_hint is not None:
        rx1 = min(rx1, max(bx1, box_hint[0] - 40))
        ry1 = min(ry1, max(by1, box_hint[1] - 40))
        rx2 = max(rx2, min(bx2, box_hint[2] + 40))
        ry2 = max(ry2, min(by2, box_hint[3] + 40))

    sub = arr[ry1:ry2, rx1:rx2]
    bg_rgb = _estimate_local_bg(sub)
    max_cw = int(bw_tot * (0.92 if box_hint is not None else 0.90))
    max_ch = int(bh_tot * (0.90 if box_hint is not None else 0.85))
    comps = _find_dense_visuals(arr, (rx1, ry1, rx2, ry2), bg_rgb, max_w=max_cw, max_h=max_ch)

    def _is_hero(cw: int, ch: int) -> bool:
        return cw >= 104 and ch >= 60 and (cw * ch) >= 7500

    def _collect_scored(cand_comps: list[tuple[int, int, int, int, float]], allow_small: bool) -> list[tuple[tuple[int, int, int, float], tuple[int, int, int, int]]]:
        out_sc: list[tuple[tuple[int, int, int, float], tuple[int, int, int, int]]] = []

        def _score_cand(rc: tuple[int, int, int, int], source_pen: int = 0) -> None:
            cx1, cy1, cx2, cy2 = rc
            cw, ch = cx2 - cx1, cy2 - cy1
            hero = _is_hero(cw, ch)
            if not allow_small and not hero:
                return
            size_tier = 0 if hero else 1
            cx_mid, cy_mid = (cx1 + cx2) // 2, (cy1 + cy2) // 2
            hint_pen = 0 if (box_hint is None or _box_iou(rc, box_hint) >= 0.25) else 1
            horiz_ov = max(0, min(cx2, ax2) - max(cx1, ax1))
            same_col_band = horiz_ov > 0 or (cx1 - 44 <= ax_mid <= cx2 + 44)
            # 1. Anchor inside thumbnail/image (e.g. text overlaid on thumbnail or matched <img> alt)
            if cx1 <= ax_mid <= cx2 and cy1 <= ay_mid <= cy2:
                if not (anchor.get("type") not in ("Image", "OCR") and cw > (ax2 - ax1) * 1.4 and ch > (ay2 - ay1) * 1.4 and cw > int(bw_tot * 0.48)):
                    out_sc.append(((size_tier, hint_pen, 0 + source_pen, float(abs(cy_mid - ay_mid))), rc))
                    return
            # 2. Horizontal row card: adjacent left visual (tight gap, not across neighbor columns)
            if cy1 - 24 <= ay_mid <= cy2 + 24:
                if cx2 <= ax1 + 18 and (ax1 - cx2) <= 185:
                    out_sc.append(((size_tier, hint_pen, 1 + source_pen, float(abs(cy_mid - ay_mid)) + max(0, ax1 - cx2) * 0.6), rc))
                    return
            # 3. Vertical grid card: hero visual directly above title
            if same_col_band:
                if cy2 <= ay1 + 24 and (ay1 - cy2) <= 240:
                    out_sc.append(((size_tier, hint_pen, 1 + source_pen, float(max(0, ay1 - cy2)) + abs(cx_mid - ax_mid) * 0.25), rc))
                    return
            # 4. Secondary layouts: adjacent right or directly below
            if cy1 - 24 <= ay_mid <= cy2 + 24 and cx1 >= ax2 - 18 and (cx1 - ax2) <= 185:
                out_sc.append(((size_tier, hint_pen, 2 + source_pen, float(abs(cy_mid - ay_mid)) + max(0, cx1 - ax2) * 0.6), rc))
                return
            if same_col_band and cy1 >= ay2 - 24 and (cy1 - ay2) <= 220:
                out_sc.append(((size_tier, hint_pen, 2 + source_pen, float(max(0, cy1 - ay2)) + abs(cx_mid - ax_mid) * 0.25), rc))
                return

        for c_x1, c_y1, c_x2, c_y2, _fl in cand_comps:
            _score_cand((c_x1, c_y1, c_x2, c_y2), source_pen=0)

        for uv in uia_visuals:
            ux1, uy1, ux2, uy2 = uv["box"]
            u_pen = 1 if uv.get("type") == "Image" else 2
            for c_x1, c_y1, c_x2, c_y2, _fl in cand_comps:
                if _box_iou((ux1, uy1, ux2, uy2), (c_x1, c_y1, c_x2, c_y2)) >= 0.55:
                    _score_cand((c_x1, c_y1, c_x2, c_y2), source_pen=0)
                    break
            else:
                _score_cand((ux1, uy1, ux2, uy2), source_pen=u_pen)

        return out_sc

    allow_small = not require_hero
    scored = _collect_scored(comps, allow_small=False)
    if not scored:
        # Soft-contrast pass clipped cleanly above/left of anchor text so pure black/white posters detach cleanly without text bleed.
        soft_comps: list[tuple[int, int, int, int, float]] = []
        if ay1 - ry1 >= 60:
            soft_comps.extend(
                _find_dense_visuals(
                    arr, (rx1, ry1, rx2, min(ry2, ay1 + 6)), bg_rgb,
                    max_w=max_cw, max_h=max_ch, bg_diff_thr=10, edge_thr=20, min_w=104, min_h=60, min_fill=0.44,
                )
            )
        if ax1 - rx1 >= 104:
            ly1 = max(ry1, ay1 - 160)
            ly2 = min(ry2, ay2 + 160)
            soft_comps.extend(
                _find_dense_visuals(
                    arr, (rx1, ly1, min(rx2, ax1 + 6), ly2), bg_rgb,
                    max_w=max_cw, max_h=max_ch, bg_diff_thr=10, edge_thr=20, min_w=104, min_h=60, min_fill=0.44,
                )
            )
        if soft_comps:
            scored = _collect_scored(soft_comps, allow_small=False)
    if not scored and allow_small:
        scored = _collect_scored(comps, allow_small=True)

    if not scored:
        return None, bg_rgb
    scored.sort(key=lambda item: item[0])
    return scored[0][1], bg_rgb


def _detect_target_region(
    arr: np.ndarray,
    bounds: tuple[int, int, int, int],
    *,
    target: str = "",
    mode: str = "auto",
    uia_boxes: list[dict] | None = None,
    ocr_lines: list[dict] | None = None,
    raw_box: Any = None,
    box_hint: tuple[int, int, int, int] | None = None,
) -> tuple[tuple[int, int, int, int] | None, str]:
    """Resolve crop box for a named target or normalized box hint."""
    sw_arr, sh_arr = arr.shape[1], arr.shape[0]
    core_q = _strip_target_fluff(target)
    if core_q:
        anchors, uia_visuals = _match_target_anchors(core_q, uia_boxes, ocr_lines, bounds)
        if raw_box is not None:
            box_hint = _orient_box_for_anchors(raw_box, sw_arr, sh_arr, anchors)
        if box_hint is not None and anchors:
            anchors.sort(
                key=lambda a: (
                    0 if _box_iou(a["box"], box_hint) > 0.0 or (
                        box_hint[0] - 40 <= (a["box"][0] + a["box"][2]) // 2 <= box_hint[2] + 400
                        and box_hint[1] - 40 <= (a["box"][1] + a["box"][3]) // 2 <= box_hint[3] + 240
                    ) else 1,
                    int(a.get("tier", 9)),
                )
            )
        req_hero_only = (mode == "thumbnail") and not _wants_small_icon(target)
        if mode == "thumbnail":
            for anc in anchors:
                if anc.get("type") == "Image":
                    aw, ah = anc["box"][2] - anc["box"][0], anc["box"][3] - anc["box"][1]
                    if not req_hero_only or (aw >= 104 and ah >= 60):
                        return anc["box"], "thumbnail"
                t_box, _ = _pick_thumbnail_for_anchor(
                    arr, bounds, anc, uia_visuals, box_hint=box_hint, require_hero=req_hero_only
                )
                if t_box is not None:
                    return t_box, "thumbnail"
        elif mode in ("card", "auto", "popup") and anchors:
            bw_tot = max(1, bounds[2] - bounds[0])
            bh_tot = max(1, bounds[3] - bounds[1])
            for anc in anchors:
                t_box, bg_card = _pick_thumbnail_for_anchor(
                    arr, bounds, anc, uia_visuals, box_hint=box_hint, require_hero=not _wants_small_icon(target)
                )
                if t_box is not None:
                    ax1, ay1, ax2, ay2 = anc["box"]
                    ux1 = max(bounds[0], min(t_box[0], ax1) - 4)
                    uy1 = max(bounds[1], min(t_box[1], ay1) - 4)
                    ux2 = min(bounds[2], max(t_box[2], ax2) + 8)
                    uy2 = min(bounds[3], max(t_box[3], ay2) + 8)
                    is_horiz_card = ax1 >= (t_box[2] - 12) or ax2 <= (t_box[0] + 12)
                    is_vert_below = ay1 >= (t_box[3] - 16)
                    # Include sibling text lines belonging strictly to this card's orientation.
                    for ln_c in (ocr_lines or ()):
                        lx1 = int(ln_c.get("x", 0))
                        ly1 = int(ln_c.get("y", 0))
                        lx2 = lx1 + int(ln_c.get("w", 0))
                        ly2 = ly1 + int(ln_c.get("h", 0))
                        if lx2 <= lx1 or ly2 <= ly1:
                            continue
                        same_row_band = is_horiz_card and (t_box[1] - 6) <= ly1 and ly2 <= (t_box[3] + 10) and lx1 >= (t_box[2] - 12) and lx1 <= (max(t_box[2], ax2) + 180)
                        same_col_below = (not is_horiz_card) and is_vert_below and (t_box[0] - 24) <= lx1 < (t_box[2] - 8) and ly1 >= (t_box[3] - 8) and ly2 <= (max(t_box[3], ay2) + 64)
                        if same_row_band or same_col_below:
                            ux1 = max(bounds[0], min(ux1, lx1 - 4))
                            uy1 = max(bounds[1], min(uy1, ly1 - 4))
                            ux2 = min(bounds[2], max(ux2, lx2 + 8))
                            uy2 = min(bounds[3], max(uy2, ly2 + 8))
                    if (ux2 - ux1) <= int(bw_tot * 0.85) and (uy2 - uy1) <= int(bh_tot * 0.85):
                        return (ux1, uy1, ux2, uy2), "target_card"
                    return t_box, "thumbnail_fallback"
                ax1, ay1, ax2, ay2 = anc["box"]
                if (ax2 - ax1) >= 60 and (ay2 - ay1) >= 42:
                    return (ax1, ay1, ax2, ay2), "target_element"
        if box_hint is None:
            return None, "target_not_found"

    if box_hint is not None:
        hx1, hy1, hx2, hy2 = box_hint
        pad_x1 = max(0, hx1 - 28)
        pad_y1 = max(0, hy1 - 28)
        pad_x2 = min(arr.shape[1], hx2 + 28)
        pad_y2 = min(arr.shape[0], hy2 + 28)
        bg_rgb = _estimate_local_bg(arr[pad_y1:pad_y2, pad_x1:pad_x2])
        comps = _find_dense_visuals(
            arr,
            (pad_x1, pad_y1, pad_x2, pad_y2),
            bg_rgb,
            max_w=min(arr.shape[1], (hx2 - hx1) + 56),
            max_h=min(arr.shape[0], (hy2 - hy1) + 56),
        )
        best_snap = None
        best_iou = 0.0
        for cx1, cy1, cx2, cy2, _fl in comps:
            iou = _box_iou((cx1, cy1, cx2, cy2), box_hint)
            if iou > best_iou:
                best_iou = iou
                best_snap = (cx1, cy1, cx2, cy2)
        if best_snap is None or best_iou < 0.45:
            soft_box_comps = _find_dense_visuals(
                arr,
                (pad_x1, pad_y1, pad_x2, pad_y2),
                bg_rgb,
                max_w=min(arr.shape[1], (hx2 - hx1) + 56),
                max_h=min(arr.shape[0], (hy2 - hy1) + 56),
                bg_diff_thr=10,
                edge_thr=20,
            )
            for cx1, cy1, cx2, cy2, _fl in soft_box_comps:
                iou = _box_iou((cx1, cy1, cx2, cy2), box_hint)
                if iou > best_iou:
                    best_iou = iou
                    best_snap = (cx1, cy1, cx2, cy2)
        if best_snap is not None and best_iou >= 0.45:
            return best_snap, "box_snapped"
        tx1, ty1, tx2, ty2 = _tighten_edge_margin(arr, bg_rgb, box_hint, min_frac=0.14, max_trim=18)
        return (tx1, ty1, tx2, ty2), "box"

    return None, ""


def snip_region(
    *,
    mode: str = "auto",
    folder: str = "",
    filename: str = "",
    copy_clipboard: bool = True,
    target: str = "",
    box: list[float] | tuple[float, ...] | None = None,
    grab_img: Image.Image | None = None,
    uia_boxes: list[dict] | None = None,
    ocr_lines: list[dict] | None = None,
    uia_boxes_fn: Callable[[], list[dict]] | None = None,
    ocr_lines_fn: Callable[[Image.Image], list[dict]] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Capture & smart-crop the target screen region (thumbnail, card, QR, popup, or active window).

    Returns (result_dict, preview_jpeg_b64).
    """
    raw_mode = str(mode or "auto").strip().lower()
    req_mode = _MODE_ALIASES.get(raw_mode, raw_mode)
    if req_mode not in ("auto", "qr", "popup", "card", "thumbnail", "window", "chart", "code"):
        req_mode = "auto"

    target_str = str(target or "").strip()
    if req_mode == "auto" and any(w in target_str.lower() for w in ("thumbnail", "thumb", "image", "photo", "pic", "poster", "cover")):
        req_mode = "thumbnail"

    try:
        full_img = grab_img.convert("RGB") if grab_img is not None else ImageGrab.grab().convert("RGB")
    except Exception as exc:
        return {"ok": False, "error": f"Screen capture failed: {exc}"}, None

    sw, sh = full_img.size
    arr = np.asarray(full_img)
    if grab_img is not None:
        wa = (0, 0, sw, sh)
        win_box, win_title = wa, ""
        content_box = wa
    else:
        wa = _get_work_area(sw, sh)
        win_box, win_title = _foreground_window_info(sw, sh)
        content_box = _content_box_for_mode(win_box, win_title, wa)
    box_hint = _resolve_norm_box(box, sw, sh)

    crop_box: tuple[int, int, int, int]
    used_mode = req_mode

    if req_mode == "window" and not target_str and box_hint is None:
        crop_box = win_box
    elif target_str or box_hint is not None or req_mode == "thumbnail":
        if target_str:
            if uia_boxes is None and callable(uia_boxes_fn):
                try:
                    uia_boxes = uia_boxes_fn()
                except Exception:
                    uia_boxes = []
            if ocr_lines is None and callable(ocr_lines_fn):
                try:
                    ocr_lines = ocr_lines_fn(full_img)
                except Exception:
                    ocr_lines = []
        det_bounds = wa if (box_hint is not None and box_hint[1] < content_box[1]) else content_box
        t_crop, t_mode = _detect_target_region(
            arr,
            det_bounds,
            target=target_str,
            mode=("thumbnail" if req_mode == "thumbnail" else req_mode),
            uia_boxes=uia_boxes,
            ocr_lines=ocr_lines,
            raw_box=box,
            box_hint=box_hint,
        )
        if t_crop is not None:
            crop_box = t_crop
            used_mode = t_mode or req_mode
        elif target_str:
            return {
                "ok": False,
                "target_not_found": True,
                "error": (
                    f"Could not locate '{target_str}' cleanly on the active screen to crop. "
                    "Verify it is visible with see_screen() and pass box=[x1, y1, x2, y2] in 0..1000 coordinates."
                ),
            }, None
        else:
            return {
                "ok": False,
                "error": "Pass target='<item/channel/title>' or box=[x1, y1, x2, y2] (0..1000) to crop a specific thumbnail.",
            }, None
    elif req_mode == "qr":
        modal_box = _detect_modal_box(arr, content_box) or _detect_modal_box(arr, wa)
        qr_box = _detect_qr_box(arr, modal_box or content_box)
        if qr_box is not None:
            crop_box = qr_box
            used_mode = "qr"
        elif modal_box is not None:
            crop_box = modal_box
            used_mode = "popup_fallback"
        else:
            crop_box = _detect_content_card_box(arr, content_box)
            used_mode = "card_fallback"
    elif req_mode in ("popup", "card"):
        modal_box = _detect_modal_box(arr, content_box) or _detect_modal_box(arr, wa)
        if modal_box is not None:
            crop_box = modal_box
            used_mode = "popup"
        else:
            crop_box = _detect_content_card_box(arr, content_box)
            used_mode = "card"
    else:  # "auto", "chart", "code"
        modal_box = _detect_modal_box(arr, content_box) or _detect_modal_box(arr, wa)
        if modal_box is not None and req_mode == "auto":
            crop_box = modal_box
            used_mode = "popup"
        else:
            crop_box = _detect_content_card_box(arr, content_box)
            used_mode = "card"

    x1, y1, x2, y2 = (
        max(0, min(sw - 2, int(crop_box[0]))),
        max(0, min(sh - 2, int(crop_box[1]))),
        max(2, min(sw, int(crop_box[2]))),
        max(2, min(sh, int(crop_box[3]))),
    )
    if (x2 - x1) < 40 or (y2 - y1) < 40:
        x1, y1, x2, y2 = content_box

    cropped = full_img.crop((x1, y1, x2, y2))

    out_dir = _resolve_snip_dir(folder)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": f"Could not create snip folder: {exc}"}, None

    clean_fn = os.path.basename(str(filename or "").strip())
    if clean_fn:
        if "." not in clean_fn:
            clean_fn += ".png"
    else:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        clean_fn = f"Snip_{stamp}.png"

    dest = out_dir / clean_fn
    if dest.exists():
        stem, ext = dest.stem, dest.suffix or ".png"
        idx = 2
        while (out_dir / f"{stem}_{idx}{ext}").exists():
            idx += 1
        dest = out_dir / f"{stem}_{idx}{ext}"

    try:
        cropped.save(dest, format="PNG", optimize=True)
    except Exception as exc:
        return {"ok": False, "error": f"Could not save cropped snip: {exc}"}, None

    copied = _copy_image_and_path_to_clipboard(str(dest), cropped) if copy_clipboard else False
    size_kb = round(dest.stat().st_size / 1024.0, 1)

    preview_b64: str | None = None
    try:
        prev_im = cropped.copy()
        prev_im.thumbnail((960, 720), Image.Resampling.LANCZOS)
        jbuf = io.BytesIO()
        prev_im.save(jbuf, format="JPEG", quality=82)
        preview_b64 = base64.b64encode(jbuf.getvalue()).decode("ascii")
    except Exception:
        preview_b64 = None

    return {
        "ok": True,
        "path": str(dest),
        "filename": dest.name,
        "folder": str(out_dir),
        "mode_used": used_mode,
        "window_title": win_title,
        "region_px": [x1, y1, x2, y2],
        "size_px": [cropped.width, cropped.height],
        "size_kb": size_kb,
        "clipboard_copied": copied,
    }, preview_b64
