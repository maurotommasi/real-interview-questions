# Google Solution Architect: HIPAA Healthcare on Google Cloud

Reported, representative interview question (not a leaked or exact confidential question): a regulated healthcare customer wants to move clinical and analytics workloads to Google Cloud on GKE, Cloud Storage and BigQuery. Design the organisation, folders, projects and Shared VPC, encrypt with customer managed keys and prove who used each key, use VPC Service Controls to stop data leaving the perimeter, scan and de-identify with DLP before analytics, keep audit logs an auditor can follow from a person to a record, separate identified clinical data from de-identified analytics data, and handle a clinician AI assistant that must never send protected health information outside the perimeter.

## Files

- `hipaa_gcp_guard.py` - the complete demo guard, pure Python standard library.
- `expected_output.txt` - the real output of one run, for checking your own run.

## Run

```bash
python3 hipaa_gcp_guard.py
```

Python 3.10 or newer. No packages to install. The program prints its policy checks, subnet report, key use records, perimeter checks, de-identification results, dataset separation, audit chain and assistant guard decisions, then ends with ALL TESTS PASSED.

## What the code proves

- 5 of 6 projects pass policy. One sandbox fails on all three counts: outside the perimeter, no CMEK, public IP allowed.
- Shared VPC subnets: gke-clinical 70.3 percent used (180 of 256, 76 free), gke-imaging 37.5 percent, analytics-workers 31.2 percent.
- 3 CMEK key uses recorded, each with a person, a project, an operation and a record.
- Perimeter egress: inside to inside is ALLOW, inside to an external model API is DENY.
- DLP style scan: 10 findings across 3 notes, 5 in each identified note, 0 in the clean note.
- Clinical data: identified, access for clinicians and billing, retention 2555 days. Analytics data: de-identified, access for analysts and researchers, retention 365 days. An analyst cannot read the clinical dataset.
- The assistant guard blocks a prompt containing PHI and blocks any call to a destination outside the perimeter.
