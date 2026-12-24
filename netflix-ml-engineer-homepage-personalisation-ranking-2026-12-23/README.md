# Netflix ML Engineer: Homepage Personalisation Ranking

Reported, representative interview question (not a leaked or exact confidential question): design the machine learning system that personalises the Netflix homepage for each member, end to end. Generate candidates for each row, rank titles, assemble whole rows with a multi-objective model that balances watch value, diversity, novelty and catalogue coverage, build features with point-in-time correctness, correct for position and selection bias, handle cold start for a new member, a new title and a member whose taste changes, personalise artwork with a contextual bandit, serve inside a tight latency budget, and prove a new model is better with offline metrics, interleaving and a long-running A/B test on valued viewing and retention.

## Files

- `homepage_ranking.py` - the complete demo, pure Python standard library.
- `expected_output.txt` - the real output of one run, for checking your own run.

## Run

```bash
python3 homepage_ranking.py
```

Python 3.10 or newer. No packages to install. The program prints candidate sources, the ranked list, the assembled rows, bias correction, cold start answers, the artwork pick, the serving plan and the evaluation numbers, then ends with ALL TESTS PASSED.

## What the code proves

- 6 candidate sources produce a pool of 21 titles from a catalogue of 24.
- Top ranked title score is 1.0, and the multi-objective assembly places 16 unique titles in 4 rows of 4, covering 12 genres.
- Point-in-time features: title t01 popularity is 0.70 at day 10 and 0.82 at day 30. Using the day 30 value for a day 10 event is flagged as leakage.
- Position bias: naive click rate 0.6, IPS corrected estimate 1.2315 on the logged sample. The gap is the point: raw clicks undercount lower positions.
- Artwork bandit: UCB picks action still (0.3927) over close-up faces (0.336).
- Serving: 85 percent of members served from precompute, live rescoring 38 ms plus 6 ms precomputed read inside a 120 ms budget.
- Evaluation: NDCG@5 0.4469 on the demo relevant set, and an A/B guardrail check ships only when valued viewing rises (plus 5.0 percent in the demo) with error and latency inside limits.
