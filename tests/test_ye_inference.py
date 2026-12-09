import unittest

from auction.ye_inference import resolve_items


class InferenceTests(unittest.TestCase):
    def setUp(self):
        self.catalog = [{"category": c, "rarity": r, "width": w, "height": h} for c,r,w,h in
                        [("战术装备","A",1,2),("日用服饰","A",1,2),("日用服饰","C",3,1),
                         ("工业物资","C",3,1),("战术装备","C",2,1)]]

    def test_evidence_intersection_preserves_orientation_and_known_axes(self):
        marks = [{"row":1,"col":1,"width":1,"height":2,"rarity":"A"},
                 {"row":2,"col":4,"width":3,"rarity":"C"}]
        self.assertEqual(set(resolve_items(marks[:1],self.catalog)),{"日用服饰","战术装备"})
        self.assertEqual(resolve_items(marks,self.catalog),("日用服饰",))
        marks[0]["width"],marks[0]["height"] = 2,1
        self.assertEqual(resolve_items(marks,self.catalog),())

    def test_dashed_chip_and_irregular_catalog_cells(self):
        # Fixed-orientation dimensions are derived from actual catalog cells.
        records = [{"category":"工业物资","rarity":"A","cells":[[0,0],[0,1],[1,0],[2,0]]},
                   {"category":"珠宝饰品","rarity":"A","width":1,"height":1}]
        marks = [{"outline":"dashed","width":1,"height":1,"rarity":"A"}]
        self.assertEqual(set(resolve_items(marks,records)),{"工业物资","珠宝饰品"})
        self.assertEqual(resolve_items([{"height":3,"width":2}],records),("工业物资",))

    def test_no_catalog_no_evidence_and_exclusion_are_distinct(self):
        self.assertFalse(resolve_items([{"row":1,"col":2}],self.catalog))
        self.assertFalse(resolve_items([{"width":2}],[]))
        self.assertEqual(resolve_items([{"category":"战术装备"},{"width":1}],[]),("战术装备",))
        self.assertFalse(resolve_items([{"category":"战术装备"}],[],["战术装备"]))
        self.assertEqual(resolve_items([{"rarity":"A"}],self.catalog,["战术装备"]),("日用服饰",))
        damaged = self.catalog + [{"category":"日用服饰","rarity":"C"}]
        self.assertFalse(resolve_items([{"width":1}],damaged))
        self.assertEqual(resolve_items([{"width":1,"category":"战术装备"}],damaged),("战术装备",))

    def test_conflicting_glyphs_and_repeated_readings_of_an_anchor(self):
        self.assertFalse(resolve_items([{"category":"工业物资"},{"category":"珠宝饰品"}],[]))
        cell={"row":1,"col":2}
        self.assertFalse(resolve_items([{**cell,"rarity":"A"},{**cell,"rarity":"C"}], self.catalog))
        self.assertEqual(resolve_items([{**cell,"height":1},{**cell,"rarity":"C"}],self.catalog,["日用服饰","工业物资"]),("战术装备",))
