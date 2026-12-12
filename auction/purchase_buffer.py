"""Retain acquired card transitions at capture speed for each clue stage."""

from collections import deque
from dataclasses import dataclass

import numpy as np
from PIL import Image

from . import vision


@dataclass
class Sample:
    at: float
    image: Image.Image
    panel: Image.Image
    bodies: tuple = ()
    phase: str = "purchase"

    def card(self, slot):
        top = slot * vision.STAGE_CARD_STRIDE
        return self.panel.crop((0, top, 446, top+143))


def sample(image, at, profile, source=None, *, all_stages=False):
    phase = vision.pictured_phase(vision.phase_crop(image)) if image is not None else None
    if phase != "purchase" and not (all_stages and phase in ("public", "auction")):
        return None
    x,y,w,h = profile["clues"]["region"]
    sx,sy = (size/ref for size,ref in zip(image.size,profile["reference"]))
    box = tuple(map(round,(x*sx,y*sy,(x+w)*sx,(y+h)*sy)))
    panel = image.crop(box).resize(vision.STAGE_CARD_SIZE,Image.Resampling.LANCZOS)
    if phase == "purchase" and vision.has_bid_card(panel):
        return None
    source = source if source is not None else image
    sx,sy = (size/ref for size,ref in zip(source.size,profile["reference"]))
    bodies = []
    for slot in range(1 if phase == "public" else 3):
        top = slot*vision.STAGE_CARD_STRIDE
        bounds = ((x+w*136/446)*sx,(y+h*(top+10)/441)*sy,
                  (x+w*436/446)*sx,(y+h*(top+60)/441)*sy)
        bodies.append(source.crop(tuple(map(round,bounds))))
    return Sample(at,image,panel,tuple(bodies),phase)


class PurchaseBuffer:
    def __init__(self):
        self.before = deque(maxlen=8)
        self.pending = {}
        self.seen = set()
        self.ready = deque(maxlen=12)

    def observe(self, current):
        gap = current and self.before and (current.at-self.before[-1].at > .8 or self.before[-1].phase != current.phase)
        if not current or gap:
            self.flush()
            self.before.clear()
            self.seen.clear()
            if not current:
                return
        for slot in range(1 if current.phase == "public" else 3):
            if slot in self.pending:
                anchor, neighbors = self.pending[slot]
                neighbors.append(current)
                if current.at-anchor.at >= .85:
                    self.ready.append((slot,*self.pending.pop(slot)))
            elif slot not in self.seen and vision.stage_card_confirmed(current.card(slot),current.phase):
                self.pending[slot] = (current,list(self.before))
                self.seen.add(slot)
        self.before.append(current)

    def flush(self):
        for slot, (anchor, neighbors) in self.pending.items():
            self.ready.append((slot,anchor,neighbors))
        self.pending.clear()

    def take(self, until):
        events = []
        while self.ready and self.ready[0][1].at <= until:
            events.append(self.ready.popleft())
        return events


def same_face(a,b):
    # Check both the card illustration and the actual text, independently of
    # the confirmation animation. A placeholder number must not replace a result.
    for box, threshold in [((24,22,108,94),.08),((136,14,436,55),.045)]:
        x,y = (np.asarray(card.crop(box)).max(axis=2)>145 for card in (a,b))
        if (x|y).sum()<30 or (x^y).sum()>threshold*(x|y).sum():
            return False
    return True


def recover(event,profile):
    slot, anchor, neighbors = event
    def read(frame, linked=False):
        reading = vision.scan_stage_cards(frame.image,vision.normalize(frame.image,profile),profile,
                                          purchase_slot=slot,linked_text=linked,
                                          expected_phase=anchor.phase,
                                          native_body=frame.bodies[slot] if frame.bodies else None)
        return {**reading, "capturedAt":frame.at}
    primary = read(anchor)
    if not primary.get("confirmed_cards"):
        return None
    # Prefer a second acquired frame, then the nearest unchanged card face.
    card = anchor.card(slot)
    choices = sorted((f for f in neighbors if f.phase == anchor.phase and f.at != anchor.at),
                     key=lambda f:(not vision.stage_card_confirmed(f.card(slot),anchor.phase),
                                             abs(f.at-anchor.at)))
    def parsed(reading):
        return any(c["kind"]!="note" for c in reading["clues"])
    best, evidence = primary,anchor
    reads = []
    if parsed(primary):
        reads.append((primary,anchor,True))
    for other in choices:
        marked = vision.stage_card_confirmed(other.card(slot),anchor.phase)
        if anchor.phase != "purchase" and not marked:
            continue
        unchanged = marked or same_face(card,other.card(slot))
        if not unchanged:
            # The selected card can enlarge/flash. Two unchanged neighbouring
            # offers still link the selected slot to its advertised description.
            if not all(same_face(anchor.card(j),other.card(j)) for j in range(3) if j!=slot):
                continue
        reading = read(other,linked=not marked)
        if not reading["raw"].strip() or any(q in reading["raw"] for q in ("?","？")):
            continue
        if not unchanged and any(c["kind"] not in ("note","reveal") for c in reading["clues"]):
            continue
        if parsed(reading):
            for previous, frame, previous_marked in reads:
                if not (marked or previous_marked) and any(c["kind"]!="reveal" for c in reading["clues"]):
                    continue
                if [key(c) for c in previous["clues"]] == [key(c) for c in reading["clues"]]:
                    # Keep the last corroborating pre-purchase face for review;
                    # the receipt image is stored separately on the event.
                    if anchor.phase == "purchase" and other.at < anchor.at and not marked and (
                            frame.at >= anchor.at or other.at > frame.at):
                        return previous,reading,other
                    return reading,previous,frame
            reads.append((reading,other,marked))
        if not parsed(best) and (parsed(reading) or not best["raw"].strip()):
            best,evidence = reading,other
    if not best["clues"]:
        return None
    # Only the actual receipt can independently confirm a numeric clue.
    # A neighbouring offer, or conflicting reads, must remain pending.
    if best is primary and len(reads)==1 and len(primary["clues"])==1:
        card = primary["confirmed_cards"][0]
        if "directCells" in card:
            check = vision.reread_grade_cells(anchor.image,profile,primary["clues"][0],
                                             direct=card["directCells"],
                                             native=anchor.bodies[slot] if anchor.bodies else None)
            if check:
                card["nativeCheck"] = check
                return {**best,"clues":[]},best,evidence
    best = {**best,"warnings":[*best["warnings"],"这张卡只取得一次清晰读数，待核对。"]}
    return {**best,"clues":[]},best,evidence


def key(clue):
    return vision.card_terms(clue)


def recover_with_board(event, profile, templates, catalog):
    from . import purchase_delta
    result = recover(event, profile)
    if result is None:
        return None
    first, second, evidence = result
    spatial = [c for c in second["clues"] if c["kind"] in ("reveal", "extreme") and c.get("revealed")]
    if len(spatial) == 1:
        clue = spatial[0]
        verified = any(key(c) == key(clue) for c in first["clues"])
        change = (purchase_delta.associate(event, clue, profile, templates, catalog) if verified else
                  purchase_delta.unresolved("卡片正文暂时只有一次清晰读数"))
        second = {**second, "boardChange": change}
    return first, second, evidence
