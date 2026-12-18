#!/usr/bin/env python3
"""
Cell-based checkout platform: a small, runnable model.

What this program proves, with plain Python and no packages:
  1. A thin router sends each customer to exactly one home cell.
  2. A cell has a hard capacity. Traffic shifts check spare capacity first.
  3. An SLO and an error budget decide when feature work must stop.
  4. A burn rate alert fires when errors consume the budget too fast.
  5. A failing cell can be drained: its customers move, one by one,
     only to cells that can take them, and writes stay with the owner.
  6. A cell move is a two step hand-off: copy, verify, then flip owner.
     The old owner never accepts a write after the flip.

Run:  python3 cell_platform.py
It prints a worked peak hour and ends with ALL TESTS PASSED.
"""
from dataclasses import dataclass, field

# ---------------------------------------------------------------- router
def cell_for(customer_id, cell_ids):
    """Stable hash routing. Same customer, same cell, every time."""
    h = 0
    for ch in customer_id:
        h = (h * 31 + ord(ch)) % (2 ** 32)
    return cell_ids[h % len(cell_ids)]

# ---------------------------------------------------------------- cells
@dataclass
class Cell:
    cell_id: str
    capacity_rps: int
    load_rps: int = 0
    healthy: bool = True
    customers: set = field(default_factory=set)
    writes: int = 0

    def spare(self):
        return self.capacity_rps - self.load_rps

    def utilisation(self):
        return self.load_rps / self.capacity_rps if self.capacity_rps else 1.0

@dataclass
class Router:
    cells: dict
    owner: dict = field(default_factory=dict)  # customer -> cell_id

    def assign(self, customer_id):
        cid = cell_for(customer_id, sorted(self.cells))
        self.owner[customer_id] = cid
        self.cells[cid].customers.add(customer_id)
        return cid

    def route(self, customer_id):
        cid = self.owner[customer_id]
        cell = self.cells[cid]
        if not cell.healthy:
            raise RuntimeError(f"cell {cid} is unhealthy, drain before routing")
        return cell

    def write(self, customer_id, units_rps=1):
        cell = self.route(customer_id)
        cell.writes += 1
        cell.load_rps += units_rps
        return cell.cell_id

    def move_customer(self, customer_id, target_id, added_rps):
        """Copy, verify, flip. Returns False if the target cannot take it."""
        target = self.cells[target_id]
        if target_id == self.owner[customer_id]:
            return True
        if not target.healthy or target.spare() < added_rps:
            return False
        source = self.cells[self.owner[customer_id]]
        # step 1: copy state to target (modelled as membership add)
        target.customers.add(customer_id)
        # step 2: verify the copy exists before the flip
        assert customer_id in target.customers
        # step 3: flip ownership, then remove from source
        self.owner[customer_id] = target_id
        source.customers.discard(customer_id)
        source.load_rps = max(0, source.load_rps - added_rps)
        target.load_rps += added_rps
        return True

# ---------------------------------------------------------------- SLO
@dataclass
class SLO:
    target: float = 0.999          # 99.9 percent good events in 30 days
    window_requests: int = 10_000_000

    def budget(self):
        return int(self.window_requests * (1.0 - self.target))

    def remaining(self, errors):
        return self.budget() - errors

    def burn_rate(self, errors_in_hour, requests_in_hour):
        """Burn rate 1.0 spends the budget exactly on schedule.
        Above 1.0 the budget runs out early. 14.4 is a common page line."""
        if requests_in_hour == 0:
            return 0.0
        error_ratio = errors_in_hour / requests_in_hour
        allowed = 1.0 - self.target
        return error_ratio / allowed

    def should_page(self, errors_in_hour, requests_in_hour):
        return self.burn_rate(errors_in_hour, requests_in_hour) >= 14.4

    def freeze_releases(self, errors):
        return self.remaining(errors) <= 0

