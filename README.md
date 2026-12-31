# exp-platform-core

**A/B testing backend for assigning users, recording events, and flagging unreliable results.**

[Manuel “Manny” Almanzar](https://github.com/mannymora30) · Project owner and final reviewer

[![Backend checks](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml)
[![Docker demo](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml)

Python · FastAPI · PostgreSQL · Plotly Dash · PySpark for separate batch reports

[Run the demo](#run-the-demo) · [Inspect the code](#where-to-review-the-code) · [Architecture](docs/ARCHITECTURE.md) · [Measurements](docs/PERFORMANCE.md)

## When a 20% lift looks like a 39.6% loss

In this simulation, the new page raises the probability of a purchase from 30% to 36%.
A tracking bug makes the report show a **39.6% loss**. The dashboard says **Do not use**.

| Clean tracking | Missing exposures |
|---|---|
| ![The dashboard shows a conversion improvement after both groups finish](docs/healthy.png) | ![The dashboard rejects the apparent loss and flags 201 buyers without exposures](docs/broken.png) |

The client records purchases but drops the exposure event for 60% of buyers on the new page.
Without that event, the report can't attribute the purchase. The two groups were nearly
equal at assignment, but the report saw **973 control users and 752 treatment users**.
The split check flagged the imbalance. A separate warning identified **201 buyers with no matching exposure**.

[Replay the simulation](docs/DEMO.md#reproduce-the-tracking-bug). The broken data showed
a statistically significant loss in all 300 seeded trials. The split check caught **289 of 300**.
The other 11 show why a balanced split alone can't prove tracking is correct.

## Why every assignment checks PostgreSQL

After one server confirmed a pause, a second server kept assigning users from a five-second
cache. In the [reproduction](docs/FAILURES.md#11-a-paused-experiment-kept-running-on-the-other-instance),
**all 113 requests** that started after confirmation still got assignments.

The first fix passed the pause tests. Under concurrent ingestion, median assignment latency
jumped from **4 ms to over 250 ms**. The [mixed-traffic test](docs/FAILURES.md#12-that-fix-made-mixed-traffic-collapse)
exposed the cost of repeatedly opening and closing database connections.

The service now keeps 15 connections open per instance and checks the API key and configuration
version in one query. It reuses a cached configuration only if the version matches.
If PostgreSQL is unavailable, assignment returns `503` rather than guess.

In a [30-minute run](docs/PERFORMANCE.md#half-an-hour-with-failures), two instances handled
313 pauses. **None of the 15,240 requests during those pauses got an assignment.**
A request already in progress when a pause is confirmed may still finish.

## Run the demo

On an isolated local Docker host, run:

```sh
git clone https://github.com/mannymora30/exp-platform-core.git
cd exp-platform-core
docker compose up --build
```

Once the two reports print, open <http://127.0.0.1:8050> and select `missing-exposures`.
The [two-minute walkthrough](docs/DEMO.md#a-two-minute-walkthrough) shows how to compare
it with the clean experiment. Run `docker compose down` to discard the demo.

## Where to review the code

- **[Assignment](src/exp_platform/domain/assignment.py)** — Increasing traffic adds users without
  moving existing users between variants. [Two-process tests](tests/integration/test_instances.py)
  cover ramps, restarts, and pauses.
- **[Lost replies](tests/integration/test_faults.py)** — The test drops PostgreSQL’s reply after
  commit. The API returns `503` because it can't confirm the outcome. The client retries
  with the same 40 event IDs. All 40 are reported as duplicates, and no extra rows appear.
- **[Reporting SQL](src/exp_platform/db/sql/results.sql)** — A left join keeps users who bought
  nothing in the denominator. [Independent calculations](tests/integration/test_totals.py)
  check the totals on 300 seeded datasets.

[How I tested the service](docs/REVIEW.md#how-i-tested-the-service) · [17 failures and their regression tests](docs/FAILURES.md) · [HTTP API](docs/API.md) · [Statistics and sample sizing](docs/STATISTICS.md)

## Measurements and limits

Each benchmark used synthetic data on a single shared machine with two virtual CPUs.
These are not production capacity estimates.
The [benchmarks](docs/PERFORMANCE.md) measured **500 assignments/s** and **10,000 events/s**
in separate runs. A [report on five million exposures](docs/PERFORMANCE.md#report-time-by-size)
took 5.6 seconds, down from 29.4. At ten million, it exceeded the 10-second timeout.

- One PostgreSQL database serves all instances. Cross-host behavior was not tested.
  [Backup and restore](docs/RUNBOOK.md#restore-a-backup) were tested on the same server.
- The dashboard has no login and listens on loopback in the demo. Use synthetic data only:
  the service cannot erase one person's events.
- The [Spark job](pipelines/spark_report.py) has correctness tests but no scheduler or large-scale benchmark.

## What I would do next

Add individual data erasure before using real data. For larger experiments, schedule batch
reports and serve their results through the API. To support early decisions, evaluate
sequential testing rather than repeatedly checking a fixed-sample test.

## Development

I co-authored this project with AI. I directed the testing and reviewed the results.

[Setup and tests](docs/DEVELOPMENT.md) · [Runbook](docs/RUNBOOK.md) · [Release review](docs/REVIEW.md) · [MIT license](LICENSE)
