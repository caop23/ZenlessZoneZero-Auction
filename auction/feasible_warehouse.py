"""Witnesses for a warehouse, with an optional price guide for choosing an example."""
from collections import defaultdict
from math import ceil, floor
from time import perf_counter

from ortools.sat.python import cp_model
from . import solver


def hidden_cells(box, selector):
    """Cells of matching items whose origins are outside the observed anchors."""
    total = sum(t.item["area"] * t.amount for t in box.inventory if solver.match(t.item, selector))
    located = sum(p.item["area"] * p.var for pos in box.observed_origins for p in box.at[pos]
                  if solver.match(p.item, selector))
    return total - located


def check_hidden_grade(replay, index, grade, seconds):
    if grade not in solver.RARITIES:
        raise ValueError("品质须为 C、B、A、S 或 Z")
    box = solver.Warehouse(replay, index, factorized=True, exact_items=True)
    selector = {"rarities":[grade]}
    return {label: find_layout(box, seconds/2, hidden=(selector, low, high))
            for label, low, high in (("present", 1, box.capacity), ("absent", 0, 0))}


def choose_price_variants(box, layout, weights):
    """Choose historical price quantiles among variants interchangeable under every clue."""
    items = box.possible_items
    signatures = solver.clue_signatures(items.values(), box.clues)
    def family(item):
        return item["rarity"], item["category"], signatures[item["id"]]
    pools = defaultdict(list)
    for item in items.values():
        pools[family(item)].append(item)
    groups = defaultdict(list)
    for p in layout:
        pos = p["row"], p["col"]
        if not box.marks.get(pos, {}).get("item_id"):
            groups[pos in box.observed_origins, family(items[p["id"]])].append(p)
    for (located, key), placements in groups.items():
        candidates = sorted(pools[key], key=lambda i:(i["value"],i["id"]))
        prior = weights[0 if located else 1]
        mass = sum(prior[i["id"]] for i in candidates)
        index = 0
        cumulative = prior[candidates[0]["id"]]
        for rank,p in enumerate(placements):
            target = mass * (rank+.5)/len(placements)
            while cumulative < target and index+1 < len(candidates):
                index += 1
                cumulative += prior[candidates[index]["id"]]
            item = candidates[index]
            p.update(id=item["id"], value=item["value"])


def find_layout(box, seconds, *, reference=None, hidden=None, weights=None):
    """An unrestricted query can prove exclusions; price-guided queries only certify witnesses."""
    start = perf_counter()
    model = box.model.clone()
    if hidden is not None:
        selector, minimum, maximum = hidden
        qty = hidden_cells(box, selector)
        model.add(qty >= minimum)
        model.add(qty <= maximum)
    if reference:
        # Use only the inventory composition as a guide, with no price target.
        by_grade = {g["rarity"]:g["items"] for g in reference["by_rarity"]}
        for grade in solver.RARITIES:
            count = by_grade.get(grade, 0)
            qty = sum(t.amount for t in box.inventory if t.item["rarity"] == grade)
            model.add_linear_constraint(qty, max(0,floor(count)-1), ceil(count)+1)
        cells = round(reference["cells"])
        model.add_linear_constraint(sum(box.fill), max(0,cells-2), min(box.capacity,cells+2))
        count = round(reference["items"])
        model.add_linear_constraint(sum(t.amount for t in box.inventory), max(0,count-2), count+2)
    # Single-worker search selects a reproducible estimate when the inputs
    # are unchanged. Existence checks may use parallel search for a witness.
    search = solver.configured_solver(max(.001, seconds - (perf_counter()-start)), workers=1 if reference else 4)
    status = search.solve(model)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        if reference and status == cp_model.INFEASIBLE:
            # A mismatch to the soft composition guide is not a hard conflict.
            left = seconds - (perf_counter()-start)
            if left > .01:
                example = find_layout(box, left, hidden=hidden, weights=weights)
                if "layout" in example:
                    example["composition_fallback"] = True
                return example
            return {"status":"UNKNOWN"}
        return {"status":search.status_name(status)}
    layout = box.layout(search)
    assert sum(p["value"] for p in layout) == search.value(box.total)
    if weights is not None:
        choose_price_variants(box, layout, weights)
    total = sum(p["value"] for p in layout)
    located = sum(p["value"] for p in layout if (p["row"],p["col"]) in box.observed_origins)
    by_grade = []
    for grade in solver.RARITIES:
        group = [p for p in layout if p["rarity"] == grade]
        if group:
            by_grade.append({"rarity":grade, "items":len(group), "cells":sum(len(p["cells"]) for p in group),
                             "value":sum(p["value"] for p in group)})
    return {"status":"ESTIMATED", "value":total, "known_value":located, "hidden_value":total-located,
            "by_rarity":by_grade, "items":len(layout), "cells":sum(g["cells"] for g in by_grade),
            "layout":layout}
