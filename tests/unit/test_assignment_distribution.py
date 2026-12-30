from collections import Counter
from dataclasses import replace

import pytest
from scipy.stats import chi2_contingency, chisquare  # type: ignore[import-untyped]

from exp_platform.domain.assignment import Experiment, Variant, assign, buckets

SAMPLE = 100_000
SALT_PAIRS = (
    ("ranking-2026", "payment-2026"),
    ("catalog-v2", "relevance-v3"),
    ("検索-1", "café-2"),
)
# Five checks per pair. Bonferroni bounds the family error without assuming
# the tests are independent. Fix this cutoff before inspecting the samples.
ALPHA = 0.01 / (5 * len(SALT_PAIRS))


@pytest.mark.parametrize(("salt_a", "salt_b"), SALT_PAIRS)
def test_weighted_split_and_independence(salt_a: str, salt_b: str) -> None:
    first = Experiment(
        layer_salt="search-2026",
        experiment_salt=salt_a,
        start=0,
        end_exclusive=10000,
        traffic_bps=10000,
        variants=(Variant("a", 2000), Variant("b", 3000), Variant("c", 5000)),
    )
    second = replace(
        first,
        layer_salt="checkout-2026",
        experiment_salt=salt_b,
        variants=(Variant("x", 4000), Variant("y", 6000)),
    )
    left: Counter[str] = Counter()
    right: Counter[str] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    grids = [[[0] * 10 for _ in range(10)] for _ in range(2)]
    for i in range(SAMPLE):
        unit = f"visitor-{i}"
        a, b = assign(first, unit).variant, assign(second, unit).variant
        assert a is not None and b is not None
        left[a] += 1
        right[b] += 1
        pairs[a, b] += 1
        for grid, config in zip(grids, (first, second), strict=True):
            values = buckets(config, unit)
            grid[values.traffic // 1000][values.variant // 1000] += 1

    for counts, config in ((left, first), (right, second)):
        observed = [counts[v.key] for v in config.variants]
        expected = [SAMPLE * v.weight_bps / 10000 for v in config.variants]
        result = chisquare(observed, expected)
        print(config.experiment_salt, observed, "split p", result.pvalue)
        assert result.pvalue >= ALPHA

    cross = [[pairs[v.key, w.key] for w in second.variants] for v in first.variants]
    for name, table in zip(
        ("cross-experiment", salt_a, salt_b), (cross, *grids), strict=True
    ):
        test = chi2_contingency(table, correction=False)
        print(name, "independence p", test.pvalue)
        assert test.expected_freq.min() >= 5
        assert test.pvalue >= ALPHA
