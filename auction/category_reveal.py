"""Associate a witnessed all-category reveal with the visible board."""

import re

import numpy as np
from PIL import Image


def revealed_category(clue):
    where = clue.get("where", {})
    if set(where) != {"categories"} or len(where["categories"]) != 1:
        return None
    fields = clue.get("revealed", [])
    if clue["kind"] == "reveal" and clue.get("selection") == "all" and "category" in fields:
        return where["categories"][0], "rarity" in fields
    if clue["kind"] != "all":
        return None
    # Match the stated result, not the category name in the card's subject.
    text = re.sub(r"\s", "", clue.get("raw") or clue.get("text", ""))
    if re.search(r"随机|部分|其中|至多|最多|至少|\d+件|[?？]",text):
        return None
    outcome = re.search(r"(?:全部|所有).*?(?:藏品|物品)的([^。，,？?]+)", text)
    if outcome and re.search(r"品类|类别|类型", outcome[1]) and re.search(r"揭示|显示",text):
        return where["categories"][0], bool(re.search(r"[品昌]质", outcome[1]))
    return None


def outline_subject(text, category):
    """The game's unquantified named-class outline card covers that entire class."""
    from .vision import ALIASES
    spellings = "|".join(map(re.escape, ALIASES.get(category, (category,))))
    return bool(re.fullmatch(
        r"(?:已)?(?:显示|揭示)(?:全部|所有)?(?:" + spellings + ")" +
        r"(?:品类下|类)?(?:全部|所有)?(?:藏品|物品)?的轮廓(?:与品质|和品质)?[。.!！]?",
        re.sub(r"\s", "", text)))


def identity_category(clue):
    where = clue.get("where", {})
    cats = where.get("categories", ())
    if (clue.get("kind") == "reveal" and clue.get("selection") == "all" and
            clue.get("revealed") == ["identity"] and set(where) == {"categories"} and
            len(cats) == 1 and "reveal_count" not in clue):
        return cats[0]


def outline_grade(clue):
    where = clue.get("where", {})
    grades = where.get("rarities", [])
    if (set(where)=={"rarities"} and len(grades)==1 and grades[0] in ("C","B","A","S","Z")
            and clue.get("kind")=="reveal" and clue.get("selection")=="all"
            and "shape" in clue.get("revealed",()) and not clue.get("reveal_count")):
        return grades[0]


class GradeOutlines:
    def __init__(self):
        self.cards = {}
        self.excluded = {}

    def register(self, grade, clue, at):
        self.cards.setdefault(grade,(clue,at))
        self.excluded.setdefault(grade,set())

    def scan(self,image,board,known,elapsed,earlier):
        from .reveal_history import recessed_cells
        if not self.cards or not earlier or not 0 < elapsed-earlier[1] <= 6 or earlier[0].size!=image.size:
            return []
        layout = board["boardLayout"]
        _,tiles,recessed = board_surface(image,layout)
        dark = recessed_cells(tiles,recessed)
        _,old_tiles,old_recessed = board_surface(earlier[0],layout)
        old_dark = recessed_cells(old_tiles,old_recessed)
        raw = {(m["row"],m["col"]):m for m in board.get("rawMarks",board.get("marks",[]))}
        stable = {(m["row"],m["col"]):m for m in board.get("stable",[])}
        solid = {p:m for p,m in raw.items() if m.get("confidence")==1 and
                 m.get("width") and m.get("height") and m.get("outline")!="dashed"}
        if not raw:
            return []
        interior = joined_interior(image,layout)
        for (r,c),m in solid.items():
            if m.get("rarity") and ((r,c) in stable or m.get("identity_source")=="board_art"):
                interior.update((r+y,c+x) for y in range(m["height"]) for x in range(m["width"]) if x or y)
        updates = []
        for grade,(clue,at) in self.cards.items():
            if elapsed < at:
                continue
            appeared = any(p in old_dark and m.get("rarity")==grade for p,m in solid.items())
            paired_grade = any(m.get("width") and m.get("height") and m.get("rarity")==grade
                               for m in stable.values())
            settled = earlier[1] >= at and (paired_grade or (board.get("boardStable") and elapsed-at >= 1))
            if not (appeared or settled):
                continue
            denied = (dark & old_dark if settled else set()) | interior
            denied.update(p for p,m in solid.items() if m.get("rarity") and m["rarity"]!=grade)
            if settled:
                denied.update(p for p,m in stable.items() if m.get("outline")=="dashed" and
                              raw.get(p,{}).get("outline")=="dashed" and not known.get(p,{}).get("width"))
            # A previously observed origin can disappear under an animation.
            # A solid gray outline could itself be one of the disclosed items.
            denied.difference_update(p for p,m in known.items() if m.get("rarity")==grade or
                                     (not m.get("rarity") and (p not in raw or m.get("width"))))
            denied.difference_update(p for p,m in raw.items() if m.get("rarity")==grade and p not in interior)
            fresh = denied - self.excluded[grade]
            if fresh:
                updates.append((grade,clue,sorted(fresh)))
        return updates


