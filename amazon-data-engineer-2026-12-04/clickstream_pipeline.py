"""Clickstream data pipeline: validate, watermark, deduplicate, sessionise.

Reported and representative Amazon Data Engineer interview solution.
Pure standard library, Python 3.10 or newer, no dependencies.

Run:
    python3 clickstream_pipeline.py

The program builds a small deterministic event set that contains the
three problems the interview question asks about: a duplicate delivery,
an event that arrives late but is still accepted, and an event that
arrives too late and is quarantined. It runs the full pipeline and
checks every output, so a reader can verify the design in one minute.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from dataclasses import dataclass

SESSION_GAP_SECONDS = 1800      # 30 minutes of inactivity ends a session
WATERMARK_LAG_SECONDS = 300     # watermark trails the newest event time by 5 min
LATE_LIMIT_SECONDS = 86400      # events later than one day are quarantined


@dataclass
class Event:
    event_id: str
    user_id: str
    event_type: str
    ts: int         # event time, epoch seconds, set by the client
    page: str
    ingest_ts: int  # arrival time, epoch seconds, set by the server


def make_events() -> list[Event]:
    base = 1796342400  # 2026-12-04 00:00:00 UTC, fixed for reproducibility
    # (id, user, type, event offset s, page, ingest delay s)
    raw = [
        ("e1", "u1", "view", 0, "/home", 5),
        ("e2", "u1", "click", 120, "/product/42", 5),
        ("e3", "u1", "view", 400, "/cart", 5),
        ("e2", "u1", "click", 120, "/product/42", 9),      # duplicate delivery
        ("e9", "u1", "click", 300, "/product/42", 2400),  # late, still accepted
        ("e4", "u1", "purchase", 2500, "/checkout", 5),   # new session, gap 2100s
        ("e5", "u2", "view", 60, "/home", 5),
        ("e6", "u2", "view", 200, "/search", 5),
        ("e7", "u2", "click", 300, "/late", 100000),      # a day late, quarantined
        ("e8", "", "view", 10, "/bad", 5),                # invalid, missing user
    ]
    return [Event(i, u, t, base + off, p, base + off + delay)
            for i, u, t, off, p, delay in raw]


def validate(events: list[Event]) -> tuple[list[Event], list[Event]]:
    """Split raw events into valid events and quarantined events.

    An event is quarantined when it breaks the contract (missing id or
    user, non-positive event time) or when it arrives later than the
    hard late limit. Quarantined events are kept and counted, never
    silently dropped, so an analyst can inspect them later.
    """
    good, bad = [], []
    for e in events:
        if not e.event_id or not e.user_id or e.ts <= 0:
            bad.append(e)
        elif e.ingest_ts - e.ts > LATE_LIMIT_SECONDS:
            bad.append(e)
        else:
            good.append(e)
    return good, bad


class Watermark:
    """Tracks event time progress.

    The watermark is the newest event time seen so far, minus an
    allowed lag. An event whose event time is behind the watermark is
    late. Late is not the same as rejected: a late event inside the
    hard late limit is accepted and restates the results it touches.
    """

    def __init__(self, lag_seconds: int) -> None:
        self.lag = lag_seconds
        self.max_seen = 0

    @property
    def value(self) -> int:
        return self.max_seen - self.lag

    def observe(self, event: Event) -> bool:
        """Return True when the event is late relative to the watermark."""
        late = event.ts < self.value
        self.max_seen = max(self.max_seen, event.ts)
        return late


def deduplicate(events: list[Event]) -> tuple[list[Event], int]:
    """Collapse duplicate deliveries on event id. First delivery wins.

    The stream delivers at least once, so the same event can arrive
    twice. Writes are idempotent because the event id is the key: the
    second delivery finds the key already present and is dropped.
    """
    seen: dict[str, Event] = {}
    dropped = 0
    for e in sorted(events, key=lambda x: x.ingest_ts):
        if e.event_id in seen:
            dropped += 1
        else:
            seen[e.event_id] = e
    clean = sorted(seen.values(), key=lambda x: (x.user_id, x.ts))
    return clean, dropped


def sessionise(events: list[Event]) -> dict[str, list[list[Event]]]:
    """Group each user's events into sessions split on a 30 minute gap."""
    by_user: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        by_user[e.user_id].append(e)
    sessions: dict[str, list[list[Event]]] = {}
    for user, evs in by_user.items():
        evs.sort(key=lambda x: x.ts)
        groups: list[list[Event]] = [[evs[0]]]
        for prev, cur in zip(evs, evs[1:]):
            if cur.ts - prev.ts > SESSION_GAP_SECONDS:
                groups.append([cur])
            else:
                groups[-1].append(cur)
        sessions[user] = groups
    return sessions


def session_id(user: str, first_ts: int) -> str:
    """Deterministic session id: same input, same id, safe to recompute."""
    return hashlib.sha256(f"{user}:{first_ts}".encode()).hexdigest()[:12]


def partition_of(ts: int) -> str:
    """Storage partition for an event time: date and hour, UTC."""
    t = time.gmtime(ts)
    return f"dt={t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}/hour={t.tm_hour:02d}"


def aggregate(sessions: dict[str, list[list[Event]]]) -> list[dict]:
    rows = []
    for user, groups in sorted(sessions.items()):
        for g in groups:
            rows.append({
                "user_id": user,
                "session_id": session_id(user, g[0].ts),
                "partition": partition_of(g[0].ts),
                "events": len(g),
                "duration_s": g[-1].ts - g[0].ts,
                "converted": any(e.event_type == "purchase" for e in g),
            })
    return rows


def main() -> None:
    events = make_events()
    good, bad = validate(events)
    watermark = Watermark(WATERMARK_LAG_SECONDS)
    late_accepted = sum(1 for e in sorted(good, key=lambda x: x.ingest_ts)
                        if watermark.observe(e))
    clean, dropped = deduplicate(good)
    sessions = sessionise(clean)
    rows = aggregate(sessions)
    summary = {
        "raw_events": len(events),
        "quarantined": len(bad),
        "duplicates_dropped": dropped,
        "late_accepted": late_accepted,
        "clean_events": len(clean),
        "sessions": rows,
    }
    print(json.dumps(summary, indent=2))
    assert len(bad) == 2, "one invalid and one too late event are quarantined"
    assert dropped == 1, "the duplicate delivery of e2 must collapse"
    assert late_accepted == 1, "e9 is late but inside the limit, so accepted"
    assert len(clean) == 7, "ten raw, minus two quarantined, minus one duplicate"
    assert len(rows) == 3, "u1 has two sessions, u2 has one"
    assert rows[0]["events"] == 4, "the late event e9 joins u1 session one"
    assert rows[1]["converted"] is True, "the purchase session must convert"
    print("all checks passed")


if __name__ == "__main__":
    main()
