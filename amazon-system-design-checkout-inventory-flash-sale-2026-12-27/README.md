# Amazon System Design: checkout and inventory for a Prime Day peak

Reported, representative interview question (not a leaked or exact question):
design the Amazon storefront checkout and inventory system for a Prime Day
scale peak, with a read dominated catalog split from the strict write path,
per SKU per fulfilment centre reservations with a TTL hold at checkout,
an all or nothing basket taken in sorted order, a checkout saga with an
outbox, idempotent payments that tell failed from unknown, a flash sale
fronted by admission control and a virtual queue, and continuous
reconciliation.

## Run

    python3 checkout_inventory.py

Pure Python standard library, Python 3.10 or newer. The program prints
its checks and ends with ALL TESTS PASSED. expected_output.txt holds the
real output of the run used in the mini ebook.

## What it proves

- Basket arriving B, A, C is reserved in sorted order A, B, C, all or nothing.
- Stock of 10: a hold of 7 succeeds, a hold of 5 is refused, oversold never happens.
- Cancel returns 7 units then 0; expiry after 600 s returns 4 then 0.
- Payment failed retries safely; payment unknown is queried first; every
  payment path ends with exactly 1 charge.
- A successful saga writes 4 outbox events; a failed payment saga releases
  the hold and places no order.
- Flash sale: 1000000 precomputed pages, 20000 admitted, 10000 units
  reserved, 10000 waitlisted, oversold 0.
- Reconciliation finds 2 injected drifts, then 0 after repair.
