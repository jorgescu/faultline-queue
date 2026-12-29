"""Seeded fault-injection schedules over the deterministic queue model.

Every scenario below mirrors a row of docs/failures.md and drives
faultlab.model through explicit, reproducible action sequences. Worker
behaviour follows Worker.java: step() = reap -> dispatchOne -> claim ->
fl_start -> perform(); perform() implements the seven injected fault kinds
and the transaction boundaries that guarantees.md documents.

Determinism rules:
* All randomness comes from an explicit random.Random(seed); no wall-clock,
  no threads, no hash randomisation. The same seed always yields the same
  journals, action traces and invariant reports.
* Concurrency is modelled by a serialised scheduler: the simulated database
  clock advances only forward and interleavings are explicit actions, so a
  crash/ack race is a recorded schedule, not a probabilistic accident.
* The action trace (every claim, guard decision, transaction outcome, reap
  and delivery) is preserved in the result for the observability
  layer; the attempts journal stays the database-shaped record alone.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .model import TERMINAL, Clock, Job, Queue

LEASE_MS = 550   # tests/integration.py L71: LEASE_MS=550
BACKOFF_MS = 40  # tests/integration.py L71: BACKOFF_MS=40


@dataclass
class WorkerActor:
    """A worker process identity (Worker.java: owner = random UUID)."""

    owner: str
    lease_ms: int = LEASE_MS
    backoff_ms: int = BACKOFF_MS


@dataclass
class ScenarioResult:
    name: str
    seed: int
    queue: Queue
    actions: list = field(default_factory=list)  # seeded event schedule trace
    expectations: dict = field(default_factory=dict)  # asserted outcomes
    notes: list = field(default_factory=list)

    def journals(self) -> dict[str, list[dict]]:
        return {
            job_id: self.queue.journal.for_job(job_id)
            for job_id in self.queue.jobs
        }

    def summary(self) -> dict:
        out = {}
        for job_id, job in sorted(self.queue.jobs.items()):
            out[job_id] = {
                "state": job.state,
                "attempt": job.cycle_attempt,
                "max_attempts": job.max_attempts,
                "token": job.lease_version,
                "outbox": 1 if job_id in self.queue.outbox else 0,
                "effects": 1 if job_id in self.queue.effects else 0,
                "repaired": job.repaired,
            }
        return out


def _act(result: ScenarioResult, actor: str, op: str, job_id: str | None = None,
         **detail) -> None:
    result.actions.append(
        {"t": result.queue.clock.now(), "actor": actor, "op": op, "job": job_id,
         **detail}
    )


def mark(q: Queue, job: Job, token: int, kind: str, detail: str) -> None:
    """Worker.mark(): fl_event in its own committed transaction (persists
    even when the worker dies immediately afterwards)."""
    q.journal.append(q.clock, job.id, token, kind, detail)


def intent_transaction(q: Queue, clock: Clock, job: Job, worker: str, token: int,
                       *, outcome: str = "commit") -> bool:
    """The perform() intent transaction (Worker.java L131-143).

    outcome:
      commit     — fl_publish commits normally
      crash      — fl_publish runs, then the process dies before commit:
                   the whole transaction (intent row + journal event) rolls
                   back (SIGKILL, Worker.crash() L47-60)
      disconnect — fl_publish runs, then the connection aborts: identical
                   rollback (c.abort, Worker.java L139-140)

    Returns True when the intent is durable afterwards.
    """
    snapshot_rows = len(q.journal.rows)
    snapshot_outbox = set(q.outbox)
    snapshot_effects = set(q.effects)
    published = q.fl_publish(job.id, worker, token)
    if outcome in ("crash", "disconnect"):
        # Rollback: everything this transaction wrote disappears.
        del q.journal.rows[snapshot_rows:]
        for job_id in set(q.outbox) - snapshot_outbox:
            del q.outbox[job_id]
        for job_id in set(q.effects) - snapshot_effects:
            del q.effects[job_id]
        q.observe(op="intent-tx", job=job.id, worker=worker, token=token,
                  result="rolled-back", reason=outcome)
        return False
    q.observe(op="intent-tx", job=job.id, worker=worker, token=token,
              result="committed" if published else "guard-rejected")
    return published
def perform_attempt(q: Queue, clock: Clock, result: ScenarioResult, job: Job,
                    worker: WorkerActor, *, zombie: bool = False) -> str:
    """One full attempt following Worker.perform() (L94-159).

    `zombie` marks a worker whose lease was lost mid-flight: its guarded
    operations are attempted anyway and the fence rejects them — the central
    stale-ownership fact (guarantees.md: "A stale worker cannot publish or
    acknowledge after losing its lease").
    """
    fault = "none" if zombie else job.effective_fault
    first = job.cycle_attempt == 1
    token = job.lease_version

    if fault == "poison_job":
        q.fl_fail(job.id, worker.owner, token, "Poison payload rejected",
                  worker.backoff_ms)
        _act(result, worker.owner, "poison-rejected", job.id, token=token)
        return "poison-rejected"

    if first and fault == "timeout":
        mark(q, job, token, "TIMEOUT", "Worker stopped renewing its lease")
        _act(result, worker.owner, "timeout-marked", job.id, token=token)
        return "timeout-marked"

    before = first and fault == "crash_before_commit"
    disconnect = first and fault == "db_disconnect"
    if before:
        mark(q, job, token, "CRASH_WINDOW",
             "Intent transaction will end before commit")
    if disconnect:
        mark(q, job, token, "DB_DISCONNECT",
             "Intent transaction will end before commit")

    # Work phase. A healthy worker's heartbeat thread (Worker.java L113-127)
    # renews the lease periodically so the fence stays open until publish.
    # Model the pulses deterministically: advance the work in windows strictly
    # shorter than the lease and pulse a renewal at each boundary. The margin
    # keeps the renewal strictly before expiry because fl_guard requires
    # lease_until > clock_timestamp() (V001__queue.sql L34).
    work_ms = int(job.request.get("work_ms", 0) or 0)
    if not zombie and fault != "timeout":
        margin = 1
        elapsed = 0
        while elapsed < work_ms:
            window = min(worker.lease_ms - margin, work_ms - elapsed)
            clock.advance(window)
            elapsed += window
            if elapsed < work_ms:
                q.fl_heartbeat(job.id, worker.owner, token, worker.lease_ms)
                _act(result, worker.owner, "heartbeat", job.id, token=token)
    else:
        clock.advance(work_ms)

    if zombie:
        # The lease is gone; every guarded operation is rejected by fl_guard.
        published = q.fl_publish(job.id, worker.owner, token)
        acked = q.fl_ack(job.id, worker.owner, token) if published else False
        _act(result, worker.owner, "zombie-operations", job.id, token=token,
             published=published, acked=acked)
        return "zombie-rejected"

    outcome = "commit"
    if before:
        outcome = "crash"
    elif disconnect:
        outcome = "disconnect"
    published = intent_transaction(q, clock, job, worker.owner, token,
                                   outcome=outcome)
    if outcome == "crash":
        _act(result, worker.owner, "crash-before-commit", job.id, token=token)
        return "crashed"
    if outcome == "disconnect":
        _act(result, worker.owner, "db-disconnect", job.id, token=token)
        return "disconnected"
    if not published:
        _act(result, worker.owner, "publish-guard-rejected", job.id, token=token)
        return "guard-rejected"

    if first and fault == "crash_after_commit_before_ack":
        mark(q, job, token, "CRASH_WINDOW",
             "Intent committed; worker exits before acknowledgment")
        _act(result, worker.owner, "crash-after-commit", job.id, token=token)
        return "crashed-after-commit"

    if first and fault == "duplicate_delivery":
        # Worker.java L149-152: two recipient calls for one intent.
        q.fl_deliver(job.id)
        q.fl_deliver(job.id)
        _act(result, worker.owner, "duplicate-delivery", job.id, token=token)

    q.fl_ack(job.id, worker.owner, token)
    _act(result, worker.owner, "ack", job.id, token=token)
    return "acked"


def claim_and_perform(q: Queue, clock: Clock, result: ScenarioResult,
                      worker: WorkerActor, *, zombie: bool = False) -> Job | None:
    """Worker.step() minus the reap/dispatch prologue: claim, fl_start,
    perform. Returns the claimed job (or None when nothing is claimable)."""
    job = q.fl_claim(worker.owner, worker.lease_ms)
    if job is None:
        _act(result, worker.owner, "claim-empty", None)
        return None
    _act(result, worker.owner, "claim", job.id, token=job.lease_version)
    if not q.fl_start(job.id, worker.owner, job.lease_version):
        _act(result, worker.owner, "start-rejected", job.id,
             token=job.lease_version)
        return job
    perform_attempt(q, clock, result, job, worker, zombie=zombie)
    return job


def quiesce(q: Queue, clock: Clock, result: ScenarioResult, *,
            reap_rounds: int = 8) -> None:
    """Advance DB time until no lease can expire and the recipient pump is
    idle — the post-crash recovery window of the real lab."""
    for _ in range(reap_rounds):
        n = q.fl_reap(BACKOFF_MS)
        if n:
            _act(result, "reaper", "reap", None, expired=n)
        delivered = q.pump_effects()
        if delivered:
            _act(result, "recipient", "deliver-pump", None, delivered=delivered)
        if not n and not delivered:
            break
        clock.advance(LEASE_MS + 1)


def wait_retry_window(q: Queue, clock: Clock, result: ScenarioResult,
                      job_id: str) -> None:
    """Advance the DB clock to a job's next eligible time. fl_retry schedules
    a bounded jittered backoff (V001__queue.sql L93-96); a real worker simply
    waits for available_at, and the simulation advances the clock instead of
    sleeping so the schedule stays deterministic and fast."""
    job = q.jobs.get(job_id)
    if job is not None and job.available_at > clock.now():
        clock.advance(job.available_at - clock.now())
        _act(result, "clock", "wait-backoff", job_id, until=job.available_at)


# ---------------------------------------------------------------------------
# Named scenarios (docs/failures.md rows + the nine fault classes).
# ---------------------------------------------------------------------------

def clean_control(seed: int) -> ScenarioResult:
    """Baseline: work longer than one lease, heartbeats renew, one effect.
    The side-by-side comparison anchor for every other scenario."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("clean_control", seed, q)
    job, _ = q.enqueue("audit", "key-clean", {"message": "control", "fault": "none",
                                              "work_ms": 900}, "corr-clean")
    worker = WorkerActor("worker-clean")
    claim_and_perform(q, clock, result, worker)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 1,
                                    "outbox": 1, "effects": 1}}
    return result


