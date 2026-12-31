"""Measure each kind of work alone, then together, on the same data and machine.

A report that is fast on an idle server says nothing about what it does to the
users who are being assigned meanwhile. Prints one JSON object per measurement.
"""

import argparse
import asyncio
import json
from collections import Counter
from collections.abc import Awaitable
from pathlib import Path
from threading import Event, Thread
from time import perf_counter, sleep
from typing import Any

from sqlalchemy import Engine

from benchmarks.common import describe, fill, throwaway
from benchmarks.load import Client, Result, drive, encode
from benchmarks.service import BATCH, RESULTS, Bench, serve

STATS = """
SELECT sessions AS connections_opened, xact_commit, deadlocks,
       temp_files, temp_bytes, blks_read, blks_hit
FROM pg_stat_database WHERE datname = current_database()
"""
ACTIVITY = """
SELECT count(*) AS open, count(*) FILTER (WHERE state = 'active') AS active,
       count(*) FILTER (WHERE wait_event_type = 'Lock') AS blocked
FROM pg_stat_activity
WHERE datname = current_database() AND pid <> pg_backend_pid()
"""


def database_cpu() -> float:
    """Seconds of CPU used so far by every PostgreSQL process on this machine."""
    ticks = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            head, fields = stat.read_text().rsplit(") ", 1)
        except OSError:
            continue
        if head.endswith("(postgres"):
            # Own time, plus that of backends which have already exited.
            ticks += sum(int(value) for value in fields.split()[11:15])
    return ticks / 100


def resident(pid: int) -> int:
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS"):
            return int(line.split()[1]) // 1024
    raise ValueError("no resident memory")


class Watch:
    """Sample the database while a measurement runs."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.done = Event()
        self.open = self.active = self.blocked = self.samples = 0

    def _sample(self) -> None:
        options = {"isolation_level": "AUTOCOMMIT"}
        with self.engine.connect().execution_options(**options) as conn:
            while not self.done.wait(0.1):
                row = conn.exec_driver_sql(ACTIVITY).one()
                self.open = max(self.open, row.open)
                self.active = max(self.active, row.active)
                self.blocked += row.blocked > 0
                self.samples += 1

    def _stats(self) -> dict[str, int]:
        with self.engine.connect() as conn:
            return dict(conn.exec_driver_sql(STATS).mappings().one())

    def __enter__(self) -> "Watch":
        self.before, self.cpu, self.began = (
            self._stats(),
            database_cpu(),
            perf_counter(),
        )
        self.thread = Thread(target=self._sample)
        self.thread.start()
        return self

    def __exit__(self, *error: object) -> None:
        wall = perf_counter() - self.began
        used = database_cpu() - self.cpu
        self.done.set()
        self.thread.join()
        sleep(1.5)  # PostgreSQL publishes its counters about once a second.
        after = self._stats()
        self.summary = {
            "database_cpu": round(used / wall, 2),
            "connections": self.open,
            "active": self.active,
            "samples_with_lock_wait": f"{self.blocked}/{self.samples}",
            **{name: after[name] - self.before[name] for name in after},
        }


async def reports(bench: Bench, seconds: float) -> tuple[list[float], Counter[int]]:
    client = await Client(bench.port).open()
    times: list[float] = []
    codes: Counter[int] = Counter()
    end = perf_counter() + seconds
    while perf_counter() < end:
        before = perf_counter()
        code, _ = await client.call(encode("GET", RESULTS, bench.admin))
        codes[code] += 1
        times.append(round(perf_counter() - before, 2))
    client.close()
    return times, codes


def traffic(result: Result) -> dict[str, Any]:
    return {
        "offered": result.rate,
        "completed": round(sum(result.codes.values()) / result.seconds, 1),
        **{
            name: round(result.percentile(q) * 1000, 1)
            for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
        },
        "max": round(max(result.latency) * 1000, 1),
        "codes": dict(result.codes),
    }


async def together(
    benches: list[Bench], seconds: int, assign: int, batch: int, report: bool
) -> dict[str, Any]:
    names: list[str] = []
    jobs: list[Awaitable[Any]] = []
    for i, bench in enumerate(benches):
        if assign:
            names.append(f"assignment_{i + 1}")
            rate = assign // len(benches)
            jobs.append(drive(bench.port, bench.assignments(rate * seconds), rate, 32))
        if batch:
            names.append(f"ingestion_{i + 1}")
            rate = batch // len(benches)
            jobs.append(drive(bench.port, bench.batches(rate * seconds), rate, 32))
    if report:
        names.append("reports")
        jobs.append(reports(benches[0], seconds))
    found = await asyncio.gather(*jobs)
    return {
        name: traffic(value)
        if isinstance(value, Result)
        else {"seconds": value[0], "codes": dict(value[1])}
        for name, value in zip(names, found, strict=True)
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exposures", type=int, default=5_000_000)
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--assignments", type=int, default=200, help="per second")
    parser.add_argument("--batches", type=int, default=20, help="per second")
    parser.add_argument("--label", default="current")
    args = parser.parse_args()
    a, b = args.assignments, args.batches
    plans = {
        "A assignment": (a, 0, False),
        "B report": (0, 0, True),
        "C assignment + report": (a, 0, True),
        "D assignment + report + ingestion": (a, b, True),
    }
    with throwaway() as engine:
        describe(engine)
        fill(engine, args.exposures)
        print(f"dataset: {args.exposures:,} exposures, batches of {BATCH} events")
        app = "exp_platform.main:create_app"
        with serve(engine, app) as one, serve(engine, app) as two:
            for bench in (one, two):
                bench.run(bench.assignments(400), 100, "warm-up")
                bench.run(bench.batches(30), 10, "warm-up")
            # Rounds alternate, so a slow minute of the machine hits every plan.
            for number in range(1, args.rounds + 1):
                for instances in ([one], [one, two]):
                    for name, (assign, batch, report) in plans.items():
                        if len(instances) == 2 and name[0] in "BC":
                            continue
                        with Watch(engine) as watch:
                            work = together(
                                instances, args.seconds, assign, batch, report
                            )
                            found = asyncio.run(work)
                        line = {
                            "code": args.label,
                            "plan": name,
                            "instances": len(instances),
                            "round": number,
                            **found,
                            "database": watch.summary,
                            "memory_mib": [resident(x.pid) for x in instances],
                        }
                        print(json.dumps(line), flush=True)


if __name__ == "__main__":
    main()
