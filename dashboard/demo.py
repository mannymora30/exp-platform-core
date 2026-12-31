"""One local sandbox, private API, operator UI. No secrets in command arguments."""

import os
from datetime import UTC, datetime
from random import Random
from threading import Thread
from time import monotonic
from uuid import uuid4

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from dashboard.ui import Row, change, create, dashboard, plan
from exp_platform.config import database
from exp_platform.db.keys import bootstrap, issue

GOOD = "search-ranking"
BROKEN = "missing-exposures"
BASE = "http://127.0.0.1:8091"


def send(api: httpx.Client, kind: str, rows: list[Row]) -> None:
    for i in range(0, len(rows), 500):
        group = rows[i : i + 500]
        counts = (
            api.post(f"/v1/{kind}:batch", json={"items": group})
            .raise_for_status()
            .json()
        )
        if counts["accepted"] != len(group) or counts.get("variant_mismatches"):
            raise RuntimeError("Seed rejected or mismatched")


def seed(admin: httpx.Client, client: httpx.Client) -> None:
    # Plan for the effect the demo plants, then collect exactly that many users.
    users = plan(admin, 30, 20)
    for key in (GOOD, BROKEN):
        create(admin, key, users, 10000)
        change(admin, key, "start", 1, 100)
    views: list[Row] = []
    sales: list[Row] = []
    rng = Random(182)
    dropped = 0
    for i in range(users):
        uid = f"shopper-{i}"
        data = (
            client.post(
                "/v1/assignments", json={"unit_id": uid, "experiments": [GOOD, BROKEN]}
            )
            .raise_for_status()
            .json()
        )
        for arm in data["assignments"]:
            key = arm["experiment"]
            treatment = arm["variant"] == "new"
            bought = rng.random() < (0.36 if treatment else 0.30)
            amount = rng.randint(1500, 9000) if bought else 0
            # The bug: the new page often sends a buyer to checkout before the
            # exposure event leaves the browser. Only its successes go missing.
            lost = key == BROKEN and treatment and bought and rng.random() < 0.6
            base = {
                "experiment": key,
                "unit_id": uid,
                "occurred_at": datetime.now(UTC).isoformat(),
            }
            if lost:
                dropped += 1
            else:
                views.append(dict(base, event_id=str(uuid4()), variant=arm["variant"]))
            if bought:
                sales.append(
                    dict(
                        base,
                        event_id=str(uuid4()),
                        amount_minor=amount,
                        currency="USD",
                    )
                )
    send(client, "exposures", views)
    send(client, "conversions", sales)
    print(
        "Truth for both: control 30%, new 36%, a 20% lift. The broken client lost",
        dropped,
        "exposures, all from buyers in the new variant.",
        flush=True,
    )
    for key in (GOOD, BROKEN):
        report = admin.get(f"/v1/experiments/{key}/results").raise_for_status().json()
        print(
            key,
            report["eligible_units"],
            report["srm"],
            report["metrics"][0]["comparisons"][0]["relative_lift"],
            flush=True,
        )
        if report["trustworthy"] != (key == GOOD):
            raise RuntimeError("Unexpected quality check")


def main() -> None:
    name = make_url(os.environ["EXP_DATABASE_URL"]).database or ""
    if "demo" not in name:
        raise SystemExit("Refusing to add synthetic data: the database is not a demo.")
    command.upgrade(Config("alembic.ini"), "head")
    db = database()
    admin_key = bootstrap(db)
    _, ingest_key = issue(db, "ingest")
    db.dispose()
    server = uvicorn.Server(
        uvicorn.Config(
            "exp_platform.main:create_app",
            factory=True,
            host="127.0.0.1",
            port=8091,
            access_log=False,
        )
    )
    runner = Thread(target=server.run, daemon=True)
    runner.start()

    def connect(token: str) -> httpx.Client:
        return httpx.Client(
            base_url=BASE,
            headers={"Authorization": "Bearer " + token},
            trust_env=False,
            timeout=15,
        )

    with connect(admin_key) as admin, connect(ingest_key) as ingest:
        end = monotonic() + 30
        while not server.started:
            runner.join(0.05)
            if not runner.is_alive() or monotonic() > end:
                raise RuntimeError("Local API failed to start")
        seed(admin, ingest)
        dashboard(admin).run(
            host=os.getenv("DASH_BIND", "127.0.0.1"), port=8050, debug=False
        )


if __name__ == "__main__":
    main()
