"""Ye Shunguang's three distinct, announced category reveals in a single match."""

from math import isfinite

import numpy as np

from . import category_reveal, solver, vision, ye_delta, ye_inference, ye_screen
from .reveal_history import RecessHistory, covered_tiles, recessed_cells, restore_reveal_evidence


def _with_known_shapes(raw_marks, stable, known):
    # Artwork can split an already observed rectangle into several weak strips.
    # Reuse its exact earlier footprint only if today's fragments cover it all.
    # An independent, incompatible solid outline takes precedence over a merge.
    weak = [m for m in raw_marks if (m["row"],m["col"]) not in stable]
    if not weak:
        return raw_marks, stable
    stable = dict(stable)
    consumed = set()
    recovered = []
    for pos, prior in known.items():
        if pos in stable or not prior.get("width") or not prior.get("height") or prior.get("outline")=="dashed":
            continue
        mark = {**prior,"row":pos[0],"col":pos[1]}
        area = covered_tiles(mark)
        if mark.get("cells") and {tuple(cell) for cell in mark["cells"]} != {
                (r-pos[0],c-pos[1]) for r,c in area}:
            continue
        if any(covered_tiles(m) & area for m in stable.values()):
            continue
        fragments = []
        seen = set()
        for m in weak:
            fragment = covered_tiles(m)
            if not fragment & area:
                continue
            if (not fragment <= area or m.get("outline")=="dashed" or m.get("confidence",0)>=1
                    or (m.get("category") and prior.get("category") and m["category"]!=prior["category"])):
                break
            seen.update(fragment)
            fragments.append(m)
        else:
            # A fragment across the center may be colored like the illustration.
            # Require its independently observed backing on at least one strip.
            matches_grade = not prior.get("rarity") or any(m.get("rarity")==prior["rarity"] for m in fragments)
            if seen == area and matches_grade:
                consumed.update(id(m) for m in fragments)
                stable[pos] = mark
                recovered.append({**mark,"detected_width":mark["width"],"detected_height":mark["height"]})
    return [m for m in raw_marks if id(m) not in consumed]+recovered,stable


def shape_evidence(board, known, recessed, rgb, *, requires_rarity=True):
    """Classify observed anchors; screen coverage never implies a tile is empty."""
    stable = {(m["row"],m["col"]):m for m in board["stable"]}
    raw_marks,stable = _with_known_shapes(board["rawMarks"],stable,known)
    accounted = recessed.copy()
    solid, incompatible = {}, {}
    complete = True
    for raw in raw_marks:
        r,c = pos = raw["row"],raw["col"]
        mark = stable.get(pos)
        if not mark:
            complete = False
            continue
        previous = known.get(pos,{})
        if any(previous.get(field) and mark.get(field) and previous[field] != mark[field]
               for field in ("category","rarity","width","height")):
            complete = False
            continue
        category = mark.get("category") or previous.get("category")
        if mark.get("outline") == "dashed" and raw.get("outline") == "dashed":
            if previous.get("width") or previous.get("height") or previous.get("cells") or previous.get("item_id"):
                complete = False
                continue
            incompatible[pos] = category
            width = height = 1  # Only this screen tile has been accounted for.
        elif mark.get("width") and mark.get("height"):
            width,height = mark["width"],mark["height"]
            # Judge the complete visible face. A white patch on an illustration
            # or an almost completely clipped panel cannot establish its quality.
            face = rgb[(r-1)*24+1:(r-1+height)*24-1,(c-1)*24+1:(c-1+width)*24-1]
            has_grade = mark.get("rarity") or raw.get("rarity") or previous.get("rarity")
            if requires_rarity and not has_grade and not previous.get("item_id") and category_reveal.visibly_uncolored(face):
                incompatible[pos] = category
            else:
                solid[pos] = category
        else:
            complete = False
            continue
        accounted[r-1:r-1+height,c-1:c-1+width] = True
    return solid,incompatible,bool(solid and complete and accounted.all() and known.keys() <= stable.keys())


