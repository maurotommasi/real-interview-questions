# Google AI Engineer Interview: Translate at Scale

Reported / representative interview question (based on publicly reported
interview questions and processes, not a leaked or exact confidential
question): design Google Translate as a production AI system across more
than 100 languages, about 11,500 directed pairs and about 1 billion
requests per day, with interactive text under 200 ms at p95.

## What is here

- `translate_serving.py` - the complete demo, pure Python standard library.
  Language detection, protected segmentation (names, numbers, negation,
  markup, terminology), routing by language pair, domain and risk, a
  segment cache, batching by pair and deadline, streaming conversation
  partials with interruption and code switching, an asynchronous document
  path that preserves layout order, per pair quality gates, versioned
  rollback on a corrupt model, a stated degradation order, and refusal of
  unverified medical or legal translation.
- `expected_output.txt` - the real output of one run. Every number quoted
  in the mini ebook comes from this file.

## Run it

```
python3 translate_serving.py
```

It prints each stage with its numbers and ends with `ALL TESTS PASSED`.
No packages to install, no network, no accounts.

## Real numbers from the run

- Detection: English, Spanish, French and German samples all detected
  correctly, confidence 1.0 on the demo samples.
- Protection: 7 spans protected in the demo sentence, and the restored
  output keeps Dr Lee, 20 mg, the negation and the markup intact.
- Cache: 7 segments, 4 hits, 3 misses, 3 model calls, hit rate 57.1 percent.
- Batching: 34 requests grouped into 6 batches by pair, tier and deadline.
- Latency budget: 175 ms total against a 200 ms p95 budget, 25 ms headroom.
- Streaming: 2 final turns, 1 interruption discarding 1 stale partial,
  code switching detected as English plus Spanish in one turn.
- Documents: 4 blocks returned in layout order 1, 2, 3, 4.
- Quality gates: en-es passes (auto 0.94, human 4.6); en-sw (0.71, 3.4)
  and en-yo (0.63, 3.1) fail the hard gate and are held.
- Rollback: small-v15 scores 0.61 on the canary and is rolled back to
  small-v14.
- High consequence: unverified medical text is refused; the same text
  with verification returns a translation.

Scale figures used in the design: 104 languages in the demo constant,
11,500 directed pairs, 1 billion requests per day, 35,000 requests per
second at peak, 200 ms p95 budget for interactive text.
