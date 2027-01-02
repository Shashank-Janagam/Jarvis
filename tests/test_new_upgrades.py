"""Unit tests for native host, hotkeys/wake-word, WhatsApp digest, Decisions triage, and onboarding wizard."""
from __future__ import annotations

import io
import json
import os
import pathlib
import struct
import sys
import tempfile
import tkinter as tk
import types
import unittest
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_decisions as dec
import jarvis_downloads as dl
import jarvis_file_index as fi
import jarvis_hotkeys as hk
import jarvis_native_host as nh
import jarvis_notifications as nm
import jarvis_onboarding as ob
import jarvis_planner as jp
import jarvis_state as st
import jarvis_tools as jt
import jarvis_whatsapp as wa


class NativeHostTests(unittest.TestCase):
    def test_normalize_and_stdio_protocol(self):
        eid = "a" * 32
        self.assertEqual(nh.normalize_extension_id(f"chrome-extension://{eid}/"), eid)
        self.assertEqual(nh.normalize_extension_id(eid.upper()), eid)
        self.assertEqual(nh.normalize_extension_id("bad-id"), "")

        self.assertEqual(nh.handle_request({"type": "ping"}), {"ok": True, "pong": True})
        with patch.object(nh.ext_bridge, "get_or_create_bridge_token", return_value=("tok123", pathlib.Path("x"))):
            res = nh.handle_request({"type": "get_token"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["token"], "tok123")
        self.assertFalse(nh.handle_request({"type": "nope"})["ok"])

        buf = io.BytesIO()
        nh._write_message(buf, {"type": "get_token"})
        buf.seek(0)
        self.assertEqual(nh._read_message(buf), {"type": "get_token"})
        self.assertIsNone(nh._read_message(io.BytesIO(struct.pack("<I", 0))))

    def test_install_native_host_without_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            mfile = pathlib.Path(tmp) / "com.jarvis.dom_bridge.json"
            bad = nh.install_native_host("too-short", manifest_file=mfile, register_registry=False)
            self.assertFalse(bad["ok"])
            self.assertFalse(mfile.exists())

            eid = "bcdefghijklmnopabcdefghijklmnopa"
            ok = nh.install_native_host(eid, manifest_file=mfile, register_registry=False)
            self.assertTrue(ok["ok"])
            data = json.loads(mfile.read_text(encoding="utf-8"))
            self.assertEqual(data["name"], nh.HOST_NAME)
            self.assertEqual(data["type"], "stdio")
            self.assertEqual(data["allowed_origins"], [f"chrome-extension://{eid}/"])
            self.assertTrue(pathlib.Path(data["path"]).is_file())


class HotkeysAndWakeWordTests(unittest.TestCase):
    def test_parse_hotkey(self):
        parsed = hk.parse_hotkey("Ctrl+Alt+J")
        self.assertIsNotNone(parsed)
        mods, vk = parsed
        self.assertTrue(mods & hk.MOD_CONTROL)
        self.assertTrue(mods & hk.MOD_ALT)
        self.assertEqual(vk, ord("J"))

        mods2, vk2 = hk.parse_hotkey("Win+Space")
        self.assertTrue(mods2 & hk.MOD_WIN)
        self.assertEqual(vk2, 0x20)

        mods3, vk3 = hk.parse_hotkey("Alt+Space")
        self.assertTrue(mods3 & hk.MOD_ALT)
        self.assertFalse(mods3 & hk.MOD_CONTROL)
        self.assertEqual(vk3, 0x20)

        import overlay as ov
        fake_ui = types.SimpleNamespace(closing=False, session=None, start=lambda: setattr(fake_ui, "started", True), started=False)
        ov.Overlay.toggle_pause(fake_ui)
        self.assertTrue(fake_ui.started)

        stop_ev = dj.threading.Event()
        fake_ui.session = types.SimpleNamespace(stop=stop_ev)
        fake_ui.started = False
        ov.Overlay.toggle_pause(fake_ui)
        self.assertTrue(stop_ev.is_set())
        ov.Overlay.toggle_pause(fake_ui)  # Mid-stop must not start a duplicate session.
        self.assertFalse(fake_ui.started)

        self.assertIsNone(hk.parse_hotkey("J"))
        self.assertIsNone(hk.parse_hotkey("Ctrl+Alt"))
        self.assertIsNone(hk.parse_hotkey("Ctrl+BogusKey"))

    def test_wake_word_matching(self):
        self.assertEqual(hk.match_wake_word("Hey Jarvis, open Notepad"), (True, "open notepad"))
        self.assertEqual(hk.match_wake_word("uh ok jarvis check downloads"), (True, "check downloads"))
        self.assertEqual(hk.match_wake_word("Jarvis"), (True, ""))
        self.assertEqual(hk.match_wake_word("open notepad please"), (False, ""))

        with patch.dict(os.environ, {"JARVIS_WAKE_WORD": "1"}):
            self.assertTrue(hk.is_wake_word_enabled())
        with patch.dict(os.environ, {"JARVIS_WAKE_WORD": "0"}):
            self.assertFalse(hk.is_wake_word_enabled())

    def test_double_tap_esc_and_emergency_stop(self):
        det = hk.DoubleTapDetector(window_s=0.55, debounce_s=0.05, cooldown_s=0.8)
        self.assertFalse(det.record_press(1.00))
        self.assertFalse(det.record_press(1.02))  # debounce ignored
        self.assertTrue(det.record_press(1.30))   # 2nd tap fires!
        self.assertFalse(det.record_press(1.45))  # cooldown suppresses triple tap
        self.assertFalse(det.record_press(2.50))  # new first tap after cooldown
        self.assertFalse(det.record_press(3.30))  # outside window -> treated as new first tap
        self.assertTrue(det.record_press(3.60))   # fires cleanly again

        with patch.object(dj, "stop_active_task", return_value={"ok": True, "stopped_goal": True, "stopped_watch": False}) as mock_stop, \
             patch.object(dj.hotkeys_mod, "release_stuck_keys", return_value=[0x11]) as mock_rel, \
             patch.object(dj, "_clear_file_matches") as mock_clr, \
             patch.object(dj, "_emit_watch_notice") as mock_notice:
            res = dj.emergency_stop("Double-tap Esc")
            mock_stop.assert_called_once_with("Double-tap Esc")
            mock_rel.assert_called_once()
            mock_clr.assert_called_once()
            mock_notice.assert_called_once()
            self.assertEqual(res["released_keys"], [0x11])

    def test_forget_all_tasks_wipes_watch_memory_jobs_and_resets_state(self):
        old_ev = dj.threading.Event()
        with dj._WATCH_LOCK:
            old_gen = dj._WATCH_GEN
            dj._WATCH_JOBS["mummy"] = {"contact": "Mummy", "goal": "reply", "gen": old_gen, "stop_event": old_ev, "thread": None}
            dj._WATCH_MEMORY["mummy"] = {"transcript": [{"role": "Mummy", "text": "hi"}], "updated_ts": 9999999999.0}
            dj._WATCH_CONTACT = "Mummy"
            dj._WATCH_GOAL = "reply"
            dj._WATCH_STOP_EVENT = old_ev
        dj.WATCH_ACTIVE.set()
        dj.WATCH_CANCEL.clear()
        dj.push_live_hint("stale task hint")
        dj._schedule_load_resume("loading", "old goal", "Chrome", min_wait=0.5)
        dj._LAST_MEDIA_INTENT = "play"
        dj._LAST_SCROLL_INTENT = "down"
        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            store.set_watch_memory({"mummy": {"transcript": [{"role": "me", "text": "old"}], "updated_ts": 9999999999.0}})
            with patch.object(dj, "state_store", types.SimpleNamespace(STATE=store)), \
                 patch.object(dj, "stop_active_task", return_value={"ok": True, "stopped_goal": False, "stopped_watch": True, "stopped_watches": 1, "hook_called": True}), \
                 patch.object(dj.modes_mod, "clear_bg_tab") as mock_bg_clr:
                res = dj.forget_all_tasks("Double-tap Esc")
            self.assertEqual(res["forgotten_watches"], 1)
            self.assertEqual(res["forgotten_watch_memory"], 1)
            self.assertTrue(old_ev.is_set())
            self.assertGreater(dj._WATCH_GEN, old_gen)
            self.assertEqual(dj._WATCH_JOBS, {})
            self.assertEqual(dj._WATCH_MEMORY, {})
            self.assertEqual(dj._WATCH_CONTACT, "")
            self.assertEqual(dj._WATCH_GOAL, "")
            self.assertIsNone(dj._WATCH_STOP_EVENT)
            self.assertFalse(dj.WATCH_ACTIVE.is_set())
            self.assertTrue(dj.WATCH_CANCEL.is_set())
            self.assertIsNone(dj._PENDING_LOAD_RESUME)
            self.assertIsNone(dj._take_pending_mode_hint())
            self.assertEqual(dj._LAST_MEDIA_INTENT, "")
            self.assertEqual(dj._LAST_SCROLL_INTENT, "")
            self.assertEqual(store.get_watch_memory(), {})
            mock_bg_clr.assert_called_once()
        dj.WATCH_CANCEL.clear()

    def test_stop_active_task_cancels_all_without_exiting(self):
        called_kseqs = []

        def fake_hook(kseq):
            called_kseqs.append(kseq)

        dj.GOAL_ACTIVE.clear()
        dj.GOAL_CANCEL.clear()
        dj.APP_EXIT.clear()
        dj.WATCH_ACTIVE.clear()
        dj.WATCH_CANCEL.clear()
        dj._schedule_load_resume("loading", "open app", "Chrome", min_wait=0.5)
        dj.set_active_cancel_hook(fake_hook)
        before_seq = dj._KILL_SEQ
        try:
            with patch.object(dj.nav.WATCHES, "handle", return_value={"ok": True, "stopped": 2}) as mock_nw, \
                 patch.object(dj.nav.PREP, "invalidate") as mock_prep:
                res = dj.stop_active_task("Double-tap Esc")
            self.assertTrue(res["ok"])
            self.assertTrue(dj.GOAL_CANCEL.is_set())
            self.assertFalse(dj.APP_EXIT.is_set())
            self.assertEqual(res["stopped_watches"], 2)
            self.assertTrue(res["hook_called"])
            self.assertEqual(called_kseqs, [before_seq + 1])
            self.assertIsNone(dj._PENDING_LOAD_RESUME)
            mock_nw.assert_called_once_with(dj, "stop_watch", {})
            mock_prep.assert_called_once()
        finally:
            dj.clear_active_cancel_hook(fake_hook)
            dj.GOAL_CANCEL.clear()
            dj.WATCH_CANCEL.clear()

    def test_run_tool_and_planner_honor_kill_seq_and_interrupted(self):
        dj.GOAL_CANCEL.clear()
        dj.APP_EXIT.clear()
        dj.GOAL_ACTIVE.clear()

        # Stale goal_kill_seq must return cancelled immediately without clearing GOAL_CANCEL.
        dj.GOAL_CANCEL.set()
        dj.nav.LOCAL.goal_kill_seq = dj._KILL_SEQ - 1
        try:
            res, img = jp._execute_goal(dj, "book tickets", 3)
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("cancelled"))
            self.assertIsNone(img)
            self.assertTrue(dj.GOAL_CANCEL.is_set())
        finally:
            dj.nav.LOCAL.goal_kill_seq = None
            dj.GOAL_CANCEL.clear()

        # InterruptedError from planner must return cancelled=True, NOT planner_unavailable=True.
        with patch.object(dj, "_plan_next_step", side_effect=InterruptedError("Goal cancelled")), \
             patch.object(dj, "_uia_fg_hwnd", return_value=123), \
             patch.object(dj, "_active_window_title", return_value="Chrome"), \
             patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
             patch.object(dj, "_collect_ui_elements", return_value=[]), \
             patch.object(dj, "_collect_screen_text", return_value=[]), \
             patch.object(dj.cdp, "is_foreground_cdp", return_value=False), \
             patch.object(dj.pyautogui, "getAllTitles", return_value=["Chrome"]):
            res2, _ = jp._execute_goal(dj, "book tickets", 3)
            self.assertFalse(res2["ok"])
            self.assertTrue(res2.get("cancelled"))
            self.assertFalse(res2.get("planner_unavailable", False))

        # run_tool must abort if kill seq bumps while acquiring nav.DESKTOP.
        class _AcquireAndKillLock:
            def acquire(self, timeout=-1):
                dj._bump_kill_seq()
                return True

            def release(self):
                pass

        with patch.object(dj.nav, "DESKTOP", _AcquireAndKillLock()), \
             patch.object(dj, "_dispatch_tool") as mock_disp:
            res3, _ = dj.run_tool("click_ui_element", {"name": "Submit"})
            self.assertFalse(res3["ok"])
            self.assertTrue(res3.get("cancelled"))
            mock_disp.assert_not_called()


