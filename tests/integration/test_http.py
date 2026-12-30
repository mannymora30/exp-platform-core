import os
import subprocess
import sys
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import Engine
from test_experiments import BASE, draft, seed

from exp_platform.db.keys import digest
from exp_platform.main import create_app

PATH = "/v1/assignments"
PRIVATE = "unit-private-4390"


def safe(response: Response, status: int, *secrets: str) -> None:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    data = response.json()
    assert data["status"] == status
    assert data["request_id"] == response.headers["x-request-id"]
    assert data["type"].startswith("urn:exp-platform:")
    for value in (
        PRIVATE,
        "SELECT",
        "INSERT",
        "UPDATE",
        "psycopg",
        "Traceback",
        *secrets,
    ):
        assert value not in response.text


def test_auth_and_revocation(
    db: Engine, admin: dict[str, str], ingest: dict[str, str], client: TestClient
) -> None:
    body = {"unit_id": PRIVATE, "experiments": ["missing"]}
    with TestClient(create_app(db)) as anon:
        safe(anon.get(BASE), 401)
        safe(anon.post(PATH, json=body), 401)
        for header in ("Bearer invalid-secret", "Basic invalid-secret", "Bearer"):
            safe(
                anon.get(BASE, headers={"Authorization": header}), 401, "invalid-secret"
            )
    safe(client.post(PATH, json=body), 403, admin["Authorization"].split()[1])
    safe(client.get(BASE, headers=ingest), 403, ingest["Authorization"].split()[1])
    safe(client.post(PATH, headers=ingest, json=body), 404)
    with db.begin() as conn:
        conn.exec_driver_sql("UPDATE api_keys SET revoked_at = clock_timestamp()")
    safe(client.get(BASE), 401)
    safe(client.post(PATH, headers=ingest, json=body), 401)


@pytest.mark.parametrize(
    "values", [[], ["a", "a"], ["a"] * 51, [f"a{i}" for i in range(51)]]
)
def test_assignment_size_and_duplicates(
    client: TestClient, ingest: dict[str, str], values: list[str]
) -> None:
    safe(
        client.post(
            PATH, headers=ingest, json={"unit_id": PRIVATE, "experiments": values}
        ),
        422,
    )


def test_assignment_body_validation(client: TestClient, ingest: dict[str, str]) -> None:
    headers = {**ingest, "content-type": "application/json"}
    for raw in (b'{"unit_id":"\xff"}', b'{"unit_id":', b'{"unit_id":"\xc0\x80"}'):
        safe(client.post(PATH, headers=headers, content=raw), 400)
    for raw in (b'"\\u0000"', b'"\\ud800"', b'"\\udfff"'):
        body = b'{"unit_id":' + raw + b',"experiments":["abc"]}'
        safe(client.post(PATH, headers=headers, content=body), 422)
    for unit in ("", "ü" * 128 + "a"):
        safe(
            client.post(
                PATH, headers=ingest, json={"unit_id": unit, "experiments": ["abc"]}
            ),
            422,
        )


def test_assignment_order_and_no_writes(
    client: TestClient, ingest: dict[str, str], db: Engine
) -> None:
    seed(client)
    assert client.post(BASE, json=draft("other")).status_code == 201
    path = BASE + "/ranking-v1"
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    body = {"unit_id": "ü" * 128, "experiments": ["other", "ranking-v1"]}
    response = client.post(PATH, headers=ingest, json=body)
    assert response.status_code == 200
    rows = response.json()["assignments"]
    assert [r["experiment"] for r in rows] == body["experiments"]
    assert rows[0]["reason"] == "not_running" and rows[0]["variant"] is None
    body["unit_id"] = "visitor-11"
    body["experiments"] = ["ranking-v1"]
    assert client.post(PATH, headers=ingest, json=body).json()["assignments"] == [
        {
            "experiment": "ranking-v1",
            "version": 2,
            "reason": "assigned",
            "variant": "new",
        }
    ]
    with db.connect() as conn:
        for table in ("exposures", "conversions"):
            assert (
                conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() == 0
            )
        assert (
            conn.exec_driver_sql("SELECT count(*) FROM experiment_audit").scalar_one()
            == 3
        )


