"""Read request bodies without letting unfinished uploads exhaust memory."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.requests import Request

MAX_BODY = 1 << 20
# Any request may hold this much, so a small one such as a pause always fits.
FREE_BODY = 1 << 16
# Everything beyond that comes out of a budget for the whole process. Callers
# whose key is not yet proven have a small one of their own, or anyone could use
# up the memory that real batches need.
PROVEN = 16 << 20
UNPROVEN = 4 << 20
MAX_SECONDS = 10


class Refused(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class Bodies:
    def __init__(self) -> None:
        self.buffered = {True: 0, False: 0}

    @asynccontextmanager
    async def read(self, request: Request, proven: bool) -> AsyncIterator[bytes]:
        """Yield the whole body. Its memory counts until the request ends."""
        limit = PROVEN if proven else UNPROVEN
        data = bytearray()
        held = 0
        try:
            try:
                async with asyncio.timeout(MAX_SECONDS):
                    async for chunk in request.stream():
                        size = len(data) + len(chunk)
                        if size > MAX_BODY:
                            raise Refused(413, "body-too-large")
                        extra = max(0, size - FREE_BODY) - held
                        if self.buffered[proven] + extra > limit:
                            raise Refused(503, "server-busy")
                        self.buffered[proven] += extra
                        held += extra
                        data.extend(chunk)
            except TimeoutError as exc:
                raise Refused(408, "body-timeout") from exc
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise Refused(400, "invalid-encoding") from exc
            yield bytes(data)
        finally:
            self.buffered[proven] -= held
