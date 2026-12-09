import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

from auction import live, opening_capture as opening, vision


def banner_picture(name):
    picture = Image.new("RGB", (640, 360))
    picture.paste(Image.fromarray(opening.BANNERS[name] * 255).convert("RGB"), (31,81))
    return picture


class OpeningTests(unittest.TestCase):
    def test_two_recorded_banner_templates_and_blank(self):
        for name in opening.BANNERS:
            picture = banner_picture(name)
            self.assertEqual(opening.banner_name(picture), name)
            self.assertEqual(opening.banner_name(picture.resize((1280,720))), name)
        self.assertEqual(opening.banner_name(Image.new("RGB", (640,360))), "")
        self.assertEqual(opening.banner_name(Image.new("RGB", (640,360), "white")), "")

    def test_ability_row_requires_the_same_visible_records_twice(self):
        tracker = opening.AbilityObservation()
        picture = banner_picture("线索窃取")
        self.assertIsNotNone(tracker.banner("线索窃取", .1))
        self.assertIsNone(tracker.banner("线索窃取", .3))
        self.assertFalse(opening.records_visible(picture))
        picture.paste("yellow", (345,13,415,28))
        picture.paste("red", (576,11,605,31))
        rows = ["所有藏品总件数为2"]
        reading = {"phase":"ability","ability":{"name":"线索窃取","rows":rows},"raw":rows[0],"warnings":[],
                   "clues":vision.ability_clues(rows)}
        config = {"profile":{},"replay":{"catalog":[{"id":"x","width":1,"height":1,"value":100,
                                                    "rarity":"C","category":"战术装备"}],
                                        "settings":{"rows":1,"cols":2}}}
        with patch.object(vision, "scan_ability_record", return_value=reading):
            self.assertIsNone(tracker.records(picture, 1., {}))
            first, second = tracker.records(picture, 2., {})
            game = live.LiveRound(config, {})
            frame = game.observe(first, second, picture, 2.)
            self.assertEqual(frame["ability"]["rows"], rows)
            self.assertTrue(frame["clues"][0]["enabled"])
            self.assertIsNone(tracker.records(picture, 3., {}))
            self.assertIsNotNone(tracker.banner("线索窃取", 20.))

    @unittest.skipUnless(os.getenv("AUCTION_RECORDED_DRAFT"), "optional first-round capture")
    def test_opening_without_title_or_card_enters_live_draft(self):
        from test_live_sampling import SamplingTests
        draft = json.loads(Path(os.environ["AUCTION_RECORDED_DRAFT"]).read_text("utf8"))
        original = vision.decode_image(draft["replay"]["frames"][0]["image"])
        base = original.copy()
        w,h = base.size
        # Keep the real first-round board. Hide the later public UI and insert
        # a known banner briefly, to exercise the before-first-card path.
        base.paste("black",(0,0,w,round(.105*h)))
        base.paste("black",(int(.59*w),int(.2*h),w,int(.85*h)))
        self.assertEqual(vision.pictured_phase(vision.phase_crop(base)), "")
        ability = base.copy()
        stamp = banner_picture("贵重检测").crop((15,79,107,94))
        box = (round(15*w/640),round(79*h/360),round(107*w/640),round(94*h/360))
        ability.paste(stamp.resize((box[2]-box[0],box[3]-box[1]),Image.Resampling.NEAREST),box[:2])
        self.assertEqual(opening.banner_name(ability), "贵重检测")
        frames = SamplingTests().play_images([ability,base,base.copy()],draft["profile"],draft["replay"])
        self.assertEqual(frames[0]["ability"]["name"], "贵重检测")
        self.assertEqual(frames[1]["observation"], "opening")
        self.assertEqual(len(frames[1]["marks"]), 7)
        self.assertFalse(any(f["clues"] for f in frames))
