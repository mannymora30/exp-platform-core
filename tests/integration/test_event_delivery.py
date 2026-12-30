import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from time import monotonic
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, event
from test_events import EXP, PATH, item, start


def test_opposite_order(client: TestClient, db: Engine, ingest: dict[str, str]) -> None:
    start(client)
    gate = Barrier(2, timeout=15)
    connections: set[int] = set()

    def align(conn: Connection, cursor: Any, sql: str, *args: Any) -> None:
        if "INSERT INTO exposures" in sql:
            assert "ORDER BY event_id, idx" in sql
            connections.add(id(conn.connection.driver_connection))
            gate.wait()
        assert "FOR SHARE" not in sql

    event.listen(db, "before_cursor_execute", align)
    try:
        with ThreadPoolExecutor(2) as pool:
            for _ in range(50):
                batch = [item() for _ in range(500)]
                jobs = [
                    pool.submit(client.post, EXP, json={"items": rows}, headers=ingest)
                    for rows in (batch, batch[::-1])
                ]
                results = [job.result().json() for job in jobs]
                assert sorted(
                    (r["accepted"], r["duplicate"], r["rejected"]) for r in results
                ) == [(0, 500, 0), (500, 0, 0)]
    finally:
        event.remove(db, "before_cursor_execute", align)
    with db.connect() as conn:
        total = conn.exec_driver_sql("SELECT count(*) FROM exposures").scalar_one()
    assert total == 25000
    assert len(connections) >= 2
    print(
        "50 reversed pairs, 500 events each, stored",
        total,
        "connections",
        len(connections),
    )


@pytest.mark.benchmark
def test_pause_api(client: TestClient, ingest: dict[str, str]) -> None:
    start(client)
    barrier = Barrier(9, timeout=20)

    def write() -> int:
        n = 0
        barrier.wait()
        while monotonic() < end:
            response = client.post(
                EXP, json={"items": [item() for _ in range(500)]}, headers=ingest
            )
            if response.status_code == 503:
                assert response.headers["Retry-After"] == "1"
                continue
            assert response.json()["accepted"] == 500
            n += 1
        return n

    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(write) for _ in range(8)]
        end = monotonic() + 15
        barrier.wait()
        version = 3
        timings = []
        while monotonic() < end:
            before = monotonic()
            assert (
                client.post(PATH + "/pause", json={"version": version}).status_code
                == 200
            )
            timings.append(monotonic() - before)
            assert (
                client.post(PATH + "/start", json={"version": version + 1}).status_code
                == 200
            )
            version += 2
        batches = [job.result() for job in jobs]
    print("HTTP batches", batches, "pauses", len(timings), "max_seconds", max(timings))
    assert min(batches) > 0
    assert max(timings) < 1


@contextmanager
def server(db: Engine) -> Iterator[tuple[subprocess.Popen[bytes], httpx.Client]]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        env = {
            **os.environ,
            "EXP_DATABASE_URL": db.url.render_as_string(hide_password=False),
        }
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "exp_platform.main:create_app",
                "--factory",
                "--fd",
                str(sock.fileno()),
                "--no-access-log",
            ],
            pass_fds=(sock.fileno(),),
            env=env,
        )
        try:
            with httpx.Client(
                limits=httpx.Limits(max_connections=120),
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                timeout=20,
                trust_env=False,
            ) as api:
                assert api.get("/openapi.json").status_code == 200
                yield process, api
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


def test_crash_and_lost_response(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    start(client)
    first, lost, blocked = ({"items": [item() for _ in range(10)]} for _ in range(3))
    with server(db) as (proc, api):
        assert api.post(EXP, json=first, headers=ingest).json()["accepted"] == 10
        # Drop the connection before reading the HTTP reply, then observe commit.
        request = api.build_request("POST", EXP, json=lost, headers=ingest)
        with socket.create_connection(
            ("127.0.0.1", int(api.base_url.port or 0))
        ) as raw:
            raw.sendall(
                b"POST /v1/exposures:batch HTTP/1.1\r\n"
                + b"".join(k + b": " + v + b"\r\n" for k, v in request.headers.raw)
                + b"\r\n"
                + request.content
            )
            with db.connect() as conn:
                deadline = monotonic() + 15
                while (
                    conn.exec_driver_sql("SELECT count(*) FROM exposures").scalar_one()
                    != 20
                ):
                    assert monotonic() < deadline
        assert api.post(EXP, json=lost, headers=ingest).json()["duplicate"] == 10
        with db.begin() as conn:
            conn.exec_driver_sql("""CREATE FUNCTION hold_batch() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_advisory_xact_lock(874301);
                RETURN NEW; END $$""")
            conn.exec_driver_sql(
                "CREATE TRIGGER hold_batch AFTER INSERT ON exposures "
                "FOR EACH STATEMENT EXECUTE FUNCTION hold_batch()"
            )
        with ThreadPoolExecutor(1) as pool, db.begin() as conn:
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(874301)")
            job = pool.submit(api.post, EXP, json=blocked, headers=ingest)
            deadline = monotonic() + 15
            while not conn.exec_driver_sql(
                "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                "AND objid=874301 AND NOT granted AND database=(SELECT oid "
                "FROM pg_database WHERE datname=current_database()))"
            ).scalar_one():
                assert monotonic() < deadline
            proc.kill()
            assert proc.wait(timeout=10) == -9
            with pytest.raises(httpx.TransportError):
                job.result()
        with db.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER hold_batch ON exposures")
            conn.exec_driver_sql("DROP FUNCTION hold_batch()")
    with server(db) as (_, api):
        for batch in (first, lost, blocked):
            assert api.post(EXP, json=batch, headers=ingest).status_code == 200
            assert api.post(EXP, json=batch, headers=ingest).json()["duplicate"] == 10
    with db.connect() as conn:
        stored = set(
            conn.exec_driver_sql("SELECT event_id::text FROM exposures").scalars()
        )
    assert stored == {
        r["event_id"] for batch in (first, lost, blocked) for r in batch["items"]
    }
    print("SIGKILL during INSERT, restart and replay; unique IDs", len(stored))
