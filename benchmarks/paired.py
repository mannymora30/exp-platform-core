"""Compare two versions of the service in turns, on one machine and one dataset.

Separate runs cannot settle a difference of a few milliseconds, because the machine
changes between them. Here both versions stay up, take turns and swap who goes first.
Prints one JSON object per trial and one for the comparison.
"""

import argparse
import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from random import Random
from statistics import geometric_mean, median

from benchmarks.common import describe, fill, throwaway
from benchmarks.mixed import together
from benchmarks.service import serve

APP = "exp_platform.main:create_app"


@contextmanager
def source(path: str | None) -> Iterator[None]:
    """Let the next server import its code from this folder, or the installed code."""
    kept = os.environ.pop("PYTHONPATH", None)
    if path is not None:
        os.environ["PYTHONPATH"] = path
    try:
        yield
    finally:
        os.environ.pop("PYTHONPATH", None)
        if kept is not None:
            os.environ["PYTHONPATH"] = kept


def interval(ratios: list[float]) -> list[float]:
    """Bootstrap a 95% interval for the typical ratio between paired trials."""
    rng = Random(7)
    means = sorted(
        geometric_mean(rng.choices(ratios, k=len(ratios))) for _ in range(10_000)
    )
    return [round(means[249], 2), round(means[9_749], 2)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", help="src folder of the version to compare with")
    parser.add_argument("--exposures", type=int, default=5_000_000)
    parser.add_argument("--seconds", type=int, default=20)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--assignments", type=int, default=200, help="per second")
    args = parser.parse_args()
    found: dict[str, list[dict[str, float]]] = {"before": [], "now": []}
    with throwaway() as engine:
        describe(engine)
        fill(engine, args.exposures)
        with (
            source(args.before),
            serve(engine, APP) as old,
            source(None),
            serve(engine, APP) as new,
        ):
            servers = {"before": old, "now": new}
            for bench in servers.values():
                bench.run(bench.assignments(400), 100, "warm-up")
                bench.run(bench.batches(30), 10, "warm-up")
            for pair in range(args.pairs):
                for name in ("before", "now") if pair % 2 else ("now", "before"):
                    work = together(
                        [servers[name]], args.seconds, args.assignments, 0, True
                    )
                    result = asyncio.run(work)
                    assignment = result["assignment_1"]
                    trial = {k: assignment[k] for k in ("p50", "p95", "p99")}
                    trial["report"] = median(result["reports"]["seconds"])
                    found[name].append(trial)
                    codes = [assignment["codes"], result["reports"]["codes"]]
                    line = {"pair": pair + 1, "code": name, **trial}
                    print(json.dumps({**line, "answers": codes}), flush=True)
    for metric in ("p50", "p95", "p99", "report"):
        old_, new_ = ([trial[metric] for trial in found[n]] for n in ("before", "now"))
        ratios = [b / a for a, b in zip(old_, new_, strict=True)]
        summary = {
            "metric": metric,
            "median_before": round(median(old_), 2),
            "median_now": round(median(new_), 2),
            "ratios": [round(ratio, 2) for ratio in ratios],
            "typical_ratio": round(geometric_mean(ratios), 2),
            "interval_95": interval(ratios),
        }
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
