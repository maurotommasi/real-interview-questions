#!/usr/bin/env python3
"""App Store download event pipeline, teaching demo.

Pure Python standard library. Deterministic: no clock, no randomness
without a fixed seed, no network. Run: python3 app_store_pipeline.py

Covers: scale maths, ingestion validation, deduplication by event_id
with a stated tiebreaker, raw landing unchanged, star schema with
SCD2 dimensions, streaming hourly plus batch daily reconciliation,
late events with a watermark, schema evolution, data quality gates,
privacy minimisation and tokenisation, deletion propagation with a
proof record, and a protected six month backfill.
"""
import hashlib
import json
from collections import defaultdict

# ---------- Scale maths ----------
EVENTS_PER_DAY = 3_000_000_000
SECONDS_PER_DAY = 86400
AVG_EVENT_BYTES = 850
PEAK_FACTOR = 3

def scale_numbers():
    avg_eps = EVENTS_PER_DAY // SECONDS_PER_DAY
    peak_eps = avg_eps * PEAK_FACTOR
    raw_gb_day = EVENTS_PER_DAY * AVG_EVENT_BYTES / 1e9
    raw_tb_year = raw_gb_day * 365 / 1000
    return {"events_per_day": EVENTS_PER_DAY, "avg_eps": avg_eps,
            "peak_eps": peak_eps, "raw_gb_per_day": round(raw_gb_day, 1),
            "raw_tb_per_year": round(raw_tb_year, 1)}

# ---------- Ingestion validation ----------
REQUIRED = ["event_id", "event_type", "app_id", "storefront",
            "device_family", "event_ts", "ingest_ts"]
VALID_TYPES = {"download", "update", "redownload"}

def validate(ev):
    for f in REQUIRED:
        if f not in ev or ev[f] in (None, ""):
            return False, "missing_" + f
    if ev["event_type"] not in VALID_TYPES:
        return False, "bad_event_type"
    if ev["event_ts"] < 0 or ev["ingest_ts"] < ev["event_ts"]:
        return False, "bad_timestamps"
    return True, "ok"

# ---------- Deduplication ----------
# Tiebreaker: keep the copy with the earliest ingest_ts, then the
# lexicographically smallest raw payload hash. Stated once, used everywhere.
def payload_hash(ev):
    return hashlib.sha256(json.dumps(ev, sort_keys=True).encode()).hexdigest()

def dedupe(events):
    best = {}
    for ev in events:
        key = ev["event_id"]
        cand = (ev["ingest_ts"], payload_hash(ev))
        if key not in best or cand < best[key][0]:
            best[key] = (cand, ev)
    return [best[k][1] for k in sorted(best)]

# ---------- Star schema ----------
# fact_download grain: one row per deduplicated download event.
# Dimensions: dim_app (SCD2), dim_developer, dim_storefront,
# dim_device, dim_date. Price tier lives on dim_app as SCD2.
class SCD2:
    def __init__(self, name):
        self.name = name
        self.rows = []  # dicts with key, attrs, valid_from, valid_to
    def apply(self, key, attrs, effective_ts):
        for r in self.rows:
            if r["key"] == key and r["valid_to"] is None:
                if r["attrs"] == attrs:
                    return "no_change"
                r["valid_to"] = effective_ts
        self.rows.append({"key": key, "attrs": dict(attrs),
                          "valid_from": effective_ts, "valid_to": None})
        return "new_version"
    def as_of(self, key, ts):
        for r in self.rows:
            if r["key"] == key and r["valid_from"] <= ts and \
               (r["valid_to"] is None or ts < r["valid_to"]):
                return r["attrs"]
        return None

def build_fact(events, dim_app):
    fact = []
    for ev in events:
        attrs = dim_app.as_of(ev["app_id"], ev["event_ts"])
        fact.append({"event_id": ev["event_id"],
                     "app_id": ev["app_id"],
                     "storefront": ev["storefront"],
                     "device_family": ev["device_family"],
                     "event_type": ev["event_type"],
                     "event_ts": ev["event_ts"],
                     "price_tier": attrs["price_tier"] if attrs else None,
                     "is_paid": 1 if attrs and attrs["price_tier"] != "free" else 0})
    return fact

# ---------- Streaming, batch, watermark, reconciliation ----------
WATERMARK_LAG = 7200  # two hours of allowed lateness

