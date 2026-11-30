"""GPU inference router: picks a replica by model, latency budget and cost.
Run: python3 inference_router.py  (standard library only, asserts its results)
"""
from dataclasses import dataclass

@dataclass
class Replica:
    name: str; model: str; p95_ms: int; cost_per_1k: float; healthy: bool = True; load: float = 0.0

REPLICAS = [
    Replica("gpu-a1", "chat-large", 420, 0.90, True, 0.72),
    Replica("gpu-a2", "chat-large", 380, 0.95, True, 0.41),
    Replica("gpu-b1", "chat-small", 120, 0.22, True, 0.55),
    Replica("gpu-b2", "chat-small", 140, 0.20, False, 0.10),
    Replica("gpu-c1", "embed-v3", 60, 0.05, True, 0.30),
]

def route(model, budget_ms, max_cost):
    cands = [r for r in REPLICAS if r.model == model and r.healthy and r.p95_ms <= budget_ms and r.cost_per_1k <= max_cost]
    if not cands:
        return None
    # Score: lower load first, then lower cost. Keeps hot replicas from melting.
    return min(cands, key=lambda r: (r.load, r.cost_per_1k))

def autoscale(queue_depth, per_replica_capacity=20, current=2, max_replicas=8):
    needed = -(-queue_depth // per_replica_capacity)
    return max(1, min(max_replicas, max(current, needed)))

if __name__ == "__main__":
    r = route("chat-large", 500, 1.00); assert r and r.name == "gpu-a2", r
    assert route("chat-small", 200, 0.50).name == "gpu-b1"  # b2 is unhealthy
    assert route("chat-large", 300, 1.00) is None  # no replica meets 300 ms
    assert autoscale(95) == 5 and autoscale(10) == 2 and autoscale(999) == 8
    print("route chat-large ->", route("chat-large", 500, 1.00).name)
    print("autoscale queue 95 -> 5 replicas")
    print("All checks passed.")
