"""Back up a database, lose it, and run the service on the copy.

The commands are read from the runbook, so the page cannot drift from what works.
"""

import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic
from typing import Any
from uuid import uuid4

import pytest
from conftest import migrate
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from test_event_delivery import server
from test_events import EXP, PATH
from test_experiments import BASE, draft

from exp_platform.config import database
from exp_platform.db.keys import bootstrap, digest, keys
from exp_platform.db.repositories import read
from exp_platform.domain.assignment import assign
from exp_platform.main import create_app

BUY = "/v1/conversions:batch"
USERS = 2000


@contextmanager
def disposable() -> Iterator[tuple[Engine, Engine, Engine]]:
    """Give the server, an empty source, and a target that does not exist yet."""
    owner = database()
    admin = owner.execution_options(isolation_level="AUTOCOMMIT")
    names = [f"exp_restore_{part}_{uuid4().hex}" for part in ("source", "target")]
    source, target = (create_engine(owner.url.set(database=name)) for name in names)
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE {names[0]} TEMPLATE template0")
        yield admin, source, target
    finally:
        source.dispose()
        target.dispose()
        with admin.connect() as conn:
            for name in names:
                conn.exec_driver_sql(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        owner.dispose()


def libpq(db: Engine) -> str:
    return db.url.set(drivername="postgresql").render_as_string(hide_password=False)


def contents(db: Engine) -> dict[str, list[str]]:
    """Return every row of every table as text."""
    with db.connect() as conn:
        tables = conn.exec_driver_sql(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ).scalars()
        return {
            name: list(
                conn.exec_driver_sql(
                    f"SELECT t::text FROM {name} t ORDER BY 1"
                ).scalars()
            )
            for name in tables.all()
        }


def fill(client: TestClient, db: Engine, ingest: dict[str, str]) -> list[Any]:
    """Run one experiment through the API and return the batches that were sent."""
    layer = client.post("/v1/layers", json={"key": "search", "salt": "search-2026"})
    assert layer.status_code == 201
    whole = {"start": 0, "end_exclusive": 10_000}
    body = {**draft(), "bucket_range": whole, "traffic_bps": 5000}
    assert client.post(BASE, json=body).status_code == 201
    assert client.post(PATH + "/start", json={"version": 1}).status_code == 200
    ramp = client.patch(PATH, json={"version": 2, "traffic_bps": 10_000})
    assert ramp.status_code == 200
    with db.connect() as conn:
        config = read(conn, "ranking-v1").config
    views, sales = [], []
    for i in range(USERS):
        user = {
            "event_id": str(uuid4()),
            "experiment": "ranking-v1",
            "unit_id": f"visitor-{i}",
            "occurred_at": datetime.now(UTC).isoformat(),
        }
        views.append({**user, "variant": assign(config, f"visitor-{i}").variant})
        if i % 5 == 0:
            sales.append({**user, "amount_minor": 1000 + i, "currency": "USD"})
    sent = [(EXP, views[i : i + 500]) for i in range(0, USERS, 500)] + [(BUY, sales)]
    for path, items in sent:
        reply = client.post(path, json={"items": items}, headers=ingest)
        assert reply.json()["accepted"] == len(items), reply.text
    assert client.post(PATH + "/pause", json={"version": 3}).status_code == 200
    assert client.post(PATH + "/start", json={"version": 4}).status_code == 200
    return sent


def tools() -> str:
    path = shutil.which("pg_dump")
    if path is None:
        return "none"
    return subprocess.run([path, "--version"], capture_output=True, text=True).stdout


# Newer tools write a setting that version 16 refuses, so their backups do not restore.
@pytest.mark.skipif(
    " 16." not in tools(),
    reason="needs the PostgreSQL 16 client tools. ops/test_image.sh brings them.",
)
def test_the_service_runs_on_a_restored_backup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    section = Path("docs/RUNBOOK.md").read_text().split("\n## Restore a backup\n")[1]
    backup, restore = (part.split("```")[0] for part in section.split("```sh\n")[1:3])
    token = token_urlsafe(32)
    ingest = {"Authorization": "Bearer " + token}
    with disposable() as (admin_db, source, target):
        migrate(source, "head")
        admin = {"Authorization": "Bearer " + bootstrap(source)}
        with source.begin() as conn:
            key = {"id": uuid4(), "key_hash": digest(token), "scope": "ingest"}
            conn.execute(keys.insert().values(**key))
        with TestClient(create_app(source), headers=admin) as client:
            sent = fill(client, source, ingest)
            state = client.get(PATH).json()
            report = client.get(PATH + "/results").json()
        assert (state["state"], state["version"]) == ("running", 5)
        original = contents(source)
        assert len(original["experiment_audit"]) == 5

        def run(commands: str) -> subprocess.CompletedProcess[str]:
            env = {
                **os.environ,
                "BACKUP": str(tmp_path / "backup"),
                "SOURCE_URL": libpq(source),
                "SERVER_URL": libpq(admin_db),
                "TARGET_NAME": str(target.url.database),
                "TARGET_URL": libpq(target),
            }
            return subprocess.run(
                ["sh", "-euc", commands], env=env, capture_output=True, text=True
            )

        saved = run(backup)
        assert saved.returncode == 0, saved.stderr
        source.dispose()
        with admin_db.connect() as conn:
            name = source.url.database
            conn.exec_driver_sql(f"ALTER DATABASE {name} ALLOW_CONNECTIONS false")
        with pytest.raises(OperationalError):
            source.connect()

        began = monotonic()
        restored = run(restore)
        seconds = monotonic() - began
        assert restored.returncode == 0, restored.stderr
        rows = sum(len(table) for table in original.values())
        with capsys.disabled():
            print(f"restored {rows:,} rows in {seconds:.2f} s")
        assert contents(target) == original

        with server(target) as (_, api):
            assert api.get(PATH, headers=admin).json() == state
            again = api.get(PATH + "/results", headers=admin).json()
            assert {**again, "as_of": None} == {**report, "as_of": None}
            totals = {
                metric["key"]: round(sum(a["n"] * a["mean"] for a in metric["arms"]))
                for metric in again["metrics"]
            }
            sales = sent[-1][1]
            revenue = sum(sale["amount_minor"] for sale in sales)
            assert again["eligible_units"] == USERS
            assert totals == {"conversion_rate": 400, "revenue_per_user": revenue}
            # The client repeats everything, as it would after losing the replies.
            for path, items in sent:
                reply = api.post(path, json={"items": items}, headers=ingest).json()
                counts = (reply["accepted"], reply["duplicate"], reply["rejected"])
                assert counts == (0, len(items), 0)
            assert contents(target) == original
            # The rules came along, not only the rows.
            rival = {**draft("rival"), "traffic_bps": 10_000}
            assert api.post(BASE, json=rival, headers=admin).status_code == 201
            start = api.post(BASE + "/rival/start", json={"version": 1}, headers=admin)
            assert start.status_code == 409, start.text

        now = contents(target)
        assert run(restore).returncode != 0
        assert contents(target) == now
