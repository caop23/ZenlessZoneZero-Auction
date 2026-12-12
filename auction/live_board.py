"""Conservative observations of the calibrated, in-play board."""

from collections import defaultdict, deque
from time import monotonic

import numpy as np
from PIL import Image

from . import board_image, solver, vision


def category_templates(catalog, manual):
    masks = defaultdict(set)
    for item in catalog:
        category, glyph = item.get("category"), item.get("glyph")
        if category and isinstance(glyph, str) and len(glyph) == 324 and set(glyph) <= {"0", "1"}:
            masks[category].add(glyph)
    for category, values in manual.items():
        masks[category].update(values)
    return {category:sorted(values) for category, values in masks.items()}


def _thumbnail(image, profile):
    board = profile.get("board") or {}
    if not board.get("enabled", True) or not board.get("region") or not board.get("grid"):
        return None
    rw, rh = profile["reference"]
    x, y, w, h = board["region"]
    rows, cols = board["grid"]
    sx, sy = image.width/rw, image.height/rh
    l, t, r, b = round(x*sx), round(y*sy), round((x+w)*sx), round((y+h)*sy)
    pad = max(2, round(.045 * min((r-l)/cols, (b-t)/rows)))
    if not (0 <= l-pad < r+pad <= image.width and 0 <= t-pad < b+pad <= image.height):
        return None
    # Allow a small calibration error, but require the dark enclosing rim on
    # each side. The white reaction bubble crosses this rim even when stationary.
    for box, vertical in [((l-pad,t+pad,l+pad,b-pad),True), ((r-pad,t+pad,r+pad,b-pad),True),
                          ((l+pad,t-pad,r-pad,t+pad),False), ((l+pad,b-pad,r-pad,b+pad),False)]:
        strip = np.asarray(image.crop(box)).max(axis=2)
        if not vertical:
            strip = strip.T
        if (strip.min(axis=1) < 55).mean() < .96:
            return None
    thumb = image.crop((l,t,r,b)).resize((cols*12, rows*12), Image.Resampling.BILINEAR)
    return np.asarray(thumb, dtype=np.int16).reshape(rows, 12, cols, 12, 3)


def _same(a, b):
    if a is None or b is None or a.shape != b.shape:
        return False
    changed = np.abs(a-b).max(axis=4) > 20
    return bool(changed.mean(axis=(1,3)).max() < .055)


def _colored_edges(thumb, row, col, mark):
    """Read the four sides independently of an animated sprite in the middle."""
    patch = thumb[row:row+mark["height"], :, col:col+mark["width"]]
    pixels = patch.reshape(12*mark["height"], 12*mark["width"], 3)
    edges = (pixels[1,2:-2], pixels[-2,2:-2], pixels[2:-2,1], pixels[2:-2,-2])
    return all(vision.classify_color(np.median(side, axis=0)) == mark["rarity"] for side in edges)


def _has_slot_grid(thumb):
    """Require dark, recessed slots with periodic gutters along both axes."""
    light = thumb.max(axis=4)
    center = np.median(light[:,3:9,:,3:9],axis=(1,3))
    horizontal = np.minimum(np.median(light[:,0,:,3:9],axis=2),
                            np.median(light[:,-1,:,3:9],axis=2))
    vertical = np.minimum(np.median(light[:,3:9,:,0],axis=1),
                          np.median(light[:,3:9,:,-1],axis=1))
    recess = (center >= 8) & (center < 90) & (center-horizontal >= 3) & (center-vertical >= 3)
    return recess.sum() >= 8 and recess.any(axis=0).sum() >= 3 and recess.any(axis=1).sum() >= 3


