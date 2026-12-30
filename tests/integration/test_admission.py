import json

import pytest
from fastapi.testclient import TestClient
from test_events import EXP, PATH, item, start

from exp_platform.main import Boundary

BAD = {"Authorization": "Bearer not-a-real-key"}


def boundary(client: TestClient) -> Boundary:
    layer = client.app.middleware_stack  # type: ignore[attr-defined]
    while not isinstance(layer, Boundary):
        layer = layer.app
    return layer


def test_busy_batches_keep_their_route(
    client: TestClient, ingest: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    start(client)
    assert client.post(EXP, json={"items": [item()]}, headers=ingest).is_success
    slots = boundary(client).slots
    with slots, slots:
        caplog.clear()
        busy = client.post(EXP, json={"items": [item()]}, headers=ingest)
        assert busy.status_code == 503
        assert busy.json()["type"] == "urn:exp-platform:ingest-busy"
        assert busy.headers["Retry-After"] == "1"
        assert client.post(PATH + "/pause", json={"version": 3}).status_code == 200
    logged = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "exp_platform.requests"
    ]
    assert [r["route"] for r in logged if r["status"] == 503] == [EXP]


def test_bad_keys_never_reach_the_batch_slots(
    client: TestClient, ingest: dict[str, str], admin: dict[str, str]
) -> None:
    start(client)
    slots = boundary(client).slots
    body = {"items": [item()]}
    with slots, slots:
        # With every slot taken, only a request that needed one would see 503.
        assert client.post(EXP, json=body, headers=BAD).status_code == 401
        assert client.post(EXP, json=body, headers=admin).status_code == 403
        for header in ("Bearer", "Basic abc"):
            reply = client.post(EXP, json=body, headers={"Authorization": header})
            assert reply.status_code == 401
