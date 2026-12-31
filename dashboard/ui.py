"""Local operator console. Only the callback's HTTP client holds credentials."""

import re
from typing import Any
from uuid import uuid4

import httpx
from dash import Dash, Input, Output, State, ctx, dcc, html, no_update
from flask import abort, request

Row = dict[str, Any]
SLUG = re.compile("[a-z][a-z0-9_-]{0,63}")


def plan(api: httpx.Client, rate: float | None, lift: float | None) -> int:
    """Users needed in total. Both inputs are percentages."""
    if not rate or not lift:
        raise ValueError("Enter today's conversion rate and the smallest useful lift.")
    reply = api.get(
        "/v1/sample-size",
        params={"baseline_rate": rate / 100, "relative_lift": lift / 100},
    )
    if reply.status_code == 422:
        raise ValueError("That rate and lift cannot be tested. Try other values.")
    return int(reply.raise_for_status().json()["planned_sample_size"])


def create(api: httpx.Client, key: str, planned: int, traffic: int = 1000) -> None:
    if not SLUG.fullmatch(key):
        raise ValueError("Use a lowercase key beginning with a letter.")
    layer = "layer-" + uuid4().hex
    api.post("/v1/layers", json={"key": layer, "salt": uuid4().hex}).raise_for_status()
    api.post(
        "/v1/experiments",
        json={
            "key": key,
            "layer": layer,
            "salt": "split-" + key,
            "bucket_range": {"start": 0, "end_exclusive": 10000},
            "traffic_bps": traffic,
            "variants": [
                {"key": "control", "weight_bps": 5000},
                {"key": "new", "weight_bps": 5000},
            ],
            "metrics": ["conversion_rate", "revenue_per_user"],
            "planned_sample_size": planned,
            "attribution_seconds": 30,
            "currency": "USD",
        },
    ).raise_for_status()


def change(
    api: httpx.Client, key: str, action: str, version: int, percent: int
) -> None:
    if not SLUG.fullmatch(key) or action not in ("start", "pause", "ramp", "stop"):
        raise ValueError("Choose a valid experiment and action.")
    path = "/v1/experiments/" + key
    if action == "ramp":
        if not isinstance(percent, int) or not 1 <= percent <= 100:
            raise ValueError("Enter a whole traffic percentage from 1 to 100.")
        api.patch(
            path, json={"version": version, "traffic_bps": percent * 100}
        ).raise_for_status()
    else:
        api.post(path + "/" + action, json={"version": version}).raise_for_status()


def fmt(x: float | None, rate: bool = True) -> str:
    if x is None:
        return "—"
    return f"{x:.2%}" if rate else f"{x / 100:,.2f}"


def interval(pair: list[float] | None, rate: bool = True) -> str:
    return " to ".join(fmt(x, rate) for x in pair) if pair else "Insufficient data"


def quality(data: Row) -> tuple[str, str]:
    if not data["trustworthy"]:
        return "Untrustworthy", "bad"
    if data["srm"]["status"] == "insufficient_data":
        return "Awaiting data", "wait"
    return "Checks passed", "good"


def progress(data: Row, state: str) -> str:
    if data["preliminary"]:
        return "Preliminary"
    if data["open_windows"]:
        return "Windows open"
    return "Finished" if state == "stopped" else "Target reached"


def explain(warning: str, data: Row) -> str:
    if warning == "few_buyers_revenue_interval":
        return "Few buyers: revenue intervals may be too narrow"
    if warning == "buyers_without_exposure":
        return f"{data[warning]:,} buyers were never recorded as seeing the page"
    return warning.replace("_", " ").capitalize()


def verdict(c: Row, trusted: bool, finished: bool) -> tuple[str, str]:
    """Describe one comparison. Color never claims more than the words do."""
    if not trusted:
        return "Do not use: data quality failed", "bad"
    if c["status"] != "ok":
        return "Not enough data", "neutral"
    if not finished:
        return "Not finished: do not act on this yet", "neutral"
    intervals = [ci for ci in (c["absolute_ci"], c["relative_ci"]) if ci]
    if c["adjusted_p_value"] >= 0.05 or any(lo <= 0 <= hi for lo, hi in intervals):
        return "Inconclusive", "neutral"
    return ("Improvement", "good") if c["difference"] > 0 else ("Decline", "harm")


def points(values: list[float], rate: bool) -> str:
    """Absolute change. A rate moves in percentage points, not percent."""
    if rate:
        return " to ".join(f"{x * 100:.2f}" for x in values) + " percentage points"
    return " to ".join(fmt(x, False) for x in values)


