"""Fixed-layout extraction. Everything returned by OCR is a reviewable suggestion."""

import base64
import csv
from colorsys import rgb_to_hsv
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import blake2s
import json
from io import BytesIO, StringIO
from math import ceil, floor
import os
import re
import shutil
from statistics import median
import subprocess
from time import perf_counter
import unicodedata

import numpy as np
from PIL import Image, ImageChops, ImageOps


ALIASES = {
    "战术装备": ("战术装备",), "工业物资": ("工业物资",),
    "珠宝饰品": ("珠宝饰品",), "音像文件": ("音像文件", "音像档案"),
    "收藏纪念": ("收藏纪念",), "日用服饰": ("日用服饰", "服饰日用"),
}

# Geometry calibrated from the full 2560 × 1440 game window. The image is
# processed at half resolution. Card rows are located anew in every frame.
GAME_CATALOG = {
    "first_card": [758,118,207,122], "stride": [214,130.5], "rows": 5, "cols": 2,
    "clip_top": 108, "clip_bottom": 541,
    "category": [31,7,79,26], "glyph": [10,7,20,24], "icon": [12,44,65,66],
    "rarity_sample": [14,49,8,42], "price": [108,82,83,27], "price_fallback": [103,79,89,30],
    "shape_lattice": [160.5,15,7.1,7.1,5],
}


def png(image):
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def decode_image(encoded):
    if not isinstance(encoded, str):
        raise ValueError("缺少图片")
    data = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
    with Image.open(BytesIO(data)) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError("请将图片缩小至 2500 万像素以下")
        return ImageOps.exif_transpose(image).convert("RGB")


def normalize(image, profile):
    width, height = map(int, profile["reference"])
    if not (128 <= width <= 3840 and 96 <= height <= 2160):
        raise ValueError("识别参考尺寸超出范围")
    return image.resize((width, height), Image.Resampling.LANCZOS)


def crop(image, region):
    x, y, width, height = map(int, region)
    if not (0 <= x < x + width <= image.width and 0 <= y < y + height <= image.height):
        raise ValueError(f"识别区域超出参考图像 {region!r}")
    return image.crop((x, y, x + width, y + height))


@lru_cache(maxsize=384)
def run_ocr(executable, image, language, psm, whitelist, tsv=False):
    command = [executable, "stdin", "stdout", "-l", language, "--psm", str(psm)]
    if whitelist:
        command += ["-c", f"tessedit_char_whitelist={whitelist}"]
    if tsv:
        command.append("tsv")
    environment = dict(os.environ)
    environment.setdefault("OMP_THREAD_LIMIT", "1")
    result = subprocess.run(command, input=image, capture_output=True, timeout=20,
                            env=environment,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip())
    return unicodedata.normalize("NFKC", result.stdout.decode("utf-8", "replace")).strip()


@lru_cache(maxsize=8)
def resolve_ocr_executable(command, path, extensions):
    return shutil.which(command, path=path)


def ocr_executable(profile):
    executable = resolve_ocr_executable(profile.get("tesseract") or "tesseract",
                                        os.environ.get("PATH"), os.environ.get("PATHEXT"))
    if not executable:
        raise ValueError("找不到 Tesseract，请在识别配置里填写可执行文件路径")
    return executable


def prepare_text(image):
    gray = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=1)
    gray = gray.resize((gray.width * 3, gray.height * 3), Image.Resampling.LANCZOS)
    histogram = gray.histogram()
    dark = 2 * sum(histogram[:128])
    pixels = gray.width * gray.height
    invert = dark > pixels
    if dark == pixels:
        lower = max(i for i in range(128) if histogram[i])
        upper = next(i for i in range(128, 256) if histogram[i])
        invert = lower + upper < 256
    if invert:
        gray = ImageOps.invert(gray)
    return gray


def ocr(image, profile, *, page=False):
    gray = ImageOps.expand(prepare_text(image), border=12, fill=255)
    return run_ocr(ocr_executable(profile), png(gray), profile.get("language", "chi_sim+eng"), 6 if page else 7, "")


def price_mask(image, cutoff):
    # Using the least bright RGB channel suppresses the blue currency icon
    # while keeping the white digits. Estimate the threshold in each crop.
    r, g, b = image.split()
    white = ImageChops.darker(r, ImageChops.darker(g, b))
    histogram = white.histogram()
    bright = 0
    for level in range(255, -1, -1):
        bright += histogram[level]
        if bright >= white.width * white.height * 0.035:
            break
    threshold = max(76, round(level * cutoff))
    mask = white.point(lambda value: 255 - round(255 * max(0, min(1, (value - threshold) / max(10, level - threshold)))))
    return mask.resize((mask.width * 4, mask.height * 4), Image.Resampling.LANCZOS)