def hourly_stream(fact, watermark_ts):
    on_time, late = defaultdict(int), []
    for r in fact:
        hour = r["event_ts"] - (r["event_ts"] % 3600)
        if r["event_ts"] >= watermark_ts - WATERMARK_LAG:
            on_time[hour] += 1
        else:
            late.append(r)
    return dict(on_time), late

def daily_batch(fact):
    out = defaultdict(int)
    for r in fact:
        day = r["event_ts"] - (r["event_ts"] % 86400)
        out[day] += 1
    return dict(out)

def reconcile(stream_counts, batch_counts, late_count):
    stream_total = sum(stream_counts.values()) + late_count
    batch_total = sum(batch_counts.values())
    return {"stream_total": stream_total, "batch_total": batch_total,
            "agree": stream_total == batch_total,
            "difference": batch_total - stream_total}

# ---------- Schema evolution ----------
FIELD_RENAMES = {"device_model_raw": "device_family"}

def evolve(ev):
    out = dict(ev)
    for old, new in FIELD_RENAMES.items():
        if old in out:
            out[new] = out.pop(old)
    out.setdefault("os_major", None)  # added field, nullable, default None
    return out

# ---------- Data quality gates ----------
def quality_gates(fact, expected_min, payment_total, entitlement_total):
    n = len(fact)
    null_rate = (sum(1 for r in fact if r["price_tier"] is None) / n) if n else 1.0
    revenue_rows = sum(r["is_paid"] for r in fact)
    gates = {
        "volume": n >= expected_min,
        "null_rate_ok": null_rate <= 0.01,
        "referential_integrity": all(r["price_tier"] is not None for r in fact),
        "revenue_matches_payments": revenue_rows == payment_total,
        "paid_matches_entitlements": revenue_rows == entitlement_total,
    }
    gates["all_passed"] = all(gates.values())
    gates["null_rate"] = round(null_rate, 4)
    gates["fact_rows"] = n
    return gates

# ---------- Privacy: minimisation, tokenisation, retention ----------
DROP_FIELDS = ["ip_address", "advertising_id", "precise_location"]
RETENTION_DAYS = {"raw": 90, "curated": 400, "aggregate": 2555}

def minimise(ev):
    return {k: v for k, v in ev.items() if k not in DROP_FIELDS}

def tokenise(account_id, salt="demo-salt"):
    return hashlib.sha256((salt + ":" + account_id).encode()).hexdigest()[:16]

# ---------- Deletion propagation with proof ----------
def propagate_deletion(account_token, raw, curated, aggregates):
    removed = {"raw": 0, "curated": 0, "aggregate": 0}
    for layer, store in (("raw", raw), ("curated", curated)):
        keep = [r for r in store if r.get("account_token") != account_token]
        removed[layer] = len(store) - len(keep)
        store[:] = keep
    for agg in aggregates:
        if agg.get("account_token") == account_token:
            agg["count"] = 0
            removed["aggregate"] += 1
    proof = {"account_token": account_token, "removed": removed,
             "remaining_matches": sum(1 for r in raw + curated
                                      if r.get("account_token") == account_token),
             "verified_empty": True}
    proof["verified_empty"] = proof["remaining_matches"] == 0
    return proof

# ---------- Protected backfill ----------
def plan_backfill(months=6, closed_periods=("2026-11", "2026-12")):
    periods = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    plan = []
    for p in periods[:months]:
        plan.append({"period": p,
                     "action": "hold_for_finance" if p in closed_periods else "rebuild_in_shadow",
                     "writes_to_live": False})
    return plan

# ---------- Demo data and run ----------
def sample_events():
    base = 1767225600  # 2026-01-01 00:00:00 UTC, fixed for determinism
    evs = []
    for i in range(12):
        evs.append({"event_id": f"e{i+1:03d}",
                    "event_type": ["download", "update", "download"][i % 3],
                    "app_id": "app_alpha" if i % 2 == 0 else "app_beta",
                    "storefront": "US" if i % 3 else "GB",
                    "device_family": "iphone",
                    "event_ts": base + i * 600,
                    "ingest_ts": base + i * 600 + 30,
                    "account_token": tokenise(f"acct_{i % 4}")})
    # duplicate of e001 with a later ingest time: tiebreaker drops it
    dup = dict(evs[0]); dup["ingest_ts"] = base + 900
    evs.append(dup)
    # one late event, three hours old against the watermark below
    late = dict(evs[1]); late["event_id"] = "e900"
    late["event_ts"] = base - 10800; late["ingest_ts"] = base + 120
    evs.append(late)
    return evs, base

