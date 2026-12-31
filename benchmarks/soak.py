"""Run two instances for half an hour, break things on purpose, and reconcile.

The client keeps its own ledger. At the end the database and the report must
agree with it exactly, although PostgreSQL and one instance were both killed.
Prints one JSON object per minute and exits with 1 if any check fails.
"""

import argparse
import asyncio
import json
import os
import subprocess
from collections import Counter, deque
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from time import monotonic
from uuid import UUID

from sqlalchemy import Engine

from benchmarks.common import KEY, describe, throwaway
from benchmarks.load import Client, encode
from benchmarks.mixed import resident
from benchmarks.service import BATCH, RESULTS, serve
from exp_platform.domain.assignment import assign as decide

APP = "exp_platform.main:create_app"
PATH = f"/v1/experiments/{KEY}"
BUYERS = 20
PRICE = 100
Answer = tuple[int, bytes]


class Instance:
    """One server process that can be killed and started again."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.start()

    def start(self) -> None:
        self.context = serve(self.engine, APP)
        self.bench = self.context.__enter__()

    def kill(self) -> None:
        os.kill(self.bench.pid, 9)
        self.context.__exit__(None, None, None)


class Caller:
    """A connection that prefers one instance, as a load balancer would."""

    def __init__(self, soak: "Soak", home: int) -> None:
        self.soak, self.home = soak, home
        self.client: Client | None = None
        self.port = 0

    async def once(self, request: bytes, which: int) -> Answer | None:
        port = self.soak.instances[which].bench.port
        try:
            if self.client is None or self.port != port:
                if self.client is not None:
                    self.client.close()
                self.client, self.port = await Client(port).open(), port
            return await asyncio.wait_for(self.client.call(request), 15)
        except (OSError, EOFError, TimeoutError):
            if self.client is not None:
                self.client.close()
            self.client = None
            return None

    async def call(self, request: bytes) -> Answer | None:
        """Try the usual instance, then the other one if nobody answers."""
        for which in (self.home, 1 - self.home):
            answer = await self.once(request, which)
            if answer is not None:
                return answer
        return None


class Soak:
    def __init__(self, engine: Engine, minutes: float) -> None:
        self.engine = engine
        self.instances = [Instance(engine), Instance(engine)]
        self.bench = self.instances[0].bench
        self.start = monotonic()
        self.end = self.start + minutes * 60
        self.phase = "steady"
        self.batches = 0
        self.stored: Counter[str] = Counter()
        self.codes: Counter[str] = Counter()
        self.retries = 0
        self.latency: list[float] = []
        self.recent: deque[tuple[float, float, str]] = deque(maxlen=5000)
        self.pauses = self.checked = self.violations = 0
        self.reports: list[float] = []

    def rows(self, number: int) -> tuple[list[dict[str, object]], ...]:
        now = datetime.now(UTC).isoformat()
        views: list[dict[str, object]] = []
        sales: list[dict[str, object]] = []
        for i in range(number * BATCH, (number + 1) * BATCH):
            unit = f"soak-{i}"
            base = {"experiment": KEY, "unit_id": unit, "occurred_at": now}
            arm = decide(self.bench.config, unit).variant
            views.append({"event_id": str(UUID(int=i)), "variant": arm, **base})
            if len(sales) < BUYERS:
                sale = {"event_id": str(UUID(int=i)), "amount_minor": PRICE}
                sales.append({"currency": "USD", **sale, **base})
        return views, sales

    async def deliver(
        self, caller: Caller, path: str, rows: object, rng: Random
    ) -> None:
        """Send one batch until it is answered. Every attempt repeats its IDs."""
        request = encode("POST", path, self.bench.keys[0], {"items": rows})
        wait = 0.1
        while True:
            answer = await caller.call(request)
            self.codes[f"batch {answer[0] if answer else 'no answer'}"] += 1
            if answer is not None and answer[0] == 200:
                counts = json.loads(answer[1])
                for name in ("accepted", "duplicate", "rejected"):
                    self.stored[f"{path} {name}"] += counts[name]
                return
            assert answer is None or answer[0] == 503, answer
            self.retries += 1
            await asyncio.sleep(wait * (0.5 + rng.random()))
            wait = min(wait * 2, 5)

    @staticmethod
    async def turn(due: float, interval: float, rng: Random) -> float:
        """Wait for a random time around the interval, and return the next due time.

        With a fixed interval, whichever workers happen to meet once keep meeting. One
        stall reshuffles them, and the service would look faster or slower for good.
        """
        due = max(due + interval * 2 * rng.random(), monotonic())
        await asyncio.sleep(due - monotonic())
        return due

    async def ingest(self, worker: int, interval: float) -> None:
        caller, rng = Caller(self, worker % 2), Random(worker)
        await asyncio.sleep(interval * rng.random())
        due = monotonic()
        while due < self.end:
            number, self.batches = self.batches, self.batches + 1
            views, sales = self.rows(number)
            await self.deliver(caller, "/v1/exposures:batch", views, rng)
            await self.deliver(caller, "/v1/conversions:batch", sales, rng)
            due = await self.turn(due, interval, rng)

    async def assign(self, worker: int, interval: float) -> None:
        caller, rng = Caller(self, worker % 2), Random(worker)
        await asyncio.sleep(interval * rng.random())
        due = monotonic()
        while due < self.end:
            body = {"unit_id": f"visitor-{rng.random()}", "experiments": [KEY]}
            key = self.bench.keys[1 + worker % 15]
            began = monotonic()
            answer = await caller.call(encode("POST", "/v1/assignments", key, body))
            ended = monotonic()
            self.codes[f"assignment {answer[0] if answer else 'no answer'}"] += 1
            if answer is not None and answer[0] == 200:
                self.latency.append(ended - began)
                reason = json.loads(answer[1])["assignments"][0]["reason"]
                self.recent.append((began, ended, reason))
            due = await self.turn(due, interval, rng)

    async def pause(self) -> None:
        """Pause through one instance and watch what both of them answer."""
        caller, turn = Caller(self, 0), 0
        while monotonic() < self.end:
            await asyncio.sleep(5)
            caller.home = turn = 1 - turn
            state = await caller.call(encode("GET", PATH, self.bench.admin))
            if state is None or state[0] != 200:
                continue
            now = json.loads(state[1])
            body = {"version": now["version"]}
            if now["state"] == "paused":
                await caller.call(
                    encode("POST", PATH + "/start", self.bench.admin, body)
                )
                continue
            answer = await caller.call(
                encode("POST", PATH + "/pause", self.bench.admin, body)
            )
            if answer is None or answer[0] != 200:
                continue
            acknowledged = monotonic()
            await asyncio.sleep(0.5)
            resumed = monotonic()
            body = {"version": now["version"] + 1}
            await caller.call(encode("POST", PATH + "/start", self.bench.admin, body))
            await asyncio.sleep(0.1)
            inside = [r for b, e, r in self.recent if b > acknowledged and e < resumed]
            self.pauses += 1
            self.checked += len(inside)
            self.violations += sum(reason != "not_running" for reason in inside)

    async def report(self) -> None:
        caller = Caller(self, 1)
        while monotonic() < self.end:
            await asyncio.sleep(20)
            began = monotonic()
            answer = await caller.call(encode("GET", RESULTS, self.bench.admin))
            self.codes[f"report {answer[0] if answer else 'no answer'}"] += 1
            self.reports.append(round(monotonic() - began, 2))

    async def flood(self, seconds: float) -> None:
        """Far more than two instances can serve: known batches, sent again."""
        views, _ = self.rows(0)
        key = self.bench.keys[2]
        batch = encode("POST", "/v1/exposures:batch", key, {"items": views})
        body = {"unit_id": "flood", "experiments": [KEY]}
        ask = encode("POST", "/v1/assignments", self.bench.keys[3], body)
        stop = monotonic() + seconds

        async def hammer(worker: int) -> None:
            caller = Caller(self, worker % 2)
            while monotonic() < stop:
                answer = await caller.call(batch if worker % 4 else ask)
                self.codes[f"flood {answer[0] if answer else 'no answer'}"] += 1

        await asyncio.gather(*(hammer(i) for i in range(160)))

    async def disturb(self, container: str) -> None:
        length = self.end - self.start

        async def at(share: float, phase: str) -> None:
            await asyncio.sleep(max(0, self.start + share * length - monotonic()))
            self.phase = phase
            print(json.dumps({"at": self.minute(), "event": phase}), flush=True)

        def docker(*args: str) -> None:
            subprocess.run(["docker", *args], check=True, stdout=subprocess.DEVNULL)

        await at(0.35, "overload")
        await self.flood(60)
        await at(self.share(), "after overload")
        await at(0.5, "postgresql killed")
        await asyncio.to_thread(docker, "kill", container)
        await asyncio.sleep(20)
        await asyncio.to_thread(docker, "start", container)
        await at(self.share(), "postgresql started")
        await at(0.65, "instance 2 killed")
        self.instances[1].kill()
        await asyncio.sleep(15)
        await asyncio.to_thread(self.instances[1].start)
        await at(self.share(), "instance 2 started")
        await at(0.75, "steady again")

    def share(self) -> float:
        return (monotonic() - self.start) / (self.end - self.start)

    def minute(self) -> float:
        return round((monotonic() - self.start) / 60, 1)

    def sample(self) -> dict[str, object]:
        taken, self.latency = sorted(self.latency), []
        codes, self.codes = self.codes, Counter()
        retries, self.retries = self.retries, 0
        reports, self.reports = self.reports, []
        memory, files = [], []
        for instance in self.instances:
            try:
                memory.append(resident(instance.bench.pid))
                files.append(
                    len(list(Path(f"/proc/{instance.bench.pid}/fd").iterdir()))
                )
            except OSError:
                memory.append(0)
                files.append(0)
        try:
            with self.engine.connect() as conn:
                connections = conn.exec_driver_sql(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND pid <> pg_backend_pid()"
                ).scalar_one()
        except Exception as exc:
            connections = type(exc).__name__
        return {
            "minute": self.minute(),
            "phase": self.phase,
            "assignment_ms": {
                name: round(taken[int(q * (len(taken) - 1))] * 1000, 1)
                for name, q in (("p50", 0.5), ("p99", 0.99), ("max", 1))
            }
            if taken
            else None,
            "answers": dict(sorted(codes.items())),
            "batch_retries": retries,
            "report_seconds": reports,
            "memory_mib": memory,
            "open_files": files,
            "database_connections": connections,
        }

    async def watch(self) -> None:
        while monotonic() < self.end:
            await asyncio.sleep(60)
            print(json.dumps(await asyncio.to_thread(self.sample)), flush=True)

    async def run(self, assignments: int, batches: int, container: str) -> None:
        workers = 24
        await asyncio.gather(
            *(self.assign(i, workers / assignments) for i in range(workers)),
            *(self.ingest(i, 8 / batches) for i in range(8)),
            self.pause(),
            self.report(),
            self.watch(),
            self.disturb(container),
        )
        await asyncio.sleep(30)
        self.phase = "idle"
        print(json.dumps(self.sample()), flush=True)

    async def reconcile(self) -> bool:
        """Compare three ledgers: the client's, the tables', and the report's."""
        caller = Caller(self, 0)
        for _ in range(2):  # A pause may have been interrupted. Reports still work.
            answer = await caller.call(encode("GET", RESULTS, self.bench.admin))
        assert answer is not None and answer[0] == 200, answer
        report = json.loads(answer[1])
        with self.engine.connect() as conn:
            views, sales = conn.exec_driver_sql(
                "SELECT (SELECT count(*) FROM exposures),"
                "       (SELECT count(*) FROM conversions)"
            ).one()
            versions = conn.exec_driver_sql(
                "SELECT version = (SELECT count(*) FROM experiment_audit)"
                " FROM experiments"
            ).scalar_one()
        totals = {
            m["key"]: round(sum(arm["n"] * arm["mean"] for arm in m["arms"]))
            for m in report["metrics"]
        }
        sent = self.batches * BATCH
        checks = {
            "every exposure sent was acknowledged and is stored once": views == sent,
            "every purchase sent was acknowledged and is stored once": sales
            == self.batches * BUYERS,
            "nothing was rejected": not any(
                n for k, n in self.stored.items() if "rejected" in k
            ),
            "the report counts every user": report["eligible_units"] == sent,
            "the report counts every buyer": totals["conversion_rate"]
            == self.batches * BUYERS,
            "the report counts all revenue": totals["revenue_per_user"]
            == self.batches * BUYERS * PRICE,
            "no purchase lacks an exposure": report["buyers_without_exposure"] == 0,
            "the audit log has one row per version": versions,
            "nobody was assigned inside an acknowledged pause": self.violations == 0
            and self.checked > 500,
        }
        print(
            json.dumps(
                {
                    "sent": {"exposures": sent, "purchases": self.batches * BUYERS},
                    "stored": {"exposures": views, "purchases": sales},
                    "answers": dict(self.stored),
                    "report": {k: report[k] for k in ("eligible_units", "warnings")},
                    "reported": totals,
                    "pauses": self.pauses,
                    "answers_inside_a_pause": self.checked,
                    "wrong": self.violations,
                    "checks": checks,
                }
            ),
            flush=True,
        )
        return all(checks.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("container", help="Docker container that runs PostgreSQL")
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--assignments", type=int, default=100, help="per second")
    parser.add_argument("--batches", type=int, default=8, help="per second")
    args = parser.parse_args()
    with throwaway() as engine:
        describe(engine)
        soak = Soak(engine, args.minutes)
        asyncio.run(soak.run(args.assignments, args.batches, args.container))
        good = asyncio.run(soak.reconcile())
        for instance in soak.instances:
            instance.context.__exit__(None, None, None)
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
