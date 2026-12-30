"""Independent training and holdout fixtures, with sparse lognormal purchases."""

import numpy as np

from exp_platform.domain.statistics import Sample, compare


def run(n: int, m: int, p: float, sigma: float, seed: int) -> None:
    rng = np.random.default_rng(seed)
    truth = 0.2 * p * 10000 * np.exp(sigma * sigma / 2)
    hits = warned = 0
    for _ in range(2000):
        arms = []
        buyers = []
        for size, scale in ((n, 1.0), (m, 1.2)):
            k = int(rng.binomial(size, p))
            buyers.append(k)
            amounts = np.rint(10000 * scale * rng.lognormal(0, sigma, k))
            arms.append(
                Sample(size, int(amounts.sum()), sum(int(a) ** 2 for a in amounts))
            )
        ci = compare(arms[0], arms[1], "b", False).absolute_ci
        assert ci
        hits += ci[0] <= truth <= ci[1]
        warned += min(buyers) < 1000
    print(
        n,
        m,
        p,
        sigma,
        seed,
        "coverage",
        hits / 2000,
        "warning",
        warned / 2000,
        flush=True,
    )


if __name__ == "__main__":
    import sys

    if "--holdout" in sys.argv:
        run(3500, 17500, 0.06, 1.4, 842)
        run(30000, 90000, 0.05, 1.55, 917)
        run(26000, 65000, 0.08, 1.3, 726)
        sys.exit()
    for n in [2000, 10000, 24000, 50000]:
        run(n, 9 * n, 0.05, 1.5, 137 + n)
