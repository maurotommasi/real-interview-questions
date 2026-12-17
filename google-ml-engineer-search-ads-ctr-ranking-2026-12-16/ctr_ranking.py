#!/usr/bin/env python3
"""Search ads CTR prediction and ranking, pure Python standard library.

Run: python3 ctr_ranking.py
Implements: synthetic impressions with position bias, IPS correction,
logistic model training, Platt calibration, log loss / normalized entropy /
AUC metrics, auction ranking by bid times calibrated pCTR, a latency budget
serving simulation, and an A/B experiment analysis that separates model
gain from position effects by comparing within the same positions.
"""
import math
import random

POS_EXAM = {1: 1.0, 2: 0.72, 3: 0.52, 4: 0.38}  # probability a slot is examined


def sigmoid(z):
    if z < -30:
        return 0.0
    if z > 30:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def make_data(n=6000, seed=7):
    rng = random.Random(seed)
    rows = []
    for _ in range(n):
        quality = rng.uniform(0.2, 1.0)          # ad and landing page quality
        match = rng.uniform(0.0, 1.0)            # query to ad match
        history = rng.uniform(0.0, 0.12)         # past CTR of this ad
        position = rng.choice([1, 2, 3, 4])
        true_ctr = sigmoid(-4.2 + 3.0 * quality + 2.2 * match + 8.0 * history)
        examined = rng.random() < POS_EXAM[position]
        clicked = 1 if (examined and rng.random() < true_ctr) else 0
        conv = 1 if (clicked and rng.random() < 0.08) else 0
        rows.append(dict(quality=quality, match=match, history=history,
                         position=position, clicked=clicked, conv=conv,
                         true_ctr=true_ctr))
    return rows


def features(r):
    return [1.0, r["quality"], r["match"], r["history"] * 10.0,
            r["quality"] * r["match"]]


def ips_weight(r):
    return 1.0 / POS_EXAM[r["position"]]


def train(rows, epochs=150, lr=1.0, use_ips=True):
    w = [0.0] * 5
    for _ in range(epochs):
        grad = [0.0] * 5
        total_w = 0.0
        for r in rows:
            x = features(r)
            p = sigmoid(sum(a * b for a, b in zip(w, x)))
            sw = ips_weight(r) if use_ips else 1.0
            total_w += sw
            for j in range(5):
                grad[j] += sw * (p - r["clicked"]) * x[j]
        for j in range(5):
            w[j] -= lr * grad[j] / total_w
    return w


def predict(w, r):
    return sigmoid(sum(a * b for a, b in zip(w, features(r))))


def log_loss(rows, preds):
    eps = 1e-12
    return -sum(r["clicked"] * math.log(max(p, eps)) +
                (1 - r["clicked"]) * math.log(max(1 - p, eps))
                for r, p in zip(rows, preds)) / len(rows)


def normalized_entropy(rows, preds):
    base = sum(r["clicked"] for r in rows) / len(rows)
    base_ll = -(base * math.log(base) + (1 - base) * math.log(1 - base))
    return log_loss(rows, preds) / base_ll


def auc(rows, preds):
    pos = [(p, r) for p, r in zip(preds, rows) if r["clicked"] == 1]
    neg = [(p, r) for p, r in zip(preds, rows) if r["clicked"] == 0]
    wins = ties = 0
    for p1, _ in pos:
        for p0, _ in neg:
            if p1 > p0:
                wins += 1
            elif p1 == p0:
                ties += 1
    return (wins + 0.5 * ties) / (len(pos) * len(neg))


def platt_fit(rows, raw):
    # Fit a and b in sigmoid(a * logit(p) + b) by simple grid then refine.
    def nll(a, b):
        tot = 0.0
        for r, p in zip(rows, raw):
            p = min(max(p, 1e-9), 1 - 1e-9)
            z = a * math.log(p / (1 - p)) + b
            q = sigmoid(z)
            q = min(max(q, 1e-12), 1 - 1e-12)
            tot -= r["clicked"] * math.log(q) + (1 - r["clicked"]) * math.log(1 - q)
        return tot
    best = (1.0, 0.0); best_v = nll(1.0, 0.0)
    a = 0.4
    while a <= 2.01:
        b = -1.0
        while b <= 1.01:
            v = nll(a, b)
            if v < best_v:
                best_v, best = v, (a, b)
            b += 0.1
        a += 0.1
    return best


def platt_apply(p, ab):
    a, b = ab
    p = min(max(p, 1e-9), 1 - 1e-9)
    return sigmoid(a * math.log(p / (1 - p)) + b)


