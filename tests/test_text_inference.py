from itertools import product
from unittest import TestCase

from auction import live_analysis, solver, valuation
from auction.server import Handler


def item(key, quality, price, width=1, category="工业物资"):
    return {"id":key,"rarity":quality,"value":price,"width":width,"height":1,"category":category}


def game(catalog, clues, cols=2, marks=()):
    return {"catalog":catalog, "settings":{"rows":1,"cols":cols,"prefix":False},
            "frames":[{"marks":list(marks),"clues":clues}]}


class TextFactTests(TestCase):
    def verify(self, replay, column, expected, preview_exact=True):
        preview = solver.preview_cell(replay,0,1,column)
        quick = {x["id"] for x in preview["unresolved"]}
        exact = solver.inspect_cell(replay,0,1,column,1)
        self.assertFalse(exact["unresolved"])
        self.assertEqual({x["id"] for x in exact["proven"]}, expected)
        self.assertTrue(expected <= quick)
        if preview_exact:
            self.assertEqual(quick, expected)

    def test_unbound_measured_maximum_caps_candidates_but_allows_non_witnesses(self):
        catalog = [item("a","A",200),item("s","S",2000),item("b","B",350)]
        clue = {"kind":"extreme","metric":"rarity","sample_metric":"value","value":200}
        self.verify(game(catalog,[clue],1),1,{"a"},False)
        two = game(catalog,[clue],2)
        self.verify(two,1,{"a","b"})
        self.assertEqual(valuation.estimate(two,0,2)["high"],550)

    def test_stated_scoped_max_requires_a_witness_and_applies_at_a_later_target(self):
        catalog = [item("a","A",20),item("s","S",40),item("z","Z",1000),
                   item("other","Z",900,category="收藏纪念")]
        scope = {"categories":["工业物资"]}
        maximum = {"kind":"extreme","metric":"rarity","maximum":"S","where":scope}
        two = game(catalog,[maximum])
        self.verify(two,1,{"a","s","other"})
        self.assertEqual(valuation.estimate(two,0,2)["high"],940)
        one = game(catalog,[maximum],1)
        self.verify(one,1,{"s"},False)
        bound = {**maximum,"targets":[[1,1]]}
        self.verify(game(catalog,[bound]),1,{"s"})
        for metric, maximum_value in (("value",40),("area",1)):
            with self.subTest(metric=metric):
                test = game(catalog,[{**maximum,"metric":metric,"maximum":maximum_value}])
                expected = {"a","s","other"} if metric=="value" else {i["id"] for i in catalog}
                self.verify(test,1,expected)

    def test_one_highest_rarity_sample_does_not_bind_other_tied_items(self):
        catalog = [item("z1","Z",200),item("z2","Z",300),item("a","A",200)]
        clue = {"kind":"extreme","metric":"rarity","sample_metric":"value","value":200}
        self.verify(game(catalog,[clue],marks=[{"row":1,"col":2,"item_id":"z2"}]),1,{"z1"},False)
        self.verify(game(catalog,[{**clue,"targets":[[1,1]]}],marks=[{"row":1,"col":2,"item_id":"z2"}]),1,{"z1"})

    def test_visible_footprint_proves_a_floor_for_largest_item_before_identity(self):
        catalog = [item("one","A",10),item("two","S",20,width=2)]
        clue = {"kind":"extreme","metric":"area","targets":[[1,3]]}
        mark = {"row":1,"col":1,"cells":[[0,0],[0,1]],"outline":"solid"}
        self.verify(game(catalog,[clue],cols=4,marks=[mark]),3,{"two"})
        self.verify(game(catalog,[clue],cols=4,marks=[{**mark,"outline":"dashed"}]),3,{"one","two"})

    def test_count_and_total_prune_the_same_turn_in_the_preview(self):
        catalog = [item(str(v),"S",v) for v in (20,40,50)]
        clues = [{"kind":"count","value":2},{"kind":"value","value":100}]
        self.verify(game(catalog,clues),1,{"50"})
        self.verify(game(catalog,[clues[0],{"kind":"average","value":"50"}]),1,{"50"})
        self.verify(game(catalog,[{"kind":"cells","value":1},{"kind":"value","value":40}]),1,{"40"})

    def test_per_cell_uses_occupied_cells_instead_of_item_count_and_respects_scope(self):
        catalog = [item("large","S",100,width=2),item("small","A",20),item("single","B",100),
                   item("other","A",700,category="收藏纪念")]
        clue = {"kind":"average","metric":"per_cell","value":"50.00","where":{"categories":["工业物资"]}}
        replay = game(catalog,[clue])
        self.verify(replay,1,{"large"},False)
        self.assertEqual(valuation.estimate(replay,0,2)["value"],100)
        ordinary = game(catalog,[{**clue,"metric":"per_item"}])
        self.verify(ordinary,1,set(),False)
        self.assertEqual(valuation.estimate(ordinary,0,2)["status"],"INFEASIBLE")
        seventh = game([item("wide","S",100,3)],[{"kind":"average","metric":"per_cell","value":"33.33"}],3)
        self.assertEqual(valuation.estimate(seventh,0,2)["value"],100)
        self.verify(seventh,2,{"wide"})

    def test_per_cell_keeps_only_reachable_occupied_area_and_total_pairs(self):
        catalog = [item("low","C",5),item("wide","S",10,width=2),item("high","Z",30),item("free","B",0)]
        clue = {"kind":"average","metric":"per_cell","value":"20.00"}
        r = game(catalog,[clue],3)
        self.verify(r,1,{"free","high"})
        estimate = valuation.estimate(r,0,2)
        self.assertEqual(estimate["value"],60)
        self.assertEqual(estimate["mean_tables"][0]["pairs"],[(3,60)])

    def test_small_count_value_pairs_against_independent_enumeration(self):
        prices = (0,3,7)
        catalog = [item(str(v),"A",v) for v in prices]
        for n in (1,2,3):
            for value in range(0,22):
                options = {str(p[0]) for p in product(prices,repeat=n) if sum(p)==value}
                replay = game(catalog,[{"kind":"count","value":n},{"kind":"value","value":value}],n)
                with self.subTest(n=n,value=value):
                    self.assertEqual({i["id"] for i in solver.preview_cell(replay,0,1,1)["unresolved"]},options)

    def test_repeated_unbound_descriptions_do_not_trigger_a_valuation(self):
        r = game([item("a","A",10)],[])
        initial = live_analysis.facts(r,0)
        r["frames"][0]["clues"] = [{"kind":"extreme","metric":"rarity","targets":[]}]
        self.assertEqual(initial,live_analysis.facts(r,0))
        r["frames"][0]["clues"][0]["maximum"] = "S"
        known_peak = live_analysis.facts(r,0)
        self.assertNotEqual(initial,known_peak)
        r["frames"][0]["clues"][0]["maximum"] = "A"
        self.assertNotEqual(known_peak,live_analysis.facts(r,0))

    def test_inspection_routes_match_independent_layouts_through_each_frame(self):
        # Use the actual web request handlers, including their settlement cutoff.
        # Two clicked cells can refer to the same physical item.
        catalog = [item("a10","A",10), item("s20","S",20), item("s40","S",40,width=2),
                   item("s30","S",30), item("z80","Z",80,width=2)]
        replay = game(catalog,[{"kind":"extreme","metric":"rarity","maximum":"S"}],3)
        measured = {"kind":"extreme","metric":"rarity","sample_metric":"area","value":2}
        replay["frames"].extend([{"clues":[measured]},
            {"clues":[{"kind":"average","metric":"per_cell","value":"20.00"}]},
            {"clues":[{**measured,"targets":[[1,2]]}]}, {"id":"end","phase":"settlement"}])
        replay["settlement"] = {"value":60,"frame_id":"end"}
        by_id = {i["id"]:i for i in catalog}
        def layouts(cells=()):
            if len(cells) == 3:
                yield cells
                return
            yield from layouts((*cells,None))
            for entry in catalog:
                if len(cells) + entry["width"] <= 3:
                    piece = (entry["id"], len(cells)+1)
                    yield from layouts(cells + (piece,) * entry["width"])

        for index in range(len(replay["frames"])):
            with self.subTest(frame=index):
                valid = {}
                for cells in layouts():
                    ids = {pick for pick in cells if pick}
                    goods = [by_id[key] for key,_ in ids]
                    value = sum(i["value"] for i in goods)
                    if any(i["rarity"] == "Z" for i in goods) or not any(i["rarity"] == "S" for i in goods):
                        continue
                    if index >= 1 and not any(i["id"] == "s40" for i in goods):
                        continue
                    if index >= 2 and value != 20 * sum(c is not None for c in cells):
                        continue
                    if (index >= 3 and cells[1] != ("s40",2)) or (index >= 4 and value != 60):
                        continue
                    valid[cells] = value
                self.assertTrue(valid)
                req = {"replay":replay,"index":index,"seconds":2}
                joint = Handler.dispatch(None,"/api/combinations",{**req,"cells":[[1,1],[1,2],[1,3]],"limit":200})
                self.assertTrue(joint["complete"])
                projected = {}
                for combo in joint["combinations"]:
                    key = tuple((p["id"],p["col"]) if p else None for p in combo["picks"])
                    self.assertNotIn(key,projected)
                    self.assertEqual(combo["board_value"],combo["selected_value"])
                    projected[key] = combo["board_value"]
                self.assertEqual(projected,valid)
                for col in (1,2,3):
                    request = {**req,"row":1,"col":col}
                    expected = {p[col-1][0] for p in valid if p[col-1]}
                    preview = Handler.dispatch(None,"/api/inspect",{**request,"mode":"preview"})
                    self.assertTrue(expected <= {i["id"] for i in preview["unresolved"]})
                    exact = Handler.dispatch(None,"/api/inspect",request)
                    self.assertFalse(exact["unresolved"])
                    self.assertEqual({i["id"] for i in exact["proven"]},expected)
                    self.assertEqual(exact["empty"] == "possible",any(p[col-1] is None for p in valid))
