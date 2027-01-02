"""Focused unit tests for the upgraded floating context menu, notification analyzer,
clipboard history, split file index, DOM reader, form autofill, routines, system controls,
screen annotations, and multi-chat monitoring.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

import desktop_jarvis as dj
import jarvis_annotate as ann
import jarvis_cdp as cdp
import jarvis_clipboard_history as ch
import jarvis_file_index as fi
import jarvis_forms as forms
import jarvis_menu as menu
import jarvis_notifications as notif
import jarvis_routines as rt
import jarvis_state as st
import jarvis_system as sysc


class TestFloatingContextMenu(unittest.TestCase):
    def test_quick_actions_and_status_are_preserved(self):
        import overlay
        panel = overlay.Overlay.__new__(overlay.Overlay)
        panel.closing = False
        panel.session = None
        panel._context_menu = mock.Mock()
        with mock.patch.object(dj, "active_watch_count", return_value=0), \
                mock.patch.object(rt.SCHEDULER, "list_reminders", return_value={"reminders": [1, 2]}):
            panel._on_right_click(mock.Mock(x_root=20, y_root=50))
        call = panel._context_menu.show.call_args
        items = call.args[2]
        actions = [i for i in items if not i.get("separator")]
        self.assertEqual([i["command"] for i in actions], [
            panel._toggle_input_bar, panel._take_screenshot, panel._stop_active_task,
            panel._open_clipboard_history, panel._open_reminders, panel._open_notifications,
            panel._open_settings, panel._open_key_setup, panel._open_about, panel.quit,
        ])
        self.assertTrue(actions[2]["disabled"])
        self.assertEqual(actions[4]["badge"], "2")
        self.assertEqual(call.kwargs["badge_text"], "Idle")
        for scale in (1, 1.25, 1.5, 2):
            w, h, _ = menu._compute_layout(items, scale)
            self.assertLess(w, 270 * scale)
            self.assertLess(h, 440 * scale)

    def test_navigation_skips_unavailable_commands_and_reuses_render(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        popup = menu.FloatingContextMenu(root)
        self.addCleanup(popup.close)
        invoked = []
        items = [
            {"label": "Type a command", "icon": "keyboard", "command": lambda: invoked.append("type")},
            {"label": "Stop task", "icon": "stop", "disabled": True},
            {"separator": True},
            {"label": "Settings", "icon": "settings", "command": lambda: invoked.append("settings")},
        ]
        with mock.patch.object(menu.jarvis_caption, "work_area_at", return_value=(0, 0, 1100, 700)), \
                mock.patch.object(menu, "render_context_menu", wraps=menu.render_context_menu) as render:
            popup.show(1099, 699, items)
            self.assertLessEqual(popup._top + popup._h, 700)
            self.assertLessEqual(popup._left + popup._w, 1100)
            popup._navigate(1)
            self.assertEqual(popup._hover, 0)
            popup._navigate(1)
            self.assertEqual(popup._hover, 3)
            popup._navigate(1)
            self.assertEqual(popup._hover, 0)
            popup._navigate(-1)
            self.assertEqual(popup._hover, 3)
            render.assert_called_once()
            for i in (1, 2):
                y0, y1, _ = popup._rows[i]
                self.assertEqual(popup._hit_row(popup._w // 2, (y0+y1)//2), -1)
            popup._invoke(popup._hover)
            root.update()
            self.assertFalse(popup.is_open())
            self.assertEqual(invoked, ["settings"])
            popup.show(20, 30, items)
            y0, y1, _ = popup._rows[0]
            popup._on_click(mock.Mock(x=popup._w//2, y=(y0+y1)//2))
            root.update()
            self.assertEqual(invoked, ["settings", "type"])

    def test_render_context_menu_alpha_and_hover(self):
        items = [
            {"label": "Settings & Memory...", "icon": "settings"},
            {"label": "Reminders & Routines...", "icon": "clock", "badge": "2"},
            {"separator": True},
            {"label": "Quit Jarvis", "icon": "quit", "danger": True},
        ]
        img_idle = menu.render_context_menu(items, hover_idx=-1, status_text="Listening")
        img_hover = menu.render_context_menu(items, hover_idx=0, status_text="Watching", badge_text="2 watch")
        self.assertEqual(img_idle.mode, "RGBA")
        self.assertEqual(img_idle.size, img_hover.size)
        # Corners must be transparent (rounded card with shadow).
        self.assertLess(img_idle.getpixel((0, 0))[3], 10)
        self.assertNotEqual(img_idle.tobytes(), img_hover.tobytes())


class TestNotificationAnalyzer(unittest.TestCase):
    def test_classifies_prioritizes_and_redacts_otp_and_secrets(self):
        events = [
            {"id": "1", "source": "WhatsApp", "labels": ["WhatsApp", "Mummy", "Can you call me urgently?"]},
            {"id": "2", "source": "Messages", "labels": ["Messages", "Bank", "Your OTP is 849201. Do not share."]},
            {"id": "3", "source": "Chrome", "labels": ["Chrome", "Store", "Mega Sale 50% off coupon limited time"]},
            {"id": "4", "source": "GitHub", "labels": ["GitHub", "jarvis", "Build failed on main branch"]},
            {"id": "5", "source": "App", "labels": ["App", "Alert", "Token AIzaSyD123456789012345678901234567890 leaked"]},
        ]
        res = notif.analyze_notifications(events)
        self.assertTrue(res["ok"])
        self.assertEqual(res["total"], 5)
        joined = str(res)
        self.assertNotIn("849201", joined)
        self.assertNotIn("AIzaSyD123456789012345678901234567890", joined)
        self.assertIn("[REDACTED_CODE]", joined)
        self.assertIn("[REDACTED_SECRET]", joined)
        # Urgent items sorted before promo noise.
        self.assertEqual(res["notifications"][0]["priority"], "urgent")
        self.assertEqual(res["notifications"][-1]["category"], "promo_noise")

        only_imp = notif.analyze_notifications(events, only_important=True)
        self.assertTrue(all(x["priority"] in ("urgent", "important") for x in only_imp["notifications"]))

    def test_notification_monitor_baselines_then_flags_new(self):
        mon = notif.NotificationMonitor()
        e1 = [{"id": "a", "source": "WhatsApp", "labels": ["WhatsApp", "Rahul", "Hey?"]}]
        self.assertEqual(mon.poll_new(e1), [])
        e2 = e1 + [{"id": "b", "source": "System", "labels": ["System", "Error", "Crash detected"]}]
        fresh = mon.poll_new(e2)
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]["category"], "error_alert")

        # Toast UIA chrome is stripped and Phone Link / duplicate IDs dedup cleanly.
        noisy = [
            {
                "id": "wa-1",
                "source": "New notification from WhatsApp, Saiteja,",
                "labels": [
                    "New notification: WhatsApp",
                    "Settings for this notification",
                    "Move this notification to Notification Center",
                    "Saiteja",
                    "Can you check this?",
                    "Type a reply",
                    "Send",
                ],
            },
            {
                "id": "wa-2",
                "source": "New notification from WhatsApp, WhatsApp",
                "labels": [
                    "New notification: WhatsApp",
                    "Settings for this notification",
                    "Saiteja",
                    "Can you check this? - via Phone Link",
                    "Reply",
                    "Send",
                ],
            },
        ]
        cleaned = mon.poll_new(e2 + noisy)
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["app"], "WhatsApp")
        self.assertEqual(cleaned[0]["sender"], "Saiteja")
        self.assertNotIn("Settings for this notification", cleaned[0]["message"])
        self.assertNotIn("Type a reply", cleaned[0]["message"])
        self.assertEqual(notif.format_notification_summary(cleaned[0]), "WhatsApp — Saiteja: Can you check this?")

        # Casual 'nothing' toast with UIA 'Reply' button must NOT falsely trigger IMPORTANT / needs_reply.
        casual = notif.classify_notification({
            "id": "wa-3",
            "source": "New notification from WhatsApp, WhatsApp",
            "labels": ["New notification: WhatsApp", "Settings for this notification", "Move this notification to Notification Center", "Saiteja nothing", "via Phone Link", "Reply", "Send"],
        })
        self.assertEqual(casual["priority"], "normal")
        self.assertFalse(casual["needs_reply"])
        self.assertEqual(notif.format_notification_summary(casual), "WhatsApp: Saiteja nothing")

    def test_menu_ocr_ignores_top_caption_sentence(self):
        with mock.patch.object(dj, "_collect_ui_elements", return_value=[]), \
             mock.patch.object(dj.pyautogui, "size", return_value=(2880, 1800)), \
             mock.patch.object(dj, "_ocr_extract_lines", return_value=[
                 {"t": "Delete cheddam ante WhatsApp hang avthundi", "cx": 2074, "cy": 56},
                 {"t": "Delete", "cx": 2700, "cy": 1450},
             ]):
            hit = dj._find_menu_or_dialog_item(("delete",), exact_only=False, use_ocr=True)
            self.assertIsNotNone(hit)
            self.assertEqual(hit["name"], "Delete")
            self.assertEqual(hit["cy"], 1450)


class TestClipboardHistory(unittest.TestCase):
    def test_records_searches_dedups_and_skips_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            store = ch.ClipboardHistory()
            store.enable(pathlib.Path(td) / "clip.json")
            self.assertTrue(store.record("https://github.com/shashank/jarvis")["ok"])
            self.assertTrue(store.record("hello world note")["ok"])
            self.assertFalse(store.record("AIzaSyD123456789012345678901234567890")["ok"])
            self.assertFalse(store.record("password=mySuperSecret123")["ok"])
            # Duplicate moves to top without duplicating entry.
            store.record("https://github.com/shashank/jarvis")
            res = store.search()
            self.assertEqual(res["total"], 2)
            self.assertIn("github.com", res["items"][0]["preview"])
            found = store.search("hello")
            self.assertEqual(len(found["items"]), 1)
            store.clear()
            self.assertEqual(store.search()["total"], 0)


class TestSplitFileIndex(unittest.TestCase):
    def test_migrates_legacy_table_and_searches_fast(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td) / "docs"
            root.mkdir()
            f1 = root / "QuantumReport.txt"
            f1.write_text("superposition entanglement pruning notes", encoding="utf-8")
            db_path = pathlib.Path(td) / "file_index.db"

            # Create legacy single-table schema.
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """CREATE TABLE files (
                    path TEXT PRIMARY KEY, name TEXT NOT NULL, stem TEXT NOT NULL, ext TEXT NOT NULL,
                    folder TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, name_norm TEXT NOT NULL,
                    content_text TEXT NOT NULL, content_norm TEXT NOT NULL, indexed_at REAL NOT NULL
                )"""
            )
            st_f = f1.stat()
            conn.execute(
                "INSERT INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(f1.resolve()), f1.name, f1.stem, f1.suffix, str(root), st_f.st_size, st_f.st_mtime,
                 "quantumreport txt docs", "superposition entanglement pruning notes", "superposition entanglement pruning notes", time.time()),
            )
            conn.commit()
            conn.close()

            idx = fi.FileIndex()
            idx.enable(db_path=db_path, allowed_folders=[str(root)])

            conn = sqlite3.connect(str(db_path))
            file_cols = [r[1] for r in conn.execute("PRAGMA table_info(files)").fetchall()]
            self.assertNotIn("content_text", file_cols)
            self.assertNotIn("content_norm", file_cols)
            cnt = conn.execute("SELECT COUNT(*) FROM file_contents").fetchone()[0]
            conn.close()
            self.assertEqual(cnt, 1)

            # Both filename and content searches must work after split.
            r_name = idx.search("QuantumReport")
            self.assertEqual(len(r_name["matches"]), 1)
            r_body = idx.search("entanglement pruning")
            self.assertEqual(len(r_body["matches"]), 1)
            self.assertEqual(r_body["matches"][0]["matched_in"], "content")
            self.assertIn("entanglement", r_body["matches"][0]["snippet"])


class TestDomReaderAndForms(unittest.TestCase):
    def test_cdp_js_syntax(self):
        for label, code in (("read_page", cdp._READ_PAGE_JS), ("fill_form", cdp._FILL_FORM_JS)):
            proc = subprocess.run(
                ["node", "-e", "new Function(require('fs').readFileSync(0, 'utf8'));"],
                input=code, text=True, capture_output=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, f"{label} syntax error: {proc.stderr}")

    def test_form_profile_blocks_secrets_and_derives_names(self):
        acc, rej = forms.validate_profile_updates({
            "full_name": "Shashank Janagam",
            "email": "s@example.com",
            "password": "nope",
            "otp": "1234",
            "card_number": "4111 1111 1111 1111",
            "aadhaar": "123456789012",
            "github": "https://github.com/shashank",
        })
        self.assertIn("full_name", acc)
        self.assertIn("github", acc)
        self.assertEqual(set(rej), {"password", "otp", "card_number", "aadhaar"})

        with tempfile.TemporaryDirectory() as td:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(td) / "state.json")
            saved = store.save_form_profile({"full_name": "Shashank Janagam", "email": "s@example.com", "password": "bad"})
            self.assertEqual(saved["rejected_keys"], ["password"])
            dom = mock.Mock()
            dom.is_connected.return_value = True
            dom.fill_form.return_value = {"ok": True, "filled": [{"field": "full_name"}]}
            res = forms.autofill_web_form(dom, store.get_form_profile())
            self.assertTrue(res["paused_before_submit"])
            sent_map = dom.fill_form.call_args[0][0]
            self.assertEqual(sent_map["first_name"], "Shashank")
            self.assertEqual(sent_map["last_name"], "Janagam")


class TestRoutinesSystemAndAnnotations(unittest.TestCase):
    def test_reminder_and_routine_scheduler(self):
        now = dt.datetime(2026, 12, 30, 9, 0, 0).timestamp()
        due = rt.parse_reminder_when("in 5 minutes", now_ts=now)
        self.assertAlmostEqual(due, now + 300.0, delta=0.1)

        with tempfile.TemporaryDirectory() as td:
            sched = rt.RoutineScheduler()
            sched.enable(pathlib.Path(td) / "routines.json")
            fired_r, fired_rt = [], []
            sched.set_callbacks(on_reminder=fired_r.append, on_routine=fired_rt.append)
            r1 = sched.add_reminder("Drink water", delay_seconds=10)
            self.assertTrue(r1["ok"])
            # Unsafe step rejected; safe step accepted.
            rt_res = sched.add_routine("Morning", "09:00", "open_app:vscode; delete_all_files; summarize_notifications")
            self.assertTrue(rt_res["ok"])
            self.assertEqual(rt_res["rejected_steps"], ["delete_all_files"])
            self.assertEqual(rt_res["routine"]["steps"], ["open_app:vscode", "summarize_notifications"])

            due_r, due_rt = sched.tick(now_ts=now)
            self.assertEqual(len(due_rt), 1)
            self.assertEqual(len(fired_rt), 1)
            # Second tick same day must not re-fire routine.
            _, due_rt2 = sched.tick(now_ts=now + 10)
            self.assertEqual(due_rt2, [])

            sched.tick(now_ts=time.time() + 15)
            self.assertEqual(len(fired_r), 1)

    def test_system_sleep_requires_confirmation_and_layouts_roundtrip(self):
        res_sleep = sysc.system_control("sleep", confirmed=False)
        self.assertFalse(res_sleep["ok"])
        self.assertTrue(res_sleep["needs_confirmation"])
        st_info = sysc.get_system_status()
        self.assertTrue(st_info["ok"])
        self.assertIn("ram_percent", st_info)

        with tempfile.TemporaryDirectory() as td:
            lp = pathlib.Path(td) / "layouts.json"
            fake_wins = [{"hwnd": 10, "title": "main.py - Visual Studio Code", "x": 0, "y": 0, "w": 900, "h": 700, "maximized": False}]
            with mock.patch.object(sysc, "_enum_visible_windows", return_value=fake_wins):
                s = sysc.window_layout("save", "coding", path=lp)
                self.assertTrue(s["ok"])
                self.assertEqual(sysc.window_layout("list", path=lp)["layouts"], {"coding": 1})
                self.assertTrue(sysc.window_layout("delete", "coding", path=lp)["removed"])

    def test_render_annotations_draws_visible_shapes(self):
        img = ann.render_annotations([
            {"kind": "box", "x": 100, "y": 100, "x2": 300, "y2": 220, "text": "Click here", "color": "cyan"},
            {"kind": "arrow", "x": 500, "y": 150, "x2": 620, "y2": 260, "color": "yellow"},
            {"kind": "circle", "x": 400, "y": 400, "color": "#22cc88"},
        ], 800, 600)
        self.assertEqual(img.size, (800, 600))
        self.assertGreater(img.getchannel("A").getbbox()[2], 0)


class TestMultiChatWatchAndToolWiring(unittest.TestCase):
    def test_quiet_hours_overnight_and_daytime(self):
        night_ts = dt.datetime(2026, 12, 30, 23, 30).timestamp()
        day_ts = dt.datetime(2026, 12, 30, 12, 0).timestamp()
        self.assertTrue(dj._in_quiet_hours("23:00-07:00", now_ts=night_ts))
        self.assertFalse(dj._in_quiet_hours("23:00-07:00", now_ts=day_ts))
        self.assertTrue(dj._in_quiet_hours("11:30-13:00", now_ts=day_ts))

    def test_multi_chat_registry_keeps_both_active_and_stops_individually(self):
        def _idle_worker(contact, goal, stop_condition="", opening_message="", max_replies=0, max_minutes=15.0,
                         poll_seconds=1.5, stop_event=None, my_gen=0, tone="", quiet_hours="", job_key=""):
            stop_event.wait(timeout=2.0)
            with dj._WATCH_LOCK:
                if job_key in dj._WATCH_JOBS and dj._WATCH_JOBS[job_key]["gen"] == my_gen:
                    dj._WATCH_JOBS.pop(job_key, None)
                if not dj._WATCH_JOBS:
                    dj.WATCH_ACTIVE.clear()

        with mock.patch.object(dj, "_watch_chat_worker", side_effect=_idle_worker):
            dj.cancel_watch_chat("reset")
            r1 = dj.start_watch_chat("Mummy", "reply warmly", tone="polite Telugu")
            r2 = dj.start_watch_chat("Saiteja", "reply casually", tone="Tenglish", quiet_hours="23:00-07:00")
            self.assertEqual(set(r2["active_contacts"]), {"Mummy", "Saiteja"})
            self.assertEqual(dj.active_watch_count(), 2)
            dj.cancel_watch_chat("stop one", contact="Mummy")
            time.sleep(0.08)
            remaining = [j["contact"] for j in dj.active_watch_contacts()]
            self.assertEqual(remaining, ["Saiteja"])
            self.assertTrue(dj.WATCH_ACTIVE.is_set())
            dj.cancel_watch_chat("stop all")
            time.sleep(0.08)
            self.assertEqual(dj.active_watch_count(), 0)
            self.assertFalse(dj.WATCH_ACTIVE.is_set())

    def test_sleep_cancelable_isolates_per_contact_gen(self):
        with dj._WATCH_LOCK:
            dj._WATCH_JOBS.clear()
            dj._WATCH_GEN = 2
            ev1 = threading.Event()
            ev2 = threading.Event()
            dj._WATCH_JOBS["mummy"] = {"contact": "Mummy", "gen": 1, "stop_event": ev1, "thread": None}
            dj._WATCH_JOBS["saiteja"] = {"contact": "Saiteja", "gen": 2, "stop_event": ev2, "thread": None}
        try:
            # Mummy (gen=1) MUST stay alive even though global _WATCH_GEN is 2 (Saiteja)!
            self.assertFalse(dj._sleep_cancelable(0.05, stop_event=ev1, my_gen=1, job_key="mummy"))
            self.assertFalse(dj._sleep_cancelable(0.05, stop_event=ev2, my_gen=2, job_key="saiteja"))
            # Stopping Mummy cancels ONLY Mummy; Saiteja stays alive.
            dj.cancel_watch_chat("stop one", contact="Mummy")
            self.assertTrue(dj._sleep_cancelable(0.05, stop_event=ev1, my_gen=1, job_key="mummy"))
            self.assertFalse(dj._sleep_cancelable(0.05, stop_event=ev2, my_gen=2, job_key="saiteja"))
        finally:
            with dj._WATCH_LOCK:
                dj._WATCH_JOBS.clear()

    def test_multi_chat_other_open_chat_still_triggers_via_notification(self):
        ev_stop = threading.Event()
        fake_win = mock.Mock(_hWnd=999)
        fake_win.title = "WhatsApp"
        state = {"active_chat": "Saiteja", "polls": 0}

        def _fake_notifs():
            state["polls"] += 1
            if state["polls"] >= 2:
                return [{"id": "n-mummy-1", "source": "WhatsApp", "labels": ["WhatsApp", "Mummy", "Lunch tinnava?"]}]
            return []

        def _fake_header(contact, sw, sh):
            ok = state["active_chat"].lower() == contact.lower()
            return ok, state["active_chat"]

        def _fake_click(*a, **kw):
            state["active_chat"] = "Mummy"

        switched = threading.Event()
        def _fake_plan(contact, *a, **kw):
            self.assertEqual(contact, "Mummy")
            switched.set()
            ev_stop.set()
            return {"action": "wait"}

        with dj._WATCH_LOCK:
            dj._WATCH_JOBS.clear()
            dj._WATCH_GEN = 11
            dj._WATCH_JOBS["mummy"] = {"contact": "Mummy", "goal": "reply", "gen": 10, "stop_event": ev_stop, "thread": None}
            dj._WATCH_JOBS["saiteja"] = {"contact": "Saiteja", "goal": "reply", "gen": 11, "stop_event": threading.Event(), "thread": None}
        try:
            with mock.patch.object(dj, "_collect_notification_events", side_effect=_fake_notifs), \
                 mock.patch.object(dj, "_is_chat_window_active", return_value=True), \
                 mock.patch.object(dj, "_verify_chat_header_matches", side_effect=_fake_header), \
                 mock.patch.object(dj, "_find_chat_app_window", return_value=fake_win), \
                 mock.patch.object(dj, "_pick_unique_chat_candidate", return_value=({"cx": 150, "cy": 300, "name": "Mummy"}, [])), \
                 mock.patch.object(dj, "execute_goal_loop", side_effect=AssertionError("Should never invoke execute_goal_loop")), \
                 mock.patch.object(dj, "_activate_window"), \
                 mock.patch.object(dj, "_activate_hwnd_safe"), \
                 mock.patch.object(dj, "_uia_fg_hwnd", return_value=999), \
                 mock.patch.object(dj.pyautogui, "position", return_value=None), \
                 mock.patch.object(dj.pyautogui, "size", return_value=(1920, 1080)), \
                 mock.patch.object(dj.pyautogui, "click", side_effect=_fake_click), \
                 mock.patch.object(dj, "_collect_chat_thread_lines", return_value=["Lunch tinnava?"]), \
                 mock.patch.object(dj, "_chat_thread_thumb", return_value=None), \
                 mock.patch.object(dj, "capture_screen_jpeg_b64", return_value="img"), \
                 mock.patch.object(dj, "_plan_chat_reply", side_effect=_fake_plan):
                t = threading.Thread(
                    target=dj._watch_chat_worker,
                    args=("Mummy", "reply", "", "", 0, 1.0, 0.8, ev_stop, 10, "", "", "mummy"),
                    daemon=True,
                )
                t.start()
                self.assertTrue(switched.wait(timeout=3.5), "Mummy watch must trigger even while Saiteja is open in WhatsApp")
                ev_stop.set()
                t.join(timeout=1.5)
        finally:
            ev_stop.set()
            with dj._WATCH_LOCK:
                dj._WATCH_JOBS.clear()

    def test_watch_chat_does_not_block_on_desktop_lock(self):
        held = threading.Event()
        release = threading.Event()

        def _hold():
            with dj.nav.DESKTOP:
                held.set()
                release.wait(timeout=2.0)

        t = threading.Thread(target=_hold, daemon=True)
        t.start()
        self.assertTrue(held.wait(timeout=1.0))
        try:
            with mock.patch.object(dj, "start_watch_chat", return_value={"ok": True, "status": "watching", "contact": "Mummy"}) as st_mock, \
                 mock.patch.object(dj, "capture_screen_jpeg_b64", return_value=None):
                res, _ = dj.run_tool("watch_chat", {"contact": "Mummy", "goal": "reply warmly"})
            self.assertTrue(res["ok"])
            self.assertEqual(res["contact"], "Mummy")
            st_mock.assert_called_once()
        finally:
            release.set()
            t.join(timeout=1.0)

    def test_guard_turn_tool_call_defines_sig_and_scopes_scroll(self):
        seen: dict = {}
        counts: dict = {}
        self.assertIsNone(dj._guard_turn_tool_call("send_chat_message", {"contact": "Mummy", "message": "hi"}, seen, counts, set(), False))
        dup = dj._guard_turn_tool_call("send_chat_message", {"contact": "Mummy", "message": "hi"}, seen, counts, set(), False)
        self.assertTrue(dup["deduplicated"])
        # Non-scroll calls when turn_media_state is non-empty must NOT be treated as duplicate scrolls.
        seen2: dict = {}
        self.assertIsNone(dj._guard_turn_tool_call("list_reminders", {}, seen2, {}, set(), False, turn_media_state={"paused"}))
        self.assertIsNone(dj._guard_turn_tool_call("analyze_notifications", {}, seen2, {}, set(), False, turn_media_state={"paused"}))
        # Second scroll_screen in the same batch IS deduplicated.
        seen3: dict = {}
        self.assertIsNone(dj._guard_turn_tool_call("scroll_screen", {"amount": -300}, seen3, {}, set(), False))
        sdup = dj._guard_turn_tool_call("scroll_screen", {"amount": -500}, seen3, {}, set(), False)
        self.assertTrue(sdup["deduplicated"])

    def test_screenshot_and_send_captures_before_sharing(self):
        from PIL import Image
        order: list[str] = []
        fake_img = Image.new("RGB", (320, 200), (20, 40, 80))

        def _fake_grab(*a, **kw):
            order.append("grab")
            return fake_img

        def _fake_share(raw_path, contact, app="whatsapp", caption="", send=True):
            order.append("share")
            self.assertTrue(pathlib.Path(raw_path).is_file())
            self.assertEqual(contact, "Saiteja")
            return {"ok": True, "shared": True, "name": pathlib.Path(raw_path).name}, None

        with tempfile.TemporaryDirectory() as td:
            shot_dir = pathlib.Path(td) / "Jarvis Screenshots"
            shot_dir.mkdir()
            with mock.patch.object(dj, "_screenshot_save_dir", return_value=shot_dir), \
                 mock.patch.object(dj.ImageGrab, "grab", side_effect=_fake_grab), \
                 mock.patch.object(dj.file_index.INDEX, "validate_path", side_effect=lambda p: (pathlib.Path(p), "")), \
                 mock.patch.object(dj.file_dlg, "copy_file_to_clipboard", return_value={"ok": True}), \
                 mock.patch.object(dj, "_share_file_verified", side_effect=_fake_share):
                res, _ = dj._capture_and_share_screenshot(contact="Saiteja", mode="full", caption="Look at this")
                self.assertTrue(res["ok"])
                self.assertEqual(order, ["grab", "share"])
                self.assertEqual(res["screenshot_mode"], "full")

                # Save-only mode (no contact) copies screenshot to clipboard.
                res_save, _ = dj._capture_and_share_screenshot(mode="region", region=(100, 100, 600, 500))
                self.assertTrue(res_save["ok"])
                self.assertTrue(res_save["saved_only"])
                self.assertTrue(res_save["copied_to_clipboard"])

    def test_monitor_prefs_persist_across_restarts(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "state.json"
            s1 = st.JarvisStateStore()
            s1.enable(p)
            s1.set_monitor_prefs(enabled=False, auto_skip_ads=True, skip_intros=False, auto_dismiss_popups=True, proactive_alerts=False)

            s2 = st.JarvisStateStore()
            s2.enable(p)
            prefs = s2.get_monitor_prefs()
            self.assertFalse(prefs["enabled"])
            self.assertTrue(prefs["auto_skip_ads"])
            self.assertFalse(prefs["skip_intros"])
            self.assertTrue(prefs["auto_dismiss_popups"])
            self.assertFalse(prefs["proactive_alerts"])

    def test_youtube_shortcuts_mapping_and_safety(self):
        self.assertEqual(dj._resolve_youtube_shortcut("pause"), (["k"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("play"), (["k"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("skip_forward", seconds=30), (["l"], 3))
        self.assertEqual(dj._resolve_youtube_shortcut("forward", seconds=5), (["right"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("rewind", seconds=20), (["j"], 2))
        self.assertEqual(dj._resolve_youtube_shortcut("rewind", seconds=5), (["left"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("mute"), (["m"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("fullscreen"), (["f"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("theater"), (["t"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("miniplayer"), (["i"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("captions"), (["c"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("next_video"), (["shift", "n"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("prev_video"), (["shift", "p"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("speed_up"), (["shift", "."], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("slow_down"), (["shift", ","], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("jump_percent", percent=60), (["6"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("restart"), (["0"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("end"), (["end"], 1))
        self.assertEqual(dj._resolve_youtube_shortcut("search"), (["/"], 1))

        # Safety: refuses to fire YouTube keys when another app is focused.
        with mock.patch.object(dj, "_active_window_title", return_value="Notepad"), \
             mock.patch.object(dj.pyautogui, "press") as mock_press:
            res, _ = dj._youtube_control("pause")
            self.assertFalse(res["ok"])
            mock_press.assert_not_called()

        # On YouTube, pressing pause fires 'k' directly without slow UIA hover/click.
        with mock.patch.object(dj, "_active_window_title", return_value="Python Tutorial - YouTube - Google Chrome"), \
             mock.patch.object(dj, "_inspect_player_play_pause", side_effect=AssertionError("Should use keyboard shortcut 'k' directly")), \
             mock.patch.object(dj, "_screen_thumb", return_value=None), \
             mock.patch.object(dj.pyautogui, "press") as mock_press:
            dj._LAST_MEDIA_INTENT = "pause"
            res, _ = dj._youtube_control("pause")
            self.assertTrue(res["ok"])
            mock_press.assert_called_once_with("k", presses=1, interval=0.01)

    def test_wifi_bluetooth_dnd_and_focus_mode_safety(self):
        # wifi_off MUST ask confirmation (disconnects Jarvis!).
        w_off = sysc.system_control("wifi_off", confirmed=False)
        self.assertFalse(w_off["ok"])
        self.assertTrue(w_off["needs_confirmation"])

        with mock.patch.object(sysc, "_ps_radio", return_value={"ok": True, "radio": "bluetooth", "state": "on"}) as rad:
            bt = sysc.system_control("bluetooth_on")
            self.assertTrue(bt["ok"])
            rad.assert_called_once_with("Bluetooth", "on")

        # Focus mode enables DND, suppresses non-urgent alerts, and restores previous DND on stop.
        dnd_state = {"val": False}
        def _fake_get_dnd():
            return dnd_state["val"]
        def _fake_set_dnd(en):
            dnd_state["val"] = bool(en)
            return {"ok": True, "dnd": bool(en)}

        with mock.patch.object(sysc, "get_dnd_enabled", side_effect=_fake_get_dnd), \
             mock.patch.object(sysc, "set_dnd_enabled", side_effect=_fake_set_dnd), \
             mock.patch.object(sysc, "window_layout", return_value={"ok": False}):
            start_r = sysc.focus_mode("start", preset="coding", minutes=25)
            self.assertTrue(start_r["ok"])
            self.assertTrue(start_r["dnd"])
            self.assertTrue(sysc.is_focus_suppressing_alerts())
            st_r = sysc.focus_mode("status")
            self.assertEqual(st_r["preset"], "coding")
            self.assertGreater(st_r["remaining_minutes"], 20.0)
            stop_r = sysc.focus_mode("stop")
            self.assertFalse(stop_r["active"])
            self.assertFalse(dnd_state["val"])
            self.assertFalse(sysc.is_focus_suppressing_alerts())

    def test_all_new_tools_registered(self):
        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        expected = {
            "cdp_read_page", "analyze_notifications", "screenshot_and_send", "youtube_control", "focus_mode",
            "list_clipboard_history", "paste_clipboard_item", "clear_clipboard_history",
            "save_form_profile", "get_form_profile", "autofill_form",
            "add_reminder", "list_reminders", "cancel_reminder",
            "add_routine", "list_routines", "remove_routine",
            "system_control", "window_layout",
            "annotate_screen", "clear_annotations",
        }
        self.assertTrue(expected.issubset(names), f"Missing: {expected - names}")


if __name__ == "__main__":
    unittest.main()
