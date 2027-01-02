"""Exercise the real session loop using a local transport and simulated desktop."""
import asyncio
import contextlib
import io
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

import desktop_jarvis as j


class Session:
    def __init__(self):
        self.messages = []
        self.start = threading.Event()
        self.release = threading.Event()
        self.response = asyncio.Event()
        self.frames = []
        self.finished = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def recv(self):
        return '{"setupComplete":{}}'

    def __aiter__(self):
        return self.calls()

    async def calls(self):
        yield json.dumps({"toolCall":{"functionCalls":[
            {"id":"1", "name":"execute_goal", "args":{"goal":"test"}}
        ]}})
        await self.finished.wait()

    async def send(self, raw):
        packet = json.loads(raw)
        video = packet.get("realtimeInput", {}).get("video", {})
        if video:
            data = video["data"]
            self.messages.append(data)
            if data == "live" and self.start.is_set() and not self.release.is_set():
                self.frames.append(time.monotonic())
        if "toolResponse" in packet:
            self.messages.append("response")
            self.response.set()

    def tool(self, name, args):
        self.start.set()
        self.release.wait(8)
        return {"ok":True}, "verification"


class Streaming(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ws = Session()
        self.capture = Mock(return_value="live")
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.multiple(j, _get_start_apps=Mock(), load_gemini_keys=lambda:["test"],
            AudioPlayer=Mock(), _OCR_READY=True, _stop_ocr_worker=Mock(),
            run_tool=self.ws.tool, capture_screen_jpeg_b64=self.capture))
        self.mic = stack.enter_context(patch.object(j.sd,"RawInputStream"))
        self.asr = stack.enter_context(patch("jarvis_speech.Recognizer")).return_value
        self.asr.feed.return_value = None
        stack.enter_context(patch.object(j.websockets,"connect",return_value=self.ws))
        stack.enter_context(patch.object(j.asyncio,"open_connection",side_effect=OSError()))
        self.addCleanup(j.APP_EXIT.clear)

    async def run_session(self, live, scenario):
        task = asyncio.create_task(j.main(live_screen=live,fps=0.5))
        try:
            self.assertTrue(await asyncio.to_thread(self.ws.start.wait,2))
            await asyncio.wait_for(scenario(),6.5)
        finally:
            self.ws.release.set()
            j.APP_EXIT.set()
            self.ws.finished.set()
            await asyncio.wait_for(task,2)

    async def test_slow_tool_streams_every_two_seconds(self):
        async def scenario():
            while len(self.ws.frames)<2:
                await asyncio.sleep(.03)
            self.assertAlmostEqual(self.ws.frames[1]-self.ws.frames[0],2,delta=.25)
            self.ws.release.set()
            await self.ws.response.wait()
            self.assertEqual(self.ws.messages[-2:],["verification","response"])
        await self.run_session(True,scenario)

    async def test_superseded_frame_is_dropped(self):
        capturing = threading.Event()
        def grab(*args):
            if capturing.is_set():
                return "live"
            capturing.set()
            unblock.wait(4)
            return "stale"
        unblock = threading.Event()
        self.capture.side_effect = grab
        async def scenario():
            self.assertTrue(await asyncio.to_thread(capturing.wait,2))
            self.ws.release.set()
            await self.ws.response.wait()
            unblock.set()
            while "live" not in self.ws.messages:
                await asyncio.sleep(.02)
            self.assertEqual(self.ws.messages,["verification","response","live"])
        await self.run_session(True,scenario)

    async def test_on_demand_only(self):
        async def scenario():
            await asyncio.sleep(.1)
            self.ws.release.set()
            await self.ws.response.wait()
            self.capture.assert_not_called()
            self.assertEqual(self.ws.messages,["verification","response"])
        await self.run_session(False,scenario)

    async def speech_session(self, fragments, *, refocus=False, tool=False):
        self.foreground = 41
        window = Mock(_hWnd=42)
        def activate(win):
            self.foreground = win._hWnd
        self.activate = Mock(side_effect=activate)
        self.ws.release.set()
        self.ws.tool_result = Mock(return_value=({"ok": True}, None))
        async def calls():
            self.ws.start.set()
            for fragment in fragments:
                yield json.dumps({"serverContent": {"inputTranscription":{"text":fragment}}})
            await asyncio.sleep(.25)
            self.before_end = self.foreground
            if refocus:
                self.foreground = 41
            if tool:
                yield json.dumps({"toolCall":{"functionCalls":[
                    {"id":"2","name":"open_app","args":{"name":"google chrome"}}
                ]}})
                await self.ws.response.wait()
            yield json.dumps({"serverContent":{"turnComplete":True}})
            done.set()
            await self.ws.finished.wait()
        done = asyncio.Event()
        self.ws.calls = calls
        with patch.multiple(j, _uia_fg_hwnd=lambda:self.foreground,
                _matching_windows=lambda name:[window],
                _window_class_and_exe=lambda hwnd:("Chrome_WidgetWin_1","chrome.exe"),
                _desktop_idle_for_focus=lambda:True, _activate_window=self.activate,
                run_tool=self.ws.tool_result, _PREFERRED_BROWSER=""), patch.object(j.nav.PREP,"start"):
            await self.run_session(False,done.wait)

    async def test_focus_before_speech_end_and_skip_duplicate_open(self):
        await self.speech_session(["Open", " Chro", "me", " and", " find"],tool=True)
        self.assertEqual(self.before_end,42)
        self.activate.assert_called_once()
        self.ws.tool_result.assert_not_called()

    async def test_expanding_speech_and_lost_focus(self):
        await self.speech_session(["Switch to", "Switch to Chrome", "Switch to Chrome then"],
                                  refocus=True,tool=True)
        self.assertEqual(self.before_end,42)
        self.ws.tool_result.assert_called_once_with("open_app",{"name":"google chrome"})

    async def test_correction_before_focus(self):
        await self.speech_session(["Open Chrome and", " actually wait"])
        self.activate.assert_not_called()

    async def test_bare_known_app_triggers_after_debounce(self):
        await self.speech_session(["Open", " Chrome"])
        self.assertEqual(self.before_end, 42)
        self.activate.assert_called_once()

    async def test_bare_extended_command_cancels(self):
        await self.speech_session(["Open", " Chrome", " settings"])
        self.activate.assert_not_called()

    async def test_bare_midword_connector_does_not_cancel(self):
        await self.speech_session(["Open", " Chrome", " an"])
        self.assertEqual(self.before_end, 42)
        self.activate.assert_called_once()

    async def test_setup_sends_fast_vad_config(self):
        sent = []
        orig_send = self.ws.send
        async def capture_send(raw):
            sent.append(json.loads(raw))
            return await orig_send(raw)
        self.ws.send = capture_send
        await self.speech_session(["Open", " Chrome"])
        setup = next((m["setup"] for m in sent if "setup" in m), None)
        self.assertIsNotNone(setup)
        vad = setup["realtimeInputConfig"]["automaticActivityDetection"]
        self.assertEqual(vad["endOfSpeechSensitivity"], "END_SENSITIVITY_HIGH")
        self.assertLessEqual(vad["silenceDurationMs"], 400)

    async def test_bare_shell_name_blocked(self):
        await self.speech_session(["Open", " powershell"])
        self.activate.assert_not_called()

    async def test_bare_unknown_app_blocked(self):
        await self.speech_session(["Open", " unknown"])
        self.activate.assert_not_called()


    async def test_local_action_survives_more_speech_and_late_cloud_text(self):
        # Use the actual mic callback, decode queue and websocket loop. Withhold
        # cloud text until after local focus, then request the same app again.
        started = threading.Event()
        more_words = threading.Event()
        activated = threading.Event()
        done = asyncio.Event()
        self.asr.feed.side_effect = lambda chunk: chunk.decode() if chunk else None
        self.foreground = 41

        def focus(app, original, stop, launch):
            started.set()
            if not more_words.wait(2) or stop.is_set() or not launch or app != "paint":
                return 0
            self.foreground = 42
            activated.set()
            return 42

        async def calls():
            self.ws.start.set()
            send = self.mic.call_args.kwargs["callback"]
            send(b"open paint and", 7, None, None)
            await asyncio.to_thread(started.wait, 2)
            send(b"open paint and draw a", 11, None, None)
            await asyncio.sleep(.12)
            more_words.set()
            await asyncio.to_thread(activated.wait, 1)
            await asyncio.sleep(.05)
            yield json.dumps({"serverContent":{"inputTranscription":{"text":"Open Paint and draw a cat"}}})
            yield json.dumps({"toolCall":{"functionCalls":[
                {"id":"late", "name":"open_app", "args":{"name":"paint"}}
            ]}})
            await self.ws.response.wait()
            done.set()
            await self.ws.finished.wait()

        self.ws.calls = calls
        self.ws.release.set()
        action = Mock(side_effect=focus)
        tool = Mock(return_value=({"ok":True}, None))
        with patch.multiple(j, _early_focus=action, _uia_fg_hwnd=lambda:self.foreground,
                            run_tool=tool), patch.object(j.nav.PREP,"start"):
            j.AudioPlayer.return_value.is_speaking.return_value = False
            await self.run_session(False, done.wait)
        self.assertTrue(activated.is_set())
        action.assert_called_once()
        tool.assert_not_called()
        self.assertEqual(self.asr.feed.call_count, 2)

    async def test_mute_clears_pending_local_audio(self):
        stream = j.LocalSpeech()
        stream.push(b"speech", False)
        stream.push(b"muted", True)
        stream.push(b"muted", True)
        self.assertIsNone(stream.queue.get_nowait())
        self.assertTrue(stream.queue.empty())

