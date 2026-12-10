# Netflix ML Engineer Interview: Artwork Personalisation as a Contextual Bandit

Reported, representative interview question (not leaked): design the ML system that personalises the artwork (thumbnail image) shown for each title to each member, framed as a contextual bandit or ranking problem, with training data built from impressions and plays without leaking future signals, candidate generation and scoring per member and title, serving inside the home page latency budget, a clean A/B test that separates the artwork effect from title popularity, and monitoring for bias toward a narrow set of images or genres.

## Setup

Python 3.10 or later. No packages to install, standard library only.

## Run

```bash
python3 artwork_bandit.py
```

Compare the printout with `expected_output.txt`. The run ends with `ALL TESTS PASSED`.

## What the demo proves

- Leakage test: training rows are cut by event time, and no future impression or play enters training.
- Bandit test: on held out rows the bandit choice beats random artwork (0.409 against 0.292 play rate in the saved run).
- Latency test: mean scoring time per home page row stays inside the 20 ms budget.
- A/B test: assignment is by stable member hash, and the bandit lift is positive inside both popularity strata, popular and less popular.
- Bias test: exposure shares per style and per genre signal are measured and checked against a 40 percent limit.

## Architecture summary

Six phases: (1) candidate generation keeps a small approved artwork set per title, (2) context and features snapshot what was known at request time, (3) bandit scoring and ranking pick one artwork and log the propensity, (4) serving uses precompute, cache and a default artwork fallback inside the latency budget, (5) experimentation reads the A/B test inside popularity strata, (6) logging, training and bias monitoring close the loop with an event time cutoff and exposure alarms.

The full solution is in the PDF in this folder.
