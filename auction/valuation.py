"""Estimate inventory value by fitting catalog priors to the current observations."""

from collections import Counter, OrderedDict, defaultdict
from hashlib import sha256
import json
from math import erfc, exp, gcd, isqrt, log, log1p, sqrt
from statistics import median
from threading import Lock
from time import perf_counter

from ortools.linear_solver import pywraplp
from ortools.sat.python import cp_model

from . import feasible_warehouse, solver
from . import warehouse_prior
from .price_lattice import counts_for_value
from .valuation_samples import SETTLEMENTS, sample_identity


CATALOG_PSEUDO_ITEMS = 8
PRICE_PSEUDO_ITEMS = 4
PRICE_PRIOR_EXPONENT = .5
SCENARIO_COST = 2.5
DETAILED_CHOICES = 1200
MAX_CHOICES = 2500
MAX_PRICE_BUCKETS = 12
PRIOR_MULTIPLIERS = (0, .25, .65, 1, 1.45, 2.4, 4, 8, 20, 60, 200, 800)
PRIOR_KNOTS = tuple((ratio, ratio * log(ratio) - ratio + 1 if ratio else 1) for ratio in PRIOR_MULTIPLIERS)
_REFERENCE_CACHE = OrderedDict()
_CACHE_LOCK = Lock()
_MAX_CACHED = 32


class ReferenceSizeLimit(Exception):
    """The valuation model would exceed its interactive work budget."""


def select_prior(replay, rows, cols, minimum=0, clues=(), additional_samples=None):
    """Use the 富豪场 sample only for that venue and exclude the replay itself."""
    board = replay.get("settings", {})
    mode = board.get("valuation_prior", "auto")
    if mode not in {"auto", "catalog", "rich", "rich_item", "rich_split", "rich_layout"}:
        raise ValueError("未知估价先验")
    key = sample_identity(replay.get("videoMatch", ""))
    available = SETTLEMENTS if not additional_samples else {**SETTLEMENTS, **additional_samples}
    rich = mode in {"rich", "rich_item", "rich_split", "rich_layout"} or (mode == "auto" and key in available)
    if not rich or (rows, cols) != (10, 12):
        return (), {}, ()
    samples = [sample for identity, sample in available.items() if identity != key]
    areas = [sum(area * len(values) for (_, area), values in sample.items()) for sample in samples]
    counts = [sum(map(len, sample.values())) for sample in samples]
    totals = {clue["kind"]: solver.nonnegative_int(clue["value"]) for clue in clues
              if clue["kind"] in {"cells", "count"} and not clue.get("where")}
    weights = [sample_weight(area, count, minimum, totals) for area, count in zip(areas, counts)]
    normalization = len(samples) / sum(weights) if weights else 1
    prices = defaultdict(Counter)
    for sample, weight in zip(samples, weights):
        for group, values in sample.items():
            for value in values:
                prices[group][value] += weight * normalization
    return areas, prices, weights


def sample_weight(area, count, minimum_area, totals):
    # Use a broad kernel with a nonzero weight floor due to the small sample.
    if "cells" in totals:
        occupancy_match = exp(-.5 * ((area - totals["cells"]) / 18)**2)
    else:
        occupancy_match = .5 * erfc((minimum_area - area) / (18 * sqrt(2)))
    count_match = exp(-.5 * ((count - totals["count"]) / 5)**2) if "count" in totals else 1
    return .2 + .8 * occupancy_match * count_match


def catalog_weights(items, observations, *, item_calibrated=False):
    if not observations:
        return {item["id"]: 1. for item in items}
    groups = defaultdict(list)
    grade_sizes = Counter()
    for item in items:
        groups[item["rarity"], item["area"]].append(item)
        grade_sizes[item["rarity"]] += 1
    observed_grades = Counter()
    for (rarity, _), prices in observations.items():
        observed_grades[rarity] += Counter(prices).total()
    observed_total = observed_grades.total()
    weights = {}
    # Held-out item identities favour stronger within-group smoothing.
    # Keep this opt-in: better item calibration did not lower warehouse MAE.
    price_count = 96 if item_calibrated else PRICE_PSEUDO_ITEMS
    exponent = 0.0 if item_calibrated else PRICE_PRIOR_EXPONENT
    for key, group in groups.items():
        observations_by_price = Counter(observations.get(key, ()))
        price_counts = Counter(item["value"] for item in group)
        matched = sum(n for price, n in observations_by_price.items() if price in price_counts)
        rarity = key[0]
        # Smooth across sizes within the venue's observed grade mix.
        grade_prior = (observed_grades[rarity] + 1) / (observed_total + len(solver.RARITIES))
        group_prior = grade_prior * len(group) / grade_sizes[rarity]
        group_weight = observations_by_price.total() + CATALOG_PSEUDO_ITEMS * group_prior
        floor = max(1, median(item["value"] for item in group) / 4)
        weights_by_price = [max(floor, item["value"])**-exponent for item in group]
        prior_normalization = price_count / sum(weights_by_price)
        for item, price_weight in zip(group, weights_by_price):
            value = item["value"]
            prior = price_weight * prior_normalization
            measured = observations_by_price[value] / price_counts[value]
            weights[item["id"]] = group_weight * (prior + measured) / (price_count + matched)
    return weights


