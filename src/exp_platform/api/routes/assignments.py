from collections.abc import Callable
from threading import Lock

from fastapi import APIRouter, Request
from sqlalchemy import Engine

from exp_platform.api.dependencies import DB, Ingest
from exp_platform.api.errors import problems
from exp_platform.api.schemas import Assignment, AssignmentResult, Decisions
from exp_platform.db.repositories import Record, read
from exp_platform.domain.assignment import assign

router = APIRouter(prefix="/v1")


class ConfigCache:
    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self._lock = Lock()
        self._entries: dict[str, tuple[float, Record]] = {}

    def get(self, db: Engine, key: str) -> Record:
        with self._lock:
            now = self.clock()
            entry = self._entries.get(key)
            if entry is not None and now < entry[0]:
                return entry[1]
        with db.connect() as conn:
            record = read(conn, key)
        with self._lock:
            if now + 5 > self.clock():
                current = self._entries.get(key)
                if current is None or current[1].version <= record.version:
                    self._entries[key] = (now + 5, record)
        return record

    def age(self) -> float:
        with self._lock:
            now = self.clock()
            return max(
                (5 - (end - now) for end, _ in self._entries.values() if end > now),
                default=0.0,
            )

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)


@router.post("/assignments", responses=problems(400, 401, 403, 404, 413, 422, 500, 503))
def assignments(body: Assignment, request: Request, db: DB, actor: Ingest) -> Decisions:
    cache: ConfigCache = request.app.state.cache
    result = []
    for key in body.experiments:
        record = cache.get(db, key)
        decision = assign(record.config, body.unit_id)
        result.append(
            AssignmentResult(
                experiment=key,
                version=record.version,
                reason=decision.reason,
                variant=decision.variant,
            )
        )
    return Decisions(assignments=result)
