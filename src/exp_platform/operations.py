import json
import logging
import os
import socket
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Lock
from uuid import UUID

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    ProcessCollector,
)

log = logging.getLogger("exp_platform.log")
log.setLevel(logging.INFO)
if not log.hasHandlers():
    log.addHandler(logging.StreamHandler())
INSTANCE = os.getenv("EXP_INSTANCE") or socket.gethostname()


def emit(level: int, event: str, **fields: object) -> None:
    """Write one JSON line that says which process it came from."""
    log.log(
        level,
        json.dumps(
            {
                "time": datetime.now(UTC).isoformat(),
                "level": logging.getLevelName(level),
                "service": "exp-platform",
                "instance": INSTANCE,
                "pid": os.getpid(),
                "event": event,
                **fields,
            }
        ),
    )


registry = CollectorRegistry()
# Resident memory, CPU time and open files of this process.
ProcessCollector(registry=registry)
latency = Histogram(
    "experiment_request_seconds",
    "Request time to response headers",
    ["route", "status"],
    registry=registry,
)
events = Counter(
    "experiment_events",
    "Committed batch outcomes",
    ["kind", "outcome"],
    registry=registry,
)
retries = Counter(
    "experiment_deadlock_retries", "Retried transactions", registry=registry
)
exhausted = Counter(
    "experiment_retries_exhausted",
    "Transactions that deadlocked on every attempt",
    ["operation"],
    registry=registry,
)
# An alert compares values. It cannot see a counter whose first value is 1.
for name in ("ingestion", "lifecycle"):
    exhausted.labels(name)
shed = Counter(
    "experiment_shed_requests",
    "Requests refused to protect the rest, by the limit they hit",
    ["reason"],
    registry=registry,
)
pool = Gauge("experiment_pool_used", "Connections checked out", registry=registry)


class Limits:
    def __init__(
        self, clock: Callable[[], float], capacity: int = 1000, rate: int = 500
    ) -> None:
        self.clock = clock
        self.capacity = capacity
        self.rate = rate
        self.lock = Lock()
        self.buckets: dict[UUID, tuple[float, float]] = {}

    def allow(self, key: UUID) -> bool:
        with self.lock:
            now = self.clock()
            available, last = self.buckets.get(key, (self.capacity, now))
            available = min(self.capacity, available + (now - last) * self.rate)
            if available < 1:
                return False
            self.buckets[key] = (available - 1, now)
            return True
