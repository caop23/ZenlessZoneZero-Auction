"""Attribute stable board fields to a personally witnessed Ye round-start effect."""

import base64
from collections import deque
import zlib

import numpy as np
from PIL import Image

from . import category_reveal, live_board, vision, ye_screen


# The three stage nodes and the two horizontal connectors in the central
# inter-round overlay, sampled from the original recording at 6.1 and 74.8 s.
_TRANSITIONS = [
    np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(s)), np.uint8))[:924].reshape(12, 77).astype(bool)
    for s in ("eJxjYICBBCA2AGIZHgeYEIjBAWKwMP///2fh////JBSAPHYgZmwEiWuAFYj////hMFCBAEwfE8MFBmTQgMJjAADidhD0",
              "eJxjYICBBBiDw4EBCXCACBau+v9/GP///yfAAJRkAoowNoJIDSDmYhCp//9h8f//fwRgepgYJsCYzAyYAAA1cQ4C")]
_PLAY = ("purchase", "public", "auction")
_TILE = 24


def _hud(image, box, size):
    scales = (image.width/1280, image.height/720)*2
    return image.crop(tuple(round(x*s) for x,s in zip(box,scales))).resize(size, Image.Resampling.BILINEAR)


def _transition(image):
    band = np.asarray(_hud(image,(96,296,1184,400),(32,4)),dtype=np.int16)
    sides = band[:,[0,1,2,-3,-2,-1]]
    if np.mean((sides[:,:,0]>160)&(sides[:,:,1]>145)&(sides[:,:,0]-sides[:,:,2]>20)) < .8:
        return False
    marks = np.asarray(_hud(image,(422,342,860,399),(77,12)).convert("L")) < 140
    return any((marks & ref).sum() / max(1,(marks | ref).sum()) > .63 for ref in _TRANSITIONS)


def _other_banner(image):
    # Player badges normally sit at x≈68. An extended skill banner carries
    # the seat-coloured disk to the right of the portrait, beside a white title.
    # A red 1P seal can precede our recognisable portrait while sliding in.
    # It cannot, on its own, identify a conflicting ability.
    for seat,y in enumerate((291,405,519),2):
        box = np.asarray(_hud(image,(32,y-17,245,y+12),(213,29)),dtype=np.int16)
        r,g,b = box.transpose(2,0,1)
        if seat==2:
            tint=(r>160)&(g>95)&(r-b>100)&(g-b>65)
        elif seat==3:
            tint=(r>145)&(b>120)&(r-g>85)&(b-g>65)
        else:
            tint=(b>165)&(g>90)&(b-r>100)&(g-r>55)
        # Reject colored grid panels which extend well beyond the round seal.
        columns=tint[8:27].sum(axis=0)>=5
        runs=np.flatnonzero(np.diff(np.r_[False,columns,False])).reshape(-1,2)
        white=(box.min(axis=2)>152)&(np.ptp(box,axis=2)<42)
        for l,rgt in runs:
            if l<100 or not 12<=rgt-l<=24:
                continue
            disk=tint[7:28,l:rgt]
            if .40<disk.mean()<.82 and .12<white[1:21,l-90:l-25].mean()<.72:
                return True
    return False


def _purchased(image, profile):
    clues=profile.get("clues") or {}
    if not clues.get("enabled",True) or not clues.get("region"):
        return None
    # 本轮已购 1/1 can precede the large green tick on the selected card.
    # Both are visible ownership receipts, even when OCR is still catching up.
    panel=vision.crop(image,clues["region"]).resize(vision.STAGE_CARD_SIZE)
    if vision.has_bid_card(panel):
        return None
    if round_purchase_count(image) == 1:
        return True
    for i in range(3):
        top=i*vision.STAGE_CARD_STRIDE
        if vision.stage_card_confirmed(panel.crop((0,top,446,top+143)),"purchase"):
            return True
    return False


