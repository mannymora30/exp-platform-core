from datetime import datetime
from pathlib import Path
from typing import TypedDict

from sqlalchemy import Connection, text

QUERY = text((Path(__file__).parent / "sql" / "results.sql").read_text())


class Totals(TypedDict):
    arms: dict[str, list[int]]
    exposed: int
    multi: int
    unknown: int
    mismatches: int
    open: int


def report_data(conn: Connection, key: str, now: datetime) -> tuple[Totals, int]:
    rows = conn.execute(QUERY, {"key": key, "as_of": now}).all()
    first = rows[0]
    totals = Totals(
        arms={
            r.variant_key: [r.n, int(r.buyers), int(r.total), int(r.squares)]
            for r in rows
        },
        exposed=first.exposed,
        multi=first.multi,
        unknown=first.unknown,
        mismatches=int(first.mismatches),
        open=sum(r.pending for r in rows),
    )
    return totals, int(first.events)


def aggregate(conn: Connection, key: str, now: datetime) -> Totals:
    return report_data(conn, key, now)[0]
