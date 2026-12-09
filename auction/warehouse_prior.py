"""Priors for marked items and for the stock remaining behind them."""
from collections import Counter
from math import exp


def anchor_price_weights(items, choices, samples, original):
    """Weight historical inventories by overlap with the visible candidate pools.

    Only compare identities to the extent stored in the venue samples (grade,
    footprint area and price). Multiple anchors cannot claim the same observed
    copy more than once inside an identical pool.
    """
    if not choices or not samples:
        return original
    def signature(item):
        return item["rarity"], item["area"], item["value"]
    domains = Counter(frozenset(signature(i) for i in pool) for pool in choices.values())
    counts = [Counter((q, a, v) for (q, a), prices in sample.items() for v in prices)
              for sample in samples]
    agreement = [sum(min(n, sum(stock[k] for k in domain)) for domain, n in domains.items())
                 for stock in counts]
    # One extra compatible anchor supplies mild evidence for a similar warehouse.
    best = max(agreement)
    likelihood = [exp((n - best) / 3) for n in agreement]
    pooled, nearby = Counter(), Counter()
    for stock, w in zip(counts, likelihood):
        pooled.update(stock)
        for key, n in stock.items():
            nearby[key] += w * n
    normalization = len(counts) / sum(likelihood)
    return {item["id"]: original[item["id"]] *
            (2 + nearby[signature(item)] * normalization) / (2 + pooled[signature(item)])
            for item in items.values()}


def occupied_extent(areas, reliability, minimum, visible, center, spread, capacity):
    """Condition the occupied prefix on the last visible cell and the anchor count."""
    if visible < 2:
        return center, spread
    # The expected gap past the last of n uniformly sampled positions is
    # approximately extent/(n+1). This is soft evidence because reveals cluster.
    gap = max(2., minimum / (visible + 1))
    # A historical size below the observed minimum cannot be the current extent.
    # A small continuous prior fills gaps between sparsely observed integer sizes.
    mass = Counter()
    for area, weight in zip(areas, reliability):
        mass[area] += weight
    posterior = [(area, (mass[area] + .1) * exp(-(area-minimum) / gap))
                 for area in range(minimum, capacity + 1)]
    if not posterior:
        return center, spread
    total = sum(w for _, w in posterior)
    mean = sum(a*w for a,w in posterior) / total
    return mean, max(gap, (sum(w*(a-mean)**2 for a,w in posterior) / total)**.5)


def remaining_weights(items, original, choices, located, samples):
    """Reduce unseen grade mass when its typical copies already have anchors."""
    if not samples or not choices:
        return original
    visible = Counter()
    for pool in choices.values():
        total = sum(located[item["id"]] for item in pool)
        for item in pool:
            visible[item["rarity"]] += located[item["id"]] / total
    remaining, typical = Counter(), Counter()
    for sample in samples:
        counts = Counter()
        for (grade, _), prices in sample.items():
            counts[grade] += len(prices)
        for grade, count in counts.items():
            typical[grade] += count
            remaining[grade] += max(0., count - visible[grade])
    # A small unseen tail preserves legal high-value outliers.
    factor = {grade: .1 + .9 * count / typical[grade] for grade,count in remaining.items() if typical[grade]}
    return {key: weight * factor.get(items[key]["rarity"], 1.) for key,weight in original.items()}
