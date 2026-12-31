"""Compute the report totals with Spark, past the size one SQL query can handle.

The output columns match ``db/sql/results.sql``, so ``db/results.fold`` reads both.
Input is raw events, which may contain repeated deliveries of the same event ID.
"""

import argparse
from datetime import datetime

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F


def report(
    experiments: DataFrame, exposures: DataFrame, conversions: DataFrame, now: datetime
) -> DataFrame:
    """One row per (experiment, multi, arm)."""
    config = experiments.select(
        "experiment",
        (F.col("started_at") - F.expr("INTERVAL 5 MINUTES")).alias("opens"),
        F.col("stopped_at").alias("closes"),
        F.expr("make_dt_interval(0, 0, 0, attribution_seconds)").alias("span"),
    )
    history = (
        exposures.dropDuplicates(["event_id"])
        .join(F.broadcast(config), "experiment")
        .where("occurred_at >= opens AND (closes IS NULL OR occurred_at <= closes)")
        .groupBy("experiment", "unit_id", "closes", "span")
        .agg(
            F.count("*").alias("events"),
            F.min("occurred_at").alias("first_seen"),
            F.min("variant").alias("arm"),
            (F.min("variant") != F.max("variant")).alias("multi"),
            F.count_if(~F.col("variant").eqNullSafe(F.col("expected"))).alias(
                "mismatches"
            ),
        )
        .alias("h")
    )
    purchases = conversions.dropDuplicates(["event_id"]).alias("c")
    # The time limits belong in the join. In a WHERE clause they would drop every
    # unit that bought nothing, and those must count as zeros.
    units = (
        history.join(
            purchases,
            F.expr(
                "h.experiment = c.experiment AND h.unit_id = c.unit_id"
                " AND c.occurred_at >= h.first_seen"
                " AND c.occurred_at <= h.first_seen + h.span"
                " AND (h.closes IS NULL OR c.occurred_at <= h.closes + h.span)"
            ),
            "left",
        )
        .groupBy(
            "h.experiment",
            "h.unit_id",
            "h.arm",
            "h.multi",
            "h.events",
            "h.mismatches",
            (F.col("h.first_seen") + F.col("h.span") >= F.lit(now)).alias("pending"),
        )
        .agg(
            F.count("c.event_id").alias("purchases"),
            F.coalesce(
                F.sum(F.col("c.amount_minor").cast("decimal(19,0)")), F.lit(0)
            ).alias("revenue"),
        )
    )
    return units.groupBy("experiment", "multi", "arm").agg(
        F.count("*").alias("n"),
        F.sum("events").alias("events"),
        F.sum("mismatches").alias("mismatches"),
        F.count_if(F.col("purchases") > 0).alias("buyers"),
        F.sum("revenue").alias("total"),
        F.sum(F.col("revenue") * F.col("revenue")).alias("squares"),
        F.count_if("pending").alias("pending"),
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("experiments", "exposures", "conversions", "output"):
        parser.add_argument("--" + name, required=True, help="Parquet path")
    parser.add_argument("--as-of", required=True, type=datetime.fromisoformat)
    args = parser.parse_args(argv)
    if args.as_of.tzinfo is None:
        parser.error("--as-of needs a time zone, such as 2026-01-31T00:00:00+00:00")
    spark = (
        SparkSession.builder.appName("experiment-report")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    read = spark.read.parquet
    # Every run recomputes from raw events and replaces its whole output, so late
    # events are included and running it twice changes nothing.
    report(
        read(args.experiments), read(args.exposures), read(args.conversions), args.as_of
    ).coalesce(1).write.mode("overwrite").parquet(args.output)


if __name__ == "__main__":
    main()
