"""Read visible stage cards from one foreground window and show a local estimate."""

import argparse
import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import numpy as np
from PIL import Image

from . import board_image, capture, category_reveal, category_roster, live_board, opening_capture, settlement_capture, valuation, vision, ye_capture, ye_screen, ye_skill
from .replay_library import ReplayLibrary
from . import event_evidence, live_analysis, purchase_buffer, solver


NUMERIC = {"count", "cells", "average", "value"}
FINAL_MASK = vision.PHASE_MASKS["final"]
RUSH_MASK = vision.PHASE_MASKS["rush"]
title_crop = vision.phase_crop


def final_title(title):
    return vision.pictured_phase(title) == "final"


def card_signature(image, profile, title):
    # Compare text and stamps. Animated backgrounds elsewhere should not trigger OCR.
    rw, rh = profile["reference"]
    x, y, w, h = profile["clues"]["region"]
    sx, sy = image.width / rw, image.height / rh
    panel = image.crop((round(x*sx), round(y*sy), round((x+w)*sx), round((y+h)*sy)))
    panel = panel.resize(vision.STAGE_CARD_SIZE)
    if vision.pictured_phase(title) == "purchase" and vision.has_bid_card(panel):
        return None
    parts = [np.asarray(title.convert("L")) > 120]
    visible = False
    for slot in range(3):
        y = slot * vision.STAGE_CARD_STRIDE
        card = panel.crop((0, y, 446, y + 143))
        marked = vision.stage_card_confirmed(card, "purchase") or vision.stage_card_confirmed(card, "auction")
        parts.append(np.full((12, 12), marked))
        if marked:
            visible = True
        for box, size in [((136, 14, 436, 55), (145, 22)), ((18, 108, 119, 136), (45, 14)),
                          ((138, 73, 160, 97), (16, 16))]:
            tile = card.crop(box).convert("L").resize(size)
            parts.append((np.asarray(tile) > 135) if marked else np.zeros((size[1], size[0]), bool))
    return np.concatenate([part.ravel() for part in parts]) if visible else None


def similar(a, b):
    if a is None or b is None:
        return False
    return np.count_nonzero(a ^ b) <= max(3, .018 * np.count_nonzero(a | b))