def joined_interior(image, layout):
    """A new origin needs a gutter above and to its left, even inside unknown art."""
    rows,cols = layout["grid"]
    x,y,w,h = layout["region"]
    rw,rh = layout["reference"]
    bounds = tuple(round(v*s) for v,s in zip((x,y,x+w,y+h),(image.width/rw,image.height/rh)*2))
    if min((bounds[2]-bounds[0])/cols,(bounds[3]-bounds[1])/rows)<24:
        return set()
    pixels = np.asarray(image.crop(bounds).resize((cols*64,rows*64),Image.Resampling.BILINEAR))
    def edges(grid,n,m):
        faces = grid.reshape(n,64,m,64,3).transpose(0,2,1,3,4)[:,:,8:56]
        cross = np.concatenate((faces[:,:-1,:,-6:],faces[:,1:,:,:7]),axis=3)
        minimum = cross.max(axis=4).min(axis=3)
        # Check the surrounding grid alignment first. Clipped or overlaid white
        # panels and thin strokes cannot by themselves prove a shared backing.
        if ((minimum<40).mean(axis=2)>.9).sum()<3:
            return np.zeros((n,m-1),dtype=bool)
        return ((minimum>55).mean(axis=2)>.88) & ((np.ptp(cross,axis=4)>25).mean(axis=(2,3))>.28)
    horizontal = edges(pixels,rows,cols)
    vertical = edges(pixels.transpose(1,0,2),cols,rows).T
    return ({(int(r)+1,int(c)+2) for r,c in zip(*np.nonzero(horizontal))} |
            {(int(r)+2,int(c)+1) for r,c in zip(*np.nonzero(vertical))})


class IdentityReveals:
    """Keep unresolved art eligible even when no catalog thumbnail matched."""
    def __init__(self):
        self.cards = {}
        self.excluded = {}
        self.preexisting_art = {}

    def register(self, category, clue, at, known):
        self.cards.setdefault(category, (clue, at))
        self.excluded.setdefault(category, set())
        if category not in self.preexisting_art:
            self.preexisting_art[category] = {pos for pos,m in known.items() if m.get("item_id")}

    def scan(self, image, board, known, elapsed, templates, previous_at=None):
        from .live_board import _attributes
        from .reveal_history import recessed_cells
        if not self.cards or not board or image is None:
            return []
        rgb, tiles, recessed = board_surface(image, board["boardLayout"])
        dark = recessed_cells(tiles, recessed)
        # The entire panel must look like the in-game grid. A black overlay
        # is not an empty warehouse. A fully occupied board may have no recesses.
        raw = board.get("rawMarks", board.get("marks", []))
        art = {(m["row"],m["col"]):m for m in raw if m.get("identity_source")=="board_art"}
        if not raw or not (art or board.get("boardStable")):
            return []
        interior, plain, named = joined_interior(image,board["boardLayout"]), set(), {}
        for m in raw:
            r,c = pos = m["row"],m["col"]
            attr = _attributes(m,templates) or {}
            if attr.get("category"):
                named[pos] = attr["category"]
            width,height = attr.get("width"),attr.get("height")
            if not width or not height:
                continue
            face_plain = plain_panel(rgb,pos,(width,height)) and (
                (r,c+width) not in interior and (r+height,c) not in interior)
            # Only use a footprint with independent visual support. Overlaid
            # artwork can otherwise be split into phantom dashed/single cells.
            if pos in art or attr.get("category") or face_plain:
                interior.update((r+dy,c+dx) for dy in range(height) for dx in range(width) if dy or dx)
            if face_plain:
                plain.add(pos)
        out = []
        for cat,(clue,at) in self.cards.items():
            # At receipt time the game may still be flashing the new items.
            # Wait for an identifiable sprite of this class, or a settled pair
            # after the effect. Never infer that every unmatched sprite is absent.
            fresh_art = any(m["category"]==cat and p not in self.preexisting_art[cat] for p,m in art.items())
            settled = (board.get("boardStable") and previous_at is not None and
                       at <= previous_at < elapsed and elapsed >= at+1)
            if elapsed < at or not (fresh_art or settled):
                continue
            denied = dark | interior | plain | {p for p,name in named.items() if name!=cat}
            denied -= {p for p,m in known.items() if m.get("category")==cat or
                       (m.get("item_id") and not m.get("category"))}
            denied -= {p for p,m in art.items() if m["category"]==cat}
            fresh = denied - self.excluded[cat]
            if fresh:
                out.append((cat,clue,sorted(fresh)))
        return out


