"""Isolated file picker tests. No live desktop tools or personal index."""
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import hologram_host as host
import hologram_view as hv
import jarvis_file_index as files
import jarvis_tools
import offline_commands


class FileBrowserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "examples"
        self.folder.mkdir()
        idx = files.FileIndex()
        idx.enable(Path(tmp.name) / "files.db", [str(self.folder)])
        self.enterContext(patch.object(files, "INDEX", idx))
        self.text = self.folder / "Testing notes.txt"
        self.text.write_text("These notes are readable. " * 110, encoding="utf-8")
        self.image = self.folder / "Cloud.png"
        Image.new("RGB", (100, 50), "white").save(self.image)
        idx.scan(force=True)

    def test_search_preview_and_scope(self):
        hits = hv.load_recent_hologram_files(query="Testing", file_type="txt")
        self.assertEqual([h["name"] for h in hits], [self.text.name])
        kind, pic = hv._preview(str(self.image), (40, 40))
        self.assertEqual((kind, pic.size), ("image", (40, 20)))
        kind, excerpt = hv._preview(str(self.text), (40, 40), read=True)
        self.assertEqual(kind, "text")
        self.assertIn("These notes", excerpt)
        outside = self.folder.parent / "outside.png"
        outside.write_bytes(self.image.read_bytes())
        with patch.object(Image, "open") as decode:
            self.assertEqual(hv._preview(str(outside), (40, 40))[0], "message")
            decode.assert_not_called()

    def test_actions_use_jarvis_and_stage_only(self):
        dj = Mock()
        dj.run_tool.return_value = ({"ok": True}, None)
        hv._action(dj, str(self.text))
        dj.run_tool.assert_called_once_with("open_file", {"path": str(self.text)})
        hv._action(dj, str(self.image), "Test recipient")
        dj.run_tool.assert_called_with("share_file", {"path": str(self.image), "app": "whatsapp",
                                                     "contact": "Test recipient", "send": False})

    def test_voice_and_offline_routes(self):
        self.assertEqual(offline_commands.parse_offline_command("show my recent files")[0], "hologram_files")
        self.assertEqual(hv.parse_recent_hologram_intent("Hey Jarvis, show my recent PDFs")["file_type"], "pdf")
        self.assertEqual(hv.parse_recent_hologram_intent("show recent downloads")["folder"], "Downloads")
        self.assertIsNone(hv.parse_recent_hologram_intent("open my recent tax report"))
        self.assertIsNone(hv.parse_recent_hologram_intent("send my recent files"))

    def _wait(self, predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return
            time.sleep(.01)
        self.fail("Timed out waiting for the file browser")

    def _desktop(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        overlay = Mock(root=self.root, mic_muted=False, typing_open=False)
        self.enterContext(patch.object(host, "_HOST", host._HologramHost()))
        host.attach_overlay(overlay)
        dj = Mock()
        dj.run_tool.return_value = ({"ok": True}, None)
        result, _ = jarvis_tools._dispatch_tool(dj, "hologram_files", {"action": "show"})
        self.assertEqual(result["count"], 2)
        self._wait(lambda: host._HOST.view is not None)
        view = host._HOST.view
        self.addCleanup(view.hide)
        self._wait(lambda: view.preview[0] in ("text", "image"))
        return view, dj

    def test_desktop_dispatch_navigation_search_and_actions(self):
        view, dj = self._desktop()
        self.assertTrue(host.focus_hologram(2))
        self._wait(lambda: view.selected == 1)
        host.step_hologram(-1)
        self._wait(lambda: view.selected == 0)
        view._focus_search()
        view.query.set("Cloud")
        view.query.set("Testing")
        self._wait(lambda: len(view.items) == 1 and view.preview[0] == "text")
        self.assertEqual(view.items[0]["name"], self.text.name)
        view._read()
        self._wait(lambda: view.preview[0] == "text" and len(view.preview[1]) > 1000)
        view._expand()
        self.assertTrue(view.expanded)
        view._expand()
        view._mic()
        view.overlay._activate_zone.assert_called_once_with("mic")
        view._send()
        self.root.update()
        self.assertFalse(view.reader.winfo_ismapped())
        self.assertFalse(view.entry.winfo_ismapped())
        view.share.entry.event_generate("<Escape>")
        self._wait(lambda: view.share is None and view.reader.winfo_ismapped())
        self.assertEqual(view.query.get(), "Testing")
        dj.run_tool.assert_not_called()
        view._open()
        self._wait(lambda: not view.visible)
        dj.run_tool.assert_called_once_with("open_file", {"path": str(self.text)})
        host.show_hologram({"matches": []}, dj)
        self._wait(lambda: view.visible and not view.items)
        self.assertIn("No recent files", view.preview[1])
        host.close_hologram()
        self._wait(lambda: not view.visible)
        self.assertFalse(host.step_hologram(1))

    def test_share_pins_attachment_and_validates_recipient(self):
        view, dj = self._desktop()
        index = next(i for i, item in enumerate(view.items) if item["name"] == self.image.name)
        view.focus_index(index)
        self._wait(lambda: view.preview[0] == "image")
        view.canvas.event_generate("<Button-1>", x=view.px(700), y=view.px(512))
        self._wait(lambda: view.share is not None)
        panel = view.share
        self.assertIsNotNone(panel.thumbnail)
        panel.entry.insert(0, "   ")
        panel.entry.event_generate("<Return>")
        self._wait(lambda: bool(panel.error))
        dj.run_tool.assert_not_called()
        self.assertNotIn("continue", [target[4] for target in view.targets])
        panel.entry.event_generate("<Down>")
        panel.entry.event_generate("<Control-f>")
        view.show_payload({"action": "next"})
        view.show_payload({"matches": []})
        self.root.update()
        self.assertEqual(view.selected, index)
        self.assertEqual(view.win.focus_get(), panel.entry)
        panel.contact.set("  Example group  ")
        self.assertFalse(panel.error)
        panel.entry.event_generate("<Tab>")
        self.assertEqual(panel.focus, "continue")
        panel.entry.event_generate("<Return>")
        self._wait(lambda: not view.visible)
        self.assertIsNone(view.share)
        dj.run_tool.assert_called_once_with("share_file", {
            "path": str(self.image), "contact": "Example group", "app": "whatsapp", "send": False,
        })

    def test_share_failure_reopens_recipient_and_supports_retry(self):
        view, dj = self._desktop()
        path = view.items[view.selected]["path"]
        dj.run_tool.side_effect = [
            ({"ok": False, "error": "Chat not found."}, None),
            ({"ok": True}, None),
        ]
        view._send()
        panel = view.share
        panel.contact.set("Wrong name")
        panel.submit()
        self._wait(lambda: not view.busy and panel.error)
        self.assertTrue(view.win.winfo_viewable())
        self.assertEqual(panel.contact.get(), "Wrong name")
        self.assertEqual(panel.error, "Chat not found.")
        panel.contact.set("Correct name")
        view.canvas.event_generate("<Button-1>", x=view.px(660), y=view.px(450))
        self._wait(lambda: not view.visible)
        self.assertEqual(dj.run_tool.call_count, 2)
        dj.run_tool.assert_called_with("share_file", {
            "path": path, "contact": "Correct name", "app": "whatsapp", "send": False,
        })


if __name__ == "__main__":
    unittest.main()
