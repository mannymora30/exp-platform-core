import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url


def database() -> Engine:
    url = make_url(os.environ["EXP_DATABASE_URL"])
    if url.drivername != "postgresql+psycopg":
        raise ValueError("PostgreSQL with psycopg 3 is required")
    return create_engine(
        url,
        hide_parameters=True,
        pool_pre_ping=True,
        pool_timeout=1,
        connect_args={
            "connect_timeout": 2,
            "options": "-c lock_timeout=3000 -c statement_timeout=10000",
        },
    )
