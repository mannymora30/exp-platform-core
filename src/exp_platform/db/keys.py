from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Engine, column, select, table

Scope = Literal["ingest", "admin"]
keys = table(
    "api_keys", column("id"), column("key_hash"), column("scope"), column("revoked_at")
)


class AlreadyBootstrapped(Exception):
    """An admin key, including a revoked one, has already been issued."""


def digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def authenticate(engine: Engine, token: str) -> tuple[UUID, str] | None:
    if not token.isascii() or len(token) > 256:
        return None
    query = select(keys.c.id, keys.c.scope).where(
        keys.c.key_hash == digest(token), keys.c.revoked_at.is_(None)
    )
    with engine.connect() as conn:
        row = conn.execute(query).one_or_none()
        return None if row is None else (row.id, row.scope)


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
