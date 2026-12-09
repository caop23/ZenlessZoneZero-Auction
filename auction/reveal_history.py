"""Spatial evidence at and after a confirmed all-shapes-and-grades reveal."""

from math import isfinite

import numpy as np

from . import category_reveal, vision


def covered_tiles(mark):
    if mark.get("outline") == "dashed":
        return {(mark["row"], mark["col"])}
    w = mark.get("detected_width") or mark.get("width") or 1
    h = mark.get("detected_height") or mark.get("height") or 1
    return {(mark["row"] + dr, mark["col"] + dc) for dr in range(h) for dc in range(w)}


def recessed_cells(tiles, recessed):
    # Dark art, a dimmed colored panel and a plain black obstruction must not
    # count as an unrevealed slot. A bright neighbour can bleed into one gutter
    # after downsampling. Require recessed edges on both axes and three sides.
    interior = tiles[:, :, 3:-3, 3:-3]
    dark = interior.max(axis=4) < 65
    neutral = np.ptp(interior, axis=4) < 12
    light = tiles.max(axis=4)
    center = np.median(light[:, :, 3:-3, 3:-3], axis=(2,3))
    edges = [light[:, :, 4:-4, j] for j in (0, -1)] + [light[:, :, j, 4:-4] for j in (0, -1)]
    gutters = sum((center-np.median(edge, axis=2)>=2).astype(np.uint8) for edge in edges)
    mask = recessed & ((dark & neutral).mean(axis=(2,3)) > .99) & (gutters >= 3)
    return {(int(r)+1, int(c)+1) for r,c in zip(*np.nonzero(mask))}


class RecessHistory:
    def __init__(self):
        self.witnessed = {}
        self.previous = {}
        self.submitted = {}
        self.dismissed = {}
        self.layout = None
        self.last_picture = None

    def use_layout(self, layout):
        key = tuple(tuple(layout[k]) for k in ("reference","region","grid"))
        if self.layout != key:
            self.previous.clear()
            self.witnessed.clear()
            self.submitted.clear()
            self.dismissed.clear()
            self.layout = key
            self.last_picture = None

    def observe(self, row, at, dark, visible, incompatible=()):
        name, confirmed = row.get("category"), row.get("time")
        if (name not in vision.ALIASES or row.get("status") != "confirmed" or
                not isinstance(confirmed,(int,float)) or not isfinite(confirmed) or at < confirmed + 1):
            return
        negative = (dark - visible).union(incompatible)
        prev = self.previous.get(name)
        if prev and at <= prev[0]:
            return
        self.previous[name] = (at, negative)
        if prev and at-prev[0] <= 6:
            self.witnessed.setdefault(name,set()).update(negative & prev[1])

    def accept(self, rule):
        category = rule["where"]["categories"][0]
        self.submitted.setdefault(category,set()).update(map(tuple,rule["excluded_anchors"]))

    def origin_rule(self, row, known):
        category, turn = row.get("category"), row.get("skillRound")
        if turn not in (1,2,3) or row.get("status")!="confirmed":
            return None
        positions = self.witnessed.get(category,set()) - self.submitted.get(category,set())
        # Known objects can carry their own exclusions. A hidden origin needs a
        # placement restriction that does not assert there is an object there.
        positions = positions - known.keys()
        if positions:
            return {"kind":"reveal","where":{"categories":[category]},"targets":[],
                    "excluded_anchors":[list(pos) for pos in sorted(positions)],
                    "text":f"叶瞬光第{turn}回合揭示{category}后，这些位置不能是该品类藏品的起点",
                    "source":{"phase":"ability","character":"叶瞬光","skillRound":turn,"origin":"post_skill_board"}}

    def exclusions(self, marks):
        excluded = {}
        for mark in marks:
            if mark.get("category") or mark.get("item_id"):
                continue
            # A revealed shape covers its own origin even when its dimensions
            # are unknown. Neighbouring dark tiles alone say nothing about it.
            pos = mark["row"],mark["col"]
            rejected = {cat for cat, dark in self.witnessed.items()
                        if pos in dark and pos not in self.dismissed.get(cat,())}
            if rejected:
                excluded[pos] = rejected
        return excluded

    def apply_archived_frame(self, frame, image, known):
        """Use only this frame and preceding post-reveal observations."""
        layout = frame.get("boardLayout")
        if layout:
            self.use_layout(layout)
        for clue in frame.get("clues",()):
            if "excluded_anchors" in clue and len(clue.get("where",{}).get("categories",[]))==1:
                self.accept(clue)
                if clue.get("enabled") is False:
                    category = clue["where"]["categories"][0]
                    self.dismissed.setdefault(category,set()).update(map(tuple,clue["excluded_anchors"]))
        updates = []
        for mark in frame.get("marks", ()):
            pos = mark["row"],mark["col"]
            anchor = {**known.get(pos,{}),**mark}
            new = self.exclusions([anchor]).get(pos,set()) - set(anchor.get("excluded_categories",()))
            if new:
                mark = {**mark,"excluded_categories":sorted(new.union(anchor.get("excluded_categories",())))}
            updates.append(mark)
        frame["marks"] = updates
        picture = frame.get("image")
        skill = frame.get("yeSkill",{})
        if (not layout or image is None or not picture or self.last_picture == picture or not skill.get("active")
                or frame.get("phase") not in ("board","purchase","public","auction","rush")):
            return
        rows = [r for r in skill.get("rounds",()) if r.get("status")=="confirmed" and r.get("category")]
        if not rows:
            return
        self.last_picture = picture
        _, tiles, recessed = category_reveal.board_surface(image,layout)
        dark = recessed_cells(tiles,recessed)
        observed = [{**mark,"row":r,"col":c} for (r,c),mark in known.items()]
        visible = {cell for mark in [*observed,*frame.get("boardSuggestions",())] for cell in covered_tiles(mark)}
        receipt = frame.get("purchaseEvidence",{})
        acquired = receipt.get("boardChange",{})
        stamp = ((acquired.get("after") or [frame["time"]])[-1] if acquired.get("status")=="bound"
                 else receipt.get("textTime",frame["time"]))
        for row in rows:
            self.observe(row,frame.get("evidenceTime",stamp),dark,visible)
            rule = self.origin_rule(row,known)
            if rule and row.get("board_status")!="complete":
                ident = f"ye-origins-{frame.get('id',stamp)}-{row['skillRound']}"
                frame.setdefault("clues",[]).append({**rule,"id":ident,"enabled":True})
                self.accept(rule)


