import asyncio
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import monotonic
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from starlette.types import Message
from test_events import EXP, PATH, item, start

from exp_platform import operations as ops
from exp_platform.api.admission import MAX_WAITING
from exp_platform.db.keys import digest, inventory, revoke
from exp_platform.main import Boundary, create_app

BAD = {"Authorization": "Bearer not-a-real-key"}


def boundary(client: TestClient) -> Boundary:
    layer = client.app.middleware_stack  # type: ignore[attr-defined]
    while not isinstance(layer, Boundary):
        layer = layer.app
    return layer


@contextmanager
def batches_full(client: TestClient) -> Iterator[None]:
    """Take both batch slots on the application's own event loop."""
    slots, portal = boundary(client).admission.batches, client.portal
    assert portal is not None
    for _ in range(2):
        portal.call(slots.acquire)
    try:
        yield
    finally:
        for _ in range(2):
            portal.call(slots.release)


def shed(reason: str) -> float:
    return (
        ops.registry.get_sample_value(
            "experiment_shed_requests_total", {"reason": reason}
        )
        or 0
    )


def test_busy_batches_keep_their_route(
    client: TestClient, ingest: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    start(client)
    assert client.post(EXP, json={"items": [item()]}, headers=ingest).is_success
    before = shed("batch_slots")
    with batches_full(client):
        caplog.clear()
        busy = client.post(EXP, json={"items": [item()]}, headers=ingest)
        assert busy.status_code == 503
        assert busy.json()["type"] == "urn:exp-platform:ingest-busy"
        assert busy.headers["Retry-After"] == "1"
        assert client.post(PATH + "/pause", json={"version": 3}).status_code == 200
    logged = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "exp_platform.log"
    ]
    assert [r["route"] for r in logged if r["status"] == 503] == [EXP]
    assert shed("batch_slots") == before + 1


def test_bad_keys_never_reach_the_batch_slots(
    client: TestClient, ingest: dict[str, str], admin: dict[str, str]
) -> None:
    start(client)
    body = {"items": [item()]}
    with batches_full(client):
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


def test_a_batch_waits_briefly_for_a_slot(
    client: TestClient, ingest: dict[str, str]
) -> None:
    start(client)
    body = {"items": [item()]}
    assert client.post(EXP, json=body, headers=ingest).is_success
    admission = boundary(client).admission
    before = shed("batch_slots")
    with ThreadPoolExecutor(1) as pool:
        with batches_full(client):
            waiting = pool.submit(client.post, EXP, json=body, headers=ingest)
            deadline = monotonic() + 5
            while not admission._waiting and not waiting.done():
                assert monotonic() < deadline
        assert waiting.result().json()["duplicate"] == 1
    assert shed("batch_slots") == before and admission._waiting == 0


def test_only_a_bounded_number_of_batches_may_wait(
    client: TestClient, ingest: dict[str, str]
) -> None:
    start(client)
    body = {"items": [item()]}
    assert client.post(EXP, json=body, headers=ingest).is_success
    admission = boundary(client).admission
    before = shed("batch_slots")
    admission._waiting = MAX_WAITING
    try:
        # Both slots are free, so only the queue limit can refuse this.
        assert client.post(EXP, json=body, headers=ingest).status_code == 503
    finally:
        admission._waiting = 0
    assert shed("batch_slots") == before + 1


def test_body_memory_is_given_back(client: TestClient) -> None:
    """Together these are far more than the shared budget. One at a time they fit."""
    url = "/v1/exposures:batch"
    for size, status in ((1_000_000, 401), (2_000_000, 413)):
        for _ in range(40):
            reply = client.post(url, content=b" " * size, headers={"Authorization": ""})
            assert reply.status_code == status


def test_a_stalled_upload_is_ended(db: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    from exp_platform.api import bodies

    assert bodies.MAX_SECONDS == 10  # Promised in docs/API.md.
    monkeypatch.setattr(bodies, "MAX_SECONDS", 0.05)
    sent: list[Message] = []

    async def receive() -> Message:
        await asyncio.sleep(60)
        raise AssertionError("still waiting for the body")

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/exposures:batch",
        "headers": [],
        "query_string": b"",
    }
    asyncio.run(create_app(db)(scope, receive, send))
    assert sent[0]["status"] == 408