def lift_plot(rows: list[Row]) -> Any:
    """Draw each relative lift with its interval against a line at zero."""
    shown = [c for c in rows if c["relative_ci"]]
    if not shown:
        return None
    lifts = [c["relative_lift"] * 100 for c in shown]
    bounds = [[x * 100 for x in c["relative_ci"]] for c in shown]
    figure = {
        "data": [
            {
                "type": "scatter",
                "mode": "markers",
                "x": lifts,
                "y": [c["treatment"] for c in shown],
                "marker": {"size": 11, "color": "#17354d"},
                "error_x": {
                    "type": "data",
                    "symmetric": False,
                    "array": [b[1] - x for x, b in zip(lifts, bounds, strict=True)],
                    "arrayminus": [
                        x - b[0] for x, b in zip(lifts, bounds, strict=True)
                    ],
                    "color": "#17354d",
                    "thickness": 2,
                    "width": 7,
                },
            }
        ],
        "layout": {
            "height": 90 + 34 * len(shown),
            "margin": {"l": 70, "r": 16, "t": 8, "b": 42},
            "paper_bgcolor": "rgba(0,0,0,0)",
            "plot_bgcolor": "rgba(0,0,0,0)",
            "font": {"color": "#172e44", "size": 12},
            "xaxis": {
                "title": {"text": "Relative lift, 95% interval"},
                "ticksuffix": "%",
                "range": [
                    min(0, *(b[0] for b in bounds)) - 3,
                    max(0, *(b[1] for b in bounds)) + 3,
                ],
                "zeroline": True,
                "zerolinecolor": "#9c351f",
                "zerolinewidth": 2,
                "gridcolor": "#e6eaef",
            },
            "yaxis": {"type": "category", "automargin": True},
        },
    }
    return dcc.Graph(figure=figure, config={"staticPlot": True}, className="plot")


def comparison(c: Row, rate: bool, trusted: bool, finished: bool) -> Any:
    label, tone = verdict(c, trusted, finished)
    body: list[Any] = [html.Strong(f"{c['treatment']} vs control · {label}")]
    if c["status"] == "ok":
        body += [
            html.P(
                f"Relative lift {fmt(c['relative_lift'])}"
                f" · 95% CI {interval(c['relative_ci'])}"
            ),
            html.Small(
                f"Difference {points([c['difference']], rate)}"
                f" · 95% CI {points(c['absolute_ci'], rate)}"
            ),
            html.P(f"Holm-adjusted p {c['adjusted_p_value']:.4g}"),
        ]
    reason = c["reason"] or c["relative_reason"]
    if reason:
        body.append(html.Small(reason.replace("_", " ")))
    return html.Div(body, className="effect " + tone)


def render(d: Row, state: str, traffic: int) -> Any:
    label, color = quality(d)
    check = d["srm"]
    p = check["p_value"]
    ratio = "Pending" if p is None else f"{check['status'].upper()} · p = {p:.3g}"
    finished = progress(d, state) == "Finished"
    cards = []
    for m in d["metrics"]:
        rate = m["key"] == "conversion_rate"
        cards.append(
            html.Section(
                [
                    html.H3(
                        "Conversion rate"
                        if rate
                        else "Revenue per user · " + d["currency"]
                    ),
                    html.Table(
                        [
                            html.Thead(
                                html.Tr(
                                    [
                                        html.Th(s)
                                        for s in (
                                            "Variant",
                                            "Users",
                                            "Mean",
                                            "95% interval",
                                        )
                                    ]
                                )
                            ),
                            html.Tbody(
                                [
                                    html.Tr(
                                        [
                                            html.Td(a["key"]),
                                            html.Td(f"{a['n']:,}"),
                                            html.Td(fmt(a["mean"], rate)),
                                            html.Td(interval(a["ci"], rate)),
                                        ]
                                    )
                                    for a in m["arms"]
                                ]
                            ),
                        ]
                    ),
                    lift_plot(m["comparisons"]),
                    *[
                        comparison(c, rate, color != "bad", finished)
                        for c in m["comparisons"]
                    ],
                ]
            )
        )
    return html.Div(
        [
            html.Div(
                [
                    html.Section(
                        [
                            html.Small("DATA QUALITY"),
                            html.H2(label),
                            html.Span("Sample ratio · " + ratio),
                        ],
                        className=color,
                    ),
                    html.Section(
                        [
                            html.Small("EXPERIMENT STATUS"),
                            html.H2(progress(d, state)),
                            html.Span(f"{state.title()} · {traffic / 100:g}% traffic"),
                        ]
                    ),
                    html.Section(
                        [
                            html.Small("ELIGIBLE USERS"),
                            html.H2(
                                f"{d['eligible_units']:,}/{d['planned_sample_size']:,}"
                            ),
                            html.Span(f"{d['open_windows']:,} open windows"),
                        ]
                    ),
                ],
                className="grid",
            ),
            html.P(
                " · ".join(explain(w, d) for w in d["warnings"]),
                className="note",
            ),
            html.Div(cards, className="metrics"),
            html.P(f"Snapshot {d['as_of'][:19]} UTC · Version {d['version']}"),
        ]
    )


