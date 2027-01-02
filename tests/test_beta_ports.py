"""Offline unit tests for items 1, 2, 3, 4, 5, 6, 7, 9, and 10 ported from Jarvis-Beta."""
import json
import os
import pathlib
import tempfile
import threading
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

import desktop_jarvis as dj
import jarvis_downloads as dl
import jarvis_file_index as fi
import jarvis_monitor as mon
import jarvis_settings_ui as ui
import jarvis_state as st


class BetaPortsTests(unittest.TestCase):
    def test_1_planner_model_default_and_latency_routing(self):
        self.assertTrue(dj.PLANNER_MODEL)
        self.assertTrue(dj.FAST_MODEL)
        self.assertIn("flash", dj.PLANNER_MODEL)
        self.assertIn("lite", dj.FAST_MODEL)
        with dj._PLANNER_ROUTE_LOCK:
            dj._PLANNER_ROUTE_COOLDOWN.clear()
            dj._PLANNER_KEY_LATENCY.clear()
        try:
            dj._planner_record_latency("key-slow", "gemini-3.5-flash", 2.8)
            dj._planner_record_latency("key-fast", "gemini-3.5-flash", 0.4)
            routes = dj._planner_route_candidates(["key-slow", "key-fast"], ["gemini-3.5-flash", "gemini-3.5-flash-lite"])
            self.assertEqual(routes[0][1], "key-fast")
            self.assertEqual(routes[0][2], "gemini-3.5-flash")
            self.assertEqual(routes[1][1], "key-slow")
        finally:
            with dj._PLANNER_ROUTE_LOCK:
                dj._PLANNER_ROUTE_COOLDOWN.clear()
                dj._PLANNER_KEY_LATENCY.clear()

    def test_1b_four_key_round_robin_and_env_precedence(self):
        import jarvis_config as jc

        four = ["k-one", "k-two", "k-three", "k-four"]
        with dj._PLANNER_ROUTE_LOCK:
            dj._PLANNER_ROUTE_COOLDOWN.clear()
            dj._PLANNER_KEY_LATENCY.clear()
            dj._PLANNER_RR_CURSOR = 0
        try:
            # Record normal latencies across all keys — healthy keys must STILL rotate evenly!
            for k, lat in zip(four, (0.5, 0.7, 0.6, 0.8)):
                dj._planner_record_latency(k, dj.PLANNER_MODEL, lat)

            first_keys = []
            for _ in range(5):
                ordered = dj._planner_ordered_keys(four, advance=True)
                routes = dj._planner_route_candidates(ordered, [dj.PLANNER_MODEL])
                first_keys.append(routes[0][1])
            self.assertEqual(first_keys, ["k-two", "k-three", "k-four", "k-one", "k-two"])

            # Highest-priority .env with keys wins (does not pull stale keys from lower-priority .env),
            # sorts naturally, and splits comma-separated key lists cleanly.
            with tempfile.TemporaryDirectory() as td:
                p_high = pathlib.Path(td) / "high.env"
                p_low = pathlib.Path(td) / "low.env"
                p_high.write_text(
                    "GEMINI_API_KEY2=dummy-2\n"
                    "GEMINI_API_KEY4=dummy-4\n"
                    "GEMINI_API_KEY1=dummy-1\n"
                    "GEMINI_API_KEY3=dummy-3\n",
                    encoding="utf-8",
                )
                p_low.write_text("GEMINI_API_KEY=stale-legacy\n", encoding="utf-8")
                with patch.object(jc, "get_env_search_paths", return_value=[p_high, p_low]):
                    self.assertEqual(
                        jc.load_gemini_keys(),
                        ["dummy-1", "dummy-2", "dummy-3", "dummy-4"],
                    )
                p_high.write_text("GOOGLE_API_KEYS=g-1, g-2; g-3, g-4\n", encoding="utf-8")
                with patch.object(jc, "get_env_search_paths", return_value=[p_high, p_low]):
                    self.assertEqual(jc.load_gemini_keys(), ["g-1", "g-2", "g-3", "g-4"])
        finally:
            with dj._PLANNER_ROUTE_LOCK:
                dj._PLANNER_ROUTE_COOLDOWN.clear()
                dj._PLANNER_KEY_LATENCY.clear()
                dj._PLANNER_RR_CURSOR = 0

    def test_2_extract_wa_file_request_and_fast_watch_plan(self):
        r1 = dl.extract_wa_file_request("Bro send me the agentic trading pdf plz")
        self.assertIsNotNone(r1)
        self.assertEqual(r1["file_type"], "pdf")
        self.assertIn("agentic", r1["query"])

        r2 = dl.extract_wa_file_request("Bhai resume.pdf bhej na")
        self.assertIsNotNone(r2)
        self.assertEqual(r2["file_type"], "pdf")
        self.assertEqual(r2["query"], "resume")

        r3 = dl.extract_wa_file_request("Mama internship notes pampu")
        self.assertIsNotNone(r3)
        self.assertIn("internship", r3["query"])

        self.assertIsNone(dl.extract_wa_file_request("Hi bro how are you doing today?"))

        fake_st = {"header_contact": "Mummy", "messages": [{"text": "Send resume.pdf", "is_out": False}]}
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_st), \
             patch.object(dj, "_generate_fast_chat_reply") as mock_llm:
            plan = dj._fast_plan_watch_reply("Mummy", "reply warmly", "", [], "")
            self.assertEqual(plan["action"], "send_file")
            self.assertEqual(plan["file_query"], "resume")
            mock_llm.assert_not_called()

        fake_st2 = {"header_contact": "Mummy", "messages": [{"text": "Had lunch?", "is_out": False}]}
        with patch.object(dj, "_read_whatsapp_structured_state", return_value=fake_st2), \
             patch.object(dj, "_generate_fast_chat_reply", return_value="Yes amma, just finished!"):
            plan2 = dj._fast_plan_watch_reply("Mummy", "reply in Tenglish", "", [], "")
            self.assertEqual(plan2["action"], "reply")
            self.assertEqual(plan2["reply_text"], "Yes amma, just finished!")

    def test_3_speed_defaults(self):
        self.assertLessEqual(dj.pyautogui.PAUSE, 0.02)
        import inspect
        sig = inspect.signature(dj.capture_screen_jpeg_b64)
        self.assertEqual(sig.parameters["max_dim"].default, 1280)
        self.assertEqual(sig.parameters["quality"].default, 65)

    def test_4_open_app_uri_guard_and_pwa_parser(self):
        res_bad, _ = dj._dispatch_tool("open_app", {"name": "shell:AppsFolder\\Something"})
        self.assertFalse(res_bad["ok"])
        res_unk, _ = dj._dispatch_tool("open_app", {"name": "weirdproto:foo"})
        self.assertFalse(res_unk["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            lnk = pathlib.Path(tmp) / "MyApp.lnk"
            payload = '--profile-directory="Profile 2" --app-id=abcdefghijklmnopqrstuvwxyzabcdef'.encode("utf-16-le")
            lnk.write_bytes(b"\x4c\x00\x00\x00" + payload)
            self.assertEqual(dj._extract_pwa_args_from_lnk(lnk), ("Profile 2", "abcdefghijklmnopqrstuvwxyzabcdef"))

    def test_5_compound_action_queue(self):
        clauses = dj._extract_action_queue("Open Notepad, then write hello, and open Chrome")
        self.assertGreaterEqual(len(clauses), 3)
        hint = dj._build_queue_hint("Open Notepad, then write hello, and open Chrome", ["open_app"])
        self.assertIn("1/3", hint)
        self.assertIn("write hello", hint.lower())
        self.assertEqual(dj._build_queue_hint("Open Notepad", ["open_app"]), "")

    def test_6_live_tools_compact_and_exclude_disabled_groups(self):
        raw = dj.TOOLS
        compact = dj._build_live_tools(raw)
        raw_names = {d["name"] for d in raw[0]["functionDeclarations"]}
        cmp_names = {d["name"] for d in compact[0]["functionDeclarations"]}
        self.assertEqual(raw_names - cmp_names, set(dj._LIVE_EXCLUDED_TOOLS))
        self.assertEqual(len(dj._LIVE_EXCLUDED_TOOLS), 11)
        for dropped in ("add_reminder", "list_reminders", "cancel_reminder", "add_routine", "list_routines", "remove_routine", "annotate_screen", "clear_annotations", "save_form_profile", "get_form_profile", "autofill_form"):
            self.assertNotIn(dropped, cmp_names)
        for kept in ("open_app", "watch_chat", "send_chat_message", "find_file", "upload_file", "organize_downloads", "system_control", "focus_mode", "analyze_notifications", "list_clipboard_history", "window_layout", "watch_github_action"):
            self.assertIn(kept, cmp_names)
        self.assertLess(len(json.dumps(compact)), len(json.dumps(raw)))

    def test_7_organize_downloads_preview_confirm_undo_and_time_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            dl_dir = root / "Downloads"
            dl_dir.mkdir()
            (dl_dir / "report.pdf").write_bytes(b"%PDF-1.4 test")
            (dl_dir / "photo.png").write_bytes(b"\x89PNG fake")
            (dl_dir / "partial.crdownload").write_bytes(b"tmp")
            (dl_dir / ".env").write_text("SECRET=1", encoding="utf-8")
            (dl_dir / "PDFs").mkdir()
            (dl_dir / "PDFs" / "report.pdf").write_bytes(b"%PDF existing")

            manifest = root / "undo.json"
            with patch.object(dl, "_get_undo_manifest_path", return_value=manifest):
                # Apply without preview/confirm must fail.
                self.assertFalse(dl.organize_downloads("apply", confirm=False, downloads_dir=str(dl_dir))["ok"])
                self.assertFalse(dl.organize_downloads("apply", confirm=True, downloads_dir=str(dl_dir))["ok"])

                prev = dl.organize_downloads("preview", downloads_dir=str(dl_dir))
                self.assertTrue(prev["ok"])
                self.assertEqual(prev["total_files"], 2)  # skips .crdownload and .env!

                app = dl.organize_downloads("apply", confirm=True, downloads_dir=str(dl_dir))
                self.assertTrue(app["ok"])
                self.assertEqual(app["moved_count"], 2)
                self.assertTrue((dl_dir / "PDFs" / "report (1).pdf").is_file())  # collision-safe!
                self.assertTrue((dl_dir / "Images" / "photo.png").is_file())
                self.assertTrue((dl_dir / "partial.crdownload").is_file())
                self.assertTrue((dl_dir / ".env").is_file())

                und = dl.organize_downloads("undo", downloads_dir=str(dl_dir))
                self.assertTrue(und["ok"])
                self.assertEqual(und["moved_back"], 2)
                self.assertTrue((dl_dir / "report.pdf").is_file())
                self.assertTrue((dl_dir / "photo.png").is_file())

            # Test time_filter on FileIndex.
            idx = fi.FileIndex()
            idx.enable(db_path=root / "idx.db", allowed_folders=[str(dl_dir)])
            today_f = dl_dir / "notes_today.txt"
            old_f = dl_dir / "notes_old.txt"
            today_f.write_text("alpha fresh", encoding="utf-8")
            old_f.write_text("alpha stale", encoding="utf-8")
            old_ts = time.time() - 40 * 86400
            os.utime(old_f, (old_ts, old_ts))
            idx.scan()
            r_today = idx.search("notes", time_filter="today")
            self.assertEqual([m["name"] for m in r_today["matches"]], ["notes_today.txt"])
            r_all = idx.search("notes")
            self.assertEqual(len(r_all["matches"]), 2)

    def test_9_window_title_and_screen_visual_rules(self):
        m = mon.ScreenMonitor()
        m._auto_skip_ads = False
        m._skip_intros = False
        m._auto_dismiss_popups = False
        m._proactive_alerts = False
        self.assertTrue(m.add_rule(condition="Zoom", rule_type="window_title", action_type="notify", repeat=False)["ok"])
        self.assertTrue(m.add_rule(condition="red error badge", rule_type="screen_visual", action_type="notify", repeat=False)["ok"])
        emitted = []
        vis_mock = Mock(return_value=(True, "red error badge visible"))
        fake_core = SimpleNamespace(
            APP_EXIT=threading.Event(),
            GOAL_ACTIVE=threading.Event(),
            cdp=None,
            _screen_thumb=lambda: b"f1",
            _thumb_changed=lambda a, b: a != b,
            _active_window_title=lambda: "Zoom Meeting",
            _collect_screen_text=lambda **kw: [],  # empty UIA text must NOT block window_title or screen_visual!
            _check_visual_condition=vis_mock,
            _emit_watch_notice=lambda msg: emitted.append(msg),
        )
        m._tick(fake_core)
        vis_mock.assert_called_once()
        self.assertEqual(m.status()["rules_triggered"], 2)
        self.assertEqual(len(m.list_rules()["rules"]), 0)

    def test_10_wsola_speed_and_runtime_prefs_persistence_and_settings_ui(self):
        # Test WSOLA pure-NumPy math without opening audio device.
        ap = object.__new__(dj.AudioPlayer)
        ap._tlock = threading.Lock()
        ap._buf = bytearray()
        ap._speed = 1.0
        ap._speed_in = np.empty(0, dtype=np.float32)
        ap._speed_tail = None
        ap._speed_nom = 0
        t = np.linspace(0, 0.25, int(24000 * 0.25), endpoint=False)
        pcm = (np.sin(2 * np.pi * 440 * t) * 12000).astype("<i2").tobytes()
        # 1.0x is bit-for-bit bypass.
        self.assertEqual(ap._time_scale_push_locked(pcm), pcm)
        # 1.25x produces shorter output without crashing.
        ap.set_speed(1.25)
        scaled = ap._time_scale_push_locked(pcm)
        self.assertGreater(len(scaled), 0)
        self.assertLess(len(scaled), len(pcm))

        # Runtime prefs persist in JarvisStateStore and render cleanly in Settings UI.
        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            saved = store.set_runtime_prefs(live_fps=1.2, spoken_speed=1.25, voice="Puck", custom_instructions="Keep answers super crisp.")
            self.assertEqual(saved["voice"], "Puck")
            store2 = st.JarvisStateStore()
            store2.enable(pathlib.Path(tmp) / "state.json")
            rt2 = store2.get_runtime_prefs()
            self.assertEqual(rt2, {"live_fps": 1.2, "spoken_speed": 1.25, "voice": "Puck", "custom_instructions": "Keep answers super crisp."})

            root_tk = tk.Tk()
            root_tk.withdraw()
            try:
                with patch.object(st, "STATE", store2):
                    win = ui.JarvisSettingsWindow(parent=root_tk)
                    win._select_tab("style")
                    self.assertEqual(win._rt_voice.get(), "Puck")
                    self.assertAlmostEqual(float(win._rt_speed.get()), 1.25, places=2)
                    self.assertAlmostEqual(float(win._rt_fps.get()), 1.2, places=2)
                    win.win.destroy()
            finally:
                root_tk.destroy()


if __name__ == "__main__":
    unittest.main()
