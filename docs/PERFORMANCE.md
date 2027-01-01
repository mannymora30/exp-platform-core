# Measurements

uvicorn, PostgreSQL 16 with default settings and the load generator share one small
GitHub-hosted machine with two virtual CPUs. The generator is a separate process that
sends at a fixed rate and measures each request from the moment it was **due**, so a
slow server cannot hide its delays.

These are synthetic measurements on shared hardware, not capacity promises. The machines
differ in processor and in how busy their neighbors are. **Compare only numbers from
the same table.** "Before" is `ee71ba8`, the code before the [review](REVIEW.md), and "now" is
`6646369`. Both ran on the same machine, one after the other, with the same libraries.

Raw output: [service](../benchmarks/results/service.txt),
[mixed](../benchmarks/results/mixed.txt), [soak](../benchmarks/results/soak.txt),
[report](../benchmarks/results/report.txt). To repeat them, see
[DEVELOPMENT.md](DEVELOPMENT.md).

## Each kind of work alone

One instance, one million exposures stored, 10 seconds per rate. "Sustained" means a p99 of at most
250 ms and at most 1% of requests refused.

| Measurement | Before | Now |
|---|---|---|
| Assignment, sustained | 300/s | **500/s** |
| Assignment beyond that | At 500/s it completed only 292/s | At 600/s it completed 492/s |
| Ingestion, 100 events a batch | 100 batches/s | 100 batches/s (**10,000 events/s**) |
| Pause during 60 batches/s | median 14 ms, slowest of 119 was 144 ms | median 13 ms, slowest of 121 was **111 ms** |
| Pause during 300 invalid-key batches/s plus real traffic | slowest of 86 was 69 ms | slowest of 101 was 65 ms |
| Report, idle service | median 1.13 s | median 1.31 s |

An assignment now makes one round trip for the key and the version together, and needs one
worker thread instead of three. That is why it became faster although it no longer uses a cache.
The report became slower because it also counts buyers without an exposure. On one
million exposures that cost 11 to 16% in three runs, and 3 to 5% on five million.

Other runs during the review, on other machines, sustained 500 to 650 assignments/s and up to 130
batches/s. One run stopped at 40 batches/s for the new code and 50 for the old, because a
single disk stall failed the target. Since then the test needs two misses in a row, for both.

## All workloads together

Five million exposures stored, 200 assignments/s, 20 batches of 100 events/s and one client that asks for
reports without a pause. Medians over rounds of 30 seconds: three for the code now, two for
the code before.

| | Assignment p50 / p99 | Report | Ingestion p99 |
|---|---|---|---|
| **A** Assignment alone, before | 2.9 / 8.5 ms | | |
| **A** now | 2.4 / 4.7 ms | | |
| **B** Report alone, before | | 3.8 s | |
| **B** now | | 4.0 s | |
| **C** Assignment and report, before | 3.2 / 11 ms | 4.6 s | |
| **C** now | 3.5 / 15 ms | 4.9 s | |
| **D** All three, before | 4.6 / 147 ms | 5.4 s | 236 ms |
| **D** now | 4.7 / 72 ms | 5.8 s | 136 ms |
| **A** two instances, now | 3.8 / 7 ms | | |
| **D** two instances, now | 8.0 / 69 ms | 6.4 s | 147 ms |

No request failed in any round and there was no deadlock. Of 9,278 samples of the database,
1 showed a transaction waiting for a lock. So reports
slow assignment down through the CPU, not through locks. One report keeps
one of the two CPUs busy for its whole duration. In D the old code opened 124 connections in a minute, the
new code none.

**What this supports:** at 200 assignments/s and 2,000 events/s with a report always running,
assignment p99 stays below 100 ms on this machine. Two instances did not make it faster, since
they share the same two CPUs. They were measured for correctness, not for scaling, and nothing
here shows what separate machines would do.

### Assignment latency during a report

The sequential runs in C showed 11 → 15 ms for assignment p99. That was a
reason to investigate, not enough to establish a regression. The
[paired benchmark](../benchmarks/paired.py) keeps both versions running against
the same database and alternates which goes first. Each round runs for 20 seconds
at 200 assignments/s with a continuous report and five million exposures.

