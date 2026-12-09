from copy import deepcopy
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from auction import ye_delta as delta


DETECT_OTHER=delta._other_banner
_ORIGINAL_PURCHASED=delta._purchased


PROFILE={"reference":[1280,720],"board":{"grid":[10,12],"region":[180,158,540,453]},
         "clues":{"region":[765,127,446,360]}}
ITEM=dict(row=3,col=5,width=1,height=1)
DARK=(28,27,29)
GRAY=(125,125,125)
PURPLE=(158,64,210)


class BoardFixture:
    def __init__(self, entries, color=DARK, glyph=False, rim=False):
        self.items={(x["row"],x["col"]):x for x in entries}
        self.pixels=np.full((240,288,3),DARK,dtype=np.int16)
        block=self.pixels[48:72,96:120]
        block[:]=color
        if glyph:
            block[5:18,10:14]=250
            block[9:14,5:19]=250
        if rim:
            block[[0,1,-1,-2],:]=200
            block[:,[0,1,-1,-2]]=200
        self.valid=True
        self.normal=Image.new("RGB",(1280,720))
        self.at=0
        self.phase="purchase"

    def read(self):
        return self.items


class YeDeltaTests(unittest.TestCase):
    def setUp(self):
        self.board=delta.BannerBoard(PROFILE,{"类别":[]})
        # Pixels and OCR results are independently variable in these tests.
        self.image=Image.new("RGB",(1280,720))
        self.bought=False
        self.other=False
        self.overlay=False
        for symbol, value in (("_purchased",lambda *a:self.bought),("_other_banner",lambda *a:self.other),
                              ("_transition",lambda *a:self.overlay)):
            self.enterContext(patch.object(delta,symbol,side_effect=value))

    def send(self,t,snap,turn=1,phase="purchase",banner=False,owner=True):
        snap=deepcopy(snap)
        snap.at,snap.phase=t,phase
        reading=dict(round=turn,activation=banner,owner_confirmed=owner)
        with patch.object(delta,"_Board",return_value=snap):
            self.board.observe(self.image,reading,phase,t)
        return reading

    def test_single_new_item_and_no_glyph(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        self.send(1,before)
        self.send(1.5,before)
        self.assertFalse(self.send(1.8,after,banner=True)["delta_items"])
        reading=self.send(2.,after,banner=True)
        self.assertEqual(reading["delta_items"],((3,5,1,1,"A",""),))
        self.assertEqual(set(reading["delta_fields"][0]),{"outline","rarity"})

    def test_existing_item_can_gain_only_quality_or_only_a_glyph(self):
        old=BoardFixture([ITEM],GRAY,rim=True)
        purple=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        self.assertEqual(delta._changes(old,purple,purple.items[3,5]),{"rarity"})
        glyph=BoardFixture([{**ITEM,"rarity":"A","category":"日用服饰"}],PURPLE,True,True)
        self.assertEqual(delta._changes(purple,glyph,glyph.items[3,5]),{"category"})
        dashed=BoardFixture([{"row":3,"col":5,"outline":"dashed"}],GRAY)
        solid=BoardFixture([ITEM],GRAY,rim=True)
        self.assertEqual(delta._changes(dashed,solid,ITEM),{"outline"})

    def test_empty_opening_pair_links_new_item_without_banner_or_readable_category(self):
        empty=BoardFixture([])
        visible=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        with patch.object(delta,"unspent_opening",return_value=True):
            self.send(1.,empty)
            self.send(1.5,empty)
            self.send(1.8,visible)
            result=self.send(2.,visible)
        self.assertEqual((result["delta_source"],result["delta_before"],result["delta_after"]),
                         ("opening_delta",1.5,2.))
        self.assertEqual(result["delta_items"],((3,5,1,1,"A",""),))

    def test_same_round_reference_prevents_attributing_old_symbol_to_new_banner(self):
        state=BoardFixture([{**ITEM,"rarity":"A","category":"日用服饰"}],PURPLE,True,True)
        self.send(1.,state)
        self.send(1.5,state)
        self.send(1.8,state,banner=True)
        self.assertFalse(self.send(2.,state,banner=True)["delta_items"])

    def test_paid_counter_is_a_receipt_before_green_check_appears(self):
        import os
        from pathlib import Path
        path=os.getenv("AUCTION_INPLAY_SCREENSHOT")
        if not path:
            self.skipTest("optional source image of the first purchased card")
        im=Image.open(Path(path)).convert("RGB")
        with patch.object(delta.vision,"stage_card_confirmed",return_value=False):
            self.assertEqual(delta.round_purchase_count(im),1)
            self.assertTrue(_ORIGINAL_PURCHASED(im,PROFILE))

    def test_existing_item_without_visual_gain_and_pointer_jitter_are_ignored(self):
        old=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,True,True)
        reread=BoardFixture([{**ITEM,"rarity":"A","category":"日用服饰"}],PURPLE,True,True)
        self.assertFalse(delta._changes(old,reread,reread.items[3,5]))
        blank=BoardFixture([])
        cursor=BoardFixture([{**ITEM,"rarity":"A"}])
        cursor.pixels[54:58,101:106]=255
        self.assertFalse(delta._changes(blank,cursor,cursor.items[3,5]))

    def test_clear_on_purchase_competing_banner_public_and_capture_gap(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,True,True)
        for conflict in ("bought","other","public","gap"):
            with self.subTest(conflict=conflict):
                self.board=delta.BannerBoard(PROFILE,{})
                self.bought=self.other=False
                self.send(1,before)
                self.send(1.5,before)
                self.send(1.8,after,banner=True)
                if conflict=="gap":
                    self.board.observe(None,{},"",2.1)
                    self.board.observe(None,{},"",3.3)
                elif conflict=="public":
                    self.send(2.,after,phase="public")
                else:
                    setattr(self,conflict,True)
                    self.send(2.,after,banner=True)
                    setattr(self,conflict,False)
                self.assertFalse(self.send(3.5,after)["delta_items"])

    def test_witnessed_turn_boundary_without_a_banner_and_abstention_midround(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        with patch.object(delta,"_auction_receipts",return_value=(0,)):
            self.send(5.,before,phase="auction")
            self.send(5.5,before,phase="auction")
        self.send(6.,after,turn=2)
        r=self.send(6.2,after,turn=2)
        self.assertEqual((r["delta_source"],r["delta_round"],r["delta_items"][0][:2]),("transition",2,(3,5)))
        self.board=delta.BannerBoard(PROFILE,{})
        self.send(6.,after,turn=2)
        self.assertFalse(self.send(6.2,after,turn=2)["delta_items"])

    def test_unresolved_auction_cannot_be_used_as_next_round_skill_baseline(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A","category":"工业物资"}],PURPLE,True,True)
        self.send(5.,before,phase="auction")
        self.send(5.5,before,phase="auction")
        for t in (6.,6.2,6.4,6.6):
            self.assertFalse(self.send(t,after,turn=2,banner=True)["delta_items"])

    def test_local_unspent_pair_recovers_round_two_and_three_after_unresolved_auction(self):
        earlier = {**ITEM,"row":7,"rarity":"S","category":"工业物资"}
        before=BoardFixture([earlier])
        after=BoardFixture([earlier,{**ITEM,"rarity":"A","category":"战术装备"}],PURPLE,True,True)
        for turn in (2,3):
            with self.subTest(turn=turn), patch.object(delta,"round_purchase_count",return_value=0):
                self.board=delta.BannerBoard(PROFILE,{})
                self.send(1.,before,turn-1,"auction")
                self.send(1.6,before,turn)
                self.send(2.1,before,turn)
                self.assertFalse(self.send(2.3,after,turn)["delta_items"])
                result=self.send(2.5,after,turn)
                self.assertEqual((result["delta_source"],result["delta_before"],result["delta_round"]),
                                 ("round_opening_delta",2.1,turn))
                self.assertEqual(result["delta_items"],((3,5,1,1,"A","战术装备"),))

    def test_local_later_turn_requires_observed_boundary_and_zero_counter(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A","category":"战术装备"}],PURPLE,True,True)
        for case in ("no_boundary","unreadable","paid","rival","public"):
            with self.subTest(case=case), patch.object(delta,"round_purchase_count",
                                                       return_value=None if case=="unreadable" else 0):
                self.board=delta.BannerBoard(PROFILE,{})
                self.bought=self.other=False
                if case!="no_boundary":
                    self.send(1.,before,1,"auction")
                self.send(1.6,before,2)
                self.send(2.1,before,2)
                if case=="public":
                    self.send(2.2,before,2,"public")
                self.bought=case=="paid"
                self.other=case=="rival"
                self.send(2.3,after,2)
                self.assertFalse(self.send(2.5,after,2)["delta_items"])

    def test_single_later_glyph_on_existing_outline_needs_two_visual_changes(self):
        before=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        # OCR can have newly read a symbol present since before the round began.
        already_drawn=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,True,True)
        after=BoardFixture([{**ITEM,"rarity":"A","category":"收藏纪念"}],PURPLE,True,True)
        for turn in (2,3):
            for prior,expected in ((before,True),(already_drawn,False)):
                with self.subTest(turn=turn,drawn=not expected), patch.object(delta,"round_purchase_count",return_value=0):
                    self.board=delta.BannerBoard(PROFILE,{})
                    self.send(1.,prior,turn-1,"auction")
                    self.send(1.5,prior,turn)
                    self.send(2.,prior,turn)
                    self.send(2.3,prior,turn)
                    self.send(2.8,prior,turn)
                    self.send(3.3,prior,turn)
                    self.assertFalse(self.send(3.8,after,turn)["delta_items"])
                    result=self.send(4.,after,turn)
                    if expected:
                        self.assertEqual(result["delta_items"],((3,5,1,1,"A","收藏纪念"),))
                        self.assertEqual(result["delta_fields"],(("category",),))
                    else:
                        self.assertFalse(result["delta_items"])

    def test_auction_reveal_still_animating_does_not_bind_to_skill(self):
        with patch.object(delta,"_auction_receipts",return_value=(0,)):
            self.send(5.,BoardFixture([]),phase="auction")
            self.send(5.5,BoardFixture([],GRAY),phase="auction")
        after=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        for t in (6.,6.2,6.4):
            self.assertFalse(self.send(t,after,turn=2,banner=True)["delta_items"])

    def test_first_frame_bootstrap_and_post_banner_pair(self):
        with_icon=BoardFixture([{**ITEM,"rarity":"A","category":"日用服饰"}],PURPLE,True,True)
        self.send(2.,with_icon,banner=True)
        self.assertEqual(self.send(2.2,with_icon)["delta_items"],((3,5,1,1,"A","日用服饰"),))
        after=BoardFixture([{**ITEM,"rarity":"A"}],PURPLE,rim=True)
        self.board=delta.BannerBoard(PROFILE,{})
        self.send(2.,after,banner=True)
        self.assertFalse(self.send(2.2,after)["delta_items"])
        self.board=delta.BannerBoard(PROFILE,{})
        self.overlay=True
        self.send(1.,after,turn=None,phase="")
        self.send(1.2,after,turn=None,phase="")
        self.overlay=False
        self.send(2.,after)
        self.assertEqual(self.send(2.2,after)["delta_items"],((3,5,1,1,"A",""),))

    def test_rival_seat_badge_requires_matching_title_at_opponent_row(self):
        from PIL import ImageDraw
        y=291
        draw=ImageDraw.Draw(self.image)
        draw.ellipse((207,y-9,227,y+9),fill=(250,180,0))
        draw.rectangle((215,y-3,219,y+4),fill="black")
        for x in range(121,171,6):
            draw.rectangle((x,y-12,x+3,y-4),fill="white")
        self.assertTrue(DETECT_OTHER(self.image))
        draw.rectangle((121,y-15,171,y),fill="black")
        self.assertFalse(DETECT_OTHER(self.image))

    def test_upper_left_item_becomes_readable_after_banner_and_short_gap(self):
        overlay_item={**ITEM,"row":1,"col":1,"rarity":"A","category":"日用服饰"}
        state=BoardFixture([overlay_item],PURPLE,True,True)
        self.send(1.,state,banner=True)
        self.assertFalse(self.send(1.2,state,banner=True)["delta_items"])
        self.board.observe(None,{},"",1.3)
        self.assertFalse(self.send(1.4,state)["delta_items"])
        self.assertEqual(self.send(1.6,state)["delta_items"],((1,1,1,1,"A","日用服饰"),))

    def test_sale_card_before_activation_and_unconfirmed_owner_excluded(self):
        before=BoardFixture([])
        after=BoardFixture([{**ITEM,"rarity":"A","category":"日用服饰"}],PURPLE,True,True)
        self.bought=True
        self.send(1.,before)
        self.bought=False
        self.send(1.3,after,banner=True)
        self.assertFalse(self.send(1.5,after,banner=True)["delta_items"])
        self.board=delta.BannerBoard(PROFILE,{})
        self.send(1.,before,phase="auction",owner=False)
        self.send(1.5,before,phase="auction",owner=False)
        self.send(2.,after,turn=2,owner=False)
        self.assertFalse(self.send(2.2,after,turn=2,owner=False)["delta_items"])
