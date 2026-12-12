"""Read proposed item positions from a frozen frame for the board review UI."""

from collections import Counter

import numpy as np

from . import bright_board, item_art, settlement_capture, vision


def _unavailable(reason):
    return {"marks": [], "boardLayout": None, "warnings": [reason]}


def _seam(pixels, boundary, cell, step, span):
    """Fraction of an expected grid edge with a straight, dark separator."""
    center = round(boundary * step)
    band = max(1, round(step * .05))
    offset = max(2, round(step * .09))
    along = slice(round((cell + .04) * span), round((cell + .96) * span))
    best = 0.
    for i in range(center - band, center + band + 1):
        middle = pixels[along, i]
        neighbor = (pixels[along, i - offset] + pixels[along, i + offset]) * .5
        drop = (middle < neighbor * .74) & (neighbor - middle > 25)
        best = max(best, float(np.mean((middle < 28) | drop)))
    return best


def _background_rarity(rgb, x0, y0, x1, y1, sx, sy):
    # Sample the colored backing just inside each edge. The icon itself can have
    # several colors and is most likely to cover pixels near the center.
    samples = []
    for f in np.linspace(.10, .90, 15):
        x, y = int(x0 + f * (x1 - x0)), int(y0 + f * (y1 - y0))
        for inset in (.07, .12):
            dx, dy = max(1, round(sx * inset)), max(1, round(sy * inset))
            samples.extend([rgb[y0 + dy, x], rgb[y1 - 1 - dy, x],
                            rgb[y, x0 + dx], rgb[y, x1 - 1 - dx]])
    votes = Counter(vision.classify_color(rgb_value) for rgb_value in samples if max(rgb_value) >= 60)
    if not votes:
        return ""
    color, count = votes.most_common(1)[0]
    return color if color in ("Z", "S", "A", "B", "C") and count >= len(samples) * .60 else ""


def _has_frame(image, region, scale):
    x, y, w, h = region
    margin = max(2, round(3 * scale))
    if x < margin or y < margin or x+w+margin > image.width or y+h+margin > image.height:
        return False
    strips = [(x-margin, y, x, y+h), (x+w, y, x+w+margin, y+h),
              (x, y-margin, x+w, y), (x, y+h, x+w, y+h+margin)]
    return all(float((np.asarray(image.crop(box)).max(axis=2) < 78).mean()) > .72 for box in strips)


def _cell_state(tile):
    """Independently verify filled / empty cells, abstaining on uncertain pixels."""
    height, width, _ = tile.shape

    def area(matrix, top, bottom, left, right):
        return matrix[round(top*height):round(bottom*height), round(left*width):round(right*width)]

    light = tile.max(axis=2)
    inside = area(light, .03, .97, .03, .97)
    if (inside < 36).mean() > .95:
        # The empty slot has an embossed dark recess and two brighter ridges.
        # A flat black obstruction cannot supply this evidence. Medians tolerate
        # the tip of the cursor along one side.
        top = np.median(area(light, .06, .13, .18, .78))
        middle = np.median(area(light, .28, .45, .35, .67))
        lower = np.median(area(light, .64, .78, .33, .69))
        if 2 <= middle <= 12 and top >= middle and lower >= middle and top+lower-2*middle >= 3:
            return False
        return None

    r, g, b = tile.transpose(2, 0, 1)
    visible = np.ones(light.shape, dtype=bool)
    # The price badge has a flat yellow face interspersed with the currency
    # icon and digits. Mask the full span on each line, preserving visible
    # pixels on either side of the pointer under the badge.
    badge = (r > 235) & (g >= 185) & (g <= 230) & (b < 30)
    if badge.mean() > .07:
        for y in np.flatnonzero(badge.mean(axis=1) > .06):
            xs = np.flatnonzero(badge[y])
            visible[max(0, y-1):y+2, max(0, xs[0]-1):xs[-1]+2] = False
    colored = (light > 75) & (light-tile.min(axis=2) > 15)
    for top, bottom, left, right, minimum in ((.06,.94,.06,.94,.27), (.07,.27,.07,.93,.10),
                                               (.73,.93,.07,.93,.10), (.07,.93,.07,.27,.10),
                                               (.07,.93,.73,.93,.10)):
        exposed = area(visible, top, bottom, left, right)
        if exposed.mean() < .15 or area(colored, top, bottom, left, right)[exposed].mean() < minimum:
            return None
    inside_visible = area(visible, .06, .94, .06, .94)
    exposed_light = area(light, .06, .94, .06, .94)[inside_visible]
    if np.ptp(np.percentile(exposed_light, (10, 90))) < 12:
        return None
    return True


