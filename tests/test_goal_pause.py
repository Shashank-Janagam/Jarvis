"""Unit tests for automatic goal pause/resume on user mouse/keyboard interference."""
from __future__ import annotations

import threading
import time
import unittest
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_goal_pause as gp
import jarvis_modes as jm
import jarvis_planner as jp
import jarvis_tools as jt


class GoalPauseResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        jm.set_mode("drive")
        gp.clear_pause_state()
        dj.GOAL_CANCEL.clear()
        dj.GOAL_ACTIVE.clear()
        dj.APP_EXIT.clear()

    def tearDown(self) -> None:
        jm.set_mode("drive")
        gp.clear_pause_state()
        dj.GOAL_CANCEL.clear()
        dj.GOAL_ACTIVE.clear()

    def test_detect_user_interference_and_grace(self):
        with gp._LOCK:
            gp._AGENT_GRACE_UNTIL = 0.0
        # Small desk jitter ignored.
        self.assertEqual(gp.detect_user_interference((100, 100), 1000, now_mono=10.0, cur_cursor=(110, 105), cur_tick=1100), "")
        # Big cursor move triggers pause.
        self.assertEqual(gp.detect_user_interference((100, 100), 1000, now_mono=10.0, cur_cursor=(200, 100), cur_tick=1000), "you moved the mouse")
        # Real keyboard/click tick after grace triggers pause.
        self.assertEqual(gp.detect_user_interference((100, 100), 1000, now_mono=10.0, cur_cursor=(100, 100), cur_tick=1800), "you used the mouse or keyboard")
        # During Jarvis's own input grace window, nothing triggers pause.
        with gp._LOCK:
            gp._AGENT_GRACE_UNTIL = 20.0
        self.assertEqual(gp.detect_user_interference((100, 100), 1000, now_mono=10.0, cur_cursor=(500, 500), cur_tick=5000), "")
        with gp._LOCK:
            gp._AGENT_GRACE_UNTIL = 0.0

    def test_is_resume_utterance(self):
        for yes in ("resume", "Continue", "please go ahead", "ok jarvis carry on", "resume task", "continue chey"):
            self.assertTrue(gp.is_resume_utterance(yes), yes)
        for no in ("stop", "cancel everything", "resume editing my PDF for Infosys", "open notepad"):
            self.assertFalse(gp.is_resume_utterance(no), no)

    def test_planner_pauses_on_interference_and_resumes_on_request(self):
        notices = []
        plan_calls = {"n": 0}
        fired_once = {"done": False}
        result_box = {}

        def fake_detect(bc, bt, **kw):
            # Trigger interference once right after the first plan call.
            if plan_calls["n"] == 1 and not fired_once["done"]:
                fired_once["done"] = True
                return "you moved the mouse"
            return ""

        def fake_plan(goal, img, ctx, hist):
            plan_calls["n"] += 1
            if plan_calls["n"] == 1:
                return {"thought": "Step 1", "action": "click_screen", "args": {"x": 500, "y": 500}}
            return {"action": "done", "summary": "Finished after resume", "evidence": "ok"}

        def run_goal():
            with patch.object(gp, "detect_user_interference", side_effect=fake_detect), \
                 patch.object(gp, "mark_agent_input", return_value=((0, 0), 0)), \
                 patch.object(gp, "snapshot_user_baseline", return_value=((0, 0), 0)), \
                 patch.object(dj, "_emit_watch_notice", side_effect=lambda m, *a, **k: notices.append(m)), \
                 patch.object(dj, "_plan_next_step", side_effect=fake_plan), \
                 patch.object(dj, "run_tool") as mock_rt, \
                 patch.object(dj.nav, "check_final", return_value="verified"), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=123), \
                 patch.object(dj, "_active_window_title", return_value="Chrome"), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_collect_ui_elements", return_value=[]), \
                 patch.object(dj, "_collect_screen_text", return_value=[]), \
                 patch.object(dj.cdp, "is_foreground_cdp", return_value=False), \
                 patch.object(dj.pyautogui, "getAllTitles", return_value=["Chrome"]):
                res, _ = jp._execute_goal(dj, "finish flow", 4)
                result_box["res"] = res
                result_box["rt_calls"] = mock_rt.call_count

        th = threading.Thread(target=run_goal, daemon=True)
        th.start()
        deadline = time.monotonic() + 3.0
        while not gp.is_paused() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(gp.is_paused())
        self.assertTrue(any("Goal paused" in n for n in notices))

        # Resume on user request!
        r = dj.resume_active_goal()
        self.assertTrue(r["ok"])
        self.assertTrue(r["resumed"])
        th.join(timeout=3.0)
        self.assertFalse(th.is_alive())
        self.assertTrue(result_box["res"]["ok"])
        self.assertEqual(result_box["rt_calls"], 0)  # Stale action before pause was skipped, re-scanned fresh!
        self.assertFalse(gp.is_paused())

    def test_double_esc_cancels_paused_goal_immediately(self):
        result_box = {}

        def fake_plan(*a, **k):
            return {"thought": "wait", "action": "click_screen", "args": {"x": 500, "y": 500}}

        def run_goal():
            with patch.object(gp, "detect_user_interference", return_value="you moved the mouse"), \
                 patch.object(gp, "mark_agent_input", return_value=((0, 0), 0)), \
                 patch.object(gp, "snapshot_user_baseline", return_value=((0, 0), 0)), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_plan_next_step", side_effect=fake_plan), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=123), \
                 patch.object(dj, "_active_window_title", return_value="Chrome"), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_collect_ui_elements", return_value=[]), \
                 patch.object(dj, "_collect_screen_text", return_value=[]), \
                 patch.object(dj.cdp, "is_foreground_cdp", return_value=False), \
                 patch.object(dj.pyautogui, "getAllTitles", return_value=["Chrome"]):
                res, _ = jp._execute_goal(dj, "book", 4)
                result_box["res"] = res

        th = threading.Thread(target=run_goal, daemon=True)
        th.start()
        deadline = time.monotonic() + 3.0
        while not gp.is_paused() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(gp.is_paused())
        dj.forget_all_tasks("Double-tap Esc")
        th.join(timeout=3.0)
        self.assertFalse(th.is_alive())
        self.assertTrue(result_box["res"].get("cancelled"))
        self.assertFalse(gp.is_paused())

    def test_tools_registered_and_dispatched(self):
        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        self.assertIn("pause_goal", names)
        self.assertIn("resume_goal", names)
        dj.GOAL_ACTIVE.set()
        pr, _ = jt._dispatch_tool(dj, "pause_goal", {"reason": "user asked"})
        self.assertTrue(pr["ok"])
        self.assertTrue(gp.is_paused())
        rr, _ = jt._dispatch_tool(dj, "resume_goal", {})
        self.assertTrue(rr["ok"])
        self.assertFalse(gp.is_paused())


if __name__ == "__main__":
    unittest.main()
