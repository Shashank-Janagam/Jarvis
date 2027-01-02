"""Unit tests for speed optimizations 1-6 and Groq fallback router."""

from __future__ import annotations

import os
import pathlib
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from unittest import mock

import jarvis_groq
import jarvis_planner


def _fake_dj(*, post_fn):
    class _Nav:
        @staticmethod
        def context_payload(ctx):
            return str(ctx)

        @staticmethod
        def dump(hist):
            return str(hist)

    class _Dec:
        @staticmethod
        def is_enabled():
            return False

    return types.SimpleNamespace(
        os=os,
        time=time,
        threading=threading,
        GOAL_CANCEL=threading.Event(),
        APP_EXIT=threading.Event(),
        PLANNER_MODEL="gemini-3.5-flash-lite",
        PLANNER_PROMPT="Return JSON only.",
        nav=_Nav(),
        decisions=_Dec(),
        playbooks_mod=None,
        _PLANNER_ROUTE_LOCK=threading.Lock(),
        _PLANNER_ROUTE_COOLDOWN={},
        load_gemini_keys=lambda: ["fake-gem-key"],
        _planner_ordered_keys=lambda keys, advance=False: list(keys),
        _get_planner_models=lambda: ["gemini-3.5-flash-lite"],
        _get_canvas_models=lambda: [],
        _get_text_fallback_models=lambda: [],
        _planner_route_candidates=lambda keys, models: [(0, keys[0], models[0])],
        _planner_mark_cooldown=lambda *a, **kw: None,
        _planner_record_latency=lambda *a, **kw: None,
        _planner_route_key=lambda ak, mn: (ak[:4], mn),
        _post_planner_with_thinking_fallback=post_fn,
        report_network_sample=lambda **kw: None,
    )


