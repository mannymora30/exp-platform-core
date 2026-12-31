"""Run one transaction, and repeat it only when repeating is known to be safe."""

import logging
from collections.abc import Callable
from random import random
from time import sleep
from typing import TypeVar

from psycopg.errors import DeadlockDetected
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DBAPIError

from exp_platform import operations as ops

T = TypeVar("T")
ATTEMPTS = 3


def run(engine: Engine, operation: str, work: Callable[[Connection], T]) -> T:
    """Retry deadlocks only. PostgreSQL has already rolled the loser back.

    A lost connection is different: the commit may have succeeded. That outcome
    goes to the caller as 503, who can safely repeat a batch by its event IDs.
    Constraint and data errors would fail again, so they are never retried.
    """
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with engine.begin() as conn:
                return work(conn)
        except DBAPIError as exc:
            if not isinstance(exc.orig, DeadlockDetected):
                raise
            if attempt == ATTEMPTS:
                ops.exhausted.labels(operation).inc()
                raise
            ops.retries.inc()
            ops.emit(
                logging.WARNING, "deadlock_retry", operation=operation, attempt=attempt
            )
            sleep(random() * 0.01 * 2**attempt)
    raise AssertionError("unreachable retry limit")