The [first](https://github.com/mannymora30/exp-platform-core/actions/runs/52970924219)
and [second](https://github.com/mannymora30/exp-platform-core/actions/runs/52972388550)
GitHub Actions runs compared `ee71ba8` with `58c3f78`. Each used three runners,
six pairs per runner. The table records assignment p99 in milliseconds,
**baseline → candidate**, including the outlier.

| Runner | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Pair 5 | Pair 6 |
|---|---:|---:|---:|---:|---:|---:|
| A1 | 8.0 → 6.4 | 8.2 → 10.0 | 11.1 → 10.4 | 10.5 → 10.3 | 9.0 → 12.3 | 9.5 → 7.3 |
| A2 | 8.6 → 8.2 | 9.3 → 138.3 | 9.0 → 7.0 | 22.3 → 7.5 | 21.8 → 9.9 | 11.6 → 8.7 |
| A3 | 11.5 → 6.0 | 8.7 → 10.9 | 7.4 → 6.2 | 14.4 → 6.7 | 17.4 → 6.0 | 7.8 → 9.3 |
| B1 | 16.2 → 14.5 | 40.9 → 18.5 | 15.2 → 10.5 | 9.5 → 16.9 | 13.4 → 10.8 | 8.9 → 8.0 |
| B2 | 7.8 → 8.1 | 8.2 → 6.5 | 8.4 → 6.1 | 8.7 → 5.6 | 8.0 → 7.0 | 6.9 → 7.0 |
| B3 | 11.2 → 7.1 | 11.5 → 8.0 | 15.9 → 6.2 | 10.2 → 9.8 | 10.5 → 16.4 | 22.1 → 9.7 |

The candidate was faster in 27 of 36 pairs. The median of the round p99s
fell from 9.85 to 8.15 ms. The geometric mean of the paired ratios was 0.84.
The benchmark's 95% bootstrap interval over all pairs was 0.70–1.05, below
the review limit of 1.20. The second run alone had a ratio of 0.79.
These are estimates of typical paired performance, not a tail-latency guarantee.
Pairs on a runner share hardware, so they are not independent machines.

One candidate round reached **138.3 ms**. The cause is unknown. It did not
recur in the second run, where the candidate's maximum round p99 was 18.5 ms.
The combined result does not rule out future stalls.

To repeat on a disposable database set up as in [DEVELOPMENT.md](DEVELOPMENT.md),
run the following from a clean checkout of the candidate:

```sh
git worktree add --detach ../before ee71ba893cda7cdd8d82ba9d8418e568e5a56023
uv run --no-sync python -m benchmarks.paired "$(realpath ../before/src)"
```

Each invocation prints six pairs and a summary. To combine runs, divide each
candidate p99 by its paired baseline p99 and pass the ratios in table order
to `interval` in `benchmarks/paired.py` (10,000 resamples, seed 7).

### Where did the 138.3 ms go?

In [A2, pair 2](https://github.com/mannymora30/exp-platform-core/actions/runs/52970924219/job/164006430815),
all 4,000 assignments and all three reports returned HTTP 200 on each version.

| Assignment latency | Median | p95 | p99 |
|---|---:|---:|---:|
| Baseline | 3.4 ms | 4.8 ms | 9.3 ms |
| Candidate | 3.2 ms | 5.2 ms | 138.3 ms |

The median barely moved. The delay was concentrated in the slowest few percent of
requests. The benchmark kept percentiles, not individual timings, so it cannot
tell us where those requests waited.

**To investigate a recurrence**, repeat the paired run above in a disposable checkout
with the temporary measurements below. First run without them as a control. Use
`--pairs 1` for a quick check, then the full six pairs.

1. In [the load generator](../benchmarks/load.py), save each assignment's time
   from scheduled arrival to send and from send to reply. Match the reply's
   `X-Request-ID` to `request.state.request_id` on [the server](../src/exp_platform/main.py).
   Sort by total latency and inspect the slowest 40 of 4,000, not separate percentiles
   for each step.
2. In [`current`](../src/exp_platform/api/routes/assignments.py), use
   `perf_counter_ns()` immediately before and after `db.connect()` and
   `authenticate_with_versions()`. Record both durations and the number of connections
   checked out before acquisition, keyed by request ID. Buffer samples in memory and
   write them at process exit. The benchmark discards server stderr.
3. A long checkout with all 15 slots busy suggests pool contention. It does not prove it:
   [checkout can also check connection health](../src/exp_platform/config.py).
   A long key/version lookup includes the database round trip, not just SQL execution.
   If both are short, inspect the send delay and the rest of the request before tuning PostgreSQL.

## Half an hour with failures

Two instances, 100 assignments/s, 8 batches/s of exposures with as many batches of purchases,
a report every 20 seconds and a pause every 5. The client keeps its own ledger and sends a batch
again until it gets an answer.

| Minute | What was done | What happened |
|---|---|---|
| 1 to 10 | Steady load | Assignment p50 3.5 ms, p99 13 to 33 ms |
| 10.5 | 160 clients flood both instances for a minute | 73,000 requests refused with 503. Memory grew by 3 MiB. |
| 13 | | p50 3.4 ms, p99 15 ms, as before the flood |
| 15.0 | PostgreSQL killed, started 20 s later | 2,190 assignments and 71 batches answered 503. Both instances recovered without a restart. |
| 19.5 | Instance 2 killed, started 15 s later | No failed request: clients moved to instance 1 |
| 30 | Steady load | p50 3.4 ms, p99 14 ms. Memory 141 and 130 MiB, after 138 and 135 in minute 10. |

Then three ledgers were compared:

- 1,380,100 exposures and 276,020 purchases were sent, and exactly that many are stored.
- The report counts the same number of users, buyers and cents.
- 313 pauses, 15,240 answers inside them, **none assigned**.

Killing the container ends PostgreSQL without a clean shutdown, but the operating system survives.
This shows recovery from a crash, not from a power failure.

## Report time by size

| Exposures | First version | Now | |
|---|---|---|---|
| 1,000,000 | 5.8 s | 1.2 s | 5.0x faster |
| 5,000,000 | 29.4 s | **5.6 s** | 5.2x faster |
| 10,000,000 | not run | 11.0 s | over the 10 s limit |

Same machine, same data shape: two exposures per unit and 15% as many purchases.
Time grows in line with the number of events. **The supported size is about five
million exposures per experiment.** Ten million does not finish within the 10
second limit, and the API answers `503 report-timeout`, never a partial report.

Two other ideas were measured in separate runs and rejected. Byte-order unit IDs saved about
12% but need both indexes rebuilt. Raising `work_mem` to 64 MB did not help.

## What does never being stale cost?

Every assignment asks PostgreSQL if the key is valid and which version is current. A variant
that trusts its memory for five seconds sustained 1,000 requests/s instead of 500 in the
same run (`benchmarks/variants.py`).

It was still rejected. A leaked key must stop working the moment it is revoked, and a pause is the
emergency stop. Before the review, only the key was checked and the configuration was
cached. That turned out to be [slower and wrong](FAILURES.md#11-a-paused-experiment-kept-running-on-the-other-instance).
