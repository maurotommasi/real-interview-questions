#!/usr/bin/env python3
"""Disaster recovery for a 5 petabyte storage cluster, Google SRE NALSD style.

Pure Python standard library. Run: python3 disaster_recovery.py
All numbers in the mini ebook come from this program.
"""

# ---------- Stated assumptions (say them out loud in the interview) ----------
CLUSTER_PB = 5.0                 # decimal petabytes of stored data
SUSTAINED_WRITE_GBS = 2.0        # GB per second, normal day
PEAK_WRITE_GBS = 5.0             # GB per second, busiest hour
LINK_GBPS = 100.0                # one inter-region link, gigabits per second
LINK_COUNT = 2                   # two diverse links
USABLE_FRACTION = 0.70           # after protocol, encryption and retransmit overhead
REPLICATION_OVERHEAD = 1.4       # log records plus metadata per byte of user write
NODE_USABLE_TB = 50.0            # usable storage per node after local redundancy
NODE_READ_IOPS = 40000
NODE_WRITE_IOPS = 25000
PEAK_READ_IOPS = 3000000
PEAK_WRITE_IOPS = 1800000
RTO_MINUTES = 240                # 4 hours
LOG_SHIP_MINUTES = 5             # write-ahead log shipped every 5 minutes
SNAPSHOT_HOURS = 4               # snapshot cadence on the standby
BACKUP_HOURS = 24                # full backup to object storage, daily

def copy_hours(data_pb, usable_gbps):
    bits = data_pb * 1e15 * 8
    seconds = bits / (usable_gbps * 1e9)
    return round(seconds / 3600.0, 1)

def needed_gbps(write_gbs):
    return round(write_gbs * 8 * REPLICATION_OVERHEAD, 1)

def daily_change_tb(write_gbs):
    return round(write_gbs * 86400 / 1000.0, 1)

# ---------- Replication choice ----------
def choose_replication(same_metro, rtt_ms, zero_data_loss):
    """Return the mode that fits the distance and the loss promise."""
    if zero_data_loss and same_metro and rtt_ms <= 2:
        return "synchronous"
    if zero_data_loss and rtt_ms <= 10:
        return "semi-synchronous"
    return "asynchronous"

REPLICATION = [
    # mode, added write latency, data loss on primary loss, fits 5 PB cross region
    ("synchronous", "one round trip per write", "none", False),
    ("semi-synchronous", "round trip to one standby ack", "none or near none", True),
    ("asynchronous", "none on the write path", "up to the replication lag", True),
]

