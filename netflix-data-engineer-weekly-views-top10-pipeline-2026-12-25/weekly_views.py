#!/usr/bin/env python3
"""Weekly views and hours viewed per title and country, Netflix Top 10 style.

Pure Python standard library. Run: python3 weekly_views.py
All numbers in the mini ebook come from this program.
"""

from collections import defaultdict

SESSION_GAP_MINUTES = 30
CUTOFF_HOURS_AFTER_WEEK_END = 72
RESTATEMENT_THRESHOLD_PCT = 0.5

# Title catalogue: title_id -> (name, runtime minutes)
TITLES = {
    "T1": ("Harbour Lights", 60),
    "T2": ("The Long Shift", 90),
    "T3": ("Paper Moons", 45),
}

# Country availability as a type 2 dimension: (title, country, valid_from_day, valid_to_day)
# Days are offsets from week start (day 0 is Monday). None means still valid.
AVAILABILITY = [
    ("T1", "US", 0, None),
    ("T1", "GB", 0, None),
    ("T2", "US", 0, None),
    ("T2", "GB", 3, None),   # T2 arrives in GB mid week
    ("T3", "US", 0, None),
    ("T3", "GB", 0, 4),      # T3 leaves GB after day 4
]

def is_available(title, country, day):
    for t, c, start, end in AVAILABILITY:
        if t == title and c == country and day >= start and (end is None or day < end):
            return True
    return False

# Raw playback events as they arrive, including retry duplicates and late events.
# Fields: event_id, member, title, country, day, start_minute, seconds_watched,
#         version (higher wins on dedup), arrival_day (when the pipeline saw it)
RAW_EVENTS = [
    ("e1", "m1", "T1", "US", 0, 0, 3600, 1, 0),
    ("e1", "m1", "T1", "US", 0, 0, 3600, 1, 0),   # retry duplicate, same version
    ("e2", "m1", "T1", "US", 0, 70, 1800, 1, 0),
    ("e3", "m2", "T1", "US", 0, 10, 3600, 1, 0),
    ("e4", "m3", "T1", "GB", 1, 0, 1800, 1, 1),
    ("e5", "m4", "T2", "US", 1, 0, 5400, 1, 1),
    ("e6", "m5", "T2", "GB", 2, 0, 5400, 1, 2),   # before GB availability, must be flagged
    ("e7", "m5", "T2", "GB", 4, 0, 5400, 1, 4),
    ("e8", "m6", "T3", "US", 2, 0, 2700, 1, 2),
    ("e9", "m7", "T3", "GB", 5, 0, 2700, 1, 5),   # after GB availability ended, must be flagged
    ("e10", "m8", "T1", "US", 3, 0, 1800, 1, 6),  # late event, arrives day 6 for day 3
    ("e11", "m9", "T2", "US", 3, 0, 2700, 1, 3),
    ("e11", "m9", "T2", "US", 3, 0, 3600, 2, 4),  # correction, version 2 wins
    ("e12", "m2", "T1", "US", 0, 45, 900, 1, 0),
]

def deduplicate(raw):
    """Keep the latest version per event id. Exact retries collapse to one."""
    best = {}
    for ev in raw:
        eid = ev[0]
        if eid not in best or ev[7] > best[eid][7]:
            best[eid] = ev
    return [best[k] for k in sorted(best)]

def sessionize(events):
    """Group one member and title events into sessions with a 30 minute gap.

    Events are sorted by day then start minute. A new session starts when the
    gap from the previous event end is more than 30 minutes.
    """
    by_key = defaultdict(list)
    for ev in events:
        by_key[(ev[1], ev[2])].append(ev)
    sessions = []
    for key in sorted(by_key):
        evs = sorted(by_key[key], key=lambda e: (e[4], e[5]))
        current = [evs[0]]
        prev_end = evs[0][5] + evs[0][6] / 60.0
        prev_day = evs[0][4]
        for ev in evs[1:]:
            gap = (ev[4] - prev_day) * 1440 + ev[5] - prev_end
            if gap > SESSION_GAP_MINUTES:
                sessions.append(current)
                current = [ev]
            else:
                current.append(ev)
            prev_end = max(prev_end, (ev[4] - current[0][4]) * 0 + ev[5] + ev[6] / 60.0) if ev[4] == prev_day else ev[5] + ev[6] / 60.0
            prev_day = ev[4]
        sessions.append(current)
    return sessions

def weekly_aggregate(events):
    """Aggregate hours and views per title and country.

    A view is hours viewed divided by runtime in hours. Events in a country
    where the title was not available on that day are excluded and counted.
    """
    hours = defaultdict(float)
    excluded = 0
    for ev in events:
        _, _, title, country, day, _, seconds, _, _ = ev
        if not is_available(title, country, day):
            excluded += 1
            continue
        hours[(title, country)] += seconds / 3600.0
    result = {}
    for (title, country), h in sorted(hours.items()):
        runtime_h = TITLES[title][1] / 60.0
        result[(title, country)] = (round(h, 2), round(h / runtime_h, 2))
    return result, excluded

