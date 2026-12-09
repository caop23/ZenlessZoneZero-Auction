"""Recover a missed round boundary using the previous receipt and the visible investment counter."""

import numpy as np

from . import vision, ye_delta


def _investment(image):
    # Match the actual digit shapes, including the leading digits. Comparing the
    # wallet instead would miss an auction charge until the settlement.
    rgb = np.asarray(ye_delta._hud(image,(926,113,1120,137),(194,24)),dtype=np.int16)
    r,g,b = rgb.transpose(2,0,1)
    coin_columns = np.flatnonzero(((b-r>35)&(g-r>12)&(b>115)).sum(axis=0)>=2)
    if len(coin_columns)<6:
        return None
    ink = (rgb.min(axis=2)>170) & (np.ptp(rgb,axis=2)<40)
    ink[:,:coin_columns[-1]+1] = False
    if not 45 <= ink.sum() <= 900:
        return None
    return ink


def _same_investment(first, second):
    if first is None or second is None:
        return False
    # Compare each glyph separately. A changed leading digit must not get
    # diluted by a long tail of unchanged zeroes.
    columns = np.logical_or(first,second).any(axis=0)
    runs = np.flatnonzero(np.diff(np.r_[False,columns,False])).reshape(-1,2)
    return len(runs)>=2 and all(np.count_nonzero(first[:,l:r] ^ second[:,l:r]) <=
        max(1,.07*np.count_nonzero(first[:,l:r] | second[:,l:r])) for l,r in runs)


def _receipt_slots(image, profile, phase):
    x,y,w,h = profile["clues"]["region"]
    rw,rh = profile["reference"]
    crop = image.crop((round(x*image.width/rw),round(y*image.height/rh),
                       round((x+w)*image.width/rw),round((y+h)*image.height/rh)))
    panel = crop.resize(vision.STAGE_CARD_SIZE)
    if phase == "purchase" and vision.has_bid_card(panel):
        return []
    stride = vision.STAGE_CARD_STRIDE
    return [i for i in range(1 if phase=="public" else 3) if vision.stage_card_confirmed(
        panel.crop((0,i*stride,446,i*stride+143)),phase)]


def _safe_receipt(image, profile, phase, text):
    if len(_receipt_slots(image,profile,phase))!=1:
        return False
    if text:
        clues = vision.parse_stage_text(text,profile["clues"].get("match_terms"))
    else:
        clues = vision.scan_stage_cards(image,vision.normalize(image,profile),profile)["clues"]
    # A numeric answer has no spatial effect. An identity reveal displays artwork;
    # it cannot produce the new, plain class symbols required below.
    return bool(clues and all(c.get("revealed")==["identity"] or
                              (not c.get("revealed") and vision.body_fact(c)) for c in clues))


class RoundBridge:
    def __init__(self, profile, templates):
        self.profile,self.templates = profile,templates
        self.reference = self.window = None
        self.unawarded = None
        self.turn = 0
        self.closed = set()
        self.last_at = self.receipt_at = float("-inf")

    def observe(self, image, reading, phase, at):
        turn = reading.get("round")
        if (at<self.last_at or phase in ("rush","final","settlement") or
                (turn and self.turn and turn<self.turn)):
            self.__init__(self.profile,self.templates)
        self.last_at = at
        if image is None or turn not in (1,2,3) or not self.profile.get("clues",{}).get("enabled",True):
            return
        if not self.profile.get("board",{}).get("region") or not self.profile.get("clues",{}).get("region"):
            return
        if turn!=self.turn:
            self.window = None
            self.turn = turn
        if phase in ("public","auction"):
            self.closed.add(turn)
            # Keep the last received card. Merely viewing an unawarded auction
            # does not invalidate a preceding public numeric card.
            if at-self.receipt_at<.40:
                return
            self.receipt_at = at
            slots = _receipt_slots(image,self.profile,phase)
            self.unawarded = (turn,at,image) if phase=="auction" and not slots else None
            if slots:
                self.reference = (turn,at,image,phase,reading.get("receipt_text",""))
            return
        if phase!="purchase" or turn not in (2,3) or turn in self.closed:
            return
        if reading.get("other_activation") or ye_delta._other_banner(image):
            self.closed.add(turn)
            return
        if not reading.get("activation") and self.window is None:
            return
        if (ye_delta.round_purchase_count(image)!=0 or reading.get("delta_items")
                or _receipt_slots(image,self.profile,"purchase")):
            self.closed.add(turn)
            return
        if self.window is None:
            recent=self.unawarded
            recolor=bool(recent and recent[0]==turn-1 and 0<at-recent[1]<=8 and
                         _same_investment(_investment(recent[2]),_investment(image)))
            # Preserve the existing receipt bridge if the preceding auction
            # photo has no already-identified objects whose grade can change.
            if recolor:
                ref_board=ye_delta._Board(recent[2],self.profile,self.templates,"auction",recent[1])
                current=ye_delta._Board(image,self.profile,self.templates,phase,at)
                recolor=ref_board.valid and current.valid and len(self.recolors(ref_board,current))>=2
            if recolor:
                _,stamp,before=recent
                origin="auction"
            else:
                if not self.reference:
                    return
                rn,stamp,before,origin,text = self.reference
                if rn!=turn-1 or not 0<at-stamp<=65:
                    return
                if not _same_investment(_investment(before),_investment(image)) or not _safe_receipt(
                        before,self.profile,origin,text):
                    self.closed.add(turn)
                    return
            board = ye_delta._Board(before,self.profile,self.templates,origin,stamp)
            if not board.valid:
                self.closed.add(turn)
                return
            self.window = (board,at,None,None,recolor)
        before,start,previous,previous_at,recolor = self.window
        if at-start>2.5:
            self.closed.add(turn)
            return
        after = ye_delta._Board(image,self.profile,self.templates,phase,at)
        if not after.valid:
            self.window=(before,start,None,None,recolor)
            return
        entries=self.recolors(before,after) if recolor else []
        for pos,item in (() if recolor else sorted(after.read().items())):
            if (not all(item.get(k) for k in ("category","rarity","width","height"))
                    or (pos[0]==1 and pos[1]<=2)):
                continue
            fields=ye_delta._changes(before,after,item)
            if {"category","outline","rarity"} <= fields:
                entries.append(ye_delta._entry(item))
        self.window=(before,start,entries,at,recolor)
        if (len(entries)>=2 and len({m[-1] for m in entries})==1 and entries==previous
                and previous_at is not None and 0<at-previous_at<=1):
            reading.update(delta_round=turn,delta_items=tuple(entries),
                           delta_fields=(("rarity",) if recolor else ("outline","rarity","category"),)*len(entries),
                           delta_before=before.at,delta_after=at,delta_source="quality_banner" if recolor else "receipt_banner")
            self.closed.add(turn)

    @staticmethod
    def recolors(before,after):
        entries=[]
        for pos,item in sorted(after.read().items()):
            prior=before.read().get(pos,{})
            if pos[0]==1 and pos[1]<=2 or not item.get("rarity") or prior.get("rarity"):
                continue
            if not all(item.get(k) and item[k]==prior.get(k) for k in ("width","height","category")):
                continue
            if ye_delta._changes(before,after,item)=={"rarity"}:
                entries.append(ye_delta._entry(item))
        return entries
