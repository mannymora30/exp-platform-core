# What broke and how to reproduce it

## Overlapping starts and pauses

PostgreSQL can detect a deadlock while rewriting GiST exclusion entries.
The first repair serialized starts. Commit bcc79a0 then reproduced failures
when pause or resume rewrote an existing reservation, even though the range
stayed the same. Commit b1c562e takes the layer lock first on every such
change and retries the entire transaction after deadlock. Run
`pytest -s tests/integration/test_concurrency.py` against a disposable database.

## When readers delay the emergency stop

Each batch can share a row lock with other readers. The pause needs a
conflicting update lock. With overlapping transactions the row may stay
continuously covered even as individual holders finish. The exact wait
depends on PostgreSQL scheduling and the workload.

On PostgreSQL 16.2, eight writers each inserted 500 synthetic exposures per
transaction for 15 seconds. A control loop paused and resumed one experiment.
Without an explicit lock, 133 pauses completed and the maximum was
0.51131570900003 seconds. Adding FOR SHARE produced one pause taking
12.587834023000028 seconds. These are local database-path measurements.
The production code path in this demo uses plain reads and rechecks time
windows during reporting. Foreign-key checks remain enabled.

Run the two modes separately on a disposable instance with EXP_DATABASE_URL set.

```sh
pytest -s tests/integration/test_pause_load.py
BENCH_FOR_SHARE=1 pytest -s tests/integration/test_pause_load.py
```

## HTTP latency under load

The first TestClient replay missed the one-second target at 1.260522468999966
seconds even without FOR SHARE. The client and server share an interpreter.
Reusing expected decisions within each batch and limiting concurrent batch
processing to two per process reduced the maximum to 0.37655235199997605
seconds in the next run. This trades write throughput for pause capacity.
It is not a guarantee at higher concurrency. Waiting requests still use
worker threads. Run `pytest -s tests/integration/test_event_delivery.py`.

## Opposite-order retries

Two writers can each hold a unique-index entry the other needs. The ordered
insert sorts by UUID then input index and commits before confirming counts.
A retry uses the original event IDs. The delivery test synchronizes inserts
on separate connections. The event tests create a real advisory-lock cycle
and independently force SQLSTATE 40P01 through the retry limit.

## Worker starvation

A semaphore inside a synchronous handler kept waiting batches in worker
threads. The 100-client uvicorn benchmark holds an exclusive table lock
until the pause returns. With 120 HTTP connections available the old
pause hit a two-second read timeout. With nonblocking ASGI admission
before dependencies, 98 requests finished early and pause took
0.08904475600000694 seconds. Two writers were admitted. Replay with
unchanged IDs recovered every row exactly once. Busy clients must honor
Retry-After and retry with jitter. Run pytest -m benchmark -s on an
isolated machine. Blocking the table is a synthetic fault.
