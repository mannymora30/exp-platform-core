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
```

Tests create their own database and drop only that one. They never touch the
database named in `EXP_DATABASE_URL`, but the role must be able to create
databases and install `btree_gist`.

Tests marked `benchmark` assert wall-clock limits, so CI leaves them out. Run
them on a quiet machine with `uv run pytest -m benchmark -s`.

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
| `benchmarks/` | Load generator and report timings. See [PERFORMANCE.md](PERFORMANCE.md). |
| `pipelines/` | Spark job for reports too large for one query |
| `ops/` | Alert rules and their tests |
| `tests/` | `unit`, `integration` (real PostgreSQL), `statistical`, `dashboard`, `spark`, `browser` |
