"""Localhost-only WebSocket bridge connecting Jarvis to the unpacked standard Chrome extension.

Listens on 127.0.0.1:9223 (never 0.0.0.0), requires a non-empty chrome-extension:// Origin
(optional exact match via JARVIS_EXT_ORIGIN), and authenticates the hello handshake with a
per-user pairing token stored outside OneDrive (%APPDATA%\\Jarvis-Beta\\ext_bridge_token.txt).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import pathlib
import secrets
import threading
import time
import uuid

import websockets

import jarvis_cdp as cdp

HOST = "127.0.0.1"
DEFAULT_PORT = int(os.getenv("JARVIS_EXT_PORT", "9223").strip() or "9223")


def default_token_path() -> pathlib.Path:
    base = os.environ.get("APPDATA")
    if base:
        return pathlib.Path(base) / "Jarvis-Beta" / "ext_bridge_token.txt"
    return pathlib.Path.home() / ".jarvis_ext_token"


def get_or_create_bridge_token(path: pathlib.Path | None = None) -> tuple[str, pathlib.Path]:
    """Load JARVIS_EXT_TOKEN or persist a random per-user token outside the repo/OneDrive."""
    env_tok = os.getenv("JARVIS_EXT_TOKEN", "").strip()
    tok_path = path or default_token_path()
    if env_tok:
        return env_tok, tok_path
    try:
        if tok_path.is_file():
            existing = tok_path.read_text(encoding="utf-8").strip()
            if len(existing) >= 16:
                return existing, tok_path
    except Exception:
        pass
    tok = secrets.token_urlsafe(32)
    try:
        tok_path.parent.mkdir(parents=True, exist_ok=True)
        tok_path.write_text(tok, encoding="utf-8")
        try:
            os.chmod(tok_path, 0o600)
        except Exception:
            pass
    except Exception:
        pass
    return tok, tok_path


def rotate_bridge_token(path: pathlib.Path | None = None) -> tuple[str, pathlib.Path]:
    """Generate and persist a brand-new random pairing token outside OneDrive."""
    tok_path = path or default_token_path()
    tok = secrets.token_urlsafe(32)
    try:
        tok_path.parent.mkdir(parents=True, exist_ok=True)
        tok_path.write_text(tok, encoding="utf-8")
        try:
            os.chmod(tok_path, 0o600)
        except Exception:
            pass
    except Exception:
        pass
    return tok, tok_path


def resolve_extension_dir() -> pathlib.Path:
    """Return a persistent chrome_extension folder path (copying out of PyInstaller temp dir when frozen)."""
    import shutil
    import sys

    src = pathlib.Path(__file__).resolve().parent.parent / "chrome_extension"
    if not getattr(sys, "frozen", False):
        return src
    meipass = getattr(sys, "_MEIPASS", None)
    bundled = (pathlib.Path(meipass) / "chrome_extension") if meipass else src
    dest = default_token_path().parent / "chrome_extension"
    if bundled.is_dir():
        try:
            dest.mkdir(parents=True, exist_ok=True)
            for item in bundled.iterdir():
                if item.is_file():
                    target = dest / item.name
                    if not target.exists() or target.read_bytes() != item.read_bytes():
                        shutil.copy2(item, target)
            return dest
        except Exception:
            return bundled
    return src


class ExtensionBridge:
    """Thread-safe sync facade over a single authenticated MV3 Chrome extension WebSocket."""

    def __init__(self, port: int = DEFAULT_PORT, token: str | None = None, allowed_origin: str | None = None) -> None:
        self.port = port
        if token is not None:
            self._token = str(token).strip()
            self.token_path = default_token_path()
        else:
            self._token, self.token_path = get_or_create_bridge_token()
        self._allowed_origin = (
            str(allowed_origin).strip().lower()
            if allowed_origin is not None
            else os.getenv("JARVIS_EXT_ORIGIN", "").strip().lower()
        )
        self._last_reject_log_ts = 0.0
        self._lock = threading.Lock()
        self._started = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_ev: asyncio.Event | None = None
        self._ws = None
        self._pending: dict[str, tuple[threading.Event, dict]] = {}
        self._ext_info: dict = {}

    def set_token(self, new_token: str) -> None:
        """Hot-swap the active pairing token (drops any previously connected socket so it must re-auth)."""
        tok = str(new_token or "").strip()
        with self._lock:
            self._token = tok
            old_ws = self._ws
            loop = self._loop
        if old_ws is not None and loop is not None and loop.is_running():
            async def _drop():
                try:
                    await old_ws.close(code=1008, reason="Pairing token rotated")
                except Exception:
                    pass
            loop.call_soon_threadsafe(lambda: asyncio.create_task(_drop()))

    def start(self) -> bool:
        with self._lock:
            if self._started and self._thread is not None and self._thread.is_alive():
                return True
            self._started = True
            ready = threading.Event()
            self._thread = threading.Thread(
                target=self._run_thread,
                args=(ready,),
                daemon=True,
                name="jarvis-ext-bridge",
            )
            self._thread.start()
        return ready.wait(timeout=2.0)

    def stop(self) -> None:
        with self._lock:
            loop = self._loop
            stop_ev = self._stop_ev
            th = self._thread
            self._started = False
        if loop is not None and stop_ev is not None and loop.is_running():
            loop.call_soon_threadsafe(stop_ev.set)
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)

    def _run_thread(self, ready: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        stop_ev = asyncio.Event()
        with self._lock:
            self._loop = loop
            self._stop_ev = stop_ev
        try:
            loop.run_until_complete(self._serve(ready, stop_ev))
        except Exception as exc:
            print(f"[EXT] Bridge stopped: {exc}", flush=True)
            ready.set()
        finally:
            with self._lock:
                self._ws = None
                self._loop = None
                self._stop_ev = None
            loop.close()

    async def _serve(self, ready: threading.Event, stop_ev: asyncio.Event) -> None:
        def _log_reject(why: str) -> None:
            now = time.monotonic()
            if (now - self._last_reject_log_ts) >= 15.0:
                self._last_reject_log_ts = now
                print(f"[EXT] Rejected unauthorized connection ({why}). Token file: {self.token_path}", flush=True)

        async def handler(ws):
            req = getattr(ws, "request", None)
            headers = getattr(req, "headers", None) if req is not None else getattr(ws, "request_headers", {})
            origin = str(headers.get("Origin", "") if headers else "").strip()
            origin_low = origin.lower()
            if not origin_low.startswith("chrome-extension://"):
                _log_reject("missing or non-extension Origin")
                await ws.close(code=1008, reason="chrome-extension:// Origin required")
                return
            if self._allowed_origin and origin_low != self._allowed_origin:
                _log_reject("disallowed extension Origin")
                await ws.close(code=1008, reason="Extension Origin not allowed")
                return

            # Require authenticated hello BEFORE replacing self._ws so unauthorized sockets cannot hijack or kick the real extension.
            try:
                raw_hello = await asyncio.wait_for(ws.recv(), timeout=3.0)
                hello = json.loads(raw_hello)
            except Exception:
                _log_reject("missing or invalid hello handshake")
                await ws.close(code=1008, reason="Authentication hello required")
                return
            if not isinstance(hello, dict) or hello.get("type") != "hello":
                _log_reject("first frame was not hello")
                await ws.close(code=1008, reason="Authentication hello required")
                return
            got_tok = hello.get("token")
            if not self._token or not isinstance(got_tok, str) or not hmac.compare_digest(got_tok.strip(), self._token):
                _log_reject("invalid pairing token")
                await ws.close(code=1008, reason="Invalid pairing token")
                return

            en = bool(hello.get("enabled", True))
            with self._lock:
                old_ws = self._ws
                self._ws = ws
                self._ext_info = {
                    "version": str(hello.get("version") or ""),
                    "enabled": en,
                }
            if old_ws is not None and old_ws is not ws:
                try:
                    await old_ws.close()
                except Exception:
                    pass
                print("[EXT] Standard Chrome extension RECONNECTED (replaced previous socket).", flush=True)
            else:
                print("[EXT] Standard Chrome extension CONNECTED — direct DOM mode ACTIVE.", flush=True)
            if not en:
                print("[EXT] Extension is PAUSED from its popup — enable it to activate DOM/Decision mode.", flush=True)
            on_conn = getattr(self, "_on_connect", None)
            if en and callable(on_conn):
                try:
                    on_conn()
                except Exception:
                    pass
            disc_reason = ""
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    if msg.get("type") == "ping":
                        try:
                            await ws.send(json.dumps({"type": "pong"}))
                        except Exception:
                            pass
                        continue
                    if msg.get("type") == "hello":
                        en = bool(msg.get("enabled", True))
                        with self._lock:
                            self._ext_info = {
                                "version": str(msg.get("version") or ""),
                                "enabled": en,
                            }
                        if not en:
                            print("[EXT] Extension is PAUSED from its popup — enable it to activate DOM/Decision mode.", flush=True)
                        continue
                    if msg.get("type") == "state":
                        with self._lock:
                            self._ext_info["enabled"] = bool(msg.get("enabled", True))
                        continue
                    req_id = msg.get("id")
                    if req_id:
                        with self._lock:
                            waiter = self._pending.get(req_id)
                        if waiter is not None:
                            ev, box = waiter
                            box["payload"] = msg.get("result") if isinstance(msg.get("result"), dict) else {"ok": False, "error": str(msg.get("error") or "Invalid extension response")}
                            ev.set()
            except Exception as exc:
                disc_reason = f"{type(exc).__name__}: {exc}"
            finally:
                is_current = False
                with self._lock:
                    if self._ws is ws:
                        is_current = True
                        self._ws = None
                        self._ext_info = {}
                        for ev, box in self._pending.values():
                            box["payload"] = {"ok": False, "error": "Chrome extension disconnected."}
                            ev.set()
                        self._pending.clear()
                if is_current:
                    code = getattr(ws, "close_code", None)
                    why = disc_reason or (f"code={code}" if code is not None else "closed cleanly")
                    print(f"[EXT] Standard Chrome extension disconnected ({why}).", flush=True)

        async with websockets.serve(handler, HOST, self.port, ping_interval=20, ping_timeout=20, max_size=4 * 1024 * 1024):
            ready.set()
            await stop_ev.wait()

    def is_connected(self, *args, **kwargs) -> bool:
        with self._lock:
            ws = self._ws
            enabled = bool(self._ext_info.get("enabled", True))
        return ws is not None and enabled

    def is_foreground_cdp(self, active_window_title: str, port: int = 0) -> bool:
        title_low = (active_window_title or "").lower()
        return "chrome" in title_low and self.is_connected()

    def _call(self, cmd: str, params: dict | None = None, timeout: float = 4.5) -> dict:
        with self._lock:
            ws = self._ws
            loop = self._loop
            enabled = bool(self._ext_info.get("enabled", True))
        if ws is None or loop is None or not loop.is_running():
            return {"ok": False, "error": "Jarvis Chrome extension is not connected."}
        if not enabled:
            return {"ok": False, "error": "Jarvis Chrome extension is paused from its popup."}
        req_id = uuid.uuid4().hex
        ev = threading.Event()
        box: dict = {}
        with self._lock:
            self._pending[req_id] = (ev, box)
        payload = json.dumps({"id": req_id, "cmd": cmd, "params": params or {}})
        try:
            fut = asyncio.run_coroutine_threadsafe(ws.send(payload), loop)
            fut.result(timeout=1.5)
            if not ev.wait(timeout=timeout):
                return {"ok": False, "error": f"Chrome extension timed out on '{cmd}'."}
            res = box.get("payload") or {"ok": False, "error": "Empty extension response."}
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                self._pending.pop(req_id, None)

    def status(self, port: int = 0) -> dict:
        if not self.is_connected():
            return {"ok": True, "connected": False, "mode": "extension", "port": self.port, "tabs": []}
        res = self._call("status", timeout=2.0)
        res.setdefault("mode", "extension")
        res.setdefault("port", self.port)
        res.setdefault("connected", bool(res.get("ok")))
        return res

    def focus_tab(self, url: str = "", query: str = "", port: int = 0) -> dict:
        if not self.is_connected():
            return {"ok": False, "focused_existing": False, "error": "Extension not connected"}
        safe_url = ""
        if url:
            safe_url = cdp._safe_http_url(url) or ""
            if not safe_url:
                return {"ok": False, "focused_existing": False, "error": f"Invalid URL: {url!r}"}
        res = self._call("focus_tab", {"url": safe_url, "query": str(query or "").strip()}, timeout=2.5)
        res["via"] = "extension"
        return res

    def open_browser(self, url: str = "", port: int = 0) -> dict:
        if url:
            hit = self.focus_tab(url=url)
            if hit.get("ok") and hit.get("focused_existing"):
                return hit
            return self.navigate(url)
        return self.status()

    def _with_tab_params(self, payload: dict, tab_id: str | int = "", background: bool = False) -> dict:
        if tab_id not in ("", None, 0, "0"):
            payload["tab_id"] = str(tab_id)
        if background:
            payload["background"] = True
        return payload

    def navigate(self, url: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        safe_url = cdp._safe_http_url(url)
        if not safe_url:
            return {"ok": False, "error": f"Invalid or disallowed URL: {url!r}"}
        t0 = time.monotonic()
        res = self._call("navigate", self._with_tab_params({"url": safe_url}, tab_id, background), timeout=8.0 if background else 6.0)
        res["navigated_to"] = safe_url
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def search(self, site: str, query: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        url = cdp.site_search_url(site, query)
        if url:
            return self.navigate(url, tab_id=tab_id, background=background)
        key = cdp._normalize_site_key(site) if hasattr(cdp, "_normalize_site_key") else str(site or "").strip().lower()
        res = self.type_text(query, target="search", press_enter=True, tab_id=tab_id, background=background)
        if not res.get("ok") and key in getattr(cdp, "SITE_HOME_URLS", {}):
            return {
                **res,
                "error": (
                    f"Site '{key}' has no direct search URL. "
                    "Inspect cdp_dom.items to click the item directly or click the page's search bar before typing."
                ),
            }
        return res

    def snapshot(self, max_items: int = 60, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        t0 = time.monotonic()
        res = self._call("snapshot", self._with_tab_params({"max_items": int(max(10, min(150, max_items)))}, tab_id, background), timeout=4.5)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def click(self, target: str | int, index: int = 1, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        t0 = time.monotonic()
        res = self._call("click", self._with_tab_params({"target": str(target or ""), "index": int(max(1, index or 1))}, tab_id, background), timeout=5.5)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def click_file_input(
        self,
        target: str = "",
        index: int | None = None,
        file_ext: str = "",
        port: int = 0,
    ) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "click_file_input",
            {"target": str(target or ""), "index": None if index is None else int(max(1, index)), "file_ext": str(file_ext or "")},
            timeout=5.0,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def read_page(self, max_chars: int = 8000, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call("read_page", {"max_chars": max(500, min(20000, int(max_chars or 8000)))}, timeout=5.0)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def read_tabs(self, query: str = "", max_tabs: int = 8, max_chars_per_tab: int = 2500, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "read_tabs",
            {
                "query": str(query or "").strip(),
                "max_tabs": max(1, min(15, int(max_tabs or 8))),
                "max_chars_per_tab": max(400, min(8000, int(max_chars_per_tab or 2500))),
            },
            timeout=9.0,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def fill_form(self, profile: dict[str, str], overwrite: bool = False, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call("fill_form", {"profile": dict(profile), "overwrite": bool(overwrite)}, timeout=5.0)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def type_text(self, text: str, target: str = "", press_enter: bool = False, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "type",
            self._with_tab_params({"text": str(text or ""), "target": str(target or ""), "press_enter": bool(press_enter)}, tab_id, background),
            timeout=5.5,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def select_option(self, target: str | int, option_text: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "select",
            self._with_tab_params({"target": str(target or ""), "option_text": str(option_text or "")}, tab_id, background),
            timeout=5.0,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def scroll(self, direction: str = "down", amount: int = 600, target: str = "", port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "scroll",
            self._with_tab_params({"direction": str(direction or "down"), "amount": int(amount or 600), "target": str(target or "")}, tab_id, background),
            timeout=4.5,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def try_skip_ad(self, skip_intros: bool = False, port: int = 0) -> dict:
        if not self.is_connected():
            return {"ok": False, "skipped": False, "error": "Extension not connected"}
        return self._call("skip_ad", {"skip_intros": bool(skip_intros)}, timeout=2.5)

    def send_whatsapp_web(self, contact: str, message: str, send: bool = True) -> dict:
        if not self.is_connected():
            return {"ok": False, "error": "Extension not connected"}
        t0 = time.monotonic()
        res = self._call(
            "whatsapp_send_bg",
            {"contact": str(contact or "").strip(), "message": str(message or ""), "send": bool(send)},
            timeout=20.0,
        )
        res["via"] = res.get("via") or "whatsapp_web_background"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def set_on_connect(self, cb) -> None:
        self._on_connect = cb

    def set_auto_next(self, enabled: bool) -> dict:
        if not self.is_connected():
            return {"ok": False, "error": "Chrome extension is not connected."}
        return self._call("set_auto_next", {"enabled": bool(enabled)}, timeout=3.5)

    def get_auto_next(self) -> dict:
        if not self.is_connected():
            return {"ok": False, "error": "Chrome extension is not connected."}
        return self._call("get_auto_next", {}, timeout=3.0)

    def read_whatsapp_web(self, contact: str, max_messages: int = 10, open_if_missing: bool = False) -> dict:
        if not self.is_connected():
            return {"ok": False, "error": "Extension not connected"}
        t0 = time.monotonic()
        res = self._call(
            "whatsapp_read_bg",
            {
                "contact": str(contact or "").strip(),
                "max_messages": max(4, min(20, int(max_messages or 10))),
                "open_if_missing": bool(open_if_missing),
            },
            timeout=20.0,
        )
        res["via"] = res.get("via") or "whatsapp_web_background"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res


class WebDomFacade:
    """Routes DOM calls to the standard Chrome extension first, falling back to isolated CDP Chrome."""

    def __init__(self, ext_bridge: ExtensionBridge, cdp_mod) -> None:
        self.ext = ext_bridge
        self.cdp = cdp_mod
        self.DEFAULT_PORT = cdp_mod.DEFAULT_PORT
        self.CDP_TOOLS = cdp_mod.CDP_TOOLS

    def _active(self):
        if self.ext.is_connected():
            return self.ext
        return self.cdp

    def is_connected(self, port: int = 0, timeout: float = 0.25) -> bool:
        return self.ext.is_connected() or self.cdp.is_connected(port or self.cdp.DEFAULT_PORT, timeout=timeout)

    def is_foreground_cdp(self, active_window_title: str, port: int = 0) -> bool:
        if self.ext.is_foreground_cdp(active_window_title):
            return True
        return self.cdp.is_foreground_cdp(active_window_title, port or self.cdp.DEFAULT_PORT)

    def status(self, port: int = 0) -> dict:
        if self.ext.is_connected():
            return self.ext.status()
        res = self.cdp.status(port or self.cdp.DEFAULT_PORT)
        res["mode"] = "cdp"
        return res

    def open_browser(self, url: str = "", port: int = 0) -> dict:
        return self._active().open_browser(url)

    def focus_tab(self, url: str = "", query: str = "", port: int = 0) -> dict:
        if self.ext.is_connected():
            res = self.ext.focus_tab(url=url, query=query)
            if res.get("ok") and res.get("focused_existing"):
                return res
        return self.cdp.focus_tab(url=url, query=query, port=port or self.cdp.DEFAULT_PORT)

    def navigate(self, url: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.navigate(url, tab_id=tab_id, background=background)
        return self.cdp.navigate(url)

    def search(self, site: str, query: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.search(site, query, tab_id=tab_id, background=background)
        return self.cdp.search(site, query)

    def snapshot(self, max_items: int = 60, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.snapshot(max_items=max_items, tab_id=tab_id, background=background)
        return self.cdp.snapshot(max_items=max_items)

    def click(self, target: str | int, index: int = 1, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.click(target, index=index, tab_id=tab_id, background=background)
        return self.cdp.click(target, index=index)

    def upload_file(self, file_path: str, target: str = "", index: int | None = None, port: int = 0) -> dict:
        if not self.ext.is_connected() and self.cdp.is_connected(port or self.cdp.DEFAULT_PORT, timeout=0.25):
            return self.cdp.upload_file(file_path, target=target, index=index, port=port or self.cdp.DEFAULT_PORT)
        if self.ext.is_connected():
            import pathlib as _pl
            ext = _pl.Path(str(file_path or "")).suffix.lower()
            return self.ext.click_file_input(target=target, index=index, file_ext=ext)
        return self.cdp.upload_file(file_path, target=target, index=index, port=port or self.cdp.DEFAULT_PORT)

    def type_text(self, text: str, target: str = "", press_enter: bool = False, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.type_text(text, target=target, press_enter=press_enter, tab_id=tab_id, background=background)
        return self.cdp.type_text(text, target=target, press_enter=press_enter)

    def select_option(self, target: str | int, option_text: str, port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.select_option(target, option_text, tab_id=tab_id, background=background)
        return self.cdp.select_option(target, option_text)

    def scroll(self, direction: str = "down", amount: int = 600, target: str = "", port: int = 0, tab_id: str | int = "", background: bool = False) -> dict:
        if self.ext.is_connected():
            return self.ext.scroll(direction=direction, amount=amount, target=target, tab_id=tab_id, background=background)
        return self.cdp.scroll(direction=direction, amount=amount, target=target)

    def read_page(self, max_chars: int = 8000, port: int = 0) -> dict:
        return self._active().read_page(max_chars=max_chars)

    def read_tabs(self, query: str = "", max_tabs: int = 8, max_chars_per_tab: int = 2500, port: int = 0) -> dict:
        return self._active().read_tabs(query=query, max_tabs=max_tabs, max_chars_per_tab=max_chars_per_tab)

    def fill_form(self, profile: dict[str, str], overwrite: bool = False, port: int = 0) -> dict:
        return self._active().fill_form(profile, overwrite=overwrite)

    def try_skip_ad(self, skip_intros: bool = False, port: int = 0) -> dict:
        ext_res = None
        if self.ext.is_connected():
            res = self.ext.try_skip_ad(skip_intros=skip_intros)
            if res.get("ok") and res.get("skipped"):
                return res
            if res.get("ok") and res.get("needs_real_click"):
                ext_res = res
        cdp_res = self.cdp.try_skip_ad(skip_intros=skip_intros, port=port or self.cdp.DEFAULT_PORT)
        if cdp_res.get("ok") and cdp_res.get("skipped"):
            return cdp_res
        if ext_res is not None:
            return ext_res
        return cdp_res

    def site_search_url(self, site: str, query: str) -> str | None:
        return self.cdp.site_search_url(site, query)


if __name__ == "__main__":
    import sys

    tok, tok_path = get_or_create_bridge_token()
    if "--show-token" in sys.argv:
        print(tok)
    else:
        print(f"Token file: {tok_path} (run with --show-token to display)")
