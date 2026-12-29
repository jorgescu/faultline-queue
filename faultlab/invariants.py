"""Invariant verification over a (quiesced) deterministic queue.

These are the invariants docs/guarantees.md and docs/failures.md actually
claim. They are checked against the attempts journal, the outbox/effects
tables and the simulation log — never against the scenario's own assertions,
so a broken model (faultlab.counterexamples) is caught by the same code that
certifies the correct one.

Two tiers:
* structural invariants — true at every instant, quiescence or not;
* quiescent invariants — true only after the recipient pump has drained every
  durable intent (the runner quiesces before checking; is_quiesced() guards).

Honesty note: the system guarantees at-least-once execution with effect
de-duplication (one intent, one effect per job). Nothing here claims
exactly-once delivery; a worker may execute a job more than once and the
journal shows every attempt.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Journal kinds that move the job state (everything except recipient effects).
MUTATING = {
    "QUEUED", "LEASED", "RUNNING", "HEARTBEAT", "OUTBOX_COMMITTED",
    "OUTBOX_REUSED", "CRASH_WINDOW", "LEASE_EXPIRED", "RETRY_WAIT",
    "SUCCEEDED", "DEAD_LETTER", "CANCELLED", "REQUEUED", "TIMEOUT",
    "DB_DISCONNECT",
}
# Recipient-side kinds: legitimate after SUCCEEDED (the recipient may act
# before or after acknowledgement), never after DEAD_LETTER/CANCELLED.
EFFECT = {"EFFECT_RECORDED", "DUPLICATE_SUPPRESSED"}
TERMINAL_KIND = {"SUCCEEDED", "DEAD_LETTER", "CANCELLED"}


@dataclass
class Violation:
    invariant: str
    job_id: str | None
    detail: str
    evidence: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "invariant": self.invariant,
            "job_id": self.job_id,
            "detail": self.detail,
            "evidence": self.evidence,
        }


def is_quiesced(q) -> bool:
    """True when every durable intent has been delivered and no lease can
    still expire into a retry."""
    undelivered = [jid for jid in q.outbox if jid not in q.effects]
    if undelivered:
        return False
    return not any(job.state in ("LEASED", "RUNNING") for job in q.jobs.values())
def check_queue(q) -> list[Violation]:
    """Run every invariant over a queue. Returns the full violation list
    (empty when the queue honours the documented guarantees)."""
    violations: list[Violation] = []
    quiesced = is_quiesced(q)

    # Global journal monotonicity (attempts.seq is an identity sequence).
    last_seq = 0
    for row in q.journal.rows:
        if row["seq"] <= last_seq:
            violations.append(Violation(
                "journal_seq_monotonic", row["job_id"],
                f"seq {row['seq']} did not increase over {last_seq}",
                [last_seq, row["seq"]]))
        if row["token"] < 0:
            violations.append(Violation(
                "journal_token_nonneg", row["job_id"],
                f"negative fencing token {row['token']}", [row["seq"]]))
        last_seq = row["seq"]

    for job_id, job in sorted(q.jobs.items()):
        rows = q.journal.for_job(job_id)
        outbox_count = 1 if job_id in q.outbox else 0
        effects_count = 1 if job_id in q.effects else 0

        # -- structural table invariants ----------------------------------
        if effects_count and not outbox_count:
            violations.append(Violation(
                "effect_requires_intent", job_id,
                "an effect exists without a durable intent (FK violation)",
                [r["seq"] for r in rows if r["kind"] in EFFECT]))
        # Effect de-duplication is a journal fact: the recipient's unique
        # inbox key admits exactly one EFFECT_RECORDED per job no matter how
        # many times delivery is attempted; every later attempt must be
        # suppressed. (The effects dict enforces the PK, so this checks the
        # recorded evidence, which is what a recipient without a unique key
        # would get wrong.)
        recorded_effects = [r for r in rows if r["kind"] == "EFFECT_RECORDED"]
        if len(recorded_effects) > 1:
            violations.append(Violation(
                "effect_dedup", job_id,
                f"{len(recorded_effects)} EFFECT_RECORDED events for one job "
                "(unique inbox key violated)", [r["seq"] for r in recorded_effects]))
        if outbox_count > 1:
            violations.append(Violation(
                "outbox_unique", job_id,
                f"{outbox_count} durable intents for one job", []))

        # -- fencing token discipline -------------------------------------
        leased_tokens = [r["token"] for r in rows if r["kind"] == "LEASED"]
        for prev, nxt in zip(leased_tokens, leased_tokens[1:]):
            if nxt <= prev:
                violations.append(Violation(
                    "fence_token_monotonic", job_id,
                    f"lease token did not increase across claims ({prev} -> {nxt})",
                    []))
        current = 0
        for r in rows:
            if r["kind"] == "LEASED":
                current = r["token"]
            elif r["kind"] in ("OUTBOX_COMMITTED", "OUTBOX_REUSED", "RUNNING",
                               "HEARTBEAT", "SUCCEEDED"):
                if r["token"] != current:
                    violations.append(Violation(
                        "fence_current_token", job_id,
                        f"{r['kind']} at seq {r['seq']} carries token "
                        f"{r['token']} but the current lease token is {current} "
                        "(stale actor)", [r["seq"]]))

        # -- terminal absorption (state machine) ---------------------------
        # SUCCEEDED and CANCELLED are hard-absorbing: SUCCEEDED admits only
        # recipient EFFECT events (the recipient may act after acknowledgement)
        # and CANCELLED admits nothing. DEAD_LETTER is operator-repairable: its
        # only legitimate successor is REQUEUED (Database.transition L179), and
        # after a repair the cycle restarts under a fresh fencing token. Any
        # other event following a terminal event is a zombie resurrection —
        # the fencing violation this invariant exists to catch.
        region = None  # hard-terminal region currently in force
        for r in rows:
            kind = r["kind"]
            if region == "SUCCEEDED":
                if kind in MUTATING:
                    violations.append(Violation(
                        "terminal_absorbing", job_id,
                        f"{kind} at seq {r['seq']} mutates state after SUCCEEDED",
                        [r["seq"]]))
                continue  # EFFECT_RECORDED / DUPLICATE_SUPPRESSED admitted
            if region == "CANCELLED":
                if kind in MUTATING or kind in EFFECT:
                    violations.append(Violation(
                        "terminal_absorbing", job_id,
                        f"{kind} at seq {r['seq']} mutates state after CANCELLED",
                        [r["seq"]]))
                continue
            if region == "DEAD_LETTER":
                if kind == "REQUEUED":
                    region = None  # operator repair restarts the cycle
                    continue
                if kind in MUTATING or kind in EFFECT:
                    violations.append(Violation(
                        "terminal_absorbing", job_id,
                        f"{kind} at seq {r['seq']} resurrects DEAD_LETTER without "
                        "operator repair (stale actor)", [r["seq"]]))
                continue
            if kind in TERMINAL_KIND:
                region = kind

        # -- terminal-state contracts (post-quiescence) --------------------
        if not quiesced:
            continue
        if job.state == "SUCCEEDED":
            if outbox_count != 1 or effects_count != 1:
                violations.append(Violation(
                    "succeeded_contract", job_id,
                    f"SUCCEEDED job must have exactly one intent and one "
                    f"effect; got outbox={outbox_count} effects={effects_count}",
                    []))
        elif job.state == "DEAD_LETTER":
            if outbox_count != 0 or effects_count != 0:
                violations.append(Violation(
                    "dead_letter_contract", job_id,
                    f"DEAD_LETTER job must have no intent and no effect; got "
                    f"outbox={outbox_count} effects={effects_count}", []))
        elif job.state == "CANCELLED":
            if outbox_count != 0 or effects_count != 0:
                violations.append(Violation(
                    "cancelled_contract", job_id,
                    f"CANCELLED job must have no intent and no effect; got "
                    f"outbox={outbox_count} effects={effects_count}", []))

    return violations
