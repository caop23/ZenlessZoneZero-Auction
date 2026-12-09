"""Audit impossible candidate IDs still offered by the fast board preview at each round end.

python -m auction.audit_candidates --library .runtime/auction-lab-library.sqlite3 --output candidate-audit.json
"""

import argparse
from collections import Counter
import json
from pathlib import Path

from . import audit_rounds, solver, valuation_samples


def confirmed_minimums(clue, marks, items):
    """A lower bound based only on independently marked item origins in the scope."""
    costs = {}
    for pos, mark in marks.items():
        facts = {**mark, **items.get(mark.get("item_id"), {})}
        area = facts.get("area")
        if area is None and facts.get("cells"):
            area = len(facts["cells"])
        if area is None and facts.get("width") and facts.get("height"):
            # The two dimensions alone do not imply a solid rectangular footprint.
            areas = {i["area"] for i in items.values() if i["width"]==facts["width"] and i["height"]==facts["height"]}
            if len(areas)==1:
                area = next(iter(areas))
        facts["area"] = area
        if all(facts.get(solver.SELECTOR_FIELDS[k]) in values for k,values in clue.get("where",{}).items()):
            costs[pos] = {"count":1, "cells":area or 1, "value":facts.get("value",0)}[clue["kind"]]
    return sum(costs.values()), costs


def score(items, settings, marks, clues):
    numeric = [c for c in clues if c["kind"] in ("count","cells","value")]
    if not numeric:
        return {"numeric":0,"counts":{},"examples":[]}
    rules = [(c,*confirmed_minimums(c,marks,items)) for c in numeric]
    bounds = {}
    for item in items.values():
        bounds[item["id"]] = [
            (clue, already, known, {"count":1,"cells":item["area"],"value":item["value"]}[clue["kind"]])
            for clue, already, known in rules if solver.match(item,clue.get("where",{}))]
    rows,cols = solver.board_dimensions(settings)
    geometry = solver.inspection_geometry(items,marks,clues,rows,cols)
    counts,examples = Counter(), []
    example_keys = set()
    for r in range(1, rows+1):
        for c in range(1, cols+1):
            options = solver.cell_options(items,*geometry,rows,cols,r,c)
            counts["shown"] += len(options)
            for identifier, origins in options.items():
                for clue,already,known,cost in bounds[identifier]:
                    limit = solver.nonnegative_int(clue["value"])
                    # The proposed item replaces the previous minimum at its own origin.
                    # Count the clicked ID only if every offered origin violates the *same* clue.
                    if any(already-known.get(p,0)+cost <= limit for p in origins):
                        continue
                    reason = "direct" if cost > limit else "combined"
                    counts[reason] += 1
                    counts[clue["kind"]] += 1
                    case = (reason,clue["kind"])
                    if case not in example_keys:
                        example_keys.add(case)
                        examples.append({"cell":[r,c],"item":solver.item_summary(items[identifier]),
                                         "origins":origins,"reason":reason,"clue":clue,
                                         "minimum_with_candidate":min(already-known.get(p,0)+cost for p in origins)})
                    break
    return {"numeric":len(numeric),"counts":dict(counts),"examples":examples}


def run(library):
    rounds = []
    skipped = []
    for key,title,payload in audit_rounds.complete_records(library):
        replay = payload["replay"]
        frames = replay["frames"]
        if not frames or not frames[-1].get("complete_board") or not valuation_samples.verified_sample(replay):
            skipped.append(key)
            continue
        states = {}
        for prefix,frame,turn,_ in audit_rounds.replay_prefixes(payload):
            marks,clues = solver.load_state(prefix["frames"],len(prefix["frames"])-1)
            states[turn] = (frame, marks, clues)
        items = solver.available_catalog(replay,replay["settings"])
        for turn,(frame,marks,clues) in states.items():
            rounds.append({"match":key,"title":title,"turn":turn or None,"frame":frame["id"],
                           "time":frame["time"],**score(items,replay["settings"],marks,clues)})
    totals = sum((Counter(r["counts"]) for r in rounds),Counter())
    failures = [r for r in rounds if r["counts"].get("direct",0)+r["counts"].get("combined",0)]
    return {"rounds":rounds,"skipped":skipped,"counts":dict(totals),"rounds_checked":len(rounds),
            "rounds_with_numeric":sum(bool(r["numeric"]) for r in rounds),"rounds_with_leaks":len(failures),
            "matches_with_leaks":len({r["match"] for r in failures})}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    result = run(args.library)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    print({k:v for k,v in result.items() if k not in ("rounds","skipped")})
