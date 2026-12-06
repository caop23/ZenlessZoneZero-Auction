"""Bounded exact checks for repeated catalog prices and item counts."""

from collections import defaultdict
from functools import lru_cache
from math import gcd


# The integer bitsets roughly copy this many bits at most. Larger cases
# retain the price lattice test and leave exact reachability to CP-SAT.
MAX_SHIFT_BITS = 160_000_000
MAX_TOTAL_BITS = 250_000


def reachable_pairs(pairs, prices):
    return filter_pairs(tuple(pairs), tuple(sorted(set(prices))))


@lru_cache(maxsize=128)
def filter_pairs(pairs, prices):
    """Keep possible (quantity, total) pairs using an affine price lattice."""
    if not prices:
        return tuple(pair for pair in pairs if pair == (0, 0))
    base = prices[0]
    difference = gcd(*(value-base for value in prices))
    if difference == 0:
        return tuple((n, total) for n, total in pairs if total == n * base)
    targets = defaultdict(list)
    for n, total in pairs:
        shifted = total - n * base
        if 0 <= shifted <= (prices[-1] - base) * n and shifted % difference == 0:
            targets[n].append((shifted // difference, total))
    if not targets:
        return ()
    limit = max(bit for pairs in targets.values() for bit, _ in pairs)
    offsets = [(price-base)//difference for price in prices[1:] if (price-base)//difference <= limit]
    if limit > MAX_TOTAL_BITS or (limit+1)*max(targets)*len(offsets) > MAX_SHIFT_BITS:
        return tuple((n, total) for n, outcomes in targets.items() for _, total in outcomes)
    mask = (1 << (limit+1)) - 1
    possible, result = 1, []
    for n in range(max(targets)+1):
        # Bit k means some multiset of exactly n prices has shifted total k.
        result.extend((n, total) for bit, total in targets.get(n, ()) if (possible >> bit) & 1)
        added = possible
        for offset in offsets:
            added |= (possible << offset) & mask
        possible = added
    return tuple(result)


def counts_for_value(total, max_count, prices):
    return [n for n, _ in reachable_pairs(((n,total) for n in range(max_count+1)), prices)]
