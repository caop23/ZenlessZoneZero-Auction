from collections import deque
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

from auction import purchase_buffer as buffer, vision


class PurchaseHistoryTests(unittest.TestCase):
    def sample(self,at):
        panel=Image.new("RGB",vision.STAGE_CARD_SIZE)
        return buffer.Sample(at,panel,panel)

    def test_only_confirmed_receipt_can_supply_the_extra_grade_reading(self):
        receipt = self.sample(1)
        receipt.bodies = (Image.new("RGB",(300,50)),)
        raw = "所有B级藏品的总占格数为10格。"
        def packet(text):
            clues = vision.observed_clues(text,{"phase":"purchase","card":1})
            return {"clues":clues,"warnings":[],"raw":text,
                    "confirmed_cards":[{"card":1,"raw":text,"directCells":True}]}
        with patch.object(vision,"normalize",side_effect=lambda im,p:im), \
             patch.object(vision,"scan_stage_cards",return_value=packet(raw)), \
             patch.object(vision,"reread_grade_cells",return_value=raw) as check:
            _,second,_ = buffer.recover((0,receipt,[]),{})
            self.assertEqual(second["confirmed_cards"][0]["nativeCheck"],raw)
            self.assertIs(check.call_args.kwargs["native"],receipt.bodies[0])
        with patch.object(vision,"stage_card_confirmed",return_value=True), \
             patch.object(vision,"normalize",side_effect=lambda im,p:im), \
             patch.object(vision,"scan_stage_cards",side_effect=[packet(raw),packet(raw.replace("10","12"))]), \
             patch.object(vision,"reread_grade_cells") as check:
            _,second,_ = buffer.recover((0,receipt,[self.sample(1.2)]),{})
            check.assert_not_called()
            self.assertTrue(second["warnings"])

    def test_purchase_proof_keeps_before_and_after_through_immediate_exit(self):
        history=buffer.PurchaseBuffer()
        with patch.object(vision,"stage_card_confirmed",return_value=False):
            for at in (1,1.2,1.4,1.6):
                history.observe(self.sample(at))
        with patch.object(vision,"stage_card_confirmed",side_effect=[False,True,False]):
            history.observe(self.sample(1.8))
        with patch.object(vision,"stage_card_confirmed",return_value=False):
            history.observe(self.sample(2))
        history.observe(None)
        slot, receipt, neighbors = history.take(3)[0]
        self.assertEqual((slot,receipt.at),(1,1.8))
        self.assertEqual([frame.at for frame in neighbors],[1,1.2,1.4,1.6,2])
        self.assertFalse(history.take(3))

    def test_stage_change_without_receipt_never_queues_an_offer(self):
        history=buffer.PurchaseBuffer()
        for at in (1,1.2,1.4):
            history.observe(self.sample(at))
        history.observe(None)
        self.assertFalse(history.take(3))
        self.assertFalse(history.before)

    def test_public_and_auction_cannot_share_receipts_or_neighbours(self):
        history = buffer.PurchaseBuffer()
        public, bidder = self.sample(1), self.sample(1.15)
        public.phase, bidder.phase = "public", "auction"
        with patch.object(vision, "stage_card_confirmed", return_value=True):
            history.observe(public)
            history.observe(bidder)
            history.observe(None)
        events = history.take(2)
        self.assertEqual([(slot, anchor.phase) for slot, anchor, _ in events],
                         [(0,"public"), (0,"auction"), (1,"auction"), (2,"auction")])
        self.assertTrue(all(not neighbours for _, _, neighbours in events))

    def test_public_and_auction_read_only_independently_acquired_same_phase_card(self):
        for phase in ("public", "auction"):
            with self.subTest(phase=phase):
                old, anchor, confirmed = (self.sample(t) for t in (1, 1.2, 1.4))
                wrong = self.sample(1.3)
                for frame in (old, anchor, confirmed):
                    frame.phase = phase
                old.panel = Image.new("RGB", vision.STAGE_CARD_SIZE, "white")
                clue = {"kind":"value", "value":25000}
                def read(image, *args, **kwargs):
                    self.assertEqual(kwargs["expected_phase"], phase)
                    self.assertFalse(kwargs["linked_text"])
                    self.assertTrue(image is anchor.image or image is confirmed.image)
                    return {"clues":[clue], "confirmed_cards":[{}], "warnings":[], "raw":"25,000"}
                def marked(card, stage):
                    self.assertEqual(stage, phase)
                    return card.getpixel((0,0)) == (0,0,0)
                with patch.object(vision, "stage_card_confirmed", side_effect=marked), \
                     patch.object(vision, "normalize", side_effect=lambda image, profile:image), \
                     patch.object(vision, "scan_stage_cards", side_effect=read) as scan:
                    first, second, _ = buffer.recover((0,anchor,[old,wrong]), {})
                    self.assertEqual((first["clues"],second["clues"],scan.call_count), ([],[clue],1))
                    first, second, _ = buffer.recover((0,anchor,[old,wrong,confirmed]), {})
                    self.assertEqual((first["clues"],second["clues"],scan.call_count), ([clue],[clue],3))

    def test_two_pre_purchase_numbers_without_a_readable_acquired_value_stay_pending(self):
        before = [self.sample(1),self.sample(1.2)]
        anchor = self.sample(1.4)
        def read(im,*args,**kwargs):
            clue = {"kind":"count","value":9,"raw":"9件"}
            return {"clues":[clue] if kwargs["linked_text"] else [],"confirmed_cards":[{}],
                    "raw":"9件" if kwargs["linked_text"] else "","warnings":[]}
        with patch.object(vision,"normalize",lambda x,p:x),patch.object(vision,"stage_card_confirmed",return_value=False),patch.object(buffer,"same_face",return_value=True),patch.object(vision,"scan_stage_cards",side_effect=read):
            first, second, _ = buffer.recover((0,anchor,before),{})
        self.assertFalse(first["clues"])
        self.assertEqual(second["clues"][0]["value"],9)

    @unittest.skipUnless(os.getenv("AUCTION_YE_VIDEO"),"requires the recorded purchase transitions")
    def test_one_marked_frame_retrieves_its_own_slot_from_recorded_game(self):
        import cv2
        root=Path(__file__).resolve().parents[1]
        profile=json.loads((root/"profile.json").read_bytes())
        video=cv2.VideoCapture(os.environ["AUCTION_YE_VIDEO"])
        self.addCleanup(video.release)
        for start,slot,fields in [(17.6,1,{"shape","category"}),(87.2,2,{"shape","category","rarity"})]:
            history=buffer.PurchaseBuffer()
            for i in range(4):
                at=start+.2*i
                video.set(cv2.CAP_PROP_POS_MSEC,round(at*1000))
                ok, bgr=video.read()
                self.assertTrue(ok)
                full=Image.fromarray(cv2.cvtColor(bgr,cv2.COLOR_BGR2RGB))
                small=full.resize((1600,900),Image.Resampling.BILINEAR)
                history.observe(buffer.sample(small,at,profile,full))
            history.observe(None)
            events=history.take(at)
            self.assertEqual([event[0] for event in events],[slot])
            first,second,evidence=buffer.recover(events[0],profile)
            self.assertLess(evidence.at,events[0][1].at)
            self.assertEqual(first["clues"][0]["source"]["card"],slot+1)
            self.assertEqual(set(second["clues"][0]["revealed"]),fields)

    def test_partial_board_change_cannot_bind_a_whole_card(self):
        import numpy as np
        from auction import purchase_delta
        one = {"row":1,"col":2,"category":"战术装备","width":1,"height":1}
        changes = np.array([[False,True,True]])
        clue = {"revealed":["shape","category"],"reveal_count":1}
        self.assertEqual(purchase_delta.compare({},[one],changes,clue)["status"],"uncertain")
        changes[0,2] = False
        self.assertEqual(purchase_delta.compare({},[one],changes,clue)["targets"],[[1,2]])
        self.assertEqual(purchase_delta.compare({(1,2):one},[one],changes,clue)["status"],"uncertain")

    @unittest.skipUnless(os.getenv("AUCTION_YE_VIDEO") and os.getenv("AUCTION_CATALOG_FIXTURE"),
                         "requires the two-round recorded game and its catalog")
    def test_recorded_purchase_transitions_reach_live_candidates(self):
        import cv2
        from auction import live
        profile=json.loads((Path(__file__).resolve().parents[1]/"profile.json").read_bytes())
        catalog=json.loads(Path(os.environ["AUCTION_CATALOG_FIXTURE"]).read_bytes())
        game=live.LiveRound({"profile":profile,"replay":{"catalog":catalog,"settings":{}}},{})
        video=cv2.VideoCapture(os.environ["AUCTION_YE_VIDEO"])
        self.addCleanup(video.release)
        for start, expected in ((16.88, [[1,1],[4,8],[5,12],[6,4],[7,12]]), (86.48, [[4,4]])):
            history=buffer.PurchaseBuffer()
            for i in range(15):
                at=round(start+i*.16,2)
                video.set(cv2.CAP_PROP_POS_MSEC,round(at*1000))
                ok,pixels=video.read()
                self.assertTrue(ok)
                full=Image.fromarray(cv2.cvtColor(pixels,cv2.COLOR_BGR2RGB))
                small=full.resize((1600,900),Image.Resampling.BILINEAR)
                history.observe(buffer.sample(small,at,profile,full))
            history.flush()
            event,=history.take(at)
            first,second,sample=buffer.recover_with_board(event,profile,game.templates,catalog)
            # A preceding ordinary OCR event may have already queued this card.
            game.observe(first,second,sample.image,sample.at)
            change=second["boardChange"]
            self.assertEqual(change["targets"],expected,change)
            second["purchaseEvidence"]={"slot":event[0]+1,"time":event[1].at,"boardChange":change}
            frame=game.observe(first,second,sample.image,at)
            self.assertTrue(frame["clues"][0]["enabled"])
            self.assertEqual(frame["clues"][0]["targets"],expected)
            self.assertEqual([[m["row"],m["col"]] for m in frame["marks"]],expected)