def _settlement_marks(board):
    rgb = np.asarray(board)
    light = rgb.max(axis=2).astype(np.int16)
    rows, cols = 10, 12
    sx, sy = board.width / cols, board.height / rows
    occupied = set()
    for r in range(rows):
        for c in range(cols):
            tile = light[round((r+.09)*sy):round((r+.91)*sy), round((c+.09)*sx):round((c+.91)*sx)]
            if (tile > 65).mean() >= .26:
                occupied.add((r, c))
    if not occupied:
        return [], 0, None

    edges = {}
    for r, c in occupied:
        if (r, c+1) in occupied:
            edges[(r, c), (r, c+1)] = _seam(light, c+1, r, sx, sy)
        if (r+1, c) in occupied:
            edges[(r, c), (r+1, c)] = _seam(light.T, r+1, c, sy, sx)
    # Require item boundaries consistent with the lattice on both axes. An outer
    # edge against an empty cell can supply the evidence on a sparsely filled board.
    def has_divider(dr, dc):
        for r in range(rows-dr):
            for c in range(cols-dc):
                a, b = (r, c), (r+dr, c+dc)
                if (a in occupied) != (b in occupied) or edges.get((a, b), 0) >= .75:
                    return True
        return False
    if not (has_divider(1, 0) and has_divider(0, 1)):
        return [], 0, None
    remaining = set(occupied)
    marks = []
    skipped = 0
    while remaining:
        seed = min(remaining)
        group, queue = {seed}, [seed]
        remaining.remove(seed)
        while queue:
            r, c = queue.pop()
            for neighbor in ((r-1, c), (r+1, c), (r, c-1), (r, c+1)):
                if neighbor not in remaining:
                    continue
                key = tuple(sorted(((r, c), neighbor)))
                if edges[key] < .74:
                    remaining.remove(neighbor)
                    group.add(neighbor)
                    queue.append(neighbor)
        r0, r1 = min(r for r, _ in group), max(r for r, _ in group) + 1
        c0, c1 = min(c for _, c in group), max(c for _, c in group) + 1
        w, h = c1 - c0, r1 - r0
        # Missed separators can connect adjacent pieces through just one weak
        # segment. Do not turn an irregular group or a divided rectangle into an item.
        divided = any(score >= .82 and a in group and b in group for (a, b), score in edges.items())
        if len(group) != w * h or divided:
            skipped += len(group)
            continue
        rarity = _background_rarity(rgb, round(c0*sx), round(r0*sy), round(c1*sx), round(r1*sy), sx, sy)
        marks.append({"row": r0+1, "col": c0+1, "rarity": rarity, "category": "",
                      "width": w, "height": h, "detected_width": w, "detected_height": h})
    # Cross-check the full occupancy set from the light mask, including cells
    # whose marks were withheld. Any disagreement or occluded slot vetoes the count.
    for r in range(rows):
        for c in range(cols):
            tile = rgb[round(r*sy):round((r+1)*sy), round(c*sx):round((c+1)*sx)]
            if _cell_state(tile) != ((r, c) in occupied):
                return marks, skipped, None
    return marks, skipped, len(occupied)


def _footprint(mark):
    return {(r,c) for r in range(mark["row"], mark["row"]+mark["detected_height"])
            for c in range(mark["col"], mark["col"]+mark["detected_width"])}


