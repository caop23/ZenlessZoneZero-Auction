"""Feed the surviving captures to the live matchers, without inventing inter-frame observations."""

from collections import Counter
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from PIL import Image

from . import board_image, live, live_board, purchase_buffer, purchase_delta, solver, vision, ye_bridge, ye_capture, ye_delta, ye_screen


def saved_purchase(frame, profile, templates, catalog):
    """Re-read the four saved board crops; the slot and phase evidence belongs to the receipt."""
    evidence = frame["purchaseEvidence"]
    change = evidence.get("boardChange", {})
    samples = evidence["boardFrames"]
    clues = [c for c in frame["clues"] if c.get("source",{}).get("phase")=="purchase"
             and c["source"].get("card")==evidence.get("slot") and c.get("revealed")
             and (c.get("reveal_count") or purchase_delta.named_outline(c))]
    if len(clues)!=1 or change.get("status")!="bound":
        return {"status":"uncertain","reason":"缺少已确认的单张购卡及其归属"}
    if ([s.get("side") for s in samples] != ["before","before","after","after"]
            or not evidence.get("receipt")):
        return {"status":"uncertain","reason":"缺少购卡收据或前后二对棋盘图"}
    stamps = [s["time"] for s in samples]
    if (stamps != change.get("before",[])+change.get("after",[]) or not
            (stamps[0]<stamps[1]<evidence["time"]<=stamps[2]<stamps[3]<=frame["time"])):
        return {"status":"uncertain","reason":"购卡证据时间不符"}
    receipt = vision.decode_image(evidence["receipt"])
    if not vision.stage_card_confirmed(receipt,"purchase"):
        return {"status":"uncertain","reason":"购卡收据未能重读"}
    images = [vision.decode_image(s["image"]) for s in samples]
    if len({im.size for im in images})!=1:
        return {"status":"uncertain","reason":"棋盘裁图尺寸不一致"}
    rows,cols = profile["board"]["grid"]
    size = images[0].size
    crop_profile = {"reference":list(size),"board":{"grid":[rows,cols],"region":[0,0,*size]}}
    fields, thumbs = [], []
    for im in images:
        raw = board_image.read_board(im,crop_profile,templates,"purchase",catalog)["marks"]
        marks = [live_board._attributes(m,templates) for m in raw]
        fields.append({(m["row"],m["col"]):m for m in marks if m})
        thumb = np.asarray(im.resize((cols*12,rows*12),Image.Resampling.BILINEAR),dtype=np.int16)
        thumbs.append(thumb.reshape(rows,12,cols,12,3))
    if not all(live_board._has_slot_grid(t) for t in thumbs):
        return {"status":"uncertain","reason":"裁图中棋盘底格不足以独立核验"}
    def differences(a,b):
        return (np.abs(a[:,1:-1,:,1:-1]-b[:,1:-1,:,1:-1]).max(axis=4)>30).mean(axis=(1,3))
    changes = np.minimum.reduce([differences(a,b) for a in thumbs[:2] for b in thumbs[2:]])>=.10
    if not changes.any() or (differences(*thumbs[:2])[changes]>=.12).any():
        return {"status":"uncertain","reason":"购买前后未检出稳定变化"}
    old = {p:v for p,v in fields[1].items() if fields[0].get(p)==v}
    new = [v for p,v in fields[3].items() if fields[2].get(p)==v]
    layout = {**crop_profile["board"], "reference":list(size)}
    recessed = (purchase_delta.previously_recessed(images[:2],layout)
                if purchase_delta.named_outline(clues[0]) or purchase_delta.partial_sample(clues[0]) else ())
    return purchase_delta.compare(old,new,changes,clues[0],recessed=recessed)