def outline_category(clue):
    where = clue.get("where", {})
    if set(where) != {"categories"} or len(where["categories"]) != 1:
        return None
    if clue.get("kind") not in {"all","reveal"} or clue.get("selection") == "random" or "reveal_count" in clue:
        return None
    category = where["categories"][0]
    if (outline_subject(clue.get("text") or clue.get("raw",""), category)
            or clue.get("selection") == "all" and "shape" in clue.get("revealed",())):
        return category
    return None


def board_surface(image, layout):
    """Find visually recessed tiles, not logically empty cells."""
    rows, cols = layout["grid"]
    x,y,w,h = layout["region"]
    rw,rh = layout["reference"]
    bounds = tuple(round(v*s) for v,s in zip((x,y,x+w,y+h),(image.width/rw,image.height/rh)*2))
    crop = image.crop(bounds).resize((cols*24,rows*24),Image.Resampling.BILINEAR)
    rgb = np.asarray(crop,dtype=np.int16)
    tiles = rgb.reshape(rows,24,cols,24,3).transpose(0,2,1,3,4)
    light = tiles.max(axis=4)
    interior = light[:,:,3:-3,3:-3]
    level = np.median(interior,axis=(2,3))
    edges = [light[:,:,4:-4,j] for j in (0,-1)] + [light[:,:,j,4:-4] for j in (0,-1)]
    gutters = sum((level-np.median(edge,axis=2) >= 2).astype(np.uint8) for edge in edges)
    # A dark coloured item with gutters can mimic an unopened tile in luminance.
    # Such a tile must also block whole-board closure for cards and Ye's skill.
    neutral = np.ptp(tiles[:,:,3:-3,3:-3],axis=4) < 12
    hidden = ((level >= 8) & (gutters >= 3) &
              ((neutral & (interior < 72)).mean(axis=(2,3)) > .98))
    return rgb, tiles, hidden


def visibly_uncolored(face):
    """Require a neutral, light face with enough pixels below white clipping."""
    neutral = np.ptp(face,axis=2) < 16
    low, high = face.min(axis=2), face.max(axis=2)
    if neutral.mean() <= .98:
        return False
    if (low > 180).mean() > .94 and (neutral & (high < 247) & (low > 100)).mean() > .04:
        return True
    if min(low.shape)<8:
        return False
    interior=low[3:-3,3:-3]
    gray=np.median(interior)
    edges=(low[0,2:-2],low[-1,2:-2],low[2:-2,0],low[2:-2,-1])
    return (108<=gray<=150 and (np.abs(interior.astype(float)-gray)<12).mean()>.98 and
            sum(np.median(edge)>gray+55 for edge in edges)>=3)


def plain_panel(rgb, pos, size):
    """A solid, evenly lit backing; preserve low-contrast symbols, art and clipped faces."""
    row, col = pos
    width, height = size
    face = rgb[(row-1)*24+4:(row-1+height)*24-4,(col-1)*24+4:(col-1+width)*24-4]
    if not face.size:
        return False
    middle = np.median(face,axis=(0,1))
    return 50 <= middle.max() <= 195 and np.abs(face-middle).max() <= 7


