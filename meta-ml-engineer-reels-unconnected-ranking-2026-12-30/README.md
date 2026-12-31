# Meta ML Engineer Interview: Reels Unconnected Ranking

Reported / representative interview question, based on publicly reported
interview questions and processes. Not a leaked or exact confidential question.

Design the machine learning system that ranks short form video Reels from
creators a viewer does not follow, for a viewer opening the Reels tab.

## Run

    python3 reels_ranking.py

Pure Python standard library only, Python 3.10 or newer. No installs.
The output is saved in expected_output.txt and ends with ALL TESTS PASSED.

## What the demo shows

- Multi source candidate generation: two tower style scoring, similar
  accounts, trending in locale, topic clusters and a fresh source.
- An early ranker that trims the candidate set before heavy scoring.
- A heavy multi task ranker predicting watch through, replay, like,
  share, follow, skip, hide and report, combined by a value model.
- Position bias correction with inverse propensity scoring weights.
- A cold start quota for fresh Reels, controlled exploration slots,
  and re-ranking for diversity, freshness, creator fairness and
  integrity demotion, with no run of one creator.
- A latency budget split that sums to 200 ms and a degradation order
  that falls back to followed accounts and known good content.

Demo numbers are from a small deterministic pool of 120 Reels. The
scenario scale in the interview question (billions of eligible Reels,
tens of millions of new uploads a day) is a stated assumption from the
reported prompt framing, not an internal figure.
