import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from test_experiments import BASE, draft, seed

from exp_platform.api.routes.events import statement
from exp_platform.operations import exhausted, registry

EXP = "/v1/exposures:batch"
BUY = "/v1/conversions:batch"
PATH = BASE + "/ranking-v1"


def start(client: TestClient) -> None:
    seed(client)
    assert (
        client.patch(PATH, json={"version": 1, "attribution_seconds": 60}).status_code
        == 200
    )
    assert client.post(PATH + "/start", json={"version": 2}).status_code == 200


def item(**kwargs: Any) -> dict[str, Any]:
    return {
        "experiment": "ranking-v1",
        "unit_id": "visitor-11",
        "event_id": str(uuid4()),
        "occurred_at": datetime.now(UTC).isoformat(),
        "variant": "new",
        **kwargs,
    }


def buy(**kwargs: Any) -> dict[str, Any]:
    row = item(amount_minor=0, currency="USD")
    del row["variant"]
    return {**row, **kwargs}


def test_mixed(client: TestClient, ingest: dict[str, str], db: Engine) -> None:
    start(client)
    assert client.post(BASE, json=draft("other")).status_code == 201
    assert client.post(PATH + "/pause", json={"version": 3}).status_code == 200
    good = item()
    rows = [
        {**good, "unit_id": "a\0"},
        good,
        {**good, "variant": "other"},
        item(variant="unknown"),
        item(unit_id="visitor-17"),
        item(unit_id="\ud800"),
        item(experiment="other"),
        item(experiment="absent"),
        item(occurred_at="bad"),
        item(event_id="not-uuid"),
        None,
        {},
        item(unit_id="ü" * 129),
    ]
    assert client.post(EXP, json={"items": [good]}).status_code == 403
    for invalid in ([], [good] * 501):
        assert (
            client.post(EXP, json={"items": invalid}, headers=ingest).status_code == 422
        )
    response = client.post(
        EXP,
        headers={**ingest, "Content-Type": "application/json"},
        content=json.dumps({"items": rows}),
    )
    assert response.status_code == 200
    data = response.json()
    assert [
        data[k] for k in ("accepted", "duplicate", "rejected", "variant_mismatches")
    ] == [3, 0, 10, 2]
    assert [e["index"] for e in data["errors"]] == [0, 2, 5, 6, 7, 8, 9, 10, 11, 12]
    assert [e["reason"] for e in data["errors"]][:5] == [
        "invalid_text",
        "event_id_conflict",
        "invalid_text",
        "draft",
        "unknown_experiment",
    ]
    with db.connect() as conn:
        assert (
            conn.exec_driver_sql(
                "SELECT observed_variant FROM exposures WHERE event_id=%s",
                (good["event_id"],),
            ).scalar_one()
            == "new"
        )
    again = client.post(EXP, json={"items": rows[1:5]}, headers=ingest).json()
    assert again == dict(
        accepted=0,
        duplicate=3,
        rejected=1,
        variant_mismatches=0,
        errors=[{"index": 1, "reason": "event_id_conflict"}],
    )
    purchases = [buy(amount_minor=x) for x in (-1, 2**63, True, 2.5, 2**63 - 1)]
    purchases.extend([buy(currency="EUR"), buy(event_id=good["event_id"])])
    result = client.post(BUY, json={"items": purchases}, headers=ingest).json()
    assert result == dict(
        accepted=2,
        duplicate=0,
        rejected=5,
        errors=[
            {"index": i, "reason": "invalid_amount" if i < 4 else "wrong_currency"}
            for i in (0, 1, 2, 3, 5)
        ],
    )


