"""Application variants that exist only to measure a rejected design."""

from time import monotonic
from unittest.mock import patch

from fastapi import FastAPI, Request
from sqlalchemy import Engine

from exp_platform.api.routes import assignments
from exp_platform.db.repositories import Record
from exp_platform.main import create_app


def remembered() -> FastAPI:
    """Assign from memory for five seconds. Pauses and revocations wait that long."""
    memory: dict[tuple[str, ...], tuple[float, list[Record]]] = {}
    load = assignments.current

    def current(
        request: Request, db: Engine, token: str, wanted: list[str]
    ) -> list[Record]:
        name = (token, *wanted)
        expires, records = memory.get(name, (0.0, []))
        if expires <= monotonic():
            records = load(request, db, token, wanted)
            memory[name] = (monotonic() + 5, records)
        return records

    patch.object(assignments, "current", current).start()
    return create_app()
