"""Localhost-only WebSocket bridge connecting Jarvis to the unpacked standard Chrome extension.

Listens on 127.0.0.1:9223 (never 0.0.0.0) and only accepts connections whose Origin is
chrome-extension:// so arbitrary web pages cannot talk to Jarvis.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid

import websockets

import jarvis_cdp as cdp

HOST = "127.0.0.1"
DEFAULT_PORT = int(os.getenv("JARVIS_EXT_PORT", "9223").strip() or "9223")


class ExtensionBridge:
    """Thread-safe sync facade over a single connected MV3 Chrome extension WebSocket."""

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        self.port = port
        self._lock = threading.Lock()
        self._started = False
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_ev: asyncio.Event | None = None
        self._ws = None
        self._pending: dict[str, tuple[threading.Event, dict]] = {}
        self._ext_info: dict = {}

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
        async def handler(ws):
            req = getattr(ws, "request", None)
            headers = getattr(req, "headers", None) if req is not None else getattr(ws, "request_headers", {})
            origin = str(headers.get("Origin", "") if headers else "")
            if origin and not origin.startswith("chrome-extension://"):
                await ws.close(code=1008, reason="Only chrome-extension:// allowed")
                return
            with self._lock:
                old_ws = self._ws
                self._ws = ws
            if old_ws is not None and old_ws is not ws:
                try:
                    await old_ws.close()
                except Exception:
                    pass
                print("[EXT] Standard Chrome extension RECONNECTED (replaced previous socket).", flush=True)
            else:
                print("[EXT] Standard Chrome extension CONNECTED — direct DOM mode ACTIVE.", flush=True)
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

    def open_browser(self, url: str = "", port: int = 0) -> dict:
        if url:
            return self.navigate(url)
        return self.status()

    def navigate(self, url: str, port: int = 0) -> dict:
        safe_url = cdp._safe_http_url(url)
        if not safe_url:
            return {"ok": False, "error": f"Invalid or disallowed URL: {url!r}"}
        t0 = time.monotonic()
        res = self._call("navigate", {"url": safe_url}, timeout=6.0)
        res["navigated_to"] = safe_url
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def search(self, site: str, query: str, port: int = 0) -> dict:
        url = cdp.site_search_url(site, query)
        if url:
            return self.navigate(url)
        return self.type_text(query, target="search", press_enter=True)

    def snapshot(self, max_items: int = 60, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call("snapshot", {"max_items": int(max(10, min(150, max_items)))}, timeout=4.0)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def click(self, target: str | int, index: int = 1, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call("click", {"target": str(target or ""), "index": int(max(1, index or 1))}, timeout=5.0)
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

    def fill_form(self, profile: dict[str, str], overwrite: bool = False, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call("fill_form", {"profile": dict(profile), "overwrite": bool(overwrite)}, timeout=5.0)
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def type_text(self, text: str, target: str = "", press_enter: bool = False, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "type",
            {"text": str(text or ""), "target": str(target or ""), "press_enter": bool(press_enter)},
            timeout=5.0,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def select_option(self, target: str | int, option_text: str, port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "select",
            {"target": str(target or ""), "option_text": str(option_text or "")},
            timeout=4.5,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def scroll(self, direction: str = "down", amount: int = 600, target: str = "", port: int = 0) -> dict:
        t0 = time.monotonic()
        res = self._call(
            "scroll",
            {"direction": str(direction or "down"), "amount": int(amount or 600), "target": str(target or "")},
            timeout=4.0,
        )
        res["via"] = "extension"
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return res

    def try_skip_ad(self, skip_intros: bool = False, port: int = 0) -> dict:
        if not self.is_connected():
            return {"ok": False, "skipped": False, "error": "Extension not connected"}
        return self._call("skip_ad", {"skip_intros": bool(skip_intros)}, timeout=2.5)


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

    def navigate(self, url: str, port: int = 0) -> dict:
        return self._active().navigate(url)

    def search(self, site: str, query: str, port: int = 0) -> dict:
        return self._active().search(site, query)

    def snapshot(self, max_items: int = 60, port: int = 0) -> dict:
        return self._active().snapshot(max_items=max_items)

    def click(self, target: str | int, index: int = 1, port: int = 0) -> dict:
        return self._active().click(target, index=index)

    def upload_file(self, file_path: str, target: str = "", index: int | None = None, port: int = 0) -> dict:
        if not self.ext.is_connected() and self.cdp.is_connected(port or self.cdp.DEFAULT_PORT, timeout=0.25):
            return self.cdp.upload_file(file_path, target=target, index=index, port=port or self.cdp.DEFAULT_PORT)
        if self.ext.is_connected():
            import pathlib as _pl
            ext = _pl.Path(str(file_path or "")).suffix.lower()
            return self.ext.click_file_input(target=target, index=index, file_ext=ext)
        return self.cdp.upload_file(file_path, target=target, index=index, port=port or self.cdp.DEFAULT_PORT)

    def type_text(self, text: str, target: str = "", press_enter: bool = False, port: int = 0) -> dict:
        return self._active().type_text(text, target=target, press_enter=press_enter)

    def select_option(self, target: str | int, option_text: str, port: int = 0) -> dict:
        return self._active().select_option(target, option_text)

    def scroll(self, direction: str = "down", amount: int = 600, target: str = "", port: int = 0) -> dict:
        return self._active().scroll(direction=direction, amount=amount, target=target)

    def read_page(self, max_chars: int = 8000, port: int = 0) -> dict:
        return self._active().read_page(max_chars=max_chars)

    def fill_form(self, profile: dict[str, str], overwrite: bool = False, port: int = 0) -> dict:
        return self._active().fill_form(profile, overwrite=overwrite)

    def try_skip_ad(self, skip_intros: bool = False, port: int = 0) -> dict:
        if self.ext.is_connected():
            res = self.ext.try_skip_ad(skip_intros=skip_intros)
            if res.get("ok") and res.get("skipped"):
                return res
        return self.cdp.try_skip_ad(skip_intros=skip_intros, port=port or self.cdp.DEFAULT_PORT)

    def site_search_url(self, site: str, query: str) -> str | None:
        return self.cdp.site_search_url(site, query)