def test_edges(client: TestClient, ingest: dict[str, str], db: Engine) -> None:
    start(client)
    # Build timestamps inside the real statement to exercise the exact server clock.
    for kind in ("exposures", "conversions"):
        query = statement(kind).replace(
            "CAST(:payload AS jsonb)",
            """(
          SELECT jsonb_agg(jsonb_build_object('idx',i,'event_id',gen_random_uuid(),
              'experiment','ranking-v1','unit_id','u','variant','new',
              'currency','USD','amount_minor',1,'occurred_at',
              statement_timestamp()+interval '5 minutes'+i*interval '1 microsecond'))
          FROM generate_series(-1,1) i)""",
        )
        with db.begin() as conn:
            result = conn.execute(text(query)).one()
            assert result.accepted == 2
            assert result.errors == [{"index": 1, "reason": "future_timestamp"}]
    assert client.post(PATH + "/stop", json={"version": 3}).status_code == 200
    config = client.get(PATH).json()
    begin = datetime.fromisoformat(config["started_at"]) - timedelta(minutes=5)
    stop = datetime.fromisoformat(config["stopped_at"])
    for endpoint, edge, reason, bad in [
        (EXP, begin, "before_start", 0),
        (EXP, stop, "after_cutoff", 2),
        (BUY, stop + timedelta(seconds=60), "after_cutoff", 2),
    ]:
        events = [
            (item if endpoint == EXP else buy)(
                occurred_at=(edge + timedelta(microseconds=i)).isoformat()
            )
            for i in (-1, 0, 1)
        ]
        data = client.post(endpoint, json={"items": events}, headers=ingest).json()
        assert data["accepted"] == 2
        assert data["errors"] == [{"index": bad, "reason": reason}]


def test_contract_limits(client: TestClient) -> None:
    fields = client.get("/openapi.json").json()["components"]["schemas"]["Layer"][
        "properties"
    ]
    assert fields["key"]["pattern"] == "^[a-z][a-z0-9_-]{0,63}$"
    assert fields["key"]["maxLength"] == 64
    assert fields["salt"]["x-max-utf8-bytes"] == 128
    assert fields["salt"]["minLength"] == 1 and fields["salt"]["pattern"]
    assert (
        client.post("/v1/layers", json={"key": "k" * 64, "salt": "ü" * 64}).status_code
        == 201
    )
    assert (
        client.post(
            "/v1/layers", json={"key": "other", "salt": "ü" * 64 + "a"}
        ).status_code
        == 422
    )


@pytest.mark.parametrize("failures", [1, 2, 3])
def test_event_deadlock(
    client: TestClient,
    ingest: dict[str, str],
    db: Engine,
    failures: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    start(client)
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE SEQUENCE tries")
        conn.exec_driver_sql(f"""CREATE FUNCTION fail_event() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
        IF nextval('tries') <= {failures} THEN
          RAISE EXCEPTION 'synthetic' USING ERRCODE='40P01';
        END IF;
        RETURN NEW;
        END $$""")
        conn.exec_driver_sql(
            "CREATE TRIGGER fail_event AFTER INSERT ON exposures "
            "FOR EACH STATEMENT EXECUTE FUNCTION fail_event()"
        )
    given_up = exhausted.labels("ingestion")._value.get()
    try:
        result = client.post(EXP, json={"items": [item(), item()]}, headers=ingest)
        with db.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT last_value FROM tries"
            ).scalar_one() == min(failures + 1, 3)
            assert conn.exec_driver_sql(
                "SELECT count(*) FROM exposures"
            ).scalar_one() == (0 if failures == 3 else 2)
        if failures == 3:
            assert result.status_code == 503
            assert not {"accepted", "duplicate", "rejected"}.intersection(result.json())
            assert (
                "40P01" in caplog.text and result.headers["x-request-id"] in caplog.text
            )
            assert "visitor-11" not in caplog.text
            assert exhausted.labels("ingestion")._value.get() == given_up + 1
        else:
            assert result.json()["accepted"] == 2
            assert exhausted.labels("ingestion")._value.get() == given_up
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER fail_event ON exposures")
            conn.exec_driver_sql("DROP FUNCTION fail_event()")
            conn.exec_driver_sql("DROP SEQUENCE tries")


