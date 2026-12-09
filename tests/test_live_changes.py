import unittest
from unittest.mock import patch

from auction import live, live_board


def scan(*clues):
    return {"phase":"purchase","phase_text":"线索购买","clues":list(clues),"warnings":[],"raw":""}


def board(marks=(), stable=None):
    return {"boardLayout":{},"marks":list(marks),"stable":list(marks if stable is None else stable),"warnings":[]}


def count(value):
    return {"kind":"count","value":value,"source":{"phase":"purchase","card":1}}


class LiveChangeTests(unittest.TestCase):
    def setUp(self):
        self.item = {"id":"a","width":1,"height":1,"category":"战术装备","rarity":"S","value":100}
        other = {**self.item,"id":"b","category":"工业物资","value":50}
        self.game = live.LiveRound({"profile":{},"replay":{"catalog":[self.item,other],
                        "settings":{"rows":1,"cols":3,"prefix":False}}}, {})
        self.mark = {"row":1,"col":1,"width":1,"height":1,"rarity":"S"}

    def test_card_and_new_mark_are_valued_together_then_evidence_alone_is_free(self):
        with patch.object(live.valuation,"solve_frame",wraps=live.valuation.solve_frame) as solve:
            empty = scan()
            first = self.game.observe(empty,empty,None,1,board())
            self.assertFalse(first["analysisChanged"])
            missed = self.game.observe(empty,scan(count(2)),None,2,board([self.mark],[]))
            self.assertFalse(missed["analysisChanged"])
            solve.assert_not_called()
            accepted = self.game.observe(scan(count(2)),scan(count(2)),None,3,board([self.mark]))
            self.assertTrue(accepted["analysisChanged"])
            self.assertEqual(accepted["marks"],[self.mark])
            self.assertTrue(accepted["clues"][0]["enabled"])
            self.assertIsNone(self.game.observe(scan(count(2)),scan(count(2)),None,4,board([self.mark])))
            jitter = self.game.observe(empty,empty,None,5,board())
            self.assertFalse(jitter["analysisChanged"])
            banner = {**empty,"phase":"ability","ability":{"name":"品类揭示","rows":[]}}
            self.assertFalse(self.game.observe(banner,banner,None,6)["analysisChanged"])
            solve.assert_called_once()
            self.assertEqual(list(self.game.results),[2])

    def test_wrong_number_does_not_hide_sound_mark_from_same_capture(self):
        result = self.game.observe(scan(count(99)),scan(count(99)),None,1,board([self.mark]))
        self.assertTrue(result["analysisChanged"])
        self.assertFalse(result["clues"][0]["enabled"])
        self.assertEqual(result["marks"],[self.mark])
        self.assertEqual(result["boardSuggestions"],[])
        self.assertEqual(self.game.known_board[1,1],self.mark)
        self.assertIsNotNone(self.game.latest["estimate"].get("value"))

    def test_redundant_exclusions_under_roster_do_not_trigger_either_solver(self):
        empty = scan()
        self.game.observe(empty,empty,None,1,board([self.mark]))
        self.game.ye.activate("manual")
        self.game.ye.observe_round(2)
        self.game.ye.confirm(2,"工业物资","manual",2)
        common = {"kind":"reveal","targets":[],"where":{"categories":["工业物资"]},
                  "source":{"character":"叶瞬光","phase":"ability","skillRound":2}}
        with patch.object(self.game.ye,"scan",return_value=({},[{**common,"possible_anchors":[[1,1]]}])):
            full = self.game.observe(empty,empty,None,2,board([self.mark]))
            self.assertTrue(full["analysisChanged"])
        for positions in ([[1,3]],[[1,2],[1,3]],[[1,3],[1,2]]):
            with patch.object(self.game.ye,"scan",return_value=({},[{**common,"excluded_anchors":positions}])), \
                 patch.object(live_board,"consistent",side_effect=AssertionError("重复全盘核验")), \
                 patch.object(live.valuation,"solve_frame",side_effect=AssertionError("重复估价")):
                only_evidence = self.game.observe(empty,empty,None,3,board([self.mark]))
            self.assertFalse(only_evidence["analysisChanged"])
        self.assertEqual(len(self.game.results),2)

    def test_only_new_origins_in_a_later_batch_need_another_valuation(self):
        self.game.ye.activate("manual")
        self.game.ye.observe_round(2)
        self.game.ye.confirm(2,"工业物资","manual",1)
        empty = scan()
        common = {"kind":"reveal","targets":[],"where":{"categories":["工业物资"]},
                  "source":{"character":"叶瞬光","phase":"ability","skillRound":2}}
        with patch.object(live.valuation,"solve_frame",wraps=live.valuation.solve_frame) as solve:
            for t,(positions,expected) in enumerate([([[1,2]],True),([[1,3],[1,2]],True),([[1,3]],False)],1):
                with patch.object(self.game.ye,"scan",return_value=({},[{**common,"excluded_anchors":positions}])):
                    frame = self.game.observe(empty,empty,None,t,board([self.mark]))
                    self.assertEqual(frame["analysisChanged"],expected)
            self.assertEqual(solve.call_count,2)
