import json
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

from auction.solver import average_pairs, inspect_cell, preview_cell, solve_frame
from auction.vision import ability_clues, choose_price, dashed_tile, observed_clues, parse_clues, parse_stage_text


class SolverTests(unittest.TestCase):
    def test_extreme_preview_respects_scope_and_time(self):
        replay = {"settings":{"rows":1,"cols":3},
                  "catalog":[dict(id=g+cat,category=cat,rarity=g,value=10,height=1,width=1)
                             for g in ("A","S","Z") for cat in ("工业物资","珠宝饰品")]}
        clue = {"kind":"extreme","metric":"rarity","targets":[[1,1]]}
        replay["frames"] = [{"clues":[clue],"marks":[dict(row=1,col=2,rarity="S",category="工业物资")]},
                            {"marks":[dict(row=1,col=3,item_id="Z珠宝饰品")]}]
        def grades(i):
            return {item["rarity"] for item in preview_cell(replay,i,1,1)["unresolved"]}
        self.assertEqual(grades(0),{"S","Z"})
        self.assertEqual(grades(1),{"Z"})
        clue["where"] = {"categories":["工业物资"]}
        self.assertEqual(grades(1),{"S","Z"})
        clue["targets"] = []
        self.assertEqual(grades(1),{"A","S","Z"})

    def test_dashed_quality_anchor_and_solid_single_cell_have_different_footprints(self):
        tile = Image.new("RGB", (50, 50), (45, 30, 50))
        draw = ImageDraw.Draw(tile)
        for offset in range(4, 42, 8):
            for side in (3, 44):
                draw.line((offset, side, offset+3, side), fill="violet", width=2)
                draw.line((side, offset, side, offset+3), fill="violet", width=2)
        self.assertTrue(dashed_tile(tile, 2, 2, 44, 44))
        draw.rectangle((3, 3, 44, 44), outline="violet", width=2)
        self.assertFalse(dashed_tile(tile, 2, 2, 44, 44))

    def test_decimal_rounding_and_price_lattice(self):
        self.assertEqual(average_pairs("92.86", 120, [50, 100]), [(7*k, 650*k) for k in range(1, 18)])
        self.assertIn((16, 50), average_pairs("3.13", 16, [0, 50]))
        self.assertNotIn((16, 50), average_pairs("3.12", 16, [0, 50]))

    def test_prefix_fills_before_mark_and_preserves_fixed_orientation(self):
        def item(i, width, price):
            return {"id": i, "width": width, "height": 1, "value": price, "rarity": "C", "category": i}
        replay = {"catalog": [item("known", 1, 198), item("small", 1, 50),
                              item("middle", 2, 110), item("large", 3, 300)],
                  "settings": {"rows":1, "cols":5, "prefix":True},
                  "frames": [{"marks":[{"row":1,"col":3,"item_id":"known"}],
                              "clues":[{"id":"two", "kind":"count", "value":2},
                                       {"id":"known-count", "kind":"count", "where":{"ids":["known"]},"value":1}]}]}
        result = solve_frame(replay, 0, 2)
        self.assertEqual((result["lower"]["outer"], result["upper"]["outer"]), (308,308))
        info = inspect_cell(replay, 0, 1, 1, 2)
        self.assertEqual([p["id"] for p in info["proven"]], ["middle"])
        self.assertEqual(info["empty"], "excluded")
        replay["settings"]["prefix"] = False
        result = solve_frame(replay, 0, 2)
        self.assertEqual((result["lower"]["outer"], result["upper"]["outer"]), (248,308))

    def test_known_half_up_mean_and_disallowed_empty_group(self):
        replay = {"settings":{"rows":1,"cols":3},
                  "catalog":[{"id":"50","width":1,"height":1,"value":50,"category":"audio","rarity":"C"},
                             {"id":"100","width":1,"height":1,"value":100,"category":"audio","rarity":"B"}],
                  "frames":[{"clues":[{"id":"mean","kind":"average","value":"66.67","where":{"categories":["audio"]}}]}]}
        result = solve_frame(replay,0,2)
        self.assertEqual((result["lower"]["outer"],result["upper"]["outer"]), (200,200))
        replay["frames"][0]["clues"][0]["where"] = {"categories":["absent"]}
        self.assertEqual(solve_frame(replay,0,2)["lower"]["status"], "INFEASIBLE")

    def test_demo_hard_bounds_narrow_to_settlement(self):
        replay = json.loads((Path(__file__).parents[1]/"examples"/"demo.json").read_text(encoding="utf-8"))
        intervals=[]
        for i in range(len(replay["frames"])):
            result = solve_frame(replay,i,4)
            self.assertEqual(result["lower"]["status"],"OPTIMAL")
            self.assertEqual(result["upper"]["status"],"OPTIMAL")
            intervals.append((result["lower"]["outer"],result["upper"]["outer"]))
        self.assertEqual(intervals[-1],(2550,2550))
        for previous, current in zip(intervals,intervals[1:]):
            self.assertLessEqual(previous[0],current[0])
            self.assertGreaterEqual(previous[1],current[1])

    def test_ocr_observation_is_separate_from_a_clue_offer(self):
        clues = parse_clues("服饰日用类藏品的平均单件价值为？\n"
                            "个人线索：音像文件类藏品的平均单件价值为198,000.86。\n"
                            "竞拍线索：随机显示1件占格最多藏品的轮廓、品质和品类。\n"
                            "已揭示珠宝饰品品类下全部藏品的品质和轮廓。")
        self.assertEqual([clue["kind"] for clue in clues], ["average","extreme","all"])
        self.assertEqual(clues[0]["value"],"198000.86")
        self.assertEqual(clues[2]["where"],{"categories":["珠宝饰品"]})

    def test_catalog_price_requires_cross_check_and_rejects_conflicts(self):
        correct = [("1,800,000", 96), ("1800000", 83)]
        self.assertEqual(choose_price([("4,800,000", 0), *correct]), (1800000, "1,800,000", ""))
        price, candidates, warning = choose_price([*correct, ("4,800,000", 92)])
        self.assertIsNone(price)
        self.assertIn("4,800,000", candidates)
        self.assertIn("待核对", warning)
        self.assertIsNone(choose_price([("1,800,000", 96)])[0])
        self.assertIsNone(choose_price([("180,00", 96), ("180,00", 96)])[0])

    def test_position_preview_and_proof_keep_equivalent_items(self):
        replay = {"settings": {"rows": 1, "cols": 1}, "frames": [],
                  "catalog": [{"id": str(value), "width": 1, "height": 1, "value": value,
                               "category": "工业物资", "rarity": "A"} for value in (100, 200, 300)]}
        preview = preview_cell(replay, -1, 1, 1)
        self.assertEqual({item["id"] for item in preview["unresolved"]}, {"100", "200", "300"})
        proven = inspect_cell(replay, -1, 1, 1, 2)["proven"]
        self.assertEqual({item["id"] for item in proven}, {"100", "200", "300"})
        self.assertTrue(all(item["witness"]["value"] == item["value"] for item in proven))
        replay["frames"] = [{"clues": [{"kind": "value", "value": 200, "where": {}}]}]
        result = inspect_cell(replay, 0, 1, 1, 2)
        self.assertEqual([item["id"] for item in result["proven"]], ["200"])
        self.assertEqual(set(result["excluded"]), {"100", "300"})

    def test_custom_matching_terms_apply_to_stage_text(self):
        terms = {"value": ["估值合计"] }
        result = parse_stage_text("所有A级藏品的估值合计为544,500。", terms)
        self.assertEqual((result[0]["kind"], result[0]["where"], result[0]["value"]),
                         ("value", {"rarities": ["A"]}, 544500))
        self.assertEqual(parse_stage_text("所有A级藏品的估值合计为？", terms), [])
        self.assertEqual(parse_stage_text("所有A级藏品的总价值为544,500。", terms), [])

    def test_area_mean_with_pronominal_clause(self):
        line = "所有占格恰好为1格的藏品，其平均单件价值为268,757.69。"
        result, = parse_stage_text(line)
        self.assertEqual(result["where"], {"areas": [1]})
        self.assertEqual(result["value"], "268757.69")

    def test_measured_highest_quality_requires_a_matching_piece_at_that_quality(self):
        clue, = parse_stage_text("随机1件最高品质藏品的价值为200。")
        catalog = [{"id":identifier,"width":1,"height":1,"value":value,"rarity":grade,"category":"战术装备"}
                   for identifier,value,grade in (("cheap",100,"A"),("sample",200,"A"),("high",300,"A"),
                                                  ("higher_quality",2000,"S"))]
        replay = {"settings":{"rows":1,"cols":2,"min_items":2},"catalog":catalog,
                  "frames":[{"clues":[clue]}]}
        result = solve_frame(replay,0,2)
        self.assertEqual((result["lower"]["outer"],result["upper"]["outer"]), (300,500))
        sample, = parse_stage_text("随机1件最高品质藏品的占格数为12格。")
        self.assertEqual((sample["sample_metric"],sample["value"]),("area",12))

    def test_confirmed_reveals_and_unparsed_cards_can_be_reviewed(self):
        clue, = parse_stage_text("显示战术装备类藏品的轮廓。")
        self.assertEqual((clue["kind"],clue["revealed"],clue["where"]),
                         ("reveal",["shape"],{"categories":["战术装备"]}))
        copied, = ability_clues(["随机显示1件最高品质的藏品的完玫信息。",
                                 "随机获得1名其他玩家的1条线索结果,来源仅限个人线索或竞拍线索,不含公共线索。"])
        self.assertEqual((copied["kind"],copied["revealed"],copied["source"]["phase"]),
                         ("extreme",["identity"],"ability"))
        unknown, = observed_clues("",{"phase":"purchase","card":1})
        self.assertEqual((unknown["parse_status"],unknown["enabled"]),("unparsed",False))

if __name__ == "__main__":
    unittest.main()
