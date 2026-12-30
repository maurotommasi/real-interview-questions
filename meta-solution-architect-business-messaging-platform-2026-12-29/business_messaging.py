#!/usr/bin/env python3
"""Multi tenant business messaging platform, in miniature.

Pure Python standard library. A deterministic teaching model of the
Meta Solution Architect interview question: design a business messaging
solution for a large consumer platform.

Covers tenant onboarding and identity verification, template approval,
opt in and opt out, per tenant and per user rate limits, quality ratings
that throttle then pause, idempotent webhook delivery, tenant isolation,
conversation routing from bot to agent inbox to human team, role based
access, an audit trail, per tenant metrics, encryption in transit as a
stated transport rule, and a regional failure degradation order.

Run: python3 business_messaging.py
"""
import sys
from collections import defaultdict

TENANTS_TARGET = 10000
MESSAGES_PER_DAY = 500_000_000
PEAK_MSG_PER_SEC = 25000
TRANSPORT = "TLS 1.3 in transit, tenant scoped keys at rest"

DEGRADATION_ORDER = [
    "1_queue_notifications_first",
    "2_throttle_marketing_next",
    "3_keep_live_support_conversations_up",
    "4_never_drop_silently_and_never_send_marketing_to_opted_out_users",
]

SPAM_PHRASES = ("free money", "guaranteed win", "click now or lose")