def index_in_prefix(position, cols):
    return (position[0] - 1) * cols + position[1]


def price_bands(values):
    if len(values) <= MAX_PRICE_BUCKETS:
        return [[value] for value in values]
    # Keep distant price tails distinct. With equal-size buckets, one very
    # expensive variant could set the upper price of a large cheap bin.
    floor = max(1, median(values) / 20)
    origin = log1p(values[1] / floor)
    span = log1p(values[-2] / floor) - origin
    slots = MAX_PRICE_BUCKETS - 2
    middles = defaultdict(list)
    for value in values[1:-1]:
        rank = (log1p(value / floor) - origin) / span if span else 0
        middles[min(slots-1, int(slots * rank))].append(value)
    return [[values[0]], *middles.values(), [values[-1]]]


def price_groups(items, choices, clues, weights, marked_ids):
    signatures = solver.clue_signatures(items.values(), clues)
    detailed = {key: (signature, items[key]["rarity"], items[key]["value"]) for key, signature in signatures.items()}
    choices_sizes = {}
    size = len(set(detailed.values()))
    for candidates in choices.values():
        identity = id(candidates)
        if identity not in choices_sizes:
            choices_sizes[identity] = len({detailed[item["id"]] for item in candidates})
        size += choices_sizes[identity]
    pools = defaultdict(list)
    for key, group in detailed.items():
        item = items[key]
        if size > DETAILED_CHOICES:
            # Match every anchor's attribute and identity filters identically.
            # Price-sensitive clues already encode their prices in signatures.
            group = (signatures[key], item["rarity"], item["category"], key if key in marked_ids else None)
        pools[group].append(item)
    aliases, representatives, prices = {}, {}, {}
    compressed = 0
    for group in pools.values():
        by_value = defaultdict(list)
        for item in group:
            by_value[item["value"]].append(item)
        for band in price_bands(sorted(by_value)):
            members = [item for value in band for item in by_value[value]]
            representative = members[0]
            key = representative["id"]
            mean = band[0] if len(band) == 1 else sum(item["value"] * weights[item["id"]] for item in members) / sum(
                weights[item["id"]] for item in members)
            prices[key] = (mean, band[0], band[-1])
            representatives[key] = representative
            aliases.update((item["id"], key) for item in members)
            compressed += len(band) > 1
    return aliases, representatives, prices, compressed


def spatial_options(items, marks, clues, rows, cols, extent_cap=None):
    """Use existing fixed-orientation filters, including clue-only anchors."""
    owners, choices, _ = solver.inspection_geometry(items, marks, clues, rows, cols, extent_cap)
    return owners, choices


def unmarked_support(items, restricted, owners, rows, cols, extent_cap=None):
    """Cells reachable by each item from allowed unmarked origins."""
    available = {}
    occupied = sum(1 << (index_in_prefix(pos, cols) - 1) for pos in owners)
    board_limit = (1 << (extent_cap if extent_cap is not None else rows*cols)) - 1
    cached = {}
    for key,item in items.items():
        shape = item["cells"]
        origins = frozenset(restricted[key]) if key in restricted else None
        group = shape, origins
        if group in cached:
            available[key] = cached[group]
            continue
        support = 0
        bits = sum(1 << (dr*cols + dc) for dr, dc in shape)
        for r in range(rows - item["height"] + 1):
            for c in range(cols - item["width"] + 1):
                if origins is not None and (r+1,c+1) not in origins:
                    continue
                footprint = bits << (r*cols + c)
                if not footprint & (occupied | ~board_limit):
                    support |= footprint
        available[key] = cached[group] = support
    return available


def piecewise_cost(lp, variable, curves):
    """Give a convex cost a piecewise-linear epigraph."""
    cost = lp.NumVar(0, lp.infinity(), "")
    coefficients = variable.GetCoeffs()
    for (left, low), (right, high) in zip(curves, curves[1:]):
        slope = (high - low) / (right - left)
        row = lp.RowConstraint(low - slope * left, lp.infinity(), "")
        for term, coefficient in coefficients.items():
            row.SetCoefficient(term, -slope * coefficient)
        row.SetCoefficient(cost, 1)
    return cost


def count_cost(lp, variable, expected, maximum):
    knots = [(expected * ratio, expected * penalty) for ratio, penalty in PRIOR_KNOTS
             if expected * ratio < maximum]
    knots.append((maximum, maximum * log(maximum / expected) - maximum + expected))
    cost = lp.NumVar(0, lp.infinity(), "")
    for (left, low), (right, high) in zip(knots, knots[1:]):
        slope = (high - low) / (right - left)
        row = lp.RowConstraint(low - slope * left, lp.infinity(), "")
        row.SetCoefficient(cost, 1)
        row.SetCoefficient(variable, -slope)
    return cost


