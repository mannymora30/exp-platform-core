from collections.abc import Callable
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request
from sqlalchemy import Engine
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from exp_platform.api.errors import configure_errors, response
from exp_platform.api.routes import assignments, events, experiments
from exp_platform.config import database

MAX_BODY = 1 << 20


class Boundary:
    """Reject oversized writes before FastAPI can buffer the full body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.slots = BoundedSemaphore(2)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        request.state.request_id = uuid4().hex

        async def tagged(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request.state.request_id
            await send(message)

        if request.method not in {"POST", "PATCH"}:
            await self.app(scope, receive, tagged)
            return
        data = bytearray()
        try:
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BODY:
                    await response(request, 413, "body-too-large")(scope, receive, send)
                    return
                data.extend(chunk)
        except ClientDisconnect:
            return
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            await response(request, 400, "invalid-encoding")(scope, receive, send)
            return
        body = bytes(data)
        data.clear()
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        if request.url.path not in {"/v1/exposures:batch", "/v1/conversions:batch"}:
            await self.app(scope, replay, tagged)
            return
        if not self.slots.acquire(blocking=False):
            busy = response(request, 503, "ingest-busy")
            busy.headers["Retry-After"] = "1"
            await busy(scope, receive, tagged)
            return
        try:
            await self.app(scope, replay, tagged)
        finally:
            self.slots.release()


def create_app(
    engine: Engine | None = None, clock: Callable[[], float] = monotonic
) -> FastAPI:
    app = FastAPI(title="Experiment platform", redoc_url=None)
    app.state.engine = engine if engine is not None else database()
    app.state.cache = assignments.ConfigCache(clock)
    configure_errors(app)

    app.add_middleware(Boundary)
    app.include_router(experiments.router)
    app.include_router(assignments.router)
    app.include_router(events.router)
    return app
