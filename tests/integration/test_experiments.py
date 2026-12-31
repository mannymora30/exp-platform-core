import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from exp_platform.db.keys import digest

BASE = "/v1/experiments"


def draft(key: str = "ranking-v1") -> dict[str, Any]:
    return {
        "key": key,
        "layer": "search",
        "salt": "ranking-2026" if key == "ranking-v1" else key + "-salt",
        "bucket_range": {"start": 0, "end_exclusive": 6000},
        "traffic_bps": 1000,
        "variants": [
            {"key": "control", "weight_bps": 5000},
            {"key": "new", "weight_bps": 5000},
        ],
        "metrics": ["conversion_rate", "revenue_per_user"],
        "planned_sample_size": 1000,
        "attribution_seconds": 86400,
        "currency": "USD",
    }


def seed(client: TestClient) -> None:
    layer = client.post("/v1/layers", json={"key": "search", "salt": "search-2026"})
    assert layer.status_code == 201
    result = client.post(BASE, json=draft())
    assert result.status_code == 201, result.text
    assert result.headers["location"] == BASE + "/ranking-v1"


def test_draft_reorder_and_audit(
    client: TestClient, db: Engine, admin: dict[str, str]
) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    changed = {"variants": draft()["variants"][::-1], "metrics": ["revenue_per_user"]}
    result = client.patch(path, json={"version": 1, **changed})
    assert result.json() == {"key": "ranking-v1", "state": "draft", "version": 2}
    snapshot = client.get(path).json()
    assert snapshot["variants"] == changed["variants"]
    assert snapshot["metrics"] == changed["metrics"]
    with db.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT a.action, a.snapshot, k.key_hash FROM experiment_audit a "
            "JOIN api_keys k ON a.actor_key_id = k.id ORDER BY a.version"
        ).all()
        assert [r.action for r in rows] == ["create", "edit"]
        assert rows[0].snapshot["variants"] == draft()["variants"]
        assert rows[1].snapshot == snapshot
        assert all(
            row.key_hash == digest(admin["Authorization"].split()[1]) for row in rows
        )


@pytest.mark.parametrize(
    ("state", "command", "expected"),
    [
        ("draft", "start", "running"),
        ("draft", "pause", None),
        ("draft", "stop", None),
        ("running", "start", None),
        ("running", "pause", "paused"),
        ("running", "stop", "stopped"),
        ("paused", "start", "running"),
        ("paused", "pause", None),
        ("paused", "stop", "stopped"),
        ("stopped", "start", None),
        ("stopped", "pause", None),
        ("stopped", "stop", None),
    ],
)
def test_lifecycle_matrix(
    client: TestClient, state: str, command: str, expected: str | None
) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    steps = {
        "draft": [],
        "running": ["start"],
        "paused": ["start", "pause"],
        "stopped": ["start", "stop"],
    }[state]
    for version, step in enumerate(steps, 1):
        assert (
            client.post(path + "/" + step, json={"version": version}).status_code == 200
        )
    before = client.get(path).json()
    response = client.post(path + "/" + command, json={"version": before["version"]})
    after = client.get(path).json()
    if expected is None:
        assert response.status_code == 409
        assert after == before
    else:
        assert response.status_code == 200
        assert after["state"] == expected
        assert after["version"] == before["version"] + 1
        assert after["started_at"] is not None
        if state != "draft":
            assert after["started_at"] == before["started_at"]
        assert (after["stopped_at"] is not None) == (expected == "stopped")


def test_frozen_fields_and_ramps(client: TestClient) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    for version, current in ((2, 1000), (4, 2000)):
        for name, value in draft().items():
            if name in ("key", "traffic_bps"):
                continue
            changed = client.patch(path, json={"version": version, name: value})
            assert changed.status_code == 409, name
        for traffic in (0, current - 1, current):
            assert (
                client.patch(
                    path, json={"version": version, "traffic_bps": traffic}
                ).status_code
                == 409
            )
        assert (
            client.patch(
                path, json={"version": version, "traffic_bps": current + 1000}
            ).status_code
            == 200
        )
        if version == 2:
            assert client.post(path + "/pause", json={"version": 3}).status_code == 200
        else:
            assert client.post(path + "/stop", json={"version": 5}).status_code == 200
    assert (
        client.patch(path, json={"version": 6, "traffic_bps": 4000}).status_code == 409
    )


def test_failed_audit_rolls_back_parent_and_children(
    client: TestClient, db: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    before = client.get(path).json()
    with db.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE experiment_audit ADD CONSTRAINT force_failure "
            "CHECK (version = 1)"
        )
    try:
        result = client.patch(
            path,
            json={
                "version": 1,
                "traffic_bps": 3000,
                "variants": draft()["variants"][::-1],
                "metrics": ["conversion_rate"],
            },
        )
        assert result.status_code == 500
        assert result.json()["type"] == "urn:exp-platform:internal-error"
        entries = [
            json.loads(r.getMessage())
            for r in caplog.records
            if r.name == "exp_platform.log" and "database_error" in r.getMessage()
        ]
        assert len(entries) == 1
        assert entries[0]["request_id"] == result.headers["x-request-id"]
        assert entries[0]["sqlstate"] == "23514"
        assert entries[0]["error"] == "CheckViolation"
        assert "force_failure" not in caplog.text and "ranking-v1" not in caplog.text
        assert result.headers["content-type"] == "application/problem+json"
        assert "force_failure" not in result.text and "INSERT" not in result.text
        assert client.get(path).json() == before
        with db.connect() as conn:
            assert (
                conn.exec_driver_sql(
                    "SELECT count(*) FROM experiment_audit"
                ).scalar_one()
                == 1
            )
    finally:
        with db.begin() as conn:
            conn.exec_driver_sql(
                "ALTER TABLE experiment_audit DROP CONSTRAINT force_failure"
            )


def test_paused_range_stays_reserved_and_stop_frees_it(client: TestClient) -> None:
    seed(client)
    path = BASE + "/ranking-v1"
    assert client.post(path + "/start", json={"version": 1}).status_code == 200
    assert client.post(path + "/pause", json={"version": 2}).status_code == 200
    assert client.post(BASE, json=draft("other")).status_code == 201
    other = BASE + "/other/start"
    assert client.post(other, json={"version": 1}).status_code == 409
    assert client.post(path + "/stop", json={"version": 3}).status_code == 200
    assert client.post(other, json={"version": 1}).status_code == 200


def test_list_cursor_and_duplicate_keys(client: TestClient) -> None:
    seed(client)
    assert client.post(BASE, json=draft()).status_code == 409
    assert (
        client.post("/v1/layers", json={"key": "search", "salt": "other"}).status_code
        == 409
    )
    assert client.post(BASE, json=draft("other")).status_code == 201
    first = client.get(BASE, params={"limit": 1}).json()
    second = client.get(
        BASE, params={"limit": 1, "cursor": first["next_cursor"]}
    ).json()
    assert first["items"][0]["key"] == "ranking-v1"
    assert second["items"][0]["key"] == "other"
    assert second["next_cursor"] is None
    assert client.get(BASE, params={"cursor": "bad"}).status_code == 422
    assert client.get(BASE, params={"limit": 101}).status_code == 422
