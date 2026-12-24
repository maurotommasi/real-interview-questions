#!/usr/bin/env python3
"""Netflix homepage personalisation: candidate generation, ranking, row assembly.

Pure Python standard library. Run: python3 homepage_ranking.py
"""
import math
from collections import defaultdict

# ---------- Data ----------
# title: id, name, genres, popularity 0..1, quality 0..1, year, country, minutes
TITLES = [
    ("t01", "Harbour Lights", ("drama",), 0.82, 0.91, 2023, "US", 118),
    ("t02", "Night Circuit", ("thriller", "crime"), 0.78, 0.84, 2024, "GB", 104),
    ("t03", "The Last Orchard", ("drama", "romance"), 0.41, 0.93, 2022, "IT", 126),
    ("t04", "Zero Gravity Chef", ("comedy", "family"), 0.66, 0.78, 2024, "US", 96),
    ("t05", "Signal Lost", ("sci-fi", "thriller"), 0.74, 0.86, 2023, "KR", 112),
    ("t06", "Paper Boats", ("family", "drama"), 0.35, 0.88, 2021, "JP", 98),
    ("t07", "Iron Harvest", ("action",), 0.88, 0.72, 2024, "US", 131),
    ("t08", "Quiet Rooms", ("horror", "thriller"), 0.58, 0.81, 2023, "ES", 101),
    ("t09", "The Cartographer", ("adventure", "drama"), 0.52, 0.90, 2022, "FR", 139),
    ("t10", "Laugh Track", ("comedy",), 0.71, 0.69, 2024, "US", 88),
    ("t11", "Deep Current", ("documentary",), 0.44, 0.92, 2023, "GB", 84),
    ("t12", "Ember City", ("sci-fi", "action"), 0.81, 0.83, 2024, "US", 124),
    ("t13", "Winter Post", ("romance", "drama"), 0.39, 0.85, 2020, "DE", 107),
    ("t14", "Code Runner", ("thriller", "sci-fi"), 0.69, 0.79, 2022, "IN", 119),
    ("t15", "Tiny Kingdoms", ("animation", "family"), 0.63, 0.87, 2024, "JP", 92),
    ("t16", "The Verdict", ("crime", "drama"), 0.76, 0.89, 2023, "US", 132),
    ("t17", "Salt and Smoke", ("documentary", "food"), 0.31, 0.84, 2021, "MX", 76),
    ("t18", "Neon Divide", ("action", "sci-fi"), 0.85, 0.74, 2024, "KR", 116),
    ("t19", "Homecoming", ("drama", "family"), 0.48, 0.86, 2022, "BR", 109),
    ("t20", "Static", ("horror",), 0.55, 0.70, 2024, "US", 94),
    ("t21", "Golden Hour", ("romance", "comedy"), 0.60, 0.80, 2023, "FR", 102),
    ("t22", "Borderline", ("crime", "thriller"), 0.73, 0.82, 2021, "ES", 121),
    ("t23", "Field Notes", ("documentary", "nature"), 0.36, 0.91, 2024, "GB", 81),
    ("t24", "Second Serve", ("sport", "drama"), 0.50, 0.83, 2023, "IN", 115),
]
BY_ID = {t[0]: t for t in TITLES}

# member events: (title_id, watched_fraction, rating 1..5 or None, days_ago)
MEMBER = {
    "id": "m-1042", "country": "US", "device": "tv", "tenure_days": 640,
    "events": [("t01", 1.0, 5, 40), ("t16", 1.0, 5, 32), ("t05", 0.9, 4, 21),
               ("t02", 1.0, 4, 14), ("t22", 0.4, 2, 9), ("t10", 0.2, 1, 6),
               ("t11", 1.0, 5, 3), ("t09", 0.7, 4, 2)],
}
NEW_MEMBER = {"id": "m-new", "country": "BR", "device": "mobile", "tenure_days": 0, "events": []}
COUNTRY_TOP = {"BR": ["t19", "t07", "t15"], "US": ["t01", "t07", "t16"]}

def genre_affinity(member):
    aff = defaultdict(float); total = 0.0
    for tid, frac, rating, days in member["events"]:
        w = frac * (rating or 3) / 5.0 * math.exp(-days / 90.0)
        for g in BY_ID[tid][2]:
            aff[g] += w
        total += w
    if total:
        for g in list(aff):
            aff[g] = round(aff[g] / total, 4)
    return dict(aff)