class TransitionReplay:
    def __init__(self, profile, templates, replay):
        self.game = live.LiveRound({"profile":profile,"templates":templates,"replay":replay}, {})
        self.game.replay = replay
        self.reader = ye_screen.ScreenReader(profile)
        self.signals = ye_capture.SkillSignals()
        self.board = ye_delta.BannerBoard(profile, self.game.templates)
        self.bridge = ye_bridge.RoundBridge(profile, self.game.templates)
        self.cards = purchase_buffer.PurchaseBuffer()
        self.last_capture = -1
        self.images = set()
        self.events = []
        self.counts = Counter()
        self.offer_keys = set()
        self.skill_rounds = set()
        self.recovered = {}

    def restore_snapshot(self, frame):
        """Carry confirmed triggers into following commits, including the saved settlement."""
        snap = frame.get("yeSkill")
        if not snap or not self.recovered:
            return
        rows = []
        for row in snap.get("rounds",()):
            evidence = self.recovered.get(row["skillRound"])
            if (evidence and evidence.get("time",0)<=frame["time"] and
                    (not row.get("category") or row.get("category")==evidence["category"])):
                merged = {**row,**evidence}
                if row.get("board_status")=="complete":
                    merged.update(board_status="complete",possible_count=row.get("possible_count"))
                rows.append(merged)
            else:
                rows.append(row)
        frame["yeSkill"] = {**snap,"rounds":rows}

    def observe(self, frame, picture):
        self.restore_snapshot(frame)
        at = frame["time"]
        acquired = frame.get("purchaseEvidence", {})
        saved_change = acquired.get("boardChange",{})
        if acquired.get("boardFrames"):
            review = saved_purchase(frame,self.game.profile,self.game.templates,self.game.replay["catalog"])
            if review.get("status")=="bound":
                confirmed = set(map(tuple,review["targets"])) == set(map(tuple,saved_change.get("targets",())))
                self.counts["四帧独立复核吻合" if confirmed else "四帧独立复核目标冲突"] += 1
            else:
                self.counts["四帧未复核："+review["reason"]] += 1
        image_at = (saved_change.get("after") or [acquired.get("textTime",at)])[-1] if (
            saved_change.get("status")=="bound") else acquired.get("textTime",at)
        stamp = frame.get("evidenceTime",image_at)
        for clue in frame["clues"]:
            if clue.get("enabled", True) and clue.get("source",{}).get("character")=="叶瞬光" and (
                    clue.get("targets") or "possible_anchors" in clue):
                self.skill_rounds.add(clue["source"].get("skillRound"))
            if clue.get("source",{}).get("phase") == "purchase" and clue.get("revealed"):
                key = (frame.get("yeSkill",{}).get("currentRound"),clue["source"].get("card"),
                       clue.get("text") or clue.get("raw"))
                self.offer_keys.add(key)
        if picture is None:
            return
        digest = sha256(frame["image"].encode()).digest()
        if stamp <= self.last_capture or digest in self.images:
            return
        self.images.add(digest)
        self.last_capture = stamp
        self.counts["distinct_captures"] += 1
        snap = frame.get("yeSkill",{})
        known_role = self.game.ye.active or snap.get("active") is True
        if known_role:
            self.game.ye.activate("hud")
        phase = vision.pictured_phase(vision.phase_crop(picture))
        reading = self.reader.observe(picture, known_game_phase=phase, read_notice=False,
                                      confirmed_hero=known_role)
        reading["owner_confirmed"] = known_role
        self.board.observe(picture, reading, phase, stamp)
        if phase==frame["phase"] and (not frame.get("ability")):
            reading["receipt_text"] = frame.get("raw","")
        self.bridge.observe(picture,reading,phase,stamp)
        signal = self.signals.observe(reading, stamp) or {}
        if signal.get("hero"):
            self.game.ye.activate("hud")
        turn = signal.get("round") or snap.get("currentRound")
        if turn:
            self.game.ye.observe_round(turn)
        if self.game.ye.active:
            for row in snap.get("rounds",()):
                n,category = row["skillRound"],row.get("category")
                if (category and n<=self.game.ye.current and not self.game.ye.rounds[n-1]["category"]
                        and all(r["category"]!=category for r in self.game.ye.rounds)):
                    self.game.ye.confirm(n,category,"record",row.get("time"))
        if signal.get("delta_items"):
            n = signal["delta_round"]
            marks,existing = solver.load_state(self.game.replay["frames"],len(self.game.replay["frames"])-1)
            self.game.known_board = {p:dict(m) for p,m in marks.items()}
            association = {"method":signal["delta_source"], "beforeTime":signal.get("delta_before"),
                           "afterTime":signal["delta_after"],
                           "anchors":[{"row":i[0],"col":i[1],"fields":list(fields)} for i,fields in
                                      zip(signal["delta_items"],signal["delta_fields"])]}
            if self.game.ye.record_delta(n,signal["delta_items"],association):
                self.game.ye.refresh(marks,self.game.replay["catalog"],self.game.replay.get("complete") is True,at)
                if self.game.apply_deltas(frame,len(self.game.replay["frames"])-1,at):
                    new = frame["clues"][-1]
                    duplicate = next((c for c in existing if c.get("same_category") and
                                      c.get("source",{}).get("skillRound")==n and
                                      set(map(tuple,new["targets"]))<=set(map(tuple,c.get("targets",()))) and
                                      set(c.get("where",{}).get("categories",()))<=set(new["where"]["categories"]) and
                                      c.get("where",{}).get("categories")),None)
                    if duplicate:
                        frame["clues"].pop()
                        # Add provenance only at the capture that witnessed it.
                        for clue in frame["clues"]:
                            if clue.get("id") == duplicate.get("id"):
                                clue["source"] = {**clue["source"], "association":association}
                    else:
                        new["id"] = uuid5(NAMESPACE_URL,f"auction-lab/skill/{frame['id']}/{n}").hex
                    self.events.append({"kind":"skill","time":at,"round":n,
                                        "corroborates_existing":bool(duplicate),
                                        "source":signal.get("delta_source"),
                                        "targets":[list(x[:2]) for x in signal["delta_items"]]})
                    row = self.game.ye.rounds[n-1]
                    if n>=2 and row.get("category") and not snap.get("rounds",[{}, {}, {}])[n-1].get("category"):
                        self.recovered[n] = dict(row)
                        self.restore_snapshot(frame)
        self.cards.observe(purchase_buffer.sample(picture,stamp,self.game.profile,all_stages=True))
        for event in self.cards.take(stamp):
            slot, receipt, neighbors = event
            # If the acquisition window is incomplete, no OCR result can bind it.
            # Such an event can never pass the live frame-count gate.
            if sum(f.at < receipt.at for f in neighbors)<2 or not any(f.at>receipt.at for f in neighbors):
                self.counts["购卡前或购卡后缺少连续两帧"] += 1
                continue
            result = purchase_buffer.recover_with_board(event,self.game.profile,self.game.templates,
                                                        self.game.replay["catalog"])
            if not result:
                self.counts["购卡正文未读出"] += 1
                continue
            first,second,source = result
            change = second.get("boardChange")
            if not change or not change.get("targets"):
                self.counts[(change or {}).get("reason","无位置线索")] += 1
                continue
            field = "purchaseEvidence" if receipt.phase == "purchase" else "stageEvidence"
            second = {**second,field:{"phase":receipt.phase,"slot":slot+1,"time":receipt.at,"textTime":source.at,
                                                   "boardChange":change}}
            addition = self.game.observe(first,second,None,at)
            if addition:
                # Keep the archive frame indices and original timestamps stable.
                assert self.game.replay["frames"].pop() is addition
                frame["marks"].extend(addition.get("marks",[]))
                frame["clues"].extend(addition.get("clues",[]))
            if addition and any(c.get("enabled") and c.get("targets") for c in addition["clues"]):
                self.events.append({"kind":receipt.phase,"time":at,"round":change.get("round"),
                                    "slot":slot+1,"targets":change["targets"]})
            else:
                self.counts["绑定未通过候选一致性检查"] += 1

    def report(self):
        return {"new_events":self.events, "purchase_spatial_descriptions":len(self.offer_keys),
                "stored_skill_rounds":sorted(t for t in self.skill_rounds if isinstance(t,int)),
                "counts":dict(self.counts)}