class WhatsAppDigestTests(unittest.TestCase):
    def test_parse_unread_rows_redacts_and_filters_file_requests(self):
        rows = [
            {"name": "2 unread messages Mummy 10:15 AM Can you send my resume pdf?"},
            {"name": "2 unread messages Mummy 10:15 AM duplicate row"},
            {"name": "1 unread message Bank Alert 09:30 AM Your OTP is 482910 for login"},
            {"name": "Unread Sai Teja Yesterday Call me later"},
            {"name": "Normal Friend 08:00 AM No badge here"},
        ]
        all_items = wa.parse_unread_sidebar_rows(rows, downloads_mod=dl, file_index=fi)
        self.assertEqual(len(all_items), 3)
        self.assertEqual(all_items[0]["sender"], "Mummy")
        self.assertEqual(all_items[0]["unread_count"], 2)
        self.assertTrue(all_items[0]["asked_for_file"])
        self.assertNotIn("482910", all_items[1]["preview"])
        self.assertEqual(all_items[2]["sender"], "Sai Teja")
        self.assertEqual(all_items[2]["unread_count"], 1)

        only_files = wa.parse_unread_sidebar_rows(rows, filter_file_requests=True, downloads_mod=dl, file_index=fi)
        self.assertEqual(len(only_files), 1)
        self.assertEqual(only_files[0]["sender"], "Mummy")

    def test_tool_registered_and_dispatched(self):
        tool_names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        self.assertIn("whatsapp_digest", tool_names)

        fake_win = types.SimpleNamespace(_hWnd=0, title="WhatsApp")
        with patch.object(dj, "_find_desktop_app_window", return_value=fake_win), \
             patch.object(dj, "_find_chat_sidebar_cached", return_value=[
                 {"name": "3 unread messages Ravi 11:00 PM please share the resume pdf"},
             ]):
            res, img = jt._dispatch_tool(dj, "whatsapp_digest", {"filter_file_requests": True})
            self.assertIsNone(img)
            self.assertTrue(res["ok"])
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["unread_chats"][0]["sender"], "Ravi")


