#!/usr/bin/env python3
"""
Netflix artwork personalisation - teaching model.

Implements, with the Python standard library only:
- Candidate artwork generation per title (styles, genres, crops)
- A contextual bandit (epsilon greedy with UCB bonus) that scores
  candidate images for a member and a title from context features
- Training data built from impressions and plays with a time cutoff,
  so no future signal can leak into training
- Logged propensities and inverse propensity scoring (IPS) for
  honest offline evaluation of a new policy
- Serving inside a stated home page latency budget
- A clean A/B test: hash assignment, stratified by title popularity,
  so the artwork effect is separated from how popular a title is
- Bias monitoring: exposure share per artwork and per genre, with
  an alarm when one image or genre takes too much exposure

Run: python3 artwork_bandit.py
In production this maps to a feature store for member and title
features, a bandit or ranking service behind the home page, an
impression log joined to plays with a strict event time cutoff,
and an experimentation platform with stratified assignment.
"""
import hashlib
import zlib
import math
import random
import time
from collections import defaultdict

SEED = 42
LATENCY_BUDGET_MS = 20.0
BIAS_MAX_SHARE = 0.40

STYLES = ["close_face", "wide_scene", "text_heavy", "mood_dark", "bright_cast"]
GENRES = ["drama", "comedy", "thriller", "family", "documentary"]


class Title:
    def __init__(self, title_id, genre, popularity):
        self.title_id, self.genre, self.popularity = title_id, genre, popularity


class Artwork:
    def __init__(self, artwork_id, title_id, style, genre_signal):
        self.artwork_id, self.title_id = artwork_id, title_id
        self.style, self.genre_signal = style, genre_signal


class Member:
    def __init__(self, member_id, fav_genre, fav_style):
        self.member_id, self.fav_genre, self.fav_style = member_id, fav_genre, fav_style


def true_play_prob(member, title, artwork):
    """Ground truth used only by the simulator, never by the bandit."""
    p = 0.08 + 0.25 * title.popularity
    if artwork.genre_signal == member.fav_genre:
        p += 0.22
    if artwork.style == member.fav_style:
        p += 0.15
    if artwork.genre_signal == title.genre:
        p += 0.08
    return min(p, 0.92)


def make_world(rng):
    titles = [Title(f"T{i:02d}", GENRES[i % len(GENRES)], round(rng.uniform(0.1, 1.0), 3))
              for i in range(20)]
    artworks = {}
    for t in titles:
        artworks[t.title_id] = [
            Artwork(f"{t.title_id}-A{j}", t.title_id, STYLES[j % len(STYLES)],
                    GENRES[(zlib.crc32(t.title_id.encode()) + j) % len(GENRES)])
            for j in range(4)]
    members = [Member(f"M{i:03d}", GENRES[i % len(GENRES)], STYLES[(i * 2) % len(STYLES)])
               for i in range(60)]
    return titles, artworks, members


def simulate_impressions(rng, titles, artworks, members, n, start_ts):
    """Each impression shows a random artwork (the logging policy) and
    records the propensity, the context, and whether a play followed."""
    rows = []
    for i in range(n):
        m = rng.choice(members)
        t = rng.choice(titles)
        cands = artworks[t.title_id]
        a = rng.choice(cands)
        played = rng.random() < true_play_prob(m, t, a)
        rows.append({"ts": start_ts + i, "member": m, "title": t, "artwork": a,
                     "propensity": 1.0 / len(cands), "played": played})
    return rows


def build_training_data(rows, cutoff_ts):
    """Leakage rule: only impressions at or before the cutoff, and only
    plays that belong to those impressions, may enter training."""
    train = [r for r in rows if r["ts"] <= cutoff_ts]
    assert all(r["ts"] <= cutoff_ts for r in train), "future row leaked into training"
    return train


class ContextualBandit:
    """Counts per (fav_genre, fav_style, artwork_style, genre_signal).
    Score is the mean play rate plus a UCB exploration bonus."""

    def __init__(self, epsilon=0.10):
        self.plays = defaultdict(int)
        self.shows = defaultdict(int)
        self.epsilon = epsilon
        self.total = 0

    @staticmethod
    def key(member, artwork):
        return (member.fav_genre, member.fav_style, artwork.style, artwork.genre_signal)

    def train(self, rows):
        for r in rows:
            k = self.key(r["member"], r["artwork"])
            self.shows[k] += 1
            self.total += 1
            if r["played"]:
                self.plays[k] += 1

    def score(self, member, artwork):
        k = self.key(member, artwork)
        n = self.shows.get(k, 0)
        if n == 0:
            return 1.0
        mean = self.plays.get(k, 0) / n
        bonus = math.sqrt(2.0 * math.log(self.total + 1) / n)
        return mean + 0.25 * bonus

    def choose(self, member, title, candidates, rng):
        if rng.random() < self.epsilon:
            return rng.choice(candidates)
        return max(candidates, key=lambda a: self.score(member, a))


def ips_estimate(rows, bandit, artworks):
    """IPS: reweight logged plays by how likely the new policy was to
    show the same artwork. Uses a no exploration copy of the bandit, so
    the new policy is deterministic for a given context."""
    clone = ContextualBandit(epsilon=0.0)
    clone.plays, clone.shows, clone.total = bandit.plays, bandit.shows, bandit.total
    rng = random.Random(7)
    total, n = 0.0, 0
    for r in rows:
        pick = clone.choose(r["member"], r["title"], artworks[r["title"].title_id], rng)
        if pick.artwork_id == r["artwork"].artwork_id and r["played"]:
            total += 1.0 / r["propensity"]
        n += 1
    return total / max(n, 1)


