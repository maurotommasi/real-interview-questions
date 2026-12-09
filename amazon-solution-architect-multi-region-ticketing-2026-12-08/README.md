# Amazon Solution Architect Interview: Multi-Region Ticketing on AWS

Reported, representative interview question (not leaked): design a multi-region ticketing platform on AWS for a Black Friday scale sale, with no seat sold twice, idempotent payments, regional routing, RTO and RPO targets, data residency, and cost and consistency trade-offs explained to a non-technical stakeholder.

## Setup

Python 3.10 or later. No packages to install, standard library only.

## Run

```bash
python3 ticketing.py
```

Compare the printout with `expected_output.txt`. The run ends with `ALL TESTS PASSED`.

## What the demo proves

- Burst test: 500 concurrent buyers for 100 seats sell exactly 100 seats, with no seat sold twice and exactly 100 charges.
- Payment retry test: the same idempotency key charged 5 times in calls charges once and returns the original receipt every time.
- Residency and failover test: an EU buyer is routed only to EU regions, and after the primary EU region fails the buyer moves to the second EU region inside the RTO budget, with no confirmed sale event lost.
- Hold expiry test: a held seat blocks other buyers, and after the TTL the seat returns to sale.

## Architecture summary

Six phases: (1) edge and routing absorb the burst, (2) residency and region choice apply residency first, then health, then latency, (3) inventory holds use a conditional write with a TTL so a seat has one owner at a time, (4) idempotent payments store the first result per key, (5) replication and failover replay a replicated event log to meet RTO 5 minutes and RPO under 60 seconds, (6) observability and cost controls watch holds, payments, replication lag and spend. One region owns each seat block; failover moves ownership instead of sharing it.

The full solution is in the PDF in this folder.
