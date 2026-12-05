"""Multi region failover controller, standard library only.

Run: python3 failover_controller.py

Simulates a Friday launch night incident. One region, us-east, degrades:
its playback error rate jumps from 0.01 to 0.22 at minute 3 and recovers
at minute 12. The controller contains before it diagnoses: it pages the
incident commander, sheds load by degrading quality, steers traffic only
to regions whose checked spare capacity can take it, and restores the
recovered region in 10 percent steps instead of all at once.

Every number the book quotes comes from this run: peak us-east error
rate 0.22, failover at minute 3, recovery steps from minute 12.
"""

ERROR_THRESHOLD = 0.05   # above this, a region counts as failed for steering
MAX_TARGET_LOAD = 0.70   # never steer a target past 70 percent of capacity
SHED_FRACTION = 0.30     # degrading (4K off, prefetch paused) sheds 30 percent

REGIONS = {
    # capacity: requests a region can serve with headroom
    # load: requests it is serving now, on a launch night ramp
    "us-east": {"capacity": 1000, "load": 500, "healthy": True},
    "us-west": {"capacity": 800, "load": 300, "healthy": True},
    "eu-west": {"capacity": 700, "load": 280, "healthy": True},
}


def error_rate(region, minute):
    """Playback error rate for one region in one minute.

    In production this reads the member view metric. Here it is a
    script: us-east degrades from minute 3 and recovers at minute 12.
    """
    if region == "us-east" and 3 <= minute < 12:
        return 0.22
    return 0.01


def headroom(name, regions):
    """Requests a region can still take before it passes the safe load."""
    r = regions[name]
    return int(r["capacity"] * MAX_TARGET_LOAD) - r["load"]


def plan_steering(failed, regions):
    """Split the failed region's kept load across healthy regions.

    Returns a dict of target region to requests steered, or None when
    the checked spare capacity is not enough. None is a real answer:
    it means degrade harder or shed more, never steer and hope.
    """
    kept = int(regions[failed]["load"] * (1 - SHED_FRACTION))
    targets = [n for n, s in regions.items() if n != failed and s["healthy"]]
    room = {n: headroom(n, regions) for n in targets}
    if sum(room.values()) < kept:
        return None
    plan = {}
    left = kept
    for i, name in enumerate(targets):
        if i == len(targets) - 1:
            plan[name] = left
        else:
            share = round(kept * room[name] / sum(room.values()))
            plan[name] = share
            left -= share
    return plan


def decide(minute, regions, state):
    """One minute of controller decisions. Returns (rates, actions)."""
    rates = {r: error_rate(r, minute) for r in regions}
    bad = [r for r, e in rates.items() if e > ERROR_THRESHOLD]
    actions = []
    if bad and not state["incident_open"]:
        failed = bad[0]
        plan = plan_steering(failed, regions)
        actions.append("page incident commander, open the member impact dashboard")
        actions.append("degrade: disable 4K starts and prefetch, keep HD playback")
        if plan is None:
            actions.append("capacity check failed: shed more load before steering")
        else:
            for name, share in plan.items():
                actions.append(f"steer {share} requests from {failed} to {name}")
            state["plan"] = plan
        state["incident_open"] = True
    elif bad:
        actions.append("hold: traffic stays steered, degradation stays on")
    elif state["incident_open"] and state["restore_step"] < 10:
        state["restore_step"] += 1
        actions.append(
            f"restore {state['restore_step'] * 10} percent of us-east traffic")
        if state["restore_step"] == 10:
            actions.append("incident closed: re-enable 4K starts")
            state["incident_open"] = False
    return rates, actions


def main():
    state = {"incident_open": False, "restore_step": 0, "plan": None}
    log = []
    for minute in range(0, 16):
        rates, actions = decide(minute, REGIONS, state)
        log.append((minute, rates["us-east"], actions))
        print(f"minute {minute:02d} us-east error {rates['us-east']:.2f} "
              f"actions: {actions or ['none']}")
    steer = [a for m, e, acts in log if m == 3 for a in acts if "steer" in a]
    assert steer, "no steering happened at minute 3"
    assert any("page incident commander" in a for a in log[3][2])
    assert any("degrade" in a for a in log[3][2])
    assert not any("steer" in a for a in log[2][2]), "steered before the failure"
    assert any("restore 10 percent" in a for a in log[12][2])
    plan = state["plan"]
    assert plan == {"us-west": 194, "eu-west": 156}, plan
    for name, share in plan.items():
        used = REGIONS[name]["load"] + share
        assert used <= REGIONS[name]["capacity"] * MAX_TARGET_LOAD, name
    print("peak us-east error rate 0.22, failover at minute 3, "
          "recovery steps from minute 12")
    print("all checks passed")


if __name__ == "__main__":
    main()
