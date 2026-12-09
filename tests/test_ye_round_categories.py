import unittest

from auction import solver, valuation


class YeRoundCategoriesTest(unittest.TestCase):
    def setUp(self):
        self.names = ["工业物资","珠宝饰品","日用服饰","收藏纪念"]
        self.replay = {"catalog":[{"id":cat,"category":cat,"rarity":"A","height":1,"width":1,"value":2**i}
                                  for i,cat in enumerate(self.names)],
                       "settings":{"rows":1,"cols":2,"prefix":False},
                       "frames":[{"time":1,"clues":[self.link(1, 1)]}]}

    def link(self, turn, col):
        return {"id":"group"+str(turn),"kind":"reveal","same_category":True,"targets":[[1,col]],
                "source":{"character":"叶瞬光","skillRound":turn}}

    def status(self, turn, name, at):
        return {"active":True, "character":"叶瞬光", "currentRound":turn,
                "rounds":[{"status":"confirmed","skillRound":turn,"category":name,"time":at}]}

    def options(self, index):
        return {x["id"] for x in solver.preview_cell(self.replay,index,1,1)["unresolved"]}

    def test_later_rounds_reserve_categories_even_without_identified_origins(self):
        self.replay["frames"].extend([
            {"time":2,"yeSkill":self.status(2,"工业物资",2)},
            {"time":3,"yeSkill":self.status(3,"珠宝饰品",3)}])
        self.assertEqual(self.options(0),set(self.names))
        self.assertEqual(self.options(1),set(self.names[1:]))
        self.assertEqual(self.options(2),set(self.names[2:]))
        exact=solver.inspect_cell(self.replay,2,1,1,2)
        self.assertEqual({item["id"] for item in exact["proven"]},set(self.names[2:]))
        pairs=solver.inspect_combinations(self.replay,2,[[1,1],[1,2]],seconds=2,limit=32)
        self.assertEqual({row["picks"][0]["id"] for row in pairs["combinations"]},set(self.names[2:]))
        self.assertIn("工业物资",{row["picks"][1]["id"] for row in pairs["combinations"] if row["picks"][1]})

    def test_legacy_full_reveal_and_snapshot_own_scope(self):
        self.replay["frames"][0]["clues"][0]["where"]={"categories":self.names.copy()}
        record={"id":"r2","kind":"reveal","selection":"all","where":{"categories":["工业物资"]},
                "source":{"phase":"ability","character":"叶瞬光","skillRound":2}}
        self.replay["frames"].append({"time":2,"clues":[record]})
        self.assertEqual(self.options(1),set(self.names[1:]))
        record["enabled"]=False
        self.assertEqual(self.options(1),set(self.names))
        self.replay["frames"].append({"time":3,"yeSkill":self.status(1,"珠宝饰品",3)})
        self.assertEqual(self.options(2),{"珠宝饰品"})
        self.replay["frames"][2]["yeSkill"]["rounds"][0]["time"]=4
        self.assertEqual(self.options(2),set(self.names))
        self.replay["frames"][2]["yeSkill"]["rounds"][0]["time"]=3
        self.replay["frames"][2]["yeSkill"]["active"]=False
        self.assertEqual(self.options(2),set(self.names))

    def test_distinct_rounds_remain_visible_to_cached_valuation(self):
        self.replay["frames"].append({"time":2,"yeSkill":self.status(2,"工业物资",2),
                                      "clues":[{"kind":"value","value":1}]})
        self.assertEqual(valuation.cached_estimate(self.replay,1)["status"],"INFEASIBLE")
        self.replay["frames"][1]["yeSkill"]["active"]=False
        self.assertIsNotNone(valuation.cached_estimate(self.replay,1)["value"])


