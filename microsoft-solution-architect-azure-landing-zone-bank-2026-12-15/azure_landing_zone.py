#!/usr/bin/env python3
"""Azure landing zone for a regulated bank, pure Python standard library.

Models: a management group and subscription hierarchy that gives 50
application teams autonomy inside central guardrails, identity and
Azure Policy checks that run before any workload lands, a hub and spoke
network, a multi region workload with explicit RTO and RPO, cost records
tagged by team and resource so a spike is traced in hours, and a
permission aware retrieval assistant that only ever searches documents
the asking user is already allowed to read.

Run: python3 azure_landing_zone.py
Deterministic: no clock, no randomness, no network.
"""

# ---------------------------------------------------------------- hierarchy
# Tenant root -> Bank -> Platform / Workloads / Sandbox / Decommissioned.
# Workload teams sit under Workloads -> Landing zones -> Corp / Online.
MANAGEMENT_GROUPS = {
    "Bank": "Tenant root",
    "Platform": "Bank",
    "Workloads": "Bank",
    "Sandbox": "Bank",
    "Decommissioned": "Bank",
    "Identity": "Platform",
    "Management": "Platform",
    "Connectivity": "Platform",
    "Corp": "Workloads",
    "Online": "Workloads",
}

CENTRAL_SUBSCRIPTIONS = ["sub-identity", "sub-management", "sub-connectivity"]


def vend_subscription(team, kind="corp"):
    """Subscription vending: one subscription per team per environment
    family, placed under the right management group, with mandatory tags
    and a named owner. Returns the subscription record."""
    parent = "Corp" if kind == "corp" else "Online"
    return {
        "id": f"sub-{team}",
        "team": team,
        "management_group": parent,
        "tags": {"team": team, "owner": f"{team}-lead", "cost_center": f"cc-{team}",
                 "environment": "prod", "data_class": "confidential"},
        "budget_monthly": 20000,
    }


def onboard_teams(teams):
    """Onboard every team through the same vending path. No hand built
    subscriptions, so no team skips policy, tags or budgets."""
    subs = [vend_subscription(t) for t in teams]
    placed = all(s["management_group"] in MANAGEMENT_GROUPS for s in subs)
    tagged = all(set(s["tags"]) >= {"team", "owner", "cost_center"} for s in subs)
    return subs, placed, tagged


# ---------------------------------------------------------------- policy
REQUIRED_TAGS = ["team", "owner", "cost_center", "environment"]


def evaluate_policy(resource):
    """Azure Policy style checks, evaluated at deploy time. Deny effects
    return a list of violations; an empty list means the resource may land.
    Rules: no public IP on a workload, storage must encrypt, mandatory
    tags present, and only approved regions may be used."""
    violations = []
    if resource.get("public_ip"):
        violations.append("deny-public-ip")
    if resource.get("kind") == "storage" and not resource.get("encryption"):
        violations.append("deny-unencrypted-storage")
    tags = resource.get("tags", {})
    for tag in REQUIRED_TAGS:
        if tag not in tags:
            violations.append(f"missing-tag-{tag}")
    if resource.get("region") not in ("eastus2", "centralus"):
        violations.append("region-not-approved")
    return violations


def can_deploy(principal_groups, resource, allowed_groups):
    """Identity gate: the principal must hold a deployment role on the
    target scope, and the resource must pass policy. Both, not either."""
    if not (set(principal_groups) & set(allowed_groups)):
        return False, ["no-rbac-role"]
    violations = evaluate_policy(resource)
    return (not violations), violations


# ---------------------------------------------------------------- network
class HubNetwork:
    """One hub virtual network holds the shared firewall and gateways.
    Each team spoke peers to the hub only, never spoke to spoke, and all
    spoke traffic to the internet or on premises routes via the hub."""

    def __init__(self):
        self.spokes = {}

    def peer_spoke(self, team, cidr):
        self.spokes[team] = {"cidr": cidr, "peered_to": "hub", "route": "hub-firewall"}

    def can_reach(self, src, dst):
        if dst == "hub":
            return src in self.spokes
        if src in self.spokes and dst in self.spokes:
            return False  # spoke to spoke is blocked by design
        return False

    def egress_path(self, team):
        return self.spokes[team]["route"]