def score(item, metric):
    return solver.RARITIES.index(item[metric]) if metric == "rarity" else item[metric]


def pair_hull(pairs):
    """Only extreme points are needed for the convex set of clue outcomes."""
    def chain(points):
        edge = []
        for candidate in points:
            while len(edge) > 1:
                a, b = edge[-2:]
                turn = (b[0]-a[0])*(candidate[1]-a[1]) - (b[1]-a[1])*(candidate[0]-a[0])
                if turn > 0:
                    break
                edge.pop()
            edge.append(candidate)
        return edge

    if len(pairs) <= 2:
        return pairs
    return chain(pairs)[:-1] + chain(reversed(pairs))[:-1]


def packed_prefix(replay, index, owners, choices, end, cols, capacity):
    """A possible short warehouse is a pricing hypothesis, never an exclusion."""
    # Require a substantial, gapless run. An unresolved outline at the edge
    # can still extend into the dark rows, even when its origin is known.
    if end != len(owners) or end >= capacity or end < 2*cols or 3*end < 2*capacity:
        return False
    if any(len(origins) != 1 for origins in owners.values()):
        return False
    for (r,c), pool in choices.items():
        if not pool or any(owners.get((r+dr,c+dc)) != {(r,c)}
                           for item in pool for dr,dc in item["cells"]):
            return False
    # Counts, totals and averages can require an extra item. Require a real
    # integer witness before suppressing the prior for the unobserved tail.
    box = solver.Warehouse(replay, index, factorized=True, exact_items=True)
    box.model.add(sum(box.fill) == end)
    search = solver.inspection_solver(.15)
    return search.solve(box.model) in (cp_model.FEASIBLE, cp_model.OPTIMAL)