class Platform:
    def __init__(self, per_tenant_limit=5, per_user_limit=2):
        self.tenants = {}
        self.templates = {}
        self.customers = {}
        self.opted_in = set()
        self.opted_out = set()
        self.per_tenant_limit = per_tenant_limit
        self.per_user_limit = per_user_limit
        self.sent_per_tenant = defaultdict(int)
        self.sent_per_user = defaultdict(int)
        self.feedback = defaultdict(lambda: {"delivered": 0, "blocks": 0, "reports": 0})
        self.quality_state = {}
        self.webhook_seen = set()
        self.webhook_deliveries = []
        self.conversations = {}
        self.audit = []
        self.metrics = defaultdict(lambda: {"sent": 0, "delivered": 0, "read": 0, "replied": 0, "resolved": 0})

    def log(self, actor, action, tenant_id, detail):
        self.audit.append({"actor": actor, "action": action, "tenant": tenant_id, "detail": detail})

    # onboarding and verification
    def onboard_tenant(self, tenant_id, name, tax_id_valid, domain_valid):
        state = "verified" if (tax_id_valid and domain_valid) else "rejected"
        self.tenants[tenant_id] = {"name": name, "state": state}
        self.quality_state[tenant_id] = "normal"
        self.log("system", "tenant_onboard_" + state, tenant_id, name)
        return state

    # templates
    def submit_template(self, tenant_id, template_id, category, text):
        low = text.lower()
        bad = any(p in low for p in SPAM_PHRASES)
        approved = not bad and category in ("notification", "support", "marketing")
        state = "approved" if approved else "rejected"
        self.templates[(tenant_id, template_id)] = {"category": category, "text": text, "state": state}
        self.log(tenant_id, "template_" + state, tenant_id, template_id)
        return state

    # consent
    def opt_in(self, tenant_id, user):
        self.opted_in.add((tenant_id, user)); self.opted_out.discard((tenant_id, user))
        self.log(user, "opt_in", tenant_id, user)

    def opt_out(self, tenant_id, user):
        self.opted_out.add((tenant_id, user)); self.opted_in.discard((tenant_id, user))
        self.log(user, "opt_out", tenant_id, user)

    # customers and isolation
    def add_customer(self, tenant_id, customer_id, phone):
        self.customers[(tenant_id, customer_id)] = {"phone": phone, "tenant": tenant_id}

    def get_customer(self, tenant_id, customer_id):
        rec = self.customers.get((tenant_id, customer_id))
        if rec is None:
            self.log(tenant_id, "cross_tenant_access_denied", tenant_id, customer_id)
            return None
        return rec

    # quality
    def record_feedback(self, tenant_id, delivered, blocks, reports):
        f = self.feedback[tenant_id]
        f["delivered"] += delivered; f["blocks"] += blocks; f["reports"] += reports
        rate = (f["blocks"] + f["reports"]) / f["delivered"] if f["delivered"] else 0.0
        if rate >= 0.10:
            state = "paused"
        elif rate >= 0.03:
            state = "throttled"
        else:
            state = "normal"
        self.quality_state[tenant_id] = state
        self.log("system", "quality_" + state, tenant_id, f"bad_rate {round(rate, 3)}")
        return state, round(rate, 3)

    def effective_tenant_limit(self, tenant_id):
        if self.quality_state.get(tenant_id) == "throttled":
            return max(1, self.per_tenant_limit // 2)
        return self.per_tenant_limit

    # sending
    def send(self, tenant_id, user, template_id, kind="notification"):
        t = self.templates.get((tenant_id, template_id))
        checks = []
        if self.tenants.get(tenant_id, {}).get("state") != "verified":
            checks.append("tenant_not_verified")
        if t is None or t["state"] != "approved":
            checks.append("template_not_approved")
        if (tenant_id, user) in self.opted_out:
            checks.append("user_opted_out")
        if kind == "marketing" and (tenant_id, user) not in self.opted_in:
            checks.append("marketing_needs_opt_in")
        if self.quality_state.get(tenant_id) == "paused":
            checks.append("sender_paused_by_quality")
        if self.sent_per_tenant[tenant_id] >= self.effective_tenant_limit(tenant_id):
            checks.append("tenant_rate_limit")
        if self.sent_per_user[(tenant_id, user)] >= self.per_user_limit:
            checks.append("user_rate_limit")
        if checks:
            self.log(tenant_id, "send_blocked", tenant_id, ",".join(checks))
            return {"status": "blocked", "reasons": checks}
        self.sent_per_tenant[tenant_id] += 1
        self.sent_per_user[(tenant_id, user)] += 1
        self.metrics[tenant_id]["sent"] += 1
        self.metrics[tenant_id]["delivered"] += 1
        self.log(tenant_id, "message_sent", tenant_id, user)
        return {"status": "sent", "reasons": []}

    # webhooks, idempotent
    def deliver_webhook(self, event_id, tenant_id, payload, failures_before_success=0):
        if event_id in self.webhook_seen:
            self.log(tenant_id, "webhook_duplicate_dropped", tenant_id, event_id)
            return {"status": "duplicate_dropped", "attempts": 0, "deliveries": 0}
        attempts = 0
        while True:
            attempts += 1
            if attempts <= failures_before_success:
                continue
            break
        self.webhook_seen.add(event_id)
        self.webhook_deliveries.append((event_id, tenant_id, payload))
        self.log(tenant_id, "webhook_delivered", tenant_id, event_id)
        return {"status": "delivered", "attempts": attempts, "deliveries": 1}

    # conversations
    def open_conversation(self, conv_id, tenant_id, user):
        self.conversations[conv_id] = {"tenant": tenant_id, "user": user, "stage": "bot", "history": []}
        self.conversations[conv_id]["history"].append(("bot", "Hello, how can I help?"))
        self.log(tenant_id, "conversation_opened_bot", tenant_id, conv_id)

    def escalate(self, conv_id, to_stage, message):
        c = self.conversations[conv_id]
        c["stage"] = to_stage
        c["history"].append((to_stage, message))
        self.log(c["tenant"], "conversation_escalated_" + to_stage, c["tenant"], conv_id)
        return c["stage"]

    def add_history(self, conv_id, who, message):
        self.conversations[conv_id]["history"].append((who, message))

    # RBAC
    def can(self, role, action):
        rules = {
            "admin": {"read", "send", "approve_template", "view_metrics", "view_audit"},
            "agent": {"read", "send", "view_metrics"},
            "viewer": {"read"},
            "auditor": {"read", "view_metrics", "view_audit"},
        }
        ok = action in rules.get(role, set())
        return ok

    def record_outcome(self, tenant_id, read=0, replied=0, resolved=0):
        m = self.metrics[tenant_id]
        m["read"] += read; m["replied"] += replied; m["resolved"] += resolved


def degradation_order():
    return list(DEGRADATION_ORDER)


def main():
    p = Platform(per_tenant_limit=5, per_user_limit=2)
    print("== Scale the design must hold ==")
    print(f"  tenants {TENANTS_TARGET}, messages per day {MESSAGES_PER_DAY}, peak {PEAK_MSG_PER_SEC} msg/s")
    print(f"  transport: {TRANSPORT}")
    assert TENANTS_TARGET == 10000 and PEAK_MSG_PER_SEC == 25000

    print("\n== Tenant onboarding and identity verification ==")
    states = [
        p.onboard_tenant("t_alpha", "Alpha Retail", True, True),
        p.onboard_tenant("t_beta", "Beta Travel", True, True),
        p.onboard_tenant("t_gamma", "Gamma Fake", False, True),
    ]
    for tid in ("t_alpha", "t_beta", "t_gamma"):
        print(f"  {tid} {p.tenants[tid]['name']}: {p.tenants[tid]['state']}")
    print(f"  onboarded 3, verified 2, rejected 1")
    assert states == ["verified", "verified", "rejected"]

    print("\n== Template approval ==")
    tstates = [
        p.submit_template("t_alpha", "order_update", "notification", "Your order {order} has shipped"),
        p.submit_template("t_alpha", "support_reply", "support", "Thanks for contacting support"),
        p.submit_template("t_alpha", "spam_promo", "marketing", "Free money, click now or lose it"),
    ]
    for key, v in p.templates.items():
        print(f"  {key[1]}: {v['state']} ({v['category']})")
    print(f"  submitted 3, approved 2, rejected 1")
    assert tstates == ["approved", "approved", "rejected"]

    print("\n== Consent, rate limits and sending ==")
    p.opt_in("t_alpha", "u1"); p.opt_in("t_alpha", "u2"); p.opt_in("t_alpha", "u3")
    p.opt_out("t_alpha", "u3")
    results = []
    results.append(p.send("t_alpha", "u1", "order_update"))
    results.append(p.send("t_alpha", "u1", "order_update"))
    results.append(p.send("t_alpha", "u1", "order_update"))  # user limit 2
    results.append(p.send("t_alpha", "u3", "order_update"))  # opted out
    results.append(p.send("t_alpha", "u2", "order_update"))
    for i, r in enumerate(results, 1):
        print(f"  send {i}: {r['status']} {r['reasons']}")
    sent = sum(1 for r in results if r["status"] == "sent")
    blocked = sum(1 for r in results if r["status"] == "blocked")
    print(f"  attempted 5, sent {sent}, blocked {blocked}")
    assert sent == 3 and blocked == 2
    assert "user_rate_limit" in results[2]["reasons"]
    assert "user_opted_out" in results[3]["reasons"]

    print("\n== Quality rating: throttle, then pause ==")
    s1, r1 = p.record_feedback("t_beta", delivered=100, blocks=1, reports=1)
    print(f"  t_beta after 100 delivered, 2 bad: rate {r1} state {s1}")
    # use a fresh tenant for clear throttle and pause steps
    p.onboard_tenant("t_delta", "Delta Shop", True, True)
    s2, r2 = p.record_feedback("t_delta", delivered=100, blocks=3, reports=2)
    print(f"  t_delta after 100 delivered, 5 bad: rate {r2} state {s2}, effective tenant limit {p.effective_tenant_limit('t_delta')} of {p.per_tenant_limit}")
    s3, r3 = p.record_feedback("t_delta", delivered=100, blocks=15, reports=15)
    print(f"  t_delta after 200 delivered, 35 bad total: rate {r3} state {s3}")
    assert s2 == "throttled"
    assert s3 == "paused" and r3 == 0.175
    paused_send = p.send("t_delta", "u9", "order_update")
    # t_delta has no approved template, so blocked in any case; check quality reason present via a template
    p.submit_template("t_delta", "order_update", "notification", "Your order has shipped")
    paused_send = p.send("t_delta", "u9", "order_update")
    print(f"  send while paused: {paused_send['status']} {paused_send['reasons']}")
    assert "sender_paused_by_quality" in paused_send["reasons"]

    print("\n== Idempotent webhooks: never deliver the same event twice ==")
    w1 = p.deliver_webhook("evt_100", "t_alpha", {"type": "message.delivered"}, failures_before_success=2)
    w2 = p.deliver_webhook("evt_100", "t_alpha", {"type": "message.delivered"})
    w3 = p.deliver_webhook("evt_101", "t_alpha", {"type": "message.read"})
    print(f"  evt_100 first: {w1['status']}, attempts {w1['attempts']}, deliveries {w1['deliveries']}")
    print(f"  evt_100 again: {w2['status']}, deliveries {w2['deliveries']}")
    print(f"  evt_101: {w3['status']}, deliveries {w3['deliveries']}")
    print(f"  total webhook deliveries {len(p.webhook_deliveries)} for 2 unique events, duplicates delivered 0")
    assert w1["attempts"] == 3 and w1["deliveries"] == 1
    assert w2["status"] == "duplicate_dropped" and len(p.webhook_deliveries) == 2

    print("\n== Tenant isolation ==")
    p.add_customer("t_alpha", "c1", "+1-555-0101")
    p.add_customer("t_beta", "c2", "+1-555-0202")
    own = p.get_customer("t_alpha", "c1")
    cross = p.get_customer("t_alpha", "c2")
    cross2 = p.get_customer("t_beta", "c1")
    print(f"  t_alpha reads own c1: {'ok' if own else 'denied'}")
    print(f"  t_alpha reads t_beta c2: {'ok' if cross else 'denied'}")
    print(f"  t_beta reads t_alpha c1: {'ok' if cross2 else 'denied'}")
    print(f"  isolation checks 3, allowed 1, denied 2")
    assert own is not None and cross is None and cross2 is None

    print("\n== Conversation routing: bot to agent inbox to human team ==")
    p.open_conversation("conv1", "t_alpha", "u1")
    p.add_history("conv1", "user", "My order has not arrived")
    p.escalate("conv1", "agent", "Agent joined with full history")
    p.add_history("conv1", "agent", "I can see the delay, checking the depot")
    stage = p.escalate("conv1", "human", "Specialist joined with full history")
    hist = p.conversations["conv1"]["history"]
    print(f"  final stage {stage}, history entries {len(hist)}")
    for who, msg in hist:
        print(f"    {who}: {msg}")
    assert stage == "human" and len(hist) == 5

    print("\n== Role based access ==")
    checks = [
        ("admin", "approve_template", p.can("admin", "approve_template")),
        ("agent", "send", p.can("agent", "send")),
        ("agent", "approve_template", p.can("agent", "approve_template")),
        ("viewer", "send", p.can("viewer", "send")),
        ("viewer", "read", p.can("viewer", "read")),
        ("auditor", "view_audit", p.can("auditor", "view_audit")),
    ]
    for role, action, ok in checks:
        print(f"  {role} {action}: {'allowed' if ok else 'denied'}")
    allowed = sum(1 for _, _, ok in checks if ok)
    print(f"  RBAC checks 6, allowed {allowed}, denied {6 - allowed}")
    assert allowed == 4

    print("\n== Per tenant metrics, no cross tenant exposure ==")
    p.record_outcome("t_alpha", read=2, replied=1, resolved=1)
    ma = p.metrics["t_alpha"]; mb = p.metrics["t_beta"]
    print(f"  t_alpha sent {ma['sent']}, delivered {ma['delivered']}, read {ma['read']}, replied {ma['replied']}, resolved {ma['resolved']}")
    print(f"  t_beta sent {mb['sent']}, delivered {mb['delivered']}, read {mb['read']}, replied {mb['replied']}, resolved {mb['resolved']}")
    assert ma["sent"] == 3 and mb["sent"] == 0

    print("\n== Audit trail ==")
    print(f"  audit entries recorded {len(p.audit)}")
    for e in p.audit[:3]:
        print(f"    {e['actor']} {e['action']} tenant {e['tenant']}")
    print(f"  audit covers onboarding, templates, consent, sends, quality, webhooks, isolation and routing")
    assert len(p.audit) >= 20

    print("\n== Regional failure: degradation order ==")
    for step in degradation_order():
        print(f"  {step}")
    assert degradation_order()[0].startswith("1_queue_notifications")
    assert "never_send_marketing_to_opted_out" in degradation_order()[-1]

    print("\nALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
