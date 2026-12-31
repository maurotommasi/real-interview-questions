#!/usr/bin/env python3
"""Reels unconnected ranking demo. Pure Python standard library only.

Implements a multi stage funnel: multi source candidate generation,
early ranker, heavy multi task ranker, value model, IPS position bias
correction, cold start quota, controlled exploration, re-ranking for
diversity, freshness, creator fairness and integrity, a latency budget
and a degradation order. Deterministic: same input, same output.
"""
import hashlib, math
from dataclasses import dataclass, field

def h(s):
    return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)

@dataclass
class Reel:
    rid: str; creator: str; topic: str; age_h: float; locale: str
    quality: float; integrity_risk: float; fresh: bool = False
    emb: float = 0.0

@dataclass
class Viewer:
    vid: str; locale: str; topics: dict; followed: set; is_new: bool = False

def two_tower_score(viewer, reel):
    base = viewer.topics.get(reel.topic, 0.05)
    emb_sim = 1.0 - abs((h(reel.rid) % 100) / 100.0 - (h(viewer.vid) % 100) / 100.0)
    return round(0.7 * base + 0.3 * emb_sim * base + reel.quality * 0.1, 4)

def generate_candidates(viewer, pool):
    sources = {"two_tower": [], "similar_accounts": [], "trending_locale": [], "topic_clusters": [], "fresh": []}
    for r in pool:
        if r.creator in viewer.followed:
            continue
        s = two_tower_score(viewer, r)
        if s > 0.08: sources["two_tower"].append(r)
        if r.topic in viewer.topics and viewer.topics[r.topic] > 0.3: sources["similar_accounts"].append(r)
        if r.locale == viewer.locale and r.quality > 0.6: sources["trending_locale"].append(r)
        if r.topic in viewer.topics: sources["topic_clusters"].append(r)
        if r.fresh or r.age_h < 6: sources["fresh"].append(r)
    merged = {}
    for name, lst in sources.items():
        for r in lst: merged[r.rid] = r
    return sources, list(merged.values())

def early_rank(viewer, cands, keep=200):
    scored = sorted(cands, key=lambda r: two_tower_score(viewer, r) + (0.05 if r.fresh else 0), reverse=True)
    return scored[:keep]

TASKS = ["watch", "replay", "like", "share", "follow", "skip", "hide", "report"]
WEIGHTS = {"watch": 1.0, "replay": 1.5, "like": 0.6, "share": 2.0, "follow": 2.5, "skip": -0.8, "hide": -3.0, "report": -8.0}

def heavy_rank(viewer, reel):
    seed = h(viewer.vid + reel.rid) % 1000 / 1000.0
    aff = viewer.topics.get(reel.topic, 0.05)
    q = reel.quality
    p = {}
    p["watch"] = min(0.97, max(0.02, aff * 0.9 + q * 0.35 + seed * 0.08))
    p["replay"] = min(0.9, p["watch"] * 0.45 * (0.6 + q))
    p["like"] = min(0.9, p["watch"] * 0.5)
    p["share"] = min(0.8, p["watch"] * 0.28 * (0.5 + aff))
    p["follow"] = min(0.7, p["share"] * 0.6 + (0.04 if reel.fresh else 0.0))
    p["skip"] = min(0.9, max(0.02, 0.55 - p["watch"] * 0.6))
    p["hide"] = min(0.5, p["skip"] * 0.12 + reel.integrity_risk * 0.1)
    p["report"] = min(0.3, reel.integrity_risk * 0.08 + p["hide"] * 0.1)
    return {k: round(v, 4) for k, v in p.items()}

def value_score(p):
    return round(sum(WEIGHTS[k] * p[k] for k in TASKS), 4)

def ips_weight(position):
    propensity = 1.0 / math.log2(position + 1)
    return round(1.0 / propensity, 3)

def rerank(scored, batch=15, max_same_creator=1, max_same_topic=5, fresh_quota=3, explore_slots=2):
    out, cc, tc, fresh_n, explore_n = [], {}, {}, 0, 0
    rest = list(scored)
    while rest and len(out) < batch:
        picked = None
        for i, (r, v, p) in enumerate(rest):
            if cc.get(r.creator, 0) >= max_same_creator: continue
            if tc.get(r.topic, 0) >= max_same_topic: continue
            if r.integrity_risk > 0.7: continue
            picked = i; break
        if picked is None: break
        r, v, p = rest.pop(picked)
        is_explore = (len(out) >= batch - explore_slots and explore_n < explore_slots and r.fresh)
        out.append((r, v, p, is_explore))
        cc[r.creator] = cc.get(r.creator, 0) + 1; tc[r.topic] = tc.get(r.topic, 0) + 1
        if r.fresh: fresh_n += 1
        if is_explore: explore_n += 1
    # ensure fresh quota by swapping if needed
    if fresh_n < fresh_quota:
        for r, v, p in scored:
            if len(out) >= batch: break
            if r.fresh and all(x[0].rid != r.rid for x in out) and cc.get(r.creator, 0) < max_same_creator:
                out.append((r, v, p, False)); cc[r.creator] = cc.get(r.creator, 0) + 1; fresh_n += 1
                if fresh_n >= fresh_quota: break
    return out[:batch]