def screenshot_uri(image):
    preview = image.copy()
    preview.thumbnail((1600, 900))
    buffer = BytesIO()
    preview.save(buffer, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def clue_key(clue):
    fields = vision.card_terms(clue)
    exhaustive = category_reveal.revealed_category(clue)
    if exhaustive:
        fields.pop("text",None)
        fields["category_reveal"] = exhaustive
    return json.dumps(fields, ensure_ascii=False, sort_keys=True)


class LiveRound:
    def __init__(self, config, samples):
        self.profile = config["profile"]
        self.templates = live_board.category_templates(config["replay"]["catalog"], config.get("templates", {}))
        self.replay = {**config["replay"], "frames": [], "boardEvidenceVersion":2,
                       "title": "实时对局 " + datetime.now().strftime("%H:%M:%S")}
        self.replay.pop("eventEvidence",None)
        self.board_reader = live_board.BoardObservations(self.profile, self.templates, self.replay.get("settings", {}),
                                                        self.replay["catalog"])
        self.known_board = {}
        self.cell_grades = set()
        self.last_board_read = None
        self.mark_checks = live_board.MarkChecks()
        self.ability = opening_capture.AbilityObservation()
        self.ye = ye_skill.YeSkill(enabled=config.get("character") == "ye_shunguang")
        self.outline_review = ye_skill.PostSkillOutlines()
        self.ye_turn = 0
        self.delta_applied = {}
        self.delta_retry = {}
        self.rush_turn = self.rush_reads = self.ended_after = 0
        self.category_reveals = category_reveal.CategoryReveals()
        self.identity_reveals = category_reveal.IdentityReveals()
        self.grade_outlines = category_reveal.GradeOutlines()
        self.opening = True
        self.results = {}
        self.samples = samples
        self.seen = set()
        self.pending = set()
        self.verified_text = set()
        self.applied_purchases = {}
        self.conflicts = set()
        self.latest = None

    def observe_bid_stage(self, phase, turn, final_count):
        if phase == "rush" and turn in (1,2,3,4):
            self.rush_reads = self.rush_reads + 1 if turn == self.rush_turn else 1
            self.rush_turn = turn
        elif phase in ("purchase","public","auction"):
            self.rush_turn = self.rush_reads = self.ended_after = 0
        elif final_count >= 2 and self.rush_reads >= 2:
            self.ended_after = self.rush_turn

    def suggest_board(self, frame, image):
        proposed = board_image.read_board(image, self.profile, self.templates, frame.get("phase", ""),self.board_reader.catalog)
        frame.setdefault("warnings", []).extend(proposed["warnings"])
        if proposed["boardLayout"]:
            frame["boardLayout"] = proposed["boardLayout"]
            frame["boardSuggestions"] = proposed["marks"]
            if "detectedOccupied" in proposed:
                frame["detectedOccupied"] = proposed["detectedOccupied"]


    def delta_rules(self):
        for turn,items in self.ye.changes.items():
            evidence = self.ye.rounds[turn-1].get("evidence",{})
            choices = evidence.get("categories",[])
            signature = (tuple((pos,tuple(sorted(attrs.items()))) for pos,attrs in sorted(items.items())),
                         tuple(choices),tuple(map(tuple,self.ye.rounds[turn-1].get("association",{}).get("possibleOrigins",()))))
            if choices and self.delta_applied.get(turn) != signature:
                yield turn,items,choices,signature

    def apply_deltas(self, frame, index, elapsed):
        applied = False
        for turn,items,categories,signature in self.delta_rules():
            previous, retry = self.delta_retry.get(turn,(None,0.))
            if previous == signature and elapsed < retry:
                continue
            self.delta_retry[turn] = signature,elapsed+1.5
            marks = []
            for (r,c),attrs in items.items():
                previous_mark = self.known_board.get((r,c),{})
                if not previous_mark or any(previous_mark.get(k)!=v for k,v in attrs.items()):
                    marks.append({"row":r,"col":c,**attrs})
            clue = {"id":uuid4().hex,"kind":"reveal","enabled":True,"reviewed":False,
                    "same_category":True,"targets":[list(p) for p in sorted(items)],
                    "where":{"categories":list(categories)},"revealed":["shape","rarity"],
                    "text":f"叶瞬光第{turn}回合新增的{len(items)}处物品属于同一品类",
                    "source":{"phase":"ability","character":"叶瞬光","skillRound":turn}}
            if association := self.ye.rounds[turn-1].get("association"):
                clue["source"]["association"] = association
                clue = solver.with_opening_roster(clue)
                if len(categories)==1 and association.get("rosterCategory")==categories[0]:
                    clue["possible_anchors"] = association["possibleOrigins"]
            old_marks = frame["marks"]
            frame["marks"] = [*old_marks,*marks]
            frame["clues"].append(clue)
            try:
                feasible = live_board.consistent(self.replay,index)
            except ValueError:
                feasible = False
            if not feasible:
                frame["marks"] = old_marks
                frame["clues"].pop()
                continue
            for mark in marks:
                known = self.known_board.setdefault((mark["row"],mark["col"]),{})
                if mark.get("width") and mark.get("height"):
                    known.pop("outline",None)
                known.update(mark)
            self.delta_applied[turn] = signature
            if "possible_anchors" in clue:
                self.ye.accept(clue)
            applied = True
        return applied

    def adopt_marks(self, frame, index, candidates, elapsed):
        # A purchase receipt can already have committed marks at this time. The
        # mark checker temporarily replaces the trial list while testing subsets.
        fixed = list(frame["marks"])
        replay = self.replay
        if fixed:
            replay = {**replay, "frames":[*replay["frames"][:index], {"marks":fixed}, frame]}
            index += 1
        accepted = self.mark_checks.choose(replay,index,candidates,elapsed)
        frame["marks"] = fixed + accepted
        for mark in accepted:
            known = self.known_board.setdefault((mark["row"],mark["col"]),{})
            if mark.get("width") and mark.get("height"):
                known.pop("outline",None)
            known.update(mark)

    def adopt_rule(self, frame, index, rule):
        prior = live_analysis.facts(self.replay,index)
        frame["clues"].append(rule)
        try:
            if live_analysis.facts(self.replay,index) == prior or live_board.consistent(self.replay,index):
                return True
        except ValueError:
            pass
        frame["clues"].pop()
        return False

    def finish_analysis(self, frame, index, category_update, elapsed):
        """Publish the final accepted state; temporary mark and clue trials are private."""
        prior = live_analysis.facts(self.replay,index-1)
        state = live_analysis.facts(self.replay,index)
        if not category_update and state == prior:
            return False
        if not self.replay.get("catalog"):
            return True

        def solve():
            result = valuation.solve_frame(self.replay,index,.85,proof=False,additional_samples=self.samples)
            if (result["estimate"]["status"] == "UNKNOWN"
                    and self.replay.get("settings",{}).get("valuation_prior") == "rich_layout"):
                # An expired packing search says nothing about whether the
                # acquired card is contradictory. Retry the cheaper fit first.
                settings = {**self.replay["settings"], "valuation_prior":"rich_split"}
                result = valuation.solve_frame({**self.replay,"settings":settings},index,.85,
                                               proof=False,additional_samples=self.samples)
                result["estimate"]["layout_timeout"] = True
            return result

        numeric = [c for c in frame["clues"] if c["enabled"] and vision.body_fact(c)]
        result = solve()
        if numeric and result["estimate"].get("value") is None:
            frame["warnings"].append("本次求解未得到有效估价：" + result["estimate"]["status"])
            for clue in numeric:
                clue.update(enabled=False,live_status="待核对")
            accepted = None
            for clue in numeric:
                clue["enabled"] = True
                trial = solve() if len(numeric)>1 else result
                if trial["estimate"].get("value") is None:
                    clue["enabled"] = False
                    if trial["estimate"]["status"] == "INFEASIBLE":
                        self.conflicts.add(clue_key(clue))
                else:
                    accepted = trial
                    clue["live_status"] = "已采用正文" if not clue.get("targets") else "已对应位置"
            # A rejected OCR number may have prevented otherwise sound marks
            # on this very frame. Recheck them against the corrected facts.
            if frame.get("boardLayout") is not None and self.mark_checks.remaining and any(not c["enabled"] for c in numeric):
                retry = self.mark_checks.remaining
                self.mark_checks = live_board.MarkChecks()
                self.adopt_marks(frame,index,retry,elapsed)
                accepted = None
            if not category_update and live_analysis.facts(self.replay,index) == prior:
                return False
            result = accepted or solve()
        self.results[index] = self.latest = result
        return True

    def observe(self, first, second, image, elapsed, board=None, earlier=None):
        if not second.get("phase") or first.get("phase") != second["phase"]:
            return None
        def location(clue):
            src = clue["source"]
            return src["row"] if src.get("phase") == "ability" else src["card"]

        phase = second["phase"]
        def valid_read(clue):
            return (clue.get("enabled", True) and clue.get("parse_status") != "unparsed"
                    and clue["source"].get("phase", phase) == phase)

        verified = {(location(c), clue_key(c)): c for c in first["clues"] if valid_read(c)}
        evidence = second.get("purchaseEvidence") if phase == "purchase" else second.get("stageEvidence")
        evidence = evidence or {}
        board_change = evidence.get("boardChange") if evidence.get("phase",phase) == phase else None
        association_method = phase + "_board"
        clues = []
        for clue in second["clues"]:
            key = clue_key(clue)
            slot = location(clue)
            previous = verified.get((slot,key)) if valid_read(clue) else None
            identity = category_reveal.identity_category(clue)
            grade = category_reveal.outline_grade(clue)
            if (identity or grade) and valid_read(clue) and phase in vision.PHASE_TEXT and (previous or any(
                    receipt.get("card")==slot and receipt.get("matches") and
                    receipt.get("raw")==clue.get("raw") for receipt in second.get("confirmed_cards",()))):
                if identity:
                    self.identity_reveals.register(identity,clue,elapsed,self.known_board)
                else:
                    first_at = (earlier[1] if previous and earlier and first.get("readAt")==earlier[1]
                                and second.get("readAt")==elapsed and not evidence else elapsed)
                    self.grade_outlines.register(grade,clue,first_at)
            if previous:
                first_seen = elapsed
                if (earlier and first.get("readAt") == earlier[1] and second.get("readAt") == elapsed
                        and (category_reveal.revealed_category(clue) or category_reveal.outline_category(clue))
                        and phase in vision.PHASE_TEXT
                        and 0 < elapsed-earlier[1] <= 6):
                    turn = ye_screen.round_of(image)
                    if turn and ye_screen.round_of(earlier[0]) == turn:
                        first_seen = earlier[1]
                self.category_reveals.register(clue, first_seen)
                if first_seen < elapsed and category_reveal.outline_category(clue):
                    self.category_reveals.witness_named_card(clue,board,self.replay["frames"],turn,elapsed)
            transition = (previous and phase in vision.PHASE_TEXT and slot == evidence.get("slot")
                          and board_change and board_change["status"] == "bound"
                          and clue.get("revealed") and clue["kind"] in ("reveal","extreme")
                          and (clue["kind"] != "extreme" or len(board_change["targets"]) == 1))
            receipt_id = (phase,board_change["round"],slot,key) if transition else None
            linked = self.applied_purchases.get(receipt_id)
            if ((key in self.seen and not transition) or
                    (linked is not None and not linked < set(map(tuple, board_change["targets"])))
                    or key in self.conflicts or any(clue_key(other) == key for other in clues)):
                continue
            reread = None
            if (not previous and valid_read(clue) and phase in vision.PHASE_TEXT and image is not None
                    and not any(k[0]==slot for k in verified)
                    and slot not in second.get("conflictingSlots",())):
                for card in second.get("confirmed_cards",()):
                    if ("directCells" in card and card["card"]==slot and card["raw"]==clue.get("raw")):
                        if not evidence:
                            reread = vision.reread_grade_cells(image,self.profile,clue,direct=card["directCells"])
                        elif slot==evidence.get("slot") and evidence.get("phase")==phase:
                            reread = card.get("nativeCheck")
                        break
            independent = bool((previous or reread) and vision.body_fact(clue))
            enabled = bool(independent or transition)
            corroborated = bool(previous and clue["kind"] != "note")
            if not enabled and key in self.pending and not (corroborated and key not in self.verified_text):
                continue
            source = dict(clue["source"])
            if corroborated:
                self.verified_text.add(key)
                source["textEvidence"] = {"readings":[c.get("raw",c.get("text","")) for c in (previous,clue)]}
                if all("readAt" in packet for packet in (first,second)):
                    source["textEvidence"]["times"] = [round(packet["readAt"],2) for packet in (first,second)]
            if reread:
                source["textEvidence"] = {"method":"same_frame_native","readings":[clue["raw"],reread]}
            if transition:
                clue = {**clue, "targets":board_change["targets"]}
                source.update(round=board_change["round"], association={"method":association_method,
                              "beforeTime":board_change["before"][-1],"afterTime":board_change["after"][-1]})
            status = ("已对应位置" if transition else "已采用正文" if independent else
                      "正文已确认，位置待识别" if corroborated else "待核对")
            if transition and board_change.get("partial"):
                status = f"已对应 {len(clue['targets'])}/{board_change['advertised_count']} 处"
            clues.append({**clue, "id": uuid4().hex, "enabled": enabled, "reviewed": False,
                          "source":source,"live_status":status})
        board_key = tuple(tuple((m["row"],m["col"],m.get("width"),m.get("height"),m.get("rarity"),m.get("category"),m.get("outline"),m.get("item_id"))
                                for m in board[field]) for field in ("marks","stable")) if board else None
        # Keep the first board photograph for clicking, even before any clues or
        # outlines are revealed. Later identical photographs do not add timeline rows.
        board_changed = board is not None and board_key != self.last_board_read
        rules = []
        local_rules = []
        exclusions = {}
        identity_rules = []
        grade_rules = []
        # Buffered text can come from before purchase. Use its receipt to arm
        # the rule, then read the next live board instead of that older image.
        if (self.identity_reveals.cards or self.grade_outlines.cards) and image is not None and self.board_reader.enabled and not evidence:
            pictured = vision.pictured_phase(vision.phase_crop(image))
            if pictured in vision.PHASE_TEXT or pictured == "rush":
                visible = board
                if visible is None and any(category_reveal.identity_category(c) or category_reveal.outline_grade(c) for c in second["clues"]):
                    visible = board_image.read_board(image,self.profile,self.templates,pictured,self.board_reader.catalog)
                if visible and visible.get("boardLayout"):
                    identity_rules = self.identity_reveals.scan(image,visible,self.known_board,elapsed,self.templates,
                                                               earlier[1] if earlier is not None else None)
                    grade_rules = self.grade_outlines.scan(image,visible,self.known_board,elapsed,earlier)
        for category, original, targets, negatives, complete in self.category_reveals.scan(board,image,elapsed,self.known_board,earlier):
            known_targets = {pos for pos,mark in self.known_board.items() if mark.get("category") == category}
            if complete and known_targets.issubset(targets):
                rules.append((category,original,targets))
            if negatives and (not complete or not known_targets.issubset(targets)
                              or not set(targets).issubset(self.known_board)):
                origins = [pos for pos in negatives if not self.known_board.get(pos,{}).get("category")]
                if origins:
                    local_rules.append((category,original,origins))
        ye_rules = []
        ye_board_changed = False
        if self.ye.changes:
            ye_board_changed = self.ye.refresh(self.known_board,self.replay["catalog"],
                                               self.replay.get("complete") is True,elapsed)
        if board and self.ye.active:
            before = self.ye.snapshot()
            ye_negatives,ye_rules = self.ye.scan(board,image,elapsed,self.known_board)
            ye_board_changed = self.ye.snapshot() != before or ye_board_changed
            for pos,categories in ye_negatives.items():
                new = set(categories).difference(self.known_board.get(pos,{}).get("excluded_categories",[]))
                if new:
                    exclusions.setdefault(pos,set()).update(new)
        retry_marks = board is not None and self.mark_checks.due(elapsed)
        delta_due = any(self.delta_retry.get(turn,(None,0))[1] <= elapsed for turn,_,_,_ in self.delta_rules())
        def skill_categories(snapshot):
            return {(row["skillRound"],row["category"]) for row in snapshot.get("rounds",())
                    if row.get("status") == "confirmed" and row.get("category")}

        prior_categories = skill_categories(self.replay.get("yeSkill",{}))
        skill_now = self.ye.snapshot() if self.ye.active else {}
        if image is not None and (second.get("ability") or board and board.get("boardLayout")) and not evidence:
            clues.extend(self.outline_review.observe({"phase":phase,"time":elapsed,"yeSkill":skill_now,
                         "evidenceTime":second.get("evidenceTime",elapsed),
                         "marks":board.get("stable",()) if board else (),"clues":clues},self.profile,image))
        if not (clues or second.get("gradePanels") or board_changed or retry_marks or second.get("ability") or rules or local_rules or identity_rules or grade_rules or exclusions or ye_rules
                or ye_board_changed or delta_due or skill_categories(skill_now) != prior_categories):
            return None
        frame = {"id": uuid4().hex, "label": second["phase_text"] or "实时线索", "time": round(elapsed, 2),
                 "phase": second["phase"], "raw": second["raw"], "marks": [], "clues": clues,
                 "reviewed": False, "warnings": list(second["warnings"]), "image": screenshot_uri(image) if image is not None else ""}
        if second.get("singleRead") and any(not c["enabled"] for c in clues):
            frame["warnings"].append("这张卡仅有一次清晰读数，已保留原图待核对。")
        if self.ye.active:
            frame["yeSkill"] = skill_now
        if second.get("ability"):
            frame["ability"] = second["ability"]
            if "evidenceTime" in second:
                frame["evidenceTime"] = second["evidenceTime"]
        if second.get("purchaseEvidence"):
            frame["purchaseEvidence"] = second["purchaseEvidence"]
        if second.get("stageEvidence"):
            frame["stageEvidence"] = second["stageEvidence"]
        if board is not None and self.last_board_read is None and self.opening and second["phase"] == "board":
            frame.update(observation="opening", label="首次可见棋盘")
        frames = self.replay["frames"]
        frames.append(frame)
        index = len(frames) - 1
        if board_change and board_change["status"] == "bound":
            # Commit the two-frame visual attributes together with the linked
            # clue. Unrelated later board updates must not be rolled backwards.
            attached = next((c for c in clues if c.get("source",{}).get("association",{}).get("method")==association_method),None)
            if attached:
                frame["marks"] = list(board_change["marks"])
                try:
                    compatible = live_board.consistent(self.replay,index,.85)
                except ValueError:
                    compatible = False
                if compatible:
                    self.applied_purchases[phase,board_change["round"],location(attached),clue_key(attached)] = set(
                        map(tuple,attached["targets"]))
                    for mark in frame["marks"]:
                        known = self.known_board.setdefault((mark["row"],mark["col"]),{})
                        if mark.get("width") and mark.get("height"):
                            known.pop("outline",None)
                        known.update({k:v for k,v in mark.items() if k != "outline" or not known.get("width")})
                else:
                    frame["marks"] = []
                    keep = vision.body_fact(attached)
                    attached.update(enabled=keep,targets=[],live_status="已采用正文，位置待核对" if keep else "正文已确认，位置待核对")
                    attached["source"].pop("association",None)
                    board_change.update(status="uncertain",targets=[],reason="对应位置尚未通过整盘可行性检查")
        new_grades = {c["where"]["rarities"][0] for c in clues if c["enabled"] and c["kind"]=="cells"
                      and set(c.get("where",{}))=={"rarities"} and len(c["where"]["rarities"])==1}
        extra_panels = second.get("gradePanels",[])
        if not evidence and (board_changed or new_grades):
            extra_panels = self.board_reader.grade_panels(image,self.cell_grades | new_grades,board,self.known_board)
        if board is None and extra_panels:
            delta = live_board.updates(extra_panels,self.known_board)
            if delta:
                self.adopt_marks(frame,index,delta,elapsed)
        if board is not None:
            frame["boardLayout"] = board["boardLayout"]
            frame["warnings"].extend(board["warnings"])
            self.last_board_read = board_key
            # The ordinary two-frame reading always takes precedence.
            new_marks = live_board.updates([*extra_panels,*board["stable"]], self.known_board)
            if exclusions:
                by_pos = {(m["row"],m["col"]):dict(m) for m in new_marks}
                stable = {(m["row"],m["col"]):m for m in board["stable"]}
                for pos, categories in exclusions.items():
                    if (pos not in self.known_board and pos not in by_pos) or pos not in stable:
                        continue
                    delta = by_pos.setdefault(pos,{"row":pos[0],"col":pos[1]})
                    delta["excluded_categories"] = sorted(categories.union(self.known_board.get(pos,{}).get("excluded_categories",[])))
                new_marks = list(by_pos.values())
            if new_marks:
                self.adopt_marks(frame,index,new_marks,elapsed)
            elif retry_marks:
                self.adopt_marks(frame,index,[],elapsed)
            for category, original, origins in local_rules:
                partial = {"id":uuid4().hex,"kind":"reveal","where":{"categories":[category]},
                           "excluded_anchors":[list(pos) for pos in origins],"targets":[],
                           "text":f"全品类线索后 {len(origins)} 处不能作为{category}的起点",
                           "source":{**original.get("source",{}),"origin":"post_card_board","card_text":original.get("text","")},
                           "enabled":True,"reviewed":False,"live_status":"已核对局部排除"}
                if self.adopt_rule(frame,index,partial):
                    self.category_reveals.accept_negatives(category,origins)
            for category, original, targets in rules:
                if self.category_reveals.pending[category]["shape_only"]:
                    if not all(pos in self.known_board for pos in targets):
                        continue
                    verified = {"id":uuid4().hex, "kind":"reveal", "where":{"categories":[category]},
                                "possible_anchors":[list(pos) for pos in targets], "targets":[],
                                "text":f"{category}只能出现在已核对的 {len(targets)} 处轮廓起点",
                                "source":{**original.get("source",{}),"origin":"post_card_board","card_text":original.get("text","")},
                                "enabled":True,"reviewed":False,"live_status":"已核对全盘轮廓"}
                    if self.adopt_rule(frame,index,verified):
                        state = self.category_reveals.pending[category]
                        if set(targets).intersection(state.get("old_plain",{})):
                            state["accepted_bound"] = set(targets)
                        else:
                            self.category_reveals.finish(category)
                        self.seen.add(clue_key(original))
                        self.pending.discard(clue_key(original))
                    continue
                if not all(self.known_board.get(pos,{}).get("category") == category for pos in targets):
                    continue
                verified_all = {**original, "id":uuid4().hex, "kind":"all",
                                "value":len(targets), "targets":[list(pos) for pos in targets],
                                "enabled":True, "reviewed":False, "live_status":"已核对全盘位置"}
                if not self.adopt_rule(frame,index,verified_all):
                    continue
                self.category_reveals.finish(category)
                self.seen.add(clue_key(original))
                self.pending.discard(clue_key(original))
            for rule in ye_rules:
                candidate = {**rule, "id":uuid4().hex,"enabled":True,"reviewed":False}
                if not self.adopt_rule(frame,index,candidate):
                    continue
                self.ye.accept(rule)
        for grade,original,origins in grade_rules:
            rule = {"id":uuid4().hex,"kind":"reveal","where":{"rarities":[grade]},
                    "targets":[],"excluded_anchors":[list(pos) for pos in origins],
                    "source":{**original["source"],"origin":"post_card_board","card_text":original["text"]},
                    "text":f"{grade} 级全部轮廓已揭示，排除 {len(origins)} 处起点",
                    "enabled":True,"reviewed":False,"live_status":"已核对品质轮廓"}
            if self.adopt_rule(frame,index,rule):
                self.grade_outlines.excluded[grade].update(origins)
        for category, original, origins in identity_rules:
            rule = {"id":uuid4().hex,"kind":"reveal","where":{"categories":[category]},
                    "targets":[],"excluded_anchors":[list(pos) for pos in origins],
                    "source":{**original["source"],"origin":"post_card_board","card_text":original["text"]},
                    "text":f"{category}完整信息已揭示，排除 {len(origins)} 处起点",
                    "enabled":True,"reviewed":False,"live_status":"已核对完整信息"}
            if self.adopt_rule(frame,index,rule):
                self.identity_reveals.excluded[category].update(origins)
        if self.ye.changes:
            ye_board_changed = self.ye.refresh(self.known_board,self.replay["catalog"],
                                               self.replay.get("complete") is True,elapsed) or ye_board_changed
        if self.ye.active:
            frame["yeSkill"] = self.ye.snapshot()
        categories = skill_categories(frame.get("yeSkill",{}))
        if self.ye.changes:
            self.apply_deltas(frame,index,elapsed)
            frame["yeSkill"] = self.ye.snapshot()
        manual_turn = second.get("manualSkillRound")
        if manual_turn and manual_turn not in self.ye.complete:
            row = self.ye.rounds[manual_turn-1]
            rule = ye_skill.manual_board_rule(frames[:index],manual_turn,row["category"],
                                             self.known_board,self.templates,self.profile)
            if rule:
                rule.update(id=uuid4().hex,enabled=True,reviewed=False)
                if self.adopt_rule(frame,index,rule):
                    self.ye.accept(rule)
                    frame["yeSkill"] = self.ye.snapshot()
        category_update = categories != prior_categories
        if not (clues or frame["marks"] or board_changed or second.get("ability") or ye_board_changed or category_update):
            frames.pop()
            return None
        if self.ye.active:
            self.replay["yeSkill"] = frame["yeSkill"]
        possible_change = bool(frame["marks"] or any(c["enabled"] for c in clues) or category_update)
        frame["analysisChanged"] = possible_change and self.finish_analysis(frame,index,category_update,elapsed)
        if board is not None:
            if self.mark_checks.remaining:
                frame["warnings"].append("部分新标记尚未得到整盘可行解，已留作待核对建议。")
            frame["boardSuggestions"] = []
            for observed in board["marks"]:
                known = self.known_board.get((observed["row"], observed["col"]))
                if known is None or any(observed.get(k) and observed[k] != known.get(k)
                                        for k in ("width","height","rarity","category","item_id")):
                    frame["boardSuggestions"].append(observed)
        # A mismatching OCR reading can be promoted on a later corroborated pair.
        for clue in clues:
            key = clue_key(clue)
            if clue["enabled"]:
                self.seen.add(key)
                if clue["kind"]=="cells":
                    self.cell_grades.update(new_grades.intersection(clue.get("where",{}).get("rarities",())))
                self.pending.discard(key)
            elif key not in self.seen:
                self.pending.add(key)
        return frame

    def confirm_category_positions(self, data, elapsed):
        frames = self.replay["frames"]
        index = len(frames)-1
        shown = index
        while shown>0 and frames[shown].get("analysisChanged") is False and frames[shown]["id"]!=data.get("frameId"):
            shown -= 1
        clue = category_roster.confirmed_clue(self.replay,shown,data)
        source = frames[shown]
        frame = {"id":uuid4().hex,"label":"全揭位置核对","phase":"board","time":max(round(elapsed,2),frames[index]["time"]),
                 "image":source.get("image",""),"raw":"","marks":[],"clues":[clue],"warnings":[],"reviewed":True,
                 "analysisChanged":True}
        if source.get("boardLayout"):
            frame["boardLayout"] = source["boardLayout"]
        if self.ye.active:
            frame["yeSkill"] = self.ye.snapshot()
        result = valuation.solve_frame({**self.replay,"frames":[*frames,frame]},index+1,.85,
                                       proof=False,additional_samples=self.samples)
        frames.append(frame)
        self.results[index+1] = self.latest = result
        return frame

    def manual_ye(self, data, elapsed):
        # Validate the complete action before committing either its round or category.
        skill = deepcopy(self.ye)
        if data.get("character") == "ye_shunguang":
            if "category" in data or "skillRound" in data:
                raise ValueError("请选择角色或补录品类。")
            changed = skill.activate("manual")
            if self.ye_turn:
                changed = skill.observe_round(self.ye_turn) or changed
            message = "本局角色已选为叶瞬光"
        else:
            turn = data.get("skillRound")
            if not skill.active or type(turn) is not int or turn not in (1,2,3):
                raise ValueError("请先核对本局角色和技能回合。")
            if turn > skill.current:
                if data.get("advance") is not True:
                    raise ValueError("还未读到该回合，请先核对游戏回合。")
                skill.observe_round(turn)
            changed = skill.confirm(turn,data.get("category"),"manual",elapsed)
            message = f"手动补录第 {turn} 回合 · {data.get('category')}"
        self.ye = skill
        return message if changed else ""


def check_ocr(profile):
    executable = vision.ocr_executable(profile)
    required = {"chi_sim","eng"} | set(profile.get("language", "chi_sim+eng").split("+"))
    languages = subprocess.run([executable, "--list-langs"], capture_output=True, timeout=8,
                               env=vision.ocr_environment("+".join(sorted(required))),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
    missing = required - set(languages.stdout.decode("utf8", "replace").splitlines())
    if missing:
        raise ValueError("Tesseract 缺少语言包：" + "、".join(sorted(missing)))


def archive_round(library, source, game, evidence, amount):
    actual = settlement_capture.parse_amount(amount)
    frames = game.replay["frames"]
    settled_at = max(evidence["time"], round(frames[-1]["time"] + .01, 2) if frames else 0)
    end = {"id": source["name"] + "-settlement", "phase": "settlement", "label": "结算 · 盲盒价值",
           "time": settled_at, "marks": [], "clues": [], "reviewed": True, "analysisChanged":True,
           "image": evidence["image"], "raw": " / ".join(evidence["raw"])}
    if end["image"].startswith("data:image/"):
        game.suggest_board(end, vision.decode_image(end["image"]))
    settlement = {"value": actual, "frame_id": end["id"], "time": end["time"],
                  "ocr_value": evidence["value"], "ocr_raw": evidence["raw"], "use_for_prior": False}
    replay = {**game.replay, "frames": [*game.replay["frames"], end], "settlement": settlement}
    if game.ye.active:
        replay["yeSkill"] = end["yeSkill"] = game.ye.snapshot()
        if game.ended_after and game.ended_after >= game.ye.current:
            replay["yeSkill"]["endedAfterRound"] = game.ended_after
    payload = {"replay": replay, "profile": game.profile, "results": game.results, "templates": game.templates}
    saved = library.save(source, payload, [], None)
    return {**saved, "frame":end, "settlement":settlement}


def review_result(library, source, game, evidence, stop, messages, commands):
    messages.put(("review", evidence))
    while not stop.is_set():
        try:
            action, value = commands.get(timeout=.15)
        except Empty:
            continue
        if action == "resume":
            messages.put(("resumed", None))
            return False
        if action == "confirm":
            try:
                saved = archive_round(library, source, game, evidence, value)
            except (ValueError, sqlite3.Error, OSError) as error:
                messages.put(("retry", f"未入库：{error}"))
                continue
            messages.put(("archived", settlement_capture.parse_amount(value)))
            return saved
    return False


def monitor(config, library, output, stop, messages, commands, manual, ability_commands=None):
    from .server import save_json

    reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-ocr")
    purchase_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="purchase-ocr")
    purchase_jobs = deque()
    primed = primed_image = None
    web_connected = config.get("web_feed", False)
    web_round = None
    screens = None
    recorder = None
    evidence_saved_at = 0.
    screen_seq = 0
    held_notices = {}
    next_signals = []
    wire_lock = Lock()

    def publish(kind, **data):
        nonlocal web_connected
        if web_connected:
            try:
                wire = json.dumps({"type":kind, **data}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                with wire_lock:
                    sys.stdout.buffer.write(wire.encode("utf-8") + b"\n")
                    sys.stdout.buffer.flush()
            except (OSError, ValueError):
                # Closing the web service must not interrupt local estimates or archival.
                web_connected = False

    def start_web_round():
        nonlocal web_round
        if web_round != output.stem:
            web_round = output.stem
            publish("round", round=web_round, title=game.replay["title"], yeSkill=game.ye.snapshot())

    def publish_frame(frame):
        start_web_round()
        publish("frame", round=web_round, frame=frame, result=game.results.get(len(game.replay["frames"]) - 1))

    def save_draft():
        save_json(output, {"replay": game.replay, "profile": profile, "results": game.results,
                           "templates": game.templates, "source": source})

    def sync_evidence(*, flush=False):
        nonlocal evidence_saved_at
        if recorder is None:
            return
        if flush:
            recorder.drain()
        if (flush or monotonic()-evidence_saved_at>=1) and recorder.sync(game.replay):
            save_draft()
            evidence_saved_at=monotonic()

    def sample_evidence(match,at,image,small,card,settled,hero):
        worker=recorder
        if worker is not None and not reviewing.is_set():
            worker.submit(match,at,image,small,card,settled,hero)

    def commit_frame(frame):
        if frame.get("analysisChanged") is not False:
            estimate = game.latest["estimate"] if game.latest else {}
            messages.put(("update", (estimate, len(game.seen), len(game.pending), frame["raw"])))
        elif frame["clues"]:
            messages.put(("counts", (len(game.seen), len(game.pending))))
        if recorder is not None:
            recorder.sync(game.replay)
        save_draft()
        publish_frame(frame)

    def record_scan(first, second, image, elapsed, board=None, earlier=None):
        # Results may arrive out of order from the OCR worker. Commit the
        # earlier captured card before a later ability banner or board event.
        if primed_image is not None and primed_at < elapsed:
            finish_single(wait=True)
        if len(game.replay["frames"]) >= 299:
            return
        frame = game.observe(first, second, image, elapsed, board, earlier)
        if frame:
            commit_frame(frame)

    def record_single(reading, image, elapsed):
        if reading.get("phase") and reading["clues"]:
            record_scan({**reading,"clues":[]}, {**reading,"singleRead":True}, image, elapsed)

    def recover_purchases(until, *, flush=False):
        if not screens or len(game.replay["frames"]) >= 299:
            return
        for event in screens.purchase_events(until,flush=flush):
            slot,anchor,neighbors = event
            start = anchor.at-started
            end = max([anchor.at]+[f.at for f in neighbors])-started
            # The ordinary low-latency reader may already have verified this
            # acquisition. A pending single reading still benefits from recovery.
            if any(start-.01 <= f["time"] <= end+.01 and any(
                c.get("enabled") and c.get("kind") in NUMERIC and c.get("source",{}).get("phase")==anchor.phase and
                    c["source"].get("card")==slot+1 for c in f["clues"]) for f in game.replay["frames"]):
                continue
            if len(purchase_jobs)<12:
                purchase_jobs.append((event,purchase_reader.submit(purchase_buffer.recover_with_board,event,profile,
                                                                   game.templates,game.board_reader.catalog)))
        while purchase_jobs and (flush or purchase_jobs[0][1].done()):
            (slot,anchor,neighbors), job = purchase_jobs.popleft()
            result = job.result()
            if result:
                start = anchor.at-started
                first,second,source = result
                for reading in (first,second):
                    if "capturedAt" in reading:
                        reading["readAt"] = round(reading.pop("capturedAt")-started,2)
                shown = source.image
                evidence_key = "purchaseEvidence" if anchor.phase == "purchase" else "stageEvidence"
                evidence = second[evidence_key] = {"phase":anchor.phase, "slot":slot+1,"time":round(start,2),
                                              "textTime":round(source.at-started,2),
                                              "receipt":screenshot_uri(anchor.card(slot))}
                if "boardChange" in second:
                    change = second.pop("boardChange")
                    pictures = sorted([anchor,*neighbors],key=lambda f:f.at)
                    stamps = {f.at:f for f in pictures}
                    before = [stamps[t] for t in change.get("before",())]
                    after = [stamps[t] for t in change.get("after",())]
                    if after and change["status"] == "bound":
                        shown = after[-1].image
                    if not before:
                        before = [f for f in pictures if f.at < anchor.at][:2]
                    if not after:
                        after = [f for f in pictures if f.at >= anchor.at][-2:]
                    crops = []
                    board_config = profile.get("board") or {}
                    if board_config.get("enabled",True) and board_config.get("region"):
                        for side, pair in (("before",before),("after",after)):
                            for sample in pair:
                                # Preserve the actual pixels used to decide the
                                # link without archiving four whole screenshots.
                                crop = vision.crop(vision.normalize(sample.image,profile),board_config["region"])
                                crop.thumbnail((680,560))
                                crops.append({"time":round(sample.at-started,2),"side":side,"image":screenshot_uri(crop)})
                    evidence["boardFrames"] = crops
                    for side in ("before","after"):
                        if side in change:
                            change[side] = [round(at-started,2) for at in change[side]]
                    evidence["boardChange"] = change
                for clue in second["clues"]:
                    clue["source"].update(origin="purchase_buffer" if anchor.phase=="purchase" else "stage_buffer",
                                          text_time=round(source.at-started,2))
                    clue["source"]["purchase_time" if anchor.phase=="purchase" else "receipt_time"] = round(start,2)
                changed_at = (evidence.get("boardChange",{}).get("after") or [start])[-1]
                elapsed = max(start,source.at-started,changed_at,game.replay["frames"][-1]["time"] if game.replay["frames"] else 0)
                record_scan(first,second,shown,elapsed)

    def finish_single(*, wait):
        # A bought card can disappear when the player immediately continues.
        # Its own screenshot is evidence; a later screen cannot corroborate it.
        nonlocal primed, primed_image
        if primed_image is not None and (wait or primed.done()):
            reading, image = primed.result(), primed_image
            primed = primed_image = None
            record_single(reading, image, primed_at)

    def skill_event(lines, image, elapsed, observed=None, raw="", manual_turn=None):
        event = {"phase":"ability","phase_text":"叶瞬光 · 品类揭示","raw":raw,"warnings":[],"clues":[],
                 "ability":{"name":"叶瞬光 · 品类揭示","rows":lines}}
        if observed is not None:
            event["evidenceTime"] = round(observed,2)
        if manual_turn is not None:
            event["manualSkillRound"] = manual_turn
        record_scan(event,event,image,elapsed)

    def record_signals(events, elapsed):
        if len(game.replay["frames"]) >= 299:
            return
        if events and primed_image is not None and primed_at <= elapsed:
            finish_single(wait=True)
        for stamp, signal, picture in events:
            observed = max(0.,stamp-started)
            turn = signal.get("round")
            if turn:
                game.ye_turn = max(turn,game.ye_turn)
            lines = []
            detail = ""
            if signal.get("hero") and game.ye.activate("hud"):
                lines.append("已从本人游戏画面识别叶瞬光")
            if game.ye.active and game.ye_turn and game.ye.observe_round(game.ye_turn):
                lines.append(f"已进入第 {game.ye_turn} 回合")
            if signal.get("activation") and game.ye.active:
                lines.append(f"已看到第 {signal['activation']} 回合本人「品类揭示」横幅")
            if signal.get("delta_items"):
                before = signal.get("delta_before")
                association = {"method":signal["delta_source"],
                               "beforeTime":round(max(0.,before-started),2) if before is not None else None,
                               "afterTime":round(max(0.,signal["delta_after"]-started),2),
                               "anchors":[{"row":item[0],"col":item[1],"fields":list(fields)}
                                          for item,fields in zip(signal["delta_items"],signal["delta_fields"])]}
                before_image = signal.get("previous_board_image")
                names = {item[5] for item in signal["delta_items"]}
                if before_image is not None and len(names)==1 and "" not in names:
                    category = next(iter(names))
                    changes = {(r,c):dict(width=w,height=h,rarity=q,category=name)
                               for r,c,w,h,q,name in signal["delta_items"] if w and h and q}
                    if len(changes)==len(signal["delta_items"]):
                        origins = ye_skill.skill_roster((before_image,picture),profile,category,changes,game.known_board)
                        if origins is not None:
                            association.update(rosterCategory=category,possibleOrigins=[list(pos) for pos in origins])
            if signal.get("delta_items") and game.ye.record_delta(signal["delta_round"],signal["delta_items"],association):
                skill_round = signal["delta_round"]
                game.ye.refresh(game.known_board,game.replay["catalog"],game.replay.get("complete") is True,elapsed)
                row = game.ye.rounds[skill_round-1]
                if signal.get("delta_source")=="opening_board" and row.get("source")=="board_delta":
                    row["source"]="opening_board"
                lines.append(f"第 {skill_round} 回合 · {len(row['evidence']['anchors'])} 处物品新增信息"
                             + (" · "+row["category"] if row["category"] else " · 同一品类待判定"))
                labels = {"outline":"轮廓","rarity":"品质","category":"品类图标"}
                detail = "；".join(f"第{item[0]}行{item[1]}列新增" + "、".join(labels[k] for k in fields if k in labels)
                                  for item,fields in zip(signal["delta_items"],signal.get("delta_fields",())))
            if signal.get("category"):
                key = (signal["notice_round"],signal["category"],signal["source"])
                held_notices[key] = (observed,signal,picture)
            if lines:
                skill_event(lines,picture,elapsed,observed,detail)
        if not game.ye.active:
            return
        for (turn,category,source_name), value in list(held_notices.items()):
            observed, signal, picture = value
            if turn > game.ye.current:
                continue
            del held_notices[turn,category,source_name]
            if signal["confirmed"]:
                try:
                    changed = game.ye.confirm(turn,category,source_name,elapsed)
                except ValueError as exc:
                    message = f"第 {turn} 回合读到{category}，待核对：{exc}"
                else:
                    if not changed:
                        continue
                    message = f"第 {turn} 回合 · {category} · 全部藏品揭示轮廓与品质"
            else:
                message = f"第 {turn} 回合单次读到{category}，等待复核"
            skill_event([message],picture,elapsed,observed,signal["raw"])

    def handle_commands(elapsed, *, reject=False):
        if ability_commands is None:
            return
        while True:
            try:
                data = ability_commands.get_nowait()
            except Empty:
                return
            try:
                if (data.get("round") != output.stem or data.get("run") != config.get("control_run")
                        or reject or need_new_play):
                    raise ValueError("本局已结束或已切换。")
                finish_single(wait=True)
                if len(game.replay["frames"]) >= 299:
                    raise ValueError("本局已达到采集帧数上限。")
                if data.get("action") == "confirm_category_positions":
                    commit_frame(game.confirm_category_positions(data,elapsed))
                    publish("ability_reply",request=data.get("request"),yeSkill=game.ye.snapshot())
                    continue
                message = game.manual_ye(data,elapsed)
                if screens and game.ye.active:
                    screens.confirm_hero(output.stem)
                if message:
                    skill_event([message],None,elapsed,manual_turn=data.get("skillRound"))
                publish("ability_reply",request=data.get("request"),yeSkill=game.ye.snapshot())
            except (TypeError,ValueError) as exc:
                publish("ability_reply",request=data.get("request"),error=str(exc))

    def begin_next_round():
        nonlocal game, output, source, started,recorder
        if recorder:
            recorder.close()
            if recorder.sync(game.replay):
                save_draft()
        game = LiveRound({**config,"character":"auto"}, library.reference_samples())
        output = live_path(output.parent)
        source = live_source(output)
        held_notices.clear()
        next_signals.clear()
        started = monotonic()
        if recorder:
            recorder=event_evidence.Recorder(output.stem,started,profile)
        if screens:
            screens.reset(output.stem)

    try:
        profile = config["profile"]
        check_ocr(profile)
        def scan(source):
            return vision.scan_stage_cards(source, vision.normalize(source, profile), profile)

        library = ReplayLibrary(library)
        output.parent.mkdir(parents=True, exist_ok=True)
        game = LiveRound(config, library.reference_samples())
        api = capture.win32()
        hwnd = config["window"]
        captures = 0
        last_report = 0.
        last_available = None
        def grab_window():
            nonlocal captures, last_report, last_available
            image = capture.capture_live(api, hwnd)
            available = image is not None
            captures += int(available)
            now = monotonic()
            if web_connected and (available != last_available or now - last_report >= 2):
                phase = vision.pictured_phase(title_crop(image)) if available else ""
                if config.get("capture_progress"):
                    publish("capture", samples=captures, available=available, phase=phase)
                elif web_round and not(stop.is_set() or reviewing.is_set()):
                    # Already-open workbenches understand status messages but
                    # predate the independent capture counter.
                    message = f"后台检测中 · 已读取 {captures} 帧" if available else "等待读取游戏画面"
                    publish("status", message=message)
                last_report, last_available = now, available
            return image

        previous = processed = prior_image = None
        prior_phase = ""
        last_message = None
        final_count = 0
        attempts = 0
        started = monotonic()
        reviewing = Event()
        source = live_source(output)
        if ability_commands is not None or (profile.get("reference") and profile.get("clues",{}).get("region")):
            recorder=event_evidence.Recorder(output.stem,started,profile)
        if ability_commands is not None:
            screens = ye_capture.ScreenBuffer(grab_window,profile,output.stem,
                                              confirmed_hero=game.ye.active,templates=game.templates,on_sample=sample_evidence)
        start_web_round()
        pending = last_image = None
        ignored_panel = waiting_final = need_new_play = False
        primed_at = prior_at = 0.
        while not stop.wait(.08 if primed_image is not None else .15 if prior_phase == "purchase" else .35):
            sync_evidence()
            evidence = None
            handle_commands(monotonic()-started)
            if manual.is_set():
                manual.clear()
                manual_image = last_image
                if screens:
                    manual_image = screens.settlement_image(screen_seq) or manual_image
                boxes = settlement_capture.locate_final_value(manual_image) if manual_image is not None else None
                evidence = pending
                if not evidence:
                    reading = settlement_capture.read_value(manual_image, boxes, profile) if boxes else {
                        "value": None, "raw": [], "tile": ""}
                    valid_panel = boxes or (manual_image is not None and settlement_capture.locate_value(manual_image))
                    evidence = {**reading, "time": round(monotonic()-started, 2),
                                "image": screenshot_uri(manual_image) if valid_panel else ""}
            if not api.IsWindow(hwnd):
                raise ValueError("所选窗口已关闭")
            image = None
            captured_at = monotonic()-started
            if evidence is None:
                if screens:
                    screen_seq,stamp,image = screens.get(screen_seq)
                    captured_at = max(0.,stamp-started)
                    if not waiting_final:
                        recover_purchases(stamp)
                    events = screens.signals(stamp)
                    if need_new_play:
                        next_signals.extend(events)
                    elif not waiting_final:
                        record_signals(events,max(captured_at,game.replay["frames"][-1]["time"] if game.replay["frames"] else 0))
                else:
                    image = capture.capture_live(api, hwnd)
                    stamp=monotonic()
                    captured_at = stamp-started
                    if recorder and image is not None:
                        recorder.submit(output.stem,stamp,image,image,None,False,game.ye.active)
            if image is None and evidence is None:
                evidence = pending
            if image is not None:
                last_image = image
                if game.replay["frames"]:
                    captured_at = max(captured_at,game.replay["frames"][-1]["time"])
                boxes = settlement_capture.locate_final_value(image)
                if boxes:
                    finish_single(wait=True)
                    if ignored_panel or need_new_play:
                        continue
                    reading = settlement_capture.read_value(image, boxes, profile)
                    current = {**reading, "image": screenshot_uri(image), "time": round(monotonic()-started, 2)}
                    if pending and current["value"] == pending["value"]:
                        evidence = current
                    pending = current
                    if evidence is None:
                        continue
                else:
                    evidence, pending = pending, None
                    ignored_panel = False
            if evidence is not None:
                finish_single(wait=True)
                recover_purchases(float("inf"),flush=True)
                start_web_round()
                reviewing.set()
                sync_evidence(flush=True)
                publish("status", status="review", message="等待在实时小窗确认盲盒价值")
                saved = review_result(library, source, game, evidence, stop, messages, commands)
                handle_commands(monotonic()-started,reject=True)
                if saved:
                    publish("settled", round=web_round, archiveId=saved["id"],
                            frame=saved["frame"], settlement=saved["settlement"])
                    begin_next_round()
                    need_new_play = True
                    last_image = None
                else:
                    if recorder:
                        recorder.windows.resume()
                    publish("status", status="live" if game.replay["frames"] else "waiting", message="继续识别线索")
                reviewing.clear()
                ignored_panel = True
                pending = previous = processed = prior_image = None
                last_message = None
                waiting_final = False
                final_count = attempts = 0
                continue
            if image is None:
                finish_single(wait=True)
                previous = processed = prior_image = None
                prior_phase = ""
                final_count = 0
                status = "采集暂停 · 请恢复游戏窗口或让游戏画面完全可见"
            else:
                if abs(image.width / image.height - 16/9) > .06:
                    raise ValueError("请将游戏客户区设为 16:9，再启动实时识别")
                title = title_crop(image)
                phase = vision.pictured_phase(title)
                collecting = phase in ("purchase", "public", "auction")
                if waiting_final and collecting and phase == prior_phase and prior_image is not None:
                    # Two new clue-stage captures after final bidding belong to
                    # a new game. Keep the unfinished draft and its own facts.
                    begin_next_round()
                    start_web_round()
                    captured_at = prior_at = 0.
                    processed = None
                    attempts = 0
                    waiting_final = need_new_play = False
                    messages.put(("new_round", "已检测到新局，上一局缺少结算，已保留采集草稿"))
                if phase in ("public", "auction", "rush", "final"):
                    game.opening = False
                final_count = final_count + 1 if phase == "final" else 0
                game.observe_bid_stage(phase,ye_screen.round_of(image) if phase == "rush" else None,final_count)
                if final_count == 2 and not waiting_final:
                    finish_single(wait=True)
                    recover_purchases(float("inf"), flush=True)
                    waiting_final = True
                    need_new_play = False
                sig = card_signature(image, profile, title)
                first_scan = second_scan = None
                board_phase = phase if phase == prior_phase else ""
                # A known activation banner can precede the first titled stage.
                banner = opening_capture.banner_name(image) if not (waiting_final or game.ye.active) else ""
                if need_new_play and (board_phase == "purchase" or banner):
                    need_new_play = False
                if not phase and not prior_phase and (game.opening or captured_at - game.ability.last_seen <= 20):
                    board_phase = "opening"
                status = ("最终出价 · 正在等待结算画面" if waiting_final else
                          "已入库 · 等待下一局" if need_new_play else "监测中 · 等待已确认的线索卡")
                if not similar(sig, previous):
                    attempts = 0
                if sig is None:
                    processed = None
                eligible = not waiting_final and sig is not None and len(game.replay["frames"]) < 299 and not similar(sig, processed)
                # Text and checkmarks animate independently across the three
                # cards. In a known stage, corroborate each card's own parsed
                # reading even if other pixels in the panel have changed.
                pair_ready = eligible and previous is not None and (similar(sig, previous) or
                             (phase in vision.PHASE_TEXT and phase == prior_phase))
                if primed_image is not None and (primed_image is not prior_image or not pair_ready):
                    # A new receipt must not lose its OCR slot to a still-running
                    # scan of the previous stage. Capture continues independently.
                    finish_single(wait=pair_ready or (eligible and collecting))
                if pair_ready:
                    if primed_image is prior_image:
                        first = primed.result()
                        primed = primed_image = None
                    else:
                        first = scan(prior_image)
                    first = {**first,"readAt":prior_at}
                    second = {**scan(image),"readAt":captured_at}
                    visible_now = {(c["source"]["card"], clue_key(c)) for c in second["clues"]
                                   if second.get("phase") == first.get("phase")}
                    vanished = [c for c in first["clues"] if (c["source"]["card"],clue_key(c)) not in visible_now]
                    if vanished:
                        conflicts = {slot for slot,_ in visible_now}
                        record_single({**first,"clues":vanished,"conflictingSlots":conflicts}, prior_image, prior_at)
                    same_stage = bool(second.get("phase") and first.get("phase") == second["phase"])
                    if same_stage:
                        need_new_play = False
                        first_scan, second_scan = first, second
                        board_phase = second["phase"]
                    else:
                        record_single(second, image, captured_at)
                    attempts += 1
                    agreed = {(c["source"]["card"], clue_key(c)) for c in first["clues"]}
                    complete = same_stage and bool(second["clues"]) and all(
                        c.get("parse_status") != "unparsed" and (c["source"]["card"], clue_key(c)) in agreed
                        for c in second["clues"])
                    if complete or attempts >= 3:
                        processed = sig
                elif eligible and primed_image is None:
                    primed_image = image
                    primed_at = captured_at
                    primed = reader.submit(scan, image)
                    if screens and collecting:
                        # The capture thread keeps buffering while this confirmed
                        # receipt is read. Reuse its OCR for the normal pair.
                        receipt = primed.result()
                        totals = [c for c in receipt["clues"] if c["kind"]=="cells"
                                  and c.get("where",{}).get("rarities")]
                        if totals:
                            record_single({**receipt,"clues":totals},image,captured_at)
                if next_signals and not need_new_play:
                    start_web_round()
                    record_signals(next_signals,captured_at)
                    next_signals.clear()
                if len(game.replay["frames"]) < 299:
                    ability = game.ability.banner(banner, captured_at)
                    if ability and not (need_new_play or waiting_final):
                        record_scan(ability, ability, image, captured_at)
                    record = game.ability.records(image, captured_at, profile) if not (need_new_play or waiting_final) else None
                    if record and len(game.replay["frames"]) < 299:
                        record_scan(*record, image, captured_at)
                    board = game.board_reader.pair(prior_image, image, board_phase) if not (waiting_final or need_new_play or banner or primed_image is image) else None
                    # At a round boundary there is no same-stage pair. Check
                    # only strong grade panels already covered by a cell total.
                    panels = []
                    if (board is None and game.cell_grades and collecting and not (waiting_final or need_new_play or banner)
                            and (phase != prior_phase or primed_image is image)):
                        panels = game.board_reader.grade_panels(image,game.cell_grades,known=game.known_board)
                        if not live_board.updates(panels,game.known_board):
                            panels = []
                    if (board is not None or panels) and second_scan is None:
                        first_scan = second_scan = {"phase":"board","phase_text":"棋盘观察","clues":[],"raw":"","warnings":[]}
                    if panels:
                        second_scan = {**second_scan,"gradePanels":panels}
                    if second_scan is not None and len(game.replay["frames"]) < 299:
                        record_scan(first_scan, second_scan, image, captured_at, board,
                                    (prior_image,prior_at) if board is not None else None)
                previous, prior_image = sig, image
                prior_at = captured_at
                prior_phase = phase
            if status != last_message:
                messages.put(("status", status))
                publish("status", message=status)
                last_message = status
        finish_single(wait=True)
        if not waiting_final:
            recover_purchases(float("inf"),flush=True)
    except Exception as error:
        messages.put(("done", "识别已停止 · " + str(error)))
        publish("status", status="stopped", message="识别已停止 · " + str(error))
    finally:
        if screens:
            screens.close()
        if recorder:
            recorder.close()
            if recorder.sync(game.replay):
                save_draft()
        reader.shutdown(wait=True, cancel_futures=True)
        purchase_reader.shutdown(wait=True, cancel_futures=True)
        messages.put(("finished", None))
        publish("status", status="stopped", message="采集已停止")


def live_path(directory):
    return directory / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex + ".json")


def live_source(path):
    now = datetime.now()
    return {"name": f"实时采集 · {now:%Y-%m-%d %H:%M:%S} · {path.stem.rsplit('-', 1)[-1][:8]}",
            "modified": int(now.timestamp()*1000),
            "match": 1, "bytes": 0}


def main():
    import tkinter as tk
    from tkinter import ttk

    cli = argparse.ArgumentParser()
    cli.add_argument("--library", type=Path, required=True)
    args = cli.parse_args()
    config = json.loads(sys.stdin.buffer.readline())
    capture.win32()  # Set DPI awareness before creating the overlay.
    root = tk.Tk()
    root.title("拍卖大亨 · 实时估价")
    root.attributes("-topmost", True)
    root.geometry("+12+65")
    body = ttk.Frame(root, padding=10)
    body.pack(fill="both", expand=True)
    amount = ttk.Label(body, text="参考估价  —", font=("Microsoft YaHei UI", 15, "bold"))
    amount.pack(anchor="w")
    interval = ttk.Label(body, text="情景范围  —")
    interval.pack(anchor="w")
    counts = ttk.Label(body, text="已采用 0 条 · 待核对 0 条")
    counts.pack(anchor="w")
    detail = ttk.Label(body, text="", wraplength=280)
    detail.pack(anchor="w")
    status = ttk.Label(body, text="返回游戏后自动识别", wraplength=280)
    status.pack(anchor="w")
    messages, commands, stop, manual = Queue(), Queue(), Event(), Event()
    ability_commands = Queue()
    def listen():
        # A quiet control pipe may outlive the overlay. Do not hold the
        # interpreter's buffered stdin lock during shutdown.
        with os.fdopen(os.dup(sys.stdin.fileno()),"rb",buffering=0) as control:
            for line in control:
                try:
                    packet = json.loads(line)
                except ValueError:
                    continue
                if isinstance(packet,dict) and packet.get("type") == "ye_skill":
                    ability_commands.put(packet)
    Thread(target=listen,name="live-skill-input",daemon=True).start()
    path = live_path(args.library.parent / "live")
    worker = Thread(target=monitor, args=(config, args.library, path, stop, messages, commands, manual, ability_commands))
    closing = False

    def close():
        nonlocal closing
        closing = True
        stop.set()
        button.state(["disabled"])
        status.config(text="正在结束本局…")
        if not worker.is_alive():
            root.destroy()

    review = ttk.LabelFrame(body, text="结算 · 盲盒价值", padding=6)
    tile = ttk.Label(review)
    tile.pack(anchor="w")
    value = ttk.Entry(review, width=20)
    value.pack(fill="x", pady=4)
    def submit():
        try:
            settlement_capture.parse_amount(value.get())
        except ValueError as error:
            status.config(text=str(error))
            return
        confirm.state(["disabled"])
        resume.state(["disabled"])
        commands.put(("confirm", value.get()))
        status.config(text="正在保存对局…")

    confirm = ttk.Button(review, text="确认并存入对局库", command=submit)
    confirm.pack(side="left")
    def dismiss():
        confirm.state(["disabled"])
        resume.state(["disabled"])
        commands.put(("resume", None))

    resume = ttk.Button(review, text="继续识别", command=dismiss)
    resume.pack(side="left")
    value.bind("<Return>", lambda unused: submit() if not confirm.instate(["disabled"]) else None)
    manual_button = ttk.Button(body, text="手动录入结算", command=manual.set)
    manual_button.pack(anchor="e")
    button = ttk.Button(body, text="结束采集", command=close)
    button.pack(anchor="e")
    folder = ttk.Button(body, text="打开回放目录", command=lambda: os.startfile(path.parent))
    def close_window():
        if not closing and worker.is_alive():
            root.iconify()
        else:
            close()

    root.protocol("WM_DELETE_WINDOW", close_window)

    def poll():
        try:
            while True:
                kind, data = messages.get_nowait()
                if kind in {"status", "done"}:
                    status.config(text=data)
                elif kind == "review":
                    if root.state() == "iconic":
                        root.deiconify()
                    value.delete(0, "end")
                    if data["value"] is not None:
                        value.insert(0, f"{data['value']:,}")
                    tile.image = tk.PhotoImage(data=data["tile"]) if data["tile"] else None
                    tile.config(image=tile.image or "")
                    confirm.state(["!disabled"])
                    resume.state(["!disabled"])
                    manual_button.state(["disabled"])
                    review.pack(anchor="w", before=manual_button)
                    status.config(text="请核对盲盒价值，确认后连同结算盘面入库。" if data.get("image") else
                                  "未截到结算页。可手动保存金额，本局物品分布缺失。")
                elif kind == "retry":
                    confirm.state(["!disabled"])
                    resume.state(["!disabled"])
                    status.config(text=data)
                elif kind in {"archived", "resumed"}:
                    review.pack_forget()
                    manual_button.state(["!disabled"])
                    if kind == "archived":
                        amount.config(text="参考估价  —")
                        interval.config(text="情景范围  —")
                        counts.config(text="已采用 0 条 · 待核对 0 条")
                        detail.config(text=f"上一局已入库 · 盲盒价值 {data:,}")
                        status.config(text="等待下一局")
                    else:
                        status.config(text="继续识别 · 已跳过本次结算提示")
                elif kind == "new_round":
                    amount.config(text="参考估价  —")
                    interval.config(text="情景范围  —")
                    counts.config(text="已采用 0 条 · 待核对 0 条")
                    detail.config(text=data)
                elif kind == "counts":
                    accepted, pending = data
                    counts.config(text=f"已采用 {accepted} 条 · 待核对 {pending} 条")
                elif kind == "update":
                    estimate, accepted, pending, raw = data
                    if not folder.winfo_manager():
                        folder.pack(anchor="e")
                    amount.config(text="参考估价  " + (f"{estimate['value']:,}" if "value" in estimate else "—"))
                    bounds = f"{estimate['low']:,} – {estimate['high']:,}" if estimate.get("high") is not None and estimate.get("low") is not None else "—"
                    interval.config(text="情景范围  " + bounds)
                    counts.config(text=f"已采用 {accepted} 条 · 待核对 {pending} 条")
                    detail.config(text=raw[:100])
                elif kind == "finished":
                    if closing:
                        root.destroy()
                        return
                    button.config(text="关闭")
                    manual_button.state(["disabled"])
                    review.pack_forget()
        except Empty:
            pass
        root.after(60, poll)

    worker.start()
    root.after(100, poll)
    root.mainloop()


if __name__ == "__main__":
    main()
