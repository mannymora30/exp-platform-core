from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from psycopg.errors import DeadlockDetected
from sqlalchemy import Connection, Engine, RowMapping, func, select
from sqlalchemy.dialects.postgresql import Range, aggregate_order_by
from sqlalchemy.exc import DBAPIError

from exp_platform.db.tables import audit, experiments, layers, metrics, variants
from exp_platform.domain.assignment import Experiment, State, Variant
from exp_platform.domain.lifecycle import Command, Conflict, edit_action, transition
from exp_platform.operations import retries


class Missing(Exception):
    """The requested resource does not exist."""


def _utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class Record:
    key: str
    layer: str
    version: int
    config: Experiment
    metrics: tuple[str, ...]
    planned_sample_size: int
    attribution_seconds: int
    currency: str
    started_at: datetime | None
    stopped_at: datetime | None

    def summary(self) -> dict[str, object]:
        return {"key": self.key, "state": self.config.state, "version": self.version}

    def snapshot(self) -> dict[str, object]:
        cfg = self.config
        return {
            **self.summary(),
            "layer": self.layer,
            "salt": cfg.experiment_salt,
            "bucket_range": {"start": cfg.start, "end_exclusive": cfg.end_exclusive},
            "traffic_bps": cfg.traffic_bps,
            "variants": [
                {"key": v.key, "weight_bps": v.weight_bps} for v in cfg.variants
            ],
            "metrics": list(self.metrics),
            "planned_sample_size": self.planned_sample_size,
            "attribution_seconds": self.attribution_seconds,
            "currency": self.currency,
            "started_at": _utc(self.started_at),
            "stopped_at": _utc(self.stopped_at),
        }


def _record(row: RowMapping) -> Record:
    cfg = Experiment(
        layer_salt=row.layer_salt,
        experiment_salt=row.salt,
        start=row.layer_range.lower,
        end_exclusive=row.layer_range.upper,
        traffic_bps=row.traffic_bps,
        variants=tuple(Variant(v["key"], v["weight_bps"]) for v in row.arms),
        state=cast(State, row.state),
    )
    return Record(
        row.experiment_key,
        row.layer_key,
        row.version,
        cfg,
        tuple(row.measures),
        row.planned_sample_size,
        row.attribution_seconds,
        row.currency,
        row.started_at,
        row.stopped_at,
    )


# One statement prevents mixing a pre-edit parent with post-edit child rows.
_arms = (
    select(
        func.jsonb_agg(
            aggregate_order_by(
                func.jsonb_build_object(
                    "key", variants.c.variant_key, "weight_bps", variants.c.weight_bps
                ),
                variants.c.position,
            )
        )
    )
    .where(variants.c.experiment_id == experiments.c.id)
    .scalar_subquery()
)
_measures = (
    select(
        func.array_agg(aggregate_order_by(metrics.c.metric_key, metrics.c.metric_key))
    )
    .where(metrics.c.experiment_id == experiments.c.id)
    .scalar_subquery()
)
_read = select(
    experiments,
    layers.c.layer_key,
    layers.c.salt.label("layer_salt"),
    _arms.label("arms"),
    _measures.label("measures"),
).join(layers, layers.c.id == experiments.c.layer_id)


