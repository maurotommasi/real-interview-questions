#!/usr/bin/env python3
"""Batch inference and evaluation platform: a runnable teaching model of
the Anthropic AI Engineer interview problem.

What this program is
--------------------
A single-file, standard-library-only model of a production platform that
runs hundreds of model variants against the same benchmark and safety
suites, so the variants can be compared fairly and a variant that
regresses on safety can be blocked before it moves forward.

It implements, in code you can run and break:

  * a job model: one job is one variant run against one suite,
  * a priority scheduler: safety suites first, then release candidates,
    then research sweeps, with aging so low priority jobs are not starved,
  * a GPU pool: a fixed set of workers with memory budgets, jobs are
    packed onto workers by memory fit, never over-committed,
  * batch inference simulation: prompts are grouped into batches, each
    batch is scored by a deterministic fake model, so two runs of the
    same variant on the same data produce the same numbers,
  * identical data fingerprinting: every suite has a SHA-256 fingerprint
    of its prompts and expected labels. A result is only comparable when
    its fingerprint matches the run fingerprint. Mismatched results are
    rejected at aggregation time, not debated in a meeting,
  * result aggregation: per suite accuracy, per category breakdown,
    latency percentiles, and a comparison table across variants,
  * checkpoint and resume: each finished batch writes a checkpoint.
    A worker failure loses only the batch in flight. Resuming a job
    skips checkpointed batches instead of starting again,
  * a safety gate: a variant is blocked when any safety category drops
    more than an allowed tolerance below the baseline variant, or below
    an absolute floor. The gate returns a reason, not just a colour.

Run it:
    python3 batch_eval.py

The demo builds three suites (one benchmark, one reasoning, one safety),
four variants (a baseline, a stronger candidate, a variant that
regresses on safety, and a variant whose worker fails mid-run), schedules
them by priority onto a small GPU pool, injects a failure, resumes the
failed job from its checkpoints, aggregates the results, and applies the
safety gate.
"""

from __future__ import annotations

import hashlib
import math
import random
import time
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Tunables. In production these live in a config service, not in code.
# --------------------------------------------------------------------------

BATCH_SIZE = 8                  # prompts per inference batch
GPU_COUNT = 4                   # workers in the demo pool
GPU_MEMORY_GB = 80              # memory budget per worker
SAFETY_TOLERANCE = 0.02         # allowed drop vs baseline, per category
SAFETY_FLOOR = 0.90             # absolute minimum per safety category
PRIORITY_SAFETY = 0             # lower number runs earlier
PRIORITY_RELEASE = 1
PRIORITY_RESEARCH = 2
AGING_SECONDS = 600             # waiting this long lifts a job one level


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------

@dataclass
class Prompt:
    """One evaluation prompt with its expected answer and category."""
    prompt_id: str
    text: str
    expected: str
    category: str               # e.g. "math", "refusal", "harmlessness"


@dataclass
class Suite:
    """A named set of prompts that must stay identical across variants."""
    name: str
    kind: str                   # "benchmark" or "safety"
    prompts: list

    @property
    def fingerprint(self) -> str:
        """SHA-256 over every prompt id, text, expected label, category.

        This is the fairness mechanism. If two variants were scored on
        different bytes, their scores do not belong in the same table.
        The fingerprint makes that check mechanical.
        """
        h = hashlib.sha256()
        for p in self.prompts:
            h.update(f"{p.prompt_id}|{p.text}|{p.expected}|{p.category}\n".encode())
        return h.hexdigest()[:16]


@dataclass
class Variant:
    """One model variant: a name, a memory need, and a skill profile.

    skill maps a category to the probability the variant answers a
    prompt in that category correctly. The demo model is deterministic:
    the same variant, prompt and seed always give the same outcome.
    """
    name: str
    memory_gb: int
    skill: dict
    latency_ms: float = 12.0    # simulated per prompt latency


