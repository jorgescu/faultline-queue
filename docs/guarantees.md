# Consistency and data model

Each submission runs under PostgreSQL READ COMMITTED. The unique constraint on (client, idempotency key) resolves competing inserts. A later statement reads the winner after it commits, then compares the normalized JSONB request. Equal requests resolve to the original job. A different payload returns HTTP 409. Correlation IDs identify the initial submission across the journal.

| Table | Stored fact | Ordering or constraint |
|---|---|---|
| jobs | Current state, request, lease, retry budget and next eligible time | Client/key unique. Token increases on each claim, across repairs. |
| attempts | Committed domain events, including heartbeats and decisions | Identity sequence and job index. Sequence gaps after rollback are normal. |
| outbox | Durable synthetic notification intent | One intent per job ID. |
| effects | Recipient's recorded synthetic notification | Unique job ID, with a foreign key to the outbox. |
| schema_changes | Applied version and content hash | A mismatch stops startup. |

Workers claim one available row with `FOR UPDATE SKIP LOCKED`. Start, heartbeat, publication and acknowledgement check ownership, token and database time. Expiry is evaluated again when another process reaps the row. The row lock serializes the final check and mutation. A stale worker cannot publish or acknowledge after losing its lease. Jobs with durable intents remain ineligible for cancellation. At the final allowed attempt, the reaper reconciles an existing committed intent to success.

Commit boundaries matter. Submission and QUEUED are atomic. Leasing and RUNNING are distinct transactions, so a process can also disappear between them. The outbox intent and its journal event commit together. Recipient insertion and its journal event commit together. Acknowledgement has its own transaction. The recipient can act before or after acknowledgment. The worker retries a lost connection with bounded delay. A timed-out job becomes eligible after the reaper's bounded exponential delay plus deterministic jitter. PostgreSQL time determines that delay.

Short transactions and skipped locks support competing workers. Continuous progress requires an available database and at least one running worker. Retry budgets allow terminal dead-lettering. The schedule offers no strict FIFO or starvation-freedom guarantee. A multi-region or public multi-tenant deployment would also require separate authentication, authorization, tenant policies, rate limits and disaster-recovery operations. [PostgreSQL locking documentation](https://www.postgresql.org/docs/16/sql-select.html)
