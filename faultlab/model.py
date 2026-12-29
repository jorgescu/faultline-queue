"""Deterministic model of the Faultline Queue journal.

GROUNDING (every construct below cites its source):

* jobs table, state CHECK and lease invariants .... V001__queue.sql L1-14
* attempts journal (append-only, identity seq) .... V001__queue.sql L15-19
* outbox / effects (unique per job) ............... V001__queue.sql L20-26
* fl_guard (state+owner+token+expiry fence) ...... V001__queue.sql L30-35
* fl_claim (SKIP LOCKED claim, token bump) ....... V001__queue.sql L36-46
* fl_start / fl_heartbeat ......................... V001__queue.sql L47-59
* fl_publish (ON CONFLICT DO NOTHING intent) ..... V001__queue.sql L60-68
* fl_ack (requires durable intent) ................ V001__queue.sql L69-74
* fl_deliver (unique inbox key, dedup event) ..... V001__queue.sql L75-84
* fl_retry (budget, jittered bounded backoff) .... V001__queue.sql L85-99
* fl_reap (expired-lease reconciliation) ......... V001__queue.sql L100-108
* fl_fail / poison path ........................... V001__queue.sql L109-113
* Worker.step/dispatchOne/perform fault handling . Worker.java L62-159
* enqueue idempotency and 409 conflict ............ Database.java L110-141
* repair (requeue) and cancel transitions ......... Database.java L170-202

This is a SIMULATION. PostgreSQL row locks (FOR UPDATE SKIP LOCKED) are
modelled by the scheduler serialising conflicting operations; READ COMMITTED
transactions are modelled by explicit begin/commit/rollback boundaries; the
database clock is a deterministic millisecond counter. Backoff jitter uses a
documented sha256 substitute for PostgreSQL hashtext (same bound, different
concrete values — the exact delay is not part of any correctness guarantee,
only its bound is: <= 30000 ms, V001__queue.sql L93).

Guarantee statement (never weaken, docs/guarantees.md): workers may execute
more than once; the durable intent is unique per job (outbox PK) and the
recipient records at most one effect per job (effects PK). The system offers
at-least-once execution with effect de-duplication — NOT exactly-once
delivery.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

# jobs.state CHECK (V001__queue.sql L4).
STATES = (
    "QUEUED",
    "LEASED",
    "RUNNING",
    "SUCCEEDED",
    "RETRY_WAIT",
    "DEAD_LETTER",
    "CANCELLED",
)
TERMINAL = ("SUCCEEDED", "DEAD_LETTER", "CANCELLED")
# Api.java FAULTS (L14-22).
FAULTS = (
    "none",
    "crash_before_commit",
    "crash_after_commit_before_ack",
    "timeout",
    "duplicate_delivery",
    "db_disconnect",
    "poison_job",
)
MAX_BACKOFF_MS = 30000  # fl_retry least(30000, ...) (V001__queue.sql L93)
REAP_BATCH = 32  # fl_reap LIMIT 32 (V001__queue.sql L104)


class Conflict(Exception):
    """HTTP 409 equivalent: idempotency key belongs to a different request."""


class Clock:
    """Deterministic stand-in for the PostgreSQL database clock."""

    def __init__(self) -> None:
        self.ms = 0

    def now(self) -> int:
        return self.ms

    def advance(self, ms: int) -> None:
        if ms < 0:
            raise ValueError("Simulated clock never runs backwards")
        self.ms += ms


@dataclass
class Job:
    """Row of jobs (V001__queue.sql L1-12)."""

    id: str
    client_id: str
    idem_key: str
    request: dict  # message / fault / work_ms / max_attempts (Api.java L89-97)
    correlation_id: str
    state: str = "QUEUED"
    lease_owner: str | None = None
    lease_until: int | None = None
    lease_version: int = 0
    cycle_attempt: int = 0
    max_attempts: int = 3
    repaired: bool = False
    available_at: int = 0
    created_at: int = 0
    updated_at: int = 0

    @property
    def effective_fault(self) -> str:
        """Worker.claim() reads `case when repaired then 'none' else fault`
        (Worker.java L27-28)."""
        return "none" if self.repaired else self.request.get("fault", "none")


class Journal:
    """attempts table: append-only, identity sequence, immutable by trigger."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def append(self, clock: Clock, job_id: str, token: int, kind: str, detail: str) -> int:
        seq = len(self.rows) + 1  # GENERATED ALWAYS AS IDENTITY
        self.rows.append(
            {
                "seq": seq,
                "job_id": job_id,
                "token": token,
                "kind": kind,
                "detail": detail,
                "at": clock.now(),
            }
        )
        return seq

    def for_job(self, job_id: str) -> list[dict]:
        return [row for row in self.rows if row["job_id"] == job_id]
