from decimal import Decimal, ROUND_HALF_UP
from itertools import product
import unittest

from auction import solver


def amount(total, units):
    return str((Decimal(total) / units).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def collection(key, category, grade, price, width=1):
    return {"id": key, "category": category, "rarity": grade, "value": price, "width": width, "height": 1}


class JointScopeTests(unittest.TestCase):
    def test_closed_average_retains_exactly_the_combinations_at_known_origins(self):
        goods = [collection(grade+str(price), "服饰", grade, price)
                 for grade, prices in (("C", (4, 5)), ("A", (11, 12)), ("S", (13, 15, 17)))
                 for price in prices]
        marks = [{"row": 1, "col": col, "rarity": grade} for col, grade in enumerate("CAS", 1)]
        domains = [[i for i in goods if i["rarity"] == g] for g in "CAS"]
        arrangements = list(product(*domains))
        prices = {amount(sum(i["value"] for i in row), 3) for row in arrangements}
        for value in sorted(prices):
            clue = {"kind": "average", "value": value, "where": {"categories": ["服饰"]}}
            answers = [row for row in arrangements if amount(sum(i["value"] for i in row), 3) == value]
            replay = {"catalog": goods, "settings": {"rows": 1, "cols": 3, "prefix": False},
                      "frames": [{"marks": marks, "clues": [clue]}]}
            for col in (1, 2, 3):
                expected = {row[col-1]["id"] for row in answers}
                with self.subTest(value=value, col=col):
                    fast = solver.preview_cell(replay, 0, 1, col)
                    exact = solver.inspect_cell(replay, 0, 1, col, 1)
                    self.assertEqual({i["id"] for i in fast["unresolved"]}, expected)
                    self.assertFalse(exact["unresolved"])
                    self.assertEqual({i["id"] for i in exact["proven"]}, expected)

    def test_optional_members_nested_totals_and_scoped_extreme_keep_every_witness(self):
        # Some items outside the mean's category have a larger price or grade. Both
        # the number of contributing origins and the places holding the maximum vary.
        domains = [
            [collection("a","服饰","C",2), collection("b","服饰","C",8), collection("c","物资","C",15)],
            [collection("d","物资","A",5,2), collection("e","服饰","A",10,2), collection("f","服饰","A",18,2)],
            [collection("g","服饰","S",10), collection("h","物资","S",22), collection("i","服饰","S",15)]
        ]
        catalog = sum(domains, [])
        positions = (1, 2, 4)
        marks = [{"row":1, "col":col, "rarity":group[0]["rarity"], "width":group[0]["width"], "height":1}
                 for col, group in zip(positions, domains)]
        groups = {}
        for arrangement in product(*domains):
            scoped = [i for i in arrangement if i["category"] == "服饰"]
            if not scoped:
                continue
            highest = max("CBASZ".index(i["rarity"]) for i in scoped)
            witness_prices = {i["value"] for i in scoped if "CBASZ".index(i["rarity"]) == highest}
            for denom in ("per_cell", "per_item"):
                units = sum(i["width"] for i in scoped) if denom == "per_cell" else len(scoped)
                price = sum(i["value"] for i in scoped)
                for sample_price in witness_prices:
                    signature = (denom, amount(price, units), len(scoped), sample_price)
                    groups.setdefault(signature, []).append(arrangement)
        scope = {"categories":["服饰"]}
        for (metric, mean, count, sample), boards in groups.items():
            clues = [{"kind":"average","metric":metric,"value":mean,"where":scope},
                     {"kind":"count","value":3}, {"kind":"count","value":count,"where":scope},
                     {"kind":"extreme","metric":"rarity","sample_metric":"value","value":sample,"where":scope}]
            replay = {"catalog":catalog, "settings":{"rows":1,"cols":4,"prefix":False},
                      "frames":[{"marks":marks,"clues":clues}]}
            for index, col in enumerate(positions):
                expected = {row[index]["id"] for row in boards}
                preview = solver.preview_cell(replay, 0, 1, col)
                with self.subTest(mean=mean, metric=metric, count=count, sample=sample, col=col):
                    self.assertTrue(expected <= {i["id"] for i in preview["unresolved"]})

    def test_incomplete_origin_set_does_not_consume_unseen_contribution(self):
        choices = {(1,1):[{"id":"a"},{"id":"x"}], (1,2):[{"id":"b"}]}
        costs = {"a":(1,4), "x":(1,9), "b":(1,8)}
        # A third origin can explain the remaining difference. The rule is usable
        # as an exact division into these two pools only when those pools exhaust it.
        self.assertFalse(solver.prune_closed_scope(choices,costs,0b111,3,[(3,25)]))
        self.assertEqual([i["id"] for i in choices[1,1]], ["a","x"])
