"""Witnesses for a warehouse, with an optional price guide for choosing an example."""
from collections import defaultdict
from math import ceil, floor
from random import Random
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


def variant_pools(box):
    items = box.possible_items
    signatures = solver.clue_signatures(items.values(), box.clues)
    def family(item):
        return item["rarity"], item["category"], signatures[item["id"]]
    pools = defaultdict(list)
    for item in items.values():
        pools[family(item)].append(item)
    return family, pools


def guide_composition(model, box, reference):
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


def choose_price_variants(box, layout, weights):
    """Choose historical price quantiles among variants interchangeable under every clue."""
    items = box.possible_items
    family, pools = variant_pools(box)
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
        guide_composition(model, box, reference)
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


def sample_layouts(box, reference, weights, deadline):
    """Bounded multi-start search. Never apply the composition guide to proofs."""
    model = box.model.clone()
    guide_composition(model, box, reference)
    family, pools = variant_pools(box)
    options = {}
    samples = set()
    totals = []
    fallback = False
    seeds = 0
    for attempt in range(9):
        remaining = deadline - perf_counter()
        if remaining <= .01 or seeds == 8:
            break
        # A second, parallel attempt is reserved for a slow first witness.
        retry = attempt > 0 and not seeds
        search = solver.configured_solver(remaining if retry else min(remaining, 2.5),
                                          workers=3 if retry else 1)
        cfg = search.parameters
        cfg.random_seed = 7321 + attempt * 137
        cfg.randomize_search = True
        cfg.permute_variable_randomly = True
        cfg.permute_presolve_constraint_order = True
        status = search.solve(model)
        if status == cp_model.INFEASIBLE:
            if seeds:
                break
            if fallback:
                return {"status":"INFEASIBLE"}
            model = box.model.clone()
            fallback = True
            continue
        if status == cp_model.UNKNOWN:
            continue
        if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            return {"status":search.status_name(status)}
        layout = box.layout(search)
        rng = Random(195031 + seeds * 1009)
        seeds += 1
        # Interchange only identical footprints with the same response to
        # every selector, numerical metric and grade/category restriction.
        variants = []
        for p in layout:
            pos = p["row"], p["col"]
            item = box.possible_items[p["id"]]
            if box.marks.get(pos, {}).get("item_id"):
                choices = [item] * 24
            else:
                key = pos in box.observed_origins, family(item)
                if key not in options:
                    candidates = sorted(pools[key[1]], key=lambda i:i["id"])
                    prior = weights[0 if key[0] else 1]
                    options[key] = candidates, [prior[i["id"]] for i in candidates]
                candidates, mass = options[key]
                choices = rng.choices(candidates, weights=mass, k=24)
            variants.append((pos, choices))
        for draw in range(24):
            signature = tuple(sorted((pos, choices[draw]["id"]) for pos, choices in variants))
            if signature not in samples:
                samples.add(signature)
                totals.append(sum(choices[draw]["value"] for _,choices in variants))
        if not box.placements:
            break
        variables = [p.var for p in box.placements]
        model.add_forbidden_assignments(variables, [[int(search.boolean_value(v)) for v in variables]])
    if not totals:
        return {"status":"UNKNOWN"}
    totals.sort()
    return {"status":"SAMPLED", "count":len(totals), "seeds":seeds, "composition_fallback":fallback,
            "min":totals[0], "max":totals[-1],
            **{f"p{q}":totals[round((len(totals)-1)*q/100)] for q in (25,50,75)}}
