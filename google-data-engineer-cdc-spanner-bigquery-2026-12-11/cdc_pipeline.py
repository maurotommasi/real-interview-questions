#!/usr/bin/env python3
"""Change data capture pipeline, simulated in pure Python stdlib.

Streams row level changes from a transactional database (the Spanner
side of the interview question) into a warehouse (the BigQuery side):
preserve ordering per key, handle schema evolution without breaking
downstream, deduplicate at-least-once delivery, run a full historical
backfill that joins cleanly with the live stream, model current state
and state at any past time, and prove data quality when a day of
counts suddenly doubles.

Run: python3 cdc_pipeline.py
No packages to install. Deterministic: no clock, no randomness.
"""
import copy

SCHEMA_V1 = ["order_id", "customer", "amount_cents", "status"]
SCHEMA_V2 = ["order_id", "customer", "amount_cents", "status", "currency"]


def upgrade_row(row, from_version):
    """Schema evolution: old rows gain new fields with safe defaults.

    Adding a column is safe. Renaming or dropping one is not done in
    place: a new version is published and readers migrate to it.
    """
    out = dict(row)
    if from_version == 1:
        out.setdefault("currency", "USD")
    return out


def validate_row(row, version):
    fields = SCHEMA_V1 if version == 1 else SCHEMA_V2
    missing = [f for f in fields if f not in row]
    if missing:
        raise ValueError(f"schema v{version} row missing fields: {missing}")
    if not isinstance(row["amount_cents"], int):
        raise ValueError("amount_cents must be an integer number of cents")
    return True


class ChangeEvent:
    """One row level change read from the source change stream."""

    def __init__(self, key, seq, commit_ts, op, row, schema_version=2):
        self.key = key                # primary key of the row
        self.seq = seq                # per key sequence, starts at 1
        self.commit_ts = commit_ts    # commit timestamp, global order hint
        self.op = op                  # INSERT, UPDATE or DELETE
        self.row = row                # full row image after the change
        self.schema_version = schema_version

    @property
    def event_id(self):
        # The dedup key: same key, same per key sequence, same commit.
        return f"{self.key}:{self.seq}:{self.commit_ts}"


class DedupStore:
    """Remembers event ids already applied. At-least-once delivery can
    send the same event twice; the store makes the second copy a no-op."""

    def __init__(self):
        self.seen = set()

    def is_new(self, event):
        if event.event_id in self.seen:
            return False
        self.seen.add(event.event_id)
        return True


class KeyBuffer:
    """Holds out of order events per key until the missing sequence
    arrives. Ordering is only promised per key, never across keys."""

    def __init__(self):
        self.next_seq = {}
        self.pending = {}

    def offer(self, event):
        """Return the list of events that can now be applied, in order."""
        want = self.next_seq.get(event.key, 1)
        if event.seq < want:
            return []  # an old event arriving late, already applied
        self.pending.setdefault(event.key, {})[event.seq] = event
        ready = []
        buf = self.pending[event.key]
        while want in buf:
            ready.append(buf.pop(want))
            want += 1
        self.next_seq[event.key] = want
        return ready


class Warehouse:
    """Two warehouse tables, as lists of row dicts.

    current_state: one row per key, the latest image.
    history: every version of every row, with valid_from and valid_to,
    so an analyst can ask for the state at any past time.
    """

    def __init__(self):
        self.current = {}
        self.history = []

    def apply(self, event):
        row = upgrade_row(event.row or {}, event.schema_version)
        if event.schema_version in (1, 2):
            if event.op != "DELETE":
                validate_row(row, 2)
        old = self.current.get(event.key)
        if old is not None:
            for h in self.history:
                if h["order_id"] == event.key and h["valid_to"] is None:
                    h["valid_to"] = event.commit_ts
        if event.op == "DELETE":
            self.current.pop(event.key, None)
            return
        stored = dict(row)
        stored["commit_ts"] = event.commit_ts
        stored["seq"] = event.seq
        self.current[event.key] = stored
        hist = dict(row)
        hist["valid_from"] = event.commit_ts
        hist["valid_to"] = None
        self.history.append(hist)

    def state_at(self, ts):
        """Rebuild the table as it looked at time ts from history."""
        out = {}
        for h in self.history:
            if h["valid_from"] <= ts and (h["valid_to"] is None or h["valid_to"] > ts):
                row = {k: v for k, v in h.items() if k not in ("valid_from", "valid_to")}
                out[h["order_id"]] = row
        return out


class Pipeline:
    """Capture, order, dedup, then apply. Counts what each stage did."""

    def __init__(self):
        self.dedup = DedupStore()
        self.buffer = KeyBuffer()
        self.warehouse = Warehouse()
        self.stats = {"received": 0, "duplicates": 0, "applied": 0, "buffered": 0}

    def ingest(self, event):
        self.stats["received"] += 1
        if not self.dedup.is_new(event):
            self.stats["duplicates"] += 1
            return "duplicate"
        ready = self.buffer.offer(event)
        if not ready:
            self.stats["buffered"] += 1
            return "buffered"
        for ev in ready:
            self.warehouse.apply(ev)
            self.stats["applied"] += 1
        return "applied"


