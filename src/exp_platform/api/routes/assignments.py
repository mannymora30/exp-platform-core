from fastapi import APIRouter, Request
from sqlalchemy import Connection

from exp_platform.api.dependencies import DB, Token, permit
from exp_platform.api.errors import problems
from exp_platform.api.schemas import Assignment, AssignmentResult, Decisions
from exp_platform.db.keys import authenticate_with_versions
from exp_platform.db.repositories import Missing, Record, read
from exp_platform.domain.assignment import assign

router = APIRouter(prefix="/v1")


class Configurations:
    """Reuse a configuration only while PostgreSQL says it is current.

    Every change, a pause included, raises the version in the same transaction.
    So a request that starts after a pause was acknowledged reads the new version,
    whichever process it reaches, and can never use the old configuration.
    """

    def __init__(self) -> None:
        self._records: dict[str, Record] = {}

    def load(self, conn: Connection, key: str, version: int) -> Record:
        record = self._records.get(key)
        if record is None or record.version != version:
            record = self._records[key] = read(conn, key)
        return record


@router.post("/assignments", responses=problems(400, 401, 403, 404, 413, 422, 500, 503))
def assignments(body: Assignment, request: Request, db: DB, token: Token) -> Decisions:
    cache: Configurations = request.app.state.configurations
    with db.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        principal, latest = authenticate_with_versions(conn, token, body.experiments)
        permit(request, principal, "ingest")
        if any(key not in latest for key in body.experiments):
            raise Missing
        records = [cache.load(conn, key, latest[key]) for key in body.experiments]
    result = []
    for record in records:
        decision = assign(record.config, body.unit_id)
        result.append(
            AssignmentResult(
                experiment=record.key,
                version=record.version,
                reason=decision.reason,
                variant=decision.variant,
            )
        )
    return Decisions(assignments=result)
