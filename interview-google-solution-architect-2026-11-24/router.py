"""Multi region AI inference router, interview solution.

Routes each request to the cheapest healthy region that meets the
latency budget and the customer's residency rules, fails over on
errors, removes a region after repeated errors, caps spend per
customer, and records every decision as a route event.
Standard library only.

Pricing: a region charges cost_per_1k dollars per 1000 billed units.
A request carries its billed units (in production, the token count
of prompt plus answer), so cost = cost_per_1k * units / 1000.
"""
import hashlib
import time
from dataclasses import dataclass, field

ERROR_LIMIT = 2  # errors in a row before a region leaves rotation


@dataclass
class Region:
    name: str
    latency_ms: int
    cost_per_1k: float
    healthy: bool = True
    errors: int = 0


@dataclass
class Request:
    request_id: str
    customer: str
    prompt: str
    units: int
    max_latency_ms: int
    budget: float
    allowed_regions: tuple = ()  # empty means every region is allowed


@dataclass
class RouteEvent:
    ts: float
    request_id: str
    customer: str
    region: str
    kind: str
    detail: str


@dataclass
class Router:
    regions: list
    spent_by_customer: dict = field(default_factory=dict)
    events: list = field(default_factory=list)

    def log(self, req, region, kind, detail):
        self.events.append(RouteEvent(time.time(), req.request_id,
                                      req.customer, region, kind, detail))

    def spent(self, customer):
        return self.spent_by_customer.get(customer, 0.0)

    def price(self, region, req):
        return region.cost_per_1k * req.units / 1000

    def candidates(self, req):
        ok = [r for r in self.regions
              if r.healthy and r.latency_ms <= req.max_latency_ms
              and (not req.allowed_regions or r.name in req.allowed_regions)]
        return sorted(ok, key=lambda r: r.cost_per_1k)

    def serve(self, req, fail_regions=()):
        for region in self.candidates(req):
            cost = self.price(region, req)
            if self.spent(req.customer) + cost > req.budget:
                self.log(req, region.name, "budget_block",
                         "customer cap reached")
                return {"status": "budget_blocked", "region": None}
            if region.name in fail_regions:
                region.errors += 1
                if region.errors >= ERROR_LIMIT:
                    region.healthy = False
                self.log(req, region.name, "failover",
                         "region error %d, trying next" % region.errors)
                continue
            region.errors = 0  # a success breaks the run of errors
            self.spent_by_customer[req.customer] = self.spent(req.customer) + cost
            digest = hashlib.sha256(req.prompt.encode()).hexdigest()[:12]
            self.log(req, region.name, "served", "output hash " + digest)
            return {"status": "served", "region": region.name,
                    "cost": round(cost, 4)}
        self.log(req, "", "no_route",
                 "no healthy region in latency budget")
        return {"status": "no_route", "region": None}

    def report(self):
        return {"spent_total": round(sum(self.spent_by_customer.values()), 4),
                "spent_by_customer": {k: round(v, 4) for k, v in
                                      sorted(self.spent_by_customer.items())},
                "events": len(self.events),
                "healthy": [r.name for r in self.regions if r.healthy],
                "unhealthy": [r.name for r in self.regions if not r.healthy]}