def _skill_surface(image, layout):
    rgb,tiles,recessed = category_reveal.board_surface(image,layout)
    # Chroma bleed from a newly coloured neighbour can spoil a few pixels
    # in an otherwise unchanged recess. Match the whole tile, including its
    # gutters, to this board's corroborating dark-slot pattern.
    if recessed.sum() >= 8 and recessed.any(axis=0).sum()>=3 and recessed.any(axis=1).sum()>=3:
        sample = np.median(tiles[recessed],axis=0)
        error = np.abs(tiles-sample).max(axis=4)
        interior = tiles[:,:,3:-3,3:-3]
        matches = ((error < 14).mean(axis=(2,3)) > .94) & (
            interior.max(axis=(2,3,4)) < 85) & (np.ptp(interior,axis=4).max(axis=(2,3)) < 32)
        recessed = recessed | matches
    return rgb,recessed


def skill_roster(images, profile, category, changes, known):
    """Bound every possible origin on both post-effect screens before closing the class."""
    layout = {**profile["board"], "reference":profile["reference"]}
    pictures = [vision.normalize(image,profile) for image in images]
    surfaces = [_skill_surface(image,layout) for image in pictures]
    accounted = surfaces[0][1] & surfaces[1][1]
    origins = set()
    for pos in known.keys() | changes.keys():
        prior,delta = known.get(pos,{}),changes.get(pos,{})
        if any(prior.get(k) and prior[k]!=v for k,v in delta.items()):
            return None
        mark = {**prior,**delta}
        w,h = mark.get("width"),mark.get("height")
        if not w or not h:
            if mark.get("category")==category:
                return None
            if mark.get("outline")=="dashed" and all(dashed_at(image,layout,pos) for image in pictures):
                accounted[pos[0]-1,pos[1]-1] = True
            continue
        if mark.get("cells") and set(map(tuple,mark["cells"])) != {
                (dr,dc) for dr in range(h) for dc in range(w)}:
            return None
        r,c = pos
        if mark.get("category")==category:
            origins.add(pos)
        elif not mark.get("category"):
            if mark.get("rarity") or mark.get("item_id") or not all(
                    category_reveal.visibly_uncolored(rgb[(r-1)*24+1:(r-1+h)*24-1,
                                                          (c-1)*24+1:(c-1+w)*24-1]) for rgb,_ in surfaces):
                # The rest of this known rectangle cannot be another origin.
                origins.add(pos)
        accounted[r-1:r-1+h,c-1:c-1+w] = True
    if changes.keys() <= origins and accounted.all():
        return sorted(origins)
    return None


def dashed_at(image, layout, pos):
    x,y,w,h = layout["region"]
    rows,cols = layout["grid"]
    r,c = pos
    return vision.dashed_tile(image,x+(c-1)*w/cols,y+(r-1)*h/rows,w/cols,h/rows)


