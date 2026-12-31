from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, column, func, select, table

from exp_platform.db.tables import experiments

Scope = Literal["ingest", "admin"]
Principal = tuple[UUID, str]
keys = table(
    "api_keys",
    column("id"),
    column("key_hash"),
    column("scope"),
    column("created_at"),
    column("revoked_at"),
)


class AlreadyBootstrapped(Exception):
    """An admin key, including a revoked one, has already been issued."""


def digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def authenticate(engine: Engine, token: str) -> Principal | None:
    if not token.isascii() or len(token) > 256:
        return None
    query = select(keys.c.id, keys.c.scope).where(
        keys.c.key_hash == digest(token), keys.c.revoked_at.is_(None)
    )
    # A single statement needs no BEGIN and ROLLBACK, which are round trips.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        row = conn.execute(query).one_or_none()
        return None if row is None else (row.id, row.scope)


def authenticate_with_versions(
    conn: Connection, token: str, wanted: list[str]
) -> tuple[Principal | None, dict[str, int]]:
    """Check a key and read configuration versions in one statement.

    Assignment is the busiest request. Both answers have to come from PostgreSQL
    every time, and this way they cost one round trip and one connection.
    """
    named = experiments.c.experiment_key.in_(wanted)
    query = (
        select(
            keys.c.id, keys.c.scope, experiments.c.experiment_key, experiments.c.version
        )
        .select_from(keys.outerjoin(experiments, named))
        .where(keys.c.key_hash == digest(token), keys.c.revoked_at.is_(None))
    )
    rows = conn.execute(query).all()
    principal = (rows[0].id, rows[0].scope) if rows else None
    return principal, {
        row.experiment_key: row.version for row in rows if row.experiment_key
    }


def bootstrap(engine: Engine) -> str:
    with engine.begin() as conn:
        # Serialize the absence check and insert even when the table is empty.
        conn.exec_driver_sql("LOCK TABLE api_keys IN SHARE ROW EXCLUSIVE MODE")
        if conn.scalar(select(keys.c.id).where(keys.c.scope == "admin").limit(1)):
            raise AlreadyBootstrapped
        token = token_urlsafe(32)
        conn.execute(
            keys.insert().values(id=uuid4(), key_hash=digest(token), scope="admin")
        )
    return token


def issue(engine: Engine, scope: Scope) -> tuple[UUID, str]:
    id_, token = uuid4(), token_urlsafe(32)
    with engine.begin() as conn:
        conn.execute(keys.insert().values(id=id_, key_hash=digest(token), scope=scope))
    return id_, token


def inventory(engine: Engine) -> list[dict[str, str | None]]:
    query = select(
        keys.c.id, keys.c.scope, keys.c.created_at, keys.c.revoked_at
    ).order_by(keys.c.created_at, keys.c.id)
    with engine.connect() as conn:
        return [
            {
                "id": str(row.id),
                "scope": row.scope,
                "created_at": row.created_at.isoformat(),
                "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
            }
            for row in conn.execute(query)
        ]


def revoke(engine: Engine, id_: UUID) -> bool:
    with engine.begin() as conn:
        statement = (
            keys.update()
            .where(keys.c.id == id_, keys.c.revoked_at.is_(None))
            .values(revoked_at=func.clock_timestamp())
            .returning(keys.c.id)
        )
        return conn.scalar(statement) is not None
