from dataclasses import replace

import pytest

from exp_platform.domain.assignment import (
    Buckets,
    Decision,
    Experiment,
    State,
    Variant,
    assign,
    buckets,
    decide,
)

RANKING = Experiment(
    layer_salt="search-2026",
    experiment_salt="ranking-2026",
    start=0,
    end_exclusive=6000,
    traffic_bps=3000,
    variants=(Variant("control", 5000), Variant("new", 5000)),
)


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        ("visitor-17", Buckets(12, 9033, 8045)),
        ("visitor-18", Buckets(2218, 9925, 6096)),
        ("ü", Buckets(6884, 7656, 8431)),
        ("用户-1", Buckets(5629, 3361, 5688)),
    ],
)
def test_golden_vectors(unit: str, expected: Buckets) -> None:
    assert buckets(RANKING, unit) == expected


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        ("visitor-11", Decision("assigned", "new")),
        ("visitor-119", Decision("assigned", "control")),
        ("visitor-17", Decision("not_in_traffic")),
        ("ü", Decision("not_in_layer_range")),
    ],
)
def test_example_decisions(unit: str, expected: Decision) -> None:
    assert assign(RANKING, unit) == expected


def test_salt_and_unit_boundaries_are_unambiguous() -> None:
    a = replace(RANKING, layer_salt="a", experiment_salt="a")
    b = replace(RANKING, layer_salt="ab", experiment_salt="ab")
    left, right = buckets(a, "bc"), buckets(b, "c")
    assert left.layer != right.layer
    assert left.traffic != right.traffic
    assert left.variant != right.variant


def test_opaque_unit_ids_are_not_trimmed_or_normalized() -> None:
    original = buckets(RANKING, "ü")
    assert original != buckets(RANKING, "u\u0308")
    assert original != buckets(RANKING, " ü")


@pytest.mark.parametrize("state", ["draft", "paused", "stopped"])
def test_state_takes_precedence(state: State) -> None:
    config = replace(RANKING, state=state)
    for values in (Buckets(0, 0, 0), Buckets(9999, 9999, 9999)):
        assert decide(config, values) == Decision("not_running")


@pytest.mark.parametrize(
    ("layer", "inside"), [(99, False), (100, True), (5999, True), (6000, False)]
)
def test_layer_edges(layer: int, inside: bool) -> None:
    result = decide(replace(RANKING, start=100), Buckets(layer, 0, 0))
    expected = (
        Decision("assigned", "control") if inside else Decision("not_in_layer_range")
    )
    assert result == expected


@pytest.mark.parametrize(
    ("limit", "traffic", "inside"),
    [
        (0, 0, False),
        (0, 9999, False),
        (3000, 2999, True),
        (3000, 3000, False),
        (10000, 0, True),
        (10000, 9999, True),
    ],
)
def test_traffic_edges(limit: int, traffic: int, inside: bool) -> None:
    result = decide(replace(RANKING, traffic_bps=limit), Buckets(0, traffic, 0))
    expected = Decision("assigned", "control") if inside else Decision("not_in_traffic")
    assert result == expected


@pytest.mark.parametrize(
    ("value", "key"),
    [(0, "a"), (999, "a"), (1000, "b"), (3999, "b"), (4000, "c"), (9999, "c")],
)
def test_cumulative_edges(value: int, key: str) -> None:
    config = replace(
        RANKING, variants=(Variant("a", 1000), Variant("b", 3000), Variant("c", 6000))
    )
    assert decide(config, Buckets(0, 0, value)) == Decision("assigned", key)


@pytest.mark.parametrize("unit", ["", "a\0b", "\ud800", "ü" * 129])
def test_invalid_unit(unit: str) -> None:
    with pytest.raises(ValueError):
        assign(RANKING, unit)


def test_exact_utf8_byte_limits() -> None:
    config = replace(RANKING, layer_salt="ü" * 64)
    assert isinstance(buckets(config, "ü" * 128), Buckets)
    with pytest.raises(ValueError):
        replace(config, layer_salt="ü" * 65)


@pytest.mark.parametrize("weight", [0, -1, 10001, True, 1.5])
def test_invalid_weights(weight: int) -> None:
    with pytest.raises(ValueError):
        Variant("a", weight)


@pytest.mark.parametrize(
    "variants",
    [
        (Variant("a", 10000),),
        (Variant("a", 5000), Variant("a", 5000)),
        (Variant("a", 5000), Variant("b", 4999)),
        (Variant("a", 5000), Variant("b", 5001)),
    ],
)
def test_invalid_arms(variants: tuple[Variant, ...]) -> None:
    with pytest.raises(ValueError):
        replace(RANKING, variants=variants)


@pytest.mark.parametrize(
    ("start", "end", "traffic"),
    [(-1, 1, 0), (1, 1, 0), (2, 1, 0), (0, 10001, 0), (0, 1, -1), (0, 1, 10001)],
)
def test_invalid_limits(start: int, end: int, traffic: int) -> None:
    with pytest.raises(ValueError):
        replace(RANKING, start=start, end_exclusive=end, traffic_bps=traffic)


@pytest.mark.parametrize("key", ["", "1a", "A", "a b", "a\n", "a" * 65, "é"])
def test_invalid_variant_key(key: str) -> None:
    with pytest.raises(ValueError):
        Variant(key, 1)


def test_invalid_experiment_state() -> None:
    with pytest.raises(ValueError):
        replace(RANKING, state="unknown")  # type: ignore[arg-type]


@pytest.mark.parametrize("salt", ["", "a\0b", "ü" * 64 + "x", "\ud800"])
def test_invalid_experiment_salt(salt: str) -> None:
    with pytest.raises(ValueError):
        replace(RANKING, experiment_salt=salt)


def test_unit_id_256_and_257_bytes() -> None:
    unit = "ü" * 128
    assert len(unit.encode()) == 256
    assert isinstance(assign(RANKING, unit), Decision)
    with pytest.raises(ValueError):
        assign(RANKING, unit + "x")
