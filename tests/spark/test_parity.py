"""Hold the Spark job to the same independent calculation as the SQL report."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from uuid import UUID

import pytest
from pyspark.sql import DataFrame, SparkSession

from exp_platform.db.results import fold
from pipelines.spark_report import main, report
from tests.integration.oracle import Purchase, View, oracle

ARMS = ["control", "new"]
START = datetime(2026, 1, 5, 10, tzinfo=UTC)
NOW = START + timedelta(seconds=90)
SECOND = timedelta(seconds=1)
TICK = timedelta(microseconds=1)
CASES = 200


@pytest.fixture(scope="module")
def spark() -> Iterator[SparkSession]:
    session = (
        SparkSession.builder.master("local[2]")
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.ui.enabled", "false")
        .getOrCreate()
    )
    yield session
    session.stop()


Frames = tuple[DataFrame, DataFrame, DataFrame]
Expected = dict[str, dict[str, object]]


@pytest.fixture(scope="module")
def data(spark: SparkSession) -> tuple[Frames, Expected]:
    rng = Random(5519)

    def identifier() -> UUID:
        return UUID(int=rng.getrandbits(128))

    configs, views, sales = [], [], []
    expected: Expected = {}
    for case in range(CASES):
        key = f"case-{case}"
        stop = rng.choice([None, START, START + 45 * SECOND])
        seen: list[View] = []
        bought: list[Purchase] = []
        for u in range(rng.randrange(1, 12)):
            moment = START + rng.choice([-300, -10, 0, 30, 45]) * SECOND
            arm = rng.choice([*ARMS, "other"])
            for _ in range(rng.randint(1, 4)):
                seen.append(
                    View(
                        identifier(),
                        str(u),
                        rng.choice(ARMS) if rng.random() < 0.18 else arm,
                        rng.choice([*ARMS, None]),
                        moment + rng.choice([-1, 0, 0, 1]) * TICK,
                    )
                )
            for _ in range(rng.randint(0, 5)):
                at = moment + rng.choice([0, 60, 61]) * SECOND
                amount = rng.choice([0, 1, 500, 10**12])
                bought.append(
                    Purchase(
                        identifier(), str(u), amount, at + rng.choice([-1, 0, 1]) * TICK
                    )
                )
        # Repeated deliveries, as a raw event log would contain.
        seen += rng.sample(seen, len(seen) // 3)
        bought += rng.sample(bought, len(bought) // 3)
        expected[key] = oracle(ARMS, seen, bought, START, stop, 60, NOW)
        configs.append((key, START, stop, 60))
        views += [(str(v.id), key, v.user, v.arm, v.expected, v.at) for v in seen]
        sales += [(str(p.id), key, p.user, p.amount, p.at) for p in bought]
    rng.shuffle(views)
    rng.shuffle(sales)
    frames = (
        spark.createDataFrame(
            configs,
            "experiment string, started_at timestamp, stopped_at timestamp,"
            " attribution_seconds int",
        ),
        spark.createDataFrame(
            views,
            "event_id string, experiment string, unit_id string, variant string,"
            " expected string, occurred_at timestamp",
        ),
        spark.createDataFrame(
            sales,
            "event_id string, experiment string, unit_id string, amount_minor bigint,"
            " occurred_at timestamp",
        ),
    )
    return frames, expected


def test_totals_match_the_oracle(data: tuple[Frames, Expected]) -> None:
    frames, expected = data
    rows = report(*frames, NOW).collect()
    for key, answer in expected.items():
        totals, _ = fold([r for r in rows if r.experiment == key], ARMS)
        assert totals == answer, key
    assert sum(r.multi for r in rows) > 20 and sum(r.buyers for r in rows) > 100


def test_running_twice_gives_the_same_output(
    spark: SparkSession, data: tuple[Frames, Expected], tmp_path: Path
) -> None:
    args = ["--as-of", NOW.isoformat(), "--output", str(tmp_path / "output")]
    names = ("experiments", "exposures", "conversions")
    for name, frame in zip(names, data[0], strict=True):
        frame.write.parquet(str(tmp_path / name))
        args += ["--" + name, str(tmp_path / name)]
    outputs = []
    for _ in range(2):
        main(args)
        saved = spark.read.parquet(str(tmp_path / "output")).collect()
        outputs.append(sorted(map(tuple, saved), key=str))
    assert outputs[0] == outputs[1] and outputs[0]
