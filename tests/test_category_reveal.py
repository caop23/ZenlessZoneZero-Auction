import json
import os
from pathlib import Path
import unittest

from PIL import Image

from auction import category_reveal, live, solver, vision


class CategoryRevealTests(unittest.TestCase):
    def test_exhaustive_grade_cards_and_area_text(self):
        for color, grade in vision.RARITY_COLORS.items():
            for text in (f"所有{color}色物品轮廓", f"显示所有{grade}级藏品的轮廓。"):
                clue, = vision.parse_stage_text(text)
                self.assertEqual(category_reveal.outline_grade(clue),grade)
            clue, = vision.parse_stage_text(f"{color}色物品有6格")
            self.assertEqual((clue["kind"],clue["where"],clue["value"]),("cells",{"rarities":[grade]},6))
        for text in ("随机显示1件红色物品的轮廓","显示1件最高品质藏品的轮廓","显示所有工业物资藏品的轮廓"):
            self.assertFalse(any(category_reveal.outline_grade(c) for c in vision.parse_stage_text(text)))

    def test_grade_outline_preserves_old_solid_of_unknown_grade(self):
        tracker=category_reveal.GradeOutlines()
        clue,=vision.parse_stage_text("显示所有Z级藏品的轮廓。")
        tracker.register("Z",clue,4)
        im=Image.new("RGB",(256,64),(12,12,12))
        for x,color in enumerate(((190,50,50),(125,125,125),(55,90,166),(42,42,42))):
            im.paste(color,(x*64+3,3,x*64+61,61))
        base={"row":1,"width":1,"height":1,"confidence":1,"detected_width":1,"detected_height":1}
        marks=[{**base,"col":1,"rarity":"Z"},{**base,"col":2},{**base,"col":3,"rarity":"B"}]
        board={"boardLayout":{"reference":[256,64],"region":[0,0,256,64],"grid":[1,4]},
               "stable":marks,"rawMarks":marks,"boardStable":True}
        known={(1,2):marks[1]}
        self.assertFalse(tracker.scan(im,board,known,4,(im,3)))
        grade,_,denied=tracker.scan(im,board,known,5,(im,4))[0]
        self.assertEqual((grade,set(denied)),("Z",{(1,3),(1,4)}))

    def test_full_information_is_scoped_to_each_exhaustively_named_category(self):
        for category,aliases in vision.ALIASES.items():
            for alias in aliases:
                for text in (f"已揭示{alias}品类下全部藏品的完整信息。",
                             f"显示所有{alias}的完整信息。", f"展示{alias}类藏品的完整信息"):
                    parsed=vision.parse_stage_text(text)
                    self.assertEqual([category_reveal.identity_category(x) for x in parsed],[category],text)
        parsed=vision.parse_stage_text("已揭示珠宝饰品、战术装备品类下全部藏品的完整信息。")
        self.assertEqual([category_reveal.identity_category(x) for x in parsed],["珠宝饰品","战术装备"])
        for text in ("随机显示1件工业物资藏品的完整信息","显示所有S级工业物资藏品的完整信息",
                     "随机显示1件最高品质藏品的完整信息","显示2件工业物资藏品的完整信息"):
            self.assertFalse(any(category_reveal.identity_category(c) for c in vision.parse_stage_text(text)),text)

    def test_full_information_revisits_old_outline_and_preserves_unmatched_art(self):
        layout={"reference":[192,64],"region":[0,0,192,64],"grid":[1,3]}
        image=Image.new("RGB",(192,64),(12,12,12))
        for x in range(3):
            image.paste((120,85,140),(64*x+3,3,64*x+61,61))
        image.paste((245,170,64),(86,20,103,43))
        image.paste((91,210,110),(152,18,172,48))
        base={"row":1,"width":1,"height":1,"confidence":1,"detected_width":1,"detected_height":1}
        marks=[{**base,"col":1},{**base,"col":2},
               {**base,"col":3,"identity_source":"board_art","category":"收藏纪念","item_id":"a"}]
        board={"boardLayout":layout,"rawMarks":marks,"boardStable":True}
        tracker=category_reveal.IdentityReveals()
        clue=vision.parse_stage_text("已揭示收藏纪念品类下全部藏品的完整信息。")[0]
        known={(1,1):base,(1,3):marks[2]}
        tracker.register("收藏纪念",clue,4,known)
        self.assertFalse(tracker.scan(image,board,known,4,{},3))
        self.assertFalse(tracker.scan(image,board,known,6,{},3))
        self.assertEqual(tracker.scan(image,board,known,6,{},5)[0][2],[(1,1)])
        tracker.excluded["收藏纪念"].add((1,1))
        self.assertFalse(tracker.scan(image,board,known,7,{},6))

    def test_only_scoped_all_category_disclosures_enable_spatial_exclusion(self):
        template = {"kind":"all","where":{"categories":["珠宝饰品"]}}
        self.assertEqual(category_reveal.revealed_category({**template,"text":"已揭示珠宝饰品品类下全部藏品的品质与品类"}),
                         ("珠宝饰品",True))
        for text in ("已揭示珠宝饰品品类下全部藏品的轮廓", "已揭示珠宝饰品品类下1件藏品的品质与品类"):
            self.assertIsNone(category_reveal.revealed_category({**template,"text":text}))

    def test_class_wide_shape_card_excludes_hidden_origins_without_assigning_solid_items(self):
        tracker=category_reveal.CategoryReveals()
        clue={"kind":"reveal","where":{"categories":["工业物资"]},"text":"显示全部工业物资藏品的轮廓。"}
        tracker.register({**clue,"text":"随机显示1件工业物资藏品的轮廓。"},1)
        self.assertFalse(tracker.pending)
        tracker.register(clue,1)
        im=Image.new("RGB",(48,24),(20,20,20))
        im.paste((48,48,48),(26,2,46,22))
        im.paste("gold",(2,2,22,22))
        mark={"row":1,"col":1,"rarity":"S","width":1,"height":1,"detected_width":1,"detected_height":1}
        board={"boardLayout":{"reference":[48,24],"region":[0,0,48,24],"grid":[1,2]},
               "boardStable":True,"stable":[mark],"rawMarks":[mark]}
        self.assertEqual(tracker.scan(board,im,2),[])
        _,_,possible,excluded,complete=tracker.scan(board,im,3.1)[0]
        self.assertEqual(excluded,((1,2),))
        self.assertTrue(complete)
        self.assertEqual(possible, ((1,1),))

    def test_gray_unrevealed_face_requires_plain_fill_and_bright_outline(self):
        import numpy as np
        neutral=np.full((22,22,3),126,dtype=np.uint8)
        self.assertFalse(category_reveal.visibly_uncolored(neutral))
        neutral[[0,-1],:]=220
        neutral[:,[0,-1]]=220
        self.assertTrue(category_reveal.visibly_uncolored(neutral))
        neutral[8:14,8:14]=45
        self.assertFalse(category_reveal.visibly_uncolored(neutral))

    def test_unread_visible_object_prevents_a_complete_list(self):
        im = Image.new("RGB",(72,24),"magenta")
        mark = {"row":1,"col":1,"detected_width":1,"detected_height":1}
        blank = {**mark,"col":2,"rarity":"Z"}
        layout = {"region":[0,0,72,24],"reference":[72,24],"grid":[1,3]}
        board = {"boardLayout":layout,"boardStable":True,"rawMarks":[mark,blank],
                 "stable":[{**mark,"category":"珠宝饰品"},blank]}
        im.paste((225,65,55),(24,0,48,24))
        self.assertEqual(category_reveal.partition(im,board,"珠宝饰品",True),(((1,1),),((1,2),),False))
        tracker = category_reveal.CategoryReveals()
        clue = {"kind":"all","where":{"categories":["珠宝饰品"]},"raw":"已揭示珠宝饰品品类下全部藏品的品质与品类"}
        tracker.register(clue)
        self.assertEqual(tracker.scan(board,im,1),[])
        self.assertEqual(tracker.scan(board,im,1.1),[])
        self.assertFalse(tracker.scan(board,im,2.2)[0][-1])

    @unittest.skipUnless(os.getenv("AUCTION_DASHED_DRAFT"), "optional 16:19 real capture")
    def test_real_public_card_completes_seven_positions_and_excludes_red(self):
        stored=json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        frames=stored["replay"]["frames"]
        images=[vision.decode_image(f["image"]) for f in frames[:6]]
        game=live.LiveRound(stored,{})
        live.check_ocr(game.profile)
        def read(image):
            return vision.scan_stage_cards(image,vision.normalize(image,game.profile),game.profile)
        first,second=read(images[1]),read(images[2])
        observation={"phase":"board","phase_text":"棋盘观察","raw":"","clues":[],"warnings":[]}
        for i in range(2,6):
            board=game.board_reader.pair(images[i-1],images[i],"public")
            game.observe(first if i==2 else observation,second if i==2 else observation,
                         images[i],frames[i]["time"],board)
        rules=[clue for frame in game.replay["frames"] for clue in frame["clues"] if clue["kind"]=="all" and clue["enabled"]]
        self.assertEqual(len(rules),1)
        self.assertEqual(rules[0]["value"],7)
        self.assertEqual(rules[0]["targets"],[[1,1],[2,8],[3,1],[4,12],[5,11],[8,3],[9,1]])
        index=len(game.replay["frames"])-1
        def red_categories(i):
            return {item["category"] for item in solver.preview_cell(game.replay,i,3,6)["unresolved"]}
        self.assertFalse(any(c["kind"]=="all" and c["enabled"] for c in game.replay["frames"][0]["clues"]))
        self.assertNotIn("珠宝饰品",red_categories(index))
        self.assertTrue(red_categories(index))
