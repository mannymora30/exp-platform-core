"""Application variants that exist only to measure a rejected design."""

from time import monotonic
from unittest.mock import patch
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import Engine

from exp_platform.api import dependencies
from exp_platform.db import keys
from exp_platform.main import create_app


def cached_keys() -> FastAPI:
    """Cache valid keys for five seconds, so a revoked key keeps working."""
    cache: dict[str, tuple[float, tuple[UUID, str]]] = {}

    def authenticate(engine: Engine, token: str) -> tuple[UUID, str] | None:
        expires, principal = cache.get(token, (0.0, None))
        if principal is not None and expires > monotonic():
            return principal
        found = keys.authenticate(engine, token)
        if found is not None:
            cache[token] = (monotonic() + 5, found)
        return found

    patch.object(dependencies, "authenticate", authenticate).start()
    return create_app()
