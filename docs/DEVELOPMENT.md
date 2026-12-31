# Development

You need [uv](https://docs.astral.sh/uv/) and a disposable PostgreSQL 16. uv
installs the Python version named in `.python-version`.

```sh
docker run --rm -d --name exp-test-db -e POSTGRES_HOST_AUTH_METHOD=trust \
  -p 127.0.0.1:5432:5432 postgres:16
export EXP_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/postgres
uv sync --locked --extra dev --extra demo
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict
uv run pytest -q -m "not benchmark"
ops/test_image.sh  # the same tests inside the shipped image
```

Tests create their own database and drop only that one. They never touch the
database named in `EXP_DATABASE_URL`, but the role must be able to create
databases and install `btree_gist`.

Tests marked `benchmark` assert wall-clock limits, so CI leaves them out. Run
them on a quiet machine with `uv run pytest -m benchmark -s`.

Benchmarks take 10 to 30 minutes each and need Linux. The last one kills and restarts
the PostgreSQL container it is given, so use a disposable one.

```sh
uv run python -m benchmarks.service
uv run python -m benchmarks.report 1 5 10 --plan
uv run python -m benchmarks.mixed
uv run python -m benchmarks.soak exp-test-db
```

The Spark job needs Java 17 and a 400 MB download, so it is a separate extra:

```sh
uv sync --locked --all-extras
uv run pytest -q tests/spark
```

The alert rules have their own tests:

```sh
docker run --rm -v "$PWD/ops:/ops:ro" --entrypoint promtool \
  prom/prometheus:v3.5.0 test rules /ops/alerts_test.yml
```

## Run the service without Docker Compose

Point `EXP_DATABASE_URL` at an empty database first. The second command prints
the only admin key once. Keep it out of shared terminals and shell history.

```sh
uv run alembic upgrade head
uv run python scripts/bootstrap_admin.py
uv run python scripts/api_keys.py issue ingest
uv run uvicorn exp_platform.main:create_app --factory --no-access-log
```

Start the last command again with `--port 8001` for a second instance on the same
database. They need no knowledge of each other. See
[the contract](ARCHITECTURE.md#7-several-instances-one-truth) and
[the limits](RUNBOOK.md#limits-per-process).

`scripts/api_keys.py` also has `list` and `revoke <id>`. Key management is an
offline tool on purpose: there is no HTTP route that can mint a key.

`alembic downgrade base` deletes every table and its data.

## Where things are

| Path | Contents |
|---|---|
| `src/exp_platform/domain/` | Assignment, lifecycle and statistics. No web or database imports. |
| `src/exp_platform/db/` | Transactions, keys and the report query in `sql/results.sql` |
| `src/exp_platform/api/` | Routes, request validation, errors and admission control |
| `migrations/` | The only source of the schema |
| `dashboard/` | Dash console and seeded demo. Uses the HTTP API only. |
| `benchmarks/` | Load generator, report timings, mixed workloads and the half-hour test. See [PERFORMANCE.md](PERFORMANCE.md). |
| `pipelines/` | Spark job for reports too large for one query |
| `ops/` | Alert rules and their tests |
| `tests/` | `unit`, `integration` (real PostgreSQL), `statistical`, `dashboard`, `spark`, `browser` |
