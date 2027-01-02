"""Unit tests for accurate smart_snip / screenshot cropping integration."""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

import desktop_jarvis as dj
import jarvis_tools as jt
import smart_snip


class SmartSnipAccuracyTests(unittest.TestCase):
    def test_infer_snip_params_and_schema_guidance(self):
        mode, tgt = jt._infer_snip_params_from_utterance("auto", "", "crop the Spirit thumbnail please")
        self.assertEqual(mode, "thumbnail")
        self.assertEqual(tgt.lower(), "spirit")

        schema = next(
            d for d in dj.TOOLS[0]["functionDeclarations"] if d.get("name") == "smart_snip"
        )
        desc = schema["description"].lower()
        self.assertIn("without guessing box coordinates", desc)
        self.assertIn("never click/open the video", desc)

    def test_last_user_text_is_forwarded_to_smart_snip(self):
        orig = dj._LAST_USER_TEXT
        try:
            dj._LAST_USER_TEXT = "crop the ANIMAL Teaser thumbnail"
            with mock.patch.object(smart_snip, "snip_region", return_value=({"ok": True, "path": ""}, None)) as m_snip:
                jt._dispatch_tool(dj, "smart_snip", {"mode": "auto"})
                kw = m_snip.call_args.kwargs
                self.assertEqual(kw["mode"], "thumbnail")
                self.assertEqual(kw["target"].lower(), "animal teaser")
        finally:
            dj._LAST_USER_TEXT = orig

    def test_ocr_extract_lines_ignores_active_bbox_for_explicit_image(self):
        im = Image.new("RGB", (200, 100), (255, 255, 255))
        with mock.patch.object(dj, "_active_window_bbox", return_value=(400, 300, 1200, 900)), \
             mock.patch.object(dj, "_OCR_READY", True), \
             mock.patch.object(dj, "_OCR_PROC", mock.MagicMock(stdin=mock.MagicMock())), \
             mock.patch.object(dj, "_OCR_READ_Q", mock.MagicMock(get=lambda timeout=1.8: '{"ok": true, "lines": [{"t": "Spirit", "cx": 50, "cy": 20, "x": 10, "y": 10, "w": 80, "h": 20, "words": []}]}')):
            lines = dj._ocr_extract_lines(img=im, timeout=1.0)
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["x"], lines[0]["y"]), (10, 10))

    def test_screenshot_and_send_region_uses_smart_snip_qr_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = pathlib.Path(tmp)
            sn_file = tmp_p / "qr_crop.png"
            Image.new("RGB", (180, 180), (240, 240, 240)).save(sn_file)
            with mock.patch.object(dj, "_screenshot_save_dir", return_value=tmp_p), \
                 mock.patch.object(dj.file_index.INDEX, "validate_path", side_effect=lambda p: (pathlib.Path(p), None)), \
                 mock.patch.object(dj.file_dlg, "copy_file_to_clipboard", return_value={"ok": True}), \
                 mock.patch.object(smart_snip, "snip_region", return_value=({"ok": True, "path": str(sn_file)}, None)) as m_snip:
                res, _ = dj._capture_and_share_screenshot(
                    contact="",
                    mode="region",
                    region=(380, 360, 620, 820),
                    caption="Mysaa movie tickets QR code",
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["size"], [180, 180])
            self.assertEqual(m_snip.call_args.kwargs["mode"], "qr")
            self.assertEqual(m_snip.call_args.kwargs["box"], [380, 360, 620, 820])

    def test_snip_region_crops_synthetic_thumbnail_accurately(self):
        canvas = np.full((600, 1000, 3), 255, dtype=np.uint8)
        # Draw a crisp dark thumbnail box at (120, 100, 440, 280) with label "Spirit" below it.
        canvas[100:280, 120:440] = (30, 60, 140)
        canvas[120:260, 140:420] = (200, 90, 40)
        img = Image.fromarray(canvas, "RGB")
        uia_boxes = [
            {"name": "Spirit Teaser", "type": "Hyperlink", "box": (120, 290, 440, 320)},
            {"name": "", "type": "Image", "box": (120, 100, 440, 280)},
        ]
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(smart_snip, "_resolve_snip_dir", return_value=pathlib.Path(tmp)):
            res, _ = smart_snip.snip_region(
                mode="thumbnail",
                target="Spirit Teaser",
                grab_img=img,
                uia_boxes=uia_boxes,
                ocr_lines=[],
                copy_clipboard=False,
            )
        self.assertTrue(res["ok"])
        box = res["region_px"]
        # Must stay tightly around (120, 100, 440, 280), excluding text below y=290.
        self.assertLessEqual(abs(box[0] - 120), 12)
        self.assertLessEqual(abs(box[1] - 100), 12)
        self.assertLessEqual(abs(box[2] - 440), 12)
        self.assertLessEqual(abs(box[3] - 280), 12)


if __name__ == "__main__":
    unittest.main()
