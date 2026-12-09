import unittest

from auction import audit_rounds, solver


class AuditTest(unittest.TestCase):
    def test_settlement_is_never_input_to_the_prefix(self):
        frames = [
            {"phase":"board","time":1,"marks":[{"row":1,"col":1,"category":"工业物资","category_verified_at":2}]},
            {"phase":"board","time":2,"marks":[]},
            {"phase":"settlement","time":3,"marks":[{"item_id":"answer"}]},
        ]
        payload = {"replay":{"settings":{},"catalog":[],"settlement":{"value":100},"frames":frames}}
        seen = []
        for replay,frame,turn,tracker in audit_rounds.replay_prefixes(payload):
            self.assertNotIn("settlement",replay)
            seen.append([m for f in replay["frames"] for m in f["marks"]])
        self.assertEqual(seen,[[],frames[0]["marks"]])

    def test_local_and_joint_contradictions_are_distinguished(self):
        catalog = [{"id":"a","width":1,"height":1,"value":10,"category":"工业物资","rarity":"S"},
                   {"id":"b","width":1,"height":1,"value":5,"category":"工业物资","rarity":"A"}]
        replay = {"settings":{"rows":1,"cols":1},"catalog":catalog,"frames":[{"marks":[],"clues":[]}]}
        items = solver.available_catalog(replay,replay["settings"])
        answer = [{"row":1,"col":1,"item_id":"a"}]
        def result():
            return audit_rounds.score(replay,answer,items)
        self.assertEqual(result()["board"],"compatible")
        # Either catalog ID fits locally, but a one-cell board cannot hold two pieces.
        replay["frames"][0]["clues"] = [{"kind":"count","value":2}]
        self.assertEqual((result()["board"],result()["excluded"]),("incompatible",[]))
        replay["frames"][0]["marks"] = [{"row":1,"col":1,"rarity":"A"}]
        self.assertEqual(result()["excluded"][0]["item_id"],"a")