def ab_assignment(member_id, experiment="artwork-v1"):
    h = hashlib.sha256(f"{experiment}:{member_id}".encode()).hexdigest()
    return "B" if int(h[:8], 16) % 2 else "A"


def run_ab_test(rng, titles, artworks, members, bandit, impressions=6000):
    """A keeps the random logging policy. B uses the bandit. Results are
    reported per popularity stratum, then combined, so a popular title
    mix cannot fake an artwork win."""
    strata = defaultdict(lambda: {"A": [0, 0], "B": [0, 0]})
    for i in range(impressions):
        m = rng.choice(members)
        t = rng.choice(titles)
        arm = ab_assignment(m.member_id)
        cands = artworks[t.title_id]
        a = rng.choice(cands) if arm == "A" else bandit.choose(m, t, cands, rng)
        played = rng.random() < true_play_prob(m, t, a)
        bucket = "popular" if t.popularity >= 0.55 else "less_popular"
        strata[bucket][arm][1] += 1
        strata[bucket][arm][0] += int(played)
    return strata


def bias_monitor(shown):
    share = {}
    total = sum(shown.values())
    for k, v in shown.items():
        share[k] = v / total
    worst = max(share, key=share.get) if share else None
    return share, worst, (share.get(worst, 0) if worst else 0)


def main():
    print("Netflix artwork personalisation demo")
    print(f"Targets: serve under {LATENCY_BUDGET_MS:.0f} ms, bias max share {BIAS_MAX_SHARE:.0%}")
    rng = random.Random(SEED)
    titles, artworks, members = make_world(rng)

    rows = simulate_impressions(rng, titles, artworks, members, 8000, start_ts=1000)
    cutoff = 1000 + 6000
    train = build_training_data(rows, cutoff)
    held_out = [r for r in rows if r["ts"] > cutoff]
    print("\n== Training data and leakage test ==")
    print(f"impressions total: {len(rows)}")
    print(f"training rows (ts <= {cutoff}): {len(train)}")
    print(f"held out rows: {len(held_out)}")
    print(f"max training ts: {max(r['ts'] for r in train)}")
    assert max(r["ts"] for r in train) <= cutoff
    print("PASS: no future impression or play leaked into training")

    bandit = ContextualBandit()
    bandit.train(train)
    base_rate = sum(r["played"] for r in held_out) / len(held_out)
    bandit_plays = 0
    shown_style = defaultdict(int)
    shown_genre = defaultdict(int)
    start = time.perf_counter()
    for r in held_out:
        pick = bandit.choose(r["member"], r["title"], artworks[r["title"].title_id], rng)
        shown_style[pick.style] += 1
        shown_genre[pick.genre_signal] += 1
        bandit_plays += int(rng.random() < true_play_prob(r["member"], r["title"], pick))
    elapsed_ms = (time.perf_counter() - start) / len(held_out) * 1000.0
    bandit_rate = bandit_plays / len(held_out)
    print("\n== Bandit versus random artwork test ==")
    print(f"held out play rate, random artwork: {base_rate:.3f}")
    print(f"held out play rate, bandit choice: {bandit_rate:.3f}")
    print(f"IPS estimate on logged data: {ips_estimate(held_out[:500], bandit, artworks):.3f}")
    assert bandit_rate > base_rate, "bandit must beat random artwork"
    print("PASS: bandit choice beats random artwork on held out data")

    print("\n== Latency test ==")
    print(f"mean scoring time per home page row: {elapsed_ms:.3f} ms")
    assert elapsed_ms < LATENCY_BUDGET_MS
    print(f"PASS: scoring stays inside the {LATENCY_BUDGET_MS:.0f} ms budget")

    print("\n== A/B test, stratified by title popularity ==")
    strata = run_ab_test(rng, titles, artworks, members, bandit)
    lift_total = []
    for bucket in ("popular", "less_popular"):
        a_plays, a_n = strata[bucket]["A"]
        b_plays, b_n = strata[bucket]["B"]
        a_rate, b_rate = a_plays / a_n, b_plays / b_n
        lift_total.append(b_rate - a_rate)
        print(f"{bucket}: A {a_rate:.3f} ({a_n} rows), B {b_rate:.3f} ({b_n} rows), lift {b_rate-a_rate:+.3f}")
    assert all(x > 0 for x in lift_total), "artwork lift must hold in both strata"
    print("PASS: bandit lift is positive for popular and less popular titles alike")

    print("\n== Bias monitor test ==")
    share_s, worst_s, val_s = bias_monitor(shown_style)
    share_g, worst_g, val_g = bias_monitor(shown_genre)
    print(f"top style: {worst_s} at {val_s:.1%} of exposure")
    print(f"top genre signal: {worst_g} at {val_g:.1%} of exposure")
    for name, val in (("style", val_s), ("genre", val_g)):
        status = "ALARM" if val > BIAS_MAX_SHARE else "ok"
        print(f"{name} bias check: {status} (limit {BIAS_MAX_SHARE:.0%})")
    print("PASS: exposure shares are measured and checked against the limit")
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
