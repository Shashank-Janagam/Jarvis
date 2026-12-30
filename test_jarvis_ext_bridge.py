"""Unit tests for the localhost-only standard Chrome extension bridge and WebDomFacade."""
import asyncio
import json
import unittest
from unittest.mock import Mock

import websockets

import jarvis_cdp as cdp
import jarvis_ext_bridge as ext


class ExtensionBridgeTests(unittest.TestCase):
    def test_origin_enforcement_and_roundtrip_command(self):
        bridge = ext.ExtensionBridge(port=19223)
        self.assertTrue(bridge.start())
        try:
            async def run_client():
                # Non-extension web page origin must be rejected!
                with self.assertRaises(Exception):
                    async with websockets.connect(
                        "ws://127.0.0.1:19223",
                        origin="https://evil.example",
                    ) as bad_ws:
                        await bad_ws.recv()

                # Valid chrome-extension:// origin connects and answers commands.
                async with websockets.connect(
                    "ws://127.0.0.1:19223",
                    origin="chrome-extension://abcdefghijklmnop",
                ) as ws:
                    await ws.send(json.dumps({"type": "hello", "version": "1.0.0", "enabled": True}))
                    await asyncio.sleep(0.08)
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


if __name__ == "__main__":
    unittest.main()