class DecisionsTriageTests(unittest.TestCase):
    def test_safe_popup_firewall(self):
        for unsafe in ("OK", "Accept", "Accept all", "Allow", "Yes", "Confirm", "Buy now", "Delete", "Install update", "Continue"):
            self.assertFalse(dec.is_safe_popup_dismiss_button(unsafe), unsafe)
        for safe in ("No thanks", "Maybe later", "Not now", "Got it", "Dismiss", "Reject all", "Essential only"):
            self.assertTrue(dec.is_safe_popup_dismiss_button(safe), safe)

    def test_triage_notification_and_popup(self):
        with patch.object(dec, "call_decisions", return_value=(
            {"priority": {"choice": "noise", "confidence": 0.91}, "is_spam": {"noul": 0.89}},
            "gemini-decision-2",
        )):
            res = dec.triage_notification_fast("Chrome", "Shop", "Huge 50% off sale today!", ["k"])
            self.assertEqual(res["priority"], "noise")
            self.assertGreaterEqual(res["is_spam"], 0.8)

        with patch.object(dec, "call_decisions", return_value=(
            {"priority": {"choice": "urgent", "confidence": 0.40}, "is_spam": {"noul": 0.1}},
            "gemini-decision-2",
        )):
            self.assertIsNone(dec.triage_notification_fast("App", "User", "hi", ["k"]))

        # Popup with only unsafe buttons must NOT even hit call_decisions.
        with patch.object(dec, "call_decisions") as mock_call:
            self.assertIsNone(dec.triage_popup_fast("Checkout", "Confirm order?", ["OK", "Accept", "Pay"], ["k"]))
            mock_call.assert_not_called()

        with patch.object(dec, "call_decisions", return_value=(
            {"action": {"choice": "dismiss_0", "confidence": 0.94}, "safe_to_dismiss": {"noul": 0.96}},
            "gemini-decision-2",
        )):
            pop = dec.triage_popup_fast("Chrome", "Take a tour?", ["Not now", "Start tour"], ["k"])
            self.assertEqual(pop["action"], "dismiss")
            self.assertEqual(pop["button"], "Not now")

    def test_notification_monitor_triage_skips_otp(self):
        mon = nm.NotificationMonitor()
        base = [{"id": "1", "source": "App", "labels": ["Init"]}]
        self.assertEqual(mon.poll_new(base, keys=["k"]), [])

        fresh = [
            {"id": "2", "source": "WhatsApp", "labels": ["WhatsApp", "PromoBot", "Special update for you"]},
            {"id": "3", "source": "Messages", "labels": ["Bank", "Your OTP is 123456"]},
        ]

        def fake_tri(app, sender, msg, keys):
            return {"priority": "noise", "confidence": 0.95, "is_spam": 0.92, "model": "gemini-decision-2"}

        with patch.object(dec, "triage_notification_fast", side_effect=fake_tri) as mock_tri:
            alerts = mon.poll_new(base + fresh, keys=["k"])
            # OTP must NEVER be sent to cloud triage and must stay urgent.
            self.assertEqual(mock_tri.call_count, 1)
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0]["category"], "security_otp")
            self.assertEqual(alerts[0]["priority"], "urgent")


class OnboardingWizardTests(unittest.TestCase):
    def test_wizard_renders_all_three_steps_and_saves_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            root = tk.Tk()
            root.withdraw()
            try:
                with patch.object(st, "STATE", store), \
                     patch.object(ob.jarvis_config, "load_gemini_keys", return_value=["dummy"]):
                    self.assertTrue(ob.needs_onboarding())
                    wiz = ob.OnboardingWizard(parent=root)
                    self.assertEqual(wiz._step, 0)
                    wiz._next()
                    self.assertEqual(wiz._step, 1)
                    wiz._next()
                    self.assertEqual(wiz._step, 2)
                    wiz._finish()
                    self.assertFalse(ob.needs_onboarding())
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
