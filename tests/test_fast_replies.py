"""Unit tests for low-latency Gemini Live setup, fallback, and fast caption reveal."""

from __future__ import annotations

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_caption as jc
import overlay


class _FakeWS:
    def __init__(self, script):
        self._script = script
        self.sent = []
        self._recv_queue: asyncio.Queue[str] = asyncio.Queue()
        self.closed = False

    async def send(self, raw: str):
        payload = json.loads(raw)
        self.sent.append(payload)
        if "setup" in payload:
            reply = self._script(payload["setup"], len(self.sent))
            if isinstance(reply, Exception):
                raise reply
            await self._recv_queue.put(json.dumps(reply))

    async def recv(self) -> str:
        return await self._recv_queue.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        dj.APP_EXIT.set()
        raise StopAsyncIteration

    async def close(self):
        self.closed = True


class FastReplyTests(unittest.IsolatedAsyncioTestCase):
    async def _run_setup_test(self, model: str, script):
        ws = _FakeWS(script)
        connect_calls = []

        @asynccontextmanager
        async def fake_connect(url, **kwargs):
            connect_calls.append(url)
            yield ws

        dj.APP_EXIT.clear()
        with patch.object(dj, "load_gemini_keys", return_value=["fake-key"]), \
             patch.object(dj.websockets, "connect", side_effect=fake_connect), \
             patch.object(dj.sd, "RawInputStream"), \
             patch.object(dj, "AudioPlayer"), \
             patch.object(dj, "_offline_net_reachable", return_value=True), \
             patch.dict(dj.os.environ, {"GEMINI_LIVE_THINKING_LEVEL": "minimal"}, clear=False):
            await asyncio.wait_for(dj.main(live_screen=False, model=model), timeout=5.0)
        dj.APP_EXIT.clear()
        return ws, connect_calls

    async def test_gemini4_sends_minimal_thinking_level(self):
        ws, calls = await self._run_setup_test(
            "gemini-4-live", lambda setup, n: {"setupComplete": {}}
        )
        self.assertEqual(len(calls), 1)
        setup = ws.sent[0]["setup"]
        self.assertEqual(setup["generationConfig"]["thinkingConfig"], {"thinkingLevel": "minimal"})

    async def test_gemini25_sends_zero_thinking_budget(self):
        ws, _ = await self._run_setup_test(
            "gemini-2.5-flash-native-audio-preview", lambda setup, n: {"setupComplete": {}}
        )
        self.assertEqual(ws.sent[0]["setup"]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})

    async def test_rejecting_thinking_config_retries_immediately_without_it(self):
        def script(setup, n):
            if "thinkingConfig" in setup.get("generationConfig", {}):
                return RuntimeError("Unknown name 'thinkingConfig'")
            return {"setupComplete": {}}

        ws, calls = await self._run_setup_test("gemini-4-live", script)
        self.assertEqual(len(calls), 2)
        self.assertIn("thinkingConfig", ws.sent[0]["setup"]["generationConfig"])
        self.assertNotIn("thinkingConfig", ws.sent[1]["setup"]["generationConfig"])

    async def test_rejecting_fast_vad_drops_realtime_input_config_on_retry(self):
        def script(setup, n):
            if "realtimeInputConfig" in setup:
                return RuntimeError("Unknown field realtimeInputConfig")
            return {"setupComplete": {}}

        ws, calls = await self._run_setup_test("gemini-4-live", script)
        self.assertEqual(len(calls), 2)
        self.assertIn("realtimeInputConfig", ws.sent[0]["setup"])
        self.assertNotIn("realtimeInputConfig", ws.sent[1]["setup"])

    def test_caption_layout_deadline_is_tight(self):
        with patch.object(jc.ImageGrab, "grab", side_effect=OSError("skip")):
            layout = jc.ReplyLayout(jc.Anchor(100, 100, (0, 0, 800, 600)))
        self.assertLessEqual(layout.deadline - __import__("time").monotonic(), 0.08)

    def test_overlay_tick_uses_smooth_fast_caption_reveal(self):
        import inspect
        src = inspect.getsource(overlay.Overlay.tick)
        self.assertIn("min_vel = 1150.0 if self._cap_done else 900.0", src)
        self.assertIn("min(4800.0, max(min_vel, gap * 16.0))", src)
        self.assertIn("self._cap_reveal_vel = min_vel", src)


if __name__ == "__main__":
    unittest.main()
