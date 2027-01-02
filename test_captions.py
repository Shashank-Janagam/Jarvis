"""Local caption rendering and placement checks. No microphone or desktop capture."""
import ctypes as ct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import jarvis_caption as c
import overlay

REFERENCE = ("I can use apps and the web, research, write and edit, "
             "organize files and draw or annotate on your screen. "
             "Tell me a task, and I\u2019ll carry it out with you in control.")


class CaptionTests(unittest.TestCase):
    def test_contrast_reverses_background_ink_and_dot_during_reveal(self):
        from PIL import Image
        for background, surface, ink in ((255, 19, 250), (0, 255, 0)):
            with patch.object(c.layered_window, "screen_luma", return_value=Image.new("L", (300, 100), background)):
                dark = c.CardContrast(((-100, 0, 200, 100),)).dark[0]
            for reveal in (0, 180, None):
                frame = overlay.render_caption(REFERENCE, reveal, dark=dark)
                self.assertEqual(frame.getpixel((50, 50))[0], surface)
                self.assertEqual(frame.getpixel((1006, frame.height - 56))[0], surface)
                if reveal != 0:
                    self.assertIn(ink, frame.crop((42, 36, 180, 85)).getchannel("R").getextrema())

    def test_ongoing_samples_exclude_visible_card_and_resist_flicker(self):
        from PIL import Image
        from concurrent.futures import Future
        boxes = ((10, 20, 310, 120),)
        scene = Image.new("L", (300, 100), 255)
        scene.paste(0, (0, 10, 300, 90))
        with patch.object(c.layered_window, "screen_luma", side_effect=lambda *args: scene.copy()):
            contrast = c.CardContrast(boxes, edges_only=True)
            self.assertEqual(contrast.dark, (True,))
        for level, expected in ((130, True), (20, False), (132, False), (245, True)):
            contrast._boxes = boxes
            contrast._pending = Future()
            contrast._pending.set_result((level,))
            contrast.refresh(boxes)
            self.assertEqual(contrast.dark, (expected,))

    def test_background_read_failure_keeps_caption_available(self):
        with patch.object(c.layered_window, "screen_luma", side_effect=OSError("locked")):
            self.assertEqual(c.CardContrast(((0, 0, 100, 100),)).dark, (False,))

    def test_reference_geometry_and_detached_dot(self):
        bg, _, _, spans, end, full = overlay._caption_parts(REFERENCE)
        self.assertEqual(len(spans), 3)
        self.assertEqual(bg.width, 1035)
        self.assertAlmostEqual(bg.height, 224, delta=6)
        y = bg.height - 56
        self.assertEqual(bg.getpixel((950, y)), (255, 255, 255, 255))
        self.assertLess(bg.getpixel((980, y))[3], 64)
        self.assertEqual(bg.getpixel((1006, y)), (255, 255, 255, 255))
        self.assertEqual(overlay.render_caption(REFERENCE, 0).tobytes(), bg.tobytes())
        self.assertEqual(overlay.render_caption(REFERENCE, end).tobytes(), full.tobytes())

    def test_work_area_edges_and_negative_monitor(self):
        for left, top, w, h in ((0, 0, 1440, 852), (-1280, -60, 1280, 680),
                                (0, 0, 800, 560), (0, 0, 1920, 1040)):
            work = left, top, left + w, top + h
            logo = left + w // 2 - 60, top + 8, left + w // 2 + 60, top + 140
            for x in (4, w // 4, w // 2, w - 4):
                for y in (4, h // 4, h // 2, 3 * h // 4, h - 4):
                    anchor = c.Anchor(left+x, top+y, work)
                    for t in ("Done", REFERENCE * 3):
                        card = overlay.render_caption(t, None, anchor.width, anchor.lines)
                        a, b = anchor.position(*card.size, logo)
                        bounds = a, b, a + card.width, b + card.height
                        self.assertEqual(c._overlap(bounds, work), card.width * card.height)
                        self.assertFalse(c._overlap(bounds, logo))
                        self.assertFalse(a <= anchor.x < bounds[2] and b <= anchor.y < bounds[3])

    def test_reply_location_depends_on_attention(self):
        work = (0, 0, 1440, 852)
        logo = (660, 8, 780, 140)
        first = c.Anchor(80, 220, work)
        second = c.Anchor(1350, 780, work)
        xy = first.position(300, 106, logo)
        self.assertEqual(first.position(570, 106, logo), xy)
        other = second.position(430, 106, logo)
        self.assertGreater(other[0], xy[0] + 650)
        self.assertGreater(other[1], xy[1] + 280)

    def test_use_recent_pixels_only_for_current_window(self):
        api = SimpleNamespace(GetForegroundWindow=lambda: 22, GetGUIThreadInfo=lambda *a: 0,
                              GetWindowRect=lambda *a: 0)
        with patch.object(c, "_user", api):
            for payload in ({"clicked_px": [505, 110]}, {"clicked": "Model", "xy": [505, 110]}):
                recent = c.action_point(payload)
                self.assertEqual(c._attention(recent, (2, 3)), (505, 110))
                self.assertEqual(c._attention((recent[0]-6, 22, recent[2]), (2, 3)), (2, 3))
                self.assertEqual(c._attention((recent[0], 99, recent[2]), (2, 3)), (2, 3))
            self.assertIsNone(c.action_point({"clicked_norm": [100, 350]}))

    def test_active_caret_converted_to_screen_pixels(self):
        def caret(_, ptr):
            info = ct.cast(ptr, ct.POINTER(c._GuiInfo)).contents
            info.caret = 60
            info.rect.left, info.rect.bottom = 90, 34
            return 1

        def project(hwnd, ptr):
            point = ct.cast(ptr, ct.POINTER(c.wt.POINT)).contents
            point.x += 400
            point.y += 200
            return 1

        api = SimpleNamespace(GetForegroundWindow=lambda: 22, GetGUIThreadInfo=caret,
                              ClientToScreen=project)
        with patch.object(c, "_user", api):
            self.assertEqual(c._attention(None, (30, 40)), (490, 234))


class PlainSpaceTests(unittest.TestCase):
    work = (0, 0, 1440, 852)
    logo = (660, 8, 780, 140)
    anchor = c.Anchor(605, 280, work)

    @staticmethod
    def busy(background, ink):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (1440, 852), background)
        draw = ImageDraw.Draw(image)
        for y in range(10, 852, 28):
            for x in range(0, 1440, 152):
                draw.text((x, y), "Open settings", fill=ink)
                draw.rectangle((x+90, y, x+131, y+15), outline=ink)
        return image

    def test_blank_margin_beats_nearby_text_and_buttons(self):
        for paper, ink in (("white", "#444444"), ("#161616", "#fafafa")):
            im = self.busy(paper, ink)
            im.paste(paper, (915, 130, 1440, 740))
            x, y, w, h = c.PlainSpace(im).choose(self.anchor, (470, 118), self.logo)
            self.assertEqual((w, h), (470, 118))
            self.assertGreaterEqual(x, 915)
            self.assertGreaterEqual(y, 130)
            self.assertLessEqual(y+h, 740)

    def test_button_in_otherwise_empty_area(self):
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (1440, 852), "#151515")
        desired = (490, 112)
        x, y = self.anchor.position(*desired, self.logo)
        button = (x + 65, y + 30, x + 220, y + 72)
        ImageDraw.Draw(im).rounded_rectangle(button, radius=10, fill="#2255bb")
        x, y, w, h = c.PlainSpace(im).choose(self.anchor, desired, self.logo)
        self.assertEqual((w, h), desired)
        self.assertFalse(c._overlap(button, (x, y, x+w, y+h)))

    def test_narrow_plain_area_on_secondary_monitor(self):
        im = self.busy("white", "black")
        im.paste("black", (996, 86, 1440, 746))
        im.paste("white", (1000, 90, 1440, 742))
        anchor = c.Anchor(-910, 250, (-1440, -80, 0, 772))
        x, y, w, h = c.PlainSpace(im).choose(anchor, (510, 130), self.logo)
        self.assertEqual((w, h), (408, 104))
        self.assertGreaterEqual(x, -440)
        self.assertLessEqual(x+w, -8)
        self.assertTrue(10 <= y < y+h <= 662)

    def test_busy_page_protects_pointer_and_mascot(self):
        scene = c.PlainSpace(self.busy("#151515", "#e1e1e1"))
        x, y, w, h = scene.choose(self.anchor, (850, 230), self.logo)
        rect = x, y, x+w, y+h
        self.assertEqual(c._overlap(rect, self.work), w*h)
        self.assertFalse(c._overlap(rect, self.logo))
        self.assertFalse(c._overlap(rect, (567, 242, 643, 318)))

    def test_plain_screen_stays_put_as_text_grows(self):
        from PIL import Image
        scene = c.PlainSpace(Image.new("RGB", (1440, 852), "white"))
        placement = scene.choose(self.anchor, (300, 106), self.logo)
        self.assertEqual(placement[:2], self.anchor.position(300, 106, self.logo))
        grown = scene.choose(self.anchor, (600, 106), self.logo, placement)
        self.assertEqual(placement[:2], grown[:2])

    def test_one_local_sample_and_no_repeated_search_during_reveal(self):
        import time
        image = self.busy("white", "black")
        with patch.object(c.ImageGrab, "grab", return_value=image) as grab:
            layout = c.ReplyLayout(self.anchor)
            until = time.monotonic() + 3
            while not layout.ready and time.monotonic() < until:
                time.sleep(.005)
            self.assertIsNotNone(layout.space)
            with patch.object(layout.space, "choose", wraps=layout.space.choose) as choose:
                for _ in range(50):
                    layout.place((555, 110), self.logo)
                choose.assert_called_once()
            grab.assert_called_once_with(bbox=self.work, all_screens=True, include_layered_windows=False)

    def test_capture_error_keeps_original_placement(self):
        import time
        with patch.object(c.ImageGrab, "grab", side_effect=OSError("unavailable")):
            layout = c.ReplyLayout(self.anchor)
            until = time.monotonic() + 3
            while not layout.ready and time.monotonic() < until:
                time.sleep(.005)
            self.assertTrue(layout.ready)
            self.assertEqual(layout.place((422, 116), self.logo),
                             (*self.anchor.position(422, 116, self.logo), 422, 116))

    def test_streaming_reply_locks_origin_and_scale_on_growth_and_logo_hover(self):
        import time
        im = self.busy("white", "black")
        im.paste("white", (380, 120, 1440, 720))
        with patch.object(c.ImageGrab, "grab", return_value=im):
            layout = c.ReplyLayout(self.anchor)
            until = time.monotonic() + 3
            while not layout.ready and time.monotonic() < until:
                time.sleep(.005)
            self.assertIsNotNone(layout.space)
            reserved = (self.anchor.width, 342)
            with patch.object(layout.space, "choose", wraps=layout.space.choose) as choose:
                p1 = layout.place((210, 106), self.logo, reserved_size=reserved)
                p2 = layout.place((540, 106), (600, 8, 840, 140), reserved_size=reserved)
                p3 = layout.place((1035, 224), (560, 8, 880, 140), reserved_size=reserved)
                choose.assert_called_once()
            self.assertEqual(p1[:2], p2[:2])
            self.assertEqual(p2[:2], p3[:2])

    def test_card_bg_cache_monotonic_size_and_partial_reveal_alpha(self):
        bg1 = overlay._caption_card_bg(960, 200)
        bg2 = overlay._caption_card_bg(960, 200)
        self.assertIs(bg1, bg2)
        bg_a, _, xy_a, _, _, _ = overlay._caption_parts("Hello", min_card_w=600, min_card_h=160)
        self.assertEqual(bg_a.width, 675)
        self.assertEqual(bg_a.height, 184)
        _, _, xy_b, _, _, _ = overlay._caption_parts("Hello", min_card_w=600, min_card_h=220)
        self.assertEqual(xy_a, xy_b)
        part = overlay.render_caption(REFERENCE, 180.0)
        self.assertEqual(part.getpixel((1006, part.height - 56)), (255, 255, 255, 255))
        self.assertEqual(part.getpixel((50, 50))[3], 255)