def test_real_deadlock_replay(
    client: TestClient, ingest: dict[str, str], db: Engine
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic

    start(client)
    # A second transaction holds B. Ingestion acquires A and waits on B.
    # Only the first attempt forms a cycle. The competing transaction has
    # a longer detector timeout so the ingestion connection is the victim.
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE SEQUENCE cycle_attempt")
        conn.exec_driver_sql("""
            CREATE FUNCTION cycle() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF nextval('cycle_attempt')=1 THEN
                SET LOCAL deadlock_timeout='100ms';
                PERFORM pg_advisory_xact_lock(71201);
                PERFORM pg_advisory_xact_lock(71202);
              END IF;
              RETURN NEW;
            END $$""")
        conn.exec_driver_sql(
            "CREATE TRIGGER cycle AFTER INSERT ON conversions "
            "FOR EACH STATEMENT EXECUTE FUNCTION cycle()"
        )
    try:
        with ThreadPoolExecutor(1) as pool:
            with db.begin() as conn:
                conn.exec_driver_sql("SET LOCAL deadlock_timeout='5s'")
                conn.exec_driver_sql("SELECT pg_advisory_xact_lock(71202)")
                job = pool.submit(
                    client.post, BUY, json={"items": [buy()]}, headers=ingest
                )
                deadline = monotonic() + 10
                while not conn.exec_driver_sql(
                    "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' "
                    "AND objid=71202 AND NOT granted AND database=(SELECT oid "
                    "FROM pg_database WHERE datname=current_database()))"
                ).scalar_one():
                    assert monotonic() < deadline
                conn.exec_driver_sql("SELECT pg_advisory_xact_lock(71201)")
            assert job.result().json()["accepted"] == 1
        with db.connect() as conn:
            assert (
                conn.exec_driver_sql(
                    "SELECT last_value FROM cycle_attempt"
                ).scalar_one()
                == 2
            )
            assert (
                conn.exec_driver_sql("SELECT count(*) FROM conversions").scalar_one()
                == 1
            )
        print("Real advisory deadlock: attempts=2 stored=1")
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER cycle ON conversions")
            conn.exec_driver_sql("DROP FUNCTION cycle()")
            conn.exec_driver_sql("DROP SEQUENCE cycle_attempt")


def test_a_reused_id_with_different_content_is_reported(
    client: TestClient, ingest: dict[str, str]
) -> None:
    """Calling it a duplicate would lose the second event without a trace."""
    start(client)
    view, sale = item(), buy(amount_minor=500)
    for path, first in ((EXP, view), (BUY, sale)):
        for outcome in ("accepted", "duplicate"):
            reply = client.post(path, json={"items": [first]}, headers=ingest)
            assert reply.json()[outcome] == 1
    changed: list[tuple[str, dict[str, Any]]] = [
        (EXP, {**view, "unit_id": "someone-else"}),
        (EXP, {**view, "variant": "control"}),
        (BUY, {**sale, "amount_minor": 501}),
        (BUY, {**sale, "unit_id": "someone-else"}),
    ]
    for path, row in changed:
        data = client.post(path, json={"items": [row]}, headers=ingest).json()
        assert (data["accepted"], data["duplicate"], data["rejected"]) == (0, 0, 1)
        assert data["errors"] == [{"index": 0, "reason": "event_id_conflict"}]
    # A ramp may change the variant we expect, but not what the client sent.
    assert client.patch(PATH, json={"version": 3, "traffic_bps": 9000}).is_success
    again = client.post(EXP, json={"items": [view]}, headers=ingest).json()
    assert again["duplicate"] == 1


def test_replies_metrics_and_table_agree(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from random import Random

    start(client)
    names = ("accepted", "duplicate", "rejected")

    def counted() -> list[float]:
        return [
            registry.get_sample_value(
                "experiment_events_total", {"kind": "exposures", "outcome": name}
            )
            or 0
            for name in names
        ]

    pool = [item() for _ in range(300)] + [item(experiment="missing")] * 30
    batches = [Random(i).sample(pool, 100) for i in range(24)]

    def send(batch: list[dict[str, Any]]) -> list[int]:
        while (r := client.post(EXP, json={"items": batch}, headers=ingest)).is_error:
            assert r.status_code == 503
        return [r.json()[name] for name in names]

    before = counted()
    with ThreadPoolExecutor(8) as workers:
        replies = list(workers.map(send, batches))
    assert all(sum(reply) == 100 for reply in replies)
    totals = [sum(column) for column in zip(*replies, strict=True)]
    assert [b - a for a, b in zip(before, counted(), strict=True)] == totals
    with db.connect() as conn:
        stored = conn.exec_driver_sql("SELECT count(*) FROM exposures").scalar_one()
    sent = {row["event_id"] for batch in batches for row in batch}
    missing = {row["event_id"] for row in pool[300:]}
    assert stored == totals[0] == len(sent - missing)
