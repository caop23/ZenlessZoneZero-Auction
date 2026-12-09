"""Read Ye Shunguang, the round label and personally attributable skill text from visible UI."""

import base64
import re
import zlib
from collections import OrderedDict

import numpy as np
from PIL import Image

from . import opening_capture, vision


def _reference(encoded, height, width, rgb=False):
    data = np.frombuffer(zlib.decompress(base64.b64decode(encoded)), dtype=np.uint8)
    if rgb:
        return data.reshape(height,width,3).astype(np.int16)
    return np.unpackbits(data)[:height*width].reshape(height,width).astype(bool)


# Small reference crops of this user's selection screen and play HUD, at normal
# and bright capture levels. No screenshot is needed on a new installation.
_DIGITS = [_reference(s,23,14) for s in (
    "eNpjYACBCuYH9o3/+H9IP+BvsGP4wYxMVYBVMAAAApILsQ==",
    "eNpjYAAC5h/yH/4//z9PzqKC+YE8ww/2B/aMH/gP1P8ECvb/YwADAF2OESY=",
    "eNpjYAAC9h/2H/8/P98nx/DD/sA/5j/sPxgft8+3q//x/+F/xg8MYAAAe7oSEw==",
    "eNpjYACBH8wf5A/UM/+R/1B/+L58Te3n/yBQ/4P9gDyDBVgFAwBqjhEU")]
_ROUND_PREFIX = _reference("eNpjYAAC9vYD///z///4/7/8/4cg4iOI+wFKyIMI9n8Qsc//GSQaQHoYACqsI9Q=",23,20)
_ROUND_SUFFIX = _reference("eNpjYICB+v8Ndgz//x+oBxH/G/7/P/j/wQf2498/fP9+//Gf///v/wcS5///gBIHgYr+H///AUJ8h7NQCaAB/z88YG5v+AC3hwEABCNQ7w==",23,40)
_HUD_FACES = [_reference(s,10,14,True) for s in (
    "eNpdkCGTxCAMhf/CyZXISmRkZCQSiUQiKyuRlchKZCUSiaxEViIjKy/b7s7cHBPBvHzzXhJULwPaG8yz3Wabglk95Ri416OVNTiCaVLvFyzuS8iLF+bBojc1Jz5bKyJ70pNYWSJP4K2Rj0MQRtzqvvHoRy2z8xEwIAZrHFEwkGPMcU0AZVmu0a9rSDGPYy/N2ur97KxBtAh5CaOWntJo9cb4rnHxyUdtW5JE0BoBJf08quhP9y88ziOn1ZAMq5XSRNR7e0L/kcxnKbuQAPD6UXKGNS78ZviLfWARa9m9k3VRqUlmkAHkel/bux6YR9uzrKO1pCshHaEsKKf5wF/nXss2z6BBsF+Udfv5",
    "eNp10KFyBCAMBNBfqqysRCIrkUgkMjISiYxEIpFIJDISGRmJbK7qOtdbGd7shCT/BTF0QtWhMq40ZdKz7tWrcgZRDsE7791qyHsKTz1m2jW2qgqbPMyrUQmecpxUd829QIXcIZ9Jyta8rzmRUetKMFJetTwkwVnzjLETnN7vU3RvIRJ76q0V7CXzGlZh8ytyXyKHWy2QYgE0f1Xvm+y9CmIK0bkIGUTOO2n/Klgww+eHSyHMvxs+h5mpVgT07htimlTk/F9rcwRbM9lRTa6Kv5hf4OOqOWXv/Q/QkELw")]
