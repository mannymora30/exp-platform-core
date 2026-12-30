from collections.abc import Iterator
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine

from exp_platform.config import database
from exp_platform.db.keys import bootstrap, digest, keys
from exp_platform.main import create_app


@pytest.fixture(scope="session")
def clean_db() -> Iterator[Engine]:
    # Never migrate or truncate the database named in the caller's URL.
    owner = database()
    name = "exp_test_" + uuid4().hex
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name} TEMPLATE template0")
        db = create_engine(owner.url.set(database=name), hide_parameters=True)
        try:
            yield db
        finally:
            db.dispose()
            conn.exec_driver_sql(f"DROP DATABASE {name}")
            owner.dispose()


def migrate(db: Engine, target: str) -> None:
    cfg = Config("alembic.ini")
    with db.connect() as conn:
        cfg.attributes["connection"] = conn
        if target == "base":
            command.downgrade(cfg, "base")
        else:
            command.upgrade(cfg, target)


@pytest.fixture(scope="session")
def db(clean_db: Engine) -> Iterator[Engine]:
    migrate(clean_db, "head")
    yield clean_db
    migrate(clean_db, "base")


@pytest.fixture
def empty(db: Engine) -> Iterator[Engine]:
    with db.begin() as conn:
        conn.exec_driver_sql(
            "TRUNCATE conversions, exposures, experiment_metrics, variants, "
            "experiment_audit, experiments, layers, api_keys RESTART IDENTITY"
        )
    yield db


@pytest.fixture
def admin(empty: Engine) -> dict[str, str]:
    return {"Authorization": "Bearer " + bootstrap(empty)}


@pytest.fixture
def ingest(empty: Engine) -> dict[str, str]:
    token = token_urlsafe(32)
    with empty.begin() as conn:
        conn.execute(
            keys.insert().values(id=uuid4(), key_hash=digest(token), scope="ingest")
        )
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def client(empty: Engine, admin: dict[str, str]) -> Iterator[TestClient]:
    with TestClient(create_app(empty), headers=admin) as client:
        yield client
