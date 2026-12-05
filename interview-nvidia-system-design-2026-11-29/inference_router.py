"""GPU inference router: picks a replica by model, latency budget and cost.

Run: python3 inference_router.py  (standard library only, asserts its results)

Design in one paragraph: requests are routed by five filters in order:
model, health, latency budget, cost cap, then lowest load. A request that
no replica can serve inside its budget gets no route at all, on purpose:
refuse or queue, never silently break the budget. Scaling is queue
driven: queue depth divided by per replica capacity gives the replica
count, capped at an agreed maximum so the bill stays bounded.
"""
from dataclasses import dataclass


@dataclass
class Replica:
    name: str
    model: str
    p95_ms: int
    cost_per_1k: float
    healthy: bool = True
    load: float = 0.0


REPLICAS = [
    Replica("gpu-a1", "chat-large", 420, 0.90, True, 0.72),
    Replica("gpu-a2", "chat-large", 380, 0.95, True, 0.41),
    Replica("gpu-b1", "chat-small", 120, 0.22, True, 0.55),
    Replica("gpu-b2", "chat-small", 140, 0.20, False, 0.10),
    Replica("gpu-c1", "embed-v3", 60, 0.05, True, 0.30),
]


def candidates(model, budget_ms, max_cost):
    """The four hard filters, in order: model, health, latency, cost."""
    return [r for r in REPLICAS
            if r.model == model and r.healthy
            and r.p95_ms <= budget_ms and r.cost_per_1k <= max_cost]


def route(model, budget_ms, max_cost):
    """Pick the least loaded surviving replica, or None to refuse."""
    cands = candidates(model, budget_ms, max_cost)
    if not cands:
        return None
    # Score: lower load first, then lower cost. Keeps hot replicas from melting.
    return min(cands, key=lambda r: (r.load, r.cost_per_1k))


def explain_route(model, budget_ms, max_cost):
    """A human readable trace of one routing decision, for audits and teaching."""
    steps = []
    same_model = [r for r in REPLICAS if r.model == model]
    steps.append(f"model filter: {len(same_model)} replicas serve {model}")
    healthy = [r for r in same_model if r.healthy]
    steps.append(f"health filter: {len(healthy)} healthy")
    in_budget = [r for r in healthy if r.p95_ms <= budget_ms]
    steps.append(f"latency filter: {len(in_budget)} inside {budget_ms} ms p95")
    affordable = [r for r in in_budget if r.cost_per_1k <= max_cost]
    steps.append(f"cost filter: {len(affordable)} at or under ${max_cost:.2f} per 1k")
    pick = route(model, budget_ms, max_cost)
    if pick is None:
        steps.append("decision: no route, refuse or queue, budget stays intact")
    else:
        steps.append(f"decision: {pick.name} (lowest load {pick.load:.2f}, "
                     f"p95 {pick.p95_ms} ms, ${pick.cost_per_1k:.2f} per 1k)")
    return steps


def autoscale(queue_depth, per_replica_capacity=20, current=2, max_replicas=8):
    """Queue driven scaling: never shrink below current, never pass the cap."""
    needed = -(-queue_depth // per_replica_capacity)
    return max(1, min(max_replicas, max(current, needed)))


def cost_report():
    """Cost per 1k requests for every healthy replica, cheapest first."""
    rows = sorted((r for r in REPLICAS if r.healthy),
                  key=lambda r: r.cost_per_1k)
    return [(r.name, r.model, r.cost_per_1k) for r in rows]


if __name__ == "__main__":
    r = route("chat-large", 500, 1.00)
    assert r and r.name == "gpu-a2", r
    assert route("chat-small", 200, 0.50).name == "gpu-b1"  # b2 is unhealthy
    assert route("chat-large", 300, 1.00) is None  # no replica meets 300 ms
    assert route("embed-v3", 100, 0.10).name == "gpu-c1"
    assert autoscale(95) == 5 and autoscale(10) == 2 and autoscale(999) == 8
    assert autoscale(0) == 2  # never shrink below the current count here
    for line in explain_route("chat-large", 500, 1.00):
        print(line)
    for line in explain_route("chat-large", 300, 1.00):
        print(line)
    print("route chat-large ->", route("chat-large", 500, 1.00).name)
    print("route chat-small ->", route("chat-small", 200, 0.50).name)
    print("route embed-v3 ->", route("embed-v3", 100, 0.10).name)
    print("autoscale queue 95 -> 5 replicas")
    print("autoscale queue 10 -> 2 replicas")
    print("autoscale queue 999 -> 8 replicas (cap)")
    print("cost report (healthy, cheapest first):", cost_report())
    print("All checks passed.")
