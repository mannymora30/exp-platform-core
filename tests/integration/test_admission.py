from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_events import EXP, item, start

from exp_platform.main import Boundary


def test_busy(client: TestClient, db: Engine, ingest: dict[str, str]) -> None:
    start(client)
    layer = client.app.middleware_stack  # type: ignore[attr-defined]
    while not isinstance(layer, Boundary):
        layer = layer.app
    with layer.slots, layer.slots:
        response = client.post(EXP, json={"items": [item()]}, headers=ingest)
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "1"
        assert client.get("/v1/experiments").status_code == 200
    assert client.post(EXP, json={"items": [item()]}, headers=ingest).status_code == 200
