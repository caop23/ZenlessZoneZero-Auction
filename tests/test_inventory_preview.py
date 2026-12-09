import unittest

from auction import solver


class InventoryPreviewTest(unittest.TestCase):
    def setUp(self):
        self.replay = {
            "catalog":[dict(id=key,category=cat,value=price,rarity="S",width=w,height=1)
                       for key,cat,price,w in [
                           ("c4","收藏纪念",4,1), ("c7","收藏纪念",7,1), ("c9","收藏纪念",9,1),
                           ("c14","收藏纪念",14,2),("i7","工业物资",7,1)]],
            "settings":{"rows":1,"cols":6,"prefix":False},
            "frames":[{"marks":[{"row":1,"col":1,"category":"收藏纪念"}],"clues":[]}]
        }

    def ids(self, col, index=0):
        result=solver.preview_cell(self.replay,index,1,col)
        ids={item["id"] for item in result["unresolved"]}
        self.assertEqual(result["local_excluded_count"],5-len(ids))
        return ids

    def clue(self, kind, number):
        return {"kind":kind,"value":number,"where":{"categories":["收藏纪念"]}}

    def test_last_count_applies_to_origins_not_covered_cells(self):
        self.replay["frames"][0]["clues"]=[self.clue("count",1)]
        self.assertIn("c14",self.ids(1))
        self.assertEqual(self.ids(2),{"c14","i7"})
        self.assertEqual(self.ids(3),{"i7"})
        self.replay["frames"][0]["clues"][0]["enabled"]=False
        self.assertIn("c7",self.ids(3))

    def test_scoped_value_and_unmakeable_remainder(self):
        self.replay["frames"][0]["clues"]=[self.clue("value",14)]
        # Selecting price 4 or 9 would leave 10 or 5. Neither can be made up.
        self.assertEqual(self.ids(1),{"c7","c14"})
        self.assertEqual(self.ids(3),{"c7","i7"})
        self.replay["frames"].append({"marks":[{"row":1,"col":1,"item_id":"c7"}]})
        self.assertEqual(self.ids(1,1),{"c7"})
        self.assertEqual(self.ids(3,1),{"c7","i7"})

    def test_cell_budget_and_related_group_propagate_to_fixed_point(self):
        self.replay["frames"][0]={"marks":[{"row":1,"col":1,"item_id":"c4"},
                                           {"row":1,"col":3}],"clues":[
            self.clue("cells",2),
            {"kind":"reveal","same_category":True,"targets":[[1,3],[1,5]],"where":{}}]}
        # Both untyped objects might tentatively be memorabilia. Force one to
        # industrial, then ensure the other's whole domain follows the link.
        self.replay["frames"][0]["marks"][1]["category"]="工业物资"
        self.assertEqual(self.ids(5),{"i7"})
        self.assertNotIn("c14",self.ids(4))

    def test_unscoped_zero_ignores_prices_of_zero_value(self):
        self.replay["catalog"][0]["value"]=0
        self.replay["frames"][0]["clues"]=[{"kind":"value","value":0}]
        self.assertEqual(self.ids(1),{"c4"})
        self.assertEqual(self.ids(4),{"c4"})

    def test_grade_area_exhausted_by_two_outlines_and_remaining_budget(self):
        def item(key,grade,w,h):
            return dict(id=key,rarity=grade,category="工业物资",value=100,width=w,height=h)
        replay={"settings":{"rows":2,"cols":5,"prefix":False},
                "catalog":[item("a4","A",2,2),item("a2","A",1,2),item("a1","A",1,1),item("b1","B",1,1)],
                "frames":[{"clues":[{"kind":"cells","where":{"rarities":["A"]},"value":6}],
                           "marks":[{"row":1,"col":1,"width":2,"height":2,"rarity":"A"},
                                    {"row":1,"col":3,"rarity":"A","outline":"dashed"}]},
                          {"marks":[{"row":1,"col":3,"width":1,"height":2,"rarity":"A"}]}]}
        def candidates(index,row,col):
            return {v["id"] for v in solver.preview_cell(replay,index,row,col)["unresolved"]}
        self.assertIn("a1",candidates(0,1,5))
        self.assertEqual(candidates(1,1,5),{"b1"})
        self.assertEqual(candidates(1,2,2),{"a4"})
        self.assertEqual(candidates(1,2,3),{"a2"})
        replay["frames"]=[{"clues":[{"kind":"cells","where":{"rarities":["A"]},"value":0}]}]
        self.assertEqual(candidates(0,1,2),{"b1"})

    def test_grade_negative_applies_to_preview_and_whole_board_witness(self):
        self.replay["catalog"][0]["rarity"]="Z"
        self.replay["frames"][0]["clues"]=[{"kind":"reveal","where":{"rarities":["Z"]},"excluded_anchors":[[1,1]]}]
        self.assertNotIn("c4",self.ids(1))
        self.assertIn("c4",self.ids(2))
        result=solver.inspect_cell(self.replay,0,1,1,2)
        self.assertNotIn("c4",{v["id"] for v in result["proven"]+result["unresolved"]})
        self.assertIn("c7",{v["id"] for v in result["proven"]})

    def test_positive_counts_prove_maximum_only_within_covered_scope(self):
        self.replay["catalog"][0]["rarity"]="Z"
        self.replay["catalog"][-1]["rarity"]="Z"
        clue={"kind":"extreme","metric":"rarity","targets":[[1,1]]}
        count={"kind":"count","value":1,"where":{"rarities":["Z"]}}
        self.replay["frames"][0]["clues"]=[clue,count]
        self.assertEqual(self.ids(1),{"c4"})
        clue["where"]={"categories":["收藏纪念"]}
        self.assertIn("c7",self.ids(1))
        count["where"]["categories"]=["收藏纪念"]
        self.assertEqual(self.ids(1),{"c4"})
