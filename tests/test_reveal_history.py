import base64
import io
import unittest

import numpy as np
from PIL import Image, ImageDraw

from auction import ye_skill
from auction.reveal_history import RecessHistory, restore_reveal_evidence


class RevealHistoryTests(unittest.TestCase):
    def test_second_and_third_round_each_accumulate_hidden_origin_evidence(self):
        history = RecessHistory()
        second = dict(status="confirmed", time=12, category="工业物资", skillRound=2)
        third = dict(status="confirmed", time=24, category="音像文件", skillRound=3)
        for stamp in (13, 12.5, 13):
            history.observe(second,stamp,{(1,1),(1,2)},set())
        self.assertIsNone(history.origin_rule(second,{}))
        history.observe(second,14,{(1,1),(2,2)},set())
        rule = history.origin_rule(second,{})
        self.assertEqual(rule["excluded_anchors"],[[1,1]])
        self.assertEqual(rule["targets"],[])
        history.accept(rule)
        self.assertIsNone(history.origin_rule(second,{}))
        for stamp in (25,26):
            history.observe(third,stamp,{(1,1),(1,2)},set())
        self.assertEqual(history.origin_rule(third,{(1,1):{}})["excluded_anchors"],[[1,2]])
        self.assertEqual(history.exclusions([dict(row=1,col=1)]),{(1,1):{"工业物资","音像文件"}})

    def test_origin_in_two_post_effect_views_excludes_even_without_full_shape(self):
        history = RecessHistory()
        row = {"status":"confirmed","time":10,"category":"工业物资"}
        mark = {"row":1,"col":1,"width":2,"height":1,"rarity":"S"}
        both = {(1,1),(1,2)}
        history.observe(row,10,both,set())
        history.observe(row,12,both,{(1,1)})
        history.observe(row,13,both,set())
        self.assertFalse(history.exclusions([mark]))
        history.observe(row,14,{(1,1)},set())
        self.assertEqual(history.exclusions([mark]),{(1,1):{"工业物资"}})
        self.assertEqual(history.exclusions([{"row":1,"col":1,"outline":"dashed"}]),{(1,1):{"工业物资"}})
        self.assertFalse(history.exclusions([{**mark,"category":"工业物资"}]))

    def test_different_layouts_do_not_corroborate(self):
        history = RecessHistory()
        row = {"status":"confirmed","time":1,"category":"工业物资"}
        mark = {"row":1,"col":1,"width":1,"height":1}
        layout = {"grid":[1,2],"region":[0,0,48,24],"reference":[48,25]}
        history.use_layout(layout)
        history.observe(row,3,{(1,1)},set())
        history.use_layout({**layout,"region":[2,0,46,24]})
        history.observe(row,4,{(1,1)},set())
        self.assertFalse(history.exclusions([mark]))

    def test_previously_known_art_shape_can_cover_weak_fragments(self):
        known = {(1,1):{"width":2,"height":2,"rarity":"A"}}
        raw = [dict(row=r,col=1,detected_width=2,detected_height=1,confidence=.5,rarity="A" if r==1 else "Z")
               for r in (1,2)]
        recessed = np.zeros((2,2),dtype=bool)
        image = np.zeros((48,48,3))
        def classify(raw):
            return ye_skill.shape_evidence({"rawMarks":raw,"stable":[]},known,recessed,image)
        self.assertEqual(classify(raw),({(1,1):None},{},True))
        self.assertFalse(classify(raw[:1])[2])
        self.assertFalse(classify([raw[0],{**raw[1],"confidence":1}])[2])
        self.assertFalse(classify([raw[0],{**raw[1],"detected_width":3}])[2])

    def test_saved_repair_deduplicates_pictures_and_respects_existing_identity(self):
        layout = {"grid":[1,2],"region":[0,0,48,24],"reference":[48,25]}
        role = {"active":True,"rounds":[{"status":"confirmed","category":"工业物资","time":1}]}
        def image(value):
            pic = Image.new("RGB",(48,25),"black")
            pen = ImageDraw.Draw(pic)
            for c in (0,24):
                pen.rectangle((c+2,2,c+21,21),fill=(25,25,25))
            pen.point((0,24),fill=(value,0,0))  # A distinct capture outside the board.
            output = io.BytesIO()
            pic.save(output,format="PNG")
            return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()
        first = {"time":3,"phase":"board","boardLayout":layout,"image":image(4),"yeSkill":role}
        mark = {"row":1,"col":1,"width":2,"height":1,"rarity":"S"}
        replay = {"frames":[first,{**first,"time":4},{"time":6,"marks":[mark]}]}
        self.assertEqual(restore_reveal_evidence(replay),0)
        replay["frames"][1]["image"] = image(5)
        replay["frames"].append({"marks":[{"row":1,"col":1,"item_id":"art"}]})
        replay["catalog"] = [{"id":"art","category":"工业物资"}]
        self.assertEqual(restore_reveal_evidence(replay),0)
        replay["frames"].pop()
        self.assertEqual(restore_reveal_evidence(replay),1)
        self.assertEqual(mark["excluded_categories"],["工业物资"])
        self.assertEqual(restore_reveal_evidence(replay),0)
