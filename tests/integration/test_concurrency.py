from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Connection, Engine, event
from test_experiments import BASE, draft, seed

from exp_platform.db.keys import AlreadyBootstrapped, bootstrap, digest


def race(
    db: Engine, prefix: str, operation: Callable[[int], Response]
) -> list[Response]:
    gate = Barrier(2, timeout=10)
    connections: set[int] = set()

    def synchronize(conn: Connection, cursor: Any, sql: str, *args: Any) -> None:
        if sql.startswith(prefix):
            connections.add(id(conn.connection.driver_connection))
            gate.wait()

    event.listen(db, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(operation, range(2)))
    finally:
        event.remove(db, "before_cursor_execute", synchronize)
    assert len(connections) == 2
    return results


def test_overlapping_starts_20_times(client: TestClient, db: Engine) -> None:
    seed(client)
    for i in range(20):
        names = [f"left-{i}", f"right-{i}"]
        for name in names:
            assert client.post(BASE, json=draft(name)).status_code == 201

        def start(n: int, names: list[str] = names) -> Response:
            return client.post(f"{BASE}/{names[n]}/start", json={"version": 1})

        outcomes = race(db, "SELECT layers.id", start)
        assert sorted(r.status_code for r in outcomes) == [200, 409]
        loser = next(r for r in outcomes if r.status_code == 409)
        assert loser.json()["type"] == "urn:exp-platform:layer-overlap"
        winner = next(r for r in outcomes if r.status_code == 200).json()
        assert winner["version"] == 2
        assert (
            client.post(f"{BASE}/{winner['key']}/stop", json={"version": 2}).status_code
            == 200
        )
    with db.connect() as conn:
        assert (
            conn.exec_driver_sql(
                "SELECT count(*) FROM experiment_audit WHERE action = 'start'"
            ).scalar_one()
            == 20
        )


def test_concurrent_version_conflict(client: TestClient, db: Engine) -> None:
    seed(client)
    path = BASE + "/ranking-v1"

    def change(n: int) -> Response:
        return client.patch(path, json={"version": 1, "traffic_bps": 2000 + n})

    results = race(db, "UPDATE experiments", change)
    assert sorted(r.status_code for r in results) == [200, 409]
    stale = next(r for r in results if r.status_code == 409).json()
    assert stale["current_version"] == 2
    assert stale["type"] == "urn:exp-platform:version-conflict"
    with db.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT version, snapshot FROM experiment_audit ORDER BY version"
        ).all()
    assert [r.version for r in rows] == [1, 2]
    assert rows[1].snapshot == client.get(path).json()


def test_first_key_race(empty: Engine) -> None:
    barrier = Barrier(2, timeout=10)

    def issue(n: int) -> str | None:
        barrier.wait()
        try:
            return bootstrap(empty)
        except AlreadyBootstrapped:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(issue, range(2)))
    assert outcomes.count(None) == 1
    token = next(value for value in outcomes if value is not None)
    with empty.begin() as conn:
        rows = conn.exec_driver_sql("SELECT key_hash, scope FROM api_keys").all()
        assert len(rows) == 1 and rows[0].scope == "admin"
        assert rows[0].key_hash == digest(token)
        conn.exec_driver_sql("UPDATE api_keys SET revoked_at = clock_timestamp()")
    with pytest.raises(AlreadyBootstrapped):
        bootstrap(empty)
