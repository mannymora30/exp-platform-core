# AGENTS.md: exp-platform-core

You are building an experimentation platform service: assignment, event ingestion, statistical reporting and a small internal dashboard. It is a portfolio repository for a senior backend engineer, who must be able to explain every line. Correctness and clarity beat feature count.

## 1. Working rules

1. Work on **one phase at a time** (section 6). Stop at the end of each phase, give the report in section 7, and wait for approval.
2. Follow the decisions in section 3. If you think one is wrong, say so and wait. Do not change it silently.
3. **Never invent results.** Only report test output, coverage or benchmark numbers from commands you actually ran. If you could not run something, write "NOT RUN" and why.
4. Do not weaken, skip or delete a test to make it pass. Fix the cause or report the failure.
5. Do not add a dependency, service or abstraction without a present need. Give the reason in one line.
6. No placeholders, no `TODO` in finished phases, no swallowed exceptions, no comments that restate the code.
7. Make small commits with messages that explain why. Do not claim production use or real users anywhere.

## 2. Stack

Python 3.11+, FastAPI, Pydantic v2, PostgreSQL, SQLAlchemy 2.0 Core and Alembic, SciPy, Plotly Dash, prometheus-client, pytest, Hypothesis, ruff, `mypy --strict`, Docker Compose, GitHub Actions.

Write reporting queries as plain SQL files. Integration tests run on real PostgreSQL, never SQLite or a mocked database.

**Out of scope:** Kafka, Redis, Kubernetes, microservices, user accounts, feature flags, bandits, sequential testing, CUPED. List the relevant ones under "What I would do next" in the README.

## 3. Design decisions

### 3.1 Assignment

- Pure function: no I/O, clock or randomness. Same inputs always give the same output.
- Use 10,000 buckets (basis points), from the first 8 bytes of SHA-256, big-endian, modulo 10,000.
- Encode hash inputs unambiguously (length-prefixed), so `("a", "bc")` and `("ab", "c")` cannot collide.
- Use **three independent hashes**, each with its own purpose string:
  1. **Layer:** layer salt + unit ID. Each experiment owns a bucket range in its layer, which gives mutual exclusion.
  2. **Traffic:** experiment salt + unit ID. Included when bucket < `traffic_bps`.
  3. **Variant:** experiment salt + unit ID. Mapped onto cumulative variant weights.
- Consequence to test: raising traffic only adds users. Nobody already included leaves or changes variant.
- Variant weights are integers that sum to exactly 10,000.
- Results carry a reason: `assigned`, `not_in_layer_range`, `not_in_traffic` or `not_running`.

### 3.2 Experiment lifecycle

- States: `draft -> running <-> paused -> stopped`. `running -> stopped` is allowed. `stopped` is final.
- After the first start, salt, layer, bucket range, variants, weights and metrics are **immutable**. Only traffic and state may change, and traffic may only increase. Changing weights mid-run would move users between variants and invalidate results.
- A paused experiment keeps its layer range but returns no assignments. Events are still accepted.
- PostgreSQL itself prevents overlapping ranges in a layer for running and paused experiments: an exclusion constraint on an `int4range`, using `btree_gist`. An application check alone has a race condition.
- Updates use optimistic locking through a `version` column. Every change writes an audit row in the same transaction.

### 3.3 Event ingestion

- **Assignment is not exposure.** The assignment endpoint logs nothing. Clients send an exposure when the user actually meets the treatment.
- Clients send batches (maximum 500). The server validates each item, writes valid ones with one multi-row `INSERT ... ON CONFLICT DO NOTHING`, and responds **only after commit**.
- Do not acknowledge events held only in an in-memory queue or a FastAPI `BackgroundTask`: a crash would lose data the client believes is saved. Explain in ARCHITECTURE.md when a durable log such as Kafka would become worthwhile.
- The client creates `event_id` (UUID) once and reuses it on retry. The response gives counts of accepted, duplicate and rejected, with a reason for each rejected item.
- Store `occurred_at` (client) and `received_at` (server) in UTC. Reject events more than 5 minutes in the future.
- If an exposure's variant differs from the recomputed one, store it, flag it and count it. Dropping it silently could hide an SRM bug.
- Do not partition the event tables yet. PostgreSQL requires the partition key inside every unique constraint, which weakens deduplication on `event_id` alone. Document this trade-off.

### 3.4 Metrics and statistics

- The analysis unit is the randomization unit (the user), never the event.
- Use each user's **first** exposure. Count only conversions at or after it and within the attribution window.
- **Keep exposed users with no conversions as zeros.** An inner join here is a serious bug.
- Exclude users seen in more than one variant, and report how many.
- SQL returns sufficient statistics per variant (n, sum, sum of squares). Python does the inference. Do not load user rows into Python.
- Store money as integer minor units with a currency. One currency per experiment.
- **Conversion rate:** two-proportion z-test, pooled variance for the p-value, unpooled for the confidence interval.
- **Revenue per user:** Welch's t-test with its confidence interval.
- **Relative lift:** delta-method interval. Return null with a reason if the control mean is zero or too close to zero.
- **SRM:** chi-square goodness-of-fit against configured weights, alert at p < 0.001. When SRM fails, the API marks results untrustworthy and the UI shows that before any lift.
- With more than one treatment, apply Holm correction to the p-values.
- This is a fixed-horizon test. Each experiment has a planned sample size, and results before it is reached are labelled preliminary, because repeated peeking raises false positives.
- Return "insufficient data" with a reason. Never return NaN or infinity.

