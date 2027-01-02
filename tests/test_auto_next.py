"""Unit tests for Instagram Reels & YouTube Shorts auto-next mode."""
from __future__ import annotations

import pathlib
import tempfile
import types
import unittest
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_modes as jm
import jarvis_state as st
import jarvis_tools as jt


class AutoNextTests(unittest.TestCase):
    def test_tool_registered_and_persists_and_syncs_extension(self):
        names = {t["name"] for t in dj.TOOLS[0]["functionDeclarations"]}
        self.assertIn("set_auto_next", names)
        self.assertIn("set_auto_next", jm.CONTROL_TOOLS)

        with tempfile.TemporaryDirectory() as tmp:
            store = st.JarvisStateStore()
            store.enable(pathlib.Path(tmp) / "state.json")
            with patch.object(dj, "state_store", types.SimpleNamespace(STATE=store)), \
                 patch.object(dj.EXT_BRIDGE, "is_connected", return_value=True), \
                 patch.object(dj.EXT_BRIDGE, "set_auto_next", return_value={"ok": True, "enabled": True}) as mock_ext:
                res, img = jt._dispatch_tool(dj, "set_auto_next", {"enabled": True})
                self.assertIsNone(img)
                self.assertTrue(res["ok"])
                self.assertTrue(res["enabled"])
                self.assertTrue(res["synced_extension"])
                self.assertTrue(store.get_monitor_prefs()["auto_next_reels"])
                mock_ext.assert_called_once_with(True)

                # Double-Esc disables and persists False.
                with patch.object(dj, "stop_active_task", return_value={"ok": True, "stopped_goal": False, "stopped_watch": False}), \
                     patch.object(dj.modes_mod, "clear_bg_tab"):
                    dj.forget_all_tasks("Double-tap Esc")
                self.assertFalse(store.get_monitor_prefs()["auto_next_reels"])

    def test_voice_instant_commands(self):
        self.assertEqual(dj._local_instant_command(["turn on auto next"], include_open=True), ("set_auto_next", {"enabled": True}, "auto_next:1"))
        self.assertEqual(dj._local_instant_command(["enable auto next on instagram reels"], include_open=True), ("set_auto_next", {"enabled": True}, "auto_next:1"))
        self.assertEqual(dj._local_instant_command(["start auto scroll on youtube shorts"], include_open=True), ("set_auto_next", {"enabled": True}, "auto_next:1"))
        self.assertEqual(dj._local_instant_command(["stop auto next"], include_open=True), ("set_auto_next", {"enabled": False}, "auto_next:0"))
        self.assertEqual(dj._local_instant_command(["turn off auto scroll"], include_open=True), ("set_auto_next", {"enabled": False}, "auto_next:0"))


if __name__ == "__main__":
    unittest.main()
