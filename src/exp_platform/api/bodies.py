"""Read request bodies without letting unfinished uploads exhaust memory."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.requests import Request

MAX_BODY = 1 << 20
# Any request may hold this much, so a small one such as a pause always fits.
FREE_BODY = 1 << 16
# Everything beyond that comes out of one budget for the whole process.
MAX_BUFFERED = 16 << 20
MAX_SECONDS = 10


class Refused(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class Bodies:
    def __init__(self) -> None:
        self.buffered = 0

    @asynccontextmanager
    async def read(self, request: Request) -> AsyncIterator[bytes]:
        """Yield the whole body. Its memory counts until the request ends."""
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
                        if self.buffered + extra > MAX_BUFFERED:
                            raise Refused(503, "server-busy")
                        self.buffered += extra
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
            self.buffered -= held
