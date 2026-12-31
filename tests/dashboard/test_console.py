import json
from typing import Any

import httpx
import pytest

from dashboard.ui import (
    change,
    comparison,
    create,
    dashboard,
    fmt,
    interval,
    lift_plot,
    plan,
    points,
    progress,
    quality,
    verdict,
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


def compared(**changes: Any) -> dict[str, Any]:
    return {
        "treatment": "new",
        "status": "ok",
        "reason": None,
        "adjusted_p_value": 0.01,
        "difference": 0.0457,
        "absolute_ci": [0.0026, 0.0889],
        "relative_lift": 0.1527,
        "relative_ci": [0.0077, 0.3184],
        "relative_reason": None,
        **changes,
    }


WORSE = {
    "difference": -0.04,
    "absolute_ci": [-0.07, -0.01],
    "relative_lift": -0.12,
    "relative_ci": [-0.2, -0.03],
}


@pytest.mark.parametrize(
    ("changes", "trusted", "finished", "label", "tone"),
    [
        ({}, True, True, "Improvement", "good"),
        (WORSE, True, True, "Decline", "harm"),
        ({"adjusted_p_value": 0.05}, True, True, "Inconclusive", "neutral"),
        ({"absolute_ci": [-0.01, 0.1]}, True, True, "Inconclusive", "neutral"),
        ({"relative_ci": [0.0, 0.1]}, True, True, "Inconclusive", "neutral"),
        ({"relative_ci": None}, True, True, "Improvement", "good"),
        ({}, True, False, "Not finished", "neutral"),
        (WORSE, True, False, "Not finished", "neutral"),
        ({"status": "insufficient_data"}, True, True, "Not enough data", "neutral"),
        ({}, False, True, "Do not use", "bad"),
        ({"status": "insufficient_data"}, False, True, "Do not use", "bad"),
    ],
)
def test_color_never_claims_more_than_the_result(
    changes: dict[str, Any], trusted: bool, finished: bool, label: str, tone: str
) -> None:
    words, color = verdict(compared(**changes), trusted, finished)
    assert words.startswith(label) and color == tone


def test_absolute_change_is_in_percentage_points() -> None:
    assert points([0.0457], True) == "4.57 percentage points"
    assert points([0.0026, 0.0889], True) == "0.26 to 8.89 percentage points"
    assert points([240.0], False) == "2.40"
    text = str(comparison(compared(), True, True, True))
    assert "Difference 4.57 percentage points" in text
    assert "Relative lift 15.27%" in text and "effect good" in text
    missing = compared(status="insufficient_data", reason="too_few_units")
    assert "too few units" in str(comparison(missing, True, True, True))


def test_plot_shows_zero_and_the_whole_interval() -> None:
    assert lift_plot([compared(relative_ci=None)]) is None
    graph = lift_plot([compared(), compared(treatment="other", **WORSE)])
    trace, layout = graph.figure["data"][0], graph.figure["layout"]
    assert trace["y"] == ["new", "other"]
    assert trace["x"] == pytest.approx([15.27, -12])
    assert trace["error_x"]["array"] == pytest.approx([16.57, 9])
    assert trace["error_x"]["arrayminus"] == pytest.approx([14.5, 8])
    low, high = layout["xaxis"]["range"]
    assert low < -20 and high > 31.84 and layout["xaxis"]["zeroline"]
    only_gain = lift_plot([compared()]).figure["layout"]["xaxis"]["range"]
    assert only_gain[0] < 0 < only_gain[1]


def test_controls() -> None:
    requests = []

    def handle(r: httpx.Request) -> httpx.Response:
        requests.append((r.method, r.url.path, json.loads(r.content)))
        return httpx.Response(200, json={})

    with httpx.Client(
        base_url="http://local", transport=httpx.MockTransport(handle)
    ) as api:
        create(api, "boots", 1926)
        assert requests[1][2]["planned_sample_size"] == 1926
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
            create(api, "../x", 1926)


def test_plan_sends_fractions_and_explains_bad_input() -> None:
    def handle(r: httpx.Request) -> httpx.Response:
        if float(r.url.params["relative_lift"]) == 50:
            return httpx.Response(422, json={})
        assert dict(r.url.params) == {"baseline_rate": "0.05", "relative_lift": "0.1"}
        return httpx.Response(200, json={"planned_sample_size": 62468})

    with httpx.Client(
        base_url="http://local", transport=httpx.MockTransport(handle)
    ) as api:
        assert plan(api, 5, 10) == 62468
        for rate, lift in ((None, 10), (5, 0), (5, 5000)):
            with pytest.raises(ValueError):
                plan(api, rate, lift)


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
        # A published port or a rebound domain reaches it by another name.
        for host in ("10.0.0.5:8050", "attacker.example", "localhost.attacker.example"):
            reply = browser.get("/_dash-layout", headers={"Host": host})
            assert reply.status_code == 403
        local = browser.get("/_dash-layout", headers={"Host": "127.0.0.1:8050"})
        assert local.status_code == 200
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
            # An error must leave the selected experiment alone.
            assert ("pick" in result.get_json()["response"]) == (mode == 0)


def test_demo_refuses_an_ordinary_database(monkeypatch: pytest.MonkeyPatch) -> None:
    from dashboard.demo import main

    # Nothing listens there. Reaching for the database would fail differently.
    url = "postgresql+psycopg://nobody@127.0.0.1:1/shop"
    monkeypatch.setenv("EXP_DATABASE_URL", url)
    with pytest.raises(SystemExit, match="synthetic"):
        main()
