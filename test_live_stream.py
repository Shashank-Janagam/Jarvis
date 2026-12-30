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
        with patch.object(j.subprocess, "Popen") as popen,              patch.object(j.os, "startfile", create=True) as startfile,              patch.object(j, "_find_target_browser_window", return_value=None),              patch.object(j, "_find_browser_exe", return_value=r"C:\chrome.exe"),              patch.object(j, "_uia_fg_hwnd", return_value=41),              patch.object(j, "_desktop_idle_for_focus", return_value=True):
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
