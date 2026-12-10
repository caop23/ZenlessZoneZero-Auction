import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from auction import live, solver, valuation, vision
from auction.ye_skill import PostSkillOutlines, SavedSkillReview, YeSkill, skill_roster


class YeSkillTests(unittest.TestCase):
    def test_skill_pair_counts_unchanged_members_and_requires_both_screens(self):
        image = Image.new("RGB",(128,96),(20,20,20))
        draw = ImageDraw.Draw(image)
        for col in range(4):
            draw.rectangle((24*col+2,2,24*col+21,21),fill=(48,48,48))
        draw.rectangle((2,2,21,21),fill="purple")
        draw.rectangle((26,2,45,21),fill="gold")
        profile={"reference":[128,96],"board":{"grid":[1,4],"region":[0,0,96,24]}}
        changed={(1,1):dict(width=1,height=1,category="日用服饰",rarity="A")}
        previous={(1,2):dict(width=1,height=1,category="日用服饰",rarity="S")}
        self.assertEqual(skill_roster((image,image.copy()),profile,"日用服饰",changed,previous),[(1,1),(1,2)])
        obscured=image.copy()
        ImageDraw.Draw(obscured).rectangle((50,2,69,21),fill="purple")
        for pair in ((image,obscured),(obscured,image)):
            self.assertIsNone(skill_roster(pair,profile,"日用服饰",changed,previous))

    def test_dashed_exclusion_for_each_category_and_turn_without_whole_board_stability(self):
        image,board,_ = self.fixture()
        profile = {"board":board["boardLayout"],"reference":[128,96]}
        for turn in (1,2,3):
            for category in vision.ALIASES:
                with self.subTest(turn=turn,category=category):
                    reader = PostSkillOutlines()
                    row = {"status":"confirmed","skillRound":turn,"category":category,"time":10,
                           "evidence":{"anchors":[[1,2]]}}
                    frame = {"phase":"board","yeSkill":{"active":True,"rounds":[row]},
                             "marks":[{"row":1,"col":i,"outline":"dashed"} for i in (1,2,3)]}
                    with patch("auction.ye_skill.ye_screen.round_of",return_value=turn), \
                         patch("auction.ye_skill.vision.pictured_phase",return_value="purchase"), \
                         patch("auction.ye_skill.dashed_at",side_effect=lambda im,layout,pos:pos[1]!=3):
                        observe = lambda at,token:reader.observe({**frame,"time":at,"image":token},profile,image)
                        self.assertFalse(observe(9,"early"))
                        self.assertFalse(observe(11,"first"))
                        self.assertFalse(observe(12,"first"))
                        rules = observe(13,"second")
                        self.assertEqual([r["excluded_anchors"] for r in rules],[[[1,1]]])
                        self.assertEqual(rules[0]["where"]["categories"],[category])
                        self.assertFalse(observe(14,"third"))

    def test_pair_accounts_for_a_dashed_anchor_without_assuming_its_size(self):
        image,board,_=self.fixture()
        profile={"board":board["boardLayout"],"reference":[128,96]}
        image=image.resize((128,96))
        profile["board"]={**profile["board"],"reference":[128,96],"region":[0,0,128,96]}
        category="日用服饰"
        known={(1,1):{"category":category,"width":1,"height":1,"rarity":"A"},
               (1,2):{"outline":"dashed","rarity":"S"},
               (1,3):{"width":1,"height":1,"category":"工业物资"},
               (1,4):{"width":1,"height":1,"category":"工业物资"}}
        for reads,expected in (([True,True],[(1,1)]),([True,False],None),([False],None)):
            with patch("auction.ye_skill.dashed_at",side_effect=reads):
                self.assertEqual(skill_roster((image,image.copy()),profile,category,{(1,1):known[1,1]},known),expected)

    def test_saved_capture_requires_current_turn_photos_and_complete_roster(self):
        reader = SavedSkillReview()
        image,board,_ = self.fixture()
        profile = {"board":board["boardLayout"],"reference":[128,96]}
        category = "日用服饰"
        row = {"status":"confirmed","skillRound":2,"time":2,"category":category}
        src = {"phase":"ability","character":"叶瞬光","skillRound":2,"association":{"anchors":[[1,1]]}}
        clue = {"enabled":True,"same_category":True,"targets":[[1,1]],"where":{"categories":[category]},"source":src}
        frame = {"time":3,"phase":"ability","image":"first","yeSkill":{"active":True,"currentRound":2,"rounds":[row]},
                 "marks":[dict(row=1,col=1,width=1,height=1,rarity="S",category=category)],"clues":[clue]}
        with patch("auction.ye_skill.vision.decode_image",return_value=image), \
             patch("auction.ye_skill.vision.pictured_phase",return_value="purchase"), \
             patch("auction.ye_skill.ye_screen.round_of",return_value=2), \
             patch("auction.ye_skill.skill_roster",side_effect=[None,[(1,1)]]) as roster:
            self.assertFalse(reader.observe(frame,profile))
            self.assertFalse(reader.observe({**frame,"time":4},profile))
            self.assertFalse(reader.observe({**frame,"time":5,"image":"second"},profile))
            rule, = reader.observe({**frame,"time":6,"image":"third"},profile)
            self.assertEqual(rule["possible_anchors"],[[1,1]])
            self.assertEqual(rule["source"]["boardTimes"],[5,6])
            self.assertFalse(reader.observe({**frame,"time":7,"image":"fourth"},profile))
            self.assertEqual(roster.call_count,2)
            self.assertNotIn("possible_anchors",clue)

    def test_later_complete_evidence_can_upgrade_same_delta_only_once(self):
        skill = YeSkill(True)
        skill.observe_round(2)
        items = [(1,1,2,1,"S","日用服饰")]
        assoc = {"beforeTime":2,"afterTime":4,"anchors":[{"row":1,"col":1,"fields":["category"]}]}
        self.assertTrue(skill.record_delta(2,items,assoc))
        proved = {**assoc,"rosterCategory":"日用服饰","possibleOrigins":[[1,1]]}
        self.assertTrue(skill.record_delta(2,items,proved))
        self.assertFalse(skill.record_delta(2,items,proved))

    def test_three_distinct_choices_without_guessing_or_cross_match_state(self):
        skill = YeSkill()
        skill.observe_round(2)
        self.assertFalse(skill.snapshot()["active"])
        self.assertTrue(skill.activate("hud"))
        self.assertEqual([r["status"] for r in skill.snapshot()["rounds"]],["missing","missing","upcoming"])
        self.assertTrue(skill.confirm(2,"音像文件","announcement",26))
        self.assertFalse(skill.confirm(2,"音像文件","announcement",28))
        with self.assertRaises(ValueError):
            skill.confirm(1,"珠宝饰品","public",29)
        with self.assertRaises(ValueError):
            skill.confirm(1,"音像文件","manual",30)
        with self.assertRaises(ValueError):
            skill.confirm(2,"工业物资","record",31)
        with self.assertRaises(ValueError):
            skill.confirm(3,"战术装备","manual",32)
        self.assertTrue(skill.confirm(1,"收藏纪念","manual",33))
        self.assertTrue(skill.observe_round(4))
        self.assertEqual(skill.snapshot()["rounds"][2]["status"],"missing")
        self.assertEqual(skill.snapshot()["rounds"][2]["category"],"")
        self.assertEqual(YeSkill(True).snapshot()["rounds"][0]["status"],"upcoming")

    @staticmethod
    def fixture():
        image = Image.new("RGB",(96,24),(20,20,20))
        draw = ImageDraw.Draw(image)
        for c in range(4):
            draw.rectangle((c*24+2,2,c*24+21,21),fill=(48,48,48))
        draw.rectangle((1,1,21,22),fill="purple")
        draw.rectangle((25,1,46,22),fill="gold")
        draw.rectangle((49,1,70,22),fill="red")
        marks = [{"row":1,"col":1,"outline":"dashed","rarity":"A"},
                 {"row":1,"col":2,"width":1,"height":1,"rarity":"S"},
                 {"row":1,"col":3,"width":1,"height":1,"rarity":"Z","category":"工业物资"}]
        board={"boardLayout":{"reference":[96,24],"region":[0,0,96,24],"grid":[1,4]},
               "boardStable":True,"stable":marks,"rawMarks":marks}
        known={(m["row"],m["col"]):m for m in marks}
        return image,board,known

    def test_confirmed_effect_gives_negative_at_dashed_and_only_possible_members_at_solid(self):
        image,board,known = self.fixture()
        skill=YeSkill(True)
        skill.observe_round(1)
        self.assertEqual(skill.scan(board,image,3,known),({},[]))
        skill.confirm(1,"收藏纪念","manual",8)
        self.assertEqual(skill.scan(board,image,7,known),({},[]))  # Late input cannot rewrite earlier frames.
        self.assertEqual(skill.scan(board,image,8,known),({},[]))
        exclusions,rules=skill.scan(board,image,9.2,known)
        self.assertEqual(exclusions,{(1,1):{"收藏纪念"}})
        self.assertEqual(rules[0]["possible_anchors"],[[1,2]])
        self.assertEqual(rules[0]["targets"],[])
        self.assertTrue(skill.accept(rules[0]))
        self.assertFalse(skill.accept(rules[0]))
        self.assertEqual(skill.scan(board,image,11,known),({},[]))
        self.assertEqual(skill.snapshot()["rounds"][0]["board_status"],"complete")

    def test_late_category_uses_board_after_witnessed_skill_in_round_two_and_three(self):
        for turn in (2,3):
            with self.subTest(turn=turn):
                image,board,known=self.fixture()
                skill=YeSkill(True)
                skill.observe_round(turn)
                skill.record_delta(turn,[(1,2,1,1,"S","")])
                skill.scan(board,image,4,known)
                skill.scan(board,image,5.2,known)
                skill.confirm(turn,"收藏纪念","record",7)
                new={"row":1,"col":4,"width":1,"height":1,"rarity":"Z"}
                image.paste("red",(73,1,94,22))
                board["rawMarks"].append(new)
                known[1,4]=new
                _,rules=skill.scan(board,image,8,known)
                self.assertIn([1,2],rules[0]["possible_anchors"])
                self.assertNotIn([1,4],rules[0]["possible_anchors"])

    def test_foreign_object_missing_from_reader_and_conflicting_identity(self):
        image,board,known=self.fixture()
        skill=YeSkill(True)
        skill.observe_round(1)
        skill.confirm(1,"收藏纪念","record",3)
        image.paste("blue",(73,1,94,22))  # A visible tile was missed by the reader.
        skill.scan(board,image,4,known)
        neg,rules=skill.scan(board,image,6,known)
        self.assertEqual(neg,{(1,1):{"收藏纪念"}})
        self.assertFalse(rules)
        known[1,1]=dict(known[1,1],category="收藏纪念")
        self.assertEqual(skill.scan(board,image,8,known),({},[]))

    def test_geometry_timer_starts_before_mark_is_accepted(self):
        image,board,known = self.fixture()
        skill = YeSkill(True)
        skill.observe_round(1)
        skill.confirm(1,"收藏纪念","manual",1)
        self.assertEqual(skill.scan(board,image,2,{}),({},[]))
        _, early = skill.scan(board,image,3.1,{})
        self.assertEqual(early[0]["excluded_anchors"],[[1,1],[1,4]])
        self.assertEqual(early[0]["targets"],[])  # Exclusions do not create occupied anchors.
        self.assertTrue(skill.accept(early[0]))
        self.assertNotIn(1,skill.complete)
        _, rules = skill.scan(board,image,3.2,known)
        self.assertEqual(rules[0]["possible_anchors"],[[1,2]])

    def test_only_unclipped_neutral_panel_lacks_quality(self):
        image,board,known = self.fixture()
        shape = board["stable"][1]
        shape.pop("rarity")
        # Deliberately cover the full calibrated face including the rim.
        image.paste((235,235,235),(24,0,48,24))
        def check(frame):
            skill = YeSkill(True)
            skill.observe_round(1)
            skill.confirm(1,"收藏纪念","manual",1)
            skill.scan(board,frame,2,known)
            return skill.scan(board,frame,3.2,known)
        negatives,rules = check(image)
        self.assertIn("收藏纪念",negatives[1,2])
        self.assertNotIn([1,2],rules[0]["possible_anchors"])
        clipped = image.copy()
        clipped.paste("white",(24,0,48,24))
        self.assertIn([1,2],check(clipped)[1][0]["possible_anchors"])
        illustrated = image.copy()
        ImageDraw.Draw(illustrated).ellipse((28,4,44,20),fill="gold")
        self.assertIn([1,2],check(illustrated)[1][0]["possible_anchors"])
        known[1,2] = {**shape,"rarity":"A"}
        self.assertIn([1,2],check(image)[1][0]["possible_anchors"])

    @unittest.skipUnless(os.getenv("AUCTION_YE_BOARD_FRAMES") and os.getenv("AUCTION_DASHED_DRAFT"),
                         "optional recorded second-round apparel reveal")
    def test_neutral_apparel_exclusions_on_recorded_second_round(self):
        path = Path(os.environ["AUCTION_YE_BOARD_FRAMES"])
        cfg = json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        game = live.LiveRound(cfg,{})
        skill = YeSkill(True)
        skill.observe_round(2)
        skill.confirm(2,"日用服饰","manual",77)
        for t in (79,81):
            first,second = [Image.open(path/f"{n:.1f}.png").convert("RGB") for n in (t-1,t)]
            board = game.board_reader.pair(first,second,"purchase")
            known = {(m["row"],m["col"]):m for m in board["stable"]}
            negatives,rules = skill.scan(board,second,t,known)
        self.assertEqual(set(negatives),{(5,12),(7,7),(7,12),(8,2)})
        # The two large nearly-clipped panels and the illustrated gold object
        # remain possible, together with the four colored T-shirts.
        self.assertEqual(rules[0]["possible_anchors"],[[1,1],[1,5],[4,1],[4,8],[4,11],[5,7],[6,4]])

    def test_preview_exact_joint_and_estimate_preserve_ambiguous_solid(self):
        catalog=[{"id":name,"rarity":"A","category":category,"value":value,"width":width,"height":1}
                 for name,category,value,width in [("one","收藏纪念",500,1),("two","收藏纪念",1000,2),
                                                   ("alternative","工业物资",1,1)]]
        replay={"catalog":catalog,"settings":{"rows":1,"cols":4,"prefix":False},
                "frames":[{"marks":[{"row":1,"col":1},{"row":1,"col":3}]},
                          {"clues":[{"kind":"reveal","where":{"categories":["收藏纪念"]},"possible_anchors":[[1,1]]}]}]}
        def ids(index,col):
            return {item["id"] for item in solver.preview_cell(replay,index,1,col)["unresolved"]}
        self.assertEqual(ids(1,1),{"one","two","alternative"})
        self.assertIn("two",ids(1,2))  # Cover from R1C1 remains possible.
        self.assertIn("one",ids(0,3))
        self.assertEqual(ids(1,3),{"alternative"})
        self.assertEqual({m["id"] for m in solver.inspect_cell(replay,1,1,4,1)["proven"]},{"alternative"})
        combos=solver.inspect_combinations(replay,1,[[1,1],[1,3]])
        self.assertTrue(combos["combinations"])
        bounds=solver.solve_frame(replay,1,1)
        self.assertEqual(bounds["upper"]["value"],1002)
        impossible={"kind":"count","where":{"categories":["收藏纪念"]},"value":2}
        replay["frames"].append({"clues":[impossible]})
        self.assertEqual(valuation.solve_frame(replay,2,1,proof=False)["estimate"]["status"],"INFEASIBLE")
        self.assertEqual(solver.solve_frame(replay,2,1)["lower"]["status"],"INFEASIBLE")
        impossible["value"]=0  # No candidate origin is itself forced to be in the category.
        self.assertEqual(solver.solve_frame(replay,2,1)["upper"]["value"],4)
        self.assertIsNotNone(valuation.solve_frame(replay,2,1,proof=False)["estimate"]["value"])
        replay["frames"][1]["clues"][0]["possible_anchors"] = []
        self.assertEqual(ids(1,1),{"alternative"})

    @unittest.skipUnless(os.getenv("AUCTION_DASHED_DRAFT"),"optional real dashed/solid board")
    def test_three_separate_real_images_after_explicit_category_entry(self):
        data=json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        game=live.LiveRound(data,{})
        frames=data["replay"]["frames"]
        images={i:vision.decode_image(frames[i]["image"]) for i in (2,3,4,5)}
        # These stored screenshots show a public jewelry card. Enter a skill
        # category separately for this test; the public text cannot select it.
        skill=YeSkill(True)
        skill.observe_round(1)
        skill.confirm(1,"收藏纪念","manual",frames[2]["time"])
        board=game.board_reader.pair(images[2],images[3],"public")
        known={(m["row"],m["col"]):m for m in board["stable"]}
        self.assertEqual(skill.scan(board,images[3],frames[3]["time"],known),({},[]))
        board=game.board_reader.pair(images[4],images[5],"public")
        neg,rules=skill.scan(board,images[5],frames[5]["time"],known)
        self.assertEqual(rules[0]["where"],{"categories":["收藏纪念"]})
        self.assertIn([3,6],rules[0]["possible_anchors"])  # Solid red with no observed category.
        self.assertNotIn([1,1],rules[0]["possible_anchors"])  # The purple dashed jewelry item.
        self.assertNotIn((1,1),neg)  # Existing positive jewelry identity already settles this one.
