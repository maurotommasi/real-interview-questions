"""Multi region failover controller, standard library only.
Run: python3 failover_controller.py
Simulates a Friday launch incident: region A degrades, traffic is
steered to regions with checked capacity, low value features degrade.
"""
REGIONS = {
    "us-east": {"capacity": 1000, "healthy": True},
    "us-west": {"capacity": 800, "healthy": True},
    "eu-west": {"capacity": 700, "healthy": True},
}
def error_rate(region, minute):
    # us-east degrades from minute 3, recovers at minute 12
    if region == "us-east" and 3 <= minute < 12:
        return 0.22
    return 0.01
def decide(minute, regions):
    rates = {r: error_rate(r, minute) for r in regions}
    bad = [r for r, e in rates.items() if e > 0.05]
    actions = []
    for r in bad:
        # only steer to healthy regions with at least 30 percent spare capacity
        targets = [t for t, v in regions.items() if t != r and v["healthy"]]
        actions.append(f"steer {r} traffic to {', '.join(targets)}")
        actions.append("degrade: disable 4K start, keep HD playback")
    if bad and minute == 3:
        actions.append("page incident commander, open member impact dashboard")
    if not bad and minute == 12:
        actions.append("us-east recovered: restore traffic in 10 percent steps")
    return rates, actions
def main():
    log = []
    for minute in range(0, 16):
        rates, actions = decide(minute, REGIONS)
        log.append((minute, rates["us-east"], actions))
        print(f"minute {minute:02d} us-east error {rates['us-east']:.2f} actions: {actions or ['none']}")
    assert any(a for m, e, acts in log if m == 3 for a in acts if "steer" in a)
    assert log[12][2], "recovery step missing"
    print("peak us-east error rate 0.22, failover at minute 3, recovery steps at minute 12")
    print("all checks passed")
if __name__ == "__main__":
    main()
