import re
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


def slug(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value):
        raise ValueError("invalid slug")
    return value


def text(value: str, maximum: int) -> str:
    if not value or "\x00" in value or len(value.encode("utf-8")) > maximum:
        raise ValueError("invalid text")
    return value


Key = Annotated[
    str,
    Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]{0,63}$"),
    AfterValidator(slug),
]
Salt = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[^\x00]+$",
        description="1–128 UTF-8 bytes, no NUL",
        json_schema_extra={"x-max-utf8-bytes": 128},
    ),
    AfterValidator(lambda s: text(s, 128)),
]
Unit = Annotated[str, AfterValidator(lambda s: text(s, 256))]
Bps = Annotated[int, Field(ge=0, le=10000)]
Positive = Annotated[int, Field(gt=0, le=2**63 - 1)]
Metric = Literal["conversion_rate", "revenue_per_user"]
Currency = Annotated[str, Field(pattern="^[A-Z]{3}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Layer(Input):
    key: Key
    salt: Salt


class Bounds(Input):
    start: Bps
    end_exclusive: Bps

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if self.start >= self.end_exclusive:
            raise ValueError("empty range")
        return self


class Arm(Input):
    key: Key
    weight_bps: Annotated[int, Field(gt=0, le=10000)]


def valid_arms(arms: list[Arm]) -> list[Arm]:
    if len({arm.key for arm in arms}) != len(arms):
        raise ValueError("duplicate arm")
    if sum(arm.weight_bps for arm in arms) != 10000:
        raise ValueError("invalid total weight")
    return arms


def distinct(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise ValueError("duplicate values")
    return values


def valid_metrics(values: list[Metric]) -> list[Metric]:
    if len(set(values)) != len(values):
        raise ValueError("duplicate metrics")
    return values


Arms = Annotated[
    list[Arm], Field(min_length=2, max_length=20), AfterValidator(valid_arms)
]
Metrics = Annotated[
    list[Metric], Field(min_length=1, max_length=2), AfterValidator(valid_metrics)
]
Seconds = Annotated[int, Field(gt=0, le=2**31 - 1)]


class Draft(Input):
    key: Key
    layer: Key
    salt: Salt
    bucket_range: Bounds
    traffic_bps: Bps
    variants: Arms
    metrics: Metrics
    planned_sample_size: Positive
    attribution_seconds: Seconds
    currency: Currency


class Version(Input):
    version: Positive


class Patch(Version):
    layer: Key | None = None
    salt: Salt | None = None
    bucket_range: Bounds | None = None
    traffic_bps: Bps | None = None
    variants: Arms | None = None
    metrics: Metrics | None = None
    planned_sample_size: Positive | None = None
    attribution_seconds: Seconds | None = None
    currency: Currency | None = None

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        fields = self.model_dump(exclude_unset=True, exclude={"version"})
        if not fields or any(value is None for value in fields.values()):
            raise ValueError("supply at least one non-null field")
        return self


class Assignment(Input):
    unit_id: Unit
    experiments: Annotated[
        list[Key], Field(min_length=1, max_length=50), AfterValidator(distinct)
    ]


class Summary(Input):
    key: Key
    state: Literal["draft", "running", "paused", "stopped"]
    version: Positive


class Snapshot(Draft, Summary):
    started_at: str | None
    stopped_at: str | None


class Page(Input):
    items: list[Summary]
    next_cursor: str | None


class AssignmentResult(Input):
    experiment: Key
    version: Positive
    reason: Literal["assigned", "not_running", "not_in_layer_range", "not_in_traffic"]
    variant: Key | None


class Decisions(Input):
    assignments: list[AssignmentResult]


class ProblemDetails(Input):
    type: str
    status: int
    title: str
    request_id: str
    current_version: Positive | None = None
