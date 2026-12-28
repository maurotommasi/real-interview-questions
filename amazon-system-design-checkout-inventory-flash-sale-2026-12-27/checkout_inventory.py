#!/usr/bin/env python3
"""Amazon storefront checkout and inventory, in miniature.

Pure Python standard library. Simulates the parts of a Prime Day scale
checkout system where correctness matters most:

  a read dominated catalog path split from a small, strict write path
  stock per SKU per fulfilment centre, with available and reserved
  counters, and a short time to live hold taken at checkout, not at
  add to cart
  a multi line basket reserved all or nothing, lines taken in a fixed
  sorted order so concurrent checkouts cannot deadlock
  checkout as a saga across inventory, payment, order and fulfilment,
  with an outbox for events
  payment failed (safe to retry) versus payment unknown (query before
  any retry, never charge twice)
  idempotency keys with in progress and completed states on checkout,
  payment and order calls
  cancellation and hold expiry returning reserved stock exactly once
  a flash sale with admission control, a virtual queue and precomputed
  catalog pages, without weakening the inventory rule
  continuous reconciliation of reservations, payments and orders

Run: python3 checkout_inventory.py
Ends with ALL TESTS PASSED when every rule holds.
"""

HOLD_TTL_S = 600          # a checkout hold lives for 10 minutes
READS_AVG_RPS = 20000     # catalog and search reads, average
READS_PEAK_RPS = 60000    # catalog and search reads, Prime Day peak
FLASH_BUYERS = 1000000
FLASH_UNITS = 10000
FLASH_WINDOW_S = 10
FLASH_ADMITTED = 20000    # admission control lets this many through


# ------------------------------------------------------------- inventory
class Inventory:
    """One row per (sku, fulfilment centre): available and reserved.

    The rule that must never break: available never goes below zero,
    and a unit is in exactly one state at a time. Reserving moves units
    from available to reserved. Confirming a sale removes them from
    reserved for good. Releasing a hold moves them back, exactly once.
    """

    def __init__(self):
        self.rows = {}          # (sku, fc) -> [available, reserved]
        self.holds = {}         # hold_id -> dict(lines, expires, state)

    def stock(self, sku, fc, qty):
        self.rows[(sku, fc)] = [qty, 0]

    def counters(self, sku, fc):
        a, r = self.rows[(sku, fc)]
        return a, r

    def reserve_basket(self, hold_id, lines, now_s):
        """Reserve every line, or none of them.

        lines is a list of (sku, fc, qty). Lines are taken in a fixed
        sorted order by (sku, fc), whatever order the basket arrived
        in. Two checkouts that want the same SKUs therefore always
        grab them in the same order, so neither can hold what the
        other needs in the opposite order: no deadlock cycle.
        Returns (ok, order_taken). On failure nothing is reserved.
        """
        ordered = sorted(lines, key=lambda x: (x[0], x[1]))
        for sku, fc, qty in lines:
            avail, _ = self.rows.get((sku, fc), [0, 0])
            if qty > avail:
                return False, [s for s, _, _ in ordered]
        for sku, fc, qty in ordered:
            self.rows[(sku, fc)][0] -= qty
            self.rows[(sku, fc)][1] += qty
        self.holds[hold_id] = {
            "lines": ordered, "expires": now_s + HOLD_TTL_S,
            "state": "held"}
        return True, [s for s, _, _ in ordered]

    def confirm(self, hold_id):
        """Payment succeeded and the order is placed: the reserved
        units leave the building. Reserved falls, available is
        unchanged, because the units were already taken out of
        available at reserve time."""
        hold = self.holds.get(hold_id)
        if not hold or hold["state"] != "held":
            return False
        for sku, fc, qty in hold["lines"]:
            self.rows[(sku, fc)][1] -= qty
        hold["state"] = "confirmed"
        return True

    def release(self, hold_id, reason):
        """Return a hold to available, exactly once.

        The state check is the whole trick: only a hold still in the
        held state can be released. A second cancel, or an expiry job
        running after a cancel, finds the state already changed and
        returns 0 units instead of returning the stock twice.
        """
        hold = self.holds.get(hold_id)
        if not hold or hold["state"] != "held":
            return 0
        returned = 0
        for sku, fc, qty in hold["lines"]:
            self.rows[(sku, fc)][0] += qty
            self.rows[(sku, fc)][1] -= qty
            returned += qty
        hold["state"] = reason
        return returned

    def expire_holds(self, now_s):
        """The expiry job: every held hold past its deadline is
        released. Returns total units returned."""
        total = 0
        for hold_id, hold in list(self.holds.items()):
            if hold["state"] == "held" and now_s >= hold["expires"]:
                total += self.release(hold_id, "expired")
        return total


