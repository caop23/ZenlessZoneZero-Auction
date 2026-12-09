import unittest

from auction import live, solver, vision


def scan(text, card=1):
    source = {"phase":"purchase", "card":card}
    return {"phase":"purchase", "phase_text":"个人线索购买", "warnings":[], "raw":text,
            "clues":vision.observed_clues(text, source)}


def replay(cols=2):
    entries = [(key,grade,category) for key,grade,category in
               (("red","Z","珠宝饰品"), ("blue","B","珠宝饰品"), ("other","Z","工业物资"))]
    return live.LiveRound({"profile":{}, "replay":{"settings":{"rows":1, "cols":cols},
        "catalog":[dict(id=key, rarity=grade, category=category, width=1, height=1, value=500)
                   for key,grade,category in entries]}}, {})


def candidates(game, col=1):
    result = solver.inspect_cell(game.replay, len(game.replay["frames"])-1, 1,col,2)
    assert not result["unresolved"]
    return {i["id"] for i in result["proven"]}


class RarityTextTests(unittest.TestCase):
    def test_spelled_colors_and_grades_keep_the_same_scope_and_fact(self):
        for color,grade in (("红","Z"),("金","S"),("黄","S"),("紫","A"),("蓝","B"),("绿","C")):
            for phrase in ("本场藏品的最高品质为"+color+"色。", "本局最高品质是"+color,
                           "所有藏品的最高品质为"+grade+"级。"):
                with self.subTest(text=phrase):
                    clue, = vision.parse_stage_text(phrase)
                    self.assertEqual((clue["maximum"],clue["where"]),(grade,{}))
            scoped, = vision.parse_stage_text("所有"+color+"色藏品的总数量为2件。")
            self.assertEqual((scoped["kind"],scoped["where"],scoped["value"]),
                             ("count",{"rarities":[grade]},2))

    def test_bare_top_rank_proves_existence_before_a_location_is_known(self):
        g = replay(1)
        a,b = scan("最高品质为红"),scan("本场藏品的最高品质为Z。")
        pending = g.observe({**a,"clues":[]},a,None,1)
        self.assertFalse(pending["clues"][0]["enabled"])
        self.assertEqual(candidates(g),{"red","other","blue"})
        accepted = g.observe(a,b,None,2)["clues"][0]
        self.assertTrue(accepted["enabled"])
        self.assertEqual((accepted["maximum"],accepted["targets"]),("Z",[]))
        self.assertEqual(candidates(g),{"red","other"})

    def test_scoped_ceiling_allows_other_categories_and_ties(self):
        g = replay()
        a,b = scan("珠宝饰品类藏品的最高品质为蓝色。"),scan("珠宝饰品类藏品的最高品质为B。")
        accepted = g.observe(a,b,None,1)["clues"][0]
        self.assertTrue(accepted["enabled"])
        self.assertEqual(accepted["where"],{"categories":["珠宝饰品"]})
        self.assertEqual(candidates(g),{"blue","other"})
        self.assertEqual(candidates(g,2),{"blue","other"})

    def test_unresolved_scope_ownership_and_truncated_colors_remain_pending(self):
        for text in ("最高品质为金","本场藏品的最高品质为？","不是最高品质为红",
                     "可能最高品质为红","未知品类藏品的最高品质为紫色。","所有藏品的最高品质为红色或金色。",
                     "珠宝饰品类藏品的最高品质为红格","本场藏品的最高价值为红色。"):
            self.assertFalse(vision.parse_stage_text(text),text)
        g = replay(1)
        different_slot = g.observe(scan("最高品质为红",1),scan("本场最高品质为Z",2),None,1)
        self.assertFalse(different_slot["clues"][0]["enabled"])
        self.assertEqual(candidates(g),{"red","blue","other"})