def _auction_receipts(image, profile):
    clues = profile.get("clues") or {}
    if not clues.get("enabled",True) or not clues.get("region"):
        return ()
    panel = vision.crop(image,clues["region"]).resize(vision.STAGE_CARD_SIZE)
    return tuple(slot for slot in range(3) if vision.stage_card_confirmed(
        panel.crop((0,slot*vision.STAGE_CARD_STRIDE,446,slot*vision.STAGE_CARD_STRIDE+143)),"auction"))


class _Board:
    def __init__(self, image, profile, templates, phase, at):
        self.at,self.phase=at,phase
        self.normal=vision.normalize(image,profile)
        rows,cols=profile["board"]["grid"]
        grid=vision.crop(self.normal,profile["board"]["region"]).resize((cols*_TILE,rows*_TILE),Image.Resampling.BILINEAR)
        self.pixels=np.asarray(grid,dtype=np.int16)
        small=np.asarray(grid.resize((cols*12,rows*12),Image.Resampling.BILINEAR),dtype=np.int16)
        self.valid=live_board._has_slot_grid(small.reshape(rows,12,cols,12,3))
        self.profile,self.templates=profile,templates
        self.items=None

    def read(self):
        if self.items is None:
            self.items={}
            for mark in vision.scan_board(self.normal,self.profile,self.templates):
                item=live_board._attributes(mark,self.templates)
                if item:
                    self.items[item["row"],item["col"]]=item
        return self.items


def _areas(item):
    row,col=(item[key]-1 for key in ("row","col"))
    w,h=item.get("width") or 1,item.get("height") or 1
    l,t=col*_TILE,row*_TILE
    return np.s_[t:t+h*_TILE,l:l+w*_TILE]


def _changes(before, after, item):
    pos=item["row"],item["col"]
    prior=before.read().get(pos,{})
    if any(prior.get(k) and item.get(k) and prior[k]!=item[k] for k in ("width","height","rarity","category")):
        return set()
    area=_areas(item)
    old,new=before.pixels[area],after.pixels[area]
    h,w=new.shape[:2]
    y,x=np.indices((h,w))
    # Exclude both the outside rim and the center symbol for a true backing change.
    center=(np.abs(x-(w-1)/2)<.31*_TILE)&(np.abs(y-(h-1)/2)<.31*_TILE)
    backing=(x%_TILE>=3)&(x%_TILE<_TILE-3)&(y%_TILE>=3)&(y%_TILE<_TILE-3)&~center
    if not backing.any():
        backing=(x>=2)&(x<w-2)&(y>=2)&(y<h-2)&~center
    old_bg,new_bg=(np.median(p[backing],axis=0) for p in (old,new))
    changed=np.max(np.abs(old-new),axis=2)>32
    broad=bool(changed[backing].mean()>.60 and np.max(np.abs(old_bg-new_bg))>32)
    rim=(x<3)|(x>=w-3)|(y<3)|(y>=h-3)
    seams=((x+1)%_TILE<=1)|((y+1)%_TILE<=1)
    # A dashed anchor may gain a large rectangle with no backing recolor.
    border=bool(changed[rim|seams].mean()>.26)
    fields=set()
    if (item.get("width") and not prior.get("width") and
            (border or (broad and old_bg.max()<95))):
        fields.add("outline")
    if (item.get("rarity") and not prior.get("rarity") and broad and
            vision.classify_color(old_bg)!=item["rarity"]):
        fields.add("rarity")
    if item.get("category") and not prior.get("category"):
        old_ink=((old-old_bg).mean(axis=2)>26)&(old.min(axis=2)>100)&(np.ptp(old,axis=2)<65)
        new_ink=((new-new_bg).mean(axis=2)>26)&(new.min(axis=2)>100)&(np.ptp(new,axis=2)<65)
        if ((new_ink & ~old_ink)[center].mean()>.08 and
                (old_ink ^ new_ink)[center].mean()>.12):
            fields.add("category")
    return fields


