# Run a local queue

Use Docker Compose v2 with a local Docker Engine and Python 3. Run each command from the repository root.

```sh
python3 scripts/configure.py
docker compose up --wait --build
python3 scripts/demo.py crash_after_commit_before_ack
```

Open **http://127.0.0.1:8080**. Choose **Crash after commit**, enqueue a job and use **Repeat same request**. Both responses identify the same job. Watch the lease expire and the second worker reuse its intent. For a terminal failure, select **Poison job** and enqueue it. Three failed attempts lead to the dead-letter state. An operator can enter the local admin token from the generated private configuration, then select **Repair and requeue**. Stop the lab with `docker compose down`. The named database volume preserves its rows.

The release was exercised with native PostgreSQL and Java. The Compose configuration was validated. Running the containers requires a Docker daemon. An offline HTML copy offers the same seven recorded examples and event-by-event keyboard controls.

## Run without Docker

Install Java 21 and PostgreSQL 16. Use a fresh database and a dedicated login that owns its application schema. Set `JDBC_URL`, `PGUSER`, `PGPASSWORD` and a private `ADMIN_TOKEN` of at least 20 characters. Use `mvn package` from the repository root, or use the compiled JAR from the private release. Run:

```sh
java -jar target/faultline-queue-1.0.0.jar all
```

The HTTP listener defaults to loopback. The first run applies the checked migration under an advisory lock. The service starts two independent worker processes and replaces a crashed child. The HTTP API, worker and migration can be run separately with `api`, `worker` and `migrate`.

## Inspect or reproduce

```sh
curl -s http://127.0.0.1:8080/healthz
curl -s -X POST http://127.0.0.1:8080/v1/jobs \
  -H 'Content-Type: application/json' -H 'X-Client-Id: demo' -H 'Idempotency-Key: build-001' \
  -d '{"message":"Synthetic build notification","fault":"crash_after_commit_before_ack"}'
curl -s http://127.0.0.1:8080/v1/jobs -H 'X-Client-Id: demo'
curl -s http://127.0.0.1:8080/metrics
```

For a disposable native integration run, use `mvn package`, install `tests/requirements.txt` in a virtual environment and run:

```sh
python3 tests/integration.py --pg-bin /path/to/postgresql/bin --out target/native-proof
```

The cluster is created by a non-root OS user and removed when the harness exits. On a Docker-capable Linux runner, `FAULTLINE_TESTCONTAINERS=1 mvn verify` runs the transactional matrix in a fresh container. For optional end-to-end checks install `tests/requirements-extra.txt` and Chromium using `python -m playwright install chromium`, then add `--extras` to the native command. `CHROMIUM_BIN` selects an already installed Chromium. [Performance measurements](benchmark.md)
