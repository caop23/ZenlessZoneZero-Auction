from contextlib import ExitStack
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from auction import live, vision


class SamplingTests(unittest.TestCase):
    def test_failed_grab_does_not_end_monitor_and_next_card_is_seen(self):
        from tests.test_capture_visibility import Desktop
        api = Desktop()
        api.focus = api.game
        reading = {"phase":"purchase","phase_text":"线索购买","raw":"1","warnings":[],
                   "clues":[{"kind":"count","value":1,"source":{"phase":"purchase","card":2}}]}
        item = {"id":"one","category":"工业物资","width":1,"height":1,"rarity":"C","value":42}
        stop = Mock()
        stop.wait.side_effect = [False]*3 + [True]
        photo = Image.new("RGB",(160,90))
        with (TemporaryDirectory() as directory, patch.object(live.capture,"win32",return_value=api),
              patch.object(live.capture.ImageGrab,"grab",side_effect=[OSError("screen grab failed"),photo,photo.copy()]),
              patch.object(live,"card_signature",return_value=np.ones(10,dtype=bool)),
              patch.object(live,"check_ocr"), patch.object(vision,"normalize",side_effect=lambda image,_:image),
              patch.object(vision,"scan_stage_cards",return_value=reading)):
            path = Path(directory)
            messages = Queue()
            live.monitor({"profile":{},"window":api.game,"replay":{"catalog":[item],"settings":{"rows":1,"cols":1}}},
                         path/"db",path/"draft.json",stop,messages,Queue(),Event())
            self.assertFalse([msg for kind,msg in messages.queue if kind=="done"],list(messages.queue))
            frame = json.loads((path/"draft.json").read_bytes())["replay"]["frames"][0]
            self.assertTrue(frame["clues"][0]["enabled"])
            self.assertTrue(frame["analysisChanged"])

    def play_images(self, images, profile, replay, patches=()):
        sequence, stop = iter(images), Event()
        def capture(*_):
            image = next(sequence)
            if image is images[-1]:
                stop.set()
            return image
        api = Mock()
        api.GetForegroundWindow.return_value = 42
        api.IsIconic.return_value = False
        with TemporaryDirectory() as directory, ExitStack() as mocks:
            for owner, name, replacement in [(live.capture, "win32", lambda:api),
                                             (live.capture, "capture", capture), *patches]:
                mocks.enter_context(patch.object(owner, name, replacement))
            path = Path(directory)
            messages = Queue()
            live.monitor({"profile":profile,"window":42,"replay":replay}, path/"db.sqlite3",
                         path/"draft.json", stop, messages, Queue(), Event())
            self.assertFalse([value for kind,value in messages.queue if kind == "done"], list(messages.queue))
            return json.loads((path/"draft.json").read_text("utf8"))["replay"]["frames"]

    def test_animated_panel_and_immediate_continue(self):
        pictures = [Image.new("RGB",(160,90),color) for color in ("red","green","blue")]
        count = {"kind":"count", "value":1, "source":{"phase":"purchase","card":3}}
        reading = {"phase":"purchase","phase_text":"线索购买","raw":"1","warnings":[],"clues":[count]}
        signatures = {id(pictures[0]):np.ones(10,dtype=bool), id(pictures[1]):np.zeros(10,dtype=bool),
                      id(pictures[2]):None}
        patches = [(live, "check_ocr", lambda p:None), (vision, "pictured_phase", lambda _: "purchase"),
                   (live, "card_signature", lambda im,*_: signatures[id(im)]), (vision, "normalize", lambda im,_: im),
                   (vision, "scan_stage_cards", lambda *_: reading)]
        item = {"id":"a","width":1,"height":1,"value":100,"rarity":"C","category":"战术装备"}
        replay = {"catalog":[item],"settings":{"rows":1,"cols":1}}
        for images, enabled in [(pictures[:2],True), (pictures[::2], False)]:
            with self.subTest(corroborated=enabled):
                frames = self.play_images(images,{},replay,patches)
                self.assertEqual(len(frames),1)
                self.assertEqual((frames[0]["clues"][0]["source"]["card"],frames[0]["clues"][0]["enabled"]),(3,enabled))
                if not enabled:
                    self.assertTrue(frames[0]["image"].startswith("data:image/jpeg"))
                    self.assertIn("仅有一次", frames[0]["warnings"][0])

    def test_earlier_single_frame_ocr_precedes_a_later_banner_and_reserves_settlement_slot(self):
        first, later = [Image.new("RGB",(160,90),color) for color in ("red","blue")]
        clue = {"kind":"count", "value":10, "source":{"phase":"purchase","card":3}}
        card = {"phase":"purchase","phase_text":"线索购买","raw":"10","warnings":[],"clues":[clue]}
        ability = {"phase":"ability","phase_text":"角色能力","raw":"能力启动","warnings":[],
                   "clues":[],"ability":{"name":"能力","rows":[]}}
        original = live.LiveRound.__init__
        for prior_count in (0,298):
            with self.subTest(prior_count=prior_count):
                release = Event()
                def scan(*_):
                    self.assertTrue(release.wait(3))
                    return card
                def banner(name,elapsed):
                    if name:
                        release.set()
                        return ability
                def initialize(game,*args):
                    original(game,*args)
                    game.replay["frames"] = [{"time":0} for _ in range(prior_count)]
                patches = [(live.LiveRound,"__init__",initialize), (live,"check_ocr",lambda _:None),
                           (live,"card_signature",lambda im,*_:np.ones(8,dtype=bool) if im is first else None),
                           (vision,"normalize",lambda im,_:im), (vision,"scan_stage_cards",scan),
                           (live.opening_capture,"banner_name",lambda im:"能力" if im is later else ""),
                           (live.opening_capture.AbilityObservation,"banner",lambda _,name,elapsed:banner(name,elapsed))]
                frames = self.play_images([first,later],{},{"catalog":[]},patches)
                self.assertEqual([f["phase"] for f in frames[prior_count:]],
                                 ["purchase","ability"] if not prior_count else ["purchase"])
                self.assertEqual(sorted(f["time"] for f in frames),[f["time"] for f in frames])

    @unittest.skipUnless(os.getenv("AUCTION_INPLAY_SCREENSHOT") and os.getenv("AUCTION_RECORDED_DRAFT"),
                         "optional purchased card and observed first-round draft")
    def test_brief_bought_card_precedes_real_public_card_and_auction_reveal(self):
        draft = json.loads(Path(os.environ["AUCTION_RECORDED_DRAFT"]).read_text("utf8"))
        purchase = Image.open(os.environ["AUCTION_INPLAY_SCREENSHOT"]).convert("RGB")
        public, auction = [vision.decode_image(f["image"]) for f in draft["replay"]["frames"][:2]]
        profile = draft["profile"]
        profile["board"]["enabled"] = False
        frames = self.play_images([purchase,public,public.copy(),auction,auction.copy()],profile,draft["replay"])
        events = [(f["phase"], clue["kind"], clue.get("value",clue.get("reveal_count")),clue["enabled"])
                  for f in frames for clue in f["clues"]]
        self.assertEqual(events,[("purchase","value",435500,False),("public","count",10,True),("auction","reveal",4,False)])
        self.assertEqual(frames[-1]["clues"][0]["revealed"],["shape"])

    def test_changed_candidate_cannot_supply_confirmation_for_a_later_pair(self):
        images = [Image.new("RGB", (160, 90), color) for color in ("black", "red", "blue")]
        indices = {id(image): i for i, image in enumerate(images)}
        started, release, stop = Event(), Event(), Event()
        reads = []

        def scan(source, normalized, profile):
            i = indices[id(source)]
            reads.append(i)
            if i == 0:
                started.set()
                self.assertTrue(release.wait(3))
            # Only screenshots 0 and 2 have the same amount. The unrelated first
            # screenshot must never corroborate screenshot 2's reading.
            value = (1, 2, 1)[i]
            return {"phase": "purchase", "phase_text": "购买", "raw": str(value), "warnings": [],
                    "clues": [{"kind": "count", "value": value, "source": {"card": 1}}]}

        sequence = iter(images)
        def capture(api, hwnd):
            image = next(sequence)
            if image is images[1]:
                self.assertTrue(started.wait(3))
            if image is images[2]:
                release.set()
                stop.set()
            return image

        signature = lambda image, *_: np.full(16, image is not images[0])
        api = Mock()
        api.GetForegroundWindow.return_value = 42
        api.IsIconic.return_value = False
        config = {"profile": {}, "window": 42, "replay": {"catalog": []}}
        with TemporaryDirectory() as directory, ExitStack() as mocks:
            for module, name, replacement in [
                (live.capture, "win32", lambda: api), (live.capture, "capture", capture),
                (live, "check_ocr", lambda profile: None), (live, "card_signature", signature),
                (live.vision, "normalize", lambda src, _: src), (live.vision, "scan_stage_cards", scan),
            ]:
                mocks.enter_context(patch.object(module, name, replacement))
            path = Path(directory)
            live.monitor(config, path/"db.sqlite3", path/"draft.json", stop, Queue(), Queue(), Event())
            payload = json.loads((path/"draft.json").read_text("utf8"))
        self.assertEqual(reads, [0, 1, 2])
        self.assertFalse(payload["replay"]["frames"][0]["clues"][0]["enabled"])
        self.assertEqual(payload["results"], {})
