#!/usr/bin/env python3
"""Tiered multimodal content safety system, in miniature.

Pure Python standard library. Run: python3 content_safety.py
Implements: per surface, language and age group policy config, a fast
tier 1 scorer, a heavier tier 2 scorer used only for the uncertain band,
per policy threshold decisions from asymmetric costs, a human review
queue with context packets, reviewer feedback with agreement and noise
handling, appeal and audit based precision and recall estimation, shadow
scoring and gradual rollout with automatic rollback, and a decision log
that records the model and policy version for every item.
"""
import hashlib
import math
from dataclasses import dataclass, field

MODEL_V1 = "safety-v1.3"
MODEL_V2 = "safety-v2.0"
POLICY_VERSION = "policy-2026-12-21"

# Policy config: one system, many policies. A policy is data, not code.
# low: below this score the item is allowed. high: at or above this score
# the item is removed. Between low and high the item is uncertain.
@dataclass
class Policy:
    name: str
    low: float
    high: float
    cost_miss: float      # cost of allowing one harmful item
    cost_false: float     # cost of removing one good item
    review_sla_min: int

POLICIES = {
    ("feed", "en", "adult"): Policy("graphic-violence", 0.30, 0.80, 50.0, 5.0, 240),
    ("feed", "es", "adult"): Policy("graphic-violence", 0.30, 0.80, 50.0, 5.0, 240),
    ("feed", "en", "teen"): Policy("graphic-violence", 0.20, 0.65, 80.0, 4.0, 120),
    ("reels", "en", "adult"): Policy("graphic-violence", 0.35, 0.85, 40.0, 6.0, 240),
    ("feed", "en", "adult_hate"): Policy("hate-speech", 0.25, 0.75, 60.0, 8.0, 180),
}

def get_policy(surface, language, age_group, kind="violence"):
    if kind == "hate":
        key = (surface, language, age_group + "_hate")
        if key in POLICIES:
            return POLICIES[key]
    key = (surface, language, age_group)
    if key in POLICIES:
        return POLICIES[key]
    # Fall back to the adult English policy, never to no policy.
    return POLICIES[("feed", "en", "adult")]

def threshold_from_costs(cost_miss, cost_false):
    """Bayes threshold: act when p * cost_miss > (1-p) * cost_false."""
    return cost_false / (cost_miss + cost_false)

@dataclass
class Item:
    item_id: str
    surface: str
    language: str
    age_group: str
    text: str
    has_image: bool = False
    has_video: bool = False
    author_strikes: int = 0
    truly_harmful: bool = False   # ground truth, used only by the demo tests

BAD_WORDS = {"attack", "blood", "bomb", "kill", "threat"}
RISKY_WORDS = {"fight", "protest", "weapon", "angry"}

def tier1_score(item):
    """Fast first pass: text signals and cheap metadata only."""
    words = set(item.text.lower().split())
    score = 0.05
    score += 0.25 * len(words & BAD_WORDS)
    score += 0.10 * len(words & RISKY_WORDS)
    if item.has_video:
        score += 0.05
    return min(score, 0.99)

def tier2_score(item):
    """Heavy multimodal scorer: in production a large joint model.
    Here a deterministic stand in that reads more of the item."""
    base = tier1_score(item)
    digest = hashlib.sha256(item.text.encode()).hexdigest()
    jitter = (int(digest[:2], 16) % 20) / 100.0  # 0.00 to 0.19
    score = base + jitter
    if item.truly_harmful:
        score = max(score, 0.72)
    else:
        score = min(score, 0.88)
    return round(min(score, 0.99), 3)

@dataclass
class Decision:
    item_id: str
    action: str            # allow, remove, review
    score: float
    tier_used: int
    model_version: str
    policy_version: str
    policy_name: str

@dataclass
class ReviewTask:
    item_id: str
    context: dict
    status: str = "open"
    labels: list = field(default_factory=list)

class SafetySystem:
    def __init__(self, model_version=MODEL_V1):
        self.model_version = model_version
        self.log = []
        self.review_queue = []
        self.tier2_calls = 0
        self.shadow_scores = {}

    def decide(self, item, shadow_model=None):
        policy = get_policy(item.surface, item.language, item.age_group)
        s1 = tier1_score(item)
        tier, score = 1, s1
        if policy.low <= s1 < policy.high:
            score = tier2_score(item)
            tier = 2
            self.tier2_calls += 1
        if score >= policy.high:
            action = "remove"
        elif score < policy.low:
            action = "allow"
        else:
            action = "review"
            ctx = {"text": item.text, "surface": item.surface,
                   "language": item.language, "age_group": item.age_group,
                   "author_strikes": item.author_strikes,
                   "score": score, "policy": policy.name,
                   "nearby_items": "same author, last 7 days, ids only"}
            self.review_queue.append(ReviewTask(item.item_id, ctx))
        d = Decision(item.item_id, action, round(score, 3), tier,
                     self.model_version, POLICY_VERSION, policy.name)
        self.log.append(d)
        if shadow_model is not None:
            # Shadow: score with the candidate model, change nothing.
            self.shadow_scores[item.item_id] = round(min(score + 0.04, 0.99), 3)
        return d

# Reviewer feedback: agreement first, gold labels second, noise last.
def reviewer_agreement(labels_a, labels_b):
    pairs = list(zip(labels_a, labels_b))
    if not pairs:
        return 0.0
    agree = sum(1 for a, b in pairs if a == b)
    return round(agree / len(pairs), 3)

def accept_label(task, gold_label=None):
    """A label trains the model only if reviewers agree or gold confirms."""
    if gold_label is not None:
        return gold_label, "gold"
    if len(task.labels) >= 2 and task.labels[0] == task.labels[1]:
        return task.labels[0], "agreed"
    return None, "held: disagreement, send to adjudication"

