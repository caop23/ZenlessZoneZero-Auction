"""Advisory comparison of a revealed board crop with catalog thumbnails."""

from base64 import b64decode
from functools import lru_cache
from io import BytesIO
import re

import numpy as np
from PIL import Image, ImageFilter, UnidentifiedImageError

from .vision import decode_image


SIZE = 28
COORDS = np.linspace(-1, 1, SIZE, dtype=np.float32)
WEIGHT = np.clip(1.3 - np.hypot(COORDS[:, None], COORDS[None, :]), 0, 1)
LUMA = np.array([.299, .587, .114], dtype=np.float32)
CHANNELS = np.array([.70, .25, .05], dtype=np.float32)


def features(image):
    small = image.convert("RGB").resize((SIZE, SIZE), Image.Resampling.BILINEAR)
    difference = np.asarray(small, dtype=np.float32) - np.asarray(
        small.filter(ImageFilter.GaussianBlur(2.2)), dtype=np.float32)
    red, green, blue = difference.transpose(2, 0, 1)
    projections = (difference @ LUMA, red - green, green - blue)
    result = np.asarray([(channel - np.median(channel)) * WEIGHT for channel in projections]).reshape(3, -1)
    return result / np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1)


@lru_cache(maxsize=768)
def thumbnail_features(encoded):
    with Image.open(BytesIO(b64decode(encoded, validate=True))) as image:
        w, h = image.size
        if not (12 <= w <= 256 and 12 <= h <= 256):
            raise ValueError("图鉴缩略图尺寸无效")
        # Remove the card border and most of the lower-right quality badge.
        return features(image.crop((int(.11*w), int(.12*h), int(.80*w), int(.79*h))))


def board_samples(image):
    width, height = image.size
    span = min(image.size)
    boxes = set()
    for scale in (.44, .50, .56, .62, .68, .74, .80, .86):
        half = scale*span/2
        for dx in (-.08, -.04, 0, .04, .08):
            for dy in (-.08, -.04, 0, .04, .08):
                x, y = width/2 + dx*span, height/2 + dy*span
                box = tuple(map(round, (x-half, y-half, x+half, y+half)))
                if box[0] >= 0 and box[1] >= 0 and box[2] <= width and box[3] <= height:
                    boxes.add(box)
    return np.asarray([features(image.crop(box)) for box in sorted(boxes)])


def match_art(data):
    image = decode_image(data["image"])
    if not (18 <= min(image.size) and max(image.size) <= 512):
        raise ValueError("藏品截图裁剪尺寸无效")
    candidates = data["candidates"]
    if not isinstance(candidates, list) or len(candidates) > 500:
        raise ValueError("一次最多比较 500 张图鉴缩略图")
    observed = board_samples(image)
    groups = {}
    for row in candidates:
        identifier, encoded = row["id"], row["icon"]
        if not isinstance(identifier, str) or not isinstance(encoded, str) or len(encoded) > 100000:
            continue
        token = row.get("icon_key")
        legacy = re.match(r"^scan-([a-f\d]{16})(?:-|$)", identifier)
        key = token if isinstance(token, str) and re.fullmatch(r"[a-f\d]{16}", token) else (
            legacy[1] if legacy else encoded)
        if key not in groups:
            try:
                chip = thumbnail_features(encoded)
            except (ValueError, OSError, UnidentifiedImageError):
                continue
            score = float((np.einsum("nci,ci->nc", observed, chip) @ CHANNELS).max())
            groups[key] = (score, [])
        groups[key][1].append(identifier)
    ranked = sorted(groups.values(), key=lambda group: group[0], reverse=True)
    best = ranked[0][0] if ranked else 0
    margin = best - ranked[1][0] if len(ranked) > 1 else best
    if best < .37:
        return {"status":"weak", "matches":[], "score":round(best, 3)}
    leading = [(score, ids) for score, ids in ranked if score >= .37 and best - score <= .05]
    matches = [{"id":identifier,"score":round(score, 3)} for score, ids in leading for identifier in ids]
    return {"status":"ambiguous" if len(matches)>1 or margin <= .05 else "matched", "matches":matches,
            "score":round(best, 3), "margin":round(margin, 3)}
