# Meta Solution Architect Interview: Business Messaging at Scale

Reported / representative interview question (based on publicly reported
interview questions and processes, not a leaked or exact confidential
question): design a business messaging solution for a large consumer
platform, for 10,000 business tenants, 500 million messages a day and a
peak of 25,000 messages a second.

## What is here

- `business_messaging.py` - the complete demo, pure Python standard library.
  Tenant onboarding with verification states, a template approval workflow,
  an opt in and opt out registry, per tenant and per user rate limiting,
  a quality rating that throttles then pauses, idempotent webhook delivery
  (dedupe by event id, with retries), tenant isolation checks where cross
  tenant access fails, conversation routing from bot to agent inbox to a
  human team with full history, role based access checks, an audit log,
  per tenant metrics, and a stated regional failure degradation order.
- `expected_output.txt` - the real output of one run. Every number quoted
  in the mini ebook comes from this file.

## Run it

```
python3 business_messaging.py
```

It prints each stage with its numbers and ends with `ALL TESTS PASSED`.
No packages to install, no network, no accounts.

## Real numbers from the run

- Onboarding: 3 tenants attempted, 2 verified, 1 rejected.
- Templates: 3 submitted, 2 approved, 1 rejected.
- Sending: 5 attempted, 3 sent, 2 blocked (one per user rate limit, one opt out).
- Quality: bad rate 0.02 stays normal, 0.05 throttles (tenant limit 2 of 5),
  0.175 pauses the sender, and a send while paused is blocked.
- Webhooks: event evt_100 delivered once after 3 attempts, its duplicate
  dropped, 2 total deliveries for 2 unique events, 0 duplicate deliveries.
- Isolation: 3 checks, 1 allowed, 2 denied.
- Conversation: routed bot to agent to human, 5 history entries kept intact.
- RBAC: 6 checks, 4 allowed, 2 denied.
- Metrics: Alpha sent 3, delivered 3, read 2, replied 1, resolved 1.
  Beta sent 0, so no Alpha data leaks into Beta metrics.
- Audit: 30 entries recorded in the demo run.

Scale figures used in the design: 10,000 tenants, 500 million messages
per day, peak 25,000 messages per second, TLS 1.3 in transit.