def batch_ocr(executable, images, language, whitelist=""):
    """Recognize a vertical strip of card regions and map tokens back to slots."""
    results = []
    for start in range(0, len(images), 48):
        batch = images[start:start + 48]
        stride = max(image.height for image in batch) + 30
        canvas = Image.new("L", (max(image.width for image in batch) + 40, stride * len(batch)), 255)
        for i, image in enumerate(batch):
            canvas.paste(image, (20, i * stride + (stride - image.height) // 2))
        tsv = run_ocr(executable, png(canvas), language, 6, whitelist, tsv=True)
        tokens = [[] for _ in batch]
        for row in csv.DictReader(StringIO(tsv), delimiter="\t"):
            if row["level"] != "5" or not row["text"].strip():
                continue
            top, height = int(row["top"]), int(row["height"])
            slot = (top + height // 2) // stride
            if 0 <= slot < len(tokens):
                tokens[slot].append((int(row["left"]), row["text"], float(row["conf"])))
        for entries in tokens:
            entries.sort()
            text = " ".join(word for _, word, _ in entries)
            confidence = min((score for _, word, score in entries if word.strip(",.")), default=0)
            results.append((text, confidence))
    return results


def choose_price(readings):
    votes = {}
    for raw, confidence in readings:
        number = "".join(raw.split()).rstrip(",.")
        if not re.fullmatch(r"(?:[0-9]{1,10}|[0-9]{1,3}(?:[,.][0-9]{3})+)", number):
            continue
        digits = number.translate(str.maketrans("", "", ",."))
        if len(digits) <= 10:
            votes.setdefault(int(digits), []).append(confidence)
    reliable = [value for value, scores in votes.items() if max(scores) >= 60]
    if len(reliable) == 1 and len(votes[reliable[0]]) >= 2:
        value = reliable[0]
        return value, f"{value:,}", ""
    if votes:
        candidates = " / ".join(f"{value:,}" for value in (reliable or votes))
        return None, candidates, f"价格待核对：{candidates}"
    return None, "", "价格未识别"


def catalog_text(tiles, layout, profile):
    executable = ocr_executable(profile)
    categories, prices = [], []
    for tile in tiles:
        categories.append(prepare_text(crop(tile, layout["category"])))
        options = [crop(tile, layout[key]) for key in ("price", "price_fallback") if key in layout]
        prices.extend(price_mask(option, level) for level in (0.52, 0.72) for option in options)
    variants = len(prices) // len(tiles)
    failed = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        category_job = pool.submit(batch_ocr, executable, categories, profile.get("language", "chi_sim+eng"))
        price_job = pool.submit(batch_ocr, executable, prices, "eng", "0123456789,")
        results = []
        for job, count in ((category_job, len(categories)), (price_job, len(prices))):
            try:
                results.append(job.result())
            except (ValueError, subprocess.TimeoutExpired) as error:
                failed.append(str(error))
                results.append([("", 0)] * count)
    category_results, price_results = results
    return [(name, price_results[i*variants:(i+1)*variants])
            for i, (name, _) in enumerate(category_results)], failed


def classify_color(rgb):
    hue, saturation, value = rgb_to_hsv(*(v / 255 for v in rgb))
    hue *= 360
    if value < 0.12:
        return None
    if saturation < 0.21:
        return "white"
    if hue < 25 or hue >= 325:
        return "Z"
    if hue < 78:
        return "S"
    if hue < 165:
        return "C"
    if hue < 255:
        return "B"
    return "A"


def read_category(raw):
    raw = re.sub(r"\s", "", raw)
    for label, spellings in ALIASES.items():
        if any(spelling in raw for spelling in spellings):
            return label
    ranked = sorted(((max(SequenceMatcher(None, s, raw).ratio() for s in spellings), name)
                     for name, spellings in ALIASES.items()), reverse=True)
    return ranked[0][1] if ranked[0][0] >= 0.74 and ranked[0][0] > ranked[1][0] else ""


def glyph_mask(chip, threshold=118):
    gray = ImageOps.grayscale(chip)
    mask = gray.point(lambda p: 255 if p >= threshold else 0)
    box = mask.getbbox()
    if not box or box[2] - box[0] < 5 or box[3] - box[1] < 5:
        return ""
    thumb = mask.crop(box)
    pixels = thumb.resize((18, 18), Image.Resampling.BILINEAR)
    bits = "".join("1" if p >= 128 else "0" for p in pixels.getdata())
    return bits if 40 <= bits.count("1") <= 280 else ""


def guess_category(glyph, templates):
    if not glyph:
        return "", None
    scores = {}
    for category, masks in templates.items():
        for mask in masks:
            if len(mask) == len(glyph):
                union = sum(a == "1" or b == "1" for a, b in zip(mask, glyph))
                score = sum(a == b == "1" for a, b in zip(mask, glyph)) / max(1, union)
                scores[category] = max(scores.get(category, 0), score)
    ranked = sorted(((score, category) for category, score in scores.items()), reverse=True)
    if not ranked:
        return "", None
    score, category = ranked[0]
    separation = score - (ranked[1][0] if len(ranked) > 1 else 0)
    return (category if score >= 0.57 and separation >= 0.07 else ""), round(score, 3)


def catalog_shape(tile, layout):
    x, y, step_x, step_y, size = layout["shape_lattice"]
    cells = []
    for r in range(size):
        for c in range(size):
            ax, ay = round(x + c * step_x), round(y + r * step_y)
            sample = tile.crop((ax - 1, ay - 1, ax + 2, ay + 2)).convert("L")
            if median(sample.getdata()) > 105:
                cells.append([r, c])
    return cells


def catalog_cards(image, layout):
    """Locate the dark header edge and grey body edge of every visible card."""
    left, top, width, height = layout["first_card"]
    dx, dy = layout["stride"]
    clip_top = max(2, layout.get("clip_top", 0))
    clip_bottom = min(image.height, layout["clip_bottom"])
    if height < 20 or width < 24 or dy < 1:
        return []
    gray = image.convert("L")
    pixels = gray.load()
    cards = []
    for column in range(layout["cols"]):
        x = round(left + column * dx)
        if x < 0 or x + width > image.width:
            continue
        points = [x + round(width*f) for f in (.09,.16,.25,.35,.44,.55,.65,.70,.90)]
        levels = [median(pixels[px,y] for px in points) for y in range(image.height)]
        candidates = []
        for y in range(clip_top,clip_bottom-height+1):
            bottom = y+height
            if bottom+2 >= image.height:
                break
            old = median(levels[max(0,y-3):y])
            header = median(levels[y:y+3])
            rise = header-old
            fall = median(levels[bottom-4:bottom-1])-median(levels[bottom:bottom+3])
            if old>35 or not 24<=header<=68 or rise<11 or fall<29:
                continue
            lattice_x,lattice_y,*_ = layout["shape_lattice"]
            sx,sy = round(x+lattice_x),round(y+lattice_y)
            if not (0<sx<image.width-1 and 0<sy<image.height-1):
                continue
            if median(pixels[a,b] for a in range(sx-1,sx+2) for b in range(sy-1,sy+2))<=105:
                continue
            # Favor the calibrated alignment when it matches the image edges.
            aligned = abs(y - (top + round((y-top)/dy)*dy)) < 0.8
            candidates.append((rise+0.40*fall+(6 if aligned else 0), levels[y]-levels[y-1], y))
        accepted = []
        for _, _, y in sorted(candidates,key=lambda candidate:(-candidate[0],-candidate[1],candidate[2])):
            if all(abs(y-other)>=height for other in accepted):
                cards.append((x,y,width,height,column+1))
                accepted.append(y)
    cards.sort(key=lambda card:(card[1],card[0]))
    # Rows in both columns share an anchor, within JPEG/edge rounding noise.
    anchors = []
    for x,y,w,h,column in cards:
        if not anchors or y-anchors[-1]>max(4,round(h*.10)):
            anchors.append(y)
    located = [(x,y,w,h,column,max(i for i,a in enumerate(anchors,1) if a<=y))
               for x,y,w,h,column in cards]
    return sorted((card for card in located if card[5]<=layout["rows"]),key=lambda card:(card[5],card[4]))


def resolve_catalog(image, profile):
    normalized = normalize(image,profile)
    layout = profile["catalog"]
    cards = catalog_cards(normalized,layout)
    if abs(image.width/image.height-16/9) < .15 and layout != GAME_CATALOG:
        game = normalize(image,{"reference":[1280,720]})
        game_cards = catalog_cards(game,GAME_CATALOG)
        if len(game_cards)>len(cards):
            return game,GAME_CATALOG,game_cards
    return normalized,layout,cards


def catalog_record_id(record):
    """Separate visually identical cards when their read attributes differ."""
    base = f"scan-{record['icon_key']}"
    if (not record.get("category") or not record.get("rarity") or record.get("value") is None
            or [0, 0] not in record.get("cells", [])):
        return base
    identity = (record["category"], record["rarity"], sorted(record["cells"]), record["value"])
    data = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{base}-{blake2s(data, digest_size=8).hexdigest()}"


def scan_catalog(image, profile):
    started = perf_counter()
    image,layout,cards = resolve_catalog(image,profile)
    rows = []
    tiles = []
    warnings = []
    for x,y,width,height,column,row in cards:
        bounds = [x,y,width,height]
        tile = crop(image,bounds)
        shape = catalog_shape(tile,layout)
        thumb = crop(tile,layout["icon"])
        rarity_chip = crop(tile,layout["rarity_sample"])
        votes = [classify_color(p) for p in rarity_chip.getdata()]
        votes = [v for v in votes if v not in (None,"white")]
        rarity = max(sorted(set(votes)),key=votes.count) if votes else ""
        token = blake2s(thumb.resize((18,18)).tobytes(),digest_size=8).hexdigest()
        errors = []
        if not shape or [0,0] not in shape:
            errors.append("轮廓未定位")
        if not rarity:
            errors.append("品质未识别")
        tiles.append(tile)
        rows.append({"icon_key":token,"cells":shape,"rarity":rarity,"bounds":bounds,
                     "glyph":glyph_mask(crop(tile,layout["glyph"]),135),"warnings":errors,
                     "row":row,"column":column,"icon":base64.b64encode(png(thumb)).decode("ascii")})
    if not rows:
        warnings.append("没有找到完整图鉴卡片，请核对参考尺寸和卡片区域")
    else:
        try:
            readings, failures = catalog_text(tiles, layout, profile)
            warnings.extend(failures)
        except ValueError as error:
            readings = [("", [])] * len(rows)
            warnings.append(str(error))
        for row, tile, (category_raw, price_reads) in zip(rows, tiles, readings):
            category = read_category(category_raw)
            value, price_raw, warning = choose_price(price_reads)
            row.update(category=category, value=value, raw_category=category_raw, raw_price=price_raw,
                       price_reads=[{"text": text, "confidence": round(confidence, 1)} for text, confidence in price_reads])
            if not category:
                row["warnings"].append("品类未识别")
            if warning:
                row["warnings"].append(warning)
                region = layout.get("price_fallback", layout["price"])
                row["price_crop"] = base64.b64encode(png(crop(tile, region))).decode("ascii")
            row["id"] = catalog_record_id(row)
    return {"records": rows, "warnings": warnings, "elapsed_ms": round((perf_counter()-started)*1000),
            "reference": image.size}


def catalog_change(before, after, profile):
    """Measure changes inside the card list without counting unrelated timers."""
    layout = profile["catalog"]
    width, height = profile["reference"]
    x, top, card_width, _ = layout["first_card"]
    left = max(0, x)
    right = min(width, x + (layout["cols"] - 1) * layout["stride"][0] + card_width)
    top = max(0, layout.get("clip_top", top))
    bottom = min(height, layout["clip_bottom"])
    region = [left, top, right - left, bottom - top]
    frames = [crop(normalize(image, profile), region).convert("L") for image in (before, after)]
    difference = ImageChops.difference(*frames).histogram()
    return round(100 * sum(difference[16:]) / (frames[0].width * frames[0].height), 2)


def catalog_shift(before, after, profile):
    """Measure the upward shift of shared pixels. Require a whole card of overlap."""
    layout = profile["catalog"]
    x,y,w,h = layout["first_card"]
    width = round((layout["cols"]-1)*layout["stride"][0]+w)
    top = layout.get("clip_top",y)
    height = layout["clip_bottom"]-top
    if height<h+1:
        return None
    images = []
    for source in (before,after):
        region = crop(normalize(source,profile),[x,top,width,height]).convert("L")
        images.append(np.asarray(region.resize((56,height),Image.Resampling.BILINEAR),dtype=np.int16))
    prev,next_frame = images
    if np.mean(np.abs(prev-next_frame)) < 1.5:
        return 0
    scores = [(float(np.abs(prev[shift:]-next_frame[:-shift]).mean()),shift)
              for shift in range(1,height-h+1)]
    error,shift = min(scores)
    separated = [score for score,other in scores if abs(other-shift)>4]
    if error>7.0 or (separated and min(separated)-error<1.0):
        return None
    return shift


def cell_color(image, x, y, sx, sy):
    samples = [image.getpixel((round(x + a * sx), round(y + b * sy)))
               for a in (0.22, 0.32, 0.68, 0.78) for b in (0.22, 0.32, 0.68, 0.78)]
    rgb = tuple(median(pixel[i] for pixel in samples) for i in range(3))
    return classify_color(rgb), max(rgb)


def edge(image, x, y, span, depth, vertical, direction, background):
    """Compare the most prominent straight line inside an expected cell edge."""
    def color_at(along, offset):
        point = (x + direction * offset, y + along) if vertical else (x + along, y + direction * offset)
        a = max(0, min(image.width - 1, round(point[0])))
        b = max(0, min(image.height - 1, round(point[1])))
        return max(image.getpixel((a, b)))
    along = [span * i / 20 for i in (3, 4, 5, 6, 14, 15, 16, 17)]
    levels = [[color_at(t, depth * k / 32) for t in along] for k in range(-1, 6)]
    strengths = [max(col) - background for col in zip(*levels)]
    # The dark grid gap extends across the side. Art in a multi-cell item
    # can have an equally dark center while leaving the ends uninterrupted.
    seam_points = [span*i/20 for i in (2, 3, 4, 5, 15, 16, 17, 18)]
    seam = [sorted(color_at(t, depth*k/32) for t in seam_points)[-2] for k in range(-3, 4)]
    return round(median(strengths), 1), sum(v >= 12 for v in strengths) / len(strengths), background - min(seam)


def scan_board(image, profile, templates):
    x, y, w, h = map(float, profile["board"]["region"])
    rows, cols = map(int, profile["board"]["grid"])
    if not (1 <= rows <= 10 and 1 <= cols <= 12 and w >= 60 and h >= 60):
        raise ValueError("棋盘识别区域或网格无效")
    crop(image, [x, y, w, h])
    sx, sy = w / cols, h / rows
    cells = {}
    for r in range(rows):
        for c in range(cols):
            left, top = x + c * sx, y + r * sy
            color, brightness = cell_color(image, left, top, sx, sy)
            threshold = (profile["board"].get("fill_min", 34) if color == "white"
                         else profile["board"].get("color_fill_min", 31))
            if color is None or brightness < threshold:
                continue
            edges = {"l": edge(image, left, top, sy, sx, True, 1, brightness),
                     "r": edge(image, left + sx, top, sy, sx, True, -1, brightness),
                     "t": edge(image, left, top, sx, sy, False, 1, brightness),
                     "b": edge(image, left, top + sy, sx, sy, False, -1, brightness)}
            cells[r, c] = (color, edges, brightness)
    remaining = set(cells)
    marks = []
    gap_min = profile["board"].get("gap_min", 15)
    while remaining:
        seed = min(remaining)
        component = {seed}
        remaining.remove(seed)
        queue = [seed]
        while queue:
            r, c = queue.pop()
            for dr, dc, side, other in [(1, 0, "b", "t"), (-1, 0, "t", "b"), (0, 1, "r", "l"), (0, -1, "l", "r")]:
                neighbor = r + dr, c + dc
                if neighbor not in remaining or cells[neighbor][0] != cells[r, c][0]:
                    continue
                fill_level = min(cells[r, c][2], cells[neighbor][2])
                seam_drop = min(cells[r, c][1][side][2], cells[neighbor][1][other][2])
                if seam_drop < max(gap_min, fill_level * 0.18):
                    component.add(neighbor)
                    remaining.remove(neighbor)
                    queue.append(neighbor)
        r, c = seed
        min_col = min(j for _, j in component)
        height = max(i for i, _ in component) - r + 1
        width = max(j for _, j in component) - min_col + 1
        if len(component) != width * height:
            for i, j in sorted(component - {seed}):
                remaining.add((i, j))
            c, width, height = seed[1], 1, 1
            component = {seed}
        else:
            c = min_col
        border = [(cells[i, j][1][name]) for i, j in component for name, at_edge in
                  [("l", j == c), ("r", j == c + width - 1), ("t", i == r), ("b", i == r + height - 1)]
                  if at_edge]
        color = cells[seed][0]
        strong = sum(power >= 10 and continuous >= 0.65 for power, continuous, _ in border) / len(border)
        if strong < 0.25 and color == "white":
            continue
        cx, cy = x + (c + width / 2) * sx, y + (r + height / 2) * sy
        glyph_x, glyph_y = [max(5, round(min(sx, sy) * scale)) for scale in (0.41, 0.34)]
        chip = image.crop((round(cx) - glyph_x, round(cy) - glyph_y,
                           round(cx) + glyph_x, round(cy) + glyph_y))
        threshold = 118
        if color == "white":
            threshold = max(threshold, round(median(ImageOps.grayscale(chip).get_flattened_data()) + 10))
        glyph = glyph_mask(chip, threshold)
        category, score = guess_category(glyph, templates)
        mark = {"row": r + 1, "col": c + 1, "rarity": "" if color == "white" else color,
                "category": category, "glyph": glyph, "glyph_score": score,
                "confidence": round(strong, 2), "detected_width": width, "detected_height": height}
        # A dashed colored tile reveals the anchor's quality while its footprint is hidden.
        partial = width == height == 1 and color != "white" and dashed_tile(image, x+c*sx, y+r*sy, sx, sy)
        if strong >= 0.70 and not partial:
            mark.update(width=width, height=height)
        marks.append(mark)
    return marks


def dashed_tile(image, x, y, w, h):
    light = np.asarray(image.crop((max(0, round(x)-1), max(0, round(y)-1),
                                   round(x+w)+2, round(y+h)+2))).max(axis=2)
    # Follow the brightest border pixel along each side, excluding its corners.
    dotted = 0
    for strip in (light[:6], light[-6:], light.T[:6], light.T[-6:]):
        margin = max(1, round(strip.shape[1] * .12))
        levels = strip[:, margin:-margin].max(axis=0)
        low, high = np.percentile(levels, (10, 90))
        if high-low >= 20 and np.count_nonzero(np.diff(levels > (low+high)/2)) >= 3:
            dotted += 1
    return dotted >= 3


def selector_from_text(line):
    selector = {}
    for name, aliases in ALIASES.items():
        if any(alias in line for alias in aliases):
            selector["categories"] = [name]
            break
    quality = re.search(r"(?<![A-Z])([CBASZ])(?:级|品质|品质的)", line)
    area = re.search(r"占(?:据|格(?:恰好)?为)?(\d+)格(?:的)?(?:藏品|物品)", line)
    if quality:
        selector["rarities"] = [quality[1]]
    if area:
        selector["areas"] = [int(area[1])]
    return selector


def known_clue_subject(text):
    subject = text.removeprefix("所有").removesuffix(",其").removesuffix("的")
    return bool(re.fullmatch(
        r"(?:(?:[CBASZ](?:级|品质)|占(?:据|格(?:恰好)?为)?\d+格(?:的)?|本局|盲盒内)?"
        r"(?:藏品|物品))", subject)
        or any(subject in (alias + "藏品", alias + "类藏品")
               for spellings in ALIASES.values() for alias in spellings))


CLUE_TERMS = {
    "average": ("平均单件价值", "平均价值"),
    "value": ("总价值",),
    "cells": ("总占格数", "总占格", "占据格数", "占用格数"),
    "count": ("总数量", "总件数", "藏品数量", "藏品件数"),
    "extreme_area": ("占格最多",),
    "extreme_rarity": ("最高品质", "品质最高"),
    "extreme_value": ("最高价值", "价值最高"),
    "all": ("全部", "揭示"),
    "note": ("随机显示",),
}


def validate_clue_terms(custom):
    if custom is None:
        return CLUE_TERMS
    if not isinstance(custom, dict) or set(custom) - CLUE_TERMS.keys():
        raise ValueError("线索匹配模板包含未知类型")
    terms = dict(CLUE_TERMS)
    for key, variants in custom.items():
        if (not isinstance(variants, list) or not 1 <= len(variants) <= 12
            or any(not isinstance(term, str) or not 1 <= len(term.strip()) <= 24 for term in variants)):
            raise ValueError("每种模板需要 1 至 12 个关键词，每个不超过 24 字")
        terms[key] = list(dict.fromkeys(re.sub(r"\s+", "", term) for term in variants))
    return terms


def parse_clues(text, *, strict=False, custom=None):
    terms = validate_clue_terms(custom)
    metrics = [(kind, "|".join(re.escape(term) for term in sorted(terms[kind], key=len, reverse=True)))
               for kind in ("average", "value", "cells", "count")]
    guesses = []
    for source in text.splitlines():
        line = re.sub(r"\s+", "", source).strip()
        if len(line) < 5:
            continue
        where = selector_from_text(line)
        extreme = next((metric for metric in ("area", "rarity", "value")
                        if any(word in line for word in terms["extreme_" + metric])), None)
        sample = re.fullmatch(
            r"随机(?:抽取|显示)?1件(?P<scope>.+?(?:藏品|物品))的(?P<metric>价值|占格数)"
            r"(?:为|是|:|=)(?P<value>\d{1,3}(?:,\d{3})+|\d+)(?:格)?[。.!]?", line)
        if sample and extreme and any(word in sample["scope"] for word in terms["extreme_" + extreme]):
            guesses.append({"kind":"extreme", "metric":extreme, "where":where, "targets":[],
                            "sample_metric":"value" if sample["metric"]=="价值" else "area",
                            "value":int(sample["value"].replace(",", "")), "text":source})
            continue
        for metric, labels in metrics:
            match = re.search(r"(?:" + labels + r")(?:为|是|:|=)((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?![\d,]|\.\d)", line)
            if match:
                if strict and (not known_clue_subject(line[:match.start()])
                               or not re.fullmatch(r"(?:件|格)?[。.!]?", line[match.end():])):
                    break
                value = match[1].replace(",", "")
                if metric == "average" or value.isdigit():
                    guesses.append({"kind": metric, "where": where,
                                    "value": value if metric == "average" else int(value), "text": source})
                break
        else:
            reveal = re.fullmatch(
                r"(随机显示|显示|随机揭示|揭示)((?:\d+件)?[^。！？?]*?)(?:藏品|物品)的?"
                r"((?:轮廓|品质|品类|类型|稀有度|完整信息)(?:(?:、|,|和|及|与)(?:轮廓|品质|品类|类型|稀有度|完整信息))*)[。.!]?", line)
            if reveal:
                fields = {"轮廓":"shape", "品质":"rarity", "稀有度":"rarity", "品类":"category",
                          "类型":"category", "完整信息":"identity"}
                amount = re.match(r"(\d+)件", reveal[2])
                clue = {"kind":"extreme" if extreme else "reveal", "where":where, "targets":[],
                        "revealed":list(dict.fromkeys(fields[key] for key in re.split(r"、|,|和|及|与", reveal[3]))),
                        "selection":"random" if reveal[1].startswith("随机") else
                        "all" if "所有" in reveal[2] or "全部" in reveal[2] else "specified", "text":source}
                if amount:
                    clue["reveal_count"] = int(amount[1])
                if extreme:
                    clue["metric"] = extreme
                guesses.append(clue)
            elif extreme and "显示" in line and "?" not in line:
                guesses.append({"kind":"extreme", "metric":extreme, "where":where, "targets":[], "text":source})
            elif where and all(word in line for word in terms["all"]):
                guesses.append({"kind": "all", "where": where, "value": None, "targets": [], "text": source})
            elif any(word in line for word in terms["note"]):
                guesses.append({"kind": "note", "text": source})
    return guesses


STAGE_LABELS = {"线索购买": "purchase", "公共线索": "public", "线索拍卖": "auction"}
STAGE_CARD_SIZE = (446, 441)
STAGE_CARD_STRIDE = 145


def stage_title(source, profile):
    # The round and phase names are separate. Mask the yellow phase label so
    # the red countdown and neighboring white round text cannot enter OCR.
    width, height = source.size
    rect = [round(pos * scale) for pos, scale in zip((694, 26, 103, 29),
                                                    (width / 1280, height / 720) * 2)]
    title = crop(source, rect).resize((103, 29), Image.Resampling.LANCZOS)
    plain = re.sub(r"\s+", "", ocr(title, profile))
    if plain in STAGE_LABELS:
        return STAGE_LABELS[plain], plain
    r, g, b = np.asarray(title, dtype=np.int16).transpose(2, 0, 1)
    yellow = (r >= 145) & (g >= 106) & (r - b >= 59) & (g - b >= 33)
    mask = Image.fromarray(np.where(yellow, 0, 255).astype(np.uint8))
    mask = ImageOps.expand(mask.resize((412, 116)), border=12, fill=255)
    raw = run_ocr(ocr_executable(profile), png(mask), "chi_sim", 7, "")
    if "拍卖" in raw:
        return "auction", raw
    if raw.startswith("公共"):
        return "public", raw
    if "购买" in raw:
        return "purchase", raw
    return "", raw or plain


def stage_card_confirmed(card, phase):
    r, g, b = np.asarray(card.crop((358, 53, 442, 140)), dtype=np.int16).transpose(2, 0, 1)
    green = (g >= 145) & (g - r >= 55) & (g - b >= 35)
    if green.mean() < 0.13:
        return False
    r, g, b = np.asarray(card.crop((19, 108, 118, 137)), dtype=np.int16).transpose(2, 0, 1)
    gold = (r >= 142) & (g >= 107) & (r - b >= 45) & (g - b >= 20)
    return gold.mean() >= 0.25 if phase == "auction" else gold.mean() < 0.25


def stage_card_text(chip, profile):
    # The game wraps long values after the thousands comma. Keep the original
    # lines for review, but read the text bands independently before joining.
    rgb = np.asarray(chip)
    activity = (rgb.max(axis=2) >= 145).sum(axis=1) > 4
    bands = list(re.finditer("1{5,}", "".join("1" if active else "0" for active in activity)))
    if len(bands) < 2:
        return ocr(chip, profile, page=True)
    return "\n".join(ocr(chip.crop((0, max(0, band.start() - 2),
                                     chip.width, min(chip.height, band.end() + 2))), profile)
                     for band in bands)


def parse_stage_text(raw, custom=None):
    text = "".join(unicodedata.normalize("NFKC", raw).splitlines())
    # At this size OCR can read a white edge beside “所有” as 人.
    text = re.sub(r"^所有人(?=[CBASZ]级藏品)", "所有", text)
    text = text.replace("泸品", "藏品").replace("轮廊", "轮廓").replace("完玫信息", "完整信息")
    text = re.sub(r"(?<=\.\d\d)[。.]?,$", "。", text)
    return [] if "?" in text else parse_clues(text, strict=True, custom=custom)


def observed_clues(raw, source, custom=None):
    matched = parse_stage_text(raw, custom)
    if not matched:
        matched = [{"kind":"note", "text":raw or "卡片正文未读出",
                    "parse_status":"unparsed", "enabled":False}]
    return [{**clue, "source":source, "raw":raw} for clue in matched]


def ability_clues(rows, custom=None):
    clues = []
    for index, raw in enumerate(rows, 1):
        if re.match(r"随机(?:获得|获取).*其他玩家.*线索", re.sub(r"\s+", "", raw)):
            continue
        clues.extend(observed_clues(raw, {"phase":"ability", "row":index}, custom))
    return clues


THEFT_AVATAR = np.frombuffer(base64.b64decode(
    "JikpKi0yRkdhiYinmpmnbGtzMzI0KConKSs1Tk10i4e8t7TezszgzcrSjIuOMTIxQkNXa2WPpJi6wbzPzcDK39DVu7O6WVhfWVt4j3yQm3qF4c3M2snHp46SrJuihYKSWlp9uKe46tXW9uPi8OHfwaSjp5WmcG6EUE9il5Wt6+Hh+Ojk+Ovm6tnVkoOjREJVKywwSFVvpaS37eDf8N7Wx7C0XFVpKywzJSsjKjE0RUdcgniDj3x7Wk9RLS0sKCon"
), dtype=np.uint8).reshape(8, 8, 3).astype(np.int16)


def scan_ability_record(source, profile, name):
    """Read the actor-avatar group in the most recent records."""
    if name != "线索窃取":
        raise ValueError("未知角色能力记录布局")
    image = source.convert("RGB").resize((1280, 720), Image.Resampling.LANCZOS)
    selected = np.asarray(image.crop((690, 26, 830, 56)), dtype=np.int16)
    close = np.asarray(image.crop((1152, 22, 1210, 62)), dtype=np.int16)
    r, g, b = selected.transpose(2, 0, 1)
    record_tab = ((r >= 111) & (g >= 131) & (g - b >= 55)).mean() > .5
    r, g, b = close.transpose(2, 0, 1)
    close_button = ((r >= 119) & (r - g >= 67) & (r - b >= 65)).mean() > .15
    rows = []
    if record_tab and close_button:
        avatar_tops = []
        for y in range(114, 253):
            image_avatar = image.crop((711, y, 740, y + 29)).resize((8, 8), Image.Resampling.BILINEAR)
            distance = np.abs(np.asarray(image_avatar, dtype=np.int16) - THEFT_AVATAR).mean()
            if distance <= 25:
                if not avatar_tops or y - avatar_tops[-1][0] > 20:
                    avatar_tops.append((y, distance))
                elif distance < avatar_tops[-1][1]:
                    avatar_tops[-1] = (y, distance)
        # A newly announced common clue can be inserted above both ability rows.
        if avatar_tops and avatar_tops[0][0] <= 178:
            for i, (y, _) in enumerate(avatar_tops):
                if i and y - avatar_tops[i - 1][0] > 65:
                    break
                end = avatar_tops[i + 1][0] - 7 if i + 1 < len(avatar_tops) else y + 44
                result = ocr(image.crop((745, y - 4, 1202, end)), profile, page=True)
                if result:
                    rows.append("".join(result.splitlines()))
    return {"phase": "ability", "ability": {"name": name, "rows": rows}, "marks": [],
            "clues": ability_clues(rows, profile["clues"].get("match_terms")),
            "raw": "\n".join(rows), "warnings": [] if rows else ["记录顶部尚未确认对应的角色头像。"]}


def scan_stage_cards(source, image, profile):
    started = perf_counter()
    phase, title = stage_title(source, profile)
    title_ms = round((perf_counter() - started) * 1000, 2)
    if not phase:
        return {"phase": "", "phase_text": title, "clues": [], "raw": "",
                "warnings": ["当前画面未识别出三个线索阶段。"], "timing_ms": {"phase": title_ms, "cards": 0}}
    panel = crop(image, profile["clues"]["region"]).resize(STAGE_CARD_SIZE, Image.Resampling.LANCZOS)
    clues, lines, warnings, confirmed = [], [], [], []
    for index in range(1 if phase == "public" else 3):
        y = index * STAGE_CARD_STRIDE
        card = panel.crop((0, y, STAGE_CARD_SIZE[0], y + 143))
        if not stage_card_confirmed(card, phase):
            continue
        if phase == "public":
            stamp = ImageOps.expand(prepare_text(card.crop((18, 108, 119, 136))), border=12, fill=255)
            label = run_ocr(ocr_executable(profile), png(stamp), "eng", 7, "GIVENBUY")
            if label != "GIVEN":
                warnings.append("公共阶段尚未确认 GIVEN 卡片，请在公示卡片出现后定帧。")
                continue
        if phase == "auction":
            r, g, b = np.asarray(card.crop((138, 73, 160, 97)), dtype=np.int16).transpose(2, 0, 1)
            red = (r >= 145) & (r - g >= 65) & (r - b >= 60)
            white = (r >= 165) & (g >= 165) & (b >= 165)
            if red.mean() < 0.075 or white.mean() < 0.04:
                warnings.append(f"第 {index + 1} 张卡片未确认录屏玩家的获拍标记。")
                continue
        if phase == "purchase":
            stamp = ImageOps.expand(prepare_text(card.crop((18, 108, 119, 136))), border=12, fill=255)
            label = run_ocr(ocr_executable(profile), png(stamp), "eng", 7, "GIVENBUY")
            if label == "GIVEN":
                continue
        chip = card.crop((136, 14, 436, 55))
        raw = stage_card_text(chip, profile)
        source_info = {"phase":phase, "card":index+1}
        terms = profile["clues"].get("match_terms")
        recognized = observed_clues(raw, source_info, terms)
        if all(clue.get("parse_status")=="unparsed" for clue in recognized):
            # Read the source pixels before reference-height resampling loses small quality letters.
            px, py, pw, ph = profile["clues"]["region"]
            rw, rh = profile["reference"]
            bounds = ((px + 136*pw/446)*source.width/rw, (py + (y+14)*ph/441)*source.height/rh,
                      (px + 436*pw/446)*source.width/rw, (py + (y+55)*ph/441)*source.height/rh)
            native = source.crop((floor(bounds[0]), floor(bounds[1]), ceil(bounds[2]), ceil(bounds[3])))
            readings = [native.resize((native.width * 2, native.height * 2), Image.Resampling.BICUBIC)]
            if "\n" in raw:
                readings.append(chip)
            for reading in readings:
                alternate = ocr(reading, profile, page=True)
                second = observed_clues(alternate, source_info, terms)
                if any(clue.get("parse_status")!="unparsed" for clue in second):
                    raw, recognized = alternate, second
                    break
        lines.append(raw)
        matched = sum(clue.get("parse_status") != "unparsed" for clue in recognized)
        confirmed.append({"card": index + 1, "raw": raw, "matches": matched})
        if not matched:
            warnings.append(f"第 {index + 1} 张已确认卡片的正文需要校对。")
        clues.extend(recognized)
    return {"phase": phase, "phase_text": title, "clues": clues, "confirmed_cards": confirmed,
            "raw": "\n\n".join(lines), "warnings": warnings,
            "timing_ms": {"phase": title_ms, "cards": round((perf_counter() - started) * 1000 - title_ms, 2)}}


def scan_frame(image, profile, templates):
    start = perf_counter()
    source = image
    image = normalize(source, profile)
    warnings = []
    staged = profile["clues"].get("enabled", True) and profile["clues"].get("stage_cards", False)
    result = None
    try:
        if staged:
            result = scan_stage_cards(source, image, profile)
        else:
            text = ocr(crop(image, profile["clues"]["region"]), profile, page=True) if profile["clues"].get("enabled", True) else ""
            result = {"clues": parse_clues(text, custom=profile["clues"].get("match_terms")),
                      "raw": text, "warnings": []}
    except (ValueError, subprocess.TimeoutExpired) as error:
        warnings.append(str(error))
    if result is None:
        result = {"clues": [], "raw": "", "warnings": []}
    before_board = perf_counter()
    board_visible = not staged or bool(result.get("phase"))
    marks = scan_board(image, profile, templates) if board_visible and profile["board"].get("enabled", True) else []
    finished = perf_counter()
    timing = result.get("timing_ms", {"cards": round((before_board - start) * 1000, 2)})
    timing.update(board=round((finished - before_board) * 1000, 2), total=round((finished - start) * 1000, 2))
    return {**result, "marks": marks, "warnings": [*warnings, *result["warnings"]], "timing_ms": timing}
