"""Compare revealed board art with catalog thumbnails."""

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


def _highpass(image):
    small = image.convert("RGB").resize((SIZE, SIZE), Image.Resampling.BILINEAR)
    return np.asarray(small, dtype=np.float32) - np.asarray(
        small.filter(ImageFilter.GaussianBlur(2.2)), dtype=np.float32)


def _normalize_features(difference):
    red, green, blue = np.moveaxis(difference, -1, 0)
    channels = np.stack((difference @ LUMA, red - green, green - blue), axis=-3)
    centered = (channels - np.median(channels, axis=(-2, -1), keepdims=True)) * WEIGHT
    flattened = centered.reshape(*centered.shape[:-2], -1)
    return flattened / np.maximum(np.linalg.norm(flattened, axis=-1, keepdims=True), 1)


def features(image):
    return _normalize_features(_highpass(image))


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


def _registered_samples(tile):
    # thumbnail_features takes the inner, slightly upper-left part of the
    # catalog icon. Register that same part of a centered, aspect-fit sprite.
    # A small shift can replace the entire emblem on otherwise identical cases.
    span = min(tile.size)
    boxes = set()
    shifts = (-.10, -.08, -.06, -.04, -.02)
    for scale in (.62, .66, .70, .74, .78):
        half = span * scale / 2
        for dx in shifts:
            x = tile.width / 2 + span * dx
            for dy in shifts:
                y = tile.height / 2 + span * dy
                boxes.add(tuple(map(round, (x-half, y-half, x+half, y+half))))
    differences = np.stack([_highpass(tile.crop(box)) for box in sorted(boxes)])
    return _normalize_features(differences)


def _contains_detail(tile, mark):
    span = .4 * min(tile.size)
    x, y = tile.width / 2, tile.height / 2
    center = tile.crop((round(x-span), round(y-span), round(x+span), round(y+span)))
    sample = np.asarray(center.convert("RGB").resize((32, 32), Image.Resampling.BILINEAR))
    if sample.std(axis=(0, 1)).max() < 9:
        return False
    # The category silhouette has a flat light fill, while a full-color sprite
    # may contain dark ink. Keep low-contrast art on bright/HDR captures when
    # the category reader did not independently recognize a silhouette.
    return not (mark.get("category") and (mark.get("glyph_score") or 0) >= .74
                and (sample.max(axis=2) < 75).mean() < .01)


def _unique_identity(tile, pool):
    chips = []
    for item in pool:
        encoded = item.get("icon")
        if not isinstance(encoded, str) or len(encoded) > 100000:
            return None
        try:
            chips.append(thumbnail_features(encoded))
        except (ValueError, OSError):
            # A same-shape entry without comparable art is still a possible
            # identity. Never promote its competitor by silently dropping it.
            return None
    observed = _registered_samples(tile)
    scores = np.einsum("nci,mci,c->nm", observed, np.asarray(chips), CHANNELS).max(axis=0)
    order = np.argsort(scores)
    winner = order[-1]
    if scores[winner] < .82 or (len(order) > 1 and scores[winner] - scores[order[-2]] < .12):
        return None
    return pool[winner]


def identify_board_art(image, layout, marks, catalog):
    """Return strong catalog identities by one-based anchor for a single frame.

    The caller decides how many independent frames to require. All entries of
    the observed quality and dimensions compete, even when a solver, OCR glyph
    or user selection would have narrowed the candidate list further.
    """
    if not layout or not catalog:
        return {}
    from .solver import item_cells

    pools = {}
    for item in catalog:
        try:
            cells = item_cells(item)
            shape = (max(c for _, c in cells)+1, max(r for r, _ in cells)+1)
        except (ValueError, KeyError, TypeError):
            continue
        pools.setdefault((item.get("rarity"), *shape), []).append(item)

    sx, sy = (length/ref for length, ref in zip(image.size, layout["reference"]))
    x, y, w, h = layout["region"]
    rows, cols = layout["grid"]
    found = {}
    for mark in marks:
        width, height = mark.get("width"), mark.get("height")
        pool = pools.get((mark.get("rarity"), width, height))
        if not pool or not mark.get("rarity") or mark.get("outline") == "dashed":
            continue
        row, col = mark["row"], mark["col"]
        if row < 1 or col < 1 or col+width-1 > cols or row+height-1 > rows:
            continue
        left = sx * (x + w*(col-1)/cols)
        top = sy * (y + h*(row-1)/rows)
        box = tuple(map(round, (left, top, left + sx*w*width/cols, top + sy*h*height/rows)))
        if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
            continue
        tile = image.crop(box)
        if min(tile.size) < 24 or not _contains_detail(tile, mark):
            continue
        item = _unique_identity(tile, pool)
        if item:
            found[row, col] = {"item_id": item["id"], "category": item["category"], "rarity": item["rarity"]}
    return found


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
