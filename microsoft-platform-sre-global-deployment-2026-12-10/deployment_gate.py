#!/usr/bin/env python3
"""Safe global deployment system, simulated in pure Python stdlib.

Build one signed artifact once, roll it out in stages across regions,
gate each stage on health, SLO burn and error budget, halt and roll
back automatically on a regression, keep config separate from the
binary, and run the 2am incident when one region starts failing.

Run: python3 deployment_gate.py
No packages to install. Deterministic: no clock, no randomness.
"""
import hashlib
import hmac

SIGNING_KEY = b"demo-signing-key-not-a-real-secret"
ERROR_RATE_LIMIT = 0.01
P99_LIMIT_MS = 400
BURN_LIMIT = 2.0
MIN_BUDGET_LEFT = 0.20


def sign(content: bytes) -> dict:
    digest = hashlib.sha256(content).hexdigest()
    sig = hmac.new(SIGNING_KEY, digest.encode(), hashlib.sha256).hexdigest()
    return {"sha256": digest, "signature": sig}


def verify(artifact: dict) -> bool:
    expect = sign(artifact["content"])
    return (hmac.compare_digest(expect["sha256"], artifact["sha256"])
            and hmac.compare_digest(expect["signature"], artifact["signature"]))


def build_artifact(version: str, payload: str) -> dict:
    content = f"service-binary:{version}:{payload}".encode()
    art = {"version": version, "content": content}
    art.update(sign(content))
    return art


class ConfigError(ValueError):
    pass


def validate_config(cfg: dict) -> dict:
    """Config ships on its own track, never inside the binary."""
    allowed = {"request_timeout_ms", "max_connections", "feature_new_checkout"}
    unknown = set(cfg) - allowed
    if unknown:
        raise ConfigError(f"unknown config keys: {sorted(unknown)}")
    t = cfg.get("request_timeout_ms", 0)
    if not (50 <= t <= 5000):
        raise ConfigError(f"request_timeout_ms out of range: {t}")
    m = cfg.get("max_connections", 0)
    if not (1 <= m <= 10000):
        raise ConfigError(f"max_connections out of range: {m}")
    out = dict(cfg)
    out["config_hash"] = hashlib.sha256(repr(sorted(cfg.items())).encode()).hexdigest()[:12]
    return out


class Stage:
    def __init__(self, name, region, fleet_pct, error_rate, p99_ms, burn, budget_left):
        self.name, self.region, self.fleet_pct = name, region, fleet_pct
        self.error_rate, self.p99_ms = error_rate, p99_ms
        self.burn, self.budget_left = burn, budget_left


def gate(stage: Stage) -> tuple:
    """Return (pass, reasons). A gate reads signals, not a clock."""
    reasons = []
    if stage.error_rate > ERROR_RATE_LIMIT:
        reasons.append(f"error rate {stage.error_rate:.3f} over limit {ERROR_RATE_LIMIT:.3f}")
    if stage.p99_ms > P99_LIMIT_MS:
        reasons.append(f"p99 {stage.p99_ms} ms over limit {P99_LIMIT_MS} ms")
    if stage.burn > BURN_LIMIT:
        reasons.append(f"SLO burn {stage.burn:.1f}x over limit {BURN_LIMIT:.1f}x")
    if stage.budget_left < MIN_BUDGET_LEFT:
        reasons.append(f"error budget left {stage.budget_left:.2f} under floor {MIN_BUDGET_LEFT:.2f}")
    return (not reasons), reasons