def dashboard(api: httpx.Client) -> Dash:
    app = Dash(__name__, title="Experiment desk", update_title="Loading…")

    def local_only() -> None:
        """Refuse any address but this machine's own.

        The console has no login. If its port is ever published by mistake, or a
        web page points its own domain at 127.0.0.1, the name in the request
        gives it away.
        """
        if request.host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
            abort(403)

    app.server.before_request(local_only)

    app.layout = html.Main(
        [
            html.Header(
                [
                    html.Div(
                        [
                            html.Small("EXPERIMENTS    /    LOCAL SANDBOX"),
                            html.H1("Experiment desk"),
                        ]
                    ),
                ]
            ),
            html.Section(
                [
                    html.Small("PLAN AN EXPERIMENT"),
                    html.Div(
                        [
                            dcc.Input(id="name", placeholder="new-experiment"),
                            html.Span("Conversion today"),
                            html.Div(dcc.Input(id="base", type="number", value=5)),
                            html.Span("%"),
                            html.Span("Smallest useful lift"),
                            html.Div(dcc.Input(id="lift", type="number", value=10)),
                            html.Span("%"),
                            html.Strong(id="plan"),
                            html.Button("Create draft", id="create"),
                        ]
                    ),
                ],
                className="launch",
            ),
            html.Div(
                [
                    dcc.Dropdown(id="pick", clearable=False, style={"width": "245px"}),
                    *[
                        html.Button(a.title(), id=a)
                        for a in ("refresh", "start", "pause", "stop")
                    ],
                    html.Div(
                        dcc.Input(id="pct", type="number", value=50, min=1, max=100),
                        style={"width": "132px"},
                    ),
                    html.Span("%"),
                    html.Button("Ramp", id="ramp"),
                ],
                className="bar",
            ),
            dcc.Store(id="version"),
            html.Div(id="message", role="status"),
            dcc.Loading(html.Div(id="body"), type="circle"),
            html.Footer(
                "Synthetic traffic   /   Fixed horizon   /   First arm is control"
            ),
        ]
    )

    @app.callback(
        Output("body", "children"),
        Output("version", "data"),
        Output("message", "children"),
        Output("pick", "options"),
        Output("pick", "value"),
        Input("pick", "value"),
        *[
            Input(a, "n_clicks")
            for a in ("create", "refresh", "start", "pause", "stop", "ramp")
        ],
        State("name", "value"),
        State("base", "value"),
        State("lift", "value"),
        State("pct", "value"),
        State("version", "data"),
    )
    def update(key: str | None, *args: Any) -> tuple[Any, ...]:
        name, base, lift, percent, previous = args[-5:]
        action = ctx.triggered_id
        choices: list[str] = []
        try:
            if action == "create":
                create(api, name or "", plan(api, base, lift))
                key = name
            elif action in ("start", "pause", "stop", "ramp"):
                if not previous or key != previous["key"] or not key:
                    raise ValueError("Refresh the experiment first.")
                change(api, key, action, previous["version"], percent)
            cursor = None
            while True:
                page = (
                    api.get(
                        "/v1/experiments", params={"cursor": cursor} if cursor else {}
                    )
                    .raise_for_status()
                    .json()
                )
                choices.extend(i["key"] for i in page["items"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
            if not choices:
                return (
                    None,
                    None,
                    "No experiments yet. Create a draft to begin.",
                    [],
                    None,
                )
            key = key if key in choices else choices[0]
            path = "/v1/experiments/" + str(key)
            config = api.get(path).raise_for_status().json()
            data = api.get(path + "/results").raise_for_status().json()
            if config["version"] != data["version"]:
                raise ValueError("Version changed. Refresh before continuing.")
            return (
                render(data, config["state"], config["traffic_bps"]),
                {"key": key, "version": data["version"]},
                "",
                choices,
                key,
            )
        except httpx.HTTPStatusError as err:
            msg = (
                "Conflict. Refresh to check the version, name or transition."
                if err.response.status_code == 409
                else "Request failed. Check the API and refresh."
            )
        except httpx.RequestError:
            msg = "API unavailable. Refresh after recovery."
        except ValueError as err:
            msg = str(err)
        # Emptying the options would clear the selection, which reruns this
        # callback and wipes the message before anyone can read it.
        return None, None, msg, choices or no_update, no_update

    @app.callback(
        Output("plan", "children"), Input("base", "value"), Input("lift", "value")
    )
    def estimate(base: float | None, lift: float | None) -> str:
        try:
            return f"Needs {plan(api, base, lift):,} users"
        except (ValueError, httpx.HTTPError):
            return "No sample size for these values"

    return app
