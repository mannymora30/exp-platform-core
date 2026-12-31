import numpy as np
import pytest

from exp_platform.domain.planning import sample_size
from exp_platform.domain.statistics import Sample, compare, holm


def test_known_size() -> None:
    # 10% to 12% at 5% significance and 80% power is a standard worked example.
    plan = sample_size(0.10, 0.20, 2)
    assert (plan.users_per_variant, plan.planned_sample_size) == (3841, 7682)
    assert sample_size(0.05, 0.10, 3).users_per_variant > 31234


@pytest.mark.parametrize(
    ("baseline", "lift", "variants"),
    [(0.05, 0.10, 2), (0.30, -0.15, 2), (0.02, 0.25, 3)],
)
def test_planned_size_delivers_the_promised_power(
    baseline: float, lift: float, variants: int
) -> None:
    """Judge the plan with the report's own test, not with the same formula."""
    users = sample_size(baseline, lift, variants).users_per_variant
    rng = np.random.default_rng(4)
    found = 0
    for _ in range(4000):
        a = int(rng.binomial(users, baseline))
        rows = []
        for arm in range(1, variants):
            rate = baseline * (1 + lift) if arm == 1 else baseline
            b = int(rng.binomial(users, rate))
            rows.append(compare(Sample(users, a, a), Sample(users, b, b), "b", True))
        holm(rows)
        p = rows[0].adjusted_p_value
        found += p is not None and p < 0.05
    assert 0.78 < found / 4000 < 0.83


@pytest.mark.parametrize(
    ("baseline", "lift", "variants"),
    [(0, 0.1, 2), (1, -0.1, 2), (0.5, 1, 2), (0.5, 0, 2), (0.5, 1e-18, 2)]
    + [(0.5, 1e-12, 2), (0.5, -1, 2), (0.5, 0.1, 1), (float("nan"), 0.1, 2)],
)
def test_impossible_plans(baseline: float, lift: float, variants: int) -> None:
    with pytest.raises(ValueError):
        sample_size(baseline, lift, variants)
