from datetime import datetime, timedelta
from random import Random
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from oracle import Purchase, View, oracle
from sqlalchemy import Connection, Engine
from test_events import PATH, start

from exp_platform.db.results import Totals, aggregate

SECOND = timedelta(seconds=1)
TICK = timedelta(microseconds=1)


def calculate(
    conn: Connection, views: list[View], sales: list[Purchase], now: datetime
) -> Totals:
    if views:
        conn.exec_driver_sql(
            "INSERT INTO exposures(event_id,experiment_id,unit_id,observed_variant,"
            "expected_variant,occurred_at) VALUES(%s,1,%s,%s,%s,%s)"
            " ON CONFLICT DO NOTHING",
            [(v.id, v.user, v.arm, v.expected, v.at) for v in views],
        )
    if sales:
        conn.exec_driver_sql(
            "INSERT INTO conversions(event_id,experiment_id,unit_id,amount_minor,"
            "currency,occurred_at) VALUES(%s,1,%s,%s,'USD',%s)"
            " ON CONFLICT DO NOTHING",
            [(c.id, c.user, c.amount, c.at) for c in sales],
        )
    return aggregate(conn, "ranking-v1", now)


def test_hand(client: TestClient, db: Engine) -> None:
    start(client)
    t = datetime.fromisoformat(client.get(PATH).json()["started_at"])
    views = [
        View(uuid4(), user, arm, arm, t)
        for user, arm in [
            ("alice", "control"),
            ("zero", "control"),
            ("both", "control"),
            ("both", "new"),
            ("bob", "new"),
            ("second", "new"),
        ]
    ]
    views += [views[0], View(uuid4(), "alice", "control", "control", t + SECOND)]
    sales = [
        Purchase(uuid4(), u, x, t + delta)
        for u, x, delta in [
            ("alice", 100, -TICK),
            ("alice", 2, TICK * 0),
            ("alice", 3, 60 * SECOND),
            ("alice", 90, 60 * SECOND + TICK),
            ("both", 30, SECOND),
            ("bob", 7, SECOND),
            ("second", 0, SECOND),
        ]
    ]
    sales.append(sales[1])
    # Alice contributes 2+3=5 and zero contributes 0. The two new-arm
    # buyers contribute 7 and 0. A free purchase is still a conversion.
    with db.begin() as conn:
        assert calculate(conn, views, sales, t + 60 * SECOND) == {
            "arms": {"control": [2, 1, 5, 25], "new": [2, 2, 7, 49]},
            "exposed": 5,
            "multi": 1,
            "unknown": 0,
            "mismatches": 0,
            "open": 4,
        }


def test_random_oracle(client: TestClient, db: Engine) -> None:
    start(client)
    assert client.post(PATH + "/stop", json={"version": 3}).status_code == 200
    meta = client.get(PATH).json()
    t = datetime.fromisoformat(meta["started_at"])
    stop = datetime.fromisoformat(meta["stopped_at"])
    arms = ["control", "new"]
    rng = Random(28741)

    def identifier() -> UUID:
        return UUID(int=rng.getrandbits(128))

    with db.begin() as conn:
        for case in range(300):
            views: list[View] = []
            sales: list[Purchase] = []
            now = t + rng.choice([0, 59, 60, 90]) * SECOND
            for u in range(rng.randrange(1, 12)):
                user = str(u)
                moment = rng.choice([t - 300 * SECOND, t - 10 * SECOND, t, stop])
                arm = rng.choice(arms + ["other"])
                for _ in range(rng.randint(1, 4)):
                    observed = rng.choice(arms) if rng.random() < 0.18 else arm
                    views.append(
                        View(
                            identifier(),
                            user,
                            observed,
                            rng.choice([*arms, None]),
                            moment + rng.choice([-TICK, TICK * 0, TICK, TICK * 0]),
                        )
                    )
                for _ in range(rng.randint(0, 5)):
                    at = (
                        moment
                        + rng.choice([0, 60, 61]) * SECOND
                        + rng.choice([-TICK, TICK * 0, TICK])
                    )
                    sales.append(
                        Purchase(
                            identifier(), user, rng.choice([0, 1, 500, 2**63 - 1]), at
                        )
                    )
            views.append(views[0])
            if sales:
                sales.append(sales[0])
            rng.shuffle(views)
            rng.shuffle(sales)
            expected = oracle(arms, views, sales, t, stop, 60, now)
            with conn.begin_nested() as nested:
                actual = calculate(conn, views, sales, now)
                assert actual == expected, (case, actual, expected)
                nested.rollback()
    print("oracle: 300 seeded datasets matched all totals exactly")


def test_report(client: TestClient, db: Engine) -> None:
    start(client)
    url = PATH + "/results"
    assert client.get(url).json()["eligible_units"] == 0
    t = datetime.fromisoformat(client.get(PATH).json()["started_at"])
    with db.begin() as conn:
        views = [View(uuid4(), str(i), "control", "control", t) for i in range(102)]
        views.extend(View(uuid4(), str(i), "new", "new", t) for i in range(2))
        calculate(conn, views, [], t)
    response = client.get(url)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["eligible_units"] == 100 and data["open_windows"] == 100
    assert data["excluded_multi_variant"] == 2
    assert data["preliminary"] and not data["trustworthy"]
    assert data["warnings"][0] == "sample_ratio_mismatch"
    assert "high_exclusion_rate" in data["warnings"]
    assert "open_windows" in data["warnings"]
    assert len(data["metrics"]) == 2
    assert client.get(url, headers={"Authorization": "Bearer bad"}).status_code == 401


def test_quality_denominator(client: TestClient, db: Engine) -> None:
    start(client)
    t = datetime.fromisoformat(client.get(PATH).json()["started_at"])
    views = [
        View(uuid4(), str(i % 2), "control", "new" if i == 0 else "control", t)
        for i in range(100)
    ]
    with db.begin() as conn:
        calculate(conn, views, [], t)
    report = client.get(PATH + "/results").json()
    assert report["trustworthy"] and report["preliminary"]
    assert {"few_buyers_revenue_interval", "open_windows", "variant_mismatch"} <= set(
        report["warnings"]
    )
    with db.begin() as conn:
        calculate(conn, [View(uuid4(), "0", "control", "new", t)], [], t)
    assert not client.get(PATH + "/results").json()["trustworthy"]