def crash_before_commit(seed: int) -> ScenarioResult:
    """SIGKILL while the intent transaction is open: the first intent rolls
    back; the next token publishes it (failures.md row 2)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("crash_before_commit", seed, q)
    job, _ = q.enqueue("audit", "key-cbc",
                       {"message": "crash window", "fault": "crash_before_commit",
                        "work_ms": 10}, "corr-cbc")
    first = WorkerActor("worker-cbc-1")
    claim_and_perform(q, clock, result, first)  # crashes; intent rolls back
    # The crashed worker stopped renewing: its lease expires and the reaper
    # schedules a bounded retry; a restarted worker (new owner) then recovers.
    clock.advance(LEASE_MS + 1)
    q.fl_reap(BACKOFF_MS)
    wait_retry_window(q, clock, result, job.id)
    restart = WorkerActor("worker-cbc-2")
    claim_and_perform(q, clock, result, restart)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    result.notes.append("The crashed token's OUTBOX_COMMITTED never persisted; "
                        "only the CRASH_WINDOW mark (its own transaction) did.")
    return result


def crash_after_commit_before_ack(seed: int) -> ScenarioResult:
    """SIGKILL after the intent commit but before acknowledgement. Mirrors
    the recorded native journal: the lease expires, the recipient records the
    effect, and the next token reuses the intent before acknowledging
    (failures.md row 3; docs/case-studies/faultline-evidence/run.json)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("crash_after_commit_before_ack", seed, q)
    job, _ = q.enqueue("audit", "key-cacba",
                       {"message": "committed intent", "fault": "crash_after_commit_before_ack",
                        "work_ms": 10}, "corr-cacba")
    first = WorkerActor("worker-cacba-1")
    claim_and_perform(q, clock, result, first)  # commits, marks, dies
    # The dead worker stops renewing: the lease expires and the reaper
    # schedules a retry, exactly as in the recorded run.
    clock.advance(LEASE_MS + 1)
    q.fl_reap(BACKOFF_MS)
    # The recipient may act before or after acknowledgement; here the pump
    # records the effect while the job waits in RETRY_WAIT.
    q.pump_effects()
    restart = WorkerActor("worker-cacba-2")
    wait_retry_window(q, clock, result, job.id)  # clear the bounded backoff
    claim_and_perform(q, clock, result, restart)  # reuses the intent, acks
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    result.notes.append("Two attempts produced one durable intent and one "
                        "effect (the README's headline guarantee).")
    return result


