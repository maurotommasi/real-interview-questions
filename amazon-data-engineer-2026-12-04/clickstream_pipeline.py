"""Clickstream data pipeline: validate, deduplicate, sessionise, aggregate.

Reported and representative Amazon Data Engineer interview solution.
Pure standard library. Run: python3 clickstream_pipeline.py
It builds a small deterministic event set, runs the full pipeline and
checks the outputs, so a reader can verify the design in one minute.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass

SESSION_GAP_SECONDS = 1800  # 30 minutes of inactivity ends a session
LATE_LIMIT_SECONDS = 86400  # events later than one day are quarantined


@dataclass
class Event:
    event_id: str
    user_id: str
    event_type: str
    ts: int  # event time, epoch seconds
    page: str
    ingest_ts: int  # arrival time, epoch seconds


def make_events() -> list[Event]:
    base = 1764806400  # 2026-12-04 00:00:00 UTC, fixed for reproducibility
    # (id, user, type, event offset s, page, ingest delay s)
    raw = [
        ("e1", "u1", "view", 0, "/home", 5),
        ("e2", "u1", "click", 120, "/product/42", 5),
        ("e3", "u1", "view", 400, "/cart", 5),
        ("e2", "u1", "click", 120, "/product/42", 9),  # duplicate delivery
        ("e4", "u1", "purchase", 2500, "/checkout", 5),  # new session, gap 2100s
        ("e5", "u2", "view", 60, "/home", 5),
        ("e6", "u2", "view", 200, "/search", 5),
        ("e7", "u2", "click", 300, "/late", 100000),  # arrives a day late
        ("e8", "", "view", 10, "/bad", 5),  # invalid, missing user
    ]
    return [Event(i, u, t, base + off, p, base + off + delay)
            for i, u, t, off, p, delay in raw]


def validate(events: list[Event]) -> tuple[list[Event], list[Event]]:
    good, bad = [], []
    for e in events:
        if not e.event_id or not e.user_id or e.ts <= 0:
            bad.append(e)
        elif e.ingest_ts - e.ts > LATE_LIMIT_SECONDS:
            bad.append(e)
        else:
            good.append(e)
    return good, bad


def deduplicate(events: list[Event]) -> list[Event]:
    seen: dict[str, Event] = {}
    for e in sorted(events, key=lambda x: x.ingest_ts):
        seen.setdefault(e.event_id, e)  # first delivery wins, rest dropped
    return sorted(seen.values(), key=lambda x: (x.user_id, x.ts))


def sessionise(events: list[Event]) -> dict[str, list[list[Event]]]:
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
    return hashlib.sha256(f"{user}:{first_ts}".encode()).hexdigest()[:12]


def aggregate(sessions: dict[str, list[list[Event]]]) -> list[dict]:
    rows = []
    for user, groups in sorted(sessions.items()):
        for g in groups:
            rows.append({
                "user_id": user,
                "session_id": session_id(user, g[0].ts),
                "events": len(g),
                "duration_s": g[-1].ts - g[0].ts,
                "converted": any(e.event_type == "purchase" for e in g),
            })
    return rows


def main() -> None:
    events = make_events()
    good, bad = validate(events)
    clean = deduplicate(good)
    sessions = sessionise(clean)
    rows = aggregate(sessions)
    print(json.dumps({"quarantined": len(bad), "clean_events": len(clean),
                      "sessions": rows}, indent=2))
    assert len(bad) == 2, "one invalid and one late event must be quarantined"
    assert len(clean) == 6, "duplicate e2 must collapse to one event"
    assert len(rows) == 3, "u1 has two sessions, u2 has one"
    assert rows[0]["events"] == 3 and rows[0]["converted"] is False
    assert rows[1]["converted"] is True, "purchase session must convert"
    print("all checks passed")


if __name__ == "__main__":
    main()
