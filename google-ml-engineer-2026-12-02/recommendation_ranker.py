"""Two stage recommendation ranker for a video platform.

Candidate generation narrows a catalogue to a few hundred items per user,
then a ranking model scores them on predicted watch time, satisfaction and
diversity. Standard library only.

Run: python3 recommendation_ranker.py
"""
import math
from dataclasses import dataclass

@dataclass
class Video:
    vid: str
    topics: tuple
    quality: float      # 0..1 editorial / model quality score
    freshness: float    # 0..1, 1 is brand new
    avg_watch: float    # average watch ratio in historical data, 0..1

@dataclass
class User:
    uid: str
    interests: dict     # topic -> affinity 0..1
    seen: frozenset

CATALOGUE = [
    Video("v01", ("ml", "coding"), 0.92, 0.9, 0.71),
    Video("v02", ("ml",), 0.88, 0.6, 0.66),
    Video("v03", ("cooking",), 0.81, 0.8, 0.58),
    Video("v04", ("coding",), 0.77, 0.4, 0.52),
    Video("v05", ("ml", "data"), 0.95, 0.3, 0.74),
    Video("v06", ("sport",), 0.69, 0.95, 0.44),
    Video("v07", ("data",), 0.84, 0.5, 0.61),
    Video("v08", ("coding", "ml"), 0.90, 0.7, 0.69),
    Video("v09", ("travel",), 0.73, 0.85, 0.49),
    Video("v10", ("ml",), 0.65, 1.0, 0.41),
    Video("v11", ("data", "coding"), 0.86, 0.2, 0.63),
    Video("v12", ("cooking",), 0.58, 0.6, 0.38),
]

USERS = [
    User("u-ml", {"ml": 0.95, "coding": 0.8, "data": 0.7}, frozenset({"v02"})),
    User("u-new", {}, frozenset()),  # cold start user
]

def affinity(user, video):
    if not user.interests:
        return 0.5  # cold start: neutral prior, quality and freshness decide
    vals = [user.interests.get(t, 0.0) for t in video.topics]
    return max(vals) if vals else 0.0

def candidates(user, catalogue, limit=5):
    pool = [v for v in catalogue if v.vid not in user.seen]
    pool.sort(key=lambda v: affinity(user, v) * 0.7 + v.freshness * 0.3, reverse=True)
    return pool[:limit]

def rank_score(user, video):
    """Predicted value: watch time first, then quality, with a freshness nudge."""
    return (0.55 * affinity(user, video) * video.avg_watch
            + 0.30 * video.quality * video.avg_watch
            + 0.15 * video.freshness * video.quality)

def recommend(user, catalogue, top_n=3):
    cands = candidates(user, catalogue)
    scored = sorted(((rank_score(user, v), v) for v in cands), key=lambda x: -x[0])
    # Diversity pass: do not return three videos with identical topic sets.
    out, used = [], set()
    for score, v in scored:
        key = tuple(sorted(v.topics))
        if key in used and len(out) < top_n - 1:
            continue
        out.append((v.vid, round(score, 4)))
        used.add(key)
        if len(out) == top_n:
            break
    return out

def main():
    for user in USERS:
        recs = recommend(user, CATALOGUE)
        print(user.uid, recs)
        assert len(recs) == 3
        assert all(vid != "v02" for vid, _ in recs) or user.uid != "u-ml"
    ml_recs = recommend(USERS[0], CATALOGUE)
    assert ml_recs[0][0] in ("v01", "v08", "v05"), ml_recs
    print("All checks passed.")

if __name__ == "__main__":
    main()
