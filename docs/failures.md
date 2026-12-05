# Failure matrix

| Scenario | Injected event | Observed outcome |
|---|---|---|
| Clean run | Work longer than one lease | Heartbeat renewals, one effect. |
| Crash before commit | Linux SIGKILL while the intent transaction is open | First intent rolls back. The next token publishes it. |
| Crash after commit | Linux SIGKILL after the intent commit, before job acknowledgement | The next token reuses the intent, followed by one recorded effect. |
| Timeout | First attempt stops renewing | Reaper records expiry and retry. A later attempt succeeds. |
| Duplicate delivery | Recipient is called twice for one intent | One effect and a duplicate-suppressed event. Six concurrent calls were also tested independently. |
| Database disconnect | JDBC aborts the worker's own connection with an open intent transaction | PostgreSQL rolls back. A later lease recovers. |
| Poison job | Consumer rejects every attempt | Three attempts reach dead letter with zero effects. A separate operator repair requeues it and token four succeeds. |

Inspect the job ID and click through the journal. **OUTBOX_COMMITTED** proves an intent was durable. **EFFECT_RECORDED** is the separate recipient receipt. **SUCCEEDED** is the queue's terminal state. The default crash is injected only on the first attempt for a new job. Replaying a submission with its original key preserves the job ID. Repair preserves the original request and records an explicit operator intervention.

The replay shows snapshots captured from real local HTTP and SQL tests. Job IDs, sample text and notifications are synthetic. The static viewer makes no backend calls.
