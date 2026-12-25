# Google Platform / SRE: 5 PB Storage Disaster Recovery

Reported, representative interview question (not a leaked or exact confidential question): design a disaster recovery plan to replicate a 5 petabyte storage cluster so the service can recover inside a 4 hour recovery time objective. Work the numbers first in the Google SRE NALSD style, choose between synchronous, asynchronous and semi-synchronous replication, size a warm standby that can serve read and write traffic on day one, set and prove RTO and RPO with a stated backup, snapshot and log shipping cadence, fail over without split brain, handle in-flight writes and reconciliation, protect the replica from the same bug or deletion, and test the plan with drills so the 4 hour number is measured.

## Files

- `disaster_recovery.py` - the complete demo, pure Python standard library.
- `expected_output.txt` - the real output of one run, for checking your own run.

## Run

```bash
python3 disaster_recovery.py
```

Python 3.10 or newer. No packages to install. The program prints the bandwidth maths, the replication choice, the standby sizing, the RTO budget, a fenced failover run, idempotency and reconciliation results, the protection controls and the drill score, then ends with ALL TESTS PASSED.

## What the code proves

- One 100 Gbps link gives 70.0 Gbps usable after overhead. Copying 5 PB from scratch takes 158.7 hours on one link and 79.4 hours on two, so a scratch copy can never meet a 4 hour RTO. The replica must exist before the disaster.
- Daily change at the sustained write rate of 2.0 GB/s is 172.8 TB, 3.46 percent of the cluster per day. Replication needs 22.4 Gbps sustained and 56.0 Gbps at the 5.0 GB/s peak, inside one usable link.
- Replication choice: synchronous only inside a metro pair at 2 ms, asynchronous to a far region at 40 ms. The plan is semi-synchronous to the metro standby and asynchronous to the far copy.
- Warm standby: 100 nodes. Storage alone needs 100 nodes at 50 TB usable each, peak serving needs 75 nodes, so storage decides the count and the standby can serve read and write traffic on day one.
- Cadence: log shipped every 5 minutes, snapshot every 4 hours, full backup every 24 hours. RPO is 5 minutes.
- RTO budget: 120 minutes in seven named steps against the 240 minute objective. The last drill measured 100 minutes, RPO 4 minutes, 12 of 12 checks passed.
- Failover: fencing raises the epoch from 1 to 2 before promotion. The old primary then rejects writes, a client retry of write w2 is reported as a duplicate with no double write, and write w9, found only on the returned old primary, is quarantined for human review.
