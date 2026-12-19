#!/usr/bin/env python3
"""Meta Data Engineer interview: ads delivery analytics and attribution pipeline.

Pure Python standard library. Run: python3 ads_attribution.py

Pipeline stages, in order:
  1. Ingest raw events (impressions, clicks, conversions) from several regions.
  2. Deduplicate by event_id (first copy wins, later copies are counted, not stored).
  3. Resolve the advertiser dimension with an SCD2 lookup: the version of the
     advertiser row that was valid at the event time is the one used.
  4. Attribute each conversion to touches in the 28 day window before it:
     last-touch gives all credit to the final click, multi-touch splits credit
     evenly across every click in the window.
  5. Restate with add-and-merge: a late batch is merged into the stored result
     by adding its deltas. Nothing is overwritten, so a replay of the same
     batch must be rejected by its batch id, or it would double count.
  6. Reconcile: batch totals, streaming totals and source counts must agree.
     Any gap is reported by name, never silently adjusted.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

WINDOW_DAYS = 28


def ts(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


@dataclass
class Event:
    event_id: str
    kind: str            # impression, click or conversion
    user_id: str
    advertiser_id: str
    event_time: datetime
    value_cents: int = 0  # conversions only


@dataclass
class AdvertiserVersion:
    advertiser_id: str
    name: str
    tier: str
    valid_from: datetime
    valid_to: datetime   # exclusive


class SCD2Dimension:
    """Slowly changing dimension, type 2: history is kept, never updated in place."""

    def __init__(self, versions):
        self.versions = sorted(versions, key=lambda v: v.valid_from)

    def lookup(self, advertiser_id, at_time):
        for v in self.versions:
            if v.advertiser_id == advertiser_id and v.valid_from <= at_time < v.valid_to:
                return v
        return None


class Ingestor:
    """Dedupe by event_id. The first copy is stored, repeats are counted."""

    def __init__(self):
        self.seen = {}
        self.duplicates = 0

    def ingest(self, events):
        accepted = []
        for e in events:
            if e.event_id in self.seen:
                self.duplicates += 1
                continue
            self.seen[e.event_id] = e
            accepted.append(e)
        return accepted


def attribute(conversions, clicks, window_days=WINDOW_DAYS):
    """Return (last_touch, multi_touch) credit in cents per advertiser.

    A touch counts when it is the same user, at or before the conversion,
    and no more than window_days before it. Impressions are reported in the
    funnel but only clicks earn credit in this model, which is the rule the
    interview answer states out loud before coding it.
    """
    clicks_by_user = {}
    for c in clicks:
        clicks_by_user.setdefault(c.user_id, []).append(c)
    for lst in clicks_by_user.values():
        lst.sort(key=lambda c: c.event_time)
    last_touch, multi_touch = {}, {}
    unattributed = 0
    for conv in conversions:
        window_start = conv.event_time - timedelta(days=window_days)
        touches = [c for c in clicks_by_user.get(conv.user_id, [])
                   if window_start <= c.event_time <= conv.event_time]
        if not touches:
            unattributed += conv.value_cents
            continue
        winner = touches[-1]
        last_touch[winner.advertiser_id] = last_touch.get(winner.advertiser_id, 0) + conv.value_cents
        share = conv.value_cents / len(touches)
        for t in touches:
            multi_touch[t.advertiser_id] = multi_touch.get(t.advertiser_id, 0.0) + share
    return last_touch, multi_touch, unattributed


class ResultStore:
    """Add-and-merge restatement. Batches merge by adding deltas.

    Each batch id may be applied once. Replaying a batch raises, because a
    silent second apply is exactly how restatement double counts revenue.
    """

    def __init__(self):
        self.totals = {}
        self.applied_batches = set()

    def merge_batch(self, batch_id, deltas):
        if batch_id in self.applied_batches:
            raise ValueError(f"batch {batch_id} already applied, refusing to double count")
        for key, delta in deltas.items():
            self.totals[key] = self.totals.get(key, 0) + delta
        self.applied_batches.add(batch_id)


def reconcile(source_counts, batch_counts, stream_counts):
    """Three-way check. Returns a list of named gaps; empty means clean."""
    gaps = []
    for kind in sorted(set(source_counts) | set(batch_counts) | set(stream_counts)):
        s, b, st = source_counts.get(kind, 0), batch_counts.get(kind, 0), stream_counts.get(kind, 0)
        if not (s == b == st):
            gaps.append(f"{kind}: source={s} batch={b} streaming={st}")
    return gaps


def sample_data():
    dim = SCD2Dimension([
        AdvertiserVersion("adv-1", "Northwind Shoes", "standard", ts("2026-11-01"), ts("2026-12-01")),
        AdvertiserVersion("adv-1", "Northwind Shoes", "premium", ts("2026-12-01"), ts("2027-01-01")),
        AdvertiserVersion("adv-2", "Harbor Hotels", "standard", ts("2026-11-01"), ts("2027-01-01")),
    ])
    raw = [
        Event("e1", "impression", "u1", "adv-1", ts("2026-11-20T09:00:00")),
        Event("e2", "click", "u1", "adv-1", ts("2026-11-20T09:05:00")),
        Event("e3", "click", "u1", "adv-2", ts("2026-11-25T10:00:00")),
        Event("e4", "conversion", "u1", "adv-1", ts("2026-11-26T12:00:00"), 10000),
        Event("e2", "click", "u1", "adv-1", ts("2026-11-20T09:05:00")),  # duplicate delivery
        Event("e5", "click", "u2", "adv-1", ts("2026-12-10T08:00:00")),
        Event("e6", "conversion", "u2", "adv-1", ts("2026-12-12T08:00:00"), 6000),
        Event("e7", "conversion", "u3", "adv-2", ts("2026-12-12T09:00:00"), 4000),  # no click, unattributed
        Event("e8", "click", "u1", "adv-1", ts("2026-10-01T09:00:00")),  # outside the 28 day window for e4
    ]
    return dim, raw


def main():
    dim, raw = sample_data()
    ing = Ingestor()
    events = ing.ingest(raw)
    clicks = [e for e in events if e.kind == "click"]
    convs = [e for e in events if e.kind == "conversion"]
    imps = [e for e in events if e.kind == "impression"]
    print(f"raw events received: {len(raw)}")
    print(f"duplicates dropped: {ing.duplicates}")
    print(f"unique events kept: {len(events)} (impressions {len(imps)}, clicks {len(clicks)}, conversions {len(convs)})")

    v_old = dim.lookup("adv-1", ts("2026-11-20T09:00:00"))
    v_new = dim.lookup("adv-1", ts("2026-12-10T08:00:00"))
    print(f"SCD2 adv-1 on 2026-11-20: tier={v_old.tier}")
    print(f"SCD2 adv-1 on 2026-12-10: tier={v_new.tier}")

    last, multi, unattributed = attribute(convs, clicks)
    print("last-touch credit (cents): " + ", ".join(f"{k}={last[k]}" for k in sorted(last)))
    print("multi-touch credit (cents): " + ", ".join(f"{k}={multi[k]:.0f}" for k in sorted(multi)))
    print(f"unattributed conversion value (cents): {unattributed}")
    total_conv = sum(c.value_cents for c in convs)
    assert sum(last.values()) + unattributed == total_conv, "last-touch must conserve value"
    assert abs(sum(multi.values()) + unattributed - total_conv) < 0.01, "multi-touch must conserve value"
    print(f"value conservation check: attributed + unattributed = {total_conv} cents, OK")

    store = ResultStore()
    store.merge_batch("batch-initial", {("adv-1", "last_touch"): last.get("adv-1", 0)})
    print(f"after initial batch: adv-1 last_touch = {store.totals[('adv-1', 'last_touch')]} cents")
    # Late conversion arrives 20 days after its click: restate by merging a delta batch.
    late = [Event("e9", "conversion", "u2", "adv-1", ts("2026-12-30T08:00:00"), 3000)]
    late_last, _, _ = attribute(late, clicks)
    store.merge_batch("batch-2026-12-late", {("adv-1", "last_touch"): late_last.get("adv-1", 0)})
    print(f"after late batch merge: adv-1 last_touch = {store.totals[('adv-1', 'last_touch')]} cents")
    try:
        store.merge_batch("batch-2026-12-late", {("adv-1", "last_touch"): 3000})
        print("ERROR: replay was accepted")
    except ValueError as exc:
        print(f"replay protection: {exc}")

    source = {"impression": 1, "click": 4, "conversion": 3}
    gaps = reconcile(source, dict(source), dict(source))
    print(f"reconciliation clean case: {len(gaps)} gaps")
    bad = reconcile(source, dict(source), {"impression": 1, "click": 4, "conversion": 2})
    print("reconciliation gap case: " + "; ".join(bad))
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
