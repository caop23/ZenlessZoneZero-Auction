from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ortools.sat.python import cp_model

from auction import solver, valuation
from auction import warehouse_prior
from auction.linear_bounds import packing_bounds
from auction.price_lattice import counts_for_value
from auction.replay_library import ReplayLibrary
from auction.valuation_samples import verified_sample, video_match_key


def item(key, price, grade="A", width=1, height=1):
    return {"id": key, "category": "test", "rarity": grade, "value": price,
            "width": width, "height": height}


class WarehouseExtentTests(unittest.TestCase):
    def setUp(self):
        self.replay = {
            "settings": {"rows": 10, "cols": 12, "valuation_prior": "rich"},
            "catalog": [item("small", 100), item("wide", 300, width=2)],
            "frames": [{"marks": [{"row": n//12+1, "col": n%12+1, "item_id": "wide"}
                                  for n in range(0, 94, 2)]}],
        }

    def test_packed_prefix_is_a_revisable_price_not_a_proof(self):
        r = self.replay
        r["frames"].append({"marks":[{"row": 9, "col": 1, "item_id": "small"}]})
        first = valuation.cached_estimate(r, 0)
        self.assertEqual((first["extent_basis"], first["cells"], first["hidden_value"]), ("packed",94,0))
        self.assertEqual(first["value"], 47*300)
        self.assertTrue(solver.preview_cell(r, 0, 8, 11)["unresolved"])
        self.assertTrue(solver.inspect_cell(r, 0, 8, 11, 2)["proven"])
        after = valuation.cached_estimate(r, 1)
        self.assertIsNone(after["extent_basis"])
        self.assertGreaterEqual(after["cells"], 97)
        self.assertFalse(r["frames"][0].get("clues"))
        r["frames"][0]["clues"] = [{"kind":"note", "text":"备注"}]
        self.assertEqual(valuation.estimate(r, 0)["value"], first["value"])

    def test_layout_and_scenarios_follow_the_pricing_scope(self):
        r = self.replay
        r["settings"]["valuation_prior"] = "rich_layout"
        result = valuation.estimate(r, 0, 2)
        self.assertEqual((result["cells"],result["hidden_value"]), (94,0))
        sample = valuation.distribution(r, 0, 2)
        self.assertEqual((sample["min"], sample["max"]), (47*300, 47*300))

    def test_dark_tail_is_not_empty_by_default(self):
        r = self.replay
        for key,extra in [("count", 48), ("value", 47*300+100)]:
            r["frames"][0]["clues"] = [{"kind":key, "value":extra}]
            result = valuation.estimate(r, 0)
            self.assertIsNone(result["extent_basis"])
            self.assertGreater(result["hidden_value"], 0)
        del r["frames"][0]["clues"]
        r["settings"]["prefix"] = False
        self.assertIsNone(valuation.estimate(r, 0)["extent_basis"])
        r["settings"]["prefix"] = True
        marks = r["frames"][0]["marks"]
        marks[-1] = {"row":8, "col":9, "outline":"dashed", "width":1, "height":1}
        self.assertIsNone(valuation.estimate(r, 0)["extent_basis"])
        marks.pop(1)
        self.assertIsNone(valuation.estimate(r, 0)["extent_basis"])

    def test_explicit_boundary_applies_to_the_whole_shape(self):
        r = self.replay
        r["frames"] = [{"clues":[{"kind":"cells","value":94}]}]
        for query in (solver.preview_cell, lambda *args: solver.inspect_cell(*args, 2)):
            result = query(r, 0, 8, 11)
            self.assertFalse(result["proven"] + result["unresolved"])
        self.assertEqual(solver.preview_cell(r,0,8,10)["empty"], "excluded")
        # A wide item may end on C10 but cannot start there.
        r["frames"][0]["marks"] = [{"row":8, "col":10, "outline":"dashed"}]
        self.assertEqual([i["id"] for i in solver.preview_cell(r,0,8,10)["unresolved"]], ["small"])
        self.assertEqual(valuation.estimate(r,0)["extent_basis"], "clue")
        r["settings"]["prefix"] = False
        self.assertTrue(solver.preview_cell(r,0,8,11)["unresolved"])

    def test_partial_rich_board_dampens_but_preserves_hidden_area(self):
        r = self.replay
        r["frames"][0]["marks"] = r["frames"][0]["marks"][::2]
        with patch.object(valuation, "SETTLEMENTS", {"other": {("A", 2): [300]*55}}):
            result = valuation.estimate(r, 0)
        self.assertIsNone(result["extent_basis"])
        self.assertGreater(result["hidden_value"], 0)
        self.assertGreaterEqual(result["cells"], 94)
        self.assertLess(result["area_target"], 105)

    def test_only_exhaustive_totals_define_a_hard_limit(self):
        partial = [{"kind":"cells","value":94 if q=="A" else 0, "where":{"rarities":[q]}}
                   for q in solver.RARITIES]
        self.assertIsNone(solver.prefix_limit({},partial[:-1],120))
        self.assertIsNone(solver.prefix_limit({},partial[:-1]+[partial[0]],120))
        self.assertEqual(solver.prefix_limit({},partial,120),94)
        partial[0]["where"]["categories"] = ["test"]
        self.assertIsNone(solver.prefix_limit({},partial,120))


class ReferenceTests(unittest.TestCase):
    def test_distribution_preserves_fixed_art_and_ignores_later_frames(self):
        replay = {"settings":{"rows":1,"cols":2,"valuation_prior":"catalog"},
                  "catalog":[item("low",10),item("high",90)],
                  "frames":[{"marks":[{"row":1,"col":1,"item_id":"low"}],
                             "clues":[{"kind":"cells","value":2}]},
                            {"clues":[{"kind":"value","value":100}]}]}
        first = valuation.distribution(replay,0)
        self.assertEqual((first["count"],first["min"],first["max"]), (2,20,100))
        self.assertEqual(replay["settings"]["valuation_prior"], "catalog")
        fixed = valuation.distribution(replay,1)
        self.assertEqual((fixed["count"],fixed["min"],fixed["max"]), (1,100,100))
        replay["frames"][1]["clues"][0]["value"] = 180
        self.assertEqual(valuation.distribution(replay,1)["status"], "INFEASIBLE")

    def test_hidden_grade_proofs_and_whole_layout(self):
        from auction.feasible_warehouse import check_hidden_grade
        replay = {"settings":{"rows":1,"cols":2,"valuation_prior":"rich_layout"},
                  "catalog":[item("gold",500,"S"),item("cheap",10,"B")],
                  "frames":[{"marks":[{"row":1,"col":1,"rarity":"S"}],
                             "clues":[{"kind":"cells","where":{"rarities":["S"]},"value":1},
                                      {"kind":"cells","value":2}]}]}
        cases = check_hidden_grade(replay,0,"S",2)
        self.assertEqual(cases["present"]["status"],"INFEASIBLE")
        self.assertEqual(cases["absent"]["hidden_value"],10)
        estimate = valuation.estimate(replay,0,2)
        self.assertEqual(estimate["value"],510)
        self.assertEqual(sum(p["value"] for p in estimate["layout"]),510)
        self.assertEqual(estimate["known_value"],500)
        replay["frames"][0]["marks"][0].pop("rarity")
        mixed = check_hidden_grade(replay,0,"S",2)
        self.assertTrue(all(r.get("layout") for r in mixed.values()))

    def test_rich_split_excludes_own_match_in_both_components(self):
        own_key = valuation.sample_identity("test-match")
        replay = {"videoMatch": "test-match", "settings": {"valuation_prior": "rich_split",
                  "rows": 10, "cols": 12}, "catalog": [item("a", 100), item("z", 1000, "Z")],
                  "frames": [{"marks": [{"row": 1, "col": 1, "item_id": "z"}]}]}
        other = {("A", 1): [100]*12, ("Z", 1): [1000]}
        with patch.object(valuation, "SETTLEMENTS", {"other": other}):
            expected = valuation.estimate(replay, 0)
            actual = valuation.estimate(replay, 0, additional_samples={own_key: {("Z",1): [1000]*99}})
        self.assertEqual(actual["prior_rounds"], 1)
        for field in ("known_value", "hidden_value", "value"):
            self.assertEqual(actual[field], expected[field])
        self.assertEqual(actual["known_value"], 1000)

    def test_visible_grade_is_discounted_only_for_remaining_stock(self):
        catalog = {i: {"id": i, "rarity": i} for i in ("S","C")}
        original = {"S": 1., "C": 1.}
        weights = warehouse_prior.remaining_weights(catalog, original, {(1,1): [catalog["S"]]},
                                                    original, [{("S",1): [800], ("C",1): [3]}])
        self.assertEqual(weights, {"S": .1, "C": 1.})
        self.assertEqual(original, {"S": 1., "C": 1.})

    def test_point_respects_adopted_clues_and_ignores_future_clues(self):
        replay = {
            "settings": {"rows": 1, "cols": 3},
            "catalog": [item(str(i), 100 + i) for i in range(8)] + [item("rare", 9500, "Z")],
            "frames": [
                {"clues": [
                    {"kind": "count", "value": 2},
                    {"kind": "value", "value": 19999, "enabled": False},
                ]},
                {"clues": [{"kind": "value", "value": 205}]},
            ],
        }
        more = valuation.estimate(replay, 0, 2)
        self.assertLess(more["value"], 5000)
        self.assertGreater(more["value"], 205)
        self.assertLess(more["high"], 19000)
        limited = valuation.solve_frame(replay, 1, 2, proof=False)
        estimate = limited["estimate"]
        self.assertEqual((estimate["low"], estimate["value"], estimate["high"]), (205, 205, 205))
        self.assertEqual(limited["lower"]["status"], "NOT_REQUESTED")

    def test_targeted_maximum_restricts_unseen_grades(self):
        catalog = [item("a", 50), item("b", 100), item("z", 60000, "Z")]
        frame = {"clues": [
            {"kind": "count", "value": 2},
            {"kind": "extreme", "metric": "rarity", "sample_metric": "value",
             "value": 100, "targets": [[1, 2]]},
        ]}
        replay = {"settings": {"rows": 1, "cols": 2}, "catalog": catalog, "frames": [frame]}
        result = valuation.estimate(replay, 0, 2)
        self.assertEqual((result["low"], result["high"]), (150, 200))
        self.assertGreaterEqual(result["value"], 150)

    def test_mean_retains_price_lattice_and_impossible_group(self):
        catalog = [item("low", 50), item("high", 100)]
        frame = {"clues": [{"id": "mean", "kind": "average", "value": "66.67"}]}
        replay = {"settings": {"rows": 1, "cols": 3}, "catalog": catalog, "frames": [frame]}
        estimate = valuation.estimate(replay, 0, 2)
        self.assertEqual(estimate["value"], 200)
        self.assertEqual(estimate["mean_tables"], [{"id": "mean", "pairs": [(3, 200)]}])
        frame["clues"][0]["where"] = {"categories": ["missing"]}
        self.assertEqual(valuation.estimate(replay, 0, 2)["status"], "INFEASIBLE")

    def test_repeated_prices_keep_only_reachable_counts_and_averages(self):
        self.assertEqual(solver.average_pairs("200", 4, [100, 300]), [(2, 400), (4, 800)])
        self.assertEqual(solver.average_pairs("150", 3, [100, 300]), [])
        self.assertEqual(counts_for_value(5, 5, [2, 3, 7]), [2])
        self.assertEqual(counts_for_value(0, 2, [0, 3, 7]), [0, 1, 2])

    def test_affine_price_lattice_handles_large_scale_difference(self):
        replay = {
            "settings": {"rows": 2, "cols": 4},
            "catalog": [item("cheap", 1), item("expensive", 9_999_999_999, width=2)],
            "frames": [{"marks": [{"row": 2, "col": 3, "item_id": "expensive"}], "clues": [
                {"kind": "cells", "where": {"areas": [1]}, "value": 6},
                {"kind": "average", "value": "1428571429.29"},
            ]}],
        }
        estimate = valuation.estimate(replay, 0, 2)
        self.assertEqual(estimate["status"], "ESTIMATED")
        self.assertEqual(estimate["value"], 10_000_000_005)

    def test_prior_excludes_same_match_and_is_specific_to_the_venue(self):
        identity = "sample.mp4|123|4|1"
        digest = sha256(identity.encode()).hexdigest()[:24]
        samples = {digest: {("Z", 3): [999]}, "other": {("S", 2): [100, 150]}}
        with patch.object(valuation, "SETTLEMENTS", samples):
            replay = {"videoMatch": identity, "settings": {}}
            observed, prices, _ = valuation.select_prior(replay, 10, 12)
            self.assertEqual(observed, [4])
            self.assertEqual(prices, {("S", 2): {100: 1, 150: 1}})
            self.assertEqual(valuation.select_prior({}, 10, 12), ((), {}, ()))
            replay["settings"]["valuation_prior"] = "catalog"
            self.assertEqual(valuation.select_prior(replay, 10, 12), ((), {}, ()))
            replay["settings"]["valuation_prior"] = "rich"
            self.assertEqual(valuation.select_prior(replay, 2, 2), ((), {}, ()))

    def test_item_calibrated_price_smoothing(self):
        items = [dict(id=name, rarity="S", area=2, value=value)
                 for name, value in [("cheap", 100), ("rare", 10_000)]]
        observations = {("S", 2): {100: 2, 10_000: 1}}
        weights = valuation.catalog_weights(items, observations, item_calibrated=True)
        self.assertAlmostEqual(weights["cheap"] / weights["rare"], 50 / 49)
        original = valuation.catalog_weights(items, observations)
        self.assertGreater(original["cheap"] / original["rare"], 50 / 49)

    def test_prior_prefers_similar_occupancy_inside_a_broad_weight_floor(self):
        self.assertGreater(valuation.sample_weight(108, 28, 106, {"count": 28}),
                           valuation.sample_weight(88, 28, 106, {"count": 28}))
        self.assertGreater(valuation.sample_weight(88, 28, 0, {"cells": 90}),
                           valuation.sample_weight(108, 28, 0, {"cells": 90}))
        self.assertGreaterEqual(valuation.sample_weight(88, 28, 120, {"count": 120}), .2)

    def test_fitted_interval_only_uses_space_left_by_known_placements(self):
        catalog = [item("big", 4000, width=2, height=2), item("small", 100)]
        frame = {"marks": [{"row": 1, "col": 2, "item_id": "big"}]}
        replay = {"settings": {"rows": 2, "cols": 3}, "catalog": catalog, "frames": [frame]}
        result = valuation.estimate(replay, 0, 2)
        self.assertEqual((result["low"], result["value"], result["high"]), (4200, 4200, 4200))

    def test_api_cache_ignores_notes_and_separates_changed_hard_evidence(self):
        replay = {"settings": {"rows": 1, "cols": 2}, "catalog": [item("x", 117), item("y", 243)],
                  "frames": [{"clues": [{"kind": "count", "value": 1}]},
                             {"clues": [{"kind": "note", "text": "memo"}]},
                             {"clues": [{"kind": "value", "value": 117}]}]}
        first = valuation.solve_frame(replay, 0, 1, proof=False, use_cache=True)
        again = valuation.solve_frame(replay, 1, 1, proof=False, use_cache=True)
        narrowed = valuation.solve_frame(replay, 2, 1, proof=False, use_cache=True)
        self.assertEqual(again["estimate"]["value"], first["estimate"]["value"])
        self.assertTrue(again["estimate"]["cached"])
        self.assertEqual(narrowed["estimate"]["value"], 117)
        self.assertFalse(narrowed["estimate"].get("cached", False))

    def test_large_palette_compresses_prices_without_losing_a_known_identity(self):
        catalog = [item(str(price), price) for price in range(1, 1401)]
        replay = {"settings": {"rows": 1, "cols": 2}, "catalog": catalog,
                  "frames": [{"marks": [{"row": 1, "col": 1, "item_id": "1377"}]}]}
        result = valuation.estimate(replay, 0, 2)
        self.assertEqual(result["status"], "ESTIMATED")
        self.assertEqual(result["known_value"], 1377)
        self.assertGreater(result["price_buckets"], 0)
        self.assertEqual(result["area_capacity"], 2)

    def test_price_bands_keep_a_single_expensive_tail_out_of_cheap_pieces(self):
        prices = [*range(100, 1500), 10**10]
        bands = valuation.price_bands(prices)
        self.assertEqual(bands[-1], [10**10])
        self.assertEqual([price for band in bands for price in band], prices)
        self.assertLessEqual(len(bands), valuation.MAX_PRICE_BUCKETS)

    def test_shape_support_detects_gap_in_required_prefix(self):
        replay = {"settings": {"rows": 1, "cols": 3}, "catalog": [item("long", 100, width=2)],
                  "frames": [{"marks": [{"row": 1, "col": 2, "item_id": "long"}]}]}
        self.assertEqual(valuation.estimate(replay, 0, 2)["status"], "INFEASIBLE")
        replay["settings"]["prefix"] = False
        self.assertEqual(valuation.estimate(replay, 0, 2)["value"], 100)


class PackingTests(unittest.TestCase):
    def test_factorized_endpoints_and_witnesses_respect_clue_only_anchors(self):
        replay = {
            "settings": {"rows": 2, "cols": 3},
            "catalog": [item("small", 20), item("red", 90, "Z", width=2),
                        item("green", 60, "C", height=2), item("rare", 110, "Z")],
            "frames": [{"clues": [
                {"kind": "count", "value": 3},
                {"kind": "all", "where": {"ids": ["red"]}, "value": 1, "targets": [[1, 2]]},
                {"kind": "extreme", "metric": "value", "targets": [[1, 2]]},
            ]}],
        }
        direct = solver.Warehouse(replay, 0, compact=True)
        factored = solver.solve_frame(replay, 0, 2)
        for label, maximize in (("lower", False), ("upper", True)):
            end = factored[label]
            expected = solver.endpoint(direct, maximize, 2)
            self.assertEqual(end["status"], "OPTIMAL")
            self.assertEqual(end["outer"], expected["outer"])
            self.assertEqual(end["value"], sum(piece["value"] for piece in end["layout"]))
            self.assertEqual(len(end["layout"]), 3)
            anchored, = [piece for piece in end["layout"] if piece["row"] == 1 and piece["col"] == 2]
            self.assertEqual(anchored["id"], "red")
            self.assertEqual(sum(piece["id"] == "red" for piece in end["layout"]), 1)
            self.assertLessEqual(max(piece["value"] for piece in end["layout"]), 90)

    def test_lp_certificate_rounds_to_safe_integer_bounds(self):
        box = cp_model.CpModel()
        count = box.new_int_var(0, 10, "count")
        active = box.new_bool_var("clue")
        box.add_assumption(active)
        box.add(5 <= 3 * count).only_enforce_if(active)
        box.add(3 * count <= 10)
        interval = packing_bounds(box, {count.index: 1}, ("lower", "upper"), 1)
        self.assertEqual((interval["lower"]["outer"],interval["upper"]["outer"]), (2, 3))


class SettlementTests(unittest.TestCase):
    def setUp(self):
        self.source = {"name": "settlement.mp4", "bytes": 100, "modified": 41, "match": 1}
        self.replay = {
            "title": "Sample", "videoMatch": video_match_key(self.source),
            "catalog": [item("long", 100, "S", width=2), item("single", 80, "A")],
            "frames": [{"id": "finish", "marks": [{"row": 1, "col": 1, "item_id": "long"},
                                                 {"row": 1, "col": 3, "item_id": "single"}]}],
            "settlement": {"value": 180, "use_for_prior": True, "frame_id": "finish"},
        }

    def test_archived_samples_follow_current_replay_revision_and_exclude_self(self):
        key = sha256(self.replay["videoMatch"].encode()).hexdigest()[:24]
        with TemporaryDirectory() as directory:
            library = ReplayLibrary(Path(directory)/"library.sqlite3")
            payload = {"replay": self.replay}
            saved = library.save(self.source, payload, [], None)
            samples = library.valuation_samples()
            self.assertEqual(samples, {key: {("A", 1): [80], ("S", 2): [100]}})
            self.assertEqual(valuation.select_prior(self.replay, 10, 12, additional_samples=samples)[0],
                             valuation.select_prior({"settings": {"valuation_prior": "rich"}}, 10, 12)[0])
            self.assertEqual(library.get(saved["id"])["payload"]["replay"]["settlement"]["value"], 180)
            self.replay["settlement"]["value"] = 700
            updated = library.save(self.source, payload, [], None, saved["id"], saved["revision"])
            self.assertEqual(library.valuation_samples(), {})
            self.assertIn("合计 180", updated["valuation_sample_error"])
            self.assertEqual(library.get(saved["id"])["payload"]["replay"]["settlement"]["value"], 700)

    def test_full_board_calibration_requires_identity_geometry_and_value(self):
        self.assertEqual(verified_sample(self.replay), {("A", 1): [80], ("S", 2): [100]})
        mark = self.replay["frames"][0]["marks"][1]
        mark["col"] = 2
        with self.assertRaisesRegex(ValueError, "重叠"):
            verified_sample(self.replay)
        mark["col"] = 4
        with self.assertRaisesRegex(ValueError, "空格"):
            verified_sample(self.replay)
        mark["col"] = 3
        del mark["item_id"]
        with self.assertRaisesRegex(ValueError, "绑定"):
            verified_sample(self.replay)


if __name__ == "__main__":
    unittest.main()
