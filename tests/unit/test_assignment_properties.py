from dataclasses import replace

from hypothesis import given, settings
from hypothesis import strategies as st

from exp_platform.domain.assignment import Experiment, Variant, assign, buckets

UNITS = st.text(
    alphabet=st.characters(codec="utf-8", exclude_characters="\x00"),
    min_size=1,
    max_size=64,
)
TRAFFIC = st.integers(min_value=0, max_value=10000)
BASE = Experiment(
    layer_salt="search-2026",
    experiment_salt="ranking-2026",
    start=0,
    end_exclusive=10000,
    traffic_bps=10000,
    variants=(Variant("control", 2500), Variant("new", 7500)),
)


@settings(max_examples=300, derandomize=True)
@given(unit=UNITS, traffic=TRAFFIC)
def test_determinism(unit: str, traffic: int) -> None:
    config = replace(BASE, traffic_bps=traffic)
    assert buckets(config, unit) == buckets(replace(config), unit)
    assert assign(config, unit) == assign(replace(config), unit)


@settings(max_examples=300, derandomize=True)
@given(unit=UNITS, a=TRAFFIC, b=TRAFFIC, weight=st.integers(1, 9999))
def test_ramping_never_removes_or_moves_an_assigned_unit(
    unit: str, a: int, b: int, weight: int
) -> None:
    config = replace(
        BASE, variants=(Variant("control", weight), Variant("new", 10000 - weight))
    )
    before = replace(config, traffic_bps=min(a, b))
    after = replace(config, traffic_bps=max(a, b))
    early, late = assign(before, unit), assign(after, unit)
    assert buckets(before, unit) == buckets(after, unit)
    if early.reason == "assigned":
        assert late == early
    assert (early.reason == "assigned") == (buckets(config, unit).traffic < min(a, b))
    assert (late.reason == "assigned") == (buckets(config, unit).traffic < max(a, b))


@settings(max_examples=300, derandomize=True)
@given(unit=UNITS, split=st.integers(1, 9999))
def test_adjacent_experiments_share_one_layer_assignment(unit: str, split: int) -> None:
    left = replace(BASE, end_exclusive=split)
    right = replace(BASE, start=split, experiment_salt="other-2026")
    assert buckets(left, unit).layer == buckets(right, unit).layer
    assert {assign(left, unit).reason, assign(right, unit).reason} == {
        "assigned",
        "not_in_layer_range",
    }