class ReferenceModel:
    """Continuous inventory projection with spatial constraints for known anchors."""

    def __init__(self, replay, index, prior=None, additional_samples=None):
        settings = replay.get("settings", {})
        rows, cols = solver.board_dimensions(settings)
        self.capacity = rows * cols
        self.prefix = settings.get("prefix", True)
        items = solver.available_catalog(replay, settings)
        marks, clues = solver.load_state(replay.get("frames", []), index)
        extent_cap = solver.prefix_limit(settings, clues, self.capacity)
        self.extent_basis = "clue" if extent_cap is not None else None
        owners, self.choices, restricted = solver.inspection_geometry(items, marks, clues, rows, cols, extent_cap)
        self.minimum = int(settings.get("min_items", 1))
        if not 0 <= self.minimum <= self.capacity:
            raise ValueError("最少件数须在棋盘容量以内")
        self.lower_area = max(self.minimum, len(owners),
                              max((index_in_prefix(pos, cols) for pos in owners), default=0) if self.prefix else 0)
        if self.prefix and extent_cap is None and packed_prefix(
                replay, index, owners, self.choices, self.lower_area, cols, self.capacity):
            extent_cap = self.lower_area
            self.extent_basis = "packed"
            # Repeat spatial propagation with the provisional boundary only
            # inside this pricing model. The replay and proof inputs stay intact.
            clues = [*clues, {"kind":"cells", "value":extent_cap}]
            owners, self.choices, restricted = solver.inspection_geometry(items, marks, clues, rows, cols, extent_cap)
        # Fixed groups already have one category after geometry propagation.
        # For ambiguous groups only the shared category is an integer decision.
        links = solver.category_links(clues)
        skill_rounds = sum(turn is not None for turn,_ in links)
        self.ambiguous_groups = [(turn,group) for turn,group in links
                                 if (len(group) > 1 or (turn is not None and skill_rounds > 1)) and
                                 len({item["category"] for item in self.choices[group[0]]}) > 1]
        if prior is None:
            areas, prices, reliability = select_prior(replay, rows, cols, self.lower_area, clues, additional_samples)
        else:
            areas, prices = prior
            reliability = [1] * len(areas)
        self.prior_rounds = len(areas)
        weights_total = sum(reliability)
        center = sum(area * weight for area, weight in zip(areas, reliability)) / weights_total if areas else .75 * self.capacity
        spread = (sqrt(sum(weight * (area - center)**2 for area, weight in zip(areas, reliability)) / weights_total)
                  if areas else .21 * self.capacity)
        self.area_target = max(self.lower_area, min(self.capacity, center))
        self.area_spread = max(1.0, .11 * self.capacity, spread)
        self.scale = max(1, max(item["value"] for item in items.values()))
        weights = catalog_weights(items.values(), prices, item_calibrated=settings.get("valuation_prior")=="rich_item")
        hidden_weights = weights
        if areas and settings.get("valuation_prior") in {"rich_split","rich_layout"} and prior is None:
            identity = sample_identity(replay.get("videoMatch", ""))
            historical = [s for k,s in {**SETTLEMENTS, **(additional_samples or {})}.items() if k != identity]
            located = warehouse_prior.anchor_price_weights(items, self.choices, historical, weights)
            hidden_weights = warehouse_prior.remaining_weights(items, weights, self.choices, located, historical)
            weights = located
        if areas and self.prefix and extent_cap is None and prior is None:
            # A sparse board or a last row already near the historical center
            # gives little evidence of a short warehouse. Never lengthen it.
            mode = settings.get("valuation_prior")
            split = mode in {"rich_split", "rich_layout"}
            if split or (mode == "rich" and len(self.choices) >= cols and self.lower_area < self.area_target):
                target, width = warehouse_prior.occupied_extent(
                    areas, reliability, self.lower_area, len(self.choices), self.area_target,
                    self.area_spread, self.capacity)
                if split or target < self.area_target:
                    self.area_target, self.area_spread = target, width
        if extent_cap is not None:
            self.area_target = extent_cap
        if settings.get("valuation_prior") == "rich_layout":
            self.layout_weights = weights, hidden_weights
        marked_ids = {mark["item_id"] for mark in marks.values() if "item_id" in mark}
        self.groups, self.items, self.prices, self.price_buckets = price_groups(items, self.choices, clues, weights, marked_ids)
        self.catalog_size = len(items)
        self.lp = lp = pywraplp.Solver.CreateSolver("SCIP" if self.ambiguous_groups else "GLOP")
        self.split_price_rows = False
        self.costs = []
        self.starting_value = 0.
        self.exact_totals = set()
        self.entries = defaultdict(list)
        self.anchor_entries = defaultdict(list)
        self.at = {}
        self.price_pairs = []
        pinned = {tuple(map(int, pos)) for clue in clues if clue["kind"] == "extreme"
                  for pos in clue.get("targets", [])}
        pinned.update(pos for _,group in self.ambiguous_groups for pos in group)
        anchor_pools = self.anchor_pools(weights, pinned)
        work = len(self.items) + sum(len(group) for _, group in anchor_pools)
        if work > MAX_CHOICES:
            raise ReferenceSizeLimit
        reserved_area = self.add_anchors(anchor_pools, cols, owners)
        switches = defaultdict(list)
        for turn,group in self.ambiguous_groups:
            categories = sorted({item["category"] for item in self.choices[group[0]]})
            gates = {category: lp.BoolVar("") for category in categories}
            if turn is not None:
                for name,gate in gates.items():
                    switches[name].append(gate)
            lp.Add(lp.Sum(gates.values()) == 1)
            for pos in group:
                amounts = defaultdict(list)
                for key, variable in self.at[pos].items():
                    amounts[self.items[key]["category"]].append(variable)
                for category, gate in gates.items():
                    lp.Add(lp.Sum(amounts[category]) == gate)
        for gates in switches.values():
            if len(gates) > 1:
                lp.Add(lp.Sum(gates) <= 1)
        support = unmarked_support(items, restricted, owners, rows, cols, extent_cap)
        self.add_unmarked(items, hidden_weights, support, reserved_area)
        self.quantities = {key: variables[0] if len(variables) == 1 else lp.Sum(variables)
                           for key, variables in self.entries.items()}
        self.area = lp.Sum(self.items[key]["area"] * q for key, q in self.quantities.items())
        lp.Add(self.area >= self.lower_area)
        visible_support = set()
        for (r,c), choices in self.choices.items():
            for shape in {item["cells"] for item in choices}:
                visible_support.update((r+dr,c+dc) for dr,dc in shape)
        all_support = sum(1 << (index_in_prefix(pos, cols) - 1) for pos in visible_support)
        for footprint in support.values():
            all_support |= footprint
        if self.prefix:
            first_gap = (all_support + 1) & ~all_support
            self.upper_area = first_gap.bit_length() - 1
        else:
            self.upper_area = all_support.bit_count()
        lp.Add(self.area <= self.upper_area)
        lp.Add(lp.Sum(self.quantities.values()) >= self.minimum)
        for ends, at in self.extents:
            lp.Add(self.area >= lp.Sum(last * amount for last, amount in zip(ends, at)))
        area_knots = sorted({0, self.capacity, self.area_target, *(
            min(self.capacity, max(0, self.area_target + width * self.area_spread)) for width in (-3,-2,-1,-.5,.5,1,2,3)
        )})
        self.costs.append(piecewise_cost(lp, self.area, [
            (area, .5 * ((area - self.area_target) / self.area_spread)**2) for area in area_knots
        ]))
        for clue in clues:
            self.add_clue(clue)

    def anchor_pools(self, weights, pinned):
        fixed = {}
        pools = []
        grouped_pools = {}
        for anchor, candidates in self.choices.items():
            identity = id(candidates)
            if identity not in grouped_pools:
                grouped_pools[identity] = self.group_weights(candidates, weights), {item["cells"] for item in candidates}
            grouped, shapes = grouped_pools[identity]
            if len(shapes) == 1 and anchor not in pinned:
                # Identical candidate distributions with fixed footprints are
                # exchangeable. Fit one distribution scaled by their count.
                key = tuple(sorted(grouped.items()))
                if key not in fixed:
                    fixed[key] = []
                    pools.append((fixed[key], grouped))
                fixed[key].append(anchor)
            else:
                pools.append(([anchor], grouped))
        return pools

    def add_anchors(self, pools, cols, owners):
        expected_area = 0
        cover = defaultdict(list)
        self.extents = []
        for anchors, grouped in pools:
            variables = {}
            count = len(anchors)
            pool_weight = sum(grouped.values())
            for key, weight in grouped.items():
                item = self.items[key]
                variable = self.lp.NumVar(0, count, "")
                variables[key] = variable
                self.entries[key].append(variable)
                self.anchor_entries[key].append(variable)
                expected = count * weight / pool_weight
                self.costs.append(count_cost(self.lp, variable, expected, count))
                expected_area += item["area"] * expected
                self.starting_value += self.prices[key][0] * expected
            self.lp.Add(self.lp.Sum(variables.values()) == count)
            if count > 1:
                shape = self.items[next(iter(variables))]["cells"]
                for anchor in anchors:
                    r, c = anchor
                    positions = [(r + dr, c + dc) for dr, dc in shape]
                    for position in positions:
                        if position not in owners:
                            cover[position].append(1)
                    if self.prefix:
                        last = max(index_in_prefix(pos, cols) for pos in positions)
                        self.lower_area = max(self.lower_area, last)
                continue
            for anchor in anchors:
                self.at[anchor] = variables
                ends = []
                for key, variable in variables.items():
                    positions = [(anchor[0] + dr, anchor[1] + dc) for dr, dc in self.items[key]["cells"]]
                    ends.append(max(index_in_prefix(pos, cols) for pos in positions))
                    for position in positions:
                        if position not in owners:
                            cover[position].append(variable)
                if self.prefix and ends and max(ends) > self.lower_area:
                    self.extents.append((ends, list(variables.values())))
        for variables in cover.values():
            if len(variables) > 1:
                self.lp.Add(self.lp.Sum(variables) <= 1)
        return expected_area

    def group_weights(self, items, weights):
        grouped = defaultdict(float)
        for item in items:
            key = item["id"]
            grouped[self.groups[key]] += weights[key]
        return grouped

    def add_unmarked(self, items, weights, support, reserved_area):
        grouped = self.group_weights((item for key,item in items.items() if support[key]), weights)
        regions = defaultdict(int)
        for key, mask in support.items():
            regions[self.groups[key]] |= mask
        weighted_area = sum(weight * self.items[key]["area"] for key, weight in grouped.items())
        # Keep every statically possible item available even if the revealed
        # anchors already reach the prior's typical occupied area.
        remaining = max(1.0, self.area_target - reserved_area)
        by_region = defaultdict(list)
        for key, weight in grouped.items():
            area = self.items[key]["area"]
            region = regions[key]
            maximum = region.bit_count() // area
            quantity = self.lp.NumVar(0, maximum, "")
            self.entries[key].append(quantity)
            by_region[region].append(area * quantity)
            expected = remaining * weight / weighted_area
            self.costs.append(count_cost(self.lp, quantity, expected, maximum))
            self.starting_value += self.prices[key][0] * expected
        areas = {mask: self.lp.Sum(variables) for mask,variables in by_region.items()}
        for region in areas:
            self.lp.Add(self.lp.Sum(area for mask,area in areas.items() if not mask & ~region) <= region.bit_count())

    def add_clue(self, clue):
        kind = clue["kind"]
        if kind == "note":
            return
        where = clue.get("where", {})
        entries = [(self.items[key], quantity) for key, quantity in self.quantities.items()
                   if solver.match(self.items[key], where)]
        count = self.lp.Sum(q for _, q in entries)
        if kind in {"all", "count"}:
            self.lp.Add(count == solver.nonnegative_int(clue["value"]))
        elif kind == "cells":
            self.lp.Add(self.lp.Sum(item["area"] * q for item, q in entries) == solver.nonnegative_int(clue["value"]))
        elif kind in {"value", "average"}:
            max_count = self.capacity // min((item["area"] for item, _ in entries), default=self.capacity + 1)
            prices = {item["value"] for item, _ in entries}
            if kind == "value":
                total = solver.nonnegative_int(clue["value"])
                if not where:
                    self.exact_totals.add(total)
                pairs = [(n, total) for n in counts_for_value(total, max_count, prices)]
            elif clue.get("metric") == "per_cell":
                used_cells = self.lp.Sum(item["area"] * q for item, q in entries)
                pairs = solver.cell_average_pairs(clue["value"], self.capacity, (item for item, _ in entries))
                self.price_pairs.append({"id":clue.get("id"), "pairs":pairs})
                self.constrain_prices(entries, prices, used_cells, pairs, per_cell=True)
                return
            else:
                pairs = solver.average_pairs(clue["value"], max_count, prices)
                self.price_pairs.append({"id": clue.get("id"), "pairs": pairs})
            self.constrain_prices(entries, prices, count, pairs)
        elif kind == "extreme":
            self.add_extreme(clue, entries)
        elif kind != "reveal":
            raise ValueError(f"未知线索类型 {kind}")

    def constrain_prices(self, entries, prices, count, pairs, *, per_cell=False):
        if not pairs:
            self.lp.Add(False)
            return
        # Subtract a common per-object price and divide by the price-step
        # lattice. The fit avoids a row mixing single coins and billions.
        base = 0 if per_cell else min(prices, default=0)
        step = gcd(*(price-base for price in prices)) or 1
        terms = [((item["value"]-base)//step, q) for item, q in entries]
        scale = max(1, max((price for price, _ in terms), default=0))
        hull = pair_hull([(n, (value-n*base)//step) for n, value in pairs])
        if len(hull) == 1:
            number, total = hull[0]
            self.lp.Add(count == number)
            targets = [(total, 1)]
        else:
            weights = [self.lp.NumVar(0, 1, "") for _ in hull]
            self.lp.Add(self.lp.Sum(weights) == 1)
            self.lp.Add(count == self.lp.Sum(n * w for (n, _), w in zip(hull, weights)))
            targets = [(total, w) for (_, total), w in zip(hull, weights)]
        if scale < 10**8:
            self.lp.Add(self.lp.Sum((price / scale) * q for price, q in terms) ==
                        self.lp.Sum((price / scale) * w for price, w in targets))
        else:
            # An exact high/low digit split prevents an expensive object from
            # numerically swamping the small-price terms in the same clue.
            radix = isqrt(scale) + 1
            self.split_price_rows = True
            carry = self.lp.NumVar(-1, self.capacity, "")
            self.lp.Add(self.lp.Sum((price % radix) * q for price, q in terms) ==
                        self.lp.Sum((price % radix) * w for price, w in targets) + radix * carry)
            self.lp.Add(self.lp.Sum((price // radix) * q for price, q in terms) + carry ==
                        self.lp.Sum((price // radix) * w for price, w in targets))

    def add_extreme(self, clue, entries):
        metric, measured = clue["metric"], clue.get("sample_metric")
        targets = [tuple(map(int, pos)) for pos in clue.get("targets", [])]
        self.lp.Add(self.lp.Sum(q for _, q in entries) >= 1)
        if not measured and not targets and "maximum" not in clue:
            return
        by_score = defaultdict(list)
        matching = defaultdict(list)
        for item, quantity in entries:
            points = score(item, metric)
            by_score[points].append((item, quantity))
            if not measured or item[measured] == clue["value"]:
                matching[points].append(quantity)
        levels = set(matching)
        if "maximum" in clue:
            levels.intersection_update({solver.extreme_level(metric, clue["maximum"])})
        for anchor in targets:
            levels.intersection_update(score(item, metric) for item in self.choices[anchor])
        if not levels:
            self.lp.Add(False)
            return
        peak = {level: self.lp.NumVar(0, 1, "") for level in sorted(levels)}
        self.lp.Add(self.lp.Sum(peak.values()) == 1)
        for anchor in targets:
            at_score = defaultdict(list)
            for identifier, variable in self.at[anchor].items():
                at_score[score(self.items[identifier], metric)].append(variable)
            for level in levels | set(at_score):
                self.lp.Add(self.lp.Sum(at_score[level]) == peak.get(level, 0))
        if (measured or "maximum" in clue) and not targets:
            for level, weight in peak.items():
                self.lp.Add(self.lp.Sum(matching[level]) >= weight)
        suffix = 0
        for level, group in sorted(by_score.items(), reverse=True):
            if level in peak:
                new_suffix = self.lp.NumVar(0, 1, "")
                self.lp.Add(new_suffix == suffix + peak[level])
                suffix = new_suffix
            self.lp.Add(self.lp.Sum(item["area"] * q for item, q in group) <= self.capacity * suffix)

    def pricing_box(self, replay, index):
        box = solver.Warehouse(replay, index, factorized=True, exact_items=True)
        if self.extent_basis == "packed":
            box.model.add(sum(box.fill) == self.lower_area)
        return box

    def run(self, deadline, *, scenarios=True):
        # Presolve could eliminate the carry and recombine the original row.
        parameters = "use_dual_simplex: true preprocessor_zero_tolerance: 1e-13"
        if self.split_price_rows:
            parameters += " use_preprocessing: false"
        if self.ambiguous_groups:
            # There are only a few category switches. Branching on them is
            # cheaper than cut rounds over hundreds of continuous price rows.
            self.lp.SetSolverSpecificParametersAsString(
                "presolving/maxrounds = 0\nseparating/maxrounds = 0\nseparating/maxroundsroot = 0")
        else:
            self.lp.SetSolverSpecificParametersAsString(parameters)
        cost = self.lp.Sum(self.costs)
        total = self.price_total(0)
        starting = self.starting_value / self.scale
        distance = self.lp.NumVar(0, self.lp.infinity(), "")
        self.lp.Add(distance >= total - starting)
        self.lp.Add(distance >= starting - total)
        # Prefer continuity with the starting estimate on a flat segment of
        # the fitted objective. Prices still have a much smaller weight than
        # the inventory and area deviations.
        self.lp.Minimize(cost + (0.002 / max(1, starting)) * distance)
        remaining = deadline - perf_counter()
        if remaining <= 0:
            return {"status": "UNKNOWN"}
        self.lp.SetTimeLimit(max(1, round(remaining * 1000)))
        status = self.lp.Solve()
        exact_total = next(iter(self.exact_totals)) if len(self.exact_totals) == 1 else None
        if self.split_price_rows and not self.ambiguous_groups and status != self.lp.OPTIMAL:
            remaining = deadline - perf_counter()
            if remaining > 0:
                self.lp.SetSolverSpecificParametersAsString(parameters.replace("use_dual_simplex: true",
                                                                               "use_dual_simplex: false"))
                self.lp.SetTimeLimit(max(1, round(remaining * 1000)))
                status = self.lp.Solve()
            if status != self.lp.OPTIMAL:
                if status != self.lp.INFEASIBLE and exact_total is not None:
                    return {"status": "CLUE_TOTAL", "value": exact_total}
                return {"status": "NUMERIC_LIMIT"}
        feasible_fit = bool(self.ambiguous_groups and status == self.lp.FEASIBLE)
        if status != self.lp.OPTIMAL and not feasible_fit:
            return {"status": "INFEASIBLE" if status == self.lp.INFEASIBLE else "UNKNOWN"}
        fit_cost = cost.solution_value()
        by_grade = defaultdict(lambda: [0., 0., 0.])
        catalog_price = exact_total if exact_total is not None else total.solution_value() * self.scale
        known_value = 0.
        for key, quantity in self.quantities.items():
            amount = quantity.solution_value()
            group = by_grade[self.items[key]["rarity"]]
            group[0] += amount
            group[1] += amount * self.items[key]["area"]
            group[2] += amount * self.prices[key][0]
            known_value += self.prices[key][0] * sum(q.solution_value() for q in self.anchor_entries[key])
        groups = [{"rarity": rarity, "items": round(number, 1), "cells": round(area, 1), "value": round(price)}
                  for rarity, (number, area, price) in sorted(
                      by_grade.items(), key=lambda row: solver.RARITIES.index(row[0])) if number > 1e-5]
        result = {"status": "ESTIMATED", "value": round(catalog_price),
                  "items": round(sum(q.solution_value() for q in self.quantities.values()), 1),
                  "cells": round(self.area.solution_value(), 1), "fit_cost": round(fit_cost, 3),
                  "known_value": round(known_value), "hidden_value": round(catalog_price-known_value),
                  "by_rarity": groups}
        if feasible_fit:
            result["fit_optimal"] = False
        if exact_total is not None:
            return {**result, "low": exact_total, "high": exact_total}
        if not scenarios:
            return result
        self.lp.Add(cost <= fit_cost + SCENARIO_COST)
        ends = []
        for price_index, objective in enumerate((self.lp.Minimize, self.lp.Maximize), 1):
            left = deadline - perf_counter()
            if left <= 0:
                break
            total = self.price_total(price_index)
            objective(total)
            self.lp.SetTimeLimit(max(1, round(left * 1000)))
            if self.lp.Solve() != self.lp.OPTIMAL:
                break
            ends.append(round(total.solution_value() * self.scale))
        if len(ends) == 2:
            result["low"], result["high"] = min(ends[0], result["value"]), max(ends[1], result["value"])
        return result

    def price_total(self, price_index):
        return self.lp.Sum((self.prices[key][price_index] / self.scale) * quantity
                           for key, quantity in self.quantities.items())


def distribution(replay, index, seconds=6., *, additional_samples=None):
    """On-demand rich-venue scenarios. Keep the live point estimate untouched."""
    deadline = perf_counter() + seconds
    replay = {**replay, "settings":{**replay.get("settings",{}), "valuation_prior":"rich_layout"}}
    try:
        model = ReferenceModel(replay, index, additional_samples=additional_samples)
    except ReferenceSizeLimit:
        return {"status":"SIZE_LIMIT"}
    guide = model.run(deadline, scenarios=False)
    if "known_value" not in guide:
        return {"status":guide["status"]}
    box = model.pricing_box(replay, index)
    sampled = feasible_warehouse.sample_layouts(box, guide, model.layout_weights, deadline)
    return {**sampled, "prior_rounds":model.prior_rounds, "extent_basis":model.extent_basis}


def estimate(replay, index, seconds=.85, *, prior=None, additional_samples=None):
    start = perf_counter()
    try:
        model = ReferenceModel(replay, index, prior, additional_samples)
    except ReferenceSizeLimit:
        return {"method": "inventory_reference_v1", "status": "SIZE_LIMIT", "mean_tables": [],
                "catalog_size": len(replay["catalog"]), "build_seconds": round(perf_counter()-start, 4),
                "search_seconds": 0}
    build = perf_counter() - start
    layout_mode = replay.get("settings", {}).get("valuation_prior") == "rich_layout"
    result = model.run(start + seconds, scenarios=False) if layout_mode else model.run(start + seconds)
    if layout_mode and "known_value" in result:
        box = model.pricing_box(replay, index)
        guide = result
        result = feasible_warehouse.find_layout(box, max(.001, start+seconds-perf_counter()),
                                                reference=guide, weights=model.layout_weights)
        if "layout" in result:
            if model.exact_totals:
                result.update(low=result["value"], high=result["value"])
    return {**result, "method": "feasible_warehouse" if layout_mode else "inventory_reference_v1", "prior_rounds": model.prior_rounds,
            "area_target": round(model.area_target, 1), "area_minimum": model.lower_area,
            "area_capacity": model.upper_area, "extent_basis": model.extent_basis,
            "starting_value": round(model.starting_value),
            "catalog_size": model.catalog_size, "variables": model.lp.NumVariables(), "price_buckets": model.price_buckets,
            "build_seconds": round(build, 4),
            "search_seconds": round(perf_counter() - start - build, 4), "mean_tables": model.price_pairs}


def cached_estimate(replay, index, additional_samples=None, seconds=.85):
    marks, clues = solver.load_state(replay.get("frames", []), index)
    fields = {"id", "category", "rarity", "value", "width", "height", "cells"}
    catalog = [dict(item) for item in replay["catalog"]]
    snapshot = {
        "settings": replay.get("settings", {}),
        "videoMatch": replay.get("videoMatch"),
        "catalog": [{key: value for key, value in item.items() if key in fields} for item in catalog],
        "frames": [{"marks": [{**mark, "row": r, "col": c} for (r, c), mark in marks.items()],
                    "clues": [clue for clue in clues if clue["kind"] != "note"]}],
    }
    sample_rows = [(identity, [(rarity, area, values) for (rarity, area), values in sorted(sample.items())])
                   for identity, sample in sorted((additional_samples or {}).items())]
    key = sha256(json.dumps([snapshot, sample_rows], separators=(",", ":"), sort_keys=True).encode()).digest()
    with _CACHE_LOCK:
        if key in _REFERENCE_CACHE:
            _REFERENCE_CACHE.move_to_end(key)
            return {**_REFERENCE_CACHE[key], "cached": True}
    result = estimate(snapshot, 0, seconds, additional_samples=additional_samples)
    if "high" in result or result.get("layout") or result["status"] == "INFEASIBLE":
        with _CACHE_LOCK:
            _REFERENCE_CACHE[key] = dict(result)
            _REFERENCE_CACHE.move_to_end(key)
            if len(_REFERENCE_CACHE) > _MAX_CACHED:
                _REFERENCE_CACHE.popitem(last=False)
    return result


def solve_frame(replay, index, seconds, *, proof, use_cache=False, additional_samples=None):
    start = perf_counter()
    layout_mode = replay.get("settings",{}).get("valuation_prior") == "rich_layout"
    reference_seconds = max(2., seconds) if layout_mode else .85
    reference = (cached_estimate(replay, index, additional_samples, reference_seconds) if use_cache
                 else estimate(replay, index, reference_seconds, additional_samples=additional_samples))
    price_pairs = reference.pop("mean_tables")
    if proof:
        result = solver.solve_frame(replay, index, seconds)
        low, high = result["lower"], result["upper"]
        if "INFEASIBLE" in {low["status"], high["status"]}:
            reference = {**reference, "status": "INFEASIBLE"}
            for key in ("value", "low", "high", "known_value", "hidden_value", "by_rarity", "items", "cells","layout"):
                reference.pop(key, None)
    else:
        result = {key: {"status": "NOT_REQUESTED", "outer": None, "value": None, "layout": []}
                  for key in ("lower", "upper")}
        result.update(catalog_size=reference["catalog_size"], mean_tables=price_pairs)
    return {**result, "estimate": reference, "total_seconds": perf_counter() - start}