def duplicate_delivery(seed: int) -> ScenarioResult:
    """The recipient is called twice for one intent: one effect plus a
    duplicate-suppressed event (failures.md row 5)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("duplicate_delivery", seed, q)
    job, _ = q.enqueue("audit", "key-dup",
                       {"message": "deliver twice", "fault": "duplicate_delivery",
                        "work_ms": 10}, "corr-dup")
    worker = WorkerActor("worker-dup")
    claim_and_perform(q, clock, result, worker)
    # A second, independent recipient call after acknowledgement is also
    # suppressed by the unique inbox key.
    q.fl_deliver(job.id)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 1,
                                    "outbox": 1, "effects": 1}}
    result.notes.append("Three delivery calls (two in-attempt, one post-ack) "
                        "collapse to one EFFECT_RECORDED.")
    return result


def lease_expiry(seed: int) -> ScenarioResult:
    """The first attempt stops renewing; the reaper records expiry and a
    retry, and a later attempt succeeds (failures.md row 4, 'timeout')."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("lease_expiry", seed, q)
    job, _ = q.enqueue("audit", "key-timeout",
                       {"message": "lease ran out", "fault": "timeout",
                        "work_ms": 10}, "corr-timeout")
    first = WorkerActor("worker-timeout-1")
    claim_and_perform(q, clock, result, first)  # marks TIMEOUT, no renew
    clock.advance(LEASE_MS + 1)
    q.fl_reap(BACKOFF_MS)  # LEASE_EXPIRED + RETRY_WAIT
    wait_retry_window(q, clock, result, job.id)  # clear the bounded backoff
    restart = WorkerActor("worker-timeout-2")
    claim_and_perform(q, clock, result, restart)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    return result