def _gutters(image, layout, row, col, width=1, height=1):
    """Fraction of each outer edge with a dark separator in the original pixels."""
    if not all(layout.get(k) for k in ("region","grid","reference")):
        return None
    x,y,w,h = layout["region"]
    rows,cols = layout["grid"]
    rw,rh = layout["reference"]
    sx,sy = image.width/rw,image.height/rh
    dx,dy = w*sx/cols,h*sy/rows
    if min(dx,dy)<24:
        return None
    left,top = (x+col*w/cols)*sx,(y+row*h/rows)*sy
    right,bottom = left+dx*width,top+dy*height
    def darkness(box,axis):
        rgb = np.asarray(image.crop(tuple(map(round,box))))
        return (rgb.max(axis=2).min(axis=axis)<=65).mean()
    return [darkness((u-.05*dx,top+.12*dy,u+.05*dx,bottom-.12*dy),1) for u in (left,right)] + [
            darkness((left+.12*dx,v-.05*dy,right-.12*dx,v+.05*dy),0) for v in (top,bottom)]


def _solid_single(image, layout, row, col):
    """A fading dash can look solid after resizing. Require lit native strokes."""
    x,y,w,h = layout["region"]
    rows,cols = layout["grid"]
    rw,rh = layout["reference"]
    dx,dy = w*image.width/(rw*cols),h*image.height/(rh*rows)
    left,top = x*image.width/rw+col*dx,y*image.height/rh+row*dy
    if vision.tile_border(image,left,top,dx,dy) != "solid":
        return False
    rgb = np.asarray(image.crop(tuple(map(round,(left,top,left+dx,top+dy)))))
    light = rgb.max(axis=2)
    for side in (light,light[::-1],light.T,light.T[::-1]):
        margin = max(1,round(side.shape[1]*.14))
        strip = side[:max(2,round(side.shape[0]*.12)),margin:-margin]
        if np.any((strip >= 125).mean(axis=1) >= .90):
            continue
        # A dimmed, previously revealed solid edge can still be distinguished
        # from dashes by its uniform brightness and contrast against the fill.
        line = strip[strip.mean(axis=1).argmax()]
        low,high = np.percentile(line,(10,90))
        inset = side[len(strip):len(strip)+3,margin:-margin]
        if low < 70 or high-low > 14 or low-np.median(inset) < 27:
            return False
    return True


def _joined_neighbor(image, layout, row, col):
    """A fragment clipped by an avatar need not be a complete 1×1 object."""
    sides = _gutters(image,layout,row,col)
    return sides is not None and ((col>0 and sides[0]<.10) or (row>0 and sides[2]<.10))


def _attributes(mark, templates):
    attr = {key:mark[key] for key in ("row","col")}
    if mark.get("outline") == "dashed":
        # The visible square locates the item's top-left anchor only.
        attr["outline"] = "dashed"
    elif mark.get("confidence", 0) == 1 and mark.get("width") and mark.get("height"):
        attr.update(width=mark["width"], height=mark["height"])
    else:
        return None
    if mark.get("rarity"):
        attr["rarity"] = mark["rarity"]
    if attr.get("width") and mark.get("identity_source") == "board_art" and mark.get("item_id"):
        return {**attr, "item_id":mark["item_id"], "category":mark["category"], "identity_source":"board_art"}
    name = mark.get("category")
    if name and (mark.get("glyph_score") or 0) >= .78 and len(templates) >= 2:
        others = {k:v for k,v in templates.items() if k != name}
        _, runner = vision.guess_category(mark.get("glyph"), others)
        if mark["glyph_score"] - (runner or 0) >= .12:
            attr["category"] = name
    return attr


