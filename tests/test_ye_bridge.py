from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from io import BytesIO
import base64
import os
import unittest

import numpy as np
from PIL import Image

from auction import vision, ye_bridge


class BridgeEvidenceTests(TestCase):
    @unittest.skipUnless(os.getenv("AUCTION_CATEGORY_ARCHIVE"),"optional quality-only skill capture")
    def test_industrial_shapes_gain_only_quality_before_second_round_purchase(self):
        from auction import live_board, replay_library, ye_screen
        archive=replay_library.ReplayLibrary(Path(os.environ["AUCTION_CATEGORY_ARCHIVE"]))
        payload=archive.get("0e17926ecbd5d9590b272e9d")["payload"]
        pack=payload["replay"]["eventEvidence"]
        tracker=ye_bridge.RoundBridge(payload["profile"],live_board.category_templates(
            payload["replay"]["catalog"],payload["templates"]))
        event=next(e for e in pack["events"] if e["round"]==2 and e["kind"]=="ye_skill")
        found=[]
        for sample in sorted(event["samples"],key=lambda s:s["time"]):
            with Image.open(BytesIO(base64.b64decode(pack["images"][sample["imageId"]].split(",")[1]))) as photo:
                image=photo.convert("RGB")
            reading={"round":ye_screen.round_of(image),"activation":ye_screen._own_activation(image)}
            tracker.observe(image,reading,sample["phase"],sample["time"])
            if reading.get("delta_items"): found.append(reading)
        signal,=found
        self.assertEqual(signal["delta_source"],"quality_banner")
        self.assertEqual({m[-1] for m in signal["delta_items"]},{"工业物资"})
        self.assertEqual(set(signal["delta_fields"]),{("rarity",)})

    def test_previous_receipt_uses_the_card_effect(self):
        profile={"clues":{}}
        cases=[
            ("所有藏品占格每格的均价为101,474.73。",True),
            ("所有藏品的平均单件价值为600。",True),
            ("本场藏品的最高品质为S。",True),
            ("随机1件占格最多藏品的价值为25,000。",True),
            ("随机显示1件最高品质藏品的轮廓。",False),
            ("随机显示4件藏品的品类。",False),
            ("本场藏品的最高品质为?。",False),
        ]
        for text,expected in cases:
            with self.subTest(text=text), patch.object(ye_bridge,"_receipt_slots",return_value=[0]), \
                 patch.object(vision,"normalize",return_value=None), patch.object(vision,"scan_stage_cards",
                    return_value={"clues":vision.observed_clues(text,{"phase":"public","card":1})}):
                for stored in (text,""):
                    self.assertEqual(ye_bridge._safe_receipt(None,profile,"public",stored),expected)

    def test_cross_round_link_requires_two_matching_new_positions_and_an_unspent_board(self):
        image=Image.new("RGB",(1280,720))
        profile={"clues":{"region":[0,0,1,1]},"board":{"region":[0,0,1,1]}}
        old=SimpleNamespace(valid=True,at=10)
        marks={(2,col):dict(row=2,col=col,rarity="A",width=1,height=1,category="工业物资") for col in (2,5)}
        new=SimpleNamespace(valid=True,read=lambda:marks)
        for turn in (2,3):
            for second_paid in (False,True):
                with self.subTest(turn=turn,paid=second_paid), \
                     patch.object(ye_bridge,"_investment",return_value=None), \
                     patch.object(ye_bridge,"_same_investment",return_value=True), \
                     patch("auction.ye_delta._other_banner",return_value=False), \
                     patch("auction.ye_delta.round_purchase_count",return_value=0), \
                     patch("auction.ye_delta._Board",side_effect=[old,new,new]), \
                     patch("auction.ye_delta._changes",return_value={"category","outline","rarity"}), \
                     patch.object(ye_bridge,"_receipt_slots",side_effect=[[],[0],[0] if second_paid else []]):
                    bridge=ye_bridge.RoundBridge(profile,{})
                    bridge.reference=(turn-1,10,image,"public","本场藏品的最高品质为S。")
                    first={"round":turn,"activation":True}
                    bridge.observe(image,first,"purchase",13)
                    self.assertNotIn("delta_items",first)
                    second={"round":turn}
                    bridge.observe(image,second,"purchase",13.3)
                    if second_paid:
                        self.assertIn(turn,bridge.closed)
                        self.assertNotIn("delta_items",second)
                    else:
                        self.assertEqual(second["delta_round"],turn)
                        self.assertEqual(second["delta_source"],"receipt_banner")
                        self.assertEqual([(i[0],i[1]) for i in second["delta_items"]],list(marks))

    def test_different_leading_digit_is_not_equal_even_with_many_identical_digits(self):
        first = np.zeros((24,194),bool)
        for x in range(25,140,12):
            first[3:19,x:x+7] = True
        second=first.copy()
        second[4:16,26:31] = False
        self.assertTrue(ye_bridge._same_investment(first,first.copy()))
        self.assertFalse(ye_bridge._same_investment(first,second))
        self.assertFalse(ye_bridge._same_investment(None,first))

    def test_start_requires_own_banner_and_zero_purchases(self):
        image=Image.new("RGB",(1280,720))
        bridge=ye_bridge.RoundBridge({"clues":{"region":[0,0,1,1]},"board":{"region":[0,0,1,1]}},{})
        bridge.reference=(1,10,image,"public","")
        with patch("auction.ye_delta._other_banner",return_value=False), \
             patch("auction.ye_delta.round_purchase_count",return_value=1), \
             patch("auction.ye_bridge._safe_receipt") as receipt:
            bridge.observe(image,{"round":2},"purchase",14)
            self.assertIsNone(bridge.window)
            bridge.observe(image,{"round":2,"activation":True},"purchase",14.3)
            self.assertIn(2,bridge.closed)
            receipt.assert_not_called()
