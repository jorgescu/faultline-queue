# Recorded load trial · 2026-12-02

Locust 2.47.0 issued unique requests to a real Java HTTP server. Three clients targeted a 220 ms pacing interval for six seconds per trial with 20 ms of synthetic work per job. The server and a disposable PostgreSQL 16.2 cluster shared an x86-64 Linux host with Java 21.0.13.1 and Python 3.12.16. PostgreSQL admitted every acknowledged request and stored one recipient effect for each. HTTP percentiles come from Locust's final counters. Effect latency is measured on the database clock from job insertion to recipient commit.

| Workers | Jobs / effects | HTTP p50 / p95 | Effect p50 / p95 | Request failures |
|---:|---:|---:|---:|---:|
| 1 | 81 / 81 | 27 / 36 ms | 257.57 / 410.06 ms | 0 |
| 3 | 78 / 78 | 28 / 60 ms | 119.52 / 200.16 ms | 0 |

These are two short, paced runs. Process startup, fresh JDBC connections, host scheduling and the small sample affect the percentiles. The measurement supports this particular workload and machine. It does not establish a production throughput or scaling target.
