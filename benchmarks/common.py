"""A throwaway database and a synthetic experiment of a chosen size."""

import os
import platform
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine

from exp_platform.config import database

KEY = "bench"

# Written straight to the tables. Loading millions of rows over HTTP would only
# repeat the ingestion benchmark. Two exposures per unit, half within a window.
EVENTS = """
INSERT INTO exposures(event_id, experiment_id, unit_id, observed_variant,
                      expected_variant, occurred_at)
SELECT gen_random_uuid(), e.id, 'unit-' || u, arm, arm,
       e.started_at + random() * interval '4 minutes'
FROM experiments e,
     LATERAL (SELECT g % ({n} / 2) AS u FROM generate_series(1, {n}) g) s,
     LATERAL (SELECT CASE WHEN hashint8(s.u) % 2 = 0 THEN 'control'
                          ELSE 'new' END AS arm) a
WHERE e.experiment_key = 'bench';
INSERT INTO conversions(event_id, experiment_id, unit_id, amount_minor, currency,
                        occurred_at)
SELECT gen_random_uuid(), e.id, 'unit-' || floor(random() * ({n} / 2))::bigint,
       100 + floor(random() * 9000)::int, 'USD',
       e.started_at + random() * interval '4 minutes'
FROM experiments e, generate_series(1, {n} * 3 / 20)
WHERE e.experiment_key = 'bench'
"""

CONFIG = """
INSERT INTO api_keys(id, key_hash, scope)
  VALUES ('{actor}', decode(repeat('00', 32), 'hex'), 'admin');
INSERT INTO layers(layer_key, salt) VALUES ('bench', 'bench-layer');
INSERT INTO experiments(experiment_key, layer_id, salt, layer_range, traffic_bps,
    planned_sample_size, attribution_seconds, currency)
  SELECT 'bench', id, 'bench-salt', '[0,10000)', 10000, 1000, 120, 'USD' FROM layers;
INSERT INTO variants SELECT id, 'control', 0, 5000 FROM experiments;
INSERT INTO variants SELECT id, 'new', 1, 5000 FROM experiments;
INSERT INTO experiment_metrics SELECT id, m FROM experiments,
  unnest(ARRAY['conversion_rate', 'revenue_per_user']) m;
INSERT INTO experiment_audit(experiment_id, version, actor_key_id, action, snapshot)
  SELECT id, 1, '{actor}', 'create', '{{}}' FROM experiments;
UPDATE experiments SET state = 'running', version = 2,
    started_at = clock_timestamp();
INSERT INTO experiment_audit(experiment_id, version, actor_key_id, action, snapshot)
  SELECT id, 2, '{actor}', 'start', '{{}}' FROM experiments
"""


def script(engine: Engine, statements: str) -> None:
    with engine.begin() as conn:
        conn.execution_options(no_parameters=True).exec_driver_sql(statements)


@contextmanager
def throwaway() -> Iterator[Engine]:
    """Create, migrate and finally drop a database next to EXP_DATABASE_URL."""
    owner = database()
    name = "exp_bench_" + uuid4().hex
    # PostgreSQL may be restarted meanwhile, so no connection stays open.
    cluster = owner.execution_options(isolation_level="AUTOCOMMIT")
    with cluster.connect() as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name} TEMPLATE template0")
    engine = create_engine(owner.url.set(database=name), pool_pre_ping=True)
    try:
        config = Config("alembic.ini")
        with engine.connect() as target:
            config.attributes["connection"] = target
            command.upgrade(config, "head")
        script(engine, CONFIG.format(actor=uuid4()))
        yield engine
    finally:
        engine.dispose()
        with cluster.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
        owner.dispose()


def fill(engine: Engine, exposures: int) -> None:
    script(engine, EVENTS.format(n=exposures))
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("VACUUM ANALYZE exposures, conversions")


def describe(engine: Engine) -> None:
    cpu = next(
        (
            line.split(":")[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        "unknown",
    )
    with engine.connect() as conn:
        version = conn.exec_driver_sql("SHOW server_version").scalar_one()
        settings = {
            name: conn.exec_driver_sql("SHOW " + name).scalar_one()
            for name in ("shared_buffers", "work_mem", "random_page_cost", "jit")
        }
        locale = conn.exec_driver_sql(
            "SELECT datcollate FROM pg_database WHERE datname = current_database()"
        ).scalar_one()
    print(f"cpu: {os.cpu_count()} x {cpu}")
    print(f"python {platform.python_version()}, postgresql {version}, {locale}")
    print(f"postgresql settings: {settings}")
