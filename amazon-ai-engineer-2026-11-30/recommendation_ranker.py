"""Real time recommendation ranker: candidate scoring under a latency budget.
Run: python3 recommendation_ranker.py  (standard library only, asserts its results)

Design in one line: generate candidates from three cheap sources, score them
with a small weighted model, drop anything stale or out of stock, and return
the top N inside a hard time budget. Refusing late answers is a feature.
"""
import time
from dataclasses import dataclass


@dataclass
class Item:
    item_id: str
    category: str
    price: float
    in_stock: bool
    age_days: int
    ctr: float          # historical click through rate, 0 to 1
    conv: float         # historical conversion rate, 0 to 1
    affinity: float     # user to category affinity, 0 to 1


CATALOG = [
    Item("i01", "headphones", 79.0, True, 12, 0.21, 0.06, 0.90),
    Item("i02", "headphones", 129.0, True, 40, 0.18, 0.05, 0.90),
    Item("i03", "headphones", 59.0, False, 8, 0.25, 0.07, 0.90),
    Item("i04", "books", 19.0, True, 5, 0.12, 0.09, 0.40),
    Item("i05", "books", 24.0, True, 200, 0.10, 0.08, 0.40),
    Item("i06", "kitchen", 45.0, True, 15, 0.15, 0.04, 0.65),
    Item("i07", "kitchen", 89.0, True, 90, 0.11, 0.03, 0.65),
    Item("i08", "fitness", 35.0, True, 3, 0.19, 0.05, 0.55),
]

WEIGHTS = {"ctr": 0.35, "conv": 0.30, "affinity": 0.25, "fresh": 0.10}
MAX_AGE_DAYS = 120


# --- Candidate generation: three cheap sources, merged and deduplicated ---
# In production each source is a separate cheap lookup (a cached list, an
# index query). Here each one is a simple rule over the catalogue, which is
# the point: a source only has to be cheap and roughly right, because the
# filters and the ranker behind it do the precise work.

def source_affinity(items):
    """Items in categories this shopper already likes."""
    return [i for i in items if i.affinity >= 0.55]


def source_bestsellers(items):
    """Items with a proven click record, whatever the category."""
    return [i for i in items if i.ctr >= 0.15]


def source_fresh(items):
    """Recently listed items, so new stock gets a chance to be seen."""
    return [i for i in items if i.age_days <= 40]


SOURCES = (source_affinity, source_bestsellers, source_fresh)


def generate_candidates(items):
    """Union of the three sources, deduplicated by item id, order kept."""
    seen = {}
    for source in SOURCES:
        for item in source(items):
            seen.setdefault(item.item_id, item)
    return list(seen.values())


def score(item):
    fresh = max(0.0, 1.0 - item.age_days / MAX_AGE_DAYS)
    return (WEIGHTS["ctr"] * item.ctr + WEIGHTS["conv"] * item.conv
            + WEIGHTS["affinity"] * item.affinity + WEIGHTS["fresh"] * fresh)


def rank(items, top_n=3, budget_ms=50):
    start = time.perf_counter()
    candidates = generate_candidates(items)
    eligible = [i for i in candidates if i.in_stock and i.age_days <= MAX_AGE_DAYS]
    scored = sorted(eligible, key=score, reverse=True)
    elapsed_ms = (time.perf_counter() - start) * 1000
    if elapsed_ms > budget_ms:
        return [], elapsed_ms  # over budget: serve fallback, never a late answer
    return scored[:top_n], elapsed_ms


if __name__ == "__main__":
    candidates = generate_candidates(CATALOG)
    eligible = [i for i in candidates if i.in_stock and i.age_days <= MAX_AGE_DAYS]
    top, ms = rank(CATALOG)
    ids = [i.item_id for i in top]
    assert len(candidates) == 7, [i.item_id for i in candidates]
    assert "i05" not in [i.item_id for i in candidates]  # no source picks the stale book
    assert len(eligible) == 6, [i.item_id for i in eligible]
    assert ids[0] == "i01", ids            # best mix of ctr, affinity, freshness
    assert "i03" not in ids                # out of stock is never ranked
    assert "i05" not in ids                # 200 days old is stale, filtered out
    assert len(top) == 3
    print(f"candidates -> {len(candidates)} unique items from 3 sources, "
          f"{len(eligible)} eligible after filters")
    print("top 3 ->", ", ".join(ids))
    print("scores ->", ", ".join(f"{i.item_id}={score(i):.3f}" for i in top))
    print("all eligible ->", ", ".join(
        f"{i.item_id}={score(i):.3f}"
        for i in sorted(eligible, key=score, reverse=True)))
    print(f"ranked in {ms:.2f} ms inside a 50 ms budget")
    print("All checks passed.")
