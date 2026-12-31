"""Two real server processes that share nothing but PostgreSQL."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from random import Random
from time import monotonic, sleep

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_event_delivery import server
from test_events import PATH, start

from exp_platform.domain.lifecycle import transition

ASSIGN = "/v1/assignments"


@contextmanager
def pair(db: Engine) -> Iterator[tuple[httpx.Client, httpx.Client]]:
    with server(db) as (_, left), server(db) as (_, right):
        yield left, right


def decide(api: httpx.Client, key: dict[str, str], unit: str) -> dict[str, object]:
    reply = api.post(
        ASSIGN, json={"unit_id": unit, "experiments": ["ranking-v1"]}, headers=key
    )
    assert reply.status_code == 200, reply.text
    decision: dict[str, object] = reply.json()["assignments"][0]
    return decision


def test_instances_agree_before_and_after_a_ramp_and_a_restart(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    start(client)
    units = [f"shopper-{i}" for i in range(300)]
    rng = Random(11)

    def ask(api: httpx.Client) -> dict[str, dict[str, object]]:
        order = rng.sample(units, len(units))
        with ThreadPoolExecutor(8) as pool:
            return dict(
                zip(
                    order,
                    pool.map(lambda u: decide(api, ingest, u), order),
                    strict=True,
                )
            )

    def both(
        left: httpx.Client, right: httpx.Client
    ) -> tuple[dict[str, dict[str, object]], dict[str, dict[str, object]]]:
        with ThreadPoolExecutor(2) as pool:
            one, two = pool.submit(ask, left), pool.submit(ask, right)
            return one.result(), two.result()

    with pair(db) as (left, right):
        before, other = both(left, right)
        assert before == other
        ramp = client.patch(PATH, json={"version": 3, "traffic_bps": 6000})
        assert ramp.status_code == 200
        after, other = both(left, right)
        assert after == other
    with server(db) as (_, restarted):
        assert ask(restarted) == after
    kept = [u for u in units if before[u]["variant"]]
    assert kept and all(after[u]["variant"] == before[u]["variant"] for u in kept)
    assert sum(bool(after[u]["variant"]) for u in units) > len(kept)


def test_no_instance_assigns_after_an_acknowledged_pause(
    client: TestClient, db: Engine, admin: dict[str, str], ingest: dict[str, str]
) -> None:
    """Load the second instance throughout, so its state is as warm as it gets."""
    start(client)
    decisions: list[tuple[float, float, object]] = []
    paused: list[tuple[float, float]] = []
    with pair(db) as (left, right), ThreadPoolExecutor(4) as pool:
        end = monotonic() + 8

        def load() -> None:
            while monotonic() < end:
                began = monotonic()
                reason = decide(right, ingest, "visitor-11")["reason"]
                decisions.append((began, monotonic(), reason))

        jobs = [pool.submit(load) for _ in range(4)]
        version = 3
        while monotonic() < end:
            reply = left.post(PATH + "/pause", json={"version": version}, headers=admin)
            acknowledged = monotonic()
            assert reply.status_code == 200
            sleep(0.25)
            paused.append((acknowledged, monotonic()))
            reply = left.post(
                PATH + "/start", json={"version": version + 1}, headers=admin
            )
            assert reply.status_code == 200
            version += 2
        for job in jobs:
            job.result()
    late = [
        reason
        for began, ended, reason in decisions
        # One still running at the resume may rightly see the experiment running.
        if any(ack < began and ended < resumed for ack, resumed in paused)
    ]
    wrong = sum(reason == "assigned" for reason in late)
    print(f"pauses {len(paused)}, requests inside a pause {len(late)}, wrong {wrong}")
    assert len(late) > 100 and wrong == 0
    assert any(reason == "assigned" for *_, reason in decisions)


def test_conflicting_commands_leave_one_valid_history(
    client: TestClient, db: Engine, admin: dict[str, str]
) -> None:
    start(client)
    accepted = []

    def storm(job: tuple[int, httpx.Client]) -> None:
        seed, api = job
        rng = Random(seed)
        for _ in range(60):
            now = api.get(PATH, headers=admin).json()
            command = rng.choice(["pause", "start", "ramp"])
            if command == "ramp":
                body = {
                    "version": now["version"],
                    "traffic_bps": now["traffic_bps"] + 1,
                }
                reply = api.patch(PATH, json=body, headers=admin)
            else:
                body = {"version": now["version"]}
                reply = api.post(f"{PATH}/{command}", json=body, headers=admin)
            assert reply.status_code in (200, 409), reply.text
            if reply.status_code == 200:
                accepted.append(reply.json()["version"])

    with pair(db) as (left, right), ThreadPoolExecutor(6) as pool:
        list(pool.map(storm, enumerate([left, right] * 3)))
    with db.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT version, action, snapshot FROM experiment_audit ORDER BY version"
        ).all()
    # Every accepted command is one version, and replaying them is always legal.
    assert sorted(accepted) == [r.version for r in rows][3:]
    assert [r.version for r in rows] == list(range(1, len(rows) + 1))
    state, traffic = "running", rows[2].snapshot["traffic_bps"]
    for row in rows[3:]:
        if row.action == "ramp":
            assert row.snapshot["traffic_bps"] == traffic + 1
            traffic += 1
        else:
            command = "start" if row.action == "resume" else row.action
            state, action = transition(state, command)  # type: ignore[arg-type]
            assert action == row.action
        assert row.snapshot["state"] == state
    print(f"accepted {len(accepted)} of 360 conflicting commands")
