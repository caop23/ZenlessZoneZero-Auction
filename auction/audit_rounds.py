"""Replay saved observations in commit order and score them against a held-out settlement.

python -m auction.audit_rounds --library .runtime/auction-lab-library.sqlite3 --output audit.json
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3
import zlib

from ortools.sat.python import cp_model

from . import solver, valuation_samples, vision, ye_screen


def complete_records(path):
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        for key, meta, blob, catalog in db.execute("""
            SELECT id, meta, replays.data, catalogs.data FROM replays
            JOIN catalogs ON replays.catalog=catalogs.digest ORDER BY replays.rowid
        """):
            rec = json.loads(zlib.decompress(blob))
            payload = rec["payload"]
            replay = payload["replay"]
            replay["catalog"] = json.loads(zlib.decompress(catalog))
            yield key, json.loads(meta)["source"]["name"], payload


def source_frame(frame, later):
    """Previously repaired archives can backdate category observations. Wait for their proof."""
    observed = []
    at = frame["time"]
    for deadline, mark in list(later):
        if deadline <= at:
            observed.append(mark)
            later.remove((deadline, mark))
    for mark in frame.get("marks", []):
        if mark.get("category_verified_at", at) > at:
            later.append((mark["category_verified_at"], mark))
        else:
            observed.append(mark)
    return {**frame, "marks": observed, "clues": [dict(c) for c in frame.get("clues", [])]}


def score(replay, ground, items):
    """The candidate pass uses the exact geometry of the public preview, before seeing answers."""
    frames, settings = replay["frames"], replay["settings"]
    marks, clues = solver.load_state(frames, len(frames)-1)
    rows, cols = solver.board_dimensions(settings)
    owners, choices, restricted = solver.inspection_geometry(items, marks, clues, rows, cols)
    # For a true placement its own top-left cell is always a valid click. This tests
    # both the ID and the origin, even if the same ID can be placed somewhere nearby.
    allowed = {p: {i["id"] for i in options} for p, options in choices.items()}
    errors = []
    for mark in ground:
        pos = (mark["row"], mark["col"])
        key = mark["item_id"]
        item = items.get(key)
        if not item:
            reason = "图鉴或开局排除"
        elif not solver.fits_mark(item, marks.get(pos, {})):
            reason = "该起点属性与真品冲突"
        elif key in restricted and pos not in restricted[key]:
            reason = "该起点违反已揭示位置或统计线索"
        elif pos in allowed and key not in allowed[pos]:
            reason = "起点候选的轮廓、品类或关联规则排除"
        elif not solver.fits_position(item, pos, owners, rows, cols):
            reason = "另一个已标记物品占用真品格位"
        else:
            continue
        errors.append({"row":pos[0], "col":pos[1], "item_id":key, "reason":reason,
                       "seen":marks.get(pos, {})})
    truth_positions = {(m["row"], m["col"]) for m in ground}
    extra = sorted(set(marks)-truth_positions)
    # With the candidate set already frozen, pin the known answer as a *witness*.
    # Full pins and exact item count prevent the solver from filling empty tail cells.
    whole = "incompatible"
    if not errors and not extra:
        probe = {"marks":ground,"clues":[{"id":"audit-answer-count","kind":"count","value":len(ground)}]}
        check = {**replay, "frames":[*frames, probe]}
        box = solver.Warehouse(check, len(frames), factorized=True)
        search = solver.inspection_solver(2)
        status = search.solve(box.model)
        whole = {cp_model.OPTIMAL:"compatible", cp_model.FEASIBLE:"compatible",
                 cp_model.INFEASIBLE:"incompatible", cp_model.UNKNOWN:"unknown"}[status]
    return {"excluded":errors, "extra_anchors":extra, "board":whole,
            "observed_origins":len(set(marks) & truth_positions), "actual_items":len(ground)}


def replay_prefixes(payload, reconstruct=False):
    """Yield one in-play prefix per archived commit. Settlement is never presented to the matchers."""
    source = payload["replay"]
    replay = {k:source[k] for k in ("complete","catalog","settings") if k in source}
    replay["frames"] = []
    later, turn, transition = [], 0, None
    if reconstruct:
        from .audit_transitions import TransitionReplay
        from .archive_outline import OutlineEvidence
        from .reveal_history import RecessHistory
        transition = TransitionReplay(payload["profile"],payload.get("templates", {}),replay)
        outlines = OutlineEvidence()
        recesses = RecessHistory()
    for frame in source["frames"]:
        if frame.get("phase") == "settlement":
            break
        current = source_frame(frame, later)
        picture = vision.decode_image(frame["image"]) if frame.get("image") else None
        visible_round = ye_screen.round_of(picture) if picture is not None else None
        recorded = frame.get("yeSkill",{}).get("currentRound")
        turn = max(turn, visible_round or 0, recorded or 0)
        replay["frames"].append(current)
        if reconstruct:
            outlines.observe(current,picture)
            transition.observe(current,picture)
            marks, _ = solver.load_state(replay["frames"],len(replay["frames"])-1)
            recesses.apply_archived_frame(current,picture,marks)
        yield replay,frame,turn,transition


def audit_match(payload, ground, reconstruct):
    rows, round_ends = [], {}
    last_signature, outcome, transition = None, None, None
    source = payload["replay"]
    items = solver.available_catalog({"catalog":source["catalog"]}, source.get("settings",{}))
    for replay,frame,turn,transition in replay_prefixes(payload, reconstruct):
        index = len(replay["frames"]) - 1
        try:
            marks, clues = solver.load_state(replay["frames"], index)
            signature = (repr(marks), repr(clues))
            if signature != last_signature:
                outcome = score(replay, ground, items)
                last_signature = signature
        except ValueError as exc:
            outcome = {"excluded":[], "board":"invalid", "error":str(exc), "actual_items":len(ground)}
            last_signature = None
        rows.append({"frame":frame.get("id"),"time":frame["time"],"phase":frame["phase"],
                     "round":turn or None, **outcome})
        round_ends[turn] = len(rows)-1
    return {"frames":rows, "round_ends":list(round_ends.values()),
            "transitions":transition.report() if reconstruct else {}}


def run(path, reconstruct=False):
    matches = []
    skipped = []
    for key, title, payload in complete_records(path):
        source = payload["replay"]
        final = source["frames"][-1] if source["frames"] else {}
        if not final.get("complete_board") or final.get("phase") != "settlement" or not valuation_samples.verified_sample(source):
            skipped.append({"id":key,"name":title,"reason":"缺少已核对完整结算盘面"})
            continue
        result = audit_match(payload, final["marks"], reconstruct)
        matches.append({"id":key,"name":title, **result})
        print(title,len(result["frames"]),flush=True)
    totals = Counter()
    for match in matches:
        seen = set()
        for row in match["frames"]:
            seen.update((e["row"],e["col"],e["item_id"]) for e in row["excluded"])
            totals["saved_frames"] += 1
            totals["frames_"+row["board"]] += 1
        totals["distinct_excluded_items"] += len(seen)
        for i in match["round_ends"]:
            row = match["frames"][i]
            totals["numbered_rounds" if row["round"] else "unnumbered_segments"] += 1
            totals["round_end_item_checks"] += row["actual_items"]
            totals["round_end_excluded"] += len(row["excluded"])
            totals["round_ends_"+row["board"]] += 1
            totals["round_end_unobserved_origins"] += row["actual_items"] - row.get("observed_origins",0)
    return {"matches":matches,"skipped":skipped,"counts":dict(totals)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reconstruct", action="store_true", help="用当前归属规则重放存档中的前后截图")
    args = parser.parse_args()
    result = run(args.library,args.reconstruct)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(result["counts"])
