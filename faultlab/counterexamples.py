"""Failing counterexamples preserved as regression fixtures.

A verification harness that has never been shown to fail is worthless. Each
class here deliberately breaks one documented guarantee; the scenario runners
below drive the SAME schedule through both the correct model and the broken
one, and faultlab.invariants must report zero violations for the correct
model and the expected violation family for the broken one. The expected
signatures are frozen under faultlab/fixtures/counterexamples/ so a future
change that weakens the checker (or the guarantee) turns a test red.

These broken models exist ONLY to test detection power. They are never used
to produce evidence about the real queue, and they are not the system under
test — the system under test is model.Queue, grounded in V001__queue.sql.
"""

from __future__ import annotations

from .model import Clock, Queue
from .scenarios import (
    BACKOFF_MS,
    ScenarioResult,
    WorkerActor,
    claim_and_perform,
    perform_attempt,
    quiesce,
)


class NoFenceModel(Queue):
    """BROKEN: guarded operations skip the fence (fl_guard, V001__queue.sql
    L30-35). A stale worker can publish and acknowledge after losing its
    lease — the exact defect the fencing token prevents."""

    def fl_guard(self, job_id: str, worker: str, token: int) -> bool:
        return True  # deliberately no ownership / token / expiry check


class NoDedupModel(Queue):
    """BROKEN: the recipient has no unique inbox key (fl_deliver,
    V001__queue.sql L75-84). Every delivery attempt records a fresh effect
    instead of being suppressed."""

    def fl_deliver(self, job_id: str) -> bool:
        intent = self.outbox.get(job_id)
        if intent is None:
            return False
        self.effects[job_id] = {"payload": intent["payload"],
                                "recorded_at": self.clock.now()}
        self.journal.append(
            self.clock, job_id, intent["token"], "EFFECT_RECORDED",
            "Recipient checked its unique inbox key",
        )
        return True


def stale_fencing_violation(seed: int, factory=Queue) -> ScenarioResult:
    """A job dead-letters (max_attempts=1, no intent); its stalled worker then
    wakes as a zombie and attempts publish + acknowledge with the stale token.
    Correct model: the fence rejects both, the job stays dead-lettered.
    NoFenceModel: the zombie resurrects the dead-lettered job."""
    clock = Clock()
    q = factory(clock)
    result = ScenarioResult("stale_fencing_violation", seed, q)
    job, _ = q.enqueue("audit", "key-fence",
                       {"message": "fence", "fault": "none", "work_ms": 10},
                       "corr-fence", max_attempts=1)
    slow = WorkerActor("worker-fence-slow", lease_ms=100)
    q.fl_claim(slow.owner, slow.lease_ms)
    q.fl_start(job.id, slow.owner, job.lease_version)
    clock.advance(150)          # the short lease expires
    q.fl_reap(BACKOFF_MS)       # LEASE_EXPIRED + fl_retry -> DEAD_LETTER
    perform_attempt(q, clock, result, job, slow, zombie=True)
    quiesce(q, clock, result)
    return result


def duplicate_effect_violation(seed: int, factory=Queue) -> ScenarioResult:
    """One intent delivered three times. Correct model: one EFFECT_RECORDED
    plus suppression. NoDedupModel: three EFFECT_RECORDED events."""
    clock = Clock()
    q = factory(clock)
    result = ScenarioResult("duplicate_effect_violation", seed, q)
    job, _ = q.enqueue("audit", "key-dedup",
                       {"message": "dedup", "fault": "duplicate_delivery",
                        "work_ms": 10}, "corr-dedup")
    worker = WorkerActor("worker-dedup")
    claim_and_perform(q, clock, result, worker)  # publishes, delivers twice
    q.fl_deliver(job.id)                          # a third recipient call
    quiesce(q, clock, result)
    return result


# (scenario, broken model, invariants that MUST fire on the broken model)
COUNTEREXAMPLES = {
    "stale_fencing_violation": (stale_fencing_violation, NoFenceModel,
                                {"terminal_absorbing"}),
    "duplicate_effect_violation": (duplicate_effect_violation, NoDedupModel,
                                   {"effect_dedup"}),
}


def run_counterexamples(seed: int) -> dict:
    """Run every counterexample against the correct and the broken model.

    Returns a report with, per counterexample: the correct model's violations
    (must be empty) and the broken model's violations (must include at least
    one of the expected invariant names). This is the detection-power proof.
    """
    from .invariants import check_queue

    report = {}
    for name, (scenario, broken, expected) in COUNTEREXAMPLES.items():
        correct = scenario(seed, Queue)
        broken_result = scenario(seed, broken)
        correct_v = [v.to_dict() for v in check_queue(correct.queue)]
        broken_v = [v.to_dict() for v in check_queue(broken_result.queue)]
        broken_families = {v["invariant"] for v in broken_v}
        report[name] = {
            "correct_model_violations": correct_v,
            "broken_model_violations": broken_v,
            "expected_violation_families": sorted(expected),
            "detection": {
                "correct_clean": not correct_v,
                "broken_detected": bool(broken_families & expected),
                "broken_families": sorted(broken_families),
            },
        }
    return report
