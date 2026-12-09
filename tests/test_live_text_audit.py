import unittest

from auction import audit_text


class ArchivedBodyTests(unittest.TestCase):
    def setUp(self):
        self.text = "本场藏品的最高品质为S。"
        catalog = [
            {"id": rank, "width": 1, "height": 1, "value": price, "category": "工业物资", "rarity": rank}
            for rank, price in [("A", 100), ("S", 200), ("Z", 300)]
        ]
        self.frames = [
            {
                "id": str(n),
                "time": n,
                "phase": "purchase",
                "clues": [],
                "marks": [],
                "yeSkill": {"currentRound": 1},
            }
            for n in (1, 2, 3)
        ]
        self.payload = {
            "profile": {"clues": {}},
            "replay": {"settings": {"rows": 1, "cols": 2}, "catalog": catalog, "frames": self.frames},
        }

    def observation(self, index, digest, round_=1):
        return {
            "index": index,
            "at": index + 1,
            "round": round_,
            "phase": "purchase",
            "digest": digest,
            "cards": [{"card": 1, "raw": self.text}],
        }

    def rows(self, reads):
        return audit_text.run_match(self.payload, reads, False)["cards"]

    def test_two_photos_activate_unbound_maximum_at_the_second_read(self):
        (row,) = self.rows([self.observation(0, "a"), self.observation(1, "b")])
        self.assertEqual((row["pair"], row["adopted_at"]), ([1, 2], 2))
        self.assertEqual(row["delta"]["examples"], ["Z"])
        self.assertEqual(row["delta"]["before"] - row["delta"]["after"], 1)

    def test_duplicate_interrupted_and_unacquired_readings_do_not_enable_rule(self):
        for reads in (
            [self.observation(0, "a"), self.observation(1, "a")],
            [self.observation(0, "a"), self.observation(2, "b")],
            [{"index": 0, "at": 1, "phase": "purchase", "cards": []}, self.observation(1, "b")],
        ):
            (row,) = self.rows(reads)
            self.assertNotIn("adopted", row)

    def test_user_disabled_rule_is_preserved(self):
        self.frames[0]["clues"] = [
            {
                "kind": "note",
                "text": self.text,
                "enabled": False,
                "reviewed": True,
                "source": {"phase": "purchase", "card": 1},
            }
        ]
        (row,) = self.rows([self.observation(0, "a"), self.observation(1, "b")])
        self.assertNotIn("adopted", row)

    def test_extreme_ties_and_cell_weighted_average_are_scored_independently(self):
        items = [
            {"id": "a", "rarity": "S", "area": 1, "value": 100},
            {"id": "b", "rarity": "S", "area": 2, "value": 300},
        ]
        self.assertTrue(
            audit_text.matches_answer(
                {"kind": "extreme", "metric": "rarity", "sample_metric": "area", "value": 2}, items
            )
        )
        self.assertTrue(
            audit_text.matches_answer({"kind": "average", "metric": "per_cell", "value": 133.33}, items)
        )
        self.assertFalse(audit_text.matches_answer({"kind": "average", "value": 133.33}, items))
        self.assertEqual(
            audit_text.global_counterexamples(
                {i["id"]: i for i in items},
                [{"kind": "extreme", "metric": "rarity", "sample_metric": "area", "value": 1}],
                3,
            )["正文极值上限"],
            set(),
        )


if __name__ == "__main__":
    unittest.main()