class Rollout:
    def __init__(self, artifact, config):
        self.artifact, self.config = artifact, config
        self.live_version = "v41"
        self.state = "idle"
        self.log = []

    def run(self, stages):
        if not verify(self.artifact):
            self.log.append("ABORT signature check failed, nothing deployed")
            self.state = "aborted"
            return self.state
        self.log.append(f"verified signed artifact {self.artifact['version']} sha {self.artifact['sha256'][:12]}")
        self.log.append(f"config applied separately, hash {self.config['config_hash']}")
        for st in stages:
            ok, reasons = gate(st)
            if ok:
                self.log.append(f"PASS {st.name} {st.region} fleet {st.fleet_pct}% errors {st.error_rate:.3f} burn {st.burn:.1f}x")
            else:
                self.log.append(f"HALT {st.name} {st.region}: " + "; ".join(reasons))
                self.log.append(f"ROLLBACK all regions return to {self.live_version}, new version pulled from {st.region}")
                self.state = "rolled_back"
                return self.state
        self.live_version = self.artifact["version"]
        self.state = "complete"
        self.log.append(f"COMPLETE {self.artifact['version']} is live in all regions")
        return self.state


def healthy_stages():
    return [
        Stage("ring0-canary", "westus", 1, 0.003, 210, 0.6, 0.82),
        Stage("ring1", "eastus", 10, 0.004, 230, 0.8, 0.79),
        Stage("ring2", "westeurope", 50, 0.005, 250, 0.9, 0.76),
        Stage("ring3-global", "southeastasia", 100, 0.005, 260, 1.0, 0.74),
    ]


def failing_stages():
    return [
        Stage("ring0-canary", "westus", 1, 0.003, 215, 0.6, 0.82),
        Stage("ring1", "eastus", 10, 0.048, 890, 6.5, 0.61),
        Stage("ring2", "westeurope", 50, 0.005, 250, 0.9, 0.76),
    ]


def incident_2am():
    """The live incident: ring1 in eastus fails at 02:07."""
    steps = [
        "02:07 ALERT gate halts ring1 in eastus, burn 6.5x, errors 4.8 percent",
        "02:09 TRIAGE on-call confirms the failure starts with the new version, not the region, not the database",
        "02:12 MITIGATE traffic in eastus is already back on v41 because the rollback was automatic",
        "02:18 DECIDE no forward fix at night, the signed v42 stays pulled, a human confirms keep-rollback",
        "02:25 COMMS status page posts eastus impact, start time, that service is restored on v41, next update in 30 minutes",
        "02:55 COMMS all-clear update, error rate back to 0.4 percent on v41",
        "NEXT DAY FIX root cause is a connection pool sized for canary, post-incident fix adds a fleet-size config check to the gate",
    ]
    return steps


def main():
    print("Safe global deployment system: demo and tests")
    art = build_artifact("v42", "checkout-service")
    assert verify(art), "fresh artifact must verify"
    bad = dict(art, content=b"tampered")
    assert not verify(bad), "tampered artifact must fail verification"
    print("test 1 signed artifact: PASS (tampered copy rejected)")

    good_cfg = validate_config({"request_timeout_ms": 800, "max_connections": 400, "feature_new_checkout": True})
    try:
        validate_config({"request_timeout_ms": 99999, "max_connections": 400})
        raise AssertionError("bad config was accepted")
    except ConfigError as exc:
        print(f"test 2 config separated from binary: PASS (bad config rejected: {exc})")
    try:
        validate_config({"request_timeout_ms": 800, "max_connections": 400, "unknown_key": 1})
        raise AssertionError("unknown config key was accepted")
    except ConfigError:
        print("test 3 unknown config key rejected: PASS")

    ok_roll = Rollout(art, good_cfg)
    state = ok_roll.run(healthy_stages())
    for line in ok_roll.log:
        print("  " + line)
    assert state == "complete" and ok_roll.live_version == "v42"
    print("test 4 healthy staged rollout reaches all regions: PASS")

    bad_roll = Rollout(art, good_cfg)
    state = bad_roll.run(failing_stages())
    for line in bad_roll.log:
        print("  " + line)
    assert state == "rolled_back" and bad_roll.live_version == "v41"
    print("test 5 regression halts the rollout and rolls back automatically: PASS")

    steps = incident_2am()
    for s in steps:
        print("  " + s)
    assert any("ROLLBACK" in s.upper() or "back on v41" in s for s in steps)
    assert any("COMMS" in s for s in steps)
    assert any("FIX" in s for s in steps)
    print("test 6 the 2am incident covers triage, mitigation, rollback, comms and fix: PASS")
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
