"""Unit tests for the minimalist shortlisted-documents popup UI."""
from __future__ import annotations

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import desktop_jarvis as dj
import jarvis_file_matches_ui as fm


class FileMatchesUiTests(unittest.TestCase):
    def setUp(self):
        dj._pop_latest_file_matches()
        motion = patch.object(fm, "_animations_enabled", return_value=False)
        self.motion = motion.start()
        self.addCleanup(motion.stop)

    def test_cards_enter_in_order_and_hit_areas_follow_them(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.motion.return_value = True
        popup = fm.FileMatchesPopup(root)
        self.addCleanup(popup.close)
        popup.show("files", [{"path": name} for name in ("First.pdf", "Second.docx", "Third.pdf")])
        start = popup._entered_at
        self.assertIsNone(popup._render_frame(start).getbbox())
        self.assertIsNone(popup._close_center)
        early = popup._render_frame(start + .038)
        self.assertEqual(list(popup._row_bounds), [0])
        x0, y0, x1, y1 = popup._row_bounds[0]
        center = (x0 + x1) // 2
        self.assertIsNone(popup._row_at(center, y0 - 1))
        self.assertEqual(popup._row_at(center, y0 + 1), 0)
        self.assertGreater(early.getpixel(popup._close_center)[3], 0)
        halfway = popup._render_frame(start + .15)
        opacity = [halfway.getpixel((center, (t+b)//2))[3] for _, t, _, b in popup._row_bounds.values()]
        self.assertTrue(255 > opacity[0] > opacity[1] > opacity[2] > 0)
        final = popup._render_frame(start + .5)
        self.assertLess(popup._row_bounds[0][1], y0)
        popup._entered_at = None
        self.assertEqual(final.tobytes(), popup._render_frame().tobytes())
        self.assertLess(fm._entry_delay(19, 20) + fm._ENTER_S, .5)

    def test_keyboard_and_scroll_can_interrupt_the_entrance(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        self.motion.return_value = True
        popup = fm.FileMatchesPopup(root)
        self.addCleanup(popup.close)
        matches = [{"path": f"{i}.docx"} for i in range(30)]
        popup.show("files", matches)
        popup._move_sel(1)
        self.assertIsNone(popup._entered_at)
        self.assertIn(popup._selected_idx, popup._row_bounds)
        popup.show("files", matches)
        popup._on_wheel(SimpleNamespace(delta=-120))
        self.assertIsNone(popup._entered_at)
        self.assertIn(1, popup._row_bounds)
        popup.close()
        self.assertIsNone(popup._timer)

    def test_format_matches_text_is_names_only(self):
        txt = fm.format_matches_text([
            {"name": "Infosys resume.pdf", "folder": r"C:\Users\me\Documents", "matched_in": "filename"},
            {"name": "SDE_CV.docx", "folder": r"C:\Users\me\Downloads", "matched_in": "semantic"},
        ])
        self.assertEqual(txt, "Infosys resume.pdf\nSDE_CV.docx")

    def test_badge_kind_mapping(self):
        self.assertEqual(fm._badge_kind(".pdf"), "pdf")
        self.assertEqual(fm._badge_kind(".docx"), "W")
        self.assertEqual(fm._badge_kind(".pptx"), "P")
        self.assertEqual(fm._badge_kind(".xlsx"), "X")
        self.assertEqual(fm._badge_kind(".png"), "img")
        self.assertEqual(fm._badge_kind(".mp4"), "vid")
        self.assertEqual(fm._badge_kind(".py"), "doc")

    def test_preview_handles_rotation_corrupt_files_and_denied_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "phone.jpg")
            photo = fm.Image.new("RGB", (600, 300), "gold")
            exif = photo.getexif()
            exif[274] = 6
            photo.save(path, exif=exif)
            original = path.read_bytes()
            with patch.object(fm.jarvis_file_index.INDEX, "get_allowed_folders", return_value=[folder]):
                preview = fm._thumbnail(str(path), (120, 80))
                self.assertEqual(preview.size, (40, 80))
                self.assertEqual(path.read_bytes(), original)
                bad = Path(folder, "bad.png")
                bad.write_bytes(b"invalid image")
                self.assertIsNone(fm._thumbnail(str(bad), (120, 80)))
            with patch.object(fm.jarvis_file_index.INDEX, "get_allowed_folders", return_value=[]):
                with patch.object(fm.Image, "open") as read:
                    self.assertIsNone(fm._thumbnail(str(path), (120, 80)))
                    read.assert_not_called()

    def test_image_cards_render_thumbnails_and_reset_on_new_search(self):
        import pillow_heif
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        opened = []
        popup = fm.FileMatchesPopup(root, opened.append)
        self.addCleanup(popup.close)
        with tempfile.TemporaryDirectory() as folder, patch.object(
                fm.jarvis_file_index.INDEX, "get_allowed_folders", return_value=[folder]):
            png = Path(folder, "landscape.PNG")
            heic = Path(folder, "portrait.heic")
            fm.Image.new("RGB", (600, 300), "#ed3581").save(png)
            pillow_heif.from_pillow(fm.Image.new("RGB", (160, 320), "blue")).save(str(heic))
            popup.show("pictures", [{"path": str(png)}, {"path": str(heic)}, {"path": "notes.pdf"}])
            bounds = popup._row_bounds.copy()
            deadline = time.monotonic() + 4
            while popup._pending_previews and time.monotonic() < deadline:
                root.update()
                time.sleep(.01)
            self.assertEqual(set(popup._previews), {0, 1})
            self.assertEqual(popup._row_bounds, bounds)
            self.assertGreater(popup._previews[0].width, popup._previews[0].height)
            self.assertLess(popup._previews[1].width, popup._previews[1].height)
            frame = popup._render_frame()
            # A late preview fades over the icon, with no card movement.
            popup._preview_fades[0] = 1.0
            before = popup._render_frame(1.0)
            during = popup._render_frame(1.0 + fm._PREVIEW_S / 2)
            self.assertEqual(popup._row_bounds, bounds)
            left, top, _, bottom = bounds[0]
            center = left + (popup._preview_size[0] + popup._pad) // 2, (top + bottom) // 2
            red = [img.getpixel(center)[0] for img in (before, during, frame)]
            self.assertTrue(red[0] < red[1] < red[2])
            for idx, path in enumerate((png, heic)):
                left, top, _, bottom = bounds[idx]
                x = left + (popup._preview_size[0] + popup._pad) // 2
                y = (top + bottom) // 2
                r, g, b, a = frame.getpixel((x, y))
                self.assertEqual(a, 255)
                self.assertGreater(r if idx == 0 else b, 220)
                popup._on_double_click(SimpleNamespace(x=x, y=y))
                self.assertEqual(opened[-1], str(path))
            popup.show("docs", [{"path": "one.docx"}, {"path": "two.pdf"}])
            self.assertFalse(popup._previews)
            self.assertFalse(popup._pending_previews)

    def test_layout_contrasts_with_desktop_and_gaps_ignore_clicks(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        opened = []
        popup = fm.FileMatchesPopup(root, opened.append)
        self.addCleanup(popup.close)
        matches = [{"path": "Proposal.docx"}, {"path": "Report.pdf"}, {"path": "Plan.docx"}]
        for dark in (False, True):
            level = 255 if dark else 0
            with self.subTest(dark=dark), patch.object(fm.jarvis_caption, "_brightness", return_value=(level,) * 3):
                popup.show("project", matches)
                frame = popup._render_frame()
                first, second, third = [popup._row_bounds[i] for i in range(3)]
                red, _, _, alpha = frame.getpixel((first[0] + 8, (first[1] + first[3]) // 2))
                self.assertEqual(alpha, 255)
                self.assertEqual(red < 50, dark)
                self.assertLess(first[3], second[1])
                for gap in (popup._pitch, 2 * popup._pitch):
                    self.assertIsNone(frame.crop((0, gap, frame.width, gap + 1)).getbbox())
                x = (second[0] + second[2]) // 2
                y = (second[1] + second[3]) // 2
                popup._on_click(SimpleNamespace(x=x, y=(first[3] + second[1]) // 2))
                popup._on_click(SimpleNamespace(x=second[0] - 1, y=y))
                self.assertEqual(popup._selected_idx, -1)
                popup._on_double_click(SimpleNamespace(x=x, y=y))
                self.assertEqual(opened, ["Report.pdf"])
                opened.clear()

    def test_mixed_background_uses_independent_file_colors(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        popup = fm.FileMatchesPopup(root)
        self.addCleanup(popup.close)
        def split_screen(x, y, width, height):
            image = fm.Image.new("L", (width, height), 255)
            image.paste(0, (0, height // 2, width, height))
            return image
        with patch.object(fm.layered_window, "screen_luma", side_effect=split_screen):
            popup.show("report", [{"path": "draft.docx"}, {"path": "final.pdf"}])
            frame = popup._render_frame()
            for idx, expected in enumerate((19, 255)):
                left, top, _, bottom = popup._row_bounds[idx]
                self.assertEqual(frame.getpixel((left + 8, (top + bottom) // 2))[0], expected)

    def test_long_list_keeps_extension_and_opens_original_path_after_scrolling(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        opened = []
        popup = fm.FileMatchesPopup(root, opened.append)
        self.addCleanup(popup.close)
        matches = [{"path": f"file {i}.pdf"} for i in range(24)]
        path = "reports/" + "Quarterly results " * 10 + "2026.docx"
        matches.append({"path": path})
        popup.show("reports", matches)
        popup._on_wheel(SimpleNamespace(delta=-120 * len(matches)))
        for _ in range(popup._visible):
            popup._move_sel(1)
        self.assertGreater(popup._first, 0)
        label = popup._rendered_names[-1]
        self.assertIn("…", label)
        self.assertTrue(label.endswith("2026.docx"))
        self.assertLessEqual(popup._masks[-1].width + popup._padding, popup._max_card)
        self.assertLessEqual(popup._row_bounds[len(matches) - 1][3], popup._height)
        popup._open_selected()
        self.assertEqual(opened, [path])
        popup._on_wheel(SimpleNamespace(delta=120))
        self.assertNotIn(len(matches) - 1, popup._row_bounds)
        popup._open_selected()
        self.assertEqual(opened, [path])

    def test_find_file_queues_popup_only_when_truly_ambiguous(self):
        # Single match -> never show.
        one_match = {"ok": True, "query": "unique", "ambiguous": False, "total_matches": 1, "matches": [
            {"name": "only.pdf", "path": r"C:\docs\only.pdf", "folder": r"C:\docs", "score": 98.0, "matched_in": "filename"},
        ]}
        with patch.object(dj.file_index.INDEX, "search", return_value=one_match):
            res, _ = dj.run_tool("find_file", {"query": "unique"})
            self.assertNotIn("shown_in_popup", res)
            self.assertIsNone(dj._pop_latest_file_matches())

        # Multiple matches where top winner is clear (ambiguous=False) -> never show.
        clear_winner = {"ok": True, "query": "resume", "ambiguous": False, "total_matches": 2, "matches": [
            {"name": "a.pdf", "path": r"C:\docs\a.pdf", "folder": r"C:\docs", "score": 100.0, "matched_in": "filename"},
            {"name": "b.docx", "path": r"C:\dl\b.docx", "folder": r"C:\dl", "score": 70.0, "matched_in": "content"},
        ]}
        with patch.object(dj.file_index.INDEX, "search", return_value=clear_winner):
            res, _ = dj.run_tool("find_file", {"query": "resume"})
            self.assertNotIn("shown_in_popup", res)
            self.assertIsNone(dj._pop_latest_file_matches())

        # Ambiguous find_file -> queues ONLY close top contenders (drops semantic & weak tail), delayed for open_file cancel.
        ambig = {"ok": True, "query": "licence", "ambiguous": True, "total_matches": 4, "matches": [
            {"name": "a.pdf", "path": r"C:\docs\a.pdf", "folder": r"C:\docs", "score": 86.0, "matched_in": "filename+content"},
            {"name": "b.pdf", "path": r"C:\docs\b.pdf", "folder": r"C:\docs", "score": 83.0, "matched_in": "content (ocr)"},
            {"name": "paper.docx", "path": r"C:\docs\paper.docx", "folder": r"C:\docs", "score": 82.0, "matched_in": "semantic"},
            {"name": "weak.pdf", "path": r"C:\docs\weak.pdf", "folder": r"C:\docs", "score": 70.0, "matched_in": "content"},
        ]}
        with patch.object(dj.file_index.INDEX, "search", return_value=ambig):
            res, _ = dj.run_tool("find_file", {"query": "licence"})
            self.assertTrue(res.get("shown_in_popup"))
            # Not shown immediately during grace delay so open_file() can cancel with zero flash.
            self.assertIsNone(dj._pop_latest_file_matches(respect_delay=True))
            # If open_file runs right away, it cancels the pending popup and emits close.
            with patch.object(dj.file_index.INDEX, "open_file", return_value={"ok": True, "opened": "a.pdf"}):
                dj.run_tool("open_file", {"path": r"C:\docs\a.pdf"})
            self.assertEqual(dj._pop_latest_file_matches(respect_delay=True), {"close": True})
            self.assertIsNone(dj._pop_latest_file_matches())

        # Re-queue and inspect contenders list directly.
        with patch.object(dj.file_index.INDEX, "search", return_value=ambig):
            dj.run_tool("find_file", {"query": "licence"})
            pop = dj._pop_latest_file_matches(respect_delay=False)
            self.assertIsNotNone(pop)
            self.assertEqual([m["name"] for m in pop["matches"]], ["a.pdf", "b.pdf"])

        # Ambiguous share_file -> shows IMMEDIATELY (delay_s=0.0) with normalized entries.
        with patch.object(dj, "_share_file_verified", return_value=({
            "ok": False, "ambiguous": True, "matches": [r"C:\docs\v1.pdf", r"C:\docs\v2.docx"],
        }, None)):
            dj.run_tool("share_file", {"path": "resume", "contact": "Ravi"})
            pop_s = dj._pop_latest_file_matches(respect_delay=True)
            self.assertIsNotNone(pop_s)
            self.assertEqual([m["name"] for m in pop_s["matches"]], ["v1.pdf", "v2.docx"])

    def test_popup_renders_minimal_rows_updates_opens_and_closes(self):
        opened: list[str] = []
        root = tk.Tk()
        root.withdraw()
        try:
            popup = fm.FileMatchesPopup(parent=root, on_open_file=opened.append)
            popup.show("resume", [
                {"name": "Shashank Janagam Resume AI SEI.pdf", "path": r"C:\docs\r1.pdf", "ext": ".pdf"},
                {"name": "Shashank Janagam Resume AI Engineering.docx", "path": r"C:\docs\r2.docx", "ext": ".docx"},
            ])
            self.assertTrue(popup.is_open())
            self.assertEqual(popup._rendered_names, [
                "Shashank Janagam Resume AI SEI.pdf",
                "Shashank Janagam Resume AI Engineering.docx",
            ])

            # Only the filename should be shaped into each caption's text mask.
            for label, mask in zip(popup._rendered_names, popup._masks, strict=True):
                expected = fm._gdi_caption_mask(label, height_px=popup._font_px, max_width=2000)
                self.assertEqual(mask.tobytes(), expected.tobytes())

            # Dynamic update replaces rows cleanly in the same window.
            hwnd = popup._hwnd
            popup.show("infosys", [
                {"name": "Infosys resume.pdf", "path": r"C:\docs\inf1.pdf", "ext": ".pdf"},
                {"name": "Infosys SP DSE Shashank's Resume.docx", "path": r"C:\docs\inf2.docx", "ext": ".docx"},
                {"name": "Shashank Janagam Resume Cloud.pdf", "path": r"C:\docs\inf3.pdf", "ext": ".pdf"},
            ])
            self.assertEqual(len(popup._rendered_names), 3)
            self.assertEqual(popup._hwnd, hwnd)
            self.assertEqual(popup._rendered_names[0], "Infosys resume.pdf")

            popup._selected_idx = 0
            popup._open_selected()
            self.assertEqual(opened, [r"C:\docs\inf1.pdf"])

            x, y = popup._close_center
            popup._on_click(SimpleNamespace(x=x, y=y))
            self.assertFalse(popup.is_open())
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