class PostSkillOutlines:
    """Compare each unresolved outline across post-effect screenshots, independently of other tiles."""
    def __init__(self):
        self.previous = {}
        self.excluded = set()
        self.dashed = set()
        self.allowed = {}

    def observe(self, frame, profile, image=None):
        for m in frame.get("marks",()):
            pos = m["row"],m["col"]
            if m.get("width") or m.get("cells") or m.get("item_id") or m.get("category"):
                self.dashed.discard(pos)
            elif m.get("outline")=="dashed":
                self.dashed.add(pos)
        for clue in frame.get("clues",()):
            if (not clue.get("enabled",True) or set(clue.get("where",{}))!={"categories"}
                    or len(clue["where"]["categories"]) != 1):
                continue
            cat, = clue["where"]["categories"]
            self.excluded.update((cat,tuple(pos)) for pos in clue.get("excluded_anchors",()))
            if "possible_anchors" in clue:
                origins = set(map(tuple,clue["possible_anchors"]))
                self.allowed[cat] = self.allowed.get(cat,origins) & origins
        skill = frame.get("yeSkill") or {}
        if (not skill.get("active") or not self.dashed or frame.get("phase") not in
                ("ability","board","purchase","public","auction") or frame.get("purchaseEvidence") or frame.get("stageEvidence")):
            return []
        at = frame.get("evidenceTime",frame.get("time",0))
        pending = {}
        for row in skill.get("rounds",()):
            name, turn = row.get("category"),row.get("skillRound")
            if row.get("status")!="confirmed" or not name or row.get("board_status")=="complete":
                continue
            # A delayed OCR packet can predate the visible activation. Allow animations to settle.
            effect = (row.get("association") or {}).get("afterTime")
            if effect is None:
                effect = row.get("time")
            if effect is None or at < effect+1:
                continue
            targets = set(map(tuple,(row.get("evidence") or {}).get("anchors",())))
            positions = {p for p in self.dashed-targets if (name,p) not in self.excluded}
            positions &= self.allowed.get(name,positions)
            if positions:
                pending[turn,name] = positions
        if not pending or not profile.get("reference") or not (profile.get("board") or {}).get("region"):
            return []
        if image is None:
            if not (frame.get("image") or "").startswith("data:image/"):
                return []
            try:
                image = vision.decode_image(frame["image"])
            except (OSError,ValueError):
                return []
        game_turn = ye_screen.round_of(image)
        if not game_turn or vision.pictured_phase(vision.phase_crop(image)) not in ("purchase","public","auction"):
            return []
        normal = vision.normalize(image,profile)
        layout = profile["board"]
        seen = {p for p in set.union(*pending.values()) if dashed_at(normal,layout,p)}
        result = []
        picture_id = hash(frame["image"]) if frame.get("image") else hash(image.tobytes())
        for (turn,name), positions in pending.items():
            if game_turn < turn:
                continue
            current = positions & seen
            prior_time, prior, prior_id = self.previous.get(name,(-100,set(),None))
            if at<=prior_time or picture_id == prior_id:
                continue
            self.previous[name] = at,current,picture_id
            matched = current & prior if at-prior_time<=12 else set()
            if matched:
                self.excluded.update((name,p) for p in matched)
                result.append({"id":f"ye-dashed-{frame.get('id',at)}-{turn}","kind":"reveal",
                               "where":{"categories":[name]},"targets":[],"enabled":True,
                               "excluded_anchors":[list(p) for p in sorted(matched)],
                               "text":f"第{turn}回合揭示{name}后，仍为虚线的起点排除该品类",
                               "source":{"phase":"ability","character":"叶瞬光","skillRound":turn,
                                         "origin":"post_skill_outline","boardTimes":[prior_time,at]}})
        return result


class SavedSkillReview:
    """Feed stored snapshots in capture order. Never use a later frame to amend an earlier one."""
    def __init__(self):
        self.local = PostSkillOutlines()
        self.known = {}
        self.previous = None
        self.closed = set()

    def observe(self, frame, profile):
        rules = self.local.observe(frame,profile)
        for m in frame.get("marks",()):
            known = self.known.setdefault((m["row"],m["col"]),{})
            if m.get("width"):
                known.pop("outline",None)
            known.update(m)
        for clue in frame.get("clues",()):
            if clue.get("enabled",True) and "possible_anchors" in clue and clue.get("source",{}).get("character")=="叶瞬光":
                self.closed.update(clue.get("where",{}).get("categories",()))
        skill = frame.get("yeSkill") or {}
        turn = skill.get("currentRound")
        row = next((r for r in skill.get("rounds",()) if r.get("skillRound")==turn),{})
        category = row.get("category")
        prior = self.previous
        self.previous = None
        if (not skill.get("active") or not category or category in self.closed or not profile.get("reference")
                or not (profile.get("board") or {}).get("region") or not frame.get("image")
                or frame.get("phase") not in ("ability","board","purchase") or frame.get("purchaseEvidence")
                or frame.get("stageEvidence")):
            return rules
        at = frame.get("evidenceTime",frame["time"])
        self.previous = (turn,category,at,frame["image"])
        for clue in frame.get("clues",()):
            src = clue.get("source",{})
            if (not prior or prior[:2]!=(turn,category) or not 0 < at-prior[2] <= 4
                    or prior[3]==frame["image"] or not clue.get("enabled",True) or not clue.get("same_category")
                    or src.get("character")!="叶瞬光" or src.get("skillRound")!=turn
                    or clue.get("where",{}).get("categories")!=[category]
                    or not (src.get("association") or {}).get("anchors")):
                continue
            targets = set(map(tuple,clue.get("targets",())))
            if not targets or any(self.known.get(p,{}).get("category")!=category for p in targets):
                continue
            try:
                images = tuple(vision.decode_image(data) for data in (prior[3],frame["image"]))
            except (ValueError,OSError):
                continue
            if any(ye_screen.round_of(im)!=turn or vision.pictured_phase(vision.phase_crop(im))!="purchase" for im in images):
                continue
            changes = {p:{k:self.known[p][k] for k in ("width","height","rarity","category") if k in self.known[p]} for p in targets}
            origins = skill_roster(images,profile,category,changes,self.known)
            if origins is None or set(origins)!=targets:
                continue
            rules.append({"id":f"ye-roster-{frame.get('id',at)}-{turn}","kind":"reveal","enabled":True,
                          "selection":"all","revealed":["shape","rarity"],"where":{"categories":[category]},
                          "targets":[],"possible_anchors":[list(p) for p in origins],
                          "text":f"第{turn}回合全部{category}的起点已核对",
                          "source":{"phase":"ability","character":"叶瞬光","skillRound":turn,
                                    "origin":"post_skill_roster","boardTimes":[prior[2],at]}})
            self.closed.add(category)
            self.local.allowed[category] = set(origins)
            break
        return rules


