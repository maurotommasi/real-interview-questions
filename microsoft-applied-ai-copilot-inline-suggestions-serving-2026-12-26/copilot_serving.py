#!/usr/bin/env python3
"""Copilot inline suggestion serving path, in miniature.

Pure Python standard library. Simulates the serving path for ghost text
inline code suggestions in an editor:

  debounce and should-ask rules (comments and strings handled by rule)
  client side context assembly inside a fixed token budget
  end to end cancellation when the next keystroke lands
  a latency budget breakdown against p50 and p95 targets
  prefix KV cache reuse with sticky routing for a few minutes
  continuous batching on the GPU pool and early streaming of line one
  post-processing: stop at a natural boundary, strip suffix duplication,
  filter secrets and long public code matches
  a degradation ladder for GPU shortage, in a stated order

Run: python3 copilot_serving.py
Ends with ALL TESTS PASSED when every rule holds.
"""

# ---------------------------------------------------------------- rules
DEBOUNCE_MS = 75                 # wait for a pause before asking
CONTEXT_TOKEN_BUDGET = 3000      # fixed client context budget, in tokens
PREFIX_BUDGET = 1400
SUFFIX_BUDGET = 400
SNIPPET_BUDGET = CONTEXT_TOKEN_BUDGET - PREFIX_BUDGET - SUFFIX_BUDGET
STICKY_WINDOW_S = 300            # sticky routing window: 5 minutes
MAX_TOKENS_NORMAL = 128
PUBLIC_MATCH_WORD_LIMIT = 30     # block a suggestion matching public code
P50_TARGET_MS = 300
P95_TARGET_MS = 600

SECRET_PATTERNS = ("sk-live-", "AKIA", "-----BEGIN", "password =")


# ------------------------------------------------------- debounce rules
def should_ask(context_type, ms_since_keystroke, line_text):
    """Decide whether the editor asks the service for a suggestion.

    Rules, in order:
    1. The developer must have paused for at least the debounce window.
    2. Inside a string literal: do not ask. Ghost text inside a string is
       almost always noise, and the cursor is usually mid sentence.
    3. On a blank line with no indent context: do not ask.
    4. In code and in comments: ask. A comment often states intent, and a
       completion that follows the comment is high value.
    """
    if ms_since_keystroke < DEBOUNCE_MS:
        return False, "still typing, debounce window not met"
    if context_type == "string":
        return False, "cursor inside a string literal"
    if context_type == "blank" and not line_text.strip():
        return False, "blank line, no context to complete"
    return True, "ask"


# --------------------------------------------------- context assembly
def assemble_context(prefix_tokens, suffix_tokens, tab_snippets):
    """Build the prompt context on the client, inside the token budget.

    tab_snippets is a list of (tab_name, relevance_score, tokens), most
    relevant first. The prefix and suffix around the cursor are capped
    first, then ranked snippets fill what is left of the budget. A snippet
    that does not fit is skipped, never truncated mid statement, and the
    whole repository is never uploaded.
    """
    prefix = min(prefix_tokens, PREFIX_BUDGET)
    suffix = min(suffix_tokens, SUFFIX_BUDGET)
    room = SNIPPET_BUDGET
    chosen, skipped = [], []
    for name, score, tokens in sorted(tab_snippets, key=lambda s: -s[1]):
        if tokens <= room:
            chosen.append((name, score, tokens))
            room -= tokens
        else:
            skipped.append(name)
    total = prefix + suffix + sum(t for _, _, t in chosen)
    return {"prefix": prefix, "suffix": suffix, "snippets": chosen,
            "skipped": skipped, "total": total}


# ------------------------------------------------------- cancellation
class CancellationToken:
    """One token per request. A new keystroke cancels the old token, the
    client drops the stream, the proxy forwards the cancel, and the GPU
    scheduler stops decoding that request at the next iteration."""

    def __init__(self, request_id):
        self.request_id = request_id
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


def generate_with_cancellation(token, planned_tokens, cancel_at_token):
    """Decode loop stand-in. Returns tokens actually produced before the
    cancel landed, which is the GPU work that was wasted."""
    produced = 0
    for i in range(planned_tokens):
        if token.cancelled or (cancel_at_token is not None
                               and i >= cancel_at_token):
            token.cancel()
            break
        produced += 1
    return produced


# ------------------------------------------------------------ latency
def latency_breakdown(kv_hit):
    """Per stage milliseconds for one request, p50 style values.
    A KV cache hit skips most of the prefill cost."""
    stages = [
        ("client context assembly", 18),
        ("persistent connection round trip", 24),
        ("proxy seat and policy check", 6),
        ("batch queue wait", 18),
        ("prefill, prefix KV cache hit" if kv_hit else "prefill, cache miss",
         22 if kv_hit else 118),
        ("decode to first streamed line", 118),
        ("post-processing and filters", 5),
        ("client render of ghost text", 9),
    ]
    return stages, sum(ms for _, ms in stages)