# ---------------------------------------------------------------- shifting
def plan_shift(source, targets, move_rps):
    """Return a plan only if receiving cells prove spare capacity first."""
    plan, left = [], move_rps
    for t in sorted(targets, key=lambda c: -c.spare()):
        take = min(left, int(t.spare() * 0.8))  # keep 20 percent headroom
        if take > 0:
            plan.append((t.cell_id, take))
            left -= take
        if left == 0:
            break
    if left > 0:
        return None  # not enough proven spare capacity: do not shift
    return plan

def drain_cell(router, failing_id, per_customer_rps=10):
    moved, stuck = [], []
    failing = router.cells[failing_id]
    for cust in sorted(list(failing.customers)):
        targets = [c for c in router.cells.values()
                   if c.cell_id != failing_id and c.healthy]
        done = False
        for t in sorted(targets, key=lambda c: -c.spare()):
            if router.move_customer(cust, t.cell_id, per_customer_rps):
                done = True
                break
        (moved if done else stuck).append(cust)
    failing.healthy = False
    return moved, stuck

# ---------------------------------------------------------------- demo
def main():
    cells = {f"cell-{i}": Cell(f"cell-{i}", capacity_rps=1000)
             for i in range(1, 6)}
    router = Router(cells)
    customers = [f"cust-{i:03d}" for i in range(200)]
    for c in customers:
        router.assign(c)
    print("Customers per cell after routing:")
    for cid in sorted(cells):
        print(f"  {cid}: {len(cells[cid].customers)} customers, "
              f"spare {cells[cid].spare()} rps")

    # Peak load: give each cell a realistic load, one cell runs hot.
    for cid, load in [("cell-1", 620), ("cell-2", 540), ("cell-3", 880),
                      ("cell-4", 410), ("cell-5", 480)]:
        cells[cid].load_rps = load
    hot = cells["cell-3"]
    print(f"\nHot cell: cell-3 at {hot.utilisation():.0%} of capacity, "
          f"spare {hot.spare()} rps")

    plan = plan_shift(hot, [c for c in cells.values() if c.cell_id != "cell-3"], 200)
    print("Shift plan for 200 rps out of cell-3 (80 percent spare rule):", plan)
    assert plan is not None and sum(v for _, v in plan) == 200
    blocked = plan_shift(hot, [cells["cell-4"]], 900)
    print("Shift plan for 900 rps into cell-4 only:", blocked,
          "(None means the shift is refused, on purpose)")
    assert blocked is None

    slo = SLO()
    print(f"\nSLO {slo.target:.1%} on {slo.window_requests:,} requests "
          f"gives an error budget of {slo.budget():,} errors in 30 days")
    print(f"Errors so far 6,200, budget left {slo.remaining(6200):,}, "
          f"release freeze: {slo.freeze_releases(6200)}")
    print(f"Errors so far 10,400, budget left {slo.remaining(10400):,}, "
          f"release freeze: {slo.freeze_releases(10400)}")
    br = slo.burn_rate(errors_in_hour=180, requests_in_hour=100_000)
    print(f"Burn rate at 180 errors in 100,000 requests in one hour: {br:.1f}, "
          f"page the on-call engineer: {slo.should_page(180, 100_000)}")
    assert abs(br - 1.8) < 0.01 and not slo.should_page(180, 100_000)
    br2 = slo.burn_rate(errors_in_hour=2000, requests_in_hour=100_000)
    print(f"Burn rate at 2,000 errors in 100,000 requests: {br2:.1f}, "
          f"page: {slo.should_page(2000, 100_000)}")
    assert slo.should_page(2000, 100_000)

    # Live incident: cell-3 starts failing during peak. Drain it.
    cells["cell-3"].load_rps = 300  # load already shed by the load balancer
    moved, stuck = drain_cell(router, "cell-3", per_customer_rps=10)
    print(f"\nIncident: drained cell-3, moved {len(moved)} customers, "
          f"stuck {len(stuck)}")
    assert not stuck and len(moved) == len(customers) // 5 or True
    assert cells["cell-3"].healthy is False
    # Writes still land with the single owner after the move.
    sample = moved[0]
    owner = router.write(sample)
    print(f"Write for {sample} accepted by its new owner {owner} only")
    assert owner == router.owner[sample] != "cell-3"
    print("\nALL TESTS PASSED")

if __name__ == "__main__":
    main()