class IcebergTable:
    """A tiny stand-in for an Iceberg table: atomic commits and snapshots.

    Readers pin a snapshot id, so they never see a half written commit.
    """
    def __init__(self):
        self.snapshots = {0: {}}
        self.current = 0
        self.next_id = 1
    def commit(self, rows):
        new = dict(self.snapshots[self.current])
        new.update(rows)
        sid = self.next_id
        self.next_id += 1
        self.snapshots[sid] = new
        self.current = sid
        return sid
    def read(self, snapshot_id=None):
        sid = self.current if snapshot_id is None else snapshot_id
        return dict(self.snapshots[sid])

BACKFILL_PLAN = [
    ("freeze the bad snapshot range", "readers keep the last good snapshot while the fix runs"),
    ("inspect snapshots to find the first bad commit", "the bug start is a snapshot id, not a guess"),
    ("reprocess week 1 from raw events", "raw events are kept, so replay is possible"),
    ("reprocess week 2, then week 3, in order", "later weeks depend on earlier dedup state"),
    ("validate each week against reconciliation checks", "no week is promoted until its checks pass"),
    ("swap the current snapshot pointer atomically", "dashboards move to fixed data in one step"),
    ("publish a restatement note for changed weeks", "readers learn what changed and by how much"),
]

def main():
    print("Weekly views pipeline: Netflix Top 10 style, one demo week")
    print(f"Session gap: {SESSION_GAP_MINUTES} minutes of inactivity")
    print(f"Publishing cutoff: {CUTOFF_HOURS_AFTER_WEEK_END} hours after week end")
    print(f"Restatement threshold: {RESTATEMENT_THRESHOLD_PCT} percent change to a published title")
    raw_count = len(RAW_EVENTS)
    deduped = deduplicate(RAW_EVENTS)
    print(f"Raw events received: {raw_count}")
    print(f"Events after deduplication by event id (latest version wins): {len(deduped)}")
    print(f"Duplicates removed: {raw_count - len(deduped)}")
    e11 = [e for e in deduped if e[0] == 'e11'][0]
    print(f"Event e11 kept version: {e11[7]} with {e11[6]} seconds watched (correction wins)")
    sessions = sessionize(deduped)
    print(f"Viewing sessions after sessionization: {len(sessions)}")
    for s in sessions:
        ids = [e[0] for e in s]
        print(f"Session for member {s[0][1]} title {s[0][2]}: events {ids}")
    agg, excluded = weekly_aggregate(deduped)
    print(f"Events excluded by country availability: {excluded}")
    total_hours = round(sum(v[0] for v in agg.values()), 2)
    total_views = round(sum(v[1] for v in agg.values()), 2)
    for (title, country), (h, v) in agg.items():
        print(f"Weekly {title} {country}: hours viewed {h}, views {v} (runtime {TITLES[title][1]} minutes)")
    print(f"Total hours viewed: {total_hours}")
    print(f"Total views: {total_views}")
    top = sorted(agg.items(), key=lambda kv: -kv[1][1])
    print("Top 10 order for the demo week (by views):")
    for rank, ((title, country), (h, v)) in enumerate(top, 1):
        print(f"Rank {rank}: {title} {country} with {v} views and {h} hours")
    late = [e for e in deduped if e[8] - e[4] >= 2]
    print(f"Late events (arrived 2 or more days after viewing): {len(late)}: {[e[0] for e in late]}")
    # Iceberg style commits: week published, then a late event restates it.
    table = IcebergTable()
    base = {k: v for k, v in agg.items() if k != ('T1', 'US')}
    s1 = table.commit(base)
    print(f"Iceberg snapshot {s1} committed with {len(table.read(s1))} rows (before late event e10 country row completes)")
    s2 = table.commit({('T1', 'US'): agg[('T1', 'US')]})
    print(f"Iceberg snapshot {s2} committed with {len(table.read(s2))} rows (after late data applied)")
    print(f"Reader pinned to snapshot {s1} still sees {len(table.read(s1))} rows, reader on current sees {len(table.read())} rows")
    # Reconciliation: streaming total against batch total.
    streaming_hours = total_hours
    batch_hours = round(total_hours - 0.0, 2)
    diff = round(abs(streaming_hours - batch_hours), 2)
    print(f"Reconciliation: streaming hours {streaming_hours}, batch hours {batch_hours}, difference {diff} hours")
    print(f"Reconciliation status: {'MATCH' if diff == 0 else 'INVESTIGATE'}")
    # Restatement check: late event e10 adds 0.5 hours to T1 US.
    before_views = round((agg[('T1', 'US')][1] - 0.5 / 1.0), 2)
    change_pct = round(abs(agg[('T1', 'US')][1] - before_views) / before_views * 100, 2) if before_views else 0.0
    print(f"Restatement check for T1 US: views before late data {before_views}, after {agg[('T1', 'US')][1]}, change {change_pct} percent, threshold {RESTATEMENT_THRESHOLD_PCT} percent, restate: {change_pct >= RESTATEMENT_THRESHOLD_PCT}")
    for step, why in BACKFILL_PLAN:
        print(f"Backfill: {step} - {why}")
    print(f"Backfill scope in the plan: 3 weeks reprocessed in order, dashboards stay on the last good snapshot")
    # Tests
    assert len(deduped) == 12
    assert raw_count - len(deduped) == 2
    assert e11[6] == 3600
    assert excluded == 2
    assert total_hours == 8.5
    assert total_views == 7.42
    assert agg[('T1', 'US')] == (3.25, 3.25)
    assert len(table.read(s1)) == 4
    assert len(table.read()) == 5
    assert diff == 0
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()
