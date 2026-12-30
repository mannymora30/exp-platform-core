from collections.abc import Callable
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from sqlalchemy import Engine
from starlette.middleware.base import RequestResponseEndpoint

from exp_platform.api.errors import configure_errors, response
from exp_platform.api.routes import assignments, experiments
from exp_platform.config import database


def create_app(
    engine: Engine | None = None, clock: Callable[[], float] = monotonic
) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine if engine is not None else database()
    app.state.cache = assignments.ConfigCache(clock)
    configure_errors(app)

    @app.middleware("http")
    async def boundary(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request.state.request_id = uuid4().hex
        if request.method in {"POST", "PATCH"}:
            try:
                (await request.body()).decode("utf-8")
            except UnicodeDecodeError:
                return response(request, 400, "invalid-encoding")
        result = await call_next(request)
        result.headers["X-Request-ID"] = request.state.request_id
        return result

    app.include_router(experiments.router)
    app.include_router(assignments.router)
    return app