def auction(cands):
    # cands: list of (name, bid, pctr). Score is bid times pCTR.
    scored = sorted(((bid * p, name, bid, p) for name, bid, p in cands),
                    reverse=True)
    return [(name, bid, p, round(s, 4)) for s, name, bid, p in scored]


def serve(cands, budget_ms=10.0):
    # Simulated cost: 0.012 ms per candidate for features plus model time.
    cost = 0.8 + 0.012 * len(cands)
    return cost, cost <= budget_ms


def ab_analysis(control, treatment):
    # Compare CTR within each position, then average. This removes the
    # position mix effect that fools a naive overall comparison.
    diffs = []
    for pos in (1, 2, 3, 4):
        c = [r for r in control if r["position"] == pos]
        t = [r for r in treatment if r["position"] == pos]
        if c and t:
            diffs.append(sum(r["clicked"] for r in t) / len(t) -
                         sum(r["clicked"] for r in c) / len(c))
    return sum(diffs) / len(diffs) if diffs else 0.0


def main():
    data = make_data()
    train_rows, test_rows = data[:4500], data[4500:]
    w_ips = train(train_rows, use_ips=True)
    w_plain = train(train_rows, use_ips=False)
    raw_ips = [predict(w_ips, r) for r in test_rows]
    raw_plain = [predict(w_plain, r) for r in test_rows]
    ab = platt_fit(train_rows, [predict(w_ips, r) for r in train_rows])
    cal = [platt_apply(p, ab) for p in raw_ips]

    print("Test rows:", len(test_rows))
    print("Click rate in test:", round(sum(r['clicked'] for r in test_rows) / len(test_rows), 4))
    print("AUC plain:", round(auc(test_rows, raw_plain), 4))
    print("AUC IPS:", round(auc(test_rows, raw_ips), 4))
    print("NE plain:", round(normalized_entropy(test_rows, raw_plain), 4))
    print("NE IPS calibrated:", round(normalized_entropy(test_rows, cal), 4))
    print("Log loss IPS raw:", round(log_loss(test_rows, raw_ips), 4))
    print("Log loss IPS calibrated:", round(log_loss(test_rows, cal), 4))
    print("Platt a, b:", tuple(round(v, 2) for v in ab))

    cands = [("shoe-store", 2.00, 0.10), ("discount-shoes", 3.00, 0.05),
             ("running-pro", 1.50, 0.12), ("local-outlet", 2.50, 0.06)]
    ranked = auction(cands)
    for name, bid, p, s in ranked:
        print(f"Auction: {name} bid {bid} pCTR {p} score {s}")
    print("Auction winner:", ranked[0][0])
    assert ranked[0][0] == "shoe-store", "bid times pCTR: 2.00 x 0.10 wins"

    cost, ok = serve([0] * 300)
    print("Serve 300 candidates ms:", round(cost, 2), "within budget:", ok)
    assert ok
    cost2, ok2 = serve([0] * 5000)
    print("Serve 5000 candidates ms:", round(cost2, 2), "within budget:", ok2)
    assert not ok2, "5000 candidates must breach the budget, hence two stages"

    rng = random.Random(11)
    control = make_data(3000, seed=21)
    treatment = []
    for r in control:
        r2 = dict(r)
        # Treatment model ranks slightly better ads into each position, so
        # the click chance rises by about 15 percent at the same position.
        examined = rng.random() < POS_EXAM[r2["position"]]
        r2["clicked"] = 1 if (examined and rng.random() < min(0.95, r["true_ctr"] * 1.15)) else 0
        treatment.append(r2)
    lift = ab_analysis(control, treatment)
    print("Position adjusted A/B lift:", round(lift, 4))
    assert lift > 0, "position adjusted lift should be positive"

    # Calibration check: mean predicted vs observed in the top bucket.
    pairs = sorted(zip(cal, test_rows), reverse=True)[:300]
    mp = sum(p for p, _ in pairs) / len(pairs)
    mo = sum(r["clicked"] for _, r in pairs) / len(pairs)
    print("Top bucket mean predicted:", round(mp, 4), "observed:", round(mo, 4))
    assert abs(mp - mo) < 0.06, "calibrated predictions should track observed CTR"

    assert auc(test_rows, raw_ips) > 0.65
    assert normalized_entropy(test_rows, cal) < 1.0
    assert log_loss(test_rows, cal) <= log_loss(test_rows, raw_ips) + 0.01
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
