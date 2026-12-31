import json
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_events import BUY, EXP, PATH, buy, item, start

from exp_platform.main import create_app
from exp_platform.operations import Limits, latency


def test_key_time(db: Engine, admin: dict[str, str], ingest: dict[str, str]) -> None:
    now = [0.0]
    app = create_app(db)
    app.state.limits = Limits(lambda: now[0], capacity=2, rate=1)
    with TestClient(app, headers=admin) as c:
        for _ in range(2):
            assert c.get("/v1/experiments").status_code == 200
        now[0] = 0.75
        r = c.get("/v1/experiments")
        assert r.status_code == 429 and r.headers["Retry-After"] == "1"
        assert c.get("/healthz").json() == {"status": "alive"}
        assert c.get("/readyz").json() == {"status": "ready"}
        assert c.post(EXP, headers=ingest, json={}).status_code == 422
        now[0] = 1.0
        assert c.get("/v1/experiments").status_code == 200
        assert c.get("/v1/experiments").status_code == 429


def test_privacy(
    client: TestClient,
    ingest: dict[str, str],
    admin: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    start(client)
    unit = "unit-" + uuid4().hex
    replies = []
    for url, body in [
        (EXP, {"items": [item(unit_id=unit)]}),
        (BUY, {"items": [buy(unit_id=unit)]}),
        ("/v1/assignments", {"unit_id": unit, "experiments": ["ranking-v1"]}),
    ]:
        r = client.post(url, json=body, headers=ingest)
        assert r.status_code == 200
        replies.append(r)
    for path, operations in client.get("/openapi.json").json()["paths"].items():
        for op in operations:
            url = path.replace("{key}", "ranking-v1").replace("{command}", "start")
            replies.append(
                client.request(
                    op,
                    url,
                    headers={"Authorization": "Bearer " + unit},
                    json={"unit_id": unit},
                )
            )
    for url in [PATH, PATH + "/results", "/healthz", "/readyz", "/metrics"]:
        replies.append(client.get(url, headers={"X-Request-ID": unit}))
    assert client.get("/metrics", headers=ingest).status_code == 403

    def labels() -> int:
        return len(list(latency.collect())[0].samples)

    for i in range(40):
        r = client.get("/v1/experiments/" + unit + str(i))
        assert r.status_code == 404
        replies.append(r)
        if i == 0:
            n = labels()
    assert labels() == n
    metrics = client.get("/metrics").text
    for word in [
        "experiment_pool_used",
        'experiment_retries_exhausted_total{operation="ingestion"} ',
        "experiment_deadlock_retries_total",
        "variant_mismatches",
        "accepted",
        "experiment_request_seconds",
    ]:
        assert word in metrics
    logs = [
        json.loads(r.getMessage())
        for r in caplog.records
        if r.name == "exp_platform.log"
    ]
    fields = {"request_id", "route", "status", "duration", "error", "sqlstate"}
    origin = {"time", "level", "service", "instance", "pid", "event"}
    assert logs and all(fields | origin <= r.keys() for r in logs)
    refused = [r for r in logs if r["status"] == 401]
    assert refused and all(r["error"] == "unauthorized" for r in refused)
    assert all(
        r.headers["x-request-id"] in {log["request_id"] for log in logs}
        for r in replies
    )
    for secret in (unit, admin["Authorization"][7:], ingest["Authorization"][7:]):
        assert secret not in json.dumps(logs) + metrics + "".join(
            r.text for r in replies
        )


def test_timeout_config() -> None:
    from exp_platform.config import database

    engine = database()
    try:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("show lock_timeout").scalar_one() == "3s"
            assert conn.exec_driver_sql("show statement_timeout").scalar_one() == "10s"
    finally:
        engine.dispose()


def test_alerts_only_use_metrics_that_exist() -> None:
    from exp_platform import operations

    exported = {
        family.name + suffix
        for family in operations.registry.collect()
        for suffix in {
            "counter": ("_total",),
            "histogram": ("_count", "_sum", "_bucket"),
        }.get(family.type, ("",))
    }
    used = set(re.findall(r"experiment_\w+", Path("ops/alerts.yml").read_text()))
    assert used and used <= exported
