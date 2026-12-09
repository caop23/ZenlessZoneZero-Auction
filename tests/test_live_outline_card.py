import json
import os
from pathlib import Path
import unittest

import numpy as np

from auction import live, purchase_delta, solver, vision


class NamedOutlineCardTests(unittest.TestCase):
    def setUp(self):
        self.text = "显示收藏纪念类藏品的轮廓。"
        self.source = {"phase":"purchase","card":2}
        self.clue, = vision.observed_clues(self.text, self.source)
        self.result = [{"row":1,"col":1,"width":2,"height":1},
                       {"row":2,"col":3,"width":1,"height":1}]
        self.changed = np.array([[True,True,False],[False,False,True]])
        self.old = {(1,1):{"row":1,"col":1,"outline":"dashed"}}
        self.dark = {(1,2),(2,3)}

    def test_positive_origins_bound_without_inventing_an_exhaustive_count(self):
        change = purchase_delta.compare(self.old,self.result,self.changed,self.clue,recessed=self.dark)
        self.assertEqual(change["targets"],[[1,1],[2,3]])
        change.update(round=2,before=[1,1.2],after=[1.4,1.6])
        data = {"profile":{"board":{"grid":[2,3]}},"replay":{"settings":{"rows":2,"cols":3,"prefix":False},
                "catalog":[{"id":cat+str(width),"category":cat,"width":width,"height":1,"rarity":"A","value":10}
                           for cat in ("收藏纪念","工业物资") for width in (1,2)]}}
        game = live.LiveRound(data,{})
        reading = {"raw":self.text,"phase":"purchase","phase_text":"线索购买","clues":[self.clue],"warnings":[]}
        receipt = {"slot":2,"phase":"purchase","boardChange":change}
        frame = game.observe(reading,{**reading,"purchaseEvidence":receipt},None,1.6)
        self.assertTrue(frame["clues"][0]["enabled"])
        for col in (1,2):
            ids = solver.inspect_cell(game.replay,0,1,col,2)["proven"]
            self.assertEqual({i["category"] for i in ids},{"收藏纪念"})
        others = solver.inspect_cell(game.replay,0,2,1,2)["proven"]
        self.assertEqual({i["category"] for i in others},{"收藏纪念","工业物资"})

    def test_missing_or_conflicting_pixels_keep_location_open(self):
        cases = [(self.result, self.changed, set()),
                 (self.result, np.ones((2,3),dtype=bool), self.dark),
                 ([{**self.result[0],"category":"工业物资"},self.result[1]],self.changed,self.dark),
                 ([{**self.result[0],"rarity":"Z"},self.result[1]],self.changed,self.dark)]
        for items,changes,dark in cases:
            with self.subTest(items=items,dark=dark,changes=changes.tolist()):
                self.assertEqual(purchase_delta.compare(self.old,items,changes,self.clue,recessed=dark)["status"],
                                 "uncertain")

    @unittest.skipUnless(os.getenv("AUCTION_INPLAY_SCREENSHOT"),"requires the existing board calibration image")
    def test_four_captures_associate_a_gray_outline_on_the_calibrated_board(self):
        from PIL import Image, ImageDraw
        from auction import purchase_buffer
        profile = json.loads((Path(__file__).resolve().parents[1]/"profile.json").read_bytes())
        with Image.open(os.environ["AUCTION_INPLAY_SCREENSHOT"]) as im:
            prior = im.convert("RGB")
        revealed = prior.copy()
        x,y,w,h = profile["board"]["region"]
        sx,sy = (a/b for a,b in zip(prior.size,profile["reference"]))
        # Synthetic new horizontal item at R3C3 on the user's real board layout.
        rect = tuple(round(v*s) for v,s in zip((x+2*w/12,y+2*h/10,x+4*w/12,y+3*h/10),(sx,sy,sx,sy)))
        l,t,r,b = rect
        ImageDraw.Draw(revealed).rounded_rectangle((l+2,t+2,r-3,b-3),radius=5,fill=(125,125,125),
                                                    outline=(245,245,245),width=5)
        clear = Image.new("RGB",vision.STAGE_CARD_SIZE)
        receipt = clear.copy()
        top=vision.STAGE_CARD_STRIDE
        ImageDraw.Draw(receipt).rectangle((359,top+54,438,top+136),fill=(0,230,22))
        def sample(at,after):
            return purchase_buffer.Sample(at,revealed if after else prior,receipt if after else clear)
        event=(1,sample(.4,True),[sample(0,False),sample(.2,False),sample(.6,True)])
        delta=purchase_delta.associate(event,self.clue,profile,{},[])
        self.assertEqual(delta["targets"],[[3,3]],delta)

    def test_random_unspecified_and_non_spatial_cards_cannot_use_this_rule(self):
        for text in ("随机显示收藏纪念类藏品的轮廓。","显示藏品的轮廓。","显示收藏纪念类藏品的品质。"):
            clue, = vision.observed_clues(text,self.source)
            self.assertIsNone(purchase_delta.named_outline(clue))
