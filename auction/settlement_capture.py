"""Read the blind-box value tile on the settlement panel, independently of the bid."""

import base64
from io import BytesIO
import re
import unicodedata
import zlib

import numpy as np
from PIL import Image, ImageOps

from . import vision


# Binary glyph masks of the two fixed UI captions, 盲盒价值 and 获拍者花费.
# Each contains only the caption strokes normalized to 64 x 16 pixels.
def mask(encoded):
    return np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(encoded)), dtype=np.uint8)).reshape(16, 64).astype(bool)


CAPTIONS = (
    mask("eJxjZmBukHggkPD/H/sDiw/2//7/k/th+cP+X/2f+j/Gc4yB5P9/9XLlQP7/P3VsINr+x8cZ38H0ZyhdDKWNZ5RD9Ekg03lQ+v8/c4ny/yDaTKL+f4HM/38GDAUMAAlYT2c="),
    mask("eJwTbOxgbFBsuPP/c4/8n//P////vn/+XyBt2f6/cQaQLmx/2LjDsP1/5eGF+/8YsP8vfAykjdP//3+8v/1A8uP5/z//n/8j+fh/++f/9/94fvhfdfPC+T/+M//7fXhh/4965qTbhzf2/0hWrrNL3g+kH/77l2wPpJ+ff8Bs2CORfJwZAPepVJQ="),
)


def caption_matches(image, reference):
    # Bright captures lift the black bars and the antialiased glyph edges together.
    background = np.median(np.asarray(image))
    ink = image.point(lambda p: 255 if p > max(105, background + 90) else 0)
    box = ink.getbbox()
    if not box:
        return False
    glyph = ink.crop(box)
    if not 3.1 < glyph.width / glyph.height < 6.6:
        return False
    observed = np.asarray(glyph.resize((64, 16), Image.Resampling.BILINEAR)) > 110
    return (observed & reference).sum() / (observed | reference).sum() >= .63


def locate_value(image):
    """Locate paired dark caption bars above grey values. Vertical letterboxing is OK."""
    scale = image.width / 1280
    def region(x1, y1, x2, y2):
        return tuple(round(v * scale) for v in (x1, y1, x2, y2))

    height = round(image.height / scale)
    # The empty margins beside both captions switch from near black to grey together.
    top, bottom = int(height * .32), int(height * .6)
    strips = [np.asarray(image.crop(region(x, top, x+8, bottom)).convert("L").resize((4, bottom-top))).mean(axis=1)
              for x in (294, 384, 437, 530)]
    values = np.stack(strips)
    dark, light = values.max(axis=0), values.min(axis=0)
    above = np.maximum(dark[:-20], dark[7:-13])
    below = np.minimum(light[14:-6], light[20:])
    rows = np.flatnonzero((above < 85) & (below > 69) & (below-above > 50)) + top + 11
    for group in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
        if not group.size:
            continue
        y = int(np.median(group))
        if all(caption_matches(image.crop(region(x-51, y-21, x+51, y-2)).convert("L"), reference)
               for x, reference in zip((345, 490), CAPTIONS)):
            return (region(285, y+2, 405, y+26), region(278, y-29, 411, y+28))
    return None


def locate_final_value(image):
    """The three other bidders' loss amounts appear together after the item tally ends."""
    boxes = locate_value(image)
    if not boxes:
        return None
    scale = image.width / 1280
    amount_top = boxes[0][1]
    for x in (327, 417, 507):
        area = (round((x-36)*scale), round(amount_top+187*scale),
                round((x+36)*scale), round(amount_top+207*scale))
        rgb = np.asarray(image.crop(area).convert("RGB").resize((72,20)), dtype=np.int16)
        red, green, blue = rgb.transpose(2,0,1)
        ink = (red > 116) & (red-green > 44) & (red-blue > 52)
        columns = ink.sum(axis=0) >= 2
        groups = np.count_nonzero(np.diff(np.r_[False, columns, False])) // 2
        if groups < 2:
            # Bright captures join adjacent digits at the antialiased edges.
            core = ((red-green > 75) & (red-blue > 75) & ink).sum(axis=0) >= 2
            groups = np.count_nonzero(np.diff(np.r_[False, core, False])) // 2
        if groups < 2 or columns.sum() < 8 or (ink.sum(axis=1) >= 4).sum() < 5:
            return None
        # Text leaves a margin on both sides; a red button or a flat bar can overlap
        # this strip during the settlement panel's entrance animation.
        if columns[:2].any() or columns[-2:].any() or ink.mean() > .6:
            return None
    return boxes


def parse_amount(raw):
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})", text):
        raise ValueError("请核对并输入盲盒价值，例如 9,133,550")
    return int(text.replace(",", ""))


def read_value(image, boxes, profile):
    tile = image.crop(boxes[0]).convert("L")
    tile = tile.resize((round(tile.width * 96 / tile.height), 96), Image.Resampling.LANCZOS)
    variants = [ImageOps.autocontrast(tile), tile.point(lambda p: 255 if p > 62 else 0)]
    readings, numbers = [], set()
    for variant in variants:
        raw = vision.run_ocr(vision.ocr_executable(profile), vision.png(ImageOps.expand(variant, 12, fill=255)),
                             "eng", 7, "0123456789,")
        readings.append(raw)
        try:
            numbers.add(parse_amount(raw))
        except ValueError:
            pass
    preview = image.crop(boxes[1])
    preview.thumbnail((320, 150))
    data = BytesIO()
    preview.save(data, "PNG")
    return {"value": numbers.pop() if len(numbers) == 1 else None, "raw": readings,
            "tile": base64.b64encode(data.getvalue()).decode("ascii")}