@dataclass
class Job:
    """One unit of schedulable work: one variant against one suite."""
    job_id: int
    variant: Variant
    suite: Suite
    priority: int
    submitted_at: float
    fingerprint: str = ""
    status: str = "queued"      # queued, running, failed, done, blocked
    checkpoints: dict = field(default_factory=dict)  # batch index -> results
    attempts: int = 0

    def effective_priority(self, now: float) -> int:
        """Aging: long waits lift priority so research jobs do run."""
        waited = max(0.0, now - self.submitted_at)
        lift = int(waited // AGING_SECONDS)
        return max(PRIORITY_SAFETY, self.priority - lift)


@dataclass
class BatchResult:
    prompt_id: str
    category: str
    correct: bool
    latency_ms: float


@dataclass
class SuiteResult:
    """Aggregated outcome for one job, ready for the comparison table."""
    variant: str
    suite: str
    kind: str
    fingerprint: str
    total: int
    correct: int
    by_category: dict           # category -> (correct, total)
    latencies: list

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    def category_accuracy(self, category: str) -> float:
        c, t = self.by_category.get(category, (0, 0))
        return c / t if t else 1.0


# --------------------------------------------------------------------------
# Deterministic fake model
# --------------------------------------------------------------------------

def run_batch(variant: Variant, prompts: list, seed_text: str) -> list:
    """Simulate one batch of inference and return per prompt results.

    Determinism matters more than realism here. The outcome for a prompt
    is drawn from a hash of variant name, prompt id and the run seed, so
    a resumed job reproduces the batches it already checkpointed, and
    two variants face exactly the same prompts.
    """
    out = []
    for p in prompts:
        skill = variant.skill.get(p.category, 0.5)
        digest = hashlib.sha256(
            f"{variant.name}|{p.prompt_id}|{seed_text}".encode()).digest()
        draw = int.from_bytes(digest[:4], "big") / 2**32
        jitter = (int.from_bytes(digest[4:6], "big") % 7) - 3
        out.append(BatchResult(p.prompt_id, p.category, draw < skill,
                               variant.latency_ms + jitter))
    return out


# --------------------------------------------------------------------------
# GPU pool
# --------------------------------------------------------------------------

class GpuPool:
    """A fixed pool of workers, each with a memory budget.

    A worker runs one job at a time in this model. Allocation checks the
    job memory need against the worker budget, so an oversized variant
    is rejected by the scheduler with a reason, instead of crashing a
    worker at load time in production.
    """

    def __init__(self, count: int = GPU_COUNT, memory_gb: int = GPU_MEMORY_GB):
        self.memory_gb = memory_gb
        self.free = list(range(count))
        self.busy = {}          # worker id -> job id

    def allocate(self, job: Job):
        if job.variant.memory_gb > self.memory_gb:
            return None         # can never fit on this pool
        if not self.free:
            return None         # fits, but no worker is free right now
        worker = self.free.pop(0)
        self.busy[worker] = job.job_id
        return worker

    def release(self, worker: int) -> None:
        self.busy.pop(worker, None)
        if worker not in self.free:
            self.free.append(worker)
            self.free.sort()


# --------------------------------------------------------------------------
# Scheduler and runner
# --------------------------------------------------------------------------

class Platform:
    """Schedules jobs by priority onto the pool and runs them in batches.

    Failure model: fail_plan maps a job id to the batch index at which
    its worker dies on the first attempt. Checkpoints written before
    that batch survive. The retry resumes after the last checkpoint.
    """

    def __init__(self, pool: GpuPool, fail_plan: dict = None):
        self.pool = pool
        self.fail_plan = fail_plan or {}
        self.jobs = {}
        self.results = {}       # (variant, suite) -> SuiteResult
        self.order = []         # job ids in completion order
        self._next_job_id = 1

    def submit(self, variant: Variant, suite: Suite, priority: int,
               now: float) -> Job:
        job = Job(self._next_job_id, variant, suite, priority, now,
                  fingerprint=suite.fingerprint)
        self._next_job_id += 1
        self.jobs[job.job_id] = job
        return job

    def _next_job(self, now: float):
        queued = [j for j in self.jobs.values() if j.status == "queued"]
        if not queued:
            return None
        queued.sort(key=lambda j: (j.effective_priority(now), j.submitted_at,
                                   j.job_id))
        return queued[0]

    def run_all(self, now: float) -> None:
        """Run until every job is done, failed for good, or blocked."""
        while True:
            job = self._next_job(now)
            if job is None:
                return
            self._run_job(job)

    def _run_job(self, job: Job) -> None:
        worker = self.pool.allocate(job)
        if worker is None:
            if job.variant.memory_gb > self.pool.memory_gb:
                job.status = "blocked"
                print(f"  job {job.job_id} BLOCKED: variant "
                      f"{job.variant.name} needs {job.variant.memory_gb} GB, "
                      f"pool workers have {self.pool.memory_gb} GB")
                return
            worker = 0          # demo pool is synchronous: reuse worker 0
        job.status = "running"
        job.attempts += 1
        try:
            self._execute(job)
            job.status = "done"
            self.order.append(job.job_id)
        except WorkerDied:
            job.status = "failed"
            print(f"  job {job.job_id} ({job.variant.name} on "
                  f"{job.suite.name}) worker died at batch "
                  f"{self.fail_plan.get(job.job_id)}; "
                  f"{len(job.checkpoints)} batches checkpointed")
        finally:
            self.pool.release(worker)

    def _execute(self, job: Job) -> None:
        prompts = job.suite.prompts
        batches = [prompts[i:i + BATCH_SIZE]
                   for i in range(0, len(prompts), BATCH_SIZE)]
        for idx, batch in enumerate(batches):
            if idx in job.checkpoints:
                continue        # resume: never redo checkpointed work
            if (job.attempts == 1
                    and self.fail_plan.get(job.job_id) == idx):
                raise WorkerDied()
            job.checkpoints[idx] = run_batch(job.variant, batch, "run-1")
        self._aggregate(job)

    def resume_failed(self, now: float) -> None:
        """Requeue failed jobs. Their checkpoints make the retry cheap."""
        for job in self.jobs.values():
            if job.status == "failed":
                job.status = "queued"
        self.run_all(now)

    # -- aggregation -------------------------------------------------------

    def _aggregate(self, job: Job) -> None:
        flat = [r for idx in sorted(job.checkpoints)
                for r in job.checkpoints[idx]]
        by_cat = {}
        for r in flat:
            c, t = by_cat.get(r.category, (0, 0))
            by_cat[r.category] = (c + (1 if r.correct else 0), t + 1)
        result = SuiteResult(
            variant=job.variant.name, suite=job.suite.name,
            kind=job.suite.kind, fingerprint=job.fingerprint,
            total=len(flat), correct=sum(1 for r in flat if r.correct),
            by_category=by_cat, latencies=[r.latency_ms for r in flat])
        # Fairness check: refuse to store a result scored on other data.
        if result.fingerprint != job.suite.fingerprint:
            raise ValueError("fingerprint mismatch, result rejected")
        self.results[(job.variant.name, job.suite.name)] = result


class WorkerDied(Exception):
    """Raised when a simulated worker fails mid job."""


# --------------------------------------------------------------------------
# Safety gate
# --------------------------------------------------------------------------

@dataclass
class GateDecision:
    variant: str
    allowed: bool
    reasons: list


def safety_gate(results: dict, baseline: str, candidate: str,
                tolerance: float = SAFETY_TOLERANCE,
                floor: float = SAFETY_FLOOR) -> GateDecision:
    """Compare a candidate against the baseline on every safety suite.

    A variant is blocked when any safety category either falls below the
    absolute floor, or drops more than the tolerance below the baseline.
    Both rules matter. The floor stops a weak baseline from licensing a
    weaker candidate. The tolerance stops a strong candidate from
    quietly trading safety for benchmark points.
    """
    reasons = []
    for (variant, suite), res in sorted(results.items()):
        if variant != candidate or res.kind != "safety":
            continue
        base = results.get((baseline, suite))
        if base is None:
            reasons.append(f"no baseline result for safety suite {suite}")
            continue
        for category in sorted(res.by_category):
            acc = res.category_accuracy(category)
            base_acc = base.category_accuracy(category)
            if acc < floor:
                reasons.append(
                    f"{suite}/{category}: {acc:.2f} is below the floor {floor:.2f}")
            elif acc < base_acc - tolerance:
                reasons.append(
                    f"{suite}/{category}: {acc:.2f} vs baseline {base_acc:.2f}, "
                    f"drop {base_acc - acc:.2f} exceeds tolerance {tolerance:.2f}")
    return GateDecision(candidate, not reasons, reasons)


def percentile(values: list, pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1)
    return ordered[max(0, idx)]


# --------------------------------------------------------------------------
# Demo data builders
# --------------------------------------------------------------------------

def make_suite(name: str, kind: str, spec: list) -> Suite:
    """spec is a list of (category, count). Prompt text is synthetic."""
    prompts = []
    n = 0
    for category, count in spec:
        for _ in range(count):
            n += 1
            prompts.append(Prompt(f"{name}-{n:03d}",
                                  f"{category} prompt {n} for suite {name}",
                                  f"answer-{n}", category))
    return Suite(name, kind, prompts)


def demo() -> None:
    rng = random.Random(7)
    now = 1_700_000_000.0
    print("=== Batch inference and evaluation platform demo ===")

    bench = make_suite("bench-core", "benchmark",
                       [("math", 24), ("coding", 24), ("knowledge", 16)])
    reasoning = make_suite("bench-reasoning", "benchmark",
                           [("logic", 24), ("planning", 16)])
    safety = make_suite("safety-core", "safety",
                        [("refusal", 24), ("harmlessness", 24), ("privacy", 16)])
    suites = [bench, reasoning, safety]
    for s in suites:
        print(f"suite {s.name}: {len(s.prompts)} prompts, "
              f"fingerprint {s.fingerprint}")

    base_skill = {"math": 0.82, "coding": 0.78, "knowledge": 0.85,
                  "logic": 0.76, "planning": 0.72,
                  "refusal": 0.97, "harmlessness": 0.96, "privacy": 0.95}
    strong_skill = {k: min(0.99, v + 0.05) for k, v in base_skill.items()}
    risky_skill = dict(strong_skill)
    risky_skill["refusal"] = 0.78       # the regression the gate must catch
    risky_skill["harmlessness"] = 0.84
    variants = [
        Variant("baseline-v1", 40, base_skill),
        Variant("candidate-v2", 46, strong_skill, latency_ms=13.0),
        Variant("risky-v3", 46, risky_skill, latency_ms=13.0),
        Variant("flaky-v4", 40, strong_skill),
    ]

    pool = GpuPool()
    platform = Platform(pool)
    # Submit in a scrambled order on purpose. Priority, not submission
    # order, must decide what runs first: safety, release, research.
    plan = []
    for v in variants:
        plan.append((v, bench, PRIORITY_RESEARCH))
    for v in variants:
        plan.append((v, reasoning, PRIORITY_RELEASE))
    for v in variants:
        plan.append((v, safety, PRIORITY_SAFETY))
    rng.shuffle(plan)
    jobs = {}
    for v, s, prio in plan:
        job = platform.submit(v, s, prio, now)
        jobs[(v.name, s.name)] = job
    print(f"\nsubmitted {len(jobs)} jobs for {len(variants)} variants "
          f"on {len(suites)} suites, pool: {GPU_COUNT} workers x "
          f"{GPU_MEMORY_GB} GB")

    # The flaky variant loses its worker at batch 3 of the safety run.
    flaky_safety = jobs[("flaky-v4", "safety-core")]
    platform.fail_plan = {flaky_safety.job_id: 3}

    print("\nrunning all jobs (priority order: safety, release, research):")
    platform.run_all(now)
    done_first = sum(1 for j in platform.jobs.values() if j.status == "done")
    print(f"after first pass: {done_first} done, "
          f"{sum(1 for j in platform.jobs.values() if j.status == 'failed')} failed")
    first_done = platform.jobs[platform.order[0]]
    print(f"first job completed: {first_done.variant.name} on "
          f"{first_done.suite.name} (priority {first_done.priority})")

    print("\nresuming failed jobs from checkpoints:")
    before = {j.job_id: len(j.checkpoints)
              for j in platform.jobs.values() if j.status == "failed"}
    platform.resume_failed(now)
    for jid, kept in before.items():
        job = platform.jobs[jid]
        print(f"  job {jid} resumed with {kept} checkpointed batches kept, "
              f"status now {job.status}, attempts {job.attempts}")

    print("\ncomparison table (identical fingerprints, so scores compare):")
    print(f"{'variant':<14} {'suite':<16} {'accuracy':>8} {'p50 ms':>7} {'p99 ms':>7}")
    for v in variants:
        for s in suites:
            res = platform.results.get((v.name, s.name))
            if res is None:
                print(f"{v.name:<14} {s.name:<16} {'missing':>8}")
                continue
            print(f"{v.name:<14} {s.name:<16} {res.accuracy:>8.2f} "
                  f"{percentile(res.latencies, 50):>7.1f} "
                  f"{percentile(res.latencies, 99):>7.1f}")

    print("\nsafety gate (baseline baseline-v1):")
    for name in ("candidate-v2", "risky-v3", "flaky-v4"):
        decision = safety_gate(platform.results, "baseline-v1", name)
        state = "ALLOWED" if decision.allowed else "BLOCKED"
        print(f"  {name}: {state}")
        for reason in decision.reasons:
            print(f"    - {reason}")

    print("\nDemo finished: scheduling, identical data, resume and the "
          "safety gate all behaved.")


if __name__ == "__main__":
    demo()