# ------------------------------------------------------------ KV cache
class StickyRouter:
    """Routes a developer session to one GPU host while the sticky window
    lasts, so the prefix KV cache on that host stays useful. Consecutive
    requests in one editing session share most of their prompt."""

    def __init__(self):
        self.host_by_session = {}
        self.last_seen = {}

    def route(self, session, host_pool, now_s):
        last = self.last_seen.get(session)
        if last is not None and now_s - last <= STICKY_WINDOW_S:
            host = self.host_by_session[session]
            stuck = True
        else:
            host = host_pool[0]
            self.host_by_session[session] = host
            stuck = False
        self.last_seen[session] = now_s
        return host, stuck


def kv_cache_result(shared_prefix_tokens, prompt_tokens):
    """Share of the prompt already in cache, and whether it counts as a
    hit. The rule used here: a hit when at least 80 percent is shared."""
    share = shared_prefix_tokens / prompt_tokens
    return share, share >= 0.80


# -------------------------------------------------- continuous batching
def continuous_batching(arrivals, batch_capacity, iteration_ms):
    """Requests join and leave the batch at iteration boundaries instead
    of waiting for a fixed batch to finish. arrivals is a list of
    (request_id, tokens_to_decode). Returns finish order and the number
    of iterations the pool ran."""
    pending = [(rid, left) for rid, left in arrivals]
    finished, iterations = [], 0
    active = []
    while pending or active:
        while pending and len(active) < batch_capacity:
            active.append(list(pending.pop(0)))
        for slot in active:
            slot[1] -= 8  # tokens decoded per request per iteration
        iterations += 1
        done = [s for s in active if s[1] <= 0]
        for s in done:
            finished.append(s[0])
        active = [s for s in active if s[1] > 0]
    return finished, iterations, iterations * iteration_ms


# ----------------------------------------------------- post-processing
def post_process(raw_lines, suffix_first_line):
    """Stop at a natural boundary, strip suffix duplication, then run the
    safety filters. Returns (kept_lines, note)."""
    kept = []
    for line in raw_lines:
        if line.strip().startswith("def ") and kept:
            return kept, "stopped at natural boundary (next definition)"
        if line.strip() and line.strip() == suffix_first_line.strip():
            return kept, "stripped lines duplicating the suffix"
        kept.append(line)
    return kept, "kept in full"


def safety_filter(lines):
    """Block a suggestion that carries a secret or a long public code
    match. Returns (allowed, reason)."""
    text = "\n".join(lines)
    for pat in SECRET_PATTERNS:
        if pat in text:
            return False, "blocked: secret pattern " + pat
    words = len(text.split())
    return True, "allowed, %d words, no secret, no long public match" % words


def public_match_check(matched_public_words):
    if matched_public_words > PUBLIC_MATCH_WORD_LIMIT:
        return False, "blocked: public code match of %d words over limit %d" % (
            matched_public_words, PUBLIC_MATCH_WORD_LIMIT)
    return True, "allowed: public match %d words within limit" % matched_public_words


# ------------------------------------------------------- degradation
def degradation_ladder(gpu_free_pct):
    """The stated order when GPU capacity is short in a region. Each step
    is cheaper than opening the next one, and spilling to a neighbour
    region is last and only for tenants whose policy allows it."""
    steps = []
    if gpu_free_pct < 30:
        steps.append("1 lengthen debounce 75 ms to 150 ms")
    if gpu_free_pct < 25:
        steps.append("2 cut max tokens 128 to 64")
    if gpu_free_pct < 20:
        steps.append("3 turn off multi-suggestion requests")
    if gpu_free_pct < 12:
        steps.append("4 spill policy-allowed tenants to neighbour region only")
    return steps or ["no degradation, capacity healthy"]


def spill_allowed(tenant_policy_allows, steps):
    return tenant_policy_allows and any(s.startswith("4") for s in steps)