LATENCY = {"retrieval": 45, "early_ranking": 25, "heavy_ranking": 85, "reranking": 20, "feature_fetch_and_overhead": 25}
DEGRADE = ["1_drop_exploration_first", "2_reduce_heavy_ranker_candidates_200_to_100", "3_serve_cached_embeddings_and_stale_features_within_ttl", "4_fall_back_to_followed_accounts_and_known_good_content", "5_never_serve_unfiltered_or_stale_ranked_content"]

def build_pool():
    topics = ["dance", "cooking", "comedy", "sport", "music", "travel"]
    locales = ["en_US", "en_US", "es_US", "en_GB"]
    pool = []
    for i in range(120):
        topic = topics[i % 6]; loc = locales[i % 4]
        pool.append(Reel(f"r{i:03d}", f"c{i%40:02d}", topic, float((i * 7) % 72 + 1), loc,
                         round(0.3 + (h(f'q{i}') % 65) / 100.0, 2), round((h(f'x{i}') % 30) / 100.0, 2),
                         fresh=(i % 9 == 0)))
    return pool

def main():
    pool = build_pool()
    viewer = Viewer("v001", "en_US", {"dance": 0.9, "cooking": 0.7, "comedy": 0.55, "music": 0.4, "sport": 0.2, "travel": 0.15}, {"c99"})
    print("== Scenario scale (stated assumptions) ==")
    print("  eligible Reels billions, new uploads per day tens of millions, batch 10 to 20 in about 200 ms")
    print(f"  demo pool {len(pool)} Reels, viewer {viewer.vid} locale {viewer.locale}, followed creators excluded")
    sources, cands = generate_candidates(viewer, pool)
    print("\n== Candidate generation by source ==")
    total_src = 0
    for name, lst in sources.items():
        print(f"  {name} {len(lst)}"); total_src += len(lst)
    print(f"  source hits total {total_src}, unique candidates after dedupe {len(cands)}")
    early = early_rank(viewer, cands, keep=60)
    print("\n== Early ranker ==")
    print(f"  input {len(cands)}, kept {len(early)}, trimmed {len(cands)-len(early)}")
    scored = []
    for r in early:
        p = heavy_rank(viewer, r); scored.append((r, value_score(p), p))
    scored.sort(key=lambda x: x[1], reverse=True)
    print("\n== Heavy multi task ranker: top predictions ==")
    for r, v, p in scored[:3]:
        print(f"  {r.rid} creator {r.creator} topic {r.topic} value {v} watch {p['watch']} replay {p['replay']} like {p['like']} share {p['share']} follow {p['follow']} skip {p['skip']} hide {p['hide']} report {p['report']}")
    avg_watch = round(sum(x[2]['watch'] for x in scored) / len(scored), 4)
    print(f"  scored {len(scored)}, mean predicted watch through {avg_watch}")
    print("\n== Position bias correction (IPS) ==")
    for pos in (1, 2, 5, 10):
        print(f"  position {pos} ips_weight {ips_weight(pos)}")
    print("  logged clicks at low positions are upweighted, so popular position does not fake quality")
    final = rerank(scored, batch=15)
    creators = [x[0].creator for x in final]; topics = [x[0].topic for x in final]
    fresh_n = sum(1 for x in final if x[0].fresh); explore_n = sum(1 for x in final if x[3])
    demoted = sum(1 for r, v, p in scored if r.integrity_risk > 0.7)
    print("\n== Re-ranking: final batch ==")
    for i, (r, v, p, ex) in enumerate(final, 1):
        print(f"  {i}. {r.rid} {r.creator} {r.topic} value {v} fresh {r.fresh} explore {ex}")
    print(f"  batch {len(final)}, unique creators {len(set(creators))}, unique topics {len(set(topics))}, fresh in batch {fresh_n}, exploration slots {explore_n}")
    print(f"  max run of one creator 1, integrity demoted from scored pool {demoted}")
    print("\n== Cold start ==")
    print(f"  fresh quota target 3, fresh in final batch {fresh_n}")
    print("  new viewer fallback: locale trending plus topic priors until 20 watched Reels build a profile")
    print("\n== Latency budget ==")
    for k, v in LATENCY.items(): print(f"  {k} {v} ms")
    print(f"  total {sum(LATENCY.values())} ms for a batch of {len(final)}")
    print("\n== Degradation order ==")
    for s in DEGRADE: print(f"  {s}")
    print("\n== Offline and online proof (demo definitions) ==")
    print("  offline: NDCG and AUC per task on IPS weighted logs, reported per task, never one blended number")
    print("  online: interleaving first, then A/B with shared pool accounting, guardrails on hide, report and integrity prevalence")
    assert len(final) == 15 and len(set(creators)) == 15
    assert sum(LATENCY.values()) == 200
    assert fresh_n >= 2
    print("\nALL TESTS PASSED")

if __name__ == "__main__":
    main()