def _entry(item):
    return tuple(item.get(k) or (None if k in ("width","height") else "")
                 for k in ("row","col","width","height","rarity","category"))


# Separate positive evidence that no paid clue has entered this first-round board.
_ZERO_COUNTERS = (
    ((1010, 607, 1023, 627), ye_screen._reference("eNoBIQDe/wAAAAPgf4f+PvHjzh7w94e8PeHvD3h558/8P+D+A8AAACAqEa8=",20,13)),
    ((1016, 114, 1033, 134), ye_screen._reference("eNpjYGBgYPzD+J/x/4GPDyo+VNjYyMnx87O3Nx8+DBSo/yD/gf0DwwMGEAAAiD8Rvg==",20,17)),
)
_ONE_PURCHASE = ye_screen._reference("eJxjYGBg+MDf8If/wX/2CuYDcgwf2BtsGB/wM0A4DAwAu+kKtg==",20,13)


def round_purchase_count(image):
    box,zero = _ZERO_COUNTERS[0]
    ink = ye_screen._ink(ye_screen._crop(image,box))
    empty,paid = (ye_screen._similar(ink,ref) for ref in (zero,_ONE_PURCHASE))
    if paid >= .70 and paid-empty > .15:
        return 1
    if empty >= .68 and empty-paid > .15:
        return 0
    return None
def unspent_opening(image):
    return all(ye_screen._similar(ye_screen._ink(ye_screen._crop(image,box)),ref) >= .73
               for box,ref in _ZERO_COUNTERS)


def opening_roster(image, profile, templates, snap=None):
    """Use only a uniform, fully accounted-for board before the first purchase."""
    if not unspent_opening(image):
        return ()
    if snap is None:
        snap = _Board(image,profile,templates,"purchase",0)
    if not snap.valid or _purchased(snap.normal,profile) is not False or _other_banner(image):
        return ()
    items = tuple(snap.read().values())
    if len(items)<2 or any(not all(m.get(k) for k in ("width","height","rarity","category")) for m in items):
        return ()
    if len({m["category"] for m in items})!=1:
        return ()
    _,_,accounted = category_reveal.board_surface(snap.normal,{**profile["board"],"reference":profile["reference"]})
    for m in items:
        r,c=m["row"]-1,m["col"]-1
        accounted[r:r+m["height"],c:c+m["width"]]=True
    return tuple(sorted(_entry(m) for m in items)) if accounted.all() else ()


