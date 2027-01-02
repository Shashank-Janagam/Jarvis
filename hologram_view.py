"""Jarvis recent files, indexed search and in-place previews."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import re
import time
import tkinter as tk
from tkinter import font as tkfont
from typing import Any

from PIL import Image, ImageDraw, ImageOps, ImageTk

import jarvis_config
import jarvis_file_index as files
import jarvis_theme as theme


_HOLO_EXCLUDED_ACTION_RE = re.compile(
    r"\b(?:without\s+open(?:ing)?|read|summari[sz]e|explain|compare|diff|delete|remove|clean\s*up|organize|compress|shrink|convert|send|share|paste|attach|upload)\b",
    re.I,
)
_HOLO_BROWSE_RE = re.compile(
    r"\b(?:"
    r"(?:open|show|display|view|list|browse|see|launch)\s+(?:all\s+|me\s+)?(?:my\s+|the\s+)?(?:hologram(?:\s+file)?\s+view|(?:recent|latest|newest|today'?s)\s+(?:files|documents|docs|pdfs?|ppts?|slides|images|photos|screenshots|downloads|items)|(?:files|downloads)\s+(?:i\s+|we\s+)?(?:opened|downloaded|saved|edited|used)?\s*(?:recently|today))"
    r"|what\s+(?:are|were)\s+(?:my\s+|the\s+)?(?:recent|latest|newest)\s+(?:files|documents|docs|pdfs?|ppts?|slides|images|photos|screenshots|downloads)"
    r"|(?:my\s+)?(?:recent|latest|newest)\s+(?:files|downloads)"
    r"|hologram(?:\s+file)?\s+view"
    r")\b",
    re.I,
)
_HOLO_GENERIC_WORDS = frozenset({
    "all", "are", "browse", "can", "could", "display", "doc", "docs", "document", "documents",
    "download", "downloaded", "downloads", "edited", "file", "files", "find", "folder", "from",
    "hologram", "i", "image", "images", "in", "items", "just", "last", "latest", "list", "look",
    "me", "my", "newest", "now", "of", "on", "open", "opened", "orbit", "pdf", "pdfs", "photo",
    "photos", "pic", "pics", "picture", "pictures", "please", "ppt", "ppts", "presentation",
    "presentations", "recent", "recently", "saved", "screenshot", "screenshots", "see", "show",
    "slides", "the", "these", "this", "today", "todays", "used", "view", "we", "week", "were",
    "what", "whats", "with", "you",
})


def parse_recent_hologram_intent(
    utterance: str,
    *,
    query: str = "",
    file_type: str = "",
    time_filter: str = "",
    folder: str = "",
    limit: int = 8,
    allow_nav: bool = False,
) -> dict[str, Any] | None:
    """Detect natural 'open/show my recent files' browsing intents for HologramFileView without breaking named-file open."""
    raw = " ".join(str(utterance or "").strip().split())
    if not raw:
        return None
    low = re.sub(r"^(?:hey )?jarvis,? +", "", raw.lower()).rstrip(".!?")
    if _HOLO_EXCLUDED_ACTION_RE.search(low):
        return None

    if allow_nav:
        if re.match(r"^(?:close|hide|exit|dismiss)\s+(?:the\s+)?hologram(?:\s+(?:file\s+)?view)?$", low):
            return {"action": "close"}
        if re.match(r"^(?:(?:spin|scroll|go|move)\s+)?(?:hologram\s+)?(?:next|right)(?:\s+card)?$", low):
            return {"action": "next"}
        if re.match(r"^(?:(?:spin|scroll|go|move)\s+)?(?:hologram\s+)?(?:prev(?:ious)?|back|left)(?:\s+card)?$", low):
            return {"action": "prev"}

    if not _HOLO_BROWSE_RE.search(low):
        return None

    # Keep specific named file lookups ('open my recent resume', 'open Verisk PDF') on normal find_disk_files unless user asked for hologram
    explicit_holo = ("hologram" in low)
    if not explicit_holo:
        for txt in (low, str(query or "").lower()):
            tokens = [t.strip("'") for t in re.findall(r"[a-z0-9']+", txt)]
            specific = [t for t in tokens if t and t not in _HOLO_GENERIC_WORDS and t not in ("desktop", "documents", "pictures", "videos", "music")]
            if specific:
                return None

    ft = str(file_type or "").strip().lower()
    if not ft:
        if re.search(r"\bpdfs?\b", low):
            ft = "pdf"
        elif re.search(r"\b(?:ppts?|slides|presentations?)\b", low):
            ft = "ppt"
        elif re.search(r"\bscreenshots?\b", low):
            ft = "screenshot"
        elif re.search(r"\b(?:images?|photos?|pics?|pictures?)\b", low):
            ft = "image"
        elif re.search(r"\b(?:docs?|documents?)\b", low) and not re.search(r"\b(?:in|from) (?:my )?documents\b", low):
            ft = "word"

    fld = str(folder or "").strip()
    if not fld:
        if re.search(r"\b(?:in|from) (?:my )?documents\b", low):
            fld = "Documents"
        for f_name in ("Downloads", "Desktop", "Pictures", "Videos", "Music"):
            if re.search(rf"\b{f_name.lower()}\b", low):
                fld = f_name
                break

    tf = str(time_filter or "").strip().lower() or ("today" if re.search(r"\btoday'?s?\b", low) else "recent")
    return {
        "action": "show",
        "query": str(query or "").strip() if explicit_holo else "",
        "file_type": ft,
        "time_filter": tf,
        "folder": fld,
        "limit": max(1, min(8, int(limit or 8))),
    }


def load_recent_hologram_files(*, query="", file_type="", time_filter="recent", folder="", limit=8):
    import disk_assistant
    return disk_assistant.search_files(query=query, file_type=file_type, time_filter=time_filter,
                                       folder=folder, limit=max(1, min(8, int(limit))))


def _age(mtime):
    if not mtime:
        return ""
    seconds = max(0, int(time.time() - float(mtime)))
    for unit, duration in (("y", 31536000), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= duration:
            return f"{seconds // duration}{unit}"
    return "now"


def _metadata(item):
    folder = Path(item.get("folder") or Path(item["path"]).parent)
    parts = [p for p in folder.parts if p != folder.anchor]
    short = "  /  ".join(parts[-2:]) or str(folder)
    size = item.get("size_bytes", item.get("size"))
    if size is None:
        return short
    n = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            value = f"{n:.1f}" if unit in ("MB", "GB") else f"{n:.0f}"
            return f"{short}   ·   {value} {unit}"
        n /= 1024


def _preview(path, bounds, read=False):
    """Decode only the selected file, after checking the current allowed folders."""
    p, err = files.INDEX.validate_path(path)
    if p is None:
        return "message", err
    ext = p.suffix.lower()
    if not read and ext in files.IMAGE_EXTS:
        try:
            with Image.open(p) as raw:
                raw.draft("RGB", bounds)
                raw.thumbnail(bounds, Image.Resampling.LANCZOS)
                return "image", ImageOps.exif_transpose(raw).convert("RGBA")
        except (OSError, ValueError, Image.DecompressionBombError):
            return "message", "Image preview unavailable. Use Open to view this file."
    if not read and ext == ".pdf":
        try:
            from file_transform import _render_pdf_pages_winrt
            pages, _ = _render_pdf_pages_winrt(str(p), [0], max_width=bounds[0],
                                               min_width=280, timeout=4.5)
            if pages:
                return "image", pages[0].convert("RGBA")
        except Exception:
            pass  # Fall through to indexed text if the native PDF renderer is unavailable.
    if ext in files.VIDEO_EXTS:
        return "message", "Use Open to play this video."
    result = files.INDEX.read_snippet(str(p), max_chars=3000 if read else 1000)
    if not result.get("ok"):
        return "message", result.get("error") or "No readable text found."
    return "text", result["snippet"] + ("…" if result.get("truncated") else "")


def _action(dj, path, contact=""):
    if contact:
        result, _ = dj.run_tool("share_file", {"path": path, "app": "whatsapp",
                                              "contact": contact, "send": False})
    else:
        result, _ = dj.run_tool("open_file", {"path": path})
    return result


def _work_area(root):
    rc = wintypes.RECT()
    if os.name == "nt" and ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rc), 0):
        return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def _rounded(size, radius, color, outline=None):
    w, h = size
    # Supersample just the curved corners, keeping 4K displays inexpensive.
    img = Image.new("RGBA", size, color)
    if outline:
        ImageDraw.Draw(img).rectangle((0, 0, w-1, h-1), outline=outline)
    r = min(radius, w//2, h//2)
    if r:
        tile = Image.new("RGBA", (r * 6, r * 6))
        ImageDraw.Draw(tile).ellipse((0, 0, r*6-1, r*6-1), fill=color, outline=outline, width=3)
        tile = tile.resize((r*2, r*2), Image.Resampling.LANCZOS)
        for dx in (0, 1):
            for dy in (0, 1):
                img.paste(tile.crop((dx*r, dy*r, dx*r+r, dy*r+r)), (dx*(w-r), dy*(h-r)))
    return img


class HologramFileView:
    """A single reusable keyboard-driven picker. Tk state stays on the UI thread."""

    WIDTH, HEIGHT = 1120, 606
    ROWS = 7
    PREVIEW = (424, 100, 674, 316)
    EXPANDED = (20, 94, 1080, 443)

    def __init__(self, root, overlay=None):
        self.overlay, self.dj = overlay, None
        self.visible = False
        self.win = w = tk.Toplevel(root)
        w.withdraw()
        w.title("Jarvis · Recent files")
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        left, top, width, height = _work_area(root)
        self.scale = min(width * .86 / self.WIDTH, height * .90 / self.HEIGHT,
                         1.25 * max(1, w.winfo_fpixels("1i") / 96))
        pw, ph = self.px(self.WIDTH), self.px(self.HEIGHT)
        w.geometry(f"{pw}x{ph}+{left+(width-pw)//2}+{top+(height-ph)//2}")
        key = "#010201"
        if os.name == "nt":
            w.attributes("-transparentcolor", key)
        self.canvas = c = tk.Canvas(w, bg=key, highlightthickness=0, bd=0, takefocus=True)
        c.pack(fill="both", expand=True)
        self.fonts = {}
        self.icon_font = "Segoe Fluent Icons" if "Segoe Fluent Icons" in tkfont.families(w) else "Segoe MDL2 Assets"
        self.shapes = {}
        self.cloud = ImageTk.PhotoImage(Image.open(jarvis_config.resource_path("cloud-listening.png")).resize(
            (self.px(46), self.px(46)), Image.Resampling.LANCZOS), master=w)
        self.query = tk.StringVar(w)
        self.entry = tk.Entry(w, textvariable=self.query, bg=theme.BG, fg=theme.TEXT,
                              insertbackground=theme.TEXT, selectbackground=theme.BLUE,
                              font=self.font(26), bd=0, highlightthickness=0)
        self.reader = tk.Text(w, bg="#101010", fg=theme.TEXT, font=self.font(16), wrap="word",
                              bd=0, highlightthickness=0, spacing2=self.px(5), cursor="arrow",
                              selectbackground=theme.BLUE, takefocus=False)
        self.reader.bind("<MouseWheel>", self._scroll_text)
        self.entry.bind("<FocusIn>", self._focus_search)
        self.entry.bind("<FocusOut>", self._blur_search)
        self.query.trace_add("write", self._changed)
        self._setting = False
        self._delay = None
        self._jobs = {}
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="JarvisFiles")
        w.bind("<Destroy>", self._destroyed)
        w.bind("<KeyPress>", self._key)
        w.bind("<MouseWheel>", self._wheel)
        w.bind("<Control-f>", self._focus_search)
        c.bind("<Motion>", self._hover)
        c.bind("<Leave>", lambda e: self._set_hover(None))
        c.bind("<Button-1>", self._click)
        c.bind("<Double-Button-1>", self._double)
        self.targets = []
        self.hover = None
        self.items = []
        self.selected = self.offset = 0
        self.expanded = self.reading = False
        self._photo = None
        self.preview = ("message", "")
        self.status = ""
        self.busy = False
        self.share = None
        self.ascending = False
        self.filters = {}
        self._mic_state = None
        self._mic_timer = None

    def px(self, n):
        return round(n * self.scale)

    def font(self, size, face="Segoe UI"):
        if (size, face) not in self.fonts:
            self.fonts[size, face] = tkfont.Font(root=self.win, family=face, size=-self.px(size))
        return self.fonts[size, face]

    def _destroyed(self, event):
        if event.widget == self.win:
            self._pool.shutdown(wait=False, cancel_futures=True)

    def _cancel(self, kind):
        job = self._jobs.pop(kind, None)
        if job:
            job.cancel()

    def _submit(self, kind, task, done):
        # Superseded jobs cannot update the view, even when a decoder is already running.
        self._cancel(kind)
        future = self._pool.submit(task)
        self._jobs[kind] = future

        def collect():
            if self._jobs.get(kind) is not future:
                return
            if not future.done():
                self.win.after(30, collect)
                return
            del self._jobs[kind]
            try:
                value = future.result()
            except Exception as exc:
                self._failed(kind, str(exc))
            else:
                done(value)
        self.win.after(15, collect)

    def _failed(self, kind, error):
        if kind == "action":
            self.busy = False
            if not self.visible:
                return
            self._present()
            if self.share:
                self.share.show_error(error)
                return
        self.preview = ("message", error or "Unable to load file.")
        self.status = ""
        self._draw()

    def _present(self):
        self.win.deiconify()
        self.win.update_idletasks()
        self.win.lift()
        self.canvas.focus_force()

    def show_payload(self, payload):
        action = payload.get("action", "show")
        if action == "close":
            return self.hide()
        if self.busy or self.share:
            return
        if action == "focus":
            return self.focus_index(int(payload.get("index", 1)) - 1)
        if action in ("next", "prev", "step"):
            return self.step(payload.get("delta", -1 if action == "prev" else 1))
        self._reset_search()
        self.filters = {k: payload[k] for k in ("folder", "file_type", "time_filter", "limit") if payload.get(k)}
        self.ascending = False
        self._setting = True
        self.query.set(payload.get("query") or "")
        self._setting = False
        was_visible = self.visible
        self.visible = True
        self._present()
        self._blur_search()
        if "matches" in payload:
            self._results(payload["matches"])
        else:
            self._search()
        if not was_visible:
            self._sync_mic()

    def _reset_search(self):
        if self._delay:
            self.win.after_cancel(self._delay)
            self._delay = None
        self._cancel("search")
        self._cancel("preview")

    def hide(self):
        self._reset_search()
        self.visible = False
        if self.share:
            self.share.close()
        if self._mic_timer:
            self.win.after_cancel(self._mic_timer)
            self._mic_timer = None
        self.win.withdraw()
        self.hover = None
        self._photo = None
        self.preview = ("message", "")
        self.reader.place_forget()
        self.entry.place_forget()
        self._set_text("")
        self.canvas.delete("all")
        self.items = []

    def _sync_mic(self):
        if self.visible and self.overlay:
            muted = self.overlay.mic_muted
            if self._mic_state != muted:
                self._mic_state = muted
                self._draw()
            self._mic_timer = self.win.after(400, self._sync_mic)

    def _focus_search(self, event=None):
        if self.share:
            return "break"
        self.canvas.delete("prompt")
        self._place_entry()
        self.entry.configure(fg=theme.TEXT)
        self.entry.focus_set()
        if event is None or event.widget != self.entry or event.type == tk.EventType.KeyPress:
            self.entry.selection_range(0, "end")
        return "break"

    def _blur_search(self, event=None):
        if self.visible:
            self.win.after_idle(self._draw_header)

    def _changed(self, *_):
        if self._setting:
            return
        self._reset_search()
        self.entry.configure(fg=theme.TEXT)
        self.items = []
        self.expanded = self.reading = False
        self.preview = ("message", "Searching…")
        self.status = ""
        self._draw()
        self._delay = self.win.after(280, self._search)

    def _search(self):
        self._reset_search()
        query = self.query.get().strip()
        filters = dict(self.filters)
        self.items = []
        self.expanded = self.reading = False
        self.preview = ("message", "Searching…")
        self._draw()
        self._submit("search", lambda: load_recent_hologram_files(query=query, **filters), self._results)

    def _results(self, hits):
        self.items = [dict(row, name=row.get("name") or Path(row["path"]).name)
                      for row in hits if row.get("path")]
        if self.ascending:
            self.items.sort(key=lambda row: row.get("mtime") or 0)
        self.offset = 0
        self.status = ""
        self.expanded = self.reading = False
        if self.items:
            self.focus_index(0)
        else:
            self._cancel("preview")
            msg = "No matching files. Try another search." if self.query.get() else \
                  "No recent files found.\nCheck Files and folders in Jarvis settings."
            self.preview = ("message", msg)
            self._draw()

    def focus_index(self, index):
        if not self.items or self.share:
            return
        self.selected = max(0, min(len(self.items) - 1, index))
        self.offset = min(self.selected, max(self.offset, self.selected - self.ROWS + 1))
        self.status = ""
        self.reading = False
        self._load()

    def step(self, delta):
        if self.items:
            self.focus_index((self.selected + delta) % len(self.items))

    def _load(self):
        path = self.items[self.selected]["path"]
        bounds = (self.px(self.EXPANDED[2]), self.px(self.EXPANDED[3]))
        read = self.reading
        self.preview = ("message", "Reading…" if read else "Loading…")
        self._draw()
        self._submit("preview", lambda: _preview(path, bounds, read), self._loaded)

    def _loaded(self, result):
        self.preview = result
        self._draw()

    def _set_text(self, value):
        self.reader.configure(state="normal")
        self.reader.delete("1.0", "end")
        self.reader.insert("1.0", value)
        self.reader.configure(state="disabled")
        self.reader.yview_moveto(0)

    def _scroll_text(self, event):
        self.reader.yview_scroll(-3 if event.delta > 0 else 3, "units")
        return "break"

    def _box(self, x, y, width, height, radius, fill, edge=None):
        size = self.px(width), self.px(height)
        key = size, radius, fill, edge
        if key not in self.shapes:
            self.shapes[key] = ImageTk.PhotoImage(_rounded(size, self.px(radius), fill, edge), master=self.win)
        return self.canvas.create_image(self.px(x), self.px(y), anchor="nw", image=self.shapes[key])

    def _label(self, x, y, value, size=16, color=theme.TEXT, face="Segoe UI", anchor="w", limit=None):
        font = self.font(size, face)
        if limit and font.measure(value) > self.px(limit):
            lo, hi = 0, len(value)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if font.measure(value[:mid] + "…") <= self.px(limit):
                    lo = mid
                else:
                    hi = mid - 1
            value = value[:lo] + "…"
        return self.canvas.create_text(self.px(x), self.px(y), text=value, anchor=anchor, font=font, fill=color)

    def _icon(self, x, y, glyph, size=17, color=theme.TEXT):
        return self._label(x, y, glyph, size, color, self.icon_font, "center")

    def _target(self, x, y, w, h, name, command):
        self.targets.append((x, y, x+w, y+h, name, command))

    def _draw_header(self):
        if not self.visible:
            return
        # Keep the native entry for IME, caret, clipboard and selection support.
        self.canvas.delete("prompt")
        if not self.share and (self.query.get() or self.win.focus_get() == self.entry):
            self._place_entry()
        else:
            self.entry.place_forget()
            prompt = "Show my recent files"
            if self.filters.get("file_type") or self.filters.get("folder") or self.filters.get("time_filter", "recent") != "recent":
                prompt = self._filter_title()
            self.canvas.addtag_withtag("prompt", self._label(96, 38, self.query.get() or prompt, 26, limit=860))

    def _place_entry(self):
        self.entry.place(x=self.px(94), y=self.px(14), width=self.px(870), height=self.px(47))

    def _filter_title(self):
        ft = self.filters.get("file_type", "")
        kind = {"word": "Word documents", "image": "images", "ppt": "presentations",
                "pdf": "PDFs", "excel": "spreadsheets"}.get(ft, f"{ft} files".strip())
        period = self.filters.get("time_filter", "recent")
        title = {"today": "Today’s", "yesterday": "Yesterday’s", "week": "This week’s",
                 "month": "This month’s"}.get(period, "Recent") + " " + kind
        if self.filters.get("folder"):
            title += " in " + Path(self.filters["folder"]).name
        return title

    def _draw(self):
        c, px = self.canvas, self.px
        c.delete("all")
        self.targets.clear()
        self._box(0, 0, 1120, 606, 24, theme.BG, "#626262")
        c.create_image(px(54), px(38), image=self.cloud)
        self._draw_header()
        self._target(76, 8, 900, 60, "search", self._focus_search)
        self._box(978, 18, 40, 40, 20, "#494949" if self.hover == "mic" else "#343434")
        self._icon(998, 38, "\ue720", 20)
        if self._mic_state:
            c.create_line(px(988), px(28), px(1008), px(48), fill=theme.DANGER, width=px(2))
        self._target(978, 18, 40, 40, "mic", self._mic)
        c.create_line(px(1040), px(22), px(1040), px(54), fill="#666666")
        self._icon(1082, 38, "\ue711", 19, theme.DANGER if self.hover == "close" else theme.TEXT)
        self._target(1060, 16, 44, 44, "close", self.hide)
        if not self.expanded:
            self._draw_list()
        for y in (77, 554):
            c.create_line(px(18), px(y), px(1102), px(y), fill="#454545")
        self._draw_preview()
        if self.status:
            self._label(28, 580, self.status, 14, theme.MUTED, limit=842)
        else:
            for x, text in ((28, "↑"), (59, "↓"), (177, "↵")):
                self._box(x, 568, 25, 23, 5, theme.SELECTED, "#424242")
                self._label(x+12, 579, text, 15, anchor="center")
            self._label(94, 579, "Navigate", 14, "#d0d0d0")
            self._label(212, 579, "Open", 14, "#d0d0d0")
        color = theme.TEXT if self.hover == "ask" else theme.MUTED
        self._icon(1004, 580, "\ue9d9", 19, color)
        self._label(1024, 579, "Ask Jarvis", 14, color)
        self._target(980, 556, 123, 44, "ask", self._ask)
        if self.share:
            self.targets.clear()
            self._box(0, 0, self.WIDTH, self.HEIGHT, 24, (0, 0, 0, 165))
            self.share.draw()

    def _draw_list(self):
        c, px = self.canvas, self.px
        c.create_rectangle(px(2), px(78), px(407), px(554), width=0, fill=theme.SIDE)
        title = "Search results" if self.query.get() else self._filter_title()
        self._label(28, 112, title, 17, theme.MUTED, "Segoe UI Semibold", limit=300)
        self._icon(376, 112, "\ue74a" if self.ascending else "\ue8cb", 19,
                   theme.TEXT if self.hover == "sort" else theme.MUTED)
        self._target(352, 91, 45, 42, "sort", self._sort)
        for row, item in enumerate(self.items[self.offset:self.offset+self.ROWS]):
            i = row + self.offset
            y = 145 + row * 54
            if self.selected == i:
                self._box(17, y, 378, 52, 11, theme.SELECTED)
                self._box(17, y+5, 5, 42, 2, theme.LINK)
            elif self.hover == i:
                self._box(17, y, 378, 52, 11, theme.HOVER)
            ext = Path(item["name"]).suffix.lower()
            if ext in files.IMAGE_EXTS:
                self._icon(56, y+26, "\ueb9f", 22)
            elif ext in files.VIDEO_EXTS:
                self._icon(56, y+26, "\ue714", 22)
            elif ext in files.DOC_EXTS:
                self._icon(56, y+26, "\ue7c3", 23)
                self._label(55, y+29, {".docx":"W", ".pptx":"P", ".xlsx":"X", ".pdf":"PDF"}[ext],
                            8, face="Segoe UI Semibold", anchor="center")
            else:
                self._icon(56, y+26, "\ue8a5", 22)
            self._label(94, y+26, item["name"], 17, face="Segoe UI Semibold" if i == self.selected
                        else "Segoe UI", limit=226)
            self._label(374, y+26, _age(item.get("mtime")), 16, theme.MUTED, anchor="e")
            self._target(17, y, 378, 52, i, lambda idx=i: self.focus_index(idx))
        if len(self.items) > self.ROWS:
            unit = 54 * self.ROWS / len(self.items)
            self._box(401, 145 + self.offset * unit, 3, unit * self.ROWS, 1, "#656565")

    def _draw_preview(self):
        x, y, w, h = self.EXPANDED if self.expanded else self.PREVIEW
        px = self.px
        kind, value = self.preview
        if kind != "text" or self.share:
            self.reader.place_forget()
        if kind == "image":
            key = (id(value), w, h)
            if self._photo is None or key != self._photo_key:
                size = px(w), px(h)
                frame = Image.new("RGB", size, "#090909")
                image = ImageOps.contain(value, size, Image.Resampling.LANCZOS)
                frame.paste(image, ((size[0]-image.width)//2, (size[1]-image.height)//2), image)
                frame.putalpha(_rounded(size, px(13), "white").getchannel("A"))
                self._photo = ImageTk.PhotoImage(frame, master=self.win)
                self._photo_key = key
            self.canvas.create_image(px(x), px(y), anchor="nw", image=self._photo)
        else:
            self._photo = None
            self._box(x, y, w, h, 13, "#101010")
            if kind == "text" and self.share:
                self.canvas.create_text(px(x+20), px(y+20), text=value[:230], width=px(w-77),
                                        font=self.font(16), fill=theme.MUTED, anchor="nw")
            elif kind == "text":
                if self.reader.get("1.0", "end-1c") != value:
                    self._set_text(value)
                self.reader.place(x=px(x+20), y=px(y+20), width=px(w-77), height=px(h-40))
            else:
                self.canvas.create_text(px(x+w/2), px(y+h/2), text=value, width=px(w-80),
                                        font=self.font(17), fill=theme.MUTED, justify="center")
        if not self.items:
            return
        self._box(x+w-48, y+12, 36, 36, 8, "#393939" if self.hover == "expand" else "#242424")
        self._icon(x+w-30, y+30, "\ue73f" if self.expanded else "\ue740", 17)
        self._target(x+w-48, y+12, 36, 36, "expand", self._expand)
        if self.expanded:
            return
        item = self.items[self.selected]
        self._label(430, 445, item["name"], 22, face="Segoe UI Semibold", limit=660)
        self._label(430, 472, _metadata(item), 15, theme.MUTED, limit=660)
        buttons = [
            (430, 104, "\ue8a7", "Open", self._open),
            (544, 100, "\ue82d", "Back" if self.reading else "Read", self._read),
            (654, 102, "\ue724", "Send", self._send),
            (766, 42, "\ue712", "", self._more),
        ]
        for bx, bw, glyph, label, command in buttons:
            primary = label == "Open"
            fill = ("#6078db" if primary else "#414141") if self.hover == glyph else \
                   (theme.BLUE if primary else "#2c2c2c")
            self._box(bx, 495, bw, 38, 9, fill, None if primary else "#383838")
            self._icon(bx+23 if label else bx+bw/2, 514, glyph, 17)
            self._label(bx+43, 513, label, 15)
            self._target(bx, 495, bw, 38, glyph, command)

    def _hit(self, event):
        x, y = event.x/self.scale, event.y/self.scale
        for x1, y1, x2, y2, name, callback in self.targets:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return name, callback
        return None, None

    def _set_hover(self, name):
        if self.visible and name != self.hover:
            self.hover = name
            self.canvas.configure(cursor="xterm" if name in ("search", "recipient") else "hand2" if name is not None else "")
            self._draw()

    def _hover(self, event):
        self._set_hover(self._hit(event)[0])

    def _click(self, event):
        name, callback = self._hit(event)
        if not self.share and name != "search":
            self.canvas.focus_set()
        if callback:
            callback()

    def _double(self, event):
        if isinstance(self._hit(event)[0], int):
            self._open()
        else:
            self._click(event)

    def _wheel(self, event):
        if self.share:
            return "break"
        self.step(-1 if event.delta > 0 else 1)
        return "break"

    def _key(self, event):
        if self.share:
            return self.share.key(event)
        key = event.keysym
        typing = event.widget == self.entry
        if key == "Escape":
            if self.expanded:
                self._expand()
            elif typing:
                self.canvas.focus_set()
            else:
                self.hide()
        elif key in ("Return", "KP_Enter"):
            if self._delay:
                self._search()
            elif "search" not in self._jobs:
                self._open()
        elif key in ("Up", "Down") or (not typing and key in ("Left", "Right")):
            self.step(-1 if key in ("Up", "Left") else 1)
        elif typing:
            return
        elif key in ("1", "2", "3", "4", "5", "6", "7", "8"):
            self.focus_index(int(key)-1)
        elif key in ("Next", "Prior") and self.preview[0] == "text":
            self.reader.yview_scroll(1 if key == "Next" else -1, "pages")
        elif key == "space":
            self._expand()
        elif event.char and event.char.isprintable() and not event.state & 4:
            self._focus_search()
            self.query.set(event.char)
            self.entry.icursor("end")
        else:
            return
        return "break"

    def _sort(self):
        if self.items:
            item = self.items[self.selected]
            self.ascending = not self.ascending
            self.items.sort(key=lambda it: it.get("mtime") or 0, reverse=not self.ascending)
            self.focus_index(self.items.index(item))

    def _expand(self):
        if self.items:
            self.expanded = not self.expanded
            self._draw()

    def _read(self):
        self.reading = not self.reading
        self._load()

    def _mic(self):
        if self.overlay:
            self.overlay._activate_zone("mic")
            self._mic_state = self.overlay.mic_muted
            self.status = "Microphone muted" if self._mic_state else "Microphone on"
        else:
            self.status = "Microphone controls are available in the desktop app."
        self._draw()

    def _ask(self):
        if self.overlay:
            self.hide()
            if not self.overlay.typing_open:
                self.overlay._toggle_input_bar()
        else:
            self._focus_search()

    def _more(self):
        path = self.items[self.selected]["path"]
        menu = tk.Menu(self.win, tearoff=0, bg=theme.SIDE, fg=theme.TEXT,
                       activebackground=theme.BLUE, activeforeground=theme.TEXT,
                       font=self.font(14))
        def copy(value):
            self.win.clipboard_clear()
            self.win.clipboard_append(value)
            self.status = "Copied to clipboard"
            self._draw()

        menu.add_command(label="Copy file path", command=lambda: copy(path))
        menu.add_command(label="Copy file name", command=lambda: copy(Path(path).name))
        menu.add_command(label="Refresh", command=self._search)
        menu.add_command(label="Show all recent files", command=lambda: self.show_payload({}))
        try:
            menu.tk_popup(self.win.winfo_pointerx(), self.win.winfo_pointery())
        finally:
            menu.grab_release()
            menu.destroy()

    def _send(self):
        if not self.visible or not self.items or self.busy or self.share:
            return
        self.hover = None
        self.share = _SharePanel(self, self.items[self.selected])
        self._draw()
        self.share.entry.focus_set()

    def _open(self):
        if self.items and not self.share:
            self._run(self.items[self.selected]["path"])

    def _run(self, path, contact=""):
        if self.busy:
            return
        self.busy = True
        self._cancel("preview")
        # Get out of the way before Windows opens a file or Jarvis verifies the chat.
        self.win.withdraw()
        dj = self.dj

        def done(result):
            self.busy = False
            if not self.visible:
                return
            if result.get("ok"):
                self.hide()
            else:
                self._failed("action", result.get("error") or "Could not complete this action.")
        self._submit("action", lambda: _action(dj, path, contact), done)


class _SharePanel:
    """Recipient picker for one pinned attachment. WhatsApp handles final delivery."""

    def __init__(self, view, item):
        self.view = view
        self.item = dict(item)
        self.error = ""
        self.focus = "recipient"
        self.thumbnail = None
        self.contact = tk.StringVar(view.win)
        self.entry = tk.Entry(view.win, textvariable=self.contact, font=view.font(17),
                              bg="#151515", fg=theme.TEXT, insertbackground=theme.TEXT,
                              selectbackground=theme.BLUE, bd=0, highlightthickness=0)
        self.hint = tk.Label(self.entry, text="Contact or group name", font=view.font(17),
                             bg="#151515", fg="#999999", bd=0, cursor="xterm")
        self.hint.bind("<Button-1>", lambda e: self.edit())
        self.entry.bind("<Button-1>", lambda e: self.edit())
        self.entry.bind("<Tab>", self.key)
        self.entry.bind("<Shift-Tab>", self.key)
        self.entry.bind("<space>", lambda e: self.key(e) if self.focus != "recipient" else None)
        self._field_state = (False, False)
        self.trace = self.contact.trace_add("write", self._changed)

    def _changed(self, *_):
        # Native text editing needs no canvas repaint until a control changes state.
        value = self.contact.get()
        field_state = (bool(value), bool(value.strip()))
        if self._field_state != field_state or self.error or self.focus != "recipient":
            self._field_state = field_state
            self.error = ""
            self.focus = "recipient"
            self.view._draw()

    def edit(self):
        self.entry.focus_set()
        if self.focus != "recipient":
            self.focus = "recipient"
            self.view._draw()

    def close(self):
        v = self.view
        self.contact.trace_remove("write", self.trace)
        self.entry.destroy()
        v.share = None
        v.hover = None
        if v.visible:
            v.canvas.focus_set()
            v._draw()
            if v.preview in (("message", "Loading…"), ("message", "Reading…")) and "preview" not in v._jobs:
                v._load()

    def show_error(self, error):
        self.error = error or "Couldn’t open this chat. Check the name and try again."
        self.focus = "recipient"
        self.view._draw()
        self.entry.focus_set()
        self.entry.selection_range(0, "end")

    def submit(self):
        recipient = self.contact.get().strip()
        if not recipient:
            self.show_error("Enter a WhatsApp contact or group name.")
            return
        self.view._run(self.item["path"], recipient)

    def key(self, event):
        key = event.keysym
        if key == "Escape":
            self.close()
        elif key in ("Return", "KP_Enter") or (key == "space" and self.focus != "recipient"):
            if self.focus == "cancel":
                self.close()
            else:
                self.submit()
        elif key in ("Tab", "ISO_Left_Tab"):
            order = ["recipient", "continue", "cancel"] if self.contact.get().strip() else ["recipient", "cancel"]
            direction = -1 if event.state & 1 or key == "ISO_Left_Tab" else 1
            self.focus = order[(order.index(self.focus) + direction) % len(order)]
            self.view._draw()
        else:
            return
        return "break"

    def _attachment(self):
        v = self.view
        v._box(326, 194, 468, 78, 12, "#292929", "#383838")
        v._box(340, 207, 52, 52, 9, "#171717")
        kind, value = v.preview
        if kind == "image":
            if self.thumbnail is None:
                size = (v.px(52), v.px(52))
                thumb = ImageOps.fit(value, size, Image.Resampling.LANCZOS)
                tile = _rounded(size, v.px(9), "#171717")
                tile.paste(thumb, (0, 0), thumb)
                tile.putalpha(_rounded(size, v.px(9), "white").getchannel("A"))
                self.thumbnail = ImageTk.PhotoImage(tile, master=v.win)
            v.canvas.create_image(v.px(340), v.px(207), image=self.thumbnail, anchor="nw")
        else:
            v._icon(366, 233, "\ue8a5", 25, "#d4d4d4")
        ext = Path(self.item["path"]).suffix[1:].upper()
        v._label(407, 221, self.item["name"], 17, face="Segoe UI Semibold", limit=350)
        v._label(407, 246, _metadata(self.item), 14, theme.MUTED, limit=292)
        v._label(777, 246, ext[:6], 12, theme.MUTED, "Segoe UI Semibold", anchor="e")

    def draw(self):
        v, px = self.view, self.view.px
        v._box(300, 114, 520, 378, 20, "#202020", "#505050")
        v._box(326, 137, 38, 38, 11, "#303959")
        v._icon(345, 156, "\ue724", 19, "#b3c2ff")
        v._label(377, 155, "Share via WhatsApp", 22, face="Segoe UI Semibold")
        if v.hover == "dismiss":
            v._box(760, 139, 34, 34, 9, "#383838")
        v._icon(777, 156, "\ue711", 15, theme.TEXT if v.hover == "dismiss" else theme.MUTED)
        v._target(760, 139, 34, 34, "dismiss", self.close)
        self._attachment()

        v._label(327, 299, "Recipient", 15, face="Segoe UI Semibold")
        border = theme.DANGER if self.error else theme.LINK if self.focus == "recipient" else "#484848"
        v._box(326, 316, 468, 48, 10, "#151515", border)
        v._icon(350, 340, "\ue77b", 17, theme.MUTED)
        v._target(326, 316, 424 if self.contact.get() else 468, 48, "recipient", self.edit)
        self.entry.place(x=px(372), y=px(323), width=px(374), height=px(34))
        self.entry.configure(insertwidth=px(2) if self.focus == "recipient" else 0)
        if self.contact.get():
            self.hint.place_forget()
            v._icon(770, 340, "\ue711", 12, theme.TEXT if v.hover == "clear" else theme.MUTED)
            v._target(750, 319, 42, 42, "clear", lambda: self.contact.set(""))
        else:
            self.hint.place(x=px(4), rely=.5, anchor="w")

        v._icon(335, 386, "\ue946", 14, theme.DANGER if self.error else theme.MUTED)
        message = self.error or "Review the attachment in WhatsApp before sending."
        v._label(351, 385, " ".join(message.split()), 14, theme.DANGER if self.error else theme.MUTED,
                 limit=440)
        v.canvas.create_line(px(301), px(413), px(819), px(413), fill="#373737")
        v._box(458, 431, 100, 42, 10, "#404040" if v.hover == "cancel" else "#303030",
               theme.LINK if self.focus == "cancel" else "#414141")
        v._label(508, 452, "Cancel", 15, anchor="center")
        v._target(458, 431, 100, 42, "cancel", self.close)
        enabled = bool(self.contact.get().strip())
        fill = ("#6179db" if v.hover == "continue" else theme.BLUE) if enabled else "#33394d"
        color = theme.TEXT if enabled else "#aeb7d1"
        v._box(570, 431, 224, 42, 10, fill, theme.LINK if self.focus == "continue" else None)
        v._label(590, 451, "Continue to WhatsApp", 15, color, "Segoe UI Semibold")
        v._icon(771, 452, "\ue8a7", 15, color)
        if enabled:
            v._target(570, 431, 224, 42, "continue", self.submit)
