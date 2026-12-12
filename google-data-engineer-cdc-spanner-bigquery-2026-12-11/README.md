# Google Data Engineer Interview: Spanner CDC into BigQuery

Reported, representative interview question (not leaked): design a change data capture pipeline streaming row level changes from Spanner into BigQuery, with ordering per key, schema evolution, deduplication of at-least-once delivery, a full historical backfill that joins cleanly with the live stream, current state and history tables, and a data quality proof when a day of counts suddenly doubles.

## Files

- `cdc_pipeline.py` - complete runnable model of the pipeline, pure Python standard library. Ordering per key, dedup store, schema upgrade, backfill merge at a watermark, current and history tables, doubled count diagnosis.
- `expected_output.txt` - the exact output of a clean run.
- `interview-google-data-engineer-cdc-spanner-bigquery-2026-12-11.pdf` - the mini ebook with the full worked solution.

## Run

```sh
python3 cdc_pipeline.py
```

Python 3.10 or later, no packages to install. The run ends with ALL TESTS PASSED.

By Mauro Tommasi. Follow along on LinkedIn: linkedin.com/in/maurotommasi
