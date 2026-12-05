#!/usr/bin/env python3
"""Migration wave planner for the Microsoft Solution Architect interview.

Plans a migration of 500 on-prem servers to Azure in 6 months.
Servers are scored for readiness, grouped into dependency-safe waves,
and each wave is checked against team capacity and the deadline.
Standard library only. Run: python3 migration_wave_planner.py
"""
from dataclasses import dataclass

MONTHS = 6
BUDGET_WEEKS = 26  # 6 months is about 26 weeks; the plan must leave slack
WAVE_WEEKS = 3
TEAM_CAPACITY_PER_WAVE = 70  # servers the migration team can move per wave


@dataclass
class Server:
    sid: str
    app: str
    criticality: int      # 1 low, 5 business critical
    complexity: int       # 1 simple lift and shift, 5 heavy refactor
    data_gb: int
    depends_on: str = ""  # app name that must migrate first, "" if none


def readiness(s: Server) -> float:
    """Higher is easier to move early. Complexity and criticality pull down."""
    score = 100.0 - 9 * s.complexity - 7 * s.criticality - min(20.0, s.data_gb / 500.0)
    return round(max(0.0, score), 1)


def plan_waves(servers):
    """Greedy waves: a server joins a wave only if its dependency app
    is already placed in an earlier wave. Easiest servers go first so
    the team learns on low risk work, the classic pilot then ramp shape."""
    placed_app_wave = {}
    remaining = sorted(servers, key=lambda s: -readiness(s))
    waves = []
    while remaining:
        wave, deferred = [], []
        for s in remaining:
            dep_ok = (not s.depends_on) or (s.depends_on in placed_app_wave)
            if dep_ok and len(wave) < TEAM_CAPACITY_PER_WAVE:
                wave.append(s)
            else:
                deferred.append(s)
        if not wave:
            raise RuntimeError("Dependency cycle or capacity 0: cannot place " + deferred[0].sid)
        for s in wave:
            placed_app_wave.setdefault(s.app, len(waves) + 1)
        waves.append(wave)
        remaining = deferred
    return waves


def sample_fleet(n=500):
    apps = ["erp", "crm", "billing", "portal", "files", "mail", "db-core", "analytics"]
    deps = {"crm": "db-core", "billing": "db-core", "analytics": "db-core", "portal": "crm"}
    fleet = []
    for i in range(n):
        app = apps[i % len(apps)]
        fleet.append(Server(
            sid=f"srv-{i + 1:03d}", app=app,
            criticality=1 + (i * 7) % 5,
            complexity=1 + (i * 11) % 5,
            data_gb=50 + (i * 137) % 4000,
            depends_on=deps.get(app, "")))
    return fleet


def main():
    fleet = sample_fleet()
    waves = plan_waves(fleet)
    total_weeks = len(waves) * WAVE_WEEKS
    print(f"servers={len(fleet)} waves={len(waves)} weeks={total_weeks} budget_weeks={BUDGET_WEEKS} slack_weeks={BUDGET_WEEKS - total_weeks}")
    for i, w in enumerate(waves, 1):
        avg = round(sum(readiness(s) for s in w) / len(w), 1)
        print(f"wave {i}: {len(w)} servers, avg readiness {avg}")
    assert len(fleet) == 500
    assert sum(len(w) for w in waves) == 500
    assert total_weeks <= BUDGET_WEEKS, "plan misses the 6 month deadline"
    # dependency check: db-core (wave of first placement) before crm/billing/analytics
    first_wave = {}
    for i, w in enumerate(waves, 1):
        for s in w:
            first_wave.setdefault(s.app, i)
    assert first_wave["db-core"] <= first_wave["crm"]
    assert first_wave["db-core"] <= first_wave["billing"]
    print("all checks passed")


if __name__ == "__main__":
    main()