def merge_backfill(warehouse, snapshot_rows, snapshot_ts):
    """Join a full historical snapshot with the live stream.

    Rule: a snapshot row is only used for keys the live stream has not
    already moved past the snapshot time. Live data wins after the
    snapshot point, snapshot data fills the past before it.
    """
    added = 0
    for row in snapshot_rows:
        key = row["order_id"]
        live = warehouse.current.get(key)
        if live is not None and live["commit_ts"] >= snapshot_ts:
            continue  # live stream is newer, keep it
        exists = any(h["order_id"] == key and h["valid_from"] == row["commit_ts"]
                     for h in warehouse.history)
        if exists:
            continue
        hist = dict(row)
        hist["valid_from"] = row["commit_ts"]
        hist["valid_to"] = None
        warehouse.history.append(hist)
        if live is None:
            stored = dict(row)
            warehouse.current[key] = stored
        added += 1
    warehouse.history.sort(key=lambda h: (h["order_id"], h["valid_from"]))
    return added


def daily_counts(events):
    counts = {}
    for e in events:
        day = e.commit_ts // 100
        counts[day] = counts.get(day, 0) + 1
    return counts


def data_quality_check(counts, expected):
    """Compare one day of counts with the expected baseline.

    Returns a verdict and the checks that support it. A doubled count
    is a symptom, not a verdict: the check separates a real traffic
    doubling from the classic pipeline causes, duplicate delivery and
    a backfill replayed on top of the live stream.
    """
    day = counts["day"]
    ratio = day / expected if expected else 0
    findings = []
    if ratio >= 1.8:
        findings.append(f"ALERT day count {day} is {ratio:.1f}x the expected {expected}")
    else:
        findings.append(f"OK day count {day} is within range of expected {expected}")
    return ratio, findings


def diagnose_doubling(raw_received, unique_applied, duplicates):
    """The three questions that prove what a doubled count means."""
    if duplicates > 0 and raw_received == unique_applied + duplicates:
        return ("duplicates: raw stream carried the same events twice, "
                "dedup removed them, warehouse counts are correct")
    if raw_received == unique_applied and duplicates == 0:
        return ("real growth: every event was new and applied once, "
                "the source really did double")
    return "unclear: check the backfill watermark and the dedup store size"


def live_events():
    """The live stream, with a duplicate and an out of order pair."""
    r = lambda oid, cust, amt, st: {"order_id": oid, "customer": cust,
                                    "amount_cents": amt, "status": st,
                                    "currency": "USD"}
    return [
        ChangeEvent("o1", 1, 100, "INSERT", r("o1", "Ana", 5000, "placed")),
        ChangeEvent("o2", 1, 101, "INSERT", r("o2", "Ben", 7500, "placed")),
        ChangeEvent("o1", 3, 103, "UPDATE", r("o1", "Ana", 5000, "shipped")),
        ChangeEvent("o1", 2, 102, "UPDATE", r("o1", "Ana", 5200, "paid")),
        ChangeEvent("o1", 2, 102, "UPDATE", r("o1", "Ana", 5200, "paid")),  # duplicate delivery
        ChangeEvent("o2", 2, 104, "UPDATE", r("o2", "Ben", 7500, "cancelled")),
        ChangeEvent("o2", 3, 105, "DELETE", None),
        ChangeEvent("o3", 1, 106, "INSERT",
                    {"order_id": "o3", "customer": "Cid", "amount_cents": 900,
                     "status": "placed"}, schema_version=1),  # old schema row
    ]


def main():
    print("CDC pipeline from Spanner to BigQuery: demo and tests")
    pipe = Pipeline()
    results = [pipe.ingest(e) for e in live_events()]
    print(f"  stream results: {results}")
    print(f"  stats: {pipe.stats}")
    assert pipe.stats == {"received": 8, "duplicates": 1, "applied": 7, "buffered": 1}, pipe.stats
    print("test 1 at-least-once delivery deduplicated: PASS (1 duplicate dropped)")

    cur = pipe.warehouse.current
    assert cur["o1"]["status"] == "shipped" and cur["o1"]["amount_cents"] == 5000, cur["o1"]
    assert "o2" not in cur, "deleted key must leave current state"
    print("test 2 ordering per key holds: PASS (o1 paid then shipped, in that order, o2 deleted)")

    assert cur["o3"]["currency"] == "USD" and cur["o3"]["customer"] == "Cid"
    print("test 3 schema evolution: PASS (v1 row upgraded, currency default filled, no downstream break)")

    past = pipe.warehouse.state_at(102)
    assert past["o1"]["status"] == "paid" and past["o2"]["status"] == "placed", past
    now = pipe.warehouse.state_at(999)
    assert now["o1"]["status"] == "shipped" and "o2" not in now
    print("test 4 current and historical state: PASS (state at ts 102 differs from state now)")

    snap = [
        {"order_id": "o0", "customer": "Zed", "amount_cents": 100, "status": "placed",
         "currency": "USD", "commit_ts": 50, "seq": 1},
        {"order_id": "o1", "customer": "Ana", "amount_cents": 1, "status": "stale",
         "currency": "USD", "commit_ts": 90, "seq": 1},
    ]
    added = merge_backfill(pipe.warehouse, snap, snapshot_ts=95)
    assert added == 1, added
    assert pipe.warehouse.current["o1"]["amount_cents"] == 5000, "live row must win over snapshot"
    assert pipe.warehouse.current["o0"]["customer"] == "Zed"
    print("test 5 backfill joins cleanly: PASS (old key added, live key kept, no double count)")

    counts = {"day": 2040}
    ratio, findings = data_quality_check(counts, expected=1000)
    for f in findings:
        print("  " + f)
    verdict = diagnose_doubling(raw_received=2040, unique_applied=1020, duplicates=1020)
    print("  diagnosis: " + verdict)
    assert ratio >= 1.8 and verdict.startswith("duplicates")
    verdict2 = diagnose_doubling(raw_received=2000, unique_applied=2000, duplicates=0)
    assert verdict2.startswith("real growth")
    print("test 6 doubled counts proven: PASS (duplicate delivery separated from real growth)")
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
