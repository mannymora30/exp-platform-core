# Measurements

One uvicorn process, PostgreSQL 16 with default settings, and the load generator,
all on one small GitHub-hosted machine with two virtual CPUs. The generator is a
separate process that sends at a fixed rate and measures each request from the
moment it was **due**, so a slow server cannot hide its delays.

These are synthetic measurements on shared hardware, not capacity promises. Runs
land on different processors, and an earlier one sustained 300 assignments a
second instead of 500. Compare only numbers from the same run.

Raw output: [service](../benchmarks/results/service.txt),
[report](../benchmarks/results/report.txt)

```sh
uv run python -m benchmarks.service
uv run python -m benchmarks.report 1 5 10 --plan
```

## Service, with one million exposures already stored

"Sustained" means a p99 of at most 250 ms and at most 1% of requests refused.

| Measurement | Result |
|---|---|
| Assignment | 500 requests/s sustained, p50 2.1 ms, p99 58 ms. Failed at 600/s. |
| Ingestion, 100 events a batch | 130 batches/s sustained (13,000 events/s), p50 7.4 ms, p99 173 ms. Failed at 160/s. |
| Pause during ingestion at 78 batches/s | median 7.5 ms, slowest of 148 was 164 ms |
| Pause during 300 invalid-key batches/s plus real traffic | median 8.5 ms, slowest of 127 was 134 ms |
| Real batches during that flood | 648 of 650 accepted |
| Report, idle service | median 0.65 s |
| Report during ingestion at 78 batches/s | median 2.0 s, with 8 of 780 batches refused |

The generator used at most 10% of one CPU, so it was not the limit. The server is
one Python process, and the generator, server and database share two CPUs.

## Report time by size

| Exposures | Before | After | |
|---|---|---|---|
| 1,000,000 | 6.32 s | 1.11 s | 5.7x faster |
| 5,000,000 | 31.95 s | 5.86 s | 5.5x faster |
| 10,000,000 | not run | 11.7 s | over the 10 s limit |

Same machine, same data shape: two exposures per unit and 15% as many purchases.
Time grows in line with the number of events. **The supported size is about five
million exposures per experiment.** Ten million does not finish within the 10
second limit, and the API answers `503 report-timeout`.

Two other ideas were measured in separate runs and rejected. Byte-order unit IDs saved about 12% but
need both indexes rebuilt. Raising `work_mem` to 64 MB did not help.

## What does checking every key cost?

Assignment reads its configuration from a 5 second cache, but checks the API key in
PostgreSQL every time. Caching the key as well raised the sustained rate from 500 to
1,500 requests/s in the same run (`benchmarks/variants.py`).

It was still rejected. A leaked key must stop working the moment it is revoked, and
running a second process is the cheaper way to get more throughput.