class TestGroqRouter(unittest.TestCase):
    def setUp(self):
        with jarvis_groq._ROUTER_LOCK:
            jarvis_groq._ENV_CACHE.clear()
            jarvis_groq._GROQ_KEY_LATENCY.clear()
            jarvis_groq._GROQ_BAD_UNTIL.clear()

    def test_extract_json_dict_variants(self):
        self.assertEqual(jarvis_groq.extract_json_dict('{"action":"done"}'), {"action": "done"})
        self.assertEqual(
            jarvis_groq.extract_json_dict('```json\n{"action":"cdp_click","args":{"target":"1"}}\n```'),
            {"action": "cdp_click", "args": {"target": "1"}},
        )
        self.assertEqual(
            jarvis_groq.extract_json_dict('Sure: {"ok": true, "n": 2} thanks'),
            {"ok": True, "n": 2},
        )
        self.assertIsNone(jarvis_groq.extract_json_dict("not json at all"))

    def test_empty_key_is_noop(self):
        with mock.patch.object(jarvis_groq.jarvis_config, "get_env_search_paths", return_value=[]):
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertFalse(jarvis_groq.has_groq_key())
                with mock.patch.object(jarvis_groq, "_post_groq_request") as m_post:
                    self.assertIsNone(jarvis_groq.call_groq_json("sys", None, "hello"))
                    m_post.assert_not_called()

    def test_live_env_reload(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = pathlib.Path(td) / ".env"
            env_file.write_text("GROQ_API_KEY=\nLLM_HELPER_PROVIDER=auto\n", encoding="utf-8")
            with mock.patch.object(jarvis_groq.jarvis_config, "get_env_search_paths", return_value=[env_file]):
                with mock.patch.dict(os.environ, {}, clear=True):
                    self.assertFalse(jarvis_groq.has_groq_key())
                    env_file.write_text(
                        "GROQ_API_KEY=gsk_test_live_12345\nLLM_HELPER_PROVIDER=groq\n",
                        encoding="utf-8",
                    )
                    # Force mtime/size change even on fast filesystems.
                    st = env_file.stat()
                    os.utime(env_file, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
                    self.assertTrue(jarvis_groq.has_groq_key())
                    self.assertEqual(jarvis_groq.resolve_provider(), "groq")

    def test_call_groq_json_text_and_vision_payload(self):
        seen = []

        def fake_post(payload, api_key, timeout):
            seen.append((payload, api_key, timeout))
            return 200, {"choices": [{"message": {"content": '{"action": "done"}'}}]}

        with mock.patch.object(jarvis_groq, "_post_groq_request", side_effect=fake_post):
            with mock.patch.dict(os.environ, {"GROQ_FAST_MODEL": "", "GROQ_VISION_MODEL": ""}, clear=False):
                out_t, m_t = jarvis_groq.call_groq_json(
                    "sys", None, "pick", api_keys=["gsk_abc"], return_meta=True
                )
                out_v, m_v = jarvis_groq.call_groq_json(
                    "sys", "QUJD", "look", api_keys=["gsk_abc"], return_meta=True
                )
        self.assertEqual(out_t, {"action": "done"})
        self.assertEqual(m_t, jarvis_groq.DEFAULT_GROQ_FAST_MODEL)
        self.assertEqual(seen[0][0]["messages"][1]["content"], "pick")
        self.assertEqual(out_v, {"action": "done"})
        self.assertEqual(m_v, jarvis_groq.DEFAULT_GROQ_VISION_MODEL)
        self.assertEqual(seen[1][0]["messages"][1]["content"][1]["type"], "image_url")


class TestPlannerGroqAndPureDom(unittest.TestCase):
    def setUp(self):
        with jarvis_groq._ROUTER_LOCK:
            jarvis_groq._ENV_CACHE.clear()
            jarvis_groq._GROQ_KEY_LATENCY.clear()
            jarvis_groq._GROQ_BAD_UNTIL.clear()

    def test_plan_next_step_falls_back_to_groq_on_503(self):
        def fail_503(*a, **kw):
            raise urllib.error.HTTPError("https://example", 503, "Unavailable", None, None)

        dj = _fake_dj(post_fn=fail_503)
        with mock.patch.object(jarvis_groq.jarvis_config, "get_env_search_paths", return_value=[]):
            with mock.patch.dict(
                os.environ,
                {"GROQ_API_KEY": "gsk_fb_1", "LLM_HELPER_PROVIDER": "auto", "DESKTOP_PLANNER_GROQ_FALLBACK": "1"},
                clear=True,
            ):
                with mock.patch.object(
                    jarvis_groq,
                    "call_groq_json",
                    return_value=({"action": "done", "reason": "ok"}, "llama-3.1-8b-instant"),
                ) as m_groq:
                    res = jarvis_planner._plan_next_step(dj, "open home", None, {"cdp_dom": {"items": []}}, [])
        self.assertEqual(res["action"], "done")
        m_groq.assert_called_once()

    def test_plan_next_step_groq_primary_skips_gemini(self):
        gem_called = mock.Mock()
        dj = _fake_dj(post_fn=gem_called)
        with mock.patch.object(jarvis_groq.jarvis_config, "get_env_search_paths", return_value=[]):
            with mock.patch.dict(
                os.environ,
                {"GROQ_API_KEY": "gsk_pri_1", "LLM_HELPER_PROVIDER": "groq", "DESKTOP_PLANNER_GROQ_FALLBACK": "1"},
                clear=True,
            ):
                with mock.patch.object(
                    jarvis_groq,
                    "call_groq_json",
                    return_value=({"action": "done", "reason": "fast"}, "llama-3.1-8b-instant"),
                ):
                    res = jarvis_planner._plan_next_step(dj, "open home", None, {"cdp_dom": {"items": []}}, [])
        self.assertEqual(res["action"], "done")
        gem_called.assert_not_called()

    def test_call_planner_json_falls_back_to_groq_on_503(self):
        def fail_503(*a, **kw):
            raise urllib.error.HTTPError("https://example", 503, "Unavailable", None, None)

        dj = _fake_dj(post_fn=fail_503)
        with mock.patch.object(jarvis_groq.jarvis_config, "get_env_search_paths", return_value=[]):
            with mock.patch.dict(
                os.environ,
                {"GROQ_API_KEY": "gsk_fb_2", "LLM_HELPER_PROVIDER": "auto", "DESKTOP_PLANNER_GROQ_FALLBACK": "1"},
                clear=True,
            ):
                with mock.patch.object(
                    jarvis_groq,
                    "call_groq_json",
                    return_value=({"reply": "Hi!"}, "llama-3.1-8b-instant"),
                ):
                    res = jarvis_planner._call_planner_json(dj, "sys", None, "hi")
        self.assertEqual(res, {"reply": "Hi!"})

    def test_pure_dom_step_skips_screenshot_even_when_unverified(self):
        planner_src = pathlib.Path("core/jarvis_planner.py").read_text(encoding="utf-8")
        self.assertIn("need_shot = (", planner_src)
        block = planner_src.split("need_shot = (", 1)[1].split("force_vision = False", 1)[0]
        self.assertNotIn("last_step_unverified", block)
        self.assertNotIn('cdp_dom.get("is_loading")', block)

        # Runtime check through real desktop_jarvis + _execute_goal: clean DOM page stays pure text
        # even after an unverified step (no screenshot capture).
        import desktop_jarvis as dj
        import jarvis_modes as jm

        jm.set_mode("drive")
        seen_imgs = []
        plan_calls = {"n": 0}
        cap_stages = []

        def fake_plan(goal, img_b64, ctx, history):
            seen_imgs.append(img_b64)
            plan_calls["n"] += 1
            if plan_calls["n"] == 1:
                return {"action": "cdp_click", "args": {"target": "1"}, "thought": "click next"}
            return {"action": "done", "thought": "finished", "summary": "done"}

        def fake_cap(**kw):
            cap_stages.append(plan_calls["n"])
            return "VERIFYIMG"

        dom_snap = {
            "ok": True,
            "url": "https://example.com",
            "title": "Example - Google Chrome",
            "ready_state": "complete",
            "is_loading": False,
            "has_canvas": False,
            "needs_vision": False,
            "items": [{"id": "1", "label": "Next", "role": "button", "tag": "button", "x": 100, "y": 100}],
            "text_excerpt": "Example",
            "scroll": {"y": 0, "max_y": 0, "can_down": False, "can_up": False, "below_fold": 0},
        }
        with mock.patch.object(dj.cdp, "is_foreground_cdp", return_value=True), \
             mock.patch.object(dj.cdp, "snapshot", return_value=dom_snap), \
             mock.patch.object(dj, "run_tool", return_value=({"ok": True, "screen_changed": False, "url": "https://example.com", "title": "Example - Google Chrome", "text_excerpt": "Example", "ready_state": "complete", "is_loading": False, "has_canvas": False, "needs_vision": False, "items": dom_snap["items"]}, None)), \
             mock.patch.object(dj, "capture_screen_jpeg_b64", side_effect=fake_cap), \
             mock.patch.object(dj, "_plan_next_step", side_effect=fake_plan), \
             mock.patch.object(dj.nav, "check_final", return_value="Verified"), \
             mock.patch.object(dj, "_uia_fg_hwnd", return_value=100), \
             mock.patch.object(dj, "_active_window_title", return_value="Example - Google Chrome"):
            gres, _ = jarvis_planner._execute_goal(dj, "finish task", 3)
        self.assertTrue(gres["ok"])
        self.assertEqual(seen_imgs, [None, None])
        # Screenshot must not run during planning steps (0/1); only the final Drive-mode done verification (after step 2) may capture.
        self.assertTrue(all(s >= 2 for s in cap_stages), f"Unexpected mid-plan captures: {cap_stages}")


class TestDesktopAndExtensionSpeedups(unittest.TestCase):
    def test_desktop_jarvis_speed_edits(self):
        src = pathlib.Path("desktop_jarvis.py").read_text(encoding="utf-8")
        self.assertLess(len(src.encode("utf-8")), 500_000)
        cap_fn = src.split("def capture_screen_jpeg_b64(", 1)[1].split("\n\n", 1)[0]
        self.assertIn("Image.Resampling.BILINEAR", cap_fn)
        self.assertNotIn("Image.Resampling.LANCZOS", cap_fn)
        self.assertIn('DESKTOP_LIVE_MAX_DIM", "1280"', src)
        self.assertIn('DESKTOP_LIVE_QUALITY", "65"', src)
        self.assertIn("HYBRID TASK ROUTING", src)
        self.assertIn("1-6 step tasks DIRECTLY", src)
        self.assertIn("7+ steps", src)
        self.assertIn("LAST-RESORT AUTONOMOUS AGENT", src)
        self.assertNotIn("ALWAYS call FIRST for any multi-step", src)
        self.assertIn("SPECIFIC THEATER / DATE / SEAT-MAP RULE", src)
        self.assertIn("NEVER refuse `<canvas>` seat maps in Drive mode", src)
        self.assertIn("Ctrl+F search FIRST", src)
        self.assertIn("press_hotkey(['ctrl', 'f'])", src)
        cdp_src = pathlib.Path("core/jarvis_cdp.py").read_text(encoding="utf-8")
        self.assertIn("pass target='<theater/venue/item name>'", cdp_src)
        js_src = pathlib.Path("chrome_extension/background.js").read_text(encoding="utf-8")
        self.assertIn("scrolled_to_target: true", js_src)
        self.assertIn("was NOT found anywhere on this page", js_src)

    def test_background_js_tightened_waits(self):
        js = pathlib.Path("chrome_extension/background.js").read_text(encoding="utf-8")
        self.assertIn("waitTabComplete(tabId, timeoutMs = 3000)", js)
        self.assertIn("waitDomSettled(tabId, beforeUrl, beforeTitle, timeoutMs = 700", js)
        self.assertIn("urlChanged && Date.now() - start >= 180", js)
        self.assertIn("waitTabComplete(tab.id, 3500)", js)
        self.assertIn("waitDomSettled(tab.id, \"\", \"\", 1000, 60)", js)
        self.assertIn("waitTabComplete(tab.id, 3000)", js)
        self.assertIn("waitDomSettled(tab.id, beforeUrl, beforeTitle, 700, 60)", js)
        self.assertIn("waitDomSettled(tab.id, beforeUrl, beforeTitle, 550, 60)", js)
        self.assertIn("async function domType(", js)

    def test_bms_navigate_and_search_error_message(self):
        import jarvis_cdp as jc
        import jarvis_ext_bridge as jeb

        self.assertEqual(jc.resolve_site_url("BOOKMYSHOW"), "https://in.bookmyshow.com")
        self.assertEqual(jc.resolve_site_url("bms"), "https://in.bookmyshow.com")
        self.assertEqual(jc.resolve_site_url("AMAZON"), "https://www.amazon.in")
        self.assertEqual(jc._normalize_site_key("https://in.bookmyshow.com/explore/home/hyderabad"), "bookmyshow")

        ext = jeb.ExtensionBridge(port=0)
        with mock.patch.object(ext, "type_text", return_value={"ok": False, "error": "Input element not found"}):
            res = ext.search("https://in.bookmyshow.com/explore/home/hyderabad", "Mysaa")
        self.assertFalse(res["ok"])
        self.assertIn("no direct search URL", res["error"])

    def test_resume_followup_and_steer_noise_filter(self):
        import desktop_jarvis as dj
        import jarvis_goal_pause as gp

        self.assertTrue(gp.is_resume_utterance("continue the task select seats your self"))
        self.assertEqual(gp.extract_resume_followup("continue the task select seats your self"), "select seats your self")
        self.assertFalse(gp.is_resume_utterance("don't continue"))
        self.assertFalse(gp.is_resume_utterance("not resume"))

        dj.GOAL_ACTIVE.set()
        dj.GOAL_CANCEL.clear()
        dj._clear_goal_steers()
        try:
            dj.steer_active_goal("la")
            dj.flush_goal_steer(force=True)
            self.assertEqual(dj._drain_goal_steers(), [])
            dj.steer_active_goal("select seats")
            dj.flush_goal_steer(force=True)
            self.assertEqual(dj._drain_goal_steers(), ["select seats"])
        finally:
            dj._clear_goal_steers()
            dj.GOAL_ACTIVE.clear()

    def test_ext_pinned_tab_skips_ide_screenshot(self):
        import desktop_jarvis as dj
        import jarvis_modes as jm

        jm.set_mode("drive")
        seen_imgs = []
        seen_tab_ids = []
        plan_calls = {"n": 0}

        def fake_plan(goal, img_b64, ctx, history):
            seen_imgs.append(img_b64)
            plan_calls["n"] += 1
            if plan_calls["n"] == 1:
                return {"action": "open_app", "args": {"name": "https://in.bookmyshow.com"}, "thought": "open bms"}
            if plan_calls["n"] == 2:
                return {"action": "cdp_click", "args": {"target": "Mysaa"}, "thought": "click mysaa"}
            return {"action": "done", "thought": "done", "summary": "done"}

        def fake_run_tool(name, args):
            if name == "open_app":
                return {
                    "ok": True,
                    "via": "extension",
                    "tab_id": "1552806005",
                    "url": "https://in.bookmyshow.com/explore/home/hyderabad",
                    "title": "BookMyShow",
                    "text_excerpt": "Mysaa",
                    "ready_state": "complete",
                    "has_canvas": False,
                    "is_loading": False,
                    "needs_vision": False,
                    "items": [{"id": "1", "label": "Mysaa", "role": "link", "tag": "a", "x": 100, "y": 100}],
                }, None
            seen_tab_ids.append(args.get("tab_id"))
            return {
                "ok": True,
                "via": "extension",
                "tab_id": "1552806005",
                "url": "https://in.bookmyshow.com/movies/mysaa",
                "title": "Mysaa",
                "text_excerpt": "Mysaa movie",
                "ready_state": "complete",
                "has_canvas": False,
                "is_loading": False,
                "needs_vision": False,
                "items": [{"id": "2", "label": "Book tickets", "role": "button", "tag": "button", "x": 200, "y": 200}],
            }, None

        cap_steps = []
        with mock.patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             mock.patch.object(dj.cdp, "is_foreground_cdp", return_value=False), \
             mock.patch.object(dj, "run_tool", side_effect=fake_run_tool), \
             mock.patch.object(dj, "capture_screen_jpeg_b64", side_effect=lambda **kw: cap_steps.append(plan_calls["n"]) or "INIT"), \
             mock.patch.object(dj, "_plan_next_step", side_effect=fake_plan), \
             mock.patch.object(dj.nav, "check_final", return_value="Verified"), \
             mock.patch.object(dj, "_uia_fg_hwnd", return_value=500), \
             mock.patch.object(dj, "_active_window_title", return_value="Jarvis - Antigravity IDE - .env"):
            gres, _ = jarvis_planner._execute_goal(dj, "open Mysaa", 4)
        self.assertTrue(gres["ok"])
        self.assertEqual(seen_imgs[1:], [None, None])
        self.assertEqual(cap_steps, [0])  # Only before open_app returns tab_id; steps 2, 3, and done never screenshot IDE.
        self.assertEqual(seen_tab_ids, ["1552806005"])

    def test_fast_change_detection_and_popup_gate(self):
        import numpy as np
        import desktop_jarvis as dj

        # Threshold matches friend: 9 pixels shifted by 11 counts as changed.
        b = np.zeros((36, 64), dtype=np.float32)
        a = np.zeros((36, 64), dtype=np.float32)
        a[0, :9] = 11.0
        self.assertTrue(dj._thumb_changed(b, a))

        # Popup UIA check skipped on benign clicks, kept on destructive clicks & bare ok dict.
        self.assertFalse(dj._should_check_confirmation_popup({"ok": True, "clicked": "Play"}))
        self.assertFalse(dj._should_check_confirmation_popup({"ok": True, "clicked_px": [10, 20]}))
        self.assertTrue(dj._should_check_confirmation_popup({"ok": True, "clicked": "Delete"}))
        self.assertTrue(dj._should_check_confirmation_popup({"ok": True}))

        # Instant title-change detection short-circuits without grabbing pixels or sleeping full delay.
        with mock.patch.object(dj, "_active_window_title", side_effect=["Tab A - Chrome", "Tab B - Chrome"]), \
             mock.patch.object(dj, "_screen_thumb", side_effect=AssertionError("Should return immediately on title change!")), \
             mock.patch.object(dj, "capture_screen_jpeg_b64", return_value="IMG"):
            res, _ = dj._verify_after_action({"ok": True, "clicked": "Next"}, before_thumb=b)
        self.assertTrue(res["screen_changed"])
        self.assertEqual(res["active_window"], "Tab B - Chrome")

        # Post-action forced frame throttle reduced to 0.12s.
        src = pathlib.Path("desktop_jarvis.py").read_text(encoding="utf-8")
        self.assertIn("if since_last < 0.12:", src)

    def test_background_js_never_overwrites_other_site_tabs(self):
        js = pathlib.Path("chrome_extension/background.js").read_text(encoding="utf-8")
        self.assertNotIn("findReusableTab", js)
        self.assertNotIn("const exactOpen =", js)
        self.assertIn("chrome.tabs.create({ url, active: true })", js)
        self.assertIn("params.tab_id", js)
        self.assertIn("reused_active_tab", js)

    def test_canvas_seat_extractor_and_quiet_style_guard(self):
        import numpy as np
        from PIL import Image
        import jarvis_canvas as jcv
        import jarvis_state as js_mod

        # Synthetic 1000x800 white canvas with 4 adjacent green available seats + 1 sold gray seat in row y~400.
        arr = np.full((800, 1000, 3), 255, dtype=np.uint8)
        # Left row label ink at x=25..40
        arr[392:412, 25:40] = (80, 80, 80)
        # 4 available green seats spaced 36px apart inside x=200..380
        for sx in (200, 236, 272, 308):
            arr[390:412, sx:sx + 22] = (40, 185, 95)
        # 1 sold gray seat
        arr[390:412, 380:402] = (220, 220, 220)
        rows = jcv.extract_canvas_seat_rows(Image.fromarray(arr))
        self.assertTrue(rows, "Expected detected seat row on synthetic BookMyShow canvas")
        r0 = rows[0]
        self.assertAlmostEqual(r0["y"], 501, delta=10)
        self.assertGreaterEqual(len(r0["avail"]), 4)
        self.assertTrue(r0.get("pair_x"))
        self.assertTrue(r0.get("triple_x"))

        self.assertTrue(jcv.is_seat_map_window("Mysaa Movie Showtimes - Google Chrome"))
        self.assertFalse(jcv.is_seat_map_window("Notepad"))

        st_src = pathlib.Path("core/jarvis_state.py").read_text(encoding="utf-8")
        self.assertIn("ONLY to casual conversation and the final reply", st_src)
        self.assertIn("NEVER roast, joke, scold, or narrate intermediate steps", st_src)

    def test_ctrl_f_type_reports_ground_truth_find_count(self):
        import desktop_jarvis as dj

        class _FakeRect:
            left, top, right, bottom = 0, 0, 1920, 1080

        class _FakeRoot:
            BoundingRectangle = _FakeRect()
            def Exists(self, *a): return True

        class _FakeCtx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        dj._LAST_CTRL_F_TS = time.monotonic()
        fake_auto = types.SimpleNamespace(UIAutomationInitializerInThread=lambda: _FakeCtx())
        with mock.patch.object(dj, "_active_window_title", return_value="Mysaa - Google Chrome"), \
             mock.patch.object(dj, "_screen_thumb", return_value=None), \
             mock.patch.object(dj, "_verify_after_action", return_value=({"ok": True, "typed_into": "Find"}, "IMG")), \
             mock.patch.object(dj, "_uia_root", return_value=_FakeRoot()), \
             mock.patch.object(dj, "_uia_find_all_cached", return_value=[("1/1", "TextControl", 1420, 120)]), \
             mock.patch.object(dj, "auto", fake_auto), \
             mock.patch.object(dj.pyautogui, "write"), \
             mock.patch.object(dj.pyautogui, "press"), \
             mock.patch.object(dj, "_uia_is_hwnd_slow", return_value=True):
            res, _ = dj.run_tool("type_text", {"text": "Cineverse", "press_enter": True})
        self.assertTrue(res["ok"])
        self.assertTrue(res["found"])
        self.assertEqual(res["find_bar_result"], "1/1")
        self.assertIn("Do NOT claim it is missing", res["find_match_note"])

    def test_planner_see_screen_with_vision_records_hint_and_advances_step(self):
        import desktop_jarvis as dj
        import jarvis_modes as jm

        jm.set_mode("drive")
        histories = []
        calls = {"n": 0}

        def fake_plan(goal, img_b64, ctx, history):
            calls["n"] += 1
            histories.append(list(history))
            if calls["n"] == 1:
                return {"action": "see_screen", "thought": "want to see"}
            return {"action": "done", "thought": "done", "summary": "ok"}

        canvas_snap = {
            "ok": True,
            "url": "https://in.bookmyshow.com/seat-layout",
            "title": "Select Seats - Google Chrome",
            "ready_state": "complete",
            "is_loading": False,
            "has_canvas": True,
            "needs_vision": True,
            "items": [],
            "text_excerpt": "Select Seats",
            "scroll": {"y": 0, "max_y": 5000, "can_down": True, "can_up": False, "below_fold": 100},
        }
        seen_ctx = []

        def fake_plan_ctx(goal, img_b64, ctx, history):
            seen_ctx.append(ctx)
            return fake_plan(goal, img_b64, ctx, history)

        with mock.patch.object(dj.cdp, "is_foreground_cdp", return_value=True), \
             mock.patch.object(dj.cdp, "snapshot", return_value=canvas_snap), \
             mock.patch.object(dj, "capture_screen_jpeg_b64", return_value="IMG"), \
             mock.patch.object(dj, "_plan_next_step", side_effect=fake_plan_ctx), \
             mock.patch.object(dj.nav, "check_final", return_value="Verified"), \
             mock.patch.object(dj, "_uia_fg_hwnd", return_value=100), \
             mock.patch.object(dj, "_active_window_title", return_value="Select Seats - Google Chrome"):
            gres, _ = jarvis_planner._execute_goal(dj, "pick seat", 4)
        self.assertTrue(gres["ok"])
        self.assertEqual(calls["n"], 2)
        self.assertTrue(histories[1] and histories[1][-1]["action"] == "see_screen")
        self.assertTrue(histories[1][-1]["result"]["already_attached"])
        self.assertIn("scroll_tip", seen_ctx[0]["cdp_dom"])


if __name__ == "__main__":
    unittest.main()
