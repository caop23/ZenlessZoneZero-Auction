import unittest
from unittest.mock import patch

from auction import audit_candidates as audit, solver


class CandidateAuditTest(unittest.TestCase):
    def setUp(self):
        self.settings = {"rows":1,"cols":3}
        self.items = solver.available_catalog({"catalog":[
            {"id":"a","width":1,"height":1,"value":40,"rarity":"S","category":"工业物资"},
            {"id":"b","width":1,"height":1,"value":20,"rarity":"S","category":"工业物资"}]},self.settings)
        self.clues = [{"kind":"value","where":{"categories":["工业物资"]},"value":50}]
        self.marks = {(1,1):{"item_id":"a"}}

    def test_replacement_and_another_valid_origin(self):
        # A 20-value item at a different origin plus the known 40 exceeds 50.
        # A clicked option with even one origin escaping this proof is not counted.
        def options(items, owners, choices, restricted, rows, cols, r, c):
            return {"b": [(1,1),(1,2)] if c==1 else [(1,c)]}
        with patch.object(solver,"cell_options",side_effect=options):
            counts = audit.score(self.items,self.settings,self.marks,self.clues)["counts"]
        self.assertEqual(counts,{"shown":3,"combined":2,"value":2})

    def test_unknown_category_does_not_consume_scope_budget(self):
        marks = {(1,1):{"rarity":"S","width":1,"height":1}}
        self.assertEqual(audit.confirmed_minimums(self.clues[0],marks,self.items),(0,{}))
