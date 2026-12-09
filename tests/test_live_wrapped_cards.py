import os
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from auction import vision


class WrappedCardTests(unittest.TestCase):
    def test_reads_short_final_line_separately(self):
        image = Image.new("RGB", (240, 52), (62, 60, 60))
        draw = ImageDraw.Draw(image)
        draw.rectangle((5, 4, 220, 18), fill="white")
        draw.rectangle((5, 27, 16, 41), fill=(245, 175, 40))
        with patch.object(vision, "ocr_executable", return_value="test"), patch.object(
            vision, "run_ocr", side_effect=["随机显示1件最高价值藏品的轮廓、品质和品", "类。"]
        ) as reader:
            raw = next(vision.native_card_lines(image, {}))
        self.assertEqual([call.args[3] for call in reader.call_args_list], [7, 10])
        self.assertEqual(vision.parse_stage_text(raw)[0]["kind"], "extreme")

    def test_does_not_supply_missing_fields_or_digits(self):
        for raw in ("随机显示1件最高价值藏品的轮廓、品质和品",
                    "随机1件占格最多藏品的价值为1;,320,000。",
                    "随机显示1件最高品质藏品和轮廓。"):
            with self.subTest(raw=raw):
                clue, = vision.observed_clues(raw, {"phase": "purchase", "card": 2})
                self.assertEqual(clue["kind"], "note")
                self.assertFalse(clue["enabled"])
                self.assertEqual(clue["raw"], raw)

    @unittest.skipUnless(os.getenv("AUCTION_WRAPPED_ARCHIVE"), "需要本机归档原图")
    def test_two_genuine_card_faces_recover_last_field(self):
        from pathlib import Path
        from auction import audit_rounds

        record = next(p for _, title, p in audit_rounds.complete_records(Path(os.environ["AUCTION_WRAPPED_ARCHIVE"]))
                      if "01:24:28" in title)
        frames, profile = record["replay"]["frames"], record["profile"]
        self.assertNotEqual(frames[12]["image"], frames[14]["image"])
        for n in (13, 15):
            image = vision.decode_image(frames[n - 1]["image"])
            card = vision.scan_stage_cards(image, vision.normalize(image, profile), profile)
            raw = next(c["raw"] for c in card["confirmed_cards"] if c["card"] == 2)
            self.assertEqual("".join(raw.split()).rstrip("。."), "随机显示1件最高价值藏品的轮廓、品质和品类")
            self.assertEqual(vision.parse_stage_text(raw)[0]["kind"], "extreme")