_PICK_TITLE = _reference("eNqNjTEOgjAARWsc2OwBRHoFR40kHMrBRVMSB0ZuICdRMQyMXKHEgbWGpUbSZ09gfNtP3s8T4hdSzHMhTEytpohzZXbk2ink3R2YjTbzkpFLhLVHyYCTvPDLm+ysCnOCQtmEljcsMBllOuLVp9ao07N0p2uOz2hWDmZdqik+4T/HWSGHvgvNl1mooqlcvH0w6bLUdrM/E/QEs24j+spvYvEnX9PKbKA=",24,79)
_PICK_YE = _reference("eNpjYMABOID4x4P/f6zPMPwpqP9v+5yhzsL+P9/3Bvv/8v/bqxvk/5///3jPAf7/z/9///+D/f/nf9b//zB/PPj/7/9/jECN//g/gDT+Y68Aa2Tfe8BeRv7/8XsP5Pv4vz8//4H/OPvHz88/MDA3HzA4+AO7GwDe10Ij",22,57)
_PICK_CHECK = _reference("eJwNzLENgCAUQMFHKOjEAUhcwZLC4EqWFhZauRbG3hX8CQtYUhDRAe4KWP1CzYw1GglkHovZhMVhz6heT0i7ufyc0343fpS0lcbbNcXJOdQhDD9YZx4toe3q+We9KhroQX+sMSWC",28,28)
_PICK_FACE = _reference("eNotjxG3xEAMhf/G4uDgYDAYDAaDg8Hg4GCxWCwOLhYfFouLi8XiS3f35EJO8uXeE2ZRpsVlNp5NRpNvP1XqlbuJKUdVohh+Vh/AZenelFzQVaqwiwhiVxrdfm6tHtuYrCpCRCizsELBytirNuExtWPfXsc+zCYVJhRiIM0ZCCkOj3U5j/263qHztU+9IWCscsZgSkYmOva/L3Bd53W+12UmRAR4PHJOECoZpubv1/HFolluHyilpJRTKumRbytEU9nGuj3H2pqrRVbJH+BmSslEwEqkIm4+m1dxACpxneFWAmN99tZV3cKiu8RXVbRF2D9Tt5pB",10,12,True)
# The animated banner moves sideways. Its red 1P seal, four-character skill
# title and portrait are measured relative to one another in the same frame.
_BANNER_TITLE = _reference("eNplzLEJAjEYhuHIFWkOboRMIlnFESwFwaSzEW8DHcWrLM0IChZ2x4lFEoz/a6z9nvbj7ZDNjq0oR0wUlxquBO54IxaHKYonbzKTpq8Cgy2uOHHS1Fvkxc1wiCf2oih8KOuk5UF1HCw/83FWA7lmVh2hv3DOnnHRLlvt1d++QOZe7w==",17,69)
_BANNER_1P = _reference("eNpjYAAB9n8M/P8Y6v8z/v/H/s+O34JHrnCGzfMJtecVfjcc/M7c/M6e/c4/9v8/2P9/4P9/gP8/A/MHBjgAAH54GfU=",23,23)
_BANNER_FACE = _reference("eNpVziGThCEIBuC/tvGLRqPRaDQaiUQjkUgkGo1Go9FoNB63Mze7xxAc5uFFIW7EU+uZcpaeJXfwHu3s1Zm0QmOcrUmlTri73NXP5NPN9DkGAzAUMdYUkRhhMCrVRvUdsteYA22XqknRAlwyWOwQ7UgG7rvsIWxJRXSkTCkCAsze7x/4NeeYKTkDio8QfE6xMPH9X6qSU44RnEvW3sWS8l7r2zTVGKPz6fXyzxPcE4ILNvzcsv/UGrz/AQRTyjE=",8,12,True)


def _crop(image,box,size=None):
    sx,sy=image.width/1280,image.height/720
    source=image.crop(tuple(round(v*s) for v,s in zip(box,(sx,sy)*2)))
    return source.resize(size or (box[2]-box[0],box[3]-box[1]), Image.Resampling.BILINEAR)


def _ink(im):
    rgb=np.asarray(im,dtype=np.int16)
    return (rgb.min(axis=2)>155) & (np.ptp(rgb,axis=2)<42)


def _similar(a,b):
    return (a & b).sum()/max(1,(a | b).sum())


def round_of(image):
    # Resampling a 1080p capture shifts the baseline by a pixel. Keep the
    # digit aligned to both words so that a blurred 2 cannot become a 3.
    search=_ink(_crop(image,(490,29,568,54)))
    positions=(search[y:y+23,x:x+76] for x in range(3) for y in range(3))
    label=max(positions,key=lambda a: min(_similar(a[:,:20],_ROUND_PREFIX),
                                          _similar(a[:,36:],_ROUND_SUFFIX)))
    if min(_similar(label[:,:20],_ROUND_PREFIX),_similar(label[:,36:],_ROUND_SUFFIX))<.68:
        return None
    ink=label[:,21:35]
    ranked=sorted(((_similar(ink,t),i) for i,t in enumerate(_DIGITS,1)),reverse=True)
    score,number=ranked[0]
    return number if score>=.76 and score-ranked[1][0]>=.07 else None


def _own_badge(image):
    badge=np.asarray(_crop(image,(55,100,80,127)),dtype=np.int16)
    r,g,b=badge.transpose(2,0,1)
    return ((r>165)&(r-g>95)&(r-b>80)).mean()>=.15 and (badge[4:19,7:18].min(axis=2)>155).mean()>=.25


def _ye_face(image):
    face=np.asarray(_crop(image,(64,126,135,174),(14,10)),dtype=np.int16)
    return min(np.abs(face-t).mean() for t in _HUD_FACES)<17


