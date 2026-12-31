"""Measure the HTTP service with the server and load generator in separate processes."""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter, process_time, sleep
from uuid import uuid4

from sqlalchemy import Engine

from benchmarks.common import KEY, describe, fill, throwaway
from benchmarks.load import Client, Result, drive, encode
from exp_platform.db.keys import issue
from exp_platform.domain.assignment import Experiment, Variant, assign

RESULTS = f"/v1/experiments/{KEY}/results"
BATCH = 100


class Bench:
    def __init__(self, engine: Engine, port: int, pid: int) -> None:
        self.port, self.pid = port, pid
        self.admin = issue(engine, "admin")[1]
        # One key may send 500 requests a second. Spread load over several.
        self.keys = [issue(engine, "ingest")[1] for _ in range(16)]
        self.config = Experiment(
            "bench-layer",
            "bench-salt",
            0,
            10000,
            10000,
            (Variant("control", 5000), Variant("new", 5000)),
        )

    def server_cpu(self) -> float:
        fields = Path(f"/proc/{self.pid}/stat").read_text().rsplit(") ", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")

    def assignments(self, count: int) -> list[bytes]:
        return [
            encode(
                "POST",
                "/v1/assignments",
                self.keys[i % len(self.keys)],
                {"unit_id": f"visitor-{i}", "experiments": [KEY]},
            )
            for i in range(count)
        ]

    def batches(self, count: int, token: str | None = None) -> list[bytes]:
        now = datetime.now(UTC).isoformat()
        rows = []
        for i in range(count):
            items = []
            for _ in range(BATCH):
                unit = "live-" + uuid4().hex
                items.append(
                    {
                        "event_id": str(uuid4()),
                        "experiment": KEY,
                        "unit_id": unit,
                        "variant": assign(self.config, unit).variant,
                        "occurred_at": now,
                    }
                )
            key = token or self.keys[i % len(self.keys)]
            rows.append(encode("POST", "/v1/exposures:batch", key, {"items": items}))
        return rows

    def run(self, requests: list[bytes], rate: float, label: str) -> Result:
        server, client, start = self.server_cpu(), process_time(), perf_counter()
        result = asyncio.run(drive(self.port, requests, rate))
        wall = perf_counter() - start
        print(
            f"{label:<11} {result.line()}"
            f" cpu(server)={(self.server_cpu() - server) / wall:.0%}"
            f" cpu(generator)={(process_time() - client) / wall:.0%}",
            flush=True,
        )
        sleep(0.5)
        return result

    def ladder(
        self,
        make: Callable[[int], list[bytes]],
        rates: list[int],
        label: str,
        seconds: int,
    ) -> int:
        """Raise the arrival rate until the service misses its target twice in a row.

        One stall of a shared disk can fail a slow rate that the next, faster one
        passes. Every step is printed, also those that missed.
        """
        best = misses = 0
        for rate in rates:
            result = self.run(make(rate * seconds), rate, label)
            if result.failed > 0.01 or result.percentile(0.99) > 0.25:
                print(f"{label}: missed the target at {rate}/s")
                misses += 1
                if misses == 2:
                    break
            else:
                best, misses = rate, 0
        print(f"{label}: sustained {best}/s (p99 <= 250ms, failures <= 1%)")
        return best

    async def reports(self, seconds: float) -> list[float]:
        client = await Client(self.port).open()
        times: list[float] = []
        end = perf_counter() + seconds
        while perf_counter() < end:
            before = perf_counter()
            code, body = await client.call(encode("GET", RESULTS, self.admin))
            assert code == 200, body
            times.append(perf_counter() - before)
        client.close()
        return times

    async def pauses(self, seconds: float) -> list[float]:
        client = await Client(self.port).open()
        path = f"/v1/experiments/{KEY}"
        _, body = await client.call(encode("GET", path, self.admin))
        version = json.loads(body)["version"]
        times: list[float] = []
        end = perf_counter() + seconds
        while perf_counter() < end:
            for action in ("pause", "start"):
                before = perf_counter()
                code, body = await client.call(
                    encode("POST", f"{path}/{action}", self.admin, {"version": version})
                )
                assert code == 200, body
                version += 1
                if action == "pause":
                    times.append(perf_counter() - before)
            await asyncio.sleep(0.05)
        client.close()
        return times


def summary(label: str, times: list[float]) -> None:
    ranked = sorted(times)
    print(
        f"{label}: n={len(ranked)} median={ranked[len(ranked) // 2] * 1000:.1f}ms"
        f" max={ranked[-1] * 1000:.1f}ms",
        flush=True,
    )


@contextmanager
def serve(engine: Engine, app: str) -> Iterator[Bench]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = dict(
        os.environ, EXP_DATABASE_URL=engine.url.render_as_string(hide_password=False)
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", app, "--factory", "--port", str(port)]
        # Low rates leave connections idle for longer than the default 5 seconds.
        + ["--no-access-log", "--log-level", "warning", "--timeout-keep-alive", "120"],
        env=env,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            sleep(0.1)
        yield Bench(engine, port, process.pid)
    finally:
        process.terminate()
        process.wait(timeout=20)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exposures", type=int, default=1_000_000)
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--skip-variant", action="store_true")
    args = parser.parse_args()
    rates = [100, 200, 300, 400, 500, 550, 600, 650, 700, 800, 900, 1000, 1500, 2000]
    batch_rates = [5, 10, 20, 30, 40, 50, 60, 80, 100, 130, 160, 200]
    with throwaway() as engine:
        describe(engine)
        fill(engine, args.exposures)
        print(f"dataset: {args.exposures:,} exposures, batches of {BATCH} events")
        with serve(engine, "exp_platform.main:create_app") as bench:
            bench.run(bench.assignments(200), 50, "warm-up")
            bench.run(bench.batches(50), 5, "warm-up")
            print("\n== assignment")
            bench.ladder(bench.assignments, rates, "assignment", args.seconds)
            print("\n== reports, idle service")
            summary("report", asyncio.run(bench.reports(args.seconds)))
            print("\n== ingestion")
            best = bench.ladder(bench.batches, batch_rates, "ingestion", args.seconds)

            async def together(
                requests: list[bytes], rate: float, other: str
            ) -> tuple[Result, list[float]]:
                side = bench.reports if other == "report" else bench.pauses
                return await asyncio.gather(
                    drive(bench.port, requests, rate), side(args.seconds)
                )

            # Side effects at the breaking point say little about normal use.
            steady = max(1, best * 6 // 10)
            for other in ("report", "pause"):
                print(f"\n== {other}s during ingestion at {steady}/s")
                load, times = asyncio.run(
                    together(bench.batches(steady * args.seconds), steady, other)
                )
                print(f"ingestion   {load.line()}")
                summary(other, times)
            print("\n== flood of 300 batches/s with an invalid key")
            flood = bench.batches(1, "not-a-real-key") * (300 * args.seconds)

            async def attacked() -> tuple[Result, Result, list[float]]:
                half = max(1, best // 2)
                return await asyncio.gather(
                    drive(bench.port, flood, 300),
                    drive(bench.port, bench.batches(half * args.seconds), half, 8),
                    bench.pauses(args.seconds),
                )

            bad, good, times = asyncio.run(attacked())
            print(f"invalid     {bad.line()}\nvalid       {good.line()}")
            summary("pause", times)
        if args.skip_variant:
            return
        print("\n== assignment from 5 second old memory (rejected design)")
        with serve(engine, "benchmarks.variants:remembered") as bench:
            bench.run(bench.assignments(200), 50, "warm-up")
            bench.ladder(bench.assignments, rates, "assignment", args.seconds)


if __name__ == "__main__":
    main()
