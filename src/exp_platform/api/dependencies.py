from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine

from exp_platform.api.errors import Problem
from exp_platform.db.keys import Scope, authenticate


def engine(request: Request) -> Engine:
    value: Engine = request.app.state.engine
    return value


DB = Annotated[Engine, Depends(engine)]


bearer = HTTPBearer(auto_error=False)


def bearer_token(headers: list[str]) -> str | None:
    """Accept exactly one well-formed Authorization header."""
    if len(headers) != 1:
        return None
    scheme, _, token = headers[0].partition(" ")
    if scheme.lower() != "bearer" or not token or not token.isascii():
        return None
    return token


def require(scope: Scope) -> Callable[..., UUID]:
    def check(
        request: Request,
        db: DB,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
    ) -> UUID:
        token = bearer_token(request.headers.getlist("authorization"))
        if credentials is None or token is None:
            raise Problem(401, "unauthorized")
        principal = authenticate(db, token)
        if principal is None:
            raise Problem(401, "unauthorized")
        if principal[1] != scope:
            raise Problem(403, "wrong-scope")
        if not request.app.state.limits.allow(principal[0]):
            raise Problem(429, "rate-limited")
        return principal[0]

    return check


Admin = Annotated[UUID, Depends(require("admin"))]
Ingest = Annotated[UUID, Depends(require("ingest"))]