def read(conn: Connection, key: str) -> Record:
    row = (
        conn.execute(_read.where(experiments.c.experiment_key == key))
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise Missing
    return _record(row)


def page(conn: Connection, after: int, limit: int) -> list[RowMapping]:
    query = (
        select(
            experiments.c.id,
            experiments.c.experiment_key,
            experiments.c.state,
            experiments.c.version,
        )
        .where(experiments.c.id > after)
        .order_by(experiments.c.id)
        .limit(limit + 1)
    )
    return list(conn.execute(query).mappings())


def _parent(conn: Connection, fields: dict[str, Any]) -> dict[str, Any]:
    values = fields.copy()
    values.pop("variants", None)
    values.pop("metrics", None)
    if "layer" in values:
        layer = values.pop("layer")
        layer_id = conn.scalar(select(layers.c.id).where(layers.c.layer_key == layer))
        if layer_id is None:
            raise Missing
        values["layer_id"] = layer_id
    if "bucket_range" in values:
        bounds = values.pop("bucket_range")
        values["layer_range"] = Range(bounds["start"], bounds["end_exclusive"])
    return values


def _children(conn: Connection, id_: int, fields: dict[str, Any]) -> None:
    if "variants" in fields:
        conn.execute(variants.delete().where(variants.c.experiment_id == id_))
        conn.execute(
            variants.insert(),
            [
                {
                    "experiment_id": id_,
                    "variant_key": arm["key"],
                    "position": i,
                    "weight_bps": arm["weight_bps"],
                }
                for i, arm in enumerate(fields["variants"])
            ],
        )
    if "metrics" in fields:
        conn.execute(metrics.delete().where(metrics.c.experiment_id == id_))
        conn.execute(
            metrics.insert(),
            [{"experiment_id": id_, "metric_key": name} for name in fields["metrics"]],
        )


def _record_change(
    conn: Connection, id_: int, key: str, actor: UUID, action: str
) -> Record:
    row = read(conn, key)
    conn.execute(
        audit.insert().values(
            experiment_id=id_,
            version=row.version,
            actor_key_id=actor,
            action=action,
            snapshot=row.snapshot(),
        )
    )
    return row


def create(engine: Engine, key: str, fields: dict[str, Any], actor: UUID) -> Record:
    with engine.begin() as conn:
        values = _parent(conn, fields)
        id_ = conn.execute(
            experiments.insert()
            .values(experiment_key=key, **values)
            .returning(experiments.c.id)
        ).scalar_one()
        _children(conn, id_, fields)
        return _record_change(conn, id_, key, actor, "create")


def change(
    engine: Engine,
    key: str,
    version: int,
    actor: UUID,
    modification: Command | dict[str, Any],
) -> Record:
    attempts = 3
    for attempt in range(1, attempts + 1):
        try:
            with engine.begin() as conn:
                return _change(conn, key, version, actor, modification)
        except DBAPIError as exc:
            if not isinstance(exc.orig, DeadlockDetected) or attempt == attempts:
                raise
            retries.inc()
    raise AssertionError("unreachable retry limit")


def _change(
    conn: Connection,
    key: str,
    version: int,
    actor: UUID,
    modification: Command | dict[str, Any],
) -> Record:
    current = read(conn, key)
    if current.version != version:
        raise Conflict("version-conflict", current.version)
    state = current.config.state
    if isinstance(modification, dict):
        action = edit_action(state, current.config.traffic_bps, modification)
        values = _parent(conn, modification)
    else:
        target, action = transition(state, modification)
        values = {"state": target}
        if action == "start":
            values["started_at"] = func.clock_timestamp()
        elif action == "stop":
            values["stopped_at"] = func.clock_timestamp()

    # Rewriting an existing reservation can also contend on the GiST index.
    # Never acquire an experiment row before its layer.
    if state != "draft" or action == "start":
        conn.execute(
            select(layers.c.id)
            .where(layers.c.layer_key == current.layer)
            .with_for_update(key_share=True)
        ).scalar_one()

    statement = (
        experiments.update()
        .where(experiments.c.experiment_key == key, experiments.c.version == version)
        .values(**values, version=version + 1)
        .returning(experiments.c.id)
    )
    id_ = conn.scalar(statement)
    if id_ is None:
        raise Conflict("version-conflict", read(conn, key).version)
    if isinstance(modification, dict):
        _children(conn, id_, modification)
    return _record_change(conn, id_, key, actor, action)


def configurations(conn: Connection, keys: set[str]) -> dict[str, Experiment]:
    rows = conn.execute(_read.where(experiments.c.experiment_key.in_(keys))).mappings()
    return {row.experiment_key: _record(row).config for row in rows}
