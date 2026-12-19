# Meta Data Engineer Interview: Ads Attribution Pipeline

Reported, representative interview question (not a leaked or exact confidential question): design the ads delivery analytics pipeline at Meta that turns impressions, clicks and conversions into attribution results. Ingest and dedupe 10B+ events a day, model facts plus an SCD2 advertiser dimension, apply last-touch and multi-touch attribution over a 28 day window, restate by add and merge, and reconcile batch and streaming totals to source.

## Files

- `ads_attribution.py` - the complete runnable pipeline in miniature (Python standard library only).
- `expected_output.txt` - the exact output of a clean run.
- The mini ebook PDF for this piece is in this same folder on GitHub: `interview-meta-data-engineer-ads-attribution-pipeline-2026-12-18.pdf`.

## Setup and run

Needs Python 3.10 or newer. No packages to install.

```sh
python3 ads_attribution.py
```

The run prints each stage result and ends with `ALL TESTS PASSED`. The asserts inside the program check value conservation under both attribution rules: attributed credit plus unattributed value always equals the total conversion value that arrived.

## What the code proves

- Dedupe by event_id: 9 deliveries arrive, 1 duplicate is dropped, 8 events count.
- SCD2 lookup: advertiser adv-1 is tier standard on 2026-11-20 and premium on 2026-12-10.
- Last-touch credit: adv-1 = 6000 cents, adv-2 = 10000 cents. Multi-touch even split: adv-1 = 11000, adv-2 = 5000. Unattributed: 4000 cents.
- Add and merge restatement: a late batch moves adv-1 last-touch from 6000 to 9000 cents, and replaying that batch is refused.
- Reconciliation: a clean three way match reports 0 gaps, and a short streaming count is reported as a named gap.

By Eng. Mauro Tommasi. Follow along on LinkedIn: linkedin.com/in/maurotommasi
