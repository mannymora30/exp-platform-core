import json
import os
import subprocess
import sys
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_experiments import BASE, draft, seed
from test_http import PATH, PRIVATE, safe

from exp_platform.db.keys import digest


@pytest.mark.parametrize("failures", [1, 2, 3])
def test_retry_whole_transaction(client: TestClient, db: Engine, failures: int) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    before = client.get(path).json()
    # A sequence survives transaction rollback; an audit insert does not.
    with db.begin() as conn:
        conn.exec_driver_sql("CREATE SEQUENCE forced_attempt")
        conn.exec_driver_sql(f"""
            CREATE FUNCTION forced_failure() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF nextval('forced_attempt') <= {failures} THEN
                RAISE EXCEPTION 'synthetic failure' USING ERRCODE = '40P01';
              END IF;
              RETURN NEW;
            END $$""")
        conn.exec_driver_sql(
            "CREATE TRIGGER forced_failure AFTER INSERT ON experiment_audit "
            "FOR EACH ROW EXECUTE FUNCTION forced_failure()"
        )
    try:
        result = client.post(path + "/pause", json={"version": 2})
        with db.connect() as conn:
            attempts = conn.exec_driver_sql(
                "SELECT last_value FROM forced_attempt"
            ).scalar_one()
            versions = (
                conn.exec_driver_sql(
                    "SELECT version FROM experiment_audit ORDER BY version"
                )
                .scalars()
                .all()
            )
        print(
            f"forced={failures} attempts={attempts} status={result.status_code}"
            f" versions={versions}"
        )
        assert attempts == min(3, failures + 1)
        if failures == 3:
            safe(result, 503, "synthetic failure")
            assert versions == [1, 2]
            assert client.get(path).json() == before
        else:
            assert result.status_code == 200
            assert versions == [1, 2, 3]
            assert client.get(path).json()["state"] == "paused"
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER forced_failure ON experiment_audit")
            conn.exec_driver_sql("DROP FUNCTION forced_failure()")
            conn.exec_driver_sql("DROP SEQUENCE forced_attempt")


def test_key_cli(client: TestClient, db: Engine) -> None:
    seed(client)

    def run(*args: str, status: int = 0) -> str:
        result = subprocess.run(
            [sys.executable, "scripts/api_keys.py", *args],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "EXP_DATABASE_URL": db.url.render_as_string(hide_password=False),
            },
        )
        assert result.returncode == status
        if not status:
            assert not result.stderr
        return result.stdout

    keys = [json.loads(run("issue", scope)) for scope in ("ingest", "admin")]
    body = {"unit_id": PRIVATE, "experiments": ["ranking-v1"]}
    for entry in keys:
        assert set(entry) == {"id", "scope", "token"}
        headers = {"Authorization": "Bearer " + entry["token"]}
        response = client.post(PATH, headers=headers, json=body)
        if entry["scope"] == "ingest":
            assert response.status_code == 200
        else:
            safe(response, 403, entry["token"])
            assert client.get(BASE, headers=headers).status_code == 200
        with db.connect() as conn:
            stored = conn.exec_driver_sql(
                "SELECT key_hash FROM api_keys WHERE id = %s", (entry["id"],)
            ).scalar_one()
        assert stored == digest(entry["token"])
        assert json.loads(run("revoke", entry["id"]))["revoked"] is True
        safe(client.post(PATH, headers=headers, json=body), 401, entry["token"])
        assert not run("revoke", entry["id"], status=1)
    assert not run("revoke", str(uuid4()), status=1)
    assert not run("issue", "other", status=2)
    data = json.loads(run("list"))
    assert len(data) == 3
    for row in data:
        assert set(row) == {"id", "scope", "created_at", "revoked_at"}
        assert datetime.fromisoformat(row["created_at"]).tzinfo
        if row["id"] in {entry["id"] for entry in keys}:
            assert datetime.fromisoformat(row["revoked_at"]).tzinfo
    assert client.get(BASE).status_code == 200


@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("08006", 503),
        ("53300", 503),
        ("57P01", 503),
        ("57P03", 503),
        ("42601", 500),
        ("42P01", 500),
        ("22003", 500),
        ("57014", 503),
        ("55P03", 503),
    ],
)
def test_storage_error_mapping(
    client: TestClient,
    db: Engine,
    state: str,
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seed(client)
    with db.begin() as conn:
        conn.exec_driver_sql(f"""
            CREATE FUNCTION forced_error() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              RAISE EXCEPTION 'private-parameter' USING ERRCODE = '{state}';
            END $$""")
        conn.exec_driver_sql(
            "CREATE TRIGGER forced_error AFTER INSERT ON experiment_audit "
            "FOR EACH ROW EXECUTE FUNCTION forced_error()"
        )
    try:
        result = client.post(BASE + "/ranking-v1/start", json={"version": 1})
        safe(result, status, "private-parameter", "ranking-v1")
        assert client.get(BASE + "/ranking-v1").json()["version"] == 1
        if status == 500:
            assert result.headers["x-request-id"] in caplog.text
            assert state in caplog.text
            assert "private-parameter" not in caplog.text
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER forced_error ON experiment_audit")
            conn.exec_driver_sql("DROP FUNCTION forced_error()")


def test_pool_timeout(db: Engine, admin: dict[str, str]) -> None:
    from sqlalchemy import create_engine

    from exp_platform.main import create_app

    limited = create_engine(db.url, pool_size=1, max_overflow=0, pool_timeout=0.01)
    try:
        with limited.connect(), TestClient(create_app(limited), headers=admin) as api:
            safe(api.get(BASE), 503)
    finally:
        limited.dispose()


def test_variant_limit(client: TestClient) -> None:
    seed(client)
    arms = [{"key": f"arm{i}", "weight_bps": 500} for i in range(20)]
    data = {**draft("many"), "variants": arms}
    assert client.post(BASE, json=data).status_code == 201
    over = [
        *arms[:-1],
        {"key": "arm19", "weight_bps": 250},
        {"key": "arm20", "weight_bps": 250},
    ]
    safe(client.post(BASE, json={**draft("large"), "variants": over}), 422)
    safe(client.patch(BASE + "/many", json={"version": 1, "variants": over}), 422)
    assert client.get(BASE + "/many").json()["variants"] == arms


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_body_limit(client: TestClient, method: str) -> None:
    seed(client)
    url = BASE if method == "POST" else BASE + "/ranking-v1"
    payload = (
        draft("limit") if method == "POST" else {"version": 1, "traffic_bps": 2000}
    )
    raw = json.dumps(payload).encode().ljust(1048576)
    headers = {"Content-Type": "application/json"}
    assert client.request(method, url, content=raw, headers=headers).status_code == (
        201 if method == "POST" else 200
    )
    safe(client.request(method, url, content=raw + b" ", headers=headers), 413)
    for declared in ({}, {"Content-Length": "1"}):
        result = client.request(
            method,
            url,
            content=iter([raw[:500000], raw[500000:], b" "]),
            headers={**headers, **declared},
        )
        safe(result, 413)
        if not declared:
            assert "content-length" not in result.request.headers


def test_connections_are_reused_under_load(
    db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overflow connections are closed after each use and opened again later."""
    from exp_platform.config import database

    monkeypatch.setenv("EXP_DATABASE_URL", db.url.render_as_string(hide_password=False))
    engine = database()

    def backends() -> set[int]:
        open_ = [engine.connect() for _ in range(15)]
        found = {
            conn.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            for conn in open_
        }
        for conn in open_:
            conn.close()
        return found

    try:
        assert backends() == backends()
    finally:
        engine.dispose()
