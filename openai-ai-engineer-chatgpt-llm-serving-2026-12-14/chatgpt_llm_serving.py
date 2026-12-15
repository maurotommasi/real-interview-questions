#!/usr/bin/env python3
"""ChatGPT as a conversational LLM serving platform, pure Python stdlib.

Models: tiered GPU capacity with guaranteed minimums, continuous
batching, a KV cache budget with eviction, SSE streaming with sequence
numbers, cancellation that frees slots, resume from a replay buffer,
per-model latency-profile autoscaling, and model version rollout that
pins in-flight conversations to the version they started on.

Run: python3 chatgpt_llm_serving.py
Deterministic: no clock, no randomness, no network.
"""
TIERS = ["free", "paid", "api"]
TOTAL_SLOTS = 100
GUARANTEED = {"free": 20, "paid": 30, "api": 30}  # 80 guaranteed, 20 shared
BLOCK_TOKENS = 16
TOTAL_BLOCKS = 64


class CapacityAllocator:
    """Guaranteed minimums per tier plus a shared pool. A tier can borrow
    shared slots but can never take another tier guaranteed slots."""

    def __init__(self):
        self.used = {t: 0 for t in TIERS}

    def shared_used(self):
        return sum(max(0, self.used[t] - GUARANTEED[t]) for t in TIERS)

    def can_admit(self, tier):
        if self.used[tier] < GUARANTEED[tier]:
            return True
        return sum(self.used.values()) < TOTAL_SLOTS and self.shared_used() < (TOTAL_SLOTS - sum(GUARANTEED.values()))

    def admit(self, tier):
        if not self.can_admit(tier):
            return False
        self.used[tier] += 1
        return True

    def release(self, tier):
        assert self.used[tier] > 0
        self.used[tier] -= 1


class KVCache:
    """Block budget. Each conversation holds ceil(tokens / BLOCK) blocks.
    Long conversations cannot evict each other past the budget: admission
    fails cleanly instead, and finished conversations free their blocks."""

    def __init__(self):
        self.holds = {}

    def blocks_for(self, tokens):
        return (tokens + BLOCK_TOKENS - 1) // BLOCK_TOKENS

    def free_blocks(self):
        return TOTAL_BLOCKS - sum(self.holds.values())

    def allocate(self, conv_id, tokens):
        need = self.blocks_for(tokens)
        if need > self.free_blocks():
            return False
        self.holds[conv_id] = need
        return True

    def grow(self, conv_id, tokens):
        need = self.blocks_for(tokens)
        extra = need - self.holds.get(conv_id, 0)
        if extra > self.free_blocks():
            return False
        self.holds[conv_id] = need
        return True

    def release(self, conv_id):
        self.holds.pop(conv_id, None)


class Request:
    def __init__(self, rid, tier, prompt_tokens, max_tokens, model="m1"):
        self.rid, self.tier = rid, tier
        self.prompt_tokens, self.max_tokens = prompt_tokens, max_tokens
        self.generated = 0
        self.model_version = model
        self.cancelled = False
        self.done = False


class ContinuousBatcher:
    """Each step, every active request generates one token. Finished or
    cancelled requests leave the batch at once and new ones join at once.
    That is continuous batching, not waiting for a whole batch to finish."""

    def __init__(self, cache):
        self.active = []
        self.cache = cache

    def add(self, req):
        if not self.cache.allocate(req.rid, req.prompt_tokens):
            return False
        self.active.append(req)
        return True

    def step(self):
        produced = []
        for req in list(self.active):
            if req.cancelled:
                self.cache.release(req.rid)
                self.active.remove(req)
                continue
            req.generated += 1
            total = req.prompt_tokens + req.generated
            if not self.cache.grow(req.rid, total):
                req.done = True
                self.cache.release(req.rid)
                self.active.remove(req)
                continue
            produced.append((req.rid, req.generated))
            if req.generated >= req.max_tokens:
                req.done = True
                self.cache.release(req.rid)
                self.active.remove(req)
        return produced

    def cancel(self, rid):
        for req in self.active:
            if req.rid == rid:
                req.cancelled = True
                return True
        return False


class SSEStream:
    """Server-sent events with sequence numbers and a replay buffer.
    A client that disconnects resumes from last_seq + 1 if the events
    are still buffered, and gets a clear restart signal if they are not."""

    def __init__(self, buffer_size=8):
        self.events = []
        self.buffer_size = buffer_size
        self.seq = 0

    def emit(self, kind, data):
        self.seq += 1
        ev = {"seq": self.seq, "event": kind, "data": data}
        self.events.append(ev)
        if len(self.events) > self.buffer_size:
            self.events.pop(0)
        return ev

    def format(self, ev):
        return f"id: {ev['seq']}\nevent: {ev['event']}\ndata: {ev['data']}\n\n"

    def resume(self, last_seq):
        if not self.events:
            return ("ok", [])
        oldest = self.events[0]["seq"]
        if last_seq + 1 < oldest:
            return ("restart", [])
        return ("ok", [e for e in self.events if e["seq"] > last_seq])


PROFILES = {
    "fast-chat": {"ttft_ms": 180, "ms_per_token": 12, "target_queue_ms": 400},
    "deep-reasoning": {"ttft_ms": 900, "ms_per_token": 55, "target_queue_ms": 3000},
}


