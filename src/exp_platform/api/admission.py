"""Decide whether a batch may enter before it can occupy a worker thread."""

import asyncio
from collections.abc import Callable
from threading import BoundedSemaphore

from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

from exp_platform import operations as ops
from exp_platform.api.dependencies import bearer_token
from exp_platform.api.errors import database_error, response
from exp_platform.db.keys import authenticate, digest

BATCHES = frozenset({"/v1/exposures:batch", "/v1/conversions:batch"})
# A waiting batch holds its body (1 MiB at most) and a socket, but no thread.
MAX_WAITING = 32
MAX_WAIT_SECONDS = 0.25


class Admission:
    """Two queues, so traffic without a proven key cannot crowd out real clients.

    A key seen to be valid in the last minute goes straight to the batch slots.
    Any other key first needs one of the lookup slots. This only picks a queue:
    the route still checks every key in PostgreSQL, so revocation is immediate.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self.batches = asyncio.BoundedSemaphore(2)
        self._waiting = 0
        self.lookups = BoundedSemaphore(2)
        self._proven: dict[bytes, float] = {}

    @staticmethod
    def _shed(request: Request, reason: str) -> Response:
        ops.shed.labels(reason).inc()
        return response(request, 503, "ingest-busy")

    def proven(self, request: Request) -> bool:
        token = bearer_token(request.headers.getlist("authorization"))
        return token is not None and self._fresh(digest(token))

    def _fresh(self, proof: bytes) -> bool:
        return self._proven.get(proof, 0) > self.clock()

    async def refuse(self, request: Request) -> Response | None:
        """Return a refusal, or None after taking a batch slot."""
        token = bearer_token(request.headers.getlist("authorization"))
        if token is None:
            return response(request, 401, "unauthorized")
        proof = digest(token)
        if not self._fresh(proof):
            self._proven.pop(proof, None)
            if not self.lookups.acquire(blocking=False):
                return self._shed(request, "lookup_slots")
            try:
                found = await run_in_threadpool(
                    authenticate, request.app.state.engine, token
                )
            except SQLAlchemyError as exc:
                return database_error(request, exc)
            finally:
                self.lookups.release()
            if found is None:
                return response(request, 401, "unauthorized")
            if found[1] != "ingest":
                return response(request, 403, "wrong-scope")
            self._proven[proof] = self.clock() + 60
        if self._waiting >= MAX_WAITING:
            return self._shed(request, "batch_slots")
        self._waiting += 1
        try:
            async with asyncio.timeout(MAX_WAIT_SECONDS):
                await self.batches.acquire()
        except TimeoutError:
            return self._shed(request, "batch_slots")
        finally:
            self._waiting -= 1
        return None

    def forget(self, request: Request) -> None:
        """A key the route refused must prove itself again."""
        token = bearer_token(request.headers.getlist("authorization"))
        if token is not None:
            self._proven.pop(digest(token), None)