_BANNER_FACE_DARK = _reference("eNoBIAHf/pBtUo1sUodmTaqUgb6toW1WSmJNQ15QTVdNTF5USnpoXIdnTJV0XYtqUH9iS66cjqWXkVxFR1dFQlVKSFZNT05KT3ZxeIdwXmlYUnBWSZmGeMW8s5uIiYtNTmlTUUxFQ01HSWZiZ3d2fZmRj4FtbodcW8m7s8/Ivsm8trSVjlxQTUQ/QUI/QmppbVpWWk9EQKaPiLKZksO3r8S8s8O6sa2imlZSUTw6PTk3Ojw7PTc1ODsxMId+d7aso7Wqoravp7evp6ijnF5cWjc1OTEvMjc1ODIwMzo2NltWVKCak6ehmaehmaihmaKbk2JaWC8tMSooKjIwMykmKS4sLjYvLn94cpqTi5eRiZmUi4+DfEs+PiklKSQhJS0rLigkJywlJPM8eBQ=",8,12,True)


_BANNER_FACE_EXTENDED = _reference("eNoBIAHf/mJZZ2lSVnVZRpZzXJFwV45uVIlnTZuBbce3qntnWlxIPl1RTItoaFxITWNPQY9vW6B9aY1tU4BhSp6LfLWmnWdRUlVCP1RGRIN1aEdGTVBEPW5VRnBdVmlSRo97bMK2raecmopOUXhYVklAPVhabDY7Tjw3PF5JQX9tb39QUsCvqNDHvszCu7udlXNhXT45OlNceDA2SDAwPks/PpN8da6TjsC1q8O7ssS7sreromxmZDc1OD5EWCksOiopODIwOmpiX7Opobaro7Wuprevp7CqonJuazg1OC0wQCEjLiUjMCIiLUNAQZqUjaihmaegmqihmaWfl3hvbDEuMCImMRwdJiEfKyAeKismKHFqZJqTi5eRiZmTjJSLhV5NTSomKdyzd6I=",8,12,True)


def _own_activation(image):
    start=138
    red,green,blue=np.asarray(_crop(image,(start,166,246,189)),dtype=np.int16).transpose(2,0,1)
    seal=(red>135)&(red-green>72)&(red-blue>60)
    runs=np.flatnonzero(np.diff(np.r_[False,seal.sum(axis=0)>=4,False])).reshape(-1,2)
    for left,right in runs:
        if not 12<=right-left<=23:
            continue
        center=(left+right)//2
        for x in range(center-1,center+2):
            if x<11 or x+12>seal.shape[1] or _similar(seal[:,x-11:x+12],_BANNER_1P)<.65:
                continue
            cx=start+x
            # The animated title trails the 1P seal by a few pixels.
            if not any(_similar(_ink(_crop(image,(cx-110+dx,y,cx-41+dx,y+17))),_BANNER_TITLE)>=.53
                       for dx in (0,-2,2) for y in (164,165)):
                continue
            # The portrait slides in independently of the title and seal.
            for dx in (0,-8,-16,-24,-32):
                face=np.asarray(_crop(image,(cx-156+dx,115,cx-61+dx,159),(12,8)),dtype=np.int16)
                if min(np.abs(face-ref).mean() for ref in (_BANNER_FACE,_BANNER_FACE_DARK,_BANNER_FACE_EXTENDED))<26:
                    return True
    return False


def checked_selection(image):
    if _similar(_ink(_crop(image,(231,139,310,163))),_PICK_TITLE)<.72:
        return False
    if _similar(_ink(_crop(image,(758,230,815,252))),_PICK_YE)<.72:
        return False
    # Locate the check against the matching portrait, including after scrolling.
    for cx in (337,450,564,678):
        r,g,b=np.asarray(_crop(image,(cx-8,210,cx+9,564)),dtype=np.int16).transpose(2,0,1)
        ys=np.flatnonzero(((r>170)&(g>155)&(b<95)).sum(axis=1)>=7)
        for run in np.split(ys,np.where(np.diff(ys)>1)[0]+1):
            if not 4<=len(run)<=25:
                continue
            cy=210+int(np.median(run))
            red,green,blue=np.asarray(_crop(image,(cx-14,cy-14,cx+14,cy+14)),dtype=np.int16).transpose(2,0,1)
            if _similar((red>170)&(green>155)&(blue<95),_PICK_CHECK)<.65:
                continue
            face=np.asarray(_crop(image,(cx-82,cy+12,cx-8,cy+77),(12,10)),dtype=np.int16)
            if np.abs(face-_PICK_FACE).mean()<21:
                return True
    return False