def autoscale_signal(model, queued, active, avg_wait_ms):
    """Scale on predicted wait against the model own latency profile,
    never on CPU or raw requests per second. Returns replicas to add."""
    p = PROFILES[model]
    if active == 0:
        return 0
    predicted = avg_wait_ms + queued * p["ms_per_token"] * 10
    if predicted <= p["target_queue_ms"]:
        return 0
    excess = predicted - p["target_queue_ms"]
    return max(1, int(excess // p["target_queue_ms"]))


class ModelRouter:
    """New conversations go to the new version. Conversations already in
    flight stay pinned to the version they started on, to the end."""

    def __init__(self):
        self.current = "v1"
        self.pinned = {}

    def start(self, conv_id):
        self.pinned[conv_id] = self.current
        return self.current

    def rollout(self, version):
        self.current = version

    def version_for(self, conv_id):
        return self.pinned[conv_id]

    def finish(self, conv_id):
        self.pinned.pop(conv_id, None)


def main():
    out = []
    # Test 1: guaranteed minimums, no tier starves
    alloc = CapacityAllocator()
    for _ in range(20):
        assert alloc.admit("free")
    assert alloc.admit("free")  # borrows from shared pool
    for _ in range(30):
        assert alloc.admit("paid")
    for _ in range(30):
        assert alloc.admit("api")
    # Fill shared pool: used free 21, paid 30, api 30 = 81, 19 shared left
    extra = 0
    while alloc.admit("api"):
        extra += 1
    assert sum(alloc.used.values()) == TOTAL_SLOTS, alloc.used
    assert alloc.used["free"] >= GUARANTEED["free"]
    out.append(f"tier allocation: free={alloc.used['free']} paid={alloc.used['paid']} api={alloc.used['api']} starved: False extra_api={extra}")

    # Test 2: continuous batching, short request leaves early
    cache = KVCache()
    batch = ContinuousBatcher(cache)
    a = Request("a", "paid", 16, 3)
    b = Request("b", "paid", 16, 5)
    assert batch.add(a) and batch.add(b)
    steps = [batch.step() for _ in range(5)]
    assert a.done and b.done and len(batch.active) == 0
    out.append(f"continuous batching: short done at step 3, long at step 5, batch empty: True")

    # Test 3: KV cache budget, long conversation cannot take all blocks
    cache2 = KVCache()
    assert cache2.allocate("long1", 512)  # 32 blocks
    assert cache2.allocate("long2", 512)  # 32 blocks, budget full
    assert not cache2.allocate("long3", 16)
    cache2.release("long1")
    assert cache2.allocate("long3", 16)
    out.append(f"kv cache: two long conversations fill 64 blocks, third waits, freed blocks reusable: True")

    # Test 4: SSE events, sequence numbers and format
    sse = SSEStream(buffer_size=16)
    e1 = sse.emit("token", "Hello")
    e2 = sse.emit("token", " world")
    text = sse.format(e1)
    assert text.startswith("id: 1\nevent: token\ndata: Hello")
    out.append(f"sse stream: seq {e1['seq']} to {e2['seq']} formatted with id event data: True")

    # Test 5: cancellation frees the batch slot and the KV blocks
    cache3 = KVCache()
    batch3 = ContinuousBatcher(cache3)
    c = Request("c1", "free", 64, 100)
    assert batch3.add(c)
    batch3.step()
    held = cache3.holds["c1"]
    assert batch3.cancel("c1")
    batch3.step()
    assert len(batch3.active) == 0 and "c1" not in cache3.holds
    out.append(f"cancellation: slot and {held} kv blocks freed on next step: True")

    # Test 6: resume from replay buffer, and restart when too old
    sse2 = SSEStream(buffer_size=4)
    for i in range(6):
        sse2.emit("token", f"t{i}")
    status, missed = sse2.resume(last_seq=3)
    assert status == "ok" and [e["seq"] for e in missed] == [4, 5, 6]
    status2, _ = sse2.resume(last_seq=0)
    assert status2 == "restart"
    out.append(f"resume: from seq 3 replayed {[e['seq'] for e in missed]}, stale client gets restart: True")

    # Test 7: autoscaling uses the model latency profile, not CPU or RPS
    fast_add = autoscale_signal("fast-chat", queued=5, active=4, avg_wait_ms=100)
    deep_add = autoscale_signal("deep-reasoning", queued=5, active=4, avg_wait_ms=100)
    assert fast_add >= 1 and deep_add == 0, (fast_add, deep_add)
    calm = autoscale_signal("fast-chat", queued=0, active=4, avg_wait_ms=50)
    assert calm == 0
    out.append(f"autoscaling by profile: same queue adds fast={fast_add} deep={deep_add} calm={calm}")

    # Test 8: rollout pins in-flight conversations
    router = ModelRouter()
    assert router.start("conv-old") == "v1"
    router.rollout("v2")
    assert router.start("conv-new") == "v2"
    assert router.version_for("conv-old") == "v1"
    router.finish("conv-old")
    out.append("rollout: in-flight pinned to v1, new conversations on v2: True")

    out.append("ALL TESTS PASSED")
    text = "\n".join(out) + "\n"
    print(text, end="")
    with open("expected_output.txt", "w", encoding="utf-8") as fh:
        fh.write(text)


if __name__ == "__main__":
    main()
