from math import exp, log, sqrt

import numpy as np
import pytest
from scipy import stats  # type: ignore[import-untyped]

from exp_platform.domain.statistics import (
    Comparison,
    Sample,
    compare,
    holm,
    metric,
    srm,
    weak_baseline,
)


def sample(raw: list[int]) -> Sample:
    return Sample(len(raw), sum(raw), sum(x * x for x in raw))


def test_rate() -> None:
    a = [1] * 31 + [0] * 120
    b = [1] * 88 + [0] * 112
    result = compare(sample(a), sample(b), "new", True)
    x, y = float(np.mean(a)), float(np.mean(b))
    pooled = float(np.mean(a + b))
    z = (y - x) / sqrt(pooled * (1 - pooled) * (1 / len(a) + 1 / len(b)))
    assert result.statistic == pytest.approx(z)
    assert result.p_value == pytest.approx(2 * stats.norm.sf(z), abs=1e-14)
    v, w = np.var(a) / len(a), np.var(b) / len(b)
    assert result.absolute_ci == pytest.approx(
        stats.norm.interval(0.95, y - x, sqrt(v + w))
    )
    assert result.relative_lift == pytest.approx(y / x - 1)
    bounds = stats.norm.interval(0.95, log(y / x), sqrt(v / x**2 + w / y**2))
    assert result.relative_ci == pytest.approx(tuple(exp(t) - 1 for t in bounds))


def test_revenue() -> None:
    a = [0, 0, 1, 7, 15] * 40
    b = [0, 3, 6, 12] * 30
    result = compare(sample(a), sample(b), "new", False)
    ref = stats.ttest_ind(b, a, equal_var=False)
    assert result.statistic == pytest.approx(ref.statistic)
    assert result.p_value == pytest.approx(ref.pvalue)
    assert result.absolute_ci == pytest.approx(tuple(ref.confidence_interval()))
    assert result.relative_ci is not None
    assert sample([2**62, 2**62 + 1]).variance_of_mean(False) == 0.25
    assert (
        compare(sample([0, 0]), sample(b), "x", False).relative_reason == "zero_control"
    )
    assert compare(sample([0, 0]), sample([2, 2]), "x", False).reason == "zero_variance"


def test_edges() -> None:
    for k in (9, 10, 90, 91):
        s = Sample(100, k, k)
        assert (compare(s, s, "b", True).status == "ok") == (10 <= k <= 90)
    for k in (24, 25):
        s = Sample(100, k, k)
        assert weak_baseline(s, s, True) == (k < 25)
    assert weak_baseline(sample([0] * 99 + [10]), sample([0] * 99 + [10]), False)
    assert srm([4, 5], [5000] * 2).reason == "expected_count_below_5"
    assert srm([5, 5], [5000] * 2).status == "ok"
    assert srm([300, 700], [3000, 7000]).p_value == 1
    assert srm([40, 60], [5000] * 2).p_value == pytest.approx(
        stats.chisquare([40, 60]).pvalue
    )
    assert srm([35, 65], [5000] * 2).status == "ok"
    assert srm([30, 70], [5000] * 2).status == "mismatch"


def test_holm() -> None:
    rows = [Comparison("x", p_value=p) for p in (0.04, 0.01, 0.015, None)]
    holm(rows)
    assert [x.adjusted_p_value for x in rows] == [0.08, 0.04, 0.045, None]
    arms = {str(k): [100, k, 0, 0] for k in (35, 40, 42)}
    m = metric("conversion_rate", arms)
    assert m.comparisons[1].adjusted_p_value != m.comparisons[1].p_value


def test_correction_and_arm_intervals() -> None:
    rows = [Comparison("x", p_value=p) for p in (0.03, 0.031, 0.8, 0.9)]
    holm(rows)
    assert [x.adjusted_p_value for x in rows] == [0.12, 0.12, 1.0, 1.0]
    ci = Sample(10, 2, 2).describe("x", True).ci
    assert ci == pytest.approx((0.05668215145437519, 0.5098375284633583))
    values = [1, 2, 3, 9]
    expected = stats.t.interval(0.95, 3, loc=np.mean(values), scale=stats.sem(values))
    assert sample(values).describe("x", False).ci == pytest.approx(expected)
