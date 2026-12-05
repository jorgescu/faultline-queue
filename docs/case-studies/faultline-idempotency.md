# What survives a worker crash?

A worker dies after writing its intent and before acknowledging the job. Two runs with equal work reveal what the lease, the outbox and the recipient can each remember.

A worker has written a notification to the database. Its next job is to acknowledge the queue entry. Between those two calls, the process dies. If you were the replacement worker, what would you trust? The queue still says the job is running. The original process cannot tell you how far it got. Sending the notification again risks a duplicate. Declaring success risks losing work if the crash happened one transaction earlier.

Faultline makes that decision observable. It runs a Java worker against PostgreSQL and represents the recipient’s effect as a durable row. In the recorded incident, the first worker exited with signal 9. Two attempts eventually produced one notification intent and one recorded effect. Understanding that result takes four questions. Which request does this job represent? Who may advance it now? What survived the first worker? What has the recipient already recorded?

## Where the ambiguity begins

Consider a design with two steps. The worker sends a message and then sets a completed flag. The flag is still false when its replacement arrives. That observation fits two histories equally well. The message may never have left the worker, or the recipient may already have accepted it. Reversing the operations changes which failure you risk. If the worker sets the flag first and then dies, the queue can appear complete while the message has yet to leave.

That thought experiment becomes testable when the message is a database-backed intent and the acknowledgement has its own transaction. In the implementation, the transaction helper disables autocommit, calls the supplied operation, commits, then returns. The worker’s post-commit fault runs after that return and before the call that acknowledges the job. The pre-commit fault sits inside the operation, before the helper can commit. Moving this single kill point across the boundary changes what the replacement can find. [Transaction helper](../../src/main/java/lab/faultline/Database.java#L35) · [Worker fault windows](../../src/main/java/lab/faultline/Worker.java#L131)

## Three keys carry different promises

The client supplies an *idempotency key* with its request. Faultline scopes that key to the client label and attempts to insert a job. If another insertion has already won, it looks up the existing job using the normalized JSON request as well. A matching request returns the original job. Reusing the key for a different request returns HTTP 409. This protects a client that lost the response to its first submission. It also exposes a programming error that could otherwise connect a new piece of work to the wrong result. [Submission transaction](../../src/main/java/lab/faultline/Database.java#L110)

The job ID identifies that logical unit of work throughout its life. Every new claim increments a separate lease version, or fencing token. The first worker holds token 1 and the next may hold token 2 for the same job. While checking permission to publish, PostgreSQL locks the job row and verifies its running state, owner, token and unexpired database-clock lease. A stalled worker can wake up with an intact copy of token 1. Its memory has survived, but the row now decides whether that token carries authority. [Guard and claim predicates](../../src/main/resources/db/migration/V001__queue.sql#L30)

The recipient keys its synthetic effect by job ID. Keying it by lease version instead would give every legitimate retry a new identity and permit another effect for precisely the same job. Keying worker ownership only by job ID would have the opposite problem. An earlier attempt could mistake continued existence of the job for continued authority over it. Fixing submission races, fencing workers and deduplicating recipient effects each requires an identity whose lifetime matches the thing being protected. [Outbox and effect schema](../../src/main/resources/db/migration/V001__queue.sql#L20)

## Read the journal across the crash

![Six selected entries from the post-commit crash, showing a committed intent under token 1, an effect, and acknowledgement under token 2.](faultline-evidence/faultline.svg)

The diagram selects six events from one integration run. The table gives their text equivalents. Sequence numbers order entries in the producer journal. They measure neither milliseconds nor the number of unsuccessful requests.

| Journal entry | Token | Observation |
| --- | --- | --- |
| 46 | 1 | The first attempt committed the outbox intent. |
| 47 | 1 | The worker recorded the fault window and exited before acknowledgement. |
| 48 | 1 | The reaper observed an expired lease. |
| 50 | 1 | The recipient inserted the synthetic effect for the existing intent. |
| 53 | 2 | The replacement found the outbox row and reused it. |
| 54 | 2 | The replacement acknowledged the job. |

After the first worker died, the harness queried both the outbox count and the job state. It found one row and a job still marked running. When the replacement tried to publish, the unique outbox key already existed. The SQL function inspected the affected-row count and recorded `OUTBOX_REUSED`. That event explains why a second attempt leaves the intent count unchanged. A reader looking only at the eventual success flag would miss this distinction. [Publish and acknowledge](../../src/main/resources/db/migration/V001__queue.sql#L60) · [Crash assertions](../../tests/integration.py#L148)

The publish transaction makes the decision visible in its row count. The SQL below comes from lines 63–67 of the migration.

```sql
 IF NOT fl_guard(j,w,v) THEN RETURN false; END IF;
 INSERT INTO outbox(job_id,payload,token) SELECT id,jsonb_build_object('kind','synthetic_notification','message',request->>'message'),v
 FROM jobs WHERE id=j ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS inserted=ROW_COUNT;
 PERFORM fl_event(j,v,CASE WHEN inserted=1 THEN 'OUTBOX_COMMITTED' ELSE 'OUTBOX_REUSED' END,'One durable intent per job'); RETURN true;
```

Entry 50 has token 1 even though the first worker is dead. The delivery function reads the token stored **on the outbox row** when recording its journal entry. That number identifies the intent’s provenance. It does not identify a live process making the delivery. A later worker step first reaps expired leases and dispatches an outstanding intent before it tries to claim a job. In this run the recipient therefore recorded the effect before the replacement acknowledged the job. In the no-fault run the journal put acknowledgement first. The invariant is the durable relationship between rows. Either observable order is possible. [Delivery function](../../src/main/resources/db/migration/V001__queue.sql#L75) · [Worker dispatch order](../../src/main/java/lab/faultline/Worker.java#L62)

## Hold the workload fixed

The native suite gives its no-fault job 950 milliseconds of work so it can also exercise heartbeats. Its post-commit crash job has zero configured work. Comparing elapsed times between those two jobs would confound fault injection with workload. A second probe used a fresh database and submitted two jobs with the same message, zero configured work and three allowed attempts. They had separate identities so request deduplication would not merge the experiments. Only the fault selection differed in the execution settings.[^scope]

| Observation | No injected fault | Post-commit crash |
| --- | --- | --- |
| First worker exit code | 0 | −9 |
| State after the first worker | SUCCEEDED | RUNNING |
| Outbox rows and effect rows at that point | 1 and 0 | 1 and 0 |
| Eventual attempts, outbox rows, effect rows | 1, 1, 1 | 2, 1, 1 |

The companion package includes the matched-workload probe. Its two jobs are recorded together in the [run data](faultline-evidence/run.json).

The intermediate read is the most revealing one. A successful acknowledgement alongside zero effect rows is a legal state here. The queue promises a durable intent, and a later dispatch can act on it. If an operator wants to answer “has the recipient observed this?”, the effect record is the evidence to inspect. The matched probe ran each worker as a separate one-step process, which gave it a clean observation point before starting the next one.

## Try to falsify the explanation

Move the crash inside the publish transaction. The first worker still dies by signal 9, but this time the harness finds zero committed outbox rows. After lease expiry, token 2 inserts a fresh intent. The eventual totals again read two attempts, one intent and one effect. The difference between `OUTBOX_COMMITTED` and `OUTBOX_REUSED` tells you which of the two incident histories actually occurred. Counting final rows alone cannot discriminate between them. [Fault matrix assertions](../../tests/integration.py#L164)

Now keep the old worker alive long enough to compete with its replacement. The suite races ten claims for one available job. One receives a lease. After expiration and reassignment, the old token and the current token both try to publish. The old call returns false and the new one succeeds. Next, six concurrent calls deliver the same intent. Only one reports an insertion. These checks target two independent mistakes. An obsolete owner must lose write authority, and duplicate delivery of a valid intent must leave the effect count bounded. [Contention and delivery test](../../tests/integration.py#L124)

Progress also has a cost. A permanently rejected payload consumes its retry budget and enters the dead-letter state. The suite observes three unsuccessful attempts and zero effects there. A separate case gives a post-commit crash just one permitted attempt. Recovery discovers its existing intent and reconciles the job to success. The exhaustion rule distinguishes a job that has no work product from one that has already committed it. Retrying everything indefinitely would hide that distinction from the operator. [Retry reconciliation](../../src/main/resources/db/migration/V001__queue.sql#L85) · [Exhausted-budget test](../../tests/integration.py#L180)

## What I would change

The effect table makes a useful recipient because its uniqueness check and its visible effect are the same insert. An email service, payment processor or remote device would move the boundary. If the recipient accepts a request and its response disappears, a local effect row written afterward cannot establish what the recipient did. Before adapting the worker to a real service, I would specify how that service stores the stable job ID, how long it remembers it and what evidence it returns when asked about an earlier operation.

I would then add a two-process recipient fixture. It would persist acceptance in a separate database, deliberately drop the first reply and answer a later lookup by job ID. The test would inspect both databases before allowing the queue to finish. That would exercise a lost reply across an actual process boundary and expose any mismatch between the recipient’s retention period and the queue’s retry horizon. It is an extension to this design. The present recording supports the narrower claim about the transactional synthetic recipient.

## Reproduce the result

Use producer revision `f381f565984938e172ab0eb4465f6e6411bf1632` and Java 21. From its source checkout, install the pinned Python test dependencies, provide the release JAR at `target/faultline-queue-1.0.0.jar` or build it with Maven, and point `PGBIN` at a PostgreSQL 16 binary directory containing the server and client tools. Run as an unprivileged user on Linux. The harness creates a disposable cluster, uses a dedicated application role, and directs the intentional kills at its own test workers.

```sh
python3 tests/integration.py --pg-bin "$PGBIN" --out target/native-proof
```

The article run used the release JAR, with the original application classes checked against the earlier build. The recorded run used PostgreSQL 16.2 and OpenJDK 21.0.13.1 on x86-64 Linux. Open `target/native-proof/traces.json`, select `crash_after_commit_before_ack` and locate the first commit, the crash window and the reuse event. Inspect the counters and event order across a rerun. Journal sequence numbers can move with other jobs and heartbeats. This experiment reports causal outcomes, not a latency or throughput benchmark. [Native harness](../../tests/integration.py#L53)

The practical lesson is to read a retry as three independent facts. The lease tells you who may write. The outbox tells you what the worker committed. The recipient’s ledger tells you which effect it applied. If a design cannot point to an observation for each of those questions, a success flag alone cannot explain its recovery.

[^scope]: The stock heartbeat control and crash job use different configured work times. The matched pair fixes both at zero and takes its intermediate read after each first worker exits. The archived runs retain both comparisons.

## Sources and further reading

- The ON CONFLICT clause specifies what happens when an insertion encounters a uniqueness conflict. [PostgreSQL 16 · INSERT](https://www.postgresql.org/docs/16/sql-insert.html)
- The locking clause explains how SKIP LOCKED allows queue consumers to move past a locked row. [PostgreSQL 16 · SELECT](https://www.postgresql.org/docs/16/sql-select.html)
