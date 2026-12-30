import logging
from collections.abc import Callable
from threading import Lock
from uuid import UUID

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

log = logging.getLogger("exp_platform.requests")
log.setLevel(logging.INFO)
if not log.hasHandlers():
    log.addHandler(logging.StreamHandler())
registry = CollectorRegistry()
latency = Histogram(
    "experiment_request_seconds",
    "Request time to response headers",
    ["route", "status"],
    registry=registry,
)
events = Counter(
    "experiment_events", "Committed batch outcomes", ["outcome"], registry=registry
)
retries = Counter(
    "experiment_deadlock_retries", "Retried transactions", registry=registry
)
shed = Counter(
    "experiment_shed_batches",
    "Batches refused before they could use a worker",
    ["reason"],
    registry=registry,
)
pool = Gauge("experiment_pool_used", "Connections checked out", registry=registry)
age = Gauge(
    "experiment_cache_age_seconds", "Oldest active configuration", registry=registry
)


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
