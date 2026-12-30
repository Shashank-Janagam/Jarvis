"""Unit tests for the localhost-only standard Chrome extension bridge and WebDomFacade."""
import asyncio
import json
import unittest
from unittest.mock import Mock

import websockets

import jarvis_cdp as cdp
import jarvis_ext_bridge as ext


class ExtensionBridgeTests(unittest.TestCase):
    def test_origin_and_token_enforcement_and_roundtrip_command(self):
        tok = "test-pairing-token-1234567890"
        bridge = ext.ExtensionBridge(port=19223, token=tok)
        self.assertTrue(bridge.start())
        try:
            async def run_client():
                # 1. Non-extension web page origin must be rejected.
                with self.assertRaises(Exception):
                    async with websockets.connect(
                        "ws://127.0.0.1:19223",
                        origin="https://evil.example",
                    ) as bad_ws:
                        await bad_ws.recv()

                # 2. Empty/missing Origin must also be rejected (prevents local process hijacking).
                with self.assertRaises(Exception):
                    async with websockets.connect(
                        "ws://127.0.0.1:19223",
                        origin=None,
                    ) as no_origin_ws:
                        await no_origin_ws.recv()

                # 3. Valid chrome-extension:// origin with wrong token must be rejected.
                with self.assertRaises(Exception):
                    async with websockets.connect(
                        "ws://127.0.0.1:19223",
                        origin="chrome-extension://abcdefghijklmnop",
                    ) as bad_tok_ws:
                        await bad_tok_ws.send(json.dumps({"type": "hello", "version": "1.0.0", "enabled": True, "token": "wrong"}))
                        await bad_tok_ws.recv()

                # 4. Valid chrome-extension:// origin + valid token connects and answers commands.
                async with websockets.connect(
                    "ws://127.0.0.1:19223",
                    origin="chrome-extension://abcdefghijklmnop",
                ) as ws:
                    await ws.send(json.dumps({"type": "hello", "version": "1.0.0", "enabled": True, "token": tok}))
                    await asyncio.sleep(0.08)
                    self.assertTrue(bridge.is_connected())

                    # 5. Unauthorized socket must NOT kick/disconnect the active authenticated extension.
                    with self.assertRaises(Exception):
                        async with websockets.connect(
                            "ws://127.0.0.1:19223",
                            origin="chrome-extension://evilotherext",
                        ) as rogue_ws:
                            await rogue_ws.send(json.dumps({"type": "hello", "version": "1.0.0", "enabled": True, "token": "bad"}))
                            await rogue_ws.recv()
                    self.assertTrue(bridge.is_connected())

                    async def respond():
                        raw = await ws.recv()
                        msg = json.loads(raw)
                        self.assertEqual(msg["cmd"], "select")
                        self.assertEqual(msg["params"]["option_text"], "State Bank of India")
                        await ws.send(json.dumps({
                            "id": msg["id"],
                            "result": {"ok": True, "selected": "State Bank of India"},
                        }))

                    t = asyncio.create_task(respond())
                    res = await asyncio.to_thread(bridge.select_option, "", "State Bank of India")
                    await t
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["selected"], "State Bank of India")
                    self.assertEqual(res["via"], "extension")

                    # Pause toggle disables commands cleanly.
                    await ws.send(json.dumps({"type": "state", "enabled": False}))
                    await asyncio.sleep(0.05)
                    self.assertFalse(bridge.is_connected())

            asyncio.run(run_client())
        finally:
            bridge.stop()

    def test_facade_prefers_extension_over_cdp(self):
        fake_ext = Mock()
        fake_ext.is_connected.return_value = True
        fake_ext.click.return_value = {"ok": True, "via": "extension"}
        fake_cdp = Mock(DEFAULT_PORT=9222, CDP_TOOLS=[])
        facade = ext.WebDomFacade(fake_ext, fake_cdp)
        res = facade.click("Add to Cart")
        self.assertEqual(res["via"], "extension")
        fake_ext.click.assert_called_once()
        fake_cdp.click.assert_not_called()

        fake_ext.is_connected.return_value = False
        fake_cdp.click.return_value = {"ok": True, "via": "cdp"}
        res2 = facade.click("Add to Cart")
        self.assertEqual(res2["via"], "cdp")
        fake_cdp.click.assert_called_once()

    def test_bridge_blocks_non_http_navigate(self):
        bridge = ext.ExtensionBridge(port=19224)
        self.assertFalse(bridge.navigate("file:///C:/Windows/win.ini")["ok"])
        self.assertFalse(bridge.navigate("javascript:alert(1)")["ok"])

    def test_focus_existing_app_and_tab_never_duplicates(self):
        from unittest.mock import patch
        import desktop_jarvis as dj

        # Extension open_browser focuses an already-open tab instead of calling navigate().
        bridge = ext.ExtensionBridge(port=19225, token="tok-1234567890123456")
        with patch.object(bridge, "focus_tab", return_value={"ok": True, "focused_existing": True, "switched_to": "YouTube"}) as m_foc, \
             patch.object(bridge, "navigate", side_effect=AssertionError("Should not navigate/open duplicate")):
            res = bridge.open_browser("https://www.youtube.com")
        self.assertTrue(res["focused_existing"])
        m_foc.assert_called_once_with(url="https://www.youtube.com")

        # open_app('whatsapp') focuses existing desktop window BEFORE calling cdp.navigate()!
        wa_win = Mock(title="WhatsApp", _hWnd=111)
        with patch.object(dj, "_screen_thumb", return_value=None), \
             patch.object(dj, "_find_desktop_app_window", return_value=wa_win), \
             patch.object(dj, "_activate_window") as m_act, \
             patch.object(dj, "_verify_after_action", side_effect=lambda r, **kw: (r, None)), \
             patch.object(dj.cdp, "is_connected", return_value=True), \
             patch.object(dj.cdp, "navigate", side_effect=AssertionError("Should focus desktop WhatsApp, not open web tab")):
            r_wa, _ = dj.run_tool("open_app", {"name": "whatsapp"})
        self.assertTrue(r_wa["ok"])
        self.assertEqual(r_wa["source"], "desktop_app")
        m_act.assert_called_once_with(wa_win)

        # open_app('youtube') focuses existing Chrome tab via focus_tab() instead of calling cdp.navigate()!
        ch_win = Mock(title="YouTube - Google Chrome", _hWnd=222)
        with patch.object(dj, "_screen_thumb", return_value=None), \
             patch.object(dj, "_find_desktop_app_window", return_value=None), \
             patch.object(dj, "_find_app_window", return_value=ch_win), \
             patch.object(dj, "_activate_window") as m_act, \
             patch.object(dj, "_wait_for_active_ui_ready"), \
             patch.object(dj, "_verify_after_action", side_effect=lambda r, **kw: (r, None)), \
             patch.object(dj.cdp, "is_connected", return_value=True), \
             patch.object(dj.cdp, "focus_tab", return_value={"ok": True, "focused_existing": True, "switched_to": "YouTube", "url": "https://www.youtube.com/watch?v=1", "via": "extension"}) as m_ft, \
             patch.object(dj.cdp, "navigate", side_effect=AssertionError("Should not create/overwrite tab")):
            r_yt, _ = dj.run_tool("open_app", {"name": "youtube"})
        self.assertTrue(r_yt["ok"])
        self.assertTrue(r_yt["focused_existing"])
        self.assertEqual(r_yt["source"], "browser_tab")
        m_ft.assert_called_once()
        m_act.assert_called_once_with(ch_win)


if __name__ == "__main__":
    unittest.main()
