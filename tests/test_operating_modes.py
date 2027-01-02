"""Unit tests for Drive and Background operating modes including hidden Chrome tab routing."""
from __future__ import annotations

import pathlib
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

import desktop_jarvis as dj
import jarvis_modes as jm
import jarvis_planner as jp
import jarvis_state as st


class OperatingModesTests(unittest.TestCase):
    def setUp(self) -> None:
        jm.set_mode("drive")
        jm.clear_bg_tab()
        dj.GOAL_CANCEL.clear()
        dj.GOAL_ACTIVE.clear()
        dj.APP_EXIT.clear()

    def tearDown(self) -> None:
        jm.set_mode("drive")
        jm.clear_bg_tab()
        dj.GOAL_CANCEL.clear()
        dj.GOAL_ACTIVE.clear()

    def test_only_drive_and_background_supported(self):
        self.assertEqual(jm.MODES, ("drive", "background"))
        self.assertEqual(jm.normalize_mode("BG mode"), "background")
        self.assertEqual(jm.normalize_mode("full control"), "drive")
        self.assertIsNone(jm.normalize_mode("dry_run"))
        self.assertIsNone(jm.normalize_mode("dry-run"))
        self.assertIsNone(jm.normalize_mode("guide"))
        self.assertFalse(jm.set_mode("dry_run")["ok"])
        self.assertFalse(jm.set_mode("guide")["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            with patch.object(st, "STATE", store), \
                 patch.object(dj, "state_store", types.SimpleNamespace(STATE=store)), \
                 patch.object(dj, "push_live_hint") as mock_hint:
                res = dj.set_operating_mode("background")
                self.assertTrue(res["ok"])
                self.assertEqual(res["mode"], "background")
                self.assertEqual(store.get_runtime_prefs()["operating_mode"], "background")
                mock_hint.assert_called_once()
                # Legacy persisted dry_run/guide values fall back safely to drive.
                store.update_ui_prefs(operating_mode="guide")
                self.assertEqual(store.get_runtime_prefs()["operating_mode"], "drive")
                # Switching back to drive clears any pinned hidden tab.
                jm.set_bg_tab("42", "https://in.bookmyshow.com")
                dj.set_operating_mode("drive")
                self.assertEqual(jm.get_bg_tab_id(), "")

    def test_infer_goal_url_and_hidden_tab_open(self):
        homes = dj.cdp.cdp.SITE_HOME_URLS
        searches = dj.cdp.cdp.SITE_SEARCH_URLS
        self.assertEqual(jm.infer_goal_url("Book tickets for Myssa on BookMyShow", homes, searches), "https://in.bookmyshow.com")
        self.assertEqual(jm.infer_goal_url("Check Azure VM status", homes, searches), "https://portal.azure.com")
        self.assertEqual(jm.infer_goal_url("Open https://example.com/deals", homes, searches), "https://example.com/deals")
        self.assertIn("amazon.in/s?k=wireless+earbuds", jm.infer_goal_url("search wireless earbuds on amazon", homes, searches))

        jm.set_mode("background")
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj.cdp, "navigate", return_value={"ok": True, "tab_id": "99", "url": "https://in.bookmyshow.com", "background": True}) as mock_nav:
            res, img = dj.run_tool("open_app", {"name": "bookmyshow"})
            self.assertTrue(res["ok"])
            self.assertTrue(res["background_tab"])
            self.assertIsNone(img)
            self.assertEqual(jm.get_bg_tab_id(), "99")
            mock_nav.assert_called_once_with("https://in.bookmyshow.com", tab_id="", background=True)

    def test_planner_drives_hidden_bg_tab_without_touching_youtube(self):
        jm.set_mode("background")
        seen_contexts = []

        def fake_plan(goal, img, ctx, hist):
            seen_contexts.append((img, dict(ctx)))
            if len(seen_contexts) == 1:
                return {"thought": "Click movie", "action": "cdp_click", "args": {"target": "Mysaa"}}
            return {"action": "done", "summary": "Opened Mysaa", "evidence": "Mysaa page visible in DOM"}

        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj.cdp, "navigate", return_value={
                 "ok": True, "tab_id": "77", "url": "https://in.bookmyshow.com", "title": "BookMyShow",
                 "items": [{"id": "1", "label": "Mysaa", "role": "link", "x": 200, "y": 300}], "text_excerpt": "Recommended Movies",
                 "ready_state": "complete", "has_canvas": False, "is_loading": False, "needs_vision": False,
             }) as mock_nav, \
             patch.object(dj.cdp, "snapshot", return_value={
                 "ok": True, "tab_id": "77", "url": "https://in.bookmyshow.com/mysaa", "title": "Mysaa",
                 "items": [{"id": "2", "label": "Book tickets", "role": "button", "x": 300, "y": 400}], "text_excerpt": "Mysaa details",
                 "ready_state": "complete", "has_canvas": False, "is_loading": False, "needs_vision": False,
             }), \
             patch.object(dj, "run_tool", return_value=({
                 "ok": True, "tab_id": "77", "url": "https://in.bookmyshow.com/mysaa", "title": "Mysaa",
                 "items": [{"id": "2", "label": "Book tickets", "role": "button", "x": 300, "y": 400}], "text_excerpt": "Mysaa details",
                 "ready_state": "complete", "has_canvas": False, "is_loading": False, "needs_vision": False,
             }, None)) as mock_rt, \
             patch.object(dj, "capture_screen_jpeg_b64", side_effect=AssertionError("Must never screenshot YouTube!")), \
             patch.object(dj, "_plan_next_step", side_effect=fake_plan), \
             patch.object(dj.nav, "check_final", return_value="Verified DOM"), \
             patch.object(dj, "_uia_fg_hwnd", side_effect=[100, 200, 300, 400]), \
             patch.object(dj, "_active_window_title", side_effect=["YouTube - Google Chrome", "Antigravity IDE", "YouTube - Google Chrome", "YouTube - Google Chrome"]), \
             patch.object(dj.pyautogui, "getAllTitles", return_value=["YouTube - Google Chrome"]):
            gres, _ = jp._execute_goal(dj, "Open Mysaa on BookMyShow", 4)
            self.assertTrue(gres["ok"])
            mock_nav.assert_called_once_with("https://in.bookmyshow.com", background=True)
            mock_rt.assert_called_once_with("cdp_click", {"target": "Mysaa"})
            # Planner NEVER received a screenshot of YouTube and always received background_mode=True.
            self.assertTrue(all(img is None for img, _ in seen_contexts))
            self.assertTrue(all(ctx.get("background_mode") is True for _, ctx in seen_contexts))

    def test_planner_stops_cleanly_on_hidden_canvas_seat_map(self):
        jm.set_mode("background")
        jm.set_bg_tab("88", "https://in.bookmyshow.com/seat-layout")
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj.cdp, "snapshot", return_value={
                 "ok": True, "tab_id": "88", "url": "https://in.bookmyshow.com/seat-layout", "title": "Select Seats",
                 "items": [], "text_excerpt": "", "ready_state": "complete",
                 "has_canvas": True, "is_loading": False, "needs_vision": True,
             }), \
             patch.object(dj, "capture_screen_jpeg_b64", side_effect=AssertionError("Must never screenshot active tab!")), \
             patch.object(dj, "_uia_fg_hwnd", return_value=100), \
             patch.object(dj, "_active_window_title", return_value="YouTube - Google Chrome"):
            gres, img = jp._execute_goal(dj, "Pick 2 seats on BookMyShow", 4)
            self.assertFalse(gres["ok"])
            self.assertTrue(gres["background_blocked"])
            self.assertTrue(gres["needs_foreground"])
            self.assertEqual(gres["tab_id"], "88")
            self.assertIsNone(img)

    def test_background_mode_tiers_and_honest_refusal(self):
        jm.set_mode("background")
        self.assertIsNone(jm.try_background_action(dj, "cdp_click", {"target": "Submit"}))

        fake_invoke = MagicMock()
        fake_ctrl = MagicMock()
        fake_ctrl.Name = "OK"
        fake_ctrl.GetInvokePattern.return_value = fake_invoke
        with patch.object(jm, "_uia_find_in_hwnd", return_value=fake_ctrl), \
             patch.object(jm, "capture_window_printwindow_b64", return_value=None), \
             patch.object(jm, "_get_window_title", return_value="Notepad"), \
             patch.object(dj, "_uia_fg_hwnd", return_value=555), \
             patch.object(dj, "_dispatch_tool") as mock_disp:
            res, _ = dj.run_tool("click_ui_element", {"name": "OK"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["background_method"], "uia:GetInvokePattern.Invoke")
            fake_invoke.Invoke.assert_called_once()
            mock_disp.assert_not_called()

        with patch.object(jm, "_get_window_class", return_value="Chrome_WidgetWin_1"):
            self.assertFalse(jm.is_postmessage_safe_window(123))
            blocked, _ = jm.try_background_action(dj, "click_screen", {"x": 100, "y": 100}, target_hwnd=123)
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["background_blocked"])
            self.assertTrue(blocked["needs_foreground"])
        with patch.object(jm, "_get_window_class", return_value="Notepad"):
            self.assertTrue(jm.is_postmessage_safe_window(124))

        with patch.object(dj, "_uia_fg_hwnd", return_value=777), \
             patch.object(jm, "_get_window_title", return_value="VS Code"):
            refused, _ = dj.run_tool("press_hotkey", {"keys": ["ctrl", "p"]})
            self.assertFalse(refused["ok"])
            self.assertTrue(refused["needs_foreground"])

    def test_background_password_control_is_refused(self):
        pw_ctrl = MagicMock()
        pw_ctrl.IsPassword = True
        pw_ctrl.Name = "Password"
        self.assertTrue(jm._is_password_control(pw_ctrl))

        normal_ctrl = MagicMock()
        normal_ctrl.IsPassword = False
        normal_ctrl.Name = "Search"
        self.assertFalse(jm._is_password_control(normal_ctrl))

    def test_whatsapp_web_background_send_routing(self):
        jm.set_mode("background")
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj.EXT_BRIDGE, "send_whatsapp_web", return_value={
                 "ok": True, "sent": True, "submission_verified": True, "tab_id": "55",
                 "background": True, "via": "whatsapp_web_background", "active_header": "Mummy",
             }) as mock_wa, \
             patch.object(dj, "_dispatch_tool") as mock_disp:
            res, img = dj.run_tool("send_chat_message", {"contact": "Mummy", "message": "hi"})
            self.assertTrue(res["ok"])
            self.assertTrue(res["sent"])
            self.assertEqual(res["via"], "whatsapp_web_background")
            self.assertEqual(jm.get_bg_tab_id(), "55")
            self.assertIsNone(img)
            mock_wa.assert_called_once_with("Mummy", "hi", send=True)
            mock_disp.assert_not_called()

        # Non-WhatsApp desktop chat refuses cleanly in background mode.
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj, "_uia_fg_hwnd", return_value=100), \
             patch.object(jm, "_get_window_title", return_value="YouTube"):
            res2, _ = dj.run_tool("send_chat_message", {"contact": "Mummy", "message": "hi", "app": "discord"})
            self.assertFalse(res2["ok"])
            self.assertTrue(res2["needs_foreground"])
            self.assertIn("WhatsApp Web only", res2["error"])

        # Disconnected extension reports a clear actionable reason.
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=False), \
             patch.object(dj, "_uia_fg_hwnd", return_value=100), \
             patch.object(jm, "_get_window_title", return_value="YouTube"):
            res3, _ = dj.run_tool("send_chat_message", {"contact": "Mummy", "message": "hi", "app": "whatsapp"})
            self.assertFalse(res3["ok"])
            self.assertIn("NOT connected", res3["error"])

    def test_whatsapp_web_background_watch_chat(self):
        jm.set_mode("background")
        # Background mode allows watch_chat through when extension is connected.
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True):
            self.assertIsNone(jm.try_background_action(dj, "watch_chat", {"contact": "Mummy", "goal": "reply"}))

        # Worker baselines old incoming message, replies once to a genuinely new incoming message, and exits cleanly.
        reads = iter([
            {"ok": True, "tab_id": "55", "header_matched": True, "last_incoming_id": "m1", "last_incoming": "Old msg", "messages": [{"dir": "in", "text": "Old msg", "id": "m1"}]},
            {"ok": True, "tab_id": "55", "header_matched": True, "last_incoming_id": "m2", "last_incoming": "Ekkada unnav?", "messages": [{"dir": "in", "text": "Ekkada unnav?", "id": "m2"}]},
        ])
        sent = []
        stop_ev = dj.threading.Event()
        with patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
             patch.object(dj.EXT_BRIDGE, "read_whatsapp_web", side_effect=lambda *a, **k: next(reads)), \
             patch.object(dj.EXT_BRIDGE, "send_whatsapp_web", side_effect=lambda c, m, send=True: (sent.append((c, m)), {"ok": True, "sent": True})[1]), \
             patch.object(dj, "_call_planner_json", return_value={"action": "reply", "reply_text": "Intlo ne unna amma!"}), \
             patch.object(dj, "_sleep_cancelable", return_value=False), \
             patch.object(dj, "_emit_watch_notice"):
            dj._watch_chat_worker(
                contact="Mummy",
                goal="Reply warmly in Tenglish",
                max_replies=1,
                poll_seconds=1.2,
                stop_event=stop_ev,
                my_gen=dj._WATCH_GEN,
                job_key="",
            )
        self.assertEqual(sent, [("Mummy", "Intlo ne unna amma!")])

    def test_main_aliases_desktop_jarvis_module(self):
        src = pathlib.Path("desktop_jarvis.py").read_text(encoding="utf-8")
        marker = 'if __name__ == "__main__":'
        idx = src.index(marker)
        tail = src[idx:idx + 500]
        self.assertIn('sys.modules["desktop_jarvis"] = sys.modules[__name__]', tail)

    def test_voice_instant_commands(self):
        self.assertEqual(dj._local_instant_command(["background mode"], include_open=True), ("set_operating_mode", {"mode": "background"}, "mode:background"))
        self.assertEqual(dj._local_instant_command(["back to drive mode"], include_open=True), ("set_operating_mode", {"mode": "drive"}, "mode:drive"))
        self.assertIsNone(dj._local_instant_command(["dry run mode"], include_open=True))
        self.assertIsNone(dj._local_instant_command(["guide mode"], include_open=True))


if __name__ == "__main__":
    unittest.main()
