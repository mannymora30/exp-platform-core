"""Behavior of the report endpoint that totals alone cannot show."""

from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient
from oracle import View
from sqlalchemy import Engine, create_engine
from test_events import BUY, EXP, PATH, buy, item, start
from test_totals import calculate

from exp_platform.db.results import aggregate
from exp_platform.main import create_app


def with_options(db: Engine, options: str) -> Engine:
    return create_engine(db.url, connect_args={"options": options})


def test_repeated_reports_never_use_a_generic_plan(
    client: TestClient, db: Engine
) -> None:
    start(client)
    now = datetime.now(UTC)
    with db.begin() as conn:
        calculate(conn, [View(uuid4(), "a", "new", "new", now)], [], now)
    with db.connect() as conn:
        for _ in range(12):
            with conn.begin():
                aggregate(conn, "ranking-v1", now)
        prepared = conn.exec_driver_sql(
            "SELECT generic_plans, custom_plans FROM pg_prepared_statements "
            "WHERE strpos(statement, 'FROM exposures x') > 0"
        ).all()
    # The driver did prepare the report, so the plan choice was real.
    assert len(prepared) == 1 and prepared[0].custom_plans >= 5
    assert prepared[0].generic_plans == 0


def test_slow_report_is_not_reported_as_an_outage(
    client: TestClient, db: Engine, admin: dict[str, str]
) -> None:
    start(client)
    impatient = with_options(db, "-c statement_timeout=100")
    try:
        with (
            TestClient(create_app(impatient), headers=admin) as api,
            db.begin() as blocker,
        ):
            blocker.exec_driver_sql("LOCK TABLE exposures IN ACCESS EXCLUSIVE MODE")
            reply = api.get(PATH + "/results")
            assert reply.status_code == 503
            assert reply.json()["type"] == "urn:exp-platform:report-timeout"
            assert "Retry-After" not in reply.headers
            assert api.get("/readyz").status_code == 200
    finally:
        impatient.dispose()


def test_snapshot_time_is_utc(
    client: TestClient, db: Engine, admin: dict[str, str]
) -> None:
    start(client)
    abroad = with_options(db, "-c timezone=America/Santo_Domingo")
    try:
        with TestClient(create_app(abroad), headers=admin) as api:
            stamp = api.get(PATH + "/results").json()["as_of"]
    finally:
        abroad.dispose()
    assert stamp.endswith("Z")


def test_sample_size_endpoint(client: TestClient, ingest: dict[str, str]) -> None:
    url = "/v1/sample-size"
    good = {"baseline_rate": "0.1", "relative_lift": "0.2"}
    assert client.get(url, params=good).json() == {
        "baseline_rate": 0.1,
        "relative_lift": 0.2,
        "variants": 2,
        "users_per_variant": 3841,
        "planned_sample_size": 7682,
        "alpha": 0.05,
        "power": 0.8,
    }
    assert client.get(url, params=good, headers=ingest).status_code == 403
    for bad in (
        {"relative_lift": "0"},
        {"relative_lift": "9.5"},
        {"relative_lift": "nan"},
        {"baseline_rate": "0"},
        {"baseline_rate": "nan"},
        {"variants": "21"},
    ):
        assert client.get(url, params={**good, **bad}).status_code == 422


def test_missing_exposures_are_reported_even_when_nothing_else_looks_wrong(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    start(client)
    empty = client.get(PATH + "/results").json()
    assert empty["buyers_without_exposure"] == 0
    assert "buyers_without_exposure" not in empty["warnings"]
    sales = [buy(unit_id=f"u{i}", amount_minor=100) for i in range(30)]
    assert client.post(BUY, json={"items": sales * 2}, headers=ingest).is_success
    # Every exposure is missing. Zero users must not pass for a quiet experiment.
    lost = client.get(PATH + "/results").json()
    assert lost["exposed_units"] == 0 and lost["buyers_without_exposure"] == 30
    assert "buyers_without_exposure" in lost["warnings"]
    views = [item(unit_id=f"u{i}", variant="new") for i in range(30)]
    assert client.post(EXP, json={"items": views}, headers=ingest).is_success
    assert client.get(PATH + "/results").json()["buyers_without_exposure"] == 0
