import unittest

from auction import live, solver, vision


def reading(text, phase="purchase", card=1):
    clues = vision.observed_clues(text, {"phase":phase,"card":card})
    return {"phase":phase,"phase_text":phase,"raw":text,"clues":clues,"warnings":[]}


def game():
    catalog = [{"id":grade,"rarity":grade,"width":1,"height":1,"category":"工业物资","value":price}
               for grade,price in (("A",200),("S",2000))]
    return live.LiveRound({"profile":{},"replay":{"catalog":catalog,"settings":{"rows":1,"cols":1}}},{})


def allowed(g):
    result = solver.inspect_cell(g.replay,len(g.replay["frames"])-1,1,1,2)
    return [c["id"] for c in result["proven"]]


class LiveTextFactsTests(unittest.TestCase):
    def test_bound_highest_quality_outline_must_match_a_red_already_on_the_board(self):
        catalog = [{"id":grade,"rarity":grade,"width":1,"height":1,"category":"工业物资","value":500}
                   for grade in ("C","S","Z")]
        g = live.LiveRound({"profile":{},"replay":{"catalog":catalog,"settings":{"rows":1,"cols":2}}},{})
        red = {"row":1,"col":2,"rarity":"Z","width":1,"height":1}
        g.replay["frames"].append({"marks":[red],"clues":[],"time":0})
        g.known_board[(1,2)] = red
        s = reading("随机显示1件最高品质的藏品的轮廓。")
        g.observe(s,s,None,1)
        self.assertEqual(set(allowed(g)),{"C","S","Z"})
        change = {"status":"bound","targets":[[1,1]],"before":[1,2],"after":[3,4],"round":1,
                  "marks":[{"row":1,"col":1,"width":1,"height":1}]}
        second = {**s,"purchaseEvidence":{"slot":1,"boardChange":change}}
        bound = g.observe(s,second,None,4)["clues"][0]
        self.assertEqual(bound["targets"],[[1,1]])
        self.assertEqual(allowed(g),["Z"])

    def test_text_only_fact_excludes_at_its_first_corroborated_reading(self):
        for phase in ("purchase","public","auction"):
            with self.subTest(phase=phase):
                g = game()
                text = "随机1件最高品质藏品的价值为200。"
                first,second = reading(text,phase),reading(text.rstrip("。"),phase)
                first["readAt"],second["readAt"] = 1.12, 1.46
                pending = g.observe({**first,"clues":[]},first,None,1)
                self.assertFalse(pending["clues"][0]["enabled"])
                confirmed = g.observe(first,second,None,2)
                clue, = confirmed["clues"]
                self.assertEqual(clue["targets"],[])
                self.assertTrue(clue["enabled"])
                self.assertEqual(clue["source"]["textEvidence"]["readings"],[text,text.rstrip("。")])
                self.assertEqual(clue["source"]["textEvidence"]["times"],[1.12,1.46])
                self.assertEqual(allowed(g),["A"])
                self.assertIsNone(g.observe(second,first,None,3))

    def test_source_slot_and_failed_position_cannot_supply_extra_facts(self):
        text = "随机显示1件最高品质的藏品的轮廓。"
        g = game()
        first,second = reading(text,card=1),reading(text,card=2)
        different_slot = g.observe(first,second,None,1)
        self.assertFalse(different_slot["clues"][0]["enabled"])
        self.assertNotIn("textEvidence",different_slot["clues"][0]["source"])
        record = g.observe(second,second,None,2)["clues"][0]
        self.assertIn("textEvidence",record["source"])
        self.assertFalse(record["enabled"])
        change = {"status":"bound","targets":[[1,1]],"before":[1,2],"after":[3,4],"round":1,
                  "marks":[{"row":1,"col":1,"rarity":"S","width":1,"height":1}]}
        bought_first = {**second,"purchaseEvidence":{"slot":1,"boardChange":change}}
        self.assertIsNone(g.observe(second,bought_first,None,3))
        # Even if the geometry is correct, its grade disagrees with the known maximum.
        cap = reading("本场藏品的最高品质为A。")
        self.assertTrue(g.observe(cap,cap,None,4)["clues"][0]["enabled"])
        same_slot = {**second,"purchaseEvidence":{"slot":2,"boardChange":change}}
        rejected = g.observe(second,same_slot,None,5)["clues"][0]
        self.assertFalse(rejected["enabled"])
        self.assertEqual(rejected["targets"],[])
        self.assertEqual(allowed(g),["A"])

    def test_valid_later_binding_has_its_own_provenance(self):
        for phase in ("purchase","public","auction"):
            with self.subTest(phase=phase):
                s = reading("随机显示1件最高品质的藏品的轮廓。",phase)
                g = game()
                self.assertFalse(g.observe(s,s,None,1)["clues"][0]["enabled"])
                key = "purchaseEvidence" if phase=="purchase" else "stageEvidence"
                change = {"status":"bound","targets":[[1,1]],"before":[1,2],"after":[3,4],"round":1,
                          "marks":[{"row":1,"col":1,"rarity":"S","width":1,"height":1}]}
                second = {**s,key:{"phase":phase,"slot":1,"boardChange":change}}
                record = g.observe(s,second,None,4)["clues"][0]
                self.assertTrue(record["enabled"])
                self.assertEqual(record["source"]["association"]["method"],phase+"_board")
                self.assertEqual(allowed(g),["S"])
                self.assertIsNone(g.observe(s,second,None,5))

    def test_scalar_templates_and_rejection_of_incomplete_subjects(self):
        for line,expected in (("本场藏品的最高品质为S。", {"maximum":"S","metric":"rarity"}),
                              ("所有藏品占格每格的均价为101,474.73。", {"metric":"per_cell","value":"101474.73"}),
                              ("随机1件占格最多藏品的价值为25,000。",{"sample_metric":"value","value":25000}),
                              ("随机1件最高品质藏品的占格数为6格。",{"sample_metric":"area","value":6})):
            clue, = vision.parse_stage_text(line)
            self.assertTrue(vision.body_fact(clue))
            self.assertEqual({k:clue[k] for k in expected},expected)
        for line in ("本场藏品的最高品质为？","随机1件非最高品质藏品的价值为200。",
                     "随机1件最高品质藏品的价值为200格。","随机1件未知工业物资类最高品质藏品的价值为200。",
                     "随机显示1件最高价值藏品的轮廓、品质和品","已揭示战术装备、日用服饰品类下全部藏品的",
                     "所有工业物资类藏品的总数量为3格。","所有藏品占格每格的均价为101,4.73。"):
            self.assertEqual(vision.parse_stage_text(line),[],line)
        both = vision.parse_stage_text("已揭示战术装备、日用服饰品类下全部藏品的品质与品类信息。")
        self.assertEqual([c["where"]["categories"] for c in both],[["战术装备"],["日用服饰"]])
        self.assertFalse(any(vision.body_fact(c) for c in both))