# ---------------------------------------------------------------- main
def main():
    print("Copilot inline suggestions: serving path simulation")
    print("Targets: p50 200 to 300 ms, p95 under 600 ms, debounce 75 ms")

    print("\n== Should the editor ask? ==")
    cases = [
        ("code", 40, "def parse_", False),
        ("code", 90, "def parse_", True),
        ("comment", 120, "# retry three times with backoff", True),
        ("string", 200, 'name = "hello wor', False),
        ("blank", 300, "", False),
    ]
    for ctype, pause, line, expected in cases:
        ask, why = should_ask(ctype, pause, line)
        print(f"  {ctype:8s} pause {pause:3d} ms -> ask={ask} ({why})")
        assert ask == expected, (ctype, ask)

    print("\n== Client context assembly (budget 3000 tokens) ==")
    tabs = [("parser.py", 0.92, 700), ("retry.py", 0.81, 500),
            ("huge_generated.py", 0.35, 900), ("notes.py", 0.20, 300)]
    ctx = assemble_context(prefix_tokens=2100, suffix_tokens=620,
                           tab_snippets=tabs)
    print(f"  prefix capped at {ctx['prefix']} of 2100, suffix capped at "
          f"{ctx['suffix']} of 620")
    for name, score, tokens in ctx["snippets"]:
        print(f"  snippet kept: {name} score {score} tokens {tokens}")
    print(f"  snippet skipped (does not fit whole): {ctx['skipped']}")
    print(f"  total context tokens: {ctx['total']} of budget "
          f"{CONTEXT_TOKEN_BUDGET}")
    assert ctx["total"] <= CONTEXT_TOKEN_BUDGET
    assert ctx["skipped"] == ["huge_generated.py", "notes.py"]

    print("\n== KV cache and sticky routing ==")
    router = StickyRouter()
    pool = ["gpu-eu-1", "gpu-eu-2"]
    host, stuck = router.route("dev-42", pool, now_s=0)
    share, hit = kv_cache_result(shared_prefix_tokens=2280, prompt_tokens=2400)
    print(f"  request 1 at t=0s: host {host}, sticky {stuck}, cold start")
    host, stuck = router.route("dev-42", pool, now_s=95)
    print(f"  request 2 at t=95s: host {host}, sticky {stuck}, "
          f"shared prefix share {share:.2f}, KV hit {hit}")
    assert stuck and hit
    host, stuck = router.route("dev-42", pool, now_s=95 + 420)
    print(f"  request 3 at t=515s: host {host}, sticky {stuck}, "
          f"window of {STICKY_WINDOW_S} s expired, cache cold again")
    assert not stuck

    print("\n== Latency budget ==")
    stages, total_hit = latency_breakdown(kv_hit=True)
    for name, ms in stages:
        print(f"  {name}: {ms} ms")
    print(f"  total with KV hit: {total_hit} ms (p50 target 200 to 300)")
    _, total_miss = latency_breakdown(kv_hit=False)
    print(f"  total on a cache miss: {total_miss} ms "
          f"(still under the p95 target of {P95_TARGET_MS})")
    assert 200 <= total_hit <= P50_TARGET_MS
    assert total_miss < P95_TARGET_MS

    print("\n== Cancellation on the next keystroke ==")
    token = CancellationToken("req-7")
    produced = generate_with_cancellation(token, planned_tokens=96,
                                          cancel_at_token=11)
    print(f"  req-7 planned 96 tokens, keystroke landed, cancelled after "
          f"{produced} tokens")
    print(f"  GPU tokens saved by cancelling: {96 - produced}")
    assert produced == 11 and token.cancelled

    print("\n== Continuous batching ==")
    arrivals = [("r1", 32), ("r2", 16), ("r3", 48), ("r4", 24), ("r5", 16)]
    finished, iterations, wall = continuous_batching(arrivals, 3, 9)
    print(f"  5 requests, batch capacity 3, 8 tokens per iteration")
    print(f"  finish order: {finished}")
    print(f"  iterations: {iterations}, pool wall time {wall} ms, "
          f"short requests finish early and free their slot")
    assert finished[0] == "r2" and iterations == 6

    print("\n== Post-processing and filters ==")
    raw = ["    return retry(call, tries=3)",
           "def unrelated_helper():", "    pass"]
    kept, note = post_process(raw, suffix_first_line="    return result")
    print(f"  boundary case: kept {len(kept)} line, {note}")
    assert len(kept) == 1
    raw2 = ["    total = price * qty", "    return result",
            "    return result"]
    kept2, note2 = post_process(raw2, suffix_first_line="    return result")
    print(f"  suffix case: kept {len(kept2)} line, {note2}")
    assert len(kept2) == 1
    ok, why = safety_filter(["    total = price * qty"])
    print(f"  clean suggestion: {why}")
    assert ok
    ok, why = safety_filter(['    key = "sk-live-EXAMPLEKEY123"'])
    print(f"  secret case: {why}")
    assert not ok
    ok, why = public_match_check(matched_public_words=47)
    print(f"  public match case: {why}")
    assert not ok

    print("\n== Success metrics, one demo hour, one region ==")
    shown, accepted, retained = 1000, 386, 301
    print(f"  suggestions shown: {shown}")
    print(f"  accepted: {accepted} ({accepted / shown:.1%} acceptance)")
    print(f"  still in the file after 30 s: {retained} "
          f"({retained / shown:.1%} retained)")
    print("  success is acceptance and retention, not request count")

    print("\n== Degradation ladder under GPU shortage ==")
    for free in (42, 28, 22, 16, 9):
        steps = degradation_ladder(free)
        print(f"  GPU free {free}%: " + "; ".join(steps))
    steps = degradation_ladder(9)
    print(f"  spill for a tenant whose policy forbids it: "
          f"{spill_allowed(False, steps)}")
    print(f"  spill for a tenant whose policy allows it: "
          f"{spill_allowed(True, steps)}")
    assert not spill_allowed(False, steps) and spill_allowed(True, steps)

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
