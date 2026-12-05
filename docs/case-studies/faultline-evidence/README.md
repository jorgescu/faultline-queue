# Reproduce the Faultline study

Use the Faultline source bundle at revision `f381f565984938e172ab0eb4465f6e6411bf1632`, Java 21, Linux and PostgreSQL 16 binaries as an unprivileged user. The disposable native harness starts and stops its own database and JVM workers on loopback. Install the producer’s `tests/requirements.txt` in a virtual environment. From a clean source checkout build the JAR with `mvn package` or use the verified private release JAR at `target/faultline-queue-1.0.0.jar`. This study executed the MP-17 JAR, which retains the MP-11 JVM classes and migration and updates the offline replay JavaScript. The exact byte comparison is in `jar-provenance.json`.

The following commands expect `REPO` to identify the producer checkout, `PGBIN` to identify the PostgreSQL server-and-client binary directory, and your current directory to contain these two scripts.

```sh
python3 "$REPO/tests/integration.py" --pg-bin "$PGBIN" --out raw
python3 matched_probe.py --repo "$REPO" --pg-bin "$PGBIN" --out raw/matched.json
python3 generate.py --repo "$REPO" --raw raw --out result
```

The native tests and matched probe both exited 0 in this run. They create, kill and replace their own test worker processes. `run.json` is the minimized recording. `faultline.svg` is generated from six selected events. `generate.py` validates the observed relation between deliveries, retries and final counters before writing either output. Sequence numbers, timestamps, JAR bytes after an independent toolchain build, heartbeat counts and input digests can vary across runs. Keep the archived edition when a generated capture changes. `citations.json` gives the pinned source ranges for the editorial text.
