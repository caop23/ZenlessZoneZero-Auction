import json
import os
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

from auction import bright_board, live, live_board, solver, vision


PROFILE = {"reference":[640,360],"board":{"region":[80,90,240,160],"grid":[4,6]}}


def board():
    im = Image.new("RGB", (640,360), "#888888")
    draw = ImageDraw.Draw(im)
    draw.rectangle((77,87,323,253),fill="#101010")
    for row in range(4):
        for col in range(6):
            x,y = 80+40*col,90+40*row
            draw.rounded_rectangle((x+2,y+2,x+37,y+37),radius=2,fill="#39383b")
    return im


class BrightBoardTests(unittest.TestCase):
    def test_green_face_with_cyan_highlight_requires_independent_interior_color(self):
        im = board()
        draw = ImageDraw.Draw(im)
        draw.rectangle((82,92,157,127), fill=(108,196,135))
        draw.rectangle((82,92,157,95), fill=(135,255,240))
        draw.polygon(((109,101),(130,101),(120,118)),fill="white")
        def read():
            return bright_board.read(im, PROFILE["board"]["region"], PROFILE["board"]["grid"], {})
        marks = read()
        self.assertEqual([(m["row"],m["col"],m["width"],m["height"],m["rarity"])
                          for m in marks],[(1,1,2,1,"C")])
        self.assertTrue(marks[0]["glyph"])
        draw.rectangle((133,97,154,124), fill=(70,180,250))
        self.assertFalse(read())

    @unittest.skipUnless(os.getenv("AUCTION_YE_BOARD_FRAMES") and os.getenv("AUCTION_DASHED_DRAFT"),
                         "optional frames from both recorded Ye Shunguang triggers")
    def test_recorded_skill_glyphs_agree_with_quality_and_geometry_in_two_rounds(self):
        draft = json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        game = live.LiveRound(draft,{})
        captures = Path(os.environ["AUCTION_YE_BOARD_FRAMES"])
        expected_tactical = [(1,8,2,1,"C"),(7,2,2,1,"A"),(8,1,1,1,"A")]
        expected_apparel = [(1,5,3,3,"A"),(4,1,3,3,"C"),(4,11,1,2,"A"),(5,7,1,1,"A")]
        for seconds, app in [((9.5,10),[]),((79,80),expected_apparel)]:
            with self.subTest(seconds=seconds):
                imgs = [Image.open(captures/f"{t:.1f}.png").convert("RGB") for t in seconds]
                marks = game.board_reader.pair(*imgs,"purchase")["stable"]
                for cat, expected in [("战术装备",expected_tactical),("日用服饰",app)]:
                    self.assertEqual([(m["row"],m["col"],m["width"],m["height"],m["rarity"]) for m in marks
                                      if m.get("category") == cat], expected)
                self.assertFalse([m for m in marks if m.get("category") not in {None,"战术装备","日用服饰"}])

    def test_clipped_panels_internal_art_touching_neighbors_and_recesses(self):
        im = board()
        draw = ImageDraw.Draw(im)
        draw.rectangle((82,92,157,167), fill=(255,250,70))
        draw.ellipse((89,97,150,161),fill="#323337")
        draw.ellipse((105,110,143,150),fill="white")
        draw.rectangle((162,92,197,167), fill=(232,68,255))
        draw.rectangle((202,92,237,167), fill=(232,68,255))
        marks = vision.scan_board(im,PROFILE,{})
        self.assertEqual([(m["row"],m["col"],m["width"],m["height"],m["rarity"]) for m in marks],
                         [(1,1,2,2,"S"), (1,3,1,2,"A"), (1,4,1,2,"A")])
        self.assertFalse(any(m["category"] or m.get("item_id") for m in marks))

    def test_titleless_opening_requires_a_real_recessed_grid_in_both_frames(self):
        reader = live_board.BoardObservations(PROFILE,{},{"rows":4,"cols":6})
        full = board()
        self.assertIsNotNone(reader.pair(full,full,"opening"))
        covered = full.copy()
        ImageDraw.Draw(covered).rectangle((80,90,319,249),fill="#39383b")
        black = Image.new("RGB",full.size)
        for invalid in (covered,black):
            self.assertIsNone(reader.pair(full,invalid,"opening"))
            self.assertIsNone(reader.pair(invalid,full,"opening"))
        self.assertIsNone(reader.pair(full,full,"unrecognized"))

    def test_stable_item_survives_newly_revealed_adjacent_cell(self):
        reader = live_board.BoardObservations(PROFILE,{},{"rows":4,"cols":6})
        a = board()
        ImageDraw.Draw(a).rectangle((82,92,117,167),fill=(225,78,255))
        b = a.copy()
        ImageDraw.Draw(b).rectangle((122,92,157,167),fill=(255,245,80))
        self.assertEqual([(m["row"],m["col"]) for m in reader.pair(a,b,"public")["stable"]],[(1,1)])
        self.assertEqual([(m["row"],m["col"]) for m in reader.pair(b,b,"public")["stable"]],[(1,1),(1,2)])

    def test_pulsing_item_retains_only_its_corroborated_shape_and_quality(self):
        reader = live_board.BoardObservations(PROFILE,{},{"rows":4,"cols":6})
        def panel(fill, icon, end=167):
            image = board()
            draw = ImageDraw.Draw(image)
            draw.rectangle((82,92,117,end),fill=fill)
            draw.ellipse((87,117,113,143),fill=icon)
            return image
        dim = panel((166,36,24), "black")
        bright = panel((235,55,37), "white")
        pair = reader.pair(dim,bright,"purchase")
        self.assertEqual(pair["stable"],[{"row":1,"col":1,"width":1,"height":2,"rarity":"Z"}])
        for changed in (panel((235,55,37),"white",207),panel((95,90,230),"white")):
            other = reader.pair(dim,changed,"purchase")
            self.assertFalse(other and other["stable"])

    @unittest.skipUnless(os.getenv("AUCTION_FIRST_ROUND_DRAFT"),"private live draft is optional")
    def test_first_public_frame_and_later_picture_corroborate_seven_items(self):
        draft = json.loads(Path(os.environ["AUCTION_FIRST_ROUND_DRAFT"]).read_bytes())
        first,second = draft["replay"]["frames"][:2]
        a,b = (vision.decode_image(f["image"]) for f in (first,second))
        game = live.LiveRound(draft,{})
        pair = game.board_reader.pair(a,b,"public")
        event = {**first,"phase_text":first["label"]}
        frame = game.observe(event,event,b,first["time"],pair)
        expected = [(1,12,1,2,"A"),(4,7,3,3,"S"),(6,1,1,2,"A"),(6,6,1,2,"A"),
                    (7,7,1,2,"A"),(8,4,2,1,"S"),(8,10,1,1,"S")]
        self.assertEqual([(m["row"],m["col"],m["width"],m["height"],m["rarity"]) for m in frame["marks"]],expected)
        self.assertFalse(frame["boardSuggestions"])
        self.assertTrue(all(m.get("category") == "收藏纪念" for m in frame["marks"] if m["row"] != 4))
        self.assertNotIn("category",frame["marks"][1])
        self.assertFalse(any(m.get("item_id") for m in frame["marks"]))
        options = solver.inspect_cell(game.replay,0,1,12,2)
        self.assertEqual(sorted(m["value"] for m in options["proven"]),[36000,340000,410000])
        self.assertFalse(options["unresolved"])
