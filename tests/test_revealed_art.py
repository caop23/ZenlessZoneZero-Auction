import base64
import json
import os
from io import BytesIO
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

from auction import board_image, item_art, live_board


def illustration():
    icon = Image.new("RGB", (64, 64), "#c0943a")
    pen = ImageDraw.Draw(icon)
    pen.rounded_rectangle((9, 7, 55, 55), 8, fill="#282930", outline="black", width=3)
    pen.polygon([(14, 43), (26, 13), (48, 35), (31, 27), (21, 49)], fill="#d86823")
    pen.ellipse((30, 13, 46, 26), fill="#e3dcca", outline="#784e34", width=2)
    return icon


class RevealedArtTests(unittest.TestCase):
    def setUp(self):
        icon = illustration()
        self.board = Image.new("RGB", (192, 128), "#c0943a")
        self.board.paste(icon.resize((128, 128), Image.Resampling.BILINEAR), (32, 0))
        buffer = BytesIO()
        icon.save(buffer, format="PNG")
        self.item = {"id":"large", "category":"战术装备", "rarity":"S", "width":3, "height":2,
                     "icon":base64.b64encode(buffer.getvalue()).decode("ascii"), "value":140000}
        self.layout = {"reference":[192, 128], "region":[0, 0, 192, 128], "grid":[2, 3]}
        self.mark = {"row":1, "col":1, "width":3, "height":2, "rarity":"S"}

    def read(self, catalog, **mark):
        return item_art.identify_board_art(self.board, self.layout, [{**self.mark, **mark}], catalog)

    def test_same_picture_uses_observed_dimensions_and_quality(self):
        small = {**self.item, "id":"small", "width":2, "height":1, "value":175000}
        other_grade = {**self.item, "id":"purple", "rarity":"A"}
        self.assertEqual(self.read([small, other_grade, self.item])[1, 1]["item_id"], "large")

    def test_same_size_with_duplicate_or_missing_art_stays_ambiguous(self):
        for duplicate in ({**self.item, "id":"twin", "category":"工业物资", "value":40000},
                          {**self.item, "id":"no-art", "icon":""}):
            with self.subTest(item=duplicate["id"]):
                self.assertEqual(self.read([self.item, duplicate], category="战术装备"), {})

    def test_incomplete_outline_blank_and_silhouette_do_not_lock(self):
        self.assertEqual(self.read([self.item], outline="dashed"), {})
        self.board = Image.new("RGB", self.board.size, "#874799")
        self.assertEqual(self.read([self.item]), {})
        ImageDraw.Draw(self.board).polygon([(96, 44), (120, 60), (96, 84), (72, 60)], fill="#e0dee2")
        self.assertEqual(self.read([self.item]), {})
        self.assertEqual(self.read([self.item], category="工业物资", glyph_score=.89), {})

    @unittest.skipUnless(os.getenv("AUCTION_REVEALED_SCREENSHOT"), "optional game screenshot")
    def test_revealed_game_frame_and_small_jpeg(self):
        root = Path(__file__).resolve().parents[1]
        catalog = json.loads((root/"data/auction-catalog.json").read_text(encoding="utf-8-sig"))
        profile = json.loads((root/"profile.json").read_text(encoding="utf-8-sig"))
        templates = live_board.category_templates(catalog, {})
        with Image.open(os.environ["AUCTION_REVEALED_SCREENSHOT"]) as source:
            image = source.convert("RGB")
        compressed = BytesIO()
        image.resize((1280, 720), Image.Resampling.LANCZOS).save(compressed, "JPEG", quality=78)
        compressed.seek(0)
        with Image.open(compressed) as small:
            for pic in (image, small):
                proposal = board_image.read_board(pic, profile, templates, "purchase", catalog)
                identities = {(m["row"], m["col"]): (m["item_id"], m["identity_source"])
                              for m in proposal["marks"] if m.get("item_id")}
                self.assertEqual(identities, {(1, 8):("scan-9157b9c4d6005622-2", "board_art"),
                                              (7, 1):("scan-5a24e72525e7ca47", "board_art")})
