"""Validate items independently before binding a single ordered insert."""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field, ValidationError
from sqlalchemy import Connection, Engine, text

from exp_platform.api.dependencies import DB, Ingest
from exp_platform.api.errors import problems
from exp_platform.api.schemas import Currency, Input, Key, Unit
from exp_platform.db.repositories import configurations
from exp_platform.db.transactions import run
from exp_platform.domain.assignment import assign
from exp_platform.operations import events

router = APIRouter(prefix="/v1", responses=problems(400, 401, 403, 413, 422, 500, 503))
Kind = Literal["exposures", "conversions"]


class Envelope(Input):
    items: Annotated[list[Any], Field(min_length=1, max_length=500)]


class Event(Input):
    experiment: Key
    unit_id: Unit
    event_id: str
    occurred_at: str


class Exposure(Event):
    variant: Key


class Conversion(Event):
    amount_minor: Annotated[int, Field(ge=0, le=2**63 - 1)]
    currency: Currency


class Rejection(Input):
    index: int
    reason: str


class Counts(Input):
    accepted: int
    duplicate: int
    rejected: int
    errors: list[Rejection]
    variant_mismatches: int | None = None


def prepare(
    items: list[Any], kind: Kind
) -> tuple[list[dict[str, Any]], list[Rejection]]:
    rows = []
    errors = []
    model = Exposure if kind == "exposures" else Conversion
    for i, item in enumerate(items):
        reason = "invalid_item"
        try:
            if isinstance(item, dict):
                reason = "invalid_text"
                for value in (*item.keys(), *item.values()):
                    if isinstance(value, str):
                        value.encode("utf-8")
                        if "\x00" in value:
                            raise ValueError("NUL")
                reason = "invalid_item"
            event = model.model_validate(item)
            reason = "invalid_id"
            identifier = UUID(event.event_id)
            reason = "invalid_timestamp"
            if not re.fullmatch(
                r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
                event.occurred_at,
            ):
                raise ValueError("expected offset timestamp")
            when = datetime.fromisoformat(event.occurred_at).astimezone(UTC)
            rows.append(
                {
                    **event.model_dump(),
                    "event_id": str(identifier),
                    "occurred_at": when.isoformat(),
                    "idx": i,
                }
            )
            continue
        except ValidationError as exc:
            if any(e["loc"] == ("amount_minor",) for e in exc.errors()):
                reason = "invalid_amount"
        except (ValueError, OverflowError):
            errors.append(Rejection(index=i, reason=reason))
            continue
        errors.append(Rejection(index=i, reason=reason))
    return rows, errors


def statement(kind: Kind) -> str:
    # Only these fixed fragments vary. No request text enters the query.
    if kind == "exposures":
        cutoff = "e.stopped_at"
        checks = """WHEN i.occurred_at < e.started_at - interval '5 minutes'
                         THEN 'before_start'"""
        columns = "observed_variant, expected_variant"
        values = "variant, expected"
        mismatch = "variant_mismatch"
    else:
        cutoff = "e.stopped_at + e.attribution_seconds * interval '1 second'"
        checks = "WHEN i.currency <> e.currency THEN 'wrong_currency'"
        columns = values = "amount_minor, currency"
        mismatch = "false"
    return f"""
    WITH checked AS MATERIALIZED (
      SELECT i.*, e.id AS eid, CASE
        WHEN e.id IS NULL THEN 'unknown_experiment'
        WHEN e.state = 'draft' THEN 'draft'
        WHEN i.occurred_at > statement_timestamp() + interval '5 minutes'
             THEN 'future_timestamp'
        {checks}
        WHEN i.occurred_at > {cutoff} THEN 'after_cutoff'
      END AS reason
      FROM jsonb_to_recordset(CAST(:payload AS jsonb)) AS i(
        idx int,event_id uuid,experiment text,unit_id text,occurred_at timestamptz,
        variant text,expected text,amount_minor bigint,currency text)
      LEFT JOIN experiments e ON e.experiment_key = i.experiment
    ), saved AS (
      INSERT INTO {kind}
        (event_id,experiment_id,unit_id,occurred_at,received_at,{columns})
      SELECT event_id,eid,unit_id,occurred_at,statement_timestamp(),{values}
      FROM checked WHERE reason IS NULL ORDER BY event_id, idx
      ON CONFLICT (event_id) DO NOTHING RETURNING {mismatch} AS mismatch
    )
    SELECT count(*) AS accepted,count(*) FILTER (WHERE mismatch) AS mismatches,
      (SELECT jsonb_agg(jsonb_build_object('index',idx,'reason',reason))
       FROM checked WHERE reason IS NOT NULL) AS errors FROM saved
    """


