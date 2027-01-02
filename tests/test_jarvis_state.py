"""Unit tests for persistent local state: 24h activity, behaviors, and preferences (jarvis_state)."""
import pathlib
import tempfile
import time
import unittest

import desktop_jarvis as j
import jarvis_monitor as mon
import jarvis_navigation as nav
import jarvis_state as st


class PersistentStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_path = pathlib.Path(self._tmp.name) / "state.json"

    def tearDown(self):
        st.STATE.disable()
        j.SCREEN_MONITOR.set_on_rules_change(None)
        nav.set_route_change_callback(None)
        self._tmp.cleanup()

    def test_preferences_persist_and_forget_across_restart(self):
        s1 = st.JarvisStateStore()
        s1.enable(self.state_path)
        self.assertTrue(s1.remember("Union Bank of India", key="preferred_bank")["ok"])
        self.assertTrue(s1.remember("Reply concisely in English")["ok"])
        self.assertEqual(s1.remember("State Bank of India", key="preferred_bank")["updated"], True)

        s2 = st.JarvisStateStore()
        s2.enable(self.state_path)
        prefs = s2.list_memories()["preferences"]
        self.assertEqual(len(prefs), 2)
        self.assertEqual(prefs[0]["value"], "State Bank of India")
        ctx = s2.build_startup_context()
        self.assertIn("State Bank of India", ctx)
        self.assertIn("Do NOT re-run old actions", ctx)

        self.assertTrue(s2.forget("preferred_bank")["ok"])
        self.assertEqual(s2.list_memories()["count"], 1)
        self.assertEqual(s2.forget(clear_all=True)["removed"], 1)
        self.assertEqual(s2.list_memories()["count"], 0)

    def test_24h_activity_pruning_and_behaviors(self):
        now = time.time()
        s1 = st.JarvisStateStore()
        s1.enable(self.state_path)
        # Old (>24h) entry must be pruned; chatty read-only tools ignored.
        s1.record_action("open_app", {"name": "notepad"}, ok=True, ts=now - 90000)
        s1.record_action("see_screen", {}, ok=True, ts=now)
        s1.record_action("click_screen", {"x": 100, "y": 200}, ok=True, ts=now)
        s1.record_action("open_app", {"name": "whatsapp"}, ok=True, ts=now - 120)
        s1.record_action("cdp_navigate", {"site": "amazon", "query": "samsung tv"}, ok=True, ts=now - 60)
        s1.record_action("send_chat_message", {"contact": "Mummy", "message": "secret text"}, ok=True, ts=now)
        s1.record_mode_use("goal")

        s2 = st.JarvisStateStore()
        s2.enable(self.state_path)
        act = s2.get_recent_activity()
        texts = [e["text"] for e in act]
        self.assertEqual(len(texts), 3)
        self.assertFalse(any("notepad" in t.lower() for t in texts))
        self.assertFalse(any("see_screen" in t.lower() or "click_screen" in t.lower() for t in texts))
        # Chat message body must never be stored in activity.
        self.assertFalse(any("secret text" in t.lower() for t in texts))
        summary = s2.get_behavior_summary()
        self.assertIn("whatsapp", summary)
        self.assertIn("amazon", summary)
        self.assertIn("Preferred mode: goal", summary)
        ctx = s2.build_startup_context()
        self.assertIn("Observed habits:", ctx)
        self.assertIn("Last 24h actions:", ctx)

    def test_secret_scrubbing_blocks_sensitive_values(self):
        s = st.JarvisStateStore()
        s.enable(self.state_path)
        self.assertFalse(s.remember("My password is hunter2")["ok"])
        self.assertFalse(s.remember("API key AIzaSyD123456789012345678901234567890")["ok"])
        self.assertFalse(s.remember("OTP 482910")["ok"])
        s.record_action("cdp_navigate", {"site": "google", "query": "my password is 123"}, ok=True)
        self.assertEqual(s.get_recent_activity(), [])

    def test_monitor_rules_and_routes_persist_across_restart(self):
        store = st.JarvisStateStore()
        store.enable(self.state_path)

        m1 = mon.ScreenMonitor()
        m1.set_on_rules_change(store.set_monitor_rules)
        added = m1.add_rule(condition="Reconnect", action_type="click", action_target="Reconnect", window_filter="colab")
        self.assertTrue(added["ok"])

        nav.set_route_change_callback(store.set_routes)
        key = nav.route_key("open settings", "Chrome", ["Menu"])
        nav.remember(key, [("click_ui_element", {"name": "Menu"})])

        store.set_watch_memory({"mummy": {"transcript": [{"from": "them", "text": "Hi"}], "updated_ts": time.time()}})
        store.update_ui_prefs(mascot_x=420, top=12, mode="goal", muted=False, mic_muted=True)

        store2 = st.JarvisStateStore()
        snap = store2.enable(self.state_path)
        m2 = mon.ScreenMonitor()
        self.assertEqual(m2.load_rules(snap["monitor_rules"]), 1)
        self.assertEqual(m2.list_rules()["rules"][0]["condition"], "Reconnect")

        nav.ROUTES.clear()
        nav.load_routes(snap["routes"])
        self.assertIn(key, nav.ROUTES)

        self.assertIn("mummy", store2.get_watch_memory())
        prefs = store2.get_ui_prefs()
        self.assertEqual(prefs["mascot_x"], 420)
        self.assertEqual(prefs["mode"], "goal")
        self.assertEqual(prefs["muted"], False)
        self.assertNotIn("mic_muted", prefs)  # Never boot silently deaf.

    def test_style_profile_persists_permanently(self):
        s1 = st.JarvisStateStore()
        s1.enable(self.state_path)
        res = s1.set_style_profile(
            language="Tenglish (Telugu + English)",
            slang="casual Telugu slang",
            tone="close friendly buddy",
            freedom_level="high",
            verbosity="short and crisp",
            custom_notes="jokes allowed",
        )
        self.assertTrue(res["ok"])
        self.assertFalse(s1.set_style_profile(custom_notes="password 123")["ok"])

        s2 = st.JarvisStateStore()
        s2.enable(self.state_path)
        sp = s2.get_style_profile()
        self.assertEqual(sp["language"], "Tenglish (Telugu + English)")
        self.assertEqual(sp["slang"], "casual Telugu slang")
        self.assertEqual(sp["freedom_level"], "high")
        ctx = s2.build_startup_context()
        self.assertIn("Freedom to talk level: high", ctx)
        self.assertIn("Slang: casual Telugu slang", ctx)
        self.assertIn("Language: Tenglish (Telugu + English)", ctx)

        # Updating one field preserves the others; empty string clears one field.
        s2.set_style_profile(slang="")
        self.assertNotIn("slang", s2.get_style_profile())
        self.assertEqual(s2.get_style_profile()["freedom_level"], "high")

    def test_memory_tools_registered_in_desktop_jarvis(self):
        names = {t["name"] for t in j.TOOLS[0]["functionDeclarations"]}
        for expected in ("remember_fact", "set_communication_style", "list_memories", "forget_fact", "open_settings"):
            self.assertIn(expected, names)

    def test_granular_clears_reset_and_live_hint(self):
        s = st.JarvisStateStore()
        s.enable(self.state_path)
        s.set_style_profile(language="Tenglish", freedom_level="high")
        s.remember("Union Bank", key="bank")
        s.record_action("open_app", {"name": "chrome"}, ok=True)
        s.update_ui_prefs(mascot_x=300, top=10, mode="goal", muted=False)
        self.assertEqual(s.clear_recent_activity(), 1)
        self.assertEqual(s.get_recent_activity(), [])
        s.clear_behaviors()
        self.assertEqual(s.get_behavior_summary(), "")
        self.assertEqual(s.clear_preferences(), 1)
        self.assertEqual(s.list_memories()["count"], 0)
        s.reset_all()
        self.assertEqual(s.get_style_profile(), {})
        self.assertEqual(s.get_ui_prefs().get("mascot_x"), 300)
        self.assertNotIn("mode", s.get_ui_prefs())

        j._OPEN_SETTINGS_EVENT.clear()
        res, _ = j.run_tool("open_settings", {})
        self.assertTrue(res["ok"])
        self.assertTrue(j._OPEN_SETTINGS_EVENT.is_set())
        j._OPEN_SETTINGS_EVENT.clear()

        j.push_live_hint("[STYLE UPDATE] test")
        self.assertIn("STYLE UPDATE", j._take_pending_mode_hint() or "")


if __name__ == "__main__":
    unittest.main()