# ------------------------------------------------------------ idempotency
class IdempotencyStore:
    """One record per idempotency key: in_progress, then completed
    with the stored result. A retry with the same key returns the
    stored result and does no new work. A duplicate that arrives
    while the first call is still running is told in_progress, so it
    waits instead of starting a second charge or a second order."""

    def __init__(self):
        self.records = {}

    def begin(self, key):
        if key in self.records:
            rec = self.records[key]
            if rec["state"] == "completed":
                return "completed", rec["result"]
            return "in_progress", None
        self.records[key] = {"state": "in_progress", "result": None}
        return "new", None

    def complete(self, key, result):
        self.records[key] = {"state": "completed", "result": result}
        return result


# ---------------------------------------------------------------- payment
class PaymentGateway:
    """A stand-in gateway with the two outcomes that matter.

    failed: the gateway says no, clearly. Nothing was charged, so a
    retry with a new attempt is safe.
    unknown: the request timed out and nobody knows if the charge
    landed. Retrying blind could charge twice. The only safe move is
    to query the gateway by payment reference first.
    """

    def __init__(self):
        self.charges = []       # (reference, amount) actually charged
        self.script = {}        # reference -> list of outcomes

    def set_script(self, reference, outcomes):
        self.script[reference] = list(outcomes)

    def charge(self, reference, amount):
        outcome = self.script[reference].pop(0) if self.script.get(reference) else "succeeded"
        if outcome == "failed":
            return "failed"
        if outcome == "succeeded":
            self.charges.append((reference, amount))
            return "succeeded"
        if outcome == "unknown_charged":
            self.charges.append((reference, amount))
            return "unknown"
        return "unknown"        # unknown_not_charged: nothing landed

    def query(self, reference):
        """Ask the gateway what really happened for this reference."""
        for ref, _amount in self.charges:
            if ref == reference:
                return "succeeded"
        return "not_found"


def pay_safely(gateway, store, key, reference, amount):
    """Charge with an idempotency key and the unknown rule.

    Returns (status, charges_made_by_this_call_chain_so_far)."""
    state, result = store.begin(key)
    if state == "completed":
        return result, len(gateway.charges)
    if state == "in_progress":
        return "in_progress", len(gateway.charges)
    outcome = gateway.charge(reference, amount)
    if outcome == "unknown":
        found = gateway.query(reference)
        if found == "succeeded":
            result = store.complete(key, "succeeded_after_query")
            return result, len(gateway.charges)
        outcome = gateway.charge(reference, amount)
        if outcome == "succeeded":
            result = store.complete(key, "succeeded_after_query_and_retry")
            return result, len(gateway.charges)
        result = store.complete(key, "failed_after_query")
        return result, len(gateway.charges)
    result = store.complete(key, outcome)
    return result, len(gateway.charges)


# ------------------------------------------------------------------- saga
class Outbox:
    """Events are written with the state change, then published by a
    relay. A crash after the state change cannot lose the event,
    because the event is already stored beside the state."""

    def __init__(self):
        self.events = []

    def add(self, name):
        self.events.append(name)


