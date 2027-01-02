"""Unit & live local tests for jarvis_file_dialog (#32770 resolver, call-banner filter, clipboard copy/paste)."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import desktop_jarvis as j
import jarvis_file_dialog as fd


class FileDialogAndClipboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        (self.dir / "jarvis_live_test_note.txt").write_text("hello", encoding="utf-8")
        (self.dir / "jarvis_live_test_card.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (self.dir / "Paperbull Review 1.pptx").write_bytes(b"ppt")
        (self.dir / "report_a.pdf").write_bytes(b"a")
        (self.dir / "report_b.pdf").write_bytes(b"b")
        (self.dir / ".env").write_text("SECRET=1", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_tools_and_exports_present(self):
        names = {t["name"] for t in j.TOOLS[0]["functionDeclarations"]}
        self.assertIn("clipboard_action", names)
        for fn in (
            "_is_file_open_dialog", "_resolve_folder_alias", "_read_dialog_address_dir",
            "_get_open_explorer_dirs", "_candidate_file_dialog_dirs", "_find_matching_disk_file",
            "_find_file_dialog_controls", "_submit_file_in_open_dialog", "_try_submit_file_open_dialog",
            "_is_wa_call_or_system_text",
        ):
            self.assertTrue(callable(getattr(j, fn)))

    def test_find_matching_disk_file_rules_and_safety(self):
        st, hits = fd._find_matching_disk_file("jarvis_live_test_note.txt", [self.dir])
        self.assertEqual(st, "exact")
        self.assertEqual(hits[0].name, "jarvis_live_test_note.txt")

        st, hits = fd._find_matching_disk_file("jarvis_live_test_card", [self.dir])
        self.assertEqual(st, "exact")
        self.assertEqual(hits[0].name, "jarvis_live_test_card.png")

        st, hits = fd._find_matching_disk_file("review paperbull", [self.dir])
        self.assertEqual(st, "exact")
        self.assertEqual(hits[0].name, "Paperbull Review 1.pptx")

        st, hits = fd._find_matching_disk_file("report", [self.dir])
        self.assertEqual(st, "ambiguous")
        self.assertEqual(len(hits), 2)

        # Sensitive dotfiles must never match.
        st, hits = fd._find_matching_disk_file(".env", [self.dir])
        self.assertEqual(st, "missing")
        st, hits = fd._find_matching_disk_file(str(self.dir / ".env"), [self.dir])
        self.assertEqual(st, "missing")

    def test_try_submit_dialog_skips_non_dialog_and_controls(self):
        with patch.object(fd, "_is_file_open_dialog", return_value=False):
            self.assertIsNone(fd._try_submit_file_open_dialog("report_a.pdf"))
        with patch.object(fd, "_is_file_open_dialog", return_value=True):
            self.assertIsNone(fd._try_submit_file_open_dialog("Open"))
            with patch.object(fd, "_navigate_dialog_to_folder", return_value={"ok": True, "via": "file_dialog_folder_nav"}) as nav_mock:
                res, _ = fd._try_submit_file_open_dialog("Documents")
                self.assertTrue(res["ok"])
                self.assertEqual(res["via"], "file_dialog_folder_nav")
                nav_mock.assert_called_once()

    def test_subfolder_search_skips_ignored_dirs(self):
        sub = self.dir / "College Docs"
        sub.mkdir()
        (sub / "thesis_final.pptx").write_bytes(b"ppt")
        ignored = self.dir / "node_modules"
        ignored.mkdir()
        (ignored / "hidden_pkg.txt").write_text("no", encoding="utf-8")

        st, hits = fd._find_matching_disk_file("thesis_final", [self.dir])
        self.assertEqual(st, "exact")
        self.assertEqual(hits[0].name, "thesis_final.pptx")

        st2, _ = fd._find_matching_disk_file("hidden_pkg.txt", [self.dir])
        self.assertEqual(st2, "missing")

    def test_submit_file_in_open_dialog_wm_settext_and_bm_click(self):
        import ctypes
        sent = []
        posted = []
        written_text = [""]
        target_path = self.dir / "jarvis_live_test_note.txt"

        def _fake_send(hwnd, msg, wparam, lparam):
            sent.append((hwnd, msg, wparam, lparam))
            if msg == fd.WM_SETTEXT:
                # Pointer must remain live and decode cleanly to the exact target path (no GC garbage!).
                written_text[0] = ctypes.wstring_at(lparam)
                return 1
            if msg == fd.WM_GETTEXTLENGTH:
                return len(written_text[0])
            if msg == fd.WM_GETTEXT:
                buf = (ctypes.c_wchar * wparam).from_address(lparam)
                txt = written_text[0][: max(0, wparam - 1)]
                for i, ch in enumerate(txt):
                    buf[i] = ch
                buf[len(txt)] = "\0"
                return len(txt)
            return 0

        with (
            patch.object(fd, "_find_file_dialog_controls", return_value=(11480, 10)),
            patch.object(fd.user32, "SendMessageW", side_effect=_fake_send),
            patch.object(fd.user32, "PostMessageW", side_effect=lambda *a: posted.append(a) or 1),
            patch.object(fd.user32, "IsWindow", return_value=False),
            patch.object(fd.user32, "GetForegroundWindow", return_value=200),
            patch.object(fd, "_read_owned_error_dialog", return_value=None),
            patch.object(fd.time, "sleep"),
        ):
            res = fd._submit_file_in_open_dialog(100, target_path)
        self.assertTrue(res["ok"])
        self.assertEqual(res["via"], "file_dialog_direct")
        self.assertTrue(res["file_attached_preview"])
        self.assertEqual(written_text[0], str(target_path))
        self.assertEqual(sent[0][1], fd.WM_SETTEXT)
        self.assertEqual(posted[0][1], fd.BM_CLICK)

    def test_submit_refuses_open_when_edit_text_corrupted(self):
        posted = []
        with (
            patch.object(fd, "_find_file_dialog_controls", return_value=(11480, 10)),
            patch.object(fd, "_set_edit_text_verified", return_value=(False, "•ñ")),
            patch.object(fd.user32, "PostMessageW", side_effect=lambda *a: posted.append(a) or 1),
            patch.object(fd.time, "sleep"),
        ):
            res = fd._submit_file_in_open_dialog(100, self.dir / "Paperbull Review 1.pptx")
        self.assertFalse(res["ok"])
        self.assertFalse(res["file_attached_preview"])
        self.assertEqual(posted, [])

    def test_submit_detects_owned_error_modal_while_dialog_still_open(self):
        with (
            patch.object(fd, "_find_file_dialog_controls", return_value=(11480, 10)),
            patch.object(fd, "_set_edit_text_verified", return_value=(True, str(self.dir / "Paperbull Review 1.pptx"))),
            patch.object(fd.user32, "PostMessageW", return_value=1),
            patch.object(fd.user32, "IsWindow", return_value=True),
            patch.object(fd.user32, "IsWindowVisible", return_value=True),
            patch.object(fd, "_read_owned_error_dialog", return_value="File not found. Check the file name and try again."),
            patch.object(fd.time, "sleep"),
        ):
            res = fd._submit_file_in_open_dialog(100, self.dir / "Paperbull Review 1.pptx", timeout=0.5)
        self.assertFalse(res["ok"])
        self.assertFalse(res["file_attached_preview"])
        self.assertIn("File not found", res["error"])

    def test_set_edit_text_verified_live_win32_control(self):
        import ctypes
        from ctypes import wintypes as wt
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
        ]
        u32.CreateWindowExW.restype = wt.HWND
        u32.DestroyWindow.argtypes = [wt.HWND]
        u32.DestroyWindow.restype = wt.BOOL
        hwnd = u32.CreateWindowExW(0, "EDIT", "", 0, 0, 0, 100, 24, None, None, None, None)
        self.assertTrue(bool(hwnd))
        try:
            sample = r"C:\Users\shash\OneDrive\Documents\Paperbull Review 1 ppt.pptx"
            ok, got = fd._set_edit_text_verified(hwnd, sample)
            self.assertTrue(ok, f"Expected exact match, got {got!r}")
            self.assertEqual(got, sample)
        finally:
            u32.DestroyWindow(hwnd)

    def test_wa_call_banner_filter(self):
        for banner in (
            "In call • Click to return",
            "In call",
            "Click to return",
            "Ringing...",
            "Calling...",
            "47 seconds Voice call",
            "2 minutes video call",
            "48 seconds",
            "Missed voice call",
        ):
            self.assertTrue(fd._is_wa_call_or_system_text(banner), f"Expected filtered: {banner!r}")
        for real_msg in ("Call me later", "Hi bro", "I'm good, what about you?", "Are you free in 5 minutes?"):
            self.assertFalse(fd._is_wa_call_or_system_text(real_msg), f"False positive: {real_msg!r}")

    def test_clipboard_text_and_file_copy_live(self):
        prev = fd.get_clipboard_text(mask_secrets=False).get("text", "")
        try:
            sample = "Hello తెలుగు 😊\nLine 2"
            self.assertTrue(fd.set_clipboard_text(sample)["ok"])
            got = fd.get_clipboard_text(mask_secrets=True)
            self.assertTrue(got["ok"])
            self.assertIn("తెలుగు", got["text"])
            self.assertIn("Line 2", got["text"])

            # Secret masking on read
            fd.set_clipboard_text("key=AIzaSyD123456789012345678901234567890")
            self.assertIn("[REDACTED_SECRET]", fd.get_clipboard_text(mask_secrets=True)["text"])

            # Real CF_HDROP file copy (and .env blocked)
            f_res = fd.copy_file_to_clipboard(str(self.dir / "jarvis_live_test_note.txt"))
            self.assertTrue(f_res["ok"])
            self.assertEqual(f_res["format"], "CF_HDROP")
            self.assertFalse(fd.copy_file_to_clipboard(str(self.dir / ".env"))["ok"])
        finally:
            if prev:
                fd.set_clipboard_text(prev)
            else:
                fd.clear_clipboard()


if __name__ == "__main__":
    unittest.main()