@dataclass
class Clock:
    now: float = 10.0

    def __call__(self) -> float:
        return self.now


def test_pause_after_cache_expiry(
    db: Engine, client: TestClient, ingest: dict[str, str]
) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    clock = Clock()
    with TestClient(create_app(db, clock), headers=ingest) as replica:

        def decision() -> str:
            response = replica.post(
                PATH, json={"unit_id": "visitor-11", "experiments": ["ranking-v1"]}
            )
            reason: str = response.json()["assignments"][0]["reason"]
            return reason

        assert decision() == "assigned"
        assert client.post(path + "/pause", json={"version": 2}).status_code == 200
        clock.now = 14.999
        assert decision() == "assigned"
        clock.now = 15.0
        assert decision() == "not_running"


def test_cli_prints_only_once(empty: Engine) -> None:
    env = {
        **os.environ,
        "EXP_DATABASE_URL": empty.url.render_as_string(hide_password=False),
    }
    command = [sys.executable, "scripts/bootstrap_admin.py"]
    first = subprocess.run(
        command, env=env, capture_output=True, text=True, check=False
    )
    assert first.returncode == 0 and first.stderr == ""
    assert len(first.stdout.splitlines()) == 1
    with empty.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT key_hash FROM api_keys"
        ).scalar_one() == digest(first.stdout.strip())
    second = subprocess.run(
        command, env=env, capture_output=True, text=True, check=False
    )
    assert second.returncode == 1 and second.stdout == ""
    assert first.stdout.strip() not in second.stderr


def test_invalid_fields_are_not_echoed(client: TestClient) -> None:
    seed(client)
    for field, value in (
        ("salt", PRIVATE + "\x00"),
        ("currency", "usd"),
        ("traffic_bps", True),
        ("traffic_bps", -1),
        ("planned_sample_size", 2**63),
        ("attribution_seconds", 2**31),
        ("bucket_range", {"start": 10, "end_exclusive": 10}),
        ("metrics", []),
        ("variants", [{"key": "a", "weight_bps": 1}, {"key": "b", "weight_bps": 1}]),
    ):
        safe(client.post(BASE, json={**draft("invalid"), field: value}), 422)
    for patch in (
        {"version": 1},
        {"version": 1, "traffic_bps": None},
        {"version": 1, "key": PRIVATE},
    ):
        safe(client.patch(BASE + "/ranking-v1", json=patch), 422)


def test_50_distinct_requests_are_accepted(
    client: TestClient, ingest: dict[str, str]
) -> None:
    seed(client)
    names = ["ranking-v1"] + [f"exp-{i}" for i in range(49)]
    for key in names[1:]:
        assert client.post(BASE, json=draft(key)).status_code == 201
    response = client.post(
        PATH, headers=ingest, json={"unit_id": PRIVATE, "experiments": names[::-1]}
    )
    assert response.status_code == 200
    assert [entry["experiment"] for entry in response.json()["assignments"]] == names[
        ::-1
    ]


def test_local_cache_invalidates_and_revocation_is_immediate(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    body = {"unit_id": "visitor-11", "experiments": ["ranking-v1"]}
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    first = client.post(PATH, headers=ingest, json=body)
    assert first.json()["assignments"][0]["reason"] == "assigned"
    assert client.post(path + "/pause", json={"version": 2}).status_code == 200
    second = client.post(PATH, headers=ingest, json=body)
    assert second.json()["assignments"][0]["reason"] == "not_running"
    with db.begin() as conn:
        conn.exec_driver_sql("UPDATE api_keys SET revoked_at=clock_timestamp()")
    safe(client.post(PATH, headers=ingest, json=body), 401)
