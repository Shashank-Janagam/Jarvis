"""Local OCR regression checks for thumbnails and screenshots."""
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

import desktop_jarvis as jarvis


class ImageText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = Image.new("RGB", (1200, 700), "#243244")
        draw = ImageDraw.Draw(cls.image)
        font = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 20)
        draw.rectangle((850, 420, 1150, 590), fill="#172230")
        draw.text((870, 480), "BUILD SUCCESS", font=font, fill="white")

    def test_cropped_thumbnail_ocr_and_coordinates(self):
        result, zoom = jarvis.jarvis_image_text.read_region(jarvis, {
            "x1": 700, "y1": 580, "x2": 970, "y2": 870,
        }, image=self.image)
        self.assertTrue(result["ocr_found"])
        self.assertIn("BUILD SUCCESS", result["text"])
        self.assertTrue(result["zoom"] > 1)
        self.assertTrue(any(850 <= line["x"] <= 1150 and 420 <= line["y"] <= 590
                            for line in result["lines"]))
        self.assertTrue(zoom)

    def test_invalid_region_and_empty_image(self):
        result, _ = jarvis.jarvis_image_text.read_region(jarvis, {
            "x1": 800, "y1": 600, "x2": 200, "y2": 900,
        }, image=self.image)
        self.assertFalse(result["ok"])
        result, _ = jarvis.jarvis_image_text.read_region(jarvis, {
            "x1": 0, "y1": 0, "x2": 200, "y2": 200,
        }, image=self.image)
        self.assertFalse(result["ocr_found"])

    def test_tool_and_read_only_schema(self):
        names = [tool["name"] for tool in jarvis.TOOLS[0]["functionDeclarations"]]
        self.assertEqual(names.count("read_image_text"), 1)
        see = next(tool for tool in jarvis.TOOLS[0]["functionDeclarations"]
                   if tool["name"] == "see_screen")
        self.assertIn("read_images", see["parameters"]["properties"])
        with patch.object(jarvis.ImageGrab, "grab", return_value=self.image), \
             patch.object(jarvis.pyautogui, "size", return_value=self.image.size):
            result, crop = jarvis.run_tool("read_image_text", {
                "x1": 700, "y1": 580, "x2": 970, "y2": 870,
            })
        self.assertIn("BUILD SUCCESS", result["text"])
        self.assertTrue(crop)


if __name__ == "__main__":
    unittest.main()
