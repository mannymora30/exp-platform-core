"""One kind of traffic must not be able to take down another."""

import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_event_delivery import server
from test_events import EXP, PATH, item, start

from exp_platform.api.bodies import FREE_BODY

BLOCK = "LOCK TABLE exposures IN ACCESS EXCLUSIVE MODE"


def test_slow_reports_do_not_starve_assignment(
    client: TestClient, db: Engine, admin: dict[str, str], ingest: dict[str, str]
) -> None:
    start(client)
    body = {"unit_id": "visitor-11", "experiments": ["ranking-v1"]}
    with server(db) as (_, api), ThreadPoolExecutor(30) as pool:
        with db.begin() as conn:
            conn.exec_driver_sql(BLOCK)
            reports = [
                pool.submit(api.get, PATH + "/results", headers=admin)
                for _ in range(30)
            ]
            wait(reports, timeout=1)
            codes = [
                api.post("/v1/assignments", json=body, headers=ingest).status_code
                for _ in range(20)
            ]
        for report in reports:
            report.result()
        assert api.get(PATH + "/results", headers=admin).status_code == 200
    print("assignment while 30 reports hang", codes)
    assert codes == [200] * 20


@pytest.mark.parametrize(
    ("path", "host"),
    [("/v1/exposures%3Abatch", "service"), (EXP, "service/elsewhere?")],
)
def test_no_spelling_of_the_url_skips_admission(
    client: TestClient,
    db: Engine,
    admin: dict[str, str],
    ingest: dict[str, str],
    path: str,
    host: str,
) -> None:
    """Enough blocked batches to use every worker thread, if they were let in."""
    start(client)
    headers = {**ingest, "Host": host}
    with server(db) as (_, api), ThreadPoolExecutor(60) as pool:
        assert api.post(EXP, json={"items": [item()]}, headers=ingest).is_success
        with db.begin() as conn:
            conn.exec_driver_sql(BLOCK)
            jobs = [
                pool.submit(api.post, path, json={"items": [item()]}, headers=headers)
                for _ in range(60)
            ]
            done, waiting = wait(jobs, timeout=1.5)
            print(f"{path} via {host}: refused {len(done)}, inside {len(waiting)}")
        for job in jobs:
            job.result()
    assert len(waiting) <= 2


def resident(pid: int) -> int:
    fields = Path(f"/proc/{pid}/statm").read_text().split()
    return int(fields[1]) * 4096


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_unfinished_uploads_cannot_grow_memory_without_limit(
    client: TestClient, db: Engine, admin: dict[str, str]
) -> None:
    start(client)
    head = b"POST /v1/exposures:batch HTTP/1.1\r\nHost: x\r\n"
    head += b"Content-Length: 1048576\r\n\r\n"
    with server(db) as (process, api):
        # Threads and connections cost memory once. Uploads are what is measured.
        with ThreadPoolExecutor(40) as pool:
            list(pool.map(lambda _: api.get("/readyz"), range(200)))
        before = resident(process.pid)
        sockets = []
        for _ in range(150):
            raw = socket.create_connection(("127.0.0.1", int(api.base_url.port or 0)))
            raw.settimeout(5)
            sockets.append(raw)
            with suppress(OSError):
                raw.sendall(head + b" " * 1_000_000)
        # The emergency stop still works while the uploads hang.
        pause = api.post(PATH + "/pause", json={"version": 3}, headers=admin)
        grown = (resident(process.pid) - before) / 2**20
        for raw in sockets:
            raw.close()
    print(f"150 unfinished 1 MB uploads grew memory by {grown:.0f} MiB")
    assert pause.status_code == 200
    assert grown < 80


def test_uploads_without_a_key_cannot_crowd_out_real_batches(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    start(client)
    head = b"POST /v1/exposures:batch HTTP/1.1\r\nHost: x\r\n"
    head += b"Content-Length: 1048576\r\nAuthorization: Bearer made-up\r\n\r\n"
    sockets = []
    with server(db) as (_, api):

        def refused(size: int) -> bool:
            """Leave an upload unfinished, and see whether it is turned away."""
            address = ("127.0.0.1", int(api.base_url.port or 0))
            sockets.append(socket.create_connection(address))
            sockets[-1].sendall(head + b" " * size)
            sockets[-1].settimeout(0.02)
            try:
                return bool(sockets[-1].recv(1))
            except OSError:
                return False

        first = api.post(EXP, json={"items": [item()]}, headers=ingest)
        assert first.status_code == 200
        # Large uploads first, then smaller ones until not even those fit.
        while not refused(1_000_000):
            pass
        while not refused(100_000):
            pass
        full = {"items": [item(unit_id="u" * 100) for _ in range(500)]}
        assert len(json.dumps(full)) > 2 * FREE_BODY
        replies = [api.post(EXP, json=full, headers=ingest) for _ in range(5)]
        for raw in sockets:
            raw.close()
    print(f"{len(sockets)} uploads without a key, then", replies)
    assert [r.status_code for r in replies] == [200] * 5
