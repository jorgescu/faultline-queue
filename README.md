# Faultline Queue

A Java 21 and PostgreSQL job queue for inspecting what happens when a worker dies between committing a notification intent and acknowledging the job. In the recorded crash, **two attempts produced one durable intent and one synthetic recipient effect**.

[Try the replay](docs/quickstart.md) · [Read the case study](docs/case-studies/faultline-idempotency.md) · [Inspect the SQL](src/main/resources/db/migration/V001__queue.sql)

![Journal excerpt. Token 1 commits an intent and expires. The recipient records one effect. Token 2 reuses the intent and acknowledges the job.](docs/case-studies/faultline-evidence/faultline.svg)

Six entries from a native Java/PostgreSQL run, in commit order. The [complete record](docs/case-studies/faultline-evidence/run.json) includes the surrounding events and the final row counts.

## Try it in two minutes

From the repository root, run the following command with Python 3. It reads the saved journal and checks its fencing tokens, event order and final counters.

```sh
python3 scripts/inspect_trace.py
```

The last line reads `SUCCEEDED | attempts=2 | outbox=1 | effects=1`. For a five-minute comparison, open the [standalone browser replay](docs/demo/replay.html) from your checkout and use the [walkthrough](docs/quickstart.md) to compare the crash with a clean delivery. To enqueue your own job, follow the [local Java/PostgreSQL or Docker Compose setup](docs/local-service.md).

## Where the guarantee comes from

| Boundary | Mechanism | Inspect |
|---|---|---|
| Request → job | A unique client/key pair maps equal normalized payloads to one job. A conflicting payload returns HTTP 409. | [Submission transaction](src/main/java/lab/faultline/Database.java#L110) |
| Worker → intent | Each lease grants a higher token. Publishing verifies the owner, token and expiry. A retry finds the original outbox row by job ID. | [Guard and publish](src/main/resources/db/migration/V001__queue.sql#L60) · [Worker](src/main/java/lab/faultline/Worker.java) |
| Intent → effect | The test recipient records a synthetic effect under a unique job ID within the same database. | [Schema](src/main/resources/db/migration/V001__queue.sql#L20) · [Recovery assertions](tests/integration.py#L164) |

A worker may execute more than once. Sending email, charging a card or calling another external recipient would require that system to support deduplication. The append-only journal grows as jobs run. The [design decisions](docs/decisions.md) and [operating guide](docs/operations.md) explain the durability and storage trade-offs.

## Verification and performance

The [native harness](tests/integration.py) drives independent JVM processes and a disposable PostgreSQL cluster. Its [recorded run](docs/case-studies/faultline-evidence/run.json) covers competing submissions, worker failure, stale fencing, duplicate delivery, database restart and restore. See the [failure matrix](docs/failures.md), [HTTP contract](src/main/resources/web/openapi.json) and [test workflow](.github/workflows/ci.yml).

In two six-second runs on one x86-64 Linux host, three paced clients submitted jobs with 20 ms of synthetic work. With one worker, effect latency p95 was **410.06 ms across 81 jobs**. With three workers it was **200.16 ms across 78 jobs**. These measurements describe the recorded workload. [Benchmark method and HTTP percentiles](docs/benchmark.md)

## Provenance and contributions

The [case study and figure](docs/case-studies/faultline-evidence/README.md) identify the source revision, recorded inputs and generator. The standalone demo is a replay of synthetic lab data. Outbound licensing for the project is undecided. Runtime dependencies retain their [individual licenses and notices](docs/third-party.md).

A proposed change to claiming, publication or delivery should include a native test that identifies the crash window, stale token or duplicate it exercises. Review the [consistency contract](docs/guarantees.md) before changing a transaction boundary.

## Verification

A committed effect survives worker loss before acknowledgement. [Verification commands, release controls and evidence boundaries](docs/ci-and-supply-chain.md). Hosted CI status awaits a run on the intended repository.

[Reproduce the benchmark and inspect its raw output](benchmarks/README.md).


## Public snapshot provenance

This source snapshot is based on archived development revision `f843e5a9e82ca58b5753c1af75212c6ea370de43`. The archived revision and historical tags cited above may not be reachable from the new public repository. Historical test and benchmark figures describe the recorded environment; hosted CI must be checked independently. No outbound open-source license has been assigned.

A later independent rebuild failed a benchmark assertion (the cause is unresolved). The separate native integration review passed; the recorded results are not a fresh benchmark pass.
