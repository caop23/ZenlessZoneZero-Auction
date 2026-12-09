"""Retain the visible game frames around acquisitions and round-start reveals."""

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from threading import BoundedSemaphore, Lock

import numpy as np
from PIL import Image

from . import live_board, purchase_buffer, vision, ye_delta, ye_screen


CLUE_PHASES = {"purchase", "public", "auction", "rush"}
MAX_EVENTS = 32
MAX_PICTURES = MAX_EVENTS * 16
JPEG_BUDGET = 24 * 1024 * 1024
RESERVE_PER_PICTURE = 24 * 1024


@dataclass
class Shot:
    time: float
    phase: str
    turn: int | None
    board: bool
    identifier: str
    jpeg: bytes
    size: tuple
    empty_opening: bool = False
    stable_opening: bool = False
    opening_items: bool = False


def empty_opening_grid(thumb):
    if thumb is None:
        return False
    # Every unrevealed tile has the same dark textured face and recessed edges.
    face=np.median(thumb,axis=(0,2),keepdims=True)
    light=face[0,:,0].max(axis=2)
    center=light[3:9,3:9].mean()
    rim=np.concatenate((light[:,0],light[:,-1],light[0],light[-1])).mean()
    return bool(12<center<83 and center-rim>=3 and
                live_board._same(thumb,np.broadcast_to(face,thumb.shape)))


def encode(image):
    # Retain the native client resolution for normal captures, including card
    # text, round HUD and board. JPEG bounds the RAM used by the rolling window.
    out = BytesIO()
    image.save(out, "JPEG", quality=87)
    return out.getvalue()


def fit_budget(raw, size, limit):
    if len(raw)<=limit:
        return raw,size
    with Image.open(BytesIO(raw)) as im:
        im.load()
        while len(raw)>limit:
            scale=min(.85,.96*(limit/len(raw))**.5)
            im=im.resize((max(1,int(im.width*scale)),max(1,int(im.height*scale))),Image.Resampling.LANCZOS)
            raw=encode(im)
        return raw,im.size


