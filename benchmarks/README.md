# Empirical checks

Create a fresh loopback PostgreSQL cluster and restricted application role for each trial. Compare normal completion to losing the worker after transaction commit. Collect HTTP response status and latency for 24 submissions with one key across 12 clients. Compare fingerprints of all four durable tables across a real database process restart.

From a clean checkout, use the toolchain in the existing CI workflow. Use a new output file for every invocation. The fixture records the default seed and repetition counts.

```sh
python -m pip install --require-hashes -r benchmarks/requirements.txt && python benchmarks/prepare.py
python benchmarks/run.py --out measurements.json
```

The JSON contains source revision, workload and fixture digests, raw observations, host timing samples where measured, environment and UTC start. Synthetic inputs are privately supplied or generated for the project. The run makes no distribution grant.
