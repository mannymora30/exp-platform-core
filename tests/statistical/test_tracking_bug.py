"""The scenario in the demo and the README, repeated instead of trusted once."""

import numpy as np

from exp_platform.domain.planning import sample_size
from exp_platform.domain.statistics import Comparison, Sample, compare, srm

RUNS = 300


def result(users: tuple[int, int], buyers: tuple[int, int]) -> Comparison:
    control, treated = (Sample(n, k, k) for n, k in zip(users, buyers, strict=True))
    return compare(control, treated, "new", True)


def test_losing_buyers_turns_a_win_into_a_loss_that_is_usually_caught() -> None:
    users = sample_size(0.30, 0.20, 2).planned_sample_size
    rng = np.random.default_rng(182)
    found = false_losses = caught = 0
    for _ in range(RUNS):
        control = int(rng.binomial(users, 0.5))
        treated = users - control
        bought = int(rng.binomial(control, 0.30)), int(rng.binomial(treated, 0.36))
        true = result((control, treated), bought)
        found += true.p_value is not None and true.p_value < 0.05
        # 60% of the buyers in the new variant never report their exposure.
        lost = int(rng.binomial(bought[1], 0.6))
        seen = control, treated - lost
        wrong = result(seen, (bought[0], bought[1] - lost))
        assert wrong.absolute_ci is not None
        false_losses += wrong.absolute_ci[1] < 0
        caught += srm(list(seen), [5000, 5000]).status == "mismatch"
    print(f"lift found {found}/{RUNS}, false loss {false_losses}, caught {caught}")
    # No check is perfect: a lucky split can hide the missing users.
    assert false_losses == RUNS
    assert 0.93 < caught / RUNS < 1
    assert 0.74 < found / RUNS < 0.86