def run_checkout_saga(inv, gateway, store, outbox, basket_id, lines,
                      pay_key, pay_ref, amount, now_s):
    """Saga steps: reserve, pay, place order, hand to fulfilment.
    Each step that fails runs its compensation in reverse: a failed
    payment releases the hold, and the order is never placed."""
    state, prior = store.begin("checkout-" + basket_id)
    if state == "completed":
        return prior
    if state == "in_progress":
        return "in_progress"
    ok, _order = inv.reserve_basket("hold-" + basket_id, lines, now_s)
    if not ok:
        return store.complete("checkout-" + basket_id, "failed_no_stock")
    outbox.add("InventoryReserved")
    pay_status, _n = pay_safely(gateway, store, pay_key, pay_ref, amount)
    if pay_status not in ("succeeded", "succeeded_after_query",
                          "succeeded_after_query_and_retry"):
        inv.release("hold-" + basket_id, "released_payment_failed")
        outbox.add("InventoryReleased")
        outbox.add("CheckoutFailed")
        return store.complete("checkout-" + basket_id, "failed_payment")
    inv.confirm("hold-" + basket_id)
    outbox.add("PaymentSucceeded")
    outbox.add("OrderPlaced")
    outbox.add("FulfilmentRequested")
    return store.complete("checkout-" + basket_id, "order_placed")


# -------------------------------------------------------------- flash sale
def flash_sale(buyers, units, admitted):
    """Admission control in front of a flash sale.

    Every buyer can read a precomputed catalog page: no database read
    per buyer. Only the admitted slice reaches checkout. Inside
    checkout the normal inventory rule still runs, so exactly units
    are reserved, the next admitted buyers join the waitlist, and the
    rest stay in the virtual queue with a position. The queue changes
    who waits. It never changes how many units exist.
    """
    inv = Inventory()
    inv.stock("FLASH-1", "fc-east", units)
    reserved_buyers = 0
    waitlisted = 0
    for i in range(admitted):
        ok, _ = inv.reserve_basket(
            "flash-hold-%d" % i, [("FLASH-1", "fc-east", 1)], now_s=0)
        if ok:
            reserved_buyers += 1
        else:
            waitlisted += 1
    avail, res = inv.counters("FLASH-1", "fc-east")
    return {
        "pages_served": buyers,
        "admitted": admitted,
        "in_queue": buyers - admitted,
        "reserved": res,
        "available": avail,
        "sold_to": reserved_buyers,
        "waitlisted": waitlisted,
        "oversold": max(0, res - units),
    }


# ----------------------------------------------------------- reconciliation
def reconcile(inv, payments, orders):
    """Compare the three records that must agree.

    payments is a list of references that were charged. orders is a
    list of references with a placed order. Drift found here is a
    payment with no order, an order with no payment, and a reserved
    counter that does not match the sum of live holds. Returns the
    list of drift descriptions; an empty list means clean.
    """
    drift = []
    for ref in payments:
        if ref not in orders:
            drift.append("payment without order: " + ref)
    for ref in orders:
        if ref not in payments:
            drift.append("order without payment: " + ref)
    held_units = {}
    for hold in inv.holds.values():
        if hold["state"] == "held":
            for sku, fc, qty in hold["lines"]:
                held_units[(sku, fc)] = held_units.get((sku, fc), 0) + qty
    for key, (_a, reserved) in inv.rows.items():
        expected = held_units.get(key, 0)
        confirmed_gone = 0
        for hold in inv.holds.values():
            if hold["state"] == "confirmed":
                for sku, fc, qty in hold["lines"]:
                    if (sku, fc) == key:
                        confirmed_gone += qty
        # reserved counter should equal live held units; confirmed
        # units have already left reserved, so they are not expected
        if reserved != expected:
            drift.append(
                "reserved counter drift on %s/%s: counter %d, holds %d"
                % (key[0], key[1], reserved, expected))
    return drift


