# Netflix Data Engineer: Weekly Views and Hours Viewed Top 10 Pipeline

Reported, representative interview question (not a leaked or exact confidential question): design the pipeline that produces weekly views and hours viewed per title for every country behind a public Top 10 list. Ingest playback events, deduplicate by event id keeping the latest version, sessionize with a 30 minute inactivity gap, join title runtime and country availability that changes over time, define a view as hours viewed divided by runtime, handle late events and retry duplicates, land data in an Iceberg style lakehouse with atomic commits and snapshots, partition and compact for near real time dashboards and monthly reports, set a publishing cutoff and a restatement rule, reconcile streaming and batch totals, and plan a backfill when a bug corrupts three weeks.

## Files

- `weekly_views.py` - the complete demo, pure Python standard library.
- `expected_output.txt` - the real output of one run, for checking your own run.

## Run

```bash
python3 weekly_views.py
```

Python 3.10 or newer. No packages to install. The program prints the deduplication result, the sessions, the weekly hours and views per title and country, the Top 10 order, the late event handling, the Iceberg snapshot commits, the reconciliation result, the restatement check and the backfill plan, then ends with ALL TESTS PASSED.

## What the code proves

- 14 raw events become 12 after deduplication by event id. Two duplicates are removed, and event e11 keeps version 2 with 3600 seconds watched, so the correction wins over the first copy.
- Sessionization with a 30 minute inactivity gap produces 10 viewing sessions.
- Country availability is a changing dimension: 2 events are excluded because the title was not available in that country on that day.
- Weekly totals for the demo week: 8.5 hours viewed and 7.42 views. Rank 1 is T1 in the US with 3.25 hours and 3.25 views at a 60 minute runtime. T2 in the US has 2.5 hours and 1.67 views at a 90 minute runtime.
- One late event, e10, arrived on day 6 for viewing on day 3. The publishing cutoff is 72 hours after week end, and the restatement threshold is 0.5 percent. The late event moves T1 US views from 2.75 to 3.25, a change of 18.18 percent, so the week is restated.
- Iceberg style commits are atomic: snapshot 1 holds 4 rows, snapshot 2 holds 5 rows, and a reader pinned to snapshot 1 still sees 4 rows while a reader on the current snapshot sees 5.
- Reconciliation matches: streaming hours 8.5, batch hours 8.5, difference 0.0 hours.
- The backfill plan reprocesses 3 weeks in order while dashboards stay on the last good snapshot.
