from base64 import b64decode, urlsafe_b64encode
from binascii import Error
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from psycopg.errors import QueryCanceled
from sqlalchemy.exc import DBAPIError

from exp_platform import operations as ops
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
from exp_platform.db.results import report_data
from exp_platform.db.tables import layers
from exp_platform.domain.lifecycle import Command
from exp_platform.domain.planning import Plan, sample_size
from exp_platform.domain.statistics import Check, Metric, metric, srm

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


@router.get("/sample-size")
def plan(
    actor: Admin,
    baseline_rate: Annotated[float, Query(gt=0, lt=1)],
    relative_lift: Annotated[float, Query(gt=-1, le=10)],
    variants: Annotated[int, Query(ge=2, le=20)] = 2,
) -> Plan:
    try:
        return sample_size(baseline_rate, relative_lift, variants)
    except ValueError as exc:
        raise Problem(422, "invalid-plan") from exc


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
def patch(key: Key, body: Patch, db: DB, actor: Admin) -> Summary:
    fields = body.model_dump(exclude={"version"}, exclude_unset=True)
    result = repo.change(db, key, body.version, actor, fields)
    return Summary.model_validate(result.summary())


@router.post("/experiments/{key}/{command}", responses={**writes, **problems(404)})
def change(key: Key, command: Command, body: Version, db: DB, actor: Admin) -> Summary:
    result = repo.change(db, key, body.version, actor, command)
    return Summary.model_validate(result.summary())


def report_slots() -> BoundedSemaphore:
    """A report can hold a connection for ten seconds. Two may do so at once.

    Without a limit, a few dozen reports take all 15 connections and assignment
    fails for everyone.
    """
    return BoundedSemaphore(2)


@dataclass
class Results:
    experiment: str
    version: int
    as_of: datetime
    preliminary: bool
    trustworthy: bool
    planned_sample_size: int
    exposed_units: int
    eligible_units: int
    excluded_multi_variant: int
    excluded_unknown: int
    variant_mismatches: int
    open_windows: int
    buyers_without_exposure: int
    currency: str
    warnings: list[str]
    srm: Check
    metrics: list[Metric]


@router.get("/experiments/{key}/results", responses=problems(404))
def results(key: Key, db: DB, actor: Admin, request: Request) -> Results:
    slots: BoundedSemaphore = request.app.state.reports
    if not slots.acquire(blocking=False):
        ops.shed.labels("report_slots").inc()
        raise Problem(503, "report-busy")
    try:
        with (
            db.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
            conn.begin(),
        ):
            now = conn.exec_driver_sql("SELECT transaction_timestamp()").scalar_one()
            record = repo.read(conn, key)
            data, events, unseen = report_data(conn, key, now)
    except DBAPIError as exc:
        # The database is healthy. This report exceeds its time budget, and
        # "storage-unavailable" would invite clients to retry in a loop.
        if isinstance(exc.orig, QueryCanceled):
            request.state.sqlstate = exc.orig.sqlstate
            raise Problem(503, "report-timeout") from exc
        raise
    finally:
        slots.release()
    counts = [arm[0] for arm in data["arms"].values()]
    check = srm(counts, [v.weight_bps for v in record.config.variants])
    eligible = sum(counts)
    early = eligible < record.planned_sample_size
    metrics = [metric(name, data["arms"]) for name in record.metrics]
    warnings = []
    if check.status == "mismatch":
        warnings.append("sample_ratio_mismatch")
    if data["unknown"]:
        warnings.append("unknown_variant")
    if (data["multi"] + data["unknown"]) * 100 > data["exposed"]:
        warnings.append("high_exclusion_rate")
    if data["mismatches"]:
        warnings.append("variant_mismatch")
    if data["mismatches"] * 100 > events:
        warnings.append("high_mismatch_rate")
    if "revenue_per_user" in record.metrics and any(
        arm[1] < 1000 for arm in data["arms"].values()
    ):
        warnings.append("few_buyers_revenue_interval")
    if unseen * 100 > unseen + sum(arm[1] for arm in data["arms"].values()):
        warnings.append("buyers_without_exposure")
    if data["open"]:
        warnings.append("open_windows")
    if early:
        warnings.append("sample_size_not_reached")
    if check.status == "insufficient_data" or any(
        c.status != "ok" for m in metrics for c in m.comparisons
    ):
        warnings.append("insufficient_data")
    return Results(
        key,
        record.version,
        now.astimezone(UTC),
        early,
        not {
            "sample_ratio_mismatch",
            "high_exclusion_rate",
            "high_mismatch_rate",
        }.intersection(warnings),
        record.planned_sample_size,
        data["exposed"],
        eligible,
        data["multi"],
        data["unknown"],
        data["mismatches"],
        data["open"],
        unseen,
        record.currency,
        warnings,
        check,
        metrics,
    )
