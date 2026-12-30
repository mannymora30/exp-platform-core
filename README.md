# exp-platform-core

An A/B testing backend: it assigns users to variants, ingests exposure and purchase
events, and reports whether a change worked and **whether the data can be trusted**.

Most wrong A/B test decisions do not come from bad math. They come from lost events,
users who switch groups, or a result that was read too early. This service is built
to catch those cases and say so.

![A finished experiment: conversion improved, revenue is inconclusive](docs/healthy.png)

## Try it

You need Docker. The first build takes a minute or two.

```sh
git clone https://github.com/mannymora30/exp-platform-core.git
cd exp-platform-core
docker compose up --build
```

Open <http://127.0.0.1:8050>. The demo creates two experiments through the public
API. One is healthy, with a planted 20% lift. In the other, the client loses about
45% of treatment exposures, and the dashboard
[refuses to trust it](docs/broken.png). The [walkthrough](docs/DEMO.md) takes two
minutes.

## How it works

```mermaid
flowchart LR
  C[Client app] -->|assign a user| API
  C -->|exposure and purchase batches| API
  D[Dashboard] -->|HTTP only| API
  subgraph API[FastAPI service]
    A[Admission control] --> R[Routes]
    R --> L[Assignment, lifecycle, statistics]
  end
  R --> P[(PostgreSQL)]
```

Python 3.11+, FastAPI, PostgreSQL 16, SQLAlchemy Core, SciPy and Plotly Dash.

## Measured results

On one GitHub-hosted machine with two virtual CPUs, shared by the service, the
database and the load generator. [Method, raw output and commands](docs/PERFORMANCE.md).

| | |
|---|---|
| **Report on 5 million exposures** | 32.0 s before the query was rewritten, 5.9 s after. Totals match an independent calculation on 300 random datasets. |
| **Ingestion** | 13,000 events/s sustained, acknowledged only after commit |
| **Emergency pause under load** | slowest of 148 took 164 ms while events streamed in |

## Five decisions worth reading

1. **Three independent hashes decide each assignment.** Raising traffic only adds
   users. Nobody already in the test moves to another variant.
   [assignment.py](src/exp_platform/domain/assignment.py)
2. **PostgreSQL prevents overlapping experiments,** not application code. An exclusion
   constraint holds even when two people press start together.
   [ARCHITECTURE.md §3](docs/ARCHITECTURE.md)
3. **Users who buy nothing count as zeros.** Dropping them is the classic bug that
   makes every result look better. [results.sql](src/exp_platform/db/sql/results.sql)
4. **Overload is decided before a worker thread is used,** so a flood of events or
   invalid keys cannot block a pause.
   [admission.py](src/exp_platform/api/admission.py)
5. **A revoked key stops at once.** Caching keys would triple assignment throughput.
   That was measured and turned down. [PERFORMANCE.md](docs/PERFORMANCE.md)

[**What broke along the way**](docs/FAILURES.md) covers ten real failures, with the
cause, the fix and the test that guards each one.

## Limitations

- This is a portfolio project. It has never served real users.
- One experiment can hold about five million exposures before its report times out.
- Rate limits, batch limits and caches are per process. With several processes, a pause
  can take up to five seconds to reach all of them.
- The test plan is fixed-horizon: results are valid once, at the planned sample size.
- Revenue intervals can be too narrow with few buyers. The report warns below 1,000 per
  variant.
- There is no way to erase one person's events yet, so use synthetic data only. The
  dashboard has no login and listens on localhost.

## What I would do next

- Keep a per-user summary table during ingestion, to report on larger experiments
- Sequential testing, so results can be checked early without inflating false positives
- CUPED, to reach a decision with fewer users
- An erasure process, before any real data

## Development

[Setup and tests](docs/DEVELOPMENT.md) · [Architecture](docs/ARCHITECTURE.md) ·
[HTTP API](docs/API.md) · [Statistics](docs/STATISTICS.md) ·
[Runbook](docs/RUNBOOK.md) · [Hard questions](docs/DEFENSE.md)

CI runs the tests on Python 3.11, 3.12 and 3.13 against real PostgreSQL, then builds the
Docker demo and clicks through it in Chrome.

AI tools wrote most of the code, tests and documentation in this repository, under the
author's direction and review. [AGENTS.md](AGENTS.md) is the specification they worked
from.

[MIT license](LICENSE)
