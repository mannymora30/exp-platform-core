import logging
from collections.abc import Callable
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from exp_platform import operations as ops
from exp_platform.api.admission import BATCHES, Admission
from exp_platform.api.bodies import Bodies, Refused
from exp_platform.api.dependencies import DB, Token, permit
from exp_platform.api.errors import configure_errors, problems, response
from exp_platform.api.routes import assignments, events, experiments
from exp_platform.config import database
from exp_platform.db.keys import authenticate, digest


class Boundary:
    """Tag, log and measure every request, and refuse excess ones early."""

    def __init__(self, app: ASGIApp, clock: Callable[[], float]) -> None:
        self.app = app
        self.admission = Admission(clock)
        self.bodies = Bodies()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = monotonic()
        request = Request(scope, receive)
        request.state.request_id = uuid4().hex
        # The router matches scope["path"]. request.url is rebuilt from the Host
        # header, so a client could make the two disagree and skip admission.
        batch = scope["path"] in BATCHES

        async def tagged(message: Message) -> None:
            if message["type"] == "http.response.start":
                # A shed batch never reaches the router that sets scope["route"].
                known = scope["path"] if batch else "unmatched"
                route = getattr(scope.get("route"), "path", known)
                elapsed = monotonic() - started
                status = message["status"]
                if batch and status in (401, 403):
                    self.admission.forget(request)
                ops.latency.labels(route, f"{status // 100}xx").observe(elapsed)
                ops.emit(
                    logging.ERROR if status >= 500 else logging.INFO,
                    "request",
                    request_id=request.state.request_id,
                    route=route,
                    status=status,
                    duration=elapsed,
                    error=getattr(request.state, "error", None),
                    sqlstate=getattr(request.state, "sqlstate", None),
                )
                MutableHeaders(scope=message)["X-Request-ID"] = request.state.request_id
            await send(message)

        if request.method not in {"POST", "PATCH"}:
            await self.app(scope, receive, tagged)
            return
        try:
            proven = self.admission.proven(request)
            async with self.bodies.read(request, proven) as body:
                await self._enter(request, body, batch, tagged)
        except Refused as refusal:
            if refusal.status == 503:
                ops.shed.labels("body_memory").inc()
            await response(request, refusal.status, refusal.code)(
                scope, receive, tagged
            )
        except ClientDisconnect:
            return

    async def _enter(
        self, request: Request, body: bytes, batch: bool, send: Send
    ) -> None:
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await request.receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        if not batch:
            await self.app(request.scope, replay, send)
            return
        refusal = await self.admission.refuse(request)
        if refusal is not None:
            await refusal(request.scope, request.receive, send)
            return
        try:
            await self.app(request.scope, replay, send)
        finally:
            self.admission.batches.release()


def create_app(
    engine: Engine | None = None, clock: Callable[[], float] = monotonic
) -> FastAPI:
    app = FastAPI(title="Experiment platform", redoc_url=None)
    app.state.engine = engine if engine is not None else database()
    app.state.limits = ops.Limits(clock)
    app.state.configurations = assignments.Configurations()
    app.state.reports = experiments.report_slots()
    app.state.scraper = None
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
    def metrics(request: Request, db: DB, token: Token) -> Response:
        # A database outage is when metrics matter most, and no key can be checked
        # then. The last scraper's key still works: nobody can have revoked it in
        # a database that is down.
        proof = digest(token)
        try:
            principal = authenticate(db, token)
        except SQLAlchemyError:
            if proof != app.state.scraper:
                raise
        else:
            if proof == app.state.scraper:
                app.state.scraper = None
            permit(request, principal, "admin")
            app.state.scraper = proof
        assert isinstance(db.pool, QueuePool)
        ops.pool.set(db.pool.checkedout())
        return Response(
            generate_latest(ops.registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    return app
