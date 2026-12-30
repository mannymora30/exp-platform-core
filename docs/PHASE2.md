# Phase 2 review guide

Use a disposable PostgreSQL 16 instance. The test role must be allowed to
create a database and install btree_gist. Set EXP_DATABASE_URL to a
postgresql+psycopg URL for a maintenance database on that instance. Keep
credentials outside the repository. Tests create a uniquely named database
from template0 and drop only that database at teardown. They never truncate
the maintenance database.

From the root, with Python 3.11–3.13 and uv installed:

```sh
uv sync --locked --extra dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy --strict
uv run --no-sync pytest -q
```

To run the service, point EXP_DATABASE_URL at a separate, empty demo database.
The migration and bootstrap operate on that exact database. Run bootstrap once
in a trusted terminal, not CI; capture its single output in secure storage.
Do not put the token in source, command history or a ticket.

```sh
uv run --no-sync alembic upgrade head
uv run --no-sync python scripts/bootstrap_admin.py
uv run --no-sync uvicorn exp_platform.main:create_app --factory --host 127.0.0.1
```

Use the offline key CLI only from a trusted host with database access.
The issue command prints the new token once. Keep its output private.
List exposes IDs, scopes and dates, never token material. Revoke takes
a UUID from the list, not a token. Revocation leaves the audit actor intact.

```sh
uv run --no-sync python scripts/api_keys.py issue ingest
uv run --no-sync python scripts/api_keys.py list
uv run --no-sync python scripts/api_keys.py revoke --help
```

The same issue command accepts admin. There is no HTTP key-management route.
The API accepts Bearer credentials. See [API.md](API.md) sections 1–3 for payloads. The assignment route does
not write exposures. A missing experiment fails the entire batch.

The concurrency tests synchronize on distinct database connections at the
layer lock or conditional update. The rollback test forces an audit constraint
failure after the parent and children have changed. The cache test uses two
app instances and a fake clock; no sleep is necessary.

Downgrade removes the project's tables and functions, including stored data.
Only perform it on a disposable database. The shared extension remains.
