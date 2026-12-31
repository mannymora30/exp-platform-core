# exp-platform-core

[![Backend checks](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/ci.yml)
[![Docker demo](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml/badge.svg)](https://github.com/mannymora30/exp-platform-core/actions/workflows/demo.yml)

**An A/B testing backend that tells you when not to believe the result.**

Bad A/B decisions rarely come from bad math. They come from lost events, users who
switch groups, tests that were too small, and results that were read too early. This
service plans the test, assigns the users, collects the events, and refuses to call a
winner until the data earns it.

| The change works | The same change, with a tracking bug |
|---|---|
| ![A finished experiment with improved conversion and revenue](docs/healthy.png) | ![The same change appears to be a large loss, and the dashboard says do not use it](docs/broken.png) |

Both experiments test the **same change, which truly lifts conversion by 20%**. On the
right, the new page sends some buyers to checkout before their exposure event is
delivered, so its successes go missing. The change now looks like a **40% loss with
p < 0.00000001**, and a plain dashboard would tell you to kill it. This one notices that
the groups are the wrong size and marks the result "Do not use". It also points at the
cause: 201 buyers were never recorded as seeing the page. Over 300 simulated runs of this
bug, the false loss appeared every time and
[the ratio check caught 96%](tests/statistical/test_tracking_bug.py).

## Try it

You need Docker. The first build takes a minute or two.

```sh
git clone https://github.com/mannymora30/exp-platform-core.git
cd exp-platform-core
docker compose up --build
```

Open <http://127.0.0.1:8050>. The [walkthrough](docs/DEMO.md) takes two minutes.

**Short on time?** Read [the query](src/exp_platform/db/sql/results.sql) that decides who
counts, [the page of real failures](docs/FAILURES.md), and
[the review](docs/REVIEW.md) that tried to break the finished service.

## What it does

| Step | What you get |
|---|---|
| **Plan** | How many users the test needs to find the smallest lift you care about |
| **Launch** | Draft, start, ramp, pause and stop, with an audit record of every change. Experiments in the same layer never share users. |
| **Assign** | The same user always gets the same variant, with no write to the database |
| **Collect** | Batches that can be resent safely and are acknowledged only after they are stored |
| **Decide** | Conversion and revenue with intervals, and checks that mark a result as unusable when the data cannot be trusted |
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
  S --> T[(Totals file, same columns as the SQL report)]
```

Python 3.11+, FastAPI, PostgreSQL 16, SQLAlchemy Core, SciPy, Plotly Dash, and PySpark
for reports that outgrow one query.

## What it guarantees, and where that ends

| Promise | Limit | Proof |
|---|---|---|
| An acknowledged event is stored, once, however often it is resent | A client that creates a new ID for a retry is counted twice. A lost disk loses what came after the last backup. | [Connection cut at each step of a commit](tests/integration/test_faults.py) |
| After a pause is acknowledged, no instance assigns anyone | A request already in progress may finish. A client that stores its assignment is outside the promise. | [Two real processes](tests/integration/test_instances.py) |
| Raising traffic never moves anyone to another variant | | [Property tests](tests/unit) |
| Experiments in one layer never share users | | [Two starts at the same moment, 20 times](tests/integration/test_concurrency.py) |
| A revoked key stops at once, everywhere | A batch that already passed the check is stored whole | [The key revoked in the middle of a batch](tests/integration/test_faults.py) |
| Overload is refused, not queued without end | Limits apply per instance | [One kind of traffic against another](tests/integration/test_isolation.py) |

## Measured results

On GitHub-hosted machines with two virtual CPUs, shared by the service, the database and
the load generator. [Method, raw output and commands](docs/PERFORMANCE.md). These are
measurements of one small machine, not a promise about yours.

| | |
|---|---|
| **Half an hour with failures** | PostgreSQL and one of two instances were killed. All 1,656,120 events sent are stored exactly once, and the report matches the client's own count of users, buyers and money. |
| **Pause** | 313 pauses under load, 15,240 answers from both instances inside them, none assigned |
| **Report on 5 million exposures** | 29.4 s before the query was rewritten, 5.6 s after. Totals match an independent calculation on 300 random datasets. |
| **Ingestion** | 10,000 events/s on one instance, acknowledged only after commit |
| **Assignment** | 500 requests/s on one instance, each checked against PostgreSQL. Two instances on the same machine were not faster. |

## Five decisions worth reading

1. **Three independent hashes decide each assignment.** Raising traffic only adds
   users. Nobody already in the test moves to another variant.
   [assignment.py](src/exp_platform/domain/assignment.py)
2. **PostgreSQL is the only coordinator.** An exclusion constraint prevents overlapping
   experiments even when two people press start together, and every assignment reads the
   current version, so instances need no cache messages, Redis or lock service.
   [ARCHITECTURE.md](docs/ARCHITECTURE.md#7-several-instances-one-truth)
3. **Users who buy nothing count as zeros.** Dropping them is the classic bug that
   inflates every average. [results.sql](src/exp_platform/db/sql/results.sql)
4. **Overload is decided before a worker thread is used,** so a flood of events or
   invalid keys cannot block a pause.
   [admission.py](src/exp_platform/api/admission.py)
5. **A pause beats throughput.** Assigning from five-second-old memory would double
   the rate. It was measured and turned down, because an emergency stop that needs five
   seconds is not one. [PERFORMANCE.md](docs/PERFORMANCE.md#what-does-never-being-stale-cost)

[**What broke along the way**](docs/FAILURES.md) covers 17 real failures, with the
cause, the fix and the test that guards each one. The most useful one: a fix that passed
every test and then collapsed under mixed traffic.

## Limitations

- This is a portfolio project. It has never served real users.
- The API's report handles about five million exposures per experiment. Past that,
  [the Spark job](pipelines/spark_report.py) computes the same totals from raw event files.
  It has been checked for correctness, not measured at scale, and nothing schedules it.
- One PostgreSQL. If it is down, assignment answers 503 rather than guess.
- Rate, batch, report and memory limits are per process.
- Two instances were tested, on one machine. More was not, and neither was a real network
  between them.
- The test plan is fixed-horizon: results are valid once, at the planned sample size.
- Revenue intervals can be too narrow with few buyers. The report warns below 1,000 per
  variant.
- There is no way to erase one person's events yet, so use synthetic data only. The
  dashboard has no login and answers only on localhost.

## What I would do next

- Schedule the Spark job and let the API serve its results for large experiments
- Sequential testing, so results can be checked early without inflating false positives
- CUPED, to reach a decision with fewer users
- An erasure process, before any real data

## Development

[Setup and tests](docs/DEVELOPMENT.md) · [Architecture](docs/ARCHITECTURE.md) ·
[HTTP API](docs/API.md) · [Statistics](docs/STATISTICS.md) ·
[Runbook](docs/RUNBOOK.md) · [Review](docs/REVIEW.md) ·
[Hard questions](docs/DEFENSE.md)

CI runs the tests on Python 3.11, 3.12 and 3.13 against real PostgreSQL, checks the Spark
job and the alert rules, then builds the Docker demo and clicks through it in Chrome.

AI tools wrote most of the code, tests and documentation in this repository, under the
author's direction and review. [AGENTS.md](AGENTS.md) is the specification they worked
from. One of its decisions, the five-second configuration cache, was later
[replaced](docs/ARCHITECTURE.md#7-several-instances-one-truth).

[MIT license](LICENSE)