def parse_result(raw, *, personal=False):
    """Only a skill result with one named category; never infer from a bare icon or noun."""
    row=re.sub(r"\s+","",raw or "")
    if not row or re.search(r"\?|？|各随机选择|三次选择|不重复|其他玩[家者]|对手|[234]P",row,re.I):
        return ""
    if not personal and not re.search(r"本人|你(?:的|已|本轮|使用|发动)|自己|我方",row):
        return ""
    names={name for name,variants in vision.ALIASES.items() if any(word in row for word in variants)}
    if len(names)!=1:
        return ""
    # A public clue reveals category/rarity. Ye reveals shape AND rarity, or
    # explicitly announces the selection under the skill's own name.
    skill_effect=re.search(r"轮廓[与和及、]品质|品质[与和及、]轮廓",row)
    selected=re.search(r"本(?:轮|回合|次).{0,8}(?:选中|选定|选择|揭示|品类)|已(?:选中|选定|揭示|选择)|所选品类|品类揭示[:：]",row)
    personal_pick=personal and re.search(r"(?:本轮|本回合|本次).{0,8}(?:选中|选定|选择)(?:的)?品类",row)
    if ("品类揭示" in row or skill_effect) and selected or personal_pick:
        return names.pop()
    return ""


def _new_text(im):
    rgb=np.asarray(im,dtype=np.int16)
    r,g,b=rgb.transpose(2,0,1)
    ink=((rgb.min(axis=2)>173)&(np.ptp(rgb,axis=2)<36)) | ((r>185)&(g>103)&(b<100)&(r-b>80))
    # A cluster of similarly tall strokes on a dark UI strip. This avoids OCR
    # on empty HUD, a single reaction sticker, or bright blocks in the grid.
    for y in range(0,im.height-9,4):
        band=ink[y:y+10]
        columns=band.sum(axis=0)>=2
        dark=(rgb[y:y+10].max(axis=2)<110).mean(axis=0)>.35
        runs=np.flatnonzero(np.diff(np.r_[False,columns,False]))
        widths=runs[1::2]-runs[::2]
        starts=runs[::2][(widths>0)&(widths<=15)]
        if len(starts)>=5:
            for left,right in zip(starts,starts[4:]):
                if 18<=right-left<=70 and dark[left:right].mean()>=.64:
                    return ink
    return None


class ScreenReader:
    def __init__(self,profile):
        self.profile=profile
        self.cache=OrderedDict()

    def _read(self,image,box,source,personal):
        crop=_crop(image,box)
        ink=_new_text(crop)
        if ink is None:
            return "", ""
        key=source,np.packbits(ink).tobytes()
        if key not in self.cache:
            raw=vision.ocr(crop,self.profile,page=True)
            self.cache[key]=raw
            if len(self.cache)>8:
                self.cache.popitem(last=False)
        raw=self.cache[key]
        category=parse_result(raw,personal=personal)
        if category and not personal:
            # Do not borrow the owner from a neighbouring announcement or
            # record row. A wrapped line can be revisited on a later frame.
            lines=[line for line in raw.splitlines() if parse_result(line)==category]
            if len(lines)!=1:
                return "", ""
            raw=lines[0]
        return category, raw if category else ""

    def observe(self,image,*,known_game_phase=False,read_notice=True,confirmed_hero=False):
        result={"hero":"","role_evidence":"","round":None,"activation":False,
                "category":"","raw":"","source":"","notice_round":None}
        if not known_game_phase and checked_selection(image):
            result["role_evidence"]="selection"
            return result
        number=round_of(image)
        result["round"]=number
        # The red person badge identifies your row. Another bidder can play the
        # exact same character, so neither their portrait nor a seat number suffices.
        owner=_own_badge(image)
        personal=owner and _ye_face(image)
        if personal:
            result.update(hero="ye_shunguang",role_evidence="hud")
        if number in (1,2,3) and _own_activation(image):
            result.update(hero="ye_shunguang",role_evidence="skill_banner",activation=True)
            # The observed banner contains only the skill title and the seat.
            # Its actual result must be read independently from the board.
            return result
        if not read_notice:
            return result
        if number in (1,2,3) and (owner or confirmed_hero):
            zones=[((15,152,179,197),"self_banner",True),((231,160,729,270),"announcement",False)]
        elif opening_capture.records_visible(image):
            # Only inspect the first record. A row must itself identify both
            # the player's skill and its round; no attribution from nearby rows.
            zones=[((742,108,1203,153),"record",False)]
        else:
            return result
        for box,source,local in zones:
            category,raw=self._read(image,box,source,local)
            if not category:
                continue
            notice_round=number
            if source=="record":
                if "品类揭示" not in raw and "叶瞬光" not in raw:
                    continue
                found=re.findall(r"第\s*([123])\s*回合",raw)
                if len(found)!=1:
                    continue
                notice_round=int(found[0])
            result.update(category=category,raw=raw,source="record" if source=="record" else "announcement",notice_round=notice_round)
            break
        return result
