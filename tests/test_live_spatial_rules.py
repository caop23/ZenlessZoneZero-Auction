import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from auction import category_reveal, live, purchase_delta, solver, vision


class SpatialCardTests(unittest.TestCase):
    def test_old_solid_requires_a_witnessed_glyph_effect_and_two_clear_faces(self):
        category = "收藏纪念"
        clue, = vision.observed_clues("显示收藏纪念类藏品的轮廓。", {"phase":"public","card":1})
        layout = {"reference":[120,24],"region":[0,0,120,24],"grid":[1,5]}
        before = Image.new("RGB",(120,24),(12,12,12))
        for c in range(5):
            shade = (126,126,126) if c < 4 else (33,33,33)
            before.paste(shade,(c*24+1,1,c*24+23,23))
        # Col 3 is known art even though the board glyph reader has no label.
        before.paste((220,40,60),(56,8,64,16))
        old = [{"row":1,"col":c,"width":1,"height":1} for c in range(1,5)]
        known = {(1,m["col"]):m for m in old}
        frame = {"time":8,"phase":"board","marks":old,"clues":[],"boardLayout":layout,
                 "image":live.screenshot_uri(before.resize((480,96),Image.Resampling.NEAREST))}
        a = before.copy()
        a.paste((120,120,120),(97,1,119,23))
        a.paste((185,185,185),(103,7,113,17))
        b = a.copy()
        a.paste((159,159,159),(32,8,39,16))  # Only the later capture at col 2 is clear.
        b.paste((255,255,255),(73,1,95,23))  # Col 4 is clipped.
        for witnessed in (False,True):
            tracker = category_reveal.CategoryReveals()
            tracker.register(clue,10)
            positive = {"row":1,"col":5,"width":1,"height":1}
            if witnessed:
                positive["category"] = category
            stable = [*old,positive]
            board = {"boardLayout":layout,"boardStable":False,"stable":stable,
                     "rawMarks":[{**m,"detected_width":1,"detected_height":1} for m in stable]}
            with patch.object(live.ye_screen,"round_of",return_value=1):
                tracker.witness_named_card(clue,board,[frame],1,11.5)
            updates = tracker.scan(board,b,11.5,known,(a,10))
            self.assertEqual([pos for u in updates for pos in u[3]],[(1,1)] if witnessed else [])

    def test_public_card_uses_two_post_receipt_tiles_while_another_item_animates(self):
        names=("珠宝饰品","工业物资")
        game=live.LiveRound({"profile":{"board":{"grid":[1,4]}},"replay":{"settings":{"rows":1,"cols":4,"prefix":False},
            "catalog":[{"id":n,"category":n,"rarity":"A","width":1,"height":1,"value":500} for n in names]}},{})
        layout={"region":[0,0,96,24],"reference":[96,24],"grid":[1,4]}
        item={"row":1,"col":1,"category":names[0],"rarity":"A","width":1,"height":1}
        board={"boardStable":False,"boardLayout":layout,"stable":[item],"marks":[],
               "rawMarks":[{**item,"detected_width":1,"detected_height":1}],"warnings":[]}
        a=Image.new("RGB",(96,24),(12,12,12))
        a.paste((125,70,130),(1,1,23,23))
        a.paste((30,30,30),(25,1,47,23))
        a.paste((30,30,30),(49,1,71,23))
        a.paste((180,70,90),(73,1,95,23))
        b=a.copy()
        b.paste((53,53,53),(49,1,71,23))  # Both faces look dark; the local pixels changed.
        b.paste((250,110,120),(73,1,95,23))  # Animation elsewhere in the board.
        read={"phase":"public","phase_text":"公共线索","raw":self.text,"clues":[self.clue],"warnings":[]}
        with patch.object(live.ye_screen,"round_of",return_value=3):
            result=game.observe({**read,"readAt":10},{**read,"readAt":12},b,12,board,(a,10))
        rules=[c for c in result["clues"] if c.get("excluded_anchors")]
        self.assertEqual([c["excluded_anchors"] for c in rules],[[[1,2]]])
        self.assertFalse(any(c.get("value") is not None and c["kind"]=="all" for c in result["clues"]))
        self.assertIn("珠宝饰品",{i["category"] for i in solver.preview_cell(game.replay,0,1,3)["unresolved"]})

    def test_named_tactical_outline_closes_only_origins_after_acquisition(self):
        for text in ("显示战术装备类藏品的轮廓。","显示所有战术装备的轮廓"):
            with self.subTest(text=text):
                clue, = vision.observed_clues(text, {"phase":"auction","card":1})
                self.assertEqual((clue["selection"],category_reveal.outline_category(clue)),("all","战术装备"))
                layout = {"region":[0,0,96,24],"reference":[96,24],"grid":[1,4]}
                catalog = [{"id":f"{cat}-{w}","category":cat,"rarity":"B","width":w,"height":1,"value":500}
                           for cat in ("战术装备","收藏纪念") for w in (1,2)]
                game = live.LiveRound({"profile":{"board":layout},"replay":{"catalog":catalog,
                                      "settings":{"rows":1,"cols":4,"prefix":False}}},{})
                mark = {"row":1,"col":1,"width":2,"height":1}
                dash = {"row":1,"col":3,"outline":"dashed"}
                board = {"boardStable":True,"boardLayout":layout,"marks":[],"stable":[mark,dash],"warnings":[],
                         "rawMarks":[{**m,"detected_width":m.get("width",1),"detected_height":1} for m in (mark,dash)]}
                picture = Image.new("RGB",(96,24),(12,12,12))
                picture.paste((126,126,126),(1,1,47,23))
                picture.paste((210,95,80),(49,1,71,23))
                picture.paste((30,30,30),(73,1,95,23))
                read = {"phase":"auction","phase_text":"线索拍卖","clues":[clue],"raw":text,"warnings":[]}
                idle = {**read,"clues":[],"raw":""}
                game.observe(idle,read,picture,1,board)
                self.assertFalse(game.category_reveals.pending)
                game.observe(read,read,picture,2,board)
                result = game.observe(idle,idle,picture,3.1,board)
                bound, = [r for r in result["clues"] if "possible_anchors" in r]
                self.assertEqual((bound["possible_anchors"],bound["targets"]),([[1,1]],[]))
                def options(col):
                    found = solver.inspect_cell(game.replay,len(game.replay["frames"])-1,1,col,1)
                    return {i["category"] for i in found["proven"]}
                self.assertEqual(options(2),{"战术装备","收藏纪念"})
                self.assertEqual(options(3),{"收藏纪念"})
                self.assertEqual(options(4),{"收藏纪念"})
                self.assertIsNone(game.observe(idle,idle,picture,5,board))
                stronger, = vision.observed_clues("已揭示战术装备品类下全部藏品的品质与品类",clue["source"])
                game.category_reveals.register(stronger,6)
                self.assertFalse(game.category_reveals.pending["战术装备"]["shape_only"])

    def test_named_outline_card_accepts_each_game_and_catalog_spelling(self):
        for category, spellings in vision.ALIASES.items():
            for spelling in spellings:
                with self.subTest(category=category, spelling=spelling):
                    text = f"显示{spelling}类藏品的轮廓。"
                    clue, = vision.observed_clues(text, {"phase":"public","card":1})
                    self.assertEqual(clue["selection"], "all")
                    self.assertEqual(category_reveal.outline_category(clue), category)
                    self.assertEqual(category_reveal.outline_category({**clue,"selection":"specified"}), category)
                    partial, = vision.observed_clues(f"随机显示1件{spelling}类藏品的轮廓。",
                                                     {"phase":"purchase","card":2})
                    self.assertIsNone(category_reveal.outline_category(partial))

    def test_dim_coloured_tile_cannot_close_a_category_roster(self):
        layout = {"region":[0,0,48,24],"reference":[48,24],"grid":[1,2]}
        picture = Image.new("RGB",(48,24),(14,14,14))
        picture.paste((150,80,50),(1,1,23,23))
        # Dark artwork or a shaded blue tile still has bright interiors relative
        # to its gutters. A single known item does not prove the roster complete.
        picture.paste((22,32,48),(25,1,47,23))
        mark = {"row":1,"col":1,"category":"珠宝饰品","rarity":"S",
                "detected_width":1,"detected_height":1}
        board = {"boardLayout":layout, "rawMarks":[mark], "stable":[mark]}
        self.assertFalse(category_reveal.partition(picture,board,"珠宝饰品",True)[2])
        picture.paste((36,36,36),(25,1,47,23))
        self.assertTrue(category_reveal.partition(picture,board,"珠宝饰品",True)[2])
        tracker = category_reveal.CategoryReveals()
        tracker.register(self.clue,0)
        for at in (1.1,2.4,3.8):
            updates=tracker.scan({**board,"boardStable":True},picture,at,
                                 {(1,2):{"width":1,"height":1,"rarity":"A"}})
            self.assertFalse(updates)  # The known unidentified item at (1,2) is obscured.

    def setUp(self):
        self.text = "已揭示珠宝饰品品类下全部藏品的品质与品类信息。"
        self.clue, = vision.observed_clues(self.text, {"phase":"public","card":1})
        self.layout = {"region":[0,0,72,24], "reference":[72,24], "grid":[1,3]}
        self.blank = {"row":1,"col":1,"rarity":"Z","detected_width":1,"detected_height":1}
        self.board = {"boardLayout":self.layout,"boardStable":True,"marks":[],"warnings":[],
                      "rawMarks":[self.blank],"stable":[{"row":1,"col":1,"rarity":"Z"}]}
        self.picture = Image.new("RGB",(72,24),(255,0,255))
        self.picture.paste((225,65,55),(0,0,24,24))
        self.picture.paste((12,12,12),(48,0,72,24))
        self.picture.paste((28,28,28),(49,1,71,23))

    def test_explicit_full_reveal_uses_blank_and_recessed_nonmembers_without_a_positive(self):
        profile={"board":{"grid":[1,3]}}
        catalog=[{"id":n,"category":n,"rarity":"Z","width":1,"height":1,"value":1}
                 for n in ("珠宝饰品","收藏纪念")]
        game=live.LiveRound({"profile":profile,"replay":{"catalog":catalog,"settings":{"rows":1,"cols":3,"prefix":False}}},{})
        event={"phase":"public","phase_text":"公共线索","clues":[self.clue],"raw":self.text,"warnings":[]}
        game.observe(event,event,self.picture,1,self.board)
        idle={**event,"clues":[],"raw":""}
        game.observe(idle,idle,self.picture,2.1,self.board)
        game.observe(idle,idle,self.picture,3.7,self.board)
        frames=game.replay["frames"]
        clues=[c for f in frames for c in f["clues"] if c.get("excluded_anchors")]
        self.assertEqual({tuple(p) for c in clues for p in c["excluded_anchors"]},{(1,1),(1,3)})
        self.assertFalse(any(c.get("value")==0 for c in clues))
        self.assertTrue(all(c["source"]["card_text"]==self.text for c in clues))
        self.assertEqual(set(game.known_board),{(1,1)})
        def possible(column):
            found=solver.inspect_cell(game.replay,len(frames)-1,1,column,1)
            return {i["category"] for i in found["proven"]}
        self.assertEqual(possible(1),{"收藏纪念"})
        self.assertEqual(possible(2),{"收藏纪念","珠宝饰品"})
        self.assertEqual(possible(3),{"收藏纪念"})
        self.assertIsNone(game.observe(idle,idle,self.picture,6,self.board))

    def test_negative_requires_independent_stable_frames_and_stated_disclosure(self):
        tracker=category_reveal.CategoryReveals()
        tracker.register(self.clue,1)
        self.assertFalse(tracker.scan(self.board,self.picture,2))
        self.assertFalse(tracker.scan(self.board,self.picture,2))
        self.assertFalse(tracker.scan(self.board,self.picture,10))
        self.assertTrue(tracker.scan(self.board,self.picture,11.3))
        tracker=category_reveal.CategoryReveals()
        for card in ("随机显示4件藏品的品质和品类。","随机显示1件收藏纪念类藏品的轮廓。"):
            clue,=vision.observed_clues(card,{"phase":"public","card":1})
            tracker.register(clue)
        self.assertFalse(tracker.pending)

    def test_partial_random_positions_need_positive_visual_evidence_and_no_extra_changes(self):
        clue,=vision.observed_clues("随机显示4件藏品的品质和轮廓。",{"phase":"purchase","card":2})
        item={"row":1,"col":1,"width":2,"height":1,"rarity":"A"}
        old={(1,1):{"row":1,"col":1,"outline":"dashed"},
             (1,3):{"row":1,"col":3,"width":1,"height":1,"rarity":"A"}}
        changed=np.array([[True,True,False]])
        seen=purchase_delta.compare(old,[item,old[1,3]],changed,clue,recessed={(1,2)})
        self.assertEqual((seen["targets"],seen["partial"],seen["advertised_count"]),([[1,1]],True,4))
        self.assertNotIn("value",seen)
        for mask,recessed in ((changed,set()),(np.ones_like(changed),{(1,2)})):
            self.assertEqual(purchase_delta.compare(old,[item,old[1,3]],mask,clue,recessed=recessed)["status"],
                             "uncertain")

    def test_partial_event_can_promote_and_never_turns_advertised_slots_into_a_total(self):
        game=live.LiveRound({"profile":{"board":{"grid":[1,4]}},"replay":{"settings":{"rows":1,"cols":4,"prefix":False},
            "catalog":[{"id":n,"category":"工业物资","rarity":n,"width":1,"height":1,"value":100} for n in ("A","Z")]}},{})
        clue,=vision.observed_clues("随机显示4件藏品的品质。",{"phase":"purchase","card":2})
        read={"phase":"purchase","phase_text":"线索购买","clues":[clue],"raw":clue["text"],"warnings":[]}
        def receipt(n,at):
            marks=[{"row":1,"col":c,"rarity":"A"} for c in range(1,n+1)]
            change={"round":1,"before":[1,1.2],"after":[1.5,at],"status":"bound","partial":n<4,
                    "advertised_count":4,"marks":marks,"targets":[[1,c] for c in range(1,n+1)]}
            return game.observe(read,{**read,"purchaseEvidence":{"slot":2,"boardChange":change}},None,at)
        first=receipt(1,1.8)
        self.assertEqual(first["clues"][0]["live_status"],"已对应 1/4 处")
        self.assertEqual(game.known_board.keys(),{(1,1)})
        self.assertNotIn("value",first["clues"][0])
        self.assertIsNotNone(receipt(4,2.2))
        self.assertIsNone(receipt(1,2.8))