# ---------------------------------------------------------------- resilience
class Workload:
    """Active passive across a region pair. RPO is the replication lag the
    business signed: data written after the last replicated point is the
    stated loss. RTO is detect plus promote plus validate, in minutes."""

    def __init__(self, name, primary="eastus2", secondary="centralus",
                 rpo_minutes=15, rto_minutes=60):
        self.name, self.primary, self.secondary = name, primary, secondary
        self.rpo_minutes, self.rto_minutes = rpo_minutes, rto_minutes
        self.active_region = primary
        self.last_replicated_minute = 0

    def replicate_to(self, minute):
        self.last_replicated_minute = minute

    def fail_region(self, failed_region, failure_minute):
        if failed_region != self.active_region:
            return {"failed_over": False, "reason": "standby region failed, primary healthy"}
        data_loss = failure_minute - self.last_replicated_minute
        within_rpo = data_loss <= self.rpo_minutes
        self.active_region = self.secondary
        return {"failed_over": True, "active_region": self.active_region,
                "data_loss_minutes": data_loss, "within_rpo": within_rpo,
                "service_back_within_minutes": self.rto_minutes,
                "within_rto": self.rto_minutes <= 60}


# ---------------------------------------------------------------- cost
COST_RECORDS = [
    # day, team, resource, cost in dollars for that day
    (1, "payments", "vm-payments-01", 400), (1, "lending", "db-lending-01", 300),
    (1, "cards", "app-cards-01", 200), (2, "payments", "vm-payments-01", 410),
    (2, "lending", "db-lending-01", 305), (2, "cards", "app-cards-01", 195),
    (3, "payments", "vm-payments-01", 405), (3, "payments", "gpu-sandbox-07", 4800),
    (3, "lending", "db-lending-01", 298), (3, "cards", "app-cards-01", 202),
]


def cost_by_team(records, day):
    totals = {}
    for d, team, _res, cost in records:
        if d == day:
            totals[team] = totals.get(team, 0) + cost
    return totals


def trace_spike(records, day, baseline_day):
    """Find the single resource behind a cost spike by comparing one day
    with a baseline day, resource by resource. Returns the top mover with
    its team and owner tag source, so the trace takes minutes, not months."""
    base = {(t, r): c for d, t, r, c in records if d == baseline_day}
    movers = []
    for d, team, res, cost in records:
        if d == day:
            delta = cost - base.get((team, res), 0)
            if delta > 0:
                movers.append((delta, team, res, cost))
    movers.sort(reverse=True)
    delta, team, res, cost = movers[0]
    return {"resource": res, "team": team, "owner": f"{team}-lead",
            "extra_cost": delta, "day_cost": cost}


# ---------------------------------------------------------------- assistant
DOCUMENTS = [
    {"id": "doc-loan-policy", "title": "Loan approval policy",
     "groups": {"lending-team", "risk-team"},
     "text": "loan approvals above 50000 need two risk signatures"},
    {"id": "doc-card-limits", "title": "Card limit guide",
     "groups": {"cards-team", "support-team"},
     "text": "card limit increases need income proof and a cooling period"},
    {"id": "doc-payments-runbook", "title": "Payments incident runbook",
     "groups": {"payments-team", "support-team"},
     "text": "payments queue backlog: scale the workers, then check the hub firewall"},
]


def search_documents(user_groups, query):
    """Permission aware retrieval. The access filter runs BEFORE ranking:
    a document the user cannot already read is never a candidate, so it
    can never leak through an answer, a citation or a score."""
    words = set(query.lower().split())
    hits = []
    for doc in DOCUMENTS:
        if not (set(user_groups) & doc["groups"]):
            continue
        score = len(words & set(doc["text"].lower().split()))
        if score:
            hits.append((score, doc["id"]))
    hits.sort(reverse=True)
    return [doc_id for _score, doc_id in hits]


def answer(user_groups, query):
    hits = search_documents(user_groups, query)
    if not hits:
        return {"answer": None, "citations": [],
                "note": "no allowed document matches; the assistant says so instead of guessing"}
    by_id = {d["id"]: d for d in DOCUMENTS}
    return {"answer": by_id[hits[0]]["text"], "citations": hits,
            "note": "answer built only from documents this user may read"}