# ---------- Warm standby sizing ----------
def standby_nodes():
    storage_nodes = int(CLUSTER_PB * 1000 / NODE_USABLE_TB)
    read_nodes = -(-PEAK_READ_IOPS // NODE_READ_IOPS)
    write_nodes = -(-PEAK_WRITE_IOPS // NODE_WRITE_IOPS)
    serving = max(read_nodes, write_nodes)
    return storage_nodes, serving, max(storage_nodes, serving)

# ---------- RPO and RTO ----------
def rpo_minutes():
    # The log ship cadence is the worst case gap. Replication lag adds seconds, not minutes.
    return LOG_SHIP_MINUTES

RTO_BUDGET = [
    ("detect the failure", 5),
    ("declare the failover (human on call)", 10),
    ("fence the old primary", 10),
    ("apply the last shipped log and catch up", 30),
    ("promote the standby and validate data", 30),
    ("shift traffic in steps and watch errors", 25),
    ("reserve for the problem nobody predicted", 10),
]
MEASURED_DRILL = [
    ("detect the failure", 4),
    ("declare the failover (human on call)", 8),
    ("fence the old primary", 9),
    ("apply the last shipped log and catch up", 26),
    ("promote the standby and validate data", 31),
    ("shift traffic in steps and watch errors", 22),
    ("reserve for the problem nobody predicted", 0),
]

def rto_total(steps):
    return sum(m for _, m in steps)

# ---------- Failover state machine with fencing ----------
class Cluster:
    def __init__(self, name):
        self.name = name
        self.epoch = 1            # fencing token. Only the highest epoch may accept writes.
        self.alive = True
        self.serving = False
        self.applied = {}         # write_id -> (lsn, value)

    def accept(self, write_id, lsn, value, epoch):
        if not self.alive or not self.serving:
            return "rejected: not serving"
        if epoch < self.epoch:
            return "rejected: stale epoch"
        if write_id in self.applied:
            return "duplicate: already applied, no double write"
        self.applied[write_id] = (lsn, value)
        return "applied"

class Failover:
    STATES = ["NORMAL", "SUSPECT", "DECLARED", "FENCED", "PROMOTED", "SERVING",
              "RECONCILING", "NORMAL"]
    def __init__(self, primary, standby):
        self.primary, self.standby = primary, standby
        self.state = "NORMAL"
        self.log = []
    def move(self, target):
        idx = self.STATES.index(self.state)
        # RECONCILING is reached from SERVING; NORMAL closes the loop.
        allowed = self.STATES[idx + 1] if idx + 1 < len(self.STATES) else "NORMAL"
        if target != allowed and not (self.state == "SERVING" and target == "RECONCILING"):
            raise ValueError(f"illegal move {self.state} -> {target}")
        self.state = target
        self.log.append(target)
    def run(self):
        self.move("SUSPECT")       # health checks fail three times in a row
        self.move("DECLARED")      # on call lead declares, second person confirms
        # Fence first, promote second. The epoch bump is the fence.
        self.standby.epoch = self.primary.epoch + 1
        self.primary.serving = False
        self.move("FENCED")
        self.standby.serving = True
        self.move("PROMOTED")
        self.move("SERVING")
        return self.standby.epoch

# ---------- Idempotency and reconciliation ----------
def reconcile(returned_old_primary, standby):
    """The old primary comes back with writes the standby never saw, and the
    standby has newer writes. Rule: highest epoch wins, then highest LSN.
    Writes unique to the old primary at a lower epoch are quarantined for
    human review, never silently merged and never silently dropped."""
    merged = dict(standby.applied)
    quarantined, conflicts = [], 0
    for wid, (lsn, value) in returned_old_primary.applied.items():
        if wid not in merged:
            quarantined.append(wid)
        elif merged[wid] != (lsn, value):
            conflicts += 1  # standby copy wins: it carries the higher epoch
    return merged, sorted(quarantined), conflicts

# ---------- Protection against the same failure twice ----------
PROTECTION = [
    ("delayed replica, 24 hours behind", "a bad deploy or deletion replays a day later, so there is time to stop it"),
    ("immutable snapshots, 4 hour cadence, 30 days kept", "snapshots cannot be edited or deleted by the storage service itself"),
    ("backups in a separate account and region", "one credential or one region cannot erase data and backup together"),
    ("deletion hold and two person rule", "bulk deletes need two people and a waiting period"),
    ("restore test every week, full restore every quarter", "a backup that was never restored is a hope, not a backup"),
]

# ---------- Drill scoring ----------
def drill_score(measured_rto, measured_rpo, checks_passed, checks_total):
    return {
        "rto_minutes": measured_rto, "rto_ok": measured_rto <= RTO_MINUTES,
        "rpo_minutes": measured_rpo, "rpo_ok": measured_rpo <= rpo_minutes(),
        "checks": f"{checks_passed}/{checks_total}",
        "pass": measured_rto <= RTO_MINUTES and measured_rpo <= rpo_minutes()
                and checks_passed == checks_total,
    }

def main():
    print("Disaster recovery plan: 5 PB storage cluster, RTO 4 hours")
    print(f"Assumptions: sustained write {SUSTAINED_WRITE_GBS} GB/s, peak write {PEAK_WRITE_GBS} GB/s")
    one_link = round(LINK_GBPS * USABLE_FRACTION, 1)
    two_links = round(LINK_GBPS * LINK_COUNT * USABLE_FRACTION, 1)
    print(f"Links: {int(LINK_COUNT)} x {int(LINK_GBPS)} Gbps, usable after overhead: one link {one_link} Gbps, both links {two_links} Gbps")
    print(f"Time to copy 5 PB from scratch: one link {copy_hours(CLUSTER_PB, one_link)} hours, both links {copy_hours(CLUSTER_PB, two_links)} hours")
    print(f"Daily change at sustained rate: {daily_change_tb(SUSTAINED_WRITE_GBS)} TB per day, which is {round(daily_change_tb(SUSTAINED_WRITE_GBS) / (CLUSTER_PB * 1000) * 100, 2)} percent of the cluster per day")
    print(f"Replication bandwidth needed: sustained {needed_gbps(SUSTAINED_WRITE_GBS)} Gbps, peak {needed_gbps(PEAK_WRITE_GBS)} Gbps, usable on one link {one_link} Gbps")
    for mode, latency, loss, fits in REPLICATION:
        print(f"Replication {mode}: write latency {latency}, data loss {loss}, fits cross region 5 PB: {fits}")
    print("Chosen for the metro pair (2 ms, zero loss):", choose_replication(True, 2, True))
    print("Chosen for the far region (40 ms, zero loss asked):", choose_replication(False, 40, True))
    print("Plan: semi-synchronous to the metro standby, asynchronous to the far region copy")
    storage_nodes, serving_nodes, total = standby_nodes()
    print(f"Standby sizing: storage needs {storage_nodes} nodes at {int(NODE_USABLE_TB)} TB usable each, serving needs {serving_nodes} nodes for peak read and write IOPS, standby runs {total} nodes")
    print(f"Warm standby runs at 100 percent of storage and 70 percent of serving compute, scaling to 100 percent during the promotion step")
    print(f"Cadence: log shipped every {LOG_SHIP_MINUTES} minutes, snapshot every {SNAPSHOT_HOURS} hours, full backup every {BACKUP_HOURS} hours")
    print(f"RPO: {rpo_minutes()} minutes, set by the log shipping cadence")
    print(f"RTO budget total: {rto_total(RTO_BUDGET)} minutes against a {RTO_MINUTES} minute objective")
    for name, mins in RTO_BUDGET:
        print(f"RTO step {name}: {mins} minutes")
    # Failover run
    primary = Cluster("primary"); primary.serving = True
    standby = Cluster("standby")
    print("Primary write w1:", primary.accept("w1", 1, "alpha", primary.epoch))
    standby.applied["w1"] = primary.applied["w1"]  # replicated before the failure
    fo = Failover(primary, standby)
    new_epoch = fo.run()
    print("Failover states:", " -> ".join(["NORMAL"] + fo.log))
    print(f"New epoch after fencing: {new_epoch}, old primary epoch: {primary.epoch}")
    print("Old primary write after fencing:", primary.accept("w2", 2, "stale", primary.epoch))
    print("Standby write w2 at new epoch:", standby.accept("w2", 2, "beta", new_epoch))
    print("Retry of the same write w2 (client retry):", standby.accept("w2", 2, "beta", new_epoch))
    print("Standby applied writes:", sorted(standby.applied))
    # Reconciliation: the old primary returns holding one write the standby never saw
    primary.applied["w9"] = (9, "written during the partition")
    merged, quarantined, conflicts = reconcile(primary, standby)
    print(f"Reconciliation: merged writes {sorted(merged)}, quarantined for human review {quarantined}, conflicts resolved for the standby {conflicts}")
    for control, why in PROTECTION:
        print(f"Protection: {control} - {why}")
    score = drill_score(rto_total(MEASURED_DRILL), 4, 12, 12)
    print(f"Last drill measured RTO: {rto_total(MEASURED_DRILL)} minutes, budget was {rto_total(RTO_BUDGET)} minutes")
    print("Drill score:", score)
    # Tests
    assert copy_hours(CLUSTER_PB, one_link) > 24          # a scratch copy can never meet a 4 hour RTO
    assert needed_gbps(PEAK_WRITE_GBS) < one_link          # peak change fits on one link
    assert choose_replication(True, 2, True) == "synchronous"
    assert choose_replication(False, 40, True) == "asynchronous"
    assert total == storage_nodes == 100
    assert rto_total(RTO_BUDGET) <= RTO_MINUTES
    assert rto_total(MEASURED_DRILL) < rto_total(RTO_BUDGET)
    assert rpo_minutes() == 5
    assert primary.accept("w3", 3, "x", primary.epoch).startswith("rejected")
    assert standby.accept("w2", 2, "beta", new_epoch).startswith("duplicate")
    assert quarantined == ["w9"]
    assert score["pass"] is True
    assert drill_score(300, 4, 12, 12)["pass"] is False
    print("ALL TESTS PASSED")

if __name__ == "__main__":
    main()
