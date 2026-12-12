"""Hard valuation constraints for a replayed auction."""

from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
from math import ceil, floor, gcd, prod
from time import perf_counter

from ortools.sat.python import cp_model

from .linear_bounds import packing_bounds
from .price_lattice import MAX_SHIFT_BITS, MAX_TOTAL_BITS, counts_for_value, reachable_pairs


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


@lru_cache(maxsize=64)
def reachable_cell_totals(pairs, costs):
    """Bounded knapsack over (occupied cells, price), allowing item duplicates."""
    if not pairs or not costs:
        return frozenset(pair for pair in pairs if pair == (0,0))
    base = min(price // area for area,price in costs)
    unit = gcd(*(price-base*area for area,price in costs))
    if not unit:
        return frozenset((n,total) for n,total in pairs if total == n*base)
    targets = [(n,total,(total-base*n)//unit) for n,total in pairs
               if n >= 0 and total >= base*n and (total-base*n) % unit == 0]
    if not targets:
        return frozenset()
    cap = max(n for n,_,_ in targets)
    limit = max(bit for _,_,bit in targets)
    steps = [(area,(price-base*area)//unit) for area,price in costs
             if area <= cap and (price-base*area)//unit <= limit]
    if limit > MAX_TOTAL_BITS or (limit+1)*cap*len(steps) > MAX_SHIFT_BITS:
        return frozenset((n,total) for n,total,_ in targets)
    mask = (1 << (limit+1)) - 1
    bits = [1]
    for n in range(1,cap+1):
        current = 0
        for area,step in steps:
            if area <= n:
                current |= bits[n-area] << step
        bits.append(current & mask)
    return frozenset((n,total) for n,total,bit in targets if (bits[n] >> bit) & 1)


def cell_average_pairs(displayed, capacity, items):
    """Possible (occupied cells, total price) at the game's displayed precision."""
    items = list(items)
    if not items:
        return []
    m = cents(displayed)
    unit = gcd(*(item["value"] for item in items)) or 1
    low, high = cell_price_bounds(items, capacity)
    pairs = []
    for area in range(1, capacity + 1):
        if low[area] is None:
            continue
        first = max(low[area], -(-((2*m-1)*area)//200))
        last = min(high[area], ((2*m+1)*area-1)//200)
        pairs.extend((area, value) for value in range(-(-first//unit)*unit, last+1, unit))
    costs = tuple(sorted({(item["area"],item["value"]) for item in items}))
    return sorted(reachable_cell_totals(tuple(pairs),costs))


def extreme_level(metric, value):
    if metric == "rarity":
        return RARITIES.index(value)
    if metric not in ("value", "area"):
        raise ValueError(f"未知最高值指标 {metric}")
    return nonnegative_int(value)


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


def with_opening_roster(clue):
    """The unspent opening_board reader certifies the whole board twice."""
    if ("possible_anchors" in clue or clue.get("kind")!="reveal" or not clue.get("same_category")
            or ye_source_round(clue)!=1 or len(clue.get("where",{}).get("categories",()))!=1):
        return clue
    proof = clue["source"].get("association") or {}
    if proof.get("method")!="opening_board":
        return clue
    positions = {(a["row"],a["col"]) for a in proof.get("anchors",())
                 if {"outline","rarity","category"} <= set(a.get("fields",()))}
    targets = clue.get("targets",[])
    if len(positions)<2 or positions!=set(map(tuple,targets)):
        return clue
    return {**clue,"possible_anchors":targets}


def load_state(frames, index):
    """Compose confirmed deltas in timeline order. Corrections edit the source frame."""
    anchors = {}
    clues = {}
    confirmed = {}
    for frame in frames[:index + 1]:
        skill = frame.get("yeSkill") or {}
        if skill.get("active") is True and skill.get("character", "叶瞬光") == "叶瞬光":
            for row in skill.get("rounds", ()):
                turn, category, at = row.get("skillRound"), row.get("category"), row.get("time")
                if (row.get("status") == "confirmed" and type(turn) is int and turn in (1,2,3)
                        and turn <= skill.get("currentRound",0) and isinstance(category,str) and category
                        and (at is None or at <= frame.get("time",0) + .005001)):
                    confirmed[turn] = category
        if frame.get("phase") == "settlement" and frame.get("complete_board") is True:
            anchors.clear()
        for mark in frame.get("marks", []):
            anchor = (int(mark["row"]), int(mark["col"]))
            dest = anchors.setdefault(anchor, {})
            excluded = mark.get("excluded_categories")
            if excluded:
                if not isinstance(excluded, list) or not all(isinstance(name, str) for name in excluded):
                    raise ValueError("位置排除的品类须为列表")
                dest["excluded_categories"] = sorted(set(dest.get("excluded_categories", ())).union(excluded))
            for key in ("rarity", "category", "width", "height", "item_id", "cells"):
                # A dashed marker identifies the origin of an item. Even if a
                # reader supplied the visible chip's dimensions, they describe
                # that chip only. Earlier independent shape evidence still holds.
                if mark.get("outline") == "dashed" and key in ("width", "height", "cells"):
                    continue
                value = mark.get(key)
                if value in (None, ""):
                    continue
                if key in dest and dest[key] != value:
                    raise ValueError(f"R{anchor[0]} C{anchor[1]} 的 {key} 在不同定帧中冲突")
                dest[key] = value
        for clue in frame.get("clues", []):
            if not clue.get("enabled", True):
                continue
            clue = with_opening_roster(clue)
            if clue.get("same_category"):
                positions = clue.get("targets")
                if (clue["kind"] != "reveal" or clue["same_category"] is not True or
                    not isinstance(positions, list) or not positions or
                    any(not isinstance(pos,(list,tuple)) or len(pos) != 2 or
                        any(type(n) is not int for n in pos) for pos in positions)):
                    raise ValueError("同品类线索需要至少一个有效的物品起点")
            if "possible_anchors" in clue:
                positions = clue["possible_anchors"]
                if (clue["kind"] != "reveal" or not isinstance(positions,list) or
                    any(not isinstance(pos,(list,tuple)) or len(pos) != 2 or
                        any(type(n) is not int for n in pos) or tuple(pos) not in anchors for pos in positions)):
                    raise ValueError("全品类轮廓的可能位置须来自本帧或此前已标出的物品左上角")
            if "excluded_anchors" in clue:
                positions = clue["excluded_anchors"]
                where = clue.get("where",{})
                field = next(iter(where),None)
                if (clue["kind"] != "reveal" or len(where)!=1 or field not in ("categories","rarities") or
                        not isinstance(where[field],list) or not where[field] or
                        not all(isinstance(v,str) and v and (field!="rarities" or v in RARITIES) for v in where[field]) or
                        not isinstance(positions,list) or any(not isinstance(pos,(list,tuple)) or
                        len(pos)!=2 or any(type(v) is not int or v<1 for v in pos) for pos in positions)):
                    raise ValueError("品类或品质禁起点需要有效的范围和棋盘坐标")
            if clue["kind"] == "all" and clue.get("value") in (None, ""):
                # Older drafts can contain verified locations without the
                # final item count. Keep their positive position evidence.
                clue = {**clue, "kind":"reveal"}
            key = str(clue.get("id") or (len(clues), index))
            if key in clues and clue != clues[key]:
                raise ValueError(f"线索 ID {key} 在不同定帧中冲突")
            clues[key] = clue
    active = list(clues.values())
    # Older archives can record the selected category without linking any new
    # outlines. It still reserves this category for the corresponding turn.
    for clue in active:
        turn = ye_source_round(clue)
        scope = clue.get("where", {}).get("categories", ())
        if (turn is not None and clue.get("selection") == "all" and clue["kind"] in ("all","reveal")
                and len(scope) == 1 and turn not in confirmed):
            confirmed[turn] = scope[0]
    if confirmed:
        for i, clue in enumerate(active):
            turn = ye_reveal_round(clue)
            if turn is None:
                continue
            other = {cat for n,cat in confirmed.items() if n != turn}
            where = clue.get("where", {})
            names = where.get("categories")
            if turn in confirmed or names is not None:
                pool = names if names is not None else [confirmed[turn]]
                allowed = [cat for cat in pool if cat not in other and (turn not in confirmed or cat==confirmed[turn])]
                active[i] = {**clue,"where":{**where,"categories":allowed}}
            elif other:
                # An unscoped group may use any other catalog category. Only
                # its confirmed origins are occupied, not every candidate cell.
                for pos in clue["targets"]:
                    mark = anchors.setdefault(tuple(pos), {})
                    mark["excluded_categories"] = sorted(other.union(mark.get("excluded_categories", ())))
    return anchors, active


def cell_price_bounds(items, capacity):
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
    return lows, highs


def area_bounds(items, capacity, minimum, exact):
    """An unbounded knapsack relaxation used even if spatial search times out."""
    items = list(items)
    lows, highs = cell_price_bounds(items, capacity)
    allowed = [n for n in range(minimum, capacity + 1) if lows[n] is not None and (not exact or exact == {n})]
    if not allowed:
        return 0, capacity * max((item["value"] for item in items), default=0)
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
    if item["category"] in mark.get("excluded_categories", ()):
        return False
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
        key = (attributes, shape, tuple(mark.get("excluded_categories", ())))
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
    if len(options) > 1:
        prune_neighbor_shapes(options, owners, rows, cols)
    return owners, options


def prune_neighbor_shapes(options, owners, rows, cols):
    """Every possible footprint must leave room for each other known item."""
    domains = {}
    for anchor, candidates in options.items():
        r, c = anchor
        shapes = {item["cells"]: item for item in candidates}
        domains[anchor] = {
            shape: sum(1 << ((r + dr - 1)*cols + c + dc - 1) for dr, dc in shape)
            for shape, item in shapes.items() if fits_position(item, anchor, owners, rows, cols)
        }
    reach = {}
    for anchor, domain in domains.items():
        reach[anchor] = 0
        for mask in domain.values():
            reach[anchor] |= mask
    neighbors = {a: [b for b in domains if b != a and reach[a] & reach[b]] for a in domains}
    pending = deque((a, b) for a in domains for b in neighbors[a])
    while pending:
        a, b = pending.popleft()
        if not domains[b]:
            continue  # Its empty pool already makes the full board infeasible.
        rejected = [shape for shape, mask in domains[a].items()
                    if all(mask & other for other in domains[b].values())]
        if rejected:
            for shape in rejected:
                del domains[a][shape]
            pending.extend((neighbor, a) for neighbor in neighbors[a] if neighbor != b)
    for (r, c), domain in domains.items():
        candidates = options[r, c]
        if any(item["cells"] not in domain for item in candidates):
            options[r, c] = [item for item in candidates if item["cells"] in domain]
        if domain:
            for dr, dc in set.intersection(*(set(shape) for shape in domain)):
                owners.setdefault((r + dr, c + dc), set()).add((r, c))


def ye_source_round(clue):
    source = clue.get("source") or {}
    turn = source.get("skillRound")
    if (source.get("character") == "叶瞬光" and
        type(turn) is int and turn in (1,2,3)):
        return turn
    return None


def ye_reveal_round(clue):
    return ye_source_round(clue) if clue.get("same_category") else None


def category_links(clues):
    # Two captures of the same skill activation can reveal disjoint anchors.
    groups, rounds = [], defaultdict(set)
    for clue in clues:
        if clue.get("same_category"):
            group = {tuple(pos) for pos in clue["targets"]}
            turn = ye_reveal_round(clue)
            if turn is not None:
                rounds[turn].update(group)
            elif len(group) > 1:
                groups.append((None, sorted(group)))
    return groups + [(turn, sorted(group)) for turn,group in sorted(rounds.items())]


def distinct_category_support(domains):
    """At most three skill rounds. Enumerate every injective assignment."""
    support = {turn: set() for turn in domains}
    turns = list(domains)
    def assign(chosen):
        if len(chosen) == len(turns):
            for turn, category in zip(turns, chosen):
                support[turn].add(category)
            return
        for category in domains[turns[len(chosen)]].difference(chosen):
            assign((*chosen, category))
    assign(())
    return support


@lru_cache(maxsize=96)
def residual_sums(total, positive_weights):
    """Bit n tests whether catalog contributions can sum to n units, allowing duplicates."""
    unit = gcd(*positive_weights) or 1
    limit = total // unit
    steps = [v // unit for v in positive_weights if v <= total]
    if limit > MAX_TOTAL_BITS or (limit+1)*sum((limit//s).bit_length() for s in steps) > MAX_SHIFT_BITS:
        return unit, None  # Congruence and bounds still hold for large totals.
    mask = (1 << (limit+1)) - 1
    bits = 1
    for step in steps:
        while step <= limit:
            bits |= (bits << step) & mask
            step *= 2
    return unit, bits


def prune_inventory_options(choices, restricted, totals):
    """Apply each exact total after accounting for the other required origins."""
    changed = False
    for target, weights, unit, residues in totals:
        minima, fixed = {}, {}
        for pos, options in choices.items():
            domain = {weights.get(item["id"],0) for item in options}
            minima[pos] = min(domain, default=0)
            if len(domain) == 1:
                fixed[pos] = minima[pos]
        slack = target - sum(minima.values())
        remainder = target - sum(fixed.values())
        costs = set(weights.values()) | {0}
        @lru_cache(maxsize=None)
        def allowed(limit, rest):
            return {weight for weight in costs if weight <= limit and (rest-weight) % unit == 0 and
                    (residues is None or (residues >> ((rest-weight)//unit)) & 1)}

        # A candidate at a required origin replaces that origin's contribution.
        # An as-yet unmarked origin must fit *in addition* to all required items.
        elsewhere = allowed(slack, remainder)
        retained = defaultdict(set)
        for pos, options in choices.items():
            local = allowed(slack + minima[pos], remainder + fixed.get(pos,0))
            legal = [item for item in options if weights.get(item["id"],0) in local]
            if len(legal) != len(options):
                choices[pos] = legal
                changed = True
            for item in legal:
                if item["id"] in weights and weights[item["id"]] not in elsewhere:
                    retained[item["id"]].add(pos)
        for key, weight in weights.items():
            if weight not in elsewhere:
                positions = retained[key]
                restricted[key] = positions if key not in restricted else restricted[key] & positions
    return changed


def combined_inventory_exclusions(items, clues, capacity):
    """Test a proposed contributor against the other items left in the same scope."""
    scopes = defaultdict(list)
    for clue in clues:
        if clue["kind"] in NUMERIC_CLUES and clue.get("value") is not None:
            scope = tuple(sorted((k,tuple(sorted(v))) for k,v in clue.get("where", {}).items()))
            scopes[scope].append(clue)
    excluded = set()
    for scope, rules in scopes.items():
        counts, areas, values = set(), set(), set()
        averages = []
        for clue in rules:
            kind = clue["kind"]
            if kind == "average":
                averages.append(clue)
            else:
                field = areas if kind == "cells" else values if kind == "value" else counts
                field.add(nonnegative_int(clue["value"]))
        if not averages and not (counts and (areas or values) or areas and values):
            continue
        selector = dict(scope)
        pool = [item for item in items.values() if match(item, selector)]
        if not pool:
            continue
        prices = {i["value"] for i in pool}
        max_count = capacity // min(i["area"] for i in pool)

        def prune_by_count(pairs, metric):
            pairs = [(n,total) for n,total in pairs if 1 <= n <= max_count]
            weights = {i[metric] for i in pool}
            residuals = {(n-1,total-cost) for n,total in pairs for cost in weights if n>0 and cost<=total}
            reachable = set(reachable_pairs(sorted(residuals), weights))
            possible = {cost for cost in weights if any((n-1,total-cost) in reachable for n,total in pairs)}
            excluded.update(i["id"] for i in pool if i[metric] not in possible)

        def prune_by_cells(pairs):
            lows, highs = cell_price_bounds(pool, capacity)
            costs = tuple(sorted({(i["area"],i["value"]) for i in pool}))
            residuals = {(cells-area,total-price) for cells,total in pairs for area,price in costs
                         if 0 <= cells-area <= capacity and lows[cells-area] is not None and
                         lows[cells-area] <= total-price <= highs[cells-area]}
            reachable = reachable_cell_totals(tuple(sorted(residuals)), costs)
            possible = {(area,price) for area,price in costs
                        if any((cells-area,total-price) in reachable for cells,total in pairs)}
            excluded.update(i["id"] for i in pool if (i["area"],i["value"]) not in possible)

        for n in counts:
            for total in values:
                prune_by_count([(n,total)], "value")
            for area in areas:
                prune_by_count([(n,area)], "area")
        for area in areas:
            for total in values:
                prune_by_cells([(area,total)])
        for clue in averages:
            if clue.get("metric") == "per_cell":
                pairs = cell_average_pairs(clue["value"],capacity,pool)
                prune_by_cells([(n,total) for n,total in pairs if (not areas or n in areas)
                                and (not values or total in values)])
            else:
                pairs = average_pairs(clue["value"],max_count,prices)
                prune_by_count([(n,total) for n,total in pairs if (not counts or n in counts)
                                and (not values or total in values)], "value")
    return excluded


def total_rules(items, clues):
    """Exact additive totals include the remainder of two nested catalog scopes."""
    stated = {}
    for clue in clues:
        kind = clue["kind"]
        if kind not in ("all","count","cells","value") or clue.get("value") is None:
            continue
        group = frozenset(key for key,item in items.items() if match(item,clue.get("where",{})))
        stated[kind if kind != "all" else "count", group] = nonnegative_int(clue["value"])
    combined = dict(stated)
    for (kind,whole), total in stated.items():
        for (other,part), subtotal in stated.items():
            if other == kind and part and part < whole and subtotal <= total:
                combined[kind,whole-part] = total-subtotal
    def weights(kind, group):
        attr = "area" if kind == "cells" else "value"
        return {key:1 if kind == "count" else items[key][attr] for key in group}
    totals = []
    for (kind,group),total in combined.items():
        amounts = weights(kind,group)
        unit,bits = residual_sums(total,tuple(sorted(set(amounts.values()) - {0})))
        totals.append((total,amounts,unit,bits))
    return totals


def origin_masks(items, choices, owners, restricted, rows, cols, extent_cap):
    """Bitsets of still possible top-left origins for each catalog item."""
    def bit(pos):
        return 1 << ((pos[0]-1)*cols+pos[1]-1)
    marked = defaultdict(int)
    for pos, options in choices.items():
        origin = bit(pos)
        for item in options:
            marked[item["id"]] |= origin
    occupied = sum(bit(pos) for pos in owners)
    board_limit = (1 << (extent_cap if extent_cap is not None else rows*cols)) - 1
    by_shape = {}
    masks = {}
    for key,item in items.items():
        shape = item["cells"]
        if shape not in by_shape:
            base = sum(1 << (dr*cols+dc) for dr,dc in shape)
            mask = 0
            for r in range(rows-item["height"]+1):
                for c in range(cols-item["width"]+1):
                    offset = r*cols+c
                    if not ((base << offset) & (occupied | ~board_limit)):
                        mask |= 1 << offset
            by_shape[shape] = mask
        mask = by_shape[shape] | marked[key]
        if key in restricted:
            mask &= sum(bit(pos) for pos in restricted[key])
        masks[key] = mask
    return masks


@lru_cache(maxsize=128)
def spatial_average_pairs(displayed, per_cell, maximum, costs):
    if per_cell:
        pool = ({"area":a,"value":v} for a,v in costs)
        return tuple(cell_average_pairs(displayed,maximum,pool))
    return tuple(average_pairs(displayed,maximum,{v for _,v in costs}))


def prune_closed_scope(choices, costs, origins, cols, targets):
    """Join the per-origin contributions when a category/grade can occur only at known anchors."""
    groups = []
    remaining = origins
    for pos,pool in choices.items():
        bit = 1 << ((pos[0]-1)*cols+pos[1]-1)
        if remaining & bit:
            domain = {costs.get(i["id"],(0,0)) for i in pool}
            groups.append((pos,domain))
            remaining ^= bit
    if remaining or not groups or not targets:
        return False
    max_units = max(n for n,_ in targets)
    max_total = max(v for _,v in targets)
    # The live preview is time-bounded. Do not remove a candidate if a
    # complete pass would exceed the state budget. Exact CP remains available.
    budget = 80_000
    groups.sort(key=lambda pair:len(pair[1]))
    prefix = [{(0,0)}]
    for pos,domain in groups:
        budget -= len(prefix[-1])*len(domain)
        if budget < 0:
            return False
        prefix.append({(n+u,total+v) for n,total in prefix[-1] for u,v in domain
                       if n+u<=max_units and total+v<=max_total})
    valid = prefix.pop().intersection(targets)
    if not valid:
        return False
    changed = False
    for (pos,domain),prior in zip(reversed(groups),reversed(prefix)):
        supported, before = set(), set()
        for n,total in prior:
            for u,v in domain:
                if (n+u,total+v) in valid:
                    supported.add((u,v))
                    before.add((n,total))
        valid = before
        if supported != domain:
            choices[pos] = [i for i in choices[pos] if costs.get(i["id"],(0,0)) in supported]
            changed = True
    return changed


def prune_spatial_average(clue, keys, items, choices, restricted, masks, capacity, cols):
    """Reserve fixed contributions, then test the displayed mean against remaining space and prices."""
    per_cell = clue.get("metric") == "per_cell"
    origin_union = 0
    cost = {}
    for key in keys:
        origin_union |= masks[key]
        cost[key] = (items[key]["area"] if per_cell else 1,items[key]["value"])
    costs = tuple(sorted(set(cost.values())))
    limit = min(capacity, origin_union.bit_count() * max(u for u,_ in costs))
    minimum, fixed = 0, {}
    for pos,pool in choices.items():
        values = {cost.get(i["id"],(0,0)) for i in pool}
        minimum += min((u for u,_ in values),default=0)
        if len(values)==1 and (0,0) not in values:
            fixed[pos] = values.pop()
    pairs = [(n,total) for n,total in spatial_average_pairs(str(clue["value"]),per_cell,limit,costs) if n>=minimum]
    units = sum(u for u,_ in fixed.values())
    price = sum(v for _,v in fixed.values())
    def reachable_residuals(queries):
        if per_cell:
            return reachable_cell_totals(tuple(sorted(queries)),costs)
        return set(reachable_pairs(sorted(queries),[v for _,v in costs]))
    if fixed:
        residuals = reachable_residuals({(n-units,total-price) for n,total in pairs if n>=units and total>=price})
        pairs = [(n,total) for n,total in pairs if (n-units,total-price) in residuals]
    if not pairs:
        # The exact model reports the contradiction; no witness can be inferred here.
        return 0,False
    lower = min(n for n,_ in pairs)
    largest = max(u for u,_ in costs)
    min_origins = (lower+largest-1)//largest
    # The scope may be closed by Ye's reveal or by the remaining shape/rarity
    # domains. Multiplying a mean by its count alone misses the price choices
    # on the other specific items.
    closed_changed = prune_closed_scope(choices,cost,origin_union,cols,pairs)
    if not fixed and minimum==0 and limit==capacity:
        # The catalog-only pass has already tested this same unrestricted mean.
        return min_origins,closed_changed
    costs_with_zero = set(costs) | {(0,0)}
    if len(costs_with_zero)*len(pairs)*(len(set(fixed.values()))+1)>60_000:
        return min_origins,closed_changed
    @lru_cache(maxsize=None)
    def allowed(restore):
        ru,rv = restore
        remaining = [(n-units+ru,total-price+rv) for n,total in pairs]
        queries = {(n-u,total-v) for n,total in remaining for u,v in costs_with_zero if n>=u and total>=v}
        reachable = reachable_residuals(queries)
        return {contribution for contribution in costs_with_zero if any(
            (n-contribution[0],total-contribution[1]) in reachable for n,total in remaining)}
    changed = closed_changed
    outside = allowed((0,0))
    kept = defaultdict(set)
    for pos,pool in choices.items():
        local = allowed(fixed.get(pos,(0,0)))
        legal = [i for i in pool if cost.get(i["id"],(0,0)) in local]
        if len(legal)!=len(pool):
            choices[pos] = legal
            changed = True
        for i in legal:
            if i["id"] in cost and cost[i["id"]] not in outside:
                kept[i["id"]].add(pos)
    for key,contribution in cost.items():
        if contribution not in outside:
            positions = kept[key]
            if key in restricted:
                positions = restricted[key] & positions
            if restricted.get(key) != positions:
                restricted[key] = positions
                changed = True
    return min_origins,changed


def propagate_spatial_facts(items, choices, owners, restricted, totals, clues, rows, cols, extent_cap):
    """Overlapping placements count separately, giving an upper bound on possible origins."""
    masks = origin_masks(items,choices,owners,restricted,rows,cols,extent_cap)
    changed = False

    def require_origins(keys, lower, available=None):
        nonlocal changed
        mask = 0
        for key in keys:
            mask |= masks[key]
        if available is not None:
            mask &= available
        if lower < 1 or mask.bit_count() != lower:
            return
        while mask:
            bit = mask & -mask
            mask ^= bit
            r,c = divmod(bit.bit_length()-1,cols)
            pos = r+1,c+1
            old = choices.get(pos)
            pool = items.values() if old is None else old
            legal = [item for item in pool if item["id"] in keys and masks[item["id"]] & bit]
            if old is None or len(old) != len(legal):
                choices[pos] = legal
                owners.setdefault(pos,set()).add(pos)
                changed = True

    # The maximum weight of one contributor gives a minimum number of
    # distinct origins. If that is all the space left, each origin must contribute.
    for total,weights,_,_ in totals:
        keys = {key for key,w in weights.items() if w and masks[key]}
        largest = max((weights[key] for key in keys), default=0)
        if largest:
            require_origins(keys, (total+largest-1)//largest)

    for clue in clues:
        kind = clue["kind"]
        if kind not in ("extreme","average"):
            continue
        keys = {k for k,v in items.items() if masks[k] and match(v,clue.get("where",{}))}
        if not keys:
            continue
        if kind == "average":
            lower,pruned = prune_spatial_average(clue,keys,items,choices,restricted,masks,rows*cols,cols)
            require_origins(keys,lower)
            changed |= pruned
            continue
        metric = clue["metric"]
        levels = {k:extreme_level(metric,items[k][metric]) for k in keys}
        # A required outline or a skill group can already guarantee a floor
        # even when none of its surviving catalog IDs has been identified.
        floor = max((min(levels[i["id"]] for i in pool) for pool in choices.values()
                     if pool and all(i["id"] in keys for i in pool)), default=0)
        for other in clues:
            if other["kind"] != "extreme" or "maximum" not in other or other["metric"]!=metric:
                continue
            subset = {k for k,i in items.items() if masks[k] and match(i,other.get("where",{}))}
            if subset and subset <= keys:
                floor = max(floor,extreme_level(metric,other["maximum"]))
        stated = extreme_level(metric,clue["maximum"]) if "maximum" in clue else None
        witness = {k for k in keys if levels[k] >= floor and
                   (stated is None or levels[k] == stated) and
                   (not clue.get("sample_metric") or items[k][clue["sample_metric"]] == clue["value"])}
        targets = [tuple(p) for p in clue.get("targets",())]
        for pos in targets:
            bit = 1 << ((pos[0]-1)*cols+pos[1]-1)
            viable_levels = {levels[k] for k in witness if masks[k] & bit}
            witness = {k for k in witness if levels[k] in viable_levels}
        ceiling = max((levels[k] for k in witness), default=-1)
        for key in keys:
            if levels[key] > ceiling and restricted.get(key) != set():
                restricted[key] = set()
                changed = True
        if not targets:
            require_origins(witness,1)
        for pos in targets:
            legal = [i for i in choices[pos] if i["id"] in witness]
            if len(legal) != len(choices[pos]):
                choices[pos] = legal
                changed = True
    return changed


def prefix_limit(settings, clues, capacity):
    """Only an exhaustive area measurement can truncate the row-major candidate board."""
    if not settings.get("prefix", True):
        return None
    totals, grades = [], {}
    for clue in clues:
        if clue["kind"] != "cells":
            continue
        where = clue.get("where") or {}
        if not where:
            totals.append(nonnegative_int(clue["value"]))
        elif set(where) == {"rarities"} and len(where["rarities"]) == 1:
            grades[where["rarities"][0]] = nonnegative_int(clue["value"])
    if all(q in grades for q in RARITIES):
        totals.append(sum(grades[q] for q in RARITIES))
    return min(capacity, *totals) if totals else None


def inspection_geometry(items, marks, clues, rows, cols, extent_cap=None):
    """Use confirmed clue anchors and complete reveals in the spatial preview and estimate."""
    requirements = defaultdict(list)
    minimums = defaultdict(dict)
    linked = category_links(clues)
    totals = total_rules(items,clues)

    # Catalog ID -> its only possible origins; an empty set excludes it everywhere.
    restricted = {key:set() for key in combined_inventory_exclusions(items,clues,rows*cols)}
    for clue in clues:
        if clue["kind"] not in {"all", "reveal", "extreme"}:
            continue
        targets = {tuple(map(int, pos)) for pos in clue.get("targets", [])}
        if clue["kind"] == "extreme":
            metric = clue["metric"]
            scope = clue.get("where", {})
            # A positive scoped total proves at least one contributor exists,
            # even when its location is unknown. It is a witness for this
            # maximum only if *every* possible contributor is inside its scope.
            levels = {key:RARITIES.index(item["rarity"]) if metric == "rarity" else item[metric]
                      for key,item in items.items() if match(item,scope)}
            floors = []
            measured = clue.get("sample_metric")
            if "maximum" in clue or measured:
                peak = {level for key,level in levels.items() if not measured or items[key][measured] == clue["value"]}
                if "maximum" in clue:
                    peak &= {extreme_level(metric, clue["maximum"])}
                if peak:
                    floors.append(min(peak))
                ceiling = max(peak, default=-1)
                for key,level in levels.items():
                    if level > ceiling:
                        restricted[key] = set()
            for total,weights,_,_ in totals:
                if total:
                    contributors = {key for key,weight in weights.items() if weight}
                    if contributors and contributors <= levels.keys():
                        floors.append(min(levels[key] for key in contributors))
            for other in clues:
                if other["kind"] == "extreme" and "maximum" in other and other["metric"] == metric and other.get("where",{}) == scope:
                    floors.append(extreme_level(metric, other["maximum"]))
            for mark in marks.values():
                facts = {**mark, **items.get(mark.get("item_id"), {})}
                if "cells" in facts and "area" not in facts:
                    facts["area"] = len(item_cells(facts))
                if any(facts.get(SELECTOR_FIELDS.get(key)) not in values for key, values in scope.items()):
                    continue
                value = facts.get(metric)
                if value is None:
                    continue
                level = RARITIES.index(value) if metric == "rarity" else value
                floors.append(level)
            if floors:
                floor = max(floors)
                for pos in targets:
                    minimums[pos][metric] = max(floor, minimums[pos].get(metric, 0))
        for pos in sorted(targets):
            requirements[pos].append(clue)
        if "possible_anchors" in clue:
            origins = {tuple(pos) for pos in clue["possible_anchors"]}
        elif clue["kind"] == "all" and clue.get("value") is not None and nonnegative_int(clue["value"]) == len(targets):
            origins = targets
        else:
            origins = None
        if clue.get("excluded_anchors"):
            denied = {tuple(pos) for pos in clue["excluded_anchors"]}
            if any(r>rows or c>cols for r,c in denied):
                raise ValueError("排除的起点超出棋盘范围")
            if origins is None:
                origins = {(r,c) for r in range(1,rows+1) for c in range(1,cols+1)}
            origins -= denied
        if origins is None:
            continue
        for key, item in items.items():
            if match(item, clue.get("where", {})):
                restricted[key] = restricted[key] & origins if key in restricted else origins
    anchors = {**dict.fromkeys(requirements, {}), **marks}
    owners, choices = required_geometry(items, anchors, rows, cols)
    changed = False
    for anchor, candidates in choices.items():
        wanted = requirements.get(anchor, ())
        if not (wanted or restricted or extent_cap is not None):
            continue
        r, c = anchor
        legal = [item for item in candidates if
                 (item["id"] not in restricted or anchor in restricted[item["id"]])
                 and all(match(item, clue.get("where", {})) and
                         (not clue.get("sample_metric") or item[clue["sample_metric"]] == clue["value"])
                         for clue in wanted)
                 and all((RARITIES.index(item["rarity"]) if metric == "rarity" else item[metric]) >= floor
                         for metric, floor in minimums.get(anchor, {}).items())
                 and (extent_cap is None or (r-1)*cols+c + max(dr*cols+dc for dr,dc in item["cells"]) <= extent_cap)]
        if len(legal) != len(candidates):
            choices[anchor] = legal
            changed = True
    if changed:
        prune_neighbor_shapes(choices, owners, rows, cols)
    # Revisit overlapping reveals after either a neighbor's shape or another
    # group's category pool shrinks. Every pass removes an item or stops.
    has_spatial_facts = totals or any(c["kind"] in ("extreme","average") for c in clues)
    while linked or has_spatial_facts:
        changed = prune_inventory_options(choices, restricted, totals)
        domains = [set.intersection(*({item["category"] for item in choices[pos]} for pos in group))
                   for _,group in linked]
        rounds = {turn: domain for (turn,_),domain in zip(linked,domains) if turn is not None}
        support = distinct_category_support(rounds)
        for (turn,group), local in zip(linked,domains):
            shared = support.get(turn,local)
            for pos in group:
                options = choices[pos]
                legal = [item for item in options if item["category"] in shared]
                if len(legal) != len(options):
                    choices[pos] = legal
                    changed = True
        if has_spatial_facts:
            changed |= propagate_spatial_facts(items,choices,owners,restricted,totals,clues,rows,cols,extent_cap)
            for pos,pool in choices.items():
                legal = [i for i in pool if i["id"] not in restricted or pos in restricted[i["id"]]]
                if len(legal) != len(pool):
                    choices[pos] = legal
                    changed = True
        if not changed:
            break
        prune_neighbor_shapes(choices, owners, rows, cols)
    return owners, choices, restricted


def fits_position(item, anchor, owners, rows, cols):
    r, c = anchor
    return (1 <= r <= rows - item["height"] + 1 and 1 <= c <= cols - item["width"] + 1
            and all((r + dr, c + dc) not in owners or owners[(r + dr, c + dc)] == {anchor}
                    for dr, dc in item["cells"]))


class Warehouse:
    def __init__(self, replay, index, *, compact=False, factorized=False, query_cells=(), exact_items=False):
        self.model = cp_model.CpModel()
        settings = replay.get("settings", {})
        self.rows, self.cols = board_dimensions(settings)
        self.capacity = self.rows * self.cols
        self.marks, clues = load_state(replay.get("frames", []), index)
        self.clues = clues
        self.price_clues = sum(clue["kind"] in {"average", "value"} for clue in clues)
        self.at = {coordinate: [] for coordinate in self.marks}
        self.cover = {(r, c): [] for r in range(1, self.rows + 1) for c in range(1, self.cols + 1)}
        self.placements = []
        self.price_pairs = []
        self.ignored_clues = []
        self.possible_items = available_catalog(replay, settings)
        self.clue_ids = {}
        self.required_owners, marked = required_geometry(self.possible_items, self.marks, self.rows, self.cols)
        if exact_items:
            self.required_owners, marked, _ = inspection_geometry(
                self.possible_items, self.marks, clues, self.rows, self.cols)
            self.at = {pos: [] for pos in marked}
        targets = {self._anchor(pos) for clue in clues if clue["kind"] in {"all", "reveal", "extreme"}
                   for pos in clue.get("targets", [])}
        self.observed_origins = set(self.marks) | targets
        self.targets = {anchor: [] for anchor in targets}
        self.anonymous = defaultdict(list)
        self.quantities = defaultdict(list)
        self.excluded_scopes = {}
        self.excluded_amounts = defaultdict(list)
        by_origin = defaultdict(list)
        for clue in clues:
            if clue.get("excluded_anchors"):
                key = id(clue)
                self.excluded_scopes[key] = clue["where"]
                for pos in set(map(tuple,clue["excluded_anchors"])):
                    by_origin[self._anchor(pos)].append(key)
        self.origin_rules = {pos:tuple(keys) for pos,keys in by_origin.items()}
        self.inventory = []
        self.query_cells = frozenset(query_cells)
        self.aliases = {}
        self._place(marked, clues if (compact or factorized) and not exact_items else None, factorized)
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
        skill_turns = {ye_reveal_round(clue) for clue in clues} - {None}
        categories = {item["category"] for item in self.possible_items.values()}
        self.skill_choices = {turn: {cat: self.model.new_bool_var("round_category") for cat in categories}
                             for turn in sorted(skill_turns)}
        for flags in self.skill_choices.values():
            self.model.add_at_most_one(flags.values())
        for category in categories:
            if len(skill_turns) > 1:
                self.model.add_at_most_one(flags[category] for flags in self.skill_choices.values())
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
        groups_by_pool = {}
        for anchor in self.cover:
            r, c = anchor
            anonymous = factorized and anchor not in self.at and anchor not in self.targets
            items = shapes if anonymous else marked_candidates.get(anchor, unmarked)
            items = [item for item in items if fits_position(item, anchor, self.required_owners, self.rows, self.cols)]
            if anchor in self.at:
                self.anchor_counts[f"{r},{c}"] = len(items)
                if signatures is not None:
                    items = value_extremes(items, signatures)
            expanded = set()
            for item in items:
                shape = item["cells"]
                if shape in expanded:
                    continue
                cells = tuple((r + dr, c + dc) for dr, dc in shape)
                if self.query_cells and not self.query_cells.isdisjoint(cells):
                    # Lift just the placements touching a queried cell out of the
                    # anonymous inventory. Keep every interchangeable catalog ID,
                    # including middle prices dropped from the bounds model.
                    pool = marked_candidates.get(anchor, all_items)
                    if id(pool) not in groups_by_pool:
                        groups = defaultdict(lambda: defaultdict(list))
                        for candidate in pool:
                            groups[candidate["cells"]][signatures[candidate["id"]]].append(candidate)
                        groups_by_pool[id(pool)] = groups
                    for group in groups_by_pool[id(pool)][shape].values():
                        p = self._add_placement(anchor, cells, group[0], False)
                        self.aliases[p.var.index] = group
                    expanded.add(shape)
                else:
                    self._add_placement(anchor, cells, item, anonymous)
        for pool, positions in self.anonymous.items():
            shape, rules = pool
            for item in by_shape[shape]:
                amount = self.model.new_int_var(0, min(len(positions), self.capacity // item["area"]), "quantity")
                term = InventoryTerm(item, amount)
                self.inventory.append(term)
                self.quantities[pool].append(term)
                self._index_excluded(rules, item, amount)
            self.model.add(sum(term.amount for term in self.quantities[pool]) == sum(p.var for p in positions))

    def _index_excluded(self, rules, item, amount):
        for rule in rules:
            if match(item,self.excluded_scopes[rule]):
                self.excluded_amounts[rule].append(amount)

    def _add_placement(self, anchor, cells, item, anonymous):
        p = Placement(item, *anchor, cells, self.model.new_bool_var(f"p{len(self.placements)}"))
        self.placements.append(p)
        rules = self.origin_rules.get(anchor, ())
        if anonymous:
            # Anonymous items can exchange origins only inside a pool with
            # identical forbidden-origin rules, even when their shapes match.
            self.anonymous[item["cells"],rules].append(p)
        else:
            self.inventory.append(InventoryTerm(item, p.var, p.var))
            self._index_excluded(rules, item, p.var)
        if anchor in self.at:
            self.at[anchor].append(p)
        if anchor in self.targets:
            self.targets[anchor].append(p)
        for cell in cells:
            self.cover[cell].append(p)
        return p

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
            if "maximum" in clue:
                level = extreme_level(metric, clue["maximum"])
                self.model.add(limit == level).only_enforce_if(flag)
                self.model.add(sum(term.amount for term in entries if score(term.item) == level) >= 1).only_enforce_if(flag)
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
            if clue.get("excluded_anchors"):
                self.model.add(sum(self.excluded_amounts[id(clue)]) == 0).only_enforce_if(flag)
            if "possible_anchors" in clue:
                # A shape-and-rarity reveal only bounds where matching items
                # may originate. Other categories may occupy those same anchors.
                origins = {self._anchor(pos) for pos in clue["possible_anchors"]}
                allowed = [p.var for pos in origins for p in self.at[pos] if match(p.item, selector)]
                self.model.add(sum(term.amount for term in entries) == sum(allowed)).only_enforce_if(flag)
            related = []
            for position in clue.get("targets", []):
                options = self._target_options(position, selector)
                self.model.add(sum(p.var for p in options) == 1).only_enforce_if(flag)
                if clue.get("same_category"):
                    by_category = defaultdict(list)
                    for p in options:
                        by_category[p.item["category"]].append(p.var)
                    related.append(by_category)
            turn = ye_reveal_round(clue)
            if turn is not None:
                for amounts in related:
                    for name, choice in self.skill_choices[turn].items():
                        self.model.add(sum(amounts.get(name,())) == choice).only_enforce_if(flag)
            elif len(related) > 1:
                first = related[0]
                for other in related[1:]:
                    for name in first.keys() | other.keys():
                        self.model.add(sum(first.get(name,())) == sum(other.get(name,()))).only_enforce_if(flag)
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
    if clue.get("metric") == "per_cell":
        max_count = capacity
        denominator = sum(item["area"] * var for item, var in entries)
        pairs = cell_average_pairs(clue["value"], capacity, (item for item, _ in entries))
    else:
        denominator = count
        pairs = average_pairs(clue["value"], max_count, prices)
    if not pairs:
        model.add_bool_or([]).only_enforce_if(flag)
        return pairs
    n = model.new_int_var(0, max_count, "group_count")
    v = model.new_int_var(0, max_count * (max(prices) // unit), "group_value")
    model.add(n == denominator)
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
        if clue.get("same_category"):
            metrics = ("category",)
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


def cell_options(items, owners, choices, restricted, rows, cols, row, col, extent_cap=None):
    if not (1 <= row <= rows and 1 <= col <= cols):
        raise ValueError("查询坐标超出棋盘")
    selected = (row, col)
    allowed = {anchor: {item["id"] for item in candidates} for anchor, candidates in choices.items()}
    options = {}
    for identifier, item in items.items():
        positions = []
        if extent_cap is not None:
            last_origin = extent_cap - max(dr*cols+dc for dr,dc in item["cells"])
        for dr, dc in ((0, 0),) if selected in choices else item["cells"]:
            anchor = (row - dr, col - dc)
            if extent_cap is not None and (anchor[0]-1)*cols + anchor[1] > last_origin:
                continue
            if identifier in restricted and anchor not in restricted[identifier]:
                continue
            if anchor in allowed and identifier not in allowed[anchor]:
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
    marks, clues = load_state(replay.get("frames", []), index)
    cap = prefix_limit(settings, clues, rows*cols)
    owners, choices, restricted = inspection_geometry(items, marks, clues, rows, cols, cap)
    options = cell_options(items, owners, choices, restricted, rows, cols, row, col, cap)
    selected = (row, col)
    occupied = (selected in owners or (cap is not None and (row-1)*cols+col <= cap)
                or (settings.get("prefix", True) and any(selected < p for p in owners)))
    excluded = [key for key in items if key not in options]
    return {"proven": [], "unresolved": [item_summary(items[key]) for key in options],
            "local_excluded_count":len(excluded),
            "excluded_count":len(excluded), "excluded":excluded, "empty": "excluded" if occupied else "unknown",
            "coverage": "anchor" if selected in choices else "cell", "preview": True,
            "timing_ms": {"total": round((perf_counter() - start) * 1000, 2)}}


def inspection_solver(seconds):
    # The inventory/packing link is linear. The LP relaxation helps the
    # satisfaction search find witnesses for measured counts and prices.
    search = configured_solver(seconds)
    search.parameters.linearization_level = 2
    return search


def inspect_cell(replay, index, row, col, seconds, remaining_ids=None, check_empty=True):
    start = perf_counter()
    anchor = (row, col)
    box = Warehouse(replay, index, factorized=True, query_cells=[anchor])
    cap = prefix_limit(replay.get("settings", {}), box.clues, box.capacity)
    owners, choices, restricted = inspection_geometry(box.possible_items, box.marks, box.clues, box.rows, box.cols, cap)
    options = cell_options(box.possible_items, owners, choices, restricted, box.rows, box.cols, row, col, cap)
    entries = box.at.get(anchor, box.targets.get(anchor, box.cover[anchor]))
    remaining = {key: [] for key in options}
    placements = {}
    for p in entries:
        placements[p.var.index] = p
        for item in box.aliases[p.var.index]:
            if item["id"] in remaining:
                remaining[item["id"]].append(p.var)
    local_excluded = [key for key in box.possible_items if key not in options]
    excluded = local_excluded
    if remaining_ids is not None:
        if not isinstance(remaining_ids, list) or any(not isinstance(key, str) for key in remaining_ids):
            raise ValueError("续查的图鉴 ID 须为列表")
        requested = set(remaining_ids)
        excluded = [key for key in local_excluded if key in requested]
        remaining = {key: variables for key, variables in remaining.items() if key in requested}
    if anchor not in choices and check_empty:
        remaining[None] = [box.fill[(row - 1) * box.cols + col - 1].Not()]
    supported = {}
    built = perf_counter()
    deadline = built + seconds
    probes = 0
    while remaining and deadline > perf_counter():
        distinct = {var.index: var for variables in remaining.values() for var in variables}
        box.model.add_bool_or(distinct.values())
        solver = inspection_solver(max(0.001, deadline - perf_counter()))
        status = solver.solve(box.model)
        probes += 1
        if status == cp_model.MODEL_INVALID:
            raise ValueError("位置验证模型无效：" + box.model.validate())
        if status == cp_model.INFEASIBLE:
            excluded = excluded + [key for key in remaining if key is not None]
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
    return {"proven": proven, "unresolved": unresolved, "excluded_count":len(excluded),
            "local_excluded_count":len(local_excluded), "excluded":excluded,
            "board_status": "possible" if supported else "unknown" if remaining or remaining_ids is not None else "infeasible",
            "empty": "possible" if None in supported else "unknown" if None in remaining or not check_empty else "excluded",
            "coverage": "anchor" if anchor in choices else "cell", "probes": probes, "preview": False,
            "timing_ms": {"build": round((built - start) * 1000, 2),
                          "search": round((end - built) * 1000, 2), "total": round((end - start) * 1000, 2)}}


def inspect_combinations(replay, index, cells, seconds=3, limit=40, cursor=None):
    """Enumerate projected witnesses for the requested cells, including empty cells."""
    start = perf_counter()
    rows, cols = board_dimensions(replay.get("settings", {}))
    if not isinstance(cells, (list, tuple)) or not 1 <= len(cells) <= 6:
        raise ValueError("请选择一至六个格子")
    selected = []
    for cell in cells:
        if (not isinstance(cell, (list, tuple)) or len(cell) != 2 or any(type(v) is not int for v in cell)
                or not (1 <= cell[0] <= rows and 1 <= cell[1] <= cols)):
            raise ValueError("所选格子坐标无效")
        selected.append(tuple(cell))
    if len(set(selected)) != len(selected):
        raise ValueError("同一格子不可重复选择")
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("组合数量须为 1 至 200")
    box = Warehouse(replay, index, factorized=True, query_cells=selected)
    # Resuming excludes entire previously visited projections. A partially displayed
    # projection stores the next offset in the product of its interchangeable IDs.
    _, clues = load_state(replay.get("frames", []), index)
    snapshot = [selected, replay.get("settings", {}), list(box.marks.items()), clues,
                [item_summary(item) for item in box.possible_items.values()]]
    token = sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]
    covers = [{p.var.index: p for p in box.cover[cell]} for cell in selected]
    visited = {}

    def exclude(group):
        different = [covers[i][key].var.Not() for i, key in enumerate(group) if key != -1]
        different.extend(box.fill[(r-1)*cols+c-1] for (r, c), key in zip(selected, group) if key == -1)
        box.model.add_bool_or(different)

    if cursor is not None:
        if not isinstance(cursor, dict) or cursor.get("token") != token or not isinstance(cursor.get("groups"), list):
            raise ValueError("对局、线索或选格已改变，请重新查询组合")
        for entry in cursor["groups"]:
            if (not isinstance(entry, list) or len(entry) != len(selected)+1 or
                    any(type(n) is not int for n in entry) or entry[-1] < -1 or
                    any(key != -1 and key not in pool for key, pool in zip(entry, covers))):
                raise ValueError("组合续查位置无效")
            group, offset = tuple(entry[:-1]), entry[-1]
            visited[group] = offset
            if offset == -1:
                exclude(group)
    built = perf_counter()
    deadline = built + seconds
    combinations = []
    reason = "timeout"
    while (left := deadline - perf_counter()) > 0:
        search = inspection_solver(left)
        status = search.solve(box.model)
        if status == cp_model.MODEL_INVALID:
            raise ValueError("组合验证模型无效：" + box.model.validate())
        if status == cp_model.INFEASIBLE:
            reason = "exhausted"
            break
        if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            break

        owners = [next((p for p in box.cover[cell] if search.boolean_value(p.var)), None) for cell in selected]
        pieces = {p.var.index: p for p in owners if p is not None}
        remainder = search.value(box.total) - sum(p.item["value"] for p in pieces.values())
        # Different cells may point to the very same physical piece, and different
        # pieces may have the same catalog ID. Expand once per placement, not per ID.
        group = tuple(p.var.index if p else -1 for p in owners)
        pools = [box.aliases[key] for key in pieces]
        size = prod(map(len, pools))
        offset = visited.get(group, 0)
        stop = min(size, offset + limit - len(combinations))
        for number in range(offset, stop):
            variants = []
            for pool in reversed(pools):
                number, digit = divmod(number, len(pool))
                variants.append(pool[digit])
            variants.reverse()
            picks = {key: {"id": item["id"], "row": p.row, "col": p.col}
                     for (key, p), item in zip(pieces.items(), variants)}
            subtotal = sum(item["value"] for item in variants)
            combinations.append({"picks": [picks[p.var.index] if p else None for p in owners],
                                 "selected_value": subtotal, "board_value": remainder + subtotal})
        if stop < size:
            visited[group] = stop
            reason = "limit"
            break
        # Exclude this projection, not this whole board. Other fillings of the
        # unseen area do not create distinct combinations for the clicked cells.
        visited[group] = -1
        exclude(group)

    end = perf_counter()
    return {"cells": selected, "combinations": combinations, "complete": reason == "exhausted",
            "stop_reason": reason,
            "cursor": {"token": token, "groups": [[*group, offset] for group, offset in visited.items()]}
                      if visited and reason != "exhausted" else None,
            "board_status": "possible" if combinations or visited else "infeasible" if reason == "exhausted" else "unknown",
            "timing_ms": {"build": round(1000*(built-start), 2), "search": round(1000*(end-built), 2),
                          "total": round(1000*(end-start), 2)}}
