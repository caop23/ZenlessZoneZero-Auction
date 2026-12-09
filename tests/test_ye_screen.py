import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

from auction import vision, ye_screen as ye


def _put_mask(im, mask, xy):
    im.paste(Image.fromarray(mask.astype(np.uint8)*255).convert("RGB"), xy)


def hud(number=1):
    im=Image.new("RGB",(1280,720),(30,30,30))
    _put_mask(im,ye._ROUND_PREFIX,(491,30))
    _put_mask(im,ye._ROUND_SUFFIX,(527,30))
    _put_mask(im,ye._DIGITS[number-1],(512,30))
    im.paste((220,0,0),(55,100,80,127))
    im.paste("white",(61,105,73,116))
    face=Image.fromarray(ye._HUD_FACES[0].astype(np.uint8))
    im.paste(face.resize((71,48),Image.Resampling.NEAREST),(64,126))
    return im


def notice(im,xy):
    draw=ImageDraw.Draw(im)
    draw.rectangle((xy[0],xy[1],xy[0]+132,xy[1]+25),fill=(30,30,30))
    for i in range(15):
        x,y=xy[0]+i*7+2,xy[1]+5
        draw.rectangle((x,y,x+3,y+10),fill="white")


def skill_banner(im, dx=0, dy=0):
    cx=218+dx
    seal=Image.fromarray(ye._BANNER_1P.astype(np.uint8)*255)
    im.paste((224,0,0),(cx-11,166+dy,cx+12,189+dy),seal)
    _put_mask(im,ye._BANNER_TITLE,(cx-110,164+dy))
    face=Image.fromarray(ye._BANNER_FACE.astype(np.uint8))
    im.paste(face.resize((95,44),Image.Resampling.NEAREST),(cx-156,115+dy))