class SpeechPrefix(unittest.TestCase):
    def test_local_name_variants(self):
        self.assertEqual(j._early_app(["open what's app and"]), "whatsapp")
        self.assertEqual(j._early_app(["could you please open what's up and"]), "whatsapp")
        self.assertEqual(j._early_app(["open note pad and type"]), "notepad")
        self.assertEqual(j._early_app(["launch google chrome search"]), "google chrome")

    def test_only_known_apps_can_launch(self):
        with patch.object(j.subprocess, "Popen") as launch, patch.object(j.os, "startfile", create=True) as startfile:
            for app in ("powershell", "cmd", "terminal", "command prompt", "windows terminal", "unknown", "https://example.org"):
                self.assertFalse(j._early_launch(app, 41, threading.Event()), app)
            launch.assert_not_called()
            startfile.assert_not_called()

    def test_expanded_early_launch_apps(self):
        with patch.object(j.subprocess, "Popen") as launch,              patch.object(j.os, "startfile", create=True) as startfile,              patch.object(j, "_early_candidates", return_value=[]),              patch.object(j, "_find_start_app", return_value=("Visual Studio Code", "Microsoft.VisualStudioCode")) as find_app,              patch.object(j.time, "monotonic", side_effect=[0, 2] * 7):
            for app in ("netflix", "prime video", "chatgpt", "discord", "vscode", "task manager"):
                j._early_launch(app, 41, threading.Event())
            j._early_launch("settings", 41, threading.Event())
        self.assertEqual(launch.call_count, 6)
        find_app.assert_called_once_with("visual studio code", strict_exact=True, native_only=True)
        startfile.assert_called_once_with("ms-settings:")
        for bad_bare in ("open powershell", "open cmd", "open terminal", "open command prompt", "open windows terminal"):
            self.assertEqual(j._early_app_match([bad_bare]), ("", False), bad_bare)
        self.assertEqual(j._early_app_match(["open settings"]), ("settings", True))
        self.assertEqual(j._early_app_match(["open task manager"]), ("task manager", True))
        self.assertEqual(j._early_app_match(["open vs code"]), ("vs code", True))
        self.assertEqual(j._early_app_match(["open you tube"]), ("youtube", True))
        self.assertEqual(j._early_app_match(["open you tube and search"]), ("youtube", False))
        self.assertEqual(j._early_app_match(["open insta gram"]), ("instagram", True))
        self.assertEqual(j._early_app_match(["open swiggy and"]), ("swiggy", False))
        self.assertEqual(j._early_app_match(["open randomsite.example and"]), ("", False))

    def test_early_open_site_only_uses_allowlist(self):
        with patch.object(j.subprocess, "Popen") as popen,              patch.object(j.os, "startfile", create=True) as startfile,              patch.object(j, "_find_desktop_app_window", return_value=None),              patch.object(j.cdp, "is_connected", return_value=False),              patch.object(j, "_find_target_browser_window", return_value=None),              patch.object(j, "_find_browser_exe", return_value=r"C:\chrome.exe"),              patch.object(j, "_uia_fg_hwnd", return_value=41),              patch.object(j, "_desktop_idle_for_focus", return_value=True):
            j._early_open_site("https://evil.example", 41, threading.Event())
            popen.assert_not_called()
            startfile.assert_not_called()
            j._early_open_site("youtube", 41, threading.Event())
            popen.assert_called_once_with([r"C:\chrome.exe", j.ALLOWED_URLS["youtube"]])

    def test_early_launch_pwa_does_not_stall_loop(self):
        with patch.object(j.subprocess, "Popen") as popen,              patch.object(j.time, "sleep") as sleep,              patch.object(j, "_early_candidates", return_value=[]):
            for app in ("netflix", "prime video", "chatgpt"):
                self.assertEqual(j._early_launch(app, 41, threading.Event()), 0)
        self.assertEqual(popen.call_count, 3)
        sleep.assert_not_called()

    def test_planner_falls_back_on_read_timeout(self):
        calls = []
        def fake_post(url, body, timeout=0):
            calls.append((url, timeout))
            if len(calls) == 1:
                raise TimeoutError("The read operation timed out")
            return {"action": "done", "summary": "ok"}
        clean_env = {k: v for k, v in j.os.environ.items() if k not in ("DESKTOP_PLANNER_MODELS", "DESKTOP_PLANNER_FALLBACK_MODEL", "DESKTOP_PLANNER_FALLBACK_MODELS")}
        with patch.dict(j.os.environ, clean_env, clear=True), \
             patch.multiple(j, PLANNER_MODEL="gemini-3.5-flash-lite", PLANNER_FALLBACK_MODEL="gemini-3.8-flash",
                            load_gemini_keys=lambda: ["k1"], report_network_sample=Mock(),
                            _planner_post_json=fake_post):
            res = j._plan_next_step("test goal", "img", {"step": "1/12"}, [])
        self.assertEqual(res["action"], "done")
        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(calls[0][1], 5)
        self.assertIn("gemini-3.5-flash-lite", calls[0][0])
        self.assertIn("gemini-3.8-flash", calls[1][0])

    def test_wait_for_screen_settle_exits_immediately_on_ready_state_or_change(self):
        import numpy as np
        import jarvis_cdp

        base = np.full((36, 64), 255.0, dtype=np.float32)  # blank white loading frame
        loaded = np.arange(36 * 64, dtype=np.float32).reshape(36, 64) % 200.0  # live content
        seq = iter([base, loaded, loaded])

        t0 = j.time.monotonic()
        with patch.object(j, "_screen_thumb_gray", side_effect=lambda: next(seq, loaded)), \
             patch.object(j, "_active_window_title", return_value="Site - Google Chrome"), \
             patch.object(j, "capture_screen_jpeg_b64", return_value="img"), \
             patch.object(jarvis_cdp, "is_foreground_cdp", return_value=True), \
             patch.object(jarvis_cdp, "get_page_ready_state", return_value="complete"):
            res, img = j._wait_for_screen_settle(max_seconds=3.0, require_change_from=base)
        dt = j.time.monotonic() - t0
        self.assertTrue(res["ok"])
        self.assertTrue(res["settled"])
        self.assertTrue(res["changed"])
        self.assertEqual(res["ready_state"], "complete")
        self.assertEqual(img, "img")
        self.assertLess(dt, 0.8)  # Exits immediately instead of blind-sleeping 1.5s–3.0s!

        # Verify jarvis_cdp._wait_ready ignores empty 'interactive' shell and stops on 'complete'.
        cdp_calls = []
        states = iter([
            {"s": "interactive", "n": 5},
            {"s": "complete", "n": 120},
        ])
        def fake_run_cdp(cmds, **kw):
            cdp_calls.append(1)
            return {}, [{"result": {"value": next(states)}}]
        with patch.object(jarvis_cdp, "_run_cdp", side_effect=fake_run_cdp), \
             patch.object(jarvis_cdp.time, "sleep"):
            jarvis_cdp._wait_ready(timeout=2.0)
        self.assertEqual(len(cdp_calls), 2)

    def test_local_instant_commands_and_safety(self):
        self.assertEqual(j._local_instant_command(["volume up"]), ("press_hotkey", {"keys": ["volumeup"], "repeat": 5}, "vol_up"))
        self.assertEqual(j._local_instant_command(["decrease volume"]), ("press_hotkey", {"keys": ["volumedown"], "repeat": 5}, "vol_down"))
        self.assertEqual(j._local_instant_command(["go back"]), ("press_hotkey", {"keys": ["alt", "left"]}, "go_back"))
        self.assertEqual(j._local_instant_command(["reopen tab"]), ("press_hotkey", {"keys": ["ctrl", "shift", "t"]}, "reopen_tab"))
        self.assertEqual(j._local_instant_command(["scroll down"]), ("scroll_screen", {"direction": "vertical", "amount": -240}, "scroll_down"))
        self.assertEqual(j._local_instant_command(["scroll up"]), ("scroll_screen", {"direction": "vertical", "amount": 240}, "scroll_up"))
        for bad in ("don't scroll down", "type volume up", "close window", "delete files", "pause video"):
            self.assertIsNone(j._local_instant_command([bad]), bad)
        self.assertEqual(j._early_app_match(["open book my show"]), ("bookmyshow", True))
        self.assertEqual(j._early_app_match(["open flip cart"]), ("flipkart", True))
        self.assertEqual(j._early_app_match(["open net flicks"]), ("netflix", True))
        self.assertEqual(j._early_app_match(["open blinkit"]), ("blinkit", True))

    def test_mid_goal_steering_merge_and_filter(self):
        j.GOAL_CANCEL.clear()
        j.GOAL_ACTIVE.set()
        try:
            j._clear_goal_steers()
            j.steer_active_goal("mhm")
            j.flush_goal_steer(force=True)
            self.assertEqual(j._drain_goal_steers(), [])
            j.steer_active_goal("Not ")
            j.steer_active_goal("phone ")
            j.steer_active_goal("television.")
            self.assertEqual(j._drain_goal_steers(), ["Not phone television."])
        finally:
            j._clear_goal_steers()
            j.GOAL_ACTIVE.clear()

    def test_execute_goal_replans_on_late_steering(self):
        seen_goals = []
        clicked = []
        def fake_plan(g, img, ctx, hist):
            seen_goals.append((g, ctx.get("user_corrections")))
            if len(seen_goals) == 1:
                j.steer_active_goal("Not phone, television.")
                return {"action": "cdp_click", "args": {"target": "Galaxy Phone"}, "thought": "click phone"}
            return {"action": "done", "summary": "Switched to TV", "evidence": "TV page open"}
        def fake_run(name, args):
            clicked.append((name, args))
            return {"ok": True}, None
        with patch.multiple(j, _plan_next_step=fake_plan, run_tool=fake_run,
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [{"name": "Search", "type": "Edit", "cx": 1, "cy": 1}],
                            _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Amazon",
                            _uia_fg_hwnd=lambda: 10),              patch.object(j.cdp, "is_foreground_cdp", return_value=False),              patch.object(j.nav, "check_final", return_value="TV page open"),              patch.object(j.pyautogui, "getAllTitles", return_value=["Amazon"]):
            res, _ = j.execute_goal_loop("Find Samsung phone on Amazon", max_steps=4)
        self.assertTrue(res["ok"])
        self.assertEqual(clicked, [])  # stale phone click was skipped!
        self.assertIn("Not phone, television.", seen_goals[1][0])
        self.assertEqual(seen_goals[1][1], ["Not phone, television."])

    def test_execute_goal_retries_window_change_without_burning_step_and_sets_error(self):
        state = {"win": "Home - Google Chrome", "calls": 0}
        def fake_plan(*a, **kw):
            state["calls"] += 1
            if state["calls"] == 1:
                state["win"] = "Details - Google Chrome"
                return {"action": "click_tag", "args": {"tag_id": 1}, "thought": "open"}
            return {"action": "done", "summary": "done", "evidence": "ok"}
        with patch.multiple(j, _plan_next_step=fake_plan,
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [],
                            _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: state["win"],
                            _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.nav, "check_final", return_value="ok"), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Details - Google Chrome"]):
            res, _ = j.execute_goal_loop("Open movie", max_steps=1)
        self.assertTrue(res["ok"])
        self.assertEqual(state["calls"], 2)

        with patch.multiple(j, _plan_next_step=lambda *a, **kw: {"action": "wait", "args": {"seconds": 0.25}, "thought": "wait"},
                            _wait_for_screen_settle=lambda **kw: ({"settled": True, "waited": 0.0, "changed": False}, None),
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [],
                            _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Chrome",
                            _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Chrome"]):
            limit_res, _ = j.execute_goal_loop("Loop", max_steps=1)
        self.assertFalse(limit_res["ok"])
        self.assertIn("1 steps", limit_res["error"])
        self.assertIn("NOT complete", limit_res["instruction"])

    def test_execute_goal_cancelled_failed_reason_and_dom_warn_once(self):
        prints = []
        with patch.multiple(j, _plan_next_step=lambda *a, **kw: {"action": "failed", "reason": "cancelled", "summary": "Cancelled."},
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [],
                            _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "BookMyShow - Google Chrome",
                            _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=True), \
             patch.object(j.cdp, "snapshot", return_value={"ok": False, "error": "No tab"}), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["BookMyShow - Google Chrome"]), \
             patch("builtins.print", side_effect=lambda *a, **kw: prints.append(" ".join(map(str, a)))):
            res, _ = j.execute_goal_loop("Book movie", max_steps=2)
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("cancelled"))
        self.assertEqual(sum("[EXT] DOM snapshot unavailable" in p for p in prints), 1)

    def test_overlay_submit_closes_input_bar(self):
        import overlay as ov
        sent = []
        closed = []
        bar = type("Bar", (), {"is_open": lambda s: True, "close": lambda s: closed.append(True)})()
        sess = type("Sess", (), {"send_text": lambda s, t: sent.append(t)})()
        fake = type("App", (), {"closing": False, "session": sess, "worker": type("W", (), {"is_alive": lambda s: True})(), "_input_bar": bar})()
        ov.Overlay._on_user_text_submit(fake, "book tickets for telugu")
        self.assertEqual(sent, ["book tickets for telugu"])
        self.assertEqual(closed, [True])

    def test_check_point_reports_covering_window_and_ignores_action_ring(self):
        from types import SimpleNamespace
        titles = {10: "Chrome", 20: "JarvisActionRing", 30: "Mystery Popup"}
        def fake_text(hwnd, buf, _n):
            buf.value = titles.get(hwnd, "")
            return len(buf.value)
        with patch.object(j.ctypes.windll.user32, "GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(j.ctypes.windll.user32, "GetWindowTextW", side_effect=fake_text), \
             patch.object(j.ctypes.windll.user32, "WindowFromPoint", return_value=20), \
             patch.object(j, "_uia_fg_hwnd", return_value=10), \
             patch.object(j.auto, "ControlFromPoint", return_value=SimpleNamespace(IsEnabled=True, ControlTypeName="ButtonControl", Name="Apply", GetParentControl=lambda: None)):
            j.nav.LOCAL.target = 10
            try:
                self.assertIsNone(j._check_point(50, 50, "Apply"))
            finally:
                j.nav.LOCAL.target = None
        with patch.object(j.ctypes.windll.user32, "GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(j.ctypes.windll.user32, "GetWindowTextW", side_effect=fake_text), \
             patch.object(j.ctypes.windll.user32, "WindowFromPoint", return_value=30), \
             patch.object(j, "_uia_fg_hwnd", return_value=10):
            j.nav.LOCAL.target = 10
            try:
                err = j._check_point(50, 50, "Apply")
            finally:
                j.nav.LOCAL.target = None
        self.assertIn("Mystery Popup", err)

        # When expected itself is Jarvis (right after typing into the pill), clicking Chrome must NOT be blocked!
        titles[40] = "Jarvis"
        with patch.object(j.ctypes.windll.user32, "GetAncestor", side_effect=lambda h, _f: h), \
             patch.object(j.ctypes.windll.user32, "GetWindowTextW", side_effect=fake_text), \
             patch.object(j.ctypes.windll.user32, "WindowFromPoint", return_value=10), \
             patch.object(j, "_uia_fg_hwnd", return_value=40), \
             patch.object(j.auto, "ControlFromPoint", return_value=SimpleNamespace(IsEnabled=True, ControlTypeName="PaneControl", Name="", GetParentControl=lambda: None)):
            j.nav.LOCAL.target = 40
            try:
                self.assertIsNone(j._check_point(50, 50))
            finally:
                j.nav.LOCAL.target = None

    def test_cross_step_timeouts_cool_down_stalled_model(self):
        with j._PLANNER_ROUTE_LOCK:
            j._PLANNER_ROUTE_COOLDOWN.clear()
            j._PLANNER_KEY_LATENCY.clear()
            j._PLANNER_RR_CURSOR = 0
        tried = []
        def fake_post(url, body, timeout=8):
            tried.append(url)
            if "gemini-primary:" in url and ("key=k1" in url or "key=k2" in url):
                raise TimeoutError("Read timed out")
            return {"action": "wait", "thought": "ok"}
        try:
            with patch.dict(j.os.environ, {"DESKTOP_PLANNER_MODELS": "gemini-primary,gemini-fast"}), \
                 patch.object(j, "load_gemini_keys", return_value=["k0", "k1", "k2", "k3"]), \
                 patch.object(j, "_planner_post_json", side_effect=fake_post), \
                 patch.object(j, "report_network_sample"):
                # Call 1: k1 times out, k2 times out -> 2nd distinct key cools entire gemini-primary for 90s
                j._call_planner_json("sys", "img", "p1")
                tried.clear()
                # Call 2: must skip gemini-primary entirely and start on gemini-fast
                j._call_planner_json("sys", "img", "p2")
                # Also verify cross-step cooldown (single key timeout on call A + single key timeout on call B):
                with j._PLANNER_ROUTE_LOCK:
                    j._PLANNER_ROUTE_COOLDOWN.clear()
                    j._PLANNER_KEY_LATENCY.clear()
                    j._PLANNER_RR_CURSOR = 0
                hits = {"n": 0}
                def fake_cross(url, body, timeout=8):
                    tried.append(url)
                    if "gemini-primary:" in url:
                        hits["n"] += 1
                        if hits["n"] in (1, 3):  # Call A's k1 and Call B's k3 (1st hit each!)
                            raise TimeoutError("Read timed out")
                    return {"action": "wait", "thought": "ok"}
                with patch.object(j, "_planner_post_json", side_effect=fake_cross):
                    j._call_planner_json("sys", "img", "c1")  # k1 times out, k3 succeeds
                    j._call_planner_json("sys", "img", "c2")  # k3 times out -> 2nd key cooled -> entire model cooled!
                    tried.clear()
                    j._call_planner_json("sys", "img", "c3")  # must start directly on gemini-fast
        finally:
            with j._PLANNER_ROUTE_LOCK:
                j._PLANNER_ROUTE_COOLDOWN.clear()
                j._PLANNER_KEY_LATENCY.clear()
                j._PLANNER_RR_CURSOR = 0
        self.assertIn("gemini-fast:", tried[0])

    def test_dom_only_mode_reuses_snapshot_waits_locally_and_verifies_with_vision(self):
        snap_calls = {"n": 0}
        snaps = [
            {"ok": True, "url": "https://in.bookmyshow.com", "title": "BMS", "items": [{"id": 1, "tag": "a", "role": "link", "label": "Mysaa", "x": 10, "y": 10}], "text_excerpt": "Loading seats...", "ready_state": "interactive", "is_loading": True, "has_canvas": False, "needs_vision": False, "scroll": {}},
            {"ok": True, "url": "https://in.bookmyshow.com", "title": "BMS", "items": [{"id": 1, "tag": "a", "role": "link", "label": "Mysaa", "x": 10, "y": 10}, {"id": 2, "tag": "button", "role": "button", "label": "Book", "x": 20, "y": 20}, {"id": 3, "tag": "button", "role": "button", "label": "Share", "x": 30, "y": 30}], "text_excerpt": "Mysaa Telugu", "ready_state": "complete", "is_loading": False, "has_canvas": False, "needs_vision": False, "scroll": {}},
        ]
        def fake_snap(max_items=60):
            idx = min(snap_calls["n"], len(snaps) - 1)
            snap_calls["n"] += 1
            return snaps[idx]
        seen = []
        cap_calls = {"n": 0}
        def fake_cap(**kw):
            cap_calls["n"] += 1
            return "fresh_verify_img"
        def fake_plan(g, img, ctx, hist):
            seen.append((img, ctx.get("vision_attached"), len(ctx.get("active_ui_elements") or [])))
            if len(seen) == 1:
                return {"action": "cdp_click", "args": {"target": "1"}, "thought": "open movie"}
            return {"action": "done", "summary": "done", "evidence": "Mysaa open"}
        def fake_run(name, args):
            return {
                "ok": True, "clicked": "Mysaa", "url": "https://in.bookmyshow.com/mysaa", "title": "Mysaa",
                "items": [{"id": 1, "tag": "button", "role": "button", "label": "Book tickets", "x": 50, "y": 50},
                          {"id": 2, "tag": "button", "role": "button", "label": "Trailer", "x": 60, "y": 50},
                          {"id": 3, "tag": "button", "role": "button", "label": "Reviews", "x": 70, "y": 50}],
                "text_excerpt": "Mysaa details", "ready_state": "complete", "is_loading": False, "has_canvas": False, "needs_vision": False, "scroll": {},
            }, None
        with patch.multiple(j, _plan_next_step=fake_plan, run_tool=fake_run, capture_screen_jpeg_b64=fake_cap,
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "BookMyShow - Google Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=True), \
             patch.object(j.cdp, "snapshot", side_effect=fake_snap), \
             patch.object(j.nav, "check_final", return_value="Mysaa open") as mock_chk, \
             patch.object(j.pyautogui, "getAllTitles", return_value=["BookMyShow - Google Chrome"]), \
             patch.object(j.time, "sleep"):
            res, _ = j.execute_goal_loop("Open Mysaa", max_steps=4)
        self.assertTrue(res["ok"])
        self.assertEqual(seen[0], (None, False, 0))  # DOM-only, deduplicated active_ui_elements!
        self.assertEqual(seen[1], (None, False, 0))  # Reused settled snapshot from cdp_click!
        self.assertEqual(cap_calls["n"], 1)  # Screenshot ONLY taken for final done verification!
        self.assertEqual(mock_chk.call_args.args[2], "fresh_verify_img")

    def test_dom_canvas_step_requests_vision_and_thinking_fallback_and_hedge(self):
        import urllib.error
        canvas_snap = {
            "ok": True, "url": "https://in.bookmyshow.com/seats", "title": "Seats",
            "items": [{"id": 1, "tag": "button", "role": "button", "label": "Pay", "x": 10, "y": 10},
                      {"id": 2, "tag": "button", "role": "button", "label": "Back", "x": 20, "y": 10},
                      {"id": 3, "tag": "button", "role": "button", "label": "Help", "x": 30, "y": 10}],
            "text_excerpt": "Select seats", "ready_state": "complete", "is_loading": False, "has_canvas": True, "needs_vision": True, "scroll": {},
        }
        seen = []
        with patch.multiple(j, _plan_next_step=lambda g, img, ctx, h: (seen.append((img, ctx.get("vision_attached"))), {"action": "done", "summary": "ok", "evidence": "ok"})[1],
                            capture_screen_jpeg_b64=lambda **kw: "canvas_img",
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Seats - Google Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=True), \
             patch.object(j.cdp, "snapshot", return_value=canvas_snap), \
             patch.object(j.nav, "check_final", return_value="ok"), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Seats - Google Chrome"]):
            res, _ = j.execute_goal_loop("Pick seats", max_steps=2)
        self.assertTrue(res["ok"])
        self.assertEqual(seen[0], ("canvas_img", True))

        # HTTP 400 rejecting thinkingConfig retries without it and caches the model.
        bodies = []
        def fake_think(url, body, timeout=8):
            bodies.append(j.json.loads(body.decode("utf-8")))
            if len(bodies) == 1:
                raise urllib.error.HTTPError(url, 400, "Unknown name 'thinkingConfig'", {}, None)
            return {"action": "wait"}
        j._NO_THINKING_CONFIG_MODELS.discard("gemini-3-test-nothink")
        try:
            with patch.object(j, "_planner_post_json", side_effect=fake_think):
                out = j._post_planner_with_thinking_fallback("https://x", "sys", None, "prompt", "gemini-3-test-nothink", 0.1, 5)
            self.assertEqual(out, {"action": "wait"})
            self.assertIn("thinkingConfig", bodies[0]["generationConfig"])
            self.assertNotIn("thinkingConfig", bodies[1]["generationConfig"])
            self.assertIn("gemini-3-test-nothink", j._NO_THINKING_CONFIG_MODELS)
        finally:
            j._NO_THINKING_CONFIG_MODELS.discard("gemini-3-test-nothink")

        # Hedge wins when primary model stalls past hedge_secs.
        def fake_slow(url, body, timeout=8):
            if "slow-model:" in url:
                j.time.sleep(0.5)
                return {"action": "wait", "winner": "slow"}
            return {"action": "wait", "winner": "hedge"}
        with j._PLANNER_ROUTE_LOCK:
            j._PLANNER_ROUTE_COOLDOWN.clear()
            j._PLANNER_KEY_LATENCY.clear()
            j._PLANNER_RR_CURSOR = 0
        try:
            with patch.dict(j.os.environ, {"DESKTOP_PLANNER_MODELS": "slow-model,fast-model", "DESKTOP_PLANNER_HEDGE_SECS": "0.1"}), \
                 patch.object(j, "load_gemini_keys", return_value=["k0", "k1"]), \
                 patch.object(j, "_planner_post_json", side_effect=fake_slow):
                res_h = j._plan_next_step("test", None, {"active_window": "Chrome"}, [])
            self.assertEqual(res_h["winner"], "hedge")
        finally:
            with j._PLANNER_ROUTE_LOCK:
                j._PLANNER_ROUTE_COOLDOWN.clear()
                j._PLANNER_KEY_LATENCY.clear()
                j._PLANNER_RR_CURSOR = 0

    def test_execute_goal_unlimited_steps_with_loop_and_stall_guards(self):
        # 1. Unlimited mode progresses cleanly past 20 steps without hitting an artificial step cap.
        step_n = {"n": 0}
        def fake_plan_25(g, img, ctx, hist):
            step_n["n"] += 1
            if step_n["n"] <= 22:
                return {"action": "cdp_scroll", "args": {"direction": "down", "amount": 200}, "thought": f"s{step_n['n']}"}
            return {"action": "done", "summary": "done", "evidence": "bottom reached"}
        def fake_scroll(name, args):
            return {"ok": True, "screen_changed": True, "scroll": {"y": step_n["n"] * 200}}, None
        with patch.multiple(j, _plan_next_step=fake_plan_25, run_tool=fake_scroll,
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.nav, "check_final", return_value="bottom reached"), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Chrome"]):
            res_ok, _ = j.execute_goal_loop("Scroll long page", max_steps=0)
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["steps_taken"], 22)

        # 2. Duplicate clicks in the same view are skipped (no hard 'repeating' abort) and only stop if stalled.
        with patch.multiple(j, _plan_next_step=lambda *a, **kw: {"action": "cdp_click", "args": {"target": "btn"}, "thought": "retry"},
                            run_tool=lambda n, a: ({"ok": True, "screen_changed": True}, None),
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Chrome"]):
            res_loop, _ = j.execute_goal_loop("Loop test", max_steps=0)
        self.assertFalse(res_loop["ok"])
        self.assertNotIn("repeating", res_loop["error"])
        self.assertIn("no progress", res_loop["error"])

        # 3. Stall guard stops cleanly after 6 consecutive no-progress steps.
        idx = {"i": 0}
        def fake_stall_plan(*a, **kw):
            idx["i"] += 1
            return {"action": "cdp_click", "args": {"target": f"missing_{idx['i']}"}, "thought": "try"}
        with patch.multiple(j, _plan_next_step=fake_stall_plan,
                            run_tool=lambda n, a: ({"ok": False, "error": "missing"}, None),
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["Chrome"]):
            res_stall, _ = j.execute_goal_loop("Stall test", max_steps=0)
        self.assertFalse(res_stall["ok"])
        self.assertIn("6 consecutive steps", res_stall["error"])

        # 4. Same ephemeral tag_id (9) mapped to DIFFERENT buttons ('Pay 500' -> 'Accept' -> 'Skip') must NOT trip loop guard.
        tag_seq = iter([
            [{"tag": 9, "name": "Pay 500", "type": "Button", "pos": "bottom-center", "xy": [500, 916]}],
            [{"tag": 9, "name": "Accept", "type": "Button", "pos": "middle-center", "xy": [585, 705]}],
            [{"tag": 9, "name": "Skip", "type": "Button", "pos": "top-right", "xy": [905, 141]}],
            [{"tag": 9, "name": "Done", "type": "Button", "pos": "middle-center", "xy": [500, 500]}],
        ])
        cur_tags = {"v": []}
        step_i = {"i": 0}
        def fake_tag_cap(**kw):
            cur_tags["v"] = next(tag_seq, cur_tags["v"])
            return "img"
        def fake_tag_plan(*a, **kw):
            step_i["i"] += 1
            if step_i["i"] <= 3:
                return {"action": "click_tag", "args": {"tag_id": 9}, "thought": f"step {step_i['i']}"}
            return {"action": "done", "summary": "finished"}
        with patch.multiple(j,
                            _plan_next_step=fake_tag_plan,
                            run_tool=lambda n, a: ({"ok": True, "screen_changed": True}, None),
                            capture_screen_jpeg_b64=fake_tag_cap,
                            get_som_tags_summary=lambda: cur_tags["v"],
                            _collect_ui_elements=lambda *a, **kw: [], _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "BookMyShow - Chrome", _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.nav, "check_final", return_value="ok"), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["BookMyShow - Chrome"]):
            res_tags, _ = j.execute_goal_loop("Tag reuse test", max_steps=0)
        self.assertTrue(res_tags["ok"])

    def test_goal_done_preserves_summary_and_load_resume_wakeup(self):
        # 1. Decision verifier proof must NOT overwrite planner's exact summary/evidence (e.g. 'Stopped (deallocated)').
        with patch.multiple(j,
                            _plan_next_step=lambda *a, **kw: {
                                "action": "done",
                                "summary": "The VM 'paperbull-services' is currently stopped (deallocated).",
                                "evidence": "Essentials status shows Stopped (deallocated).",
                            },
                            capture_screen_jpeg_b64=lambda **kw: "img",
                            _collect_ui_elements=lambda *a, **kw: [],
                            _collect_screen_text=lambda **kw: [],
                            _active_window_title=lambda: "paperbull-services - Microsoft Azure - Google Chrome",
                            _uia_fg_hwnd=lambda: 10), \
             patch.object(j.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(j.nav, "check_final", return_value="Verified via gemini-decision-2 (92% complete)."), \
             patch.object(j.pyautogui, "getAllTitles", return_value=["paperbull-services - Microsoft Azure - Google Chrome"]):
            res, _ = j.execute_goal_loop("Check VM status", max_steps=2)
        self.assertTrue(res["ok"])
        self.assertIn("stopped (deallocated)", res["summary"].lower())
        self.assertIn("stopped (deallocated)", res["evidence"].lower())
        self.assertIn("gemini-decision-2", res["verification"])

        # 2. One-shot load-resume wakeup triggers once screen changes and settles, then clears itself.
        import numpy as np
        t0 = np.zeros((10, 10), dtype=np.float32)
        t1 = np.full((10, 10), 50.0, dtype=np.float32)
        thumbs = iter([t0, t1, t1])
        j._clear_load_resume()
        with patch.object(j, "_screen_thumb_gray", side_effect=lambda: next(thumbs)):
            j._schedule_load_resume("waiting for whatsapp", "message Sai Teja", "WhatsApp", min_wait=0.0)
            # First poll sees change -> waits for settle
            j._PENDING_LOAD_RESUME["armed_ts"] -= 1.0
            self.assertIsNone(j._pop_ready_load_resume())
            # Second poll sees no further change after settle threshold -> wakes up once!
            j._PENDING_LOAD_RESUME["last_change_ts"] -= 1.0
            prompt = j._pop_ready_load_resume()
            self.assertIsNotNone(prompt)
            self.assertIn("message Sai Teja", prompt)
            # Cleared after firing once
            self.assertIsNone(j._pop_ready_load_resume())

    def test_scroll_screen_direction_and_intent_autocorrect(self):
        with patch.multiple(j, _screen_thumb=lambda: None,
                            _verify_after_action=lambda res, **kw: (res, None),
                            _LAST_SCROLL_INTENT="down", _LAST_SCROLL_INTENT_TS=j.time.monotonic()),              patch.object(j.pyautogui, "scroll") as scr,              patch.object(j.pyautogui, "press") as press,              patch.object(j.pyautogui, "moveTo"),              patch.object(j.pyautogui, "size", return_value=(1920, 1080)),              patch.object(j.pyautogui, "position", return_value=(500, 500)),              patch.object(j.pyautogui, "getActiveWindow", return_value=None):
            r1, _ = j._dispatch_tool("scroll_screen", {"direction": "down", "amount": 500})
            r2, _ = j._dispatch_tool("scroll_screen", {"direction": "vertical", "amount": 500})
            r3, _ = j._dispatch_tool("scroll_screen", {"direction": "up", "amount": -500})
            r4, _ = j._dispatch_tool("scroll_screen", {"direction": "bottom", "amount": 0})
        self.assertEqual(r1["scrolled_direction"], "down")
        self.assertEqual(r2["scrolled_direction"], "down")
        self.assertEqual(r3["scrolled_direction"], "up")
        self.assertEqual(r4["scrolled_direction"], "bottom")
        self.assertEqual([c.args[0] for c in scr.call_args_list], [-500, -500, 500])
        press.assert_called_once_with("end")

    def test_check_point_ignores_disabled_parent_wrapper(self):
        from types import SimpleNamespace
        parent = SimpleNamespace(IsEnabled=False, ControlTypeName="GroupControl", Name="payment-box", GetParentControl=lambda: None)
        child = SimpleNamespace(IsEnabled=True, ControlTypeName="TextControl", Name="Net Banking", GetParentControl=lambda: parent)
        with patch.object(j.auto, "ControlFromPoint", return_value=child),              patch.object(j.ctypes.windll.user32, "WindowFromPoint", return_value=9):
            self.assertIsNone(j._check_point(10, 10))
        disabled_btn = SimpleNamespace(IsEnabled=False, ControlTypeName="ButtonControl", Name="Pay", GetParentControl=lambda: None)
        with patch.object(j.auto, "ControlFromPoint", return_value=disabled_btn),              patch.object(j.ctypes.windll.user32, "WindowFromPoint", return_value=9):
            self.assertIn("disabled", j._check_point(10, 10))


    def test_only_explicit_first_steps(self):
        self.assertEqual(j._early_app(["Jarvis, please open","Notepad","and"]), "notepad")
        for bad in ["type open Chrome and", "don't open Chrome and", "open Chrome settings and",
                    "open Chrome.com and", "open unknown and", "send a message to Chrome and"]:
            self.assertFalse(j._early_app([bad]), bad)

    def test_skip_unsafe_or_unverified_focus(self):
        stop = threading.Event()
        target = Mock(_hWnd=42)
        with patch.multiple(j, _activate_window=Mock(), _matching_windows=Mock(return_value=[target]),
                            _desktop_idle_for_focus=Mock(return_value=True),
                            _window_class_and_exe=Mock(return_value=("","chrome.exe")),
                            _uia_fg_hwnd=Mock(return_value=41), APP_EXIT=threading.Event(),
                            GOAL_ACTIVE=threading.Event()):
            self.assertFalse(j._early_focus("chrome", 99, stop))  # foreground changed
            self.assertFalse(j._early_focus("notepad", 41, stop))  # title-only match
            j._matching_windows.return_value = [target, Mock(_hWnd=44)]
            self.assertFalse(j._early_focus("chrome", 41, stop))
            j._matching_windows.return_value = [target]
            j._desktop_idle_for_focus.return_value = False
            self.assertFalse(j._early_focus("chrome", 41, stop))
            j._activate_window.assert_not_called()
            j._desktop_idle_for_focus.return_value = True
            self.assertFalse(j._early_focus("chrome", 41, stop))  # activation failed
            j._activate_window.assert_called_once()

    def test_early_focus_prefers_real_browser_over_pwa(self):
        chrome_win = Mock(_hWnd=249, title="GR1 - Google Chrome")
        pwa_win = Mock(_hWnd=406, title="YouTube")
        fg = [41]
        def activate(win):
            fg[0] = win._hWnd
        with patch.multiple(j, _matching_windows=Mock(return_value=[chrome_win, pwa_win]),
                            _window_class_and_exe=Mock(return_value=("Chrome_WidgetWin_1", "chrome.exe")),
                            _desktop_idle_for_focus=Mock(return_value=True),
                            _uia_fg_hwnd=lambda: fg[0],
                            _activate_window=Mock(side_effect=activate),
                            APP_EXIT=threading.Event(),
                            GOAL_ACTIVE=threading.Event()):
            self.assertEqual(j._early_focus("chrome", 41, threading.Event()), 249)

    def test_privacy_pause_detects_sensitive_live_screen_titles(self):
        for sensitive in (
            "Jarvis - Antigravity IDE - .env",
            "1Password — Vault",
            "HDFC Bank NetBanking - Google Chrome",
            "Payments & Order Summary - Google Chrome",
            "server_key.pem - Notepad",
            "credentials.json - Visual Studio Code",
            "Sign in to Microsoft - Google Chrome",
        ):
            self.assertTrue(j._is_sensitive_live_screen_title(sensitive), sensitive)
        for safe in (
            "Movie Tickets - BookMyShow - Google Chrome",
            "YouTube - Google Chrome",
            "WhatsApp",
            "desktop_jarvis.py - Visual Studio Code",
            "",
        ):
            self.assertFalse(j._is_sensitive_live_screen_title(safe), safe)

    def test_netflix_edge_pwa_focuses_existing_window_instead_of_launching_new(self):
        pwa = Mock(_hWnd=901, title="Netflix")
        tab = Mock(_hWnd=902, title="Netflix - Google Chrome")
        with patch.object(j, "_matching_windows", side_effect=lambda q, exclude_browsers=False: [] if exclude_browsers else [pwa, tab]), \
             patch.object(j, "_window_class_and_exe", side_effect=lambda h: ("Chrome_WidgetWin_1", "msedge.exe" if h == 901 else "chrome.exe")):
            hit = j._find_desktop_app_window("Netflix")
            self.assertIs(hit, pwa)
            cands = j._early_candidates("netflix")
            self.assertEqual(cands, [pwa])
            # Regular browser tab title must NOT be treated as a standalone PWA window.
            self.assertFalse(j._is_app_pwa_window(tab, "netflix", "chrome.exe"))
