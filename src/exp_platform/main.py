import json
from collections.abc import Callable
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import Engine
from sqlalchemy.pool import QueuePool
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from exp_platform import operations as ops
from exp_platform.api.admission import BATCHES, Admission
from exp_platform.api.dependencies import DB, Admin
from exp_platform.api.errors import configure_errors, problems, response
from exp_platform.api.routes import assignments, events, experiments
from exp_platform.config import database

MAX_BODY = 1 << 20


class Boundary:
    """Reject oversized writes before FastAPI can buffer the full body."""

    def __init__(self, app: ASGIApp, clock: Callable[[], float]) -> None:
        self.app = app
        self.admission = Admission(clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = monotonic()
        request = Request(scope, receive)
        request.state.request_id = uuid4().hex
        batch = request.url.path in BATCHES

        async def tagged(message: Message) -> None:
            if message["type"] == "http.response.start":
                # A shed batch never reaches the router that sets scope["route"].
                known = request.url.path if batch else "unmatched"
                route = getattr(scope.get("route"), "path", known)
                elapsed = monotonic() - started
                status = message["status"]
                if batch and status in (401, 403):
                    self.admission.forget(request)
                ops.latency.labels(route, f"{status // 100}xx").observe(elapsed)
                ops.log.info(
                    json.dumps(
                        dict(
                            request_id=request.state.request_id,
                            route=route,
                            status=status,
                            duration=elapsed,
                            sqlstate=getattr(request.state, "sqlstate", None),
                        )
                    )
                )
                MutableHeaders(scope=message)["X-Request-ID"] = request.state.request_id
            await send(message)

        if request.method not in {"POST", "PATCH"}:
            await self.app(scope, receive, tagged)
            return
        data = bytearray()
        try:
            async for chunk in request.stream():
                if len(data) + len(chunk) > MAX_BODY:
                    await response(request, 413, "body-too-large")(
                        scope, receive, tagged
                    )
                    return
                data.extend(chunk)
        except ClientDisconnect:
            return
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            await response(request, 400, "invalid-encoding")(scope, receive, tagged)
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

        if not batch:
            await self.app(scope, replay, tagged)
            return
        refusal = await self.admission.refuse(request)
        if refusal is not None:
            await refusal(scope, receive, tagged)
            return
        try:
            await self.app(scope, replay, tagged)
        finally:
            self.admission.batches.release()


def create_app(
    engine: Engine | None = None, clock: Callable[[], float] = monotonic
) -> FastAPI:
    app = FastAPI(title="Experiment platform", redoc_url=None)
    app.state.engine = engine if engine is not None else database()
    app.state.limits = ops.Limits(clock)
    app.state.cache = assignments.ConfigCache(clock)
    configure_errors(app)

    app.add_middleware(Boundary, clock=clock)
    app.include_router(experiments.router, responses=problems(429))
    app.include_router(assignments.router, responses=problems(429))
    app.include_router(events.router, responses=problems(429))

    @app.get("/healthz", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/readyz", include_in_schema=False)
    def ready(db: DB) -> dict[str, str]:
        with db.connect() as conn:
            conn.exec_driver_sql("SET LOCAL statement_timeout=500")
            conn.exec_driver_sql("SELECT 1")
        return {"status": "ready"}

    @app.get("/metrics", include_in_schema=False)
    def metrics(db: DB, actor: Admin) -> Response:
        assert isinstance(db.pool, QueuePool)
        ops.pool.set(db.pool.checkedout())
        ops.age.set(app.state.cache.age())
        return Response(
            generate_latest(ops.registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    return app