def conflicts(kind: Kind) -> str:
    """Find IDs already stored for a different event. The stored row is kept."""
    if kind == "exposures":
        ours, theirs = "t.observed_variant", "i.variant"
    else:
        ours, theirs = "t.amount_minor, t.currency", "i.amount_minor, i.currency"
    return f"""
    SELECT i.idx
    FROM jsonb_to_recordset(CAST(:payload AS jsonb)) AS i(
      idx int,event_id uuid,experiment text,unit_id text,occurred_at timestamptz,
      variant text,amount_minor bigint,currency text)
    JOIN {kind} t ON t.event_id = i.event_id
    JOIN experiments e ON e.id = t.experiment_id
    WHERE (e.experiment_key, t.unit_id, t.occurred_at, {ours})
      IS DISTINCT FROM (i.experiment, i.unit_id, i.occurred_at, {theirs})
    """


def store(
    conn: Connection,
    kind: Kind,
    rows: list[dict[str, Any]],
    invalid: list[Rejection],
    size: int,
) -> Counts:
    if kind == "exposures":
        configs = {
            key: replace(cfg, state="running")
            for key, cfg in configurations(
                conn, {r["experiment"] for r in rows}
            ).items()
        }
        expected: dict[tuple[str, str], str | None] = {}
        for row in rows:
            key = row["experiment"], row["unit_id"]
            if key not in expected:
                cfg = configs.get(key[0])
                expected[key] = assign(cfg, key[1]).variant if cfg else None
            row["expected"] = expected[key]
    result = conn.execute(text(statement(kind)), {"payload": json.dumps(rows)}).one()
    errors = invalid + [Rejection(**e) for e in result.errors or []]
    if result.accepted + len(errors) < size:
        # A new statement also sees rows that a concurrent batch just committed.
        refused = {e.index for e in errors}
        found = conn.execute(text(conflicts(kind)), {"payload": json.dumps(rows)})
        errors += [
            Rejection(index=i, reason="event_id_conflict")
            for i in found.scalars()
            if i not in refused
        ]
    errors.sort(key=lambda e: e.index)
    return Counts(
        accepted=result.accepted,
        duplicate=size - len(errors) - result.accepted,
        rejected=len(errors),
        errors=errors,
        variant_mismatches=result.mismatches if kind == "exposures" else None,
    )


def process_batch(db: Engine, body: Envelope, kind: Kind) -> Counts:
    rows, errors = prepare(body.items, kind)
    result = run(
        db, "ingestion", lambda conn: store(conn, kind, rows, errors, len(body.items))
    )
    for name in ("accepted", "duplicate", "rejected", "variant_mismatches"):
        events.labels(kind, name).inc(getattr(result, name) or 0)
    return result


@router.post("/exposures:batch", response_model_exclude_none=True)
def exposures(body: Envelope, db: DB, actor: Ingest) -> Counts:
    return process_batch(db, body, "exposures")


@router.post("/conversions:batch", response_model_exclude_none=True)
def conversions(body: Envelope, db: DB, actor: Ingest) -> Counts:
    return process_batch(db, body, "conversions")