def _identify(image, layout, marks, catalog, normalized):
    # Darker illustrated panels can be fragmented where the artwork covers
    # the backing. Only replace fragments if both the outer panel and its
    # catalog artwork independently support that entire footprint.
    partial = [m for m in marks if m.get("confidence") != 1 and m.get("outline") != "dashed"]
    repairs = []
    if normalized is not None and partial:
        uncertain = set().union(*map(_footprint,partial))
        for panel in bright_board.read(normalized,layout["region"],layout["grid"],{},min_light=110):
            cells = _footprint(panel)
            if len(cells) < 2 or not uncertain.intersection(cells):
                continue
            overlapping = [m for m in marks if cells.intersection(_footprint(m))]
            if all(m in partial and _footprint(m) <= cells for m in overlapping):
                repairs.append(panel)
    # A detailed sprite can resemble dashed strokes on a downscaled tile.
    # Require a continuous outer panel AND an independent catalog match.
    if normalized is not None and any(m.get("outline")=="dashed" for m in marks):
        for panel in bright_board.read(normalized,layout["region"],layout["grid"],{},min_light=90):
            cells = _footprint(panel)
            overlapping = [m for m in marks if cells.intersection(_footprint(m))]
            if (any(m.get("outline")=="dashed" for m in overlapping)
                    and all(_footprint(m)<=cells and (m.get("outline")=="dashed" or m in partial)
                            for m in overlapping)
                    and not any(cells.intersection(_footprint(m)) for m in repairs)):
                repairs.append(panel)
    # A fragment and its proposed replacement may have the same anchor.
    # Only dimensioned, solid detections enter the matcher, and replacements
    # are tested independently of the grade guessed inside any fragment.
    repair_anchors = {(m["row"],m["col"]) for m in repairs}
    matchable = [m for m in marks if (m["row"],m["col"]) not in repair_anchors and
                 (normalized is None or m.get("confidence")==1) and m.get("outline")!="dashed"]
    found = item_art.identify_board_art(image,layout,matchable+repairs,catalog)
    confirmed_repairs = [m for m in repairs if (m["row"],m["col"]) in found]
    if confirmed_repairs:
        covered = set().union(*map(_footprint,confirmed_repairs))
        marks = sorted([m for m in marks if not covered.intersection(_footprint(m))]+confirmed_repairs,
                       key=lambda m:(m["row"],m["col"]))
    for mark in marks:
        identity = found.get((mark["row"],mark["col"]))
        if identity:
            mark.update(identity,identity_source="board_art")
    return marks


def read_board(image, profile, templates, phase, catalog=None):
    settlement_size = image.width >= 720 and 1.25 <= image.width / image.height <= 2.5
    boxes = None
    if (not phase or phase == "settlement") and settlement_size:
        boxes = settlement_capture.locate_value(image)
    if phase == "settlement" and not boxes:
        reason = ("未识别到盲盒价值与获拍者花费这两个结算标签。" if settlement_size
                  else "结算图尺寸或宽高比不足以定位棋盘。")
        return _unavailable(reason)
    normalized = None
    if boxes:
        scale = image.width / 1280
        region = [round(590.5*scale), round(boxes[0][1]-127.5*scale), round(411.5*scale), round(342.9*scale)]
        if not _has_frame(image, region, scale):
            return _unavailable("已找到结算标签，但右侧棋盘边框与已知布局不符。")
        board = vision.crop(image, region)
        marks, skipped, occupied_count = _settlement_marks(board)
        if not marks:
            return _unavailable("已找到结算标签，但无法确认右侧棋盘的物品边界。")
        warnings = [f"有 {skipped} 格的物品边界不清晰，请对照原图校对。"] if skipped else []
        layout = {"reference": list(image.size), "region": region, "grid": [10, 12]}
    else:
        board = (profile or {}).get("board")
        if not isinstance(board, dict) or not board.get("enabled", True):
            return _unavailable("请先启用并标定对局棋盘区域。")
        try:
            normalized = vision.normalize(image, profile)
            marks = vision.scan_board(normalized, profile, templates or {})
            layout = {"reference": list(normalized.size), "region": list(board["region"]), "grid": list(board["grid"])}
        except (KeyError, TypeError, ValueError, OverflowError):
            return _unavailable("对局棋盘标定无效，请检查参考尺寸、区域和行列数。")
        warnings = [] if marks else ["当前标定区域未识别到可用物品。"]
    if catalog:
        marks = _identify(image,layout,marks,catalog,normalized)
    result = {"marks": marks, "boardLayout": layout, "warnings": warnings}
    if boxes:
        result["phase"] = "settlement"
        if occupied_count is not None:
            result["detectedOccupied"] = occupied_count
    return result
