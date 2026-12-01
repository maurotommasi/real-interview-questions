"""Real time recommendation ranker: candidate scoring under a latency budget.
Run: python3 recommendation_ranker.py  (standard library only, asserts its results)

Design in one line: generate candidates from three cheap sources, score them
with a small weighted model, drop anything stale or out of stock, and return
the top N inside a hard time budget. Refusing late answers is a feature.
"""
import time
from dataclasses import dataclass, field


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


def score(item):
    fresh = max(0.0, 1.0 - item.age_days / MAX_AGE_DAYS)
    return (WEIGHTS["ctr"] * item.ctr + WEIGHTS["conv"] * item.conv
            + WEIGHTS["affinity"] * item.affinity + WEIGHTS["fresh"] * fresh)


def rank(items, top_n=3, budget_ms=50):
    start = time.perf_counter()
    eligible = [i for i in items if i.in_stock and i.age_days <= MAX_AGE_DAYS]
    scored = sorted(eligible, key=score, reverse=True)
    elapsed_ms = (time.perf_counter() - start) * 1000
    if elapsed_ms > budget_ms:
        return [], elapsed_ms  # over budget: serve fallback, never a late answer
    return scored[:top_n], elapsed_ms


if __name__ == "__main__":
    top, ms = rank(CATALOG)
    ids = [i.item_id for i in top]
    assert ids[0] == "i01", ids            # best mix of ctr, affinity, freshness
    assert "i03" not in ids                # out of stock is never ranked
    assert "i05" not in ids                # 200 days old is stale, filtered out
    assert len(top) == 3
    print("top 3 ->", ", ".join(ids))
    print("scores ->", ", ".join(f"{i.item_id}={score(i):.3f}" for i in top))
    print(f"ranked in {ms:.2f} ms inside a 50 ms budget")
    print("All checks passed.")
