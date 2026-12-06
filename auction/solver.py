"""Hard valuation constraints for a replayed auction."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from math import ceil, floor, gcd
from time import perf_counter

from ortools.sat.python import cp_model

from .linear_bounds import packing_bounds
from .price_lattice import counts_for_value, reachable_pairs


RARITIES = ("C", "B", "A", "S", "Z")
MARK_FIELDS = {"item_id": "id", "rarity": "rarity", "category": "category",
               "width": "width", "height": "height"}
SELECTOR_FIELDS = {"ids": "id", "categories": "category", "rarities": "rarity", "areas": "area",
                   "values": "value", "widths": "width", "heights": "height"}


def cents(value):
    number = Decimal(str(value).replace(",", ""))
    scaled = number * 100
    if not scaled.is_finite() or scaled < 0 or scaled != scaled.to_integral_value():
        raise ValueError("均价应为非负数，最多两位小数")
    return int(scaled)


def average_pairs(displayed, max_count, prices):
    """Round half up to cents, with integer totals on the catalog price lattice."""
    m = cents(displayed)
    unit = gcd(*prices) or 1
    cheapest, dearest = min(prices, default=0), max(prices, default=0)
    pairs = []
    for count in range(1, max_count + 1):
        lo = max(0, -(-((2 * m - 1) * count) // (200 * unit)))
        hi = ((2 * m + 1) * count - 1) // (200 * unit)
        if prices:
            lo = max(lo, -(-(cheapest * count) // unit))
            hi = min(hi, (dearest * count) // unit)
        pairs.extend((count, total * unit) for total in range(lo, hi + 1))
    return list(reachable_pairs(pairs, prices))


def item_cells(item):
    if "cells" in item:
        cells = tuple(sorted({tuple(cell) for cell in item["cells"]}))
    else:
        cells = tuple((r, c) for r in range(int(item["height"])) for c in range(int(item["width"])))
    if (0, 0) not in cells or any(r < 0 or c < 0 for r, c in cells):
        raise ValueError(f"图鉴 {item.get('id')} 的格形应包含左上锚点 (0, 0)，偏移必须非负")
    return cells


def match(item, selector):
    unknown = selector.keys() - SELECTOR_FIELDS.keys()
    if unknown:
        raise ValueError(f"未知筛选字段 {', '.join(sorted(unknown))}")
    return all(item[SELECTOR_FIELDS[key]] in allowed for key, allowed in selector.items())


def load_state(frames, index):
    """Compose confirmed deltas in timeline order. Corrections edit the source frame."""
    anchors = {}
    clues = {}
    for frame in frames[:index + 1]:
        for mark in frame.get("marks", []):
            anchor = (int(mark["row"]), int(mark["col"]))
            dest = anchors.setdefault(anchor, {})
            for key in ("rarity", "category", "width", "height", "item_id", "cells"):
                value = mark.get(key)
                if value in (None, ""):
                    continue
                if key in dest and dest[key] != value:
                    raise ValueError(f"R{anchor[0]} C{anchor[1]} 的 {key} 在不同定帧中冲突")
                dest[key] = value
        for clue in frame.get("clues", []):
            if not clue.get("enabled", True):
                continue
            key = str(clue.get("id") or (len(clues), index))
            if key in clues and clue != clues[key]:
                raise ValueError(f"线索 ID {key} 在不同定帧中冲突")
            clues[key] = clue
    return anchors, list(clues.values())


def area_bounds(items, capacity, minimum, exact):
    """An unbounded knapsack relaxation used even if spatial search times out."""
    cheapest, dearest = {}, {}
    for item in items:
        area, value = item["area"], item["value"]
        cheapest[area] = min(cheapest.get(area, value), value)
        dearest[area] = max(dearest.get(area, value), value)
    lows, highs = [0], [0]
    for cells in range(1, capacity + 1):
        lo = [lows[cells-a] + v for a, v in cheapest.items() if a <= cells and lows[cells-a] is not None]
        hi = [highs[cells-a] + v for a, v in dearest.items() if a <= cells and highs[cells-a] is not None]
        lows.append(min(lo, default=None))
        highs.append(max(hi, default=None))
    allowed = [n for n in range(minimum, capacity + 1) if lows[n] is not None and (not exact or exact == {n})]
    if not allowed:
        return 0, capacity * max(dearest.values())
    return min(lows[n] for n in allowed), max(highs[n] for n in allowed)


@dataclass
class Placement:
    item: dict
    row: int
    col: int
    cells: tuple
    var: object


@dataclass
class InventoryTerm:
    item: dict
    amount: object
    present: object = None

    def presence(self, model):
        if self.present is None:
            self.present = model.new_bool_var("item_present")
            model.add(self.amount >= 1).only_enforce_if(self.present)
            model.add(self.amount == 0).only_enforce_if(self.present.Not())
        return self.present


def fits_mark(item, mark):
    if any(key in mark and mark[key] != item[attr] for key, attr in MARK_FIELDS.items()):
        return False
    return "cells" not in mark or item_cells(mark) == item["cells"]


def board_dimensions(settings):
    rows, cols = int(settings.get("rows", 10)), int(settings.get("cols", 12))
    if rows < 1 or cols < 1 or rows * cols > 120:
        raise ValueError("棋盘尺寸必须为正，首版最多 120 格")
    return rows, cols


def available_catalog(replay, settings):
    exclude = settings.get("exclude", {})
    seen, items = set(), {}
    for source in replay.get("catalog", []):
        item = dict(source)
        item["id"] = str(item["id"]).strip()
        if not item["id"] or item["id"] in seen:
            raise ValueError(f"图鉴 ID 为空或重复 {item['id']!r}")
        seen.add(item["id"])
        item["cells"] = item_cells(item)
        item["height"] = max(r for r, _ in item["cells"]) + 1
        item["width"] = max(c for _, c in item["cells"]) + 1
        item["area"] = len(item["cells"])
        value = Decimal(str(item["value"]))
        if not value.is_finite() or value < 0 or value != value.to_integral_value() or value > 10**10:
            raise ValueError(f"图鉴 {item['id']} 的价格应为 0 至 100 亿之间的整数")
        item["value"] = int(value)
        if item["rarity"] not in RARITIES or not str(item["category"]).strip():
            raise ValueError(f"图鉴 {item['id']} 缺少有效品类或品质")
        if not exclude or not match(item, exclude):
            items[item["id"]] = item
    if not items:
        raise ValueError("求解需要有效图鉴，开局排除项也可能移除了全部候选")
    return items


def required_geometry(items, marks, rows, cols):
    owners = {anchor: {anchor} for anchor in marks}
    options = {}
    by_mark = {}
    by_space = {}
    for anchor, mark in marks.items():
        r, c = anchor
        if not (1 <= r <= rows and 1 <= c <= cols):
            raise ValueError(f"标记超出棋盘 R{r} C{c}")
        attributes = tuple((key, mark[key]) for key in MARK_FIELDS if key in mark)
        shape = item_cells(mark) if "cells" in mark else None
        key = (attributes, shape)
        if key not in by_mark:
            matches = [item for item in items.values() if fits_mark(item, mark)]
            by_mark[key] = (matches, max((item["height"] for item in matches), default=0),
                            max((item["width"] for item in matches), default=0))
        matches, max_height, max_width = by_mark[key]
        height, width = min(rows-r+1, max_height), min(cols-c+1, max_width)
        available = (key, height, width)
        if available not in by_space:
            candidates = [item for item in matches if item["height"] <= height and item["width"] <= width]
            shapes = {item["cells"] for item in candidates}
            forced = set.intersection(*(set(shape) for shape in shapes)) if shapes else set()
            by_space[available] = candidates, forced
        candidates, forced = by_space[available]
        options[anchor] = candidates
        for dr, dc in forced:
            owners.setdefault((r + dr, c + dc), set()).add(anchor)
    return owners, options


def fits_position(item, anchor, owners, rows, cols):
    r, c = anchor
    return (1 <= r <= rows - item["height"] + 1 and 1 <= c <= cols - item["width"] + 1
            and all((r + dr, c + dc) not in owners or owners[(r + dr, c + dc)] == {anchor}
                    for dr, dc in item["cells"]))


class Warehouse:
    def __init__(self, replay, index, *, compact=False, factorized=False):
        self.model = cp_model.CpModel()
        settings = replay.get("settings", {})
        self.rows, self.cols = board_dimensions(settings)
        self.capacity = self.rows * self.cols
        self.marks, clues = load_state(replay.get("frames", []), index)
        self.price_clues = sum(clue["kind"] in {"average", "value"} for clue in clues)
        self.at = {coordinate: [] for coordinate in self.marks}
        self.cover = {(r, c): [] for r in range(1, self.rows + 1) for c in range(1, self.cols + 1)}
        self.placements = []
        self.price_pairs = []
        self.ignored_clues = []
        self.possible_items = available_catalog(replay, settings)
        self.clue_ids = {}
        self.required_owners, marked = required_geometry(self.possible_items, self.marks, self.rows, self.cols)
        targets = {self._anchor(pos) for clue in clues if clue["kind"] in {"all", "reveal", "extreme"}
                   for pos in clue.get("targets", [])}
        self.targets = {anchor: [] for anchor in targets}
        self.anonymous = defaultdict(list)
        self.quantities = defaultdict(list)
        self.inventory = []
        self._place(marked, clues if compact or factorized else None, factorized)
        self.fill = [self.model.new_bool_var(f"filled_{r}_{c}") for r, c in self.cover]
        for entries, filled in zip(self.cover.values(), self.fill):
            self.model.add(sum(p.var for p in entries) == filled)
        if settings.get("prefix", True):
            for before, after in zip(self.fill, self.fill[1:]):
                self.model.add(before >= after)
        for entries in self.at.values():
            self.model.add(sum(p.var for p in entries) == 1)
        min_items = int(settings.get("min_items", 1))
        if not 0 <= min_items <= self.capacity:
            raise ValueError("最少件数须在棋盘容量以内")
        if min_items:
            self.model.add(sum(term.amount for term in self.inventory) >= min_items)
        self.total = sum(term.item["value"] * term.amount for term in self.inventory)
        extent = max(((r - 1) * self.cols + c for r, c in self.marks), default=0)
        occupied = max(min_items, extent if settings.get("prefix", True) else len(self.marks))
        exact = {int(clue["value"]) for clue in clues if clue["kind"] == "cells" and not clue.get("where")}
        low, high = area_bounds(self.possible_items.values(), self.capacity, occupied, exact)
        anchor_min = sum(min((p.item["value"] for p in entries), default=0) for entries in self.at.values())
        self.relaxation = (max(low, anchor_min), high) if anchor_min <= high else (low, high)
        for i, clue in enumerate(clues, 1):
            flag = self.model.new_bool_var(f"clue_{i}")
            label = clue.get("id", f"#{i}")
            self.clue_ids[flag.index] = str(label)
            self.model.add_assumption(flag)
            self._clue(clue, flag)

    def _place(self, marked_candidates, compact_clues, factorized):
        all_items = list(self.possible_items.values())
        self.anchor_counts = {}
        self.signatures = signatures = None if compact_clues is None else clue_signatures(all_items, compact_clues)
        unmarked = all_items if signatures is None else value_extremes(all_items, signatures)
        by_shape = defaultdict(list)
        if factorized:
            for item in unmarked:
                by_shape[item["cells"]].append(item)
        shapes = [group[0] for group in by_shape.values()]
        for anchor in self.cover:
            r, c = anchor
            anonymous = factorized and anchor not in self.at and anchor not in self.targets
            items = shapes if anonymous else marked_candidates.get(anchor, unmarked)
            items = [item for item in items if fits_position(item, anchor, self.required_owners, self.rows, self.cols)]
            if anchor in self.at:
                self.anchor_counts[f"{r},{c}"] = len(items)
                if signatures is not None:
                    items = value_extremes(items, signatures)
            for item in items:
                cells = tuple((r + dr, c + dc) for dr, dc in item["cells"])
                p = Placement(item, r, c, cells, self.model.new_bool_var(f"p{len(self.placements)}"))
                self.placements.append(p)
                if anonymous:
                    self.anonymous[item["cells"]].append(p)
                else:
                    self.inventory.append(InventoryTerm(item, p.var, p.var))
                if anchor in self.at:
                    self.at[anchor].append(p)
                if anchor in self.targets:
                    self.targets[anchor].append(p)
                for cell in cells:
                    self.cover[cell].append(p)
        for shape, positions in self.anonymous.items():
            for item in by_shape[shape]:
                amount = self.model.new_int_var(0, min(len(positions), self.capacity // item["area"]), "quantity")
                term = InventoryTerm(item, amount)
                self.inventory.append(term)
                self.quantities[shape].append(term)
            self.model.add(sum(term.amount for term in self.quantities[shape]) == sum(p.var for p in positions))

    def _clue(self, clue, flag):
        kind = clue["kind"]
        if kind == "note":
            self.ignored_clues.append(clue.get("text", ""))
            return
        selector = clue.get("where", {})
        entries = [term for term in self.inventory if match(term.item, selector)]
        if kind in NUMERIC_CLUES:
            pairs = constrain_inventory(self.model, clue, flag, [(term.item, term.amount) for term in entries],
                                        self.capacity)
            if pairs is not None:
                self.price_pairs.append({"id": clue.get("id"), "pairs": pairs})
            if kind == "all":
                for position in clue.get("targets", []):
                    self.model.add(sum(p.var for p in self._target_options(position, selector)) == 1).only_enforce_if(flag)
            return
        if kind == "extreme":
            metric = clue["metric"]
            if metric not in {"area", "value", "rarity"}:
                raise ValueError(f"未知最高值指标 {metric}")
            def score(item):
                return RARITIES.index(item["rarity"]) if metric == "rarity" else item[metric]
            ceiling = max((score(term.item) for term in entries), default=0)
            limit = self.model.new_int_var(0, ceiling, f"max_{metric}")
            self.model.add(sum(term.amount for term in entries) >= 1).only_enforce_if(flag)
            for term in entries:
                self.model.add(limit >= score(term.item)).only_enforce_if([flag, term.presence(self.model)])
            measured = clue.get("sample_metric")
            if measured:
                if measured not in {"value", "area"} or type(clue.get("value")) is not int:
                    raise ValueError("极值样本需要价值或占格数及其整数读数")
                if len(clue.get("targets", [])) > 1:
                    raise ValueError("单件极值样本最多关联一个位置")
                witnesses = []
                by_score = {}
                for term in entries:
                    if term.item[measured] == clue["value"]:
                        by_score.setdefault(score(term.item), []).append(term.presence(self.model))
                for level, choices in by_score.items():
                    witness = self.model.new_bool_var("measured_extreme")
                    self.model.add(limit == level).only_enforce_if(witness)
                    self.model.add_bool_or(choices).only_enforce_if(witness)
                    witnesses.append(witness)
                self.model.add_bool_or(witnesses).only_enforce_if(flag)
            for position in clue.get("targets", []):
                candidates = [p for p in self._target_options(position, selector)
                              if not measured or p.item[measured] == clue["value"]]
                self.model.add(sum(p.var for p in candidates) == 1).only_enforce_if(flag)
                for p in candidates:
                    self.model.add(limit == score(p.item)).only_enforce_if([flag, p.var])
            return
        if kind == "reveal":
            for position in clue.get("targets", []):
                self.model.add(sum(p.var for p in self._target_options(position, selector)) == 1).only_enforce_if(flag)
            return
        raise ValueError(f"未知线索类型 {kind}")

    def _anchor(self, position):
        r, c = map(int, position)
        if (r, c) not in self.cover:
            raise ValueError(f"线索坐标超出棋盘 R{r} C{c}")
        return r, c

    def _target_options(self, position, selector):
        return [p for p in self.targets[self._anchor(position)] if match(p.item, selector)]

    def describe(self, placement, item=None):
        item = item or placement.item
        return {"id": item["id"], "category": item["category"], "rarity": item["rarity"],
                "value": item["value"], "row": placement.row, "col": placement.col, "cells": placement.cells,
                "width": item["width"], "height": item["height"]}

    def layout(self, search):
        hidden = {}
        for shape, terms in self.quantities.items():
            chosen = (p for p in self.anonymous[shape] if search.boolean_value(p.var))
            for term in terms:
                for _ in range(search.value(term.amount)):
                    hidden[next(chosen).var.index] = term.item
        return [self.describe(p, hidden.get(p.var.index))
                for p in self.placements if search.boolean_value(p.var)]


NUMERIC_CLUES = {"count", "cells", "value", "all", "average"}


def nonnegative_int(value):
    number = int(value)
    if Decimal(str(value)) != number or number < 0:
        raise ValueError("件数、占格数及总值须为非负整数")
    return number


def constrain_inventory(model, clue, flag, entries, capacity):
    count = sum(var for _, var in entries)
    kind = clue["kind"]
    if kind in {"count", "all", "cells"}:
        number = nonnegative_int(clue["value"])
        metric = sum(item["area"] * var for item, var in entries) if kind == "cells" else count
        model.add(metric == number).only_enforce_if(flag)
        return None
    prices = {item["value"] for item, _ in entries}
    unit = gcd(*prices) or 1
    value = sum((item["value"] // unit) * var for item, var in entries)
    max_count = capacity // min((item["area"] for item, _ in entries), default=capacity + 1)
    if kind == "value":
        number = nonnegative_int(clue["value"])
        counts = counts_for_value(number, max_count, prices)
        if not counts:
            model.add_bool_or([]).only_enforce_if(flag)
        else:
            model.add(value == number // unit).only_enforce_if(flag)
            model.add_linear_expression_in_domain(count, cp_model.Domain.from_values(counts)).only_enforce_if(flag)
        return None
    pairs = average_pairs(clue["value"], max_count, prices)
    if not pairs:
        model.add_bool_or([]).only_enforce_if(flag)
        return pairs
    n = model.new_int_var(0, max_count, "group_count")
    v = model.new_int_var(0, max_count * (max(prices) // unit), "group_value")
    model.add(n == count)
    model.add(v == value)
    model.add_linear_expression_in_domain(n, cp_model.Domain.from_values([n for n, _ in pairs])).only_enforce_if(flag)
    model.add_linear_expression_in_domain(v, cp_model.Domain.from_values([v // unit for _, v in pairs])).only_enforce_if(flag)
    first_count, first_value = pairs[0]
    if all(total * first_count == first_value * quantity for quantity, total in pairs):
        factor = gcd(first_count * unit, first_value)
        model.add((first_count * unit // factor) * v == (first_value // factor) * n).only_enforce_if(flag)
    else:
        displayed = cents(clue["value"])
        model.add(200 * unit * v >= (2 * displayed - 1) * n).only_enforce_if(flag)
        model.add(200 * unit * v <= (2 * displayed + 1) * n - 1).only_enforce_if(flag)
    return pairs


def clue_signatures(items, clues):
    """Items of one shape may share a variable when every clue sees the same thing."""
    selectors = []
    for clue in clues:
        if clue["kind"] == "note":
            continue
        metrics = ("value",) if clue["kind"] in {"average", "value"} else ()
        if clue["kind"] == "extreme":
            metrics = tuple(key for key in (clue.get("metric"), clue.get("sample_metric")) if key)
        selectors.append((clue.get("where", {}), metrics))
    return {item["id"]: (item["cells"], tuple(
        (True, tuple(item[key] for key in metrics)) if match(item, where) else (False, ())
        for where, metrics in selectors)) for item in items}


def value_extremes(items, signatures):
    # For a shared signature, only the cheapest and dearest choices can
    # improve an endpoint. Cell inspection still uses every original item.
    limits = {}
    for item in items:
        key = signatures[item["id"]]
        low, high = limits.get(key, (item, item))
        limits[key] = (item if item["value"] < low["value"] else low,
                       item if item["value"] > high["value"] else high)
    return [item for low, high in limits.values() for item in ((low,) if low is high else (low, high))]


def configured_solver(seconds, workers=1):
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_search_workers = workers
    return solver


def endpoint(warehouse, maximize, seconds, witness=None):
    model = warehouse.model.clone()
    if maximize:
        model.maximize(warehouse.total)
    else:
        model.minimize(warehouse.total)
    if witness:
        solution = witness["solution"]
        model.proto.solution_hint.vars.extend(range(len(solution)))
        model.proto.solution_hint.values.extend(solution)
    # A single price equation often admits an informative root relaxation
    # without paying for the multi-worker search portfolio.
    linear_search = warehouse.price_clues == 1 and bool(warehouse.quantities)
    solver = configured_solver(seconds, 1 if linear_search else 4)
    if linear_search:
        solver.parameters.linearization_level = 2
    bounds = []
    solver.best_bound_callback = bounds.append
    status = solver.solve(model)
    feasible = status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    # The callback distinguishes an initialized objective bound from the
    # default zero response on an early timeout.
    relaxed_lo, relaxed_hi = warehouse.relaxation
    value = int(solver.value(warehouse.total)) if feasible else None
    bound_source = None
    if status == cp_model.OPTIMAL:
        outer = value
    elif feasible:
        # The Python API returns a double even for an integer objective. Round
        # outwards so a tiny floating-point error cannot exclude an optimum.
        outer = (min(relaxed_hi, ceil(solver.best_objective_bound)) if maximize
                 else max(relaxed_lo, floor(solver.best_objective_bound)))
    elif status == cp_model.UNKNOWN:
        outer = relaxed_hi if maximize else relaxed_lo
        if bounds:
            certified = (min(relaxed_hi, ceil(min(bounds))) if maximize
                         else max(relaxed_lo, floor(max(bounds))))
            if certified != outer:
                outer, bound_source = certified, "cp_sat"
    else:
        outer = None
    layout = warehouse.layout(solver) if feasible else []
    output = {
        "status": solver.status_name(status), "outer": outer,
        "value": value,
        "layout": layout,
        "wall_seconds": solver.wall_time, "branches": solver.num_branches, "conflicts": solver.num_conflicts,
        "assumptions": [warehouse.clue_ids.get(i, str(i)) for i in solver.sufficient_assumptions_for_infeasibility()]
        if status == cp_model.INFEASIBLE else [],
        "detail": solver.response_stats(),
    }
    if witness is not None and feasible:
        witness.update(solution=list(solver.response_proto.solution), value=value, layout=layout)
    elif witness and status == cp_model.UNKNOWN:
        output.update(value=witness["value"], layout=witness["layout"], witness_source="other_endpoint")
    if bound_source:
        output["bound_source"] = bound_source
    return output


def inventory_projection(box, replay, index, low, high, seconds):
    """Prove bounds with quantities if the full packing search runs out of time."""
    _, clues = load_state(replay.get("frames", []), index)
    numeric = [c for c in clues if c["kind"] in NUMERIC_CLUES]
    if not numeric or all(end["status"] in {"OPTIMAL", "INFEASIBLE"} for end in (low, high)):
        return {}
    model = cp_model.CpModel()
    items = box.possible_items
    quantities = {key: model.new_int_var(0, box.capacity // item["area"], key) for key, item in items.items()}
    area = sum(item["area"] * quantities[key] for key, item in items.items())
    model.add(area <= box.capacity)
    settings = replay.get("settings", {})
    model.add(sum(quantities.values()) >= int(settings.get("min_items", 1)))
    anchors_by_item = {}
    for entries in box.at.values():
        options = []
        for placement in entries:
            choice = model.new_bool_var("known_anchor")
            options.append(choice)
            anchors_by_item.setdefault(placement.item["id"], []).append(choice)
            if settings.get("prefix", True):
                last = max((r - 1) * box.cols + c for r, c in placement.cells)
                model.add(area >= last).only_enforce_if(choice)
        model.add_exactly_one(options)
    for key, choices in anchors_by_item.items():
        model.add(quantities[key] >= sum(choices))
    enabled = model.new_constant(1)
    for clue in numeric:
        entries = [(item, quantities[key]) for key, item in items.items()
                   if match(item, clue.get("where", {}))]
        constrain_inventory(model, clue, enabled, entries, box.capacity)
    total = sum(item["value"] * quantities[key] for key, item in items.items())
    diagnostics = {}
    deadline = perf_counter() + seconds
    for label, end, maximize in (("lower", low, False), ("upper", high, True)):
        if end["outer"] is None or end["status"] == "OPTIMAL":
            continue
        remaining = deadline - perf_counter()
        if remaining <= 0:
            break
        if maximize:
            model.maximize(total)
        else:
            model.minimize(total)
        solver = configured_solver(remaining, 2)
        status = solver.solve(model)
        detail = {"status": solver.status_name(status), "wall_seconds": solver.wall_time}
        diagnostics[label] = detail
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            bound = solver.best_objective_bound
            detail["outer"] = ceil(bound) if maximize else floor(bound)
            improved = (min if maximize else max)(end["outer"], detail["outer"])
            if improved != end["outer"]:
                end.update(spatial_outer=end["outer"], outer=improved, bound_source="inventory")
    return diagnostics


def solve_frame(replay, index, seconds):
    start = perf_counter()
    box = Warehouse(replay, index, factorized=True)
    built = perf_counter()
    _, clues = load_state(replay.get("frames", []), index)
    totals = {nonnegative_int(clue["value"]) for clue in clues
              if clue["kind"] == "value" and not clue.get("where")}
    projected, fallback = {}, {}
    if len(totals) == 1:
        # Any feasible witness has the same objective when a clue supplies
        # the complete total. One endpoint search suffices in this case.
        total, = totals
        high = endpoint(box, True, seconds)
        if high["outer"] is not None:
            if high["value"] == total:
                high.update(outer=total, status="OPTIMAL")
            else:
                high.update(outer=total, bound_source="total_clue")
        low = dict(high)
    else:
        witness = {}
        high = endpoint(box, True, seconds, witness)
        low = endpoint(box, False, seconds, witness)
        projected, fallback = tighten_bounds(box, replay, index, low, high, seconds)
    return {"lower": low, "upper": high, "marks": len(box.marks),
            "catalog_size": len(box.possible_items), "placements": len(box.placements),
            "constraints": len(box.model.proto.constraints), "build_seconds": built - start,
            "total_seconds": perf_counter() - start, "mean_tables": box.price_pairs,
            "ignored_clues": box.ignored_clues, "area_relaxation": box.relaxation,
            "linear_projection": projected, "inventory_projection": fallback,
            "anchor_candidates": box.anchor_counts}


def tighten_bounds(box, replay, index, low, high, seconds):
    bounds = {"lower": low, "upper": high}
    pending = [key for key, end in bounds.items() if end["outer"] is not None and end["status"] != "OPTIMAL"]
    coefficients = {term.amount.index: term.item["value"] for term in box.inventory}
    projected = packing_bounds(box.model, coefficients, pending, min(.25, seconds))
    for key, detail in projected.items():
        end = bounds[key]
        best = (min if key == "upper" else max)(end["outer"], detail["outer"])
        if best != end["outer"]:
            end.update(spatial_outer=end["outer"], outer=best, bound_source="linear")
    fallback = inventory_projection(box, replay, index, low, high, min(.6, seconds / 2))
    return projected, fallback


def cell_options(items, marks, owners, rows, cols, row, col):
    if not (1 <= row <= rows and 1 <= col <= cols):
        raise ValueError("查询坐标超出棋盘")
    selected = (row, col)
    options = {}
    for identifier, item in items.items():
        positions = []
        for dr, dc in ((0, 0),) if selected in marks else item["cells"]:
            anchor = (row - dr, col - dc)
            if anchor in marks and not fits_mark(item, marks[anchor]):
                continue
            if fits_position(item, anchor, owners, rows, cols):
                positions.append(anchor)
        if positions:
            options[identifier] = positions
    return options


def item_summary(item):
    return {key: item[key] for key in ("id", "category", "rarity", "value", "width", "height", "cells", "area")}


def preview_cell(replay, index, row, col):
    start = perf_counter()
    settings = replay.get("settings", {})
    rows, cols = board_dimensions(settings)
    items = available_catalog(replay, settings)
    marks, _ = load_state(replay.get("frames", []), index)
    owners, _ = required_geometry(items, marks, rows, cols)
    options = cell_options(items, marks, owners, rows, cols, row, col)
    selected = (row, col)
    occupied = selected in owners or (settings.get("prefix", True) and any(selected < p for p in owners))
    return {"proven": [], "unresolved": [item_summary(items[key]) for key in options],
            "excluded_count": 0, "excluded": [], "empty": "excluded" if occupied else "unknown",
            "coverage": "anchor" if selected in marks else "cell", "preview": True,
            "timing_ms": {"total": round((perf_counter() - start) * 1000, 2)}}


def inspect_cell(replay, index, row, col, seconds):
    start = perf_counter()
    box = Warehouse(replay, index, compact=True)
    anchor = (row, col)
    options = cell_options(box.possible_items, box.marks, box.required_owners, box.rows, box.cols, row, col)
    entries = box.at.get(anchor, box.cover[anchor])
    representatives, placements = {}, {}
    for p in entries:
        key = (box.signatures[p.item["id"]], (p.row, p.col))
        representatives.setdefault(key, []).append(p.var)
        placements[p.var.index] = p
    remaining = {}
    for identifier, anchors in options.items():
        signature = box.signatures[identifier]
        remaining[identifier] = [var for at in anchors for var in representatives.get((signature, at), ())]
    if anchor not in box.at:
        remaining[None] = [box.fill[(row - 1) * box.cols + col - 1].Not()]
    supported = {}
    excluded = []
    built = perf_counter()
    deadline = built + seconds
    probes = 0
    while remaining and deadline > perf_counter() and probes < 24:
        model = box.model.clone()
        distinct = {var.index: var for variables in remaining.values() for var in variables}
        model.add_bool_or(distinct.values())
        solver = configured_solver(max(0.001, deadline - perf_counter()), 2)
        status = solver.solve(model)
        probes += 1
        if status == cp_model.INFEASIBLE:
            excluded = list(remaining)
            remaining.clear()
            break
        if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            break
        found = {key: var.index for key, variables in remaining.items()
                 if (var := next((v for v in variables if solver.boolean_value(v)), None)) is not None}
        for identifier, var_index in found.items():
            if identifier is None:
                supported[identifier] = None
            else:
                p = placements[var_index]
                # These items have the same shape, satisfy the same anchor,
                # and contribute identically to every active clue.
                supported[identifier] = {**box.describe(p), **item_summary(box.possible_items[identifier]),
                                         "cells": p.cells}
            del remaining[identifier]
    def attributes(ids):
        return [item_summary(box.possible_items[key]) for key in ids if key is not None]
    unresolved = attributes(remaining)
    proven = attributes(supported)
    for item in proven:
        item["witness"] = supported[item["id"]]
    end = perf_counter()
    return {"proven": proven, "unresolved": unresolved, "excluded_count": len(excluded) - (None in excluded),
            "excluded": [key for key in excluded if key is not None],
            "empty": "possible" if None in supported else "unknown" if None in remaining else "excluded",
            "coverage": "anchor" if anchor in box.at else "cell", "probes": probes, "preview": False,
            "timing_ms": {"build": round((built - start) * 1000, 2),
                          "search": round((end - built) * 1000, 2), "total": round((end - start) * 1000, 2)}}