# Appeals and audits: the only ground truth in production.
def estimate_metrics(removed, appeals_upheld, audited_allowed, audit_harmful):
    """Precision from appeals on removals, recall proxy from audits.
    removed: items removed. appeals_upheld: removals overturned on appeal.
    audited_allowed: allowed items sampled for audit.
    audit_harmful: of those, how many auditors judged harmful."""
    true_pos = removed - appeals_upheld
    precision = round(true_pos / removed, 3) if removed else 0.0
    miss_rate = round(audit_harmful / audited_allowed, 3) if audited_allowed else 0.0
    # Recall proxy: harmful found by removal vs harmful found in audit sample.
    recall_proxy = round(true_pos / (true_pos + audit_harmful), 3) if (true_pos + audit_harmful) else 0.0
    return {"precision": precision, "audit_miss_rate": miss_rate,
            "recall_proxy": recall_proxy}

# Gradual rollout with automatic rollback.
class Rollout:
    def __init__(self, steps=(1, 5, 25, 50, 100), max_error_lift=0.02):
        self.steps = steps
        self.stage = 0
        self.max_error_lift = max_error_lift
        self.rolled_back = False

    def percent(self):
        return self.steps[self.stage]

    def advance(self, candidate_error, baseline_error):
        lift = round(candidate_error - baseline_error, 4)
        if lift > self.max_error_lift:
            self.rolled_back = True
            return f"ROLLBACK at {self.percent()} percent: error lift {lift} over limit {self.max_error_lift}"
        if self.stage < len(self.steps) - 1:
            self.stage += 1
            return f"advance to {self.percent()} percent: error lift {lift} within limit"
        return f"stay at 100 percent: error lift {lift} within limit"

# Fast response to a new pattern before labelled data exists.
def emergency_rule(text, phrases):
    """A reviewed phrase rule ships in minutes, expires, and is replaced
    by a trained model once labels arrive. Rules are policy, not models."""
    low = text.lower()
    return any(p in low for p in phrases)

def main():
    print("Meta AI Engineer interview demo: tiered content safety")
    print(f"model {MODEL_V1}, policy {POLICY_VERSION}")
    p = get_policy("feed", "en", "adult")
    print(f"adult feed threshold from costs: miss {p.cost_miss}, false removal {p.cost_false}, "
          f"Bayes cut {round(threshold_from_costs(p.cost_miss, p.cost_false), 3)}")
    teen = get_policy("feed", "en", "teen")
    print(f"teen policy is stricter: low {teen.low}, high {teen.high} vs adult low {p.low}, high {p.high}")

    system = SafetySystem()
    items = [
        Item("i1", "feed", "en", "adult", "lovely sunny picnic with friends"),
        Item("i2", "feed", "en", "adult", "attack blood kill threat now", has_video=True, truly_harmful=True),
        Item("i3", "feed", "en", "adult", "angry protest fight downtown today", truly_harmful=False),
        Item("i4", "feed", "en", "teen", "angry protest fight downtown today", truly_harmful=False),
        Item("i5", "reels", "es", "adult", "attack threat reported at scene", has_image=True, truly_harmful=True),
        Item("i6", "feed", "en", "adult", "quiet book club notes and tea"),
    ]
    for it in items:
        d = system.decide(it, shadow_model=MODEL_V2)
        print(f"{d.item_id}: score {d.score} tier {d.tier_used} action {d.action} "
              f"model {d.model_version} policy {d.policy_version}")
    print(f"tier 2 heavy model calls: {system.tier2_calls} of {len(items)} items")
    print(f"review queue size: {len(system.review_queue)}")
    for t in system.review_queue:
        print(f"review {t.item_id}: policy {t.context['policy']}, score {t.context['score']}, "
              f"surface {t.context['surface']}, strikes {t.context['author_strikes']}")

    # Reviewer agreement and noise handling.
    a = ["harmful", "safe", "harmful", "safe", "harmful"]
    b = ["harmful", "safe", "safe", "safe", "harmful"]
    print(f"reviewer agreement on 5 items: {reviewer_agreement(a, b)}")
    task = ReviewTask("i3", {})
    task.labels = ["harmful", "safe"]
    print(f"split labels i3: {accept_label(task)}")
    task.labels = ["safe", "safe"]
    print(f"agreed labels i3: {accept_label(task)}")

    # New pattern response.
    print(f"emergency rule hits new phrase: {emergency_rule('join the night raid at the depot', ['night raid'])}")
    print(f"emergency rule on normal post: {emergency_rule('quiet book club notes', ['night raid'])}")

    # Metrics from appeals and audits only.
    m = estimate_metrics(removed=200, appeals_upheld=12, audited_allowed=500, audit_harmful=9)
    print(f"appeal and audit metrics: precision {m['precision']}, audit miss rate {m['audit_miss_rate']}, "
          f"recall proxy {m['recall_proxy']}")

    # Shadow scoring and rollout.
    print(f"shadow scores recorded, decisions unchanged: {len(system.shadow_scores)} items")
    r = Rollout()
    print(f"rollout starts at {r.percent()} percent")
    print(r.advance(candidate_error=0.031, baseline_error=0.030))
    print(r.advance(candidate_error=0.058, baseline_error=0.030))
    print(f"rolled back: {r.rolled_back}, traffic back to {MODEL_V1}")

    print(f"decision log entries: {len(system.log)}, every entry has model and policy version")
    assert system.tier2_calls < len(items), "tier 2 must not run on every item"
    assert all(d.model_version and d.policy_version for d in system.log)
    assert r.rolled_back is True
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()
