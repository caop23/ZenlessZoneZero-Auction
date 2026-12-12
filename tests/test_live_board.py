from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image, ImageDraw

from auction import live, live_board, solver, vision


PROFILE = {"reference":[640,360], "board":{"region":[100,100,160,80],"grid":[1,2]}, "clues":{}}
EMPTY_SCAN = {"phase":"board","phase_text":"棋盘观察","clues":[],"raw":"","warnings":[]}
ITEM = {"id":"blue","width":1,"height":1,"value":100,"rarity":"B","category":"珠宝饰品"}
MARK = {"row":1,"col":1,"width":1,"height":1,"rarity":"B"}


def screenshot(mark=False):
    image = Image.new("RGB",(640,360),"#383530")
    image.paste((245,210,45),(347,13,399,28),Image.fromarray((vision.PHASE_MASKS["purchase"]*255).astype("uint8")))
    draw = ImageDraw.Draw(image)
    draw.rectangle((97,97,262,182), fill="black")
    if mark:
        draw.rectangle((101,101,178,178),fill="#1c3462",outline="#549ffc",width=3)
    return image


class LiveBoardTests(unittest.TestCase):
    def test_compressed_phase_masks_require_a_complete_distinct_legend(self):
        masks = vision.RECORDED_PHASE_MASKS
        def read(mask):
            rgb = mask[:,:,None] * np.array([[[242,218,35]]],dtype="uint8")
            return vision.pictured_phase(Image.fromarray(rgb))
        for phase, mask in masks.items():
            self.assertEqual(read(mask), phase)
            self.assertEqual(read(mask & (np.arange(52) < 33)), "")
            self.assertEqual(read(mask & (np.arange(52) > 16)), "")
        self.assertEqual(read(masks["purchase"] | masks["auction"]), "")
        self.assertEqual(read(masks["rush"] | masks["final"]), "")

    @unittest.skipUnless(os.getenv("AUCTION_YE_PHASE_SAMPLES"), "optional recorded phase strip samples")
    def test_recorded_first_two_turns_early_auction_final_and_obscured_strips(self):
        # Each sample was taken from the original MP4, both at full resolution
        # and after the same downsampling that precedes live HUD recognition.
        expected = {"purchase": (7.5,18,77,85,103.78), "public": (37,42), "auction": (54.5,73.86),
                    "rush": (104.02,106.4,111.26), "final": (111.5,120.38,143.05,152.4),
                    "": (0,4,62.41,97,133,161.05,166.89)}
        with np.load(os.environ["AUCTION_YE_PHASE_SAMPLES"]) as samples:
            moments, images = samples["seconds"], samples["rgb"]
        for phase, times in expected.items():
            for seconds in times:
                for crop in images[np.abs(moments-seconds).argmin()]:
                    with self.subTest(seconds=seconds, expected=phase):
                        self.assertEqual(vision.pictured_phase(Image.fromarray(crop)),phase)

    def setUp(self):
        self.game = live.LiveRound({"profile":PROFILE,"replay":{"settings":{"rows":1,"cols":2},"catalog":[ITEM]}}, {})

    def test_receipt_panel_requires_four_gutters_and_never_promotes_dashes(self):
        reader = live_board.BoardObservations(PROFILE,{},{"rows":1,"cols":2})
        image = screenshot(True)
        self.assertEqual(reader.grade_panels(image,{"B"}), [MARK])
        self.assertEqual(reader.grade_panels(image,{"S"}), [])
        layout = {**PROFILE["board"], "reference":PROFILE["reference"]}
        raw = {**MARK,"confidence":1,"category":"珠宝饰品","item_id":"guess"}
        board = {"boardLayout":layout,"marks":[raw]}
        faded = image.copy()
        ImageDraw.Draw(faded).rectangle((101,101,178,178),fill="#1c3462",outline="#29466c",width=3)
        self.assertEqual(reader.grade_panels(faded,{"B"},board), [])
        ImageDraw.Draw(faded).rectangle((101,101,178,178),fill="#10172a",outline="#1b3254",width=3)
        self.assertEqual(reader.grade_panels(faded,{"B"},board), [MARK])
        raw["outline"] = "dashed"
        self.assertEqual(reader.grade_panels(image,{"B"},board), [])
        raw.pop("outline")
        self.assertEqual(reader.grade_panels(image,{"B"},board), [MARK])
        ImageDraw.Draw(image).rectangle((174,101,258,178),fill="#1c3462")
        self.assertEqual(reader.grade_panels(image,{"B"},board), [])
        self.assertTrue(live_board._joined_neighbor(image,layout,0,1))

    def test_change_requires_two_matching_board_images_and_a_visible_rim(self):
        reader = self.game.board_reader
        first, second = screenshot(), screenshot(True)
        self.assertIsNone(reader.pair(first,second,"purchase"))
        self.assertIsNone(reader.pair(second,second,"unknown"))
        same = reader.pair(second,second.copy(),"purchase")
        self.assertEqual(same["stable"], [MARK])
        with patch.object(live_board.board_image,"read_board",side_effect=AssertionError("unneeded full scan")):
            self.assertIs(reader.pair(second,second.copy(),"purchase"),same)
        ImageDraw.Draw(second).rectangle((90,112,115,165),fill="white")
        self.assertIsNone(reader.pair(second,second,"purchase"))

    def test_dashed_and_inconsistent_attributes_never_become_identity(self):
        guessed = {**MARK,"category":"珠宝饰品","glyph_score":.96,"glyph":"1"*99,
                   "item_id":"guessed","confidence":1}
        self.assertNotIn("item_id",live_board._attributes(guessed,{}))
        self.assertNotIn("category",live_board._attributes(guessed,{}))
        for attr in ("width","height"):
            partial = {k:v for k,v in guessed.items() if k!=attr}
            self.assertIsNone(live_board._attributes(partial,{}))
        self.assertIsNone(live_board._attributes({**guessed,"confidence":.75},{}))
        known = {(1,1):MARK}
        self.assertEqual(live_board.updates([{**MARK,"col":2}],known),[])
        self.assertEqual(live_board.updates([{**MARK,"rarity":"Z"}],known),[])
        self.assertEqual(live_board.updates([{**MARK}, {**MARK,"col":2}],known),[{**MARK,"col":2}])

    def test_dashed_anchor_does_not_reserve_one_cell_as_its_size(self):
        image = screenshot(True)
        draw = ImageDraw.Draw(image)
        draw.rectangle((101,101,178,178),fill="#1c3462")
        for offset in range(103,176,12):
            for side in (102,177):
                draw.line((offset,side,min(offset+5,176),side),fill="#549ffc",width=3)
                draw.line((side,offset,side,min(offset+5,176)),fill="#549ffc",width=3)
        observed = self.game.board_reader.pair(image,image.copy(),"purchase")
        anchor = {"row":1,"col":1,"outline":"dashed","rarity":"B"}
        self.assertEqual(observed["stable"],[anchor])
        frame = self.game.observe(EMPTY_SCAN,EMPTY_SCAN,image,1,observed)
        self.assertEqual(frame["marks"],[anchor])
        self.assertNotIn("width", self.game.known_board[1,1])
        solid = screenshot(True)
        updated = self.game.board_reader.pair(solid,solid.copy(),"purchase")
        self.assertEqual(self.game.observe(EMPTY_SCAN,EMPTY_SCAN,solid,2,updated)["marks"],[MARK])
        self.assertNotIn("outline", self.game.known_board[1,1])

    def test_an_unrelated_temporarily_hidden_item_does_not_block_updates(self):
        hidden = {**MARK,"row":2,"width":2}
        known = {(1,1):MARK, (2,1):hidden}
        new, overlap = {**MARK,"col":3}, {**MARK,"row":2,"col":2}
        self.assertEqual(live_board.updates([MARK,new,overlap],known),[new])

    @unittest.skipUnless(os.getenv("AUCTION_DASHED_DRAFT"),"optional real dashed-to-solid sequence")
    def test_pulsing_anchors_in_the_live_game_then_revealed_shapes(self):
        draft = json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        game = live.LiveRound(draft,{})
        images = [vision.decode_image(f["image"]) for f in draft["replay"]["frames"]]
        observed = game.board_reader.pair(images[1],images[2],"auction")
        stable = {(m["row"],m["col"]):m for m in observed["stable"]}
        jewelry = {(1,1),(2,8),(3,1),(4,12),(5,11),(8,3),(9,1)}
        self.assertEqual({p for p,m in stable.items() if m.get("outline")=="dashed"},jewelry | {(8,4)})
        for p in jewelry:
            self.assertEqual(stable[p]["category"], "珠宝饰品")
            self.assertNotIn("width",stable[p])
        self.assertEqual(stable[8,4]["category"], "战术装备")
        self.assertEqual(len(observed["rawMarks"]),31)
        last = game.board_reader.pair(images[11],images[12],"rush")
        next_marks = {(m["row"],m["col"]):m for m in last["stable"]}
        for p in [(1,1),(5,11)]:
            self.assertEqual((next_marks[p]["width"],next_marks[p]["height"]),(2,2))
        self.assertEqual(next_marks[8,3]["outline"],"dashed")

    def test_conflicting_previous_card_and_unsupported_marks_remain_advisory(self):
        game = self.game
        clue = {"kind":"count","where":{"rarities":["B"]},"value":0,"source":{"card":1}}
        game.replay["catalog"] = [ITEM,{**ITEM,"id":"red","rarity":"Z"}]
        event = {**EMPTY_SCAN,"phase":"purchase","clues":[clue]}
        pic = screenshot(True)
        board = game.board_reader.pair(pic,pic,"purchase")
        frame = game.observe(event,event,pic,1,board)
        self.assertTrue(frame["clues"][0]["enabled"])
        self.assertEqual(frame["marks"],[])
        self.assertTrue(frame["boardSuggestions"])
        self.assertEqual(game.known_board,{})
        self.assertIsNone(game.observe(event,event,pic,2,board))

    def test_one_contradictory_read_does_not_drop_an_unrelated_item(self):
        game = self.game
        game.replay["catalog"] = [ITEM,{**ITEM,"id":"red","rarity":"Z"}]
        event = {**EMPTY_SCAN,"phase":"purchase","clues":[
            {"kind":"count","where":{"rarities":["B"]},"value":0,"source":{"card":1}}]}
        good = {**MARK,"col":2,"rarity":"Z"}
        pic = screenshot(True)
        evidence = {"boardLayout":{},"warnings":[],"marks":[MARK,good],"stable":[MARK,good]}
        frame = game.observe(event,event,pic,1,evidence)
        self.assertEqual(frame["marks"],[good])
        self.assertEqual(frame["boardSuggestions"],[MARK])
        self.assertEqual(game.known_board,{(1,2):good})
        self.assertIsNone(game.observe(event,event,pic,9,evidence))

    def test_limited_board_search_retries_without_duplicate_frames(self):
        game = self.game
        pic = screenshot(True)
        evidence = {"boardLayout":{},"warnings":[],"marks":[MARK],"stable":[MARK]}
        with patch.object(live_board,"consistent", side_effect=[None,None,True]) as check:
            frame = game.observe(EMPTY_SCAN,EMPTY_SCAN,pic,1,evidence)
            self.assertEqual(frame["marks"],[])
            self.assertIsNone(game.observe(EMPTY_SCAN,EMPTY_SCAN,pic,1.5,evidence))
            self.assertEqual(check.call_count,1)
            self.assertIsNone(game.observe(EMPTY_SCAN,EMPTY_SCAN,pic,3,evidence))
            self.assertEqual(len(game.replay["frames"]),1)
            frame = game.observe(EMPTY_SCAN,EMPTY_SCAN,pic,7,evidence)
            self.assertEqual(frame["marks"],[MARK])
            self.assertIsNone(game.observe(EMPTY_SCAN,EMPTY_SCAN,pic,10,evidence))
            self.assertEqual((len(game.replay["frames"]),check.call_count),(2,3))

    def test_conflicting_pair_is_withheld_as_a_pair(self):
        game = self.game
        game.replay["settings"] = {"rows":1,"cols":3}
        game.replay["catalog"] = [ITEM,{**ITEM,"id":"red","rarity":"Z"}]
        event = {**EMPTY_SCAN,"phase":"purchase","clues":[
            {"kind":"count","where":{"rarities":["B"]},"value":1,"source":{"card":1}}]}
        blue_pair = [MARK,{**MARK,"col":2}]
        red = {**MARK,"col":3,"rarity":"Z"}
        marks = [*blue_pair,red]
        evidence = {"boardLayout":{},"warnings":[],"marks":marks,"stable":marks}
        pic = screenshot(True)
        for elapsed in (1,4,10,20):
            game.observe(event,event,pic,elapsed,evidence)
        self.assertEqual(game.known_board,{(1,3):red})

    def test_unchanged_card_does_not_prevent_a_later_board_update(self):
        images = [screenshot(), screenshot(), screenshot(True), screenshot(True)]
        sequence, stop = iter(images), Event()
        def capture(*_):
            img = next(sequence)
            if img is images[-1]:
                stop.set()
            return img
        api = Mock()
        api.GetForegroundWindow.return_value = 2
        api.IsIconic.return_value = False
        text = {**EMPTY_SCAN,"phase":"purchase","clues":[{"kind":"count","value":1,"source":{"card":3}}]}
        cfg = {"window":2,"profile":PROFILE,"replay":{"settings":{"rows":1,"cols":2},"catalog":[ITEM]}}
        with TemporaryDirectory() as directory, ExitStack() as mocks:
            for owner, key, value in [(live,"check_ocr",lambda _:None),
                                     (live,"card_signature",lambda *_:np.ones(8,dtype=bool)),
                                     (live.capture,"win32",lambda:api), (live.capture,"capture",capture),
                                     (live.vision,"scan_stage_cards",lambda *_:text)]:
                mocks.enter_context(patch.object(owner,key,value))
            folder = Path(directory)
            live.monitor(cfg,folder/"library.sqlite3",folder/"draft.json",stop,Queue(),Queue(),Event())
            saved = json.loads((folder/"draft.json").read_text("utf8"))
        frames = saved["replay"]["frames"]
        self.assertEqual(len(frames),2)
        self.assertEqual(frames[0]["clues"][0]["value"],1)
        self.assertEqual(frames[1]["clues"],[])
        self.assertEqual(frames[1]["marks"],[MARK])
        self.assertEqual(frames[1]["boardSuggestions"],[])
        self.assertEqual(saved["results"]["1"]["estimate"]["value"],100)

    def test_competing_stage_glyphs_and_given_card(self):
        for expected,mask in vision.PHASE_MASKS.items():
            title = Image.new("RGB",(52,15))
            title.paste((230,210,40),(0,0,52,15),Image.fromarray((mask*255).astype("uint8")))
            self.assertEqual(vision.pictured_phase(title),expected)
        mixed = vision.PHASE_MASKS["purchase"] | vision.PHASE_MASKS["auction"]
        title = Image.new("RGB",(52,15))
        title.paste((230,210,40),(0,0,52,15),Image.fromarray((mixed*255).astype("uint8")))
        self.assertEqual(vision.pictured_phase(title),"")
        im = Image.new("RGB",(640,360))
        draw = ImageDraw.Draw(im)
        for y in (50,150,245):
            draw.rectangle((420,y,464,y+49),fill="#00d840")
        p = {**PROFILE,"clues":{"region":[170,10,300,297]}}
        with patch.object(vision,"stage_title",return_value=("public","公共线索")), \
             patch.object(vision,"ocr_executable",return_value="mock"), \
             patch.object(vision,"stage_card_text",return_value="所有藏品总件数为2"), \
             patch.object(vision,"run_ocr",return_value="GIVEN"):
            self.assertIsNotNone(live.card_signature(im,p,live.title_crop(im)))
            self.assertEqual([c["source"]["card"] for c in vision.scan_stage_cards(im,im,p)["clues"]],[1])
            with patch.object(vision,"run_ocr",return_value="BUY"):
                self.assertEqual(vision.scan_stage_cards(im,im,p)["clues"],[])

    @unittest.skipUnless(os.getenv("AUCTION_INPLAY_SCREENSHOT") and os.getenv("AUCTION_CATALOG_FIXTURE"),
                         "private in-play screenshot and verified catalog are optional")
    def test_recorded_purchase_frame_matches_one_card_and_four_anchors(self):
        root = Path(__file__).resolve().parents[1]
        profile = json.loads((root/"profile.json").read_text("utf8"))
        profile["reference"] = [1280,588]
        profile["board"].update(region=[179,129,540,369],enabled=True)
        profile["clues"].update(region=[765,127,446,360],enabled=True,stage_cards=True)
        live.check_ocr(profile)
        catalog = json.loads(Path(os.environ["AUCTION_CATALOG_FIXTURE"]).read_text("utf8"))
        image = Image.open(os.environ["AUCTION_INPLAY_SCREENSHOT"]).convert("RGB")
        for width in (2560,1920,1280):
            game = live.LiveRound({"profile":profile,"replay":{"catalog":catalog}}, {})
            im = image.resize((width,width*9//16),Image.Resampling.LANCZOS)
            phase = vision.pictured_phase(vision.phase_crop(im))
            self.assertEqual(phase,"purchase")
            read = vision.scan_stage_cards(im,vision.normalize(im,profile),profile)
            board = game.board_reader.pair(im,im.copy(),phase)
            frame = game.observe(read,deepcopy(read),im,1,board)
            self.assertEqual([(c["source"]["card"],c["value"],c["where"],c["enabled"]) for c in frame["clues"]],
                             [(3,435500,{"categories":["音像文件"]},True)])
            self.assertEqual([(m["row"],m["col"],m["width"],m["height"],m["rarity"]) for m in frame["marks"]],
                             [(1,10,2,1,"B"),(3,12,1,1,"A"),(7,8,2,1,"A"),(8,4,1,1,"Z")])
            self.assertTrue(all(m.get("category")=="珠宝饰品" and "item_id" not in m for m in frame["marks"]))
            self.assertFalse(frame["boardSuggestions"])
            result = solver.inspect_cell(game.replay,0,8,4,2)
            self.assertEqual(sorted(m["value"] for m in result["proven"]),[1100000,1500000])
            self.assertFalse(result["unresolved"])