def stale_worker_ownership(seed: int) -> ScenarioResult:
    """Two concurrent workers. Worker A's lease expires mid-flight; worker B
    takes over and completes the job. A wakes as a zombie and attempts to
    publish and acknowledge with the stale token — the fence rejects both
    (guarantees.md: a stale worker cannot publish or acknowledge)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("stale_worker_ownership", seed, q)
    job, _ = q.enqueue("audit", "key-stale",
                       {"message": "ownership handoff", "fault": "none",
                        "work_ms": 10}, "corr-stale")
    slow = WorkerActor("worker-stale-slow", lease_ms=100)
    fast = WorkerActor("worker-stale-fast", lease_ms=550)
    # A claims and starts, then stalls past its short lease.
    job = q.fl_claim(slow.owner, slow.lease_ms)
    _act(result, slow.owner, "claim", job.id, token=job.lease_version)
    q.fl_start(job.id, slow.owner, job.lease_version)
    clock.advance(150)  # slow's 100 ms lease expires
    # The reaper expires A's lease and schedules a retry.
    q.fl_reap(BACKOFF_MS)
    _act(result, "reaper", "reap", job.id, expired=1)
    wait_retry_window(q, clock, result, job.id)  # clear the backoff so B can claim
    # B claims a fresh token, publishes and acknowledges.
    claim_and_perform(q, clock, result, fast)
    # A wakes: its guarded operations carry the stale token and owner.
    perform_attempt(q, clock, result, job, slow, zombie=True)
    quiesce(q, clock, result)
    rejected = [a for a in result.actions if a["op"] == "zombie-operations"]
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    result.notes.append("Zombie publish/ack rejected: "
                        + (str(rejected[0]["published"]) if rejected else "n/a")
                        + "; guard observations: "
                        + str(sum(1 for e in q.sim_log if e.get("result") == "rejected")))
    return result


def db_disconnect(seed: int) -> ScenarioResult:
    """JDBC aborts the worker's own connection with an open intent
    transaction; PostgreSQL rolls back and a later lease recovers
    (failures.md row 6)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("db_disconnect", seed, q)
    job, _ = q.enqueue("audit", "key-disc",
                       {"message": "connection lost", "fault": "db_disconnect",
                        "work_ms": 10}, "corr-disc")
    first = WorkerActor("worker-disc-1")
    claim_and_perform(q, clock, result, first)  # DB_DISCONNECT, rollback
    clock.advance(LEASE_MS + 1)
    q.fl_reap(BACKOFF_MS)
    wait_retry_window(q, clock, result, job.id)
    restart = WorkerActor("worker-disc-2")
    claim_and_perform(q, clock, result, restart)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    return result