# ------------------------------------------------------------------- main
def main():
    print("Amazon checkout and inventory: Prime Day scale simulation")
    print(f"Catalog reads: {READS_AVG_RPS} per second average, "
          f"{READS_PEAK_RPS} at peak, served on the read path")
    print(f"Hold TTL at checkout: {HOLD_TTL_S} s, never at add to cart")

    print("\n== Reserve a multi line basket, all or nothing ==")
    inv = Inventory()
    inv.stock("SKU-A", "fc-east", 50)
    inv.stock("SKU-B", "fc-east", 20)
    inv.stock("SKU-C", "fc-east", 5)
    basket = [("SKU-B", "fc-east", 2), ("SKU-A", "fc-east", 3),
              ("SKU-C", "fc-east", 1)]
    ok, order = inv.reserve_basket("hold-1", basket, now_s=1000)
    print(f"  basket arrived in order B, A, C; lines taken in order: {order}")
    print(f"  reserved ok: {ok}")
    for sku in ("SKU-A", "SKU-B", "SKU-C"):
        a, r = inv.counters(sku, "fc-east")
        print(f"  {sku}: available {a}, reserved {r}")
    assert ok and order == ["SKU-A", "SKU-B", "SKU-C"]
    assert inv.counters("SKU-A", "fc-east") == (47, 3)

    print("\n== A basket that cannot be filled reserves nothing ==")
    ok2, _ = inv.reserve_basket(
        "hold-2", [("SKU-A", "fc-east", 2), ("SKU-C", "fc-east", 99)],
        now_s=1000)
    a_a, r_a = inv.counters("SKU-A", "fc-east")
    print(f"  basket with SKU-C x99: reserved ok: {ok2}")
    print(f"  SKU-A unchanged after the failed basket: available {a_a}, reserved {r_a}")
    assert not ok2 and (a_a, r_a) == (47, 3)

    print("\n== Never oversell ==")
    inv2 = Inventory()
    inv2.stock("SKU-X", "fc-west", 10)
    ok_a, _ = inv2.reserve_basket("h-a", [("SKU-X", "fc-west", 7)], now_s=0)
    ok_b, _ = inv2.reserve_basket("h-b", [("SKU-X", "fc-west", 5)], now_s=0)
    a, r = inv2.counters("SKU-X", "fc-west")
    print(f"  stock 10: reserve 7 ok {ok_a}, reserve 5 ok {ok_b}")
    print(f"  counters: available {a}, reserved {r}, total {a + r}")
    assert ok_a and not ok_b and a == 3 and r == 7

    print("\n== Hold expiry and cancellation return stock exactly once ==")
    returned = inv2.release("h-a", "cancelled")
    again = inv2.release("h-a", "cancelled")
    a, r = inv2.counters("SKU-X", "fc-west")
    print(f"  cancel of hold h-a returned {returned} units, second cancel returned {again}")
    print(f"  counters after cancel: available {a}, reserved {r}")
    assert returned == 7 and again == 0 and (a, r) == (10, 0)
    inv2.reserve_basket("h-c", [("SKU-X", "fc-west", 4)], now_s=0)
    expired = inv2.expire_holds(now_s=HOLD_TTL_S + 1)
    expired2 = inv2.expire_holds(now_s=HOLD_TTL_S + 2)
    a, r = inv2.counters("SKU-X", "fc-west")
    print(f"  hold h-c of 4 units expired after {HOLD_TTL_S} s: returned {expired}, "
          f"second expiry run returned {expired2}")
    print(f"  counters after expiry: available {a}, reserved {r}")
    assert expired == 4 and expired2 == 0 and (a, r) == (10, 0)

    print("\n== Idempotent checkout: a duplicate buys once ==")
    store = IdempotencyStore()
    state, _ = store.begin("checkout-dup-1")
    print(f"  first call with key checkout-dup-1: {state}")
    store.complete("checkout-dup-1", "order_placed")
    state2, result2 = store.begin("checkout-dup-1")
    print(f"  duplicate call with the same key: {state2}, result {result2}, no new work done")
    assert state2 == "completed" and result2 == "order_placed"
    store.begin("checkout-slow-1")
    state3, _ = store.begin("checkout-slow-1")
    print(f"  duplicate while the first call is still running: {state3}")
    assert state3 == "in_progress"

    print("\n== Payment failed is safe to retry, unknown is not ==")
    gw = PaymentGateway()
    gw.set_script("pay-fail", ["failed", "succeeded"])
    s1, _ = pay_safely(gw, IdempotencyStore(), "k-fail-1", "pay-fail", 4200)
    s2, n2 = pay_safely(gw, IdempotencyStore(), "k-fail-2", "pay-fail", 4200)
    print(f"  failed attempt: {s1}, retry with a new attempt: {s2}, total charges {n2}")
    assert s1 == "failed" and s2 == "succeeded" and n2 == 1
    gw2 = PaymentGateway()
    gw2.set_script("pay-unknown", ["unknown_charged"])
    s3, n3 = pay_safely(gw2, IdempotencyStore(), "k-unk-1", "pay-unknown", 9900)
    print(f"  unknown outcome: queried first, result {s3}, total charges {n3}")
    print("  no blind retry was made, so the customer was not charged twice")
    assert s3 == "succeeded_after_query" and n3 == 1
    gw3 = PaymentGateway()
    gw3.set_script("pay-unknown2", ["unknown_not_charged", "succeeded"])
    s4, n4 = pay_safely(gw3, IdempotencyStore(), "k-unk-2", "pay-unknown2", 1500)
    print(f"  unknown, query says not charged, then retry: {s4}, total charges {n4}")
    assert s4 == "succeeded_after_query_and_retry" and n4 == 1

    print("\n== Checkout saga: success, then a compensated failure ==")
    inv3 = Inventory()
    inv3.stock("SKU-A", "fc-east", 50)
    gw4 = PaymentGateway()
    gw4.set_script("pay-ok", ["succeeded"])
    outbox = Outbox()
    res = run_checkout_saga(inv3, gw4, IdempotencyStore(), outbox, "saga-1",
                            [("SKU-A", "fc-east", 2)], "k-saga-1", "pay-ok",
                            3000, now_s=0)
    a, r = inv3.counters("SKU-A", "fc-east")
    print(f"  saga success: {res}, SKU-A available {a}, reserved {r}")
    print(f"  outbox events: {outbox.events}")
    assert res == "order_placed" and (a, r) == (48, 0)
    assert len(outbox.events) == 4
    gw5 = PaymentGateway()
    gw5.set_script("pay-bad", ["failed"])
    outbox2 = Outbox()
    res2 = run_checkout_saga(inv3, gw5, IdempotencyStore(), outbox2, "saga-2",
                             [("SKU-A", "fc-east", 2)], "k-saga-2", "pay-bad",
                             3000, now_s=0)
    a, r = inv3.counters("SKU-A", "fc-east")
    print(f"  saga with payment failed: {res2}, stock restored, SKU-A available {a}, reserved {r}")
    print(f"  outbox events: {outbox2.events}")
    assert res2 == "failed_payment" and (a, r) == (48, 0)

    print("\n== Flash sale: 1 million buyers, 10000 units, 10 seconds ==")
    fs = flash_sale(FLASH_BUYERS, FLASH_UNITS, FLASH_ADMITTED)
    print(f"  precomputed catalog pages served: {fs['pages_served']}")
    print(f"  admitted to checkout: {fs['admitted']}, held in virtual queue: {fs['in_queue']}")
    print(f"  units reserved: {fs['reserved']}, buyers who got a unit: {fs['sold_to']}")
    print(f"  admitted buyers waitlisted: {fs['waitlisted']}, oversold: {fs['oversold']}")
    print(f"  rate the queue absorbs: {FLASH_BUYERS // FLASH_WINDOW_S} buyers per second "
          f"for {FLASH_WINDOW_S} s, checkout sees {fs['admitted']} in total")
    assert fs["reserved"] == FLASH_UNITS and fs["oversold"] == 0
    assert fs["waitlisted"] == FLASH_ADMITTED - FLASH_UNITS

    print("\n== Reconciliation finds drift, then a clean run ==")
    inv4 = Inventory()
    inv4.stock("SKU-A", "fc-east", 50)
    inv4.reserve_basket("hold-r1", [("SKU-A", "fc-east", 3)], now_s=0)
    clean = reconcile(inv4, payments=[], orders=[])
    print(f"  clean check, one live hold and no payments or orders: drift {clean}")
    assert clean == []
    inv4.rows[("SKU-A", "fc-east")][1] += 2   # injected counter drift
    drift = reconcile(inv4, payments=["pay-orphan"], orders=[])
    print(f"  injected drift found: {len(drift)} problems")
    for d in drift:
        print(f"    {d}")
    assert len(drift) == 2
    inv4.rows[("SKU-A", "fc-east")][1] -= 2   # repair: recount from holds
    fixed = reconcile(inv4, payments=[], orders=[])
    print(f"  after repair, drift: {fixed}")
    assert fixed == []

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
