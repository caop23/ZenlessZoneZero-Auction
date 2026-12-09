"""Possible shared categories for objects changed by one witnessed skill trigger."""

from . import solver, vision


def resolve_items(items, catalog, excluded=()):
    """Return all supported choices. A nonempty catalog must be authoritative.

    Callers without a complete catalog pass an empty collection. An observed
    glyph still identifies the group in that case. Dimensions use the catalog's
    fixed orientation, and partially known dimensions constrain only that axis.
    """
    candidates = set(vision.ALIASES).difference(excluded)
    marks = {}
    for index, item in enumerate(items):
        pos = (item["row"], item["col"]) if "row" in item and "col" in item else index
        mark = marks.setdefault(pos, {})
        for field in ("category", "rarity", "width", "height"):
            value = item.get(field)
            if value in (None, "") or (field in ("width", "height") and item.get("outline") == "dashed"):
                continue
            if field in ("width", "height") and (type(value) is not int or value < 1):
                return ()
            if field == "rarity" and value not in solver.RARITIES:
                return ()
            if field in mark and mark[field] != value:
                return ()
            mark[field] = value
        if mark.get("category"):
            candidates.intersection_update((mark["category"],))
    if not candidates or not any(marks.values()):
        return ()

    glyph = any("category" in mark for mark in marks.values())
    constraints = [mark for mark in marks.values() if mark.keys() - {"category"}]
    if not constraints or not catalog:
        return tuple(sorted(candidates)) if glyph else ()
    shapes = []
    for record in catalog:
        if record.get("category") not in vision.ALIASES or record.get("rarity") not in solver.RARITIES:
            return tuple(sorted(candidates)) if glyph else ()
        try:
            cells = solver.item_cells(record)
            width = 1 + max(c for r,c in cells)
            height = 1 + max(r for r,c in cells)
        except (KeyError, TypeError, ValueError):
            # A broken row prevents an exhaustive catalog comparison.
            return tuple(sorted(candidates)) if glyph else ()
        shapes.append({"category": record["category"], "rarity": record["rarity"], "width": width, "height": height})
    for mark in constraints:
        candidates.intersection_update(item["category"] for item in shapes if
                                       all(item[key] == value for key,value in mark.items()))
    return tuple(sorted(candidates))
