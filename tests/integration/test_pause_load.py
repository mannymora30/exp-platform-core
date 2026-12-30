
"""Database-path comparison. Enable the adverse control only in a disposable DB."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import monotonic
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_experiments import BASE, seed

from exp_platform.db.repositories import change


@pytest.mark.benchmark
def test_pause_under_ingestion(client: TestClient, db: Engine) -> None:
    seed(client)
    assert (
        client.post(BASE + "/ranking-v1/start", json={"version": 1}).status_code == 200
    )
    with db.connect() as conn:
        actor: UUID = conn.exec_driver_sql(
            "SELECT id FROM api_keys WHERE scope='admin'"
        ).scalar_one()
    shared = os.getenv("BENCH_FOR_SHARE") == "1"
    gate = Barrier(9, timeout=20)
    # Keep the payload identical across modes. Isolate row locking from
    # networking, JSON validation and the application thread pool.
    query = """
        INSERT INTO exposures(event_id,experiment_id,unit_id,observed_variant,
            expected_variant,occurred_at)
        SELECT gen_random_uuid(),id,concat('u-',n),'control','control',
               statement_timestamp()
        FROM experiments CROSS JOIN generate_series(1,500) n
        WHERE experiment_key='ranking-v1' ORDER BY 1
    """

    def writer() -> int:
        count = 0
        with db.connect() as conn:
            gate.wait()
            while monotonic() < end:
                with conn.begin():
                    if shared:
                        conn.exec_driver_sql(
                            "SELECT id FROM experiments FOR SHARE"
                        ).all()
                    assert conn.exec_driver_sql(query).rowcount == 500
                count += 1
        return count

    times = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(writer) for _ in range(8)]
        end = monotonic() + 15
        gate.wait()
        version = 2
        while monotonic() < end:
            start = monotonic()
            change(db, "ranking-v1", version, actor, "pause")
            times.append(monotonic() - start)
            change(db, "ranking-v1", version + 1, actor, "start")
            version += 2
        batches = [f.result() for f in futures]
    print(
        "FOR SHARE",
        shared,
        "writers",
        len(batches),
        "batch_size",
        500,
        "seconds",
        15,
        "batches",
        batches,
        "pauses",
        len(times),
        "max_seconds",
        max(times),
    )
    assert min(batches) > 0
    if not shared:
        assert max(times) < 1
