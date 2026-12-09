import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from auction.archive_outline import OutlineEvidence


class ArchivedOutlineTest(unittest.TestCase):
    def test_only_two_consecutive_dashed_captures_release_the_shape(self):
        layout = {"reference":[200,120],"region":[0,0,200,100],"grid":[2,4]}
        def frame(at):
            return {"phase":"public","time":at,"boardLayout":layout,
                    "marks":[{"row":1,"col":1,"width":1,"height":1,"rarity":"S","category":"珠宝饰品"}]}
        im = Image.new("RGB",(200,120),"#202020")
        draw = ImageDraw.Draw(im)
        draw.rectangle((2,2,47,47), fill="#655521")
        for offset in range(4,42,8):
            for side in (3,44):
                draw.line((offset,side,offset+3,side), fill="yellow",width=2)
                draw.line((side,offset,side,offset+3), fill="yellow",width=2)
        check = OutlineEvidence()
        a,b = frame(1),frame(2)
        check.observe(a,im)
        check.observe(b,im)
        self.assertEqual(a["marks"][0]["width"],1)
        self.assertEqual(b["marks"],[{"row":1,"col":1,"rarity":"S","category":"珠宝饰品","outline":"dashed"}])
        actual = {"row":1,"col":1,"confidence":1,"width":2,"height":2,"rarity":"S"}
        c = {**frame(3),"marks":[],"boardSuggestions":[actual]}
        with patch("auction.archive_outline.vision.scan_board",side_effect=[[],[actual]]):
            check.observe(c,im)
        self.assertEqual(c["marks"],[])
        d = {**c,"time":4,"marks":[]}
        with patch("auction.archive_outline.vision.scan_board",return_value=[actual]):
            check.observe(d,im)
        self.assertEqual(d["marks"],[{"row":1,"col":1,"width":2,"height":2}])
