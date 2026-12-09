import unittest

from auction import category_roster, live, solver


class RosterTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [dict(id=key,category=kind,width=2,height=1,rarity="S",value=price)
                        for key,kind,price in (("a","工业物资",30),("b","战术装备",10))]
        self.game = live.LiveRound({"profile":{}, "replay":{"catalog":self.catalog,
                                   "settings":{"rows":1,"cols":4},"complete":True}}, {})
        self.state = self.game.replay
        self.state["frames"].append({"id":"f1","phase":"board","time":2,"clues":[],
                                    "marks":[dict(row=1,col=c,width=2,height=1) for c in (1,3)]})
        self.action = {"frameId":"f1","category":"工业物资","targets":[[1,1]]}

    def test_manual_live_event_is_applied_once_and_interior_uses_confirmed_origins(self):
        self.game.confirm_category_positions(self.action,3)
        def ids(index,col):
            return {i["id"] for i in solver.preview_cell(self.state,index,1,col)["unresolved"]}
        self.assertEqual(ids(0,4),{"a","b"})
        self.assertEqual(ids(1,2),{"a"})
        self.assertEqual(ids(1,4),{"b"})
        with self.assertRaises(ValueError):
            self.game.confirm_category_positions(self.action,4)
        self.assertEqual(len(self.state["frames"]),2)

    def test_invalid_or_duplicate_origin_and_conflicting_zero_count(self):
        self.state["frames"][0]["marks"][0]["item_id"] = "a"
        for positions in ([], [[1,1],[1,1]], [[1,2]], [[1,5]]):
            with self.subTest(positions=positions), self.assertRaises(ValueError):
                category_roster.confirmed_clue(self.state,0,{**self.action,"targets":positions})
        self.assertEqual(self.state["frames"][0]["clues"],[])

    def test_background_picture_does_not_invalidate_the_displayed_board(self):
        self.state["frames"].append({"id":"verify","time":8,"phase":"board","clues":[],"marks":[],
                                     "analysisChanged":False})
        event = self.game.confirm_category_positions(self.action,8.1)
        self.assertEqual(event["clues"][0]["source"]["frameId"],"f1")
        self.assertGreaterEqual(event["time"],8)
        self.assertTrue(event["analysisChanged"])
        with self.assertRaises(ValueError):
            self.game.confirm_category_positions({**self.action,"category":"战术装备","targets":[[1,3]]},9)

    def test_historical_confirmation_preserves_a_later_verified_item(self):
        self.state["frames"].append({"id":"f2","time":7,"marks":[{"row":1,"col":3,"item_id":"a"}]})
        with self.assertRaises(ValueError):
            category_roster.confirmed_clue(self.state,0,self.action)
