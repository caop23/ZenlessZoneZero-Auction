import unittest

from auction import solver, valuation


def related(*cols):
    return {"kind":"reveal", "same_category":True, "where":{"categories":["收藏纪念","工业物资"]},
            "targets":[[1,c] for c in cols]}


class SameCategoryTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [{"id":key, "category":category, "rarity":rarity, "value":value, "width":1, "height":1}
                        for key,category,rarity,value in
                        [("red-c","收藏纪念","C",1000),("blue-c","工业物资","C",5),
                         ("red-a","收藏纪念","A",1),("blue-a","工业物资","A",100)]]
        self.replay = {"settings":{"rows":1,"cols":2,"prefix":False},
                       "catalog":self.catalog, "frames":[{"marks":[{"row":1,"col":1,"rarity":"C"},
                                                                   {"row":1,"col":2,"rarity":"A"}],
                                                        "clues":[related(1,2)]}]}

    def test_combinations_and_exact_bounds_keep_only_coherent_prices(self):
        result = solver.inspect_combinations(self.replay,0,[[1,1],[1,2]],seconds=2)
        self.assertTrue(result["complete"])
        self.assertEqual(sorted(c["board_value"] for c in result["combinations"]),[105,1001])
        bounds = solver.solve_frame(self.replay,0,1)
        self.assertEqual([bounds[end]["value"] for end in ("lower","upper")],[105,1001])
        self.replay["frames"][0]["clues"][0]["enabled"] = False
        bounds = solver.solve_frame(self.replay,0,1)
        self.assertEqual([bounds[end]["value"] for end in ("lower","upper")],[6,1100])

    def test_exact_search_equal_price_aliases_must_still_distinguish_category(self):
        for item in self.catalog:
            item["value"] = 100
        self.replay["frames"][0]["marks"][0]["item_id"] = "red-c"
        result = solver.inspect_cell(self.replay,0,1,2,1)
        self.assertEqual({item["id"] for item in result["proven"]},{"red-a"})
        result = solver.inspect_combinations(self.replay,0,[[1,1],[1,2]],seconds=1)
        self.assertEqual(len(result["combinations"]),1)

    def test_reference_cannot_mix_two_categories_as_fractional_targets(self):
        estimate = valuation.solve_frame(self.replay,0,2,proof=False)["estimate"]
        self.assertIn(estimate["value"],(105,1001))
        first_only = {"kind":"count","where":{"categories":["收藏纪念"]},"value":1}
        self.replay["frames"][0]["clues"].append(first_only)
        self.assertEqual(valuation.solve_frame(self.replay,0,2,proof=False)["estimate"]["status"],"INFEASIBLE")
        self.assertEqual(solver.solve_frame(self.replay,0,1)["lower"]["status"],"INFEASIBLE")
        first_only["value"] = 2
        self.assertEqual(valuation.solve_frame(self.replay,0,2,proof=False)["estimate"]["value"],1001)

    def test_preview_propagates_known_category_through_overlapping_groups(self):
        self.replay["settings"]["cols"] = 3
        self.replay["frames"][0]["clues"].append(related(2,3))
        self.replay["frames"].append({"marks":[{"row":1,"col":3,"category":"工业物资"}]})
        for index, choices in [(0,{"red-c","blue-c"}),(1,{"blue-c"})]:
            result = solver.preview_cell(self.replay,index,1,1)
            self.assertEqual({m["id"] for m in result["unresolved"]},choices)
        self.replay["frames"][1]["marks"].append({"row":1,"col":1,"category":"收藏纪念"})
        self.assertFalse(solver.preview_cell(self.replay,1,1,2)["unresolved"])
        self.assertEqual(valuation.solve_frame(self.replay,1,1,proof=False)["estimate"]["status"],"INFEASIBLE")

    def test_distinct_skill_rounds_single_items_same_turn_increment_and_foreign_character(self):
        def skill(turn, col, name="叶瞬光"):
            return {**related(col), "source":{"character":name,"skillRound":turn}}
        frame = self.replay["frames"][0]
        frame["clues"] = [skill(1,1),skill(2,2)]
        def outcomes():
            rows = solver.inspect_combinations(self.replay,0,[[1,1],[1,2]],seconds=1)
            self.assertTrue(rows["complete"])
            return sorted(row["board_value"] for row in rows["combinations"])
        self.assertEqual(outcomes(),[6,1100])
        self.assertIn(valuation.estimate(self.replay,0,1)["value"],[6,1100])
        frame["clues"].append({"kind":"count","where":{"categories":["工业物资"]},"value":2})
        self.assertEqual(valuation.estimate(self.replay,0,1)["status"],"INFEASIBLE")
        self.assertFalse(outcomes())
        frame["clues"].pop()
        frame["clues"][1] = skill(1,2)
        self.assertEqual(outcomes(),[105,1001])
        self.assertIn(valuation.estimate(self.replay,0,1)["value"],[105,1001])
        frame["clues"][1] = skill(2,2,name="其他角色")
        self.assertEqual(outcomes(),[6,105,1001,1100])

    def test_three_rounds_propagate_only_supported_distinct_assignments(self):
        self.replay["settings"]["cols"] = 3
        frame = self.replay["frames"][0]
        frame["clues"] = [{**related(i),"source":{"character":"叶瞬光","skillRound":i}} for i in (1,2,3)]
        first = frame["clues"][0]
        first["where"] = {"categories":["收藏纪念"]}
        frame["clues"][2]["where"]["categories"].append("珠宝饰品")
        self.catalog.append({**self.catalog[1],"id":"jewel","category":"珠宝饰品"})
        for col, category in ((1,"收藏纪念"),(2,"工业物资"),(3,"珠宝饰品")):
            preview = solver.preview_cell(self.replay,0,1,col)
            self.assertEqual({item["category"] for item in preview["unresolved"]},{category})
            proven = solver.inspect_cell(self.replay,0,1,col,1)
            self.assertEqual({item["category"] for item in proven["proven"]},{category})
        frame["clues"][2]["where"] = {"categories":["收藏纪念","工业物资"]}
        self.assertFalse(solver.preview_cell(self.replay,0,1,3)["unresolved"])
        self.assertEqual(valuation.estimate(self.replay,0,1)["status"],"INFEASIBLE")
        self.assertEqual(solver.solve_frame(self.replay,0,1)["upper"]["status"],"INFEASIBLE")
