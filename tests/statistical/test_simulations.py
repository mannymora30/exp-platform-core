"""Seeded diagnostics. Coverage is conditional on actually emitting an interval."""

from math import sqrt

import numpy as np

from exp_platform.domain.statistics import Sample, compare, srm


def test_looks() -> None:
    rng = np.random.default_rng(4026)
    for rate in (True, False):
        final = ever = 0
        for _ in range(1000):
            totals = [0, 0]
            squares = [0, 0]
            seen = False
            for look in range(1, 11):
                arms = []
                for j in range(2):
                    small, large, _zero = map(
                        int, rng.multinomial(500, [0.18, 0.02, 0.80])
                    )
                    totals[j] += small + large * (1 if rate else 5)
                    squares[j] += small + large * (1 if rate else 25)
                    arms.append(Sample(look * 500, totals[j], squares[j]))
                p = compare(arms[0], arms[1], "b", rate).p_value
                assert p is not None
                seen |= p < 0.05
            assert p is not None
            final += p < 0.05
            ever += seen
        print(
            "rate" if rate else "money",
            "A/A final vs ten looks",
            final / 1000,
            ever / 1000,
        )
        assert 35 <= final <= 65 and ever > final
    for prob in (0.50, 0.55):
        hits = sum(
            srm([int(x), 10000 - int(x)], [5000] * 2).status == "mismatch"
            for x in rng.binomial(10000, prob, 1000)
        )
        print("SRM", prob, hits / 1000)
        assert hits < 10 if prob == 0.5 else hits > 990


def test_coverage() -> None:
    rng = np.random.default_rng(202601)
    for n, p in [
        (8000, 0.001),
        (12000, 0.001),
        (22000, 0.001),
        (30000, 0.001),
        (200000, 0.001),
        (2000, 0.2),
        (320, 0),
        (520, 0),
        (4000, 0),
    ]:
        emitted = [0, 0]
        hits = [0, 0]
        for _ in range(2000):
            arms = []
            for size, f in [(n, 1.0), (2 * n, 1.2)]:
                if p:
                    k = int(rng.binomial(size, p * f))
                    arms.append(Sample(size, k, k))
                else:
                    a, b, _z = map(
                        int, rng.multinomial(size, [0.09 * f, 0.01 * f, 1 - 0.1 * f])
                    )
                    arms.append(Sample(size, 100 * a + 500 * b, 10000 * a + 250000 * b))
            row = compare(arms[0], arms[1], "b", bool(p))
            for i, ci in enumerate((row.absolute_ci, row.relative_ci)):
                truth = 0.2 if i else 0.2 * (p or 14)
                if ci:
                    emitted[i] += 1
                    hits[i] += ci[0] <= truth <= ci[1]
        for j, m in enumerate(emitted):
            if m:
                c = hits[j] / m
                if m >= 300:
                    assert 0.925 <= c <= 0.98
                print(
                    n,
                    p,
                    ("abs", "relative")[j],
                    "emitted",
                    m,
                    "suppressed",
                    1 - m / 2000,
                    "coverage",
                    c,
                    "MCSE",
                    sqrt(c * (1 - c) / m),
                )
            else:
                print(n, p, j, "all suppressed")
