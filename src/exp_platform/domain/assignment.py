"""Deterministic assignment for one unit and one immutable configuration."""

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

BASIS_POINTS = 10_000
State = Literal["draft", "running", "paused", "stopped"]
Reason = Literal["assigned", "not_running", "not_in_layer_range", "not_in_traffic"]


def _text(value: str, limit: int) -> bytes:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("expected nonempty text without NUL")
    encoded = value.encode("utf-8")
    if len(encoded) > limit:
        raise ValueError(f"text exceeds {limit} UTF-8 bytes")
    return encoded


def _bounded(value: int, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"expected an integer in [{low}, {high}]")


@dataclass(frozen=True, slots=True)
class Variant:
    key: str
    weight_bps: int

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", self.key):
            raise ValueError("invalid variant key")
        _bounded(self.weight_bps, 1, BASIS_POINTS)


@dataclass(frozen=True, slots=True)
class Experiment:
    layer_salt: str
    experiment_salt: str
    start: int
    end_exclusive: int
    traffic_bps: int
    variants: tuple[Variant, ...]
    state: State = "running"

    def __post_init__(self) -> None:
        _text(self.layer_salt, 128)
        _text(self.experiment_salt, 128)
        _bounded(self.start, 0, BASIS_POINTS - 1)
        _bounded(self.end_exclusive, self.start + 1, BASIS_POINTS)
        _bounded(self.traffic_bps, 0, BASIS_POINTS)
        if self.state not in ("draft", "running", "paused", "stopped"):
            raise ValueError("invalid experiment state")
        if not isinstance(self.variants, tuple) or len(self.variants) < 2:
            raise ValueError("expected a tuple of at least two variants")
        if len({v.key for v in self.variants}) != len(self.variants):
            raise ValueError("duplicate variant key")
        if sum(v.weight_bps for v in self.variants) != BASIS_POINTS:
            raise ValueError("weights must total 10000 basis points")


@dataclass(frozen=True, slots=True)
class Buckets:
    layer: int
    traffic: int
    variant: int

    def __post_init__(self) -> None:
        for value in (self.layer, self.traffic, self.variant):
            _bounded(value, 0, BASIS_POINTS - 1)


@dataclass(frozen=True, slots=True)
class Decision:
    reason: Reason
    variant: str | None = None


def _bucket(purpose: bytes, salt: bytes, unit: bytes) -> int:
    digest = hashlib.sha256()
    for part in (purpose, salt, unit):
        digest.update(len(part).to_bytes(4, "big"))
        digest.update(part)
    return int.from_bytes(digest.digest()[:8], "big") % BASIS_POINTS


def buckets(experiment: Experiment, unit_id: str) -> Buckets:
    unit = _text(unit_id, 256)
    layer = experiment.layer_salt.encode("utf-8")
    salt = experiment.experiment_salt.encode("utf-8")
    return Buckets(
        layer=_bucket(b"layer", layer, unit),
        traffic=_bucket(b"traffic", salt, unit),
        variant=_bucket(b"variant", salt, unit),
    )


def decide(experiment: Experiment, values: Buckets) -> Decision:
    """Separate policy from hashing so every boundary is directly testable."""
    if experiment.state != "running":
        return Decision("not_running")
    if not experiment.start <= values.layer < experiment.end_exclusive:
        return Decision("not_in_layer_range")
    if values.traffic >= experiment.traffic_bps:
        return Decision("not_in_traffic")

    upper = 0
    for variant in experiment.variants:
        upper += variant.weight_bps
        if values.variant < upper:
            return Decision("assigned", variant.key)
    raise AssertionError("validated weights must cover every bucket")


def assign(experiment: Experiment, unit_id: str) -> Decision:
    return decide(experiment, buckets(experiment, unit_id))
