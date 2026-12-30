"""Reduce events to the sufficient statistics that inference needs."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import TypedDict

from sqlalchemy import Connection, select, text

from exp_platform.db.tables import experiments, variants

QUERY = text((Path(__file__).parent / "sql" / "results.sql").read_text())


class Totals(TypedDict):
    arms: dict[str, list[int]]
    exposed: int
    multi: int
    unknown: int
    mismatches: int
    open: int


def report_data(conn: Connection, key: str, now: datetime) -> tuple[Totals, int]:
    """Return totals and the exposure event count. The experiment must exist."""
    config = conn.execute(
        select(
            experiments.c.id,
            experiments.c.started_at,
            experiments.c.stopped_at,
            experiments.c.attribution_seconds,
        ).where(experiments.c.experiment_key == key)
    ).one()
    arms = conn.scalars(
        select(variants.c.variant_key)
        .where(variants.c.experiment_id == config.id)
        .order_by(variants.c.position)
    )
    totals = Totals(
        arms={arm: [0, 0, 0, 0] for arm in arms},
        exposed=0,
        multi=0,
        unknown=0,
        mismatches=0,
        open=0,
    )
    # psycopg prepares a statement after five uses. PostgreSQL may then switch to
    # a generic plan, which cannot see how many rows this experiment has.
    conn.exec_driver_sql("SET LOCAL plan_cache_mode = force_custom_plan")
    # Index order already groups the events. Without this the planner sorts every
    # unit again to form a handful of groups, because it cannot estimate them.
    conn.exec_driver_sql("SET LOCAL enable_sort = off")
    events = 0
    for row in conn.execute(
        QUERY,
        {
            "id": config.id,
            "started_at": config.started_at,
            "stopped_at": config.stopped_at,
            "span": timedelta(seconds=config.attribution_seconds),
            "as_of": now,
        },
    ):
        events += int(row.events)
        totals["exposed"] += row.n
        totals["mismatches"] += int(row.mismatches)
        if row.multi:
            totals["multi"] += row.n
        elif row.arm not in totals["arms"]:
            totals["unknown"] += row.n
        else:
            totals["arms"][row.arm] = [
                row.n,
                row.buyers,
                int(row.total),
                int(row.squares),
            ]
            totals["open"] += row.pending
    return totals, events


def aggregate(conn: Connection, key: str, now: datetime) -> Totals:
    return report_data(conn, key, now)[0]
