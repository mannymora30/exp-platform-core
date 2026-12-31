# exp-platform-core

**Project owner and final reviewer:** [Manuel “Manny” Almanzar](https://github.com/mannymora30).

[![Backend checks](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml)
[![Docker demo](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml)

**An A/B testing backend that can tell you when a statistically significant result is wrong.**

In this synthetic checkout experiment, the new page raises conversion from 30% to 36%.
A tracking bug makes it look like a **39.6% loss**. The dashboard says **Do not use**.

| Clean tracking | Missing exposures |
|---|---|
| ![The dashboard shows a conversion improvement after both groups finish](docs/healthy.png) | ![The dashboard rejects the apparent loss and flags 201 buyers without exposures](docs/broken.png) |

The broken client records purchases but drops the exposure event for 60% of buyers
in the new variant. Without that event, the report can't attribute the purchase.

| Broken run | Control | New page |
|---|---:|---:|
| Users assigned | 973 | 953 |
| Users with a recorded exposure | 973 | 752 |
| Buyers counted in the conversion rate | 304 | 142 |
| Reported conversion rate | 31.2% | 18.9% |

The **201 missing exposures** explain the gap. The service flags the unexpected split
between groups, even though the conversion test gives *p* < 0.00000001. A small
*p*-value can't repair missing data.

[Replay the simulation](docs/DEMO.md#reproduce-the-tracking-bug): the false loss
appeared in all 300 seeded trials. The split check caught **289 of 300**. A balanced split can still hide missing events.

## Try it

On an isolated local Docker host, run:

```sh
git clone https://github.com/mannymora30/exp-platform-core.git
cd exp-platform-core
docker compose up --build
```

Open <http://127.0.0.1:8050> after the two reports print. Select
`missing-exposures` to see the rejected result. The [two-minute walkthrough](docs/DEMO.md)
shows how to finish the clean experiment and compare the two. Run `docker compose down`
to discard the demo.

## Why every assignment checks PostgreSQL

A five-second cache let one server keep assigning users after another confirmed a pause.
In the reproduction, **113 of 113** requests that started after acknowledgment still
got assignments. The first fix checked the database on every request. It passed the
pause tests, but assignment latency jumped from 4 ms to over 250 ms at the median
when ingestion ran alongside it.

The final design checks the API key and configuration version in one query and reuses
a pool of 15 connections. If PostgreSQL is unavailable, the service returns 503
rather than guess. [Reproduction and fix](docs/FAILURES.md#11-a-paused-experiment-kept-running-on-the-other-instance)
· [Two-process regression tests](tests/integration/test_instances.py)
· [Paired latency measurements](docs/PERFORMANCE.md#assignment-latency-during-a-report)

## What it does

| Step | What you get |
|---|---|
| **Plan** | How many users the test needs to find the smallest lift you care about |
| **Launch** | Draft, start, ramp, pause and stop, with an audit record of every change. Experiments in the same layer never share users. |
| **Assign** | Within a running experiment, a traffic increase adds users without moving existing users between variants. No assignment write is needed. |
| **Collect** | Batches that can be resent safely and are acknowledged only after they are stored |
| **Decide** | Conversion and revenue intervals, with separate checks for [data quality and readiness](docs/API.md#5-inspect-results) |
| **Operate** | Several instances on one database, metrics, [tested alert rules](ops/alerts.yml), a [runbook](docs/RUNBOOK.md) and overload protection |

## How it works

```mermaid
flowchart LR
  C[Client app] -->|assign a user| API
  C -->|exposure and purchase batches| API
  D[Dashboard, localhost only] -->|HTTP only| API
  subgraph API[FastAPI service, one or more instances]
    A[Admission control] --> R[Routes]
    R --> L[Assignment, lifecycle, statistics]
  end
  R -->|the only shared state| P[(PostgreSQL)]
  E[(Raw event files)] --> S[Spark report job, run separately]
  S --> T[(Per-variant totals)]
```

Python 3.11+, FastAPI, PostgreSQL 16, SQLAlchemy Core, SciPy, Plotly Dash, and PySpark
for a separate batch reporting path.

## What the tests establish

| Behavior | Boundary | Evidence |
|---|---|---|
| An accepted event is stored once when retried with the same ID and payload | A new ID counts as a new event. Reusing an ID for a different valid event in the same event type triggers a conflict. | [Connection cut at each step of a commit](tests/integration/test_faults.py) |
| Requests that start after a confirmed pause get no assignment for that experiment | An in-flight request may finish. A client may reuse a cached assignment. | [Two real processes](tests/integration/test_instances.py) |
| Raising traffic keeps existing users in their variants | Variant weights are fixed after launch | [Property tests](tests/unit) |
| Experiments in one layer never share users | The database rejects overlapping ranges for active experiments | [Two starts at the same moment, 20 times](tests/integration/test_concurrency.py) |
| New API authorization checks reject revoked keys | A batch already authorized may finish. [Metrics have an outage exception](docs/ARCHITECTURE.md#8-operations-and-access). | [The key revoked in the middle of a batch](tests/integration/test_faults.py) |
| Batch admission bounds the queue and wait time | Limits apply per instance | [One kind of traffic against another](tests/integration/test_isolation.py) |

## Measured results

These are separate synthetic runs on GitHub-hosted machines. The service, database and
load generator share two virtual CPUs. Rates below are **not simultaneous capacity**.
[Workloads, versions and raw output](docs/PERFORMANCE.md).

| | |
|---|---|
| **Half an hour with failures** | PostgreSQL and one of two instances were killed. All 1,656,120 events sent are stored exactly once, and the report matches the client's own count of users, buyers and money. |
| **Pause** | 313 pauses under load, 15,240 answers from both instances inside them, none assigned |
| **Report on 5 million exposures** | 29.4 s before the query was rewritten, 5.6 s after. Totals match an independent calculation on 300 random datasets. |
| **Ingestion alone** | 10,000 events/s on one instance, acknowledged only after commit |
| **Assignment alone** | 500 requests/s on one instance, each checked against PostgreSQL. Two instances on the same machine were not faster. |

## Where to review the code

- [Assignment](src/exp_platform/domain/assignment.py): separate buckets for layer,
  traffic and variant make traffic increases safe without storing user assignments.
- [Event delivery](tests/integration/test_faults.py): the test drops the reply after
  PostgreSQL commits. The caller retries with the original IDs, and the report counts
  each event once.
- [Reporting SQL](src/exp_platform/db/sql/results.sql): a left join keeps people who
  bought nothing in the denominator. [An independent calculation](tests/integration/test_totals.py)
  checks the totals on 300 seeded datasets.

[What broke during development](docs/FAILURES.md) documents 17 failures and their
regression tests.

## Limitations

- This is a portfolio project tested with synthetic data, not a production deployment.
- On the measured workload, five million exposures fit within the query timeout;
  ten million did not. The separate [Spark job](pipelines/spark_report.py) passed
  correctness tests but has no scheduler or large-scale benchmark.
- One PostgreSQL. If it is down, assignment answers 503 rather than guess.
- Rate, batch, report and memory limits are per process.
- The two instances ran on one machine. Cross-host behavior was not tested.
- [One restore path](docs/RUNBOOK.md#restore-a-backup) was tested: a full backup into a new
  database on the same server. Losing a server, standby databases and restoring to a
  point in time were not.
- The test plan is fixed-horizon: results are valid once, at the planned sample size.
- Revenue intervals can be too narrow with few buyers. The report warns below 1,000 per
  variant.
- There is no way to erase one person's events yet, so use synthetic data only. The
  dashboard has no login. Compose publishes it only on loopback.
- The [image scan](docs/REVIEW.md#what-was-scanned) reports nothing for the Alpine image, but
  the scanner does not list unfixed Alpine problems. The demo is for an isolated local host.

## What I would do next

- Schedule the Spark job and let the API serve its results for large experiments
- Sequential testing, so results can be checked early without inflating false positives
- CUPED, to reach a decision with fewer users
- An erasure process, before any real data

## Development

I co-authored this project with AI tools, which drafted most of the code, tests, and documentation under my direction.

[Setup and tests](docs/DEVELOPMENT.md) · [Architecture](docs/ARCHITECTURE.md) ·
[HTTP API](docs/API.md) · [Statistics](docs/STATISTICS.md) ·
[Runbook](docs/RUNBOOK.md) · [Review](docs/REVIEW.md) ·
[Hard questions](docs/DEFENSE.md)

CI runs the tests on Python 3.11, 3.12 and 3.13 against real PostgreSQL, checks the Spark
job and the alert rules, then builds the Docker demo and clicks through it in Chrome.

[AGENTS.md](AGENTS.md) records the original design. One decision changed after testing:
the [five-second cache](docs/ARCHITECTURE.md#7-several-instances-one-truth) let a second
server keep assigning users after a confirmed pause. The service now checks the version
on each request. A request already in progress when the pause is confirmed can still finish.

[MIT license](LICENSE)
