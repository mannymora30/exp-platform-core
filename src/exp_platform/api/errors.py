import logging
from http import HTTPStatus
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from psycopg import Error, OperationalError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from exp_platform.api.schemas import ProblemDetails
from exp_platform.operations import emit


def problems(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {
        code: {
            "description": HTTPStatus(code).phrase,
            "content": {
                "application/problem+json": {
                    "schema": ProblemDetails.model_json_schema()
                }
            },
        }
        for code in statuses
    }


class Problem(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def response(
    request: Request, status: int, code: str, version: int | None = None
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or uuid4().hex
    request.state.error = code
    body: dict[str, object] = {
        "type": f"urn:exp-platform:{code}",
        "status": status,
        "title": HTTPStatus(status).phrase,
        "request_id": request_id,
    }
    if version is not None:
        body["current_version"] = version
    headers = {"X-Request-ID": request_id}
    if status == 429 or code.endswith("-busy"):
        headers["Retry-After"] = "1"
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        body, status_code=status, media_type="application/problem+json", headers=headers
    )


def database_error(request: Request, exc: SQLAlchemyError) -> Response:
    state = None
    unavailable = isinstance(exc, PoolTimeout)
    if isinstance(exc, DBAPIError) and isinstance(exc.orig, Error):
        state, name = exc.orig.sqlstate, exc.orig.diag.constraint_name
        request.state.sqlstate = state
        if (state, name) == ("23P01", "no_active_layer_overlap"):
            return response(request, 409, "layer-overlap")
        if state == "23505" and name in {
            "layers_key_unique",
            "experiments_key_unique",
            "layers_salt_unique",
            "experiments_salt_unique",
        }:
            return response(request, 409, "duplicate-key")
        if state == "23514" and name in {"experiment_lifecycle", "draft_configuration"}:
            return response(request, 409, "invalid-transition")
        if state:
            unavailable = state.startswith(("08", "53")) or state in {
                "57P01",
                "57P02",
                "57P03",
                "40P01",
                "55P03",
                "57014",
            }
        else:
            unavailable = exc.connection_invalidated or isinstance(
                exc.orig, OperationalError
            )
    emit(
        logging.ERROR,
        "database_error",
        request_id=request.state.request_id,
        sqlstate=state,
        error=type(exc.orig if isinstance(exc, DBAPIError) else exc).__name__,
    )
    if unavailable:
        return response(request, 503, "storage-unavailable")
    return response(request, 500, "internal-error")


def configure_errors(app: FastAPI) -> None:
    from exp_platform.db.repositories import Missing
    from exp_platform.domain.lifecycle import Conflict

    @app.exception_handler(Problem)
    async def problem(request: Request, exc: Problem) -> Response:
        return response(request, exc.status, exc.code)

    @app.exception_handler(Missing)
    async def missing(request: Request, exc: Missing) -> Response:
        return response(request, 404, "not-found")

    @app.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict) -> Response:
        return response(request, 409, exc.reason, exc.current_version)

    @app.exception_handler(SQLAlchemyError)
    async def storage(request: Request, exc: SQLAlchemyError) -> Response:
        return database_error(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError) -> Response:
        if any(err["type"] == "json_invalid" for err in exc.errors()):
            return response(request, 400, "invalid-json")
        return response(request, 422, "invalid-request")

    @app.exception_handler(HTTPException)
    async def http(request: Request, exc: HTTPException) -> Response:
        return response(request, exc.status_code, "http-error")

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> Response:
        return response(request, 500, "internal-error")
