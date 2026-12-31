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
            path = f"{BASE}/{names[n]}/start"
            response: Response = client.post(path, json={"version": 1})
            return response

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
        body = {"version": 1, "traffic_bps": 2000 + n}
        response: Response = client.patch(path, json=body)
        return response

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


def test_pause_resume_vs_overlapping_start(client: TestClient, db: Engine) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    other = BASE + "/competitor"
    assert client.post(BASE, json=draft("competitor")).status_code == 201
    assert client.post(path + "/start", json={"version": 1}).status_code == 200

    gate = Barrier(2, timeout=10)
    deadlocks: list[str] = []
    failures: list[tuple[str, int]] = []
    connections: set[int] = set()

    def align(conn: Connection, cursor: Any, sql: str, *args: Any) -> None:
        # Align at the first write or reservation lock, never while holding it.
        if sql.startswith(
            ("SELECT layers.id", "UPDATE experiments")
        ) and not conn.info.get("aligned"):
            conn.info["aligned"] = True
            connections.add(id(conn.connection.driver_connection))
            cursor.execute("SET LOCAL deadlock_timeout = '10ms'")
            gate.wait()

    def reset(conn: Connection) -> None:
        conn.info.pop("aligned", None)

    def observe(ctx: Any) -> None:
        if getattr(ctx.original_exception, "sqlstate", None) == "40P01":
            deadlocks.append("40P01")

    def toggle() -> None:
        version = 2
        for _ in range(1500):
            action = "pause" if version % 2 == 0 else "start"
            result = client.post(f"{path}/{action}", json={"version": version})
            if result.status_code == 200:
                version += 1
            else:
                failures.append((action, result.status_code))

    def contend() -> None:
        for _ in range(1500):
            result = client.post(other + "/start", json={"version": 1})
            if (
                result.status_code != 409
                or result.json()["type"] != "urn:exp-platform:layer-overlap"
            ):
                failures.append(("overlap", result.status_code))

    event.listen(db, "before_cursor_execute", align)
    event.listen(db, "rollback", reset)
    event.listen(db, "commit", reset)
    event.listen(db, "handle_error", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(toggle), pool.submit(contend)]
            for job in jobs:
                job.result()
    finally:
        event.remove(db, "before_cursor_execute", align)
        event.remove(db, "rollback", reset)
        event.remove(db, "commit", reset)
        event.remove(db, "handle_error", observe)
    print(
        f"pairs=1500 connections={len(connections)} 40P01={len(deadlocks)}"
        f" failures={failures}"
    )
    assert len(connections) >= 2
    assert not failures
    assert not deadlocks
    assert client.get(path).json()["version"] == 1502
    assert client.get(other).json()["version"] == 1


def test_reservation_lock_order(client: TestClient, db: Engine) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    locks: list[str] = []

    def trace(conn: Connection, cursor: Any, sql: str, *args: Any) -> None:
        if sql.startswith("SELECT layers.id") and "FOR NO KEY UPDATE" in sql:
            locks.append("layer")
        elif sql.startswith("UPDATE experiments"):
            locks.append("experiment")

    event.listen(db, "before_cursor_execute", trace)
    try:
        for version, command in enumerate(
            ("start", "pause", "start", "ramp", "stop"), 1
        ):
            locks.clear()
            if command == "ramp":
                result = client.patch(
                    path, json={"version": version, "traffic_bps": 2000}
                )
            else:
                result = client.post(f"{path}/{command}", json={"version": version})
            assert result.status_code == 200
            assert locks == ["layer", "experiment"], (command, locks)
    finally:
        event.remove(db, "before_cursor_execute", trace)