class Queue:
    """The four tables plus the fl_* function set, with explicit transactions.

    Subclasses may override the guarded operations to build counterexample
    models (faultlab.counterexamples). The correct model never overrides them.
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.jobs: dict[str, Job] = {}
        self.outbox: dict[str, dict] = {}  # job_id -> {payload, token, created_at}
        self.effects: dict[str, dict] = {}  # job_id -> {payload, recorded_at}
        self.journal = Journal()
        # Simulation-only observation log (NOT the attempts journal): records
        # guard rejections and other facts the database never persists.
        self.sim_log: list[dict] = []

    # -- helpers -----------------------------------------------------------

    def observe(self, **fact) -> None:
        self.sim_log.append({"at": self.clock.now(), **fact})

    def _job(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError("Unknown job " + job_id)
        return job

    # -- submission (Database.enqueue, L110-141) ---------------------------

    def enqueue(self, client: str, key: str, payload: dict, correlation: str,
                max_attempts: int = 3) -> tuple[Job, bool]:
        """INSERT ... ON CONFLICT(client_id,idem_key) DO NOTHING; equal
        requests replay to the original job, a different payload raises the
        409 equivalent."""
        for job in self.jobs.values():
            if job.client_id == client and job.idem_key == key:
                if job.request != payload:
                    raise Conflict("Key already belongs to a different request.")
                return job, False
        if not 1 <= max_attempts <= 6:
            raise ValueError("max_attempts BETWEEN 1 AND 6")
        job = Job(
            id=f"job-{len(self.jobs) + 1:04d}",
            client_id=client,
            idem_key=key,
            request=dict(payload),
            correlation_id=correlation,
            max_attempts=max_attempts,
            available_at=self.clock.now(),
            created_at=self.clock.now(),
            updated_at=self.clock.now(),
        )
        self.jobs[job.id] = job
        self.journal.append(self.clock, job.id, 0, "QUEUED", "Producer submitted a job")
        return job, True

    # -- the fl_* function set --------------------------------------------

    def fl_claim(self, worker: str, lease_ms: int) -> Job | None:
        """V001__queue.sql L36-46. The serialised scheduler stands in for
        FOR UPDATE SKIP LOCKED; claim order is available_at,id (SQL ORDER BY)."""
        candidates = sorted(
            (
                job
                for job in self.jobs.values()
                if job.state in ("QUEUED", "RETRY_WAIT")
                and job.available_at <= self.clock.now()
            ),
            key=lambda j: (j.available_at, j.id),
        )
        if not candidates:
            return None
        job = candidates[0]
        job.state = "LEASED"
        job.lease_owner = worker
        job.lease_until = self.clock.now() + lease_ms
        job.lease_version += 1
        job.cycle_attempt += 1
        job.updated_at = self.clock.now()
        self.journal.append(
            self.clock, job.id, job.lease_version, "LEASED",
            "Worker acquired a new fencing token",
        )
        return job

    def fl_start(self, job_id: str, worker: str, token: int) -> bool:
        """V001__queue.sql L47-53. Leased -> RUNNING under the same fence."""
        job = self._job(job_id)
        if not (
            job.state == "LEASED"
            and job.lease_owner == worker
            and job.lease_version == token
            and job.lease_until is not None
            and job.lease_until > self.clock.now()
        ):
            self.observe(op="fl_start", job=job_id, worker=worker, token=token,
                         result="rejected")
            return False
        job.state = "RUNNING"
        job.updated_at = self.clock.now()
        self.journal.append(self.clock, job_id, token, "RUNNING", "Attempt started")
        return True
    def fl_guard(self, job_id: str, worker: str, token: int) -> bool:
        """V001__queue.sql L30-35: RUNNING + owner + token + unexpired lease."""
        job = self._job(job_id)
        ok = (
            job.state == "RUNNING"
            and job.lease_owner == worker
            and job.lease_version == token
            and job.lease_until is not None
            and job.lease_until > self.clock.now()
        )
        if not ok:
            self.observe(op="fl_guard", job=job_id, worker=worker, token=token,
                         state=job.state, owner=job.lease_owner,
                         lease_version=job.lease_version, lease_until=job.lease_until,
                         result="rejected")
        return ok

    def _guard_or_record(self, job_id: str, worker: str, token: int) -> bool:
        return self.fl_guard(job_id, worker, token)

    def fl_heartbeat(self, job_id: str, worker: str, token: int, lease_ms: int) -> bool:
        """V001__queue.sql L54-59."""
        if not self._guard_or_record(job_id, worker, token):
            return False
        job = self._job(job_id)
        job.lease_until = self.clock.now() + lease_ms
        job.updated_at = self.clock.now()
        self.journal.append(
            self.clock, job_id, token, "HEARTBEAT", "Lease extended by the current owner"
        )
        return True

    def fl_publish(self, job_id: str, worker: str, token: int) -> bool:
        """V001__queue.sql L60-68. One durable intent per job; a retry of an
        already-committed intent reuses the row (OUTBOX_REUSED)."""
        if not self._guard_or_record(job_id, worker, token):
            return False
        job = self._job(job_id)
        payload = {"kind": "synthetic_notification",
                   "message": job.request.get("message", "")}
        if job_id in self.outbox:
            self.journal.append(
                self.clock, job_id, token, "OUTBOX_REUSED", "One durable intent per job"
            )
            return True
        self.outbox[job_id] = {"payload": payload, "token": token,
                               "created_at": self.clock.now()}
        self.journal.append(
            self.clock, job_id, token, "OUTBOX_COMMITTED", "One durable intent per job"
        )
        return True

    def fl_ack(self, job_id: str, worker: str, token: int) -> bool:
        """V001__queue.sql L69-74. Acknowledgement requires the fenced owner
        and a durable intent."""
        if not self._guard_or_record(job_id, worker, token):
            return False
        if job_id not in self.outbox:
            self.observe(op="fl_ack", job=job_id, worker=worker, token=token,
                         result="rejected-no-intent")
            return False
        job = self._job(job_id)
        job.state = "SUCCEEDED"
        job.lease_owner = None
        job.lease_until = None
        job.updated_at = self.clock.now()
        self.journal.append(
            self.clock, job_id, token, "SUCCEEDED",
            "Worker acknowledged the durable intent",
        )
        return True

    def fl_deliver(self, job_id: str) -> bool:
        """V001__queue.sql L75-84. The synthetic recipient records the effect
        under the unique job key; duplicates are suppressed."""
        intent = self.outbox.get(job_id)
        if intent is None:
            return False
        if job_id in self.effects:
            self.journal.append(
                self.clock, job_id, intent["token"], "DUPLICATE_SUPPRESSED",
                "Recipient checked its unique inbox key",
            )
            return False
        self.effects[job_id] = {"payload": intent["payload"],
                                "recorded_at": self.clock.now()}
        self.journal.append(
            self.clock, job_id, intent["token"], "EFFECT_RECORDED",
            "Recipient checked its unique inbox key",
        )
        return True
    def _jitter(self, job_id: str, token: int, base_ms: int) -> int:
        """Bounded, stable jitter substituting for PostgreSQL hashtext
        (V001__queue.sql L93-94). Same range and bound; different concrete
        values. The delay bound — not its exact value — is contractual."""
        span = max(1, base_ms // 2)
        digest = hashlib.sha256(f"{job_id}:{token}".encode()).digest()
        return int.from_bytes(digest[:8], "big") % span

    def fl_retry(self, job: Job, why: str, base_ms: int) -> str:
        """V001__queue.sql L85-99. Budget exhaustion dead-letters the job,
        unless a durable intent exists — then the reaper reconciles the
        committed intent to success."""
        if job.cycle_attempt >= job.max_attempts:
            target = "SUCCEEDED" if job.id in self.outbox else "DEAD_LETTER"
        else:
            target = "RETRY_WAIT"
        delay = min(
            MAX_BACKOFF_MS,
            base_ms * (1 << min(10, max(0, job.cycle_attempt - 1)))
            + self._jitter(job.id, job.lease_version, base_ms),
        )
        job.state = target
        job.lease_owner = None
        job.lease_until = None
        job.available_at = self.clock.now() + delay
        job.updated_at = self.clock.now()
        detail = why + (
            f" · backoff {delay} ms" if target == "RETRY_WAIT"
            else " · recovered committed intent" if target == "SUCCEEDED"
            else " · retry budget exhausted"
        )
        self.journal.append(self.clock, job.id, job.lease_version, target, detail)
        return target

    def fl_reap(self, base_ms: int) -> int:
        """V001__queue.sql L100-108. Expiry is evaluated against DB time and
        the row lock serialises the final check."""
        expired = sorted(
            (
                job
                for job in self.jobs.values()
                if job.state in ("LEASED", "RUNNING")
                and job.lease_until is not None
                and job.lease_until <= self.clock.now()
            ),
            key=lambda j: (j.lease_until, j.id),
        )[:REAP_BATCH]
        count = 0
        for job in expired:
            self.journal.append(
                self.clock, job.id, job.lease_version, "LEASE_EXPIRED",
                "DB time exceeded the lease",
            )
            self.fl_retry(job, "Expired lease", base_ms)
            count += 1
        return count

    def fl_fail(self, job_id: str, worker: str, token: int, why: str,
                base_ms: int) -> bool:
        """V001__queue.sql L109-113. Poison path: the consumer rejects an
        attempt under the fence."""
        if not self._guard_or_record(job_id, worker, token):
            return False
        self.fl_retry(self._job(job_id), why, base_ms)
        return True

    # -- operator transitions (Database.transition, L170-202) --------------

    def transition(self, client: str, job_id: str, requeue: bool) -> None:
        """Repair requeues a dead-lettered job with a fresh budget and marks
        it repaired (the claim then reads fault 'none'); cancel only applies
        before any durable intent exists."""
        job = self._job(job_id)
        if job.client_id != client:
            raise KeyError("Job not found for client")
        if not requeue and job.state == "CANCELLED":
            return
        if requeue:
            if job.state != "DEAD_LETTER":
                raise Conflict("Transition unavailable from this state.")
            job.state = "QUEUED"
            job.repaired = True
            job.cycle_attempt = 0
            job.available_at = self.clock.now()
        else:
            if job.state not in ("QUEUED", "RETRY_WAIT") or job.id in self.outbox:
                raise Conflict("Transition unavailable from this state.")
            job.state = "CANCELLED"
        job.updated_at = self.clock.now()
        token = job.lease_version
        self.journal.append(
            self.clock, job.id, token,
            "REQUEUED" if requeue else "CANCELLED",
            "Operator repaired the synthetic fault and issued a new retry budget"
            if requeue else "Producer cancelled before durable intent",
        )

    # -- recipient pump (Worker.dispatchOne, L62-74) ------------------------

    def dispatch_one(self) -> str | None:
        """Deliver the oldest undelivered intent. SKIP LOCKED is modelled by
        the serialised scheduler; the recipient acts independently of the
        queue worker (it may run before or after acknowledgement)."""
        pending = sorted(
            (job_id for job_id in self.outbox if job_id not in self.effects),
            key=lambda jid: self.outbox[jid]["created_at"],
        )
        if not pending:
            return None
        job_id = pending[0]
        self.fl_deliver(job_id)
        return job_id

    def pump_effects(self, rounds: int = 64) -> int:
        """Run the recipient pump to quiescence (bounded)."""
        delivered = 0
        for _ in range(rounds):
            if self.dispatch_one() is None:
                break
            delivered += 1
        return delivered