class BoardObservations:
    def __init__(self, profile, templates, settings, catalog=()):
        self.profile = profile
        self.templates = templates
        self.catalog = catalog if any(item.get("icon") for item in catalog) else ()
        grid = (profile.get("board") or {}).get("grid")
        self.enabled = grid == [settings.get("rows",10), settings.get("cols",12)]
        self.fingerprint = self.last = None

    def grade_panels(self, image, grades, board=None, known=None):
        """Cross-check solid grade footprints against four colored edges and dark gutters.

        A receipt may be the only capture before a stage change. Do not infer
        category, identity or the size of a dashed marker from this single shot.
        """
        if not grades or not self.enabled or image is None:
            return []
        thumb = _thumbnail(image, self.profile)
        if thumb is None:
            return []
        if board is None:
            board = board_image.read_board(image, self.profile, {}, "purchase")
        panels = []
        for mark in board.get("rawMarks",board["marks"]):
            if known and (mark["row"],mark["col"]) in known:
                # An unchanged anchor can establish continuity with the prior
                # board without importing any attributes from other grades.
                panels.append({"row":mark["row"],"col":mark["col"]})
            if (mark.get("rarity") not in grades or mark.get("confidence") != 1
                    or mark.get("outline") == "dashed" or not mark.get("width") or not mark.get("height")):
                continue
            r,c = mark["row"]-1, mark["col"]-1
            if not _colored_edges(thumb,r,c,mark):
                continue
            h,w = mark["height"],mark["width"]
            sides = _gutters(image,board["boardLayout"],r,c,w,h)
            if not sides or min(sides)<.90:
                continue
            if h==w==1 and not _solid_single(image,board["boardLayout"],r,c):
                continue
            panels.append({k:mark[k] for k in ("row","col","width","height","rarity")})
        return panels

    def pair(self, first, second, phase):
        if not self.enabled or first is None or phase not in ("opening","purchase","public","auction","rush"):
            return None
        current = _thumbnail(second, self.profile)
        if current is None:
            return None
        old = _thumbnail(first, self.profile)
        if old is None:
            return None
        if phase == "opening" and not (_has_slot_grid(old) and _has_slot_grid(current)):
            return None
        still = _same(old, current)
        if still and np.array_equal(current, self.fingerprint):
            return self.last
        before, after = (board_image.read_board(im, self.profile, self.templates, phase, self.catalog) for im in (first,second))
        if not before["boardLayout"] or not after["boardLayout"]:
            return None
        known = {(m["row"],m["col"]):_attributes(m,self.templates) for m in before["marks"]}
        stable, observed = [], []
        repeatable = True
        for mark in after["marks"]:
            r,c = mark["row"]-1,mark["col"]-1
            # Exclude the rim shared with a neighbouring cell so a newly
            # revealed bright neighbour does not hide an unchanged item.
            area = (slice(r,r+mark["detected_height"]),slice(1,-1),
                    slice(c,c+mark["detected_width"]),slice(1,-1))
            attr = _attributes(mark,self.templates)
            prior = known.get((mark["row"],mark["col"]))
            if attr != prior:
                repeatable = False
            # Dashed panels pulse even while their positions, dotted strokes
            # and categorical glyphs are independently readable in both frames.
            both_dashed = bool(prior and attr and prior.get("outline") == attr.get("outline") == "dashed")
            # A reveal animation can also change the fill across a known-size
            # panel while both the contour and independently read glyph agree.
            same_panel = bool(prior and attr and attr.get("width") and attr.get("category") and attr == prior)
            # The cursor, another reveal, or a flashing tile can animate while
            # this item is completely still. Validate its own footprint.
            if not still and not (both_dashed or same_panel) and not _same(old[area], current[area]):
                # A fully revealed item can pulse before its icon is clear
                # enough for the catalog matcher. Corroborate its solid
                # footprint and quality using the actual edges in both frames.
                if not (prior and attr and attr.get("rarity") and attr.get("width") and
                        all(prior.get(k) == attr[k] for k in ("width","height","rarity")) and
                        _colored_edges(old,r,c,attr) and _colored_edges(current,r,c,attr)):
                    continue
            if (attr and attr.get("width")==attr.get("height")==1 and not attr.get("item_id")
                    and _joined_neighbor(second,after["boardLayout"],r,c)):
                repeatable = False
                continue
            observed.append(mark)
            if not attr or not prior or any(attr.get(k) != prior.get(k) for k in ("width","height","outline")):
                continue
            agreed = {k:v for k,v in attr.items() if prior.get(k) == v}
            if "item_id" not in agreed:
                agreed.pop("identity_source",None)
            stable.append(agreed)
        result = {**after,"marks":observed,"stable":stable,"rawMarks":after["marks"],"boardStable":still}
        if not still:
            return result if observed else None
        # If the earlier reading supplied fewer attributes, let the next pair
        # corroborate them, even if the later picture stays exactly the same.
        self.fingerprint = current if repeatable else None
        self.last = result
        return self.last