# ---------- Candidate generation ----------
def candidates(member):
    seen = {e[0] for e in member["events"]}
    finished = {e[0] for e in member["events"] if e[1] >= 0.9}
    partial = {e[0] for e in member["events"] if 0.1 <= e[1] < 0.9}
    aff = genre_affinity(member)
    top_genres = sorted(aff, key=aff.get, reverse=True)[:3]
    sources = {}
    sources["continue_watching"] = sorted(partial)
    sources["because_you_watched"] = [t[0] for t in TITLES if t[0] not in finished
        and any(g in top_genres for g in t[2])][:8]
    sources["trending"] = [t[0] for t in sorted(TITLES, key=lambda x: -x[3])[:8]]
    sources["new_releases"] = [t[0] for t in TITLES if t[7 - 3] >= 2024 or t[5] >= 2024][:8]
    # fix new releases by year field index 5
    sources["new_releases"] = [t[0] for t in TITLES if t[5] >= 2024][:8]
    sources["top_picks"] = [t[0] for t in sorted(TITLES, key=lambda x: -(x[3] * 0.4 + x[4] * 0.6))[:8]]
    sources["hidden_gems"] = [t[0] for t in TITLES if t[4] >= 0.87 and t[3] < 0.55]
    pool = {}
    for src, ids in sources.items():
        for tid in ids:
            pool.setdefault(tid, []).append(src)
    return sources, pool

# ---------- Feature store with point-in-time correctness ----------
# feature snapshots: (title_id, valid_from_day, popularity_at_that_time)
SNAPSHOTS = [("t01", 0, 0.70), ("t01", 30, 0.82), ("t05", 0, 0.60), ("t05", 30, 0.74),
             ("t16", 0, 0.66), ("t16", 30, 0.76)]
def feature_at(title_id, as_of_day):
    vals = [(d, v) for tid, d, v in SNAPSHOTS if tid == title_id and d <= as_of_day]
    if not vals:
        return None
    return max(vals)[1]
def leakage_check(event_day, feature_day):
    """True means safe: feature was known at or before the event."""
    return feature_day <= event_day

# ---------- Ranking ----------
def watch_score(member, tid, as_of_day=30):
    t = BY_ID[tid]
    aff = genre_affinity(member)
    genre_match = sum(aff.get(g, 0.0) for g in t[2])
    pop = feature_at(tid, as_of_day)
    if pop is None:
        pop = t[3]
    score = 0.55 * genre_match * 2 + 0.25 * t[4] + 0.20 * pop
    return round(min(score, 1.0), 4)

def rank_candidates(member, pool):
    scored = [(tid, watch_score(member, tid), srcs) for tid, srcs in pool.items()]
    return sorted(scored, key=lambda x: -x[1])

# ---------- Multi-objective row assembly ----------
def multi_objective(ranked, member, rows=4, per_row=4):
    seen_genres = set(); used = set(); watched = {e[0] for e in member["events"]}
    result = []
    remaining = list(ranked)
    for _ in range(rows):
        row = []
        while len(row) < per_row and remaining:
            best, best_val = None, -1
            for tid, watch, srcs in remaining:
                t = BY_ID[tid]
                diversity = len(set(t[2]) - seen_genres) / max(1, len(t[2]))
                novelty = 1.0 - t[3]
                coverage = 1.0 if t[0] not in used else 0.0
                value = 0.55 * watch + 0.15 * diversity + 0.15 * novelty + 0.15 * coverage
                if tid in watched:
                    value -= 0.05
                if value > best_val:
                    best_val, best = value, (tid, watch, srcs)
            row.append((best[0], round(best_val, 4)))
            used.add(best[0])
            seen_genres.update(BY_ID[best[0]][2])
            remaining = [r for r in remaining if r[0] != best[0]]
        result.append(row)
    return result

# ---------- Bias correction (IPS) ----------
PROPENSITY = {1: 1.0, 2: 0.62, 3: 0.41, 4: 0.28, 5: 0.19}
LOGGED = [(1, 1), (1, 1), (2, 1), (2, 0), (3, 1), (3, 0), (4, 0), (5, 1), (5, 0), (1, 1)]
def ips_estimate(logged):
    return round(sum(click / PROPENSITY[pos] for pos, click in logged) / len(logged), 4)
def naive_estimate(logged):
    return round(sum(c for _, c in logged) / len(logged), 4)

# ---------- Cold start ----------
def cold_start_member(member):
    if member["events"]:
        return "personalised: use viewing history"
    tops = COUNTRY_TOP.get(member["country"], COUNTRY_TOP["US"])
    return f"new member: country top picks {tops} plus onboarding genre picks and popular quality titles"
def cold_start_title(tid):
    t = BY_ID[tid]
    if any(e[0] == tid for e in MEMBER["events"]):
        return "has viewing history"
    return f"new title: use content features (genres {t[2]}, quality {t[4]}) and small exploration share"
def taste_shift(member):
    recent = [e for e in member["events"] if e[3] <= 7]
    recent_genres = sorted({g for tid, *_ in [(e[0],) for e in recent] for g in BY_ID[tid][2]})
    return recent_genres

# ---------- Artwork bandit (UCB) ----------
ART = {  # variant: (shows, starts)
    "close-up faces": (1000, 210), "wide landscape": (800, 152),
    "action still": (600, 138), "minimal graphic": (400, 68),
}
def ucb(variant, total):
    shows, starts = ART[variant]
    rate = starts / shows
    return round(rate + math.sqrt(2 * math.log(total) / shows), 4)
