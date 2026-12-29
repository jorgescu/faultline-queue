"""faultlab — deterministic fault-injection laboratory for Faultline Queue.

SIMULATION, not a database. The model in faultlab.model re-implements the
documented semantics of src/main/resources/db/migration/V001__queue.sql
(fl_claim, fl_start, fl_heartbeat, fl_publish, fl_ack, fl_deliver, fl_retry,
fl_reap, fl_guard, fl_fail), Worker.java (step/dispatchOne/perform with the
seven injected fault kinds) and Database.java (enqueue idempotency,
repair/cancel transitions) using an explicit simulated clock, explicit
transaction boundaries and seeded deterministic interleavings.

The authoritative execution path remains the native Java/PostgreSQL harness
(tests/integration.py, src/test/java/lab/faultline/PostgresIT.java). On hosts
without Java 21, Maven, PostgreSQL or Docker that path is BLOCKED and must be
reported as such; this laboratory is the offline substitute and every one of
its outputs carries execution_mode="simulation".

Honesty rules (docs/faultlab.md):
* The queue guarantees at-least-once worker execution with effect
  de-duplication: one durable intent (outbox) and one recorded effect per
  job. A worker may execute a job more than once. Exactly-once delivery is
  never claimed.
* Failing counterexamples (models that violate the documented guarantees)
  are preserved under faultlab/fixtures/counterexamples/ so the invariant
  checker's detection power is itself regression-tested.
"""

__all__ = ["model", "scenarios", "invariants", "counterexamples", "export_envelope"]
