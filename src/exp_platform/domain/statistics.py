"""Fixed-horizon independent samples. Input money is in integer minor units."""

from dataclasses import dataclass
from math import expm1, log, sqrt
from statistics import NormalDist

from scipy.special import chdtrc, ndtr, stdtr, stdtrit  # type: ignore[import-untyped]

Z = NormalDist().inv_cdf(0.975)
Interval = tuple[float, float]


@dataclass
class Arm:
    key: str
    n: int
    mean: float | None = None
    ci: Interval | None = None


@dataclass
class Comparison:
    treatment: str
    status: str = "insufficient_data"
    reason: str | None = None
    statistic: float | None = None
    p_value: float | None = None
    adjusted_p_value: float | None = None
    difference: float | None = None
    absolute_ci: Interval | None = None
    relative_lift: float | None = None
    relative_ci: Interval | None = None
    relative_reason: str | None = None


@dataclass
class Metric:
    key: str
    arms: list[Arm]
    comparisons: list[Comparison]


@dataclass
class Check:
    status: str
    p_value: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Sample:
    n: int
    total: int
    squares: int

    def variance_of_mean(self, rate: bool) -> float:
        divisor = self.n * self.n * (self.n if rate else self.n - 1)
        return (self.n * self.squares - self.total * self.total) / divisor

    def describe(self, key: str, rate: bool) -> Arm:
        n = self.n
        if n < 2:
            return Arm(key, n)
        mean = self.total / n
        if rate:
            factor = 1 + Z**2 / n
            center = (mean + Z**2 / (2 * n)) / factor
            radius = Z * sqrt(self.variance_of_mean(True) + Z**2 / (4 * n * n)) / factor
            return Arm(key, n, mean, (max(0, center - radius), min(1, center + radius)))
        se = sqrt(self.variance_of_mean(False))
        if not se:
            return Arm(key, n)
        width = float(stdtrit(n - 1, 0.975)) * se
        return Arm(key, n, mean, (mean - width, mean + width))


def weak_baseline(a: Sample, b: Sample, rate: bool) -> bool:
    # Blind the precision screen to allocation to limit selection on control noise.
    pool = Sample(a.n + b.n, a.total + b.total, a.squares + b.squares)
    if rate:
        return pool.total * a.n < 25 * pool.n
    return pool.total**2 * a.n * (pool.n - 1) <= 25 * pool.n * (
        pool.n * pool.squares - pool.total**2
    )


def compare(a: Sample, b: Sample, key: str, rate: bool) -> Comparison:
    if min(a.n, b.n) < 2:
        return Comparison(key, reason="too_few_units")
    if rate and min(a.total, b.total, a.n - a.total, b.n - b.total) < 10:
        return Comparison(key, reason="sparse_counts")
    x, y = a.total / a.n, b.total / b.n
    delta = (b.total * a.n - a.total * b.n) / (a.n * b.n)
    left, right = a.variance_of_mean(rate), b.variance_of_mean(rate)
    variance = left + right
    if not variance:
        return Comparison(key, reason="zero_variance")
    if rate:
        pooled = (a.total + b.total) / (a.n + b.n)
        test_var = pooled * (1 - pooled) * (1 / a.n + 1 / b.n)
        stat = delta / sqrt(test_var)
        p = 2 * float(ndtr(-abs(stat)))
        critical = Z
    else:
        df = variance**2 / (left**2 / (a.n - 1) + right**2 / (b.n - 1))
        stat = delta / sqrt(variance)
        p = 2 * float(stdtr(df, -abs(stat)))
        critical = float(stdtrit(df, 0.975))
    width = critical * sqrt(variance)
    result = Comparison(
        key,
        "ok",
        statistic=stat,
        p_value=p,
        difference=delta,
        absolute_ci=(delta - width, delta + width),
    )
    if not x:
        result.relative_reason = "zero_control"
    elif weak_baseline(a, b, rate):
        result.relative_reason = "unstable_control"
    elif not y:
        result.relative_reason = "zero_treatment"
    else:
        # Log ratio keeps the lower bound above -100% for positive means.
        radius = Z * sqrt(left / x**2 + right / y**2)
        ratio = log(y / x)
        result.relative_lift = delta / x
        result.relative_ci = (expm1(ratio - radius), expm1(ratio + radius))
    return result


def holm(rows: list[Comparison]) -> None:
    last = 0.0
    for i, row in enumerate(
        sorted(rows, key=lambda r: 1 if r.p_value is None else r.p_value)
    ):
        if row.p_value is not None:
            last = max(last, min(1.0, row.p_value * (len(rows) - i)))
            row.adjusted_p_value = last


def metric(name: str, arms: dict[str, list[int]]) -> Metric:
    rate = name == "conversion_rate"
    samples = {
        k: Sample(n, b, b) if rate else Sample(n, s, q)
        for k, (n, b, s, q) in arms.items()
    }
    control, *others = samples
    rows = [compare(samples[control], samples[k], k, rate) for k in others]
    holm(rows)
    return Metric(name, [s.describe(k, rate) for k, s in samples.items()], rows)


def srm(counts: list[int], weights: list[int]) -> Check:
    n = sum(counts)
    expected = [n * w / 10000 for w in weights]
    if min(expected) < 5:
        return Check("insufficient_data", reason="expected_count_below_5")
    chi = sum((x - e) ** 2 / e for x, e in zip(counts, expected, strict=True))
    p = float(chdtrc(len(counts) - 1, chi))
    return Check("mismatch" if p < 0.001 else "ok", p)