def pick_artwork():
    total = sum(v[0] for v in ART.values())
    scores = {k: ucb(k, total) for k in ART}
    return max(scores, key=scores.get), scores

# ---------- Serving ----------
def serving_plan(member):
    precomputed = 85  # percent of members served fully from precompute
    live_ms, pre_ms, budget_ms = 38, 6, 120
    mode = "precompute plus live rescoring of top 40" if member["tenure_days"] > 0 else "popularity fallback plus live onboarding"
    return precomputed, live_ms, pre_ms, budget_ms, mode

# ---------- Offline metrics ----------
def ndcg(ranked_ids, relevant, k=5):
    dcg = sum((1 if tid in relevant else 0) / math.log2(i + 2) for i, tid in enumerate(ranked_ids[:k]))
    ideal = sorted([1] * min(len(relevant), k), reverse=True)
    idcg = sum(v / math.log2(i + 2) for i, v in enumerate(ideal))
    return round(dcg / idcg, 4) if idcg else 0.0

def interleaving(a_ids, b_ids):
    out, ia, ib = [], 0, 0
    while len(out) < 6 and (ia < len(a_ids) or ib < len(b_ids)):
        if ia < len(a_ids) and a_ids[ia] not in out:
            out.append(a_ids[ia]); ia += 1
        if len(out) < 6 and ib < len(b_ids) and b_ids[ib] not in out:
            out.append(b_ids[ib]); ib += 1
    return out

def ab_guardrails(control_rate, treatment_rate, error_delta, latency_delta_ms):
    return {
        "valued_viewing_change_pct": round((treatment_rate - control_rate) / control_rate * 100, 2),
        "error_ok": error_delta <= 0.1, "latency_ok": latency_delta_ms <= 10,
        "ship": (treatment_rate > control_rate) and error_delta <= 0.1 and latency_delta_ms <= 10,
    }

def main():
    print("Netflix homepage personalisation demo")
    print("Member:", MEMBER["id"], "events:", len(MEMBER["events"]))
    aff = genre_affinity(MEMBER)
    print("Genre affinity:", dict(sorted(aff.items(), key=lambda x: -x[1])))
    sources, pool = candidates(MEMBER)
    for name, ids in sources.items():
        print(f"Source {name}: {len(ids)} titles {ids}")
    print("Candidate pool size:", len(pool))
    ranked = rank_candidates(MEMBER, pool)
    print("Top 5 ranked:", [(tid, s) for tid, s, _ in ranked[:5]])
    rows = multi_objective(ranked, MEMBER)
    for i, row in enumerate(rows, 1):
        print(f"Row {i}: {row}")
    flat = [tid for row in rows for tid, _ in row]
    print("Homepage titles:", len(flat), "unique:", len(set(flat)))
    genres_home = sorted({g for tid in flat for g in BY_ID[tid][2]})
    print("Genres on homepage:", len(genres_home), genres_home)
    print("Feature t01 at day 10:", feature_at("t01", 10), "at day 30:", feature_at("t01", 30))
    print("Leakage check feature day 30 for event day 10 safe:", leakage_check(10, 30))
    print("Naive click rate:", naive_estimate(LOGGED), "IPS corrected:", ips_estimate(LOGGED))
    print("Cold start member:", cold_start_member(NEW_MEMBER))
    print("Cold start title t03:", cold_start_title("t03"))
    print("Recent taste genres (7 days):", taste_shift(MEMBER))
    best_art, art_scores = pick_artwork()
    print("Artwork UCB scores:", art_scores)
    print("Artwork pick:", best_art)
    pre, live_ms, pre_ms, budget, mode = serving_plan(MEMBER)
    print(f"Serving: {pre} percent precomputed, live rescoring {live_ms} ms, precomputed read {pre_ms} ms, budget {budget} ms, mode: {mode}")
    relevant = {"t01", "t16", "t05", "t11", "t09"}
    print("NDCG@5 of ranked list:", ndcg([t for t, _, _ in ranked], relevant, 5))
    print("Interleaved A/B list:", interleaving([t for t, _, _ in ranked[:4]], ["t07", "t12", "t18", "t15"]))
    print("A/B guardrails:", ab_guardrails(0.420, 0.441, 0.05, 6))
    # Tests
    assert len(pool) >= 15
    assert rows and len(rows[0]) == 4
    assert len(set(flat)) == len(flat)
    assert feature_at("t01", 10) == 0.70 and feature_at("t01", 30) == 0.82
    assert leakage_check(10, 30) is False and leakage_check(40, 30) is True
    assert ips_estimate(LOGGED) != naive_estimate(LOGGED)
    assert best_art in ART
    assert live_ms + pre_ms <= budget
    assert ab_guardrails(0.420, 0.441, 0.05, 6)["ship"] is True
    assert ab_guardrails(0.420, 0.410, 0.05, 6)["ship"] is False
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()
