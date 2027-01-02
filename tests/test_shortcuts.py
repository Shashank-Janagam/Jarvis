"""Unit tests for jarvis_shortcuts."""

from __future__ import annotations

import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

import jarvis_shortcuts as js


class ShortcutsTests(unittest.TestCase):
    def test_normalize_lnk_hotkey_rules(self):
        self.assertEqual(js.normalize_lnk_hotkey("ctrl+alt+j"), "Ctrl+Alt+J")
        self.assertEqual(js.normalize_lnk_hotkey("shift+ctrl+k"), "Ctrl+Shift+K")
        self.assertEqual(js.normalize_lnk_hotkey("ctrl+alt+f8"), "Ctrl+Alt+F8")
        # Plain Ctrl+J must be rejected by Windows .lnk rule.
        with self.assertRaises(ValueError):
            js.normalize_lnk_hotkey("Ctrl+J")
        with self.assertRaises(ValueError):
            js.normalize_lnk_hotkey("")

    def test_set_launch_and_startup_shortcut_with_mock_com(self):
        saved = {}

        class _FakeSC:
            def __init__(self, p):
                self.p = p
                self.Hotkey = ""
                self.TargetPath = ""
                self.Arguments = ""
                self.WorkingDirectory = ""
                self.IconLocation = ""
                self.Description = ""

            def Save(self):
                pathlib.Path(self.p).parent.mkdir(parents=True, exist_ok=True)
                pathlib.Path(self.p).write_text(self.Hotkey, encoding="utf-8")
                saved[self.p] = (self.TargetPath, self.Hotkey)

        class _FakeShell:
            def CreateShortcut(self, p):
                sc = _FakeSC(p)
                if pathlib.Path(p).is_file():
                    sc.Hotkey = pathlib.Path(p).read_text(encoding="utf-8")
                return sc

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = pathlib.Path(tmp) / "Jarvis-Beta.exe"
            fake_exe.write_bytes(b"mz")
            with mock.patch.dict(os.environ, {"APPDATA": tmp}), \
                 mock.patch.object(js, "_open_wscript_shell", return_value=_FakeShell()):
                res = js.set_launch_shortcut(True, "ctrl+alt+j", target_exe=fake_exe)
                self.assertTrue(res["launch_enabled"])
                self.assertEqual(res["hotkey"], "Ctrl+Alt+J")
                st = js.get_shortcut_status()
                self.assertTrue(st["launch_enabled"])
                self.assertEqual(st["hotkey"], "Ctrl+Alt+J")
                self.assertFalse(st["startup_enabled"])

                js.set_startup_shortcut(True, target_exe=fake_exe)
                self.assertTrue(js.get_shortcut_status()["startup_enabled"])

                js.set_launch_shortcut(False)
                js.set_startup_shortcut(False)
                st2 = js.get_shortcut_status()
                self.assertFalse(st2["launch_enabled"])
                self.assertFalse(st2["startup_enabled"])


if __name__ == "__main__":
    unittest.main()
