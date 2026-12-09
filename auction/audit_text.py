"""Audit acquired card text at its original time, before comparing to the settlement."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from math import gcd

from . import audit_candidates, audit_rounds, live, solver, vision


def identity(clue):
    where = tuple(sorted((k, tuple(sorted(v))) for k, v in clue.get("where", {}).items()))
    return (
        clue["kind"],
        where,
        clue.get("metric"),
        clue.get("sample_metric"),
        clue.get("maximum"),
        str(clue.get("value")) if clue.get("value") is not None else None,
    )


def display(whole, denominator):
    return (Decimal(whole) / denominator).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def matches_answer(clue, ground):
    """Read the settlement only on the verification side of the test."""
    pool = [i for i in ground if solver.match(i, clue.get("where", {}))]
    price, area = sum(i["value"] for i in pool), sum(i["area"] for i in pool)
    kind = clue["kind"]
    if kind == "extreme":
        metric = clue["metric"]
        ranked = lambda i: solver.RARITIES.index(i[metric]) if metric == "rarity" else i[metric]
        peak = max(map(ranked, pool), default=None)
        if peak is None:
            return False
        if "maximum" in clue:
            level = solver.RARITIES.index(clue["maximum"]) if metric == "rarity" else clue["maximum"]
            if peak != level:
                return False
        return not clue.get("sample_metric") or any(
            ranked(i) == peak and i[clue["sample_metric"]] == clue["value"] for i in pool
        )
    if kind == "average":
        denominator = area if clue.get("metric") == "per_cell" else len(pool)
        return bool(denominator) and display(price, denominator) == Decimal(str(clue["value"]))
    return {"count": len(pool), "cells": area, "value": price}[kind] == clue["value"]


def global_counterexamples(items, clues, capacity):
    """Independent necessary conditions. An item that fails cannot occur at *any* origin.

    Denominators and integer totals are enumerated from the displayed decimal.
    Bounds and price gcd are an intentional relaxation of multiset reachability.
    """
    bans = defaultdict(set)
    by_scope = defaultdict(list)
    for clue in clues:
        if vision.body_fact(clue):
            by_scope[identity(clue)[1]].append(clue)
    for scope, rules in by_scope.items():
        pool = [i for i in items.values() if solver.match(i, dict(scope))]
        if not pool:
            continue
        counts = {r["value"] for r in rules if r["kind"] == "count"}
        areas = {r["value"] for r in rules if r["kind"] == "cells"}
        prices = {r["value"] for r in rules if r["kind"] == "value"}
        for rule in rules:
            if rule["kind"] == "extreme":
                metric = rule["metric"]
                level = lambda i: solver.RARITIES.index(i[metric]) if metric == "rarity" else i[metric]
                witnesses = [
                    i
                    for i in pool
                    if not rule.get("sample_metric") or i[rule["sample_metric"]] == rule["value"]
                ]
                if "maximum" in rule:
                    witnesses = [i for i in witnesses if i[metric] == rule["maximum"]]
                ceiling = max(map(level, witnesses), default=-1)
                bans["正文极值上限"].update(i["id"] for i in pool if level(i) > ceiling)
            if rule["kind"] not in ("average", "value", "cells"):
                continue
            per_cell = rule.get("metric") == "per_cell"
            by_area = rule["kind"] == "cells"
            if rule["kind"] != "average" and not counts:
                continue
            units = [i["area"] if per_cell else 1 for i in pool]
            costs = [i["area"] if by_area else i["value"] for i in pool]
            lo = min(zip(costs, units), key=lambda p: Decimal(p[0]) / p[1])
            hi = max(zip(costs, units), key=lambda p: Decimal(p[0]) / p[1])
            lattice = gcd(*costs) or 1
            totals = []
            for n in range(
                1, capacity + 1 if per_cell else capacity // min(i["area"] for i in pool) + 1
            ):
                if (areas if per_cell else counts) and n not in (areas if per_cell else counts):
                    continue
                if rule["kind"] == "average":
                    exact = Decimal(str(rule["value"])) * n
                    targets = [
                        v
                        for v in range(int(exact) - 1, int(exact) + 3)
                        if v >= 0 and display(v, n) == Decimal(str(rule["value"]))
                    ]
                    if prices:
                        targets = [v for v in targets if v in prices]
                else:
                    targets = [rule["value"]]
                totals.extend((n, target) for target in targets if target % lattice == 0)
            for item, u, c in zip(pool, units, costs):
                if any(
                    n >= u
                    and (cost - c) % lattice == 0
                    and lo[0] * (n - u) <= (cost - c) * lo[1]
                    and (cost - c) * hi[1] <= hi[0] * (n - u)
                    for n, cost in totals
                ):
                    continue
                bans[
                    (
                        "每格均价"
                        if per_cell
                        else "单件均价" if rule["kind"] == "average" else "件数联合总量"
                    )
                ].add(item["id"])
    return bans


def options(items, settings, marks, clues):
    rows, cols = solver.board_dimensions(settings)
    geometry = solver.inspection_geometry(items, marks, clues, rows, cols)
    return {
        (r, c): set(solver.cell_options(items, *geometry, rows, cols, r, c))
        for r in range(1, rows + 1)
        for c in range(1, cols + 1)
    }


def card_receipt(clue):
    return clue.get("source", {}).get("phase") in vision.PHASE_TEXT


def check_at_clicks(choices, bans):
    checks = {}
    for case, denied in bans.items():
        leaks = [(pos, i) for pos, ids in choices.items() for i in sorted(ids & denied)]
        checks[case] = {
            "forbidden_ids": len(denied),
            "leaked_cell_ids": len(leaks),
            "examples": leaks[:5],
        }
    return checks


def inspect_activation(replay, items, clue, truth_marks):
    """Check the first enforceable prefix. Freeze its facts before constructing test layouts."""
    index = len(replay["frames"]) - 1
    key = identity(clue)
    prior = {
        **replay,
        "frames": [
            {
                **frame,
                "clues": [
                    c for c in frame.get("clues", ()) if not vision.body_fact(c) or identity(c) != key
                ],
            }
            for frame in replay["frames"]
        ],
    }
    old_marks, old_clues = solver.load_state(prior["frames"], index)
    marks, clues = solver.load_state(replay["frames"], index)
    before = options(items, replay["settings"], old_marks, old_clues)
    after = options(items, replay["settings"], marks, clues)
    differences = [(len(ids - after[pos]), len(ids), pos) for pos, ids in before.items()]
    _, _, pos = max(differences)
    removed = sorted(before[pos] - after[pos])
    effects = {
        "excluded_cell_ids": sum(n for n, _, _ in differences),
        "cell": pos,
        "before": len(before[pos]),
        "after": len(after[pos]),
        "examples": removed[:5],
        "catalog_examples": [
            {k: items[i][k] for k in ("id", "value", "rarity", "category", "area")} for i in removed[:5]
        ],
    }
    rows, cols = solver.board_dimensions(replay["settings"])
    bans = global_counterexamples(items, clues, rows * cols)
    bounds = audit_candidates.score(items, replay["settings"], marks, clues)
    effects["immediate_checks"] = {
        "direct": bounds["counts"],
        "examples": bounds["examples"],
        "extended": check_at_clicks(after, bans),
    }
    if not truth_marks:
        return effects
    # One changed item in a copied settlement makes a concrete falsifiable counterexample.
    # Its shape, color and category are held fixed. The rest of this proposed board is
    # fixed only in these two witness checks, never in the live candidate computation.
    truth = [items[m["item_id"]] for m in truth_marks]
    earlier = [c for c in old_clues if vision.body_fact(c)]
    for i, (mark, original) in enumerate(zip(truth_marks, truth)):
        at = (mark["row"], mark["col"])
        if marks.get(at, {}).get("item_id"):
            continue
        for other in items.values():
            if (
                other["id"] == original["id"]
                or other["id"] not in before[at]
                or other["rarity"] != original["rarity"]
                or other["category"] != original["category"]
                or other["cells"] != original["cells"]
                or not solver.fits_mark(other, old_marks.get(at, {}))
            ):
                continue
            alternative = [*truth]
            alternative[i] = other
            if matches_answer(clue, alternative) or not all(
                matches_answer(c, alternative) for c in earlier
            ):
                continue
            pins = [
                {"row": m["row"], "col": m["col"], "item_id": item["id"]}
                for m, item in zip(truth_marks, alternative)
            ]
            baseline = audit_rounds.score(prior, pins, items)["board"]
            if baseline != "compatible":
                continue
            status = audit_rounds.score(replay, pins, items)["board"]
            effects["alternative_board"] = {
                "cell": at,
                "original": original["id"],
                "replacement": other["id"],
                "value_before": original["value"],
                "value_after": other["value"],
                "old_board": baseline,
                "new_board": status,
                "total": sum(j["value"] for j in alternative),
                "area": sum(j["area"] for j in alternative),
            }
            return effects
    return effects


def run_match(payload, readings, complete, *, reconstruct=False, evidence_at=None, observe_prefix=None):
    source = payload["replay"]
    items = solver.available_catalog(source, source.get("settings", {}))
    settings = source.get("settings", {})
    game = live.LiveRound(
        {
            "profile": payload["profile"],
            "templates": payload.get("templates", {}),
            "replay": {k: source[k] for k in ("catalog", "settings", "complete") if k in source},
        },
        {},
    )
    ground = source["frames"][-1]["marks"] if complete else []
    truth = [items[m["item_id"]] for m in ground]
    cache = {r["index"]: r for r in readings}
    cards, states = {}, {}
    frames, seen, previous = [], set(), {}
    old_signature = last_truth = None
    checked = set()
    rejected = set()
    for index, (replay, original, turn, transition) in enumerate(audit_rounds.replay_prefixes(payload,reconstruct)):
        frame = replay["frames"][-1]
        if evidence_at:
            extra = evidence_at.get(index + 1, {})
            frame["clues"] = [*frame["clues"], *extra.get("clues", ())]
            frame["marks"] = [*frame["marks"], *extra.get("marks", ())]
        # The prefix generator and the live entry point share this in-memory copy only.
        game.replay = replay
        marks, active = solver.load_state(replay["frames"], index)
        game.known_board = {p: dict(m) for p, m in marks.items()}
        active_keys = {identity(c) for c in active if vision.body_fact(c)}
        for clue in frame["clues"]:
            if card_receipt(clue):
                src = clue["source"]
                reparsed = vision.parse_stage_text(
                    clue.get("text", ""), payload["profile"]["clues"].get("match_terms")
                )
                observed = clue if vision.body_fact(clue) or len(reparsed) != 1 else reparsed[0]
                signature = (
                    identity(observed)
                    if vision.body_fact(observed)
                    else ("raw", "".join(clue.get("text", "").split()).rstrip(".。"))
                )
                key = (turn, src["phase"], src["card"], signature)
                row = cards.setdefault(
                    key,
                    {
                        "round": turn or None,
                        "phase": src["phase"],
                        "slot": src["card"],
                        "text": clue.get("text", ""),
                        "kind": observed["kind"],
                        "reads": [],
                        "archived": [],
                    },
                )
                row["archived"].append(
                    {
                        "frame": index + 1,
                        "frame_id": frame.get("id"),
                        "time": frame["time"],
                        "enabled": clue.get("enabled", True),
                        "kind": clue["kind"],
                    }
                )
                if vision.body_fact(observed):
                    row["fact"] = {
                        k: observed[k]
                        for k in ("kind", "metric", "sample_metric", "value", "maximum", "where")
                        if k in observed
                    }
                if not clue.get("enabled", True) and (clue.get("reviewed") or frame.get("reviewed")):
                    rejected.add(key)
                    row["reason"] = "此条归档线索已经人工停用"
                if vision.body_fact(clue) and clue.get("enabled", True):
                    row["adopted"] = "原归档已采用"
                    row.setdefault("adopted_at", frame["time"])
        observation = cache.get(index, {})
        if "cards" in observation:
            phase = observation["phase"]
            for card in observation["cards"]:
                slot, raw = card["card"], card["raw"]
                parsed = vision.observed_clues(
                    raw, {"phase": phase, "card": slot}, payload["profile"]["clues"].get("match_terms")
                )
                for clue in parsed:
                    hard = vision.body_fact(clue)
                    signature = (
                        identity(clue)
                        if hard
                        else ("raw", "".join(clue.get("text", "").split()).rstrip(".。"))
                    )
                    key = (turn, phase, slot, signature)
                    row = cards.setdefault(
                        key,
                        {
                            "round": turn or None,
                            "phase": phase,
                            "slot": slot,
                            "text": clue["text"],
                            "kind": clue["kind"],
                            "reads": [],
                            "archived": [],
                        },
                    )
                    stamp = {
                        "frame": index + 1,
                        "frame_id": frame.get("id"),
                        "at": observation["at"],
                        "digest": observation["digest"],
                        "raw": raw,
                    }
                    row["reads"].append(stamp)
                    prior = previous.get((phase, slot))
                    previous[phase, slot] = (
                        turn,
                        observation.get("round"),
                        stamp,
                        clue,
                        signature,
                        index,
                    )
                    if not hard:
                        continue
                    row["fact"] = {
                        k: clue[k]
                        for k in ("kind", "metric", "sample_metric", "value", "maximum", "where")
                        if k in clue
                    }
                    if key in rejected or signature in active_keys or signature in seen or not prior:
                        continue
                    old_turn, old_visible, old_stamp, first, sig, old_index = prior
                    gap = stamp["at"] - old_stamp["at"]
                    if (
                        old_turn != turn
                        or sig != signature
                        or old_stamp["digest"] == stamp["digest"]
                        or gap <= 0
                        or not (
                            (turn and old_visible == observation.get("round") == turn)
                            or (old_index == index - 1 and gap <= 2)
                        )
                    ):
                        continue
                    if any(cache.get(i, {}).get("phase") != phase for i in range(old_index + 1, index)):
                        continue
                    first_read = {
                        "phase": phase,
                        "phase_text": vision.PHASE_TEXT[phase],
                        "raw": first["raw"],
                        "warnings": [],
                        "clues": [first],
                    }
                    second_read = {**first_read, "raw": raw, "clues": [clue]}
                    addition = game.observe(first_read, second_read, None, frame["time"])
                    row["pair"] = [old_stamp["frame"], stamp["frame"]]
                    if not addition:
                        row.setdefault("reason", "重复条件或未采纳")
                        continue
                    assert replay["frames"].pop() is addition
                    accepted = [c for c in addition["clues"] if vision.body_fact(c) and c.get("enabled")]
                    if not accepted:
                        row["reason"] = "求解未能接受已复核正文"
                        continue
                    frame["clues"] = [*frame["clues"], *accepted]
                    marks, active = solver.load_state(replay["frames"], index)
                    row.update(adopted="新规则两张原图复核采用", adopted_at=frame["time"])
                    seen.add(signature)
                    active_keys.add(signature)
        marks, active = solver.load_state(replay["frames"], index)
        if observe_prefix is not None:
            observe_prefix(replay,index,turn,marks,active)
        for clue in frame["clues"]:
            if not (vision.body_fact(clue) and clue.get("enabled", True) and card_receipt(clue)):
                continue
            signature = identity(clue)
            if signature in checked:
                continue
            checked.add(signature)
            src = clue["source"]
            record = cards[(turn, src["phase"], src["card"], signature)]
            if complete or record.get("adopted", "").startswith("新规则"):
                record["delta"] = inspect_activation(replay, items, clue, ground)
        if complete:
            signature = (repr(marks), repr(active))
            if old_signature != signature:
                last_truth = audit_rounds.score(replay, ground, items)
                old_signature = signature
            frames.append(
                {
                    "index": index + 1,
                    "frame_id": frame.get("id"),
                    "round": turn or None,
                    "time": frame["time"],
                    "board": last_truth["board"],
                    "excluded": last_truth["excluded"],
                    "extra": last_truth.get("extra_anchors", []),
                }
            )
            states[turn] = (index, frame["time"], marks, active)
    cards = list(cards.values())
    for row in cards:
        if complete and row.get("fact"):
            row["truth_matches"] = matches_answer(row["fact"], truth)
        if row.get("adopted"):
            continue
        if row.get("reason"):
            continue
        if not row["reads"]:
            row["reason"] = "留存卡文；本次原图未独立读到同一正文"
        elif "fact" not in row:
            row["reason"] = "正文没有可独立采用的已支持数值条件，保留原文"
        elif "reason" not in row:
            row["reason"] = "缺少同轮同阶段同卡位的两次独立一致读数"
    ends = []
    for turn, (index, at, marks, active) in states.items():
        baseline = audit_candidates.score(items, settings, marks, active)
        bans = global_counterexamples(items, active, settings.get("rows", 10) * settings.get("cols", 12))
        possible = options(items, settings, marks, active) if any(bans.values()) else {}
        checks = check_at_clicks(possible, bans)
        ends.append(
            {
                "round": turn or None,
                "time": at,
                "frame": index + 1,
                "frame_id": frames[index]["frame_id"],
                "direct": baseline["counts"],
                "direct_examples": baseline["examples"],
                "checks": checks,
                "actual_checked": len(truth),
                "actual_excluded": len(frames[index]["excluded"]),
                "board": frames[index]["board"],
            }
        )
    return {"frames": frames, "rounds": ends, "cards": cards}
