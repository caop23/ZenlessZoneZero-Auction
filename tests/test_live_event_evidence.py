import base64
import json
import os
from io import BytesIO
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from auction import event_evidence as evidence, live, purchase_buffer, vision, ye_bridge, ye_delta
from auction.replay_library import ReplayLibrary


def shot(t,phase="purchase",turn=1,visible=True):
    image=Image.new("RGB",(128,72),(int(t*9)%255,80,100))
    raw=evidence.encode(image)
    return evidence.Shot(t,phase,turn,visible,str(t),raw,image.size)


class EventEvidenceTests(unittest.TestCase):
    def test_opening_baseline_requires_two_adjacent_empty_board_samples(self):
        for frames,missing in (([1,1.3],[]),([1],["before"]),([1,1.8],["before"])):
            with self.subTest(frames=frames):
                windows=evidence.Windows()
                for at in frames:
                    pre=shot(at)
                    pre.empty_opening=True
                    windows.observe(pre)
                windows.observe(shot(2),banner=True)
                windows.observe(shot(2.4))
                event=windows.events[0]
                self.assertEqual(event["missing"],missing)
                self.assertTrue(any(s["role"]=="before" for s in event["samples"]))

    @unittest.skipUnless(os.getenv("AUCTION_YE_VIDEO"),"requires the two-round original recording")
    def test_first_recorded_banner_already_has_revealed_items_at_6595(self):
        import cv2
        video=cv2.VideoCapture(os.environ["AUCTION_YE_VIDEO"])
        self.addCleanup(video.release)
        profile=json.loads((Path(__file__).resolve().parents[1]/"profile.json").read_bytes())
        recorder=evidence.Recorder("original",0.,profile)
        try:
            for index in range(245):
                self.assertTrue(video.grab())
                if index%6:
                    continue
                ok,pixels=video.retrieve()
                self.assertTrue(ok)
                image=Image.fromarray(cv2.cvtColor(pixels,cv2.COLOR_BGR2RGB))
                small=image.resize((1600,round(1600*image.height/image.width)),Image.Resampling.BILINEAR)
                at=video.get(cv2.CAP_PROP_POS_MSEC)/1000
                card=purchase_buffer.sample(small,at,profile,image,all_stages=True)
                recorder.submit("original",at,image,small,card,False,False)
                recorder.executor.submit(lambda:None).result()
            recorder.drain()
            event,=[e for e in recorder.windows.events if e["kind"]=="ye_skill"]
            self.assertTrue(event["confirmed"])
            self.assertAlmostEqual(event["time"],6.796,places=2)
            self.assertIn("before",event["missing"])
            raw,=[s for s in event["samples"] if s["role"]=="before" and abs(s["time"]-6.595)<.01]
            self.assertTrue(raw["boardVisible"] and raw["openingShowsItems"])
            self.assertFalse(raw["baselineUsable"])
            self.assertIn("已显示物品",event["beforeReason"])
        finally:
            recorder.close()

    def test_old_bid_check_on_new_purchase_title_is_never_a_purchase(self):
        profile={"reference":[1280,720],"clues":{"region":[765,155,446,441]},
                 "board":{"enabled":False}}
        image=Image.new("RGB",(1280,720))
        panel=Image.new("RGB",vision.STAGE_CARD_SIZE)
        panel.paste((193,70,58),(19,108,118,137))
        panel.paste((0,210,0),(358,53,442,140))
        image.paste(panel,(765,155))
        with (patch.object(vision,"pictured_phase",return_value="purchase"),
              patch.object(ye_delta,"round_purchase_count",return_value=1)):
            self.assertFalse(vision.stage_card_confirmed(panel.crop((0,0,446,143)),"purchase"))
            self.assertIsNone(live.card_signature(image,profile,vision.phase_crop(image)))
            self.assertIsNone(purchase_buffer.sample(image,1,profile))
            self.assertIsNone(ye_delta._purchased(image,profile))
            self.assertEqual(ye_bridge._receipt_slots(image,profile,"purchase"),[])
            self.assertEqual(vision.scan_stage_cards(image,image,profile,purchase_slot=0,linked_text=True)["clues"],[])
            recorder=evidence.Recorder("test",0,profile)
            try:
                recorder.submit("test",1,image,image,None,False,False)
                recorder.drain()
                self.assertEqual(recorder.windows.events,[])
                self.assertEqual(recorder.windows.recent[-1].phase,"transition")
            finally:
                recorder.close()

    @unittest.skipUnless(os.getenv("AUCTION_STAGE_FIXTURES"),"requires archived transition screens")
    def test_two_archived_bid_transitions_then_genuine_buy_receipts(self):
        profile=json.loads((Path(__file__).resolve().parents[1]/"profile.json").read_bytes())
        folder=Path(os.environ["AUCTION_STAGE_FIXTURES"])
        for match,frame,slot in (("357aebcf18bb33afad471efa",18,3),("2f6226509ae6c1e0e0f4e73c",16,2)):
            with self.subTest(match=match):
                recorder=evidence.Recorder(match,0,profile)
                buffer=purchase_buffer.PurchaseBuffer()
                try:
                    for stamp in (frame,frame+1):
                        with Image.open(folder/f"{match}-{stamp:03}.jpg") as src:
                            image=src.convert("RGB")
                        self.assertEqual(vision.pictured_phase(vision.phase_crop(image)),"purchase")
                        reading=purchase_buffer.sample(image,stamp,profile,all_stages=True)
                        buffer.observe(reading)
                        recorder.submit(match,stamp,image,image,reading,False,False)
                        if stamp==frame:
                            self.assertIsNone(reading)
                            self.assertIsNone(live.card_signature(image,profile,vision.phase_crop(image)))
                            scan=vision.scan_stage_cards(image,vision.normalize(image,profile),profile,
                                                         purchase_slot=0,linked_text=True)
                            self.assertEqual(scan["clues"],[])
                    recorder.drain()
                    buffer.flush()
                    self.assertEqual([s+1 for s,_,_ in buffer.take(float("inf"))],[slot])
                    purchases=[e for e in recorder.windows.events if e["kind"]=="purchase"]
                    self.assertEqual([(e["time"],e["slot"]) for e in purchases],[(frame+1,slot)])
                finally:
                    recorder.close()

    def test_receipt_and_role_keep_both_sides_with_original_clock(self):
        recorder=evidence.Windows()
        recorder.observe(shot(1,"auction",1))
        recorder.observe(shot(2,"purchase",2))
        recorder.observe(shot(2.3,"purchase",2))
        recorder.observe(shot(2.9,"purchase",2),banner=True)
        recorder.observe(shot(3.12,"purchase",2),slots=[2])
        recorder.observe(shot(3.35,"public",2))
        recorder.observe(shot(4.5,"public",2))
        recorder.observe(shot(5,"public",2))
        version,store=recorder.snapshot(0)
        self.assertIsNone(recorder.snapshot(version))
        self.assertEqual(len(store["events"]),2)
        for e in store["events"]:
            self.assertEqual(e["status"],"complete")
            self.assertTrue(e["confirmed"])
            self.assertEqual(e["round"],2)
            self.assertTrue(all(v["imageId"] in store["images"] for v in e["samples"]))
            self.assertTrue(all(v["time"]<e["time"] for v in e["samples"] if v["role"]=="before"))
            self.assertTrue(all(v["time"]>e["time"] for v in e["samples"] if v["role"]=="after"))
        self.assertEqual(store["events"][0]["time"],2.9)
        self.assertEqual(store["events"][1]["slot"],2)
        self.assertEqual(store["events"][1]["source"],"purchase_receipt")

    def test_no_tick_or_readable_round_preserves_unassigned_stage_exit(self):
        recorder=evidence.Windows()
        recorder.observe(shot(1,turn=None))
        recorder.observe(shot(2,turn=None))
        recorder.observe(shot(2.4,"public",None))
        recorder.finish()
        _,store=recorder.snapshot(0)
        event,=[e for e in store["events"] if e["kind"]=="purchase"]
        self.assertEqual(event["source"],"purchase_exit")
        self.assertIsNone(event["slot"])
        self.assertFalse(event["confirmed"])
        self.assertIsNone(event["round"])
        self.assertEqual({v["role"] for v in event["samples"]},{"before","trigger","after"})

    def test_unreadable_round_at_own_banner_keeps_pictures_and_binds_only_nearby_round(self):
        recorder=evidence.Windows()
        recorder.observe(shot(1,"auction",1))
        recorder.observe(shot(2,"",None),banner=True)
        self.assertIsNone(recorder.events[0]["round"])
        recorder.observe(shot(2.4,turn=2))
        self.assertEqual(len(recorder.events),1)
        self.assertEqual((recorder.events[0]["round"],recorder.events[0]["source"]),(2,"own_banner"))

    def test_counter_is_not_a_slot_and_late_receipt_upgrades_only_that_purchase(self):
        recorder=evidence.Windows()
        recorder.observe(shot(1),count=0)
        recorder.observe(shot(1.2),count=1)
        self.assertEqual(recorder.events[-1]["source"],"purchase_counter")
        self.assertIsNone(recorder.events[-1]["slot"])
        recorder.observe(shot(1.46),slots=[3],count=1)
        recorder.observe(shot(1.81),slots=[3])
        recorder.finish()
        events=[e for e in recorder.events if e["kind"]=="purchase"]
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]["slot"],3)
        self.assertEqual(events[0]["source"],"purchase_receipt")

    def test_missing_board_or_stopped_capture_is_explicit(self):
        recorder=evidence.Windows()
        recorder.observe(shot(0,visible=False),slots=[1])
        recorder.finish()
        for event in recorder.events:
            self.assertEqual(event["missing"],["before","after"])
            self.assertEqual(event["status"],"partial")
        raw=evidence.encode(Image.effect_noise((900,540),85).convert("RGB"))
        reduced,shape=evidence.fit_budget(raw,(900,540),24*1024)
        self.assertLessEqual(len(reduced),24*1024)
        self.assertLess(shape[0],900)
        self.assertEqual(Image.open(BytesIO(reduced)).size,shape)

    def test_settlement_stops_the_previous_match_and_overlap_stays_review_only(self):
        recorder=evidence.Windows()
        recorder.observe(shot(1,"auction",1))
        recorder.observe(shot(2,turn=2),banner=True)
        recorder.observe(shot(2.2,turn=2),slots=[2])
        recorder.observe(shot(3,turn=2))
        recorder.observe(shot(4,"settlement",None,False))
        recorder.observe(shot(10,turn=1),slots=[1])
        _,data=recorder.snapshot(None)
        skill,card=data["events"]
        self.assertTrue(any(card["id"] in s.get("overlaps",[]) for s in skill["samples"]))
        self.assertEqual(len(data["events"]),2)
        self.assertEqual(len(recorder.pending),0)
        recorder.resume()
        recorder.observe(shot(11,"settlement",None,False))
        recorder.observe(shot(12,turn=3),slots=[3])
        self.assertEqual(recorder.events[-1]["slot"],3)

    def test_monitor_saves_evidence_without_an_analysis_frame_and_archive_round_trips(self):
        profile={"reference":[1280,720],"board":{"grid":[1,1]},
                 "clues":{"enabled":True,"stage_cards":True,"region":[765,155,446,441]}}
        cfg={"profile":profile,"window":1,"replay":{"settings":{"rows":1,"cols":1},
             "catalog":[{"id":"item","value":20,"width":1,"height":1,"category":"x","rarity":"S"}]}}
        image=Image.new("RGB",(1280,720),(10,10,10))
        panel=Image.new("RGB",vision.STAGE_CARD_SIZE)
        panel.paste((0,220,0),(358,53,442,140))
        stop=Event()
        class Screens:
            def __init__(self,grab,profile,match,on_sample,**_):
                self.match,self.offer=match,on_sample
            def get(self,seq):
                from time import monotonic
                now=monotonic()
                self.offer(self.match,now,image,image,purchase_buffer.Sample(now,image,panel),False,False)
                stop.set()
                return seq+1,now,None
            def signals(self,_): return []
            def purchase_events(self,*_,**__): return []
            def close(self): pass
        with TemporaryDirectory() as directory:
            path=Path(directory)
            with (patch.object(live,"check_ocr"),patch.object(live.capture,"win32",return_value=Mock()),
                  patch.object(live.ye_capture,"ScreenBuffer",Screens)):
                live.monitor(cfg,path/"db.sqlite",path/"draft.json",stop,Queue(),Queue(),Event(),Queue())
            draft=json.loads((path/"draft.json").read_bytes())
            self.assertEqual(draft["replay"]["frames"],[])
            store=draft["replay"]["eventEvidence"]
            event,=[e for e in store["events"] if e["kind"]=="purchase"]
            self.assertEqual((event["kind"],event["slot"]),("purchase",1))
            wire=store["images"][event["samples"][0]["imageId"]]
            self.assertEqual(Image.open(BytesIO(base64.b64decode(wire.split(",")[1]))).size,image.size)
            db=ReplayLibrary(path/"db.sqlite")
            game=live.LiveRound(cfg,{})
            game.replay=draft["replay"]
            game.suggest_board=Mock()
            saved=live.archive_round(db,draft["source"],game,{"time":5.,"image":"","value":20,"raw":["20"]},20)
            self.assertEqual(db.get(saved["id"])["payload"]["replay"]["eventEvidence"],store)
            self.assertNotIn("eventEvidence",live.LiveRound(draft,{}).replay)