def updates(stable, known):
    visible = {(m["row"],m["col"]):m for m in stable}
    if known and not known.keys() & visible.keys():
        return []
    # A partially animated board may hide an unrelated old item. Reserve all
    # previously observed anchors and known footprints, including hidden ones.
    owners = {}
    for pos, mark in known.items():
        for r in range(pos[0],pos[0]+(mark.get("height") or 1)):
            for c in range(pos[1],pos[1]+(mark.get("width") or 1)):
                owners[r,c] = pos
    additions = []
    for pos, mark in visible.items():
        previous = known.get(pos,{})
        if any(k in previous and k in mark and mark[k] != previous[k] for k in ("width","height","rarity","category","item_id")):
            continue
        if any(owners.get((r,c),pos) != pos for r in range(pos[0],pos[0]+(mark.get("height") or 1))
               for c in range(pos[1],pos[1]+(mark.get("width") or 1))):
            continue
        if previous.get("width") and mark.get("outline") == "dashed":
            # A less detailed later observation must not erase a known outline.
            mark = {k:v for k,v in mark.items() if k != "outline"}
        if any(previous.get(k) != v for k,v in mark.items()):
            additions.append(mark)
    return additions


def consistent(replay, index, seconds=.45):
    """True for a witnessed packing, False for a contradiction, None for a time limit."""
    box = solver.Warehouse(replay, index, factorized=True)
    search = solver.inspection_solver(seconds)
    status = search.solve(box.model)
    if status in (solver.cp_model.FEASIBLE, solver.cp_model.OPTIMAL):
        return True
    return False if status == solver.cp_model.INFEASIBLE else None


class MarkChecks:
    """Keep witnessed subsets and resume unfinished checks on later captures."""

    def __init__(self):
        self.remaining = []
        self.pool = []
        self.core = []
        self.parts = deque()
        self.retry_at = 0
        self.delay = 1.5

    def due(self, elapsed):
        return bool(self.pool) and elapsed >= self.retry_at

    def choose(self, replay, index, marks, elapsed):
        new_reading = marks != self.remaining
        if new_reading:
            self.pool, self.core = list(marks), []
            self.parts.clear()
            self.delay = 1.5
        elif not self.due(elapsed):
            return []
        frame = replay["frames"][index]
        accepted = []
        # The ordinary path checks the complete set once. Bound any follow-up
        # work so a difficult or inconsistent board cannot monopolize capture.
        # A later attempt can give a timed-out search a slightly longer budget.
        budget = .45 if new_reading else .75
        deadline = monotonic() + budget + .15
        for _ in range(5):
            left = deadline-monotonic()
            if not self.pool or left < .04:
                break
            part = self.parts.popleft() if self.parts else []
            trial = [m for m in self.core if m not in part] if self.core else self.pool
            frame["marks"] = trial
            # Removing the entire current core gives no information. Test its
            # halves individually, retaining their shared historical baseline.
            verdict = True
            if trial:
                try:
                    verdict = consistent(replay,index,min(left,budget))
                except ValueError:
                    verdict = False
            if verdict is None:
                if part:
                    self.parts.appendleft(part)
                break
            if not self.core:
                if verdict:
                    accepted, self.pool = self.pool, []
                    break
                self.core = list(self.pool)
                part = self.core
            elif not verdict:
                self.core = trial
                part = []
            if len(part) > 1:
                mid = len(part)//2
                self.parts.extend((part[:mid],part[mid:]))
            if len(self.core)==1 or not self.parts:
                # Withhold *all* members of the conflicting core: when two
                # plausible readings conflict, list order cannot decide which
                # is wrong. Jointly verify the remaining observations.
                self.pool = [m for m in self.pool if m not in self.core]
                if len(self.core)==1:
                    bad = self.core[0]
                    if "excluded_categories" in bad and len(bad)>3:
                        self.pool.append({k:v for k,v in bad.items() if k != "excluded_categories"})
                self.core = []
                self.parts.clear()
        frame["marks"] = accepted
        self.remaining = [m for m in marks if m not in accepted]
        self.retry_at = elapsed + self.delay
        self.delay = 1.5 if accepted else min(15.,self.delay*2)
        return accepted
