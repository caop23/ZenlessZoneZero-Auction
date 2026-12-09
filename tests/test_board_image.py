import os
from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from auction import board_image, settlement_capture, vision


def sample_panel(embossed=False):
    image = Image.new("RGB", (1280, 720), (35, 35, 35))
    draw = ImageDraw.Draw(image)
    x, y, w, h = 590, 195, 412, 343
    draw.rectangle((x-6, y-6, x+w+6, y+h+6), fill="black")
    if embossed:
        for row in range(10):
            for col in range(12):
                for a, b, level in ((.03, .96, 5), (.05, .17, 9), (.62, .80, 10)):
                    box = (x+round((col+.03)*w/12), y+round((row+a)*h/10),
                           x+round((col+.97)*w/12), y+round((row+b)*h/10))
                    draw.rectangle(box, fill=(level, level, level))
    for row, col, width, height, color in [(0, 0, 3, 2, "#9c61c8"), (0, 3, 2, 3, "#9c61c8"),
                                            (0, 5, 2, 3, "#cda640")]:
        l, t = x+round(col*w/12)+1, y+round(row*h/10)+1
        r, b = x+round((col+width)*w/12)-2, y+round((row+height)*h/10)-2
        draw.rounded_rectangle((l, t, r, b), radius=2, fill=color)
        draw.ellipse((l+8, t+10, r-8, b-10), fill="#7eb097", outline="#121212", width=3)
    return image


class BoardImageTests(unittest.TestCase):
    def test_adjacent_artwork_same_rarity_and_letterboxing(self):
        source = sample_panel()
        for scale, pad in [(1, 0), (1.5, 40)]:
            with self.subTest(scale=scale):
                image = Image.new("RGB", (round(1280*scale), round(720*scale)+2*pad))
                image.paste(source.resize((image.width, round(720*scale))), (0, pad))
                value_top = round((195+127.5)*scale)+pad
                with patch.object(settlement_capture, "locate_value", return_value=((0, value_top, 20, value_top+20), ())):
                    result = board_image.read_board(image, {}, {}, "")
                self.assertEqual(result["boardLayout"]["reference"], list(image.size))
                self.assertEqual(result["boardLayout"]["grid"], [10, 12])
                self.assertEqual(result["phase"], "settlement")
                self.assertNotIn("detectedOccupied", result)
                self.assertEqual([(m["row"], m["col"], m["width"], m["height"], m["rarity"])
                                  for m in result["marks"]],
                                 [(1, 1, 3, 2, "A"), (1, 4, 2, 3, "A"), (1, 6, 2, 3, "S")])

    def test_missing_calibration_or_unrecognized_settlement(self):
        image = Image.new("RGB", (1280, 720), "grey")
        for profile, phase in [({}, "purchase"), ({}, "settlement"), ({}, ""),
                               ({"board": {"enabled": False}}, "purchase"),
                               ({"board": {"region": [0, 0, 30, 100]}, "reference": [1280, 720]}, "purchase")]:
            with self.subTest(profile=profile, phase=phase):
                result = board_image.read_board(image, profile, {}, phase)
                self.assertEqual(result["marks"], [])
                self.assertIsNone(result["boardLayout"])
                self.assertNotIn("phase", result)
                self.assertNotIn("detectedOccupied", result)
                self.assertTrue(result["warnings"])
        with patch.object(settlement_capture, "locate_value", return_value=((0, 323, 10, 345), ())):
            for pic in (image, Image.new("RGB", image.size)):
                result = board_image.read_board(pic, {}, {}, "settlement")
                self.assertIsNone(result["boardLayout"])

    def test_ordinary_frame_uses_calibration_and_preserves_partial_shape(self):
        p = {"board": {"region": [10, 10, 120, 200], "grid": [4, 3]}, "reference": [640, 360]}
        proposal = {"row": 1, "col": 1, "rarity": "A", "detected_width": 1, "detected_height": 1}
        templates = {"分类": ["mask"]}
        with patch.object(vision, "scan_board", return_value=[proposal]) as scan:
            result = board_image.read_board(Image.new("RGB", (1280, 720)), p, templates, "")
        image, profile, masks = scan.call_args.args
        self.assertEqual((image.size, profile, masks), ((640, 360), p, templates))
        self.assertEqual(result["boardLayout"], {"reference": [640, 360], "region": [10, 10, 120, 200], "grid": [4, 3]})
        self.assertEqual(result["marks"], [proposal])
        self.assertNotIn("phase", result)
        self.assertNotIn("detectedOccupied", result)
        self.assertNotIn("width", result["marks"][0])

    def test_occupancy_requires_evidence_from_every_cell(self):
        valid = sample_panel(embossed=True)
        with patch.object(settlement_capture, "locate_value", return_value=((0, 323, 10, 345), ())):
            result = board_image.read_board(valid, {}, {}, "settlement")
            self.assertEqual(result.get("detectedOccupied"), 18)
            # A badge covers an otherwise empty tile, a black obstruction hides
            # an occupied tile, and a flat dialog obscures an empty slot.
            for box, color in [((868, 279, 898, 288), (255, 211, 0)),
                               ((591, 195, 624, 228), "black"),
                               ((867, 265, 898, 295), (76, 76, 76)),
                               ((867, 265, 898, 295), (255, 211, 0))]:
                with self.subTest(color=color):
                    frame = valid.copy()
                    ImageDraw.Draw(frame).rectangle(box, fill=color)
                    result = board_image.read_board(frame, {}, {}, "settlement")
                    self.assertTrue(result["marks"])
                    self.assertNotIn("detectedOccupied", result)

    @unittest.skipUnless(os.environ.get("AUCTION_SETTLEMENT_SCREENSHOT"), "real settlement screenshot is optional")
    def test_known_settlement_screenshot_and_archive_jpeg(self):
        with Image.open(os.environ["AUCTION_SETTLEMENT_SCREENSHOT"]) as source:
            image = source.convert("RGB")
        for width in (image.width, 1600, 1496, 1280, 960):
            with self.subTest(width=width):
                resized = image.resize((width, round(image.height*width/image.width)), Image.Resampling.LANCZOS)
                if width != image.width:
                    jpeg = BytesIO()
                    resized.save(jpeg, "JPEG", quality=85)
                    jpeg.seek(0)
                    resized = Image.open(jpeg)
                result = board_image.read_board(resized, {}, {}, "")
                marks = {(m["row"], m["col"]): (m["width"], m["height"], m["rarity"]) for m in result["marks"]}
                self.assertEqual([marks[1, c] for c in (1, 4, 7, 9, 12)],
                                 [(3, 2, "A"), (3, 3, "S"), (2, 3, "S"), (3, 2, "A"), (1, 2, "S")])
                self.assertEqual(marks[3, 2], (2, 3, "S"))
                self.assertEqual(marks[6, 2], (3, 2, "S"))
                self.assertEqual(marks[9, 5], (2, 1, "B"))
                self.assertFalse(any(r == 10 for r, _ in marks))
                if width >= 1280:
                    self.assertEqual(result.get("detectedOccupied"), 107)
                else:
                    self.assertNotIn("detectedOccupied", result)
