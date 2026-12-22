# Meta AI Engineer: Multimodal Content Safety

Reported, representative interview question (not a leaked or exact confidential question): design a production ML system that detects unsafe content across text, images and video at billions of items a day, with tiered classifiers, per-policy thresholds, human review, fast response to new harmful patterns, per surface, language and age group policies, measurement from appeals and audits, and gradual rollout with shadow scoring and automatic rollback.

## Files

- `content_safety.py` - the complete demo system, pure Python standard library.
- `expected_output.txt` - the real output of one run, for checking your own run.

## Run

```bash
python3 content_safety.py
```

Python 3.10 or newer. No packages to install. The program prints its decisions, review queue, agreement checks, appeal and audit metrics, shadow scores and rollout with rollback, then ends with ALL TESTS PASSED.

## What the code proves

- Tier 2 runs on 3 of 6 demo items. The clear ends are decided at tier 1.
- The teen policy (low 0.20, high 0.65) is stricter than the adult policy (low 0.30, high 0.80) in the same table.
- Precision 0.94 from appeals, recall proxy 0.954 from audits, reviewer agreement 0.8.
- A split reviewer label is held for adjudication. Only agreed or gold labels train.
- The rollout advances from 1 percent to 5 percent, then rolls back at an error lift of 0.028 against a limit of 0.02.
- Every decision logs the model version and the policy version.
