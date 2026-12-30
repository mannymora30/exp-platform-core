"""Core query handles, not DDL. Only Alembic creates or modifies the schema."""

from sqlalchemy import column, table
from sqlalchemy.dialects.postgresql import INT4RANGE, JSONB

layers = table("layers", column("id"), column("layer_key"), column("salt"))
experiments = table(
    "experiments",
    column("id"),
    column("experiment_key"),
    column("layer_id"),
    column("salt"),
    column("layer_range", INT4RANGE),
    column("traffic_bps"),
    column("state"),
    column("version"),
    column("planned_sample_size"),
    column("attribution_seconds"),
    column("currency"),
    column("started_at"),
    column("stopped_at"),
)
variants = table(
    "variants",
    column("experiment_id"),
    column("variant_key"),
    column("position"),
    column("weight_bps"),
)
metrics = table("experiment_metrics", column("experiment_id"), column("metric_key"))
audit = table(
    "experiment_audit",
    column("experiment_id"),
    column("version"),
    column("actor_key_id"),
    column("action"),
    column("snapshot", JSONB),
)
