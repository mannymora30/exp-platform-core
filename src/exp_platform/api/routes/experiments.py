from base64 import b64decode, urlsafe_b64encode
from binascii import Error
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from exp_platform.api.dependencies import DB, Admin
from exp_platform.api.errors import Problem, problems
from exp_platform.api.schemas import (
    Draft,
    Key,
    Layer,
    Page,
    Patch,
    Snapshot,
    Summary,
    Version,
)
from exp_platform.db import repositories as repo
from exp_platform.db.tables import layers
from exp_platform.domain.lifecycle import Command

router = APIRouter(prefix="/v1", responses=problems(401, 403, 422, 500, 503))
writes = problems(400, 409, 413)


def _cursor(value: str | None) -> int:
    if value is None:
        return 0
    try:
        packed = b64decode(value, altchars=b"-_", validate=True)
    except (Error, ValueError) as exc:
        raise Problem(422, "invalid-cursor") from exc
    if len(packed) != 8 or urlsafe_b64encode(packed).decode() != value:
        raise Problem(422, "invalid-cursor")
    id_ = int.from_bytes(packed, "big")
    if id_ > 2**63 - 1:
        raise Problem(422, "invalid-cursor")
    return id_


@router.post("/layers", status_code=201, responses=writes)
def create_layer(body: Layer, db: DB, actor: Admin) -> Layer:
    with db.begin() as conn:
        conn.execute(layers.insert().values(layer_key=body.key, salt=body.salt))
    return body


@router.post("/experiments", status_code=201, responses={**writes, **problems(404)})
def create(body: Draft, db: DB, actor: Admin, response: Response) -> Summary:
    result = repo.create(db, body.key, body.model_dump(exclude={"key"}), actor)
    response.headers["Location"] = f"/v1/experiments/{body.key}"
    return Summary.model_validate(result.summary())


@router.get("/experiments")
def listing(
    db: DB,
    actor: Admin,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=12)] = None,
) -> Page:
    with db.connect() as conn:
        rows = repo.page(conn, _cursor(cursor), limit)
    items = [
        {"key": r.experiment_key, "state": r.state, "version": r.version}
        for r in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = urlsafe_b64encode(rows[limit - 1].id.to_bytes(8, "big")).decode()
    return Page.model_validate({"items": items, "next_cursor": next_cursor})


@router.get("/experiments/{key}", responses=problems(404))
def get(key: Key, db: DB, actor: Admin) -> Snapshot:
    with db.connect() as conn:
        return Snapshot.model_validate(repo.read(conn, key).snapshot())


@router.patch("/experiments/{key}", responses={**writes, **problems(404)})
def patch(key: Key, body: Patch, db: DB, actor: Admin, request: Request) -> Summary:
    fields = body.model_dump(exclude={"version"}, exclude_unset=True)
    result = repo.change(db, key, body.version, actor, fields)
    request.app.state.cache.invalidate(key)
    return Summary.model_validate(result.summary())


@router.post("/experiments/{key}/{command}", responses={**writes, **problems(404)})
def change(
    key: Key, command: Command, body: Version, db: DB, actor: Admin, request: Request
) -> Summary:
    result = repo.change(db, key, body.version, actor, command)
    request.app.state.cache.invalidate(key)
    return Summary.model_validate(result.summary())