def manual_board_rule(frames, turn, category, known, templates, profile):
    """Recheck stored in-play photographs available when the player names a reveal."""
    entered = next((f["time"] for f in frames if
                    f.get("yeSkill", {}).get("currentRound") == turn), None)
    previous = None
    for frame in reversed(frames):
        layout, picture = frame.get("boardLayout"), frame.get("image")
        if (not layout or not picture or frame.get("purchaseEvidence") or frame.get("stageEvidence")
                or frame.get("phase") not in ("board","purchase","public","auction")
                or frame.get("yeSkill", {}).get("currentRound",0) > turn):
            continue
        if previous and (previous[0] - frame["time"] < .5 or previous[1] == picture):
            continue
        image = vision.decode_image(picture)
        phase = vision.pictured_phase(vision.phase_crop(image))
        if ye_screen.round_of(image) != turn or phase not in ("purchase","public","auction"):
            continue
        if phase == "purchase" and (entered is None or frame["time"] < entered + 1):
            continue
        if phase == "purchase" and ye_delta.round_purchase_count(image) != 1:
            # A board during the reveal animation can still have unrevealed members.
            if turn != 1 or not profile.get("board"):
                continue
            roster = ye_delta.opening_roster(image, profile, templates)
            if not roster or any(item[-1] != category for item in roster):
                continue
        _, recessed = _skill_surface(image, layout)
        dark = {(int(r)+1,int(c)+1) for r,c in zip(*np.nonzero(recessed))}
        if previous and layout == previous[2]:
            negative = dark & previous[3]
            if negative:
                break
        previous = frame["time"], picture, layout, dark
    else:
        return None
    rows, cols = layout["grid"]
    board = {(r+1,c+1) for r in range(rows) for c in range(cols)}
    if any(pos in negative and mark.get("category") == category for pos,mark in known.items()):
        return None
    for pos, mark in known.items():
        if mark.get("category") and mark["category"] != category:
            negative.add(pos)
        if mark.get("cells") or (mark.get("width") and mark.get("height") and mark.get("outline") != "dashed"):
            negative.update((pos[0]+r,pos[1]+c) for r,c in solver.item_cells(mark) if r or c)
    allowed = board - negative
    rule = {"kind":"reveal","where":{"categories":[category]},"targets":[],
            "source":{"phase":"ability","character":"叶瞬光","skillRound":turn,
                      "origin":"manual_board_review","boardTimes":[frame["time"],previous[0]]}}
    if allowed <= known.keys():
        rule.update(possible_anchors=[list(p) for p in sorted(allowed)],selection="all",
                    text=f"第{turn}回合补录{category}，已核对全部可能起点")
    else:
        rule.update(excluded_anchors=[list(p) for p in sorted(negative)],
                    text=f"第{turn}回合补录{category}，已核对部分排除位置")
    return rule


