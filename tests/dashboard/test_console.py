import json
from typing import Any

import httpx
import pytest

from dashboard.ui import (
    change,
    create,
    dashboard,
    fmt,
    interval,
    progress,
    quality,
)


def test_flags() -> None:
    report = {
        "trustworthy": True,
        "preliminary": True,
        "open_windows": 6,
        "srm": {"status": "ok", "p_value": 0.3},
    }
    assert quality(report) == ("Checks passed", "good")
    assert progress(report, "running") == "Preliminary"
    report["preliminary"] = False
    assert progress(report, "running") == "Windows open"
    report["open_windows"] = 0
    assert progress(report, "running") == "Target reached"
    assert progress(report, "stopped") == "Finished"
    report["trustworthy"] = False
    assert quality(report) == ("Untrustworthy", "bad")
    assert interval(None) == "Insufficient data"
    assert fmt(1535, False) == "15.35"
    assert interval([0.05, 0.2]) == "5.00% to 20.00%"
    assert fmt(None) == "—"


def test_controls() -> None:
    requests = []

    def handle(r: httpx.Request) -> httpx.Response:
        requests.append((r.method, r.url.path, json.loads(r.content)))
        return httpx.Response(200, json={})

    with httpx.Client(
        base_url="http://local", transport=httpx.MockTransport(handle)
    ) as api:
        create(api, "boots")
        assert requests[1][2]["traffic_bps"] == 1000
        for act in ("start", "pause", "stop", "ramp"):
            change(api, "boots", act, 7, 70)
        assert requests[-1] == (
            "PATCH",
            "/v1/experiments/boots",
            {"version": 7, "traffic_bps": 7000},
        )
        for i, action in enumerate(("start", "pause", "stop"), 2):
            assert requests[i] == (
                "POST",
                "/v1/experiments/boots/" + action,
                {"version": 7},
            )
        for val in (101, 0):
            with pytest.raises(ValueError):
                change(api, "boots", "ramp", 7, val)
        with pytest.raises(ValueError):
            create(api, "../x")


def test_callback() -> None:
    secret = "server-only-canary"

    def handle(r: httpx.Request) -> httpx.Response:
        assert r.headers["Authorization"] == secret
        if mode == 0:
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        if mode == 1:
            raise httpx.ConnectError(secret)
        return httpx.Response(409, json={"detail": secret})

    with httpx.Client(
        base_url="http://local",
        headers={"Authorization": secret},
        transport=httpx.MockTransport(handle),
    ) as api:
        app = dashboard(api)
        browser: Any = app.server.test_client()
        assert secret not in browser.get("/_dash-layout").text
        key = next(iter(app.callback_map))
        cb = app.callback_map[key]
        for index, msg in enumerate(("No experiments", "API unavailable", "Conflict")):
            mode = index
            result = browser.post(
                "/_dash-update-component",
                json={
                    "output": key,
                    "outputs": [
                        {"id": o.component_id, "property": o.component_property}
                        for o in cb["output"]
                    ],
                    "inputs": [dict(i, value=None) for i in cb["inputs"]],
                    "state": [dict(i, value=None) for i in cb["state"]],
                    "changedPropIds": ["refresh.n_clicks"],
                },
            )
            assert msg in result.text and secret not in result.text
