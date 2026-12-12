import unittest
from unittest.mock import patch

from PIL import Image

from auction import live, vision


def stage(*texts):
    clues = []
    for card, text in enumerate(texts, 1):
        clues.extend(vision.observed_clues(text, {"phase": "purchase", "card": card}))
    return {"phase": "purchase", "phase_text": "线索购买", "raw": "\n".join(texts),
            "clues": clues, "warnings": []}


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (80, 45))
        self.game = live.LiveRound({"profile": {}, "replay": {
            "settings": {"rows": 1, "cols": 4},
            "catalog": [{"id": "x", "width": 1, "height": 1, "rarity": "C", "category": "战术装备",
                         "value": 100}],
            "frames": [{"clues": [{"kind": "value", "value": 999}]}]}}, {})

    def read(self, first, second=None):
        return self.game.observe(first, second or first, self.image, 1.5)

    def grade_card(self, direct=True):
        q = stage("所有C级藏品的总占格数为2格。")
        q["confirmed_cards"] = [{"card":1,"raw":q["clues"][0]["raw"],"directCells":direct}]
        self.game.profile.update(reference=[80,45],clues={"region":[0,0,80,45]})
        return q

    def test_single_acquired_grade_card_agrees_with_source(self):
        q = self.grade_card()
        with patch.object(vision,"native_card_lines",return_value=[q["raw"]]):
            clue = self.read(stage(),q)["clues"][0]
        self.assertTrue(clue["enabled"])
        self.assertEqual(clue["source"]["textEvidence"]["method"],"same_frame_native")
        self.assertIsNone(self.read(stage(),q))

    def test_native_fallback_cannot_confirm_itself(self):
        q = self.grade_card(False)
        with patch.object(vision,"native_card_lines",return_value=[q["raw"]]):
            self.assertFalse(self.read(stage(),q)["clues"][0]["enabled"])
        with patch.object(vision,"native_card_lines",return_value=[q["raw"],q["raw"]]):
            self.assertTrue(self.read(stage(),q)["clues"][0]["enabled"])

    def test_single_grade_conflict_stays_pending(self):
        q = self.grade_card()
        with patch.object(vision,"native_card_lines",return_value=[q["raw"],q["raw"].replace("2","3")]):
            self.assertFalse(self.read(stage(),q)["clues"][0]["enabled"])
        with patch.object(vision,"native_card_lines") as check:
            self.assertIsNone(self.read(stage(q["raw"].replace("2","3")),q))
            check.assert_not_called()

    def test_layout_timeout_retries_fit_without_disabling_a_valid_clue(self):
        q = stage("所有藏品总件数为2")
        self.game.replay["settings"]["valuation_prior"] = "rich_layout"
        with patch.object(live.valuation,"solve_frame",side_effect=[
                {"estimate":{"status":"UNKNOWN"}},{"estimate":{"status":"ESTIMATED","value":200}}]) as solve:
            frame = self.read(q)
        self.assertTrue(frame["clues"][0]["enabled"])
        self.assertEqual(solve.call_args.args[0]["settings"]["valuation_prior"], "rich_split")
        self.assertEqual(self.game.replay["settings"]["valuation_prior"], "rich_layout")
        self.assertTrue(self.game.latest["estimate"]["layout_timeout"])

    def test_incremental_estimate_and_duplicate_cards(self):
        two = stage("所有藏品总件数为2")
        self.assertTrue(self.read(two)["clues"][0]["enabled"])
        self.assertEqual(self.game.latest["estimate"]["value"], 200)
        self.assertIsNone(self.read(two))
        frame = self.read(stage("所有藏品总件数为2", "所有藏品总价值为200"))
        self.assertEqual(len(frame["clues"]), 1)
        self.assertEqual(len(self.game.replay["frames"]), 2)
        self.assertTrue(frame["image"].startswith("data:image/jpeg;base64,"))

    def test_disagreement_requires_later_corroboration(self):
        two, three = stage("所有藏品总件数为2"), stage("所有藏品总件数为3")
        self.assertFalse(self.read(two, three)["clues"][0]["enabled"])
        self.assertIsNone(self.game.latest)
        self.assertIsNone(self.read(two, three))
        self.assertTrue(self.read(three)["clues"][0]["enabled"])
        self.assertEqual(len(self.game.pending), 0)

    def test_conflict_keeps_last_price_and_preserves_other_cards(self):
        self.read(stage("所有藏品总件数为2"))
        latest = self.read(stage("所有藏品总价值为300", "所有藏品平均价值为100.00"))
        self.assertEqual([c["enabled"] for c in latest["clues"]], [False, True])
        self.assertEqual(self.game.latest["estimate"]["value"], 200)
        self.assertIsNone(self.read(stage("所有藏品总价值为300")))

    def test_position_clues_stay_pending_and_rounds_do_not_mix(self):
        scan = stage("显示所有藏品的轮廓")
        self.assertFalse(self.read(scan)["clues"][0]["enabled"])
        self.assertIsNone(self.read(scan))
        self.assertIsNone(self.game.latest)
        self.assertEqual(len(self.game.replay["frames"]), 1)

    def test_rush_and_final_titles_are_distinct(self):
        for mask, expected in ((live.RUSH_MASK, False), (live.FINAL_MASK, True)):
            title = Image.new("RGB", (52, 15))
            title.paste((245, 210, 45), (0, 0, 52, 15), Image.fromarray((mask * 255).astype("uint8")))
            self.assertEqual(live.final_title(title), expected)


if __name__ == "__main__":
    unittest.main()