def outbox_replay(seed: int) -> ScenarioResult:
    """Outbox replay from two directions: resubmitting with the original
    idempotency key preserves the job (no duplicate), and a recovered attempt
    reuses the committed intent instead of creating a second one."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("outbox_replay", seed, q)
    payload = {"message": "replay me", "fault": "crash_after_commit_before_ack",
               "work_ms": 10}
    job, created = q.enqueue("audit", "key-replay", payload, "corr-replay")
    assert created
    # Replay the submission with the same key and an equal payload: the
    # original job is returned, nothing new is created.
    replayed, created2 = q.enqueue("audit", "key-replay", dict(payload), "corr-replay")
    assert not created2 and replayed.id == job.id
    first = WorkerActor("worker-replay-1")
    claim_and_perform(q, clock, result, first)  # commits, then dies pre-ack
    clock.advance(LEASE_MS + 1)
    q.fl_reap(BACKOFF_MS)
    q.pump_effects()
    wait_retry_window(q, clock, result, job.id)
    restart = WorkerActor("worker-replay-2")
    claim_and_perform(q, clock, result, restart)  # OUTBOX_REUSED, then ack
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 2,
                                    "outbox": 1, "effects": 1}}
    result.notes.append("Submission replay and intent replay are distinct "
                        "mechanisms; both keep one intent and one effect.")
    return result


def recovery_partial_execution(seed: int) -> ScenarioResult:
    """Recovery after partial execution: a poison job exhausts its budget and
    dead-letters with zero effects; an operator repair requeues it and a fresh
    token succeeds (failures.md row 7)."""
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("recovery_partial_execution", seed, q)
    job, _ = q.enqueue("audit", "key-poison",
                       {"message": "always rejected", "fault": "poison_job",
                        "work_ms": 10}, "corr-poison", max_attempts=3)
    for i in range(3):
        worker = WorkerActor(f"worker-poison-{i + 1}")
        wait_retry_window(q, clock, result, job.id)  # honour the prior backoff
        claim_and_perform(q, clock, result, worker)
    quiesce(q, clock, result)
    dead = job.state
    # Operator repair: requeue with a fresh budget; the claim then reads
    # fault 'none' and the job completes on token 4.
    q.transition("audit", job.id, requeue=True)
    wait_retry_window(q, clock, result, job.id)
    repair_worker = WorkerActor("worker-repair")
    claim_and_perform(q, clock, result, repair_worker)
    quiesce(q, clock, result)
    result.expectations = {job.id: {"state": "SUCCEEDED", "attempt": 1,
                                    "outbox": 1, "effects": 1}}
    result.notes.append(f"Dead-lettered after 3 poison attempts ({dead}), "
                        "repaired, then succeeded on token "
                        f"{job.lease_version}.")
    result.expectations[job.id]["dead_letter_state"] = dead
    return result


# ---------------------------------------------------------------------------
# Seeded concurrent retry interleavings (FLT-2 style). Each trial draws a
# random fault, work/lease ratio and crash timing from the seed; the resulting
# schedule is fully recorded and post-quiescence invariants are checked by
# faultlab.invariants. This is the "statistically exercised" layer that turns
# recorded crash evidence into reproducible evidence.
# ---------------------------------------------------------------------------

INTERLEAVING_FAULTS = (
    "none",
    "crash_before_commit",
    "crash_after_commit_before_ack",
    "timeout",
    "duplicate_delivery",
    "db_disconnect",
    "poison_job",
)


def interleaving_trial(seed: int, n_jobs: int = 3, n_workers: int = 2) -> ScenarioResult:
    """One seeded N-jobs x M-workers trial. A global driver loop lets a random
    worker claim whatever is eligible (exactly as real workers do), with a
    seeded chance of stalling past the lease to force an expiry/takeover race
    and a zombie attempt. Every job is capped by max_attempts, so the trial
    always reaches a terminal state; post-quiescence invariants are checked by
    faultlab.invariants."""
    rng = random.Random(seed)
    clock = Clock()
    q = Queue(clock)
    result = ScenarioResult("interleaving", seed, q)
    workers = [WorkerActor(f"worker-{seed}-{i}") for i in range(n_workers)]
    for j in range(n_jobs):
        fault = rng.choice(INTERLEAVING_FAULTS)
        work_ms = rng.choice([0, 10, 300, 900])  # sometimes outlasts a lease
        max_attempts = rng.choice([1, 2, 3])
        q.enqueue(
            "audit", f"key-{seed}-{j}",
            {"message": f"interleaved-{seed}-{j}", "fault": fault,
             "work_ms": work_ms}, f"corr-{seed}-{j}", max_attempts=max_attempts,
        )

    def all_terminal() -> bool:
        return all(job.state in TERMINAL for job in q.jobs.values())

    steps = 0
    while not all_terminal() and steps < 200:
        steps += 1
        worker = rng.choice(workers)
        job = q.fl_claim(worker.owner, worker.lease_ms)
        if job is None:
            # Nothing eligible: advance far enough to expire any in-flight
            # lease and clear any bounded retry backoff, then reap.
            clock.advance(LEASE_MS + 1)
            q.fl_reap(BACKOFF_MS)
            continue
        _act(result, worker.owner, "claim", job.id, token=job.lease_version)
        if not q.fl_start(job.id, worker.owner, job.lease_version):
            continue
        if rng.random() < 0.35:
            # Stall past the lease: the reaper expires it, the job becomes
            # retryable, and the stalled worker's guarded operations are
            # rejected by the fence (zombie). Then wait out the backoff.
            clock.advance(worker.lease_ms + 1)
            q.fl_reap(BACKOFF_MS)
            _act(result, "reaper", "reap", job.id, expired=1)
            perform_attempt(q, clock, result, job, worker, zombie=True)
            wait_retry_window(q, clock, result, job.id)
        else:
            perform_attempt(q, clock, result, job, worker)
        clock.advance(BACKOFF_MS + 1)
        q.fl_reap(BACKOFF_MS)
    quiesce(q, clock, result, reap_rounds=12)
    result.notes.append(
        f"seed={seed} jobs={n_jobs} workers={n_workers} steps={steps}"
    )
    return result


def run_interleavings(seed: int, trials: int = 50) -> list[ScenarioResult]:
    return [interleaving_trial(seed + i) for i in range(trials)]


# Nine scenarios including the clean control.
NAMED_SCENARIOS = {
    "clean_control": clean_control,
    "crash_before_commit": crash_before_commit,
    "crash_after_commit_before_ack": crash_after_commit_before_ack,
    "duplicate_delivery": duplicate_delivery,
    "lease_expiry": lease_expiry,
    "stale_worker_ownership": stale_worker_ownership,
    "db_disconnect": db_disconnect,
    "outbox_replay": outbox_replay,
    "recovery_partial_execution": recovery_partial_execution,
}


def run_named_scenarios(seed: int) -> dict[str, ScenarioResult]:
    return {name: fn(seed) for name, fn in NAMED_SCENARIOS.items()}