class YeSkill:
    def __init__(self, enabled=False):
        self.active = bool(enabled)
        self.source = "manual" if enabled else ""
        self.current = 0
        self.rounds = [{"skillRound":n,"status":"upcoming","category":"","source":"","time":None,
                        "board_status":"waiting","possible_count":None} for n in (1,2,3)]
        self.previous = {}
        self.complete = set()
        self.changes = {}
        self.checked = {}
        self.recesses = RecessHistory()
        self.post_skill_pair = {}
        self.witnessed_origins = {}
        self.accepted_origins = {}

    def activate(self, source="manual"):
        if self.active:
            return False
        self.active,self.source = True,source
        for row in self.rounds[:self.current]:
            row["status"] = "missing"
        return True

    def observe_round(self, n):
        if type(n) is not int or n <= self.current:
            return False
        self.current = n
        if self.active:
            for row in self.rounds[:n]:
                if row["status"] == "upcoming":
                    row["status"] = "missing"
        return True

    def confirm(self, skill_round, category, source, elapsed=None):
        if not self.active or type(skill_round) is not int or skill_round not in (1,2,3) or skill_round > self.current:
            raise ValueError("需要先确认本局角色和已到达的回合")
        if category not in vision.ALIASES or source not in ("manual","announcement","record","board_activation","board_delta"):
            raise ValueError("需要叶瞬光能力公告、角色记录或本人确认的品类")
        if elapsed is not None and (not isfinite(elapsed) or elapsed < 0):
            raise ValueError("记录时刻无效")
        row = self.rounds[skill_round-1]
        if row["category"] == category:
            return False
        if row["category"]:
            raise ValueError(f"第 {skill_round} 回合已记录{row['category']}，品类读数冲突")
        if any(other["category"] == category for other in self.rounds):
            raise ValueError("叶瞬光三次发动选择的品类不重复")
        row.update(status="confirmed",category=category,source=source,
                   time=round(elapsed,2) if elapsed is not None else None)
        return True

    def snapshot(self):
        return {"active":self.active,"character":"叶瞬光","source":self.source,"currentRound":self.current,
                "rounds":[dict(row) for row in self.rounds]}

    def record_delta(self, turn, items, association=None):
        if not self.active or turn not in (1,2,3) or turn > self.current:
            return False
        prior = self.changes.get(turn,{})
        updated = dict(prior)
        for r,c,w,h,rarity,category in items:
            attrs = {k:v for k,v in zip(("width","height","rarity","category"),(w,h,rarity,category)) if v}
            old = updated.get((r,c),{})
            if any(k in old and old[k] != v for k,v in attrs.items()):
                return False
            updated[r,c] = {**old,**attrs}
        symbols = {m["category"] for m in updated.values() if m.get("category")}
        confirmed = self.rounds[turn-1]["category"]
        old_origins = self.rounds[turn-1].get("association",{}).get("possibleOrigins")
        new_roster = association and association.get("rosterCategory") and association.get("possibleOrigins") != old_origins
        if len(symbols) > 1 or (confirmed and symbols and confirmed not in symbols) or (updated == prior and not new_roster):
            return False
        self.changes[turn] = updated
        if association:
            row = self.rounds[turn-1]
            old = row.get("association",{})
            anchors = {(a["row"],a["col"]):a for a in old.get("anchors",())}
            for mark in association["anchors"]:
                pos = mark["row"],mark["col"]
                fields = set(anchors.get(pos,{}).get("fields",())) | set(mark["fields"])
                anchors[pos] = {**mark,"fields":sorted(fields)}
            row["association"] = {**association,"beforeTime":old.get("beforeTime",association["beforeTime"]),
                                  "anchors":[anchors[pos] for pos in sorted(anchors)]}
        return True

    def refresh(self, known, catalog, complete, elapsed):
        """Intersect the observations from one trigger, including facts learned later."""
        changed = False
        domains = {}
        catalog_domains = {}
        for turn,group in self.changes.items():
            row = self.rounds[turn-1]
            unavailable = {r["category"] for r in self.rounds if r is not row and r["category"]}
            observations = []
            for (r,c),attrs in sorted(group.items()):
                before = known.get((r,c),{})
                unavailable.update(before.get("excluded_categories",()))
                observations.extend((dict(row=r,col=c,**attrs),{**before,"row":r,"col":c}))
                if before.get("item_id"):
                    item = next((i for i in catalog if i.get("id")==before["item_id"]),None)
                    if item and item.get("category"):
                        observations.append(dict(row=r,col=c,category=item["category"]))
            key = (repr(observations),tuple(sorted(unavailable)),row["category"])
            cached = self.checked.get(turn)
            if cached is None or cached[0] != key:
                supported = ye_inference.resolve_items(observations,catalog,unavailable)
                if complete:
                    hard = supported
                elif any(m.get("category") for m in observations):
                    hard = ye_inference.resolve_items(observations,(),unavailable)
                else:
                    # Missing catalog entries cannot disprove a category.
                    hard = tuple(sorted(set(vision.ALIASES)-unavailable))
                if row["category"]:
                    hard = (row["category"],) if row["category"] in hard else ()
                    supported = tuple(n for n in supported if n==row["category"])
                cached = self.checked[turn] = key,set(hard),set(supported)
            domains[turn],catalog_domains[turn] = cached[1:]
        possible = solver.distinct_category_support(domains)
        in_catalog = solver.distinct_category_support(catalog_domains) if not complete else {}
        for turn,group in self.changes.items():
            row = self.rounds[turn-1]
            hard = sorted(possible[turn])
            if len(hard) == 1 and not row["category"]:
                changed = self.confirm(turn,hard[0],"board_delta",elapsed) or changed
            evidence = {"anchors":[list(p) for p in sorted(group)],"categories":list(hard)}
            if not complete:
                evidence["catalogCategories"] = sorted(in_catalog[turn])
            if evidence != row.get("evidence"):
                # Replace this object so old frame snapshots keep their own evidence.
                row["evidence"] = evidence
                changed = True
        return changed

    def scan(self, board, image, elapsed, known=None):
        """Offer negative marks and possible-origin rules for the current frame.

        Call accept only for a rule that passed the replay's ordinary packing check.
        Capture delay, overlay transitions and unrelated clues cannot confirm a category.
        """
        active = [r for r in self.rounds if r["category"]]
        if not (self.active and board and board.get("boardStable") and "rawMarks" in board):
            return {},[]
        if known is None:
            known = {(m["row"],m["col"]):m for m in board["stable"]}
        self.recesses.use_layout(board["boardLayout"])
        exclusions = {}
        for pos,names in self.recesses.exclusions(board["stable"]).items():
            previous = known.get(pos,{})
            remaining = names - set(previous.get("excluded_categories",())) - {previous.get("category")}
            if remaining:
                exclusions[pos] = remaining
        turn = self.current
        witnessed = turn in self.changes and turn not in self.complete
        if witnessed:
            after = self.rounds[turn-1].get("association",{}).get("afterTime")
            witnessed = after is None or elapsed >= after
        if not active and not witnessed:
            return exclusions,[]
        rgb,tiles,recessed = category_reveal.board_surface(image,board["boardLayout"])
        dark = recessed_cells(tiles,recessed)
        occupied = {cell for mark in board["rawMarks"] for cell in covered_tiles(mark)}
        occupied.update(cell for pos,mark in known.items() for cell in covered_tiles({**mark,"row":pos[0],"col":pos[1]}))
        solid,incompatible,complete = shape_evidence(board,known,recessed,rgb)
        # The effect has already been seen. Its category may become readable
        # only after a purchase has added unrelated objects to the board.
        if witnessed:
            visible = frozenset(solid) | frozenset(incompatible)
            previous = self.post_skill_pair.get(turn)
            if not complete:
                self.post_skill_pair.pop(turn,None)
            elif not previous or previous[0]!=visible or not 0<elapsed-previous[2]<=6:
                self.post_skill_pair[turn] = visible,elapsed,elapsed
            else:
                self.post_skill_pair[turn] = visible,previous[1],elapsed
                if elapsed-previous[1]>=1:
                    self.witnessed_origins[turn] = self.witnessed_origins.get(turn,visible) & visible
        rules = []
        for row in active:
            n,category = row["skillRound"],row["category"]
            if row["time"] is not None and elapsed < row["time"]:
                continue
            already = self.accepted_origins.get(n)
            earlier = self.witnessed_origins.get(n)
            if earlier is not None and earlier <= known.keys() and (already is None or not already <= earlier):
                bound = earlier if already is None else earlier & already
                rules.append({"kind":"reveal","selection":"all","where":{"categories":[category]},
                              "revealed":["shape","rarity"],"targets":[],
                              "possible_anchors":[list(p) for p in sorted(bound)],
                              "text":f"叶瞬光第{n}回合发动后的完整棋盘限定了{category}的起点",
                              "source":{"phase":"ability","character":"叶瞬光","skillRound":n}})
                continue
            # A known member still lacking its outline or quality indicates a
            # transition or conflicting read. Wait for a new corroborated pair.
            conflicting = category in incompatible.values()
            if conflicting:
                self.previous.pop(n,None)
                continue
            local_negatives = {p for p,c in incompatible.items() if not c}
            if already is None:
                self.recesses.observe(row,elapsed,dark,occupied,local_negatives)
                for pos in local_negatives & self.recesses.witnessed.get(category,set()):
                    if category not in known.get(pos,{}).get("excluded_categories",()):
                        exclusions.setdefault(pos,set()).add(category)
            partial_rule = self.recesses.origin_rule(row,known) if already is None else None
            if already is None and any(category in names for names in exclusions.values()):
                row["board_status"] = "partial"
            origins = tuple(sorted(p for p,c in solid.items() if not c or c == category))
            if earlier is not None:
                origins = tuple(p for p in origins if p in earlier)
            negatives = tuple(sorted(p for p,c in incompatible.items() if not c))
            # Send only domains backed by occupied anchors already in the replay.
            full = complete and all(p in known for p in origins)
            if already is not None:
                if not full or already <= set(origins):
                    continue
                origins = tuple(p for p in origins if p in already)
            key = (origins,negatives,complete)
            prior = self.previous.get(n)
            if not prior or prior[0] != key or elapsed-prior[2] > 6:
                self.previous[n] = key,elapsed,elapsed
                if partial_rule:
                    rules.append(partial_rule)
                continue
            self.previous[n] = key,prior[1],elapsed
            if elapsed-prior[1] < 1:
                if partial_rule:
                    rules.append(partial_rule)
                continue
            for pos in negatives:
                if category not in known.get(pos,{}).get("excluded_categories",[]):
                    exclusions.setdefault(pos,set()).add(category)
            if already is None and (negatives or full):
                row["board_status"] = "partial"
            if full:
                rules.append({"kind":"reveal","selection":"all","where":{"categories":[category]},
                              "revealed":["shape","rarity"],"targets":[],
                              "possible_anchors":[list(pos) for pos in origins],
                              "text":f"叶瞬光第{n}回合揭示全部{category}的轮廓与品质",
                              "source":{"phase":"ability","character":"叶瞬光","name":"品类揭示","skillRound":n}})
            elif partial_rule:
                rules.append(partial_rule)
        return exclusions,rules

    def accept(self, rule):
        n = rule["source"]["skillRound"]
        if "excluded_anchors" in rule:
            if n in self.complete: return False
            self.recesses.accept(rule)
            self.rounds[n-1]["board_status"] = "partial"
            return True
        bound = set(map(tuple,rule["possible_anchors"]))
        if n in self.accepted_origins and not bound < self.accepted_origins[n]:
            return False
        self.accepted_origins[n] = bound
        self.complete.add(n)
        self.rounds[n-1].update(board_status="complete",possible_count=len(rule["possible_anchors"]))
        return True
