import itertools
import unittest

from auction import valuation
from auction.solver import inspect_cell, inspect_combinations, load_state, preview_cell, solve_frame
from auction.server import inspection_replay


def item(key, price, width=1, rarity="A"):
    return {"id": key, "width": width, "height": 1, "value": price, "rarity": rarity, "category": "工业物资"}


def replay(items, cols=2, *, frames=(), minimum=1):
    return {"settings": {"rows": 1, "cols": cols, "min_items": minimum},
            "catalog": items, "frames": list(frames)}


def identities(row):
    return tuple(p["id"] if p else None for p in row["picks"])


class JointOptionTests(unittest.TestCase):
    def test_dashed_footprint_is_inferred_from_neighbors_and_actual_catalog_cells(self):
        def shape(key, price, cells, category):
            return {"id":key, "value":price, "cells":cells, "rarity":"A", "category":category}
        catalog = [
            shape("one", 30, [[0,0]], "甲"),
            shape("three_down", 90, [[0,0],[1,0],[2,0]], "甲"),
            shape("two_across", 40, [[0,0],[0,1]], "乙"),
            shape("elbow", 60, [[0,0],[1,0],[1,1]], "乙"),
        ]
        a = {"row":1,"col":2,"category":"甲","outline":"dashed","width":1,"height":1,"cells":[[0,0]]}
        b = {"row":2,"col":1,"category":"乙"}  # Legacy anchor with no dimensions.
        data = {"settings":{"rows":3,"cols":2,"prefix":False},"catalog":catalog,
                "frames":[{"marks":[a]}, {"marks":[b],"clues":[{"kind":"count","value":2}]},
                          {"marks":[{"row":2,"col":1,"width":2,"height":2}]},
                          {"marks":[{**b,"outline":"dashed","width":1,"height":1}]}]}
        def preview(index, row, col):
            return {(item["id"],item["area"]) for item in preview_cell(data,index,row,col)["unresolved"]}
        self.assertEqual(preview(0,1,2),{("one",1),("three_down",3)})
        # The vertical three would block every footprint of its neighbor.
        self.assertEqual(preview(1,1,2),{("one",1)})
        self.assertEqual(preview(1,2,1),{("two_across",2),("elbow",3)})
        self.assertEqual({i["area"] for i in inspect_cell(data,1,2,1,2)["proven"]},{2,3})
        combos = inspect_combinations(data,1,[[1,2],[2,1]])
        self.assertEqual({row["selected_value"] for row in combos["combinations"]},{70,90})
        self.assertEqual(preview(2,2,1),{("elbow",3)})
        self.assertEqual(preview(3,2,1),{("elbow",3)})
        self.assertEqual(valuation.estimate(data,2,2)["value"],90)

    def test_complete_category_reveal_limits_origins_but_can_cover_a_neighbor(self):
        goods = [item("pair",120,2,"Z"), item("single",100,1,"Z"), item("other",40,1,"Z")]
        goods[-1]["category"] = "收藏纪念"
        data = replay(goods, 3, frames=[
            {"marks":[{"row":1,"col":3,"rarity":"Z","outline":"dashed"}]},
            {"clues":[{"kind":"all","value":1,"where":{"categories":["工业物资"]},"targets":[[1,1]]}]},
        ])
        def ids(index, col):
            return {it["id"] for it in preview_cell(data,index,1,col)["unresolved"]}
        self.assertEqual(ids(0,3), {"single","other"})
        self.assertEqual(ids(1,3), {"other"})
        self.assertEqual(ids(1,2), {"pair","other"})  # The pair may cover column 2 from column 1.
        self.assertEqual(ids(1,1), {"pair","single"})
        self.assertEqual({it["id"] for it in inspect_cell(data,1,1,3,1)["proven"]},{"other"})
        combos = inspect_combinations(data,1,[[1,1],[1,3]])
        self.assertEqual({identities(row) for row in combos["combinations"]},{("pair","other"),("single","other")})
        choices = valuation.ReferenceModel(data,1).choices
        self.assertEqual({it["id"] for it in choices[1,3]},{"other"})
        data["frames"][1]["clues"][0]["value"] = 2
        self.assertIn("single", ids(1,3))  # Only one of two origins has been observed.
        data["frames"][1]["clues"][0]["targets"] = [[1,1],[1,1]]
        self.assertIn("single", ids(1,3))
        data["frames"][1]["clues"][0]["value"] = None
        self.assertIn("single", {it["id"] for it in inspect_cell(data,1,1,3,1)["proven"]})
        self.assertEqual(ids(1,1), {"pair","single"})
        self.assertIsNotNone(valuation.estimate(data,1,1)["value"])

    def test_anchor_category_exclusions_accumulate_without_affecting_other_red_items(self):
        goods = [item("same",50,rarity="Z"),item("permitted",80,rarity="Z")]
        goods[-1]["category"] = "收藏纪念"
        data = replay(goods, frames=[{"marks":[{"row":1,"col":1,"rarity":"Z"},{"row":1,"col":2,"rarity":"Z"}]},
            {"marks":[{"row":1,"col":2,"excluded_categories":["工业物资"]}]},
            {"marks":[{"row":1,"col":2,"excluded_categories":["珠宝饰品","工业物资"]}]}])
        self.assertEqual(load_state(data["frames"],2)[0][1,2]["excluded_categories"],["工业物资","珠宝饰品"])
        self.assertEqual({it["id"] for it in preview_cell(data,2,1,2)["unresolved"]},{"permitted"})
        self.assertEqual({it["id"] for it in inspect_cell(data,2,1,2,1)["proven"]},{"permitted"})
        self.assertEqual({it["id"] for it in inspect_cell(data,2,1,1,1)["proven"]},{"same","permitted"})
        combos = inspect_combinations(data,2,[[1,1],[1,2]])
        self.assertEqual({row["board_value"] for row in combos["combinations"]},{130,160})
        bounds = solve_frame(data,2,1)
        self.assertEqual((bounds["lower"]["value"],bounds["upper"]["value"]),(130,160))

    def test_pages_resume_without_repeating_or_losing_aliases_and_empty_cells(self):
        data = replay([item("a", 11), item("b", 12), item("big", 24, 2)], minimum=0)
        positions = [[1, 1], [1, 2]]
        all_rows = inspect_combinations(data, -1, positions)["combinations"]
        seen, cursor = [], None
        for _ in range(len(all_rows)+1):
            page = inspect_combinations(data, -1, positions, limit=2, cursor=cursor)
            seen.extend(identities(row) for row in page["combinations"])
            cursor = page["cursor"]
            if page["complete"]:
                break
            self.assertIsNotNone(cursor)
            with self.assertRaises(ValueError):
                inspect_combinations(data, -1, positions[::-1], cursor=cursor)
        self.assertIsNone(cursor)
        self.assertEqual(sorted(map(str, seen)), sorted(str(identities(row)) for row in all_rows))

    def test_confirmed_settlement_only_applies_from_its_frame(self):
        data = replay([item("a", 100), item("b", 200)], frames=[
            {"id":"mid", "time":None}, {"id":"end", "time":3, "phase":"settlement"}])
        data["settlement"] = {"value":300, "frame_id":"end", "time":3}
        self.assertIs(inspection_replay(data, 0), data)
        final = inspection_replay(data, 1)
        result = inspect_combinations(final, 1, [[1, 1], [1, 2]])
        self.assertEqual({identities(row) for row in result["combinations"]}, {("a","b"),("b","a")})
        self.assertNotIn("clues", data["frames"][1])
        data["settlement"] = {"value":300}
        data["frames"][1].pop("phase")
        self.assertIs(inspection_replay(data, 1), data)

    def test_single_cell_retry_only_checks_outstanding_ids(self):
        data = replay([item("a", 100), item("b", 200), item("c", 400)], frames=[
            {"clues": [{"kind":"value", "value":300}]}])
        result = inspect_cell(data, 0, 1, 1, 2, ["b", "c"], False)
        self.assertEqual([it["id"] for it in result["proven"]], ["b"])
        self.assertEqual(result["excluded"], ["c"])
        self.assertEqual(result["empty"], "unknown")
        self.assertNotEqual(inspect_cell(data, 0, 1, 1, 2, ["c"], False)["board_status"], "infeasible")

    def test_two_individually_possible_choices_can_be_incompatible(self):
        items = [item("low", 100), item("high", 200)]
        data = replay(items, frames=[{"clues": [{"kind": "value", "value": 300}]}])
        for col in (1, 2):
            single = inspect_cell(data, 0, 1, col, 2)
            self.assertEqual({p["id"] for p in single["proven"]}, {"low", "high"})
            self.assertEqual(single["board_status"], "possible")
        result = inspect_combinations(data, 0, [[1, 2], [1, 1]])
        self.assertEqual(result["stop_reason"], "exhausted")
        self.assertEqual({identities(row) for row in result["combinations"]}, {("low", "high"), ("high", "low")})
        for row in result["combinations"]:
            self.assertEqual((row["selected_value"], row["board_value"]), (300, 300))

    def test_aliases_and_prices_of_unselected_objects(self):
        items = [item("low", 100), item("middle", 101), item("high", 120)]
        data = replay(items, cols=3, minimum=3, frames=[{"marks": [{"row": 1, "col": 3, "item_id": "middle"}]}])
        result = inspect_combinations(data, 0, [[1, 1], [1, 2]], limit=9)
        self.assertTrue(result["complete"])
        self.assertEqual({identities(row) for row in result["combinations"]}, set(itertools.product(
            ("low", "middle", "high"), repeat=2)))
        prices = {i["id"]: i["value"] for i in items}
        for row in result["combinations"]:
            self.assertEqual(row["selected_value"], sum(prices[i] for i in identities(row)))
            self.assertEqual(row["board_value"], 101 + row["selected_value"])
        limited = inspect_combinations(data, 0, [[1, 1], [1, 2]], limit=2)
        self.assertEqual((len(limited["combinations"]), limited["stop_reason"], limited["complete"]),
                         (2, "limit", False))

    def test_shared_piece_and_empty_cells(self):
        data = replay([item("wide", 400, 2)], cols=3, minimum=0)
        result = inspect_combinations(data, -1, [[1, 1], [1, 2], [1, 3]])
        self.assertTrue(result["complete"])
        empty, one = sorted(result["combinations"], key=lambda row: row["selected_value"])
        self.assertEqual((identities(empty), empty["board_value"]), ((None, None, None), 0))
        self.assertEqual((identities(one), one["selected_value"], one["board_value"]), (("wide", "wide", None), 400, 400))
        self.assertEqual(one["picks"][0], one["picks"][1])

    def test_anchored_filter_and_clue_only_reveal_target(self):
        data = replay([item("B", 11, rarity="B"), item("A", 12)], frames=[
            {"marks": [{"row": 1, "col": 1, "rarity": "B"}],
             "clues": [{"kind": "reveal", "targets": [[1, 2]], "where": {"rarities": ["A"]}}]}])
        result = inspect_combinations(data, 0, [[1, 1], [1, 2]])
        self.assertTrue(result["complete"])
        self.assertEqual([identities(row) for row in result["combinations"]], [("B", "A")])

    def test_three_cell_results_agree_with_exhaustive_board_oracle(self):
        items = [item("a", 10), item("b", 20), item("c", 30), item("bar", 40, 2)]
        # Small enough to enumerate all prefix packings independently of CP-SAT.
        boards = []
        def extend(pieces, occupied):
            if pieces:
                boards.append(pieces)
            for candidate in items:
                width = candidate["width"]
                if occupied + width <= 3:
                    extend([*pieces, (candidate, occupied + 1)], occupied + width)
        extend([], 0)
        for total in (20, 30, 50, 70, 90):
            data = replay(items, cols=3, frames=[{"clues": [{"kind": "value", "value": total}]}])
            result = inspect_combinations(data, 0, [[1, 1], [1, 3]], limit=200)
            expected = set()
            for board in boards:
                if sum(c["value"] for c, _ in board) != total:
                    continue
                covers = {col: (c, at) for c, at in board for col in range(at, at+c["width"])}
                signature = tuple((covers[col][0]["id"], covers[col][1]) if col in covers else None
                                  for col in (1, 3))
                price = sum(c["value"] for c, at in board if (c["id"], at) in signature)
                expected.add((signature, price, total))
            actual = {(tuple((p["id"], p["col"]) if p else None for p in row["picks"]),
                       row["selected_value"], row["board_value"]) for row in result["combinations"]}
            self.assertTrue(result["complete"])
            self.assertEqual(actual, expected)

    def test_unknown_infeasible_disabled_and_future_clues(self):
        data = replay([item("a", 100)], cols=1, frames=[
            {"clues": [{"kind": "count", "value": 2, "enabled": False}]},
            {"clues": [{"kind": "count", "value": 2}]}])
        early = inspect_combinations(data, 0, [[1, 1]])
        self.assertEqual([identities(row) for row in early["combinations"]], [("a",)])
        late = inspect_combinations(data, 1, [[1, 1]])
        self.assertEqual((late["board_status"], late["complete"]), ("infeasible", True))
        self.assertEqual(inspect_cell(data, 1, 1, 1, 1)["board_status"], "infeasible")
        unknown = inspect_combinations(data, 1, [[1, 1]], seconds=0)
        self.assertEqual((unknown["board_status"], unknown["complete"], unknown["stop_reason"]), ("unknown", False, "timeout"))
        for invalid in ([], [[1, 0]], [[True, 1]], [[1, 1], [1, 1]]):
            with self.assertRaises(ValueError):
                inspect_combinations(data, 1, invalid)

    def test_locked_nonrectangular_piece_hole_and_excluded_entries(self):
        l_shape = {**item("locked", 420), "cells": [[0, 0], [0, 1], [1, 0]]}
        twin = {**l_shape, "id": "other", "value": 999}
        data = replay([l_shape, twin, item("token", 10), item("excluded", 100)],
                      frames=[{"marks": [{"row": 1, "col": 1, "item_id": "locked"}]}])
        data["settings"].update(rows=2, prefix=False, exclude={"ids": ["excluded"]})
        result = inspect_combinations(data, 0, [[1, 2], [2, 1], [2, 2]])
        self.assertTrue(result["complete"])
        possibilities = {(identities(row), row["selected_value"], row["board_value"]) for row in result["combinations"]}
        self.assertEqual(possibilities, {(("locked", "locked", "token"), 430, 430),
                                         (("locked", "locked", None), 420, 420)})
        one = inspect_cell(data, 0, 2, 1, 2)
        self.assertEqual([(p["id"], p["witness"]["row"], p["witness"]["col"]) for p in one["proven"]],
                         [("locked", 1, 1)])
        self.assertEqual(one["empty"], "excluded")