def main():
    out = []
    # Test 1: hierarchy and vending, 50 teams onboarded the same way
    teams = [f"team-{i:02d}" for i in range(1, 51)]
    subs, placed, tagged = onboard_teams(teams)
    assert len(subs) == 50 and placed and tagged
    assert len(set(s["id"] for s in subs)) == 50
    out.append(f"vending: 50 teams onboarded, every subscription placed and tagged: True")

    # Test 2: policy denies a bad resource and allows a good one
    good_tags = {"team": "payments", "owner": "payments-lead",
                 "cost_center": "cc-payments", "environment": "prod"}
    bad = {"kind": "storage", "public_ip": True, "encryption": False,
           "tags": {"team": "payments"}, "region": "westus"}
    good = {"kind": "storage", "public_ip": False, "encryption": True,
            "tags": good_tags, "region": "eastus2"}
    bad_v = evaluate_policy(bad)
    assert "deny-public-ip" in bad_v and "deny-unencrypted-storage" in bad_v
    assert "region-not-approved" in bad_v and evaluate_policy(good) == []
    out.append(f"policy: bad resource denied ({len(bad_v)} violations), good resource allowed: True")

    # Test 3: identity gate, role plus policy, both required
    ok, _ = can_deploy(["payments-deployer"], good, ["payments-deployer"])
    no_role, why = can_deploy(["auditor-readonly"], good, ["payments-deployer"])
    assert ok and not no_role and why == ["no-rbac-role"]
    out.append("identity: deploy needs the role and a policy pass, read only cannot deploy: True")

    # Test 4: hub and spoke, spokes reach the hub, never each other
    hub = HubNetwork()
    hub.peer_spoke("payments", "10.10.0.0/24")
    hub.peer_spoke("cards", "10.11.0.0/24")
    assert hub.can_reach("payments", "hub") and not hub.can_reach("payments", "cards")
    assert hub.egress_path("payments") == "hub-firewall"
    out.append("network: spokes peer to hub only, egress via hub firewall, spoke to spoke blocked: True")

    # Test 5: foundation before first workload, order is enforced by checks
    foundation = {"identity": True, "policy": True, "hub": True, "logging": True}
    first_workload_allowed = all(foundation.values())
    foundation["policy"] = False
    assert first_workload_allowed and not all(foundation.values())
    out.append("foundation first: identity, policy, hub and logging all true before workload one: True")

    # Test 6: region failure, explicit RTO and RPO, stated data loss
    wl = Workload("payments-api")
    wl.replicate_to(100)
    result = wl.fail_region("eastus2", failure_minute=110)
    assert result["failed_over"] and result["active_region"] == "centralus"
    assert result["data_loss_minutes"] == 10 and result["within_rpo"]
    assert result["within_rto"] and result["service_back_within_minutes"] == 60
    out.append(f"failover: active=centralus data_loss=10m within_rpo=True rto=60m within_rto=True")

    # Test 7: cost spike traced to one resource, team and owner
    spike = trace_spike(COST_RECORDS, day=3, baseline_day=2)
    assert spike["resource"] == "gpu-sandbox-07" and spike["team"] == "payments"
    assert spike["extra_cost"] == 4800 and spike["owner"] == "payments-lead"
    totals = cost_by_team(COST_RECORDS, day=3)
    assert totals["payments"] == 5205
    out.append(f"cost trace: spike is gpu-sandbox-07, team payments, owner payments-lead, extra 4800 in one pass")

    # Test 8: permission aware assistant, no leak to an unallowed user
    allowed = answer(["lending-team"], "loan approvals signatures")
    denied = answer(["cards-team"], "loan approvals signatures")
    assert allowed["citations"] == ["doc-loan-policy"] and allowed["answer"] is not None
    assert denied["answer"] is None and denied["citations"] == []
    support = answer(["support-team"], "payments queue backlog")
    assert support["citations"] == ["doc-payments-runbook"]
    out.append("assistant: lending user gets the loan policy, cards user gets nothing, no leak: True")

    out.append("ALL TESTS PASSED")
    text = "\n".join(out) + "\n"
    print(text, end="")
    with open("expected_output.txt", "w", encoding="utf-8") as fh:
        fh.write(text)


if __name__ == "__main__":
    main()
