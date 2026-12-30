"""Focused unit tests for direct web-form file uploading across CDP, extension, and native #32770 dialog."""
from __future__ import annotations

import asyncio
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

import desktop_jarvis as dj
import jarvis_cdp as cdp
import jarvis_ext_bridge as ext_mod
import jarvis_file_dialog as file_dlg
import jarvis_file_index as file_index


class _FakeWebSocket:
    def __init__(self, handler):
        self._handler = handler
        self._queue: list[str] = []
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, raw: str):
        msg = json.loads(raw)
        self.sent.append(msg)
        resp = self._handler(msg["method"], msg.get("params") or {})
        self._queue.append(json.dumps({"id": msg["id"], "result": resp}))

    async def recv(self) -> str:
        return self._queue.pop(0)


class TestCdpUploadJsAndProtocol(unittest.TestCase):
    def test_snapshot_and_find_file_input_js_syntax(self):
        snap_js = cdp._SNAPSHOT_JS
        find_js = cdp._build_find_file_input_js(target="Upload Resume", index=1, file_ext=".pdf")
        for label, code in (("snapshot_js", snap_js), ("find_file_input_js", find_js)):
            proc = subprocess.run(
                ["node", "-e", "new Function(require('fs').readFileSync(0, 'utf8'));"],
                input=code,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{label} JS syntax error: {proc.stderr}")

    def test_upload_file_missing_path_returns_error(self):
        with mock.patch.object(cdp, "is_connected", return_value=True):
            res = cdp.upload_file("C:/does/not/exist/resume_xyz.pdf")
        self.assertFalse(res["ok"])
        self.assertIn("not found", res["error"].lower())

    def test_cdp_upload_session_sets_files_and_verifies(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "resume.pdf"
            fp.write_bytes(b"%PDF-1.4 test")
            seen_calls: list[tuple[str, dict]] = []

            def handler(method, params):
                seen_calls.append((method, params))
                if method == "Runtime.evaluate":
                    return {"result": {"subtype": "node", "objectId": "obj-1"}}
                if method == "DOM.requestNode":
                    return {"nodeId": 42}
                if method == "Runtime.callFunctionOn":
                    return {"result": {"value": {"count": 1, "files": ["resume.pdf"], "label": "Upload Resume"}}}
                return {}

            ws = _FakeWebSocket(handler)
            with mock.patch.object(cdp.websockets, "connect", return_value=ws):
                res = asyncio.run(cdp._cdp_upload_file_session("ws://127.0.0.1:9222/x", str(fp), "find()"))

            self.assertTrue(res["ok"])
            self.assertEqual(res["via"], "cdp_direct")
            self.assertEqual(res["attached_files"], ["resume.pdf"])
            self.assertTrue(res["events_dispatched"])
            methods = [m for m, _ in seen_calls]
            self.assertEqual(methods[:5], ["DOM.enable", "DOM.getDocument", "Runtime.evaluate", "DOM.requestNode", "DOM.setFileInputFiles"])
            self.assertEqual(seen_calls[4][1], {"files": [str(fp)], "nodeId": 42})
            self.assertEqual(methods[-1], "Runtime.releaseObject")

    def test_cdp_upload_session_shadow_dom_falls_back_to_object_id(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "photo.png"
            fp.write_bytes(b"png")
            seen_calls: list[tuple[str, dict]] = []

            def handler(method, params):
                seen_calls.append((method, params))
                if method == "Runtime.evaluate":
                    return {"result": {"subtype": "node", "objectId": "shadow-7"}}
                if method == "DOM.requestNode":
                    return {"nodeId": 0}
                if method == "Runtime.callFunctionOn":
                    return {"result": {"value": {"count": 1, "files": ["photo.png"], "label": "avatar"}}}
                return {}

            ws = _FakeWebSocket(handler)
            with mock.patch.object(cdp.websockets, "connect", return_value=ws):
                res = asyncio.run(cdp._cdp_upload_file_session("ws://127.0.0.1:9222/x", str(fp), "find()"))

            self.assertTrue(res["ok"])
            set_params = dict(seen_calls)["DOM.setFileInputFiles"]
            self.assertEqual(set_params, {"files": [str(fp)], "objectId": "shadow-7"})

    def test_cdp_upload_session_returns_ambiguous_metadata(self):
        def handler(method, params):
            if method == "Runtime.evaluate":
                return {"result": {"type": "object", "objectId": "meta-1"}}
            if method == "Runtime.callFunctionOn":
                return {
                    "result": {
                        "value": {
                            "ok": False,
                            "ambiguous": True,
                            "error": "Multiple file inputs found.",
                            "available_file_inputs": [{"id": 1, "label": "Avatar"}, {"id": 2, "label": "Resume"}],
                        }
                    }
                }
            return {}

        ws = _FakeWebSocket(handler)
        with mock.patch.object(cdp.websockets, "connect", return_value=ws):
            res = asyncio.run(cdp._cdp_upload_file_session("ws://127.0.0.1:9222/x", "C:/tmp/resume.pdf", "find()"))

        self.assertFalse(res["ok"])
        self.assertTrue(res["ambiguous"])
        self.assertEqual(len(res["available_file_inputs"]), 2)

    def test_cdp_upload_session_detects_unattached_file(self):
        def handler(method, params):
            if method == "Runtime.evaluate":
                return {"result": {"subtype": "node", "objectId": "obj-2"}}
            if method == "DOM.requestNode":
                return {"nodeId": 9}
            if method == "Runtime.callFunctionOn":
                return {"result": {"value": {"count": 0, "files": [], "label": "Upload"}}}
            return {}

        ws = _FakeWebSocket(handler)
        with mock.patch.object(cdp.websockets, "connect", return_value=ws):
            res = asyncio.run(cdp._cdp_upload_file_session("ws://127.0.0.1:9222/x", "C:/tmp/resume.pdf", "find()"))

        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])


class TestDialogWaitAndFacade(unittest.TestCase):
    def test_wait_and_submit_dialog_polls_until_open(self):
        seq = iter([100, 100, 200])
        with mock.patch.object(file_dlg.user32, "GetForegroundWindow", side_effect=lambda: next(seq)), \
             mock.patch.object(file_dlg, "_is_file_open_dialog", side_effect=lambda h: h == 200), \
             mock.patch.object(file_dlg, "_submit_file_in_open_dialog", return_value={"ok": True, "via": "file_dialog_direct"}) as sub:
            res = file_dlg.wait_and_submit_file_open_dialog("C:/tmp/a.pdf", timeout=1.0)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dialog_opened"])
        sub.assert_called_once_with(200, "C:/tmp/a.pdf")

    def test_wait_and_submit_dialog_times_out_cleanly(self):
        with mock.patch.object(file_dlg.user32, "GetForegroundWindow", return_value=100), \
             mock.patch.object(file_dlg, "_is_file_open_dialog", return_value=False):
            res = file_dlg.wait_and_submit_file_open_dialog("C:/tmp/a.pdf", timeout=0.06)
        self.assertFalse(res["ok"])
        self.assertFalse(res["dialog_opened"])

    def test_facade_upload_routes_cdp_or_extension(self):
        ext = mock.Mock(spec=ext_mod.ExtensionBridge)
        raw_cdp = mock.Mock()
        raw_cdp.DEFAULT_PORT = 9222
        raw_cdp.CDP_TOOLS = []
        facade = ext_mod.WebDomFacade(ext, raw_cdp)

        ext.is_connected.return_value = False
        raw_cdp.is_connected.return_value = True
        raw_cdp.upload_file.return_value = {"ok": True, "via": "cdp_direct"}
        r1 = facade.upload_file("C:/tmp/doc.pdf", target="resume", index=1)
        self.assertEqual(r1["via"], "cdp_direct")
        raw_cdp.upload_file.assert_called_once_with("C:/tmp/doc.pdf", target="resume", index=1, port=9222)

        ext.is_connected.return_value = True
        ext.click_file_input.return_value = {"ok": True, "via": "extension"}
        r2 = facade.upload_file("C:/tmp/doc.pdf", target="resume", index=2)
        self.assertEqual(r2["via"], "extension")
        ext.click_file_input.assert_called_once_with(target="resume", index=2, file_ext=".pdf")


class TestDesktopUploadWebFile(unittest.TestCase):
    def test_tool_and_prompt_wiring(self):
        names = {t["name"] for t in file_index.FILE_TOOLS}
        self.assertIn("upload_file", names)
        all_names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        self.assertIn("upload_file", all_names)
        self.assertIn("upload_file", dj.PLANNER_PROMPT)
        self.assertIn("upload_file", dj.SYSTEM_INSTRUCTION)

    def test_blocks_sensitive_and_outside_allowlist(self):
        with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(None, "Access blocked: '.env' is treated as a sensitive/private file.")), \
             mock.patch.object(dj._cdp_raw, "upload_file") as cdp_up:
            res, img = dj._upload_web_file(str(pathlib.Path("C:/Users/demo/Documents/.env")))
        self.assertFalse(res["ok"])
        self.assertIn("Access blocked", res["error"])
        self.assertIsNone(img)
        cdp_up.assert_not_called()

    def test_refuses_ambiguous_filename_query(self):
        with mock.patch.object(dj.file_index.INDEX, "search", return_value={
            "ok": True,
            "ambiguous": True,
            "matches": [{"path": "C:/Docs/resume_a.pdf"}, {"path": "C:/Docs/resume_b.pdf"}],
        }):
            res, _ = dj._upload_web_file("resume")
        self.assertFalse(res["ok"])
        self.assertTrue(res["ambiguous"])
        self.assertEqual(len(res["matches"]), 2)

    def test_submits_immediately_if_dialog_already_open(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "report.pdf"
            fp.write_bytes(b"pdf")
            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj.file_dlg.user32, "GetForegroundWindow", return_value=777), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=True), \
                 mock.patch.object(dj, "_submit_file_in_open_dialog", return_value={"ok": True, "via": "file_dialog_direct"}) as sub, \
                 mock.patch.object(dj, "_verify_after_action", side_effect=lambda d, delay=0: (d, "img")):
                res, img = dj._upload_web_file(str(fp))
        self.assertTrue(res["ok"])
        self.assertTrue(res["dialog_opened"])
        self.assertEqual(img, "img")
        sub.assert_called_once_with(777, fp)

    def test_prefers_cdp_when_foreground_even_if_extension_connected(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "cv.pdf"
            fp.write_bytes(b"pdf")
            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=False), \
                 mock.patch.object(dj, "_active_window_title", return_value="Upload - Google Chrome"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=111), \
                 mock.patch.object(dj._cdp_raw, "is_foreground_cdp", return_value=True), \
                 mock.patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
                 mock.patch.object(dj.EXT_BRIDGE, "click_file_input") as ext_click, \
                 mock.patch.object(dj._cdp_raw, "upload_file", return_value={"ok": True, "via": "cdp_direct"}) as cdp_up, \
                 mock.patch.object(dj, "_verify_after_action", side_effect=lambda d, delay=0: (d, "img")):
                res, _ = dj._upload_web_file(str(fp), target="Upload CV")
        self.assertTrue(res["ok"])
        self.assertEqual(res["via"], "cdp_direct")
        cdp_up.assert_called_once_with(str(fp), target="Upload CV", index=None)
        ext_click.assert_not_called()

    def test_cdp_ambiguous_stops_without_uia_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "cv.pdf"
            fp.write_bytes(b"pdf")
            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=False), \
                 mock.patch.object(dj, "_active_window_title", return_value="GitHub - Google Chrome"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=111), \
                 mock.patch.object(dj._cdp_raw, "is_foreground_cdp", return_value=True), \
                 mock.patch.object(dj._cdp_raw, "upload_file", return_value={"ok": False, "ambiguous": True, "available_file_inputs": [{"id": 1}, {"id": 2}]}), \
                 mock.patch.object(dj, "_dispatch_tool") as dt:
                res, _ = dj._upload_web_file(str(fp))
        self.assertFalse(res["ok"])
        self.assertTrue(res["ambiguous"])
        dt.assert_not_called()

    def test_extension_real_click_fallback_when_programmatic_click_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "cv.pdf"
            fp.write_bytes(b"pdf")
            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=False), \
                 mock.patch.object(dj, "_active_window_title", return_value="Apply - Google Chrome"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=222), \
                 mock.patch.object(dj._cdp_raw, "is_foreground_cdp", return_value=False), \
                 mock.patch.object(dj._cdp_raw, "is_connected", return_value=False), \
                 mock.patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
                 mock.patch.object(dj.EXT_BRIDGE, "click_file_input", return_value={
                     "ok": True,
                     "clicked": "Upload Resume",
                     "is_visible": True,
                     "x": 200,
                     "y": 300,
                     "inner_w": 1200,
                     "inner_h": 800,
                     "dpr": 1.0,
                 }), \
                 mock.patch.object(dj, "wait_and_submit_file_open_dialog", side_effect=[
                     {"ok": False, "dialog_opened": False},
                     {"ok": True, "dialog_opened": True, "via": "file_dialog_direct"},
                 ]) as wait_dlg, \
                 mock.patch.object(dj, "_client_area_screen_xy", return_value=(250, 410)), \
                 mock.patch.object(dj.pyautogui, "click") as pg_click, \
                 mock.patch.object(dj, "_verify_after_action", side_effect=lambda d, delay=0: (d, "img")):
                res, _ = dj._upload_web_file(str(fp), target="Upload Resume")
        self.assertTrue(res["ok"])
        self.assertTrue(res["real_click_fallback"])
        pg_click.assert_called_once_with(250, 410)
        self.assertEqual(wait_dlg.call_count, 2)

    def test_uia_fallback_handles_non_cdp_browser(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "cv.pdf"
            fp.write_bytes(b"pdf")
            def fake_dispatch(name, args):
                if name == "list_ui_elements":
                    return {"elements": [{"type": "Button", "name": "Choose File"}, {"type": "Button", "name": "Cancel"}]}, None
                if name == "click_ui_element":
                    return {"ok": True, "clicked": args["name"]}, None
                return {"ok": False}, None

            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=False), \
                 mock.patch.object(dj, "_active_window_title", return_value="Apply - Microsoft Edge"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=333), \
                 mock.patch.object(dj._cdp_raw, "is_foreground_cdp", return_value=False), \
                 mock.patch.object(dj.EXT_BRIDGE, "is_connected", return_value=False), \
                 mock.patch.object(dj, "_dispatch_tool", side_effect=fake_dispatch), \
                 mock.patch.object(dj, "wait_and_submit_file_open_dialog", return_value={"ok": True, "dialog_opened": True, "via": "file_dialog_direct"}), \
                 mock.patch.object(dj, "_verify_after_action", side_effect=lambda d, delay=0: (d, "img")):
                res, _ = dj._upload_web_file(str(fp))
        self.assertTrue(res["ok"])
        self.assertEqual(res["trigger"], "Choose File")

    def test_uia_fallback_returns_ambiguous_when_multiple_upload_buttons(self):
        with tempfile.TemporaryDirectory() as td:
            fp = pathlib.Path(td) / "cv.pdf"
            fp.write_bytes(b"pdf")
            with mock.patch.object(dj.file_index.INDEX, "validate_path", return_value=(fp, "")), \
                 mock.patch.object(dj, "_is_file_open_dialog", return_value=False), \
                 mock.patch.object(dj, "_active_window_title", return_value="Form - Mozilla Firefox"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=444), \
                 mock.patch.object(dj._cdp_raw, "is_foreground_cdp", return_value=False), \
                 mock.patch.object(dj.EXT_BRIDGE, "is_connected", return_value=False), \
                 mock.patch.object(dj, "_dispatch_tool", return_value=({"elements": [
                     {"type": "Button", "name": "Upload Resume"},
                     {"type": "Button", "name": "Upload Cover Letter"},
                 ]}, None)):
                res, _ = dj._upload_web_file(str(fp))
        self.assertFalse(res["ok"])
        self.assertTrue(res["ambiguous"])
        self.assertEqual(len(res["candidates"]), 2)


if __name__ == "__main__":
    unittest.main()
