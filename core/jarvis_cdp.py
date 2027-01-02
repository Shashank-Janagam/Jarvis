"""Lightweight localhost-only Chrome DevTools Protocol (CDP) controller for fast web automation.

Uses an isolated profile (.jarvis_chrome_profile) on 127.0.0.1 so it never touches the user's
default Chrome profile, cookies, or passwords.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import subprocess
import threading
import time
from urllib.parse import quote_plus, urlparse

import requests
import websockets

DEFAULT_PORT = int(os.getenv("JARVIS_CDP_PORT", "9222").strip() or "9222")
HOST = "127.0.0.1"
PROFILE_DIR = pathlib.Path(__file__).resolve().parent.parent / ".jarvis_chrome_profile"

SITE_SEARCH_URLS = {
    "amazon": "https://www.amazon.in/s?k={q}",
    "amazon.in": "https://www.amazon.in/s?k={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "flipkart": "https://www.flipkart.com/search?q={q}",
    "google": "https://www.google.com/search?q={q}",
    "github": "https://github.com/search?q={q}",
    "swiggy": "https://www.swiggy.com/search?query={q}",
    "zomato": "https://www.zomato.com/search?q={q}",
    "blinkit": "https://blinkit.com/s/?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "stackoverflow": "https://stackoverflow.com/search?q={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "imdb": "https://www.imdb.com/find/?q={q}",
    "myntra": "https://www.myntra.com/{q}",
    "maps": "https://www.google.com/maps/search/{q}",
}

SITE_HOME_URLS = {
    "bookmyshow": "https://in.bookmyshow.com",
    "bms": "https://in.bookmyshow.com",
    "azure": "https://portal.azure.com",
    "gmail": "https://mail.google.com",
    "mail": "https://mail.google.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
    "prime": "https://www.primevideo.com",
    "primevideo": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "jiohotstar": "https://www.hotstar.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "whatsapp": "https://web.whatsapp.com",
    "x": "https://x.com",
    "twitter": "https://x.com",
}

_HTTP = requests.Session()
_LOCK = threading.Lock()
_CHROME_PROC: subprocess.Popen | None = None
_ACTIVE_TAB_ID: str = ""


def _base_url(port: int = DEFAULT_PORT) -> str:
    return f"http://{HOST}:{port}"


def _safe_http_url(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text or " " in text:
        return None
    low = text.lower()
    if "://" in low and not low.startswith(("http://", "https://")):
        return None
    if not low.startswith(("http://", "https://")):
        if ":" in low.split("/", 1)[0]:
            return None
        if "." not in text:
            return None
        text = "https://" + text
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return text


def _normalize_site_key(site: str) -> str:
    raw = " ".join((site or "").strip().lower().split())
    if not raw:
        return ""
    if "://" in raw or ("." in raw and " " not in raw):
        host = (urlparse(raw if "://" in raw else f"https://{raw}").hostname or "").lower()
        for known in list(SITE_SEARCH_URLS) + list(SITE_HOME_URLS):
            if known and (host == known or f".{known}." in f".{host}."):
                return known
    return raw


def resolve_site_url(site: str) -> str | None:
    """Resolve a site name/alias (e.g. 'BOOKMYSHOW', 'bms', 'amazon') or URL to a safe http(s) URL."""
    key = _normalize_site_key(site)
    if key in SITE_HOME_URLS:
        return SITE_HOME_URLS[key]
    if key in SITE_SEARCH_URLS:
        p = urlparse(SITE_SEARCH_URLS[key])
        if p.scheme in ("http", "https") and p.netloc:
            return f"{p.scheme}://{p.netloc}"
    return _safe_http_url(site)


def site_search_url(site: str, query: str) -> str | None:
    """Return a direct search URL for supported heavy sites, skipping search-bar click/type steps."""
    key = _normalize_site_key(site)
    q = (query or "").strip()
    if not key or not q:
        return None
    tmpl = SITE_SEARCH_URLS.get(key)
    if not tmpl:
        return None
    return tmpl.format(q=quote_plus(q))


def _find_chrome_exe() -> str | None:
    candidates = [
        (os.environ.get("ProgramFiles", ""), r"Google\Chrome\Application\chrome.exe"),
        (os.environ.get("ProgramFiles(x86)", ""), r"Google\Chrome\Application\chrome.exe"),
        (os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
    ]
    for base, rel in candidates:
        if base:
            p = pathlib.Path(base) / rel
            if p.is_file():
                return str(p)
    return None


def is_connected(port: int = DEFAULT_PORT, timeout: float = 0.25) -> bool:
    try:
        r = _HTTP.get(f"{_base_url(port)}/json/version", timeout=timeout)
        return r.status_code == 200 and "webSocketDebuggerUrl" in r.json()
    except Exception:
        return False


def _list_pages(port: int = DEFAULT_PORT) -> list[dict]:
    r = _HTTP.get(f"{_base_url(port)}/json/list", timeout=1.0)
    r.raise_for_status()
    return [t for t in r.json() if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


def get_page_ready_state(port: int = DEFAULT_PORT, timeout: float = 0.6) -> str:
    """Return 'loading' | 'interactive' | 'complete' (or '' if unavailable)."""
    try:
        _, r = _run_cdp([
            ("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True})
        ], port=port, timeout=timeout)
        val = str((r[0].get("result") or {}).get("value") or "").strip().lower()
        return val if val in ("loading", "interactive", "complete") else ""
    except Exception:
        return ""


def _wait_ready(port: int = DEFAULT_PORT, timeout: float = 4.0) -> None:
    """Poll briskly (80ms) until page finishes loading ('complete') or SPA content is populated."""
    start = time.monotonic()
    deadline = start + timeout
    while time.monotonic() < deadline:
        try:
            _, r = _run_cdp([
                (
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "(function(){return {s:document.readyState,"
                            "n:((document.body&&document.body.innerText)||'').trim().length};})()"
                        ),
                        "returnByValue": True,
                    },
                )
            ], port=port, timeout=1.2)
            val = (r[0].get("result") or {}).get("value")
            if isinstance(val, dict):
                st = str(val.get("s") or "")
                txt_len = int(val.get("n") or 0)
            else:
                st = str(val or "")
                txt_len = 0
            if st == "complete":
                return
            if st == "interactive" and txt_len >= 40 and (time.monotonic() - start) >= 0.45:
                return
        except Exception:
            pass
        time.sleep(0.08)


def _active_page(port: int = DEFAULT_PORT) -> dict | None:
    global _ACTIVE_TAB_ID
    pages = _list_pages(port)
    if not pages:
        return None
    if _ACTIVE_TAB_ID:
        for p in pages:
            if str(p.get("id") or "") == _ACTIVE_TAB_ID:
                return p
    for p in reversed(pages):
        url = str(p.get("url") or "")
        if url.startswith(("http://", "https://")):
            _ACTIVE_TAB_ID = str(p.get("id") or "")
            return p
    _ACTIVE_TAB_ID = str(pages[0].get("id") or "")
    return pages[0]


def is_foreground_cdp(active_window_title: str, port: int = DEFAULT_PORT) -> bool:
    """Return True when the isolated CDP Chrome is running and appears to be the active window."""
    title_low = (active_window_title or "").lower()
    if "chrome" not in title_low or not is_connected(port, timeout=0.18):
        return False
    try:
        page = _active_page(port)
        if not page:
            return False
        pt = str(page.get("title") or "").strip().lower()
        return bool(pt) and (pt[:18] in title_low or title_low.replace(" - google chrome", "").strip() in pt)
    except Exception:
        return False


def status(port: int = DEFAULT_PORT) -> dict:
    if not is_connected(port, timeout=0.25):
        return {"ok": True, "connected": False, "port": port, "tabs": []}
    try:
        tabs = [
            {"title": str(p.get("title") or ""), "url": str(p.get("url") or "")}
            for p in _list_pages(port)
        ]
        return {"ok": True, "connected": True, "port": port, "tabs": tabs}
    except Exception as exc:
        return {"ok": False, "connected": False, "error": str(exc)}


def focus_tab(url: str = "", query: str = "", port: int = DEFAULT_PORT) -> dict:
    """Activate an already-open CDP Chrome tab matching url/host or title instead of opening a duplicate."""
    global _ACTIVE_TAB_ID
    if not is_connected(port, timeout=0.2):
        return {"ok": False, "focused_existing": False, "error": "CDP Chrome not connected"}
    try:
        pages = _list_pages(port)
    except Exception as exc:
        return {"ok": False, "focused_existing": False, "error": str(exc)}
    norm_host = lambda h: str(h or "").lower().removeprefix("www.")
    base_dom = lambda h: ".".join(norm_host(h).split(".")[-2:]) if len(norm_host(h).split(".")) >= 2 else norm_host(h)
    target = None
    safe_url = _safe_http_url(url) if url else None
    if safe_url:
        tp = urlparse(safe_url)
        th = norm_host(tp.hostname)
        tb = base_dom(th)
        tpath = (tp.path or "/").rstrip("/") or "/"
        is_root = tpath == "/" and not tp.query
        for p in pages:
            pu_raw = str(p.get("url") or "")
            if not pu_raw.startswith(("http://", "https://")):
                continue
            pu = urlparse(pu_raw)
            ppath = (pu.path or "/").rstrip("/") or "/"
            if norm_host(pu.hostname) == th and ppath == tpath and pu.query == tp.query:
                target = p
                break
        if target is None and is_root:
            for p in pages:
                pu_raw = str(p.get("url") or "")
                if not pu_raw.startswith(("http://", "https://")):
                    continue
                ph = norm_host(urlparse(pu_raw).hostname)
                if ph == th or ph.endswith("." + th) or (tb != "google.com" and base_dom(ph) == tb and len(th.split(".")) <= 2):
                    target = p
                    break
    q_low = " ".join(str(query or "").strip().lower().split())
    if target is None and len(q_low) >= 3:
        import re as _re_ft
        pat = _re_ft.compile(rf"\b{_re_ft.escape(q_low)}\b", _re_ft.I)
        for p in pages:
            title = str(p.get("title") or "")
            if any(se in title.lower() for se in (" - google search", " - bing", " - duckduckgo", " - yahoo search")) and "search" not in q_low:
                continue
            if pat.search(title):
                target = p
                break
    if target is None or not target.get("id"):
        return {"ok": True, "focused_existing": False}
    tid = str(target["id"])
    try:
        _HTTP.get(f"{_base_url(port)}/json/activate/{tid}", timeout=1.5)
        _ACTIVE_TAB_ID = tid
    except Exception as exc:
        return {"ok": False, "focused_existing": False, "error": str(exc)}
    return {
        "ok": True,
        "focused_existing": True,
        "switched_to": str(target.get("title") or ""),
        "url": str(target.get("url") or ""),
        "tab_id": tid,
        "via": "cdp",
    }


def open_browser(url: str = "", port: int = DEFAULT_PORT) -> dict:
    """Connect to existing localhost CDP Chrome or launch an isolated Jarvis Chrome window."""
    global _CHROME_PROC
    safe_url = ""
    if url:
        safe_url = _safe_http_url(url) or ""
        if not safe_url:
            return {"ok": False, "error": f"Only http(s) URLs are allowed in CDP mode, got {url!r}."}
    with _LOCK:
        if not is_connected(port, timeout=0.25):
            chrome = _find_chrome_exe()
            if not chrome:
                return {"ok": False, "error": "Google Chrome executable not found."}
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            cmd = [
                chrome,
                f"--remote-debugging-address={HOST}",
                f"--remote-debugging-port={port}",
                f"--user-data-dir={PROFILE_DIR}",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            if safe_url:
                cmd.append(safe_url)
            _CHROME_PROC = subprocess.Popen(cmd)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                if is_connected(port, timeout=0.25):
                    break
                time.sleep(0.15)
            else:
                return {"ok": False, "error": f"Timed out waiting for Chrome CDP on {HOST}:{port}."}
        elif safe_url:
            hit = focus_tab(url=safe_url, port=port)
            if hit.get("ok") and hit.get("focused_existing"):
                return hit
            return navigate(safe_url, port=port)
    info = status(port)
    info["profile"] = str(PROFILE_DIR)
    info["note"] = "Isolated Jarvis Chrome profile ready. Sign in once if a site needs login."
    if safe_url:
        _wait_ready(port=port, timeout=3.5)
        snap = snapshot(max_items=60, port=port)
        if snap.get("ok"):
            info.update(snap)
            info["dom_items"] = snap.get("items", [])[:45]
    return info


async def _cdp_call(ws_url: str, commands: list[tuple[str, dict]], timeout: float = 5.0) -> list[dict]:
    results: list[dict] = []
    async with websockets.connect(ws_url, open_timeout=2.5, max_size=4 * 1024 * 1024, ping_interval=None) as ws:
        for idx, (method, params) in enumerate(commands, start=1):
            await ws.send(json.dumps({"id": idx, "method": method, "params": params}))
            deadline = time.monotonic() + timeout
            while True:
                rem = max(0.1, deadline - time.monotonic())
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
                msg = json.loads(raw)
                if msg.get("id") == idx:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                    results.append(msg.get("result") or {})
                    break
    return results


def _run_cdp(commands: list[tuple[str, dict]], port: int = DEFAULT_PORT, timeout: float = 5.0) -> tuple[dict, list[dict]]:
    page = _active_page(port)
    if not page:
        raise RuntimeError("No active CDP Chrome tab found. Call cdp_open first.")
    res = asyncio.run(_cdp_call(page["webSocketDebuggerUrl"], commands, timeout=timeout))
    return page, res


def navigate(url: str, port: int = DEFAULT_PORT) -> dict:
    safe_url = _safe_http_url(url)
    if not safe_url:
        return {"ok": False, "error": f"Invalid or disallowed URL: {url!r}"}
    if not is_connected(port, timeout=0.25):
        return open_browser(safe_url, port=port)
    try:
        t0 = time.monotonic()
        _run_cdp([("Page.navigate", {"url": safe_url})], port=port, timeout=5.0)
        _wait_ready(port=port, timeout=4.0)
        snap = snapshot(max_items=60, port=port)
        snap["ready_state"] = get_page_ready_state(port=port)
        snap["dom_items"] = snap.get("items", [])[:45]
        snap["navigated_to"] = safe_url
        snap["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return snap
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def search(site: str, query: str, port: int = DEFAULT_PORT) -> dict:
    url = site_search_url(site, query)
    if url:
        return navigate(url, port=port)
    key = _normalize_site_key(site)
    home_url = SITE_HOME_URLS.get(key)
    if home_url and not is_connected(port, timeout=0.25):
        return navigate(home_url, port=port)
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": f"Unsupported direct search site {site!r} and CDP Chrome not running."}
    # Fallback on SPAs like Azure Portal: focus the search box and submit query via CDP.
    if home_url and key not in str(snapshot(max_items=5, port=port).get("url") or "").lower():
        return navigate(home_url, port=port)
    res = type_text(query, target="search", press_enter=True, port=port)
    if not res.get("ok"):
        return {
            "ok": False,
            "error": (
                f"Site '{key or site}' has no direct search URL. "
                "Inspect cdp_dom.items to click the item directly or click the page's search bar before typing."
            ),
        }
    return res


_SNAPSHOT_JS = """((maxItems) => {
  const isVis = (e) => {
    if (!e || e.nodeType !== 1) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom < 0 || r.right < 0 || r.top > window.innerHeight || r.left > window.innerWidth) return false;
    const st = window.getComputedStyle(e);
    return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity) >= 0.05;
  };
  const findTopModal = () => {
    const scoreOf = (e) => {
      let z = 0;
      for (let p = e; p && p.nodeType === 1; p = p.parentElement) {
        const st = window.getComputedStyle(p);
        if (st.zIndex !== 'auto') {
          const n = parseInt(st.zIndex, 10);
          if (!Number.isNaN(n) && n > z) z = n;
        }
      }
      return z;
    };
    const sem = Array.from(document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')).filter((e) => {
      if (!isVis(e)) return false;
      const r = e.getBoundingClientRect();
      return r.width >= 180 && r.height >= 90 && !(r.width > window.innerWidth * 0.96 && r.height > window.innerHeight * 0.96)
        && !!e.querySelector('button,a[href],[role="button"],input,select,[role="tab"],[tabindex]');
    });
    if (sem.length) { sem.sort((a, b) => scoreOf(b) - scoreOf(a)); return sem[0]; }
    const center = document.elementFromPoint(Math.round(window.innerWidth / 2), Math.round(window.innerHeight / 2));
    if (center) {
      const chain = [];
      let fixedOverlay = false;
      for (let p = center; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
        chain.push(p);
        const st = window.getComputedStyle(p);
        if (st.position === 'fixed' || st.position === 'sticky') {
          const zi = st.zIndex === 'auto' ? 0 : (parseInt(st.zIndex, 10) || 0);
          if (zi >= 10 || st.position === 'fixed') fixedOverlay = true;
        }
      }
      if (fixedOverlay) {
        for (const p of chain) {
          const r = p.getBoundingClientRect();
          const st = window.getComputedStyle(p);
          const hasSurface = st.backgroundColor && st.backgroundColor !== 'rgba(0, 0, 0, 0)' && st.backgroundColor !== 'transparent';
          const isDialogSized = r.width >= 180 && r.height >= 90 && (r.width < window.innerWidth * 0.94 || r.height < window.innerHeight * 0.94);
          if (hasSurface && isDialogSized) {
            const ctrlCount = p.querySelectorAll('button,a[href],[role="button"],input,select,[style*="cursor"]').length;
            const ptrCount = Array.from(p.querySelectorAll('div,span')).slice(0, 60).filter((n) => window.getComputedStyle(n).cursor === 'pointer').length;
            if (ctrlCount + ptrCount >= 1) return p;
          }
        }
      }
    }
    return null;
  };
  const isUncovered = (el) => {
    const r = el.getBoundingClientRect();
    const cx = Math.max(0, Math.min(window.innerWidth - 1, Math.round(r.left + r.width / 2)));
    const cy = Math.max(0, Math.min(window.innerHeight - 1, Math.round(r.top + r.height / 2)));
    const topEl = document.elementFromPoint(cx, cy);
    return !topEl || el.contains(topEl) || topEl.contains(el);
  };
  const sectionLabelFor = (el, root) => {
    let cur = el;
    for (let d = 0; d < 4 && cur && cur !== root && cur !== document.body; d++) {
      let prev = cur.previousElementSibling;
      for (let s = 0; s < 2 && prev; s++) {
        const txt = (prev.innerText || '').replace(/\\s+/g, ' ').trim();
        if (txt && txt.length >= 2 && txt.length <= 36 && !prev.contains(el)) return txt;
        prev = prev.previousElementSibling;
      }
      cur = cur.parentElement;
    }
    return '';
  };
  document.querySelectorAll('[data-jarvis-id]').forEach((n) => n.removeAttribute('data-jarvis-id'));
  const topModal = findTopModal();
  const scopeRoot = topModal || document;
  const els = Array.from(scopeRoot.querySelectorAll(
    'button,input,textarea,select,[role="button"],[role="searchbox"],[role="textbox"],[role="tab"],[contenteditable="true"],a[href],[role="link"]'
  ));
  if (topModal) {
    const seenSet = new Set(els);
    for (const n of topModal.querySelectorAll('div,span,li,label')) {
      if (seenSet.has(n) || n.children.length > 2) continue;
      if (window.getComputedStyle(n).cursor !== 'pointer') continue;
      const r = n.getBoundingClientRect();
      if (r.width < 12 || r.height < 12 || r.width > topModal.getBoundingClientRect().width * 0.95 || r.height > 120) continue;
      const txt = (n.innerText || n.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
      if (!txt || txt.length > 60) continue;
      if (Array.from(seenSet).some((k) => k.contains(n) || n.contains(k))) continue;
      seenSet.add(n);
      els.push(n);
    }
  }
  const items = [];
  let nid = 1;
  let belowFold = 0;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    if (!topModal && r.top > window.innerHeight) { belowFold++; continue; }
    if (items.length >= maxItems) continue;
    if (r.bottom < 0 || r.right < 0 || r.left > window.innerWidth || r.top > window.innerHeight) continue;
    const st = window.getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) continue;
    if (!topModal && !isUncovered(el)) continue;
    const rawLabel = (
      el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
      el.getAttribute('title') || el.innerText || el.value || ''
    ).replace(/\\s+/g, ' ').trim();
    if (!rawLabel && el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA') continue;
    const card = el.closest('[data-component-type],article,li,[role="listitem"]');
    const isSponsored = !!(
      /\\bsponsored\\b|\\bpromoted\\b/i.test(rawLabel) ||
      (card && (
        card.getAttribute('data-component-type') === 'sp-sponsored-result' ||
        /\\bsponsored\\b|\\bpromoted\\b/i.test((card.getAttribute('aria-label') || '')) ||
        Array.from(card.querySelectorAll('span,a,div')).slice(0, 12).some((n) => /^(sponsored|ad|promoted)$/i.test((n.innerText || '').trim()))
      ))
    );
    const secCtx = (topModal && rawLabel.length <= 24) ? sectionLabelFor(el, topModal) : '';
    const fullLabel = (secCtx && !rawLabel.toLowerCase().includes(secCtx.toLowerCase())) ? (secCtx + ' - ' + rawLabel) : rawLabel;
    const entry = {
      id: nid,
      tag: el.tagName.toLowerCase(),
      role: (el.getAttribute('role') || el.type || '').toLowerCase(),
      label: fullLabel.slice(0, 90),
      disabled: !!(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
    };
    if (secCtx) entry.section = secCtx;
    if (topModal) entry.in_modal = true;
    if (isSponsored) entry.sponsored = true;
    if (el.tagName === 'SELECT' && el.options) {
      entry.option_count = el.options.length;
      const sel = el.options[el.selectedIndex];
      entry.selected = sel ? (sel.text || '').trim().slice(0, 50) : '';
    }
    el.setAttribute('data-jarvis-id', String(nid));
    items.push(entry);
    nid++;
  }
  const fileInputs = [];
  let fid = 1;
  for (const fi of document.querySelectorAll('input[type="file"]')) {
    if (fileInputs.length >= 12) break;
    const lblByFor = fi.id ? document.querySelector('label[for="' + CSS.escape(fi.id) + '"]') : null;
    const wrapLbl = fi.closest('label');
    const triggerEl = lblByFor || wrapLbl || fi.parentElement;
    const rFi = fi.getBoundingClientRect();
    const rTr = (triggerEl && triggerEl.getBoundingClientRect) ? triggerEl.getBoundingClientRect() : rFi;
    const stFi = window.getComputedStyle(fi);
    const hidden = (rFi.width < 4 || rFi.height < 4 || stFi.visibility === 'hidden' || stFi.display === 'none' || parseFloat(stFi.opacity) < 0.05);
    const fiLabel = (
      fi.getAttribute('aria-label') ||
      (lblByFor && lblByFor.innerText) ||
      (wrapLbl && wrapLbl.innerText) ||
      fi.getAttribute('title') ||
      fi.getAttribute('name') ||
      fi.id ||
      (triggerEl && triggerEl.innerText) ||
      fi.getAttribute('accept') ||
      'file input'
    ).replace(/\\s+/g, ' ').trim().slice(0, 90);
    fi.setAttribute('data-jarvis-file-id', String(fid));
    fileInputs.push({
      id: fid,
      tag: 'input',
      role: 'file',
      label: fiLabel,
      accept: String(fi.getAttribute('accept') || '').slice(0, 60),
      multiple: !!fi.multiple,
      hidden: hidden,
      disabled: !!fi.disabled,
      x: Math.round((hidden ? rTr.left + rTr.width / 2 : rFi.left + rFi.width / 2) || 0),
      y: Math.round((hidden ? rTr.top + rTr.height / 2 : rFi.top + rFi.height / 2) || 0),
    });
    fid++;
  }
  const se = document.scrollingElement || document.documentElement || document.body;
  const sy = Math.round(se ? se.scrollTop : (window.scrollY || 0));
  const maxY = Math.max(0, Math.round((se ? se.scrollHeight : 0) - window.innerHeight));
  const excerptSrc = topModal ? (topModal.innerText || '') : (document.body && document.body.innerText || '');
  const excerpt = excerptSrc.replace(/\\s+/g, ' ').trim().slice(0, 450);
  const hasCanvas = Array.from((topModal || document).querySelectorAll('canvas')).some((c) => {
    const r = c.getBoundingClientRect();
    if (r.width < 150 || r.height < 120) return false;
    const st = window.getComputedStyle(c);
    return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity) >= 0.05;
  });
  const hasBusy = Array.from((topModal || document).querySelectorAll('[aria-busy="true"],[role="progressbar"]')).some((n) => {
    const r = n.getBoundingClientRect();
    if (r.width < 10 || r.height < 4) return false;
    const st = window.getComputedStyle(n);
    return st.display !== 'none' && st.visibility !== 'hidden';
  });
  const loadingText = /\\b(please wait|loading seats|confirming your seats|fetching|loading\\.\\.\\.)\\b/i.test(excerpt);
  const readyState = document.readyState || 'complete';
  const isLoading = readyState !== 'complete' || hasBusy || (loadingText && items.length < 8);
  const needsVision = hasCanvas || (!topModal && items.length < 3);
  return {
    ok: true, title: document.title || '', url: location.href || '',
    items, file_inputs: fileInputs, text_excerpt: excerpt,
    ready_state: readyState, has_canvas: hasCanvas, is_loading: isLoading, needs_vision: needsVision, modal_open: !!topModal,
    scroll: {y: sy, max_y: maxY, can_down: sy + 8 < maxY || belowFold > 0, can_up: sy > 8, below_fold: belowFold},
  };
})"""


def snapshot(max_items: int = 60, port: int = DEFAULT_PORT) -> dict:
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    try:
        t0 = time.monotonic()
        _, res = _run_cdp([
            ("Runtime.evaluate", {"expression": f"{_SNAPSHOT_JS}({int(max(10, min(150, max_items)))})", "returnByValue": True})
        ], port=port, timeout=3.5)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "CDP snapshot returned empty result."}
        try:
            pages = _list_pages(port)
            val["tab_count"] = len(pages)
            val["tabs"] = [{"id": str(p.get("id") or ""), "title": str(p.get("title") or "")[:60], "url": str(p.get("url") or "")[:120]} for p in pages[:8]]
        except Exception:
            pass
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def click(target: str | int, index: int = 1, port: int = DEFAULT_PORT) -> dict:
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    raw = str(target or "").strip()
    if not raw:
        return {"ok": False, "error": "Missing target id or text."}
    js = f"""((target, idx) => {{
      const clean = String(target).trim();
      const numMatch = clean.match(/^#?(\\d+)$/);
      const isVis = (e) => {{
        if (!e || e.nodeType !== 1) return false;
        const r = e.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) return false;
        if (r.bottom < 0 || r.right < 0 || r.top > window.innerHeight || r.left > window.innerWidth) return false;
        const st = window.getComputedStyle(e);
        return st.visibility !== 'hidden' && st.display !== 'none' && parseFloat(st.opacity) >= 0.05;
      }};
      const isUncovered = (el) => {{
        const r = el.getBoundingClientRect();
        const cx = Math.max(0, Math.min(window.innerWidth - 1, Math.round(r.left + r.width / 2)));
        const cy = Math.max(0, Math.min(window.innerHeight - 1, Math.round(r.top + r.height / 2)));
        const topEl = document.elementFromPoint(cx, cy);
        return !topEl || el.contains(topEl) || topEl.contains(el);
      }};
      const findTopModal = () => {{
        const scoreOf = (e) => {{
          let z = 0;
          for (let p = e; p && p.nodeType === 1; p = p.parentElement) {{
            const st = window.getComputedStyle(p);
            if (st.zIndex !== 'auto') {{
              const n = parseInt(st.zIndex, 10);
              if (!Number.isNaN(n) && n > z) z = n;
            }}
          }}
          return z;
        }};
        const sem = Array.from(document.querySelectorAll('dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')).filter((e) => {{
          if (!isVis(e)) return false;
          const r = e.getBoundingClientRect();
          return r.width >= 180 && r.height >= 90 && !(r.width > window.innerWidth * 0.96 && r.height > window.innerHeight * 0.96);
        }});
        if (sem.length) {{ sem.sort((a, b) => scoreOf(b) - scoreOf(a)); return sem[0]; }}
        const center = document.elementFromPoint(Math.round(window.innerWidth / 2), Math.round(window.innerHeight / 2));
        if (center) {{
          const chain = [];
          let fixedOverlay = false;
          for (let p = center; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {{
            chain.push(p);
            const st = window.getComputedStyle(p);
            if (st.position === 'fixed' || st.position === 'sticky') {{
              const zi = st.zIndex === 'auto' ? 0 : (parseInt(st.zIndex, 10) || 0);
              if (zi >= 10 || st.position === 'fixed') fixedOverlay = true;
            }}
          }}
          if (fixedOverlay) {{
            for (const p of chain) {{
              const r = p.getBoundingClientRect();
              const st = window.getComputedStyle(p);
              const hasSurface = st.backgroundColor && st.backgroundColor !== 'rgba(0, 0, 0, 0)' && st.backgroundColor !== 'transparent';
              const isDialogSized = r.width >= 180 && r.height >= 90 && (r.width < window.innerWidth * 0.94 || r.height < window.innerHeight * 0.94);
              if (hasSurface && isDialogSized) return p;
            }}
          }}
        }}
        return null;
      }};
      const sectionLabelFor = (el, root) => {{
        let cur = el;
        for (let d = 0; d < 4 && cur && cur !== root && cur !== document.body; d++) {{
          let prev = cur.previousElementSibling;
          for (let s = 0; s < 2 && prev; s++) {{
            const txt = (prev.innerText || '').replace(/\\s+/g, ' ').trim();
            if (txt && txt.length >= 2 && txt.length <= 36 && !prev.contains(el)) return txt;
            prev = prev.previousElementSibling;
          }}
          cur = cur.parentElement;
        }}
        return '';
      }};
      const topModal = findTopModal();
      const scopeRoot = topModal || document;
      let el = null;
      if (numMatch) {{
        el = scopeRoot.querySelector('[data-jarvis-id="' + numMatch[1] + '"]') || document.querySelector('[data-jarvis-id="' + numMatch[1] + '"]');
        if (el && (!isVis(el) || (topModal && !topModal.contains(el) && !isUncovered(el)))) el = null;
      }}
      const norm = (s) => String(s || '').replace(/[₹$€£,.\\-_:;!?()[\\]{{}}]+/g, ' ').replace(/\\s+/g, ' ').trim().toLowerCase();
      const getLbl = (e) => (e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('title') || e.innerText || e.value || '').replace(/\\s+/g, ' ').trim();
      const getSearchLbl = (e) => {{
        const base = getLbl(e);
        if (!topModal || base.length > 24) return base;
        const sec = sectionLabelFor(e, topModal);
        return sec ? (sec + ' ' + base) : base;
      }};
      if (!el) {{
        const needle = clean.toLowerCase();
        const normNeedle = norm(clean);
        const tokens = normNeedle.split(' ').filter(Boolean);
        const matchPool = (selectors, compact) => {{
          const pool = Array.from(scopeRoot.querySelectorAll(selectors));
          const hits = pool.filter((e) => {{
            if (!isVis(e)) return false;
            if (!topModal && !isUncovered(e)) return false;
            const r = e.getBoundingClientRect();
            if (compact) {{
              if (e.children.length > 3 || r.width > window.innerWidth * 0.85 || r.height > 160) return false;
            }}
            const raw = getLbl(e);
            const searchRaw = getSearchLbl(e);
            if (!raw) return false;
            const low = searchRaw.toLowerCase();
            const nl = norm(searchRaw);
            const baseNl = norm(raw);
            if (low.includes(needle) || (normNeedle && (nl.includes(normNeedle) || baseNl.includes(normNeedle)))) return true;
            if (tokens.length >= 2 && tokens.every((t) => nl.includes(t))) return true;
            return false;
          }});
          hits.sort((a, b) => {{
            const aUnc = isUncovered(a) ? 0 : 1;
            const bUnc = isUncovered(b) ? 0 : 1;
            if (aUnc !== bUnc) return aUnc - bUnc;
            const al = norm(getLbl(a));
            const bl = norm(getLbl(b));
            const aFull = norm(getSearchLbl(a));
            const bFull = norm(getSearchLbl(b));
            const aEx = (al === normNeedle || aFull === normNeedle) ? 0 : (al.startsWith(normNeedle) ? 1 : 2);
            const bEx = (bl === normNeedle || bFull === normNeedle) ? 0 : (bl.startsWith(normNeedle) ? 1 : 2);
            return aEx !== bEx ? aEx - bEx : al.length - bl.length;
          }});
          return hits;
        }};
        let hits = matchPool('a[href],button,input,textarea,select,[role="button"],[role="link"],[role="searchbox"],[role="textbox"],[role="tab"],[contenteditable="true"]', false);
        if (!hits.length) {{
          hits = matchPool('div,span,label,p,li,h3,h4', true).filter((e) => window.getComputedStyle(e).cursor === 'pointer' || norm(getLbl(e)) === normNeedle);
        }}
        el = hits[Math.max(0, (idx || 1) - 1)] || null;
      }}
      if (!el) return {{ok: false, error: 'Element not found: ' + clean}};
      el.scrollIntoView({{block: 'center', inline: 'center'}});
      const r = el.getBoundingClientRect();
      const label = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.innerText || el.value || '').replace(/\\s+/g, ' ').trim().slice(0, 90);
      const isBlank = el.tagName === 'A' && el.getAttribute('target') === '_blank';
      const href = (el.tagName === 'A' && el.href) ? String(el.href) : '';
      if (!isBlank) el.click();
      return {{ok: true, clicked: label, tag: el.tagName.toLowerCase(), opens_new_tab: !!isBlank, href: href, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), url: location.href, title: document.title}};
    }})({json.dumps(raw)}, {int(max(1, index or 1))})"""
    try:
        global _ACTIVE_TAB_ID
        t0 = time.monotonic()
        before_ids = {str(p.get("id") or "") for p in _list_pages(port)}
        _, res = _run_cdp([("Runtime.evaluate", {"expression": js, "returnByValue": True})], port=port, timeout=4.0)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "CDP click returned empty result."}
        if val.get("ok") and val.get("opens_new_tab"):
            cx, cy = int(val.get("x") or 0), int(val.get("y") or 0)
            try:
                _run_cdp([
                    ("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1}),
                    ("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1}),
                ], port=port, timeout=3.0)
            except Exception:
                pass
        wait_limit = 0.8 if val.get("opens_new_tab") else 0.30
        deadline = time.monotonic() + wait_limit
        opened = False
        while val.get("ok") and time.monotonic() < deadline:
            pages = _list_pages(port)
            new_pages = [p for p in pages if str(p.get("id") or "") not in before_ids]
            if new_pages:
                newest = new_pages[-1]
                _ACTIVE_TAB_ID = str(newest.get("id") or "")
                try:
                    asyncio.run(_cdp_call(newest["webSocketDebuggerUrl"], [("Page.bringToFront", {})], timeout=1.5))
                except Exception:
                    pass
                _wait_ready(port=port, timeout=2.5)
                val["switched_to_new_tab"] = True
                val["url"] = str(newest.get("url") or val.get("url") or "")
                val["title"] = str(newest.get("title") or val.get("title") or "")
                opened = True
                break
            time.sleep(0.06)
        if val.get("ok") and val.get("opens_new_tab") and not opened:
            safe_href = _safe_http_url(str(val.get("href") or ""))
            if safe_href:
                _run_cdp([("Page.navigate", {"url": safe_href})], port=port, timeout=4.0)
                _wait_ready(port=port, timeout=2.5)
                val["navigated_href_fallback"] = True
                val["url"] = safe_href
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def type_text(text: str, target: str = "", press_enter: bool = False, port: int = DEFAULT_PORT) -> dict:
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    js = f"""((target, value) => {{
      const clean = String(target || '').trim();
      let el = null;
      if (clean) {{
        const numMatch = clean.match(/^#?(\\d+)$/);
        if (numMatch) el = document.querySelector('[data-jarvis-id="' + numMatch[1] + '"]');
        if (!el) {{
          const needle = clean.toLowerCase();
          const pool = Array.from(document.querySelectorAll('input,textarea,[role="searchbox"],[role="textbox"],[contenteditable="true"]'));
          el = pool.find((e) => {{
            const r = e.getBoundingClientRect();
            if (r.width < 4 || r.height < 4) return false;
            const lbl = (e.getAttribute('aria-label') || e.getAttribute('placeholder') || e.getAttribute('name') || e.getAttribute('title') || '').toLowerCase();
            return lbl.includes(needle);
          }}) || null;
        }}
      }} else {{
        el = document.activeElement;
      }}
      if (!el) return {{ok: false, error: 'Input element not found'}};
      el.focus();
      if (el.isContentEditable) {{
        el.textContent = '';
        document.execCommand('insertText', false, value);
      }} else {{
        const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
        if (setter) setter.call(el, value);
        else el.value = value;
        el.dispatchEvent(new Event('input', {{bubbles: true}}));
        el.dispatchEvent(new Event('change', {{bubbles: true}}));
      }}
      return {{ok: true, typed: value, tag: el.tagName.toLowerCase(), label: (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').slice(0, 60)}};
    }})({json.dumps(str(target or ""))}, {json.dumps(str(text or ""))})"""
    try:
        t0 = time.monotonic()
        cmds: list[tuple[str, dict]] = [("Runtime.evaluate", {"expression": js, "returnByValue": True})]
        if press_enter:
            cmds.append(("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}))
            cmds.append(("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}))
        _, res = _run_cdp(cmds, port=port, timeout=4.0)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "CDP type_text returned empty result."}
        val["pressed_enter"] = bool(press_enter)
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def scroll(direction: str = "down", amount: int = 600, target: str = "", port: int = DEFAULT_PORT) -> dict:
    """Scroll the active page or a scrollable inner pane (e.g. Azure blade/sidebar) via CDP."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    d = (direction or "down").strip().lower()
    px = max(120, min(2000, abs(int(amount or 600))))
    dx, dy = 0, 0
    if d.startswith("u"):
        dy = -px
    elif d.startswith("l"):
        dx = -px
    elif d.startswith("r"):
        dx = px
    else:
        dy = px
    js = f"""((dx, dy, target) => {{
      const isScrollable = (el) => {{
        if (!el) return false;
        const st = window.getComputedStyle(el);
        const vert = dy !== 0 && el.scrollHeight > el.clientHeight + 8 && /(auto|scroll|overlay)/.test(st.overflowY);
        const horiz = dx !== 0 && el.scrollWidth > el.clientWidth + 8 && /(auto|scroll|overlay)/.test(st.overflowX);
        return vert || horiz;
      }};
      let box = null;
      if (target) {{
        const needle = String(target).toLowerCase();
        const found = Array.from(document.querySelectorAll('*')).find((e) =>
          isScrollable(e) && (e.getAttribute('aria-label') || e.id || e.className || '').toString().toLowerCase().includes(needle)
        );
        if (found) box = found;
      }}
      if (!box) {{
        const se = document.scrollingElement || document.documentElement;
        if (se && ((dy !== 0 && se.scrollHeight > window.innerHeight + 8) || (dx !== 0 && se.scrollWidth > window.innerWidth + 8))) {{
          box = se;
        }} else {{
          let bestArea = 0;
          for (const el of document.querySelectorAll('main,section,div,[role="main"],[role="region"]')) {{
            if (!isScrollable(el)) continue;
            const r = el.getBoundingClientRect();
            const area = r.width * r.height;
            if (area > bestArea) {{ bestArea = area; box = el; }}
          }}
        }}
      }}
      if (!box) return {{ok: false, scrolled: false, error: 'No scrollable area found'}};
      const beforeY = Math.round(box.scrollTop);
      const beforeX = Math.round(box.scrollLeft);
      box.scrollBy({{left: dx, top: dy, behavior: 'instant'}});
      const afterY = Math.round(box.scrollTop);
      const afterX = Math.round(box.scrollLeft);
      const changed = afterY !== beforeY || afterX !== beforeX;
      return {{ok: true, scrolled: changed, screen_changed: changed, before_y: beforeY, after_y: afterY, before_x: beforeX, after_x: afterX}};
    }})({dx}, {dy}, {json.dumps(str(target or ""))})"""
    try:
        t0 = time.monotonic()
        _, res = _run_cdp([("Runtime.evaluate", {"expression": js, "returnByValue": True})], port=port, timeout=3.5)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "CDP scroll returned empty result."}
        snap = snapshot(max_items=40, port=port)
        if snap.get("ok"):
            val["dom_items"] = snap.get("items", [])[:35]
            val["scroll"] = snap.get("scroll", {})
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _build_find_file_input_js(target: str, index: int | None, file_ext: str) -> str:
    """Return JS that locates the intended <input type='file'> (including shadow roots & same-origin iframes)."""
    idx_js = "null" if index is None else str(int(max(1, index)))
    return f"""((target, idx, fileExt) => {{
      const collect = (root, out, depth) => {{
        if (!root || depth > 5) return;
        try {{
          for (const el of root.querySelectorAll('input[type="file"]')) out.push(el);
        }} catch (_) {{}}
        try {{
          for (const host of root.querySelectorAll('*')) {{
            if (host.shadowRoot) collect(host.shadowRoot, out, depth + 1);
          }}
          for (const fr of root.querySelectorAll('iframe')) {{
            try {{
              if (fr.contentDocument) collect(fr.contentDocument, out, depth + 1);
            }} catch (_) {{}}
          }}
        }} catch (_) {{}}
      }};
      const norm = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
      const labelFor = (fi) => {{
        const doc = fi.ownerDocument || document;
        const parts = [];
        const add = (v) => {{ const t = norm(v); if (t && t.length <= 160 && !parts.includes(t)) parts.push(t); }};
        add(fi.getAttribute('aria-label'));
        add(fi.getAttribute('title'));
        add(fi.getAttribute('placeholder'));
        if (fi.id) {{
          try {{
            const lb = doc.querySelector('label[for="' + CSS.escape(fi.id) + '"]');
            if (lb) add(lb.innerText || lb.textContent);
          }} catch (_) {{}}
        }}
        const wrap = fi.closest('label');
        if (wrap) add(wrap.innerText || wrap.textContent);
        add(fi.getAttribute('name'));
        add(fi.id);
        let p = fi.parentElement;
        for (let k = 0; k < 3 && p; k++) {{
          const txt = norm(p.innerText || '');
          if (txt && txt.length <= 100) add(txt);
          const nearBtn = p.querySelector('button,[role="button"]');
          if (nearBtn) add(nearBtn.getAttribute('aria-label') || nearBtn.innerText || '');
          p = p.parentElement;
        }}
        const acc = norm(fi.getAttribute('accept'));
        if (acc) add(acc);
        return {{ primary: (parts[0] || 'file input').slice(0, 90), full: parts.join(' | ').toLowerCase(), accept: acc.toLowerCase() }};
      }};
      const acceptMatches = (acceptStr, ext) => {{
        if (!acceptStr || !ext) return false;
        const ex = ext.toLowerCase();
        const toks = acceptStr.split(',').map((t) => t.trim().toLowerCase()).filter(Boolean);
        for (const t of toks) {{
          if (t === ex || t === '*/*') return true;
          if (t === 'image/*' && ['.png','.jpg','.jpeg','.webp','.gif','.bmp','.heic','.svg'].includes(ex)) return true;
          if (t === 'video/*' && ['.mp4','.mov','.mkv','.avi','.webm','.m4v','.wmv'].includes(ex)) return true;
          if (t === 'application/pdf' && ex === '.pdf') return true;
          if (t.includes('wordprocessingml') && ex === '.docx') return true;
        }}
        return false;
      }};
      const inputs = [];
      collect(document, inputs, 0);
      const summary = inputs.map((fi, i) => {{
        fi.setAttribute('data-jarvis-file-id', String(i + 1));
        const info = labelFor(fi);
        return {{ id: i + 1, label: info.primary, accept: info.accept, multiple: !!fi.multiple, disabled: !!fi.disabled, _full: info.full }};
      }});
      const pubSummary = summary.map(({{_full, ...rest}}) => rest);
      if (inputs.length === 0) {{
        return {{ ok: false, error: 'No <input type="file"> element found on this page.', available_file_inputs: [] }};
      }}
      const clean = norm(target);
      if (clean) {{
        const numMatch = clean.match(/^(?:file:|#)?(\\d+)$/i);
        if (numMatch) {{
          const wantId = parseInt(numMatch[1], 10);
          let direct = (wantId >= 1 && wantId <= inputs.length) ? inputs[wantId - 1] : null;
          if (!direct) direct = document.querySelector('[data-jarvis-file-id="' + numMatch[1] + '"]');
          if (!direct) {{
            const tagged = document.querySelector('[data-jarvis-id="' + wantId + '"]');
            if (tagged) {{
              if (tagged.tagName === 'INPUT' && tagged.type === 'file') direct = tagged;
              else if (tagged.tagName === 'LABEL' && tagged.htmlFor) {{
                direct = document.getElementById(tagged.htmlFor);
              }}
              if (!direct) direct = tagged.querySelector('input[type="file"]');
              if (!direct && tagged.parentElement) direct = tagged.parentElement.querySelector('input[type="file"]');
            }}
          }}
          if (direct && direct.tagName === 'INPUT' && direct.type === 'file') {{
            if (direct.disabled) return {{ ok: false, error: 'Matched file input is disabled.', available_file_inputs: pubSummary }};
            return direct;
          }}
        }}
        const needle = clean.toLowerCase();
        const toks = needle.split(/\\s+/).filter((t) => t.length >= 2);
        const scored = summary.map((s, i) => {{
          let sc = 0;
          if (s.label.toLowerCase() === needle) sc = 100;
          else if (s.label.toLowerCase().includes(needle)) sc = 85;
          else if (s._full.includes(needle)) sc = 70;
          else if (toks.length && toks.every((t) => s._full.includes(t))) sc = 60;
          return {{ i, sc, disabled: s.disabled }};
        }}).filter((x) => x.sc > 0 && !x.disabled).sort((a, b) => b.sc - a.sc);
        if (scored.length === 0) {{
          return {{ ok: false, error: 'No file input matched target: ' + clean, available_file_inputs: pubSummary }};
        }}
        if (idx !== null && idx >= 1 && idx <= scored.length) {{
          return inputs[scored[idx - 1].i];
        }}
        if (scored.length > 1 && scored[1].sc >= scored[0].sc - 5) {{
          return {{ ok: false, ambiguous: true, error: 'Multiple file inputs match ' + JSON.stringify(clean) + '; pass target or index.', available_file_inputs: pubSummary }};
        }}
        return inputs[scored[0].i];
      }}
      const enabledIdx = summary.map((s, i) => ({{ i, s }})).filter((x) => !x.s.disabled);
      if (enabledIdx.length === 0) {{
        return {{ ok: false, error: 'All file inputs on this page are disabled.', available_file_inputs: pubSummary }};
      }}
      if (enabledIdx.length === 1) return inputs[enabledIdx[0].i];
      if (idx !== null && idx >= 1 && idx <= inputs.length && !inputs[idx - 1].disabled) {{
        return inputs[idx - 1];
      }}
      if (fileExt) {{
        const extHits = enabledIdx.filter((x) => acceptMatches(x.s.accept, fileExt));
        if (extHits.length === 1) return inputs[extHits[0].i];
      }}
      return {{
        ok: false,
        ambiguous: true,
        error: 'Multiple file inputs found on this page; specify target label or index.',
        available_file_inputs: pubSummary,
      }};
    }})({json.dumps(str(target or ""))}, {idx_js}, {json.dumps(str(file_ext or ""))})"""


async def _cdp_upload_file_session(
    ws_url: str,
    abs_path: str,
    find_js: str,
    timeout: float = 6.0,
) -> dict:
    """Single-session CDP DOM.setFileInputFiles flow so objectId stays valid across steps."""
    async with websockets.connect(ws_url, open_timeout=2.5, max_size=4 * 1024 * 1024, ping_interval=None) as ws:
        seq = 0

        async def send(method: str, params: dict) -> dict:
            nonlocal seq
            seq += 1
            cid = seq
            await ws.send(json.dumps({"id": cid, "method": method, "params": params}))
            deadline = time.monotonic() + timeout
            while True:
                rem = max(0.1, deadline - time.monotonic())
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
                msg = json.loads(raw)
                if msg.get("id") == cid:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                    return msg.get("result") or {}

        await send("DOM.enable", {})
        await send("DOM.getDocument", {"depth": 0})
        eval_res = await send("Runtime.evaluate", {"expression": find_js, "returnByValue": False})
        if eval_res.get("exceptionDetails"):
            return {"ok": False, "error": f"File input lookup failed: {eval_res['exceptionDetails'].get('text', '')}"}
        remote = eval_res.get("result") or {}
        subtype = remote.get("subtype") or ""
        obj_id = remote.get("objectId") or ""
        if subtype != "node":
            if obj_id:
                meta = await send("Runtime.callFunctionOn", {
                    "objectId": obj_id,
                    "functionDeclaration": "function() { return this; }",
                    "returnByValue": True,
                })
                try:
                    await send("Runtime.releaseObject", {"objectId": obj_id})
                except Exception:
                    pass
                val = (meta.get("result") or {}).get("value")
                if isinstance(val, dict):
                    return val
            return {"ok": False, "error": "Could not locate <input type='file'> on this page."}

        try:
            node_id = 0
            try:
                rn = await send("DOM.requestNode", {"objectId": obj_id})
                node_id = int(rn.get("nodeId") or 0)
            except Exception:
                node_id = 0
            set_params: dict = {"files": [abs_path]}
            if node_id:
                set_params["nodeId"] = node_id
            else:
                set_params["objectId"] = obj_id
            await send("DOM.setFileInputFiles", set_params)

            # Read attached files BEFORE firing change/input (some SPA handlers clear el.value in onChange).
            verify_res = await send("Runtime.callFunctionOn", {
                "objectId": obj_id,
                "functionDeclaration": """function() {
                    const files = Array.from(this.files || []).map((f) => f.name);
                    const label = (this.getAttribute('aria-label') || this.getAttribute('name') || this.id || 'file input').slice(0, 90);
                    this.dispatchEvent(new Event('input', { bubbles: true }));
                    this.dispatchEvent(new Event('change', { bubbles: true }));
                    return { count: files.length, files, label };
                }""",
                "returnByValue": True,
            })
            v = (verify_res.get("result") or {}).get("value") or {}
            names = list(v.get("files") or [])
            base = pathlib.Path(abs_path).name
            ok = int(v.get("count") or 0) > 0 and base in names
            return {
                "ok": ok,
                "via": "cdp_direct",
                "file": abs_path,
                "filename": base,
                "target_label": str(v.get("label") or ""),
                "attached_files": names,
                "events_dispatched": True,
                "verified": ok,
                **({} if ok else {"error": f"CDP setFileInputFiles did not attach '{base}' (seen: {names})."}),
            }
        finally:
            try:
                await send("Runtime.releaseObject", {"objectId": obj_id})
            except Exception:
                pass


def upload_file(
    file_path: str,
    target: str = "",
    index: int | None = None,
    port: int = DEFAULT_PORT,
) -> dict:
    """Attach a local file directly to an <input type='file'> in CDP Chrome via DOM.setFileInputFiles."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    p = pathlib.Path(str(file_path or "")).expanduser()
    if not str(file_path or "").strip() or not p.is_file():
        return {"ok": False, "error": f"File not found: {file_path!r}"}
    abs_path = str(p.resolve())
    find_js = _build_find_file_input_js(target=target, index=index, file_ext=p.suffix.lower())
    try:
        page = _active_page(port)
        if not page:
            return {"ok": False, "error": "No active CDP Chrome tab found."}
        t0 = time.monotonic()
        res = asyncio.run(_cdp_upload_file_session(page["webSocketDebuggerUrl"], abs_path, find_js))
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_READ_PAGE_JS = """((maxChars) => {
  const skip = new Set(['SCRIPT','STYLE','NOSCRIPT','SVG','CANVAS','IFRAME','TEMPLATE','HEAD']);
  const root = document.querySelector('article,main,[role="main"]') || document.body;
  if (!root) return {ok: false, error: 'Empty document body'};
  const lines = [];
  const seen = new Set();
  const norm = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
  const walk = (el) => {
    if (!el || lines.length >= 260) return;
    if (el.nodeType !== 1) return;
    if (skip.has(el.tagName)) return;
    if (el.getAttribute && el.getAttribute('aria-hidden') === 'true') return;
    const tag = el.tagName;
    if (tag === 'NAV' || tag === 'FOOTER' || tag === 'ASIDE') {
      if (root === document.body) return;
    }
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return;
    if (/^H[1-6]$/.test(tag)) {
      const t = norm(el.innerText);
      if (t && !seen.has(t)) { seen.add(t); lines.push('#'.repeat(Number(tag[1])) + ' ' + t.slice(0, 180)); }
      return;
    }
    if (tag === 'TR') {
      const cells = Array.from(el.querySelectorAll('th,td')).map((c) => norm(c.innerText)).filter(Boolean);
      if (cells.length) {
        const row = cells.join(' | ').slice(0, 240);
        if (!seen.has(row)) { seen.add(row); lines.push(row); }
      }
      return;
    }
    if (tag === 'LI') {
      const t = norm(el.innerText);
      if (t && t.length <= 260 && !seen.has(t)) { seen.add(t); lines.push('- ' + t); }
      return;
    }
    if (tag === 'P' || tag === 'PRE' || tag === 'BLOCKQUOTE') {
      const t = norm(el.innerText);
      if (t && !seen.has(t)) { seen.add(t); lines.push(t.slice(0, 600)); }
      return;
    }
    if (el.children.length === 0) {
      const t = norm(el.innerText);
      if (t && t.length >= 25 && !seen.has(t)) { seen.add(t); lines.push(t.slice(0, 400)); }
      return;
    }
    for (const ch of el.children) walk(ch);
  };
  walk(root);
  const fullText = lines.join('\\n');
  const limit = Math.max(500, Math.min(20000, Number(maxChars || 8000)));
  const headings = Array.from(document.querySelectorAll('h1,h2,h3')).slice(0, 15).map((h) => norm(h.innerText).slice(0, 100)).filter(Boolean);
  return {
    ok: true,
    title: document.title || '',
    url: location.href || '',
    headings,
    content: fullText.slice(0, limit),
    chars_total: fullText.length,
    truncated: fullText.length > limit,
  };
})"""


def read_page(max_chars: int = 8000, port: int = DEFAULT_PORT) -> dict:
    """Extract clean readable text, headings, and compact table rows directly from the active CDP tab."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    try:
        t0 = time.monotonic()
        cap = max(500, min(20000, int(max_chars or 8000)))
        _, res = _run_cdp([
            ("Runtime.evaluate", {"expression": f"{_READ_PAGE_JS}({cap})", "returnByValue": True})
        ], port=port, timeout=4.5)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "DOM read_page returned empty result."}
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


import re as _re_tabs
from urllib.parse import urlparse as _urlparse_tabs

_SENSITIVE_TAB_RE = _re_tabs.compile(
    r"(?:bank|netbanking|checkout|payment|login|signin|sign-in|oauth|password|1password|bitwarden|wallet|\botp\b|\bupi\b|\b2fa\b|apikey|api[_-]?key|credential|\.env)",
    _re_tabs.I,
)


def read_tabs(
    query: str = "",
    max_tabs: int = 8,
    max_chars_per_tab: int = 2500,
    port: int = DEFAULT_PORT,
) -> dict:
    """Read pure DOM text across multiple open Chrome tabs (zero screenshots, skips sensitive tabs)."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome / extension is not running."}
    try:
        t0 = time.monotonic()
        q = str(query or "").strip().lower()
        cap_tabs = max(1, min(15, int(max_tabs or 8)))
        per_tab = max(400, min(8000, int(max_chars_per_tab or 2500)))
        pages = [p for p in _list_pages(port) if str(p.get("url") or "").startswith(("http://", "https://"))]
        filtered = [p for p in pages if q in f"{p.get('title', '')} {p.get('url', '')}".lower()] if q else pages
        out_tabs: list[dict] = []
        for p in filtered[:cap_tabs]:
            title = str(p.get("title") or "")
            url = str(p.get("url") or "")
            if _SENSITIVE_TAB_RE.search(f"{title} {url}"):
                origin = ""
                try:
                    _u = _urlparse_tabs(url)
                    origin = f"{_u.scheme}://{_u.netloc}"
                except Exception:
                    pass
                out_tabs.append({
                    "ok": True,
                    "title": title,
                    "url": origin or "[redacted]",
                    "skipped_sensitive": True,
                    "text": "",
                    "headings": [],
                    "tables": [],
                })
                continue
            ws_url = p.get("webSocketDebuggerUrl")
            if not ws_url:
                continue
            try:
                res = asyncio.run(_cdp_call(
                    ws_url,
                    [("Runtime.evaluate", {"expression": f"{_READ_PAGE_JS}({per_tab})", "returnByValue": True})],
                    timeout=3.5,
                ))
                val = (res[0].get("result") or {}).get("value")
                if isinstance(val, dict) and val.get("ok"):
                    out_tabs.append({
                        "ok": True,
                        "title": val.get("title") or title,
                        "url": val.get("url") or url,
                        "skipped_sensitive": False,
                        "text": str(val.get("text") or ""),
                        "headings": val.get("headings") or [],
                        "tables": val.get("tables") or [],
                        "truncated": bool(val.get("truncated")),
                    })
                else:
                    out_tabs.append({"ok": False, "title": title, "url": url, "error": "Empty tab read"})
            except Exception as exc:
                out_tabs.append({"ok": False, "title": title, "url": url, "error": str(exc)})
        return {
            "ok": True,
            "query": q,
            "total_open_http_tabs": len(pages),
            "matched_tabs": len(filtered),
            "tab_count": len(out_tabs),
            "tabs": out_tabs,
            "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_FILL_FORM_JS = """((profile, overwrite) => {
  const blockedRe = /pass|pwd|otp|pin|cvv|cvc|card|iban|bank|account|routing|ssn|aadhaar|aadhar|pan|captcha|secret|token|one-time-code|cc-/i;
  const aliases = {
    full_name: ['full name', 'your name', 'applicant name', 'candidate name', 'name'],
    first_name: ['first name', 'given name', 'fname'],
    last_name: ['last name', 'family name', 'surname', 'lname'],
    email: ['email', 'e-mail', 'mail address'],
    phone: ['phone', 'mobile', 'tel', 'telephone', 'contact number', 'whatsapp'],
    city: ['city', 'location', 'town'],
    state: ['state', 'province', 'region'],
    country: ['country', 'nation'],
    address: ['street address', 'address line', 'address'],
    pincode: ['pincode', 'pin code', 'postal', 'zip'],
    college: ['college', 'institution', 'school'],
    university: ['university', 'college', 'institution'],
    degree: ['degree', 'qualification', 'education level'],
    branch: ['branch', 'major', 'department', 'stream', 'specialization'],
    graduation_year: ['graduation year', 'grad year', 'passing year', 'year of passing', 'class of'],
    cgpa: ['cgpa', 'gpa', 'percentage', 'grade'],
    linkedin: ['linkedin'],
    github: ['github'],
    portfolio: ['portfolio'],
    website: ['website', 'personal site', 'blog', 'url'],
    current_company: ['current company', 'company', 'employer', 'organization'],
    role: ['role', 'job title', 'position', 'designation'],
    experience_years: ['experience', 'years of experience', 'yoe'],
    skills: ['skills', 'tech stack', 'technologies'],
    summary: ['summary', 'about you', 'bio', 'cover letter', 'introduction'],
  };
  const norm = (s) => String(s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const getLabel = (el) => {
    const parts = [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.getAttribute('name'), el.id, el.getAttribute('autocomplete')];
    if (el.id) {
      try {
        const lb = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (lb) parts.push(lb.innerText);
      } catch (_) {}
    }
    const wrap = el.closest('label');
    if (wrap) parts.push(wrap.innerText);
    return norm(parts.filter(Boolean).join(' '));
  };
  const filled = [];
  const skipped = [];
  const els = document.querySelectorAll('input,textarea,select');
  for (const el of els) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (['password','hidden','file','submit','button','reset','image','checkbox','radio'].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (r.width < 4 || r.height < 4 || st.display === 'none' || st.visibility === 'hidden') continue;
    const lbl = getLabel(el);
    if (!lbl || blockedRe.test(lbl) || blockedRe.test(el.getAttribute('autocomplete') || '')) {
      skipped.push({label: lbl.slice(0, 50), reason: 'sensitive_or_unlabeled'});
      continue;
    }
    if (!overwrite && String(el.value || '').trim() !== '') {
      skipped.push({label: lbl.slice(0, 50), reason: 'already_filled'});
      continue;
    }
    let matchedKey = null;
    for (const [k, kws] of Object.entries(aliases)) {
      if (!profile[k]) continue;
      if (kws.some((kw) => lbl.includes(kw))) {
        if (k === 'full_name' && (lbl.includes('company') || lbl.includes('file') || lbl.includes('user'))) continue;
        matchedKey = k;
        break;
      }
    }
    if (!matchedKey) continue;
    const val = String(profile[matchedKey]);
    if (tag === 'select') {
      const opts = Array.from(el.options || []);
      const wl = val.toLowerCase();
      const hit = opts.find((o) => norm(o.text) === wl || norm(o.value) === wl) || opts.find((o) => norm(o.text).includes(wl));
      if (!hit || hit.disabled) { skipped.push({label: lbl.slice(0, 50), reason: 'select_option_missing'}); continue; }
      el.value = hit.value;
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      filled.push({field: matchedKey, label: lbl.slice(0, 50), tag: 'select'});
    } else {
      const proto = tag === 'textarea' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
      el.focus();
      if (setter) setter.call(el, val);
      else el.value = val;
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      filled.push({field: matchedKey, label: lbl.slice(0, 50), tag});
    }
  }
  return {ok: true, filled, skipped: skipped.slice(0, 20), paused_before_submit: true};
})"""


def fill_form(profile: dict[str, str], overwrite: bool = False, port: int = DEFAULT_PORT) -> dict:
    """Safely auto-fill non-sensitive fields in CDP Chrome; NEVER clicks Submit."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    try:
        _, res = _run_cdp([
            ("Runtime.evaluate", {"expression": f"{_FILL_FORM_JS}({json.dumps(profile)}, {'true' if overwrite else 'false'})", "returnByValue": True})
        ], port=port, timeout=4.5)
        val = (res[0].get("result") or {}).get("value")
        return val if isinstance(val, dict) else {"ok": False, "error": "fill_form returned empty result."}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def select_option(target: str | int, option_text: str, port: int = DEFAULT_PORT) -> dict:
    """Select an option in an HTML <select> dropdown by exact match first (e.g. bank or sort order)."""
    if not is_connected(port, timeout=0.25):
        return {"ok": False, "error": "CDP Chrome is not running. Call cdp_open first."}
    opt = str(option_text or "").strip()
    if not opt:
        return {"ok": False, "error": "option_text is required."}
    js = f"""((target, want) => {{
      const clean = String(target || '').trim();
      let el = null;
      const numMatch = clean.match(/^#?(\\d+)$/);
      if (numMatch) {{
        el = document.querySelector('[data-jarvis-id="' + numMatch[1] + '"]');
      }}
      if (!el && clean) {{
        const needle = clean.toLowerCase();
        el = Array.from(document.querySelectorAll('select')).find((s) => {{
          const lbl = (s.getAttribute('aria-label') || s.getAttribute('name') || s.id || s.getAttribute('title') || '').toLowerCase();
          return lbl.includes(needle);
        }}) || null;
      }}
      if (!el || el.tagName !== 'SELECT') {{
        const selects = Array.from(document.querySelectorAll('select')).filter((s) => {{
          const r = s.getBoundingClientRect();
          return r.width > 4 && r.height > 4;
        }});
        el = selects.find((s) => Array.from(s.options).some((o) => (o.text || '').trim().toLowerCase() === want.toLowerCase())) || selects[0] || null;
      }}
      if (!el || el.tagName !== 'SELECT') return {{ok: false, error: 'Select dropdown not found'}};
      const opts = Array.from(el.options);
      const wl = want.toLowerCase();
      let match = opts.find((o) => (o.text || '').trim().toLowerCase() === wl || (o.value || '').trim().toLowerCase() === wl);
      if (!match) match = opts.find((o) => (o.text || '').trim().toLowerCase().includes(wl));
      if (!match) return {{ok: false, error: 'Option not found: ' + want, available: opts.slice(0, 20).map((o) => (o.text || '').trim())}};
      if (match.disabled) return {{ok: false, error: 'Option disabled: ' + match.text}};
      el.scrollIntoView({{block: 'center', inline: 'center'}});
      el.value = match.value;
      el.dispatchEvent(new Event('input', {{bubbles: true}}));
      el.dispatchEvent(new Event('change', {{bubbles: true}}));
      return {{ok: true, selected: (match.text || '').trim(), value: match.value, dropdown: (el.getAttribute('aria-label') || el.name || el.id || '').slice(0, 60)}};
    }})({json.dumps(str(target or ""))}, {json.dumps(opt)})"""
    try:
        t0 = time.monotonic()
        _, res = _run_cdp([("Runtime.evaluate", {"expression": js, "returnByValue": True})], port=port, timeout=4.0)
        val = (res[0].get("result") or {}).get("value")
        if not isinstance(val, dict):
            return {"ok": False, "error": "CDP select_option returned empty result."}
        snap = snapshot(max_items=40, port=port)
        if snap.get("ok"):
            val["dom_items"] = snap.get("items", [])[:35]
        val["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return val
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_SKIP_AD_JS = r"""(async (skipIntros) => {
  const host = (location.hostname || '').toLowerCase();
  const isYouTube = /(^|\.)youtube\.com$/.test(host);
  const hostOk = /(youtube\.com|primevideo\.com|hotstar\.com|netflix\.com|twitch\.tv|jiocinema\.com|sonyliv\.com)/i.test(host);
  const isVis = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (r.width < 12 || r.height < 12 || st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) return false;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') return false;
    return true;
  };
  const labelOf = (el) => (el.getAttribute('aria-label') || el.innerText || '').replace(/\s+/g, ' ').trim();
  const isCountdown = (low) => /\bskip\s+in\s+\d+/.test(low) || /^\d+\s*$/.test(low);
  const adSelectors = [
    'button.ytp-skip-ad-button',
    'button.ytp-ad-skip-button',
    'button.ytp-ad-skip-button-modern',
    '.ytp-ad-skip-button-slot button',
    '[class*="skip-ad"] button',
    '[class*="skipAd"] button',
    'button[aria-label*="Skip Ad" i]',
    'button[aria-label*="Skip ad" i]',
  ];
  const tryEl = async (el, kind, lbl) => {
    const r = el.getBoundingClientRect();
    const cx = Math.round(r.left + r.width / 2);
    const cy = Math.round(r.top + r.height / 2);
    if (cx < 0 || cy < 0 || cx > window.innerWidth || cy > window.innerHeight) return null;
    const player = isYouTube ? el.closest('.html5-video-player') : null;
    if (isYouTube && (!player || !player.classList.contains('ad-showing'))) return null;
    try { el.click(); } catch {}
    await new Promise((res) => setTimeout(res, 220));
    const stillAd = isYouTube
      ? !!(player && player.classList.contains('ad-showing') && el.isConnected && isVis(el))
      : !!(el.isConnected && isVis(el));
    if (!stillAd) return {ok: true, skipped: true, via: 'cdp', kind, label: lbl.slice(0, 40), url: location.href};
    return {ok: true, skipped: false, needs_real_click: true, via: 'cdp', kind, label: lbl.slice(0, 40), x: cx, y: cy, url: location.href};
  };
  if (isYouTube && !document.querySelector('.html5-video-player.ad-showing')) return {ok: true, skipped: false};
  for (const sel of adSelectors) {
    const el = document.querySelector(sel);
    if (!isVis(el)) continue;
    const lbl = labelOf(el) || 'Skip Ad';
    if (isCountdown(lbl.toLowerCase())) continue;
    const out = await tryEl(el, 'ad', lbl);
    if (out) return out;
  }
  if (!hostOk) return {ok: true, skipped: false};
  const btns = Array.from(document.querySelectorAll('button,[role="button"]'));
  for (const el of btns) {
    if (!isVis(el)) continue;
    const lbl = labelOf(el);
    const low = lbl.toLowerCase();
    if (isCountdown(low)) continue;
    if (low === 'skip ad' || low === 'skip ads' || low.startsWith('skip ad') || (low === 'skip' && (!isYouTube || el.closest('.html5-video-player.ad-showing')))) {
      const out = await tryEl(el, 'ad', lbl);
      if (out) return out;
    }
    if (skipIntros && (low === 'skip intro' || low === 'skip recap' || low === 'skip credits')) {
      const out = await tryEl(el, 'intro', lbl);
      if (out) return out;
    }
  }
  return {ok: true, skipped: false};
})"""


def try_skip_ad(skip_intros: bool = False, port: int = DEFAULT_PORT) -> dict:
    """Scan open CDP Chrome video tabs and click an active Skip Ad / Skip Intro button (using trusted CDP mouse click if needed)."""
    if not is_connected(port, timeout=0.18):
        return {"ok": False, "skipped": False, "error": "CDP Chrome not connected"}
    try:
        pages = _list_pages(port)
    except Exception as exc:
        return {"ok": False, "skipped": False, "error": str(exc)}
    for p in pages:
        ws_url = p.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        url = str(p.get("url") or "")
        if not url.startswith(("http://", "https://")):
            continue
        try:
            res = asyncio.run(_cdp_call(
                ws_url,
                [("Runtime.evaluate", {"expression": f"{_SKIP_AD_JS}({'true' if skip_intros else 'false'})", "returnByValue": True, "awaitPromise": True})],
                timeout=2.2,
            ))
            val = (res[0].get("result") or {}).get("value")
            if isinstance(val, dict) and val.get("skipped"):
                return val
            if isinstance(val, dict) and val.get("needs_real_click") and val.get("x") is not None and val.get("y") is not None:
                cx, cy = float(val["x"]), float(val["y"])
                asyncio.run(_cdp_call(
                    ws_url,
                    [
                        ("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy}),
                        ("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1}),
                        ("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1}),
                    ],
                    timeout=1.5,
                ))
                time.sleep(0.22)
                chk = asyncio.run(_cdp_call(
                    ws_url,
                    [("Runtime.evaluate", {"expression": "!!document.querySelector('.html5-video-player.ad-showing .ytp-skip-ad-button, .html5-video-player.ad-showing .ytp-ad-skip-button, .html5-video-player.ad-showing .ytp-ad-skip-button-modern')", "returnByValue": True})],
                    timeout=1.2,
                ))
                still_open = bool((chk[0].get("result") or {}).get("value"))
                if not still_open:
                    val["skipped"] = True
                    val["via"] = "cdp_trusted"
                    return val
        except Exception:
            continue
    return {"ok": True, "skipped": False}


CDP_TOOLS = [
    {
        "name": "cdp_open",
        "description": "Open or connect to Jarvis's fast isolated Chrome DevTools browser (localhost only, separate profile from default Chrome). Optionally pass an http(s) URL.",
        "parameters": {"type": "OBJECT", "properties": {"url": {"type": "STRING"}}},
    },
    {
        "name": "cdp_snapshot",
        "description": "Read visible interactive DOM elements (with numbered IDs) directly from the active fast CDP Chrome tab in ~20-50ms.",
        "parameters": {"type": "OBJECT", "properties": {"max_items": {"type": "NUMBER"}}},
    },
    {
        "name": "cdp_click",
        "description": "Click an element directly inside the fast CDP Chrome tab by snapshot ID (e.g. '5') or visible label text.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"target": {"type": "STRING"}, "index": {"type": "NUMBER"}},
            "required": ["target"],
        },
    },
    {
        "name": "cdp_type",
        "description": "Type text directly into an input inside the fast CDP Chrome tab (React/SPA-safe). Optionally pass target id/label and press_enter.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"text": {"type": "STRING"}, "target": {"type": "STRING"}, "press_enter": {"type": "BOOLEAN"}},
            "required": ["text"],
        },
    },
    {
        "name": "cdp_select",
        "description": "Select an option inside an HTML <select> dropdown in the fast CDP Chrome tab (exact match first — ideal for Net Banking banks, Sort dropdowns like 'Price: High to Low' / 'Best Sellers', quantities, and filters).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target": {"type": "STRING", "description": "Optional dropdown snapshot ID or label/name; leave empty to match the visible dropdown containing option_text."},
                "option_text": {"type": "STRING", "description": "Exact option text to select (e.g. 'State Bank of India', 'Price: High to Low')."},
            },
            "required": ["option_text"],
        },
    },
    {
        "name": "cdp_scroll",
        "description": "Scroll down/up/left/right inside the fast CDP/extension Chrome tab — OR pass target='<theater/venue/item name>' to instantly search the full DOM and scroll straight to it in ~15ms (returns found=false immediately if missing, avoiding repeated scrolling!).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "direction": {"type": "STRING"},
                "amount": {"type": "NUMBER"},
                "target": {"type": "STRING"},
            },
        },
    },
    {
        "name": "cdp_navigate",
        "description": "Navigate the fast CDP Chrome tab directly to an http(s) URL, or search directly on Amazon/YouTube/Flipkart/Google/GitHub/Swiggy/Zomato/Blinkit.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"url": {"type": "STRING"}, "site": {"type": "STRING"}, "query": {"type": "STRING"}},
        },
    },
    {
        "name": "cdp_read_page",
        "description": "Read clean main text, headings, list items, and compact table rows directly from the active Chrome tab DOM (no screenshots needed — ideal for summarizing articles, docs, or search pages).",
        "parameters": {
            "type": "OBJECT",
            "properties": {"max_chars": {"type": "NUMBER", "description": "Max characters to return (default 8000, max 20000)."}},
        },
    },
    {
        "name": "cdp_read_tabs",
        "description": "Read clean DOM text across multiple open Chrome tabs at once (pure DOM, zero screenshots, automatically skips bank/login/payment/OTP tabs). Ideal for comparing products, summarizing open PRs/docs, or finding which tab contains something.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Optional substring filter matching tab title or URL (e.g. 'github', 'laptop', 'amazon')."},
                "max_tabs": {"type": "NUMBER", "description": "Max open tabs to read (default 8, max 15)."},
                "max_chars_per_tab": {"type": "NUMBER", "description": "Max characters per tab (default 2500, max 8000)."},
            },
        },
    },
]
