# Microsoft Applied AI Engineer Interview: Copilot Inline Suggestions Serving Path

A reported, representative interview question for a Microsoft Applied AI
Engineer round: design the serving path for GitHub Copilot inline code
suggestions, the ghost text that appears as a developer types.

It is not a leaked or exact confidential question. It is built from public
interview reports, listed in the LinkedIn post that carries the mini ebook.

## What the code does

`copilot_serving.py` is a small, runnable simulation of the serving path,
using only the Python standard library:

- Debounce and should-ask rules: ask after a 75 ms pause, ask in code and
  in comments, do not ask inside a string literal or on a blank line.
- Client context assembly inside a fixed 3000 token budget: prefix capped
  at 1400, suffix at 400, ranked snippets from open tabs fill the rest,
  whole snippets only, never the whole repository.
- Prefix KV cache reuse with sticky routing for 300 s (5 minutes): a
  follow-up request sharing 95 percent of its prompt hits the cache.
- A latency budget that adds up stage by stage: 220 ms with a cache hit,
  316 ms on a miss, against targets of p50 200 to 300 ms and p95 under
  about 600 ms.
- End to end cancellation: a request planned for 96 tokens is cancelled
  after 11 when the next keystroke lands, saving 85 GPU tokens.
- Continuous batching: 5 requests on a pool with batch capacity 3 finish
  in the order r2, r1, r4, r3, r5 over 6 iterations, because short
  requests leave the batch early and free their slot.
- Post-processing: stop at a natural boundary, strip lines that duplicate
  the suffix, block a secret pattern, and block a public code match of
  47 words against a limit of 30.
- Success metrics for one demo hour: 1000 suggestions shown, 386 accepted
  (38.6 percent), 301 still in the file after 30 seconds (30.1 percent).
- A degradation ladder in a stated order under GPU shortage: lengthen the
  debounce, cut max tokens, turn off multi-suggestion, and only then spill
  tenants whose policy allows it to a neighbour region.

## Run it

```bash
python3 copilot_serving.py
```

Python 3.10 or newer, standard library only. The program prints its checks
as it goes and ends with `ALL TESTS PASSED`. Compare the output with
`expected_output.txt` in this folder.

## What it leaves out

There is no real editor, GPU, model or network here. Hosts, queues and the
decode loop are small stand-ins with the same shapes as the real systems:
a persistent editor connection, a policy checking proxy, a regional GPU
pool with continuous batching, and a client that renders streamed ghost
text and cancels on the next keystroke. The rules are the product of this
exercise. The plumbing is the part every team already knows how to write.