### 3.5 Operations

- Cache experiment configuration in process with a 5-second TTL. Document that a pause can take up to 5 seconds to apply everywhere.
- Rate limiting is an in-process token bucket per API key. Document that the limit is per instance.
- API keys have two scopes: `ingest` and `admin`. Store only hashes. No secrets in the repository.
- Liveness does not touch the database. Readiness does, with a short timeout.
- Logs are JSON with a request ID, and never contain raw user IDs or API keys.
- Metric labels have bounded values. Never use user IDs, event IDs or raw URL paths as labels.
- Dash calls the HTTP API only. It never touches the database.

## 4. Structure, schema and API

```text
src/exp_platform/
  domain/       assignment, lifecycle, statistics (no FastAPI or SQLAlchemy imports)
  db/           tables, repositories, sql/
  api/          routes, schemas, dependencies, errors
  observability/
  config.py
  main.py
dashboard/
migrations/
tests/          unit/ integration/ statistical/
scripts/        seed_demo.py, load test
docs/           ARCHITECTURE.md
```

**Tables:** `layers`, `experiments`, `variants`, `experiment_metrics`, `exposures`, `conversions`, `experiment_audit`, `api_keys`.

**Endpoints:**

| Method and path | Purpose |
|---|---|
| `POST /v1/layers` | Create a layer |
| `POST /v1/experiments` | Create a draft |
| `GET /v1/experiments`, `GET /v1/experiments/{key}` | List (cursor pagination) and read |
| `PATCH /v1/experiments/{key}` | Edit a draft, or raise traffic |
| `POST /v1/experiments/{key}/start`, `/pause`, `/stop` | Change state (`start` also resumes) |
| `POST /v1/assignments` | Assign one unit for one or more experiments |
| `POST /v1/exposures:batch`, `POST /v1/conversions:batch` | Ingest events |
| `GET /v1/experiments/{key}/results` | SRM, metrics and warnings |
| `GET /healthz`, `/readyz`, `/metrics` | Operations |

Use one error format: RFC 9457 problem details. Use 409 for version conflicts and invalid state changes.

## 5. Required tests

- **Golden vectors:** fixed inputs with hard-coded expected buckets, so an accidental hash change fails CI.
- **Property tests:** determinism, monotonic ramping, and mutual exclusion within a layer.
- **Distribution:** 100,000 fixed IDs match the weights, and assignments in two experiments are independent.
- **Concurrency:** two overlapping experiments started at the same time: exactly one succeeds. The same event batch sent concurrently is stored once.
- **Metric SQL:** a small hand-calculated dataset covering zero converters, duplicates, a conversion before exposure, one outside the window and a user in two variants.
- **Statistics:** results match SciPy on raw data.
- **A/A simulation:** 1,000 seeded experiments with no effect give a false-positive rate between 3.5% and 6.5% at alpha 0.05.
- **Planted effect:** the 95% interval contains the true effect in about 95% of seeded simulations.
- **SRM:** a deliberately broken split is detected, and a healthy one is not.

## 6. Phases

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Blueprint only: file tree, full DDL with constraints and indexes, request and response examples, ARCHITECTURE.md draft. **No application code.** | The owner approves it |
| 1 | Assignment module, tooling, CI | Golden, property and distribution tests pass; mypy and ruff are clean |
| 2 | Schema, migrations, experiment lifecycle, assignment endpoint | Overlap and optimistic locking tests pass on PostgreSQL; migrations run up and down |
| 3 | Event ingestion | Retry, partial rejection and concurrent duplicate tests pass |
| 4 | Metrics and statistics | Hand-calculated dataset, SciPy comparison, A/A and SRM tests pass |
| 5 | Logs, metrics, health checks, rate limiting | Readiness fails when the database is down while liveness stays up |
| 6 | Dash UI and seeded demo | `docker compose up` on a clean clone shows one healthy experiment and one with SRM |
| 7 | Load test, query plans, README | Numbers include hardware, dataset size, command and raw output |

ARCHITECTURE.md covers each main decision as: context, choice, alternatives, cost, and what would make us change it. The README opens with the problem, a screenshot and the one-command start.

**Phase 8, optional, separate repository:** `exp-spark-aggregator`, a PySpark job that reads raw events, deduplicates, attributes conversions, reprocesses a lookback window for late data, and overwrites its output partitions idempotently. Its totals must match the SQL engine on the same dataset. Start only after phase 7.

## 7. Phase report

End every phase with exactly this:

```text
PHASE: <number and name>
COMMIT: <hash>
FILES CHANGED: <path: one-line purpose>
COMMANDS RUN: <each command and its raw, unedited output>
ACCEPTANCE CRITERIA: <each one: PASS / FAIL / NOT RUN, and the test that proves it>
DEVIATIONS FROM AGENTS.md: <each one and why, or "none">
DECISIONS I MADE: <choices the spec left open>
WEAKEST PART: <what a strict reviewer would criticize first>
KNOWN GAPS: <what is missing or untested>
```