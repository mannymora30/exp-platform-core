from concurrent.futures import ThreadPoolExecutor, wait
from threading import Barrier
from time import monotonic

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_event_delivery import server
from test_events import EXP, PATH, item, start


@pytest.mark.benchmark
def test_pause_under_pressure(
    client: TestClient, db: Engine, ingest: dict[str, str], admin: dict[str, str]
) -> None:
    start(client)
    gate = Barrier(101, timeout=20)
    rows = [item() for _ in range(100)]
    with server(db) as (_, api), ThreadPoolExecutor(100) as pool:

        def write(i: int) -> int:
            gate.wait()
            r = api.post(EXP, json={"items": [rows[i]]}, headers=ingest)
            if r.status_code == 503:
                assert int(r.headers["Retry-After"]) >= 1
            else:
                assert r.status_code == 200 and r.json()["accepted"] == 1
            return r.status_code

        with db.begin() as conn:
            conn.exec_driver_sql("LOCK TABLE exposures IN ACCESS EXCLUSIVE MODE")
            jobs = [pool.submit(write, i) for i in range(100)]
            gate.wait()
            # The two admitted writers are blocked until the pause returns.
            done, _ = wait(jobs, timeout=1)
            print("completed before unlock", len(done))
            before = monotonic()
            r = api.post(PATH + "/pause", headers=admin, json={"version": 3}, timeout=2)
            delay = monotonic() - before
            print("pause seconds", delay)
            assert r.status_code == 200 and delay < 1
        codes = [job.result() for job in jobs]
        assert codes.count(503) >= 98 and 200 in codes
        for row, code in zip(rows, codes, strict=True):
            reply = api.post(EXP, json={"items": [row]}, headers=ingest)
            assert reply.json()["duplicate" if code == 200 else "accepted"] == 1
        with db.connect() as c:
            assert set(
                c.exec_driver_sql("select event_id::text from exposures").scalars()
            ) == {row["event_id"] for row in rows}
