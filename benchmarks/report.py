"""Time the results query. Imports only what old revisions also provide."""

import argparse
from datetime import UTC, datetime
from statistics import median
from time import perf_counter
from typing import Any

from sqlalchemy import Engine, event

from benchmarks.common import KEY, describe, fill, throwaway
from exp_platform.db.results import report_data


def measure(engine: Engine, runs: int, plan: bool) -> None:
    settings: set[str] = set()
    seen: list[tuple[str, Any]] = []

    def capture(conn: Any, cursor: Any, sql: str, params: Any, *rest: Any) -> None:
        if "FROM exposures x" in sql:
            seen.append((sql, params))
        elif sql.startswith("SET LOCAL"):
            settings.add(sql)

    event.listen(engine, "before_cursor_execute", capture)
    times = []
    with engine.connect() as conn:
        for _ in range(runs):
            with conn.begin():
                conn.exec_driver_sql("SET LOCAL statement_timeout = 0")
                before = perf_counter()
                totals, count, *_ = report_data(conn, KEY, datetime.now(UTC))
                times.append(perf_counter() - before)
    event.remove(engine, "before_cursor_execute", capture)
    print(
        f"exposures {count:,} units {totals['exposed']:,}"
        f" median {median(times):.2f}s runs {[round(t, 2) for t in times]}",
        flush=True,
    )
    if plan:
        sql, params = seen[0]
        with engine.begin() as conn:
            for setting in settings:
                conn.exec_driver_sql(setting)
            for (line,) in conn.exec_driver_sql(
                "EXPLAIN (ANALYZE, BUFFERS) " + sql, params
            ):
                print("   ", line[:150])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sizes", type=int, nargs="+", help="exposures, in millions")
    parser.add_argument("--runs", type=int, default=8)
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    for size in args.sizes:
        with throwaway() as engine:
            describe(engine)
            fill(engine, size * 1_000_000)
            measure(engine, args.runs, args.plan)


if __name__ == "__main__":
    main()
