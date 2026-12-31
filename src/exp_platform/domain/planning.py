"""How many users a conversion test needs before anyone should read it."""

from dataclasses import dataclass
from math import ceil, sqrt
from statistics import NormalDist

ALPHA = 0.05
POWER = 0.80
LARGEST = 2**63 - 1


@dataclass(frozen=True)
class Plan:
    baseline_rate: float
    relative_lift: float
    variants: int
    users_per_variant: int
    planned_sample_size: int
    alpha: float = ALPHA
    power: float = POWER


def sample_size(baseline: float, lift: float, variants: int) -> Plan:
    """Size an equal split so the report's own test finds this lift 80% of the time.

    Uses the pooled z-test from ``statistics.compare``. With several treatments
    the threshold is split between them, the strictest step Holm can apply.
    """
    target = baseline * (1 + lift)
    if not 0 < baseline < 1 or not 0 < target < 1 or variants < 2:
        raise ValueError("both rates must be between 0 and 1")
    if target == baseline:
        raise ValueError("no test can find a lift of zero")
    normal = NormalDist()
    threshold = normal.inv_cdf(1 - ALPHA / (2 * (variants - 1)))
    middle = (baseline + target) / 2
    under_null = threshold * sqrt(2 * middle * (1 - middle))
    under_lift = normal.inv_cdf(POWER) * sqrt(
        baseline * (1 - baseline) + target * (1 - target)
    )
    exact = ((under_null + under_lift) / (target - baseline)) ** 2
    if exact * variants >= LARGEST:
        raise ValueError("this lift is too small to test")
    users = ceil(exact)
    return Plan(baseline, lift, variants, users, users * variants)
