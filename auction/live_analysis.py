"""Compare the accepted facts behind live estimates without searching the board."""

from collections import defaultdict

from . import solver


def facts(replay, index):
    marks, clues = solver.load_state(replay["frames"], index)
    requirements = set()
    denied = defaultdict(set)
    allowed = {}
    nonempty = set()
    already_nonempty = set()
    if int(replay.get("settings", {}).get("min_items", 1)) > 0 or marks:
        already_nonempty.add(())
    board = None
    for clue in clues:
        kind = clue["kind"]
        if kind == "note":
            continue
        scope = tuple(sorted((k, tuple(sorted(set(v)))) for k, v in clue.get("where", {}).items()))
        targets = frozenset(map(tuple, clue.get("targets", ())))
        if kind in ("all", "reveal"):
            for pos in targets:
                marks.setdefault(pos, {})
                if scope and not all(marks[pos].get(solver.SELECTOR_FIELDS[key]) in values for key,values in scope):
                    requirements.add(("at", pos, scope))
            if clue.get("excluded_anchors"):
                for name in scope[0][1]:
                    key = name if scope[0][0]=="categories" else ("rarity",name)
                    denied[key].update(map(tuple, clue["excluded_anchors"]))
            origins = None
            if "possible_anchors" in clue:
                origins = set(map(tuple,clue["possible_anchors"]))
            elif kind=="all" and solver.nonnegative_int(clue["value"]) == len(targets):
                origins = targets
            if origins is not None:
                if len(scope)==1 and scope[0][0]=="categories":
                    if board is None:
                        rows,cols = solver.board_dimensions(replay.get("settings",{}))
                        board = {(r,c) for r in range(1,rows+1) for c in range(1,cols+1)}
                    for category in scope[0][1]:
                        denied[category].update(board-origins)
                else:
                    allowed[scope] = origins if scope not in allowed else allowed[scope] & origins
            if kind == "reveal":
                continue
            kind = "count"
        value = clue.get("value")
        if kind == "average":
            value = solver.cents(value)
        elif kind in ("count", "value", "cells"):
            value = solver.nonnegative_int(value)
        if kind == "extreme" and not targets and not clue.get("sample_metric") and "maximum" not in clue:
            nonempty.add(scope)
            continue
        if kind in ("extreme","average") or targets or kind in ("count","cells","value") and value > 0:
            already_nonempty.add(scope)
            already_nonempty.add(())
        requirements.add((kind, scope, value, clue.get("metric"), clue.get("sample_metric"), clue.get("maximum"),
                          targets if kind == "extreme" else None))
    for scope in nonempty - already_nonempty:
        if not any(all(mark.get("item_id" if field=="ids" else solver.SELECTOR_FIELDS[field]) in values
                       for field,values in scope) for mark in marks.values()):
            requirements.add(("nonempty", scope))
    for pos, attrs in marks.items():
        for category in attrs.pop("excluded_categories", ()):
            denied[category].add(pos)
    for category, positions in denied.items():
        field,value = category if isinstance(category,tuple) else ("category",category)
        positions.difference_update(pos for pos,m in marks.items() if m.get(field) and m[field]!=value)
    bans = {cat:positions for cat,positions in denied.items() if positions}
    groups = {(turn,frozenset(group)) for turn,group in solver.category_links(clues)}
    return marks, requirements, bans, allowed, groups