class YeScreenTests(unittest.TestCase):
    def test_owner_and_number_are_independent_of_public_clue_and_opponents(self):
        read=ye.ScreenReader({})
        with patch.object(vision,"ocr",side_effect=AssertionError("ordinary HUD must not run OCR")):
            for n in range(1,5):
                im=hud(n)
                # The right-side public card can mention another category.
                notice(im,(904,192))
                evidence=read.observe(im)
                self.assertEqual((evidence["hero"],evidence["round"],evidence["category"]),("ye_shunguang",n,""))
            im.paste(im.crop((64,126,135,174)),(64,239))
            im.paste("black",(64,126,135,174))
            self.assertEqual(read.observe(im)["hero"],"")
            im.paste("black",(491,30,511,53))
            self.assertIsNone(ye.round_of(im))

    def test_personal_announcement_caches_current_pixels_and_survives_banner_over_face(self):
        read=ye.ScreenReader({})
        im=hud(2)
        notice(im,(27,156))
        with patch.object(vision,"ocr",return_value="品类揭示：收藏纪念") as ocr:
            a=read.observe(im)
            b=read.observe(im.copy())
            self.assertEqual(ocr.call_count,1)
            self.assertEqual((a["notice_round"],a["category"],a["source"]),(2,"收藏纪念","announcement"))
            self.assertEqual(b,a)
            self.assertEqual(read.observe(hud(3))["category"],"")

    def test_notice_must_single_out_the_skill_result_and_owner(self):
        self.assertEqual(ye.parse_result("本轮选中的品类：收藏纪念",personal=True),"收藏纪念")
        self.assertEqual(ye.parse_result("本人本回合发动品类揭示，本轮所选品类为音像文件"),"音像文件")
        for line in ("收藏纪念", "已揭示珠宝饰品品类下全部藏品的品质与品类", "叶瞬光 品类揭示",
                     "第1、2、3回合各随机选择1种品类，三次选择的品类不重复。收藏纪念",
                     "品类揭示：收藏纪念、日用服饰", "对手本轮选中的品类：战术装备"):
            self.assertEqual(ye.parse_result(line,personal=True),"",line)
        self.assertEqual(ye.parse_result("叶瞬光发动品类揭示：收藏纪念"),"")
        im=hud(1)
        notice(im,(280,190))
        with patch.object(vision,"ocr",return_value="本人已就绪\n叶瞬光 品类揭示：日用服饰"):
            self.assertEqual(ye.ScreenReader({}).observe(im)["category"],"")

    def test_personal_activation_needs_matching_seat_title_portrait_and_round(self):
        reader=ye.ScreenReader({})
        for n in (1,2,3,4):
            im=hud(n)
            # Capture rounding shifts the whole label one pixel upward.
            im.paste(im.crop((490,29,569,56)),(490,28))
            skill_banner(im,dx=-19)
            with patch.object(vision,"ocr",side_effect=AssertionError("visual evidence only")):
                r=reader.observe(im,read_notice=False)
            self.assertEqual((r["round"],r["activation"],r["category"]),(n,n<=3,""))
            if n<=3:
                self.assertEqual((r["hero"],r["role_evidence"]),("ye_shunguang","skill_banner"))
        for rect in ((204,160,230,192),(104,163,178,183),(22,112,165,160)):
            im=hud(1)
            skill_banner(im)
            im.paste("black",rect)
            self.assertFalse(reader.observe(im,read_notice=False)["activation"],rect)
        im=hud(2)
        skill_banner(im,dy=114)  # opponent's row, even with the same hero and text
        self.assertFalse(reader.observe(im,read_notice=False)["activation"])

    @unittest.skipUnless(os.environ.get("AUCTION_YE_VIDEO"),"optional original two-round recording")
    def test_real_two_round_banners_in_live_preview(self):
        from auction import live
        try:
            import cv2
        except ImportError:
            self.skipTest("video fixture decoder unavailable")
        clip=cv2.VideoCapture(os.environ["AUCTION_YE_VIDEO"])
        self.addCleanup(clip.release)
        self.assertTrue(clip.isOpened())
        read=ye.ScreenReader({})
        for seconds,n,active in ((6.5,1,False),(6.8,1,True),(7.4,1,True),(9.3,1,False),
                                  (76,2,True),(77,2,True),(78,2,False),(80,2,False)):
            clip.set(cv2.CAP_PROP_POS_MSEC,seconds*1000)
            ok,bgr=clip.read()
            self.assertTrue(ok)
            original=Image.fromarray(bgr[:,:,::-1])
            preview=vision.decode_image(live.screenshot_uri(original))
            for im in (original,preview):
                r=read.observe(im,read_notice=False)
                self.assertEqual((r["round"],r["activation"],r["category"]),(n,active,""),seconds)

    def test_record_requires_round_and_owner_on_one_line(self):
        read=ye.ScreenReader({})
        im=Image.new("RGB",(1280,720))
        # Selected records tab and its close button, the two UI layout anchors.
        im.paste("yellow",(690,26,830,56))
        im.paste("red",(1152,22,1210,62))
        notice(im,(753,119))
        cases=[("第1回合 本人叶瞬光 品类揭示：日用服饰","日用服饰"),
               ("本人叶瞬光 品类揭示：日用服饰",""),
               ("第1回合 本人叶瞬光\n品类揭示：日用服饰",""),
               ("第1回合 对手叶瞬光 品类揭示：日用服饰","")]
        for raw,expected in cases:
            read.cache.clear()
            with self.subTest(raw=raw),patch.object(vision,"ocr",return_value=raw):
                result=read.observe(im)
                self.assertEqual(result["category"],expected)
                if expected:
                    self.assertEqual((result["source"],result["notice_round"],result["round"]),("record",1,None))

    @unittest.skipUnless(os.environ.get("AUCTION_YE_SELECTION"),"optional real character-selection screenshot")
    def test_real_selection_is_separate_from_a_played_match(self):
        selected=Image.open(os.environ["AUCTION_YE_SELECTION"]).convert("RGB")
        for dims in ((2560,1440),(1600,900),(1280,720)):
            im=selected.resize(dims,Image.Resampling.BILINEAR)
            evidence=ye.ScreenReader({}).observe(im)
            self.assertEqual((evidence["role_evidence"],evidence["hero"],evidence["category"]),("selection","",""))
        im=selected.resize((1280,720))
        im.paste("black",(434,431,465,461))
        self.assertFalse(ye.checked_selection(im))

    @unittest.skipUnless(os.environ.get("AUCTION_DASHED_DRAFT"),"optional real full match")
    def test_real_hud_through_four_rounds_and_an_opponent_with_the_same_face(self):
        raw=json.loads(Path(os.environ["AUCTION_DASHED_DRAFT"]).read_bytes())
        frames=raw["replay"]["frames"]
        read=ye.ScreenReader({})
        with patch.object(vision,"ocr",side_effect=AssertionError("archive contains no skill announcement")):
            for frame in frames:
                im=vision.decode_image(frame["image"])
                expected=1 if frame["time"]<46 else 2 if frame["time"]<103 else 3 if frame["time"]<174 else 4
                evidence=read.observe(im)
                self.assertEqual((evidence["round"],evidence["hero"],evidence["category"]),
                                 (expected,"ye_shunguang",""),frame["time"])
            # This match also has a Ye face in the second seat.
            im=im.resize((1280,720))
            im.paste("black",(55,98,149,188))
            self.assertEqual(read.observe(im,read_notice=False)["hero"],"")
