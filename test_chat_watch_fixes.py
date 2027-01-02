"""Offline regression tests for chat monitoring & auto-reply (including background window switching)."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import desktop_jarvis as dj


class ChatWatchFixesTests(unittest.TestCase):
    def test_watch_cancel_utterance_ignores_conditional_phrases(self):
        for keep_alive in (
            "monitor Mummy chat and reply until she says stop",
            "watch Saiteja chat, don't stop replying",
            "reply casually until he says stop",
            "stop when she says bye",
            "never stop watching Mummy",
            "if he says cancel, ask why",
        ):
            self.assertFalse(dj._is_watch_cancel_utterance(keep_alive), keep_alive)

        for should_stop in (
            "stop",
            "Stop watching",
            "Jarvis stop monitoring",
            "stop chat monitoring",
            "cancel monitoring",
            "aapu",
            "ruko",
            "never mind",
            "please stop auto reply",
        ):
            self.assertTrue(dj._is_watch_cancel_utterance(should_stop), should_stop)

    def test_header_matches_whatsapp_contact_info_prefix_and_rejects_wrong_contact(self):
        fake_win = SimpleNamespace(left=0, top=0, width=2880, height=1704)
        fake_elements = [
            {"name": "Minimize", "type": "Button", "cx": 2663, "cy": 45},
            {"name": "Contact info Mummy", "type": "Button", "cx": 1631, "cy": 127},
            {"name": "Video call", "type": "Button", "cx": 2512, "cy": 126},
        ]
        with patch.object(dj.pyautogui, "getActiveWindow", return_value=fake_win), \
             patch.object(dj, "_uia_fg_hwnd", return_value=123), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=False), \
             patch.object(dj, "_collect_ui_elements", return_value=fake_elements), \
             patch.object(dj.ImageGrab, "grab", side_effect=AssertionError("Should verify via UIA without OCR")):
            ok_mummy, hdr = dj._verify_chat_header_matches("Mummy", 2880, 1800)
            self.assertTrue(ok_mummy)
            self.assertIn("Contact info Mummy", hdr)
        with patch.object(dj.pyautogui, "getActiveWindow", return_value=fake_win), \
             patch.object(dj, "_uia_fg_hwnd", return_value=123), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=False), \
             patch.object(dj, "_collect_ui_elements", return_value=fake_elements), \
             patch.object(dj, "_ocr_extract_lines", return_value=[]):
            ok_wrong, _ = dj._verify_chat_header_matches("Saiteja", 2880, 1800)
            self.assertFalse(ok_wrong)

    def test_collect_chat_thread_lines_ignores_left_sidebar(self):
        fake_win = SimpleNamespace(left=0, top=0, width=2880, height=1704)
        fake_root = SimpleNamespace(Exists=lambda *a: True)
        fake_pool = [
            ("Other contact typing message", "TextControl", 300, 600),
            ("Contact info Mummy", "ButtonControl", 1631, 127),
            ("Ala unnavv", "TextControl", 1100, 1400),
            ("Type a message to Mummy", "EditControl", 1500, 1635),
        ]
        with patch.object(dj.pyautogui, "getActiveWindow", return_value=fake_win), \
             patch.object(dj, "_uia_fg_hwnd", return_value=123), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=False), \
             patch.object(dj, "_uia_root", return_value=fake_root), \
             patch.object(dj, "_browser_document_root", return_value=None), \
             patch.object(dj, "_uia_find_all_cached", return_value=fake_pool), \
             patch.object(dj, "_ocr_extract_lines", return_value=[]):
            lines = dj._collect_chat_thread_lines(2880, 1800)
        self.assertEqual(lines, ["Ala unnavv"])

    def test_focus_chat_input_deep_edit_fallback(self):
        fake_win = SimpleNamespace(left=0, top=0, width=2880, height=1704)
        fake_elements = [
            {"name": "Search or start a new chat", "type": "Edit", "cx": 350, "cy": 250},
            {"name": "Type a message to Mummy", "type": "Edit", "cx": 1500, "cy": 1635},
        ]
        with patch.object(dj.pyautogui, "size", return_value=(2880, 1800)), \
             patch.object(dj.pyautogui, "getActiveWindow", return_value=fake_win), \
             patch.object(dj, "_find_ui_elements_by_name", return_value=[]), \
             patch.object(dj, "_uia_fg_hwnd", return_value=123), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=False), \
             patch.object(dj, "_collect_ui_elements", return_value=fake_elements), \
             patch.object(dj.pyautogui, "moveTo"), \
             patch.object(dj.pyautogui, "click") as mock_click:
            self.assertTrue(dj._focus_chat_input())
            mock_click.assert_called_once_with(1500, 1635)

    def test_watch_worker_runs_initial_reply_after_chat_becomes_visible(self):
        notices = []
        sent = []
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()
        header_seq = iter([(False, "wrong"), (False, "wrong"), (True, "Contact info Mummy"), (True, "Contact info Mummy")])

        def fake_plan(*args, **kw):
            return {"action": "reply", "incoming_message": "Ala unnavv", "reply_text": "Baagunna amma!"}

        def fake_send(text, **kw):
            sent.append(text)
            stop_ev.set()
            return True, ""

        try:
            with patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_collect_notification_events", return_value=[]), \
                 patch.object(dj, "_verify_chat_header_matches", side_effect=lambda *a: next(header_seq, (True, "Contact info Mummy"))), \
                 patch.object(dj, "_pick_unique_chat_candidate", return_value=(None, [])), \
                 patch.object(dj.pyautogui, "hotkey"), \
                 patch.object(dj.pyautogui, "press"), \
                 patch.object(dj, "_type_unicode_text"), \
                 patch.object(dj, "execute_goal_loop", return_value=({"ok": False}, None)), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["Ala unnavv"]), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_plan_chat_reply", side_effect=fake_plan), \
                 patch.object(dj, "_send_chat_reply", side_effect=fake_send), \
                 patch.object(dj, "_emit_watch_notice", side_effect=notices.append), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **kw: stop_ev.is_set()):
                dj._watch_chat_worker(
                    "Mummy", "Reply warmly in Tenglish", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.WATCH_ACTIVE.clear()

        self.assertEqual(sent, ["Baagunna amma!"])
        self.assertTrue(any("waiting" in n.lower() for n in notices))
        self.assertTrue(any("Replied to Mummy" in n for n in notices))

    def test_background_notification_focuses_whatsapp_replies_and_restores_previous_window(self):
        events_seq = [
            [{"id": "old-1", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "old"]}],
            [{"id": "new-2", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "Dinner done?"]}],
        ]
        idx_box = [0]
        def fake_notifs():
            val = events_seq[min(idx_box[0], len(events_seq) - 1)]
            idx_box[0] += 1
            return val

        wa_win = SimpleNamespace(_hWnd=777, title="WhatsApp", left=0, top=0, width=2880, height=1704)
        events_order = []
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()

        def fake_activate(w):
            events_order.append(("focus_wa", w._hWnd))

        def fake_restore(hwnd):
            events_order.append(("restore", hwnd))
            stop_ev.set()
            return True

        def fake_send(text, **kw):
            events_order.append(("send", text))
            return True, ""

        try:
            with patch.object(dj, "_is_chat_window_active", return_value=False), \
                 patch.object(dj, "_find_chat_app_window", return_value=wa_win), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=555), \
                 patch.object(dj.pyautogui, "position", return_value=SimpleNamespace(x=400, y=300)), \
                 patch.object(dj.pyautogui, "moveTo", side_effect=lambda x, y, **kw: events_order.append(("cursor", x, y))), \
                 patch.object(dj, "_activate_window", side_effect=fake_activate), \
                 patch.object(dj, "_activate_hwnd_safe", side_effect=fake_restore), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_collect_notification_events", side_effect=fake_notifs), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["Dinner done?"]), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_plan_chat_reply", return_value={"action": "reply", "incoming_message": "Dinner done?", "reply_text": "Yes amma!"}), \
                 patch.object(dj, "_send_chat_reply", side_effect=fake_send), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **kw: stop_ev.is_set()):
                dj._watch_chat_worker(
                    "Mummy", "Reply in Tenglish", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.WATCH_ACTIVE.clear()

        self.assertEqual(events_order, [
            ("focus_wa", 777),
            ("send", "Yes amma!"),
            ("restore", 555),
            ("cursor", 400, 300),
        ])

    def test_background_does_not_switch_focus_without_notification(self):
        wa_win = SimpleNamespace(_hWnd=777, title="WhatsApp", left=0, top=0, width=2880, height=1704)
        focused = []
        stop_ev = threading.Event()
        sleep_calls = [0]
        def fake_sleep(*a, **kw):
            sleep_calls[0] += 1
            if sleep_calls[0] >= 4:
                stop_ev.set()
                return True
            return False

        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()
        # Even if background UIA lines churn every tick, NO notification arrived -> ZERO focus steals!
        churn = iter([["online"], ["typing..."], ["19:58 Read"], ["19:59 Read"]])
        try:
            with patch.object(dj, "_is_chat_window_active", return_value=False), \
                 patch.object(dj, "_find_chat_app_window", return_value=wa_win), \
                 patch.object(dj, "_activate_window", side_effect=lambda w: focused.append(w._hWnd)), \
                 patch.object(dj, "_collect_notification_events", return_value=[]), \
                 patch.object(dj, "_collect_chat_thread_lines", side_effect=lambda *a, **kw: next(churn, ["online"])), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_sleep_cancelable", side_effect=fake_sleep):
                dj._watch_chat_worker(
                    "Mummy", "Reply in Tenglish", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.WATCH_ACTIVE.clear()
        self.assertEqual(focused, [])

    def test_background_notification_wrong_header_restores_window(self):
        events_seq = [
            [{"id": "old-1", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "old"]}],
            [{"id": "new-2", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "Hello"]}],
        ]
        idx_box = [0]
        def fake_notifs():
            val = events_seq[min(idx_box[0], len(events_seq) - 1)]
            idx_box[0] += 1
            return val
        wa_win = SimpleNamespace(_hWnd=777, title="WhatsApp", left=0, top=0, width=2880, height=1704)
        calls = []
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()

        def fake_restore(hwnd):
            calls.append(("restore", hwnd))
            stop_ev.set()
            return True

        try:
            with patch.object(dj, "_is_chat_window_active", return_value=False), \
                 patch.object(dj, "_find_chat_app_window", return_value=wa_win), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=888), \
                 patch.object(dj.pyautogui, "position", return_value=SimpleNamespace(x=120, y=220)), \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj, "_activate_window", side_effect=lambda w: calls.append(("focus", w._hWnd))), \
                 patch.object(dj, "_activate_hwnd_safe", side_effect=fake_restore), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(False, "Wrong")), \
                 patch.object(dj, "_pick_unique_chat_candidate", return_value=(None, [])), \
                 patch.object(dj.pyautogui, "hotkey"), \
                 patch.object(dj.pyautogui, "press"), \
                 patch.object(dj, "_type_unicode_text"), \
                 patch.object(dj, "execute_goal_loop", return_value=({"ok": False}, None)), \
                 patch.object(dj, "_collect_notification_events", side_effect=fake_notifs), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["Hi"]), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **kw: stop_ev.is_set()):
                dj._watch_chat_worker(
                    "Mummy", "Reply in Tenglish", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.WATCH_ACTIVE.clear()

        self.assertEqual(calls, [("focus", 777), ("restore", 888)])

    def test_watch_send_file_sends_single_match_and_blocks_ambiguous(self):
        import pathlib
        import tempfile
        import jarvis_file_index as fi

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            f1 = root / "Infosys_resume.pdf"
            f1.write_bytes(b"%PDF-1.4 resume")
            idx = fi.FileIndex()
            idx.enable(db_path=root / "idx.db", allowed_folders=[str(root)])
            idx.scan()

            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Saiteja")), \
                 patch.object(dj, "_find_wa_green_send_button", return_value=None), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
                 patch.object(dj, "_screen_thumb", side_effect=[1, 2, 2, 2, 3]), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj.file_dlg, "run_clipboard_action", autospec=True, return_value={"ok": True}) as mock_paste, \
                 patch.object(dj.pyautogui, "press") as mock_press, \
                 patch.object(dj, "_type_unicode_text") as mock_type:
                mod_fi.INDEX = idx
                ok, info = dj._send_chat_file_reply("Infosys resume", "Saiteja", file_types="pdf", caption="Here it is")
                self.assertTrue(ok)
                self.assertEqual(info, "Infosys_resume.pdf")
                mock_paste.assert_called_once_with(action="paste", file_query=str(f1.resolve()))
                mock_type.assert_called_once()
                mock_press.assert_called_once_with("enter")

            # Two distinct close matches -> refuses to guess and send the wrong file!
            f1.unlink()
            (root / "Infosys_resume_v1.pdf").write_bytes(b"%PDF-1.4 resume v1")
            (root / "Infosys_resume_v2.pdf").write_bytes(b"%PDF-1.4 resume v2 different size")
            idx.scan()
            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj.file_dlg, "run_clipboard_action") as mock_paste:
                mod_fi.INDEX = idx
                ok2, info2 = dj._send_chat_file_reply("Infosys resume", "Saiteja", file_types="pdf")
                self.assertFalse(ok2)
                self.assertTrue(info2.startswith("file_ambiguous:"), info2)
                mock_paste.assert_not_called()

    def test_watch_worker_asks_contact_when_file_is_ambiguous(self):
        sent_replies = []
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()

        def fake_send_reply(text, **kw):
            sent_replies.append(text)
            stop_ev.set()
            return True, ""

        try:
            with patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_collect_notification_events", return_value=[]), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["send intern jd"]), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_plan_chat_reply", return_value={"action": "send_file", "incoming_message": "send intern jd", "file_query": "intern jd"}), \
                 patch.object(dj, "_send_chat_file_reply", return_value=(False, "file_ambiguous:SRE-Intern-JD.pdf, Technical Intern.pdf, Internship JD (3).pdf")), \
                 patch.object(dj, "_send_chat_reply", side_effect=fake_send_reply), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **kw: stop_ev.is_set()):
                dj._watch_chat_worker(
                    "Mummy", "Send requested documents", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.WATCH_ACTIVE.clear()

        self.assertEqual(len(sent_replies), 1)
        self.assertIn("Multiple files match 'intern jd'", sent_replies[0])
        self.assertIn("1) SRE-Intern-JD.pdf", sent_replies[0])
        self.assertIn("2) Technical Intern.pdf", sent_replies[0])

    def test_call_planner_json_falls_back_on_503_and_logs(self):
        import io
        import urllib.error
        from contextlib import redirect_stdout

        with dj._PLANNER_ROUTE_LOCK:
            dj._PLANNER_ROUTE_COOLDOWN.clear()
            dj._PLANNER_RR_CURSOR = 0

        tried_urls = []
        def fake_post(url, body, timeout=25):
            tried_urls.append(url)
            if "dummy-key-1" in url and dj.PLANNER_MODEL in url:
                raise urllib.error.HTTPError(url, 503, "Service Unavailable (UNAVAILABLE: high demand)", None, None)
            return {"action": "wait", "thought": "fallback worked"}

        buf = io.StringIO()
        with patch.object(dj, "load_gemini_keys", return_value=["dummy-key-0", "dummy-key-1"]), \
             patch.object(dj, "_planner_post_json", side_effect=fake_post), \
             patch.object(dj.time, "sleep"), \
             redirect_stdout(buf):
            res = dj._call_planner_json("sys", "img", "prompt")

        self.assertEqual(res["action"], "wait")
        self.assertEqual(len(tried_urls), 2)
        # Model-first: tries PLANNER_MODEL on key #2 before dropping to PLANNER_FALLBACK_MODEL!
        self.assertIn(dj.PLANNER_MODEL, tried_urls[0])
        self.assertIn("dummy-key-1", tried_urls[0])
        self.assertIn(dj.PLANNER_MODEL, tried_urls[1])
        self.assertIn("dummy-key-0", tried_urls[1])
        out = buf.getvalue()
        self.assertIn("HTTP 503 Service Unavailable", out)
        self.assertIn("high demand", out)
        self.assertIn("Fallback succeeded", out)
        self.assertNotIn("dummy-key-0", out)
        self.assertNotIn("dummy-key-1", out)

        # Next call skips the cooled (dummy-key-1, PLANNER_MODEL) route and goes straight to the healthy one!
        tried_urls.clear()
        with patch.object(dj, "load_gemini_keys", return_value=["dummy-key-0", "dummy-key-1"]), \
             patch.object(dj, "_planner_post_json", side_effect=fake_post), \
             patch.object(dj.time, "sleep"):
            res2 = dj._call_planner_json("sys", "img", "prompt")
        self.assertEqual(res2["action"], "wait")
        self.assertEqual(len(tried_urls), 1)
        self.assertIn("dummy-key-0", tried_urls[0])
        with dj._PLANNER_ROUTE_LOCK:
            dj._PLANNER_ROUTE_COOLDOWN.clear()
            dj._PLANNER_RR_CURSOR = 0

    def test_background_notification_retries_after_goal_busy_instead_of_dropping(self):
        events_seq = [
            [{"id": "old-1", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "old"]}],
            [{"id": "new-2", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "Are you free?"]}],
            [{"id": "new-2", "source": "WhatsApp", "senders": ["WhatsApp", "Mummy"], "labels": ["WhatsApp", "Mummy", "Are you free?"]}],
        ]
        idx_box = [0]
        def fake_notifs():
            i = idx_box[0]
            idx_box[0] += 1
            return events_seq[min(i, len(events_seq) - 1)]

        wa_win = SimpleNamespace(_hWnd=777, title="WhatsApp", left=0, top=0, width=2880, height=1704)
        sent = []
        stop_ev = threading.Event()
        poll_box = [0]
        def fake_sleep(*a, **kw):
            poll_box[0] += 1
            if poll_box[0] == 2:
                # Goal clears right after the notification was deferred!
                dj.GOAL_ACTIVE.clear()
            return stop_ev.is_set()

        def fake_restore(hwnd):
            stop_ev.set()
            return True

        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()
        dj.GOAL_ACTIVE.set()
        try:
            with patch.object(dj, "_is_chat_window_active", return_value=False), \
                 patch.object(dj, "_find_chat_app_window", return_value=wa_win), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=555), \
                 patch.object(dj.pyautogui, "position", return_value=SimpleNamespace(x=100, y=100)), \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj, "_activate_window"), \
                 patch.object(dj, "_activate_hwnd_safe", side_effect=fake_restore), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_collect_notification_events", side_effect=fake_notifs), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["Are you free?"]), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_plan_chat_reply", return_value={"action": "reply", "incoming_message": "Are you free?", "reply_text": "Yes amma!"}), \
                 patch.object(dj, "_send_chat_reply", side_effect=lambda txt, **kw: (sent.append(txt) or True, "")), \
                 patch.object(dj, "_emit_watch_notice"), \
                 patch.object(dj, "_sleep_cancelable", side_effect=fake_sleep):
                dj._watch_chat_worker(
                    "Mummy", "Reply in Tenglish", max_replies=0, max_minutes=1,
                    poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen,
                )
        finally:
            dj.GOAL_ACTIVE.clear()
            dj.WATCH_ACTIVE.clear()
        self.assertEqual(sent, ["Yes amma!"])

    def test_execute_goal_uses_progressive_short_cooldown_and_resets_on_success(self):
        dj._PLANNER_COOLDOWN_UNTIL = 0.0
        dj._PLANNER_CONSECUTIVE_ERRS = 0
        try:
            with patch.object(dj.nav, "select_model", return_value=None), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=1), \
                 patch.object(dj, "_active_window_title", return_value="Chrome"), \
                 patch.object(dj.cdp, "is_foreground_cdp", return_value=False), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "get_som_tags_summary", return_value=[]), \
                 patch.object(dj.nav.PREP, "take", return_value=[]), \
                 patch.object(dj, "_collect_ui_elements", return_value=[]), \
                 patch.object(dj, "_collect_screen_text", return_value=[]), \
                 patch.object(dj.pyautogui, "getAllTitles", return_value=["Chrome"]), \
                 patch.object(dj, "_plan_next_step", side_effect=TimeoutError("timed out")):
                res, _ = dj._execute_goal("complex multi step test", max_steps=2)
            self.assertFalse(res["ok"])
            self.assertEqual(dj._PLANNER_CONSECUTIVE_ERRS, 1)
            rem = dj._PLANNER_COOLDOWN_UNTIL - dj.time.monotonic()
            self.assertGreater(rem, 0.0)
            self.assertLessEqual(rem, 12.0)  # 10s progressive cooldown instead of 45s blackout!
        finally:
            dj._PLANNER_COOLDOWN_UNTIL = 0.0
            dj._PLANNER_CONSECUTIVE_ERRS = 0

    def test_foreground_focus_loss_does_not_stop_watching_and_retries_in_background(self):
        fake_win = SimpleNamespace(_hWnd=909, title="WhatsApp")
        stop_ev = threading.Event()
        active_seq = [True, True, False, False]
        active_i = [0]

        def fake_active(contact):
            i = min(active_i[0], len(active_seq) - 1)
            active_i[0] += 1
            return active_seq[i]

        send_attempts = []

        def fake_send(text, contact, fallback_xy=None, stop_event=None, my_gen=None, job_key=""):
            send_attempts.append((len(send_attempts) + 1, job_key))
            if len(send_attempts) == 1:
                return False, f"Active window is not a chat window for '{contact}'"
            stop_ev.set()
            return True, ""

        plans = [
            {"action": "reply", "incoming_message": "Hey!", "reply_text": "Hey Jashwanth!"},
            {"action": "reply", "incoming_message": "Hey!", "reply_text": "Hey Jashwanth!"},
        ]
        plan_i = [0]

        def fake_plan(*args, **kwargs):
            idx = min(plan_i[0], len(plans) - 1)
            plan_i[0] += 1
            return plans[idx]

        with dj._WATCH_LOCK:
            dj._WATCH_JOBS["jashwanth"] = {"contact": "Jashwanth", "goal": "reply", "gen": 3, "stop_event": stop_ev}
            dj._WATCH_GEN = 4
        try:
            with patch.object(dj, "_is_chat_window_active", side_effect=fake_active), \
                 patch.object(dj, "_find_chat_app_window", return_value=fake_win), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Jashwanth")), \
                 patch.object(dj, "_collect_notification_events", return_value=[]), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["Hey!"]), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "_fast_plan_watch_reply", return_value=None), \
                 patch.object(dj, "_plan_chat_reply", side_effect=fake_plan), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_send_chat_reply", side_effect=fake_send), \
                 patch.object(dj, "_activate_window"), \
                 patch.object(dj, "_activate_hwnd_safe"), \
                 patch.object(dj, "_uia_fg_hwnd", return_value=555), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **k: stop_ev.is_set()), \
                 patch.object(dj.pyautogui, "position", return_value=SimpleNamespace(x=10, y=10)), \
                 patch.object(dj.pyautogui, "moveTo"):
                dj._watch_chat_worker(
                    contact="Jashwanth",
                    goal="Reply naturally",
                    max_replies=0,
                    stop_event=stop_ev,
                    my_gen=3,
                    job_key="jashwanth",
                )
        finally:
            with dj._WATCH_LOCK:
                dj._WATCH_JOBS.pop("jashwanth", None)

        self.assertEqual(len(send_attempts), 2)
        self.assertEqual(send_attempts[0][1], "jashwanth")
        self.assertEqual(send_attempts[1][1], "jashwanth")

    def test_send_chat_reply_multi_chat_job_key_not_cancelled_by_other_watcher(self):
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_JOBS["jashwanth"] = {"contact": "Jashwanth", "goal": "reply", "gen": 3, "stop_event": stop_ev}
            dj._WATCH_JOBS["saiteja"] = {"contact": "Saiteja", "goal": "reply", "gen": 4, "stop_event": threading.Event()}
            dj._WATCH_GEN = 4
        try:
            with patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Jashwanth")), \
                 patch.object(dj, "_focus_chat_input", return_value=True), \
                 patch.object(dj, "_type_unicode_text") as typed, \
                 patch.object(dj.pyautogui, "press") as pressed, \
                 patch.object(dj.pyautogui, "size", return_value=(1920, 1080)):
                ok, err = dj._send_chat_reply(
                    "Hey bro",
                    contact="Jashwanth",
                    stop_event=stop_ev,
                    my_gen=3,
                    job_key="jashwanth",
                )
        finally:
            with dj._WATCH_LOCK:
                dj._WATCH_JOBS.pop("jashwanth", None)
                dj._WATCH_JOBS.pop("saiteja", None)

        self.assertTrue(ok, err)
        typed.assert_called_once()
        pressed.assert_called_once_with("enter")

    def test_call_planner_json_short_circuits_stalled_model_to_fallback_model(self):
        with dj._PLANNER_ROUTE_LOCK:
            dj._PLANNER_ROUTE_COOLDOWN.clear()
            dj._PLANNER_KEY_LATENCY.clear()
            dj._PLANNER_RR_CURSOR = 0
        tried = []

        def fake_post(url, body, timeout=8):
            tried.append((url, timeout))
            if f"/models/{dj.PLANNER_MODEL}:" in url:
                raise TimeoutError("Read timed out")
            if f"/models/{dj.PLANNER_FALLBACK_MODEL}:" in url:
                return {"action": "wait", "thought": "fallback_model_saved_it"}
            raise AssertionError(f"Unexpected route: {url}")

        try:
            with patch.object(dj, "load_gemini_keys", return_value=["k0", "k1", "k2", "k3"]), \
                 patch.object(dj, "_planner_post_json", side_effect=fake_post), \
                 patch.object(dj, "report_network_sample"):
                res = dj._call_planner_json("sys", "img", "prompt")
        finally:
            with dj._PLANNER_ROUTE_LOCK:
                dj._PLANNER_ROUTE_COOLDOWN.clear()
                dj._PLANNER_KEY_LATENCY.clear()
                dj._PLANNER_RR_CURSOR = 0

        self.assertEqual(res["thought"], "fallback_model_saved_it")
        # Must stop hammering PLANNER_MODEL after 2 timeouts (instead of 4) and follow user fallback order!
        self.assertEqual(len(tried), 3)
        self.assertIn(f"/models/{dj.PLANNER_MODEL}:", tried[0][0])
        self.assertIn(f"/models/{dj.PLANNER_MODEL}:", tried[1][0])
        self.assertIn(f"/models/{dj.PLANNER_FALLBACK_MODEL}:", tried[2][0])
        self.assertLessEqual(tried[0][1], 8)

    def test_env_model_chain_order_and_apply_env_defaults_precedence(self):
        import os, pathlib, tempfile, jarvis_config as jc

        # Strict user-configured order via DESKTOP_PLANNER_MODELS / DESKTOP_FAST_MODELS (no hidden extras).
        with patch.dict(os.environ, {
            "DESKTOP_PLANNER_MODELS": "custom-first, custom-second; custom-third",
            "DESKTOP_FAST_MODELS": "fast-first, fast-second",
        }, clear=False):
            self.assertEqual(dj._get_planner_models(), ["custom-first", "custom-second", "custom-third"])
            self.assertEqual(dj._get_fast_models(), ["fast-first", "fast-second"])

        # Comma-separated DESKTOP_PLANNER_FALLBACK_MODEL preserves exact order with no hidden injection.
        env_no_chain = {k: v for k, v in os.environ.items() if k not in ("DESKTOP_PLANNER_MODELS", "DESKTOP_PLANNER_FALLBACK_MODELS")}
        env_no_chain["DESKTOP_PLANNER_FALLBACK_MODEL"] = "fb-1, fb-2"
        with patch.dict(os.environ, env_no_chain, clear=True):
            self.assertEqual(dj._get_planner_models(), [dj.PLANNER_MODEL, "fb-1", "fb-2"])

        # Default (no override): primary -> fallback -> fast (deduplicated).
        env_def = {k: v for k, v in os.environ.items() if k not in ("DESKTOP_PLANNER_MODELS", "DESKTOP_PLANNER_FALLBACK_MODEL", "DESKTOP_PLANNER_FALLBACK_MODELS")}
        with patch.dict(os.environ, env_def, clear=True):
            expected_def = list(dict.fromkeys([dj.PLANNER_MODEL, dj.PLANNER_FALLBACK_MODEL, dj.FAST_MODEL]))
            self.assertEqual(dj._get_planner_models(), expected_def)

        # Repo .env beats lower-priority APPDATA .env in apply_env_defaults().
        with tempfile.TemporaryDirectory() as td:
            p_hi = pathlib.Path(td) / "hi.env"
            p_lo = pathlib.Path(td) / "lo.env"
            p_hi.write_text("DESKTOP_PLANNER_MODEL=repo-model\n", encoding="utf-8")
            p_lo.write_text("DESKTOP_PLANNER_MODEL=stale-appdata-model\nDESKTOP_FAST_MODEL=appdata-fast\n", encoding="utf-8")
            clean_env = {k: v for k, v in os.environ.items() if k not in ("DESKTOP_PLANNER_MODEL", "DESKTOP_FAST_MODEL")}
            with patch.dict(os.environ, clean_env, clear=True), \
                 patch.object(jc, "get_env_search_paths", return_value=[p_hi, p_lo]):
                jc.apply_env_defaults()
                self.assertEqual(os.environ.get("DESKTOP_PLANNER_MODEL"), "repo-model")
                self.assertEqual(os.environ.get("DESKTOP_FAST_MODEL"), "appdata-fast")

    def test_focus_chat_input_uses_cached_composer_and_safe_chat_fallback(self):
        # Layer 1: cached FindAllBuildCache hit wins immediately without slow full-tree scan.
        with patch.object(dj.pyautogui, "size", return_value=(1920, 1080)), \
             patch.object(dj, "_active_window_box", return_value=(0, 0, 1920, 1080)), \
             patch.object(dj, "_find_chat_composer_cached", return_value=(1200, 990)), \
             patch.object(dj, "_find_ui_elements_by_name", side_effect=AssertionError("Should use cached lookup first")), \
             patch.object(dj.pyautogui, "moveTo") as m_to, \
             patch.object(dj.pyautogui, "click") as clk, \
             patch.object(dj.time, "sleep"):
            self.assertTrue(dj._focus_chat_input())
        m_to.assert_called_once_with(1200, 990, duration=0.02)
        clk.assert_called_once_with(1200, 990)

        # Layer 4: WhatsApp fallback clicks bottom-right composer; non-chat windows return False safely.
        with patch.object(dj.pyautogui, "size", return_value=(1920, 1080)), \
             patch.object(dj, "_active_window_box", return_value=(0, 0, 1920, 1080)), \
             patch.object(dj, "_find_chat_composer_cached", return_value=None), \
             patch.object(dj, "_find_ui_elements_by_name", return_value=[]), \
             patch.object(dj, "_uia_fg_hwnd", return_value=1), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=True), \
             patch.object(dj, "_active_window_title", return_value="WhatsApp"), \
             patch.object(dj.pyautogui, "moveTo"), \
             patch.object(dj.pyautogui, "click") as clk, \
             patch.object(dj.time, "sleep"):
            self.assertTrue(dj._focus_chat_input())
        clk.assert_called_once_with(int(1920 * 0.60), int(1080 * 0.91))

        with patch.object(dj.pyautogui, "size", return_value=(1920, 1080)), \
             patch.object(dj, "_active_window_box", return_value=(0, 0, 1920, 1080)), \
             patch.object(dj, "_find_chat_composer_cached", return_value=None), \
             patch.object(dj, "_find_ui_elements_by_name", return_value=[]), \
             patch.object(dj, "_uia_fg_hwnd", return_value=1), \
             patch.object(dj, "_uia_is_hwnd_slow", return_value=True), \
             patch.object(dj, "_active_window_title", return_value="Notepad"), \
             patch.object(dj.pyautogui, "click") as clk:
            self.assertFalse(dj._focus_chat_input())
        clk.assert_not_called()

    def test_fast_plan_watch_reply_includes_normalized_compose_xy(self):
        fake_state = {
            "compose_name": "Type a message to Jashwanth",
            "compose_xy": (1152, 972),
            "header_contact": "Jashwanth",
            "messages": [{"text": "Hi bro", "is_out": False, "sender": "", "cy": 800}],
        }
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_state), \
             patch.object(dj, "_generate_fast_chat_reply", return_value="Hey mawa!"), \
             patch.object(dj.pyautogui, "size", return_value=(1920, 1080)):
            plan = dj._fast_plan_watch_reply("Jashwanth", "Reply casually", "", [], "")
        self.assertEqual(plan["action"], "reply")
        self.assertEqual(plan["input_x"], 600.0)
        self.assertEqual(plan["input_y"], 900.0)

    def test_watch_file_choice_and_filename_reply_interceptor(self):
        import jarvis_downloads as dl

        opts = [
            "Shashank Janagam Resume AI SEI.pdf",
            "Shashank Janagam Resume AI Engineering.docx",
            "Shashank Janagam Resume AI.pdf",
        ]
        # Bare choice '2', ordinal 'second', and spaced filename all resolve to exact file!
        self.assertEqual(dl.resolve_numbered_file_choice("2", opts), opts[1])
        self.assertEqual(dl.resolve_numbered_file_choice("the second one", opts), opts[1])
        self.assertEqual(dl.resolve_numbered_file_choice("Shashank Janagam Resume AI Engineering.docx", opts), opts[1])
        self.assertEqual(dl.resolve_numbered_file_choice("ai engineering", opts), opts[1])
        # Spaced filename & bare doc request detection.
        self.assertEqual(
            dl.extract_wa_file_request("Shashank Janagam Resume AI Engineering.docx")["query"],
            "shashank janagam resume ai engineering",
        )
        self.assertEqual(dl.extract_wa_file_request("Shashank Janagam Resume AI Engineering.docx")["file_type"], "docx")
        self.assertEqual(dl.extract_wa_file_request("Stockifu documentation")["query"], "stockifu documentation")
        # Reply interceptor catches SEND_FILE: and fake text replies that just name a file!
        self.assertEqual(dl.extract_filename_from_reply_text("SEND_FILE:Stockifu_Documentation.pdf"), "Stockifu_Documentation.pdf")
        self.assertEqual(
            dl.extract_filename_from_reply_text("Here is the file: Shashank Janagam Resume AI Engineering.docx"),
            "Shashank Janagam Resume AI Engineering.docx",
        )
        self.assertEqual(
            dl.extract_filename_from_reply_text("Here is the Stockifu documentation: Stockifu_Documentation.pdf"),
            "Stockifu_Documentation.pdf",
        )
        self.assertIsNone(dl.extract_filename_from_reply_text("Sounds good, talk soon!"))

        # End-to-end _fast_plan_watch_reply converts numbered reply '2' and fake text replies into action='send_file'!
        fake_st = {
            "header_contact": "Saiteja",
            "messages": [{"text": "2", "is_out": False, "sender": "", "cy": 800}],
        }
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_st), \
             patch.object(dj, "_generate_fast_chat_reply", side_effect=AssertionError("Should resolve option locally")):
            plan = dj._fast_plan_watch_reply("Saiteja", "send docs", "", [], "", pending_file_options=opts)
        self.assertEqual(plan["action"], "send_file")
        self.assertEqual(plan["file_query"], opts[1])

        fake_st2 = {
            "header_contact": "Saiteja",
            "messages": [{"text": "yes that one", "is_out": False, "sender": "", "cy": 800}],
        }
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_st2), \
             patch.object(dj, "_generate_fast_chat_reply", return_value="Here is the Stockifu documentation: Stockifu_Documentation.pdf"):
            plan2 = dj._fast_plan_watch_reply("Saiteja", "send docs", "", [], "")
        self.assertEqual(plan2["action"], "send_file")
        self.assertEqual(plan2["file_query"], "Stockifu_Documentation.pdf")

    def test_attachment_send_label_filter_accepts_send_and_rejects_chat_controls(self):
        for good in ("Send", "send", "Send 1 file", "Send PDF", "Send document", "Send to Mummy"):
            self.assertTrue(dj._is_attachment_send_label(good), good)
        for bad in ("", "Send a message", "Send voice message", "Send audio", "Send sticker", "Send location", "Sending..."):
            self.assertFalse(dj._is_attachment_send_label(bad), bad)

    def test_find_wa_green_send_button_detects_circle_and_ignores_empty_chat(self):
        import numpy as np
        from PIL import Image

        arr = np.full((1000, 1600, 3), (22, 23, 23), dtype=np.uint8)
        empty_img = Image.fromarray(arr)
        with patch.object(dj, "_active_window_box", return_value=(0, 0, 1600, 1000)), \
             patch.object(dj.ImageGrab, "grab", return_value=empty_img):
            self.assertIsNone(dj._find_wa_green_send_button(1600, 1000))

        # Draw a bright-green WhatsApp circular Send button near (0.963, 0.950).
        yy, xx = np.ogrid[:1000, :1600]
        circle = (xx - 1540) ** 2 + (yy - 950) ** 2 <= 36 ** 2
        arr[circle] = (106, 189, 109)
        crop_img = Image.fromarray(arr[820:, 1360:])
        with patch.object(dj, "_active_window_box", return_value=(0, 0, 1600, 1000)), \
             patch.object(dj.ImageGrab, "grab", return_value=crop_img):
            pt = dj._find_wa_green_send_button(1600, 1000)
        self.assertIsNotNone(pt)
        self.assertAlmostEqual(pt[0], 1540, delta=4)
        self.assertAlmostEqual(pt[1], 950, delta=4)

    def test_send_chat_file_reply_clicks_green_send_even_when_pdf_render_changes_thumb(self):
        import pathlib
        import tempfile
        import jarvis_file_index as fi

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            pdf = root / "Infosys resume.pdf"
            pdf.write_bytes(b"%PDF-1.4 resume")
            idx = fi.FileIndex()
            idx.enable(db_path=root / "idx.db", allowed_folders=[str(root)])
            idx.scan()

            clicked = []
            green_open = [False]

            def fake_paste(**kw):
                green_open[0] = True
                return {"ok": True}

            def fake_click(x, y):
                clicked.append((x, y))
                green_open[0] = False

            thumbs = iter([10, 20, 20, 25, 30, 30, 40])
            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_focus_chat_input", return_value=True), \
                 patch.object(dj, "_screen_thumb", side_effect=lambda: next(thumbs, 40)), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
                 patch.object(dj, "_find_wa_green_send_button", side_effect=lambda sw, sh: (1540, 950) if green_open[0] else None), \
                 patch.object(dj.file_dlg, "run_clipboard_action", side_effect=fake_paste), \
                 patch.object(dj.pyautogui, "size", return_value=(1600, 1000)), \
                 patch.object(dj.pyautogui, "press") as mock_press, \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj.pyautogui, "click", side_effect=fake_click), \
                 patch.object(dj.time, "sleep"):
                mod_fi.INDEX = idx
                ok, info = dj._send_chat_file_reply("Infosys resume", "Mummy", file_types="pdf")

            self.assertTrue(ok, info)
            self.assertEqual(info, "Infosys resume.pdf")
            mock_press.assert_called_once_with("enter")
            self.assertEqual(clicked, [(1540, 950)])

    def test_send_chat_file_reply_returns_false_when_preview_stays_open(self):
        import pathlib
        import tempfile
        import jarvis_file_index as fi

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            pdf = root / "Infosys resume.pdf"
            pdf.write_bytes(b"%PDF-1.4 resume")
            idx = fi.FileIndex()
            idx.enable(db_path=root / "idx.db", allowed_folders=[str(root)])
            idx.scan()

            thumbs = iter([10, 20, 20, 20])
            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_focus_chat_input", return_value=True), \
                 patch.object(dj, "_screen_thumb", side_effect=lambda: next(thumbs, 20)), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(True, (1540, 950))), \
                 patch.object(dj, "_find_wa_green_send_button", return_value=None), \
                 patch.object(dj.file_dlg, "run_clipboard_action", return_value={"ok": True}), \
                 patch.object(dj.pyautogui, "size", return_value=(1600, 1000)), \
                 patch.object(dj.pyautogui, "press"), \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj.pyautogui, "click") as mock_click, \
                 patch.object(dj.time, "sleep"):
                mod_fi.INDEX = idx
                ok, info = dj._send_chat_file_reply("Infosys resume", "Mummy", file_types="pdf")

            self.assertFalse(ok)
            self.assertEqual(info, "send_button_unconfirmed:Infosys resume.pdf")
            self.assertGreaterEqual(mock_click.call_count, 1)

    def test_share_file_verified_clicks_send_fallback_and_uses_fresh_before_send_thumb(self):
        import pathlib
        import tempfile
        import jarvis_file_index as fi

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            pdf = root / "Infosys resume.pdf"
            pdf.write_bytes(b"%PDF-1.4 resume")
            idx = fi.FileIndex()
            idx.enable(db_path=root / "idx.db", allowed_folders=[str(root)])
            idx.scan()

            green_open = [False]
            captured_before = []

            def fake_paste(**kw):
                green_open[0] = True
                return {"ok": True}

            def fake_click(x, y):
                green_open[0] = False

            def fake_verify(res, delay=0.25, before_thumb=None):
                captured_before.append(before_thumb)
                return res, None

            thumbs = iter([100, 200, 200, 250, 260, 260, 300])
            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj, "_send_chat_message_fast", return_value=({"ok": True, "app": "whatsapp"}, None)), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_focus_chat_input", return_value=True), \
                 patch.object(dj, "_screen_thumb", side_effect=lambda: next(thumbs, 300)), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
                 patch.object(dj, "_find_wa_green_send_button", side_effect=lambda sw, sh: (1540, 950) if green_open[0] else None), \
                 patch.object(dj.file_dlg, "run_clipboard_action", side_effect=fake_paste), \
                 patch.object(dj.pyautogui, "size", return_value=(1600, 1000)), \
                 patch.object(dj.pyautogui, "press"), \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj.pyautogui, "click", side_effect=fake_click), \
                 patch.object(dj, "_verify_after_action", side_effect=fake_verify), \
                 patch.object(dj.time, "sleep"):
                mod_fi.INDEX = idx
                res, _ = dj._share_file_verified(str(pdf), "Mummy", send=True)

            self.assertTrue(res["ok"], res)
            self.assertTrue(res["shared"])
            self.assertEqual(res["send_via"], "send_button")
            # Fresh pre-send thumb (250), NOT pre-paste thumb (100).
            self.assertEqual(captured_before, [250])

            # If modal never closes, _share_file_verified must NOT report ok=True / shared=True.
            green_open[0] = False
            thumbs2 = iter([100, 200, 200, 250])
            with patch.object(dj, "file_index") as mod_fi, \
                 patch.object(dj, "_send_chat_message_fast", return_value=({"ok": True, "app": "whatsapp"}, None)), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_focus_chat_input", return_value=True), \
                 patch.object(dj, "_screen_thumb", side_effect=lambda: next(thumbs2, 250)), \
                 patch.object(dj, "_thumb_changed", side_effect=lambda a, b: a != b), \
                 patch.object(dj, "_inspect_chat_preview_ui", return_value=(False, None)), \
                 patch.object(dj, "_find_wa_green_send_button", side_effect=lambda sw, sh: (1540, 950) if green_open[0] else None), \
                 patch.object(dj.file_dlg, "run_clipboard_action", side_effect=fake_paste), \
                 patch.object(dj.pyautogui, "size", return_value=(1600, 1000)), \
                 patch.object(dj.pyautogui, "press"), \
                 patch.object(dj.pyautogui, "moveTo"), \
                 patch.object(dj.pyautogui, "click"), \
                 patch.object(dj, "_verify_after_action", side_effect=fake_verify), \
                 patch.object(dj.time, "sleep"):
                mod_fi.INDEX = idx
                res2, _ = dj._share_file_verified(str(pdf), "Mummy", send=True)

            self.assertFalse(res2["ok"])
            self.assertFalse(res2["shared"])
            self.assertTrue(res2["preview_still_open"])

    def test_verify_chat_header_cached_fast_path_skips_slow_walk_and_ocr(self):
        # Match via cached header blob -> never calls _collect_ui_elements or OCR.
        with patch.object(dj, "_find_chat_header_blob_cached", return_value=["Contact info Saiteja", "Video call"]), \
             patch.object(dj, "_collect_ui_elements", side_effect=AssertionError("Should use cached header")), \
             patch.object(dj, "_ocr_extract_lines", side_effect=AssertionError("Should not run OCR")):
            ok, hdr = dj._verify_chat_header_matches("Sai Teja", 2880, 1800)
        self.assertTrue(ok)
        self.assertIn("Contact info Saiteja", hdr)

        # Definitive mismatch ('Contact info Mummy' open while targeting 'Sai Teja') -> skips slow walk & OCR.
        with patch.object(dj, "_find_chat_header_blob_cached", return_value=["Contact info Mummy", "Video call"]), \
             patch.object(dj, "_collect_ui_elements", side_effect=AssertionError("Should skip slow walk on mismatch")), \
             patch.object(dj, "_ocr_extract_lines", side_effect=AssertionError("Should skip OCR on mismatch")):
            ok2, hdr2 = dj._verify_chat_header_matches("Sai Teja", 2880, 1800)
        self.assertFalse(ok2)
        self.assertIn("Contact info Mummy", hdr2)

    def test_pick_unique_chat_candidate_uses_cached_sidebar_fast_path(self):
        rows = [{"name": "Saiteja", "type": "Text", "cx": 350, "cy": 602}]
        with patch.object(dj, "_find_chat_sidebar_cached", return_value=rows), \
             patch.object(dj, "_find_ui_elements_by_name", side_effect=AssertionError("Should not run slow name walk")), \
             patch.object(dj, "_collect_ui_elements", side_effect=AssertionError("Should not run full UI walk")), \
             patch.object(dj, "_ocr_extract_lines", side_effect=AssertionError("Should not run sidebar OCR")):
            row, cands = dj._pick_unique_chat_candidate("Sai Teja", 2880, 1800)
        self.assertIsNotNone(row)
        self.assertEqual((row["cx"], row["cy"]), (350, 602))
        self.assertEqual(len(cands), 1)

        unread_rows = [
            {"name": "1 unread message Saiteja 21:23 em ledhu", "type": "DataItem", "cx": 499, "cy": 474},
            {"name": "Krishna Venkat Sai 11:45 Infosys resume.pdf", "type": "DataItem", "cx": 499, "cy": 1386},
        ]
        with patch.object(dj, "_find_chat_sidebar_cached", return_value=unread_rows), \
             patch.object(dj, "_find_ui_elements_by_name", side_effect=AssertionError("Should match unread row directly")), \
             patch.object(dj, "_collect_ui_elements", side_effect=AssertionError("Should not run full UI walk")), \
             patch.object(dj, "_ocr_extract_lines", side_effect=AssertionError("Should not run sidebar OCR")):
            row2, _ = dj._pick_unique_chat_candidate("Sai Teja", 2880, 1800)
        self.assertIsNotNone(row2)
        self.assertEqual((row2["cx"], row2["cy"]), (499, 474))

    def test_placeholder_firewall_and_google_search_grounding_in_watch_chat(self):
        # Blocks @[your_username] and template placeholders, allows normal messages.
        for bad in (
            "It's @[your_username], sending it to you now!",
            "Here is my email: <your_email>",
            "Check [insert link] later",
            "Reach me at user@example.com",
            "Handle: your_username",
        ):
            self.assertTrue(dj._contains_unknown_placeholder(bad), bad)
        for good in (
            "Haan amma, intlo ne unna!",
            "Today's weather in Hyderabad is 28°C.",
            "Option [1] looks better.",
            "Sent the resume PDF.",
        ):
            self.assertFalse(dj._contains_unknown_placeholder(good), good)

        # Private queries MUST never be sent to Google Search grounding.
        with patch.object(dj, "_post_fast_json_raw", side_effect=AssertionError("Must not search private info")):
            self.assertEqual(dj._search_public_info_for_chat("what is my username"), "")
            self.assertEqual(dj._search_public_info_for_chat("my otp code"), "")

        # _generate_fast_chat_reply resolves SEARCH: once via Google Search grounding and composes the final reply.
        seen_calls = []

        def fake_fast(url, payload_builder, model_name, timeout=3.5):
            seen_calls.append(model_name)
            if len(seen_calls) == 1:
                return {"candidates": [{"content": {"parts": [{"text": "SEARCH:weather in Hyderabad today"}]}}]}
            return {"candidates": [{"content": {"parts": [{"text": "Amma, Hyderabad lo 28C undi, light hazy sunshine."}]}}]}

        with patch.object(dj, "load_gemini_keys", return_value=["k1"]), \
             patch.object(dj, "_safe_saved_user_facts", return_value=[]), \
             patch.object(dj, "_post_fast_with_thinking_fallback", side_effect=fake_fast), \
             patch.object(dj, "_search_public_info_for_chat", return_value="Hyderabad weather is 28C hazy sunshine.") as mock_srch:
            ans = dj._generate_fast_chat_reply("Mummy", "Reply in Tenglish", "Weather ela undi?", [], [])
        mock_srch.assert_called_once_with("weather in Hyderabad today")
        self.assertEqual(ans, "Amma, Hyderabad lo 28C undi, light hazy sunshine.")

        # _fast_plan_watch_reply converts UNKNOWN: or @[your_username] into needs_user_info (never sends!).
        fake_st = {"header_contact": "Mummy", "messages": [{"text": "Send your insta username", "is_out": False, "sender": "", "cy": 800}]}
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_st), \
             patch.object(dj, "_generate_fast_chat_reply", return_value="It's @[your_username], sending it to you now!"):
            plan = dj._fast_plan_watch_reply("Mummy", "Reply in Tenglish", "", [], "")
        self.assertEqual(plan["action"], "needs_user_info")

        # Hard firewall inside _watch_chat_worker blocks even a vision-mode placeholder reply.
        notices = []
        stop_ev = threading.Event()
        with dj._WATCH_LOCK:
            dj._WATCH_GEN += 1
            my_gen = dj._WATCH_GEN
        dj.WATCH_ACTIVE.set()
        try:
            with patch.object(dj, "_is_chat_window_active", return_value=True), \
                 patch.object(dj, "_verify_chat_header_matches", return_value=(True, "Contact info Mummy")), \
                 patch.object(dj, "_collect_notification_events", return_value=[]), \
                 patch.object(dj, "_collect_chat_thread_lines", return_value=["What is your handle?"]), \
                 patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 patch.object(dj, "_fast_plan_watch_reply", return_value=None), \
                 patch.object(dj, "_plan_chat_reply", return_value={"action": "reply", "incoming_message": "What is your handle?", "reply_text": "It's @[your_username], sending it to you now!"}), \
                 patch.object(dj, "_send_chat_reply", side_effect=AssertionError("MUST NOT send placeholder reply!")), \
                 patch.object(dj, "_emit_watch_notice", side_effect=lambda m: (notices.append(m), stop_ev.set() if "Blocked" in m else None)), \
                 patch.object(dj, "_sleep_cancelable", side_effect=lambda *a, **kw: stop_ev.is_set()):
                dj._watch_chat_worker("Mummy", "Reply casually", max_replies=0, max_minutes=1, poll_seconds=0.8, stop_event=stop_ev, my_gen=my_gen)
        finally:
            dj.WATCH_ACTIVE.clear()
        self.assertTrue(any("Blocked sending unknown/placeholder" in n for n in notices), notices)


if __name__ == "__main__":
    unittest.main()