def partition(image, board, category, reveals_rarity, surface=None):
    """Return known targets, certainly negative anchors, and a coverage check."""
    rgb,tiles,recessed = surface if surface is not None else board_surface(image,board["boardLayout"])
    accounted = recessed.copy()
    positive, negative = [], []
    stable = {(m["row"],m["col"]):m for m in board["stable"]}
    complete = True
    for raw in board["rawMarks"]:
        r,c = pos = (raw["row"],raw["col"])
        mark = stable.get(pos)
        if not mark:
            complete = False
            continue
        dh,dw = raw["detected_height"],raw["detected_width"]
        accounted[r-1:r-1+dh,c-1:c-1+dw] = True
        if mark.get("category"):
            if mark["category"] == category:
                positive.append(pos)
            continue
        face = rgb[(r-1)*24+2:(r-1+dh)*24-2,(c-1)*24+2:(c-1+dw)*24-2]
        # A plain colored backing has no category symbol or artwork. Distinguish
        # it from a clipped white icon, a colorful illustration and a faint glyph.
        middle = np.median(face,axis=(0,1))
        blank = (bool(mark.get("rarity")) and np.ptp(middle) > 65
                 and np.percentile(np.max(np.abs(face-middle),axis=2),99.5) < 30
                 and not raw.get("glyph"))
        # A white outline does not display a rarity. Only trust a neutral face
        # with some unsaturated edge pixels; complete whiteout is ambiguous.
        tile = tiles[r-1,c-1,1:-1,1:-1]
        no_rarity = (reveals_rarity and not mark.get("rarity") and not raw.get("rarity")
                     and visibly_uncolored(tile))
        if blank or no_rarity:
            negative.append(pos)
        else:
            complete = False
    return tuple(sorted(positive)), tuple(sorted(negative)), bool(complete and accounted.all())


