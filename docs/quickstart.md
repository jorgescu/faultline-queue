# Replay a crash after commit

Open the [offline journal](demo/replay.html) in a browser from your local checkout. On a Git file viewer, download the HTML before opening it. The page carries seven recordings and requires no network request.

1. Choose **Crash after commit** from **Failure scenario**. Move the **Replay events** slider to its first entry.
2. Use **Next event** until you see `OUTBOX_COMMITTED`. The current fencing token is 1. Continue to `CRASH_WINDOW` and `LEASE_EXPIRED`.
3. Advance to `EFFECT_RECORDED`, then to `OUTBOX_REUSED`. The second worker now holds token 2. At `SUCCEEDED` the counters read two attempts, one intent and one effect.
4. Choose **Clean run** and move to the last entry. One worker succeeds in one attempt with one effect. Compare the [SQL guard and unique job keys](../src/main/resources/db/migration/V001__queue.sql) with the [native test assertions](../tests/integration.py).

The terminal walkthrough reads the [separately archived integration record](case-studies/faultline-evidence/run.json) from a checkout. It requires Python 3 and uses its standard library.

```sh
python3 scripts/inspect_trace.py
```

The [offline journal](demo/replay.html) is the captured Faultline instrument for producer revision `f381f565984938e172ab0eb4465f6e6411bf1632`. Its SHA-256 is `40f2e36834093ab67312f5477877ba67c65f72608366d763950699acae60891d`. Both this browser replay and the terminal walkthrough expose recorded data. To submit new jobs to a running Java service, use the [local service setup](local-service.md).