class Windows:
    def __init__(self):
        self.recent = deque(maxlen=32)
        self.last_board = None
        self.purchase_first = self.purchase_last = None
        self.purchase_events = {}
        self.last_count = None
        self.turn = None
        self.last_final = None
        self.ended = False
        self.dismissed_end = False
        self.skill = {}
        self.unassigned_skill = None
        self.events = []
        self.images = {}
        self.sizes = {}
        self.bytes = 0
        self.pending = {}
        self.skipped = 0
        self.last_skip = None
        self.skip_lock = Lock()
        self.version = 0
        self.lock = Lock()

    def snapshot(self, known_version):
        with self.lock:
            with self.skip_lock:
                skipped,last_skip=self.skipped,self.last_skip
            version=(self.version,skipped)
            if known_version == version or not (self.events or skipped):
                return None
            events=deepcopy(self.events)
            # These photos are evidence for review. An intervening acquisition
            # can make a board difference ambiguous even with both sides on disk.
            for e in events:
                for photo in e["samples"]:
                    left,right=sorted((photo["time"],e["time"]))
                    between=[other["id"] for other in events if other["id"]!=e["id"]
                             and left<other["time"]<=right]
                    if between:
                        photo["overlaps"]=between
            return version, {"version":1,"events":events,"images":dict(self.images),
                             "jpegBytes":self.bytes,"skippedSamples":skipped,"lastSkip":last_skip}

    def missed(self,at,reason):
        with self.skip_lock:
            self.skipped+=1
            self.last_skip={"time":round(at,3),"reason":reason}

    def retain(self, event, shot, role):
        if any(s["time"] == shot.time and s["role"] == role for s in event["samples"]):
            return
        if shot.identifier not in self.images:
            # Reserve a small review image for every remaining slot before
            # spending the available space on native-resolution pictures.
            available=JPEG_BUDGET-self.bytes
            reserve=(MAX_PICTURES-len(self.images)-1)*RESERVE_PER_PICTURE
            limit=min(available-reserve,max(RESERVE_PER_PICTURE,available//32))
            raw,size=fit_budget(shot.jpeg,shot.size,limit)
            self.bytes+=len(raw)
            self.sizes[shot.identifier]=size
            self.images[shot.identifier] = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
        width,height=self.sizes[shot.identifier]
        event["samples"].append({"role":role,"time":shot.time,"phase":shot.phase,
                                 "round":shot.turn,"boardVisible":shot.board,"imageId":shot.identifier,
                                 "stableEmptyOpening":shot.stable_opening,"openingShowsItems":shot.opening_items,
                                 "width":width,"height":height,"sourceWidth":shot.size[0],"sourceHeight":shot.size[1]})
        self.coverage(event)
        self.version += 1

    @staticmethod
    def coverage(event):
        opening=event["kind"]=="ye_skill" and event["round"]==1
        for s in event["samples"]:
            if opening and s["role"]=="before":
                s["baselineUsable"]=s["boardVisible"] and s["stableEmptyOpening"]
            else:
                s.pop("baselineUsable",None)
        missing = [side for side in ("before","after") if not any(
            s["role"]==side and s["boardVisible"] and s.get("baselineUsable",True) and
            abs(s["time"]-event["time"])<=7 for s in event["samples"])]
        event.update(missing=missing,status="partial" if missing else "complete")
        if opening and "before" in missing:
            seen=any(s["role"]=="before" and s["openingShowsItems"] for s in event["samples"])
            event["beforeReason"]=("技能提示出现前，棋盘已显示物品，缺少发动前底图。" if seen else
                                   "未采到连续稳定的开局空盘，无法确认技能发动前的棋盘。")
        else:
            event.pop("beforeReason",None)

    def start(self,kind,shot,source,slot=None,confirmed=False,baseline=None):
        # At most three role windows and twelve acquired cards are possible with
        # three slots per turn. Leave headroom for unconfirmed transitions.
        if len(self.events) >= MAX_EVENTS:
            return None
        event = {"id":f"{kind}-{len(self.events)+1}","kind":kind,"phase":shot.phase,
                 "round":shot.turn or self.turn,"slot":slot,"time":shot.time,"source":source,
                 "confirmed":confirmed,"samples":[]}
        self.events.append(event)
        before=[s for s in self.recent if s.time<shot.time and shot.time-s.time<=5.5]
        visible=[s for s in before if s.board]
        group=visible or before
        chosen=[]
        if baseline and 0<shot.time-baseline.time<=30:
            chosen.append(baseline)
        if kind=="ye_skill" and shot.turn in (None,1):
            clean=[s for s in before if s.stable_opening]
            if clean:
                chosen.append(clean[-1])
        if group:
            chosen.extend([min(group,key=lambda s:abs(s.time-(shot.time-1))),group[-1]])
        for s in sorted(chosen,key=lambda s:s.time):
            self.retain(event,s,"before")
        self.retain(event,shot,"trigger")
        self.pending[event["id"]] = event
        return event

    def finish_purchase(self,source="purchase_exit"):
        if self.purchase_last and not self.purchase_events:
            # A rapid Continue can hide both the green check and the purchase
            # counter. Preserve the last offer and both sides without claiming a sale.
            self.start("purchase",self.purchase_last,source,baseline=self.purchase_first)
        self.purchase_first = self.purchase_last = self.last_count = None
        self.purchase_events = {}

    def confirm_banner(self,event,shot):
        # Rebase roles onto the witnessed activation. A capture following
        # the guessed round boundary can precede the actual banner.
        candidates=[s for s in event["samples"] if s["time"]<shot.time]
        event["samples"]=[]
        event.update(confirmed=True,source="own_banner",time=shot.time,phase=shot.phase)
        if candidates:
            event["samples"].append({**candidates[0],"role":"before"})
        clean=[s for s in self.recent if s.time<shot.time and s.stable_opening]
        if clean and event["round"] in (None,1):
            self.retain(event,clean[-1],"before")
        before=[s for s in self.recent if s.time<shot.time and s.board]
        if before:
            self.retain(event,before[-1],"before")
        self.retain(event,shot,"trigger")
        self.pending[event["id"]]=event

    def observe(self,shot,slots=(),count=None,banner=False,own_ye=False):
        with self.lock:
            if self.ended:
                return
            if self.dismissed_end:
                if shot.phase in ("settlement","final"):
                    return
                if shot.phase in CLUE_PHASES:
                    self.dismissed_end=False
            final_pair=(shot.phase=="final" and self.last_final is not None and 0<shot.time-self.last_final<=1.6)
            self.last_final=shot.time if shot.phase=="final" else None
            if self.purchase_last and (shot.phase in {"public","auction","rush","final","settlement"} or
                                       shot.turn and self.turn and shot.turn != self.turn):
                self.finish_purchase()
            if shot.phase=="settlement" or final_pair:
                self.ended=True
                self.pending.clear()
                return
            previous_board = self.last_board
            if shot.empty_opening and self.recent:
                last=self.recent[-1]
                shot.stable_opening=last.empty_opening and 0<shot.time-last.time<=.65
            if shot.turn:
                self.turn = shot.turn
            # A skill banner or a new, visible purchase stage may precede a
            # legible round number. Keep the shutter open without assigning
            # it to the last round. Link only a close, uninterrupted reading.
            if self.unassigned_skill and (shot.time-self.unassigned_skill["time"]>5 or
                                           shot.phase in {"public","auction","rush","final"}):
                self.unassigned_skill=None
            if shot.turn is None and (banner or (shot.phase=="purchase" and self.purchase_first is None)):
                if self.unassigned_skill is None:
                    event=self.start("ye_skill",shot,"own_banner" if banner else "round_start_unverified",
                                     confirmed=banner,baseline=previous_board)
                    if event:
                        event["round"]=None
                        self.coverage(event)
                        self.unassigned_skill=event
                elif banner and not self.unassigned_skill["confirmed"]:
                    self.confirm_banner(self.unassigned_skill,shot)
            if self.unassigned_skill and shot.turn in (1,2,3) and shot.turn not in self.skill:
                self.unassigned_skill["round"]=shot.turn
                self.coverage(self.unassigned_skill)
                self.skill[shot.turn]=self.unassigned_skill
                self.unassigned_skill=None
                self.version+=1
            if shot.turn in (1,2,3) and (banner or shot.phase=="purchase"):
                event=self.skill.get(shot.turn)
                if event is None:
                    self.skill[shot.turn] = self.start("ye_skill",shot,"own_banner" if banner else
                        "ye_round_start" if own_ye else "round_start_unverified",confirmed=banner,
                        baseline=previous_board)
                elif banner and not event["confirmed"]:
                    self.confirm_banner(event,shot)
                elif own_ye and event["source"]=="round_start_unverified":
                    event["source"]="ye_round_start"
                    self.version+=1
            if shot.phase=="purchase":
                if self.purchase_first is None:
                    self.purchase_first=shot
                for slot in slots:
                    if slot not in self.purchase_events:
                        event=self.purchase_events.pop(None,None)
                        if event and shot.time-event["time"]>1.5:
                            event=None
                        if event is None:
                            event=self.start("purchase",shot,"purchase_receipt",slot,True,self.purchase_first)
                        else:
                            event.update(slot=slot,source="purchase_receipt",confirmed=True)
                            self.retain(event,shot,"trigger")
                        self.purchase_events[slot]=event
                if count==1 and self.last_count==0 and not slots and not self.purchase_events:
                    self.purchase_events[None]=self.start("purchase",shot,"purchase_counter",confirmed=True,
                                                         baseline=self.purchase_first)
                if count is not None:
                    self.last_count=count
                self.purchase_last=shot
            # Preserve early and settled results independently of an OCR job.
            for key,event in list(self.pending.items()):
                gap=shot.time-event["time"]
                after=[s for s in event["samples"] if s["role"]=="after" and s["time"]>event["time"]]
                ready=(.15,.75,1.8)
                if (len(after)<len(ready) and gap>=ready[len(after)] and
                        (shot.board or not after or gap>=3) and shot.phase!="settlement"):
                    self.retain(event,shot,"after")
                    after.append(event["samples"][-1])
                if (len(after)>=len(ready) and any(s["boardVisible"] for s in after)) or gap>=7:
                    if not any(s["boardVisible"] for s in after) and shot.board and shot.phase!="settlement":
                        self.retain(event,shot,"after")
                    del self.pending[key]
                elif len(after)>=len(ready) and shot.board and shot.phase!="settlement":
                    self.retain(event,shot,"after")
                    del self.pending[key]
            if shot.board:
                self.last_board=shot
            self.recent.append(shot)

    def finish(self):
        with self.lock:
            self.finish_purchase("purchase_cutoff")
            self.pending.clear()

    def resume(self):
        with self.lock:
            self.ended=False
            self.dismissed_end=True
            self.last_final=None


class Recorder:
    """An independent, bounded JPEG worker. It never calls OCR or the solver."""
    def __init__(self,match,started,profile):
        self.match,self.started,self.profile=match,started,profile
        self.windows=Windows()
        self.executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix="event-pictures")
        self.space=BoundedSemaphore(5)
        self.gate=Lock()
        self.closed=False
        self.version=0

    def submit(self,match,at,image,small,card,settled,confirmed_hero):
        if self.match!=match or image is None or self.windows.ended:
            return
        with self.gate:
            if not self.closed:
                if self.space.acquire(blocking=False):
                    self.executor.submit(self._process,at,image,small,card,settled,confirmed_hero)
                else:
                    self.windows.missed(at-self.started,"编码队列已满")

    def _process(self,at,image,small,card,settled,confirmed_hero):
        try:
            phase="settlement" if settled else card.phase if card else vision.pictured_phase(vision.phase_crop(small))
            if card is None and phase=="purchase":
                card=purchase_buffer.sample(small,at,self.profile,image)
            if phase=="purchase" and (card is None or vision.has_bid_card(card.panel)):
                phase="transition"
            turn=ye_screen.round_of(small)
            banner=turn!=4 and ye_screen._own_activation(small)
            slots=[]
            if card and phase=="purchase":
                slots=[n+1 for n in range(3) if vision.stage_card_confirmed(card.card(n),phase)]
            thumb=live_board._thumbnail(small,self.profile) if phase in CLUE_PHASES or phase=="transition" or banner else None
            opening=phase=="purchase" and turn in (None,1) and thumb is not None and not banner
            empty=opening and empty_opening_grid(thumb)
            colored=opening and bool((np.ptp(thumb[:,2:10,:,2:10],axis=4)>40).mean(axis=(1,3)).max()>.35)
            raw=encode(image)
            shot=Shot(round(max(0,at-self.started),3),phase,turn,thumb is not None,sha256(raw).hexdigest(),raw,
                      image.size,empty_opening=empty,opening_items=colored)
            self.windows.observe(shot,slots,ye_delta.round_purchase_count(small) if phase=="purchase" else None,
                                 banner,confirmed_hero)
        except Exception as error:
            self.windows.missed(at-self.started,str(error))
        finally:
            self.space.release()

    def drain(self):
        with self.gate:
            if not self.closed:
                barrier=self.executor.submit(self.windows.finish)
            else:
                return
        barrier.result()

    def sync(self,replay):
        changed=self.windows.snapshot(self.version)
        if changed is None:
            return False
        self.version,replay["eventEvidence"]=changed
        return True

    def close(self):
        with self.gate:
            self.closed=True
        self.executor.shutdown(wait=True)
        self.windows.finish()