class CategoryReveals:
    def __init__(self):
        self.pending = {}
        self.completed = set()
        self.closed_outlines = set()

    def register(self, clue, at=None):
        rule = revealed_category(clue)
        shape_only = False
        if not rule:
            category = outline_category(clue)
            if category:
                rule = category, False
                shape_only = True
        if rule and rule[0] not in self.completed and not (shape_only and rule[0] in self.closed_outlines):
            if not shape_only and self.pending.get(rule[0],{}).get("shape_only"):
                self.pending.pop(rule[0])
            self.pending.setdefault(rule[0], {"clue":clue,"rarity":rule[1],"shape_only":shape_only,"last":None,
                                            "at":at, "negative_since":{}, "submitted":set()})

    def witness_named_card(self, clue, board, frames, turn, elapsed):
        """Check whether this receipt actually made category symbols appear on the board."""
        from . import vision, ye_screen
        from .reveal_history import recessed_cells
        category = outline_category(clue)
        state = self.pending.get(category)
        if (not state or not state["shape_only"] or not board or state.get("glyph_effect")
                or not 0 <= elapsed-state["at"] <= 6):
            return
        if "before_dark" not in state:
            at = state["at"]
            prior = next((f for f in reversed(frames) if f["time"] < at and f.get("boardLayout")
                          and f.get("image")), None)
            if not prior or at-prior["time"] > 6 or prior["boardLayout"] != board["boardLayout"]:
                return
            before = vision.decode_image(prior["image"])
            if ye_screen.round_of(before) != turn:
                return
            rgb,tiles,recessed = board_surface(before,board["boardLayout"])
            state["before_dark"] = recessed_cells(tiles,recessed)
            # Use only solids recorded before this acquisition (including the original
            # dimensions). Later animations and newly exposed artwork are not old blanks.
            from . import solver
            marks,_ = solver.load_state([f for f in frames if f["time"] <= prior["time"]], len(frames))
            state["old_plain"] = {p:(m["width"],m["height"]) for p,m in marks.items()
                                  if m.get("width") and m.get("height") and not m.get("category")
                                  and not m.get("item_id") and plain_panel(rgb,p,(m["width"],m["height"]))}
        state["glyph_effect"] = any(m.get("category")==category and m.get("width") and
                                    (m["row"],m["col"]) in state["before_dark"] for m in board["stable"])

    def scan(self, board, image, elapsed, known=None, earlier=None):
        updates = []
        if not self.pending or not board or "rawMarks" not in board or image is None:
            return updates
        stable_board = board.get("boardStable")
        paired = (earlier is not None and earlier[0] is not None and earlier[0].size == image.size
                  and 0 < elapsed-earlier[1] <= 6)
        if not stable_board and not paired:
            return updates
        from .reveal_history import covered_tiles, recessed_cells
        surface = board_surface(image,board["boardLayout"])
        visible_origins = {(m["row"],m["col"]) for m in board["stable"]}
        occupied = {p for m in board["rawMarks"] for p in covered_tiles(m)}
        for (r,c),m in (known or {}).items():
            occupied.update(covered_tiles({**m,"row":r,"col":c}))
        dark = recessed_cells(surface[1],surface[2]) - occupied if board["stable"] else set()
        # An animation elsewhere can fail the whole-board similarity check.
        # Compare the actual tile faces in both post-disclosure captures before
        # counting any local evidence; preserve every ambiguous origin.
        paired_dark = set()
        old_rgb = None
        if paired and any((dark or state.get("glyph_effect")) and state["at"] is not None and earlier[1] >= state["at"]
                                   for state in self.pending.values()):
            old_rgb, old_tiles, old_recessed = board_surface(earlier[0],board["boardLayout"])
            both = dark.intersection(recessed_cells(old_tiles,old_recessed))
            changed = np.abs(old_tiles[:,:,3:-3,3:-3]-surface[1][:,:,3:-3,3:-3]).max(axis=4) > 12
            paired_dark = {p for p in both if changed[p[0]-1,p[1]-1].mean() < .02}
        layout = tuple(tuple(board["boardLayout"][k]) for k in ("region","reference","grid"))
        for category,state in self.pending.items():
            if state["shape_only"]:
                from .ye_skill import shape_evidence
                solid, dashed, covered = shape_evidence(board, known or {}, surface[2], surface[0], requires_rarity=False)
                possible = tuple(sorted(p for p,name in solid.items() if not name or name == category))
                negative = tuple(sorted(p for p,name in dashed.items() if name != category))
                # A matching glyph still shown as dashed contradicts a finished reveal.
                observation = possible, negative, covered and category not in dashed.values()
            else:
                observation = partition(image,board,category,state["rarity"],surface)
            previous_at = state.get("observed_at")
            if previous_at is not None and elapsed <= previous_at:
                continue
            if state["at"] is None:
                state["at"] = elapsed
            gap = (previous_at is None or elapsed-previous_at > 6 or state.get("layout") != layout)
            state["observed_at"] = elapsed
            state["layout"] = layout
            targets, negative, complete = observation
            # A previously visible item cannot disappear behind a dark overlay.
            # An unresolved one could be another member of this category.
            if complete and any(p not in visible_origins and m.get("category") in (category,None,"")
                                for p,m in (known or {}).items()):
                complete = False
            local_pair = paired_dark if ((targets or state["shape_only"]) and paired and earlier[1] >= state["at"]) else set()
            if state.get("glyph_effect") and old_rgb is not None and earlier[1] >= state["at"]:
                raw = {(m["row"],m["col"]):m for m in board["rawMarks"]}
                blank = set()
                for m in board["stable"]:
                    pos = m["row"],m["col"]
                    size = m.get("width"),m.get("height")
                    prior = (known or {}).get(pos,{})
                    if (state["old_plain"].get(pos) == size and pos in raw and not raw[pos].get("glyph")
                            and not any(v.get("category") or v.get("item_id") for v in (m,prior,raw[pos]))
                            and plain_panel(old_rgb,pos,size) and plain_panel(surface[0],pos,size)):
                        blank.add(pos)
                local_pair = local_pair | blank
            if not stable_board:
                negative,complete = (),False
            # A positive member elsewhere is unnecessary for a local negative.
            # Give the reveal animation time to settle and corroborate each site
            # independently of what appeared on the rest of the board.
            previous = {} if gap else state["negative_since"]
            locally_negative = set(negative)
            if stable_board and elapsed >= state["at"]+1:
                locally_negative.update(dark)
            locally_negative.update(local_pair)
            state["negative_since"] = {p:previous.get(p,earlier[1] if p in local_pair else elapsed)
                                       for p in locally_negative}
            verified = {p for p,since in state["negative_since"].items() if elapsed-since >= 1}
            if not stable_board or gap or observation != state["last"]:
                state.update(last=observation if stable_board else None,since=elapsed)
            complete = bool(complete and (targets or state["shape_only"]) and elapsed-state["since"] >= 1)
            if state["shape_only"]:
                targets = tuple(p for p in targets if p not in verified and p not in state["submitted"])
                bound = state.get("accepted_bound")
                if bound is not None:
                    complete = complete and set(targets) < bound
                    verified &= bound
            verified -= state["submitted"]
            if not (complete or verified) or elapsed < state.get("next_offer",0):
                continue
            state["next_offer"] = elapsed + 1.5
            updates.append((category,state["clue"],targets,tuple(sorted(verified)),complete))
        return updates

    def accept_negatives(self, category, origins):
        self.pending[category]["submitted"].update(origins)

    def finish(self, category):
        state = self.pending.pop(category)
        if state["shape_only"]:
            self.closed_outlines.add(category)
        else:
            self.completed.add(category)