class BannerBoard:
    """Maintain a bounded pre-effect reference and a short single-source window."""

    def __init__(self, profile, templates):
        self.profile,self.templates=profile,templates
        self._clear()

    def _clear(self):
        self.history={}
        self.blocked=set()
        self.seen=set()
        self.window=None
        self.last_at=self.visible_at=self.overlay_at=float("-inf")
        self.overlay_count=0
        self.first_roster = None
        self.turn_entry = None
        self.last_turn=0
        self.has_hero=False

    def observe(self, image, reading, phase, at):
        reading["delta_items"]=()
        reading["delta_fields"]=()
        if at < self.last_at or at-self.last_at>3:
            self._clear()
        self.last_at=at
        if image is None:
            if at-self.visible_at>=.5:
                self.window=None
            if at-self.visible_at>=1:
                self._clear()
            return
        self.visible_at=at
        turn=reading.get("round")
        if turn and self.last_turn and turn<self.last_turn:
            self._clear()
        self.last_at=self.visible_at=at
        self.has_hero |= bool(reading.get("owner_confirmed"))
        if phase not in _PLAY or turn not in (1,2,3):
            if phase in ("final","rush","settlement") or turn==4:
                self._clear()
            elif _transition(image):
                self.window=None
                self.overlay_count=self.overlay_count+1 if 0<at-self.overlay_at<1 else 1
                self.overlay_at=at
            elif phase or (self.window and at-self.window["last"]>.5):
                self.window=None
            return
        board=self.profile.get("board") or {}
        if not board.get("enabled",True) or not board.get("grid") or not board.get("region"):
            return
        hero=self.has_hero
        last=self.last_turn
        self.last_turn=turn
        own=bool(reading.get("activation"))
        if own:
            self.has_hero=hero=True
        if turn!=last:
            self.turn_entry = (turn,at) if (turn in (2,3) and last==turn-1 and phase=="purchase") else None
        if phase!="purchase":
            self.turn_entry=None
        if self.window and (self.window["turn"]!=turn or phase!="purchase"):
            self.window=None
        history=self.history.setdefault(turn,deque(maxlen=3))
        previous=self.history.get(turn-1,())
        # An auctioned clue can reveal its result at the very end of the
        # previous round. A still-open auction cannot serve as a skill baseline.
        auction_refs=tuple(previous)[-2:]
        if (len(auction_refs)!=2 or not auction_refs[0].receipts or
                auction_refs[0].receipts!=auction_refs[1].receipts or at-auction_refs[-1].at>=4):
            auction_refs=()
        witness=hero and last==turn-1 and phase=="purchase" and bool(auction_refs)
        first_overlay=(turn==1 and self.overlay_count>=2 and at-self.overlay_at<2.5)
        in_window=self.window is not None
        # An empty first-round board can precede the skill animation. Keep its
        # two unspent baselines even when both the banner and overlay were missed.
        opening_refs = (turn==1 and hero and phase=="purchase" and turn not in self.seen
                        and turn not in self.blocked and len(history)>=2 and not in_window
                        and unspent_opening(image) and all(s.phase=="purchase" and s.unspent and not s.read()
                                                          for s in tuple(history)[-2:]))
        # Even if the previous auction was unresolved, two snapshots already
        # inside this purchase round can witness a *subsequent* skill reveal.
        # Require the round boundary and its own zero counter on both sides.
        refs=tuple(history)[-2:]
        local_opening=(hero and self.turn_entry and self.turn_entry[0]==turn and
                       at-self.turn_entry[1]<=3 and phase=="purchase" and turn not in self.blocked
                       and turn not in self.seen and len(refs)==2 and
                       all(s.phase=="purchase" and s.unspent for s in refs) and
                       0<refs[1].at-refs[0].at<=.9 and at-refs[1].at<=.9 and round_purchase_count(image)==0)
        if phase=="purchase" and (own or witness or (hero and first_overlay) or in_window or opening_refs or local_opening):
            if turn in self.blocked or (not in_window and turn in self.seen):
                return
            snap=_Board(image,self.profile,self.templates,phase,at)
            if _purchased(snap.normal,self.profile) is not False or reading.get("other_activation") or _other_banner(image):
                self.blocked.add(turn)
                self.window=None
                return
            if not snap.valid:
                return
            if opening_refs and not (own or first_overlay or snap.read()):
                snap.unspent = True
                snap.receipts = ()
                history.append(snap)
                return
            if not in_window:
                # A same-round pre-effect pair is later than the auction and
                # already includes anything the last auction card revealed.
                refs=tuple(history)[-2:]
                if not refs:
                    refs=auction_refs
                # Direct icons may seed only the first round with no earlier
                # observations. Otherwise compare the actual pair.
                bootstrap=turn==1 and (own or first_overlay) and not refs
                self.window=dict(turn=turn,refs=refs,started=at,last=at,prior={},prior_at=None,
                                 bootstrap=bootstrap,opening=first_overlay,
                                 source="banner" if own else "opening_delta" if opening_refs else
                                        "round_opening_delta" if local_opening else "transition")
                if self.window["source"]!="round_opening_delta":
                    self.seen.add(turn)
            win=self.window
            if own:
                win.update(last=at,source="banner")
                self.seen.add(turn)
            if win["source"]=="round_opening_delta" and (round_purchase_count(image)!=0 or
                    (win["prior_at"] is not None and at-win["prior_at"]>.9)):
                self.window=None
                return
            expired=(at-self.turn_entry[1]>3.5 if win["source"]=="round_opening_delta" and self.turn_entry
                     else at-win["last"]>1.25)
            if at-win["started"]>3.5 or expired:
                self.window=None
                return
            if not win["refs"] and not win["bootstrap"]:
                pending=win.setdefault("first_frames",[])
                pending.append(snap)
                if len(pending)==2:
                    win["refs"]=tuple(pending)
                return
            self._compare(snap,reading,win)
            if reading["delta_items"]:
                self.seen.add(turn)
            if turn==1 and win["refs"] and not own and not reading["delta_items"]:
                self._opening(image,snap,reading,at)
            return
        if (turn==1 and hero and phase=="purchase" and turn not in self.seen and turn not in self.blocked
                and not reading.get("other_activation") and (not history or history[-1].phase=="purchase")):
            if self._opening(image,None,reading,at):
                self.seen.add(turn)
                return
        # An unrelated banner or a purchased card preceding one's own effect in
        # the same purchase phase makes future attribution ambiguous.
        if phase=="purchase" and turn not in self.seen and (reading.get("other_activation") or _other_banner(image)):
            self.blocked.add(turn)
        if history and at-history[-1].at<.4:
            return
        snap=_Board(image,self.profile,self.templates,phase,at)
        if snap.valid:
            snap.unspent = phase=="purchase" and (unspent_opening(image) if turn==1 else round_purchase_count(image)==0)
            snap.receipts = _auction_receipts(snap.normal,self.profile) if phase=="auction" else ()
            if phase=="purchase" and turn not in self.seen and _purchased(snap.normal,self.profile) is True:
                self.blocked.add(turn)
            history.append(snap)

    def _opening(self,image,snap,reading,at):
        # A populated first purchase frame can precede the personal banner.
        # Independently recover a uniform, fully accounted-for unspent board
        # without labelling unchanged items as a measured before/after delta.
        roster=opening_roster(image,self.profile,self.templates,snap)
        previous=self.first_roster
        self.first_roster=at,roster
        if roster and previous and 0 < at-previous[0] <= 1 and roster==previous[1]:
            reading.update(delta_items=roster,delta_fields=(("outline","rarity","category"),)*len(roster),
                           delta_round=1,delta_source="opening_board",delta_before=None,delta_after=at)
            return True
        return False

    def _compare(self, snap, reading, win):
        items=snap.read()
        current={}
        names={item["category"] for item in items.values() if item.get("category") and item.get("rarity")}
        for pos,item in items.items():
            # The extended 1P banner physically covers the board's upper left.
            if reading.get("activation") and pos[0]==1 and pos[1]<=2:
                continue
            refs=win["refs"]
            if len(refs)==2:
                area=_areas(item)
                movement=np.max(np.abs(refs[0].pixels[area]-refs[1].pixels[area]),axis=2)>32
                # An earlier auction reveal still animating at this exact
                # location must not become a second, newly attributed reveal.
                if movement.mean()>.12:
                    continue
            fields=set.intersection(*(_changes(ref,snap,item) for ref in refs)) if refs else set()
            if not fields and win["bootstrap"] and item.get("width") and item.get("rarity"):
                if item.get("category") and len(names)==1:
                    fields={"outline","rarity","category"}
                elif win["opening"] and not item.get("category"):
                    fields={"outline","rarity"}
            if fields:
                current[pos]=(_entry(item),tuple(sorted(fields)))
        at=win["prior_at"]
        stable=[value for p,value in sorted(current.items()) if win["prior"].get(p)==value and
                at is not None and 0<snap.at-at<=.9]
        win.update(prior=current,prior_at=snap.at)
        if stable:
            reading.update(delta_items=tuple(v[0] for v in stable),delta_fields=tuple(v[1] for v in stable),
                           delta_round=win["turn"],delta_source=win["source"],
                           delta_before=win["refs"][-1].at if win["refs"] else None,delta_after=snap.at)
