# Apple Data Engineer Interview: App Store Download Pipeline

Reported / representative interview question (based on publicly reported
interview questions and processes, not a leaked or exact confidential
question): design the pipeline that processes billions of App Store
download events a day and turns them into hourly and daily download,
update and revenue reports that product, finance and developers can trust.

## Run

Python 3.10 or newer, standard library only.

```
python3 app_store_pipeline.py
```

The program prints the scale numbers, ingestion and deduplication,
the star schema with SCD2, schema evolution, streaming and batch
reconciliation, data quality gates, privacy handling, deletion
propagation with a proof record, and the protected six month backfill
plan. It ends with ALL TESTS PASSED. Expected output is in
expected_output.txt.

Key demo results: 3.0 billion events a day, 34,722 a second on average,
104,166 at peak, 2,550.0 GB raw a day, 930.8 TB a year. 14 events
arrive, 13 remain after deduplication, streaming and batch both total
13, all quality gates pass, 10 paid rows.

The full mini ebook PDF is in this folder on GitHub:
interview-apple-data-engineer-app-store-download-pipeline-2027-01-01.pdf

By Mauro Tommasi, Senior AI & Cloud Engineer.
Follow along on LinkedIn: linkedin.com/in/maurotommasi
