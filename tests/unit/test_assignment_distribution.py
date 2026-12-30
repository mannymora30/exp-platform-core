from collections import Counter
from dataclasses import replace

from exp_platform.domain.assignment import Experiment, Variant, assign

SAMPLE = 100_000


def test_weighted_split_and_cross_experiment_independence() -> None:
    first = Experiment(
        layer_salt="search-2026",
        experiment_salt="ranking-2026",
        start=0,
        end_exclusive=10000,
        traffic_bps=10000,
        variants=(Variant("a", 2000), Variant("b", 3000), Variant("c", 5000)),
    )
    second = replace(
        first,
        layer_salt="checkout-2026",
        experiment_salt="payment-2026",
        variants=(Variant("x", 4000), Variant("y", 6000)),
    )
    left: Counter[str] = Counter()
    right: Counter[str] = Counter()
    pairs: Counter[tuple[str, str]] = Counter()
    for i in range(SAMPLE):
        unit = f"visitor-{i}"
        a, b = assign(first, unit).variant, assign(second, unit).variant
        assert a is not None and b is not None
        left[a] += 1
        right[b] += 1
        pairs[a, b] += 1

    print("First:", left, "Second:", right, "Joint:", pairs)
    for counts, config in ((left, first), (right, second)):
        for arm in config.variants:
            expected = SAMPLE * arm.weight_bps / 10000
            assert abs(counts[arm.key] - expected) <= 800

    # Compare each joint cell with the product of its observed marginal shares.
    for arm_a in first.variants:
        for arm_b in second.variants:
            expected = left[arm_a.key] * right[arm_b.key] / SAMPLE
            assert abs(pairs[arm_a.key, arm_b.key] - expected) <= 800
