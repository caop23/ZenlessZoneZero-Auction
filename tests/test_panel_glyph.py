import json
import os
import unittest
from pathlib import Path

from PIL import Image

from auction import live, review_draft, solver, vision, ye_capture, ye_delta, ye_screen


class PanelGlyphTests(unittest.TestCase):
    def test_plain_gold_and_uncertain_geometry_never_gain_confidence(self):
        mark = {"row":1,"col":1,"width":1,"height":2,"category":"战术装备","rarity":"S",
                "glyph_score":.75,"confidence":1}
        layout = {"grid":[2,1],"region":[0,0,48,96]}
        for color in ("#927719","#bbbbbb"):
            original = dict(mark)
            vision.refine_panel_glyph(Image.new("RGB",(48,96),color),layout,mark,
                                      {"战术装备":["1"*324],"工业物资":["0"*324]})
            self.assertEqual(mark,original)

    @unittest.skipUnless(os.getenv("AUCTION_GOLD_PANEL_DRAFT"),"optional saved gold-panel capture")
    def test_five_glyphs_live_and_on_saved_replay(self):
        payload = json.loads(Path(os.environ["AUCTION_GOLD_PANEL_DRAFT"]).read_bytes())
        replay = payload["replay"]
        photos = replay["frames"]
        game = live.LiveRound(payload,{})
        first,second = [vision.decode_image(f["image"]) for f in photos[1:3]]
        read = game.board_reader.pair(first,second,"purchase")
        self.assertEqual(len(read["stable"]),5)
        self.assertTrue(all(m.get("category")=="战术装备" for m in read["stable"]))
        banner = ye_delta.BannerBoard(game.profile,game.templates)
        tracker = ye_capture.SkillSignals()
        for photo,frame in zip((first,second),photos[1:3]):
            reading=ye_screen.ScreenReader(game.profile).observe(photo,known_game_phase="purchase",read_notice=False)
            banner.observe(photo,reading,"purchase",frame["time"])
            event=tracker.observe(reading,frame["time"])
        self.assertEqual((event["round"],event["activation"],len(event["delta_items"])),(1,1,5))
        self.assertEqual({item[-1] for item in event["delta_items"]},{"战术装备"})
        review_draft.refresh(payload)
        anchors,_ = solver.load_state(photos,1)
        self.assertEqual(anchors[8,5],dict(width=1,height=2,rarity="S",category="战术装备"))
        self.assertFalse(any((m["row"],m["col"])==(8,5) for m in photos[1]["boardSuggestions"]))
        self.assertNotIn((8,5),solver.load_state(photos,0)[0])
        for row in (8,9):
            candidates = solver.preview_cell(replay,1,row,5)["unresolved"]
            self.assertEqual(len(candidates),8)
            self.assertEqual({c["category"] for c in candidates},{"战术装备"})