def restore_reveal_evidence(replay):
    """Recompute location exclusions chronologically on an editable copy of a saved game."""
    history = RecessHistory()
    known, observed_categories = {}, {}
    categories_by_id = {item.get("id"):item.get("category") for item in replay.get("catalog",())}
    for frame in replay.get("frames", ()):
        for mark in frame.get("marks", ()):
            categories = observed_categories.setdefault((mark["row"],mark["col"]),set())
            categories.update(filter(None,(mark.get("category"),categories_by_id.get(mark.get("item_id")))))
    count = 0
    previous_picture = None
    for frame in replay.get("frames", []):
        if frame.get("boardLayout"):
            history.use_layout(frame["boardLayout"])
        for mark in frame.get("marks", []):
            pos = (mark["row"],mark["col"])
            current = known.setdefault(pos,{"row":pos[0],"col":pos[1]})
            prior = set(current.get("excluded_categories",())) | set(mark.get("excluded_categories",()))
            current.update(mark)
            if prior:
                current["excluded_categories"] = sorted(prior)
            if current.get("width") and current.get("height"):
                current.pop("outline",None)
            excluded = history.exclusions([current]).get(pos,set()) - observed_categories[pos]
            if excluded - prior:
                current["excluded_categories"] = mark["excluded_categories"] = sorted(prior | excluded)
                count += len(excluded - prior)
        layout, picture = frame.get("boardLayout"), frame.get("image")
        rows = frame.get("yeSkill", {}).get("rounds", ())
        if (not layout or not isinstance(picture,str) or not picture.startswith("data:image/")
                or not frame.get("yeSkill",{}).get("active")
                or frame.get("phase") not in ("board","purchase","public","auction","rush")
                or not any(r.get("category") for r in rows)):
            continue
        if picture == previous_picture:
            continue
        previous_picture = picture
        image = vision.decode_image(picture)
        _, tiles, recessed = category_reveal.board_surface(image,layout)
        dark = recessed_cells(tiles,recessed)
        visible = {cell for mark in known.values() for cell in covered_tiles(mark)}
        for row in rows:
            history.observe(row,frame["time"],dark,visible)
    return count
