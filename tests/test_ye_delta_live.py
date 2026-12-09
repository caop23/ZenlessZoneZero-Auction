import unittest
from unittest.mock import patch
from contextlib import ExitStack

import numpy as np

from auction import live, solver, ye_skill


class DeltaSessionTests(unittest.TestCase):
    def game(self, complete):
        catalog = [{"id":"badge","category":"收藏纪念","rarity":"A","width":1,"height":1,"value":100},
                   {"id":"box","category":"工业物资","rarity":"C","width":1,"height":1,"value":50}]
        game = live.LiveRound({"character":"ye_shunguang","profile":{},
                               "replay":{"settings":{"rows":1,"cols":2,"prefix":False},
                                         "catalog":catalog,"complete":complete}}, {})
        game.ye.observe_round(1)
        return game

    def commit(self, game, t):
        update = {"phase":"ability","phase_text":"技能","raw":"","clues":[],"warnings":[],
                  "ability":{"name":"品类揭示","rows":[]}}
        return game.observe(update,update,None,t)

    def test_one_changed_quality_and_an_incomplete_catalog(self):
        game = self.game(False)
        game.ye.record_delta(1,[(1,1,None,None,"A","")])
        first = self.commit(game,1.)
        row = first["yeSkill"]["rounds"][0]
        self.assertEqual(row["category"],"")
        self.assertEqual(row["evidence"]["catalogCategories"],["收藏纪念"])
        self.assertNotIn("width",first["marks"][0])
        self.assertTrue(first["clues"][0]["same_category"])
        game.ye.record_delta(1,[(1,1,None,None,"A","收藏纪念")])
        last = self.commit(game,2.)
        self.assertEqual(last["yeSkill"]["rounds"][0]["category"],"收藏纪念")
        self.assertEqual(first["yeSkill"]["rounds"][0]["category"],"")
        self.assertEqual([o["id"] for o in solver.inspect_cell(game.replay,1,1,1,1)["proven"]],["badge"])

    def test_two_shapes_can_resolve_with_an_exhaustive_catalog(self):
        game = self.game(True)
        game.ye.record_delta(1,[(1,1,1,1,"A",""),(1,2,1,1,"","")])
        frame = self.commit(game,2.)
        row = frame["yeSkill"]["rounds"][0]
        self.assertEqual((row["category"],row["source"]),("收藏纪念","board_delta"))
        self.assertEqual(frame["clues"][0]["targets"],[[1,1],[1,2]])
        self.assertEqual([o["id"] for o in solver.inspect_cell(game.replay,0,1,2,1)["proven"]],["badge"])

    def test_skill_window_and_changed_positions_remain_in_their_original_frame(self):
        game = self.game(False)
        window = {"method":"opening_delta","beforeTime":1.0,"afterTime":1.5,
                  "anchors":[dict(row=1,col=1,fields=["rarity"])]}
        game.ye.record_delta(1,[(1,1,None,None,"A","")],window)
        first = self.commit(game,1.5)
        game.ye.record_delta(1,[(1,1,1,1,"A","收藏纪念")],
                             {**window,"afterTime":1.8,"anchors":[dict(row=1,col=1,fields=["category","outline"])]})
        second = self.commit(game,1.8)
        self.assertEqual(first["clues"][0]["source"]["association"],window)
        association = second["clues"][0]["source"]["association"]
        self.assertEqual(association["afterTime"],1.8)
        self.assertEqual(association["anchors"],[dict(row=1,col=1,fields=["category","outline","rarity"])])

    def test_later_category_without_new_targets_revalues_its_own_frame(self):
        game=self.game(False)
        game.ye.observe_round(2)
        previous=self.commit(game,2.)
        game.ye.confirm(2,"工业物资","announcement",3.004)
        with patch.object(live.valuation,"solve_frame",wraps=live.valuation.solve_frame) as solve:
            frame=self.commit(game,3.004)
        self.assertEqual(frame["clues"],[])
        self.assertEqual(frame["yeSkill"]["rounds"][1]["time"],frame["time"])
        self.assertEqual(previous["yeSkill"]["rounds"][1]["category"],"")
        solve.assert_called_once()
        self.assertIs(game.results[1],game.latest)

    def test_earlier_visible_category_can_identify_a_new_shape(self):
        game = self.game(False)
        game.known_board[1,1] = {"row":1,"col":1,"category":"工业物资","outline":"dashed"}
        game.replay["frames"].append({"marks":[dict(game.known_board[1,1])],"clues":[]})
        game.ye.record_delta(1,[(1,1,1,1,"","")])
        frame = self.commit(game,1.)
        self.assertEqual(frame["yeSkill"]["rounds"][0]["category"],"工业物资")

    def test_manual_category_rechecks_prior_boards_at_submission_time(self):
        game = self.game(False)
        mark = {"row":1,"col":1,"width":1,"height":1,"category":"收藏纪念"}
        game.known_board[1,1] = mark
        layout = {"grid":[1,2],"reference":[200,100],"region":[0,0,200,100]}
        frames = game.replay["frames"]
        for t in (1.,3.,4.):
            frames.append({"time":t,"marks":[mark] if t==1 else [],"clues":[],"phase":"public",
                           "yeSkill":game.ye.snapshot(),"boardLayout":layout,"image":str(t) if t>1 else ""})
        before = solver.inspect_cell(game.replay,2,1,2,1)
        self.assertIn("badge",{item["id"] for item in before["proven"]})
        game.manual_ye({"skillRound":1,"category":"收藏纪念"},5)
        packet = {"phase":"ability","phase_text":"手动补录","raw":"","warnings":[],
                  "ability":{"rows":[]},"clues":[],"manualSkillRound":1}
        with ExitStack() as stack:
            stack.enter_context(patch.object(ye_skill.vision,"decode_image"))
            stack.enter_context(patch.object(ye_skill.vision,"phase_crop"))
            stack.enter_context(patch.object(ye_skill.ye_screen,"round_of",return_value=1))
            stack.enter_context(patch.object(ye_skill.vision,"pictured_phase",return_value="public"))
            stack.enter_context(patch.object(ye_skill,"_skill_surface",return_value=(None,np.array([[False,True]]))))
            frame = game.observe(packet,packet,None,5)
            rule = frame["clues"][0]
            self.assertEqual(rule["possible_anchors"],[[1,1]])
            self.assertEqual(rule["source"]["boardTimes"],[3.,4.])
            self.assertTrue(frame["analysisChanged"])
            self.assertEqual(frame["yeSkill"]["rounds"][0]["board_status"],"complete")
            # A single clear picture or a repeated copy cannot certify an exclusion.
            for older in ([frames[0],frames[1]], [frames[0],frames[1],dict(frames[2],image="3.0")]):
                self.assertIsNone(ye_skill.manual_board_rule(older,1,"收藏纪念",game.known_board,{},{}))
            public = [dict(f,yeSkill={}) for f in frames[:3]]
            self.assertEqual(ye_skill.manual_board_rule(public,1,"收藏纪念",game.known_board,{},{})["possible_anchors"],[[1,1]])
            self.assertIsNone(ye_skill.manual_board_rule(public,2,"收藏纪念",game.known_board,{},{}))
        self.assertEqual(frames[2]["yeSkill"]["rounds"][0]["category"],"")
        after = solver.inspect_cell(game.replay,3,1,2,1)
        self.assertNotIn("badge",{item["id"] for item in after["proven"]+after["unresolved"]})
        self.assertEqual([x["id"] for x in solver.inspect_cell(game.replay,3,1,1,1)["proven"]],["badge"])