class ExcludedOriginsTest(unittest.TestCase):
    def test_complete_opening_remains_binding_after_other_reveals(self):
        targets=[[1,1],[1,2]]
        proof={"method":"opening_board","anchors":[{"row":r,"col":c,"fields":["outline","category","rarity"]} for r,c in targets]}
        clue={"kind":"reveal","same_category":True,"where":{"categories":["珠宝饰品"]},"targets":targets,
              "source":{"character":"叶瞬光","skillRound":1,"association":proof}}
        self.replay["frames"]=[{"clues":[clue],"marks":[{"row":r,"col":c,"width":1,"height":1} for r,c in targets]},
                               {"marks":[{"row":1,"col":3,"width":1,"height":1}]}]
        options=lambda: {x["id"] for x in solver.preview_cell(self.replay,1,1,3)["unresolved"]}
        self.assertEqual(options(),{"other"})
        self.assertIn("small",{x["id"] for x in solver.preview_cell(self.replay,1,1,1)["unresolved"]})
        proof["method"]="banner"
        self.assertIn("small",options())

    def setUp(self):
        self.replay = {
            "settings":{"rows":1,"cols":3,"prefix":False,"min_items":0},
            "catalog":[{"id":key, "category":cat, "rarity":"S", "width":w, "height":1, "value":value}
                       for key,cat,w,value in [("small","珠宝饰品",1,10),("wide","珠宝饰品",2,50),
                                               ("other","工业物资",1,10)]],
            "frames":[{}, {"clues":[self.deny("r2","珠宝饰品",2)]},
                      {"clues":[self.deny("r3","工业物资",2)]}],
        }

    @staticmethod
    def deny(key, category, *cols):
        return {"id":key,"kind":"reveal","where":{"categories":[category]},
                "excluded_anchors":[[1,c] for c in cols],"targets":[]}

    def test_cumulative_preview_exact_inspection_and_combinations(self):
        for turn,expected in enumerate([{"small","wide","other"}, {"wide","other"}, {"wide"}]):
            preview = solver.preview_cell(self.replay,turn,1,2)
            self.assertEqual({item["id"] for item in preview["unresolved"]},expected)
            exact = solver.inspect_cell(self.replay,turn,1,2,2)
            self.assertEqual({item["id"] for item in exact["proven"]},expected)
            self.assertEqual(exact["empty"],"possible")
        self.assertEqual(exact["proven"][0]["witness"]["col"],1)
        pairs = solver.inspect_combinations(self.replay,2,[[1,2],[1,3]],seconds=2,limit=100)
        self.assertEqual({row["picks"][0]["id"] for row in pairs["combinations"] if row["picks"][0]}, {"wide"})
        self.assertTrue(all(row["picks"][0]["col"]==1 for row in pairs["combinations"] if row["picks"][0]))
        self.assertEqual({row["picks"][1]["id"] for row in pairs["combinations"] if row["picks"][1]}, {"small","other"})

    def test_exact_inventory_pools_preserve_forbidden_origins(self):
        # Only one origin can take a jewel. Inventory decomposed by shape
        # must keep that capacity even when the queried cell is elsewhere.
        self.replay["frames"][2]["clues"] = [self.deny("r3","珠宝饰品",3),
            {"id":"total","kind":"count","where":{"categories":["珠宝饰品"]},"value":2}]
        for options in [{}, {"compact":True}, {"factorized":True}, {"factorized":True,"query_cells":[(1,3)]}]:
            box = solver.Warehouse(self.replay,2,**options)
            search = solver.configured_solver(2)
            self.assertEqual(search.status_name(search.solve(box.model)),"INFEASIBLE")
        self.assertEqual(solver.solve_frame(self.replay,2,2)["upper"]["status"],"INFEASIBLE")
        # Removing one forbidden origin makes a real arrangement possible.
        self.replay["frames"][2]["clues"][0]["enabled"] = False
        result = solver.solve_frame(self.replay,2,2)
        self.assertEqual(result["upper"]["status"],"OPTIMAL")
        self.assertEqual(result["upper"]["value"],60)
        self.assertIsNotNone(valuation.estimate(self.replay,2)["value"])

    def test_unmarked_price_support_tracks_item_specific_origins(self):
        self.replay["frames"][2]["clues"] = [self.deny("r3","珠宝饰品",1)]
        # The third cell is still open to single-cell jewels, but cannot
        # serve as the origin of a two-cell jewel.
        model = valuation.ReferenceModel(self.replay,2)
        self.assertNotIn("wide",model.quantities)
        self.assertIn("small",model.quantities)
        self.replay["frames"][2]["clues"].append(self.deny("extra","珠宝饰品",3))
        model = valuation.ReferenceModel(self.replay,2)
        self.assertNotIn("small",model.quantities)
        self.assertIn("other",model.quantities)

    def test_invalid_origins_fail_without_silently_filtering_a_board(self):
        self.replay["frames"][2]["clues"] = [self.deny("outside","工业物资",4)]
        with self.assertRaises(ValueError):
            solver.preview_cell(self.replay,2,1,1)
        with self.assertRaises(ValueError):
            solver.Warehouse(self.replay,2)
