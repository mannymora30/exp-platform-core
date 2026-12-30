import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_events import EXP, PATH, item, start

from exp_platform import operations as ops
from exp_platform.db.keys import digest, inventory, revoke
from exp_platform.main import Boundary

BAD = {"Authorization": "Bearer not-a-real-key"}


def boundary(client: TestClient) -> Boundary:
    layer = client.app.middleware_stack  # type: ignore[attr-defined]
    while not isinstance(layer, Boundary):
        layer = layer.app
    return layer


def shed(reason: str) -> float:
    return (
        ops.registry.get_sample_value(
            "experiment_shed_batches_total", {"reason": reason}
        )
        or 0
    )


def test_busy_batches_keep_their_route(
    client: TestClient, ingest: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    start(client)
    assert client.post(EXP, json={"items": [item()]}, headers=ingest).is_success
    slots = boundary(client).admission
    before = shed("batch_slots")
    with slots.batches, slots.batches:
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
    assert shed("batch_slots") == before + 1


def test_bad_keys_never_reach_the_batch_slots(
    client: TestClient, ingest: dict[str, str], admin: dict[str, str]
) -> None:
    start(client)
    slots = boundary(client).admission
    body = {"items": [item()]}
    with slots.batches, slots.batches:
        # With every slot taken, only a request that needed one would see 503.
        assert client.post(EXP, json=body, headers=BAD).status_code == 401
        assert client.post(EXP, json=body, headers=admin).status_code == 403
        for header in ("Bearer", "Basic abc"):
            reply = client.post(EXP, json=body, headers={"Authorization": header})
            assert reply.status_code == 401


def test_unproven_keys_cannot_block_a_proven_client(
    client: TestClient, ingest: dict[str, str]
) -> None:
    start(client)
    assert client.post(EXP, json={"items": [item()]}, headers=ingest).is_success
    slots = boundary(client).admission
    before = shed("lookup_slots")
    with slots.lookups, slots.lookups:
        assert client.post(EXP, json={"items": []}, headers=BAD).status_code == 503
        assert client.post(EXP, json={"items": [item()]}, headers=ingest).is_success
        assert client.post(PATH + "/pause", json={"version": 3}).status_code == 200
    assert shed("lookup_slots") == before + 1


def test_a_proven_key_is_still_revoked_at_once(
    client: TestClient, db: Engine, ingest: dict[str, str]
) -> None:
    start(client)
    body = {"items": [item()]}
    assert client.post(EXP, json=body, headers=ingest).is_success
    proof = digest(ingest["Authorization"].split()[1])
    proven = boundary(client).admission._proven
    assert proof in proven
    key = next(k["id"] for k in inventory(db) if k["scope"] == "ingest")
    assert revoke(db, UUID(key))
    assert client.post(EXP, json=body, headers=ingest).status_code == 401
    assert proof not in proven