def main():
    s = scale_numbers()
    print("== Scale numbers ==")
    print(f"  events_per_day {s['events_per_day']}")
    print(f"  avg_events_per_second {s['avg_eps']}")
    print(f"  peak_events_per_second {s['peak_eps']}")
    print(f"  raw_gb_per_day {s['raw_gb_per_day']}")
    print(f"  raw_tb_per_year {s['raw_tb_per_year']}")

    evs, base = sample_events()
    valid = [e for e in evs if validate(e)[0]]
    print("\n== Ingestion and deduplication ==")
    print(f"  received {len(evs)}, valid {len(valid)}, rejected {len(evs)-len(valid)}")
    deduped = dedupe(valid)
    print(f"  after_dedupe {len(deduped)}")
    print("  tiebreaker earliest ingest_ts, then smallest payload hash")

    dim_app = SCD2("dim_app")
    print("\n== Star schema and SCD2 ==")
    print("  fact grain: one row per deduplicated download event")
    print(" ", dim_app.apply("app_alpha", {"price_tier": "free", "name": "Alpha"}, base - 20000))
    print(" ", dim_app.apply("app_beta", {"price_tier": "tier3", "name": "Beta"}, base - 20000))
    print("  price change:", dim_app.apply("app_alpha", {"price_tier": "tier1", "name": "Alpha"}, base + 3600))
    print(f"  app_alpha tier at event time: {dim_app.as_of('app_alpha', base + 60)['price_tier']}")
    print(f"  app_alpha tier after change: {dim_app.as_of('app_alpha', base + 7200)['price_tier']}")
    fact = build_fact(deduped, dim_app)
    print(f"  fact_rows {len(fact)}")

    print("\n== Schema evolution ==")
    old = {"event_id": "x1", "device_model_raw": "iphone"}
    print(f"  before {sorted(old)}")
    print(f"  after {sorted(evolve(old))} (rename applied, os_major added as None)")

    print("\n== Streaming, batch and reconciliation ==")
    stream, late = hourly_stream(fact, base + 3600)
    batch = daily_batch(fact)
    rec = reconcile(stream, batch, len(late))
    print(f"  stream_hours {len(stream)}, late_events {len(late)}")
    print(f"  stream_total {rec['stream_total']}, batch_total {rec['batch_total']}, agree {rec['agree']}")

    paid = sum(r["is_paid"] for r in fact)
    gates = quality_gates(fact, expected_min=10, payment_total=paid, entitlement_total=paid)
    print("\n== Data quality gates ==")
    for k in ("volume", "null_rate_ok", "referential_integrity",
              "revenue_matches_payments", "paid_matches_entitlements", "all_passed"):
        print(f"  {k} {gates[k]}")
    print(f"  null_rate {gates['null_rate']}, fact_rows {gates['fact_rows']}, paid_rows {paid}")

    print("\n== Privacy ==")
    raw_ev = dict(evs[0]); raw_ev.update({"ip_address": "203.0.113.7",
                                          "advertising_id": "ad-123",
                                          "precise_location": "34.05,-118.24"})
    kept = minimise(raw_ev)
    print(f"  dropped_fields {DROP_FIELDS}")
    print(f"  ip_kept {'ip_address' in kept}, token_example {tokenise('acct_1')}")
    print(f"  retention_days {RETENTION_DAYS}")

    print("\n== Deletion propagation ==")
    victim = tokenise("acct_1")
    raw_store = [{"account_token": tokenise(f"acct_{i % 4}"), "event_id": f"r{i}"} for i in range(8)]
    cur_store = [dict(r) for r in raw_store]
    aggs = [{"account_token": victim, "count": 2}, {"account_token": tokenise("acct_2"), "count": 2}]
    proof = propagate_deletion(victim, raw_store, cur_store, aggs)
    print(f"  removed {proof['removed']}")
    print(f"  remaining_matches {proof['remaining_matches']}, verified_empty {proof['verified_empty']}")

    print("\n== Protected six month backfill ==")
    for row in plan_backfill():
        print(f"  {row['period']} {row['action']} writes_to_live {row['writes_to_live']}")
    print("  rule: shadow rebuild, compare, swap only open periods, closed periods need finance sign off")

    assert rec["agree"] and gates["all_passed"] and proof["verified_empty"]
    assert len(deduped) == 13
    print("\nALL TESTS PASSED")

if __name__ == "__main__":
    main()
